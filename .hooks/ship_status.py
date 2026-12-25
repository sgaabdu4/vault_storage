"""`ship --status`: the steps left before this branch merges, each with the time its last run took, so a status reply quotes measured times and never guesses."""

import json
import subprocess
import time
from pathlib import Path

TIMES = "hard-eng-step-times.json"
CHECK = "check --plan-stage Complete"
STEPS = ("look", "challenge", CHECK, "ship --stage ready", "ship --stage merge")
NOT_DONE = "look (not done)"
COMMANDS = {
    "look": "look <After screenshots of this commit>",
    "ship --stage ready": "ship --pr <PR> --stage ready",
    "ship --stage merge": "ship --pr <PR> --stage merge",
}
NOTES = {
    "ship --stage merge": ". Run it only after the person approves the merge in "
    "this session, or when a project rule allows it."
}


def times_file(root: Path, common: Path | None = None) -> Path:
    if common is None:
        common = Path(
            subprocess.check_output(
                ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                cwd=root,
                text=True,
            ).strip()
        )
    return common / TIMES


def recorded(root: Path, common: Path | None = None) -> dict[str, float]:
    try:
        saved = json.loads(times_file(root, common).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {
        step: float(seconds)
        for step, seconds in saved.items()
        if isinstance(seconds, int | float) and not isinstance(seconds, bool)
    }


def record_step(
    root: Path, step: str, seconds: float, common: Path | None = None
) -> None:
    """Keep the time of the last finished run of a step, for every checkout of the project."""
    path = times_file(root, common)
    saved = recorded(root, path.parent)
    saved[step] = round(seconds, 1)
    temporary = path.with_name(f"{TIMES}.{time.monotonic_ns()}")
    temporary.write_text(json.dumps(saved))
    temporary.replace(path)


def check_run(root: Path, head: str) -> tuple[bool, float | None]:
    """Whether the last passing full check was of this head, and how long it took: from its start time in the pass record to the time the record was written."""
    from process_group import PASSED_FILE, state_path

    path = state_path(root, PASSED_FILE)
    try:
        saved = json.loads(path.read_text())
        took = path.stat().st_mtime - float(saved["time"])
    except (OSError, ValueError, KeyError, TypeError):
        return False, None
    return saved.get("head") == head, took if took >= 0 else None


def shipped(root: Path, head: str) -> bool:
    folder = (
        root
        / subprocess.check_output(
            ["git", "rev-parse", "--git-path", "hard-eng/ship"], cwd=root, text=True
        ).strip()
    )
    for path in folder.glob("*.json") if folder.is_dir() else []:
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if saved.get("head") == head and saved.get("result") == "passed":
            return True
    return False


def reviewed(root: Path, head: str) -> bool:
    from challenge import shipping_note
    from ship_scope import ship_size

    try:
        shipping_note(root, head, verdict=ship_size(root))
    except ValueError:
        return False
    return True


def steps_left(root: Path, head: str) -> list[str]:
    from challenge_host import look_first

    done = {
        "look": not look_first(root, None),
        "challenge": reviewed(root, head),
        CHECK: check_run(root, head)[0],
        "ship --stage ready": shipped(root, head),
    }
    return [step for step in STEPS if not done.get(step, False)]


def spoken(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def status(root: Path) -> int:
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=root, text=True
    ).strip()
    times = recorded(root)
    if (took := check_run(root, head)[1]) is not None:
        times[CHECK] = took
    left = steps_left(root, head)
    print(f"Steps not done for this commit ({head[:12]}), {len(left)} in all:")
    for number, step in enumerate(left, 1):
        last = (
            f"its last timed run, on any commit, took {spoken(times[step])}"
            if step in times
            else "no run of it was timed"
        )
        if step == "look" and NOT_DONE in times:
            last = last.replace("no run", "no finished run")
            last += f"; its last run that ended not done took {spoken(times[NOT_DONE])}"
        command = COMMANDS.get(step, step)
        print(
            f"{number}. python3 .hooks/hard-eng.py {command}: {last}"
            + NOTES.get(step, "")
        )
    measured = [times[step] for step in left if step in times]
    if measured:
        unmeasured = len(left) - len(measured)
        total = spoken(sum(measured))
        print(
            f"The timed steps add up to {total}."
            + (
                f" {unmeasured} more step(s) have no timed run, so the time left is "
                f"more than {total}."
                if unmeasured
                else ""
            )
        )
    return 0
