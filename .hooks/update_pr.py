"""Publish the prepared Hard Eng update as its own pull request, merged once its checks pass."""

import fcntl
import json
import os
import shlex
import subprocess
from collections.abc import Collection
from contextlib import nullcontext
from pathlib import Path

from gate_config import DEBT_FILE, SOURCE_FILE, WAITING_HEAD, JsonValue
from project_files import UPDATE_SUBJECT
from review_bypass import author_only_review_block
from shipping import ShippingError, _pr_url, gh, load_policy, merge_settings
from source_trees import handover
from update_notices import fix_steps
from update_runner import (
    REPAIR_SUBJECT,
    UPDATE_BRANCH,
    UPDATE_COMMAND,
    UPDATE_REF,
    candidate_worktree,
    current_commits,
    fetch_base,
    installed_revision,
    landed,
    last_result,
    lock_file,
    locked_update,
    revision_at,
    source_reader,
    update_base,
    update_bases,
    update_branch_tip,
    update_running,
)

FAILED = {
    "FAILURE",
    "TIMED_OUT",
    "CANCELLED",
    "ACTION_REQUIRED",
    "STARTUP_FAILURE",
    "ERROR",
}
SKIPPED = {"SKIPPED", "NEUTRAL", "STALE"}
BODY = (
    "Prepared by Hard Eng. It merges once its checks pass, when update-pr is run "
    "again; a failing check is fixed on this branch before other shipping."
)
MERGE_METHODS = (
    ("rebaseMergeAllowed", "--rebase"),
    ("squashMergeAllowed", "--squash"),
    ("mergeCommitAllowed", "--merge"),
)
REPAIR_TITLE = "Repair the Hard Eng installation"
RECORD_SUBJECT = "Record the old findings of the Hard Eng update"
KEEP_BRANCH = "hard-eng-update-commits"
FAILED_UPDATE = "Hard Eng update failed"


def merge_method(root: Path, url: str) -> str:
    owner, repository, _ = _pr_url(url)
    allowed = merge_settings(
        root, f"{owner}/{repository}", tuple(name for name, _ in MERGE_METHODS)
    )
    for name, flag in MERGE_METHODS:
        if allowed.get(name) is True:
            return flag
    raise ShippingError("the repository allows no merge method")


def open_pull(root: Path) -> dict[str, JsonValue] | None:
    rows = json.loads(
        gh(
            root,
            "pr",
            "list",
            "--head",
            UPDATE_BRANCH,
            "--state",
            "open",
            "--json",
            "url,title,statusCheckRollup,headRefOid,isCrossRepository,mergeStateStatus,baseRefName",
        )
    )
    if not isinstance(rows, list):
        raise ShippingError("update PR query must return a list")
    if not all(isinstance(row, dict) for row in rows):
        raise ShippingError("update PR must be an object")
    return next((row for row in rows if row.get("isCrossRepository") is False), None)


def run_key(entry: dict[str, JsonValue]) -> tuple[JsonValue, JsonValue]:
    return entry.get("workflowName"), entry.get("name")


def judged_runs(entries: list[dict[str, JsonValue]]) -> list[dict[str, JsonValue]]:
    """A cancelled run of a workflow check gives no verdict; another run of that check on this head commit gives it."""
    judged = {
        run_key(entry)
        for entry in entries
        if entry.get("workflowName")
        and entry.get("conclusion") not in {"CANCELLED", *SKIPPED}
    }
    return [
        entry
        for entry in entries
        if entry.get("conclusion") != "CANCELLED" or run_key(entry) not in judged
    ]


def rollup_entries(pull: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    rollup = pull.get("statusCheckRollup")
    entries = (
        [item for item in rollup if isinstance(item, dict)]
        if isinstance(rollup, list)
        else []
    )
    return judged_runs(entries)


def check_state(pull: dict[str, JsonValue], required: list[str] | None = None) -> str:
    entries = rollup_entries(pull)
    if any((e.get("conclusion") or e.get("state")) in FAILED for e in entries):
        return "failing"
    named = entries
    pending = not entries
    if required:
        named = [e for e in entries if (e.get("name") or e.get("context")) in required]
        pending = len({e.get("name") or e.get("context") for e in named}) < len(
            set(required)
        )
        if any((e.get("conclusion") or e.get("state")) in SKIPPED for e in named):
            return "failing"
    for entry in entries:
        outcome = entry.get("conclusion") or entry.get("state")
        if entry.get("status", "COMPLETED") != "COMPLETED" or outcome in {
            None,
            "",
            "PENDING",
            "EXPECTED",
        }:
            pending = True
    if not pending and not any(
        (e.get("conclusion") or e.get("state")) == "SUCCESS" for e in named
    ):
        return "pending"
    return "pending" if pending else "passing"


def publishing_checkout(root: Path) -> tuple[Path | None, str | None]:
    from update_checkout import UpdateWorktreeBlocked, read_update_checkout

    try:
        checkout, _, error = read_update_checkout(root)
    except UpdateWorktreeBlocked as pending:
        return None, str(pending)
    return checkout, str(error) if error is not None else None


def unfinished_update(root: Path, tip: str, single: bool = True) -> bool:
    """The update branch holds work that the base lacks; a `single` commit counts when a person made it."""
    worktree, _ = publishing_checkout(root)
    if worktree is not None and git_lines(worktree, "status", "--porcelain") != []:
        return True
    span = f"{tip}...{UPDATE_REF}"
    listing = ["log", "--right-only", "--cherry-pick", "--format=%x01%h%x1f%s"]
    ahead = generated_commits(git_lines(root, *listing, "--name-only", span) or [])
    alone = single and any(
        not generated(subject, files) and subject != RECORD_SUBJECT
        for _, subject, files in ahead
    )
    if len(ahead) <= 1 and not alone:
        return False
    return not landed(root, tip, UPDATE_REF)


def local_update_commits(root: Path, tip: str) -> list[tuple[str, str, list[str]]]:
    listing = git_lines(
        root,
        "log",
        "--right-only",
        "--cherry-pick",
        "--format=%x01%h%x1f%s",
        "--name-only",
        f"{tip}...{UPDATE_REF}",
        "--not",
        f"--exclude={UPDATE_BRANCH}",
        "--branches",
        f"--exclude=origin/{UPDATE_BRANCH}",
        "--remotes",
    )
    return generated_commits(listing or [])


def unrecorded_update(
    root: Path,
    tip: str,
    commits: list[tuple[str, str, list[str]]],
) -> bool:
    if not commits:
        return False
    from local_edits import setup_may_write
    from update_checkout import prepared_update_tip

    legacy = all(
        setup_may_write(name)
        for _, _, files in commits
        for name in files
        if name and name != DEBT_FILE
    )
    return not prepared_update_tip(
        root, update_branch_tip(root), legacy=legacy
    ) and not landed(root, tip, UPDATE_REF)


def generated_update(commits: list[tuple[str, str, list[str]]]) -> bool:
    return all(generated(subject, files) for _, subject, files in commits)


def tip_refusal(root: Path, base: str) -> tuple[str | None, str | None, bool]:
    """The new release's load refusal on the update branch tip, its debt file text (empty when absent), and whether the candidate flags stale env debt."""
    from debt_update import load_tip

    branch = f"refs/heads/{UPDATE_BRANCH}"
    with candidate_worktree(root, branch) as tip:
        mark = tip / DEBT_FILE
        text = (
            mark.read_text(encoding="utf-8", errors="replace") if mark.is_file() else ""
        )
        stale_args = (
            (root, branch, base) if text and not text.startswith(WAITING_HEAD) else None
        )
        refusal, stale = load_tip(tip, stale_args)
        return refusal, text, stale


def next_step(root: Path) -> str:
    """What to do about a stale install before shipping, from the remote base and the update PR."""
    from forge import detect_forge

    is_gitlab = detect_forge(root) == "gitlab"
    try:
        base = update_base(root)
        tip = fetch_base(root, base)
        landed = revision_at(root, tip)
        if landed is not None and landed != installed_revision(root):
            return (
                f"The update is already on {base}: run `git fetch origin {base}` and rebase this "
                f"branch on origin/{base}, then continue."
            )
        if is_gitlab:
            from gitlab_tools import gitlab_mr_check_state, gitlab_open_mr

            mr = gitlab_open_mr(root, UPDATE_BRANCH)
            pull = {"url": mr.get("web_url"), "_mr": mr} if mr is not None else None
        else:
            pull = open_pull(root)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        return f"The update PR could not be read ({error}); run `{UPDATE_COMMAND}`."
    if pull is None:
        return (
            f"No Hard Eng update PR is open: run `{UPDATE_COMMAND}`. It pushes {UPDATE_BRANCH}, "
            "opens the PR and merges it once its checks pass; no approval is needed. If the "
            f"merge request is denied, run `{UPDATE_COMMAND} --no-merge` and give the user "
            "the merge command it prints once the checks pass."
        )
    if is_gitlab:
        from gitlab_tools import gitlab_mr_check_state

        mr_obj = pull["_mr"]
        failing = (
            isinstance(mr_obj, dict)
            and gitlab_mr_check_state(root, mr_obj) == "failing"
        )
    else:
        failing = check_state(pull) == "failing"
    if failing:
        where = f"The Hard Eng update PR {pull.get('url')} is failing, and origin/{UPDATE_BRANCH}"
        remote = f"refs/remotes/origin/{UPDATE_BRANCH}"
        if fetch_update_branch(root) and (
            note := project_commit_note(root, branch_commits(root, tip, remote), where)
        ):
            return note
        return f"The Hard Eng update PR {pull.get('url')} is failing: fix it first. {fix_steps(root)}"
    return (
        f"The Hard Eng update PR {pull.get('url')} merges once its checks pass: wait for them, run "
        f"`{UPDATE_COMMAND}` to merge it, then rebase this branch on origin/{base}."
    )


def git_lines(root: Path, *args: str) -> list[str] | None:
    done = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False
    )
    return done.stdout.splitlines() if done.returncode == 0 else None


def pushes_to_fetch_url(root: Path) -> bool:
    """Whether every push of origin goes to the one URL that a fetch of origin reads."""
    destinations = git_lines(root, "remote", "get-url", "--all", "--push", "origin")
    return bool(destinations) and destinations == git_lines(
        root, "remote", "get-url", "origin"
    )


def generated_commits(lines: list[str]) -> list[tuple[str, str, list[str]]]:
    """Each commit's first field (a hash, or a marked short hash and subject), subject and changed files from one `git log --format=%x01<first>%x1f%s --name-only` listing."""
    commits = []
    for chunk in "\n".join(lines).split("\x01")[1:]:
        header, _, names = chunk.partition("\n")
        sha, _, subject = header.partition("\x1f")
        commits.append((sha, subject, names.splitlines()))
    return commits


def on_no_other_branch(
    root: Path, commits: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """The commits that no current remote branch except the update branch holds; unreadable heads keep every commit. Before it names one, it fetches the branches that this clone lacks."""
    heads = [
        line.split("\t")
        for line in git_lines(root, "ls-remote", "--heads", "origin") or []
    ]
    others = {ref: sha for sha, ref in heads if ref != f"refs/heads/{UPDATE_BRANCH}"}
    span = [*(sha for sha, _ in commits), "--not", *others.values()]
    listed = git_lines(root, "rev-list", "--ignore-missing", *span)
    if listed and git_lines(root, "rev-list", *span) is None:
        git_lines(root, "fetch", "--quiet", "--no-tags", "origin", *others)
        listed = git_lines(root, "rev-list", "--ignore-missing", *span)
    return commits if listed is None else [c for c in commits if c[0] in listed]


def refusal(commits: list[tuple[str, str]]) -> str:
    from update_checkout import KEEP_STEPS

    shown = "; ".join(f"{sha[:7]} {subject}" for sha, subject in commits[:3])
    count = (
        "1 commit that sits"
        if len(commits) == 1
        else f"{len(commits)} commits that sit"
    )
    return (
        f"origin/{UPDATE_BRANCH} holds {count} on no other branch: {shown}. The branch was not "
        f"replaced, because commits that are not generated update commits sit on it. Keep "
        f"them on their own branch {KEEP_STEPS.format(name='<name>')} Then run "
        f"`{UPDATE_COMMAND}` again."
    )


def revision_follows(revision: str, reference: str) -> bool:
    """Whether upstream's history puts revision after reference."""
    import tempfile

    from update import REPOSITORY

    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--bare",
                "--filter=blob:none",
                REPOSITORY,
                temporary,
            ],
            check=True,
            timeout=120,
        )
        ordered = subprocess.run(
            ["git", "merge-base", "--is-ancestor", reference, revision],
            cwd=temporary,
            check=False,
            timeout=30,
        )
    return revision != reference and ordered.returncode == 0


def generated(subject: str, files: Collection[str]) -> bool:
    """A commit that the update writes: the one that moves the release marker, or the repair."""
    return SOURCE_FILE in files or subject == REPAIR_SUBJECT


def branch_commits(
    root: Path, tip: str, branch: str, *marks: str
) -> list[tuple[str, str, list[str]]]:
    """The commits on `branch` and not on `tip`, oldest first, as (`<mark><short> <subject>`, subject, files); with `--cherry-mark`, `=` marks one whose patch `tip` holds."""
    listing = git_lines(
        root,
        "log",
        "--reverse",
        "--topo-order",
        "--right-only",
        *marks,
        "--format=%x01%m%h %s%x1f%s",
        "--name-only",
        f"{tip}...{branch}",
    )
    return generated_commits(listing or [])


def project_setup_edit(root: Path, base: str, names: set[str]) -> bool:
    """Whether a commit since base that no update wrote changes a file that setup writes and the release does not install, so the change mixes project work with the update; no scan runs when a file setup never writes already makes it mixed, which the update proof finds by path."""
    from local_edits import setup_may_write
    from project_files import left_out
    from update import maybe_installed

    rest = {name for name in names if not maybe_installed(name)}
    if not rest or not all(map(setup_may_write, rest)):
        return False
    listing = ["log", "--format=%x01%H%x1f%s", "--name-only", "--full-history"]
    listing += [f"{base}..HEAD", *left_out()]
    return any(
        not subject.startswith(UPDATE_SUBJECT)
        and subject != REPAIR_SUBJECT
        and bool(rest & set(files))
        for _, subject, files in generated_commits(git_lines(root, *listing) or [])
    )


def newest_generated(commits: list[tuple[str, str, list[str]]]) -> int:
    """The place of the newest generated update commit in a listing, oldest first; the length when it holds none."""
    return max(
        (
            n
            for n, (_, subject, files) in enumerate(commits)
            if generated(subject, files)
        ),
        default=len(commits),
    )


def project_commits(commits: list[tuple[str, str, list[str]]]) -> list[str]:
    """The commits that are not generated and sit under the newest generated update commit, newest first, as `short subject`; the update's own fixes sit above that commit, and an older update commit among the project commits hides none of them."""
    return [
        line[1:]
        for line, subject, files in reversed(commits[: newest_generated(commits)])
        if not generated(subject, files)
    ]


def holds(root: Path, commit: str, ref: str) -> bool:
    return git_lines(root, "merge-base", "--is-ancestor", commit, ref) is not None


def fetch_update_branch(root: Path) -> bool:
    tracking = f"+refs/heads/{UPDATE_BRANCH}:refs/remotes/origin/{UPDATE_BRANCH}"
    return git_lines(root, "fetch", "--quiet", "origin", tracking) is not None


def unused_keep_branch(root: Path, wanted: str, tip: str) -> str:
    """The name for a branch that keeps `tip`: `wanted`, or the first `wanted-2`, `wanted-3`, ... that is free; empty when a branch of one of those names already points to `tip`."""
    full = (git_lines(root, "rev-parse", "--verify", "--quiet", tip) or [tip])[0]
    number = 1
    while True:
        name = wanted if number == 1 else f"{wanted}-{number}"
        held = git_lines(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}")
        if not held:
            return name
        if held[0] == full:
            return ""
        number += 1


def project_commit_note(
    root: Path,
    listed: list[tuple[str, str, list[str]]],
    where: str,
    fetch: bool = False,
) -> str | None:
    """Name the project commits under the update commit in a `branch_commits` listing and the commits above it, and the steps that keep every commit of each branch they delete and build the update from the base again; `fetch` first reads whether origin holds them."""
    commits = project_commits(listed)
    if not commits:
        return None
    above = [
        line[1:]
        for line, subject, files in listed[newest_generated(listed) + 1 :]
        if not generated(subject, files)
    ]
    newest = commits[0].split(" ", 1)[0]
    remote = f"refs/remotes/origin/{UPDATE_BRANCH}"
    local = holds(root, newest, UPDATE_REF)
    pushed = (not fetch or fetch_update_branch(root)) and holds(root, newest, remote)
    held = [
        (UPDATE_BRANCH, UPDATE_REF, local),
        (f"origin/{UPDATE_BRANCH}", remote, pushed),
    ]
    tips = [
        (name, (git_lines(root, "rev-parse", "--short", ref) or [ref])[0])
        for name, ref, deleted in held
        if deleted
    ]
    kept: dict[str, str] = {}
    for name, tip in tips:
        if tip not in kept and not any(
            other != tip and holds(root, tip, other) for _, other in tips
        ):
            kept[tip] = name
    steps = []
    for wanted, (tip, name) in zip(
        (KEEP_BRANCH, f"{KEEP_BRANCH}-origin"), kept.items()
    ):
        if branch := unused_keep_branch(root, wanted, tip):
            steps.append(
                f"Keep every commit of {name} on its own branch: `git branch {branch} {tip}`"
            )
    if local:
        worktree, unavailable = publishing_checkout(root)
        if unavailable is not None:
            return unavailable
        if worktree is not None:
            place = shlex.quote(str(worktree))
            steps.append(f"Free the update branch: `git -C {place} switch --detach`")
        steps.append(f"Delete the local update branch: `git branch -D {UPDATE_BRANCH}`")
    if pushed and (expected := git_lines(root, "rev-parse", remote)):
        steps.append(
            "Delete the remote update branch, which closes its PR: "
            f"`git push --force-with-lease={UPDATE_BRANCH}:{expected[0]} origin --delete {UPDATE_BRANCH}`"
        )
    steps.append(
        f"Run `{UPDATE_COMMAND}`. It builds the update from the base branch again and opens a new PR"
    )
    names = "".join(f"\n  {line}" for line in commits)
    fixes = "".join(f"\n  {line}" for line in reversed(above))
    also = (
        f"\nIt also holds these commits above its update commit:{fixes}"
        if above
        else ""
    )
    numbered = "".join(f"\n{number}. {step}." for number, step in enumerate(steps, 1))
    return (
        f"{where} holds commits under its update commit that are not part of the update:{names}\n"
        "The branch is not a pure update, so it must be built again from the base branch."
        f"{also}\nMove them off the update branch:{numbered}"
    )


def replaceable_remote(root: Path, base: str) -> tuple[str | None, bool]:
    """The remote update tip to lease against (None after refusing to overwrite someone's fix), and whether a fetch just read it."""
    fetched = fetch_update_branch(root)
    remote = f"refs/remotes/origin/{UPDATE_BRANCH}"
    if (
        not fetched
        and git_lines(root, "ls-remote", "--heads", "origin", UPDATE_BRANCH) == []
    ):
        git_lines(root, "update-ref", "-d", remote)
        return "", False
    lease = update_lease(root, base, remote)
    return lease, fetched


def update_lease(root: Path, base: str, remote: str) -> str | None:
    tip = git_lines(root, "rev-parse", "--verify", "--quiet", remote)
    if not tip:
        return ""
    if (
        git_lines(root, "merge-base", "--is-ancestor", tip[0], UPDATE_BRANCH)
        is not None
    ):
        return tip[0]
    commits = git_lines(
        root,
        "log",
        "--format=%x01%H%x1f%s",
        "--name-only",
        "--cherry-pick",
        "--right-only",
        "--no-merges",
        f"origin/{base}...{remote}",
    )
    if commits is None:
        if landed(root, f"origin/{base}", remote):
            return tip[0]
        print(
            f"origin/{UPDATE_BRANCH} could not be compared with origin/{base}, so it was not replaced."
        )
        return None
    strays = [
        (sha, subject)
        for sha, subject, files in generated_commits(commits)
        if not generated(subject, files)
    ]
    if strays:
        if landed(root, f"origin/{base}", remote):
            return tip[0]
        strays = on_no_other_branch(root, strays)
    if strays:
        from update_carriers import landed_elsewhere

        if landed_elsewhere(root, update_bases(root)[1], remote):
            return tip[0]
        print(refusal(strays))
        return None
    theirs = revision_at(root, remote)
    ours = revision_at(root, f"refs/heads/{UPDATE_BRANCH}")
    if theirs and ours and revision_follows(theirs, ours):
        print(
            f"origin/{UPDATE_BRANCH} holds a newer Hard Eng update than this branch, so it was "
            f"not replaced. Run `{UPDATE_COMMAND}` after `git fetch origin {UPDATE_BRANCH}` "
            "to rebuild this branch from the newer release."
        )
        return None
    return tip[0]


def scan_update(root: Path, branch: str) -> bool:
    """Run the new release's `adopt --update` in the tree of the update branch; True when it recorded. Each gate stops at its own limit, and a rerun reuses the passes the gate store holds."""
    command = ["python3", ".hooks/hard-eng.py", "adopt", "--update"]
    print(
        f"Recording the project's old findings with the new release in {DEBT_FILE}; on a large project this takes a few minutes.",
        flush=True,
    )
    done = subprocess.run(command, cwd=root, check=False, env=handover())
    if done.returncode:
        print(
            f"Recording the old findings failed (exit {done.returncode}); {branch} was not pushed."
        )
        return False
    return True


def record_waiting(root: Path, text: str | None = None, *, stale: bool = False) -> bool:
    """Scan with the new release when the update branch holds the waiting mark or stale env debt, and commit the record; False leaves the branch as it was."""
    from local_edits import setup_may_write
    from update_checkout import (
        PREPARED_UPDATE,
        prepared_update_tip,
    )

    branch = f"refs/heads/{UPDATE_BRANCH}"
    if text is None:
        text = "\n".join(git_lines(root, "show", f"{branch}:{DEBT_FILE}") or [])
    waiting = text.startswith(WAITING_HEAD)
    if not text or not (waiting or stale):
        return True
    worktree, unavailable = publishing_checkout(root)
    if unavailable is not None:
        print(unavailable)
        return False
    if worktree is not None and git_lines(worktree, "status", "--porcelain") != []:
        print(
            f"{worktree} holds uncommitted changes on {UPDATE_BRANCH}, so the old findings were not "
            f"recorded and {UPDATE_BRANCH} was not pushed. Commit or remove them, then run `{UPDATE_COMMAND}` again."
        )
        return False
    tip = (git_lines(root, "rev-parse", branch) or [""])[0]
    files = (
        git_lines(root, "diff-tree", "--no-commit-id", "--name-only", "-r", tip) or []
    )
    folding = (
        ["--amend", "--no-edit"] if SOURCE_FILE in files else ["-m", RECORD_SUBJECT]
    )
    ctx = nullcontext(worktree) if worktree else candidate_worktree(root, branch)
    with ctx as tree:
        if not scan_update(tree, UPDATE_BRANCH):
            return False
        if not git_lines(tree, "status", "--porcelain", "--", DEBT_FILE):
            return not waiting
        subprocess.run(["git", "add", "-A", "--", DEBT_FILE], cwd=tree, check=True)
        cmd = ["git", "commit", "--quiet", *folding, "--only", "--", DEBT_FILE]
        if code := subprocess.run(cmd, cwd=tree, check=False).returncode:
            print(
                f"The commit of the recorded {DEBT_FILE} failed (exit {code}); {UPDATE_BRANCH} was not pushed."
            )
            return False
        folded = (git_lines(tree, "rev-parse", "HEAD") or [""])[0]
        if worktree is None:
            legacy = all(setup_may_write(name) for name in files if name != DEBT_FILE)
            prepared = prepared_update_tip(root, tip, legacy=legacy)
            message = PREPARED_UPDATE if prepared else RECORD_SUBJECT
            if (
                git_lines(root, "update-ref", "-m", message, branch, folded, tip)
                is None
            ):
                print(
                    f"{UPDATE_BRANCH} moved while the old findings were recorded; it was not pushed."
                )
                return False
    return True


def push_lease(root: Path, base: str, check_tip: bool) -> tuple[str | None, bool]:
    refusal, debt_text, stale = (
        tip_refusal(root, base) if check_tip else (None, None, False)
    )
    if refusal is not None:
        print(
            f"The new release cannot load the checks of this project on {UPDATE_BRANCH}: "
            f"{refusal}. {fix_steps(root, repair=False)}"
        )
        return None, False
    if debt_text != "" and not record_waiting(root, debt_text, stale=stale):
        return None, False
    return replaceable_remote(root, base)


def settle(
    root: Path,
    url: str,
    head: str,
    state: str,
    merge: bool,
    pull: dict[str, JsonValue] | None,
    repair: bool | None = None,
) -> int:
    print(f"Hard Eng update PR {url}: checks {state}.")
    if state == "failing":
        print(fix_steps(root, repair))
        return 1
    if state != "passing":
        option = "" if merge else " --no-merge"
        print(
            f"Not merged yet. Run `{UPDATE_COMMAND}{option}` again once the checks pass."
        )
        return 0
    waiting = "--auto"
    if (pull or {}).get("mergeStateStatus") == "BLOCKED":
        problem = author_only_review_block(root, url, head)
        if problem is None:
            waiting = "--admin"
        else:
            print(f"Auto-merge waits for the PR's merge rules: {problem}.")
    merging = ["pr", "merge", url, waiting, merge_method(root, url)]
    merging += ["--match-head-commit", head]
    if not merge:
        print(
            f"Not merged (--no-merge); ask the user to merge it with "
            f"`{shlex.join(['gh', *merging])}`."
        )
        return 0
    gh(root, *merging)
    print(f"Merge requested for {head[:12]}.")
    return 0


def wait_for_running_update(root: Path) -> None:
    if not update_running(root):
        return
    print("Waiting for the running Hard Eng update to finish.", flush=True)
    with lock_file(root).open() as handle:
        fcntl.flock(handle, fcntl.LOCK_SH)


def push_lines(root: Path, expected: str) -> tuple[bool, bool, str]:
    """Push the update branch from a checkout of its tip, so the update's own pre-push code judges it: this checkout when it is at the tip, else a new worktree with this checkout's local files and hooks folder, which runs this checkout's hooks folder when only this checkout finds a pre-push hook; say as `pushed_from` does, and name the hook of a refused push that runs another release."""
    from hook_launchers import hook_identity
    from update_notices import other_code_note

    if git_lines(root, "rev-parse", "HEAD") == git_lines(root, "rev-parse", UPDATE_REF):
        passed, stopped = pushed_from(root, expected, None)
        note = "" if passed else other_code_note(root, pre_push_hook(root))
        return passed, stopped, note
    from ship_actions import prepare_checkout, snapshot_environment

    environment = snapshot_environment(root)
    with candidate_worktree(root, UPDATE_REF, hooks=False) as tree:
        prepare_checkout(root, tree, environment)
        own = pre_push_hook(tree)
        mine = None if own else pre_push_hook(root)
        caller = [] if mine is None else ["-c", f"core.hooksPath={mine.parent}"]
        passed, stopped = pushed_from(tree, expected, environment, caller)
        if passed:
            return passed, stopped, ""
        # A hook in the temporary tree is the pushed one and is gone after the push.
        if own and (mine := pre_push_hook(root)):
            mine = mine if hook_identity(own) == hook_identity(mine) else None
        return passed, stopped, other_code_note(root, mine)


def pre_push_hook(checkout: Path) -> Path | None:
    # `--path-format=absolute` gives the file behind a linked hook, not the hook.
    found = git_lines(checkout, "rev-parse", "--git-path", "hooks/pre-push")
    hook = (checkout / found[0]).absolute() if found else None
    return hook if hook and hook.is_file() and os.access(hook, os.X_OK) else None


def pushed_from(
    checkout: Path,
    expected: str,
    environment: dict[str, str] | None,
    options: list[str] | None = None,
) -> tuple[bool, bool]:
    """Push the update branch with the given git options, showing each line as it comes; say whether it passed and whether the pre-push check named a signal stop."""
    from push_text import STOP_MARK

    push = subprocess.Popen(
        ["git", *(options or []), "push", expected, "origin", UPDATE_BRANCH],
        cwd=checkout,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    stopped = False
    for line in push.stdout or ():
        print(line, end="", flush=True)
        stopped = stopped or STOP_MARK in line
    return push.wait() == 0, stopped


def failed_push(root: Path, stopped: bool, other_code: str, repair: bool) -> int:
    """Say what a failed push of the update branch means; a stop by a signal is no fault, and `other_code` says that another release judged the push."""
    if stopped:
        print(
            f"The push of {UPDATE_BRANCH} was stopped by a signal. The stop is not a "
            "fault in the project. Fix any other failure printed above, then run "
            f"`{UPDATE_COMMAND}` again."
        )
        return 1
    if other_code:
        print(other_code)
        return 1
    if repair:
        print(
            f"The push of {UPDATE_BRANCH} failed; the lines above give the reason. If they show "
            f"no failing check, the project is not at fault: run `{UPDATE_COMMAND}` again. A check "
            "or a gate that was stopped before it finished is no failing check. If they show a "
            f"failing check, do these steps: {fix_steps(root, repair)}"
        )
        return 1
    print(
        f"The push of {UPDATE_BRANCH} failed; the lines above give the reason. "
        "If the output says the check was stopped before it finished, the stop is "
        "not a fault, and neither is a gate that the stop ended: fix any other "
        f"failure printed above, then run `{UPDATE_COMMAND}` again. If a failing "
        "check is printed above with no stop line, the new release found a fault "
        f"in this project. {fix_steps(root, repair)} If no failing check is printed, the "
        f"project is not at fault: run `{UPDATE_COMMAND}` again."
    )
    return 1


type Listing = list[tuple[str, str, list[str]]]


def rebuilt(root: Path, tip: str, held: bool) -> tuple[str, str | None, Listing | None]:
    """Prepare the newest release: what the update said, and the release and commits that the update branch then has to publish; a branch that was `held` back stays so."""
    from update_checkout import held_back, held_releases

    outcome, listed = locked_update(root), None
    print(outcome)
    releases = held_releases(root, tip)
    revision = releases.branch
    if revision is None or outcome.startswith(FAILED_UPDATE):
        return outcome, revision, None
    if unfinished_update(root, tip, single=releases.base is not None):
        nothing = held or (revision != releases.base and held_back(root, tip, releases))
    else:
        listed = current_commits(root, tip)
        nothing = listed is None
    return outcome, None if nothing else revision, listed


def waiting(root: Path, base: str, tip: str) -> tuple[str, Listing, bool] | int:
    """The release and commits that the update branch has to publish, and whether they are a repair; else say why nothing is published, and give the exit code."""
    from update_checkout import (
        branch_releases,
        held_alone,
        kept_subjects,
        nothing_note,
        older_alone,
        outdated,
    )

    current = revision_at(root, tip)
    with source_reader(root) as read:
        releases = branch_releases(read, current)
    revision = releases.branch
    outcome: str | None = None
    stale, listed, held = outdated(root, tip, releases)
    if held and (outcome := older_alone(root, tip, releases)):
        print(outcome)
        stale, revision = False, None
    while True:
        if stale:
            outcome, revision, listed = rebuilt(root, tip, held)
        if (outcome or "").startswith(FAILED_UPDATE):
            return 1
        if listed is None:
            listed = branch_commits(root, tip, UPDATE_REF, "--cherry-mark")
        if revision is not None and revision != current:
            return revision, listed, False
        kept = kept_subjects(root, tip, listed)
        if revision is not None and open_repair(root, base, tip, kept):
            return revision, listed, True
        if outcome is not None or held_alone(root, tip, kept):
            print(nothing_note(root, base, current, outcome, kept))
            return 0
        stale = True


def publish(root: Path, merge: bool = True) -> int:
    from update_drops import still_named

    wait_for_running_update(root)
    base = update_base(root)
    tip = fetch_base(root, base)
    found = waiting(root, base, tip)
    if isinstance(found, int):
        return found
    revision, listed, repair = found
    if note := project_commit_note(root, listed, UPDATE_BRANCH, fetch=True):
        print(note)
        return 1
    if naming := still_named(root, tip, UPDATE_REF, last_result(root)):
        print(naming, flush=True)
    lease, fetched = push_lease(root, base, not repair)
    if lease is None:
        return 1
    if not (
        fetched
        and [lease] == git_lines(root, "rev-parse", UPDATE_REF)
        and pushes_to_fetch_url(root)
    ):
        expected = f"--force-with-lease={UPDATE_REF}:{lease}"
        pushed_ok, stopped, other_code = push_lines(root, expected)
        if not pushed_ok:
            return failed_push(root, stopped, other_code, repair)
    title = REPAIR_TITLE if repair else f"{UPDATE_SUBJECT}{revision[:12]}"
    return _publish_pull_request(root, base, title, merge)


def open_repair(root: Path, base: str, tip: str, kept: list[str]) -> bool:
    """A repair on the update branch still waits for its merge: it is built on the current base, or its pull request is open."""
    return REPAIR_SUBJECT in kept and (
        holds(root, tip, UPDATE_REF) or _has_open_update(root, base)
    )


def _has_open_update(root: Path, base: str) -> bool:
    from forge import detect_forge

    if detect_forge(root) == "gitlab":
        from gitlab_tools import gitlab_open_mr

        return gitlab_open_mr(root, UPDATE_BRANCH, base) is not None
    return open_pull(root) is not None


def _publish_pull_request(root: Path, base: str, title: str, merge: bool) -> int:
    from forge import detect_forge

    if detect_forge(root) == "gitlab":
        from gitlab_tools import gitlab_publish_mr

        return gitlab_publish_mr(
            root,
            base,
            UPDATE_BRANCH,
            title,
            BODY,
            merge,
            lambda: fix_steps(root, title == REPAIR_TITLE),
            UPDATE_COMMAND,
        )
    pull = open_pull(root)
    if pull is None:
        created = gh(
            root,
            "pr",
            "create",
            "--base",
            base,
            "--head",
            UPDATE_BRANCH,
            "--title",
            title,
            "--body",
            BODY,
        )
        url = created.strip().splitlines()[-1]
    else:
        url = str(pull["url"])
        if pull.get("title") != title:
            gh(root, "pr", "edit", url, "--title", title)
    head = (git_lines(root, "rev-parse", f"refs/heads/{UPDATE_BRANCH}") or [""])[0]
    pull = open_pull(root)
    policy = load_policy(root, required=False)
    state = (
        check_state(pull, policy["checks"] if policy else None) if pull else "pending"
    )
    if pull is not None and pull.get("headRefOid") != head:
        state = "pending"
    return settle(root, url, head, state, merge, pull, title == REPAIR_TITLE)
