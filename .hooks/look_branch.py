"""Which commits a look run counts as held by its branch: the commits that `head` holds and the heads that the branch pointed at before a rebase. Git answers once for each run while `look` keeps the `run` scope open, however many records and passes ask."""

import subprocess
from collections.abc import Iterable
from pathlib import Path

from challenge import branch_reflog, git_text
from look_records import on_branch
from project_files import keep

HEX = frozenset("0123456789abcdef")
CHUNK = 2000


def branch_heads(root: Path, head: str, ref: str = "") -> frozenset[str]:
    """The commits that the branch `ref` (default: the checked-out branch) has pointed at since it was made, from its reflog, when `head` is one of them; so a head from before a rebase stays a head of the branch."""

    def read() -> frozenset[str]:
        heads = frozenset(commit for commit, _ in branch_reflog(root, ref))
        return heads if head in heads else frozenset()

    return keep("run", ("heads", str(root), head, ref), read)


def _asked(root: Path, owners: list[str], head: str) -> dict[str, bool]:
    """Whether `head` holds each owner: one rev-list and one cat-file for all full ids, one merge-base for a lone or short id."""
    full = [owner for owner in owners if len(owner) in (40, 64) and set(owner) <= HEX]
    answers = {
        owner: on_branch(root, owner, head) for owner in owners if owner not in full
    }
    if len(full) < 2:
        return {**answers, **{owner: on_branch(root, owner, head) for owner in full}}
    try:
        beyond = {
            commit
            for start in range(0, len(full), CHUNK)
            for commit in git_text(
                root,
                "rev-list",
                "--ignore-missing",
                *full[start : start + CHUNK],
                f"^{head}",
            ).split()
        }
        inside = [owner for owner in full if owner not in beyond]
        checked = (
            subprocess.run(
                ["git", "cat-file", "--batch-check"],
                cwd=root,
                input="\n".join(inside) + "\n",
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            if inside
            else ""
        )
    except subprocess.CalledProcessError:
        return {**answers, **{owner: on_branch(root, owner, head) for owner in full}}
    commits = {line.split()[0] for line in checked.splitlines() if " commit " in line}
    return {**answers, **{owner: owner in commits for owner in full}}


def held_by(root: Path, owners: Iterable[str], head: str) -> set[str]:
    """The owners that `head` holds. Each owner is asked of git one time for each run while the `run` scope is open."""
    wanted = set(owners)
    known: dict[str, bool] = keep("run", ("held", str(root), head), dict)
    if asking := sorted(wanted - known.keys()):
        known.update(_asked(root, asking, head))
    return {owner for owner in wanted if known[owner]}


def commit_trees(root: Path, commits: set[str], head: str) -> dict[str, str]:
    """The tree of each of these commits and of `head`, empty when unknown. Git answers first; a look record keeps the tree of its head, so a commit that git has lost still has one."""
    known: dict[str, str] = keep("run", ("trees", str(root), head), dict)
    if asking := sorted((commits | {head}) - known.keys()):
        from challenge_tree import trees_of

        known.update(trees_of(root, asking))
        if lost := [commit for commit in asking if commit not in known]:
            stored = stored_trees(root)
            known.update({commit: stored.get(commit, "") for commit in lost})
    return known


def equal_tree(root: Path, commits: Iterable[str], head: str) -> set[str]:
    """The commits among these whose tree is the tree of `head`: a history rewrite such as a squash kept the code."""
    wanted = set(commits)
    if not wanted:
        return set()
    known = commit_trees(root, wanted, head)
    mine = known[head]
    return {commit for commit in wanted if mine and known[commit] == mine}


def tree_twins(
    root: Path, commits: Iterable[str], head: str, point: str | None = None
) -> set[str]:
    """The commits among these whose tree is the tree of a commit that `head` holds after `point` (default: its own branch point, see `look_passes.branch_point`), or of any commit it holds when the point is empty: a rebase merge gave the commit a new ID and kept the code."""
    wanted = set(commits)
    if not wanted:
        return set()
    known = commit_trees(root, wanted, head)
    bound = own_point(root, head) if point is None else point
    trees = keep(
        "run",
        ("branch trees", str(root), head, bound),
        lambda: _trees(root, head, bound),
    )
    return {commit for commit in wanted if known[commit] in trees}


def own_point(root: Path, head: str) -> str:
    """The branch point of `head` (see `look_passes.branch_point`), asked one time for each run."""
    from look_passes import branch_point

    return keep("run", ("point", str(root), head), lambda: branch_point(root, head))


def _trees(root: Path, head: str, point: str) -> frozenset[str]:
    span = [head, f"^{point}"] if point else [head]
    return frozenset(git_text(root, "log", "--format=%T", *span).split())


def stored_trees(root: Path) -> dict[str, str]:
    """The tree that each look record keeps for its head."""
    from look_records import _record_paths
    from project_files import json_record

    found: dict[str, str] = {}
    for path in _record_paths(root):
        record = json_record(path)
        owner, tree = (record.get("head"), record.get("tree")) if record else ("", "")
        if isinstance(owner, str) and isinstance(tree, str) and owner and tree:
            found[owner] = tree
    return found


def branch_commits(
    root: Path, commits: Iterable[str], head: str, point: str | None = None
) -> set[str]:
    """The commits among these that the branch of `head` holds: those that `head` holds, those that the branch pointed at before a rebase (see `branch_heads`), and those with the tree of a commit of the branch after `point` (see `tree_twins`)."""
    wanted = set(commits)
    heads = branch_heads(root, head)
    held = (wanted & heads) | held_by(root, wanted - heads, head)
    return held | tree_twins(root, wanted - held, head, point)
