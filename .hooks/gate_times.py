"""Recent passing times of each gate, so a hung gate stops early, and the time of each rule of one whole-project scan."""

import fcntl
import json
import os
import subprocess
import sys
import threading
import time
import typing
from collections.abc import Callable, Generator
from contextlib import contextmanager, redirect_stdout, suppress
from functools import partial
from io import StringIO
from pathlib import Path

import gate_config
from gate_config import Gate, Group, JsonValue
from project_files import KEPT, keep, runs_as_ci

if typing.TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace

MIB = 1024**2
PEAKS_FILE = "hard-eng.gate-peaks.json"
STORE_VARIABLE = "HARD_ENG_GATE_STORE"
STORE_FOLDER = Path("hard-eng", "gate-cache")
TIMES_FILE = "hard-eng-gate-times.json"
GATE_FLOOR_SECONDS = 600
RECENT_PASSES = 5
WALL_GUARD = 3
LOOK_SECONDS = 30.0
WORKING_SHARE = 0.01
HELD_BACK = threading.local()
LOCK_WAIT_SECONDS = 5.0
KILL_WAIT_SECONDS = 5.0
COMMON_FOLDER_LOCK = threading.Lock()
TimeLeft = Callable[[], float]
STOPPED_AT_LIMIT: set[str] = set()
BEGAN: dict[str, float] = {}
USED: dict[str, float] = {}
FIRST_RUN: dict[str, float] = {}
MEASURED: dict[str, int] = {}
PART_RUNS: set[str] = set()
STOP_LOOK: list[str] = []
STOP_FROM = "HARD_ENG_STOP_FROM"
GATES_FAILED: list[bool | None] = []
SCOPE_LINES: list[str] = []


def add_stop_look(checks: "ArgumentParser") -> None:
    checks.add_argument(
        "--stop-look",
        choices=("first", "owed", "passed"),
        help="Only the Stop hook uses this option. `first`: its first check, where a refusal with no failed gate exits with 3 when gates ran and with 4 when none ran. `passed`: its second check after exit code 3; the gates that passed in the first check do not run again. `owed`: its second check after exit code 4; it runs the gates. A second check leaves out the taken plans, which plan-checks.md defines",
    )


def begin_look(root: Path, args: "Namespace") -> None:
    look = getattr(args, "stop_look", None)
    if look is None:
        return
    if look != "first":
        if args.static or not args.quick:
            raise ValueError(
                f"`--stop-look {look}` is only for the Stop hook, which gives it with `--quick` and without `--static`; run the check without `--stop-look`"
            )
        from taken_plans import hide

        hide(root, int(os.environ.get(STOP_FROM, "0")))
    STOP_LOOK[:] = [look]
    # A printed rerun command repeats these words, and a person has no use for this option.
    if "--stop-look" in sys.argv:
        at = sys.argv.index("--stop-look")
        del sys.argv[at : at + 2]


def groups_in_look(
    root: Path,
    base: str | None,
    *,
    dependents: bool,
    workflow_checked: bool,
    all_groups: bool,
) -> list[Group]:
    """The groups that the change needs. In a later look the lines that name them wait for the first gate, because a look with no gate checks no package."""
    load = partial(
        gate_config.load_groups,
        root,
        base,
        dependents=dependents,
        workflow_checked=workflow_checked,
        all_groups=all_groups,
    )
    if STOP_LOOK not in (["owed"], ["passed"]):
        return load()
    with redirect_stdout(StringIO()) as said:
        groups = load()
    SCOPE_LINES[:] = [said.getvalue()]
    return groups


def name_scope(groups: list[Group]) -> None:
    if SCOPE_LINES and any(group["checks"] for group in groups):
        print(SCOPE_LINES.pop(), end="")


def owed(root: Path, base: str | None, groups: list[Group]) -> list[Group]:
    """The groups with the gates that this check owes: after `passed` only those that the first check of the Stop did not select. With no base, its history scan starts at the branch point."""
    if base is None:
        from gitleaks_scan import own_history

        groups = own_history(root, groups)
    if STOP_LOOK != ["passed"]:
        return groups
    from taken_plans import owed_gates

    return owed_gates(root, base, groups)


def adopt_groups(root: Path, judged: str | None) -> list[Group]:
    """Every gate group for `adopt`; with no update base to judge, the history scan starts at the branch point."""
    groups = gate_config.load_groups(root, judged, all_groups=True)
    if judged:
        return groups
    from gitleaks_scan import own_history

    return own_history(root, groups)


def note_run(groups: list[Group], failed: bool | None) -> bool | None:
    GATES_FAILED[:] = [failed for group in groups if group["checks"]][:1]
    return failed


def exit_code(code: int, error: Exception | None = None) -> int:
    """In the check that Stop starts, a refusal with no failed gate has one code when gates ran and passed, and another when none ran; each other fault keeps its code."""
    refused = code and STOP_LOOK and isinstance(error, ValueError | None)
    if not refused or GATES_FAILED not in ([], [False]):
        return code
    from taken_plans import REFUSED_AFTER_GATES, REFUSED_BEFORE_GATES

    return REFUSED_AFTER_GATES if GATES_FAILED else REFUSED_BEFORE_GATES


def print_covered(gate: Gate, started: float) -> None:
    reason = (
        ": uv.lock locks no third-party package to scan"
        if gate.get("role") == "vulnerabilities"
        else " by selected child checks"
    )
    print(f"COVERED {gate['name']}{reason}; elapsed {time.monotonic() - started:.3f}s")


def gate_store(root: Path) -> Path:
    """The repository's folder in the kept folder that the runner names in HARD_ENG_GATE_STORE, so a new pull request reads what earlier ones passed; else a folder in the repository's own Git folder. The origin address names the repository, without a scheme or sign-in part."""
    if kept := os.environ.get(STORE_VARIABLE):
        origin = subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if origin:
            import hashlib

            name = (origin.partition("://")[2] or origin).rpartition("@")[2]
            name = name.removesuffix("/").removesuffix(".git")
            key = hashlib.sha256(
                json.dumps([name], sort_keys=True).encode()
            ).hexdigest()
            return Path(kept) / key[:16] / "gate-cache"
    common = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        text=True,
    ).strip()
    return Path(common) / STORE_FOLDER


def known_store(root: Path) -> Path | None:
    """The folder of `gate_store` with no process start: as this check already asked it, else from Git's own files; None when a runner names a kept folder that this check did not ask for yet."""
    from forge import common_folder

    held = KEPT.get("references", {}).get(("gate_times", str(root)))
    if isinstance(held, Path):
        return held.parent
    if os.environ.get(STORE_VARIABLE):
        return None
    common = common_folder(root).resolve()
    return common / STORE_FOLDER if common.is_dir() else None


def times_file(root: Path) -> Path:
    return gate_store(root) / TIMES_FILE


def gate_key(group: Group, gate: Gate, related_base: str | None) -> str:
    key = f"{group['path']}/{gate['name']}" + ("@related" if related_base else "")
    if part := gate.get("part"):
        key += "@shard" if part.isdecimal() else "@merge"
    return key


def gate_times(root: Path) -> Path:
    with COMMON_FOLDER_LOCK:
        return keep("references", ("gate_times", str(root)), lambda: times_file(root))


def passing_times(times: JsonValue, key: str) -> tuple[list[float], bool]:
    if not isinstance(times, dict):
        return [], False
    entry = times.get(key)
    timed_out = False
    if isinstance(entry, dict):
        timed_out = entry.get("timed_out") is True
        entry = entry.get("passes")
    if isinstance(entry, int | float) and not isinstance(entry, bool):
        entry = [entry]
    if not isinstance(entry, list):
        return [], timed_out
    return [
        float(seconds)
        for seconds in entry
        if isinstance(seconds, int | float) and not isinstance(seconds, bool)
    ], timed_out


def peak_list(times: JsonValue, key: str) -> list[int]:
    """The recent largest sizes in bytes that runs of this gate measured."""
    entry = times.get(key) if isinstance(times, dict) else None
    peaks = entry.get("peaks") if isinstance(entry, dict) else None
    if not isinstance(peaks, list):
        return []
    return [
        peak
        for peak in peaks
        if isinstance(peak, int) and not isinstance(peak, bool) and peak > 0
    ]


def project_peaks(root: Path) -> dict[str, int]:
    """Peak sizes in bytes that the project keeps for each `path/gate` name; none when the file is missing or wrong."""
    try:
        loaded = json.loads((root / PEAKS_FILE).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return {
        name: mib * MIB
        for name, mib in loaded.items()
        if isinstance(mib, int) and not isinstance(mib, bool) and mib > 0
    }


def gate_peaks(
    root: Path, related_base: str | None
) -> Callable[[Group, Gate], int | None]:
    """The largest size in bytes that earlier runs showed for a gate, from this checkout's record and the project's file."""
    try:
        times = json.loads(gate_times(root).read_text())
    except (OSError, ValueError, subprocess.CalledProcessError):
        times = None
    seeds = project_peaks(root)

    def peak(group: Group, gate: Gate) -> int | None:
        sizes = peak_list(times, gate_key(group, gate, related_base))
        if seed := seeds.get(f"{group['path']}/{gate['name']}"):
            sizes.append(seed)
        return max(sizes, default=None)

    return peak


def stopped_at_limit(
    root: Path, group: Group, gate: Gate, related_base: str | None, error: Exception
) -> tuple[Exception, str | None]:
    """The time-out behind the gate's error, which a later error such as a cleanup fault can hide, and the note for under the FAIL line. The time-out names whole seconds."""
    import math

    cause = error if isinstance(error, subprocess.TimeoutExpired) else error.__context__
    while cause is not None and not isinstance(cause, subprocess.TimeoutExpired):
        cause = cause.__context__
    if not isinstance(cause, subprocess.TimeoutExpired):
        return error, None
    cause.timeout = math.ceil(cause.timeout)
    work = "; ".join(getattr(cause, "__notes__", []))
    note = timeout_note(root, group, gate, related_base, cause.cmd, work)
    return (
        cause,
        note if cause is error else f"{note}; a second error followed it: {error}",
    )


def timeout_note(
    root: Path,
    group: Group,
    gate: Gate,
    related_base: str | None,
    command: object,
    work: str = "",
) -> str:
    """The recent passing times of a gate that stopped at its limit, the work that it did, and the command that timed out, to run alone."""
    import shlex

    run = shlex.join(map(str, command)) if isinstance(command, list) else str(command)
    try:
        times = json.loads(gate_times(root).read_text())
    except (OSError, ValueError, subprocess.CalledProcessError):
        times = None
    passes, _ = passing_times(times, gate_key(group, gate, related_base))
    took = ", ".join(f"{seconds:.1f}s" for seconds in passes)
    return (
        f"Hard Eng: {gate['name']} stopped at its limit"
        + (f"; recent passes took {took}" if took else "; no recent pass is recorded")
        + (f"; {work}" if work else "")
        + f"; run it alone: `{run}` in {group['path']}"
    )


def seconds_left(
    limit: float, spent: float, used: float, machine: tuple[float, int]
) -> float:
    """How long a gate may go on until the next look. None on a machine that is not busy. None when its CPU time is what all cores give in its limit: then it is slow on a free machine too. Else until the wall guard, which is the limit times the load per core, at most three times."""
    load, cores = machine
    if load <= cores or used >= limit * cores:
        return 0.0
    guard = limit * min(WALL_GUARD, load / cores)
    return min(LOOK_SECONDS, max(0.0, guard - spent))


def gate_clock() -> float:
    """The clock of this thread's gate; it stands still for a run that a busy machine held back, so the runs after it keep the time that was left."""
    return time.monotonic() - getattr(HELD_BACK, "seconds", 0.0)


def past_limit(
    process: "subprocess.Popen[str]", stopped: subprocess.TimeoutExpired
) -> tuple[str, str]:
    """The end of a gate that a busy machine held back, whose time then counts for no later run; else raise `stopped` with a note of the gate's own work. CI and the check of Stop keep the plain limit, as each has an end of its own; so does a system that shows no CPU time."""
    import math

    from gate_memory import session_seconds
    from plan_limits import machine_load

    limit = spent = stopped.timeout
    began = time.monotonic() - limit
    used = session_seconds(process.pid)
    if used is None:
        raise stopped
    machine = load, cores = machine_load()
    fixed = runs_as_ci() or bool(STOP_LOOK)
    still = False
    while not (fixed or still) and (more := seconds_left(limit, spent, used, machine)):
        if spent == limit:
            print(
                f"Hard Eng: this machine is busy (load {load:.0f} on {cores} cores). "
                f"`{stopped.cmd[0]}` used {used:.0f} CPU seconds in its limit of "
                f"{math.ceil(limit)}s, so it may take up to "
                f"{limit * min(WALL_GUARD, load / cores):.0f}s.",
                flush=True,
            )
        try:
            wrote = process.communicate(timeout=more)
        except subprocess.TimeoutExpired:
            spent += more
        else:
            HELD_BACK.seconds = (
                time.monotonic() - began + getattr(HELD_BACK, "seconds", 0.0)
            )
            return wrote
        before, used = used, session_seconds(process.pid) or used
        still = 0 <= used - before < more * WORKING_SHARE
    note = f"it used {used:.1f} CPU seconds in {spent:.0f}s"
    if load > cores:
        note += f" on a busy machine (load {load:.0f} on {cores} cores)"
    if still:
        note += ", and it did almost no work at the end"
    elif load > cores and used >= limit * cores:
        note += ", and that is slow on a free machine too"
    elif spent > limit:
        note += ", and the wall guard stopped it"
    stopped.timeout = spent
    stopped.add_note(note)
    raise stopped


def gate_limit(root: Path, key: str, budget: float) -> float:
    """A hung gate stops at three times its slowest recent pass; one that timed out gets the budget."""
    try:
        times = json.loads(gate_times(root).read_text())
    except (OSError, ValueError, subprocess.CalledProcessError):
        return budget
    passes, timed_out = passing_times(times, key)
    if timed_out or not passes:
        return budget
    return min(budget, max(GATE_FLOOR_SECONDS, 3 * max(passes)))


def time_left(
    command: list[str], limit: float, spent: float = 0.0, key: str | None = None
) -> TimeLeft:
    """One limit for all runs of a command: each call answers the exact seconds left, so that a layer below adds nothing, and stops the gate when none are. With `key`, the run of that gate begins here."""
    if key is not None:
        begin_run(key)
    end = gate_clock() + limit - spent

    def left() -> float:
        if (seconds := end - gate_clock()) <= 0:
            raise subprocess.TimeoutExpired(command, limit)
        return seconds

    return left


@contextmanager
def second_run() -> Generator[None]:
    """The gates run again because the first run changed files: each keeps its stop mark and takes what the first run left of its limit."""
    FIRST_RUN.update(USED)
    try:
        yield
    finally:
        FIRST_RUN.clear()


def start_gate(key: str) -> None:
    """The second of two runs starts with the seconds that the first ran; any other run starts with none and with no stop mark."""
    if key not in FIRST_RUN:
        STOPPED_AT_LIMIT.discard(key)
    BEGAN.pop(key, None)
    USED[key] = FIRST_RUN.get(key, 0.0)


def begin_run(key: str) -> None:
    """The command of the gate is ready, so its time counts from here."""
    BEGAN[key] = gate_clock()


def used(key: str) -> float:
    """The seconds that this gate took from its limit; its preparation, before `begin_run`, takes none."""
    now = gate_clock()
    USED[key] = USED.get(key, 0.0) + now - BEGAN.pop(key, now)
    return USED[key]


def kill_group(process: "subprocess.Popen[str]") -> tuple[str, str]:
    """Kill a command with its group and return what it wrote."""
    import signal

    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    return drained(process)


def drained(process: "subprocess.Popen[str]") -> tuple[str, str]:
    """What a killed command wrote; a child in a session of its own can hold the pipe open, so the wait has a limit."""
    from process_group import _text

    try:
        return process.communicate(timeout=KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired as held:
        process.poll()
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        return _text(held.stdout), _text(held.stderr)


@contextmanager
def lock_gate_times(root: Path) -> Generator[bool]:
    lock_path = gate_times(root).with_suffix(".lock")
    try:
        handle = lock_path.open("w")
    except FileNotFoundError:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("w")
    with handle as lock:
        yield timed_flock(lock, LOCK_WAIT_SECONDS, 0.05)


def update_gate_record(
    root: Path, key: str, seconds: float | None, peak: int | None = None
) -> None:
    path = gate_times(root)
    with lock_gate_times(root) as locked:
        if not locked:
            return
        try:
            loaded = json.loads(path.read_text())
        except (OSError, ValueError):
            loaded = None
        times: dict[str, JsonValue] = loaded if isinstance(loaded, dict) else {}
        passes, _ = passing_times(times, key)
        if seconds is not None:
            passes = [*passes, round(seconds, 3)][-RECENT_PASSES:]
        recent: list[JsonValue] = [*passes]
        peaks = peak_list(times, key)
        if peak:
            peaks = [*peaks, peak][-RECENT_PASSES:]
        entry: dict[str, JsonValue] = {"passes": recent, "timed_out": seconds is None}
        if peaks:
            entry["peaks"] = [*peaks]
        times[key] = entry
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(times))
        temporary.replace(path)


def record_gate_time(
    root: Path, key: str, seconds: float, peak: int | None = None
) -> None:
    update_gate_record(root, key, seconds, peak)


def record_gate_timeout(root: Path, key: str) -> None:
    update_gate_record(root, key, None)


def run_not_finished(
    error: Exception, group: Group, gate: Gate, related_base: str | None
) -> bool:
    if isinstance(error, subprocess.TimeoutExpired):
        STOPPED_AT_LIMIT.add(gate_key(group, gate, related_base))
    return isinstance(error, ImportError | OSError | subprocess.TimeoutExpired)


def settle_gate_time(root: Path, key: str, failed: bool, seconds: float) -> bool:
    peak = MEASURED.pop(key, None)
    part_run = key in PART_RUNS
    PART_RUNS.discard(key)
    used(key)
    if key in STOPPED_AT_LIMIT:
        record_gate_timeout(root, key)
        return True
    if not failed and not part_run:
        record_gate_time(root, key, seconds, peak)
    return failed


def gate_budget(root: Path) -> float:
    """Each gate's ceiling: CI's budget in CI, pre-push's elsewhere."""
    from shipping import load_policy

    policy = load_policy(root, required=False)
    if policy is None:
        return 600
    return policy["ci_seconds" if os.environ.get("CI") else "pre_push_seconds"]


def job_minutes(ci_seconds: float) -> int:
    """The limit of a CI job that runs gates: a gate may use all of `ci_seconds`, and the job also sets up, proves regressions and uploads."""
    import math

    return math.ceil(max(ci_seconds * 2, ci_seconds + 300) / 60)


def old_job_minutes(ci_seconds: float) -> int:
    """The limit that an older setup wrote: no more time than the gate itself has."""
    import math

    return math.ceil(ci_seconds / 60)


def lock_limit(root: Path) -> float:
    """How long an update recording waits for a held check lock: the gate budget for each configured gate, as a stopped holder never frees it. The count comes from the config alone, so package folders are checked only under the lock."""
    from gate_config import config_groups, parse_config
    from project_files import kept_text

    config = parse_config(
        kept_text(root / "hard-eng.gates.json"), require_impact_review=False
    )
    return gate_budget(root) * sum(
        len(group["checks"]) for group in config_groups(config)
    )


def timed_flock(handle: typing.IO[str], seconds: float, step: float) -> bool:
    """Take an exclusive `flock`, trying again every `step` seconds; False when it is still held after `seconds`."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(step)


@contextmanager
def check_lock(root: Path, update: bool = False) -> Generator[typing.IO[str]]:
    """Gates write fixed report paths, so one check runs per checkout at a time; an update recording waits only `lock_limit` for it."""
    from process_group import check_lock_file

    with check_lock_file(root) as (lock, held):
        if held:
            print("Waiting for another Hard Eng check in this checkout", flush=True)
            if not update:
                fcntl.flock(lock, fcntl.LOCK_EX)
            elif not timed_flock(lock, limit := lock_limit(root), 0.2):
                raise TimeoutError(
                    f"Hard Eng stopped waiting for {lock.name}: another Hard Eng run "
                    f"held it for {limit:.0f} seconds. Stop or finish that run, then run again."
                )
        yield lock


class RuleTimes:
    """The seconds that each rule of the pass took; `lap` ends a rule and starts the next one."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self.last = time.perf_counter()

    def lap(self, header: str, hits: list[str]) -> tuple[str, list[str]]:
        now, rule = time.perf_counter(), header.partition(":")[0]
        self.seconds[rule] = self.seconds.get(rule, 0.0) + now - self.last
        self.last = now
        return header, hits

    def line(self) -> str:
        slowest = sorted(self.seconds.items(), key=lambda item: -item[1])
        rules = ", ".join(f"{rule} {seconds:.3f}s" for rule, seconds in slowest)
        return (
            f"Whole-project rules; elapsed {sum(self.seconds.values()):.3f}s: {rules}"
        )
