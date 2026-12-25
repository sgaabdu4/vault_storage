"""The tree of a commit, the clean review of an earlier commit that has the same tree (a history rewrite that keeps the tree keeps the review), and the lines that changed since a reviewed head."""

import json
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from challenge import PLACE_PATH, finding_lines, store, undotted
from ship_record import _is_ancestor, tree_of

EQUAL_TREE = "equal-tree"
JOIN_COVER = "join:"
JOIN_CONFLICT = JOIN_COVER + "conflict:"
CHUNK = 2000
PRINTED_OPTIONS = ("--no-ext-diff", "--no-renames", "--diff-algorithm=myers")
SETTING_OPTIONS = ("--no-textconv", "--indent-heuristic")
LINE_OPTIONS = (*PRINTED_OPTIONS, *SETTING_OPTIONS)
ZERO_DIFF = (
    "git",
    "-c",
    "core.quotePath=false",
    "-c",
    "diff.suppressBlankEmpty=false",
    "diff",
    "-U0",
    "--inter-hunk-context=0",
    "--no-color",
    *LINE_OPTIONS,
    "--no-relative",
    "--submodule=short",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
type Change = tuple[list[int], list[int], list[int]]
NO_CHANGE: Change = ([], [], [])


class MergePatch(NamedTuple):
    merge: str
    path: str
    text: str

    @property
    def conflicted(self) -> bool:
        return any(
            line.startswith("remerge CONFLICT") for line in self.text.splitlines()
        )


class JoinComparison(NamedTuple):
    tree: str
    tip: str
    conflicts: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()


def trees_of(root: Path, commits: Iterable[str]) -> dict[str, str]:
    """The tree id of each of these full commit ids that git knows, from one `rev-list`; the ids go as arguments, so no pipe opens for input."""
    wanted = sorted(set(commits))
    if not wanted:
        return {}
    words: list[str] = []
    for start in range(0, len(wanted), CHUNK):
        words += subprocess.run(
            [
                "git",
                "rev-list",
                "--no-walk=unsorted",
                "--ignore-missing",
                "--format=%T",
                "--end-of-options",
                *wanted[start : start + CHUNK],
            ],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
    known = dict(zip(words[1::3], words[2::3], strict=False))
    return {commit: known[commit] for commit in wanted if commit in known}


def tree_field(root: Path, commit: str) -> dict[str, str]:
    """The `tree` entry of a review record of this commit; empty when git does not know the commit."""
    return {"tree": tree} if (tree := tree_of(root, commit)) else {}


def review_cover(root: Path, revision: str, point: str | None) -> str | None:
    from ship_record import join_review_scope

    scope = join_review_scope(root, revision, point)
    if scope is None:
        return point
    prefix = JOIN_CONFLICT if scope.conflicts else JOIN_COVER
    key = f"{prefix}{scope.tree}:{point}:{scope.tip}"
    if scope.conflicts or scope.ignored:
        return f"{key}:{json.dumps((scope.conflicts, scope.ignored))}"
    return key


def review_at(
    root: Path, path: Path, cover: str | None, *, local: bool = False
) -> dict[str, str]:
    """The completed review that answers for the revision of the record `path`, for each reader: its own of the whole branch, else one that carries to it. A record that is not done never ends the lookup; findings on a part of the branch do, so no carry is written over them. A `--local` run also looks past a same-model result of a big change that a run of the local agent programs made or showed."""
    stored = path.with_suffix(".json")
    record = json.loads(stored.read_text()) if stored.is_file() else {}
    if record and not record["outcome"].startswith("not done"):
        whole = cover is None or record.get("covers") == cover
        if whole and not (local and record.get("seen") and record.get("once")):
            return record
        if not whole and record["outcome"] == "findings":
            return {}
    if not path.parent.is_dir():
        return {}
    from challenge_carry import carried

    return carried(root, path.name, covers=cover)


def review_tree(cover: str | None) -> str:
    if cover and cover.startswith(JOIN_COVER):
        parts = cover.removeprefix(JOIN_CONFLICT).removeprefix(JOIN_COVER)
        return parts.partition(":")[0]
    return ""


def inherited_tips(cover: str | None) -> tuple[str, ...]:
    if cover and cover.startswith(JOIN_COVER):
        parts = cover.removeprefix(JOIN_CONFLICT).removeprefix(JOIN_COVER)
        return tuple(parts.split(":", 3)[1:3])
    return ()


def conflict_paths(cover: str | None) -> tuple[str, ...]:
    return _join_paths(cover)[0]


def ignored_paths(cover: str | None) -> tuple[str, ...]:
    return _join_paths(cover)[1]


def _join_paths(cover: str | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if cover and cover.startswith(JOIN_COVER):
        parts = cover.removeprefix(JOIN_CONFLICT).removeprefix(JOIN_COVER).split(":", 3)
        if len(parts) == 4:
            conflicts, ignored = json.loads(parts[3])
            return tuple(conflicts), tuple(ignored)
    return (), ()


def join_diff(
    root: Path, tree: str, revision: str, cover: str | None
) -> tuple[list[str], list[str]]:
    from change_size import _committed_change

    status, counts = _committed_change(root, tree, revision)
    ignored = set(ignored_paths(cover))
    if not ignored:
        return status, counts
    kept = [
        part
        for kind, path in zip(status[::2], status[1::2], strict=True)
        if path not in ignored
        for part in (kind, path)
    ]
    return kept, [count for count in counts if count.split("\t", 2)[-1] not in ignored]


def conflicted_join(cover: str | None) -> bool:
    return bool(cover and cover.startswith(JOIN_CONFLICT))


def join_verdict(
    root: Path,
    revision: str,
    cover: str | None,
    diff: tuple[list[str], list[str]] | None = None,
) -> tuple[bool, str] | None:
    if conflicted_join(cover):
        return False, "the join needs a review of its merge resolutions"
    if tree := review_tree(cover):
        from change_size import size_verdict

        return size_verdict(
            root,
            revision=revision,
            tree=tree,
            diff=diff if diff is not None else join_diff(root, tree, revision, cover),
        )
    return None


def related_join_review(
    root: Path, head: str, current: str, reviewed: str, previous: str
) -> bool:
    if previous == current:
        return True
    old, new = inherited_tips(previous), inherited_tips(current)
    return (
        len(old) == len(new) == 2
        and _is_ancestor(root, reviewed, head)
        and all(
            before == after or _is_ancestor(root, before, after)
            for before, after in zip(old, new, strict=True)
        )
    )


def equal_tree_review(
    root: Path, revision: str, point: str
) -> tuple[str, dict[str, str]]:
    """The newest completed review of an earlier commit that covers the branch from `point` and has the tree of `revision`, with its commit, when it is clean; empty when none exists or the newest one has findings, as in the history rule. A review keeps the tree of its commit, so one whose commit git has lost can still carry; git answers for an older record, once for all of them."""
    found: list[tuple[str, dict[str, str]]] = []
    for path in sorted(
        (
            path
            for path in store(root, "").glob("*.json")
            if ".ask" not in path.suffixes
        ),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    ):
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if (
            path.stem != revision
            and isinstance(record, dict)
            and not str(record.get("outcome")).startswith("not done")
            and record.get("covers") == point
        ):
            found.append((path.stem, record))
    if not found or not (wanted := tree_of(root, revision)):
        return "", {}
    asked = trees_of(root, [commit for commit, record in found if "tree" not in record])
    for commit, record in found:
        if (record.get("tree") or asked.get(commit)) == wanted:
            clean = record.get("outcome") == "clean" and (
                not record.get("once") or conflicted_join(point)
            )
            return (commit, record) if clean else ("", {})
    return "", {}


def start_moved(root: Path, last: str, cover: str | None) -> bool:
    """Whether the branch start now holds commits that the reviewed head `last` lacks, as after a rebase or a merge of the base."""
    return bool(cover) and not _is_ancestor(root, cover or "", last)


def new_lines(
    root: Path,
    last: str,
    revision: str,
    cover: str | None,
    moved: bool | None = None,
    *,
    left_files: set[str] | None = None,
) -> list[str] | None:
    """The places that a delta round hunts in: each line that the diff from the last reviewed head adds or changes, or that sits beside lines it deletes; after a rebase or a merge of the base, only the lines of the branch's own change that the diff from the reviewed head changed or that were no branch line there, so no line that only the base changed. None, for an open round, when Git cannot give a diff or a file that the branch changed and that changed since the reviewed head has a name that no finding line can cite; no other file is checked."""
    since = _changed_lines(root, last, revision)
    if moved is None:
        moved = start_moved(root, last, cover)
    if since is None or not moved:
        return (
            None
            if since is None or _uncitable(since)
            else [
                f"{name}:{number}"
                for name, change in since.items()
                for number in _places(change)
            ]
        )
    record = json.loads(store(root, last).with_suffix(".json").read_text())
    old = record.get("covers")
    before = _changed_lines(root, old, last) if isinstance(old, str) else None
    after = _changed_lines(root, cover or "", revision)
    if before is None or after is None or _uncitable(after.keys() & since.keys()):
        return None
    if left_files is not None:
        left_files.update(before.keys() - after.keys())
    places: list[str] = []
    for name, change in after.items():
        since_review = since.get(name, NO_CHANGE)
        fresh = set(_places(since_review))
        reviewed = set(_places(before.get(name, NO_CHANGE)))
        places += (
            f"{name}:{number}"
            for number in _places(change)
            if number in fresh or _reviewed_line(number, since_review) not in reviewed
        )
    return places


def finding_origins(
    root: Path, reviewed: tuple[str, str | None], last: str, text: str
) -> dict[str, int] | None:
    revision, cover = reviewed
    base = review_tree(cover) or cover
    counts = {"repair": 0, "join": 0} if last else {}
    counts.update(first_change=0, base=0)
    places = [
        undotted(root, place) for place, _, blocks in finding_lines(text) if blocks
    ]
    if not places:
        return counts
    if not base:
        return None
    deleted: dict[str, str] = {}
    repaired: dict[str, str] = {}
    based: dict[str, str] = {}
    born: set[str] = set()
    branch = _changed_lines(root, base, revision, deleted)
    repairs = _changed_lines(root, last, revision, repaired) if last else {}
    joins = _base_changes(root, last, base, (based, born)) if last else {}
    if branch is None or repairs is None or joins is None:
        return None
    for place in places:
        name, _, line = place.rpartition(":")
        if (name in repaired and name not in based) or (
            name in deleted and name in born
        ):
            kind = "repair"
        elif name in deleted:
            kind = "first_change"
        else:
            kind = _line_origin(name, int(line), branch, (repairs, joins))
        counts[kind] += 1
    return counts


def _line_origin(
    name: str,
    number: int,
    branch: dict[str, Change],
    later: tuple[dict[str, Change], dict[str, Change]],
) -> str:
    repairs, joins = later
    change = branch.get(name, NO_CHANGE)
    if number in change[0]:
        return "repair" if number in repairs.get(name, NO_CHANGE)[0] else "first_change"
    joined = joins.get(name, NO_CHANGE)[0]
    return "join" if joined and _reviewed_line(number, change) in joined else "base"


def _base_changes(
    root: Path, last: str, base: str, paths: tuple[dict[str, str], set[str]]
) -> dict[str, Change] | None:
    record = json.loads(store(root, last).with_suffix(".json").read_text())
    cover = record.get("covers")
    previous = review_tree(cover) or cover
    if not previous:
        return None
    return _changed_lines(root, previous, base, *paths) if previous != base else {}


def _uncitable(names: Iterable[str]) -> bool:
    """Whether a changed file has a name that no finding line can cite."""
    return not all(re.fullmatch(PLACE_PATH, name) for name in names)


def _places(change: Change) -> list[int]:
    added, _, beside = change
    return sorted({*added, *beside})


def _reviewed_line(number: int, since: Change) -> int:
    """The line of the reviewed head that the unchanged line `number` of the new head was."""
    added, removed, _ = since
    line = number - sum(1 for new in added if new < number)
    for gone in removed:
        if gone <= line:
            line += 1
    return line


def _changed_lines(
    root: Path,
    start: str,
    revision: str,
    gone: dict[str, str] | None = None,
    born: set[str] | None = None,
) -> dict[str, Change] | None:
    """Per file, the head-side lines that the diff from `start` adds, the start-side lines it removes and the head-side lines beside its deletions, whatever the user's diff settings; None when Git cannot give the diff. `gone` gets each path that the diff deletes, and `born` each path that it adds."""
    from challenge_carry import SUBMODULES
    from comments import changed_lines

    listed = subprocess.run(
        [*ZERO_DIFF, SUBMODULES, start, revision],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if listed.returncode != 0:
        return None
    beside: dict[str, list[int]] = {}
    names: set[str] = set()
    added, removed = changed_lines(listed.stdout, beside, names, gone, born)
    names |= {*added, *removed, *beside}
    return {
        name: (
            [number for number, _ in added.get(name, [])],
            sorted(number for number, _ in removed.get(name, [])),
            beside.get(name, []),
        )
        for name in names
    }
