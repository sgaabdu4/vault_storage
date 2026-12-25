"""The delivered stage's proof that a merge reached the base branch: its checks and its deploy, for GitHub and GitLab."""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import shipping
from gate_config import JsonValue
from shipping import (
    _SHA,
    PendingCheck,
    ShippingError,
    ShippingPolicy,
    _json,
    _object,
    _run,
    git,
)

CHECK_POLL_SECONDS = 15
_DELIVERY_TIMEOUT = 120.0


class FailedCheck(ShippingError):
    """A required check ended without success."""

    def __init__(self, check: str) -> None:
        super().__init__(f"required check is not successful: {check}")
        self.check = check
        self.running: PendingCheck | None = None


class MissingCheck(PendingCheck):
    """A required check with no run, or (`stopped`) a cancelled one; `cancelled` names a cancelled base run once all have ended."""

    def __init__(
        self,
        check: str,
        runs: Sequence[tuple[str, bool, bool]],
        *,
        stopped: bool = False,
    ) -> None:
        found = "was cancelled" if stopped else "missing"
        super().__init__(f"required check {found}: {check}", check)
        self.stopped = stopped
        self.ended = bool(runs) and all(done for _, done, _ in runs)
        cut = [label for label, _, cancelled in runs if cancelled]
        self.runs, self.cancelled = len(runs), cut[0] if self.ended and cut else ""

    @property
    def unsuperseded(self) -> bool:
        return self.stopped and not self.cancelled and (self.ended or not self.runs)


class _LaterFailed(ShippingError):
    """A required check of a later base commit ended without success, so a newer commit can still prove the merge."""

    def __init__(self, message: str, check: str) -> None:
        super().__init__(message)
        self.check = check


def held(
    waiting: PendingCheck | None,
    check: str,
    runs: Sequence[tuple[str, bool, bool]],
    stopped: bool,
) -> PendingCheck:
    missing = MissingCheck(check, runs, stopped=stopped)
    if missing.unsuperseded:
        raise missing
    return waiting or missing


def later_base_problem(root: Path, merged: str, commit: str, base: str) -> str:
    from look_records import on_branch

    if not on_branch(root, merged, commit):
        return f"it is not a commit that holds the merge commit ({merged[:12]})"
    line = git(
        root, "rev-list", "--first-parent", f"{merged}..refs/remotes/origin/{base}"
    )
    if commit not in line.split():
        return f"it is not on the remote base branch ({base})"
    if _reverted(root, merged, commit):
        return f"a later commit reverts the merge commit ({merged[:12]})"
    return ""


def _reverted(root: Path, merged: str, commit: str) -> bool:
    span = f"{merged}..{commit}"
    named = re.compile(rf"\breverts? commit {merged}\b", re.IGNORECASE)
    if named.search(git(root, "log", "--format=%B", span)):
        return True
    undo = _patch_ids(root, "diff", merged, f"{merged}^")
    return bool(undo & _patch_ids(root, "log", "-p", span))


def _patch_ids(root: Path, command: str, *args: str) -> set[str]:
    try:
        shown = subprocess.run(
            ["git", command, "--no-color", "--no-ext-diff", *args],
            cwd=root,
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
        ids = subprocess.run(
            ["git", "patch-id", "--stable"],
            cwd=root,
            input=shown,
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ShippingError(
            "could not read the commits after the merge commit"
        ) from error
    return {line.split()[0] for line in ids.decode().splitlines() if line.strip()}


def delivery(
    root: Path,
    policy: ShippingPolicy,
    revision: str,
    pr_url: str,
    base: str,
    remote: str,
) -> None:
    for item in policy["delivery"]:
        env = os.environ.copy()
        env.update({"HE_SHIP_REVISION": revision, "HE_SHIP_PR_URL": pr_url})
        command = item["command"]
        try:
            stdout = _run(root, command[0], tuple(command[1:]), _DELIVERY_TIMEOUT, env)
        except ShippingError as error:
            raise ShippingError(
                f"delivery check failed: {item['name']}: {error}"
            ) from error
        value = _json(stdout, f"delivery check {item['name']}")
        data = _object(value, f"delivery check {item['name']}")
        observed = data.get("revision")
        if data.get("status") != "passed" or not (
            observed == revision
            or _deployed_later(root, item["name"], revision, base, remote, observed)
        ):
            raise ShippingError(
                f"delivery check did not prove revision: {item['name']}"
            )


def _deployed_later(
    root: Path, name: str, merged: str, base: str, remote: str, observed: JsonValue
) -> bool:
    if not isinstance(observed, str) or not _SHA.match(observed):
        return False
    shipping._fetch_remote_base(root, base, remote)
    if later_base_problem(root, merged, observed, base):
        return False
    print(
        f"Hard Eng: delivery check {name} found later {base} commit {observed[:12]}, "
        f"which contains merge commit {merged[:12]}.",
        flush=True,
    )
    return True


def _later(root: Path, commit: str, base: str, remote: str) -> list[str]:
    span = f"{commit}..{shipping._fetch_remote_base(root, base, remote)}"
    return git(
        root, "rev-list", "--first-parent", "--ancestry-path", "--reverse", span
    ).split()


def _failed(error: ShippingError, commit: str, merged: str, base: str) -> ShippingError:
    check = error.check if isinstance(error, (FailedCheck, MissingCheck)) else ""
    if isinstance(error, MissingCheck):
        error = ShippingError(f"required check is not successful: {check}")
    if commit == merged:
        return error
    message = (
        f"{error} on later {base} commit {commit}, which contains merge commit {merged}"
    )
    return _LaterFailed(message, check) if check else ShippingError(message)


def _judge(
    root: Path, check: Callable[[str], None], commit: str, merged: str, base: str
) -> None:
    try:
        check(commit)
    except MissingCheck as missing:
        if not missing.unsuperseded:
            raise
        raise _failed(missing, commit, merged, base) from missing
    except PendingCheck:
        raise
    except ShippingError as error:
        if commit == merged:
            raise
        raise _failed(error, commit, merged, base) from error
    if commit != merged:
        _prove(root, commit, merged, base)


def _prove(root: Path, commit: str, merged: str, base: str) -> None:
    if problem := later_base_problem(root, merged, commit, base):
        raise ShippingError(
            f"later {base} commit {commit} cannot prove merge commit "
            f"{merged}: {problem}"
        )
    print(
        f"Hard Eng: required checks passed on later {base} commit {commit[:12]}, "
        f"which contains merge commit {merged[:12]}.",
        flush=True,
    )


def _newest_passed(
    check: Callable[[str], None], ahead: list[str], deadline: float
) -> str:
    """The newest of these commits whose required checks pass now; empty when none does or the time ends."""
    for commit in reversed(ahead):
        if time.monotonic() >= deadline:
            break
        try:
            check(commit)
        except ShippingError:
            continue
        return commit
    return ""


def head_proves(
    root: Path, merged: str, head: str, head_check: Callable[[], None]
) -> bool:
    """True when the merge commit holds the PR head's tree and the PR head passed the check, so a base failure did not come from the PR's content."""
    if head == merged:
        return False
    try:
        if git(root, "rev-parse", f"{merged}^{{tree}}") != git(
            root, "rev-parse", f"{head}^{{tree}}"
        ):
            return False
        head_check()
    except ShippingError:
        return False
    return True


def _state(pending: PendingCheck | FailedCheck, base: str) -> str:
    if isinstance(pending, FailedCheck):
        return f"it failed on the merge commit and no later {base} commit has a run yet"
    if not isinstance(pending, MissingCheck):
        return "not completed"
    if pending.cancelled:
        return f"{pending.cancelled} was cancelled and no later {base} commit has a run yet"
    if pending.stopped:
        return "it was cancelled and a base run is not done yet"
    if pending.ended:
        return "its base runs ended without it"
    return "its base run is still running" if pending.runs else "no run yet"


def _after_failed(
    failed: FailedCheck,
    proven: bool,
    where: tuple[Path, str, str, str],
    deadline: float,
) -> list[str]:
    """The later base commits to judge after a failed check on the PR head's tree; the failure stands when the head did not pass that check."""
    if not proven:
        raise failed
    if failed.running is not None:
        return []
    root, commit, base, remote = where
    ahead = _later(root, commit, base, remote)
    if ahead and time.monotonic() < deadline:
        print(
            f"Hard Eng: required check {failed.check} failed on {base} commit "
            f"{commit[:12]}, which holds the tree of the PR head that passed it; "
            f"judging the later {base} commits that contain it.",
            flush=True,
        )
    return ahead


def _after_missing(
    missing: MissingCheck, ahead: list[str], where: tuple[Path, str, str, str]
) -> list[str]:
    """The later base commits to judge after a cancelled run; else those already found."""
    if not missing.cancelled:
        return ahead
    root, commit, base, remote = where
    ahead = _later(root, commit, base, remote)
    if ahead:
        print(
            f"Hard Eng: {missing.cancelled} on {base} commit {commit[:12]} was "
            f"cancelled, so required check {missing.check} has no result there; "
            f"judging the later {base} commits that contain it.",
            flush=True,
        )
    return ahead


def _after_later(
    later: _LaterFailed,
    ahead: list[str],
    where: tuple[Path, str, str, str],
    merged: str,
    deadline: float,
) -> list[str]:
    """The newer base commits to judge after a failed later commit; the failure stands when there is none or the time ends."""
    root, commit, base, remote = where
    ahead = ahead or _later(root, commit, base, remote)
    if not ahead or time.monotonic() >= deadline:
        raise later
    if _reverted(root, merged, ahead[-1]):
        raise ShippingError(
            f"later {base} commit {ahead[-1]} reverts the merge commit ({merged[:12]}), "
            "so no newer commit can prove it"
        ) from later
    print(
        f"Hard Eng: required check {later.check} is not successful on later "
        f"{base} commit {commit[:12]}; judging the newer {base} commits that "
        f"contain merge commit {merged[:12]}.",
        flush=True,
    )
    return ahead


def _say_waiting(
    reason: tuple[str, str, str],
    said: tuple[str, str, str],
    base: str,
    remaining: float,
    limit: float,
) -> tuple[str, str, str]:
    """Print what is waited for when it changed; the reason that is now printed."""
    if reason == said:
        return said
    check, commit, state = reason
    print(
        f"Hard Eng: waiting for required check {check} on {base} commit "
        f"{commit[:12]}: {state}; {remaining:.0f} s left of the {limit:g} s "
        "limit (shipping ci_seconds).",
        flush=True,
    )
    return reason


def _ended(
    pending: PendingCheck | FailedCheck, limit: float, base: str, commit: str
) -> ShippingError:
    """The refusal when the time ends: the failure as it is, else what was still waited for."""
    if isinstance(pending, FailedCheck):
        return pending
    return PendingCheck(
        f"{pending}; the time limit of {limit:g} seconds (shipping ci_seconds) "
        f"ended first on {base} commit {commit}",
        pending.check,
    )


def wait_for_delivered_checks(
    root: Path,
    limit: float,
    merged: str,
    base: str,
    remote: str,
    check: Callable[[str], None],
    head_passed: Callable[[], bool],
) -> None:
    """Poll base-branch checks until they pass or ci_seconds ends; a cancelled base run, a failed one the PR head did not cause, or a failed later commit moves on to later base commits."""
    deadline = time.monotonic() + limit
    commit, ahead, said = merged, list[str](), ("", "", "")
    proven: bool | None = None
    searched = False
    while True:
        try:
            return _judge(root, check, commit, merged, base)
        except FailedCheck as failed:
            proven = head_passed() if proven is None else proven
            pending = failed.running or failed
            ahead = _after_failed(
                failed, proven, (root, commit, base, remote), deadline
            )
            if ahead and time.monotonic() < deadline:
                commit = ahead.pop(0)
                continue
        except MissingCheck as missing:
            pending = missing
            ahead = _after_missing(missing, ahead, (root, commit, base, remote))
            if (
                ahead
                and (missing.cancelled or not missing.runs)
                and time.monotonic() < deadline
            ):
                commit = ahead.pop(0)
                continue
        except PendingCheck as error:
            pending = error
        except _LaterFailed as later:
            where = (root, commit, base, remote)
            ahead = _after_later(later, ahead, where, merged, deadline)
            passed = "" if searched else _newest_passed(check, ahead, deadline)
            searched = True
            if passed:
                return _prove(root, passed, merged, base)
            commit = ahead.pop(0)
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _ended(pending, limit, base, commit) from pending
        reason = (pending.check, commit, _state(pending, base))
        said = _say_waiting(reason, said, base, remaining, limit)
        time.sleep(min(CHECK_POLL_SECONDS, remaining))
