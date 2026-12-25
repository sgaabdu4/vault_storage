"""Which change may add the debt record: the change that installs or updates Hard Eng, or a merge that brings the record from a branch that holds it."""

import json
import os
import subprocess
from collections import Counter
from pathlib import Path
from typing import cast

from debt import (
    ADOPT,
    Record,
    added_schedule,
    base_record,
    growth,
    parse,
    update_change,
)
from gate_config import BASE_FIRST, DEBT_FILE, SOURCE_FILE, Gate, Group
from project_files import git_file, keep
from release_history import follow_up_point, update_candidate

UPDATE_ADOPT = f"{ADOPT[:-1]} --update`"
UNCHANGED = f"HE-DEBT-SHRINK-ONLY: {DEBT_FILE} grew for {{}}, which this Hard Eng update did not change; repair the new findings instead"
WAITING_ENV = f"HE-DEBT-SHRINK-ONLY: a waiting {DEBT_FILE} cannot sit beside environment fixes; run {UPDATE_ADOPT}"
CLEAN_ENV = f"HE-DEBT-SHRINK-ONLY: an update with environment fixes must carry only clean non-schema environments/*.json fixes and untouched-base HE-ENV-CONFIG debt; fix them, then run {UPDATE_ADOPT}"
UPDATE_ALONE = f"HE-DEBT-SHRINK-ONLY: the first {DEBT_FILE} comes from a branch that holds the Hard Eng update alone, and this branch holds other work too; run {ADOPT} on a branch with only the update, merge it, then rebase this work onto it. If the update alone cannot pass its checks: {BASE_FIRST}"
WAITS = f"{DEBT_FILE} waits for a PR into {{0}} to record the old findings, so this branch keeps it as it is and owes nothing; once that PR merges, merge {{0}} into this branch, run {ADOPT} and commit."
KEPT = f"HE-DEBT-SHRINK-ONLY: {DEBT_FILE} waits for a PR into {{}} to record the old findings; a PR into another branch keeps the file as the base or the merged branch holds it"
NOT_PROVEN = f"HE-DEBT-SHRINK-ONLY: Hard Eng could not prove which files its update wrote ({{}}), so it cannot tell whether {DEBT_FILE} counts this change; run the same command again when GitHub answers"


def _head_parents(root: Path) -> list[str]:
    from plans import _git_output

    try:
        return _git_output(root, "rev-list", "--parents", "-n1", "HEAD").split()[1:]
    except subprocess.CalledProcessError:
        return []


def pr_head(root: Path) -> str:
    """The request's head in a run that checks out its merge into the base, else HEAD."""
    from forge import request_merge

    merge = request_merge(root)
    return merge[2] if merge else "HEAD"


def received_record(root: Path, base: str) -> tuple[str, Record] | None:
    """The commit the newest merge brings into the change from another branch, with its record, found one time while `references` is kept: the merge in progress, else the newest merge on the PR head's own first-parent line whose other parent holds one. A merge of the base's own history, or of a branch that left the change's own line, brings none. `adopt` and the check both read it here."""
    return keep(
        "references", ("received_record", str(root), base), lambda: newest(root, base)
    )


def _merge_head(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()


def newest(root: Path, base: str) -> tuple[str, Record] | None:
    from plans import _git_output

    head = pr_head(root)
    merging = _merge_head(root) if head == "HEAD" else ""
    span = f"{base}..{head}"
    try:
        line = set(_git_output(root, "rev-list", "--first-parent", span).split())
        found = _git_output(
            root, "rev-list", "--first-parent", "--merges", "--parents", span
        )
    except subprocess.CalledProcessError:
        return None
    merges = [("HEAD", merging)] if merging else []
    merges += [(merge.split()[1], merge.split()[2]) for merge in found.splitlines()]
    for first, other in merges:
        text = git_file(root, other, DEBT_FILE)
        if text is None or ancestor(root, other, base):
            continue
        if _merge_base(root, first, other) not in line:
            return other, parse(json.loads(text))
    return None


def ancestor(root: Path, commit: str, base: str) -> bool:
    return not subprocess.run(
        ["git", "merge-base", "--is-ancestor", commit, base],
        cwd=root,
        capture_output=True,
        check=False,
    ).returncode


def committed_base(root: Path, revision: str) -> str:
    """The shipping base that the gates file committed at `revision` names; empty when it holds no usable policy."""
    from shipping import ShippingError, pushed_policy, reading_newer_policy_keys

    try:
        with reading_newer_policy_keys():
            return pushed_policy(root, revision)["base"]
    except ShippingError:
        return ""


def default_branch(root: Path) -> tuple[str, str]:
    """The remote's default branch as this clone last saw it, and the shipping base its committed gates file names, read from this clone's `origin/<default branch>` with no network call, never from the working tree; each empty when unknown."""
    from plans import origin_default

    default = origin_default(root)
    return default, committed_base(root, f"origin/{default}") if default else ""


def recorded_default(root: Path, default: str) -> str:
    """The base that the remote's `default` branch names, in a clone with no `origin/HEAD`: fetch that branch and record it, as `git clone` does, so the debt mark reads the same policy."""
    from update_runner import fetch_base

    fetch_base(root, default)
    subprocess.run(
        ["git", "remote", "set-head", "origin", default],
        cwd=root,
        capture_output=True,
        check=True,
    )
    return default_branch(root)[1] or default


def marked_branch(root: Path) -> str:
    """The branch whose PR records an update's waiting mark: the shipping base the updater opens its PR into, else the remote's default branch as this clone last saw it; the plan step makes no network call."""
    seen, base = default_branch(root)
    return base or seen or "main"


class Waiting(ValueError):
    """A mark for another branch: `adopt` names the step and writes nothing."""


def foreign(root: Path, base: str, record: Record | None) -> bool:
    """A waiting mark that names another branch than the base commit's shipping base: a merge brought it, and only a PR into that branch records it."""
    if record is None or not record.pending:
        return False
    named = keep(
        "references",
        ("base branch", str(root), base),
        lambda: committed_base(root, base),
    )
    return bool(named) and named != record.pending


def own_record(root: Path, base: str) -> Record | None:
    """The base's record as its own PRs count against it; a mark for another branch is none."""
    record = base_record(root, base)
    return None if foreign(root, base, record) else record


def _is_push_ci() -> bool:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return os.environ.get("GITHUB_EVENT_NAME") == "push"
    return (
        os.environ.get("GITLAB_CI") == "true"
        and not os.environ.get("CI_MERGE_REQUEST_IID")
        and bool(os.environ.get("CI_COMMIT_BRANCH"))
    )


def _landed_direct_join(root: Path, base: str) -> str | None:
    """The default-branch parent of a landed CI push merge on the shipping base, when HEAD is git's own merge of `(base, main)` and `parents[1]` is on the default branch's first-parent line after `base`."""
    if not _is_push_ci():
        return None
    from forge import release_branch
    from plans import _git_output
    from ship_record import _joins_other_base, _merge_tree, _remote_tip, tree_of

    parents = _head_parents(root)
    if len(parents) != 2:
        return None
    try:
        base_sha = _git_output(
            root, "rev-parse", "--verify", f"{base}^{{commit}}"
        ).strip()
    except subprocess.CalledProcessError:
        return None
    if parents[0] != base_sha:
        return None
    default = release_branch(root)
    tip = _remote_tip(root, default) if default else None
    if tip is None or not _joins_other_base(root, "HEAD", base, default, tip):
        return None
    try:
        line = _git_output(root, "rev-list", "--first-parent", f"{base_sha}..{tip}")
    except subprocess.CalledProcessError:
        return None
    merged = _merge_tree(root, parents) if parents[1] in line.split() else None
    if merged is not None:
        tree, conflicted, _ = merged
        if not conflicted and tree == tree_of(root, "HEAD"):
            return parents[1]
    return None


def join_target(root: Path, base: str | None) -> str | None:
    """For a GitLab merged-results join, the target parent of the synthetic merge (not the fork point); else `base`."""
    if base is None or os.environ.get("CI_MERGE_REQUEST_EVENT_TYPE") != "merged_result":
        return base
    from ship_record import join_tip

    parents = _head_parents(root)
    if len(parents) == 2 and join_tip(root, parents[1], parents[0]) is not None:
        return parents[0]
    return base


def _join_source(root: Path, base: str) -> str | None:
    from ship_record import join_tip

    head = pr_head(root)
    merging = _merge_head(root) if head == "HEAD" else ""
    if (tip := join_tip(root, head, base, merging)) is not None:
        return tip
    return _landed_direct_join(root, base) if head == "HEAD" else None


def join_source(root: Path, base: str | None) -> str | None:
    """The remote default-branch tip when this change is a pure join into `base` (committed, in-progress merge, direct PR, or its landed CI push), cached while `references` is kept; else None."""
    target = join_target(root, base)
    if target is None:
        return None
    return keep(
        "references",
        ("join_source", str(root), target),
        lambda: _join_source(root, target),
    )


def direct_join(root: Path, base: str | None) -> bool:
    """A CI direct PR from the default branch into `base`, or its landed CI push merge on `base`: neither can drop lines fixed only on `base`."""
    target = join_target(root, base)
    if target is None:
        return False
    head = pr_head(root)
    if head != "HEAD":
        if (tip := join_source(root, target)) is None:
            return False
        from plans import _git_output

        ref = f"{head}^{{commit}}"
        return _git_output(root, "rev-parse", ref).strip() == tip
    return _landed_direct_join(root, target) is not None


def direct_join_active(root: Path) -> bool:
    """Whether the active check (or CI merge base) is a direct join of the default branch."""
    if pr_head(root) == "HEAD" and not _is_push_ci():
        return False
    from plans import default_branch_point
    from project_files import KEPT

    named = cast(
        "tuple[Path, str] | None",
        KEPT.get("references", {}).get(("freshness base",)),
    )
    if named is not None and named[0] == root and named[1]:
        base: str | None = named[1]
    else:
        parents = _head_parents(root)
        base = parents[0] if len(parents) == 2 else default_branch_point(root)
    return direct_join(root, base)


def fixed_line_problem(
    root: Path, group: Group, gate: Gate, fixed: Counter[str]
) -> bool:
    """Refuse fixed recorded gate lines unless this is a verified CI direct join whose head cannot drop lines fixed only on the base."""
    if direct_join_active(root):
        return False
    print(
        f"FAIL {gate['name']} @ {group['path']}: {fixed.total()} recorded lines are fixed; run "
        f"{ADOPT} to drop them from {DEBT_FILE}"
    )
    return True


def merged_record(root: Path, base: str) -> tuple[str, Record] | None:
    """The default tip and its record on a pure join, else the commit and record brought by the newest merge."""
    target = join_target(root, base) or base
    if (tip := join_source(root, target)) is not None and (
        record := base_record(root, tip)
    ) is not None:
        return tip, record
    return received_record(root, target)


def kept_mark(root: Path, base: str, current: Record) -> list[str] | None:
    """A PR keeps a mark for another branch as the base holds it or a merge brought it, and owes nothing; None when the change holds no such mark."""
    target = join_target(root, base) or base
    if not foreign(root, target, current):
        return None
    if (before := base_record(root, target)) and before.text() == current.text():
        return []
    found = received_record(root, target)
    if found and found[1].text() == current.text():
        return []
    if (
        (tip := join_source(root, target)) is not None
        and (tip_rec := base_record(root, tip)) is not None
        and tip_rec.text() == current.text()
    ):
        return []
    return [KEPT.format(current.pending)]


def _resolve_target(root: Path, base: str | None) -> str | None:
    if base is None:
        from plans import default_branch_point

        base = default_branch_point(root)
    return join_target(root, base)


def _has_merge_since(lines: list[str], target: str) -> bool:
    """Whether any commit reachable from HEAD before `target` in the cached `rev-list --parents` graph has >= 2 parents."""
    if not lines:
        return False
    parents = {parts[0]: parts[1:] for line in lines if (parts := line.split())}
    if target not in parents:
        return any(len(node) > 1 for node in parents.values())
    seen: set[str] = {target}
    stack = [lines[0].split()[0]]
    while stack:
        commit = stack.pop()
        if commit in seen or commit not in parents:
            continue
        seen.add(commit)
        if len(node := parents[commit]) > 1:
            return True
        stack.extend(node)
    return False


def _has_branch_merge(root: Path, target: str) -> bool:
    """Whether this checkout can carry a merged branch: always possible in CI PR/push, else only with `MERGE_HEAD` or a merge commit since `target` in the cached shipping-branch history."""
    if pr_head(root) != "HEAD" or _is_push_ci():
        return True
    from generated_marks import pre_push_snapshot
    from plans import default_branch_point
    from project_files import is_ci_env
    from ship_record import branch_history, has_merge_head

    if not (pre_push_snapshot(root) or is_ci_env()) and has_merge_head(root):
        return True
    point = default_branch_point(root) or target
    lines = branch_history(root, point)
    return lines is None or _has_merge_since(lines, target)


def _deleted_debt(root: Path, target: str) -> bool:
    from gate_config import changed_files

    changed = changed_files(root, target)
    return changed is None or DEBT_FILE in changed


def _foreign_mark_cleared(
    root: Path, target: str, mark_branch: str, found: tuple[str, Record] | None
) -> bool:
    """Only a merge from the remote branch that owns the mark, after that branch cleared it, may clear the base's foreign mark."""
    from forge import release_branch
    from ship_record import _remote_tip

    if (tip := join_source(root, target)) is not None and mark_branch == release_branch(
        root
    ):
        tip_rec = base_record(root, tip)
        return tip_rec is None or not foreign(root, target, tip_rec)
    if found is None or (owner := _remote_tip(root, mark_branch)) is None:
        return False
    if not ancestor(root, found[0], owner):
        return False
    meet = _merge_base(root, target, found[0])
    return meet is not None and foreign(root, target, base_record(root, meet))


def dropped_foreign_mark(
    root: Path, base: str | None, current: Record | None, full: bool
) -> list[str]:
    """Refuse deleting or overwriting a foreign waiting mark unless the branch that owns the mark cleared it."""
    if not full or (target := _resolve_target(root, base)) is None:
        return []
    has_merge = _has_branch_merge(root, target)
    if current is None and not has_merge and not _deleted_debt(root, target):
        return []
    found = merged_record(root, target) if has_merge else None
    if found is not None and foreign(root, target, found[1]):
        return [KEPT.format(found[1].pending)]
    before = base_record(root, target)
    if before is None or not foreign(root, target, before):
        return []
    if _foreign_mark_cleared(root, target, before.pending, found):
        return []
    return [KEPT.format(before.pending)]


def merged_change(root: Path, base: str, current: Record) -> bool:
    """A change that keeps a mark for another branch, or counts once against a record a merge brought into a base with none of its own: the check judges it as an ordinary PR, not as an update."""
    target = join_target(root, base) or base
    if foreign(root, target, current):
        return True
    if own_record(root, target) is not None:
        return False
    found = received_record(root, target)
    return found is not None and not found[1].pending


def received_base(root: Path, base: str | None) -> tuple[Record | None, bool]:
    """The record the check counts a change against, and whether the change records an update: the base's own, or at a base with none the record a merge brought, which the change counts once as an ordinary PR, as `adopt` does."""
    if base is None:
        return None, False
    target = join_target(root, base) or base
    before = own_record(root, target)
    found = None if before is not None else received_record(root, target)
    if found is not None and not found[1].pending:
        return found[1], False
    return before, update_change(root, target)


def kept_lines(
    ours: dict[str, Counter[str]],
    theirs: dict[str, Counter[str]],
    side: dict[str, Counter[str]],
    start: dict[str, Counter[str]] | None,
) -> dict[str, Counter[str]]:
    """Each line keeps the smaller of its two counts; with `start`, the record at the merge base, it also keeps what `side` added since then, up to `side`'s count."""
    lines = {}
    for key in ours.keys() | theirs.keys():
        found = ours.get(key, Counter()) & theirs.get(key, Counter())
        if start is not None:
            held = side.get(key, Counter())
            found = (found + (held - start.get(key, Counter()))) & held
        if found:
            lines[key] = found
    return lines


def _shared_record(
    before: Record,
    received: Record,
    side: Record,
    since: Record | None,
    schedules: list[tuple[int, int]],
) -> Record:
    sg, sr = (None, None) if since is None else (since.gates, since.rules)
    return Record(
        kept_lines(before.gates, received.gates, side.gates, sg),
        kept_lines(before.rules, received.rules, side.rules, sr),
        schedules,
    )


def combined(before: Record, received: Record, start: Record | None) -> Record | None:
    """A sync after main moved counts once against both records: each line keeps the smaller of its two counts and each shared schedule the larger PR count. When one side recorded a later update, its extra schedules come as it holds them, and its lines keep what it added since `start`, the record at the merge base. None when the shared schedules differ."""
    shared = min(len(before.schedules), len(received.schedules))
    if [total for total, _ in before.schedules[:shared]] != [
        total for total, _ in received.schedules[:shared]
    ]:
        return None
    side = max(before, received, key=lambda record: len(record.schedules))
    since = start if len(side.schedules) > shared else None
    schedules = [
        (total, max(ours, theirs))
        for (total, ours), (_, theirs) in zip(
            before.schedules[:shared], received.schedules[:shared], strict=True
        )
    ] + side.schedules[shared:]
    return _shared_record(before, received, side, since, schedules)


def _merge_base(root: Path, base: str, commit: str) -> str | None:
    from plans import _git_output

    try:
        return _git_output(root, "merge-base", base, commit).strip()
    except subprocess.CalledProcessError:
        return None


def merge_base_record(root: Path, base: str, commit: str) -> Record | None:
    point = _merge_base(root, base, commit)
    return None if point is None else base_record(root, point)


def join_base(root: Path, base: str | None, before: Record | None) -> Record | None:
    """The expected debt record of a pure join into `base` (without counting a PR); None when not a join or a waiting mark applies."""
    target = join_target(root, base)
    if target is None or (before is not None and before.pending):
        return None
    if (tip := join_source(root, target)) is None:
        return None
    received = base_record(root, tip)
    if received is not None and received.pending:
        return None
    if before is None:
        return received
    if received is None:
        return before
    from debt_update import combine_join_records

    return combine_join_records(root, target, tip, before, received)


def join_problems(root: Path, base: str, current: Record) -> list[str] | None:
    """A pure join of the remote default branch keeps the joined schedules with zero debt growth and no fabricated waiting mark; None when this change is not a join."""
    target = join_target(root, base) or base
    expected = join_base(root, target, own_record(root, target))
    if expected is None:
        return None
    if current.pending:
        return [
            f"HE-DEBT-SHRINK-ONLY: only a Hard Eng update marks {DEBT_FILE} as waiting; run {ADOPT}"
        ]
    if grown := growth(current, expected):
        return [
            f"HE-DEBT-SHRINK-ONLY: {DEBT_FILE} grew for {', '.join(sorted(grown))}; repair the new findings instead"
        ]
    if current.schedules != expected.schedules:
        return [
            f"HE-DEBT-SHRINK-ONLY: a join keeps the joined schedules of {DEBT_FILE}; run {ADOPT}"
        ]
    return []


def _env_update_first(
    root: Path, base: str, current: Record, before: Record, updating: bool
) -> bool:
    check = (
        current.pending
        or "HE-ENV-CONFIG" in current.rules
        or current.schedules != before.schedules
    )
    return updating and bool(check) and first_record_kind(root, base) == "env"


def env_update_problems(
    root: Path, base: str, current: Record, before: Record | None, check_disk: bool
) -> list[str]:
    if current.pending:
        return [WAITING_ENV]
    if before is not None and (
        left := unchanged_growth(root, base, current, before, True)
    ):
        return [UNCHANGED.format(", ".join(left))]
    clean = _clean_env_fix(root, base, current, check_disk=check_disk)
    return [] if clean else [CLEAN_ENV]


def update_record_problems(
    root: Path, base: str, current: Record, before: Record, full: bool
) -> list[str]:
    """Enforce schedules, unchanged-gate growth, waiting marks, and companion env fixes on an existing-debt update branch."""
    from debt_schedule import schedule_problems

    added = sum(growth(current, before).values())
    kind = first_record_kind(root, base)
    if kind == "env":
        if found := env_update_problems(root, base, current, before, full):
            return found
    elif kind != "sole":
        if left := unchanged_growth(root, base, current, before):
            return [UNCHANGED.format(", ".join(left))]
        if not full:
            return []
        return schedule_problems(current, before, True, added, base, root)
    if current.schedules == added_schedule(current, before):
        return []
    return [
        f"HE-DEBT-SHRINK-ONLY: a Hard Eng update keeps each schedule and starts one for the {added} lines it adds to {DEBT_FILE}; run {ADOPT}"
    ]


def record_problems(
    root: Path,
    base: str | None,
    current: Record,
    before: Record | None,
    updating: bool,
    full: bool,
) -> list[str]:
    """Judge `current` after waiting-mark checks: enforce exact joined schedules before the ordinary PR fast path."""
    from debt import no_change
    from debt_schedule import released_commit, schedule_problems, uncounted

    if before is None or base is None:
        if (
            base is not None
            and (joined := join_problems(root, base, current)) is not None
        ):
            return joined
        return new_file_problems(root, base, current, full)
    if full and (joined := join_problems(root, base, current)) is not None:
        return joined
    if _env_update_first(root, base, current, before, updating):
        return update_record_problems(root, base, current, before, full)
    grown = growth(current, before)
    if not grown and (
        not (full and schedule_problems(current, before, base=base))
        or no_change(root, base)
        or (
            current.schedules == before.schedules
            and (uncounted(root, base) or released_commit(root, base, current))
        )
    ):
        return []
    if not full and (joined := join_problems(root, base, current)) is not None:
        return joined
    if updating:
        return update_record_problems(root, base, current, before, full)
    if grown:
        return [
            f"HE-DEBT-SHRINK-ONLY: {DEBT_FILE} grew for {', '.join(sorted(grown))}; repair the new findings instead"
        ]
    return schedule_problems(current, before, base=base, root=root)


def keeps_fixed_rules(root: Path, base: str | None) -> bool:
    """An update PR or a verified CI direct default-branch join does not fail on recorded rule lines that are already fixed."""
    if base is None:
        return False
    try:
        target = resolved_update_base(root, base)
    except ValueError:
        return False
    return update_change(root, target) or direct_join(root, target)


def recording_base(
    root: Path, base: str | None, update: bool
) -> tuple[Record | None, bool, bool]:
    """The record `adopt` counts against, whether it records a Hard Eng update, and whether that record came with a merge: the base's own record, one a merge brought into a base with none, or both records together when the base holds one too. A change with a merged record counts against it once as an ordinary PR, and git's text merge of the file does not limit it. A mark for another branch waits for that branch's PR."""
    if base is None:
        return None, False, False
    target = join_target(root, base) or base
    held = base_record(root, target)
    before = None if foreign(root, target, held) else held
    found = None if update else merged_record(root, target)
    refuse_mark(root, target, (held, before), found, update)
    if not update and (joined := join_base(root, target, before)) is not None:
        return joined, False, True
    if found is None or found[1].pending:
        return before, update_change(root, target), False
    commit, received = found
    if before is None and git_file(root, target, SOURCE_FILE):
        return received, False, True
    if before is not None:
        start = None
        if len(before.schedules) != len(received.schedules):
            start = merge_base_record(root, target, commit)
        both = combined(before, received, start)
        if both is not None and both.text() != before.text():
            return both, False, True
    return before, update_change(root, target), False


def refuse_mark(
    root: Path,
    base: str,
    records: tuple[Record | None, Record | None],
    found: tuple[str, Record] | None,
    update: bool,
) -> None:
    """`adopt` writes nothing for a mark that another branch's PR records, which the branch keeps as it came, and refuses the branch's own mark that a merge brought beside other work."""
    held, before = records
    if found is None:
        if held is not None and before is None and not update:
            raise Waiting(WAITS.format(held.pending))
        return
    commit, received = found
    path = root / DEBT_FILE
    whole = path.is_file() and path.read_text() == git_file(root, commit, DEBT_FILE)
    if foreign(root, base, received) and (before is None or whole):
        raise Waiting(WAITS.format(received.pending))
    if received.pending and before is None:
        raise ValueError(UPDATE_ALONE)


def committed_names(root: Path, base: str) -> set[str]:
    from plans import _git_output

    def read() -> set[str]:
        diff = _git_output(
            root, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--"
        )
        return set(diff.split("\0")) - {"", DEBT_FILE}

    return keep("references", ("committed_names", str(root), base), read)


def classify_first_record(
    root: Path, base: str, names: set[str]
) -> tuple[str, tuple[str, str, set[str]] | None, set[str]]:
    """Classify committed non-debt paths and return `(kind, verified_proof, companion_paths)` in one pass without repeating release verification."""
    from local_edits import setup_may_write
    from update import maybe_installed, update_since

    if not names:
        return "sole", None, set()
    if (found := update_since(root, base)) is None:
        if git_file(root, base, SOURCE_FILE) is None and all(
            maybe_installed(name) or setup_may_write(name) for name in names
        ):
            return "sole", None, set()
        return "other", None, set()
    if (proven := _verified_update(root, base, names, found)) is not None:
        return "sole", proven, set()
    if found[0] == found[1]:
        return "other", None, set()
    from env_config_values import env_json_files
    from plans import is_plan_path

    env_files = set(env_json_files(sorted(names)))
    if not env_files:
        return "other", None, set()
    companion = env_files | {n for n in names if is_plan_path(Path(n))}
    rest = names - companion
    if rest and (proven := _verified_update(root, base, rest, found)) is not None:
        return "env", proven, companion
    return "other", None, set()


def first_record_kind(root: Path, base: str) -> str:
    """Classify a branch's committed paths (excluding the debt file): 'sole' for a verified update alone, 'env' for a verified first-record update plus `environments/<name>.json` fixes (and their plan), or 'other'."""

    def classify() -> str:
        return classify_first_record(root, base, committed_names(root, base))[0]

    return keep("references", ("first_record_kind", str(root), base), classify)


def _clean_env_fix(
    root: Path, base: str, record: Record, *, check_disk: bool = True
) -> bool:
    if not record.rules.get("HE-ENV-CONFIG") and not check_disk:
        return True
    from debt_rules import clean_env_fix

    return clean_env_fix(root, base, record, check_disk=check_disk)


def update_base_point(root: Path, base: str, point: str | None = None) -> str:
    """Judge a follow-up push on a sole or companion-env update branch from its shipping branch point."""
    target = follow_up_point(root, base) if point is None else point
    if target and ancestor(root, base, "HEAD") and ancestor(root, target, base):
        return target if first_record_kind(root, target) in {"sole", "env"} else base
    return base


def resolved_update_base(root: Path, base: str) -> str:
    """Resolve `base` through `join_target` and follow-up update-branch promotion."""
    return update_base_point(root, join_target(root, base) or base)


def judged_update(
    root: Path, base: str, candidate: tuple[str, bool] | None = None
) -> bool:
    """The change holds only a Hard Eng update, or an update with non-schema `environments/<name>.json` fixes (and their plan), so CI derives its debt record again."""
    if (found := candidate or update_candidate(root, base)) is None:
        return False
    target, follow_up = found
    return (
        update_base_point(root, base, target) != base
        if follow_up
        else first_record_kind(root, target) in {"sole", "env"}
    )


def subject_step(root: Path, base: str) -> str:
    """The step for a change that reads as mixed because the commit that moved the revision has another subject than an update's; empty for any other change."""
    from project_files import UPDATE_SUBJECT
    from update_pr import generated_commits, git_lines, project_setup_edit
    from update_runner import REPAIR_SUBJECT

    if not project_setup_edit(root, base, committed_names(root, base)):
        return ""
    listing = ["log", "--format=%x01%H%x1f%s", "--name-only", f"{base}..HEAD"]
    if not any(
        SOURCE_FILE in files
        and subject != REPAIR_SUBJECT
        and not subject.startswith(UPDATE_SUBJECT)
        for _, subject, files in generated_commits(git_lines(root, *listing) or [])
    ):
        return ""
    return f" If the commit that changes {SOURCE_FILE} holds the update alone, give it a subject that starts with `{UPDATE_SUBJECT}`."


def beside_other_work(
    root: Path, base: str | None, before: Record | None, updating: bool, new: Record
) -> bool:
    """A first record that holds lines, written in a change that holds other work beside the update; a scan that finds nothing writes no record, so the check has nothing to refuse."""
    if base is None or before is not None or not updating or not new.lines():
        return False
    if not git_file(root, base, SOURCE_FILE):
        return False
    kind = first_record_kind(root, base)
    return kind != "sole" and not (kind == "env" and _clean_env_fix(root, base, new))


def new_file_problems(
    root: Path, base: str | None, current: Record, full: bool
) -> list[str]:
    """A new file holds one schedule of all its lines, or a waiting mark, only beside the update alone (or a recorded first record with clean `environments/<name>.json` fixes and their plan), or in the first install; a release PR that carries the update and later PRs only keeps its share."""
    if base is None:
        return []
    from debt_schedule import counted_history

    kind = first_record_kind(root, base)
    if current.pending or current.schedules == [(current.lines(), 0)]:
        clean_env = (
            kind == "env"
            and not current.pending
            and _clean_env_fix(root, base, current, check_disk=full)
        )
        if git_file(root, base, SOURCE_FILE) is None or kind == "sole" or clean_env:
            return []
        if current.pending or kind != "other":
            return [UPDATE_ALONE]
    if kind == "other" and counted_history(root, base, current):
        if (count := current.lines()) <= (allowed := current.allowed()):
            return []
        return [
            f"HE-DEBT-SHRINK-ONLY: this PR must bring {DEBT_FILE} to at most {allowed} lines; it holds {count}. Fix {count - allowed} more recorded findings, then run {ADOPT}"
        ]
    return (
        [UPDATE_ALONE]
        if kind == "other"
        else [
            f"HE-DEBT-SHRINK-ONLY: a new {DEBT_FILE} starts with one schedule of its {current.lines()} lines and prs 0; run {ADOPT}"
        ]
    )


def dependency_bump(root: Path, base: str, *, planned: bool = False) -> bool:
    """A change that moves only dependency versions or pins, alone or beside root documentation. `planned`, for the debt rule alone, also takes the plans and lock changes of the update."""
    from change_size import bump_with_notes
    from gate_config import changed_files

    names = changed_files(root, base)
    return names is not None and bump_with_notes(root, base, names, planned=planned)


def unchanged_growth(
    root: Path, base: str, current: Record, before: Record, check_waiting: bool = False
) -> list[str]:
    """The gates that grew in a change holding a Hard Eng update beside other work, though the release did not change them: those new lines are the project's own findings."""
    from update_gates import changed_gate_keys

    grown = [key for key in growth(current, before) if key[:5] != "rule "]
    if (before.pending and not check_waiting) or not grown:
        return []
    changed = changed_gate_keys(root, base, release_written(root, base))
    return [key for key in sorted(grown) if key not in changed]


def release_written(root: Path, base: str) -> set[str]:
    """The committed names of this change that its verified update wrote, as CI's update judge reads them; none when no update is proven, so the project's own edits never count as the release's."""
    from update import update_since, update_wrote

    names = committed_names(root, base)
    if (found := update_since(root, base)) is None:
        return set()
    return update_wrote(root, base, names, found)


def release_lines_only(
    root: Path, base: str, new: Record, before: Record, left_out: Counter[str]
) -> None:
    """In a change that holds a Hard Eng update, a gate the release did not change keeps only the base's lines it still finds."""
    from debt import still_found

    waiting = bool(before.pending) and first_record_kind(root, base) == "env"
    for key in unchanged_growth(root, base, new, before, waiting):
        kept = still_found(before.gates.get(key, Counter()), new.gates[key])
        left_out[key] += (new.gates[key] - kept).total()
        new.gates[key] = kept
        if not kept:
            del new.gates[key]


def _verified_update(
    root: Path, base: str, names: set[str], found: tuple[str, str]
) -> tuple[str, str, set[str]] | None:
    from update import UNPROVEN
    from update_drops import verified_update_files

    def prove() -> tuple[str, str, set[str]] | None:
        from update_pr import project_setup_edit

        if project_setup_edit(root, base, names):
            return None
        try:
            return verified_update_files(root, base, names, found)
        except UNPROVEN as error:
            raise ValueError(NOT_PROVEN.format(str(error).rstrip("."))) from error

    key = ("verified_update", str(root), base, *found, *sorted(names))
    return keep("references", key, prove)


def local_base_branch(root: Path) -> str:
    """The local branch that `default_branch_point` took the base from; empty when it is not a local branch."""
    from plans import _git_output, release_references

    for reference in release_references(root):
        try:
            _git_output(root, "merge-base", "HEAD", reference)
        except (subprocess.CalledProcessError, OSError):
            continue
        try:
            _git_output(root, "rev-parse", "--verify", "-q", f"refs/heads/{reference}")
        except (subprocess.CalledProcessError, OSError):
            return ""
        return reference
    return ""


def lone_install_step(root: Path, base: str) -> str:
    """The step that lets `adopt` pass when a local base branch that no remote holds is the install commit."""
    from plans import _git_output

    if (
        _git_output(root, "rev-parse", "HEAD").strip() != base
        or git_file(root, "HEAD~1", SOURCE_FILE) is not None
        or not (target := local_base_branch(root))
        or _git_output(root, "for-each-ref", f"refs/remotes/*/{target}").strip()
    ):
        return ""
    start = f"; the base branch `{target}` is not on a remote yet, so the install commit is the base"
    if _git_output(root, "rev-list", "--parents", "-n1", "HEAD").split()[1:]:
        undo = "git reset --soft HEAD~1"
    elif _git_output(root, "branch", "--show-current").strip() == target:
        undo = "git update-ref -d HEAD"
    else:
        moved = _git_output(root, "branch", "--show-current").strip()
        after = (
            f"; after the commit move your branch with `git branch -f {moved} {target}`"
            if moved
            else ""
        )
        return f"{start} and holds only the install commit: switch to `{target}`, then run `adopt` again for the next step{after}"
    return f"{start}: run `{undo}`, then `adopt`, then commit the install and the debt file together"


def refuse_new_debt(root: Path, base: str | None) -> str | None:
    """HE-DEBT-SHRINK-ONLY: only a change that installs or updates Hard Eng can add the debt file."""
    from plans import default_branch_point

    given, target = (
        base is not None,
        join_target(root, base or default_branch_point(root)),
    )
    if (
        target is not None
        and git_file(root, target, DEBT_FILE) is None
        and git_file(root, target, SOURCE_FILE) is not None
        and not update_change(root, target)
        and merged_record(root, target) is None
    ):
        raise ValueError(
            f"HE-DEBT-SHRINK-ONLY: only the change that installs or updates Hard Eng, or a merge that brings a record, can add {DEBT_FILE}; repair the findings that `check` prints instead"
            + ("" if given else lone_install_step(root, target))
        )
    return target
