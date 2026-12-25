"""A Ready parent ticks each row that its Complete steps prove; the full check runs this, the hooks do not."""

import re
from pathlib import Path
from typing import NamedTuple

from plan_parent import PARENT_LINE, find_plan, parent_name, read_plan, steps

JOINERS = re.compile(r"(?i)[\s+,.;&`]|\b(?:and|plus|both)\b")


class Row(NamedTuple):
    line: int
    ticked: bool
    names: frozenset[str]
    proof: str
    only_names: bool


def _rows(text: str) -> list[Row]:
    """Each acceptance row with the `path::test` names and `REQ-` IDs it names, and its proof: the text after its last arrow."""
    from plan_tests import acceptance_span
    from plans import CHECKBOX_LABEL, TEST_REFERENCE, line_references
    from requirement_registry import REQUIREMENT_ID

    span = acceptance_span(text)
    if span is None:
        return []
    first = text.count("\n", 0, span[0]) + 1
    found = []
    for offset, line in enumerate(text[span[0] : span[1]].split("\n")):
        if marker := CHECKBOX_LABEL.match(line):
            names = {f"{path}::{test}" for path, test in line_references(line)}
            names |= {i for i in REQUIREMENT_ID.findall(line) if i.startswith("REQ-")}
            proof = line[marker.end() :].rsplit("→", 1)[-1].strip()
            rest = REQUIREMENT_ID.sub("", TEST_REFERENCE.sub("", proof))
            only = not JOINERS.sub("", rest)
            found.append(
                Row(
                    first + offset,
                    marker[1].lower() == "x",
                    frozenset(names),
                    proof,
                    only,
                )
            )
    return found


def progress_check(root: Path, point: str | None, invalid: frozenset[Path]) -> None:
    """Check changed parents and the parents of changed steps, including tick-only edits."""
    from gate_config import changed_files
    from plan_parent import PlanFaults, fault_entries
    from plans import plan_files, plan_status

    changed = changed_files(root, point or "HEAD") or set()
    parents: dict[Path, str] = {}
    for path in plan_files(root):
        name = path.relative_to(root).as_posix()
        if name not in changed or path in invalid:
            continue
        if (status := plan_status(read_plan(path))) is None:
            continue
        above = parent_name(path)
        if above is None and status == "Ready":
            parents[path] = name
        elif above and (parent := find_plan(root, above)) and parent not in invalid:
            parents[parent] = above
    parents.update(_former_parents(root, point or "HEAD", changed, invalid))
    faults = []
    for parent, name in parents.items():
        try:
            progress_problem(root, name, parent, invalid)
        except ValueError as error:
            faults.extend(fault_entries(error))
    if faults:
        raise PlanFaults(faults)


def _former_parents(
    root: Path, point: str, changed: set[str], invalid: frozenset[Path]
) -> dict[Path, str]:
    """The parents that a changed or deleted plan named at `point`, so a step that leaves its parent cannot hide the parent's proven rows."""
    from plans import held_text, is_plan_path

    found: dict[Path, str] = {}
    for name in changed:
        if not is_plan_path(Path(name)):
            continue
        try:
            if (before := held_text(root, point, name)) is None:
                continue
            above = parent_name(root / name, before)
        except ValueError:
            continue
        if above and (parent := find_plan(root, above)) and parent not in invalid:
            found[parent] = above
    return found


def progress_problem(
    root: Path, name: str, parent: Path, invalid: frozenset[Path] = frozenset()
) -> None:
    """A Ready parent ticks each row that Complete steps prove, in the change that completes the step."""
    from plans import header_status

    if header_status(text := read_plan(parent)) != "Ready":
        return
    if lines := [
        str(row.line)
        for row in _proven_rows(text, _proofs(root, parent, invalid))
        if not row.ticked
    ]:
        raise ValueError(
            f"Parent {name} line {', '.join(lines)}: rows proven by Complete steps; "
            "tick them in the change that completes the step"
        )


def _proofs(
    root: Path, parent: Path, invalid: frozenset[Path] = frozenset()
) -> tuple[set[str], set[str]]:
    """The test and requirement names, and the proofs, of the rows of the parent's Complete steps."""
    from plans import header_status

    proven: set[str] = set()
    proofs: set[str] = set()
    for step in steps(root, parent, invalid):
        if header_status(text := read_plan(step)) == "Complete":
            for row in _rows(text):
                proven |= row.names
                proofs.add(row.proof)
    return proven, proofs


def _proven_rows(text: str, found: tuple[set[str], set[str]]) -> list[Row]:
    """The rows that the steps prove: the steps name every test and requirement of the row, and the row asks for nothing else or a step row gives the same proof."""
    proven, proofs = found
    return [
        row
        for row in _rows(text)
        if row.names and row.names <= proven and (row.only_names or row.proof in proofs)
    ]


def _ticked(text: str, found: tuple[set[str], set[str]]) -> str:
    from plans import CHECKBOX_LABEL

    lines = text.split("\n")
    for row in _proven_rows(text, found):
        if marker := CHECKBOX_LABEL.match(line := lines[row.line - 1]):
            lines[row.line - 1] = f"{line[: marker.start(1)]}x{line[marker.end(1) :]}"
    return "\n".join(lines)


def required_ticks_only(root: Path, base: str | None, parents: set[str]) -> set[str]:
    """The Ready parents whose change only ticks rows that their Complete steps prove: the tick rule asks for that edit, so the plan rules judge them as unchanged. The text at the base and at the branch point must match once those rows are ticked on both sides; when both hold the current text, the run's real base is neither, so the parent counts as changed."""
    from plans import default_branch_point, header_status, held_text

    references = [r for r in (base or "HEAD", default_branch_point(root)) if r]
    found: set[str] = set()
    for name in parents:
        current = read_plan(root / name)
        if PARENT_LINE.search(current.split("\n## ", 1)[0]):
            continue
        if header_status(current) != "Ready":
            continue
        proofs = _proofs(root, root / name)
        if not any(row.ticked for row in _proven_rows(current, proofs)):
            continue
        befores = [held_text(root, reference, name) for reference in references]
        if all(before == current for before in befores):
            continue
        after = _ticked(current, proofs)
        if all(
            before is not None and _ticked(before, proofs) == after
            for before in befores
        ):
            found.add(name)
    return found
