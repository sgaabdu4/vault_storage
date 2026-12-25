"""Images whose measure record at the head holds findings: code fails them, so the reviewer never gets them."""

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import cast

from look_pictures import RunEntry

NOT_READ = "not read: an image has measure findings at the head; fix them, capture again and run look"
DRIFT_FIX = "; fix the screens and capture them again"
NO_BASE_PAIR = (
    "a base capture of one of these pages is missing, and look knows no exact step to take it; "
    "with clean base captures of both pages, a difference that both had there fails nothing"
)


def old_findings(
    root: Path, head: str, point: str, images: list[Path], digests: list[str]
) -> tuple[set[str], set[str], dict[str, str]]:
    """The digests whose measure record at the head holds findings that a clean capture at the branch point or before it records too, so the findings are old and fail nothing: a capture with the same bytes (see `look_ends.untouched`), or the base capture of the same screen (see `ui_regress.old_finder`). Second, the digests of the first kind: the change did not draw them. Third, for each other digest, the reason and recovery that `old_finder` gives. A finding that capture did not record is new, and its image fails. One line for each old image. A head with no branch point has none."""
    from look_ends import untouched
    from ui_proof import browser_record_files, measure_found

    if not point:
        return set(), set(), {}
    flagged: dict[str, list[dict[str, object]]] = {}
    for _, record in measure_found(root, head, digests):
        if record.get("findings"):
            flagged.setdefault(str(record["sha256"]), []).append(record)
    if not flagged:
        return set(), set(), {}
    from ui_regress import old_finder

    captures = [record for _, record in browser_record_files(root)]
    new_findings = old_finder(root, root, lambda: point, head)
    same: set[str] = set()
    reasons: dict[str, str] = {}
    for digest, records in flagged.items():
        changed = [
            r
            for r in records
            if not untouched(digest, captures, r, (root, point, head))
        ]
        if not changed:
            same.add(digest)
        elif reason := next((why for r in changed if (why := new_findings(r))), None):
            reasons[digest] = reason
    old = set(flagged) - set(reasons)
    for image, digest in zip(images, digests, strict=True):
        if digest in old:
            why = (
                "a clean capture at the branch point has the same bytes and the same findings"
                if digest in same
                else "a Decision line of the plan answers them, or the base capture of the same screen records them, or, for a new page, of its shared header, nav or footer on another route"
            )
            print(
                f"Hard Eng: look: {image.name} has measure findings that are old: {why}. "
                "They fail nothing in this change."
            )
    return old, same, reasons


def new_drift(
    commits: tuple[Path, str, str],
    evidence: Path,
    records: Sequence[Mapping[str, object]],
    note: str = "",
) -> list[str]:
    """The drift lines of these records at the head without each old pair: in every slot where its two screens differ, each screen holds exactly the values of its base capture. `commits` are the root, the branch point and the head. `note` is one more line when a screen of a pair with a line has no base capture."""
    from ui_drift import Slots, drift_problem, measured_parts, slot_values
    from ui_proof import _stem
    from ui_regress import _base_record, clean_records

    items = clean_records(evidence)
    bases = {
        str(record["image"]): _base_record(
            commits, _stem(record), record, items, require_ancestor=True
        )
        for record in records
    }

    unproven: set[str] = set()

    def old(
        key: object, pair: Mapping[str, Slots], drifted: set[tuple[str, int]]
    ) -> bool:
        unproven.update(image for image in pair if not bases[image])
        for image, now in pair.items():
            parts = measured_parts(bases[image] or {})
            before = slot_values([p for p in parts if p.get("key") == key])
            if any(before.get(slot) != now[slot] for slot in drifted):
                return False
        return True

    lines = drift_problem(records, old)
    return [*lines, note] if note and unproven else lines


def drift_lines(
    root: Path, head: str, same: Collection[str] = (), point: str = ""
) -> list[str]:
    """Each part that two captured pages of the head draw differently, found one time for each look run, before the review or after it. A page in `same`, with the bytes of a clean base capture, is left out: drift among pages the change did not draw is old, and a page that the change drew still counts against the others, except where both pages keep the values of their base captures at `point` (`new_drift`)."""
    from project_files import keep
    from ui_drift import current_records, drift_problem

    def found() -> list[str]:
        records = [
            record
            for record in current_records(root, head, root)
            if str(record["sha256"]) not in same
        ]
        lines = drift_problem(records)
        if lines and point:
            return new_drift((root, point, head), root, records, NO_BASE_PAIR)
        return lines

    return keep("run", ("drift", str(root), head, point, *sorted(same)), found)


def drift_fail(lines: Sequence[str]) -> str:
    """The Fail text that a record stores for these drift lines."""
    return "; ".join(lines) + DRIFT_FIX


def drift_moved(
    root: Path, head: str, rules: Sequence[object], same: Collection[str], point: str
) -> bool:
    """Whether a stored drift Fail differs from the drift Fail of this run; the drift lines of this run are worked out only when a stored line is a drift Fail. A saved `clean` record holds none, so `look` uses it again also when base captures change after it was saved: the UI proof and `ship ready` compare the pages again on each run, and refuse a difference that the base captures do not show."""
    stored = [line for line in map(str, rules) if line.endswith(DRIFT_FIX)]
    if not stored:
        return False
    now = f" — measured: {drift_fail(drift_lines(root, head, same, point))}"
    return not all(line.endswith(now) for line in stored)


def measured_fails(
    root: Path,
    head: str,
    digests: list[str],
    old: set[str],
    same: set[str],
    point: str = "",
) -> set[str]:
    """The digests whose measure record at the head holds findings that are not old (`old_findings`); every digest when no record holds one and two captured pages draw one part differently, since code fails that run whatever the reviewer says. The pages in `same` leave that drift check, and an old pair at `point` fails nothing."""
    from ui_proof import measure_found

    found = measure_found(root, head, digests)
    failing = {str(record["sha256"]) for _, record in found if record.get("findings")}
    if found and not failing - old and (clash := drift_lines(root, head, same, point)):
        print("\n".join(f"Hard Eng: look: {line}" for line in clash))
        return set(digests)
    return failing - old


def refused_places(
    root: Path,
    head: str,
    run: list[RunEntry],
    places: list[int],
    old: set[str],
    same: set[str],
    point: str = "",
) -> set[int]:
    """The places among these whose picture code fails (see `measured_fails`). An entry with a capture record of its own is judged by that record, not by the findings of an equal picture."""
    from ui_proof import measure_found

    fails = measured_fails(
        root, head, [run[n].digest for n in places], old, same, point
    )
    found: dict[tuple[str, str], bool] = {}
    for _, record in measure_found(root, head, sorted(fails)):
        own = str(record["image"]), str(record["sha256"])
        found[own] = found.get(own, False) or bool(record.get("findings"))
    flagged = {digest for (_, digest), faulty in found.items() if faulty} - old
    return {
        n
        for n in places
        if run[n].digest in fails
        and (run[n].digest not in flagged or found.get(run[n][:2], True))
    }


def with_skipped(
    fresh: dict[str, object] | None,
    run: list[RunEntry],
    places: list[int],
    skipped: set[int],
    judged: list[str],
    reasons: Mapping[str, str],
) -> dict[str, object] | None:
    """The review record with an unread entry, in image order, for each skipped place; `places` are those that no earlier read holds back. With no review, a code record whose judged rules were not read."""
    if not skipped:
        return fresh
    for n in sorted(skipped):
        said = f"Hard Eng: look: {run[n].file} has measure findings, so the reviewer did not get it"
        reason = reasons.get(run[n].digest, "")
        print(
            f"{said}: {reason[:1].upper()}{reason[1:].rstrip('.')}."
            if reason
            else f"{said}; fix them, capture again and run look for its clean read."
        )
    record = fresh or {
        "reviewer": "code",
        "fresh_same_agent": False,
        "images": [],
        "outcome": "findings",
        "rules": [f"{name}: N/A — {NOT_READ}" for name in judged],
    }
    reviewed = iter(cast(list[dict[str, object]], record["images"]))
    record["images"] = [
        {
            "name": "",
            "file": run[n].file,
            "sha256": run[n].digest,
            "read": False,
            "read_at": "",
            "inputs": run[n].key,
            "skipped": "measure findings",
        }
        if n in skipped
        else next(reviewed)
        for n in places
    ]
    return record
