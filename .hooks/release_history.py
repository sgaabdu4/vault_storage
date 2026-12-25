"""Place an installed Hard Eng release in upstream history, rewrites included."""

import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

from gate_config import SOURCE_FILE
from project_files import git_file, keep

COMMIT_ID = re.compile(r"[0-9a-f]{40}")


class StaleRelease(ValueError):
    """The recorded release cannot be placed in upstream history."""


def earlier(first: str, second: str) -> str:
    """The earlier of two commit times; an unknown time wins, so its check refuses."""
    if not (first and second):
        return ""
    return min(first, second, key=datetime.fromisoformat)


def reached_main(
    previous: str, listed: Callable[[int], object]
) -> Iterator[tuple[str, str]]:
    """Each commit of main after `previous` in GitHub's pages from `listed`, newest first, as its id and the time it reached main: the commit time of main's first-parent commit that first holds it."""
    page, line = 1, None
    landed: dict[str, str] = {}
    while True:
        commits = listed(page)
        if not isinstance(commits, list):
            raise TypeError("GitHub commits response must be a list")
        if not commits:
            return
        for commit in commits:
            if not isinstance(commit, dict):
                raise TypeError("GitHub commit must be an object")
            revision = commit["sha"]
            if revision == previous:
                return
            if not isinstance(revision, str) or not COMMIT_ID.fullmatch(revision):
                raise ValueError("GitHub returned an invalid commit")
            committed = commit.get("commit")
            own = str(committed["committer"]["date"]) if committed else ""
            parents = [str(parent["sha"]) for parent in commit.get("parents", [])]
            if line in (None, revision):
                reached, line, merged = own, next(iter(parents), ""), parents[1:]
            else:
                reached, merged = landed.get(revision, own), parents
            for parent in merged:
                landed[parent] = earlier(landed.get(parent, reached), reached)
            yield revision, reached
        page += 1


def _git(source: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=source,
        check=False,
        timeout=120,
        capture_output=True,
        text=True,
    )


def ordered(source: Path, revision: str, previous: str) -> None:
    """A history rewrite leaves the recorded release off main; GitHub still serves it by ID."""
    if (
        _git(source, "cat-file", "-e", previous + "^{commit}").returncode
        and _git(
            source, "fetch", "--quiet", "--filter=blob:none", "origin", previous
        ).returncode
    ):
        raise StaleRelease(
            f"Recorded Hard Eng release {previous} in {SOURCE_FILE} is "
            "not in upstream history; rerun the Hard Eng installer from the README "
            "to refresh the record"
        )
    if _git(source, "merge-base", "--is-ancestor", previous, revision).returncode:
        times = [
            int(_git(source, "log", "-1", "--format=%ct", name).stdout)
            for name in (previous, revision)
        ]
        if times[0] >= times[1]:
            raise StaleRelease(
                f"Recorded Hard Eng release {previous} is not older than {revision}"
            )
        print(
            f"Hard Eng: recorded release {previous} left upstream history (a "
            "rewrite); updating from its own tree.",
            file=sys.stderr,
        )


def recorded_revisions(
    root: Path, base: str, head: str | None = None
) -> tuple[str, str] | None:
    """The installed revision and the revision at the base, when both are commit ids."""

    def read() -> tuple[str, str] | None:
        try:
            installed = (
                (root / SOURCE_FILE).read_text()
                if head is None
                else git_file(root, head, SOURCE_FILE)
            )
            rev = None if installed is None else json.loads(installed).get("revision")
            raw = git_file(root, base, SOURCE_FILE)
            prev = None if raw is None else json.loads(raw).get("revision")
        except (OSError, ValueError, AttributeError):
            return None
        ok = isinstance(rev, str) and isinstance(prev, str)
        if ok and COMMIT_ID.fullmatch(rev) and COMMIT_ID.fullmatch(prev):
            return rev, prev
        return None

    return keep("references", ("recorded_revisions", str(root), base, head or ""), read)


def _branch_update_point(root: Path, base: str) -> str | None:
    from plans import default_branch_point

    point = default_branch_point(root)
    if point is None or point == base:
        return None
    prev = recorded_revisions(root, point)
    return point if prev is not None and prev[0] != prev[1] else None


def follow_up_point(root: Path, base: str) -> str | None:
    """Return the shipping branch point when `base` keeps the same marker past an update commit."""
    revs = recorded_revisions(root, base)
    if revs is None or revs[0] != revs[1]:
        return None
    return _branch_update_point(root, base)


def update_candidate(root: Path, base: str) -> tuple[str, bool] | None:
    """Return `(target, follow_up)` when `base` or a follow-up shipping branch point moved the Hard Eng marker, else None."""
    revs = recorded_revisions(root, base)
    if revs is None:
        return None
    if revs[0] != revs[1]:
        return base, False
    point = _branch_update_point(root, base)
    return None if point is None else (point, True)
