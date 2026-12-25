"""Judge the settings that Ruff, Fallow and Dart Decimate print for each gate, so no spelling of a setting can hide a narrowed rule set."""

import shutil
import subprocess
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path

from command_words import direct, launch
from decimate_resolved import LIMITS, decimate_hits, option_hits, scanned_folder
from decimate_resolved import default_config as decimate_defaults
from dependency_graph import nested_package_patterns
from fallow_report import (
    HEALTH_LIMITS,
    named_config,
    native_fallow_command,
    native_scanner_command,
    option,
)
from fallow_resolved import Proof, default_config, fallow_hits
from gate_config import Gate, Group
from project_files import keep
from project_setup import package_script_invocation
from ruff_settings import option_words
from ruff_table import parse, ruff_hits
from scope_check import (
    RUFF_SUFFIXES,
    governing_samples,
    left_out,
    nested_configs,
    refusal,
    requires_python_of,
)
from tool_setup import command_uv_env, managed_command


def ruff_probe(
    prefix: list[str], arguments: list[str], directory: Path, timeout: float
) -> subprocess.CompletedProcess[str]:
    command = [*prefix, *arguments]
    environment = command_uv_env(prefix, directory=directory)
    done = subprocess.run(
        command,
        cwd=directory,
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if done.returncode and environment and "UV_TOOL_DIR" in environment:
        from sandbox_uv_cache import cache_failure_note

        if note := cache_failure_note(command, directory, environment, done.stderr):
            raise ValueError(done.stderr.strip() + note)
    return done


def printed(
    prefix: list[str], arguments: list[str], directory: Path, timeout: float
) -> str:
    done = ruff_probe(
        prefix, ["check", "--show-settings", *arguments], directory, timeout
    )
    if done.returncode:
        raise ValueError(
            f"HE-NO-SWITCH-OFF: ruff could not print its settings for this gate: {done.stderr.strip()}"
        )
    return done.stdout


def shown(
    prefix: list[str], arguments: list[str], directory: Path, timeout: float
) -> set[str]:
    """The files that ruff checks for this gate, relative to the gate folder."""
    done = ruff_probe(prefix, ["check", "--show-files", *arguments], directory, timeout)
    if done.returncode:
        raise ValueError(
            f"HE-NO-SWITCH-OFF: ruff could not list the files of this gate: {done.stderr.strip()}"
        )
    base = directory.resolve()
    return {
        Path(line).resolve().relative_to(base).as_posix()
        for line in done.stdout.splitlines()
        if line.strip() and Path(line).resolve().is_relative_to(base)
    }


Task = Callable[[], list[str]]


_DEFAULTS_LOCK = threading.Lock()


def _binary_cache_key(tool: str) -> tuple[str, ...] | None:
    found = shutil.which(tool)
    if not found:
        return None
    try:
        resolved = Path(found).resolve()
        return (
            "resolved_defaults",
            tool,
            str(resolved),
            str(resolved.stat().st_mtime_ns),
        )
    except OSError:
        return None


def _cached_defaults(
    tool: str, loader: Callable[[float], dict[str, object]], timeout: float
) -> dict[str, object]:
    key = _binary_cache_key(tool)
    if key is None:
        return loader(timeout)
    with _DEFAULTS_LOCK:
        return keep("freshness", key, lambda: loader(timeout))


class Defaults:
    """Each tool's own default settings, printed once and shared by every gate that needs them."""

    def __init__(self, pool: ThreadPoolExecutor, root: Path, timeout: float) -> None:
        self.pool, self.root, self.timeout = pool, root, timeout
        self.ruff_runs: dict[tuple[tuple[str, ...], bool], Future[str]] = {}
        self.fallow_run: Future[dict[str, object]] | None = None
        self.decimate_run: Future[dict[str, object]] | None = None

    def ruff(self, prefix: tuple[str, ...], role: object = None) -> Future[str]:
        """Ruff's own settings: its defaults, or for an annotations gate the template rule set."""
        key = (prefix, role == "annotations")
        if key not in self.ruff_runs:
            chosen = ["--select", ANNOTATION_SET, *ANNOTATION_CONFIG] if key[1] else []
            self.ruff_runs[key] = self.pool.submit(
                printed,
                list(prefix),
                ["--isolated", *chosen],
                self.root,
                self.timeout,
            )
        return self.ruff_runs[key]

    def decimate(self) -> Future[dict[str, object]]:
        if self.decimate_run is None:
            self.decimate_run = self.pool.submit(
                _cached_defaults, "dart-decimate", decimate_defaults, self.timeout
            )
        return self.decimate_run

    def fallow(self) -> Future[dict[str, object]]:
        if self.fallow_run is None:
            self.fallow_run = self.pool.submit(
                _cached_defaults, "fallow", default_config, self.timeout
            )
        return self.fallow_run


Scope = tuple[Path, list[Group], Group, Gate]
Judged = tuple[Path, Gate, list[str], str]
LIMIT_ROLES = {"lint", "complexity"}
LIMIT_LINES = ("limit lines",)
LIMIT_RUN = ("Ready", None, None)


ANNOTATION_SET = "ANN,TID251,RUF017,ASYNC210"
ANNOTATION_CONFIG = [
    "--config",
    'lint.flake8-tidy-imports.banned-api = {"typing.Any" = {msg = "Use a precise type instead of Any"}, "typing_extensions.Any" = {msg = "Use a precise type instead of Any"}}',
]


def group_roots(root: Path, every: list[Group]) -> frozenset[Path]:
    return frozenset((root / group["path"]).resolve() for group in every)


def ruff_roots(root: Path, every: list[Group]) -> frozenset[Path]:
    """The group roots that run Ruff: a ruff config in any other folder is read by the gate above it, whatever language owns the folder."""

    def runs_ruff(group: Group) -> bool:
        for gate in group["checks"]:
            try:
                found = direct(gate["command"], root / group["path"])
            except ValueError:
                continue
            if found and found[0] == "ruff":
                return True
        return False

    return frozenset(
        (root / group["path"]).resolve() for group in every if runs_ruff(group)
    )


def ruff_tasks(
    scope: Scope,
    defaults: Defaults,
    timeout: float,
    record: list[Judged] | None = None,
) -> list[Task]:
    root, every, group, gate = scope
    directory = root / group["path"]
    found = launch(gate["command"], directory)
    if not found or found[1][0] != "ruff" or found[1][1:2] != ["check"]:
        return []
    launcher, judged = found
    command = managed_command([*launcher, *judged[1:]], directory)
    count = len(judged) - 1
    prefix = command[: len(command) - count]
    arguments = command[len(command) - count :]
    children = nested_package_patterns(group, every, gate.get("role", ""))
    roots = ruff_roots(root, every)
    tasks = [
        partial(
            ruff_gate_hits,
            (tuple(prefix), arguments[1:], directory, gate, timeout),
            (children, roots),
            defaults.ruff(tuple(prefix), gate.get("role")),
            record if record is not None and gate.get("role") in LIMIT_ROLES else None,
        )
    ]
    if launcher[:2] == ["uv", "run"]:
        tasks.append(partial(own_binary_hits, launcher[:-1], directory, gate, timeout))
        tasks.append(partial(lock_source_hits, directory, gate))
    return tasks


OWN_BINARY = """import importlib.metadata as metadata, os, shutil, sys
tool = sys.argv[1]
found = shutil.which(tool)
try:
    owned = {os.path.realpath(f.locate()) for f in metadata.distribution(tool).files or []}
except metadata.PackageNotFoundError:
    owned = set()
print("ok" if found and os.path.realpath(found) in owned else "foreign")
"""


def lock_source_hits(directory: Path, gate: Gate) -> list[str]:
    """The `ruff` package of uv.lock must come from the public index: a path, directory, editable or git source is a local package that can carry any file."""
    import tomllib

    for folder in [directory.resolve(), *directory.resolve().parents]:
        lock = folder / "uv.lock"
        if lock.is_file():
            try:
                packages = tomllib.loads(lock.read_text()).get("package", [])
            except tomllib.TOMLDecodeError:
                break
            sources = [
                package.get("source", {})
                for package in packages
                if package.get("name") == "ruff"
            ]
            if sources and all(
                source.get("registry") == "https://pypi.org/simple"
                for source in sources
            ):
                return []
            break
        if (folder / ".git").exists():
            break
    return [
        f"gate {gate['name']}: the ruff that `uv run` starts must come from the public index `https://pypi.org/simple` in uv.lock, not from a path, directory, editable, git or other index source: use the published ruff package or run `uvx ruff@<pin>`"
    ]


def own_binary_hits(
    prefix: list[str], directory: Path, gate: Gate, timeout: float
) -> list[str]:
    """`uv run` runs the file the project environment holds under the tool's name: it must be a file that the ruff package installed, not a workspace member's script or a copy."""
    done = ruff_probe(prefix, ["python", "-c", OWN_BINARY, "ruff"], directory, timeout)
    if done.stdout.strip() == "ok":
        return []
    return [
        f"gate {gate['name']}: the `ruff` that `{' '.join(prefix)}` runs is not installed by the ruff package: remove the script or file that takes its name, or run `uvx ruff@<pin>`"
    ]


def ruff_gate_hits(
    run: tuple[tuple[str, ...], list[str], Path, Gate, float],
    scope: tuple[frozenset[str], frozenset[Path]],
    baseline: Future[str],
    record: list[Judged] | None = None,
) -> list[str]:
    children, roots = scope
    prefix, arguments, directory, gate, timeout = run
    checked = shown(list(prefix), arguments, directory, timeout)
    options = option_words(arguments)
    hits: list[str] = []
    for sample in governing_samples(directory, checked) or [None]:
        settings = printed(
            list(prefix), [*options, *([sample] if sample else [])], directory, timeout
        )
        if record is not None:
            record.append((directory, gate, arguments, settings))
        hits += [
            hit
            for hit in ruff_hits(
                settings,
                baseline.result(),
                gate.get("role"),
                requires_python_of(directory, sample),
            )
            if hit not in hits
        ]
    left = left_out(directory, RUFF_SUFFIXES, checked, children)
    nested = nested_configs(directory, "ruff", roots)
    return [
        f"gate {gate['name']}: {hit}"
        for hit in [
            *hits,
            *refusal(left, None if "." in arguments else gate.get("role")),
            *nested,
        ]
    ]


def coverage_reports(groups: list[Group]) -> list[str]:
    """The coverage reports that the tests gates of these groups write."""
    return [
        gate["report"]["coverage"]
        for group in groups
        for gate in group["checks"]
        if gate.get("role") == "tests" and gate.get("report", {}).get("coverage")
    ]


def fallow_tasks(
    scope: Scope,
    defaults: Defaults,
    timeout: float,
) -> list[Task]:
    root, every, group, gate = scope
    directory = root / group["path"]
    invocation = fallow_invocation(gate["command"], directory)
    if invocation is None:
        return []
    children = nested_package_patterns(group, every, gate.get("role", ""))
    configured = [
        other
        for other in every
        if (other["path"], other.get("language"))
        == (group["path"], group.get("language"))
    ]
    proof = (
        coverage_reports([group]),
        option(invocation, "--coverage"),
        coverage_reports(configured or [group]),
    )
    return [
        partial(
            fallow_gate_hits,
            (directory, named_config(invocation), children, gate, timeout, proof),
            group_roots(root, every),
            defaults.fallow(),
        )
    ]


def fallow_invocation(command: list[str], directory: Path) -> list[str] | None:
    found = launch(command, directory)
    return native_fallow_command(found[1]) if found else None


def fallow_gate_hits(
    run: tuple[
        Path,
        str | None,
        frozenset[str],
        Gate,
        float,
        Proof,
    ],
    roots: frozenset[Path],
    defaults: Future[dict[str, object]],
) -> list[str]:
    directory, config, children, gate, timeout, proof = run
    hits = fallow_hits(directory, config, children, defaults.result(), timeout, proof)
    return [
        f"gate {gate['name']} ({directory.name}): {hit}"
        for hit in [*hits, *nested_configs(directory, "fallow", roots)]
    ]


def decimate_tasks(
    scope: Scope,
    defaults: Defaults,
    timeout: float,
) -> list[Task]:
    root, every, group, gate = scope
    command = scan_command(root / group["path"], gate)
    scan = group.get("language") == "dart" and gate.get("role") in SCAN_ROLES
    kind = decimate_kind(command, gate.get("role"))
    if kind == "unreadable":
        return [partial(named_hits, gate, [unreadable_hit(command)])] if scan else []
    if kind == "subcommand":
        return [partial(named_hits, gate, [subcommand_hit(command)])] if scan else []
    tasks: list[Task] = []
    if hits := option_hits(command, gate.get("role", "")):
        tasks.append(partial(named_hits, gate, hits))
    if kind == "folder":
        tasks.append(partial(other_folder_hits, gate, scanned_folder(command)))
    elif kind == "judged":
        children = nested_package_patterns(group, every, gate.get("role", ""))
        run = (
            root / group["path"],
            option(command, "--config"),
            children,
            gate,
            timeout,
        )
        tasks.append(partial(decimate_gate_hits, run, defaults.decimate()))
    return tasks


def decimate_kind(command: list[str], role: object) -> str:
    if command[:1] != ["dart-decimate"]:
        return "unreadable"
    if command[:2] != ["dart-decimate", "check"]:
        return "subcommand"
    if scanned_folder(command) != ".":
        return "folder"
    return "judged" if role == "dead-code-duplicates" else "other"


def scan_command(directory: Path, gate: Gate) -> list[str]:
    """The command the runner starts for a gate: a package script and a launcher such as `bun x` resolved."""
    try:
        arguments, _ = package_script_invocation(gate["command"], directory)
    except (ValueError, TypeError, OSError):
        arguments = gate["command"]
    return native_scanner_command(arguments) or gate["command"]


SCAN_ROLES = {"dead-code-duplicates", "boundaries"}


def unreadable_hit(command: list[str]) -> str:
    return f"the Dart scan runs `{' '.join(command)}`, not one `dart-decimate` command that Hard Eng can judge: run `dart-decimate check .` directly or through `bun x`"


def subcommand_hit(command: list[str]) -> str:
    return f"Dart Decimate subcommand {command[1:2] and command[1]} is a scan that is not judged: run `dart-decimate check` on a scan gate"


def named_hits(gate: Gate, hits: list[str]) -> list[str]:
    return [f"gate {gate['name']}: {hit}" for hit in hits]


def other_folder_hits(gate: Gate, folder: str) -> list[str]:
    return [
        f"gate {gate['name']}: Dart Decimate scans `{folder}`, not the gate folder, and reads the settings of that folder: scan `.` and give the folder its own gate group"
    ]


def decimate_gate_hits(
    run: tuple[Path, str | None, frozenset[str], Gate, float],
    defaults: Future[dict[str, object]],
) -> list[str]:
    directory, config, children, gate, timeout = run
    hits = decimate_hits(directory, config, children, defaults.result(), timeout)
    return [f"gate {gate['name']} ({directory.name}): {hit}" for hit in hits]


def run_task(task: Task) -> list[str]:
    return task()


def validate_resolved(
    root: Path,
    groups: list[Group],
    timeout: float,
    every: list[Group] | None = None,
    only: Gate | None = None,
    defer_gate_judges: bool = False,
    asked: tuple[object, ...] = (),
) -> None:
    """Run in the full check after the tools are installed; the Stop hook never runs it. `groups` are judged, `every` names all groups, so a parent knows its children."""
    every = groups if every is None else every
    if only is None:
        from python_setup import unread_dot_files_line

        if line := unread_dot_files_line(root, groups, every):
            print(line)
    defer = defer_gate_judges and only is None
    record: list[Judged] | None = [] if asked == LIMIT_RUN else None
    with ThreadPoolExecutor(max_workers=8) as pool:
        defaults = Defaults(pool, root, timeout)
        tasks = [
            task
            for group in groups
            for gate in group["checks"]
            if only is None or gate is only
            for task in (
                *ruff_tasks((root, every, group, gate), defaults, timeout, record),
                *(
                    ()
                    if defer
                    else fallow_tasks((root, every, group, gate), defaults, timeout)
                ),
                *(
                    ()
                    if defer
                    else decimate_tasks((root, every, group, gate), defaults, timeout)
                ),
            )
        ]
        refused = [hit for found in pool.map(run_task, tasks) for hit in found]
    if refused:
        raise ValueError(
            "HE-NO-SWITCH-OFF: The settings that Ruff, Fallow and Dart Decimate print switch a check off, raise a limit or drop files:\n"
            + "\n".join(f"  {line}" for line in dict.fromkeys(refused))
        )
    if record is not None and (lines := limit_lines(root, groups, record)):
        keep("references", LIMIT_LINES, lambda: lines)


def judge_before_run(
    root: Path, group: Group, gate: Gate, groups: list[Group] | None, timeout: float
) -> None:
    """Judge Fallow and Dart Decimate settings right before the gate starts, so a script that ran earlier in the check cannot change them."""
    try:
        fallow = fallow_invocation(gate["command"], root / group["path"])
    except ValueError:
        fallow = None
    scanner = scan_command(root / group["path"], gate)
    scan = group.get("language") == "dart" and gate.get("role") in SCAN_ROLES
    if fallow is not None or scan or scanner[:1] == ["dart-decimate"]:
        validate_resolved(root, [group], timeout, groups, gate)


RUFF_LIMITS = (
    ("lint.mccabe.max-complexity", "linter.mccabe.max_complexity", "C901"),
    ("lint.pylint.max-branches", "linter.pylint.max_branches", "PLR0912"),
    ("lint.pylint.max-statements", "linter.pylint.max_statements", "PLR0915"),
)


def selects(arguments: list[str], code: str) -> bool:
    for index, word in enumerate(arguments):
        flag, equals, value = word.partition("=")
        chosen = value if equals else "".join(arguments[index + 1 : index + 2])
        if flag in {"--select", "--extend-select"} and any(
            name == "ALL" or (name and code.startswith(name))
            for name in chosen.split(",")
        ):
            return True
    return False


def ruff_values(arguments: list[str], settings: str) -> tuple[str, ...]:
    found = parse(settings)
    return tuple(
        f"{name} {found[key][0]}"
        for name, key, code in RUFF_LIMITS
        if found.get(key) and selects(arguments, code)
    )


def ruff_lines(root: Path, groups: list[Group], record: list[Judged]) -> list[str]:
    found = [
        (group, gate, values)
        for group in groups
        for gate in group["checks"]
        for directory, owner, arguments, settings in record
        if owner is gate
        and directory == root / group["path"]
        and (values := ruff_values(arguments, settings))
    ]
    owners = {(id(group), id(gate)): (group, gate) for group, gate, _ in found}
    labels = Counter(label(group, gate) for group, gate in owners.values())
    sets: dict[tuple[str, ...], list[str]] = {}
    for group, gate, values in found:
        name = label(group, gate, groups if labels[label(group, gate)] > 1 else None)
        names = sets.setdefault(values, [])
        names += [] if name in names else [name]
    named = len(sets) > 1
    return [
        f"Hard Eng limits, Ruff: {', '.join(values)}"
        + (f" (gates: {', '.join(sorted(names))})." if named else ".")
        for values, names in sets.items()
    ]


def label(group: Group, gate: Gate, groups: list[Group] | None = None) -> str:
    from process_group import gate_selector

    plain = f"{group['path']}/{gate['name']}"
    qualifier = gate_selector(group, gate, groups).removesuffix(plain)
    return f"{gate['name']} ({qualifier}{group['path']})"


def judged_fallow(gate: Gate, directory: Path) -> bool:
    try:
        return fallow_invocation(gate["command"], directory) is not None
    except ValueError:
        return False


def kind_lines(root: Path, groups: list[Group]) -> list[str]:
    from fallow_table import HEALTH_KEYS

    gates = [
        (root / group["path"], gate) for group in groups for gate in group["checks"]
    ]
    health = ", ".join(
        f"{name} {HEALTH_LIMITS[key]}" for name, key in HEALTH_KEYS.items()
    )
    decimate = ", ".join(f"{name} {value}" for name, value in LIMITS.items())
    lines = {
        f"Hard Eng limits, Fallow health: {health}. A CRAP score equal to health.maxCrap fails.": any(
            judged_fallow(gate, directory) for directory, gate in gates
        ),
        f"Hard Eng limits, Decimate: {decimate}. A CRAP score equal to health.max_crap fails.": any(
            decimate_kind(scan_command(directory, gate), gate.get("role")) == "judged"
            for directory, gate in gates
        ),
    }
    return [line for line, judged in lines.items() if judged]


def limit_lines(root: Path, groups: list[Group], record: list[Judged]) -> list[str]:
    return [*ruff_lines(root, groups, record), *kind_lines(root, groups)]
