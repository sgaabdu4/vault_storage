"""Whether two captures open the same state so that a finding at a position can be compared, and what to do when they do not."""

from collections.abc import Mapping, Sequence
from typing import cast


def state_key(record: Mapping[str, object]) -> tuple[object, ...]:
    replay = record.get("replay")
    if isinstance(replay, dict) and (
        steps := replay.get("steps_hash") or replay.get("steps")
    ):
        return ("hash" if replay.get("steps_hash") else "steps", steps)
    return ("measured",) if record.get("steps") else ("plain",)


def replay_opening(record: Mapping[str, object]) -> tuple[str, bool] | None:
    from urllib.parse import urlsplit

    from route_privacy import route_location

    replay = record.get("replay")
    if not isinstance(replay, dict):
        return None
    url = replay.get("url")
    opening = replay.get("opening")
    if isinstance(url, str) and opening == "plain-batch" and not replay.get("steps"):
        return route_location(urlsplit(url)), True
    if isinstance(url, str) and opening == "fresh" and replay.get("steps"):
        return route_location(urlsplit(url)), False
    return None


def _blocking_steps(record: Mapping[str, object]) -> list[str]:
    """The noted hand steps that block position proof; a start script is a start step when the record holds the hash of each one."""
    steps = record.get("navigation_steps")
    return [
        str(step)
        for step in (steps if isinstance(steps, list) else [])
        if step != "init-script" or not record.get("start_scripts")
    ]


def _needs_replay(record: Mapping[str, object], state: tuple[object, ...]) -> bool:
    return bool(
        record.get("pointer_held")
        or state[0] == "measured"
        or record.get("route_redacted")
        or _blocking_steps(record)
        or (
            not record.get("manual_start")
            and not isinstance(record.get("replay"), dict)
        )
    )


def same_position_state(base: Mapping[str, object], head: Mapping[str, object]) -> bool:
    state = state_key(head)
    if (
        state != state_key(base)
        or (base.get("start_scripts") or []) != (head.get("start_scripts") or [])
        or _needs_replay(head, state)
        or _needs_replay(base, state)
    ):
        return False
    before, after = replay_opening(base), replay_opening(head)
    if (isinstance(base.get("replay"), dict) and before is None) or (
        isinstance(head.get("replay"), dict) and after is None
    ):
        return False
    if state[0] == "plain":
        return (before or (base.get("manual_start"), False)) == (
            after or (head.get("manual_start"), False)
        )
    return before is not None and before == after


def has_position(findings: Sequence[Mapping[str, object]]) -> bool:
    return any(item.get("element_path") for item in findings)


def position_replay_recovery(
    record: Mapping[str, object],
    findings: Sequence[Mapping[str, object]],
    *,
    base: Mapping[str, object] | None = None,
) -> str:
    if not has_position(findings):
        return ""
    for capture in (record, base):
        if capture is None:
            continue
        state = state_key(capture)
        if not _needs_replay(capture, state) and (
            not isinstance(capture.get("replay"), dict)
            or replay_opening(capture) is not None
        ):
            continue
        noted = _blocking_steps(capture)
        if noted and not capture.get("steps") and not capture.get("pointer_held"):
            again = (
                " A record from before start-script hashes cannot prove it: capture both revisions again."
                if "init-script" in noted
                else ""
            )
            return (
                f"The noted steps {', '.join(noted)} block position proof.{again} If the base has the same structural findings, "
                f"measure both revisions the same way: a fresh session set to {capture.get('width')} × {capture.get('viewport_height')} px "
                "before the open, one open of the URL with the same start scripts, no wait, reload or other step, then `browser measure`. "
                "Use `hard-eng.py browser signin <role> --session <new-name>` for a saved sign-in on both revisions. "
                "Otherwise, fix the screen and capture it again."
            )
        steps = [
            *cast(list[str], capture.get("steps") or []),
            *cast(list[str], capture.get("navigation_steps") or []),
        ]
        if capture.get("viewport_height") not in (None, 900):
            return (
                f"Replay captures use a 900 px viewport height. If a URL opens the same state directly, measure both revisions "
                f"at {capture.get('width')} × {capture['viewport_height']} px from that URL. Otherwise, fix the screen and capture it again."
            )
        if capture.get("pointer_held") or any(
            verb not in ("click", "find click", "wait") for verb in steps
        ):
            return (
                "A states file can replay clicks and waits. If the base has the same structural findings, "
                "capture both revisions from a matching URL that opens this state or reaches it with clicks and waits. "
                "Otherwise, fix the screen and capture it again."
            )
        return (
            "If the base has the same structural findings, recapture both revisions with "
            "`python3 .hooks/hard-eng.py browser capture --states <file> --session <fresh-name>` using the same starting route and steps. "
            "Use the same signed-in role and routes and click selectors that can be retained. Otherwise, fix the screen and capture it again."
        )
    if (
        base is not None
        and same_location(base, record)
        and (
            state_key(base)[0] != state_key(record)[0]
            or isinstance(base.get("replay"), dict)
            != isinstance(record.get("replay"), dict)
        )
    ):
        return (
            "If the base has the same structural findings, recapture both revisions using the same opening method. "
            "Run browser capture from fresh sessions on both revisions, or open the same route directly in each fresh session and run browser measure."
        )
    return ""


def same_location(base: Mapping[str, object], head: Mapping[str, object]) -> bool:
    return all(
        base.get(name) == head.get(name)
        for name in ("route", "width", "viewport_height")
    )
