"""What a browser session remembers between steps: the input steps it took, whether its pointer is still on the page, and the init scripts of its route."""

import re
import time
from pathlib import Path

ROUTE_FLAG = "--init-script"
PLACEHOLDER = "/.hard-eng-state-"
BROWSER_ARGS = "AGENT_BROWSER_ARGS"
SESSION_NAME = re.compile(r"[\w-]+")
INPUT_VERBS = frozenset(
    {
        "click",
        "dblclick",
        "type",
        "fill",
        "press",
        "tap",
        "key",
        "keydown",
        "keyup",
        "check",
        "uncheck",
        "select",
        "drag",
        "upload",
        "download",
    }
)
TARGET_WORDS = {"drag": 2}
KEYBOARD_INPUT = frozenset({"type", "inserttext"})
MOUSE_INPUT = frozenset({"down", "up"})
FIND_LOCATORS = frozenset(
    {"role", "text", "label", "placeholder", "alt", "title", "testid", "first", "last"}
)
MAX_ACTIONS = 500
OPENED = "opened "
VALUE_OPTIONS = frozenset(
    [
        "--profile",
        "--restore-save",
        "--restore-check-url",
        "--restore-check-text",
        "--restore-check-fn",
        "--session-name",
        "--state",
        "--headers",
        "--namespace",
        "--executable-path",
        "--extension",
        "--enable",
        "--args",
        "--user-agent",
        "--proxy",
        "--proxy-bypass",
        "--ca-cert",
        "--hide-scrollbars",
        "--provider",
        "-p",
        "--device",
        "--screenshot-dir",
        "--screenshot-quality",
        "--screenshot-format",
        "--input-mode",
        "--cdp",
        "--cdp-headers",
        "--color-scheme",
        "--download-path",
        "--max-output",
        "--allowed-domains",
        "--capture",
        "--action-policy",
        "--confirm-actions",
        "--idle-timeout",
        "--engine",
        "--model",
        "--config",
    ]
)
SWITCH_OPTIONS = frozenset(
    [
        "--ignore-https-errors",
        "--no-ca-cert",
        "--use-system-ca",
        "--allow-file-access",
        "--json",
        "--annotate",
        "--headed",
        "--webgpu",
        "--no-webmcp",
        "--auto-connect",
        "--no-auto-connect",
        "--pin-tab",
        "--no-pin-tab",
        "--content-boundaries",
        "--confirm-interactive",
        "--no-auto-dialog",
        "--relaunch",
        "-v",
        "--verbose",
        "-q",
        "--quiet",
        "--debug",
    ]
)


def _after_options(steps: list[str]) -> list[str]:
    while steps:
        flag, inline, _ = steps[0].partition("=")
        if flag in VALUE_OPTIONS:
            steps = steps[1 if inline else 2 :]
        elif flag in SWITCH_OPTIONS:
            explicit = not inline and steps[1:2] in (["true"], ["false"])
            steps = steps[2 if explicit else 1 :]
        else:
            break
    return steps


def _session_command(argv: list[str]) -> tuple[str, list[str]] | None:
    words = _after_options(argv)
    if words[:1] == ["--session"]:
        session, steps = (words[1] if len(words) > 1 else ""), words[2:]
    elif words and words[0].startswith("--session="):
        session, steps = words[0].removeprefix("--session="), words[1:]
    else:
        return None
    return (session, _after_options(steps)) if SESSION_NAME.fullmatch(session) else None


def pointer_mark(argv: list[str]) -> tuple[str, bool] | None:
    """The session and whether the pointer stays on the page after a step: a hover or a mouse move keeps it, a click, a tap, a drag, a mouse button or a new page moves it away; any other step leaves it as it was."""
    if (found := _session_command(argv)) is None:
        return None
    session, steps = found
    verb = steps
    if steps[:1] == ["find"]:
        verb = steps[4:] if steps[1:2] == ["nth"] else steps[3:]
    match verb:
        case ["hover", *_] | ["mouse", "move", *_]:
            return session, True
        case [("click" | "dblclick" | "tap" | "drag" | "open"), *_]:
            return session, False
        case ["mouse", ("down" | "up"), *_]:
            return session, False
    return None


def _action_verb(steps: list[str]) -> str | None:
    match steps:
        case [verb, *_] if verb in INPUT_VERBS:
            return verb
        case ["keyboard", kind, *_] if kind in KEYBOARD_INPUT:
            return f"keyboard {kind}"
        case ["mouse", kind, *_] if kind in MOUSE_INPUT:
            return f"mouse {kind}"
        case ["find", locator, _, verb, *_] if (
            locator in FIND_LOCATORS and verb in INPUT_VERBS
        ):
            return f"find {verb}"
        case ["find", "nth", _, _, verb, *_] if verb in INPUT_VERBS:
            return f"find {verb}"
    return None


def _target_digest(verb: str, steps: list[str]) -> str:
    """The hash of the words that name a step's target, never its typed text or chosen value; typing on the keyboard and a mouse button name no target."""
    import hashlib
    import json

    if verb.startswith(("keyboard ", "mouse ")):
        return ""
    if verb.startswith("find "):
        at = 4 if steps[1] == "nth" else 3
        rest = steps[at + 1 :]
        named = (
            rest[rest.index("--name") : rest.index("--name") + 2]
            if "--name" in rest
            else []
        )
        target = [*steps[: at + 1], *named]
    else:
        target = steps[: TARGET_WORDS.get(verb, 1) + 1]
    return hashlib.sha256(json.dumps(target).encode()).hexdigest()


def actions_file(folder: Path, session: str) -> Path:
    return folder / f"actions-{session}.log"


def opened_route(url: str) -> str:
    from urllib.parse import urlsplit

    from route_privacy import capture_location

    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or parts.username is not None
        or parts.password is not None
    ):
        return ""
    route, redacted = capture_location(url)
    return "" if redacted else route


def position_file(folder: Path, session: str) -> Path:
    return folder / f"position-{session}.txt"


def note_navigation(folder: Path, session: str, step: str) -> None:
    if not SESSION_NAME.fullmatch(session):
        return
    try:
        with position_file(folder, session).open("a") as handle:
            handle.write(f"{step}\n")
    except OSError:
        return


def _note_position(
    folder: Path, session: str, steps: list[str], stamp: int, reused: bool
) -> None:
    match steps:
        case ["open", *arguments] if operands := _after_options(arguments):
            path = position_file(folder, session)
            exists = path.is_file()
            ready = exists and path.stat().st_size == 0
            if (reused or exists) and not ready:
                note_navigation(folder, session, "navigation")
                note_navigation(folder, session, f"{OPENED}{stamp}")
            else:
                path.write_text(f"{stamp} {opened_route(operands[0])}\n")
        case ["tab", operation, *_] if operation != "list":
            note_navigation(folder, session, "tab")
        case ["reload" | "back" | "forward", *_]:
            note_navigation(folder, session, "navigation")
        case ["scroll" | "scrollintoview", *_] | ["mouse", "wheel", *_]:
            note_navigation(folder, session, "scroll")
        case [("eval" | "wait") as verb, *_]:
            note_navigation(folder, session, verb)
        case ["set", ("viewport" | "device" | "media") as setting, *_]:
            _note_setting(folder, session, setting, reused)
        case ["network", "route" | "unroute", *_] | [
            "set",
            "headers" | "offline" | "credentials",
            *_,
        ]:
            note_navigation(folder, session, "network")
        case (
            ["focus", *_]
            | ["find", _, _, "focus", *_]
            | ["find", "nth", _, _, "focus", *_]
        ):
            note_navigation(folder, session, "focus")


def _note_setting(folder: Path, session: str, setting: str, reused: bool) -> None:
    if setting != "viewport":
        note_navigation(folder, session, setting)
        return
    path = position_file(folder, session)
    if path.is_file() and path.stat().st_size > 0:
        note_navigation(folder, session, "resize")
    elif not reused:
        path.touch()


def _note_launch_context(folder: Path, session: str, argv: list[str]) -> None:
    from os import environ

    from browser import INIT_SCRIPTS

    options = {word.partition("=")[0] for word in argv}
    if "--color-scheme" in options:
        note_navigation(folder, session, "media")
    if "--device" in options:
        note_navigation(folder, session, "device")
    if options.intersection(("--headers", "--proxy", "--proxy-bypass")):
        note_navigation(folder, session, "network")
    if "--user-agent" in options:
        note_navigation(folder, session, "user-agent")
    if options.intersection(
        ("--args", "--config", "--profile", "--cdp", "--auto-connect")
    ) or environ.get(BROWSER_ARGS):
        note_navigation(folder, session, "browser-args")
    if environ.get(INIT_SCRIPTS):
        note_navigation(folder, session, "init-script")


def record_action(
    folder: Path, argv: list[str], *, reused: bool = False, manual: bool = True
) -> None:
    """Note the time of a step that commits input and record the context of manual commands."""
    try:
        if (found := _session_command(argv)) is None:
            return
        session, steps = found
        stamp = time.time_ns() // 1_000_000
        if verb := _action_verb(steps):
            with actions_file(folder, session).open("a") as handle:
                handle.write(f"{stamp} {verb}\t{_target_digest(verb, steps)}\n")
        elif manual:
            _note_position(folder, session, steps, stamp, reused)
        if manual:
            _note_launch_context(folder, session, argv)
    except (OSError, ValueError):
        return


def pointer_file(folder: Path, session: str) -> Path:
    return folder / f"pointer-{session}.txt"


def record_pointer(folder: Path, argv: list[str]) -> None:
    """Note whether the last pointer step of the session left the pointer on the page; a failure here never touches the step."""
    mark = pointer_mark(argv)
    if mark is None:
        return
    try:
        pointer_file(folder, mark[0]).write_text("held\n" if mark[1] else "moved\n")
    except OSError:
        return


def forget_session(folder: Path, session: str) -> None:
    """Drop what a closed or unopened session left: its init scripts and its pointer note."""
    route_file(folder, session).unlink(missing_ok=True)
    pointer_file(folder, session).unlink(missing_ok=True)
    position_file(folder, session).unlink(missing_ok=True)
    restore_marker(folder, session).unlink(missing_ok=True)


def restore_marker(folder: Path, session: str) -> Path:
    return folder / f"restore-{session}"


def pointer_held(folder: Path, session: str) -> bool:
    """Whether the last hover or mouse move of the session still holds the pointer on the page."""
    if not SESSION_NAME.fullmatch(session):
        return False
    try:
        return pointer_file(folder, session).read_text() == "held\n"
    except OSError:
        return False


def _action_rows(folder: Path, session: str) -> list[tuple[int, str, str]]:
    if not SESSION_NAME.fullmatch(session):
        return []
    try:
        lines = actions_file(folder, session).read_text().splitlines()
    except OSError:
        return []
    found: list[tuple[int, str, str]] = []
    for line in lines[-MAX_ACTIONS:]:
        stamp, _, noted = line.partition(" ")
        verb, _, target = noted.partition("\t")
        if stamp.isdigit() and verb:
            found.append((int(stamp), verb, target))
    return found


def session_actions(folder: Path, session: str) -> list[tuple[int, str]]:
    return [(stamp, verb) for stamp, verb, _ in _action_rows(folder, session)]


def noted_steps(folder: Path, session: str, after: float) -> dict[str, list[str]]:
    """The input steps after `after`: each verb, and the digest of each input step's target words (empty for keyboard typing and mouse buttons), at most the noted limit."""
    from browser import MAX_NOTED_STEPS

    rows = [
        (verb, target)
        for stamp, verb, target in _action_rows(folder, session)
        if stamp > after
    ][-MAX_NOTED_STEPS:]
    return {
        "steps": [verb for verb, _ in rows],
        "step_targets": [target for _, target in rows],
    }


def session_position(
    folder: Path,
    session: str,
    loaded_at: float,
) -> tuple[str, int, list[str]]:
    if not SESSION_NAME.fullmatch(session):
        return "", 0, []
    try:
        lines = position_file(folder, session).read_text().splitlines()
    except OSError:
        return "", 0, []
    if not lines:
        return "", 0, []
    if route_scripts(folder, session):
        lines.append("init-script")
    stamp, _, route = lines[0].partition(" ")
    markers = lines[1:] if stamp.isdigit() else lines
    context = [step for step in dict.fromkeys(markers) if not step.startswith(OPENED)]
    if not stamp.isdigit() or int(stamp) >= loaded_at:
        return "", 0, context
    return route, int(stamp), context


def _opened_after(folder: Path, session: str, loaded_at: float) -> bool:
    """Whether a later `open` of the session loaded no page, such as one that changes only the part after the `#`."""
    try:
        lines = position_file(folder, session).read_text().splitlines()
    except OSError:
        return False
    stamps = [line.removeprefix(OPENED) for line in lines if line.startswith(OPENED)]
    return any(stamp.isdigit() and int(stamp) > loaded_at for stamp in stamps)


def loaded_address(loaded: str, measured: str) -> str:
    """The address of the last load without each part that the page took out of its own address since, such as a sign-in code."""
    from urllib.parse import urlsplit

    before, now = urlsplit(loaded), urlsplit(measured)
    kept = set(before.query.split("&")) <= set(now.query.split("&"))
    part = before.fragment
    if part != now.fragment:
        part = part.partition("?")[0] if part.startswith(("/", "!/")) else ""
    return before._replace(query=before.query if kept else "", fragment=part).geturl()


def route_file(folder: Path, session: str) -> Path:
    return folder / f"init-scripts-{session}.txt"


def route_scripts(folder: Path, session: str) -> list[str]:
    """The init scripts that the steps of this session named with `--init-script`; the browser tool keeps one set for a session and starts the page again when a later step names another set, so each step gets all of them."""
    if not SESSION_NAME.fullmatch(session):
        return []
    try:
        return route_file(folder, session).read_text().splitlines()
    except OSError:
        return []


def measure_start(
    folder: Path, session: str, loaded_at: float, manual: bool, loaded: object
) -> tuple[str | None, int, list[str], list[str] | None, str]:
    """Where a hand session opened, when, its noted context, the hashes of its start scripts and the address of its last load, empty when a later `open` loaded nothing; a capture has none of them."""
    if not manual:
        return None, 0, [], None, ""
    route, opened_at, context = session_position(folder, session, loaded_at)
    return (
        route,
        opened_at,
        context,
        start_script_hashes(route_scripts(folder, session)),
        "" if _opened_after(folder, session, loaded_at) else str(loaded or ""),
    )


def start_script_hashes(route: list[str]) -> list[str] | None:
    """The SHA-256 of each start script that the page runs, in `checkout_space` order: those of the environment, then those of the route; Hard Eng's own hold script is left out. None when one cannot be read."""
    import hashlib
    from os import environ

    from browser import INIT_SCRIPTS

    names = [*environ.get(INIT_SCRIPTS, "").split(","), *route]
    try:
        return [
            hashlib.sha256(Path(name).read_bytes()).hexdigest()
            for name in dict.fromkeys(name for name in names if name)
        ]
    except OSError:
        return None


def split_route_scripts(steps: list[str]) -> tuple[list[str], list[str]]:
    """The steps without their `--init-script` flags, and the script files that those flags named."""
    kept: list[str] = []
    files: list[str] = []
    steps_iter = iter(steps)
    for step in steps_iter:
        if step == ROUTE_FLAG:
            files.append(next(steps_iter, ""))
        elif step.startswith(f"{ROUTE_FLAG}="):
            files.append(step.removeprefix(f"{ROUTE_FLAG}="))
        else:
            kept.append(step)
    return kept, files


def keep_route_scripts(folder: Path, session: str, files: list[str]) -> None:
    """Save the init scripts of a session's route, as full paths, so every later step of the session runs them with the request delay."""
    missing = [name for name in files if not name or not Path(name).is_file()]
    if missing:
        raise ValueError(
            f"the init script {missing[0] or '(no file named)'} cannot run: it is not a file. "
            "Name an existing file after --init-script"
        )
    if not SESSION_NAME.fullmatch(session):
        raise ValueError("--init-script needs a valid --session name")
    saved = dict.fromkeys(
        [
            *route_scripts(folder, session),
            *(str(Path(name).resolve()) for name in files),
        ]
    )
    route_file(folder, session).write_text("\n".join(saved) + "\n")
