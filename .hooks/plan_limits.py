"""The wall-clock limits of setup's plan step and of the pinned formatter inside it, and the load that lengthens a wall limit."""

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Generator
    from contextlib import AbstractContextManager

PLAN_SECONDS = "HARD_ENG_PLAN_SECONDS"
PLAN_FACTOR = "HARD_ENG_PLAN_FACTOR"


def machine_load() -> tuple[float, int]:
    """The load of the last minute and the number of cores; a system that tells no load is not busy."""
    cores = os.cpu_count() or 1
    try:
        return os.getloadavg()[0], cores
    except (AttributeError, OSError):
        return 0.0, cores


def plan_limit(seconds: float | None, environment: dict[str, str]) -> float:
    """A caller's plan limit as given; else the installer's 60 s, longer by the load per core up to 10 times. A busy machine only lengthens these wall limits: nothing waits for, gates on or refuses by load."""
    environment.pop(PLAN_FACTOR, None)
    if seconds is not None:
        environment[PLAN_SECONDS] = f"{seconds:g}"
        return seconds
    load, cores = machine_load()
    if (factor := min(10, load / cores)) <= 1:
        return 60
    environment[PLAN_FACTOR] = f"{factor:g}"
    print(
        f"Hard Eng update: this machine is busy (load {load:g} on {cores} cores), so the plan step "
        f"may take up to {60 * factor:g} s and its formatter up to {45 * factor:g} s.",
        file=sys.stderr,
        flush=True,
    )
    return 60 * factor


def formatter_deadline(started: float) -> float:
    """The formatter ends 15 s before a caller's plan limit; in the installer's own plan it gets 45 s times the busy-machine factor."""
    if seconds := os.environ.get(PLAN_SECONDS):
        return started + float(seconds) - 15
    return started + 45 * float(os.environ.get(PLAN_FACTOR) or 1)


def formatter_budget(deadline: float | None) -> "AbstractContextManager[None]":
    import signal
    import time
    from contextlib import contextmanager

    def expired(_signal: int, _frame: object) -> None:
        factor = os.environ.get(PLAN_FACTOR)
        used = f" ({45 * float(factor):g} s)" if factor else ""
        raise ValueError(
            f"the pinned formatter ran past the setup plan time budget{used}"
        )

    @contextmanager
    def within() -> "Generator[None]":
        if deadline is None:
            yield
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            expired(0, None)
        previous = signal.signal(signal.SIGALRM, expired)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        try:
            yield
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)

    return within()
