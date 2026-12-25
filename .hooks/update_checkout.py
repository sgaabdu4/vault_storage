import os
import shlex
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import NamedTuple

from gate_config import DEBT_FILE, SOURCE_FILE
from local_edits import edits_back, edits_stay, leave_step
from project_files import UPDATE_BRANCH, UPDATE_REF, git_folder, update_branch_tip
from submodules import MovedPin, query
from update_runner import (
    NO_NEWER,
    REPAIR_SUBJECT,
    UP_TO_DATE,
    UPDATE_COMMAND,
    current_commits,
    current_head,
    fetch_base,
    landed,
    last_result,
    moved_from,
    ready_message,
    revision_at,
    source_reader,
    update_base,
    update_bases,
)

UNFINISHED = (
    f"Hard Eng update branch {UPDATE_BRANCH} holds unfinished work; finish it with "
    f"`{UPDATE_COMMAND}`, or commit any edits in its worktree, keep it on its own branch "
    f"with `git branch <name> {UPDATE_BRANCH}`, "
    "then run `python3 .hooks/hard-eng.py update`, before a newer update is prepared."
)
OLD_REPAIR = (
    f"Nothing was published. {UPDATE_BRANCH} holds a repair for an older {{base}}, and no "
    "pull request is open for it. Run setup again in the root folder of this project: "
    "`{setup}`. If it prints that an update is ready, run "
    f"`{UPDATE_COMMAND}` again. If not, no repair is needed."
)
HELD_TWICE = (
    "Nothing was published: Hard Eng is current on {base}. "
    f"{UPDATE_BRANCH} holds commits that {{base}} lacks, and another branch holds them too."
)
SAME_RELEASE = "on top of a release that the base branch already holds"
OLDER_RELEASE = "on top of an older release than the base branch holds"
NO_RELEASE = f"and no release can be read from {UPDATE_BRANCH}"
LEFT_OVER = (
    f"Hard Eng update branch {UPDATE_BRANCH} holds commits that the base branch lacks, "
    f"{SAME_RELEASE}. First rename that branch, "
    f"which keeps its commits: `git branch -m {UPDATE_BRANCH} <name>`.{{origin}} Then run "
    "`python3 .hooks/hard-eng.py update`: it prepares the next release when one is available. Your "
    "commits stay in this clone, on each branch that you named."
)
KEEP_STEPS = (
    f"in this clone: `git fetch origin`, then `git branch {{name}} origin/{UPDATE_BRANCH}`. "
    f"Then delete {UPDATE_BRANCH} on origin, which closes its open pull request: `git push "
    f"--force-with-lease={UPDATE_BRANCH}:{{name}} origin --delete {UPDATE_BRANCH}`."
)
KEEP_ORIGIN = (
    f" origin/{UPDATE_BRANCH} holds commits too. Keep them on a new branch "
    f"{KEEP_STEPS.format(name='<name>-origin')}"
)
NO_ORDER = (
    f"Hard Eng could not read from {{repository}} which release is newer, the one on {UPDATE_BRANCH} "
    f"or the one on the base branch. {UPDATE_BRANCH} stays as it is. When that repository "
    "answers, run `python3 .hooks/hard-eng.py update`{again}."
)
type PinChanges = tuple[Path, str, list[MovedPin]]


class UpdateWorktreeBlocked(ValueError):
    pass


class Releases(NamedTuple):
    """The release of the base, of the update branch, and the one that this branch had before its own update. `update` names the commit of that update when its words do not prove the move."""

    base: str | None
    branch: str | None
    before: str | None
    update: str | None = None


class RemovedUpdateSubmodule(UpdateWorktreeBlocked):
    def __init__(self, checkout: Path, holder: Path) -> None:
        self.checkout = checkout
        super().__init__(
            f"The update drops {checkout}. Keep its checkout with `{leave_step(holder)}`, then rerun `python3 .hooks/hard-eng.py update`."
        )


def update_checkout(
    root: Path, registration: list[dict[str, str]] | None = None
) -> tuple[Path | None, bool]:
    from ship_actions import worktrees

    entries = worktrees(root) if registration is None else registration
    for index, fields in enumerate(entries):
        if fields.get("branch") == f"refs/heads/{UPDATE_BRANCH}":
            folder = Path(fields["worktree"])
            if folder.is_dir() and registered_update_checkout(root, folder):
                return folder, index == 0
            if "locked" in fields:
                raise UpdateWorktreeBlocked(
                    f"Reconnect the storage for the locked update checkout at {folder}, then rerun `python3 .hooks/hard-eng.py update`."
                )
            remove = shlex.join(
                ["git", "-C", str(root), "worktree", "remove", "--force", str(folder)]
            )
            raise UpdateWorktreeBlocked(
                f"The registered update checkout at {folder} is missing. If it moved, run `git worktree repair <new-path>` in {root}. "
                f"If you deleted it and need none of its staged changes, run `{remove}`. Then retry the update."
            )
    return None, False


def registered_update_checkout(root: Path, folder: Path) -> bool:
    common = query(
        None, root, "rev-parse", "--path-format=absolute", "--git-common-dir"
    )
    state = query(
        None,
        folder,
        "rev-parse",
        "--path-format=absolute",
        "--show-toplevel",
        "--git-common-dir",
        "--symbolic-full-name",
        "HEAD",
    )
    return common is not None and (state or "").splitlines() == [
        str(folder.resolve()),
        common.strip(),
        UPDATE_REF,
    ]


def branch_releases(read: Callable[[str], str | None], base: str | None) -> Releases:
    """The older commits are read only for a branch with another release than the base, when no update commit says that it moved this release."""
    branch = before = read(UPDATE_REF)
    if base is None or branch is None or base == branch:
        return Releases(base, branch, before)
    if moved_from(read, branch, base):
        return Releases(base, branch, base)
    steps = 0
    while before == branch:
        steps += 1
        before = read(f"{UPDATE_REF}~{steps}")
    return Releases(base, branch, before, f"{UPDATE_REF}~{steps - 1}")


def held_releases(root: Path, tip: str) -> Releases:
    """The releases with the base at `tip`, from one Git process."""
    with source_reader(root) as read:
        return branch_releases(read, read(tip))


def older_release(root: Path, releases: Releases, again: str = "") -> bool:
    """The base holds a newer release than the update branch. The updater moves a branch only forward, so a branch that it moved from the release of the base is newer: the update commit says so, or for an older Hard Eng the reflog of this clone. The Hard Eng repository is asked for each other one. `again` ends the step when `update` itself asks."""
    from update import REPOSITORY
    from update_pr import revision_follows

    base, branch, before, update = releases
    if base is None or branch is None or base == branch:
        return False
    if before == base and (update is None or updater_wrote(root, update)):
        return False
    try:
        return revision_follows(base, branch)
    except (OSError, subprocess.SubprocessError) as error:
        note = NO_ORDER.format(repository=REPOSITORY, again=again)
        raise UpdateWorktreeBlocked(note) from error


def outdated(
    root: Path, tip: str, releases: Releases
) -> tuple[bool, list[tuple[str, str, list[str]]] | None, bool]:
    """Whether the update branch has nothing that may be published, so the newest release may replace it, its commits when they are read, and whether it is held back with unfinished work."""
    from update_pr import unfinished_update

    if releases.branch is None:
        return True, None, False
    if releases.branch == releases.base:
        return merged_update(root, tip), None, False
    if unfinished_update(root, tip, single=releases.base is not None):
        held = held_back(root, tip, releases)
        return held, None, held
    listed = current_commits(root, tip)
    return listed is None, listed, False


def held_back(root: Path, tip: str, releases: Releases) -> bool:
    """An unfinished update branch stays unpublished: its release is older, or the base holds no source file. A source file that cannot be read is no proof."""
    from update_pr import git_lines

    if releases.base is None:
        return git_lines(root, "ls-tree", "--name-only", tip, "--", SOURCE_FILE) == []
    return older_release(root, releases)


def older_alone(root: Path, tip: str, releases: Releases) -> str | None:
    """What `update` says of a held back branch that alone holds commits on an older release, with no second question about the order; None when the base, a checkout or another branch decides, which only a run of `update` tells."""
    from update_pr import publishing_checkout

    if releases.base is None or publishing_checkout(root) != (None, None):
        return None
    if not holds_alone(root, tip):
        return None
    return f"No update was prepared. {left_over_note(root, OLDER_RELEASE)}"


def left_over_note(root: Path, state: str = SAME_RELEASE) -> str:
    """The steps for a person's commits on the update branch. A push to another branch name is judged as ordinary work, so a hook can refuse it; a deletion on origin is not judged."""
    from update_pr import fetch_update_branch

    steps = LEFT_OVER.replace(SAME_RELEASE, state)
    return steps.format(origin=KEEP_ORIGIN if fetch_update_branch(root) else "")


def repair_waits(root: Path, tip: str) -> bool:
    """`update-pr` still publishes the repair on the update branch; a forge that gives no answer counts as yes."""
    from update_pr import open_repair

    try:
        return open_repair(root, update_base(root), tip, [REPAIR_SUBJECT])
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


def unfinished_note(
    root: Path,
    tip: str,
    subjects: list[str],
    same: bool,
    releases: Releases | None = None,
) -> str:
    """The refusal for an update branch that has not landed: `update-pr` finishes a branch that brings a newer release or a repair to the base at `tip`, not one with the `same` release as the base."""
    if releases is not None and releases.branch is None:
        return f"No update was prepared. {left_over_note(root, NO_RELEASE)}"
    if releases is not None and older_release(root, releases, " again"):
        return f"No update was prepared. {left_over_note(root, OLDER_RELEASE)}"
    if not same or (REPAIR_SUBJECT in subjects and repair_waits(root, tip)):
        return UNFINISHED
    return f"No update was prepared. {left_over_note(root)}"


def kept_subjects(
    root: Path, tip: str, listed: list[tuple[str, str, list[str]]]
) -> list[str]:
    """The subjects of a person's commits and of a repair that the base at `tip` lacks, by patch and by content; the update's own commit is no such commit."""
    from update_pr import generated

    kept = [
        subject
        for line, subject, files in listed
        if not line.startswith("=")
        and (subject == REPAIR_SUBJECT or not generated(subject, files))
    ]
    return kept if kept and not landed(root, tip, UPDATE_REF) else []


def holds_alone(root: Path, tip: str) -> bool:
    """`held_alone` for the commits that the update branch of this clone has now."""
    from update_pr import branch_commits

    listed = branch_commits(root, tip, UPDATE_REF, "--cherry-mark")
    return held_alone(root, tip, kept_subjects(root, tip, listed))


def held_alone(root: Path, tip: str, kept: list[str]) -> bool:
    """The update branch alone holds a person's commits, so an update refuses to replace it; the base lacks the `kept` ones."""
    from update_carriers import landed_elsewhere
    from update_pr import generated_update, local_update_commits

    return (
        bool(kept)
        and not generated_update(local_update_commits(root, tip))
        and not landed_elsewhere(root, update_bases(root)[1], UPDATE_REF)
    )


def nothing_note(
    root: Path, base: str, current: str | None, outcome: str | None, kept: list[str]
) -> str:
    """Why `update-pr` publishes nothing. `outcome` is what the update said; it is None when none ran, because the update branch alone holds a person's commits. An update that is ready with the release `current` of the base changes nothing there. `kept` has the `kept_subjects`."""
    from hook_chain import SETUP_COMMAND

    if outcome is None:
        return f"Nothing was published. {left_over_note(root)}"
    if not outcome.startswith((NO_NEWER, UP_TO_DATE, ready_message(current or ""))):
        return "Nothing was published: the lines above give the reason."
    if REPAIR_SUBJECT in kept:
        return OLD_REPAIR.format(base=base, setup=SETUP_COMMAND)
    if kept:
        return HELD_TWICE.format(base=base)
    return f"Nothing to publish: Hard Eng is current on {base}. Last update result: {last_result(root)}"


def merged_update(root: Path, tip: str) -> bool:
    """The update branch holds nothing the base lacks, so it is left over from a merged update."""
    from update_pr import git_lines

    branch = f"refs/heads/{UPDATE_BRANCH}"
    ahead = git_lines(
        root,
        "rev-list",
        "--count",
        "--right-only",
        "--cherry-pick",
        f"{tip}...{branch}",
    )
    return ahead == ["0"] or landed(root, tip, branch)


def landed_on_default(
    root: Path, default: str, branch: str = f"refs/heads/{UPDATE_BRANCH}"
) -> bool:
    """Whether the default branch on origin holds each file that `branch` changed, for a project that ships to another branch. It fetches, so only a run that is about to refuse asks; an empty `default` or a failed fetch says no."""
    try:
        return bool(default) and landed(root, fetch_base(root, default), branch)
    except subprocess.SubprocessError:
        return False


def branch_worktree(root: Path) -> Path | None:
    return update_checkout(root)[0]


def refuse_running_checkout(root: Path, worktree: Path, primary: bool) -> None:
    if primary:
        raise UpdateWorktreeBlocked(
            f"{UPDATE_BRANCH} is checked out in {worktree}; switch the main checkout to another branch, then rerun `python3 .hooks/hard-eng.py update`."
        )
    if worktree.resolve() == root.resolve():
        from ship_actions import worktrees

        main = worktrees(root)[0]["worktree"]
        raise UpdateWorktreeBlocked(
            f"Run `python3 .hooks/hard-eng.py update` from the main checkout at {main} to update {worktree} without replacing its running code."
        )


def read_update_checkout(
    root: Path,
) -> tuple[Path | None, bool, UpdateWorktreeBlocked | None]:
    from ship_actions import worktrees

    registration = worktrees(root)
    try:
        checkout, primary = update_checkout(root, registration)
    except UpdateWorktreeBlocked as error:
        return None, False, error
    if (
        checkout is None
        and (pending := pending_reattachment(root, registration)) is not None
    ):
        raise UpdateWorktreeBlocked(reattachment_step(pending))
    return checkout, primary, None


def update_worktree_dirty(worktree: Path) -> bool:
    from worktree_cleanup import unfinished

    return (
        query(
            None,
            worktree,
            "status",
            "--porcelain",
            "--untracked-files=normal",
            "--ignore-submodules=none",
        )
        != ""
    ) or bool(unfinished(git_folder(worktree)))


def has_intent_to_add(worktree: Path) -> bool:
    diff = ("diff", "--cached", "--name-only", "--diff-filter=A", "-z")
    visible = query(None, worktree, *diff, "--ita-visible-in-index")
    if not visible:
        return False
    staged = query(None, worktree, *diff, "--ita-invisible-in-index")
    return staged is None or visible != staged


def built_commit(candidate: Path, tip: str) -> str | None:
    """The update worktree is private, so its new HEAD is the updater's commit; a repair keeps the revision and needs its subject."""
    commit = current_head(candidate)
    if not commit or commit == tip:
        return None
    if revision_at(candidate, commit) != revision_at(candidate, tip):
        return commit
    subject = subprocess.check_output(
        ["git", "log", "-1", "--format=%s", commit], cwd=candidate, text=True
    )
    return commit if subject.strip() == REPAIR_SUBJECT else None


def failure_kind(error: Exception) -> type[Exception]:
    """The base class a caller catches for this error; each takes one message."""
    for kind in (UpdateWorktreeBlocked, subprocess.SubprocessError, OSError, TypeError):
        if isinstance(error, kind):
            return kind
    return ValueError


def save_worktree_edits(
    worktree: Path, holder: Path | None = None
) -> UpdateWorktreeBlocked:
    from submodules import submodule_names
    from worktree_cleanup import unfinished

    holder = holder or worktree
    if query(None, worktree, "ls-files", "--unmerged", "-z"):
        return UpdateWorktreeBlocked(
            f"Resolve the conflicts and finish the Git operation in {worktree}, then rerun `python3 .hooks/hard-eng.py update`."
        )
    if unfinished(git_folder(worktree)):
        return UpdateWorktreeBlocked(
            f"Finish the Git operation in {worktree}, then rerun `python3 .hooks/hard-eng.py update`."
        )
    for path in submodule_names(worktree, None):
        nested = worktree / path
        if not (nested / ".git").exists():
            continue
        if update_worktree_dirty(nested):
            return save_worktree_edits(nested, holder)
        if query(
            None,
            worktree,
            "diff",
            "--name-only",
            "--ignore-submodules=dirty",
            "HEAD",
            "--",
            path,
        ):
            if query(
                None,
                worktree,
                "diff",
                "--cached",
                "--name-only",
                "--ignore-submodules=none",
                "--",
                path,
            ):
                return UpdateWorktreeBlocked(edits_stay(worktree, holder))
            return UpdateWorktreeBlocked(
                f"Save the commit in {nested} on a branch and restore its recorded checkout, then rerun `python3 .hooks/hard-eng.py update`."
            )
    return UpdateWorktreeBlocked(edits_stay(worktree, holder))


PREPARED_UPDATE = "Hard Eng prepared update"
RESTORED_UPDATE = "Hard Eng restored update"
PROTECTED_SWITCH = (
    "-c",
    f"core.hooksPath={os.devnull}",
    "switch",
    "--no-overwrite-ignore",
    "--no-recurse-submodules",
)


def set_update_branch(
    root: Path, commit: str, expected: str, message: str = PREPARED_UPDATE
) -> bool:
    command = [
        "git",
        "update-ref",
        "--create-reflog",
        "-m",
        message,
        UPDATE_REF,
        commit,
        expected,
    ]
    moved = subprocess.run(command, cwd=root, capture_output=True, check=False)
    if moved.returncode and update_branch_tip(root) == expected:
        raise ValueError(moved.stderr.decode().strip())
    return moved.returncode == 0


def land_prepared_update(
    root: Path, worktree: Path | None, commit: str, expected: str
) -> bool:
    if worktree is None:
        return branch_worktree(root) is None and set_update_branch(
            root, commit, expected
        )
    if not clean_expected_checkout(root, worktree, expected):
        return False
    pins = refuse_ignored_submodule_collision(worktree, expected, commit)
    branches = submodule_branches(pins)
    if not clean_expected_checkout(root, worktree, expected):
        return False

    # Checkout protects local files before the ref moves.
    try:
        if problem := switch_update(worktree, "--detach", commit):
            raise UpdateWorktreeBlocked(
                f"Fix the checkout failure in {worktree}, then rerun `python3 .hooks/hard-eng.py update`. Git reported {problem}."
            )
        if checkout_head(worktree) != (commit, "HEAD"):
            return False
        sync_update_submodules(pins)
        return attach_prepared_update(root, worktree, commit, expected)
    finally:
        recover_detached_update(root, worktree, commit, expected, branches)


def checkout_head(worktree: Path) -> tuple[str, str]:
    read = query(None, worktree, "rev-parse", "HEAD", "--symbolic-full-name", "HEAD")
    commit, _, ref = (read or "").partition("\n")
    return commit, ref.strip()


def attach_prepared_update(
    root: Path, worktree: Path, commit: str, expected: str
) -> bool:
    if branch_worktree(root) is not None or checkout_head(worktree) != (commit, "HEAD"):
        return False
    if not set_update_branch(root, commit, expected):
        return False
    attached = False
    try:
        if checkout_head(worktree) != (commit, "HEAD"):
            return False
        restore_update_checkout(root, worktree)
        if checkout_head(worktree) != (commit, UPDATE_REF):
            return False
        if problem := run_checkout_hook(worktree, expected, commit):
            raise UpdateWorktreeBlocked(
                f"Fix the checkout hook in {worktree}, then rerun `python3 .hooks/hard-eng.py update`. Git reported {problem}."
            )
        attached = checkout_head(worktree) == (commit, UPDATE_REF)
        if attached and update_worktree_dirty(worktree):
            raise save_worktree_edits(worktree)
        return attached
    finally:
        if not attached:
            rollback_prepared_update(root, worktree, commit, expected)


def recover_detached_update(
    root: Path,
    worktree: Path,
    commit: str,
    expected: str,
    branches: dict[Path, tuple[str, str]],
) -> None:
    previous, ref = checkout_head(worktree)
    if ref != "HEAD" or previous not in (commit, expected):
        return
    current = update_branch_tip(root)
    pins = (
        protect_restoration(worktree, previous, current)
        if current and previous != current
        else []
    )
    if checkout_head(worktree) != (previous, ref):
        return
    restore_update_checkout(root, worktree)
    if checkout_head(worktree) == (current, UPDATE_REF):
        sync_update_submodules(pins)
        if current == expected:
            restore_submodule_branches(branches)


def submodule_branches(changes: list[PinChanges]) -> dict[Path, tuple[str, str]]:
    branches = {}
    for parent, _, pins in changes:
        for path, before, _ in pins:
            checkout = parent / path
            commit, ref = checkout_head(checkout)
            if commit == before and ref.startswith("refs/heads/"):
                branches[checkout] = commit, ref
    return branches


def restore_submodule_branches(branches: dict[Path, tuple[str, str]]) -> None:
    for checkout, (commit, ref) in branches.items():
        tip = (query(None, checkout, "rev-parse", "--verify", ref) or "").strip()
        if tip == commit and checkout_head(checkout) == (commit, "HEAD"):
            switch_update(checkout, "--no-guess", ref.removeprefix("refs/heads/"))


def clean_expected_checkout(root: Path, worktree: Path, expected: str) -> bool:
    return (
        branch_worktree(root) == worktree
        and update_branch_tip(root) == expected
        and not update_worktree_dirty(worktree)
    )


def refuse_changed_checkout(root: Path, previous: Path | None) -> None:
    if held := branch_worktree(root) or previous:
        if update_worktree_dirty(held):
            raise save_worktree_edits(held)
        raise UpdateWorktreeBlocked(
            f"The checkout at {held} changed while the update was prepared. Rerun `python3 .hooks/hard-eng.py update`."
        )


def attach_command(worktree: Path) -> str:
    return shlex.join(["git", "-C", str(worktree), *PROTECTED_SWITCH, UPDATE_BRANCH])


def stash_command(worktree: Path) -> str:
    return f"git -C {shlex.quote(str(worktree))} stash push --include-untracked"


def reattachment_step(worktree: Path) -> str:
    attach = attach_command(worktree)
    if has_intent_to_add(worktree):
        return f"Commit the edits in {worktree} on a separate branch, then run `{attach}` to restore the update checkout."
    edits = query(
        None,
        worktree,
        "status",
        "--porcelain",
        "--untracked-files=normal",
        "--ignore-submodules=all",
    )
    if edits:
        return f"Run `{stash_command(worktree)} && {attach}` to restore the update checkout, then {edits_back(worktree)}"
    return f"Run `{attach}` to restore the update checkout."


def pending_reattachment(root: Path, registration: list[dict[str, str]]) -> Path | None:
    detached = {
        fields["worktree"]: fields["HEAD"]
        for fields in registration
        if "detached" in fields
    }
    if not detached:
        return None
    action = query(None, root, "reflog", "show", "-1", "--format=%gs", UPDATE_REF) or ""
    if not action.startswith(RESTORED_UPDATE + " "):
        return None
    try:
        folder, commit = shlex.split(action.removeprefix(RESTORED_UPDATE + " "))
    except ValueError:
        return None
    return Path(folder) if detached.get(folder) == commit else None


def protect_restoration(worktree: Path, old: str, new: str) -> list[PinChanges]:
    from sys import exception

    original = exception()
    try:
        return refuse_ignored_submodule_collision(worktree, old, new)
    except RemovedUpdateSubmodule as error:
        cause = f"{original} " if original is not None else ""
        raise UpdateWorktreeBlocked(
            f"{cause}Move {error.checkout} outside the update checkout to keep its files, then run `{attach_command(worktree)}` to restore the linked checkout."
        ) from error


def rollback_prepared_update(
    root: Path, worktree: Path, commit: str, previous: str
) -> None:
    head = checkout_head(worktree)
    if (
        head not in ((commit, "HEAD"), (commit, UPDATE_REF))
        or update_branch_tip(root) != commit
    ):
        return
    if head[1] == UPDATE_REF and checkout_head(worktree) == head:
        switch_update(worktree, "--detach", commit)
    if checkout_head(worktree) == (commit, "HEAD") and branch_worktree(root) is None:
        message = f"{RESTORED_UPDATE} {shlex.join([str(worktree), commit])}"
        set_update_branch(root, previous, commit, message)


def prepared_update_tip(root: Path, tip: str, *, legacy: bool = False) -> bool:
    raw = query(None, root, "reflog", "show", "--format=%H%x1f%gs", UPDATE_REF) or ""
    entries = [line.split("\x1f", 1) for line in raw.splitlines()]
    for index, (sha, action) in enumerate(entries):
        if sha != tip or action.startswith(RESTORED_UPDATE + " "):
            continue
        if action == PREPARED_UPDATE or (legacy and not action):
            return True
        if index + 1 == len(entries):
            return False
        previous = entries[index + 1][0]
        if not recorded_debt_amendment(root, previous, sha, action):
            return False
        tip = previous
    return False


def updater_wrote(root: Path, commit: str) -> bool:
    return prepared_update_tip(
        root, (query(None, root, "rev-parse", commit) or "").strip()
    )


def recorded_debt_amendment(root: Path, previous: str, tip: str, action: str) -> bool:
    if not action.startswith("commit (amend):"):
        return False
    parents = query(None, root, "rev-parse", f"{previous}^", f"{tip}^")
    changed = query(None, root, "diff", "--name-only", "-z", previous, tip)
    return (
        parents is not None
        and len(set(parents.splitlines())) == 1
        and changed == DEBT_FILE + "\0"
    )


def switch_update(worktree: Path, *args: str) -> str | None:
    from submodules import run_update_git

    command = [*PROTECTED_SWITCH, "--quiet", *args]
    return run_update_git(worktree, command, "switch the update checkout")


def run_checkout_hook(worktree: Path, old: str, new: str) -> str | None:
    from submodules import run_update_git

    return run_update_git(
        worktree,
        ["hook", "run", "--ignore-missing", "post-checkout", "--", old, new, "1"],
        "run post-checkout",
    )


def restore_update_checkout(root: Path, worktree: Path) -> None:
    from sys import exception

    original = exception()
    if problem := switch_update(worktree, UPDATE_BRANCH):
        if original is not None and branch_worktree(root) == worktree:
            return
        cause = f"{original} " if original is not None else ""
        raise UpdateWorktreeBlocked(
            f"{cause}{reattachment_step(worktree)} Git reported {problem}."
        )


def moved_submodule_checkouts(
    worktree: Path, old: str, new: str, holder: Path | None = None
) -> Iterator[PinChanges]:
    from submodules import moved_pointers, submodule_names, submodule_update_policy

    holder = holder or worktree
    refuse_removed_submodule(worktree, old, new, holder)
    pins = [
        pin
        for pin in moved_pointers(worktree, old, new, include_ignored=True)
        if (worktree / pin[0] / ".git").exists()
    ]
    if not pins:
        return
    names = submodule_names(worktree, None)
    for path, _, revision in pins:
        nested = worktree / path
        name = names.get(path, path)
        if (
            submodule_update_policy(worktree, name, new) == "none"
            and (query(None, nested, "rev-parse", "HEAD") or "").strip() != revision
        ):
            enabled = query(
                None, worktree, "config", "--bool", "--get", "extensions.worktreeConfig"
            )
            step = shlex.join(
                [
                    "git",
                    "-C",
                    str(worktree),
                    "config",
                    "--worktree" if enabled == "true\n" else "--local",
                    f"submodule.{name}.update",
                    "checkout",
                ]
            )
            raise UpdateWorktreeBlocked(
                f"The update policy for {nested} skips its changed pointer. Run `{step}`, then rerun `python3 .hooks/hard-eng.py update`."
            )
        if query(None, nested, "cat-file", "-e", f"{revision}^{{commit}}") is None:
            replacement = changed_submodule_url(worktree, path, name, old, new)
            fetch_submodule_pin(nested, revision, replacement=replacement)
    yield worktree, new, pins
    for path, before, revision in pins:
        nested = worktree / path
        if (nested / ".gitmodules").is_file():
            yield from moved_submodule_checkouts(nested, before, revision, holder)


def refuse_removed_submodule(worktree: Path, old: str, new: str, holder: Path) -> None:
    from submodules import submodule_names

    for path in submodule_names(worktree, None, ref=old):
        nested = worktree / path
        if not (nested / ".git").exists():
            continue
        record = query(None, worktree, "ls-tree", new, "--", path)
        if record is not None and not record.startswith("160000 commit "):
            raise RemovedUpdateSubmodule(nested, holder)


def sync_update_submodules(changes: list[PinChanges]) -> None:
    from submodules import sync_moved

    for parent, new, pins in changes:
        if problems := sync_moved(parent, new, pins, checkout_pin=True):
            detail = " ".join(problems)
            raise UpdateWorktreeBlocked(
                f"Fix submodule sync in {parent}, then rerun `python3 .hooks/hard-eng.py update`. {detail}"
            )
        for path, _, revision in pins:
            nested = parent / path
            if (query(None, nested, "rev-parse", "HEAD") or "").strip() != revision:
                raise UpdateWorktreeBlocked(
                    f"Restore the submodule checkout in {nested}, then rerun `python3 .hooks/hard-eng.py update`."
                )


def paths_alias(root: Path, left: str, right: str) -> bool:
    if left == right:
        return True
    try:
        return os.path.samestat((root / left).lstat(), (root / right).lstat())
    except (FileNotFoundError, NotADirectoryError):
        return False


def ignored_paths(worktree: Path) -> list[str]:
    ignored = query(
        None, worktree, "ls-files", "--others", "--ignored", "--exclude-standard", "-z"
    )
    if ignored is None:
        raise UpdateWorktreeBlocked(
            f"Fix the Git status of {worktree}, then rerun `python3 .hooks/hard-eng.py update`."
        )
    return ignored.split("\0")[:-1]


def changed_submodule_url(
    worktree: Path, path: str, name: str, old: str, new: str
) -> str | None:
    from submodules import submodule_names

    incoming_name = submodule_names(worktree, None, ref=new).get(path, name)
    before = query(
        None,
        worktree,
        "config",
        "--blob",
        f"{old}:.gitmodules",
        "--get",
        f"submodule.{name}.url",
    )
    after = query(
        None,
        worktree,
        "config",
        "--blob",
        f"{new}:.gitmodules",
        "--get",
        f"submodule.{incoming_name}.url",
    )
    return after.strip() if after and after != before else None


def fetch_submodule_pin(
    checkout: Path, revision: str, *, replacement: str | None = None
) -> None:
    from submodules import run_update_git

    branch = (
        query(None, checkout, "symbolic-ref", "--quiet", "--short", "HEAD") or ""
    ).strip()
    remote = (
        query(None, checkout, "config", "--get", f"branch.{branch}.remote") or "origin"
    ).strip()
    fetch = [
        "fetch",
        "--no-recurse-submodules",
        "--no-tags",
        "--no-write-fetch-head",
        "--",
        remote,
    ]
    run_update_git(checkout, fetch, f"fetch from {remote}")
    if query(None, checkout, "cat-file", "-e", f"{revision}^{{commit}}") is not None:
        return
    problem = run_update_git(checkout, [*fetch, revision], f"fetch {revision}")
    if problem:
        step = f"Restore Git access for {checkout}"
        if replacement:
            if replacement.startswith(("./", "../")):
                step = f"Set the {remote} remote in {checkout} to {replacement} relative to the parent repository remote"
            else:
                command = shlex.join(
                    [
                        "git",
                        "-C",
                        str(checkout),
                        "remote",
                        "set-url",
                        "--",
                        remote,
                        replacement,
                    ]
                )
                step = f"Set the incoming submodule URL with `{command}`"
        raise UpdateWorktreeBlocked(
            f"{step}, then rerun `python3 .hooks/hard-eng.py update`. {problem}."
        )


def path_prefixes(path: str) -> list[str]:
    return [path[:index] for index, char in enumerate(path) if char == "/"] + [path]


def ignored_collision(root: Path, ignored: list[str], changed: list[str]) -> str | None:
    from unicodedata import normalize

    def key(path: str) -> str:
        return normalize("NFC", path).casefold()

    targets: dict[str, set[str]] = {}
    prefixes: dict[str, set[str]] = {}
    for name in changed:
        targets.setdefault(key(name), set()).add(name)
        for prefix in path_prefixes(name):
            prefixes.setdefault(key(prefix), set()).add(prefix)
    for local in ignored:
        if any(paths_alias(root, local, name) for name in prefixes.get(key(local), ())):
            return local
        for prefix in path_prefixes(local):
            if any(
                paths_alias(root, prefix, name) for name in targets.get(key(prefix), ())
            ):
                return local
    return None


def refuse_ignored_submodule_collision(
    worktree: Path, old: str, new: str
) -> list[PinChanges]:
    changes = []
    for change in moved_submodule_checkouts(worktree, old, new):
        parent, _, pins = change
        for path, before, revision in pins:
            protect_ignored_paths(parent / path, before, revision)
        changes.append(change)
    return changes


def protect_ignored_paths(nested: Path, before: str, revision: str) -> None:
    ignored = ignored_paths(nested)
    if not ignored:
        return
    listing = query(
        None,
        nested,
        "diff-tree",
        "-r",
        "--no-commit-id",
        "--name-only",
        "-z",
        "--no-renames",
        "--diff-filter=ACMRT",
        before,
        revision,
    )
    if listing is None:
        raise UpdateWorktreeBlocked(
            f"Repair the Git history in {nested}, then rerun `python3 .hooks/hard-eng.py update` so it can check for ignored-file collisions."
        )
    if local := ignored_collision(nested, ignored, listing.split("\0")[:-1]):
        raise UpdateWorktreeBlocked(
            f"Move the ignored file {nested / local} out of the update checkout, then rerun `python3 .hooks/hard-eng.py update`."
        )
