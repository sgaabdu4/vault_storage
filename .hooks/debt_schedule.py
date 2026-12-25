"""The schedules of the debt record: which `adopt` writes, which a change must hold, and the shrink finding for a PR that breaks them."""

import json
import subprocess
from pathlib import Path

from debt import (
    ADOPT,
    Record,
    added_schedule,
    base_record,
    growth,
    no_change,
    parse,
)
from gate_config import DEBT_FILE
from project_files import git_file


def keeps_schedules(root: Path, base: str) -> bool:
    """An uncounted change or pure default-branch join keeps each schedule and counts no PR."""
    from debt_change import join_source, join_target

    target = join_target(root, base) or base
    return uncounted(root, target) or join_source(root, target) is not None


def uncounted(root: Path, base: str) -> bool:
    """A dependency bump, or a branch that adds a valid `Hotfix:` plan and holds no other work, counts no PR."""
    from debt_change import dependency_bump
    from plan_hotfix import adds_hotfix

    return dependency_bump(root, base, planned=True) or adds_hotfix(root, base)


def recorded_schedules(
    root: Path,
    base: str | None,
    new: Record,
    before: Record | None,
    head: Record | None,
    updating: bool,
) -> list[tuple[int, int]]:
    """The schedules `adopt` writes: an update or the PR that records a waiting mark keeps each and starts one for its lines; another PR counts itself."""
    if before is not None and base is not None and (updating or before.pending):
        if not updating or no_change(root, base):
            return added_schedule(new, before)
        from debt_change import _clean_env_fix, first_record_kind

        kind = first_record_kind(root, base)
        if kind == "sole" or (kind == "env" and _clean_env_fix(root, base, new)):
            return added_schedule(new, before)
        added = sum(growth(new, before).values())
        return counted_schedules(head or new, before, True, added)[0]
    if (
        before is not None
        and base is not None
        and (no_change(root, base) or keeps_schedules(root, base))
    ):
        return before.schedules
    if before is not None:
        return before.counted()
    if head is not None and head.pending:
        return added_schedule(new, head)
    if base is None and head is not None:
        return head.schedules
    return new.schedules


def counted_schedules(
    current: Record, before: Record, updating: bool, added: int
) -> tuple[list[tuple[int, int]], bool]:
    """The schedules this change must hold, and whether it holds them: each base schedule counted once more, plus those an update in the change started."""
    n = len(before.schedules)
    expected, old, new = before.counted(), current.schedules[:n], current.schedules[n:]
    kept = len(old) == n and all(
        total == want and prs >= least
        for (total, prs), (want, least) in zip(old, expected, strict=True)
    )
    started = sum(total for total, _ in new) >= added if updating else not new
    if not kept or not started:
        return (old if kept else expected) + (
            [(added, 0)] if updating and added else []
        ), False
    return old + new, True


def base_note(root: Path, base: str | None) -> str:
    """The sentence that names the base commit and the lines of its record; empty with no base or no record there."""
    from plans import _git_output

    if base is None or (record := base_record(root, base)) is None:
        return ""
    commit = _git_output(root, "rev-parse", "--short", base).strip()
    return f" The base commit {commit} holds {record.lines()} lines."


def schedule_problems(
    current: Record,
    before: Record,
    updating: bool = False,
    added: int = 0,
    base: str = "",
    root: Path | None = None,
) -> list[str]:
    """A counted PR leaves at most each schedule's lines less a tenth for each PR counted since that schedule started, rounded up."""
    schedules, kept = counted_schedules(current, before, updating, added)
    allowed, count = Record({}, {}, schedules).allowed(), current.lines()
    if count > allowed:
        note = f".{said}" if root and base and (said := base_note(root, base)) else ""
        return [
            f"HE-DEBT-SHRINK-ONLY: this PR must bring {DEBT_FILE} to at most {allowed} lines, a tenth fewer of each schedule's lines, rounded up; it holds {count}. Fix {count - allowed} more recorded findings, then run {ADOPT}{note}"
        ]
    if not kept:
        behind = any(
            prs < theirs
            for (_, prs), (_, theirs) in zip(current.schedules, before.schedules)
        )
        step = (
            f"{base} has counted more PRs since this branch took its record; merge {base}, run {ADOPT}, commit"
            if behind and base
            else f"run {ADOPT} to drop the fixed lines and count it"
        )
        return [f"HE-DEBT-SHRINK-ONLY: {DEBT_FILE} does not count this PR; {step}"]
    return []


def _parse_record(raw: str | None) -> Record | None:
    try:
        return parse(json.loads(raw)) if raw else None
    except (ValueError, KeyError, TypeError):
        return None


def _holds_record(root: Path, commit: str, base: str, current: Record) -> bool:
    """`commit` is newer than the base, and its record has each line and exactly the schedules of `current`."""
    from debt_change import ancestor

    return (
        not ancestor(root, commit, base)
        and (held := _parse_record(git_file(root, commit, DEBT_FILE))) is not None
        and not held.pending
        and not growth(current, held)
        and current.schedules == held.schedules
    )


def _integration_tip(root: Path, base: str, current: Record) -> str | None:
    from debt_change import committed_base

    if not (ship_base := committed_base(root, base)):
        return None
    ref = f"origin/{ship_base}"
    return ref if _holds_record(root, ref, base, current) else None


def released_commit(root: Path, base: str, current: Record) -> str | None:
    """The commit of the integration branch (`origin/<shipping.base>`) that this change brings into another branch with no work of its own: each PR in it was judged alone, so the change counts none."""
    from debt_change import (
        _merge_base,
        ancestor,
        committed_base,
        committed_names,
        pr_head,
    )
    from forge import release_branch
    from ship_record import ci_target_branch

    ship_base = committed_base(root, base)
    target = ci_target_branch() or release_branch(root)
    if not target or ship_base in {"", target}:
        return None
    ref, head = f"origin/{ship_base}", pr_head(root)
    landed = head != "HEAD" and ancestor(root, head, ref)
    for commit in (_merge_base(root, head, ref), ref):
        if (
            commit
            and _holds_record(root, commit, base, current)
            and (
                landed
                or committed_names(root, base).isdisjoint(committed_names(root, commit))
            )
        ):
            return commit
    return None


def counted_history(root: Path, base: str, current: Record) -> bool:
    """True when the base's checked integration branch (`origin/<shipping.base>`) holds an earlier uncounted first record and the exact schedules of `current`; with no PR counted since, the change must be a release of that branch."""
    from plans import _git_output

    if not current.schedules or any(not total for total, _ in current.schedules):
        return False
    find = _integration_tip if current.schedules[0][1] else released_commit
    if (tip := find(root, base, current)) is None:
        return False
    try:
        commits = _git_output(
            root, "rev-list", "--reverse", f"{base}..{tip}", "--", DEBT_FILE
        ).splitlines()
    except subprocess.CalledProcessError:
        return False
    parsed = (_parse_record(git_file(root, sha, DEBT_FILE)) for sha in commits)
    first = next((rec for rec in parsed if rec and not rec.pending), None)
    return (
        first is not None
        and first.schedules == [(first.lines(), 0)]
        and current.schedules[0][0] == first.lines()
    )
