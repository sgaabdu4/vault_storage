"""#1135: two agent sessions in one checkout. The later one is warned at start; when every change at the earlier one's Stop is a new file from after the later one started, Stop names the files and runs no check."""

import json
from pathlib import Path

START_WARNING = (
    "Another agent session used this checkout in the last 30 minutes. "
    "If you are a delegated session, work in your own worktree."
)


def _saved(state: Path) -> dict[str, object]:
    try:
        saved = json.loads(state.read_text())
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _started(saved: dict[str, object]) -> float:
    started = saved.get("started")
    return float(started) if isinstance(started, int | float) else 0.0


def later_notice(
    state: Path, siblings: list[str], names: list[str], new: set[str]
) -> str | None:
    """The Stop notice when every change is a new untracked file that a later live session did not find at its start; None runs the check."""
    started = _started(_saved(state))
    later = [
        saved for saved in map(_saved, map(Path, siblings)) if _started(saved) > started
    ]
    dirty = [saved.get("dirty") for saved in later]
    found = {name for listed in dirty if isinstance(listed, dict) for name in listed}
    if not later or not names or any(n not in new or n in found for n in names):
        return None
    return (
        f"Hard Eng: no code checks run. Every change is a new file from after a later "
        f"agent session started in this checkout, which checks them: {', '.join(sorted(names))}."
    )
