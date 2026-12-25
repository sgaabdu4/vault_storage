"""A gate whose exact inputs already passed does not run again. The key names the command, the rules, the tool bytes, the environment and every input file; an input it cannot name means the gate runs. A pass is recorded; so are the clean files of a Semgrep run that failed only on time-outs."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from http.client import HTTPException
from pathlib import Path

from gate_config import Gate, Group, cached_role
from gate_times import PART_RUNS, gate_key, gate_store

FORMAT = 1
HOOKS = Path(__file__).resolve().parent
UV_INPUTS = frozenset({"pyproject.toml", "uv.lock", "uv.toml", ".python-version"})
REGISTRY = "https://semgrep.dev"
REGISTRY_PACK = re.compile(r"[prs]/[\w.-]+(?:/[\w.-]+)*")
SAFE_NAME = re.compile(r"[\w.@+=,~/-]+")
CONFIG_FLAGS = frozenset({"--config", "-c", "-f"})
JOB_FLAGS = frozenset({"--jobs", "-j"})
UNNAMED_SCOPE = ("--pro", "--project-root", "--baseline-commit")
MAX_EXCLUDE_BYTES = 200_000
MAX_AGE_SECONDS = 14 * 86400
KEPT_VERSIONS = 8
TIMES_PREFIX = "hard-eng-gate-times."
SITE = (
    "import sys, sysconfig; print(sysconfig.get_paths()['purelib']); print(sys.version)"
)
TOOL_IDENTITIES: dict[tuple[str, ...], str | None] = {}
VERDICTS: dict[Path, str] = {}
DECISION = threading.local()
UNNAMED = (
    OSError,
    ValueError,
    LookupError,
    TypeError,
    AttributeError,
    subprocess.SubprocessError,
    HTTPException,
)


@dataclass
class Cached:
    """What the cache decided for one gate run: skip it, or run `command`, record its result and name the timed-out files it may pass on a stored result."""

    key: str
    command: list[str]
    hit: bool
    record: Callable[[Path | None, bool], None] = field(
        default=lambda _report, _failed: None
    )
    reuse: Callable[[set[str]], set[str]] = field(default=lambda _names: set())


def digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


SEMGREP_IGNORES = (".semgrepignore", ".gitignore")


def file_digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def store(root: Path) -> Path:
    return gate_store(root)


def read_entry(path: Path, key: str) -> dict[str, object] | None:
    """The entry at `path` when it is whole and was written for `key`; None for a missing, corrupt or foreign one."""
    try:
        entry = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if (
        isinstance(entry, dict)
        and entry.get("format") == FORMAT
        and entry.get("key") == key
    ):
        return entry
    return None


def write_entry(path: Path, entry: dict[str, object]) -> None:
    """Replace the entry in one step, then remove entries older than the age limit."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, suffix=".partial")
        with os.fdopen(descriptor, "w") as handle:
            json.dump({"format": FORMAT, **entry}, handle)
        os.replace(temporary, path)
        oldest = time.time() - MAX_AGE_SECONDS
        for old in path.parent.iterdir():
            if not old.name.startswith(TIMES_PREFIX) and old.stat().st_mtime < oldest:
                old.unlink(missing_ok=True)
    except OSError:
        return


def verdict_code() -> str:
    """Every hook module, as any of them may judge a verdict: a pass under one Hard Eng release is never reused by another."""
    if HOOKS not in VERDICTS:
        found: list[tuple[str, str]] = []
        for name in sorted(os.listdir(HOOKS)):
            if name.endswith(".py"):
                with open(f"{HOOKS}/{name}", "rb") as code:
                    found.append((name, hashlib.sha256(code.read()).hexdigest()))
        VERDICTS[HOOKS] = digest(*found)
    return VERDICTS[HOOKS]


def file_entry(path: Path) -> tuple[str, int] | None:
    try:
        if path.is_symlink():
            reached = file_digest(path) if path.is_file() else None
            return digest("link", os.readlink(path), reached), 0
        if path.is_file():
            return file_digest(path), path.stat().st_size
    except OSError:
        pass
    return None


def environment_values(*prefixes: str) -> list[tuple[str, str]]:
    """The variables that a stored result depends on: those of its tools, by the start of their names."""
    return sorted(
        (name, value)
        for name, value in os.environ.items()
        if name.startswith(prefixes) and name != "UV_CACHE_DIR"
    )


def listed_files(
    directory: Path, names: list[str] | None = None
) -> tuple[dict[str, tuple[str, int]], bool]:
    """The content hash and size of every file that Git lists in the folder, and whether each listed name is a file or a link; a link counts by its target text and the bytes of the file it reaches."""
    from gate_config import listed_names
    from project_files import parallel_map

    def one(name: str) -> tuple[str, tuple[str, int] | None]:
        return name, file_entry(directory / name)

    found = parallel_map(one, listed_names(directory) if names is None else names)
    files = {name: entry for name, entry in found if entry is not None}
    return files, len(files) == len(found)


def plan(
    root: Path, group: Group, gate: Gate, command: list[str], directory: Path
) -> Cached | None:
    """The cache decision for a gate of a cached role; None when its inputs cannot be named."""
    from debt import load

    if load(root).get(f"{group['path']}/{gate['name']}") is not None:
        return None
    try:
        if gate.get("role") == "security":
            return semgrep_plan(root, group, command, directory)
        return freshness_plan(root, gate, command, directory)
    except UNNAMED:
        return None


def cached_command(
    root: Path,
    check: tuple[Group, Gate],
    command: list[str],
    paths: tuple[Path, Path | None],
    unshared: bool,
    started: float,
) -> list[str] | None:
    """The command to run, or None when a pass with these exact inputs is recorded; a miss leaves the record of its pass to the gate's final verdict. A related-only run or a shard is never cached; a recording reuses and keeps passes too, so a rerun of an update scan skips them."""
    group, gate = check
    directory, report = paths
    DECISION.hit, DECISION.record, DECISION.reuse = False, None, None
    DECISION.late = False
    if unshared or gate.get("part") or not cached_role(gate):
        return command
    cache = plan(root, group, gate, command, directory)
    if cache is None or not cache.hit:
        if cache is None:
            return command
        DECISION.record, DECISION.reuse = partial(cache.record, report), cache.reuse
        if len(cache.command) != len(command):
            PART_RUNS.add(gate_key(group, gate, None))
        return cache.command
    DECISION.hit = True
    print(
        f"PASS {gate['name']} (inputs unchanged since a passing run, cache key "
        f"{cache.key}; elapsed {time.monotonic() - started:.3f}s) @ {group['path']}",
        flush=True,
    )
    return None


def skipped() -> bool:
    """True once when this thread's gate run was skipped by a recorded pass; a decision belongs to the thread that runs its gate, as two gates may share a path and name."""
    hit = getattr(DECISION, "hit", False)
    DECISION.hit = False
    return hit


def settle(failed: bool) -> None:
    """Record the result of this thread's gate run when it passed, or failed only on named time-outs."""
    record = getattr(DECISION, "record", None)
    late = getattr(DECISION, "late", False)
    DECISION.record, DECISION.reuse, DECISION.late = None, None, False
    if record is not None and (not failed or late):
        record(failed)


def not_kept() -> None:
    """Keep this thread's gate pass out of the store: its verdict read the merge base, which the key does not hold."""
    DECISION.record = None


def failed_on_time_outs() -> None:
    """Mark this thread's gate run as failed only on named time-outs, which the report check finds after the exit code and the log passed."""
    DECISION.late = True


def reused(names: set[str]) -> set[str]:
    """The timed-out files of this thread's gate run that have a stored clean result for their bytes under its rules."""
    reuse = getattr(DECISION, "reuse", None)
    return reuse(names) if reuse is not None else set()


def registry_pack(name: str, version: str) -> bytes:
    """The bytes of a registry rule pack, asked for as Semgrep asks: its own URL and User-Agent."""
    import urllib.request

    import https_open

    base = os.environ.get("SEMGREP_URL", REGISTRY).rstrip("/")
    request = urllib.request.Request(
        f"{base}/c/{name}",
        headers={
            "User-Agent": f"Semgrep/{version} (command/scan)",
            "Accept": "application/json",
        },
    )
    with https_open.open_https(request, timeout=60) as response:
        return response.read()


def pack_rules(body: bytes) -> str:
    """The hash of a registry pack's rules list, which is all that Semgrep runs: the registry's cache serves one pack as YAML or as JSON with a count of missed rules."""
    try:
        pack = json.loads(body)
    except ValueError:
        import yaml

        try:
            pack = yaml.load(body, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        except yaml.YAMLError as error:
            raise ValueError("a registry pack that is neither JSON nor YAML") from error
    if not isinstance(pack, dict) or not isinstance(pack.get("rules"), list):
        raise TypeError("a registry pack without a rules list")
    text = json.dumps(pack["rules"], sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def environment_identity(site: Path, python: str) -> str | None:
    """A hash over the RECORD file of each installed package, which lists the hash of each of its files; a package that uv built here from source (`uv_build.json`) counts by name and version only, as each build gives other bytes; None when the folder has none."""
    packages = sorted(site.glob("*.dist-info"))
    if not packages:
        return None
    try:
        return digest(
            python,
            *(
                path.name
                if (path / "uv_build.json").is_file()
                else (path.name, file_digest(path / "RECORD"))
                for path in packages
            ),
        )
    except OSError:
        return None


def semgrep_tool(launcher: list[str], directory: Path) -> str | None:
    """The identity of the environment that `uvx <flags> semgrep@<pin>` runs, asked of the same uvx with the same flags and cache."""
    key = (*launcher, str(directory))
    if key not in TOOL_IDENTITIES:
        from gitleaks_scan import scan_environment
        from tool_setup import scanner_uv_env

        result = subprocess.run(
            [
                launcher[0],
                *launcher[1:-1],
                "--from",
                launcher[-1],
                "python",
                "-c",
                SITE,
            ],
            cwd=directory,
            env=scanner_uv_env(scan_environment()),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        lines = result.stdout.splitlines()
        TOOL_IDENTITIES[key] = (
            environment_identity(Path(lines[0]), lines[1])
            if not result.returncode and len(lines) >= 2
            else None
        )
    return TOOL_IDENTITIES[key]


def semgrep_launcher(command: list[str], start: int) -> list[str] | None:
    """The `uvx [--offline] semgrep@<pin>` part of a managed scan command."""
    head = command[: start - 1] if command[start - 1] == "scan" else command[:start]
    if head[:1] != ["uvx"] or not head[-1].startswith("semgrep@"):
        return None
    if any(flag != "--offline" for flag in head[1:-1]):
        return None
    return head


def semgrep_settings_named() -> bool:
    """False when Semgrep could fetch rules with a login: the registry may then answer with other rules."""
    if "SEMGREP_APP_TOKEN" in os.environ:
        return False
    settings = Path(
        os.environ.get(
            "SEMGREP_SETTINGS_FILE", Path.home() / ".semgrep" / "settings.yml"
        )
    )
    try:
        return "api_token" not in settings.read_text()
    except FileNotFoundError:
        return True


def rule_material(
    arguments: list[str], directory: Path, version: str
) -> tuple[list[str], dict[str, str]]:
    """The scan options with each rules source replaced by its path and content hash, the job count left out; also the hash of each registry pack."""
    material: list[str] = []
    packs: dict[str, str] = {}
    values = iter(arguments)
    for part in values:
        flag, equals, value = part.partition("=")
        if part.startswith(UNNAMED_SCOPE):
            raise ValueError("a scan scope that the cache cannot name")
        if flag in JOB_FLAGS:
            if not equals:
                next(values, None)
            continue
        if flag not in CONFIG_FLAGS:
            material.append(part)
            continue
        value = value if equals else next(values, "")
        if REGISTRY_PACK.fullmatch(value):
            packs[value] = pack_rules(registry_pack(value, version))
            material += ["--config", value, packs[value]]
        else:
            material += ["--config", pinned_name(value), file_digest(directory / value)]
    return material, packs


def pinned_name(value: str) -> str:
    """A pinned pack's built file is named by its content, under the temp folder that differs on each runner."""
    from hot_paths import PACK_FOLDER

    path = Path(value)
    return path.name if PACK_FOLDER in path.parent.parts else value


@dataclass
class SemgrepRun:
    """One Semgrep run's keys and the hashes it read before the scan."""

    store: Path
    rules: str
    whole: str
    files: dict[str, tuple[str, int]]
    known: dict[str, list[str]]
    redo: Callable[[], tuple[list[str], dict[str, str]]]
    before: tuple[list[str], dict[str, str]]
    directory: Path
    complete: bool
    outside: dict[str, str]
    offered: set[str] | None = None

    def record(self, report: Path | None, failed: bool = False) -> None:
        """Record each file that the scan read in full with the bytes it had before, also when the gate failed only on time-outs; the whole gate when it passed, every scanned file is listed and none was partly read."""
        if report is None:
            return
        from semgrep_report import named

        try:
            data = json.loads(report.read_text())
            scanned = {os.path.normpath(name) for name in data["paths"]["scanned"]}
            gaps = {
                os.path.normpath(span["path"])
                for error in data["errors"]
                if isinstance(kind := error.get("type"), list)
                for span in kind[1]
            }
            unread = set(named(data["time"].get("fixpoint_timeouts", [])))
            if "" in unread or self.redo() != self.before:
                return
            late = {os.path.normpath(name) for name in unread}
        except UNNAMED:
            return
        passed = scanned - gaps - late
        offered = self.files.keys() if self.offered is None else self.offered
        outside = {
            name: sha
            for name, sha in self.outside.items()
            if name in self.files and name not in offered
        }
        for name in offered - scanned - gaps - late:
            if self.current(name) == (sha := self.files[name][0]):
                outside[name] = sha
        write_entry(
            self.store / f"outside-{self.rules}.json",
            {"key": self.rules, "files": outside},
        )
        known = dict(self.known)
        for name in passed & self.files.keys():
            sha = self.files[name][0]
            if self.current(name) == sha:
                known[name] = [
                    sha,
                    *(old for old in known.get(name, []) if old != sha),
                ][:KEPT_VERSIONS]
        write_entry(
            self.store / f"files-{self.rules}.json", {"key": self.rules, "files": known}
        )
        whole = not failed and not gaps and not late and scanned <= self.files.keys()
        if whole and all(
            known.get(name, [""])[0] == self.files[name][0] for name in scanned
        ):
            write_entry(self.store / f"{self.whole}.json", {"key": self.whole})

    def current(self, name: str) -> str | None:
        entry = file_entry(self.directory / name)
        return entry[0] if entry else None

    def reuse(self, names: set[str]) -> set[str]:
        """The named files whose bytes, before the scan and now, have a stored clean result under these rules; none when the rules changed during the scan."""
        try:
            if self.redo() != self.before:
                return set()
        except UNNAMED:
            return set()
        return {
            name
            for name in names
            if (path := os.path.normpath(name)) in self.files
            and (sha := self.files[path][0]) in self.known.get(path, [])
            and self.current(path) == sha
        }


def ignore_files(paths: list[Path], top: Path) -> dict[str, str | None]:
    """The hash of each ignore file and of each file that an `:include` line of a `.semgrepignore` names, None for a named file that is missing: they decide which files the scan reads. Git reads the same line in a `.gitignore` as a pattern."""
    found: dict[str, str | None] = {}
    for path in paths:
        found[os.path.relpath(path, top)] = file_digest(path)
        if path.name != SEMGREP_IGNORES[0]:
            continue
        for line in path.read_text(errors="replace").splitlines():
            if line.startswith(":include "):
                named = path.parent / line.removeprefix(":include ").strip()
                entry = file_entry(named)
                found[os.path.relpath(named, top)] = entry[0] if entry else None
    return found


def semgrep_plan(
    root: Path, group: Group, command: list[str], directory: Path
) -> Cached | None:
    from gate_schedule import semgrep_args_start
    from hot_paths import git_prefix, reads_unlisted

    start = semgrep_args_start(command)
    launcher = semgrep_launcher(command, start) if start else None
    if launcher is None or not semgrep_settings_named():
        return None
    stop = command.index("--", start) if "--" in command[start:] else len(command)
    version = launcher[-1].partition("@")[2]

    def redo() -> tuple[list[str], dict[str, str]]:
        return rule_material(command[start:stop], directory, version)

    before = redo()
    tool = semgrep_tool(launcher, directory)
    if tool is None:
        return None
    environment = environment_values("SEMGREP_")
    files, complete = listed_files(directory)
    if reads_unlisted(directory, list(files), command):
        return None
    top = root.resolve()
    ignores = ignore_files(
        [
            path
            for folder in directory.resolve().parents
            if folder.is_relative_to(top)
            for path in (folder / name for name in SEMGREP_IGNORES)
            if path.is_file()
        ]
        + [
            directory.resolve() / name
            for name in files
            if Path(name).name in SEMGREP_IGNORES
        ],
        top,
    )
    rules = digest(
        FORMAT,
        "semgrep",
        group["path"],
        ignores,
        before[0],
        command[stop:],
        tool,
        environment,
    )
    whole = digest(rules, verdict_code(), sorted(files.items()))
    folder = store(root)
    if read_entry(folder / f"{whole}.json", whole) is not None:
        return Cached(whole, command, True)
    entry = read_entry(folder / f"files-{rules}.json", rules) or {}
    known = entry.get("files")
    known = known if isinstance(known, dict) else {}
    outside = (read_entry(folder / f"outside-{rules}.json", rules) or {}).get("files")
    outside = outside if isinstance(outside, dict) else {}
    run = SemgrepRun(
        folder,
        rules,
        whole,
        files,
        known,
        redo,
        before,
        directory,
        complete,
        outside,
    )
    return Cached(
        whole,
        left_out(command, start, run, git_prefix(directory)),
        False,
        run.record,
        run.reuse,
    )


def left_out(command: list[str], start: int, run: SemgrepRun, prefix: str) -> list[str]:
    """The scan with one anchored exclude for each listed file that passed before with these bytes, but the smallest one with content, so the report still holds a scan of source. Past the byte limit, the scan names that file and each listed file not yet passed with an anchored include instead, when each listed name is a file or a link and the scan has no include of its own, which Semgrep would join; it leaves out a file that an earlier scan was offered and did not scan, with the same bytes and rules."""
    from hot_paths import glob_literal

    known = {
        name for name, (sha, _) in run.files.items() if sha in run.known.get(name, [])
    }
    passed = sorted(
        (size, name)
        for name, (_, size) in run.files.items()
        if name in known and SAFE_NAME.fullmatch(name)
    )
    kept = next((name for size, name in passed if size), None)
    excludes = [f"--exclude=/{prefix}{name}" for _, name in passed if name != kept]
    if not kept or not excludes:
        return command
    if sum(len(part.encode()) + 1 for part in excludes) <= MAX_EXCLUDE_BYTES:
        run.offered = run.files.keys() - {name for _, name in passed if name != kept}
        print(
            f"Semgrep cache: {len(excludes)} of {len(run.files)} listed files passed before "
            f"with the same rules, tool and bytes (key {run.rules}); this scan leaves them out",
            flush=True,
        )
        return [*command[:start], *excludes, *command[start:]]
    offered = {
        name
        for name, (sha, _) in run.files.items()
        if name == kept or (name not in known and run.outside.get(name) != sha)
    }
    includes = [f"--include=/{glob_literal(prefix + name)}" for name in sorted(offered)]
    stop = command.index("--", start) if "--" in command[start:] else len(command)
    if (
        not run.complete
        or sum(len(part.encode()) + 1 for part in includes) > MAX_EXCLUDE_BYTES
        or any(part.startswith("--include") for part in command[start:stop])
    ):
        return command
    run.offered = offered
    passes = len(known - offered)
    print(
        f"Semgrep cache: {passes} of {len(run.files)} listed files passed before with the "
        f"same rules, tool and bytes (key {run.rules}), and "
        f"{len(run.files) - len(offered) - passes} more were offered before and not "
        f"scanned; this scan names only the other {len(includes)}",
        flush=True,
    )
    return [*command[:start], *includes, *command[start:]]


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def uv_user_settings() -> list[Path]:
    home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return [home / "uv" / "uv.toml", Path("/etc/uv/uv.toml")]


def freshness_plan(
    root: Path, gate: Gate, command: list[str], directory: Path
) -> Cached | None:
    """A uv freshness verdict is fixed for one UTC day by its manifests, lockfile, settings, index variables and tool."""
    from gate_config import listed_names
    from tool_setup import release_cutoff

    binary = shutil.which(command[0]) if Path(command[0]).name == "uv" else None
    if binary is None:
        return None
    inputs = {
        name: file_digest(directory / name)
        for name in listed_names(directory)
        if Path(name).name in UV_INPUTS and (directory / name).is_file()
    }
    top = root.resolve()
    above = {
        str(path.relative_to(top)): file_digest(path)
        for folder in directory.resolve().parents
        if folder.is_relative_to(top)
        for path in (folder / name for name in sorted(UV_INPUTS))
        if path.is_file()
    }
    settings = {
        str(path): file_digest(path) for path in uv_user_settings() if path.is_file()
    }
    environment = environment_values("UV_")
    key = digest(
        FORMAT,
        "freshness",
        command,
        gate.get("holds", []),
        inputs,
        above,
        settings,
        environment,
        release_cutoff(),
        today(),
        file_digest(Path(binary)),
        verdict_code(),
    )
    path = store(root) / f"{key}.json"

    def record(_report: Path | None, _failed: bool) -> None:
        write_entry(path, {"key": key})

    return Cached(key, command, read_entry(path, key) is not None, record)
