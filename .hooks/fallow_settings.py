"""Refuse a Fallow settings file that raises a health limit, skips files from the complexity analysis or lowers a complexity rule; read which coverage file a Fallow gate names, and drop it for a static run."""

import json
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import cast

from fallow_report import (
    HEALTH_LIMITS,
    named_config,
    native_fallow_command,
    option,
    sdk_binaries,
    split_option,
    unselected_sections,
    validate_fallow,
)
from gate_config import Gate, Group
from project_files import GIT_LISTING, KEPT, left_out

SETTINGS_FILES = (".fallowrc.json", ".fallowrc.jsonc", "fallow.toml", ".fallow.toml")
LIMIT_KEYS = {
    "maxCyclomatic": "max_cyclomatic_threshold",
    "maxCognitive": "max_cognitive_threshold",
    "maxCrap": "max_crap_threshold",
    "maxUnitSize": "max_unit_size_threshold",
}


def read_settings(name: str, text: str) -> dict[str, object]:
    if name.endswith(".toml"):
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return {}
    from untrusted_input import jsonc_config

    try:
        return jsonc_config(name, text)
    except (ValueError, TypeError):
        return {}


def tables(value: object) -> list[dict[str, object]]:
    items = value if isinstance(value, list) else [value]
    return [item for item in items if isinstance(item, dict)]


def limit_findings(table: dict[str, object]) -> list[tuple[str, str]]:
    found = []
    for key, snake in LIMIT_KEYS.items():
        value = table.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value > HEALTH_LIMITS[snake] or (key == "maxCrap" and value <= 0):
            found.append((key, f"to {value}, outside the limit {HEALTH_LIMITS[snake]}"))
    return found


def health_findings(config: dict[str, object]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for health in tables(config.get("health")):
        found += limit_findings(health)
        if health.get("ignore"):
            found.append(("ignore", "to skip files from the complexity analysis"))
        for override in tables(health.get("thresholdOverrides")):
            found += limit_findings(override)
    return found


def rule_findings(config: dict[str, object]) -> list[tuple[str, str]]:
    sets = tables(config.get("rules"))
    sets += [
        rules
        for item in tables(config.get("overrides"))
        for rules in tables(item.get("rules"))
    ]
    return [
        (key, f"to {level!r}, below error")
        for rules in sets
        for key, level in rules.items()
        if key.startswith("complexity-") and level != "error"
    ]


def own_hits(name: str, text: str, config: dict[str, object]) -> list[str]:
    lines = text.splitlines()
    used: set[int] = set()
    found: list[str] = []
    findings = [
        *health_findings(config),
        *rule_findings(config),
    ]
    for key, reason in findings:
        number = next(
            (n for n, line in enumerate(lines, 1) if key in line and n not in used), 1
        )
        used.add(number)
        found.append(f"{name}:{number} sets {key} {reason}")
    return found


def extended_names(config: dict[str, object]) -> list[str]:
    extends = config.get("extends")
    items = [extends] if isinstance(extends, str) else extends
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, str)]


def names_coverage(command: list[str], root: Path, directory: Path) -> bool:
    """A Fallow gate that is not one native Fallow command after `without_coverage`, or whose settings may name a coverage file."""
    found = native_fallow_command(command)
    return found is None or invocation_coverage(found, root, directory)


def reads_left_coverage(root: Path, group: Group, gate: Gate) -> bool:
    """A script gate that runs Fallow on the coverage that a tests gate of its group writes; that tests gate is left to CI, so this one is too (#1478)."""
    reports = [
        other["report"]["coverage"]
        for other in group["checks"]
        if other.get("role") == "tests" and other.get("report", {}).get("coverage")
    ]
    if not reports or gate.get("report", {}).get("type") == "fallow":
        return False
    from command_words import launch
    from fallow_resolved import written_coverage

    directory = root / group["path"]
    try:
        found = launch(gate["command"], directory)
    except ValueError:
        # The gate stays here, and its own judge refuses the command.
        return False
    invocation = native_fallow_command(found[1]) if found else None
    if invocation is None:
        return False
    flag = option(invocation, "--coverage")
    if flag is None:
        path = invocation_settings(invocation, root, directory)
        named = settings_values(root, path, frozenset()) if path else None
    else:
        named = {flag}
    written = written_coverage(directory, reports)
    return bool(named) and all((directory / n).resolve() in written for n in named)


def leave_to_ci(groups: list[Group], root: Path | None) -> list[Group]:
    """The groups without the gates that CI runs; one printed line names those gates."""
    from gate_schedule import CI_LEAVES, leave_out, left_to_ci

    kept, left = leave_out(
        groups,
        lambda group, gate: (
            left_to_ci(gate)
            or (root is not None and reads_left_coverage(root, group, gate))
        ),
    )
    if owed := CI_LEAVES.owe(gate["name"] for _, gate in left):
        print(
            "Hard Eng: the full check is left to CI. These gates did not run here: "
            f"{', '.join(owed)}. CI runs them on the PR. "
            "Use --full to run them here.",
            flush=True,
        )
    return kept


def checked_fallow(
    path: Path, directory: Path, gate: Gate, command: list[str], failed: bool = False
) -> int:
    """The CRAP findings from estimated coverage that a static run left to the full check, once the rest of the Fallow report passed; an extra gate's report holds only the analyses the command that ran selects."""
    from gate_schedule import STATIC_RUN

    provided = None if failed else sdk_binaries(directory)
    static = STATIC_RUN.is_set()
    required = gate.get("role") == "dead-code-duplicates"
    unselected = frozenset() if required else unselected_sections(command)
    if dropped := validate_fallow(
        path, provided, directory, static, failed, unselected
    ):
        print(
            f"Fallow: {dropped} CRAP findings from estimated coverage are left to the full check"
        )
    return dropped


def static_pass(path: Path, directory: Path, gate: Gate, command: list[str]) -> bool:
    """A static Fallow run that exited 1 only for CRAP findings from estimated coverage, with the rest of its report passing."""
    try:
        return checked_fallow(path, directory, gate, command, failed=True) > 0
    except (ValueError, OSError):
        return False


def without_coverage(gate: Gate, directory: Path) -> Gate:
    """A Fallow gate as one native Fallow command without its coverage option: its own command, or the Fallow command of its `bun run <script>` package script, with the words the gate adds, when that script is one command that the Fallow check reads, as Hard Eng runs its own Fallow for both. Fallow then reads a coverage file it finds or estimates coverage, which changes only the CRAP score."""
    from command_words import expanded

    words = gate["command"]
    if gate.get("report", {}).get("type") != "fallow":
        return gate
    if not native_fallow_command(words):
        script = words[:2] == ["bun", "run"]
        found = native_fallow_command(expanded(words, directory)) if script else None
        if found is None:
            return gate
        words = found
    command: list[str] = []
    skip = False
    for word in words:
        flag, value = split_option(word)
        if skip or flag == "--coverage":
            skip = not skip and value is None
            continue
        command.append(word)
    return {**gate, "command": command}


def preview_gate(gate: Gate, root: Path, directory: Path) -> Gate | None:
    """The one native command that runs a blocked Fallow gate without coverage; None when it needs coverage."""
    if gate.get("report", {}).get("type") != "fallow":
        return None
    preview = without_coverage(gate, directory)
    return None if names_coverage(preview["command"], root, directory) else preview


def run_preview(
    run: Callable[[Group, Gate], bool], group: Group, gate: Gate, tests: str
) -> None:
    """#1048: a Fallow gate that failed tests block runs once as one native command without coverage, judged as a static run, so its other findings show in the same round; the gate stays blocked, and `adopt` reads what was found."""
    from debt import BLOCKED
    from debt_blocked import preview_findings
    from gate_schedule import STATIC_RUN

    key = f"{group['path']}/{gate['name']}"
    BLOCKED[key] = (tests, None)
    named = KEPT.get("references", {}).get(("freshness base",))
    if not isinstance(named, tuple):
        return
    root = cast("tuple[Path, str]", named)[0]
    directory = root / group["path"]
    if (preview := preview_gate(gate, root, directory)) is None:
        return
    print(f"{gate['name']}: preview; coverage scores not checked", flush=True)
    report = directory / gate.get("report", {}).get("path", "")
    if report.is_file() and report.resolve().is_relative_to(directory.resolve()):
        report.unlink()
    STATIC_RUN.preview.on = True
    try:
        failed = run(group, {**preview, "name": f"{gate['name']}-preview"})
    finally:
        STATIC_RUN.preview.on = False
    BLOCKED[key] = (tests, preview_findings(report, directory, failed))


def invocation_coverage(invocation: list[str], root: Path, directory: Path) -> bool:
    if option(invocation, "--coverage") is not None:
        return True
    path = invocation_settings(invocation, root, directory)
    return path is not None and settings_coverage(root, path, frozenset())


def invocation_settings(
    invocation: list[str], root: Path, directory: Path
) -> Path | None:
    """The settings file that this Fallow command reads, when it is there."""
    named = named_config(invocation)
    path = directory / named if named else loaded_settings(root, directory)
    return path if path is not None and path.is_file() else None


def loaded_settings(root: Path, directory: Path) -> Path | None:
    """The settings file Fallow loads: the first name, in its order, in the nearest folder up to the root."""
    top = root.resolve()
    for folder in (directory.resolve(), *directory.resolve().parents):
        found = next(
            (folder / n for n in SETTINGS_FILES if (folder / n).is_file()), None
        )
        if found or folder == top or not folder.is_relative_to(top):
            return found
    return None


def settings_coverage(root: Path, path: Path, seen: frozenset[Path]) -> bool:
    """Settings that name coverage, or extend a file that does or that cannot be read here."""
    named = settings_values(root, path, seen)
    return named is None or bool(named)


def settings_values(root: Path, path: Path, seen: frozenset[Path]) -> set[str] | None:
    """The coverage files that these settings name, else those of the files they extend; None when one cannot be read here."""
    path = path.resolve()
    if path in seen:
        return set()
    if not path.is_file() or not path.is_relative_to(root.resolve()):
        return None
    config = read_settings(path.name, path.read_text(errors="replace"))
    healths = tables(config.get("health"))
    if named := {str(h["coverage"]) for h in healths if h.get("coverage")}:
        return named
    name = path.relative_to(root.resolve()).as_posix()
    for extended in extended_names(config):
        target = extended_target(root, name, extended)
        if not isinstance(target, Path):
            return None
        more = settings_values(root, target, seen | {path})
        if more is None:
            return None
        named |= more
    return named


def package_parts(spec: str) -> tuple[str, str]:
    """The package name and the file inside it that an `npm:` name asks for."""
    parts = spec.split("/", 2 if spec.startswith("@") else 1)
    size = 2 if spec.startswith("@") else 1
    return "/".join(parts[:size]), "/".join(parts[size:])


def workspace_package(root: Path, package: str) -> Path | None:
    listing = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listed = subprocess.run(
        [*GIT_LISTING, *listing, *left_out()],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    for name in listed.split("\0"):
        if name.endswith("package.json") and PurePosixPath(name).name == "package.json":
            try:
                found = json.loads((root / name).read_text())
            except (OSError, ValueError):
                continue
            if isinstance(found, dict) and found.get("name") == package:
                return (root / name).parent
    return None


def npm_config(root: Path, name: str, spec: str) -> Path | None:
    """The config file that Fallow loads for `npm:<spec>`, from node_modules above the extending file or from a workspace package."""
    package, inner = package_parts(spec)
    here = (root / name).parent.resolve()
    folders = [
        folder / "node_modules" / package
        for folder in (here, *here.parents)
        if folder == root.resolve() or root.resolve() in folder.parents
    ]
    folder = next((f for f in folders if f.is_dir()), None) or workspace_package(
        root, package
    )
    if folder is None:
        return None
    if inner:
        return next(
            (c for c in (folder / inner, folder / (inner + ".json")) if c.is_file()),
            None,
        )
    try:
        main = json.loads((folder / "package.json").read_text()).get("main")
    except (OSError, ValueError, AttributeError):
        main = None
    names = [main] if isinstance(main, str) else []
    names += [".fallowrc.json", ".fallowrc.jsonc", "fallow.json", "index.json"]
    return next((folder / n for n in names if (folder / n).is_file()), None)


def extended_target(root: Path, name: str, extended: str) -> Path | str | None:
    """The file an `extends` entry names, a refusal text, or None when it cannot be read here."""
    if "://" in extended:
        return "extends a remote file, which no check can read"
    if extended.startswith("npm:"):
        return npm_config(root, name, extended.removeprefix("npm:"))
    return ((root / name).parent / extended).resolve()


def file_hits(root: Path, name: str, text: str, seen: frozenset[Path]) -> list[str]:
    config = read_settings(name, text)
    found = own_hits(name, text, config)
    for extended in extended_names(config):
        target = extended_target(root, name, extended)
        if isinstance(target, str):
            found.append(f"{name}:1 {target}")
        elif target is None:
            continue
        elif not target.resolve().is_relative_to(root.resolve()):
            found.append(f"{name}:1 extends a file outside the repository")
        elif target.is_file() and target not in seen:
            relative = target.resolve().relative_to(root.resolve()).as_posix()
            found += file_hits(
                root, relative, target.read_text(errors="replace"), seen | {target}
            )
    return found


def settings_switch_offs(root: Path, name: str, text: str) -> list[str]:
    """One hit for each key line that raises a limit, skips files or lowers a complexity rule, in the file and in every file it extends."""
    return file_hits(root, name, text, frozenset({(root / name).resolve()}))


def named_config_hits(directory: Path, path: str) -> list[str]:
    """The hits of a config file that a gate command names."""
    target = (directory / path).resolve()
    if not target.is_file() or not target.is_relative_to(directory.resolve()):
        return (
            [
                f"{path}:1 {'is outside the repository' if target.is_file() else 'is not a file'}"
            ]
            if target.is_file()
            else []
        )
    relative = target.relative_to(directory.resolve()).as_posix()
    return file_hits(
        directory, relative, target.read_text(errors="replace"), frozenset({target})
    )
