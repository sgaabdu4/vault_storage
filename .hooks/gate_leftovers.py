"""Stop what a gate left running at its limit: a browser daemon starts its own session, so the end of the gate's process group does not reach it."""

import os
import signal
import subprocess
from contextlib import suppress
from pathlib import Path

from process_group import GATE_RUN, Process, process_table

ROUNDS = 3


def listed_words(command: str, listed: str) -> list[str]:
    """The environment words that `ps -E` prints after a command; none when the line is not of that command."""
    return listed.removeprefix(command).split() if listed.startswith(command) else []


def environments(rows: list[Process]) -> dict[int, list[str]]:
    """The NAME=value words that each process started with, as far as this user may read them; a Mac has no /proc, so there `ps` prints them."""
    if Path("/proc/self/environ").exists():
        found = {}
        for row in rows:
            with suppress(OSError):
                text = Path(f"/proc/{row.pid}/environ").read_bytes()
                found[row.pid] = text.decode(errors="replace").split("\0")
        return found
    output = subprocess.run(
        ["ps", "-AEwwo", "pid=,command="], check=True, capture_output=True, text=True
    ).stdout
    listed = {
        int(pid): command
        for line in output.splitlines()
        for pid, _, command in [line.strip().partition(" ")]
    }
    return {
        row.pid: listed_words(row.command, listed.get(row.pid, "").lstrip())
        for row in rows
    }


def carries(words: list[str], folder: str) -> bool:
    return any(
        name == GATE_RUN and folder in value.split(os.pathsep)
        for name, _, value in (word.partition("=") for word in words)
    )


def leftovers(folder: str) -> set[int]:
    """The processes that got the gate's own folder in their environment, which only the gate's processes hand on, and each process that those started: a browser can clear or write over its environment."""
    rows = process_table()
    known = environments(rows)
    mine = {row.pid for row in rows if carries(known.get(row.pid, []), folder)}
    while more := {row.pid for row in rows if row.parent in mine} - mine:
        mine |= more
    return mine


def stop_leftovers(folder: str) -> int:
    """Kill each process that is proved to belong to the gate of this folder and count them; a second round finds what one started meanwhile."""
    stopped: set[int] = set()
    for _ in range(ROUNDS):
        if not (mine := leftovers(folder)):
            break
        for pid in mine:
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
                stopped.add(pid)
    return len(stopped)


def leftovers_note(folder: str) -> str:
    count = stop_leftovers(folder)
    if not count:
        return ""
    return f"Hard Eng stopped {count} process{'es' * (count != 1)} that this gate left running at its limit.\n"
