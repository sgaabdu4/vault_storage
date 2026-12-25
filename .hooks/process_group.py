"""Run a command in its own process group so a timeout stops every process it started."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, NamedTuple, TextIO

from project_files import KEPT, clean_tree, is_ci_env, runs_as_ci

if TYPE_CHECKING:
    from gate_config import Gate, Group, Report
    from shipping import ShippingPolicy

BROKER = re.compile(
    r"^\S+ \S*/app-server-broker\.mjs serve --endpoint \S+ --cwd (.+) --pid-file \S+$"
)
COMPANION = "codex-companion.mjs"
RUNNING: set[int] = set()
TRACKING = threading.local()
STOPPED = threading.Event()
STOP_SIGNAL: list[int] = []
STARTING = threading.Lock()
MAIN_STARTING = threading.Event()
DEFERRED_STOP = threading.Event()
INSTALLS: dict[str, bool] = {}
GIT_ENV_STRIP = frozenset(
    {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"}
    | {"GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"}
    | {"GIT_LITERAL_PATHSPECS", "GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS"}
    | {"GIT_ICASE_PATHSPECS", "GIT_IMPLICIT_WORK_TREE", "GIT_PREFIX"}
    | {"GIT_SHALLOW_FILE", "GIT_GRAFT_FILE", "GIT_REPLACE_REF_BASE"}
    | {"GIT_NO_REPLACE_OBJECTS"}
)
INSTALLED_FILE = "hard-eng-installed"
PASSED_FILE = "hard-eng-passed"
PASSED_SECONDS = 1800
INSTALL_FOLDERS = (".venv", "node_modules", ".dart_tool")


def drop_git_location() -> None:
    """A caller's GIT_DIR (git bisect run, a hook in a linked worktree) would send a gate's or a test's git to the caller's repository."""
    for name in GIT_ENV_STRIP:
        os.environ.pop(name, None)


class Process(NamedTuple):
    pid: int
    parent: int
    command: str


def _text(output: str | bytes | None) -> str:
    return (
        output.decode(errors="replace") if isinstance(output, bytes) else output or ""
    )


def watched_output(
    process: "subprocess.Popen[str]",
    input: str | None,
    timeout: float | None,
    watch: Callable[[str, str], bool],
    every: float,
) -> tuple[str, str]:
    """`communicate` that hands the output so far to `watch` every `every` seconds; a True answer kills the group and returns what was read."""
    end = time.monotonic() + (timeout if timeout is not None else float("inf"))
    while True:
        try:
            return process.communicate(
                input, timeout=min(every, max(end - time.monotonic(), 0))
            )
        except subprocess.TimeoutExpired as expired:
            if time.monotonic() >= end:
                raise
            input = None
            if watch(_text(expired.stdout), _text(expired.stderr)):
                from gate_times import kill_group

                return kill_group(process)


def plain_output(
    process: "subprocess.Popen[str]",
    input: str | None,
    timeout: float | None,
    gate: bool,
) -> tuple[str, str]:
    """`communicate`; a `gate` that a busy machine holds back goes on past `timeout`."""
    try:
        return process.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired as stopped:
        if not gate or timeout is None:
            raise
        from gate_times import past_limit

        # Python 3.12 gives the time that was left of the limit, not the limit.
        stopped.timeout = timeout
        return past_limit(process, stopped)


GATE_RUN = "HARD_ENG_GATE_RUN"


def marked(env: dict[str, str] | None, mark: str | None) -> dict[str, str] | None:
    """The environment with the folder of one gate run in it; a check that runs inside a gate keeps the outer gate's mark beside its own."""
    if mark is None:
        return env
    known = dict(os.environ) if env is None else env
    outer = [known[GATE_RUN]] if GATE_RUN in known else []
    return {**known, GATE_RUN: os.pathsep.join([*outer, mark])}


def run_in_group(
    command: list[str],
    *,
    timeout: float | None,
    cwd: os.PathLike[str] | str | None = None,
    env: dict[str, str] | None = None,
    stdin: int | IO[str] | None = None,
    input: str | None = None,
    stdout: int | IO[str] | None = None,
    stderr: int | IO[str] | None = None,
    watch: Callable[[str, str], bool] | None = None,
    every: float = 1.0,
    errors: str | None = None,
    gate: bool = False,
    mark: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Like subprocess.run, but a timeout or interrupt kills the whole group first. `input` is written to the command on a pipe, in place of `stdin`. `watch` gets the output so far every `every` seconds and kills the group when it answers True. `gate` is for `plain_output`. `mark` is the folder that proves which processes a gate started."""
    process: subprocess.Popen[str] | None = None
    try:
        with STARTING:
            if STOPPED.is_set():
                raise KeyboardInterrupt
            main = threading.current_thread() is threading.main_thread()
            if main:
                DEFERRED_STOP.clear()
                MAIN_STARTING.set()
            try:
                process = subprocess.Popen(
                    command,
                    cwd=cwd,
                    env=marked(env, mark),
                    stdin=subprocess.PIPE if input is not None else stdin,
                    stdout=stdout,
                    stderr=stderr,
                    text=True,
                    errors=errors,
                    start_new_session=True,
                )
                RUNNING.add(process.pid)
                if (key := getattr(TRACKING, "key", None)) is not None:
                    from gate_memory import SAMPLER

                    SAMPLER.watch(process.pid, key)
            finally:
                MAIN_STARTING.clear()
                if DEFERRED_STOP.is_set():
                    raise SystemExit(128 + STOP_SIGNAL[0])
        if watch is not None:
            out, err = watched_output(process, input, timeout, watch, every)
        else:
            out, err = plain_output(process, input, timeout, gate)
    except BaseException:
        if process is not None:
            from gate_times import kill_group

            kill_group(process)
        raise
    finally:
        if process is not None:
            RUNNING.discard(process.pid)
            if getattr(TRACKING, "key", None) is not None:
                from gate_memory import SAMPLER

                SAMPLER.unwatch(process.pid)
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def exit_when_stopped() -> None:
    """SIGTERM and SIGHUP end the process through the exit path that stops its groups."""

    def stop(number: int, _frame: object) -> None:
        STOP_SIGNAL[:] = [number]
        if MAIN_STARTING.is_set():
            DEFERRED_STOP.set()
            return
        raise SystemExit(128 + number)

    for number in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) is not signal.SIG_IGN:
            signal.signal(number, stop)


def stop_groups() -> None:
    """An interrupt reaches only the main thread, not commands run by worker threads;
    they start no new command until `STOPPED` is cleared."""
    with STARTING:
        STOPPED.set()
        for group in RUNNING.copy():
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(group, signal.SIGKILL)


def stopped_note(code: int, cap: int | None = None) -> str:
    """The text for a gate ended by a stop or signal; a normal exit returns empty."""
    if code < 0 and STOPPED.is_set():
        cause = f" by {signal.Signals(STOP_SIGNAL[0]).name}" if STOP_SIGNAL else ""
        return f"\nThe check was stopped{cause}, so this gate was ended before it finished."
    if code < 0:
        sig = -code
    elif 128 < code < 128 + signal.NSIG:
        sig = code - 128
    else:
        return ""
    try:
        label = f"{signal.Signals(sig).name} (signal {sig})"
    except ValueError:
        label = f"signal {sig}"
    from gate_memory import memory_note

    return f"\nThis gate was ended by {label} (exit {code}).{memory_note(cap)}"


def judge_scanner_log(scanner: str | None, log: TextIO, code: int) -> None:
    """A gate that the stop killed left no complete log to judge."""
    from reports import validate_scanner_log

    if not (code < 0 and STOPPED.is_set()):
        validate_scanner_log(scanner, log)


def _qualified_gate(group: "Group", gate: "Gate") -> str:
    prefix = group.get("language") or ("shared" if _is_shared(group) else "workspace")
    return f"{prefix}:{group['path']}/{gate['name']}"


def gate_selector(
    group: "Group", gate: "Gate", groups: "Sequence[Group] | None" = None
) -> str:
    """Return `<path>/<name>`, or `<language|workspace|shared>:<path>/<name>` when two groups share `<path>/<name>`."""
    plain = f"{group['path']}/{gate['name']}"
    if groups and (
        sum(
            1
            for g in groups
            for c in g["checks"]
            if f"{g['path']}/{c['name']}" == plain
        )
        > 1
    ):
        return _qualified_gate(group, gate)
    return plain


def gate_status_line(
    owner: "tuple[Group, Gate]",
    outcome: tuple[int, bool],
    timing: tuple[float, float],
    run_info: tuple[bool, list[str], Path | None],
) -> str:
    """Format the PASS/FAIL summary line of one completed gate, including signal and parallel notes."""
    group, gate = owner
    code, unfixed = outcome
    elapsed, timeout = timing
    tests, command, report_path = run_info
    failed = code != 0 and not unfixed
    cap = vars(TRACKING).pop("cap", None)
    stop = stopped_note(code, cap if tests else None)
    from python_setup import parallel_hint

    hint = stop or parallel_hint(code, tests, command, report_path)
    return (
        f"{'FAIL' if failed else 'PASS'} {gate['name']} "
        f"(exit {code}; elapsed {elapsed:.3f}s; limit {timeout:g}s per gate)"
        f" @ {group['path']}{hint}"
    )


def remembered_output(
    group: "Group",
    gate: "Gate",
    command: list[str],
    result: subprocess.CompletedProcess[bytes] | None,
    log: IO[str],
    remember: Callable[["Group", "Gate", str], str],
) -> str:
    """The text of a gate log, ended on a line boundary so the next status starts its own line, with the step to take first when a Dart analysis lacks generated files."""
    log.seek(0)
    text = log.read()
    if result and result.returncode == 127:
        from tool_copies import missing_tool_note

        text += missing_tool_note(text)
    from generated_marks import generated_files_note

    note = generated_files_note(command, result.returncode, text) if result else ""
    text = note + remember(group, gate, text)
    return text if text.endswith("\n") or not text else f"{text}\n"


TEST_REPORTS = {"python-tests", "lcov-tests", "dart-tests", "xcode-tests"}


def prepare_reports(
    root: Path,
    group: "Group",
    report: "Report",
    kind: str | None,
    tests: bool,
    scanner: str | None,
    command: list[str],
    production: Callable[[Path, "Group"], set[Path]],
) -> tuple[Path, Path | None, Path, set[Path], list[str]]:
    coverage_path = None
    expected_sources: set[Path] = set()
    supported = TEST_REPORTS if tests else {scanner}
    names = ("tests", "coverage") if tests else ("path",)
    if kind not in supported or any(
        not isinstance(report.get(name), str) or not report[name] for name in names
    ):
        raise ValueError("Check must declare complete supported reports")
    directory = (root / group["path"]).resolve()
    paths = [(directory / report[name]).resolve() for name in names]
    if len(set(paths)) != len(paths) or any(
        not path.is_relative_to(directory) or path == directory for path in paths
    ):
        raise ValueError("Reports must be separate package files")
    report_path = paths[0]
    if tests:
        from suite_filters import reject_test_filters

        coverage_path = paths[1]
        expected_sources = production(directory, group)
        reject_test_filters(command, directory, group["language"])
    elif scanner == "import-linter" and any(
        argument.split("=", 1)[0] == "--contract" for argument in command
    ):
        raise ValueError("Import Linter must run all configured contracts")
    if scanner in {"performance-junit", "performance-dart", "performance-xcode"}:
        from performance_reports import prepare_performance_gate
        from suite_filters import reject_test_filters

        command = prepare_performance_gate(
            scanner, command, directory, group.get("language"), reject_test_filters
        )
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
    return report_path, coverage_path, directory, expected_sources, command


def gate_error_line(
    group: "Group",
    gate: "Gate",
    text: str,
    elapsed: float,
    timeout: float,
    note: str | None,
    code: int | None = None,
) -> str:
    """Format the FAIL summary line of a gate that raised an error or timed out, including any signal note."""
    extra = f"\n{note}" if note else ""
    sig = stopped_note(code) if code is not None else ""
    return (
        f"FAIL {gate['name']}: {text}; "
        f"elapsed {elapsed:.3f}s; limit {timeout:g}s per gate @ {group['path']}"
        f"{extra}{sig}"
    )


def select_gate(
    groups: "list[Group]",
    name: str | None,
    shard: str | None = None,
    all_groups: "list[Group] | None" = None,
) -> "list[Group]":
    """Filter groups to one named gate (`<name>`, `<path>/<name>`, or `<language>:<path>/<name>`) plus prerequisite installs, then apply any shard filter."""
    selected = groups
    if name:
        from check_scope import pick_named_gate

        selected = pick_named_gate(groups, name, all_groups)
    if shard:
        from shards import shard_groups

        return shard_groups(selected, shard)
    return selected


def _is_shared(group: "Group") -> bool:
    return (
        group.get("language") is None
        and group["path"] == "."
        and "depends_on" not in group
        and "sources" not in group
    )


NESTED_DART_ROLES = {"types", "dead-code-duplicates", "dead-code", "build", "generated"}


def _package_prereq(
    gate: "Gate",
    group: "Group",
    hit_group: "Group",
    hit_gate: "Gate",
    home: PurePosixPath,
    deps: set[str],
) -> bool:
    if _is_shared(group):
        return False
    here, role = PurePosixPath(group["path"]), gate.get("role")
    if here in home.parents:
        return role == "lockfiles" or (
            role == "generated"
            and hit_gate.get("role") != "lockfiles"
            and group["path"] in deps
        )
    return (
        role == "lockfiles"
        and hit_group.get("language") == "dart"
        and group.get("language") == "dart"
        and hit_gate.get("role") in NESTED_DART_ROLES
        and here.is_relative_to(home)
    )


def _row_faults(
    root: Path,
    base: str | None,
    groups: "list[Group]",
    failed_gates: list[str],
    run: tuple[str | None, float, str | None],
) -> list[str]:
    """The faults of the `Regression:` rows; a quick run whose records still prove each row loads none of the proof modules."""
    shard, started, stage = run
    if stage is not None:
        from proof_packages import rows_hold

        if rows_hold(root):
            return []
    from proof_owner import check_regressions

    return check_regressions(root, base, groups, failed_gates, shard, started, stage)


def finish_check(
    lock: IO[str],
    root: Path,
    base: str | None,
    state: tuple[tuple[str, str, float] | None, frozenset[str], float, bool],
    outcome: tuple[bool, str | None, list[str], list[str], list[str]],
    scope: tuple[bool, bool, str | None, str | None, "list[Group]"],
) -> bool:
    """Finish post-gate bookkeeping, emit CI repro details and stage status, and write any pass record."""
    import change_size
    import plans

    start, installed, started, verify_plan = state
    failed, plan_stage, failed_gates, late, rules = outcome
    quick, static, shard, gate, groups = scope
    save_installed(lock, installed, root, allow_new=not gate)
    skipped, red = list[str](), list[str]()
    stage = plan_stage or "" if quick else None
    if verify_plan:
        skipped = change_size.plan_skips(root, base, groups, int(started), bool(late))
        rows = ("regression rows", str(root)) in KEPT.get("references", {}) or not quick
        if rows and not (static or gate or os.environ.get("HARD_ENG_PUSH_REF")):
            red = _row_faults(root, base, groups, failed_gates, (shard, started, stage))
    others = (late, rules, red, skipped, not quick and ci_duties(root, base))
    failed |= any(others[2:])
    if failed:
        ci_repro_note(root, base, shard, failed_gates, [*late, *rules])
    ran = sum(len(group["checks"]) for group in groups)
    plans.report_stage(failed, plan_stage, failed_gates, quick, static, ran, others)
    record_pass(lock, root, start, failed, groups)
    return failed


CHECK_CMD = "python3 .hooks/hard-eng.py check"
MERGE_TAIL = "  # requires downloaded shard artifacts under coverage/shards/"


def _shard_tail(shard: object, base_arg: str, default: str) -> str:
    if shard == "merge":
        return f" --shard merge{base_arg}{MERGE_TAIL}"
    if isinstance(shard, str) and shard.isdecimal():
        return f" --shard {shard}{base_arg}"
    return f"{base_arg}{default}"


def emit_rerun(
    output_lock: AbstractContextManager[object],
    group: "Group",
    gate: "Gate",
    groups: "Sequence[Group] | None" = None,
    note: str | None = None,
    *,
    static: bool = False,
) -> None:
    line = rerun_note(group, gate, groups=groups, static=static).lstrip("\n")
    with output_lock:
        if line:
            print(line, flush=True)
        if note:
            print(note, flush=True)


def rerun_note(
    group: "Group",
    gate: "Gate",
    base: str = "",
    groups: "Sequence[Group] | None" = None,
    *,
    static: bool = False,
) -> str:
    """The exact rerun command for a failed gate, preserving gate/shard scope and quoting arguments; a coverage reader, which `--gate` refuses in a run that reads coverage, reruns in the run as it was given, and a hosted run leaves that command to its CI repro line."""
    import shlex

    from gate_schedule import reads_coverage

    ref = KEPT.get("references", {}).get(("freshness base",))
    resolved = base or (
        ref[1]
        if isinstance(ref, tuple) and len(ref) == 2 and isinstance(ref[1], str)
        else ""
    )
    suffix = f" --base {shlex.quote(resolved)}" if resolved else ""
    if reads_coverage(gate) and not static:
        return "" if is_ci_env() else f"\nRerun: {replay(given(suffix))}"
    target = shlex.quote(gate_selector(group, gate, groups))
    part = gate.get("part")
    mode = " --static" if static and not part else ""
    return f"\nRerun: {CHECK_CMD}{mode} --gate {target}{_shard_tail(part, suffix, '')}"


def ci_repro_note(
    root: Path,
    base: str | None,
    shard: str | None,
    failed_gates: Sequence[str],
    refused: Sequence[str],
) -> None:
    """In CI, print one line with the resolved base SHA, rule set, and exact local repro command on failure."""
    if not is_ci_env():
        return
    if not (ref := base):
        from plans import default_branch_point

        ref = default_branch_point(root)
    resolved = ref or "none"
    if ref:
        cmd = ["git", "rev-parse", "--verify", "-q", ref + "^{commit}"]
        done = subprocess.run(
            cmd, cwd=root, capture_output=True, text=True, check=False
        )
        if done.returncode == 0 and done.stdout.strip():
            resolved = done.stdout.strip()
    base_arg = f" --base {resolved}" if resolved != "none" else ""
    keys = sorted(
        {
            t
            for s in refused
            for w in s.split()
            if (t := w.strip("()[]{}.,:;"))[:3] == "HE-" and len(t) > 3
        }
    ) + sorted(set(failed_gates))
    rules = f"full ({', '.join(keys)})" if keys else "full"
    asked = [
        *(["--shard", shard] if shard else []),
        *(["--base", base] if base else []),
    ]
    words = given(" ".join(asked))
    pairs = zip(words, ["", *words], strict=False)
    kept = [word for word, last in pairs if "--base" not in (word.split("=")[0], last)]
    local = replay([*kept, *base_arg.split()] if len(kept) < len(words) else kept)
    tail = MERGE_TAIL if shard == "merge" else ""
    print(
        f"Hard Eng CI repro: base={resolved}; rules={rules}; local: {local}{tail}",
        flush=True,
    )


def given(fallback: str) -> list[str]:
    """The options this check process was given after `check`; `fallback` for a check started in the same process, which has no such words."""
    import shlex

    return sys.argv[2:] if sys.argv[1:2] == ["check"] else shlex.split(fallback)


def replay(words: list[str], ci_owned: bool = False) -> str:
    """The `check` command with these options, and `--full` where a developer machine would leave the run to CI: after a hosted run, or in a project that leaves it there, unless an option already stops that."""
    import shlex

    kept = {word.split("=")[0] for word in words} & REPLAY_KEEPS
    full = ["--full"] if (ci_owned or runs_as_ci()) and not kept else []
    return " ".join([CHECK_CMD, *map(shlex.quote, [*words, *full])])


def process_table() -> list[Process]:
    output = subprocess.run(
        ["ps", "-Awwo", "pid=,ppid=,command="],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    rows = []
    for line in output.splitlines():
        pid, parent, command = (line.split(None, 2) + [""])[:3]
        rows.append(Process(int(pid), int(parent), command))
    return rows


def state_path(root: Path, name: str) -> Path:
    """A file in this checkout's own Git folder, so a linked worktree keeps its own."""
    return (
        root
        / subprocess.check_output(
            ["git", "rev-parse", "--git-path", name], cwd=root, text=True
        ).strip()
    )


@contextmanager
def check_lock_file(root: Path) -> Generator[tuple[IO[str], bool]]:
    """Open this checkout's check lock and try to take it; the flag says another check holds it."""
    with state_path(root, "hard-eng-check.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            held = True
        else:
            held = False
        yield lock, held


def lock_stamp(root: Path, key: str) -> str:
    """Size and change time of each lock file, and the install folders, in a package group's folder; its install mark holds only while they stay the same.

    A workspace root can hold the install and have no language, so the language does not pick the names."""
    from gate_config import LOCKFILES

    folder = root / key.partition(":")[2]
    found = []
    for name in sorted({name for names in LOCKFILES.values() for name in names}):
        with suppress(OSError):
            status = (folder / name).stat()
            found.append(f"{name} {status.st_size} {status.st_mtime_ns}")
    present = [name for name in INSTALL_FOLDERS if (folder / name).is_dir()]
    return "; ".join([*found, f"folders {' '.join(present)}"])


def read_installed(lock: IO[str], root: Path) -> frozenset[str]:
    """Package groups whose install passed in this checkout with the lock files of now; a bad state file counts as none."""
    INSTALLS.clear()
    try:
        saved = json.loads(Path(lock.name).with_name(INSTALLED_FILE).read_text())
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(saved, dict):
        return frozenset()
    return frozenset(
        key for key, stamp in saved.items() if stamp == lock_stamp(root, key)
    )


# A new checkout needs its dependencies and its generated code before the quick gates can judge it.
INSTALL_ROLES = ("lockfiles", "generated")


def install_key(group: Mapping[str, object]) -> str:
    """One mark for each package group: two languages can share a folder, and each has its own install."""
    return f"{group.get('language', '')}:{group['path']}"


def note_install(key: str, role: object, failed: bool) -> None:
    if role in INSTALL_ROLES:
        INSTALLS[key] = INSTALLS.get(key, True) and not failed


def save_installed(
    lock: IO[str], before: frozenset[str], root: Path, *, allow_new: bool = True
) -> None:
    passed = {key for key, ok in INSTALLS.items() if ok}
    failed = {key for key, ok in INSTALLS.items() if not ok}
    after = (before | (passed if allow_new else set())) - failed
    path = Path(lock.name).with_name(INSTALLED_FILE)
    dirty = bool(failed or (not allow_new and passed - before))
    if after != before or (dirty and path.exists()):
        with suppress(OSError):
            path.write_text(
                json.dumps({key: lock_stamp(root, key) for key in sorted(after)})
            )


def clean_start(
    lock: IO[str], root: Path, base: str | None, plan_stage: str | None, partial: bool
) -> tuple[str, str, float] | None:
    """Remove the old pass record; give the start of a full check that may write a new one; a partial check or one in CI does no record work."""
    if partial or os.environ.get("CI") or plan_stage not in (None, "Complete"):
        return None
    if base is None:
        from change_size import judged_point
        from update import update_in_diff

        base = judged_point(root)
        if base is None or update_in_diff(root, base) is not None:
            return None
    with suppress(OSError):
        Path(lock.name).with_name(PASSED_FILE).unlink()
    commit = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", base + "^{commit}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    state = clean_tree(root)
    if commit.returncode or state is None or not state[1]:
        return None
    return state[0], commit.stdout.strip(), time.time()


def record_pass(
    lock: IO[str],
    root: Path,
    start: tuple[str, str, float] | None,
    failed: bool,
    groups: "list[Group]",
) -> None:
    """A full check that passed on a clean tree and left it clean is a pass of its commit, base and gates."""
    if (
        start is None
        or failed
        or not any(group["checks"] for group in groups)
        or clean_tree(root) != (start[0], True)
    ):
        return
    record = Path(lock.name).with_name(PASSED_FILE)
    with suppress(OSError):
        temporary = record.with_name(f"{PASSED_FILE}.tmp")
        temporary.write_text(
            json.dumps(
                {
                    "head": start[0],
                    "base": start[1],
                    "time": start[2],
                    "gates": [
                        [group["path"], gate["name"]]
                        for group in groups
                        for gate in group["checks"]
                    ],
                }
            )
        )
        temporary.replace(record)


def fresh_pass(record: Path) -> tuple[str, str, int] | None:
    """Commit, base and age in minutes of the full pass that this record holds while it is fresh; any doubt is None."""
    try:
        saved = json.loads(record.read_text())
        age = time.time() - saved["time"]
        head, base = saved["head"], saved["base"]
        if (
            isinstance(head, str)
            and isinstance(base, str)
            and not isinstance(saved["time"], bool)
            and 0 <= age <= PASSED_SECONDS
        ):
            return head, base, int(age // 60)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def passed_note(minutes: int, earlier: bool = False) -> str:
    where = "commit from an earlier base" if earlier else "commit and base"
    return f"Hard Eng: the full check passed on this exact {where} {minutes} min ago; not repeating it."


def base_follows(root: Path, older: str, base: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", "--end-of-options", older, base],
            cwd=root,
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )


def passed_minutes(root: Path, revision: str, base: str) -> tuple[int, bool] | None:
    """Minutes since a full check passed on this commit, and whether its base is an earlier one than this base; any doubt is None."""
    try:
        found = fresh_pass(state_path(root, PASSED_FILE))
        if found is None or found[0] != revision:
            return None
        if found[1] == base:
            return found[2], False
        return (found[2], True) if base_follows(root, found[1], base) else None
    except (OSError, subprocess.SubprocessError):
        return None


def lock_and_pass(root: Path) -> tuple[bool, tuple[str, str, int] | None, str]:
    """Whether another check holds this checkout's lock, the fresh full pass of the record beside it, and the lock's path; each check opens the lock, which marks its change time."""
    with check_lock_file(root) as (lock, held):
        return held, fresh_pass(Path(lock.name).with_name(PASSED_FILE)), lock.name


def lock_time(lock: object) -> int | None:
    """The check lock's change time; a check run since a kept Stop failure moves it."""
    try:
        return os.stat(lock).st_mtime_ns if isinstance(lock, str) else None
    except OSError:
        return None


def covering_minutes(
    root: Path, passed: tuple[str, str, int] | None, tip: str | None, base: str
) -> tuple[int, bool] | None:
    """Minutes since a full check passed on this commit with a clean tree, and whether its base is an earlier one; the Git starts come last."""
    if passed is None or passed[0] != tip:
        return None
    earlier = passed[1] != base
    if earlier and not base_follows(root, passed[1], base):
        return None
    return (passed[2], earlier) if clean_tree(root) == (tip, True) else None


def stop_idle_codex_brokers(table: list[Process] | None = None) -> tuple[int, int]:
    """SessionEnd alone misses killed sessions; a job's folder is not readable, so any job keeps live folders."""
    rows = process_table() if table is None else table
    children: dict[int, list[int]] = {}
    for row in rows:
        children.setdefault(row.parent, []).append(row.pid)
    jobs = any(COMPANION in row.command for row in rows)
    brokers = stopped = 0
    for row in rows:
        broker = BROKER.match(row.command)
        if broker is None:
            continue
        if jobs and Path(broker.group(1)).is_dir():
            continue
        tree: list[int] = []
        pending = [row.pid]
        while pending:
            pid = pending.pop()
            tree.append(pid)
            pending.extend(children.get(pid, []))
        for pid in tree:
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGTERM)
        brokers += 1
        stopped += len(tree)
    return brokers, stopped


def report_gate_edits(root: Path, environment: dict[str, str] | None = None) -> bool:
    """Name the tracked files that the gates changed: such a result is not the commit that passed."""
    changed = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    changed = [line[3:] for line in changed]
    if changed:
        print(
            "Hard Eng: a gate changed pushed files: "
            + ", ".join(changed)
            + ". The push differs from what passed; apply the change, commit it and push again.",
            flush=True,
        )
    return bool(changed)


def policy_at(root: Path, revision: str) -> "ShippingPolicy | None":
    """The shipping policy committed at a revision; None when it has none or cannot be read."""
    from project_files import parse_project_text
    from shipping import ShippingError, _policy_block, git

    try:
        text = git(root, "cat-file", "blob", f"{revision}:hard-eng.gates.json")
        return _policy_block(parse_project_text(text, "hard-eng.gates.json"), False)
    except (ShippingError, ValueError):
        return None


def ci_owns_checks(root: Path, base: str | None) -> bool:
    """True in CI when the base commit's own policy leaves the push check to CI."""
    held = policy_at(root, base) if base and os.environ.get("CI") else None
    return held is not None and held["pre_push_checks"] == "ci"


REPLAY_KEEPS = frozenset({"--quick", "--static", "--full", "--shard", "--gate"})


def leaves_full_check_to_ci(
    root: Path,
    quick: bool,
    full: bool,
    shard: str | None,
    gate: str | None = None,
) -> bool:
    """True for a local whole check when the remote base tip says CI runs the full check; the lookup runs last."""
    if quick or full or shard or gate or runs_as_ci():
        return False
    from ship_actions import base_leaves_checks_to_ci
    from shipping import ShippingError, load_policy

    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return False
    return policy is not None and base_leaves_checks_to_ci(root, policy)


def ci_duties(root: Path, base: str | None) -> bool:
    """True when a project that leaves the push check to CI has a gate that edited files: CI has no other guard against it."""
    return ci_owns_checks(root, base) and report_gate_edits(root)
