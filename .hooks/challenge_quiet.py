"""Why a reviewer run failed: its kind of failure, and a stop for a reviewer that printed a quota error and then went quiet."""

import json
import time

FAILURE_WORDS = (
    ("quota", ("usage limit", "weekly limit", "quota", "rate limit", "limit reached")),
    (
        "auth",
        (
            "not signed in",
            "not logged in",
            "unauthorized",
            "authentication",
            "log in",
            "invalid api key",
            "oauth token",
        ),
    ),
    ("connection", ("connection", "network", "unreachable", "could not resolve")),
)
QUIET_SECONDS = 60
WATCH_SECONDS = 5
QUOTA_WORDS = FAILURE_WORDS[0][1]


def failure_kind(outcome: str, reviewer: str) -> str | None:
    """The kind of a failure that gave no review: a timeout, no opened picture, or an exited run, whose words choose a longer window and which is `failed` when no word matches; any other outcome delays nothing."""
    text = outcome.lower()
    if text.startswith(f"not done: {reviewer} timed out"):
        return "timeout"
    if text == f"not done: {reviewer} opened no pictures":
        return "no pictures"
    if not text.startswith(f"not done: {reviewer} exited "):
        return None
    return next(
        (kind for kind, words in FAILURE_WORDS if any(word in text for word in words)),
        "failed",
    )


def failure_text(out: str, err: str) -> str:
    """The error of a failed reviewer run: the last error row of a JSON stream on stdout, else the last line of text there, else the last stderr line that is no warning."""
    lines = out.strip().splitlines()
    if lines[:1] and lines[0].startswith("{"):
        lines = list(map(_row_error, lines))
    found = [line.strip() for line in lines if line.strip()] or [
        line.strip()
        for line in err.splitlines()
        if line.strip() and not line.strip().lower().startswith("warning")
    ]
    return found[-1] if found else "no error output"


def _row_error(line: str) -> str:
    """The error that one JSON row of a reviewer's stream states: a Codex `error` object or a Claude `result` row marked as an error."""
    try:
        row = json.loads(line)
    except ValueError:
        return ""
    if not isinstance(row, dict):
        return ""
    error = row.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    if row.get("type") == "result" and row.get("is_error") is True:
        return str(row.get("result") or "")
    return ""


class QuietQuota:
    """Stops a reviewer whose last error line is a quota error and which has printed nothing for `QUIET_SECONDS` since. A quota word in echoed prompt or file text, or in a line that more output followed, never stops it."""

    def __init__(self) -> None:
        self.size, self.since, self.line, self.stopped = -1, 0.0, "", False

    def reason(self) -> str:
        if not self.stopped:
            return ""
        return f"{self.line} (no output for {QUIET_SECONDS}s after it)"

    def __call__(self, out: str, err: str) -> bool:
        now, size = time.monotonic(), len(out) + len(err)
        if size != self.size:
            self.size, self.since = size, now
            last = (err.rstrip().splitlines() or [""])[-1].strip()
            error = last.lower().startswith("error") and any(
                word in last.lower() for word in QUOTA_WORDS
            )
            self.line = last if error else ""
            return False
        self.stopped = bool(self.line) and now - self.since >= QUIET_SECONDS
        return self.stopped
