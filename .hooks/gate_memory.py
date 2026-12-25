"""What /proc on Linux tells of a gate: the peak memory of each heavy gate with the booking made from it, and the CPU time of a gate."""

import json
import os
import threading
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import process_group
from gate_config import Gate, Group
from gate_times import (
    MEASURED,
    MIB,
    PEAKS_FILE,
    gate_key,
    gate_peaks,
    project_peaks,
)

PROC = Path("/proc")
SAMPLE_SECONDS = 1.0
BOOKING_PERCENT = 125
LOW_PERCENT = 125
HEADROOM_BYTES = 256 * MIB
FLOOR_BYTES = 512 * MIB
CPU_TICKS = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE_BYTES = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
STAT_SESSION = 3
STAT_CPU = slice(11, 15)
STAT_RESIDENT = 21
TEST_WORKER_BYTES = 9_040_000_000 // 8


def booking(peak: int) -> int:
    """Memory to reserve for a gate whose largest measured size is `peak`."""
    return max(FLOOR_BYTES, peak * BOOKING_PERCENT // 100 + HEADROOM_BYTES)


def worker_cap(memory: int) -> int:
    """pytest-xdist workers that `memory` books, each at the measured size of one worker."""
    return max(1, memory // booking(TEST_WORKER_BYTES))


def memory_note(cap: int | None) -> str:
    """What the note of a signalled gate says about memory: the worker cap that it ran with, and its sampled peak."""
    note = ""
    if cap is not None:
        workers = "worker" if cap == 1 else "workers"
        note = f" The gate ran with at most {cap} pytest {workers}, as the available memory allowed."
    key = getattr(process_group.TRACKING, "key", None)
    peak = None if key is None else SAMPLER.peak(key)
    if peak:
        note += (
            f" The largest memory sampled for this gate was {-(-peak // MIB):,} MiB."
        )
    return note


def measurable(proc: Path = PROC) -> bool:
    return (proc / "self" / "stat").is_file()


def may_share_session(pid: int, sessions: frozenset[int]) -> bool:
    try:
        return os.getsid(pid) in sessions
    except ProcessLookupError:
        return False
    except OSError:
        return True


def session_stats(
    proc: Path, sessions: frozenset[int]
) -> Iterator[tuple[int, list[str]]]:
    """The session id and the `stat` fields after the name of every process in a wanted session."""
    try:
        entries = [entry.name for entry in os.scandir(proc) if entry.name.isdecimal()]
    except OSError:
        return
    for name in entries:
        if not may_share_session(int(name), sessions):
            continue
        try:
            text = (proc / name / "stat").read_text(errors="replace")
            fields = text[text.rindex(")") + 2 :].split()
            session = int(fields[STAT_SESSION])
        except (OSError, ValueError, IndexError):
            continue
        if session in sessions:
            yield session, fields


def resident_by_session(proc: Path, sessions: frozenset[int]) -> dict[int, int]:
    """Resident bytes of every process, summed for each wanted session id."""
    totals: dict[int, int] = {}
    for session, fields in session_stats(proc, sessions):
        with suppress(ValueError, IndexError):
            resident = int(fields[STAT_RESIDENT])
            totals[session] = totals.get(session, 0) + resident * PAGE_BYTES
    return totals


def session_seconds(leader: int) -> float | None:
    """CPU seconds of every live process in the session of `leader`, with those of the children that each one waited for; None where this system does not show them."""
    if not measurable(SAMPLER.proc):
        return None
    ticks = 0
    for _, fields in session_stats(SAMPLER.proc, frozenset({leader})):
        with suppress(ValueError):
            ticks += sum(map(int, fields[STAT_CPU]))
    return ticks / CPU_TICKS


class Sampler:
    """One thread that reads the size of each watched gate once a second while any runs."""

    def __init__(self, proc: Path = PROC, interval: float = SAMPLE_SECONDS) -> None:
        self.proc = proc
        self.interval = interval
        self.lock = threading.Lock()
        self.watched: dict[int, str] = {}
        self.peaks: dict[str, int] = {}
        self.latest: dict[str, int] = {}
        self.thread: threading.Thread | None = None

    def watch(self, leader: int, key: str) -> None:
        with self.lock:
            self.watched[leader] = key
            if self.thread is None:
                self.thread = threading.Thread(target=self.loop, daemon=True)
                self.thread.start()

    def unwatch(self, leader: int) -> None:
        with self.lock:
            self.watched.pop(leader, None)

    def forget(self, key: str) -> None:
        with self.lock:
            self.peaks.pop(key, None)

    def peak(self, key: str) -> int | None:
        with self.lock:
            return self.peaks.get(key)

    def current(self, key: str) -> int | None:
        with self.lock:
            return self.latest.get(key)

    def sample(self, watched: dict[int, str]) -> None:
        sizes = resident_by_session(self.proc, frozenset(watched))
        latest: dict[str, int] = {}
        for leader, size in sizes.items():
            latest[watched[leader]] = latest.get(watched[leader], 0) + size
        with self.lock:
            self.latest = latest
            for key, size in latest.items():
                self.peaks[key] = max(self.peaks.get(key, 0), size)

    def loop(self) -> None:
        stop = threading.Event()
        while True:
            with self.lock:
                watched = dict(self.watched)
                if not watched:
                    self.thread = None
                    self.latest = {}
                    return
            self.sample(watched)
            stop.wait(self.interval)


SAMPLER = Sampler()


def scheduling(
    root: Path, related: str | None
) -> tuple[
    Callable[[Group, Gate], int | None], Callable[[Group, Gate], int | None] | None
]:
    """What the scheduler reads: recorded peaks and the size of a running gate, only where this system can measure them."""
    if measurable(SAMPLER.proc):
        return gate_peaks(root, related), lambda group, gate: SAMPLER.current(
            gate_key(group, gate, related)
        )
    return lambda _group, _gate: None, None


def report_peaks(root: Path, related: str | None) -> None:
    """Print the project's peak table with every gate that this run measured above it, or that it lacks."""
    if related is not None or not measurable(SAMPLER.proc):
        return
    seeds = project_peaks(root)
    with SAMPLER.lock:
        measured = {key: size for key, size in SAMPLER.peaks.items() if "@" not in key}
    low = {
        key: size
        for key, size in measured.items()
        if size > seeds.get(key, 0) * LOW_PERCENT // 100
    }
    if not low:
        return
    table = {name: size // MIB for name, size in seeds.items()}
    table.update({key: -(-size // MIB) for key, size in low.items()})
    print(
        f"Gate peak memory (MiB) is missing or low in {PEAKS_FILE}; with right values "
        f"the scheduler runs more gates at once. Save this as that file:\n"
        f"{json.dumps(table, indent=2, sort_keys=True)}",
        flush=True,
    )


@contextmanager
def tracking(key: str) -> Generator[None]:
    """Commands that this thread starts count toward the size of gate `key`; its peak waits in `MEASURED` for the record."""
    if not measurable(SAMPLER.proc):
        yield
        return
    SAMPLER.forget(key)
    process_group.TRACKING.key = key
    try:
        yield
    finally:
        del process_group.TRACKING.key
        if peak := SAMPLER.peak(key):
            MEASURED[key] = peak
