"""Check that the updated hooks accept the project's gates file, and skip freshness on the update branch."""

import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from gate_config import (
    DEBT_FILE,
    LANGUAGES,
    LOCKFILES,
    Gate,
    Group,
    changed_files,
    config_groups,
    parse_config,
)
from project_files import keeping

if TYPE_CHECKING:
    from collections.abc import Callable

    from gate_config import GateConfig

GATE_CHECK = """import sys
sys.path.insert(0, sys.argv[1])
from gate_config import parse_config
from gitleaks_scan import validate_current_files_gate
config = parse_config(sys.stdin.read())
gates = config['shared'] + [gate for group in config['packages'] for gate in group['checks']]
for gate in gates:
    validate_current_files_gate(gate.get('role'), gate['command'])
"""
PIN_FILE = ".hooks/tool_setup.py"
BIOME_SCHEMA = "https://biomejs.dev/schemas/"
BYTE_PLAN = "HARD_ENG_BYTE_PLAN"
BIOME_CONFIGS = ("biome.json", "biome.jsonc")


def validate_gates(root: Path, source: Path, changes: dict[str, str | None]) -> None:
    """Upstream CI proved the hooks; pre-push and CI run the project's gates on the commit."""
    name = "hard-eng.gates.json"
    result = subprocess.run(
        [sys.executable, "-I", "-c", GATE_CHECK, str(source / ".hooks")],
        input=changes.get(name) or (root / name).read_text(),
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if result.returncode:
        sys.stderr.write(result.stderr)
        reason = (result.stderr.strip().splitlines() or [f"exit {result.returncode}"])[
            -1
        ]
        raise ValueError(f"the updated hooks reject {name}: {reason}")


def without_freshness_for_update(
    root: Path, base: str, groups: list[Group]
) -> list[Group]:
    """The Hard Eng update branch, judged from the default branch as CI does, skips freshness."""
    from plans import default_branch_point
    from update import installed_update_paths, is_sibling_workflow

    point = default_branch_point(root)
    judged = base
    installed = installed_update_paths(root, base)
    if not installed and point is not None and point != base:
        judged = point
        installed = installed_update_paths(root, point)
    if not installed:
        return groups
    names = changed_files(root, judged)
    if names is None:
        return groups
    extra = names - installed
    manifests = set(LANGUAGES) | {name for v in LOCKFILES.values() for name in v}
    if any(Path(name).name in manifests for name in extra):
        return groups
    if any(is_sibling_workflow(name) for name in extra):
        from ci_mise_cache import is_caller_workflow

        if any(is_caller_workflow(root, judged, name) for name in extra):
            return groups
    print("Hard Eng update matches its verified release; skipping freshness.")
    return [
        {**x, "checks": [g for g in x["checks"] if g.get("role") != "freshness"]}
        for x in groups
    ]


DART_ANALYZERS = (
    ("dart", "analyze"),
    ("flutter", "analyze"),
    ("dart", "run", "custom_lint"),
    ("flutter", "pub", "run", "custom_lint"),
)
SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
WRAPPERS = frozenset({"env", "exec", "command", "fvm", "time"})


def pins(text: str | None) -> dict[str, str]:
    """The tool pins of a `tool_setup.py` text, read without running it."""
    import ast

    for node in ast.parse(text or "").body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "TOOL_VERSIONS"
            and node.value is not None
        ):
            return ast.literal_eval(node.value)
    return {}


def biome_pin_move(before: str | None, after: str | None) -> str | None:
    old = pins(before).get("biome")
    new = pins(after).get("biome")
    return new if old and new != old else None


def formatter_pin_changed(root: Path, base: str, names: set[str]) -> bool:
    from project_files import git_file

    return PIN_FILE in names and bool(
        biome_pin_move(git_file(root, base, PIN_FILE), git_file(root, "HEAD", PIN_FILE))
    )


def biome_schema(text: str, name: str) -> str:
    from untrusted_input import jsonc_config

    schema = jsonc_config(name, text).get("$schema")
    if (
        isinstance(schema, str)
        and schema.startswith(BIOME_SCHEMA)
        and schema[len(BIOME_SCHEMA) :][:1].isdigit()
    ):
        return schema
    return ""


def biome_command(command: list[str], directory: Path) -> tuple[list[str], Path]:
    from command_words import after_launcher, tool_name
    from project_setup import package_script_invocation

    if script := _shell_script(command):
        from command_guard import shell_segments

        try:
            parts = shell_segments(script)
        except ValueError:
            return [], directory
        for part in parts:
            found, home = biome_command(part, directory)
            if found:
                return found, home
    rest = after_biome_env(command)
    if rest and rest[0] in {"bun", "bunx"}:
        try:
            rest, directory = package_script_invocation(rest, directory)
        except (OSError, TypeError, ValueError):
            return [], directory
        if rest[0] not in {"bun", "bunx"}:
            return biome_command(rest, directory)
        rest = after_launcher(rest)
    if rest and tool_name(rest[0]) == "biome":
        from gitleaks_scan import validate_config_variables

        validate_config_variables(command)
        return rest, directory
    return [], directory


def after_biome_env(command: list[str]) -> list[str]:
    if command[:1] != ["env"]:
        return command
    words = iter(command[1:])
    for first in words:
        if first in {"-u", "--unset"}:
            next(words, "")
        elif not first.startswith("-") and "=" not in first:
            return [first, *words]
    return []


type BiomeScopes = dict[tuple[Path, str, tuple[str, ...]], set[str]]

FORMAT_VALUE_OPTIONS = frozenset(
    {
        "--attribute-position",
        "--bracket-same-line",
        "--bracket-spacing",
        "--delimiter-spacing",
        "--expand",
        "--format-with-errors",
        "--indent-style",
        "--indent-width",
        "--line-ending",
        "--line-width",
        "--trailing-newline",
        "--use-editorconfig",
        "--jsx-quote-style",
        "--quote-properties",
        "--trailing-commas",
        "--semicolons",
        "--arrow-parentheses",
        "--formatter-enabled",
        "--config-path",
        "--reporter",
        "--reporter-file",
        "--since",
    }
)


def biome_arguments(words: list[str]) -> tuple[dict[str, str], list[str]]:
    options: dict[str, str] = {}
    paths: list[str] = []
    remaining = iter(words)
    for word in remaining:
        if word == "--":
            paths.extend(remaining)
            break
        if word.startswith("-"):
            flag, equal, value = word.partition("=")
            if not equal and (flag in FORMAT_VALUE_OPTIONS or "-formatter-" in flag):
                value = next(remaining, "")
            options[flag] = value
        else:
            paths.append(word)
    return options, paths


def configured_biome_scopes(
    root: Path, config: "GateConfig", files: set[str]
) -> tuple[BiomeScopes, set[str]]:
    from dependency_graph import biome_children

    scopes: BiomeScopes = {}
    configs: set[str] = set()
    groups = config_groups(config)
    for group in groups:
        for gate in group["checks"]:
            command, directory = biome_command(gate["command"], root / group["path"])
            if not command or not directory.is_relative_to(root):
                continue
            options, paths = biome_arguments(command[2:])
            chosen = biome_config_argument(
                root, directory, options.pop("--config-path", ""), files
            )
            if chosen:
                configs.add(chosen)
            if (
                command[1:2] in (["ci"], ["check"], ["format"])
                and options.get("--formatter-enabled") != "false"
            ):
                home = directory.relative_to(root)
                targets = (
                    [home / arg for arg in paths if arg != "."] if paths else [home]
                )
                flags = tuple(
                    f"{flag}={value}"
                    for flag, value in options.items()
                    if value
                    and (
                        "-formatter-" in flag
                        or flag
                        in FORMAT_VALUE_OPTIONS
                        - {
                            "--formatter-enabled",
                            "--reporter",
                            "--reporter-file",
                            "--since",
                        }
                    )
                )
                selected = scopes.setdefault((home, chosen, flags), set())
                selected.update(
                    name
                    for name in files
                    if Path(name).is_relative_to(home)
                    and any(Path(name).is_relative_to(path) for path in targets)
                )
                if "." in paths:
                    excluded = biome_children(root, group, gate, groups, groups)
                    selected.update(tracked_biome_sources(root, home, files, excluded))
    return scopes, configs


def tracked_biome_sources(
    root: Path, home: Path, files: set[str], excluded: tuple[Path, ...]
) -> set[str]:
    from project_setup import javascript_files

    names = sorted(
        str(Path(name).relative_to(home))
        for name in files
        if Path(name).is_relative_to(home)
    )
    return {
        str(home / name)
        for name in javascript_files(root / home, excluded, names=names)
    }


def biome_config_argument(
    root: Path, directory: Path, value: str, files: set[str]
) -> str:
    if not value:
        return ""
    location = (directory / value).resolve()
    if location.is_relative_to(root):
        name = location.relative_to(root)
        for choice in (name, *(name / file for file in BIOME_CONFIGS)):
            if str(choice) in files:
                return str(choice)
    raise ValueError(f"track the Biome config at {value!r} inside the shipping base")


def biome_installs(root: Path, configs: set[str], files: set[str]) -> set[Path]:
    from untrusted_input import jsonc_config

    installs: set[Path] = set()
    todo = set(configs)
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        seen.add(name)
        extends = jsonc_config(name, (root / name).read_text()).get("extends")
        for value in extends if isinstance(extends, list) else []:
            if not isinstance(value, str) or value == "//":
                continue
            local = (root / name).parent.joinpath(value).resolve()
            if (
                local.is_relative_to(root)
                and (target := str(local.relative_to(root))) in files
            ):
                if target not in seen:
                    todo.add(target)
            elif value.startswith((".", "/")) or local.exists():
                raise ValueError(
                    f"{name} extends {value}; track that configuration inside the shipping base"
                )
            else:
                home = Path(name).parent
                locked = next(
                    (
                        path
                        for path in (home, *home.parents)
                        if str(path / "bun.lock") in files
                    ),
                    None,
                )
                if locked is None:
                    raise ValueError(
                        f"commit the bun.lock that supplies {value} for {name}"
                    )
                installs.add(locked)
    return installs


def run_biome_update(
    root: Path,
    files: set[str],
    scopes: BiomeScopes,
    configs: set[str],
    version: str,
) -> None:
    from contextlib import redirect_stdout

    from tool_setup import package_spec, provision_batch

    for home in sorted(biome_installs(root, configs, files)):
        run_formatter(
            ["bun", "install", "--frozen-lockfile", "--ignore-scripts"], root / home
        )
    with redirect_stdout(sys.stderr):
        provision_batch([package_spec("biome")], 30)
    migrate_biome_configs(root, configs, version)
    format_biome_scopes(root, scopes)


def format_biome_scopes(
    root: Path,
    scopes: BiomeScopes,
    biome: str = "biome",
    limit: "Callable[[], float] | None" = None,
) -> None:
    import os
    from collections import Counter

    coverage = Counter(name for selected in scopes.values() for name in selected)
    overlaps = {name for name, count in coverage.items() if count > 1}
    verify: list[tuple[list[str], Path, str]] = []
    for (home, config, flags), selected in sorted(scopes.items()):
        if not selected:
            continue
        options = (
            [f"--config-path={os.path.relpath(root / config, root / home)}"]
            if config
            else []
        )
        paths = {
            name: f"./{os.path.relpath(root / name, root / home)}\0"
            for name in sorted(selected)
        }
        command = [*options, *flags, "--no-errors-on-unmatched", "--"]
        prefix = ["xargs", "-0", biome, "format"]
        run_formatter(
            [*prefix, "--write", *command],
            root / home,
            "".join(paths.values()),
            **({"timeout": limit()} if limit else {}),
        )
        if common := "".join(path for name, path in paths.items() if name in overlaps):
            verify.append(([*prefix, *command], root / home, common))
    for command, directory, paths in verify:
        run_formatter(
            command, directory, paths, **({"timeout": limit()} if limit else {})
        )


def migrate_biome_configs(root: Path, configs: set[str], version: str) -> None:
    ordered = sorted(configs, key=lambda name: (name.count("/"), name))
    before = {name: (root / name).read_text() for name in ordered}
    schema = f"{BIOME_SCHEMA}{version}/schema.json"
    for name in ordered:
        path = root / name
        old = biome_schema(path.read_text(), name)
        if old != schema and path.read_text() == before[name]:
            run_formatter(
                ["biome", "migrate", "--write", f"--config-path={path.name}"],
                path.parent,
            )
    for name, initial in before.items():
        migrated = (root / name).read_text()
        if biome_schema(initial, name) and biome_schema(migrated, name) != schema:
            raise ValueError(f"{name} still needs schema {schema}")
        if migrated != initial and biome_root_keys(migrated) > max(
            1, biome_root_keys(initial)
        ):
            raise ValueError(
                f"`biome migrate --write` added a duplicate root key in {name}. "
                f"Remove the redundant setting from {name} on the shipping base"
            )


def biome_root_keys(text: str) -> int:
    import json

    from json_layout import JSONC, TRAILING_COMMA

    stripped = JSONC.sub(lambda match: match[1] or "", text)
    pairs = json.loads(TRAILING_COMMA.sub(r"\1", stripped), object_pairs_hook=list)
    return sum(key == "root" for key, _ in pairs)


def run_formatter(
    command: list[str], directory: Path, paths: str | None = None, timeout: float = 30
) -> None:
    import os
    from shlex import join

    environment = os.environ.copy()
    environment.pop("BIOME_CONFIG_PATH", None)
    step = join(command if paths is None else command[2:])
    try:
        result = subprocess.run(
            command,
            cwd=directory,
            env=environment,
            input=paths,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"`{step}` failed: {error}") from error
    if result.returncode:
        reason = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"exit {result.returncode}"
        )
        raise ValueError(f"`{step}` failed: {reason}")


def plan_formatter_update(
    root: Path,
    previous: Path | None,
    changes: dict[str, str],
    config: "GateConfig",
    *,
    formatted: set[str] | None = None,
    legacy: bool = False,
    started: float | None = None,
) -> None:
    from hook_chain import SETUP_COMMAND
    from plan_limits import formatter_budget, formatter_deadline
    from update import maybe_installed, write_changes
    from update_runner import candidate_worktree, tree_entries

    if not (previous and PIN_FILE in changes and (previous / PIN_FILE).is_file()):
        return
    version = biome_pin_move((previous / PIN_FILE).read_text(), changes[PIN_FILE])
    if version is None:
        return
    tracked = tree_entries(root, ["git", "ls-tree", "-r", "HEAD"], 2, [])
    files = {
        name
        for name, (mode, _) in tracked.items()
        if mode in {"100644", "100755"}
        and name != DEBT_FILE
        and not maybe_installed(name)
    }
    tree = root
    try:
        with (
            formatter_budget(None if started is None else formatter_deadline(started)),
            candidate_worktree(root, "HEAD", hooks=False) as tree,
        ):
            tree = tree.resolve()
            linked = sorted(
                name
                for name, (mode, _) in tracked.items()
                if mode == "120000" and Path(name).name in BIOME_CONFIGS
            )
            if linked:
                raise ValueError(
                    f"track the Biome configuration as a regular file on the shipping base: {', '.join(linked)}"
                )
            scopes, configs = biome_scopes(tree, config, files)
            if not configs and not scopes:
                return
            seeded: dict[str, str | None] = {
                name: changes[name] for name in files & changes.keys()
            }
            write_changes(tree, seeded)
            if seeded:
                subprocess.run(
                    ["git", "--literal-pathspecs", "add", "--", *sorted(seeded)],
                    cwd=tree,
                    check=True,
                    timeout=30,
                )
            run_biome_update(tree, files, scopes, configs, version)
            edited = formatted_changes(tree, root, files, legacy)
            changes.update(edited)
            if formatted is not None:
                formatted.update(edited)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        reason = " ".join(str(error).replace(str(tree), ".").splitlines())
        raise ValueError(
            f"Biome {version} update stopped on the shipping base: {reason}. "
            f"Retry with `{SETUP_COMMAND}` from the project root."
        ) from error


def biome_scopes(
    root: Path, config: "GateConfig", files: set[str]
) -> tuple[BiomeScopes, set[str]]:
    from untrusted_input import jsonc_config

    scopes, explicit = configured_biome_scopes(root, config, files)
    configs = {name for name in files if Path(name).name in BIOME_CONFIGS}
    homes = {
        Path(name).parent: name for name in sorted(configs - explicit, reverse=True)
    }
    native = {
        home
        for home, name in homes.items()
        if homes.keys().isdisjoint(home.parents)
        or jsonc_config(name, (root / name).read_text()).get("root") is not False
    }
    deno = {
        Path(group["path"])
        for group in config["packages"]
        if group.get("language") == "deno"
    }
    for (home, _, _), selected in scopes.items():
        children = deno | {
            child for child in native if child != home and child.is_relative_to(home)
        }
        selected.difference_update(
            {name for name in selected if in_biome_folder(name, children)}
        )
    configured_homes = {home for home, _, _ in scopes}
    unclaimed = files - set().union(*scopes.values())
    for home in native - configured_homes:
        children = deno | {
            child for child in native if child != home and child.is_relative_to(home)
        }
        selected = tracked_biome_sources(
            root, home, unclaimed, tuple(root / path for path in children)
        )
        if selected:
            scopes[(home, "", ())] = selected
    return scopes, configs | explicit


def in_biome_folder(name: str, folders: set[Path]) -> bool:
    return any(Path(name).is_relative_to(folder) for folder in folders)


def formatted_changes(
    tree: Path, root: Path, files: set[str], legacy: bool
) -> dict[str, str]:
    from update import local_state

    listing = subprocess.check_output(
        ["git", "diff", "--name-only", "-z"], cwd=tree, text=True
    )
    edited = files.intersection(listing.split("\0"))
    if edited and (dirty := local_state(root, sorted(edited))):
        raise ValueError(
            f"would overwrite local changes: {', '.join(dirty)}. If a person or an agent made these edits, commit them on a separate branch, then go back with `git checkout -`. If nobody made them, a Git hook or a filter of the project makes them in each new checkout: change that hook or filter on the shipping base"
        )
    output = {name: (tree / name).read_bytes().decode("utf-8") for name in edited}
    if legacy:
        blocked = [
            name
            for name, content in output.items()
            if (root / name).read_text() == content
            and (root / name).read_bytes() != content.encode()
        ]
        if blocked:
            raise ValueError(
                f"the installed updater cannot commit line-ending-only edits; merge LF normalization for {', '.join(sorted(blocked))} into the shipping base"
            )
    return output


type BaseSetupPlan = tuple[dict[str, str | None], dict[str, tuple[str, str]]]


def base_plan(
    root: Path,
    base: str,
    sources: tuple[Path, Path],
    hooks_path: str | None = None,
) -> BaseSetupPlan:
    """What the release's setup writes when it updates the tree of the base commit."""
    import tempfile

    from gate_times import gate_budget
    from hook_chain import hooks_path_env, own_hooks_env
    from update import update_plan

    with tempfile.TemporaryDirectory(prefix="hard-eng-workflow-check-") as temporary:
        tree = Path(temporary) / "base"
        git = ["git", "-c", "core.hooksPath=/dev/null", "worktree"]
        subprocess.run(
            [*git, "add", "--quiet", "--detach", str(tree), base],
            cwd=root,
            stdout=sys.stderr,
            check=True,
            timeout=120,
        )
        try:
            env = hooks_path_env(hooks_path) if hooks_path else own_hooks_env(tree)
            formatted: set[str] = set()
            changes, links, _, _ = update_plan(
                tree,
                *sources,
                env,
                replace=True,
                chained=True,
                formatted=formatted,
                timeout=gate_budget(root),
            )
            return changes | links, staged_formatter_files(tree, changes, formatted)
        finally:
            subprocess.run(
                [*git, "remove", "--force", str(tree)],
                cwd=root,
                check=False,
                timeout=60,
            )


def committed_setup_files(
    root: Path, commit: str, names: set[str], planned: dict[str, str | None]
) -> set[str]:
    from local_ui_proof import blob_texts
    from update_drops import REGULAR_MODES
    from update_runner import tree_entries

    paths = sorted(names.intersection(planned))
    if not paths:
        return set()
    entries = tree_entries(
        root, ["git", "--literal-pathspecs", "ls-tree", commit], 2, paths
    )
    blobs = blob_texts(root, commit, paths)
    matched = set()
    for path in paths:
        expected = planned[path]
        if expected is None:
            if path not in entries:
                matched.add(path)
            continue
        modes = {"120000"} if path.startswith(".claude/skills/") else REGULAR_MODES
        if (
            entries.get(path, ("", ""))[0] in modes
            and blobs.get(path) == expected.encode()
        ):
            matched.add(path)
    return matched


def staged_formatter_files(
    tree: Path, changes: dict[str, str | None], formatted: set[str]
) -> dict[str, tuple[str, str]]:
    if not formatted:
        return {}
    from update import write_changes
    from update_runner import tree_entries

    names = sorted(formatted)
    write_changes(
        tree,
        {
            n: text
            for n, text in changes.items()
            if n in formatted or Path(n).name == ".gitattributes"
        },
    )
    git = ["git", "--literal-pathspecs"]
    subprocess.run(
        [*git, "add", "--force", "--", *names], cwd=tree, check=True, timeout=30
    )
    return tree_entries(tree, [*git, "ls-files", "--stage"], 1, names)


def gate_table(text: str | None) -> dict[str, tuple[str, Gate]]:
    if not text:
        return {}
    groups = config_groups(parse_config(text, require_impact_review=False))
    return {
        f"{group['path']}/{gate['name']}": (group["path"], gate)
        for group in groups
        for gate in group["checks"]
    }


def _matches_analyzer(words: list[str]) -> bool:
    from command_words import tool_name

    at = 0
    while at < len(words):
        word = words[at]
        if "=" in word and not word.startswith("-"):
            at += 1
            continue
        if tool_name(word) in WRAPPERS:
            at += 1
            while at < len(words) and words[at].startswith("-"):
                at += 1
            continue
        break
    if at >= len(words):
        return False
    exe = tool_name(words[at])
    if exe not in {"dart", "flutter"}:
        return False
    sub = [exe, *(w for w in words[at + 1 :] if not w.startswith("-"))]
    return any(tuple(sub[: len(pair)]) == pair for pair in DART_ANALYZERS)


def _shell_script(words: list[str]) -> str | None:
    from command_words import tool_name

    at = 0
    while at < len(words) and (
        ("=" in words[at] and not words[at].startswith("-"))
        or tool_name(words[at]) in WRAPPERS
    ):
        at += 1
    if at >= len(words) or tool_name(words[at]) not in SHELLS:
        return None
    for idx in range(at + 1, len(words) - 1):
        flag = words[idx]
        if flag == "--":
            return None
        if flag.startswith("-") and not flag.startswith("--") and "c" in flag[1:]:
            return words[idx + 1]
    return None


def _dart_analyze(gate: Gate) -> bool:
    words = gate["command"]
    if _matches_analyzer(words):
        return True
    if (script := _shell_script(words)) is None:
        return False
    from contextlib import suppress

    from command_guard import shell_segments
    from workflow_shell import logical_shell_lines

    for _, line, _ in logical_shell_lines(script):
        with suppress(ValueError):
            if any(_matches_analyzer(part) for part in shell_segments(line)):
                return True
    return False


def semgrep_verdict_files() -> set[str]:
    """The hook modules that `reports` names to judge a Semgrep report, its log and its findings."""
    import reports

    return {
        f".hooks/{table['semgrep'].__module__}.py"
        for table in (reports.SCANNERS, reports.FINDING_READERS, reports.SCANNER_LOGS)
    }


def changed(gate: Gate, moved: set[str], files: set[str], package: str = ".") -> bool:
    """The gate names a tool whose pin moved, also behind a launcher script, or a file or folder the release changed; a security gate also reads the folder of the Semgrep rules that `hot_paths.semgrep_options` adds and the hook modules that judge its report, and a Dart or Flutter analysis gate reads `analysis_options.yaml` at its package or any ancestor folder."""
    from command_words import tool_name
    from hot_paths import SEMGREP_FOLDER

    if {tool_name(word) for word in gate["command"]} & moved:
        return True
    pkg = PurePosixPath(package)
    options = {
        (folder / "analysis_options.yaml").as_posix() for folder in (pkg, *pkg.parents)
    }
    if options & files and _dart_analyze(gate):
        return True
    named = {part for word in gate["command"] for part in word.split("=")}
    if gate.get("role") == "security":
        named.add(SEMGREP_FOLDER)
        if any(name.startswith(".hooks/") for name in files):
            named |= semgrep_verdict_files()
    return any(
        name in named
        or any(f"{name}/".startswith(f"{word}/") for word in named - {"."})
        for name in files
    )


@keeping("manifests")
def changed_gate_keys(
    root: Path,
    base: str,
    written: set[str] | None = None,
    *,
    current_table: dict[str, tuple[str, Gate]] | None = None,
) -> set[str]:
    """The gates whose entry, tool pin or named configuration this release changed: only these may add recorded lines at an update. Given `written`, the names the release wrote in a change that also holds the project's own work, only those names count."""
    from command_words import scripted_tool
    from project_files import git_file, left_out

    entries = written is None or "hard-eng.gates.json" in written
    tools = written is None or PIN_FILE in written
    old = gate_table(git_file(root, base, "hard-eng.gates.json"))
    new = (
        gate_table((root / "hard-eng.gates.json").read_text())
        if current_table is None
        else current_table
    )
    before = pins(git_file(root, base, PIN_FILE) if tools else None)
    after = pins((root / PIN_FILE).read_text() if tools else None)
    moved = {
        tool
        for tool in before.keys() | after.keys()
        if before.get(tool) != after.get(tool)
    }
    files = written
    if files is None:
        listing = ["git", "diff", "--name-only", base, "--", *left_out()]
        files = set(subprocess.check_output(listing, cwd=root, text=True).splitlines())
    return {
        key
        for key, (package, gate) in new.items()
        if (entries and (old.get(key) or (None, None))[1] != gate)
        or changed(gate, moved, files, package)
        or (moved and scripted_tool(gate["command"], root / package) in moved)
        or ("biome" in moved and biome_command(gate["command"], root / package)[0])
    }
