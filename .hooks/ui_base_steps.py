"""The printed commands that take a capture again, for the base steps of the local proof."""

from collections.abc import Mapping
from typing import cast

BROWSER = "python3 .hooks/hard-eng.py browser"
STEP = f"{BROWSER} --session <fresh-name>"
STEP_ARGUMENTS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(("click", "dblclick", "tap", "check", "uncheck"), ("<target>",)),
    **dict.fromkeys(("fill", "type"), ("<target>", "<text>")),
    "select": ("<target>", "<value>"),
    "drag": ("<target>", "<to>"),
    **dict.fromkeys(("upload", "download"), ("<target>", "<file>")),
    **dict.fromkeys(("press", "key", "keydown", "keyup"), ("<key>",)),
    **dict.fromkeys(("keyboard type", "keyboard inserttext"), ("<text>",)),
    **dict.fromkeys(("mouse down", "mouse up"), ()),
}


def _step_command(step: str) -> str:
    """The command of one noted hand step, with a quoted place for each word that the record does not keep."""
    import shlex

    verb, words = step, STEP_ARGUMENTS.get(step, ())
    if step.startswith("find "):
        action = step.removeprefix("find ")
        verb = f"find {shlex.quote('<locator>')} {shlex.quote('<value>')} {action}"
        words = STEP_ARGUMENTS.get(action, ())[1:]
    return " ".join([STEP, verb, *map(shlex.quote, words)])


def _hand_steps(head: Mapping[str, object], name: str, route: object, ring: str) -> str:
    """The commands that repeat a hand measure. The window size, the sign-in file and the start scripts come first: the first command opens the browser, and a size change after the page opens is noted as a resize."""
    import shlex

    scripts = cast(list[object], head.get("start_scripts") or [])
    steps = cast(list[object], head.get("steps") or [])
    launch = f" --init-script {shlex.quote('<file>')}" * len(scripts)
    commands = [
        f"{STEP}{launch} set viewport {head.get('width')} {head.get('viewport_height') or 900}",
        f"{STEP} open {shlex.quote(f'<url>{route}')}",
        *(_step_command(str(step)) for step in steps),
        f"{BROWSER} measure --session <fresh-name> --name {name}{ring}",
        f"{STEP} close",
    ]
    notes = [
        "use one new name for every `<fresh-name>`",
        "when the page needs a sign-in, put `--state '<file>'` before `set`",
    ]
    if scripts:
        notes.append(
            "give `--init-script` the same start scripts as the head capture, in the same order"
        )
    if steps:
        notes.append(
            "the record keeps no target of a step, so replace each place such as `'<target>'`, its quotes included, "
            "with the word exactly as the head capture command quoted it; before a target such as `@e1`, run `snapshot` in the same session"
        )
    if any(str(step).startswith("find ") for step in steps):
        notes.append("a `find` step takes `--name` or `nth` as the head capture did")
    return f"run {', then '.join(f'`{c}`' for c in commands)} ({'; '.join(notes)})"


def _hand_start(head: Mapping[str, object]) -> object:
    """The route that a hand measure opens again: the page that its last load opened, since the record repeats only the steps after that load. With no other step before the measure, or in a record without that page, it is the start of the session, or the measured page when a step before the load can have led there."""
    from browser_notes import INPUT_VERBS

    before = cast(list[object], head.get("navigation_steps") or [])
    if (loaded := head.get("loaded_route")) and set(before) - {"init-script"}:
        return loaded
    leads = INPUT_VERBS | {"navigation"}
    moved = any(str(step).removeprefix("find ") in leads for step in before)
    return (None if moved else head.get("manual_start")) or head.get("route")


def capture_step(
    head: Mapping[str, object],
    name: str,
    positional: bool,
    lead: int | None = None,
    *,
    ring: str = "",
) -> str:
    import shlex

    route = head.get("route")
    if positional:
        from ui_position import replay_opening

        opening = replay_opening(head)
        route = opening[0] if opening else head.get("manual_start") or route
    name = shlex.quote(name)
    same = "the same start scripts as the head capture"
    scripts = bool(head.get("start_scripts"))
    env = ""
    if scripts:
        from browser import INIT_SCRIPTS

        env = f"with `{INIT_SCRIPTS}` set to {same}, "
    replay = head.get("replay")
    if isinstance(replay, dict) and (replay.get("steps") or replay.get("steps_hash")):
        setup = "the same starting route and steps" if positional else "the same steps"
        if lead is not None:
            setup = (
                f"the same starting route and only the steps before click {lead + 1}"
            )
        return (
            f"{env}run `python3 .hooks/hard-eng.py browser capture --states <file> --session <fresh-name>{ring}` "
            f"using a states file entry named {name} with {setup}, "
            "with `--state <file>` when the page needs a sign-in"
        )
    if (
        head.get("steps")
        or head.get("viewport_height") not in (None, 900)
        or (positional and head.get("manual_start"))
    ):
        return _hand_steps(head, name, _hand_start(head), ring)
    return (
        f"{env}run `python3 .hooks/hard-eng.py browser capture {shlex.quote(f'<url>{route}')} --session <fresh-name> --name {name}{ring}`, "
        "with `--state <file>` when the page needs a sign-in"
    )
