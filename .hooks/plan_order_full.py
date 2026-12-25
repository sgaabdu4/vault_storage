"""Full-check plan/Regression/Pin commit-order enforcement and Regression candidate caching (#1106)."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

import plan_order
from plan_parent import judged_changed, judged_plans
from plans import _parse_sections, judged_text, plain_path
from py_test_boundaries import has_py_test, py_case_unresolvable
from test_boundaries import (
    TEMPLATE_SUFFIXES,
    first_test_commit,
    has_todo_placeholder,
    holds_test,
    same_test,
    test_only_commit,
)

if TYPE_CHECKING:
    from plan_order import Branch, RegressionCandidate

PIN_ROW = "- [ ] Pin:"
PIN_FORM = (
    f"that starts `{PIN_ROW}` and names, each in backticks, the test as "
    "`<test path>::<test>` and each file that the refactor changes"
)
FIXED_PATH = "name each fixed file by its path"
OrderedRow = tuple[str, str, str, frozenset[str]]
OrderedRows = tuple[list[OrderedRow], bool]


class FullJudged(NamedTuple):
    plans: dict[str, list[tuple[str, str]]]
    fixes: dict[str, OrderedRows]
    causes: dict[str, str]
    pins: dict[str, OrderedRows]
    texts: dict[str, str]
    ticked: Ticked | None


def _norm_path(raw: str) -> str:
    return PurePosixPath(raw).as_posix()


def _is_repo_file(
    root: Path, changed: set[str] | frozenset[str], raw: str
) -> str | None:
    if not plain_path(raw):
        return None
    norm = _norm_path(raw)
    return norm if (norm in changed or (root / norm).is_file()) else None


def row_references(rest: str) -> list[tuple[str, str, str]]:
    """Normalized `(path, leaf_name, raw_node)` for each backticked `path::...` reference on one row."""
    by_pair: dict[tuple[str, str], list[str]] = {}
    for token in rest.split("`")[1::2]:
        raw_path, sep, raw_node = token.partition("::")
        if sep and raw_path and not any(ch.isspace() for ch in raw_path):
            leaf = raw_node.rsplit("::", 1)[-1].split("[", 1)[0]
            by_pair.setdefault((_norm_path(raw_path), leaf), []).append(raw_node)
    return [
        (
            norm := _norm_path(path),
            leaf,
            (by_pair.get((norm, leaf)) or [leaf]).pop(0),
        )
        for path, leaf in plan_order.line_references(rest)
    ]


def _commit_id(word: str) -> bool:
    return 7 <= len(word) <= 40 and set(word) <= set("0123456789abcdefABCDEF")


def full_ordered_rows(
    sections: dict[str, str],
    label: str,
    keep_file: Callable[[str], str | None] | None = None,
    marks: list[bool] | None = None,
    repo_file: Callable[[str], str | None] | None = None,
) -> OrderedRows:
    """Parse full `Regression:`/`Pin:` rows preserving class/param nodeids and normalized plain paths; a row whose words are all prose keeps no file. `marks` gets whether each row is ticked; a word in the form of a commit ID is a file only when `repo_file` finds it (#1735)."""
    found: list[OrderedRow] = []
    bad = False
    keep = keep_file or (
        lambda w: (
            repo_file(w)
            if repo_file and _commit_id(w)
            else _norm_path(w)
            if plain_path(w) and not w.isspace()
            else None
        )
    )
    for match in plan_order.CHECKBOX_REST.finditer(
        sections.get("Acceptance + steps", "")
    ):
        rest = match[1]
        if not rest.strip().startswith(label):
            continue
        tests = row_references(rest)
        words = [word for word in rest.split("`")[1::2] if "::" not in word]
        files = frozenset(norm for word in words if (norm := keep(word)) is not None)
        prose = keep_file is None and any(w and not w.isspace() for w in words)
        if not tests or not (files or prose):
            bad = True
            continue
        found += [(path, leaf, node, files) for path, leaf, node in tests]
        if marks is not None:
            box = match[0][: match.start(1) - match.start()]
            marks += [box[box.index("[") + 1 : -1] in ("x", "X")] * len(tests)
    return found, bad


def pins(sections: dict[str, str], root: Path, changed: set[str]) -> OrderedRows | None:
    """Each `Pin:` row's test and refactored repository files; None when the plan has no `Pin:` row."""
    rows, bad = full_ordered_rows(
        sections, "Pin:", keep_file=lambda raw: _is_repo_file(root, changed, raw)
    )
    return (rows, bad) if rows or bad else None


# The ends of each fault of a row whose test no commit of the branch adds; every other row fault ends with its repair step.
OPEN_ROW_ENDS = (
    "that cannot be resolved from history; use static values or explicit ids",
    "placeholder, not a runnable test",
)


def open_row_fault(fault: str) -> bool:
    """Whether `unresolved_param_problem` gave this fault, so its row has a test that no commit of the branch adds."""
    return fault.endswith(OPEN_ROW_ENDS) or (
        fault.endswith("`") and "` is not defined in `" in fault
    )


def unresolved_param_problem(
    root: Path, plan: str, kind: str, path: str, node: str
) -> str | None:
    """Refusal when a Python node is dynamically parametrized or missing, or a JS/TS test is only `test.todo`/`test.skip`."""
    head_file = root / path
    if not head_file.is_file():
        return None
    return _missing_test(head_file.read_text(errors="replace"), plan, kind, path, node)


def _missing_test(text: str, plan: str, kind: str, path: str, node: str) -> str | None:
    if path.endswith(".py"):
        if "[" in node and py_case_unresolvable(text, node):
            return (
                f"{plan}: {kind} first — `{path}::{node}` uses dynamic parametrization "
                f"{OPEN_ROW_ENDS[0]}"
            )
        if not has_py_test(text, node):
            return f"{plan}: {kind} first — `{path}::{node}` is not defined in `{path}`"
        return None
    suffix = PurePosixPath(path).suffix.lower()
    if (
        suffix in TEMPLATE_SUFFIXES
        and suffix != ".dart"
        and has_todo_placeholder(text, node)
    ):
        return (
            f"{plan}: {kind} first — `{path}::{node}` is only a `test.todo`/`test.skip` "
            f"{OPEN_ROW_ENDS[1]}"
        )
    return None


def full_plan_first(
    branch: Branch,
    plans: dict[str, list[tuple[str, str]]],
    own: Branch | None = None,
) -> list[str]:
    """Full-mode plan-first ordering resolving grouped JS/Dart titles and full pytest nodes; `own` as in the hook run's `plan_first`."""
    judged = own or branch
    added: dict[str, int] = {}
    for path, ref in {ref for refs in plans.values() for ref in refs}:
        leaf = ref.rsplit("::", 1)[-1].split("[", 1)[0]
        if (
            index := first_test_commit(judged, _norm_path(path), leaf, ref)
        ) is not None:
            added[f"{path}::{ref}"] = branch.place(judged, index)
    return plan_order._plan_first_problems(branch, plans, added)


def first_change(
    branch: Branch,
    path: str,
    files: frozenset[str],
    test_commits: dict[int, set[str]],
    start: int = 0,
) -> int | None:
    """Index of the first commit from `start` changing any file in `files`, skipping inline-test-only commits to `path`."""
    other = files - {path}
    for index, commit in enumerate(branch.commits[start:], start):
        if not other.isdisjoint(commit.files):
            return index
        if path in files and path in commit.files:
            names = test_commits.get(index)
            if not names and not path.endswith(".rs"):
                return index
            if not test_only_commit(branch.root, commit.sha, path, names or set()):
                return index
    return None


def row_first_change(
    branch: Branch,
    path: str,
    files: frozenset[str],
    tests: dict[tuple[str, str], int | None],
    start: int = 0,
) -> int | None:
    by_commit: dict[int, set[str]] = {}
    if path in files:
        for (where, item), idx in tests.items():
            if where == path and idx is not None:
                by_commit.setdefault(idx, set()).add(item.split("[", 1)[0])
    return first_change(branch, path, files, by_commit, start)


def _row_tests(text: str, label: str = "") -> set[tuple[str, str]]:
    """The path and node of each test that an acceptance row of a plan text names, of rows with this label only when one is given."""
    return {
        (path, node)
        for rest in plan_order.CHECKBOX_REST.findall(text)
        if rest.strip().startswith(label)
        for path, _, node in row_references(rest)
    }


def moved_test(branch: Branch, plan: str, row: OrderedRow) -> bool:
    """Whether a row only follows its test to a new file (#1586): the plan at the branch point has the row with the same fixed files and another path, that path held the test with the body of the head, and at the head neither that file nor a row of the plan still has it there."""
    path, _, node, files = row
    root = branch.root
    sections, _ = _parse_sections(
        "\n".join(branch.lines_before(plan, 0)), allow_placeholders=True
    )
    old, _ = full_ordered_rows(
        sections, "Regression:", repo_file=lambda raw: _is_repo_file(root, files, raw)
    )
    places = {r[0] for r in old if r[2:] == (node, files) and r[0] != path}
    if not places:
        return False
    places -= {
        where
        for where, name in _row_tests(judged_text(root, plan, branch.head))
        if name == node
    }
    after = plan_order._held(root, branch.head, path) or ""
    return any(
        same_test(path, before, after, node)
        and not holds_test(where, plan_order._held(root, branch.head, where), node)
        for where in sorted(places)
        if (before := plan_order._held(root, branch.point, where))
    )


class LeftRow(NamedTuple):
    """A Regression row that the rules refuse, with the range and the test commits that it was judged on."""

    problem: str
    judged: Branch
    plan: str
    row: OrderedRow
    tests: dict[tuple[str, str], int | None]


def own_test(whole: Branch, row: OrderedRow) -> bool:
    """Whether the commit of the whole range that adds the row's test is one that both the default branch and the shipping base lack (#1614)."""
    from plan_hotfix import unlanded_commits

    path, leaf, node, _ = row
    if (added := first_test_commit(whole, path, leaf, node)) is None:
        return False
    sha = whole.commits[added].sha
    if all(c.sha != sha for c in whole.unshipped().commits):
        return False
    found = unlanded_commits(whole.root, whole.point, whole.head)
    return found is None or sha in found[1]


def replayed(root: Path, path: str) -> bool:
    """Whether the replay before the fix can run the tests of this file, by the rules of `regression_red` (#1614)."""
    from proof_packages import UNREADABLE, row_owners, tests_gates
    from regression_red import _gate_block, _ranked_owners

    try:
        owners = row_owners(tests_gates(root), path)
    except UNREADABLE:
        return False
    if any(_gate_block(root, *owner, set(), None, set()) for owner in owners):
        return False
    return bool(_ranked_owners(path, owners, root))


def repair_change(
    whole: Branch,
    branch: Branch,
    plan: str,
    row: OrderedRow,
    tests: dict[tuple[str, str], int | None],
    first_at: int | None = None,
) -> int | None:
    """The first change of the row's files after its test, when an own commit adds the test, the plan was there at their first change, the row came into it only later and the replay can run the test (#1614). The path does not count, so a new path makes no old row new. `first_at` is that first change when the caller has it."""
    path, _, node, files = row
    added, changed_at = tests[(path, node)], first_at
    if changed_at is None:
        changed_at = row_first_change(branch, path, files, tests)
    if added is None or changed_at is None or added < changed_at:
        return None
    later = row_first_change(branch, path, files, tests, added + 1)
    if later is None or not own_test(whole, row):
        return None
    commits = whole.commits[: whole.place(branch, changed_at) + 1]
    if plan_order._held(branch.root, commits[-1].sha, plan) is None:
        return None
    shas = {c.sha for c in commits if plan in c.files}
    for sha in (branch.point, commits[-1].sha, *shas):
        text = plan_order._held(branch.root, sha, plan) or ""
        held = _row_tests(text, "Regression:")
        if any(node == name for _, name in held):
            return None
    return later if replayed(whole.root, path) else None


def push_row_passes(
    whole: Branch,
    branch: Branch,
    plan: str,
    test: tuple[str, str],
    files: frozenset[str],
) -> bool:
    """The push path's late row passes when, of the rows of the plan with its test name and files, one is a repair or follows a moved test, and no other is late under the full rule: a row in order and a row whose test the branch does not add are not late."""
    sections, _ = _parse_sections(
        judged_text(branch.root, plan, branch.head), allow_placeholders=True
    )
    where, named = _norm_path(test[0]), {_norm_path(name) for name in files}
    rows = [
        row
        for row in full_ordered_rows(
            sections,
            "Regression:",
            repo_file=lambda raw: _is_repo_file(branch.root, set(), raw),
        )[0]
        if row[:2] == (where, test[1]) and row[3] <= named
    ]
    tests = _added(branch, rows)
    cleared = False
    for row in rows:
        path, _, node, held = row
        if unresolved_param_problem(branch.root, plan, "Regression", path, node):
            return False
        if (added := tests[(path, node)]) is None:
            continue
        if moved_test(whole, plan, row) and own_test(whole, row):
            cleared = True
            continue
        at = row_first_change(branch, path, held, tests)
        if at is None or added < at or branch.before_update(at):
            continue
        if repair_change(whole, branch, plan, row, tests, at) is None:
            return False
        cleared = True
    return cleared


def _late_ordered(
    branch: Branch,
    plan: str,
    row: OrderedRow,
    tests: dict[tuple[str, str], int | None],
    kind: str,
) -> tuple[str | None, int | None]:
    path, name, node, files = row
    added = tests[(path, node)]
    changed_at = row_first_change(branch, path, files, tests)
    if changed_at is None:
        return None, None
    if added is None:
        return unresolved_param_problem(branch.root, plan, kind, path, node), None
    if added < changed_at:
        return None, changed_at if kind == "regression" else None
    if kind == "regression" and branch.before_update(changed_at):
        return None, None
    action, wanted = (
        ("fix", "failing test") if kind == "regression" else ("refactor", "pin test")
    )
    shown = node if node and node != name else name
    return (
        f"{plan}: {kind} first — `{path}::{shown}` was added in "
        f"{branch.short(added)}, with or after the {action} in "
        f"{branch.short(changed_at)}; commit the {wanted} first: {plan_order.REWRITE}"
    ), None


def _added(branch: Branch, rows: list[OrderedRow]) -> dict[tuple[str, str], int | None]:
    return {(p, n): first_test_commit(branch, p, leaf, n) for p, leaf, n, _ in rows}


class Ticked:
    """The tick mark of each Regression row by plan, and which files of the ticked rows the branch's own change holds, read at most once in a run."""

    def __init__(self) -> None:
        self.marks: dict[str, list[bool]] = {}
        self.files: set[str] = set()
        self.changed: frozenset[str] | None = None

    def add(self, plan: str, rows: list[OrderedRow], marks: list[bool]) -> None:
        self.marks[plan] = marks
        self.files.update(f for row, mark in zip(rows, marks) if mark for f in row[3])

    def marked(self, plan: str, at: int) -> bool:
        marks = self.marks.get(plan, [])
        return at < len(marks) and marks[at]

    def differs(self, branch: Branch, files: frozenset[str]) -> bool:
        """Whether a file differs between the merge-base of the point and the head, the branch's own change: a merge commit lists no files in the history read."""
        if not files:
            return False
        if self.changed is None:
            self.changed = _differing(branch, frozenset(self.files))
        return not files.isdisjoint(self.changed)


def _differing(branch: Branch, files: frozenset[str]) -> frozenset[str]:
    span = f"{branch.point}...{branch.head}"
    specs = [f":(literal){name}" for name in sorted(files)]
    done = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", span, "--", *specs],
        cwd=branch.root,
        capture_output=True,
        text=True,
        check=False,
    )
    return frozenset(done.stdout.split("\0")) if done.returncode == 0 else frozenset()


def unfixed_row(
    branch: Branch,
    plan: str,
    row: OrderedRow,
    added: int | None,
    ticked: Ticked,
) -> list[str]:
    """A ticked Regression row whose test the branch adds names at least one file that a commit of the branch changes (#1611)."""
    path, _, node, files = row
    if added is None:
        return []
    fixed = any(not files.isdisjoint(c.files) for c in branch.commits)
    if fixed or ticked.differs(branch, files):
        return []
    fault = "names no file that a commit of this branch changes"
    return [
        f"{plan}: the ticked Regression row of `{path}::{node}` {fault}; {FIXED_PATH}"
    ]


def row_order_problems(
    branch: Branch,
    plan: str,
    rows: list[OrderedRow],
    kind: str,
    ticked: Ticked | None = None,
    whole: Branch | None = None,
    left: list[LeftRow] | None = None,
) -> tuple[list[str], list[RegressionCandidate]]:
    """Each row judged on the whole range; only a late row is judged again on the commits that the shipping base lacks, and every other row keeps the whole range's verdict and replay candidate. An own moved test has no replay. `whole` is the unfiltered range, and `left` gets each refused row whose test the branch adds. `ticked` holds one mark for each Regression row."""
    added = _added(branch, rows)
    again: dict[tuple[str, str], int | None] | None = None
    problems: list[str] = []
    candidates: list[RegressionCandidate] = []
    for at, row in enumerate(rows):
        judged, tests = branch, added
        new = added[(row[0], row[2])] is not None
        issues: list[str] = []
        if ticked is not None and ticked.marked(plan, at):
            issues = unfixed_row(branch, plan, row, added[(row[0], row[2])], ticked)
        problem, changed_at = _late_ordered(branch, plan, row, added, kind)
        late = problem is not None and new
        if late and (fresh := branch.unshipped()) is not branch:
            again = _added(fresh, rows) if again is None else again
            judged, tests = fresh, again
            problem, changed_at = _late_ordered(fresh, plan, row, again, kind)
        issues += [problem] if problem else []
        problems += issues
        if new and kind == "regression" and issues and left is not None:
            left += [LeftRow(text, judged, plan, row, tests) for text in issues]
        if problem or kind != "regression" or changed_at is None:
            continue
        every = whole or branch
        if not (new and moved_test(every, plan, row) and own_test(every, row)):
            p, leaf, n, files = row
            candidates.append(
                plan_order.RegressionCandidate(
                    p, leaf, n, files, judged.commits[changed_at].sha
                )
            )
    return problems, candidates


def full_regression_first(
    branch: Branch,
    fixes: dict[str, OrderedRows],
    causes: dict[str, str],
    ticked: Ticked | None,
    whole: Branch | None = None,
    left: list[LeftRow] | None = None,
) -> tuple[list[str], list[RegressionCandidate]]:
    problems: list[str] = []
    candidates: list[RegressionCandidate] = []
    missing = {plan for plan, (rows, bad) in fixes.items() if bad or not rows}
    exempt = plan_order.old_fix_plans(branch, missing, causes)
    for plan, (rows, _) in fixes.items():
        if plan in missing and plan not in exempt:
            problems.append(
                f"{plan}: the Same cause line names a fix, so it needs an "
                f"acceptance row {plan_order.REGRESSION_FORM}; the test fails before the "
                "fix. A change that fixes no bug writes `Same cause: N/A — <reason>`"
            )
        found, ready = row_order_problems(
            branch, plan, rows, "regression", ticked, whole, left
        )
        problems += found
        candidates += ready
    return problems, candidates


def pin_first(branch: Branch, pin_rows: dict[str, OrderedRows]) -> list[str]:
    """A Pin row names a pin test that lands before the first commit changing any file the row names."""
    problems: list[str] = []
    for plan, (rows, bad) in pin_rows.items():
        if bad:
            problems.append(f"{plan}: a Pin row needs an acceptance row {PIN_FORM}")
            continue
        problems += row_order_problems(branch, plan, rows, "pin")[0]
    return problems


def _full_judged(root: Path, changed: set[str], head: str = "HEAD") -> FullJudged:
    found: dict[str, list[tuple[str, str]]] = {}
    fixes: dict[str, OrderedRows] = {}
    causes: dict[str, str] = {}
    pin_rows: dict[str, OrderedRows] = {}
    texts: dict[str, str] = {}
    ticked = Ticked()

    def repo_file(raw: str) -> str | None:
        return _is_repo_file(root, changed, raw)

    for path in judged_plans(root, head):
        name = path.relative_to(root).as_posix()
        text = judged_text(root, name, head) if name in changed else ""
        if plan_order.plan_status(text) is None:
            continue
        texts[name] = text
        sections, _ = _parse_sections(text, allow_placeholders=True)
        rows = plan_order.CHECKBOX_REST.findall(sections.get("Acceptance + steps", ""))
        found[name] = [
            (p, node) for rest in rows for p, _, node in row_references(rest)
        ]
        if not (cause := plan_order.same_cause(sections)).startswith("N/A"):
            causes[name] = cause
            marks: list[bool] = []
            fixes[name] = full_ordered_rows(
                sections, "Regression:", marks=marks, repo_file=repo_file
            )
            ticked.add(name, fixes[name][0], marks)
        if (
            "Pin:" in sections.get("Acceptance + steps", "")
            and (pinned := pins(sections, root, changed)) is not None
        ):
            pin_rows[name] = pinned
    judged = ticked if _judges_rows(root) else None
    return FullJudged(found, fixes, causes, pin_rows, texts, judged)


def _judges_rows(root: Path) -> bool:
    """The local check judges each ticked row; CI judges them only in a task request, whose target is the shipping base that the head's own gates file names (#1611)."""
    from project_files import is_ci_env

    if not is_ci_env():
        return True
    from ship_record import ci_request_target
    from shipping import ShippingError, load_policy

    if not (target := ci_request_target()):
        return False
    try:
        policy = load_policy(root, required=False, nightly=False)
    except ShippingError:
        return False
    return policy is not None and policy["base"] == target


def _own_pins(
    branch: Branch, found: FullJudged, landed: set[str], merged: str
) -> dict[str, OrderedRows]:
    """The Pin rows after a join: a landed row that names no file here is a fault of the branch only when the default branch holds a file of that row."""
    judged = dict(found.pins)
    for plan in landed & found.pins.keys():
        rows, bad = found.pins[plan]
        if not bad:
            continue
        sections, _ = _parse_sections(found.texts[plan], allow_placeholders=True)
        here = {name for row in rows for name in row[3]}
        lost = {
            name
            for row in full_ordered_rows(sections, "Pin:")[0]
            if here.isdisjoint(row[3])
            for name in row[3]
        }
        moved = any(
            plan_order._held(branch.root, merged, name) is not None
            for name in sorted(lost)
        )
        judged[plan] = (rows, moved)
    return judged


def _own_faults(
    branch: Branch,
    faults: list[str],
    kind: str,
    judged: dict[str, OrderedRows],
    landed: set[str],
    merged: str,
) -> list[str]:
    """The faults without each missing test of a landed row that the default branch lacks in the same way, unless the join dropped a test that only the branch point had."""
    theirs: set[str] = set()
    shared: str | None = None
    for plan in landed & judged.keys() if faults else ():
        for path, _, node, _ in judged[plan][0]:
            fault = unresolved_param_problem(branch.root, plan, kind, path, node)
            if fault not in faults:
                continue
            text = plan_order._held(branch.root, merged, path)
            if text is None or fault != _missing_test(text, plan, kind, path, node):
                continue
            shared = _merge_base(branch, merged) if shared is None else shared
            if not _own_proof(branch, shared, plan, kind, path, node):
                theirs.add(fault)
    return [fault for fault in faults if fault not in theirs]


def _merge_base(branch: Branch, merged: str) -> str:
    """The newest commit that the branch point and the merged default-branch commit both hold; empty when there is none."""
    done = subprocess.run(
        ["git", "merge-base", branch.point, merged],
        cwd=branch.root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def _own_proof(
    branch: Branch, shared: str, plan: str, kind: str, path: str, node: str
) -> bool:
    """Whether the branch point holds this test and `shared` lacks it, so the default branch never had it to remove or rename."""

    def holds(commit: str) -> bool:
        text = plan_order._held(branch.root, commit, path)
        return text is not None and not _missing_test(text, plan, kind, path, node)

    return holds(branch.point) and not (shared and holds(shared))


def _full_order_problems(
    branch: Branch,
    found: FullJudged,
    mocks: list[str],
    patterns: list[str],
    screens: set[str],
) -> tuple[list[str], list[RegressionCandidate]]:
    plan_issues = full_plan_first(branch, found.plans)
    left: list[LeftRow] = []
    fix_issues, candidates = full_regression_first(
        branch, found.fixes, found.causes, found.ticked, left=left
    )
    pin_issues: list[str] = pin_first(branch, found.pins) if found.pins else []
    mock_issues = plan_order._mock_issues(branch, mocks, patterns, screens)
    if not (plan_issues or fix_issues or pin_issues or mock_issues):
        return [], candidates
    from plan_hotfix import landed_work

    landed, unlanded, merged = landed_work(branch, found.texts)
    if unlanded is not None:
        left.clear()
        extra = branch.only(unlanded)
        fixes = {
            k: (rows, bad and k not in landed)
            for k, (rows, bad) in found.fixes.items()
            if k not in landed or rows
        }
        fix_issues, candidates = full_regression_first(
            extra, fixes, found.causes, found.ticked, branch, left
        )
        if pin_issues:
            pin_issues = pin_first(extra, _own_pins(branch, found, landed, merged))
            pin_issues = _own_faults(
                branch, pin_issues, "pin", found.pins, landed, merged
            )
    for item in left:
        if moved_test(branch, item.plan, item.row) and own_test(branch, item.row):
            fix_issues.remove(item.problem)
        elif later := repair_change(branch, *item[1:]):
            fix_issues.remove(item.problem)
            sha = item.judged.commits[later].sha
            candidates.append(plan_order.RegressionCandidate(*item.row, sha))
    fix_issues = _own_faults(
        branch, fix_issues, "regression", found.fixes, landed, merged
    )
    if not (plan_issues or mock_issues) or (own := branch.own_shas(unlanded)) is None:
        return plan_issues + fix_issues + pin_issues + mock_issues, candidates
    if plan_issues:
        plan_issues = full_plan_first(branch, found.plans, branch.only(own))
    if mock_issues:
        mock_issues = plan_order._mock_issues(branch, mocks, patterns, screens, own)
    return plan_issues + fix_issues + pin_issues + mock_issues, candidates


def full_order_problem(root: Path, point: str, head: str = "HEAD") -> None:
    """Full-check plan/Regression/Pin commit-order enforcement and Regression candidate caching."""
    from capture_fresh import ui_patterns
    from plan_features import feature, screen_key, unplanned_features
    from project_files import KEPT

    changed = judged_changed(root, point, head) or set()
    found = _full_judged(root, changed, head)
    if not found.plans:
        if "references" in KEPT:
            KEPT["references"][("regression_targets", str(root), point)] = []
        return
    patterns = ui_patterns(root)
    tests = {_norm_path(p) for refs in found.plans.values() for p, _ in refs} & changed
    screens = (
        {name for name in changed if any(fnmatchcase(name, p) for p in patterns)}
        if patterns
        else set()
    )
    features = {name for name in changed if feature(name, root)} | {
        name for name in screens if screen_key(name)
    }
    if not (tests or screens or features or found.fixes or found.pins):
        if "references" in KEPT:
            KEPT["references"][("regression_targets", str(root), point)] = []
        return
    mocks = set(found.plans) | (
        plan_order._parents(root, found.plans, head) if screens or features else set()
    )
    ordered = {
        name
        for group in (found.fixes, found.pins)
        for rows, _ in group.values()
        for path, _, _, files in rows
        for name in (path, *files)
    }
    paths = {p for p in mocks | tests | screens | features | ordered if plain_path(p)}
    at = () if head == "HEAD" else (head,)
    commits = plan_order.read_history(root, point, paths, *at)
    branch = plan_order.Branch(root, point, commits, head)
    problems, candidates = _full_order_problems(
        branch, found, sorted(mocks), patterns, screens
    )
    if "references" in KEPT:
        KEPT["references"][("regression_targets", str(root), point)] = candidates
    if features:
        problems += unplanned_features(
            branch, sorted(mocks), features, patterns, found.texts
        )
    if problems:
        from plan_parent import PlanFaults

        raise PlanFaults(problems)
