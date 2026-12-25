"""What `adopt` prints for the findings of a run that match no line of the debt record."""

from collections import Counter
from pathlib import Path

from debt import (
    REPORT_FINDINGS,
    UNREADABLE,
    Record,
    fingerprints,
    recordable,
    unjudged,
)
from gate_config import DEBT_FILE, Gate, Group


def held(
    old: dict[str, Counter[str]] | None, key: str, unread: bool
) -> dict[str, Counter[str]]:
    """The recorded lines of a gate that told nothing about them in this run; they stay as they are."""
    if old is None or key not in old or not unread:
        return {}
    return {key: Counter(dict(sorted(old[key].items())))}


def says_nothing(
    root: Path, group: Group, gate: Gate, found: Counter[str], output: str
) -> bool:
    """The failed gate said nothing about its findings: a run that was not judged, no line, an unreadable report, or no report file where they live. A gate that is never recorded has no lines to keep."""
    if not recordable(gate):
        return False
    report = gate.get("report", {})
    path = root / group["path"] / report.get("path", "")
    missing = report.get("type") in REPORT_FINDINGS and not path.is_file()
    return (
        missing
        or not found
        or UNREADABLE in found
        or unjudged(root, group, gate, output)
    )


def show_unrecorded(
    root: Path,
    run: tuple[list[Group], dict[str, str]],
    old: Record | None,
    new: Record,
    left_out: Counter[str],
    refused: list[str],
) -> None:
    """The whole output of each gate with a finding that its record lacks, one time, then each failed gate that said nothing about its findings."""
    from reports import print_findings

    groups, outputs = run
    gates = {
        f"{group['path']}/{gate['name']}": (group, gate)
        for group in groups
        for gate in group["checks"]
    }
    for key in filter(gates.get, +left_out):
        group, gate = gates[key]
        held = old.gates.get(key, Counter()).total() if old else 0
        found = new.gates.get(key, Counter()).total() + left_out[key]
        print(
            f"{key}: {DEBT_FILE} holds {held} of its findings and this run found {found}. The whole output of this run:"
        )
        print(outputs.get(key, "").strip("\n"))
        report = gate.get("report", {})
        directory = root / group["path"]
        path = directory / report.get("path", "")
        if path.is_file():
            print_findings(report.get("type", ""), gate, path, directory)
    for key in refused:
        output = outputs.get(key, "")
        found = fingerprints(root, *gates[key], output)
        if not says_nothing(root, *gates[key], found, output):
            continue
        print(
            f"Gate error: {key} failed and its findings could not be read in full, so its recorded lines stay. `check` fails until the gate can run; then run `adopt` again."
        )
