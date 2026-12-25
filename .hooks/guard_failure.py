"""The answer of the command hook when its guards fail: an error, no answer in time, or a Python that is too old for them. Loaded only then, so it and what it uses must load on Python 3.8."""

from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from types import CodeType

HOOKS = Path(__file__).resolve().parent
LOGGER = logging.getLogger(__name__)
MAY = "it may land a change, skip a Git hook or stop a process by name"
FLOOR = re.compile(r"^PYTHON_FLOOR = \((\d+), (\d+)\)", re.MULTILINE)
ESCAPES = re.compile(r"\\(?:u([0-9a-fA-F]{4})|(.))", re.DOTALL)
SPACE_LETTERS = {"n": "\n", "t": "\t", "r": "\r", "f": "\f", "b": "\b"}
OBJECTS = re.compile(r'\{(?=\s*")')
MARKS = re.compile(r"\\\n|['\"\\]")
NAMED = (
    (r"no-veri|hookspath|e-section|pkill|killall|glab|merge_request", ""),
    ("commit", r"\s-[a-z]*n"),
    ("pgrep", r"kill"),
    (r"\bgh\b", r"merge(?!d)|enqueue|\balias\b|\bapi\b|[$`{]"),
)


def _codes(error: BaseException) -> list[CodeType]:
    """The code of each call that the error came through, from the outside in."""
    codes: list[CodeType] = []
    trace = error.__traceback__
    while trace is not None:
        codes.append(trace.tb_frame.f_code)
        trace = trace.tb_next
    return codes


def _broken_file(error: BaseException) -> str:
    """The Hard Eng file that holds the error, as a path in the project."""
    names = [getattr(error, "filename", None)]
    names += [code.co_filename for code in _codes(error)]
    if isinstance(error, ImportError):
        names.append(error.path)
    own = [
        name for name in names if isinstance(name, str) and Path(name).parent == HOOKS
    ]
    if isinstance(error, SyntaxError) and own and own[0] == names[0]:
        return f".hooks/{Path(own[0]).name}"
    return f".hooks/{Path(own[-1]).name}" if own else "a file in .hooks"


def _repair(error: BaseException) -> str:
    """What is broken and how to put it right."""
    if any(code.co_name == "_compile_bytecode" for code in _codes(error)):
        return "a compiled file is broken: remove the folder .hooks/__pycache__"
    return f"{_broken_file(error)} is broken: restore it"


def _floor() -> re.Match[str] | None:
    """The oldest Python in the entry file, or None when that file cannot be read."""
    try:
        return FLOOR.search((HOOKS / "hard-eng.py").read_text())
    except (OSError, ValueError):
        return None


def _reason(error: BaseException, command: str, late: bool) -> str:
    floor = _floor()
    here = sys.version_info[:2]
    if late:
        return f"Hard Eng's guards did not finish reading this command in time, and {MAY}. Run it as shorter commands, one at a time. If it is already short, the machine is busy: run it again."
    if floor and here < (int(floor[1]), int(floor[2])):
        quoted = "Write it without `$'...'`. " if "$'" in command else ""
        return f"Hard Eng needs Python {floor[1]}.{floor[2]} or later, but python3 here is {here[0]}.{here[1]}. Its guards could not read this command, and {MAY}. {quoted}The person must put Python {floor[1]}.{floor[2]} or later first on PATH for this app and restart it; a PATH set in the command does not help."
    if isinstance(error, json.JSONDecodeError):
        return f"Hard Eng's guards could not read this call, because its JSON is not complete or not right, and {MAY}. Send the command again. If it is refused again, tell the person."
    return f"Hard Eng's guards failed on this command ({type(error).__name__}), and {MAY}. Run each part as its own plain command. If a plain command is refused too, {_repair(error)}, or tell the person."


def _command(payload: dict[str, object]) -> str:
    """The command of the call, for a guard module that does not load and so cannot read the call."""
    call = payload.get("toolCall", payload)
    given = call.get("args", call.get("tool_input")) if isinstance(call, dict) else None
    texts = (
        [given.get("command"), given.get("CommandLine")]
        if isinstance(given, dict)
        else []
    )
    return "\n".join(text for text in texts if isinstance(text, str))


def _named(text: str) -> bool:
    """Whether a command holds the words of a landing, a skipped hook or a kill by name, for a guard module that does not load."""
    command = text.lower()
    bare = MARKS.sub("", command)
    return "$'" in command or any(
        re.search(first, bare) and re.search(second, bare) for first, second in NAMED
    )


def _unescaped(text: str) -> str:
    """The text of a call that is no JSON, with each JSON escape as its letter and without the braces that open its objects, which are no marks of the shell."""
    return ESCAPES.sub(
        lambda found: (
            chr(int(found[1], 16))
            if found[1]
            else SPACE_LETTERS.get(found[2], found[2])
        ),
        OBJECTS.sub(" ", text),
    )


def _payload(text: str) -> dict[str, object] | None:
    try:
        payload = json.loads(text)
    except (ValueError, RecursionError):
        plain = text.replace("\0", "")
        command = _unescaped(plain)
        if '"toolCall"' in plain:
            call = {"name": "run_command", "args": {"CommandLine": command}}
            return {"toolCall": call}
        return {"tool_name": "Bash", "tool_input": {"command": command}}
    return payload if isinstance(payload, dict) else None


def _guard_answer(
    payload: dict[str, object], error: BaseException, agy: bool
) -> str | None:
    """The answer by the words that the guard module lists."""
    import command_guard as guard

    parsed = guard._parse_command(payload)
    if parsed is None or not guard.may_do_harm(parsed[0]):
        return None
    late = isinstance(error, guard.OutOfTimeError)
    return json.dumps(guard.deny(_reason(error, parsed[0], late), agy))


def _word_answer(
    payload: dict[str, object], error: BaseException, agy: bool
) -> str | None:
    """The answer by the short list of words, for a guard module that does not load or is not whole."""
    command = _command(payload)
    if not _named(command):
        return None
    reason = _reason(error, command, late=False)
    said = {"hookEventName": "PreToolUse", "permissionDecision": "deny"}
    return json.dumps(
        {"decision": "deny", "reason": reason}
        if agy
        else {"hookSpecificOutput": {**said, "permissionDecisionReason": reason}}
    )


def failure_answer(text: str, error: BaseException) -> str | None:
    """The refusal of a hook call whose guards failed, or None when its words can do none of what the guards must stop."""
    if (payload := _payload(text)) is None:
        return None
    agy = "toolCall" in payload
    try:
        return _guard_answer(payload, error, agy)
    except BaseException:
        LOGGER.exception("The guard module cannot judge this command.")
        return _word_answer(payload, error, agy)
