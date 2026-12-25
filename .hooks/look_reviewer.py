"""The reviewer sessions of `look`: the command for each other agent, the first one that runs, and the proof that it opened its images."""

import collections.abc
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from challenge import (
    agy_settings,
    common_dir,
    delayed_reviewers,
    host_for,
    note_reviewer_failure,
    without_host_markers,
)
from models import (
    INPUT_BYTES,
    cli_flags,
    reviewer_setup,
    too_long,
    trusted_base_ref,
)
from process_group import run_in_group
from project_files import stop_keeping

TIMEOUT_SECONDS = 1800
LOOK_REVIEWERS = ("claude", "codex", "agy")
NO_VERDICT = "not done: no verdict: no reviewer opened the pictures"
MEASURED_FILE = "measured.txt"


def command(reviewer: str, folder: Path, root: Path | None = None) -> list[str]:
    """The reviewer command; the prompt goes on stdin, since one argument holds at most 131,072 bytes on Linux."""
    flags = cli_flags(reviewer, "reasoning", root, trusted_ref=trusted_base_ref(root))
    if reviewer == "agy":
        return [
            "agy",
            *flags,
            "--sandbox",
            "--disable-slash-commands",
            "--settings",
            agy_settings([folder]),
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
        ]
    if reviewer == "codex":
        return [
            "codex",
            "exec",
            *flags,
            "--json",
            "--sandbox",
            "read-only",
            "-c",
            "features.plugins=false",
            "--skip-git-repo-check",
            "--cd",
            str(folder),
            "-",
        ]
    return [
        "claude",
        "--print",
        *flags,
        "--safe-mode",
        "--tools",
        "Read",
        "--allowedTools",
        "Read",
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
        "--output-format",
        "stream-json",
        "--verbose",
    ]


def rows(text: str) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            found.append(row)
    return found


def content(row: dict[str, object]) -> list[dict[str, object]]:
    message = row.get("message")
    parts = message.get("content") if isinstance(message, dict) else None
    return (
        [part for part in parts if isinstance(part, dict)]
        if isinstance(parts, list)
        else []
    )


def claude_proof(stream: str) -> tuple[dict[str, str], str, str]:
    """The image paths that a Read call opened with an image result, with the read time, the session id and the final text."""
    asked: dict[object, object] = {}
    opened: dict[str, str] = {}
    session, answer = "", ""
    for row in rows(stream):
        session = str(row.get("session_id") or session)
        if row.get("type") == "result" and row.get("is_error") is not True:
            answer = str(row.get("result") or "")
        for part in content(row):
            if part.get("type") == "tool_use" and part.get("name") == "Read":
                arguments = part.get("input")
                asked[part.get("id")] = (
                    arguments.get("file_path") if isinstance(arguments, dict) else None
                )
            inner = part.get("content")
            seen = isinstance(inner, list) and any(
                isinstance(item, dict) and item.get("type") == "image" for item in inner
            )
            if (
                part.get("type") == "tool_result"
                and seen
                and part.get("is_error") is not True
            ):
                path = asked.get(part.get("tool_use_id"))
                if isinstance(path, str):
                    opened[path] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return opened, session, answer


def codex_session_file(thread: str) -> Path | None:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    found = sorted((home / "sessions").glob(f"**/rollout-*-{thread}.jsonl"))
    return found[-1] if found else None


def codex_proof(stream: str) -> tuple[dict[str, str], str, str]:
    """The image paths in the thread's session file as ImageView items, with their times, the thread id and the final text."""
    thread, answer = "", ""
    for row in rows(stream):
        thread = str(row.get("thread_id") or thread)
        item = row.get("item")
        if (
            row.get("type") == "item.completed"
            and isinstance(item, dict)
            and item.get("type") == "agent_message"
        ):
            answer = str(item.get("text") or "")
    opened: dict[str, str] = {}
    session = codex_session_file(thread) if thread else None
    for row in rows(session.read_text(errors="replace")) if session else []:
        payload = row.get("payload")
        item = payload.get("item") if isinstance(payload, dict) else None
        if isinstance(item, dict) and item.get("type") == "ImageView":
            opened[str(item.get("path", "")).removeprefix("file://")] = str(
                row.get("timestamp")
            )
    return opened, thread, answer


def agy_read(step: object) -> str:
    """The path of a finished read_file step that gave the file itself; a read as text reports its line count in `output`."""
    info = step.get("tool_info") if isinstance(step, dict) else None
    if (
        not isinstance(step, dict)
        or not isinstance(info, dict)
        or (step.get("state"), step.get("tool_name")) != ("DONE", "read_file")
        or "output" in info
        or "error" in info
    ):
        return ""
    asked = info.get("parameters")
    return str(asked.get("Path") or "") if isinstance(asked, dict) else ""


def agy_proof(stream: str) -> tuple[dict[str, str], str, str]:
    """The image paths that a read_file step finished on, with the read time, the conversation id and the final text."""
    opened: dict[str, str] = {}
    session, answer = "", ""
    for row in rows(stream):
        if path := agy_read(row.get("step_update")):
            opened[path] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        result = row.get("result")
        if isinstance(result, dict):
            session = str(result.get("conversation_id") or session)
            if result.get("status") == "SUCCESS":
                answer = str(result.get("response") or "")
    return opened, session, answer


PROOFS = {"claude": claude_proof, "codex": codex_proof, "agy": agy_proof}


def folder_proof(
    reviewer: str, stream: str, folder: Path
) -> tuple[dict[str, str], str, str]:
    """The image filenames inside `folder` that the reviewer opened, with read times, session id, and final answer."""
    opened, session, answer = PROOFS[reviewer](stream)
    times = {
        Path(path).name: when
        for path, when in opened.items()
        if Path(path).parent.resolve() == folder
    }
    return times, session, answer


def run_reviewer(
    reviewer: str, folder: Path, prompt: str, root: Path | None = None
) -> tuple[subprocess.CompletedProcess[str] | None, str, bool]:
    if problem := too_long(reviewer, prompt):
        return None, problem, True
    try:
        result = run_in_group(
            command(reviewer, folder, root),
            cwd=folder,
            env=without_host_markers(),
            input=json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
            if reviewer == "agy"
            else prompt,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        return None, f"not done: {reviewer} is not installed", True
    except subprocess.TimeoutExpired:
        return None, f"not done: {reviewer} timed out after {TIMEOUT_SECONDS}s", True
    if result.returncode:
        from challenge_quiet import failure_text

        reason = failure_text(result.stdout, result.stderr)
        return None, f"not done: {reviewer} exited {result.returncode}: {reason}", True
    return result, "", False


def reviewer_attempts(
    host: str | None, root: Path | None = None, common: Path | None = None
) -> list[tuple[str, bool]]:
    """The installed supported other agents in challenge_order, then a fresh same-agent session when supported, then the other agents that a live failure record delays: a delayed agent never runs before the fresh session."""
    current = host_for(host)
    if root is not None and common is None:
        common = common_dir(root)
    order, profiles = reviewer_setup(current, root, trusted_ref=trusted_base_ref(root))
    delayed = (
        delayed_reviewers(common, order, profiles)
        if root is not None and common is not None
        else set()
    )
    candidates = [name for name in order if name in LOOK_REVIEWERS]
    attempts = [
        (name, False)
        for name in candidates
        if name not in delayed and shutil.which(name)
    ]
    if current in LOOK_REVIEWERS:
        attempts.append((current, True))
    attempts += [
        (name, False) for name in candidates if name in delayed and shutil.which(name)
    ]
    return attempts or [(candidates[0], False)]


def run_first_reviewer(
    host: str | None,
    folder: Path,
    prompt: str,
    root: Path | None,
    avoid: str = "",
) -> tuple[str, bool, subprocess.CompletedProcess[str] | None, str, list[str]]:
    """Move to the next reviewer only when one gave no review: it exited non-zero, timed out, is missing or opened no picture; a review that ran and opened a picture is never retried. The reviewer `avoid` runs last, so a dispute goes to another reviewer when one can run. The records scope ends before the first reviewer starts, so a read after the wait sees the files as they are then."""
    stop_keeping("records")
    skipped: list[str] = []
    common = None if root is None else common_dir(root)
    attempts = sorted(
        reviewer_attempts(host, root, common), key=lambda attempt: attempt[0] == avoid
    )
    for reviewer, fresh in attempts[:-1]:
        result, problem, failed = run_reviewer(reviewer, folder, prompt, root)
        if result is not None and not opened_any(reviewer, result, folder):
            problem, failed = f"not done: {reviewer} opened no pictures", True
        if not failed:
            return reviewer, fresh, result, problem, skipped
        if root is not None and common is not None:
            note_reviewer_failure(common, root, reviewer, problem)
        skipped.append(problem)
    reviewer, fresh = attempts[-1]
    result, problem, failed = run_reviewer(reviewer, folder, prompt, root)
    blind = result is not None and not opened_any(reviewer, result, folder)
    if (blind or failed) and root is not None and common is not None:
        note = f"not done: {reviewer} opened no pictures" if blind else problem
        note_reviewer_failure(common, root, reviewer, note)
    if blind:
        return reviewer, fresh, None, NO_VERDICT, skipped
    return reviewer, fresh, result, problem, skipped


def opened_any(
    reviewer: str, result: subprocess.CompletedProcess[str], folder: Path
) -> bool:
    return bool(folder_proof(reviewer, result.stdout, folder)[0])


def in_file(
    prompt: str,
    shown: str,
    text: str,
    replacement: "collections.abc.Callable[[], str]",
    fallback: str,
    folder: Path,
) -> str:
    """The prompt with `shown`, its measured values, replaced by `replacement()` when some reviewer would not read the prompt whole, and by `fallback` when that is still too long; the values `text` go to `measured.txt` of the folder."""
    if not shown or not any(too_long(host, prompt) for host in INPUT_BYTES):
        return prompt
    (folder / MEASURED_FILE).write_text(text)
    swapped = prompt.replace(shown, replacement())
    if any(too_long(host, swapped) for host in INPUT_BYTES):
        return prompt.replace(shown, fallback)
    return swapped
