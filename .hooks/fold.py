"""`fold`: join a branch's commits under the commit limit, with the same tree and the same history rule results at the end."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from shlex import quote
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from plan_order import Branch
    from plan_order_full import OrderedRow


@dataclass
class Change:
    sha: str
    subject: str
    author: tuple[str, str, str]
    message: str
    entries: list[str]
    files: set[str]


@dataclass
class Group:
    changes: list[Change]
    plan_only: bool
    alone: bool


type Moves = Callable[[list[Change], list[Change]], bool]


@dataclass
class Rules:
    plan: Callable[[str], bool]
    barriers: set[str]
    moves: Moves


type Replay = tuple[str, str, str, frozenset[str], str]


def _git(root: Path, *words: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", *words], cwd=root, capture_output=True, text=True, check=True, env=env
    ).stdout


def _changes(root: Path, point: str, old: str) -> list[Change]:
    if _git(root, "rev-list", "--min-parents=2", f"{point}..{old}").strip():
        raise ValueError("fold refuses a branch with a merge commit; rebase it first.")
    text = _git(
        root,
        "-c",
        "core.quotePath=false",
        "log",
        "--reverse",
        "--raw",
        "--no-renames",
        "--no-abbrev",
        "--format=%x1e%H%x1f%s%x1f%an%x1f%ae%x1f%aI%x1f%B%x1f",
        f"{point}..{old}",
    )
    found = []
    for record in text.split("\x1e")[1:]:
        sha, subject, name, email, date, message, raw = record.split("\x1f")
        entries: list[str] = []
        files: set[str] = set()
        for line in raw.splitlines():
            if line.startswith(":"):
                fields, path = line[1:].split("\t", 1)
                words = fields.split()
                entries.append(f"{words[1]} {words[3]}\t{path}")
                files.add(path)
        found.append(
            Change(sha, subject, (name, email, date), message.strip(), entries, files)
        )
    return found


def _row_barriers(
    root: Path,
    point: str,
    old: str,
    plans: list[list[OrderedRow]],
    cause_plans: set[str],
) -> set[str]:
    from plan_order import Branch, changed_cause, read_history
    from plan_order_full import row_first_change
    from test_boundaries import first_test_commit

    paths = {
        name for rows in plans for path, _, _, files in rows for name in (path, *files)
    } | cause_plans
    if not paths:
        return set()
    branch = Branch(root, point, read_history(root, point, paths, old), old)
    barriers = {
        c.sha
        for c in branch.commits
        if any(
            changed_cause(c.files[plan]) is not None
            for plan in c.files.keys() & cause_plans
        )
    }
    for rows in plans:
        tests = {
            (path, node): first_test_commit(branch, path, name, node)
            for path, name, node, _ in rows
        }
        barriers.update(branch.commits[i].sha for i in tests.values() if i is not None)
        for path, _, node, files in rows:
            added = tests[(path, node)]
            for start in {0, 0 if added is None else added + 1}:
                index = row_first_change(branch, path, files, tests, start)
                if index is not None:
                    barriers.add(branch.commits[index].sha)
    return barriers


def _commit_as(root: Path, first: Change, tree: str, parent: str, message: str) -> str:
    name, email, date = first.author
    author = {
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": date,
    }
    words = ("commit-tree", tree, "-p", parent, "-m", message)
    return _git(root, *words, env={**os.environ, **author}).strip()


type Places = list[tuple[str | None, str | None]]


def _places(branch: Branch, rows: list[OrderedRow]) -> Places:
    from plan_order_full import _added, row_first_change

    added = _added(branch, rows)

    def sha(index: int | None) -> str | None:
        return None if index is None else branch.commits[index].sha

    return [
        (sha(added[(path, node)]), sha(row_first_change(branch, path, files, added)))
        for path, _, node, files in rows
    ]


def _moves(
    root: Path,
    point: str,
    old: str,
    plans: list[list[OrderedRow]],
    single: dict[int, tuple[Branch, Places]],
    group: list[Change],
    run: list[Change],
) -> bool:
    """Whether the order rule would read a row's test add or fix elsewhere after `run` joins `group`."""
    from plan_order import Branch, _path_history, read_history

    joining = (*group, *run)
    members = {item.sha for item in joining}
    added = set().union(*(item.files for item in run))
    joined = ""
    for index, rows in enumerate(plans):
        tests = {
            path
            for path, _, _, files in rows
            if added & (named := {path, *files})
            and sum(bool(item.files & named) for item in joining) > 1
        }
        if not tests:
            continue
        paths = {name for path, _, _, files in rows for name in (path, *files)}
        if index not in single:
            branch = Branch(root, point, read_history(root, point, paths, old), old)
            single[index] = branch, _places(branch, rows)
        branch, places = single[index]
        asked = [number for number, row in enumerate(rows) if row[0] in tests]
        if any(
            add in members and fix in members and add != fix
            for add, fix in (places[number] for number in asked)
        ):
            return True
        if not joined:
            tree, parent = f"{run[-1].sha}^{{tree}}", f"{group[0].sha}^"
            joined = _commit_as(root, group[0], tree, parent, "joined")
        at = next(n for n, item in enumerate(branch.commits) if item.sha in members)
        view = [item for item in branch.commits if item.sha not in members]
        view[at:at] = _path_history(root, f"{group[0].sha}^..{joined}", paths)
        if _places(Branch(root, point, view, old), [rows[n] for n in asked]) != [
            tuple(joined if sha in members else sha for sha in places[number])
            for number in asked
        ]:
            return True
    return False


def _remembered(moves: Moves) -> Moves:
    """One answer for each group and run of commits, so the trial reuses the answers of the join before it."""
    answers: dict[tuple[tuple[str, ...], tuple[str, ...]], bool] = {}

    def asked(group: list[Change], run: list[Change]) -> bool:
        key = tuple(c.sha for c in group), tuple(c.sha for c in run)
        if key not in answers:
            answers[key] = moves(group, run)
        return answers[key]

    return asked


def _rules(root: Path, point: str, old: str, changes: list[Change]) -> Rules:
    from plan_order_full import _full_judged
    from plan_parent import judged_plans
    from plans import is_plan_capture, is_plan_path, plan_folders
    from project_files import keeping

    with keeping("listings"):
        folders = plan_folders(root, old)
        plans = {path.relative_to(root).as_posix() for path in judged_plans(root, old)}
        touched = {path for change in changes for path in change.files}
        judged = _full_judged(root, plans | touched, old)
    rows = [rows for group in (judged.fixes, judged.pins) for rows, _ in group.values()]
    cause_plans = {p for p, (rows, bad) in judged.fixes.items() if bad or not rows}
    fixes = [found for found, _ in judged.fixes.values() if found]
    return Rules(
        lambda name: is_plan_path(Path(name)) or is_plan_capture(name, folders),
        _row_barriers(root, point, old, rows, cause_plans),
        _remembered(partial(_moves, root, point, old, fixes, {})),
    )


def _kind(change: Change, rules: Rules) -> tuple[bool, bool]:
    """Whether the commit holds only plan files, and whether it stays alone."""
    from update_pr import RECORD_SUBJECT, generated

    plans = sum(rules.plan(name) for name in change.files)
    update = generated(change.subject, change.files) or change.subject == RECORD_SUBJECT
    alone = change.sha in rules.barriers or 0 < plans < len(change.files) or update
    return 0 < plans == len(change.files), alone


def _join(
    changes: list[Change], limit: int, rules: Rules, *, ahead: bool = False
) -> list[Group]:
    kinds = [_kind(change, rules) for change in changes]
    groups: list[Group] = []
    index = 0
    while index < len(changes):
        plan_only, alone = kinds[index]
        taken = 0
        if (
            groups
            and len(groups) + len(changes) - index > limit
            and not alone
            and not groups[-1].alone
            and groups[-1].plan_only == plan_only
        ):
            end = index + 1
            while ahead and end < len(changes) and kinds[end] == kinds[index]:
                end += 1
            stops = range(index + 1, end + 1)
            held = groups[-1].changes
            fits = (n for n in stops if not rules.moves(held, changes[index:n]))
            taken = next(fits, index) - index
        if taken:
            groups[-1].changes.extend(changes[index : index + taken])
        else:
            groups.append(Group([changes[index]], plan_only, alone))
        index += taken or 1
    return groups


def _grouped(changes: list[Change], limit: int, rules: Rules) -> list[Group]:
    """The plain join; when it stays over `limit`, a second join may pass a step that moves a row's test add or fix."""
    groups = _join(changes, limit, rules)
    if len(groups) <= limit:
        return groups
    return min(_join(changes, limit, rules, ahead=True), groups, key=len)


def _build(root: Path, point: str, groups: list[Group]) -> str:
    parent = point
    with tempfile.TemporaryDirectory(prefix="hard-eng-fold-") as folder:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
        _git(root, "read-tree", point, env=env)
        for group in groups:
            entries = [entry for change in group.changes for entry in change.entries]
            subprocess.run(
                ["git", "update-index", "--index-info"],
                cwd=root,
                input="".join(entry + "\n" for entry in entries),
                text=True,
                check=True,
                env=env,
            )
            tree = _git(root, "write-tree", env=env).strip()
            message = "\n\n".join(change.message for change in group.changes)
            parent = _commit_as(root, group.changes[0], tree, parent, message)
    return parent


def _why(commits: int, groups: int) -> str:
    if groups == 1:
        return "fold keeps at least one commit"
    if groups == commits:
        return "no commit can join the commit before it"
    return "plan order, regression and pin rows, or update subjects keep commits apart"


def _too_many(
    base: str | None, limit: int, commits: int, groups: int, works: bool
) -> None:
    given = f" --base {quote(base)}" if base else ""
    step = "Move the oldest finished commits to a PR of their own."
    if works:
        step = (
            f"Run `python3 .hooks/hard-eng.py fold{given} --max {groups}`, or move "
            "the oldest finished commits to a PR of their own."
        )
    print(
        f"Hard Eng: fold cannot bring the {commits} commits to --max {limit}: "
        f"{_why(commits, groups)}. {step} The branch did not move."
    )


def _broken(root: Path, point: str, head: str) -> dict[int, str]:
    """The history rules of the full check that fail now, by their place in the list."""
    from plan_parent import history_jobs

    failed = {}
    for index, rule in enumerate(history_jobs(root, point, head)):
        try:
            rule()
        except ValueError as error:
            failed[index] = str(error)
    return failed


def _history_state(root: Path, point: str, head: str) -> tuple[set[str], set[Replay]]:
    from project_files import keeping
    from regression_red import regression_candidates

    with keeping("references"):
        problems = set(_broken(root, point, head).values())
        candidates = regression_candidates(root, point)
    trees = {
        sha: _git(root, "rev-parse", f"{sha}^{{tree}}", f"{sha}^^{{tree}}")
        for sha in {candidate.fix_sha for candidate in candidates}
    }
    return problems, {
        (c.path, c.leaf, c.node, c.files, trees[c.fix_sha]) for c in candidates
    }


def _built(root: Path, point: str, old: str, groups: list[Group]) -> str:
    """The folded head, as commit objects that no branch names."""
    new = _build(root, point, groups)
    if _git(root, "rev-parse", f"{new}^{{tree}}") != _git(
        root, "rev-parse", f"{old}^{{tree}}"
    ):
        raise ValueError(
            f"fold built a different tree from {old}; the branch did not move."
        )
    return new


def _checked(root: Path, point: str, old: str, groups: list[Group]) -> str:
    """Build the fold and judge it by the history rules, before the branch moves."""
    before, replay_before = _history_state(root, point, old)
    new = _built(root, point, old, groups)
    after, replay_after = _history_state(root, point, new)
    if broken := sorted(after - before):
        problems = "; ".join(broken)
        raise ValueError(
            f"fold added a history problem: {problems}; the branch did not move."
        )
    if replay_before != replay_after:
        raise ValueError(
            "fold changed a Regression replay tree; the branch did not move."
        )
    return new


@contextmanager
def _stops_wait() -> Generator[None]:
    """A stop signal waits for the block and its Git commands, so Git writes the ref and both reflogs, or none."""
    from join_merge import STOPS

    before = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)
    try:
        yield
    finally:
        sys.stdout.flush()
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def _step_works(
    root: Path,
    point: str,
    old: str,
    changes: list[Change],
    rules: Rules,
    limit: int,
) -> bool:
    """Whether `fold --max {limit}` passes: its history is built as commits that no branch names, and judged there."""
    groups = _grouped(changes, limit, rules)
    if len(groups) > limit:
        return False
    _, replay_before = _history_state(root, point, old)
    new = _built(root, point, old, groups)
    problems, replay_after = _history_state(root, point, new)
    return not problems and replay_before == replay_after


def fold_command(root: Path, words: list[str]) -> int:
    from argparse import ArgumentParser

    parser = ArgumentParser(
        prog="hard-eng.py fold",
        description="Join the branch's commits under the commit limit; the tree and the history checks stay the same.",
    )
    parser.add_argument("--base", help="Base ref; defaults to the branch point")
    parser.add_argument("--max", type=int, help="Most commits to keep; defaults to 79")
    args = parser.parse_args(words)
    return fold(root, args.base, args.max)


def fold(root: Path, base: str | None, limit: int | None) -> int:
    """Join the branch's commits over its merge base with `base` until at most `limit` remain; 1, with the branch unmoved, when the join rule cannot reach it."""
    from change_size import WARN_PR_COMMITS
    from plans import default_branch_point

    limit = WARN_PR_COMMITS - 1 if limit is None else limit
    given = base
    if (base := base or default_branch_point(root)) is None:
        raise ValueError("fold found no base branch; name one with --base.")
    try:
        branch = _git(root, "symbolic-ref", "-q", "HEAD").strip()
    except subprocess.CalledProcessError as error:
        raise ValueError(
            "fold needs a checked-out branch, not a detached HEAD."
        ) from error
    old = _git(root, "rev-parse", "HEAD").strip()
    point = _git(root, "merge-base", base, old).strip()
    changes = _changes(root, point, old)
    if len(changes) <= max(limit, 0):
        print(f"Hard Eng: the branch has {len(changes)} commits; nothing to fold.")
        return 0
    rules = _rules(root, point, old, changes)
    groups = _grouped(changes, limit, rules)
    if len(groups) > limit:
        works = len(groups) < len(changes) and _step_works(
            root, point, old, changes, rules, len(groups)
        )
        _too_many(given, limit, len(changes), len(groups), works)
        return 1
    new = _checked(root, point, old, groups)
    note = f"fold: {len(changes)} commits into {len(groups)}"
    with _stops_wait():
        _git(root, "update-ref", "-m", note, branch, new, old)
        print(
            f"Hard Eng: folded {len(changes)} commits into {len(groups)}; the tree is the same. "
            f"Old head {old}, new head {new}. Push with `--force-with-lease`."
        )
    return 0
