"""What the agent's own transcript (Claude Code's session log, Codex's rollout) shows: the words the person typed in this session, and whether Hard Eng refused a merge of the agent. Hook feedback, tool results, summaries, notices and messages that the harness relays are not the person's words."""

import json
import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from gate_config import JsonObject

PERSON_LINE = re.compile(rb'"type":\s*"(?:user|UserMessage|queued_command)"')
TOOL_RESULT = re.compile(rb'"type":\s*"tool_result"').search
HUMAN = {"kind": "human"}
RELAYED = (
    '[T3 Code: the agent in T3 thread "',
    "[T3 Code: this message came through T3 Code's tools, not from the user",
    '[T3 Code: scheduled task "',
    "Delegated task node:delegated-task:",
    (
        "Note: the T3 server restarted, and this background work was cancelled "
        "before it finished."
    ),
    (
        "Note: the agent runtime process exited, and this background work was "
        "cancelled before it finished."
    ),
    (
        "Continue where you left off. Your last turn was cut short, so a command "
        "or other action it started may have finished or may still be running."
    ),
)
WATCHED = (
    ("Update on pull request #", ", which T3 Code is watching for you:", (), ("",)),
    (
        "Pull request #",
        ", so T3 Code stopped watching it.",
        (" was merged into ", " was closed without merging"),
        ("", " If it is reopened, call watch_pull_request to watch it again."),
    ),
)
LEADS = (*RELAYED, *(watched[0] for watched in WATCHED))
HEAD = min(len(lead) for lead in LEADS)
HEADS = frozenset(lead[:HEAD] for lead in LEADS)
REFUSALS = (
    (
        b" hook error: Merge refused: ",
        re.compile(rb'"(?:content|text)":\s*"PreToolUse:[^"\\\s]+\Z'),
        False,
    ),
    (
        b"rejected: policy forbids commands starting with `",
        re.compile(rb"[^`\"\\\n]{0,40}gh pr merge`"),
        True,
    ),
)


def folded(text: str) -> str:
    return " ".join(text.split()).lower()


def _relayed(start: str) -> bool:
    """True when `start` opens a message that the harness wrote. A pull request notice must fill its whole first line in the harness's form (number, link in brackets, state, closing words), because a person may open a message with `Pull request #12`."""
    if start.startswith(RELAYED):
        return True
    line = start.partition("\n")[0]
    for lead, mark, states, tails in WATCHED:
        head, found, tail = line.partition(mark)
        if not found or tail not in tails or not head.startswith(lead):
            continue
        number, _, rest = head[len(lead) :].partition(" (")
        link, _, state = rest.partition(")")
        if (
            number.isdigit()
            and link.startswith("http")
            and " " not in link
            and (state.startswith(states) if states else not state)
        ):
            return True
    return False


def _claude_text(entry: JsonObject) -> str:
    if (
        entry.get("isMeta")
        or entry.get("isSidechain")
        or entry.get("isCompactSummary")
        or ((origin := entry.get("origin")) and origin != HUMAN)
    ):
        return ""
    message = entry.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""
        content = " ".join(
            str(b.get("text", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    text = content if isinstance(content, str) else ""
    start = text.lstrip()
    if start[:1] == "<" or (start[:HEAD] in HEADS and _relayed(start)):
        return ""
    return text


def _queued_text(entry: JsonObject) -> str:
    queued = entry.get("attachment")
    if (
        not isinstance(queued, dict)
        or queued.get("type") != "queued_command"
        or queued.get("commandMode") != "prompt"
    ):
        return ""
    typed: JsonObject = {"content": queued.get("prompt")}
    return _claude_text({"origin": queued.get("origin"), "message": typed})


def _codex_text(entry: JsonObject, kind: str = "UserMessage") -> str:
    payload = entry.get("payload")
    item = payload.get("item") if isinstance(payload, dict) else None
    if not isinstance(item, dict) or item.get("type") != kind:
        return ""
    blocks = item.get("content")
    text = " ".join(
        str(b.get("text", ""))
        for b in (blocks if isinstance(blocks, list) else [])
        if isinstance(b, dict) and b.get("type") in ("text", "Text")
    )
    relayed = text[:HEAD] in HEADS and kind == "UserMessage"
    return "" if relayed and _relayed(text) else text


def transcript(payload: JsonObject) -> bytes | None:
    """The bytes of the transcript that the hook names, or None when it names none that can be read."""
    path = payload.get("transcript_path")
    if not isinstance(path, str) or not path:
        return None
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def merge_refused(data: bytes) -> bool:
    """True when a tool result shows that Hard Eng refused a merge of the agent: the merge guard's PreToolUse refusal in Claude Code, or the Codex rule that forbids the merge command."""
    for mark, shape, after in REFUSALS:
        at = data.find(mark)
        while at != -1:
            end = at + len(mark)
            if (
                shape.match(data, end, end + 60)
                if after
                else shape.search(data, max(0, at - 120), at)
            ):
                return True
            at = data.find(mark, end)
    return False


def tool_blocks(data: bytes, mark: bytes) -> Iterator[tuple[JsonObject, JsonObject]]:
    """Each content block, with its row, of the log rows that hold `mark` or a tool result."""
    for raw in data.splitlines():
        if mark not in raw and b"tool_result" not in raw:
            continue
        try:
            entry = json.loads(raw.decode(errors="replace"))
        except (ValueError, RecursionError):
            continue
        message = entry.get("message") if isinstance(entry, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict):
                yield entry, block


def _moved_to_background(block: JsonObject) -> bool:
    """True when the result is Claude Code's note of a call that it moved to the background, not the reply of the tool."""
    content = block.get("content")
    if isinstance(content, list):
        content = next((b.get("text") for b in content if isinstance(b, dict)), "")
    head = str(content).partition("\n")[0]
    return head.startswith('MCP tool "') and (
        " the background as task " in head
        or '" started server-side task ' in head
        or '" started a task, but it was not moved to the background' in head
    )


def last_call(data: bytes, tool: str) -> tuple[str, str, str] | None:
    """The tool's last call in a Claude Code log that has a result: when it started, when the result was written, and why that result is no reply of the tool, empty when it is one. None when no call has a result. Only the harness's call and result blocks count, never text."""
    started: dict[str, str] = {}
    found = None
    for entry, block in tool_blocks(data, tool.encode()):
        kind = (entry.get("type"), block.get("type"))
        if kind == ("assistant", "tool_use") and block.get("name") == tool:
            started[str(block.get("id"))] = str(entry.get("timestamp", ""))
        elif (
            kind == ("user", "tool_result")
            and (at := started.get(str(block.get("tool_use_id")))) is not None
        ):
            fault = ""
            if block.get("is_error") not in (None, False):
                fault = "returned an error"
            elif _moved_to_background(block):
                fault = "moved to the background and the log does not hold its reply (call it from a subagent, where it runs to its end)"
            found = at, str(entry.get("timestamp", "")), fault
    return found


def seconds(stamp: str) -> float:
    """The time of a log stamp in seconds, or 0 when it is none."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return 0


def _model_name(name: str) -> str:
    """The name as Codex shows it to the model: each character outside letters, digits and `_` becomes `_`."""
    return "".join(
        c if c.isascii() and (c.isalnum() or c == "_") else "_" for c in name
    )


# The first millisecond of the year 9999; a later start is no time.
LATEST_MS = 253_370_764_800_000


def _codex_call(entry: JsonObject, tool: str) -> tuple[str, str, str] | None:
    """The finished MCP call of the tool that a Codex rollout row holds, in the form of last_call: a row of the `legacy` or of the `paginated` history mode; None for any other row."""
    from datetime import UTC, datetime

    payload = entry.get("payload")
    if entry.get("type") != "event_msg" or not isinstance(payload, dict):
        return None
    kind, call = payload.get("type"), payload.get("item")
    if kind == "item_completed" and isinstance(call, dict):
        if call.get("type") != "McpToolCall":
            return None
        replied = call.get("status") == "completed"
    elif kind == "mcp_tool_call_end":
        call, result = payload.get("invocation"), payload.get("result")
        reply = result.get("Ok") if isinstance(result, dict) else None
        replied = isinstance(reply, dict) and reply.get("isError") in (None, False)
    else:
        return None
    if not isinstance(call, dict):
        return None
    named = f"mcp__{call.get('server')}__{call.get('tool')}"
    if _model_name(named) != _model_name(tool):
        return None
    returned = str(entry.get("timestamp", ""))
    began, took = payload.get("started_at_ms"), payload.get("duration")
    if not isinstance(began, int) and isinstance(took, dict):
        secs, nanos = took.get("secs"), took.get("nanos")
        if isinstance(secs, int) and isinstance(nanos, int):
            began = int(seconds(returned) * 1000) - secs * 1000 - nanos // 1_000_000
    at = ""
    if isinstance(began, int) and 0 < began < LATEST_MS:
        at = datetime.fromtimestamp(began / 1000, UTC).isoformat(
            timespec="milliseconds"
        )
    return at, returned, "" if replied else "returned an error"


def last_codex_call(data: bytes, tool: str) -> tuple[str, str, str] | None:
    """The tool's last finished call in a Codex rollout, in the form of last_call."""
    found = None
    for raw in data.splitlines():
        if b"McpToolCall" not in raw and b"mcp_tool_call_end" not in raw:
            continue
        try:
            entry = json.loads(raw.decode(errors="replace"))
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict) and (call := _codex_call(entry, tool)):
            found = call
    return found


def newest_call(logs: list[bytes], tool: str) -> tuple[str, str] | None:
    """The start time and the fault of the tool's call whose result was written last over the logs of one session, at an equal time a faulted one; None when no log holds a call with a result."""
    reads = (last_call, last_codex_call)
    calls = [call for data in logs for read in reads if (call := read(data, tool))]
    if not calls:
        return None
    at, _, fault = max(calls, key=lambda call: (seconds(call[1]), bool(call[2])))
    return at, fault


def person_in(log: Callable[[], bytes | None]) -> str | None:
    """The folded words of the person in the transcript, or None when there is none that can be read."""
    data = log()
    return None if data is None else person_words(data)


def _session_files(payload: JsonObject, session: str) -> Iterator[Path]:
    """The transcript files of the session on this machine: any project folder beside the hook's own transcript first, then every Claude Code config folder, the one of `CLAUDE_CONFIG_DIR` too, and the Codex sessions folder."""
    if len(session) != 36 or not session.replace("-", "").isalnum():
        return
    own = payload.get("transcript_path")
    here = Path(own).parent.parent if isinstance(own, str) and own else None
    home = Path.home()
    claude = os.environ.get("CLAUDE_CONFIG_DIR")
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex") / "sessions"
    for place in (
        *((here.glob(f"*/*{session}.jsonl"),) if here else ()),
        home.glob(f".claude*/projects/*/{session}.jsonl"),
        *((Path(claude).glob(f"projects/*/{session}.jsonl"),) if claude else ()),
        codex.rglob(f"*{session}.jsonl"),
    ):
        yield from place


def cited_log(payload: JsonObject, session: str) -> bytes | None:
    """The bytes of the cited session's transcript on this machine, or None when none is found."""
    for found in _session_files(payload, session):
        try:
            return found.read_bytes()
        except OSError:
            continue
    return None


def session_logs(session: str) -> list[bytes]:
    """The log of the session, then the log of each of its subagents, which Claude Code keeps in the folder of the session; empty when the session has no log here. OSError when the log of a subagent cannot be read, since it can hold the last call."""
    for found in _session_files({}, session):
        try:
            data = found.read_bytes()
        except OSError:
            continue
        parts = (found.with_suffix("") / "subagents").rglob("agent-*.jsonl")
        return [data, *(part.read_bytes() for part in sorted(parts))]
    return []


def read_once(payload: JsonObject) -> Callable[[], bytes | None]:
    """The transcript reader of one hook call: the first call reads the transcript that the hook names, and each later call gives the same bytes."""
    read: list[bytes | None] = []

    def log() -> bytes | None:
        if not read:
            read.append(transcript(payload))
        return read[0]

    return log


def refused_in(log: Callable[[], bytes | None]) -> bool:
    """True when the transcript shows that Hard Eng refused a merge of the agent."""
    data = log()
    return data is not None and merge_refused(data)


def person_words(data: bytes) -> str:
    """The folded text of the person's messages."""
    return folded(" ".join(person_messages(data)))


def person_messages(data: bytes) -> list[str]:
    """The text of each message that the person typed, in order."""
    found: list[str] = []
    end = 0
    while match := PERSON_LINE.search(data, end):
        end = data.find(b"\n", match.end())
        end = len(data) if end == -1 else end
        if TOOL_RESULT(data, match.end(), min(end, match.end() + 500)):
            continue
        start = data.rfind(b"\n", 0, match.start()) + 1
        line = data[start:end]
        if TOOL_RESULT(line):
            continue
        try:
            entry = json.loads(line.decode(errors="replace"))
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        found.append(typed_text(entry))
    return found


def typed_text(entry: JsonObject) -> str:
    """The text that the person typed in one log row: a Claude Code user row, a Codex user message or a queued prompt; empty for any other row."""
    kind = entry.get("type")
    if kind == "user":
        return _claude_text(entry)
    if kind == "event_msg":
        return _codex_text(entry)
    return _queued_text(entry) if kind == "attachment" else ""
