"""Repeat counts: failed checks per checkout; as Claude's PostToolUseFailure hook, failed tool calls per session."""

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

FINDING = re.compile(r"(?i)fail|error|\.[a-z]\w*[:(]#|(?-i:^[A-Z]+# )")
EXIT_CODE_OR_SPACE_OR_DIGIT = re.compile(r"(?i)exit code|exit=|[\d\s]")
NUMBER = re.compile(r"\d+(?:\.\d+)?")

ROOT = Path(__file__).resolve().parents[1]
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
NOT_A_MISTAKE = re.compile(
    r"(?i)doesn't want to (?:proceed|take this action)|tool use was rejected|"
    r"permission for this action was denied|hook error|interrupted by user|tool call interrupted"
)
ERROR_NOISE = (
    (r"(?i)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", "<id>"),
    (r"(?i)\b[0-9a-f]{7,}\b", "<hex>"),
    (r"\d+(?:\.\d+)?", "#"),
)


def checkout_state(root: Path) -> str:
    """A short hash of HEAD, staged and unstaged changes and untracked files; empty when git cannot say."""
    from debt import worktree
    from project_files import GIT_LISTING

    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root)
        staged = subprocess.check_output([*GIT_LISTING, "diff", "--cached"], cwd=root)
        return hashlib.sha256(head + staged + worktree(root)).hexdigest()[:16]
    except (subprocess.CalledProcessError, OSError):
        return ""


def repeat_note(root: Path, output: str) -> str:
    """Counts each failure by its failing, file-location and rule-code lines, else all lines, with numbers masked; a second sighting after a change to the checkout is a repeat."""
    masked = [
        NUMBER.sub("#", line.strip()) for line in output.splitlines() if line.strip()
    ]
    if not masked:
        return ""
    ordered = sorted({line for line in masked if FINDING.search(line)} or set(masked))
    joined = "\n".join(ordered)
    key = hashlib.sha256(joined.encode()).hexdigest()[:16]
    path = root / ".hard-eng/failures.json"
    try:
        loaded: object = json.loads(path.read_text())
    except (OSError, ValueError):
        loaded = None
    seen: dict[str, tuple[int, str, str]] = {}
    for name, value in loaded.items() if isinstance(loaded, dict) else ():
        match value:
            case int():
                seen[name] = (value, "", "")
            case [int(prev), str(when)]:
                seen[name] = (prev, when, "")
            case [int(prev), str(when), str(note)]:
                seen[name] = (prev, when, note)
    count, last, _ = seen.pop(key, (0, "", ""))
    state = checkout_state(root)
    if count and state and state == last:
        return ""
    count += 1
    seen[key] = (count, state, joined)
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(dict(list(seen.items())[-100:])))
    if count < 2:
        return ""
    return (
        f"\n\nRepeat failure: seen {count} times in this checkout. Before another similar try, "
        "follow .agents/skills/he-learn/SKILL.md: find the shared cause and every place it occurs, "
        "then record them on the plan's Same cause line."
    )


def failure_context(root: Path, payload: dict[str, object]) -> str:
    """Warn from the third sighting of one tool error in a session; refusals and bare exit codes never count."""
    error, identifier = payload.get("error"), payload.get("session_id")
    if (
        payload.get("is_interrupt") is True
        or not isinstance(error, str)
        or not isinstance(identifier, str)
        or not SESSION_ID.fullmatch(identifier)
        or NOT_A_MISTAKE.search(error)
        or not EXIT_CODE_OR_SPACE_OR_DIGIT.sub("", error)
    ):
        return ""
    state = root / ".hard-eng/sessions" / (identifier + ".json")
    try:
        saved: object = json.loads(state.read_text())
    except (OSError, ValueError):
        return ""
    if not isinstance(saved, dict):
        return ""
    for pattern, mark in ERROR_NOISE:
        error = re.sub(pattern, mark, error)
    sighting = f"{payload.get('tool_name')}\0{payload.get('agent_id')}\0{error.strip()}"
    key = hashlib.sha256(sighting.encode()).hexdigest()[:16]
    seen = saved.get("failures")
    seen = seen if isinstance(seen, dict) else {}
    earlier = seen.get(key)
    count = (earlier if isinstance(earlier, int) else 0) + 1
    # Parallel failed calls share this file; a whole-file replace never leaves it half written.
    written = state.with_name(f"{state.name}.{os.getpid()}.tmp")
    try:
        written.write_text(json.dumps({**saved, "failures": {**seen, key: count}}))
        written.replace(state)
    except OSError:
        return ""
    if count < 3:
        return ""
    return (
        f"Same tool error {count} times this session. Stop retrying it: change approach or ask the user. "
        "Repeat cause → .agents/skills/he-learn/SKILL.md."
    )


def problem_entries(lines: list[str]) -> list[dict[str, object]]:
    """The entries of the problems file that parse; a line cut short by a crash is skipped."""
    entries: list[dict[str, object]] = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def still_open(entries: list[dict[str, object]]) -> list[dict[str, object]]:
    closed = {entry.get("close") for entry in entries}
    return [entry for entry in entries if "id" in entry and entry["id"] not in closed]


def changed_problems(
    root: Path, kind: str, text: str, number: int | None = None
) -> int:
    """Append one entry, or a close line for `number`, under a lock, so two agents never take one number."""
    import fcntl

    from project_files import PROBLEMS_FILE

    path = root / PROBLEMS_FILE
    path.parent.mkdir(exist_ok=True)
    with path.open("a+") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        file.seek(0)
        held = file.read()
        entries = problem_entries(held.splitlines())
        if number is not None:
            if number not in {entry["id"] for entry in still_open(entries)}:
                raise ValueError(f"no open problem {number}")
            entry: dict[str, object] = {"close": number}
        else:
            ids = [entry["id"] for entry in entries if isinstance(entry.get("id"), int)]
            number = 1 + max(ids, default=0)
            entry = {"id": number, "kind": kind, "text": text}
        start = "\n" if held and not held.endswith("\n") else ""
        file.write(start + json.dumps(entry) + "\n")
    return number


def add_problem(root: Path, kind: str, text: str) -> int:
    return changed_problems(root, kind, text)


def close_problem(root: Path, number: int) -> None:
    changed_problems(root, "", "", number)


def open_problems(root: Path) -> list[dict[str, object]]:
    from project_files import PROBLEMS_FILE

    try:
        lines = (root / PROBLEMS_FILE).read_text().splitlines()
    except OSError:
        return []
    return still_open(problem_entries(lines))


def problem_notice(root: Path) -> str:
    """The open problems under one header; empty when none is open."""
    from project_files import PROBLEMS_HEADER

    shown = open_problems(root)
    rows = [f"  {entry['id']} [{entry['kind']}] {entry['text']}\n" for entry in shown]
    return "".join([PROBLEMS_HEADER + "\n", *rows]) if rows else ""


def problem_command(root: Path, argv: list[str]) -> int:
    """`add <kind> <text>` or `close <number>`; read without argparse, so no other command builds this parser."""
    from project_files import PROBLEM_KINDS

    usage = (
        "problem takes `add <kind> <text>` or `close <number>`; "
        f"kinds: {', '.join(PROBLEM_KINDS)}"
    )
    action, words = (argv[0], argv[1:]) if argv else ("", [])
    if action in ("-h", "--help"):
        print(usage)
        return 0
    if action not in ("add", "close"):
        raise ValueError(usage)
    if action == "close":
        if len(words) != 1 or not words[0].isdigit():
            raise ValueError("problem close takes one problem number")
        close_problem(root, int(words[0]))
        print(f"Closed problem {words[0]}.")
        return 0
    if len(words) != 2 or words[0] not in PROBLEM_KINDS:
        raise ValueError(
            f"problem add takes a kind ({', '.join(PROBLEM_KINDS)}) and the text in quotes"
        )
    number = add_problem(root, words[0], words[1])
    print(f"Recorded problem {number}; close it with `problem close {number}`.")
    return 0


def main(root: Path = ROOT) -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if isinstance(payload, dict) and (message := failure_context(root, payload)):
        context = {"hookEventName": "PostToolUseFailure", "additionalContext": message}
        print(json.dumps({"hookSpecificOutput": context}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
