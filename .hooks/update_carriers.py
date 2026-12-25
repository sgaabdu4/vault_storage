"""Which open or merged pull request already carries a Hard Eng update, so that no work waits for an update that waits for it."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

from project_files import UPDATE_REF
from update_runner import (
    UPDATE_BRANCH,
    candidate_worktree,
    fetch_base,
    installed_revision,
    revision_at,
    update_bases,
    update_running,
)

if TYPE_CHECKING:
    from pathlib import Path

    from gate_config import JsonValue

NO_ANSWER = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)
OPEN_STATES = {"pending": "its checks still run", "passing": "its checks passed"}
type Joining = tuple[str, str, str, int, dict[str, JsonValue]]


def carried_note(root: Path, before: str, newest: str | None, task: str) -> str | None:
    """Why the PR/MR at `task` may ship with the installed release although `before` came first; None when nothing open brings that release, or a later one up to `newest`, to the update base."""
    from update_notices import base_first_note

    if note := base_first_note(root, before, task):
        return note
    if update_running(root):
        return None
    releases = {before, newest or before}
    try:
        base, default = update_bases(root)
        return _open_update(root, base, task, releases) or _failing_join(
            root, base, default, task, releases
        )
    except NO_ANSWER:
        return None


def _open_update(root: Path, base: str, task: str, releases: set[str]) -> str | None:
    """The note for a verified update PR/MR with no failed check."""
    from forge import detect_forge
    from update_notices import (
        _github_blocked_pr,
        _verified_update_tree,
        after_merge_steps,
    )

    tip = fetch_base(root, base)
    if detect_forge(root) == "gitlab":
        from gitlab_tools import gitlab_blocked_mr, gitlab_mr_check_state

        if (found := gitlab_blocked_mr(root, task, base, UPDATE_BRANCH)) is None:
            return None
        url, head, mr = found
        verified = _verified_update_tree(root, tip, head, True)
        if verified is None or verified[1] not in releases:
            return None
        state = gitlab_mr_check_state(root, mr, verified[2])
    else:
        if (pull := _github_blocked_pr(root, task, base)) is None:
            return None
        url, repository, head = pull
        verified = _verified_update_tree(root, tip, head, False)
        if verified is None or verified[1] not in releases:
            return None
        state = _github_state(root, repository, url, head, verified[2])
    if state not in OPEN_STATES:
        return None
    return (
        f"Hard Eng: newer verified revision {verified[1]} came before this PR opened. "
        f"The verified update {url} brings it to origin/{base} and {OPEN_STATES[state]}, "
        f"so this PR ships with the installed revision. {after_merge_steps(base)}"
    )


def _github_state(
    root: Path, repository: str, url: str, head: str, required: list[str]
) -> str:
    """The check state of the open PR at `url` on `head`; empty when it moved or closed since."""
    import json

    from shipping import gh
    from update_pr import check_state

    fields = "state,headRefOid,statusCheckRollup"
    pull = json.loads(gh(root, "pr", "view", url, "-R", repository, "--json", fields))
    if (
        not isinstance(pull, dict)
        or pull.get("state") != "OPEN"
        or str(pull.get("headRefOid")).lower() != head
    ):
        return ""
    return check_state(pull, required)


def _failing_join(
    root: Path, base: str, default: str, task: str, releases: set[str]
) -> str | None:
    """The note for a PR/MR that joins the default branch, with one of the `releases`, into the shipping base and fails its checks."""
    from forge import detect_forge

    if not default:
        return None
    tip, default_tip = fetch_base(root, base), fetch_base(root, default)
    release = revision_at(root, default_tip)
    if (
        release not in releases
        or (held := revision_at(root, tip)) is None
        or held != installed_revision(root)
    ):
        return None
    gitlab = detect_forge(root) == "gitlab"
    opened = (_gitlab_joining if gitlab else _github_joining)(root, base, task)
    _fetch_heads(root, [head for _, head, *_ in opened])
    for joining in opened:
        # The step after the repair is a merge into the joining branch, which the default branch must not get.
        if (
            joining[2] != default
            and _carries(root, joining[1], tip, default_tip)
            and _fails(root, tip, joining, gitlab)
        ):
            return (
                f"Hard Eng: newer verified revision {release} came before this PR opened. "
                f"{joining[0]} joins {default} into {base}, brings that revision and fails "
                f"its checks, so this repair ships first. After it merges, merge origin/{base} "
                f"into {joining[2]} and push it: its checks then run on the repair."
            )
    return None


def _github_joining(root: Path, base: str, task: str) -> list[Joining]:
    """URL, head, branch, number and row of each other open PR of this repository into `base`; none when the task is no such PR."""
    import json

    from shipping import _pr_url, _sha, gh, git, origin_repository
    from update_notices import github_task

    repository = origin_repository(git(root, "remote", "get-url", "origin").strip())
    if not github_task(root, repository, task, base):
        return []
    fields = "url,headRefOid,headRefName,isCrossRepository,baseRefName"
    narrowed = ["--base", base, "--state", "open", "--limit", "100", "--json", fields]
    rows = json.loads(gh(root, "pr", "list", "-R", repository, *narrowed))
    number = _pr_url(task)[2]
    return [
        (url, _sha(row["headRefOid"], "join head"), row["headRefName"], found, row)
        for row in rows
        if row["isCrossRepository"] is False
        and row["baseRefName"] == base
        and row["headRefName"] != UPDATE_BRANCH
        and (found := _pr_url(url := row["url"])[2]) != number
    ]


def _gitlab_joining(root: Path, base: str, task: str) -> list[Joining]:
    """The same for the MRs of this project."""
    from gitlab_tools import gitlab_open_mrs, own_task, task_into
    from shipping import _sha

    found = own_task(root, task)
    if found is None or not task_into(root, found, base, UPDATE_BRANCH):
        return []
    return [
        (
            str(row["web_url"]),
            _sha(row["sha"], "join head"),
            str(row["source_branch"]),
            number,
            row,
        )
        for row in gitlab_open_mrs(root, *found[:2], base)
        if isinstance(number := row["iid"], int)
        and number != found[2]
        and row["source_branch"] != UPDATE_BRANCH
    ]


def _fetch_heads(root: Path, heads: list[str]) -> None:
    """A head that does not come stays unknown here, so it carries nothing."""
    from challenge import known
    from update_pr import git_lines

    if missing := [head for head in heads if not known(root, head)]:
        fetch = ("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "origin")
        git_lines(root, *fetch, *missing)


def _carries(root: Path, head: str, tip: str, default_tip: str) -> bool:
    """`head` is a join of the default branch onto the present base with no work of its own, and holds the Hard Eng of the default branch unchanged."""
    from ship_record import _adds_only
    from update_pr import git_lines, holds

    if not holds(root, tip, head) or not _adds_only(root, head, default_tip, tip):
        return False
    folders = [f"{commit}:.hooks" for commit in (head, default_tip)]
    trees = git_lines(root, "rev-parse", *folders)
    if trees is None or len(set(trees)) != 1:
        return False
    return not _edits_in_merges(root, head, tip, default_tip)


def _edits_in_merges(root: Path, head: str, tip: str, default_tip: str) -> bool:
    """Whether a merge commit of the join changes a file that had no conflict, or has more than two parents; also when Git gives no answer. One `git log` for the whole range."""
    shown = ["--merges", "--remerge-diff", "--format=%x00%P", "--no-renames"]
    plain = ["--no-ext-diff", "--no-textconv", "--no-color", "--no-show-signature"]
    plain += ["--submodule=short", "--ignore-submodules=none"]
    commits = [f"{tip}..{head}", "--not", default_tip]
    done = subprocess.run(
        ["git", "log", *shown, *plain, *commits],
        cwd=root,
        capture_output=True,
        check=False,
    )
    for merge in done.stdout.split(b"\0")[1:]:
        parents, *files = merge.split(b"\ndiff --git ")
        if len(parents.split()) > 2 or any(
            b"\nremerge CONFLICT" not in file for file in files
        ):
            return True
    return done.returncode != 0


def _fails(root: Path, tip: str, joining: Joining, gitlab: bool) -> bool:
    """Each required check of the join has a result, and one check failed."""
    from gitlab_tools import gitlab_mr_failed_jobs, gitlab_sharded_hard_eng_prereqs
    from update_notices import _required_checks, github_failed_checks

    url, head, branch, number, row = joining
    with candidate_worktree(root, head, hooks=False) as tree:
        required = _required_checks(tree, tip)
        sharded = gitlab_sharded_hard_eng_prereqs(tree) if gitlab else None
    if gitlab:
        return bool(gitlab_mr_failed_jobs(root, row, required, sharded))
    repository = "/".join(url.split("/")[3:5]).lower()
    return bool(github_failed_checks(root, repository, head, required, number, branch))


def landed_elsewhere(
    root: Path, default: str, branch: str, *, asks: bool = True
) -> bool:
    """Whether the work of `branch` is merged although the shipping base differs: the default branch holds its files, or a merged update PR/MR held its commits, which the forge tells when `asks` allows it. It asks the network, so only a run that is about to refuse calls it."""
    from update_checkout import landed_on_default

    return landed_on_default(root, default, branch) or (
        asks and merged_by_request(root, branch)
    )


def on_its_way(commits: list[tuple[str, str, list[str]]], same: bool) -> bool:
    """The update branch holds a release that the base lacks (not the `same` one) and no commit of a person, so `update-pr` publishes it and no question about a merge is due."""
    from update_pr import RECORD_SUBJECT, generated

    return not same and all(
        subject == RECORD_SUBJECT or generated(subject, files)
        for _, subject, files in commits
    )


def update_landed(
    root: Path, default: str, commits: list[tuple[str, str, list[str]]], same: bool
) -> bool:
    """Whether the default branch or a merged request holds the update branch; the forge is asked only when the update is not on its way."""
    asks = not on_its_way(commits, same)
    return landed_elsewhere(root, default, UPDATE_REF, asks=asks)


def merged_by_request(root: Path, branch: str) -> bool:
    """Whether a merged update PR/MR of this repository held each commit of `branch`; a forge that gives no answer says no."""
    from update_pr import git_lines, holds

    tip = git_lines(root, "rev-parse", "--verify", "--quiet", branch)
    try:
        return bool(tip) and any(
            head == tip[0] or holds(root, tip[0], head) for head in _merged_heads(root)
        )
    except NO_ANSWER:
        return False


def _merged_heads(root: Path) -> list[str]:
    import json

    from forge import detect_forge
    from shipping import gh, git, origin_repository

    if detect_forge(root) == "gitlab":
        from gitlab_tools import gitlab_merged_heads

        return gitlab_merged_heads(root, UPDATE_BRANCH)
    repository = origin_repository(git(root, "remote", "get-url", "origin").strip())
    fields = ["--limit", "100", "--json", "state,headRefOid,isCrossRepository"]
    head = ["--head", UPDATE_BRANCH, "--state", "merged"]
    rows = json.loads(gh(root, "pr", "list", "-R", repository, *head, *fields))
    return [
        str(row.get("headRefOid")).lower()
        for row in rows
        if row.get("state") == "MERGED" and row.get("isCrossRepository") is False
    ]
