"""The clean reads of each look image: every run that sends an image to the reviewer and finds no counted Fail on it adds one commit id to the `passes` of its entry. Ship ready needs one read that counts at the current content of each image, and `look` holds an image back only when it has one."""

import json
import os
from collections.abc import Collection
from itertools import count
from pathlib import Path
from typing import cast

from look_answer import VERDICT_OUTCOMES, part_item
from look_pictures import (
    Pictures,
    Read,
    RunEntry,
    carried,
    read_name,
    renamed_entry,
    same_picture,
)
from look_records import (
    _carried_heads,
    _LegacyIndex,
    _same,
    branch_records,
    failing_names,
    plan_options,
    renamed_problem,
)

type Record = dict[str, object]
type Held = dict[int, Read]

NEEDED = 1
VERDICTS = ("clean", "findings")


def branch_point(root: Path, head: str) -> str:
    """The commit where the branch left the base of the shipping policy, as `ui_proof.merge_base` finds it for ship ready; empty when the project has no policy, the base is unknown, or the head is on the base itself, so that every read in its history counts."""
    from ui_proof import merge_base

    base = policy_base(root)
    point = merge_base(root, base, head=head) if base else ""
    return "" if point == head else point


def policy_base(root: Path) -> str:
    """The base branch of the shipping policy, read one time for each run; empty with no policy."""
    from project_files import keep

    return keep("run", ("policy base", str(root)), lambda: _read_base(root))


def _read_base(root: Path) -> str:
    from shipping import ShippingError, load_policy

    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return ""
    return policy["base"] if policy else ""


def base_point(root: Path, head: str, point: str, plan: str) -> str:
    """The point that the untouched checks judge from: the branch point, or on a commit of the base itself the point of the pull request of this plan (see `merged_point`)."""
    return point or (merged_point(root, head, plan) if plan else "")


def merged_point(root: Path, head: str, plan: str) -> str:
    """On a commit of the base's first-parent line, the point of the pull request whose look records name this plan, as delivered judges it: the first parent of the merge commit whose second parent is a head of those records, or where such a head left the base when a commit after it on the line has its tree (a rebase merge). Empty when the head is off that line, no head fits, or the heads give different points; a fast-forward merge leaves no trace of the old base tip, so it has none."""
    from challenge import git_text
    from challenge_tree import trees_of
    from look_records import _record_paths
    from project_files import json_record

    base = policy_base(root)
    heads = {
        path.stem.rpartition("-")[0]
        for path in _record_paths(root)
        if (record := json_record(path)) and record.get("plan") == plan
    } - {head}
    if not base or not heads or not on_base_line(root, head, base):
        return ""
    points: set[str] = set()
    for merged, tree in trees_of(root, heads).items():
        fork = git_text(root, "merge-base", merged, head)
        rows = [
            row.split()
            for row in git_text(
                root, "rev-list", "--first-parent", "--parents", f"{fork}..{head}"
            ).splitlines()
        ]
        if fork == merged:
            points |= {row[1] for row in rows if row[2:3] == [merged]}
        elif tree in trees_of(root, (row[0] for row in rows)).values():
            points.add(fork)
    return points.pop() if len(points) == 1 else ""


def on_base_line(root: Path, head: str, base: str) -> bool:
    """Whether `head` is a commit of the first-parent line of the remote base."""
    import subprocess

    tip = f"refs/remotes/origin/{base}"
    span = f"{head}..{tip}"
    done = subprocess.run(
        ["git", "rev-list", "--first-parent", "--parents", span],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return False
    rows = done.stdout.split("\n")
    last = [row for row in rows if row][-1:]
    if last:
        return last[0].split()[1:2] == [head]
    from challenge import git_text

    return git_text(root, "rev-parse", tip) == head


def counted(root: Path, head: str, point: str, passes: list[str]) -> int:
    """How many of these passes are reads on this branch: a commit of the branch of `head` (see `of_branch`) that is not `point` or before it."""
    wanted = set(passes)
    if wanted <= {head}:
        return len(passes)
    from look_branch import branch_commits, held_by

    held = branch_commits(root, wanted, head, point)
    before = held_by(root, held, point) if point else set()
    return sum(commit in held and commit not in before for commit in passes)


def entry_passes(record: dict[str, object], item: dict[str, object]) -> list[str]:
    """The passes of an image entry. A record from before this field holds one pass, the head of its run, when the entry was read by that run and no Fail names the image; none when the record holds a disproved dispute, since a disproved Fail does not make its read clean."""
    stored = item.get("passes")
    if isinstance(stored, list):
        return [commit for commit in stored if isinstance(commit, str)]
    owner = record.get("carried_from") or record.get("head")
    disputed = any(
        entry.get("verdict") == "disproved"
        for entry in cast(list[dict[str, object]], record.get("disputes", []))
    )
    if item.get("read") is not True or "carried_from" in item or not owner or disputed:
        return []
    outcome = record.get("outcome")
    if outcome == "clean":
        return [str(owner)]
    failing = failing_names(record) if outcome == "findings" else None
    return (
        [str(owner)] if failing is not None and item.get("name") not in failing else []
    )


def _verdicts(root: Path, head: str) -> list[dict[str, object]]:
    """The clean and findings records of this branch, newest first."""
    return [record for _, record in branch_records(root, head, (*VERDICTS, "partial"))]


def _speaks(run: list[RunEntry], place: int, record: Record) -> list[Record]:
    """The entries of a record that can be the read of this entry of the run: those with its bytes under its own file name, or else under a name that no other equal entry of the run has, as after a rename."""
    own = run[place]
    equal = [item for item in _images(record) if item.get("sha256") == own.digest]
    others = {entry.file for entry in run if entry.digest == own.digest} - {own.file}
    return [item for item in equal if item.get("file") == own.file] or [
        item for item in equal if item.get("file") not in others
    ]


def speaking(
    run: list[RunEntry], place: int, records: list[Record], head: str
) -> tuple[Record, list[Record]] | None:
    """The newest record that decides this entry of the run, and its entries that speak for it under the key of the run. None when a run of this head read the entry under another key, since its capture record changed. An entry that no record can hold (see `_speaks`) is a new copy: then each entry with its bytes and key speaks."""
    known = False
    for record in records:
        found = _speaks(run, place, record)
        known = known or bool(found)
        if same := [i for i in found if _same(i.get("inputs"), run[place].key)]:
            return record, same
        if record.get("head") == head and any(
            item.get("read") is True and not carried(item) for item in found
        ):
            return None
    for record in [] if known else records:
        if same := [
            item
            for item in _images(record)
            if item.get("sha256") == run[place].digest
            and _same(item.get("inputs"), run[place].key)
        ]:
            return record, same
    return None


def _own(run: list[RunEntry], place: int, found: list[Record]) -> Record:
    """The entry whose state this entry of the run takes: the first equal entry of the run takes the first one, the second the second."""
    return found[min(run[:place].count(run[place]), len(found) - 1)]


def _images(record: Record) -> list[Record]:
    return cast(list[Record], record.get("images", []))


def _run_of(record: Record) -> list[RunEntry]:
    """The entries of a record as the pictures of a run."""
    return [
        RunEntry(str(i.get("file")), str(i.get("sha256")), str(i.get("inputs")))
        for i in _images(record)
    ]


def _earlier(
    run: list[RunEntry], place: int, records: list[Record], head: str
) -> list[str]:
    """The passes of the read that decides this entry of the run (see `speaking`)."""
    found = speaking(run, place, records, head)
    return entry_passes(found[0], _own(run, place, found[1])) if found else []


def entry_disputes(record: Record, item: Record) -> list[Record]:
    """The disputes of a record that clear an item on this entry. A carried dispute names the places of its pictures in the record. Any other names the frames of its own review, so in a record with a review of its own it does not speak for a carried entry, whose frame name is from another run."""
    disputes = cast(list[Record], record.get("disputes") or [])
    if not disputes:
        return []
    from look_dispute import explaining

    images = _images(record)
    place = next(n for n, entry in enumerate(images, 1) if entry is item)
    named = [
        entry for entry in disputes if place in cast(list[int], entry.get("places", []))
    ]
    if carried(item) and not all(map(carried, images)):
        return named
    framed = [entry for entry in disputes if "places" not in entry]
    digest = str(item.get("sha256"))
    return [*named, *explaining({"images": [item], "disputes": framed}, {digest})]


def dispute_holds(root: Path, head: str, record: Record, dispute: Record) -> bool:
    """The one answer to whether a dispute of this record still holds at `head`: `look_dispute.cites_hold`, asked with the Decision lines stored on the dispute, or those of the record when it stores none."""
    from look_dispute import cites_hold

    decisions = dispute.get("decisions", record.get("decisions", []))
    return cites_hold(root, head, {"disputes": [dispute], "decisions": decisions})


def disputes_hold(root: Path, head: str, record: Record, item: Record) -> bool:
    """Whether each dispute that clears an item on this entry still holds at `head` (see `dispute_holds`)."""
    return all(
        dispute_holds(root, head, record, dispute)
        for dispute in entry_disputes(record, item)
    )


def carried_disputes(held: Held) -> list[Record]:
    """The disputes that clear an item on these reads, as the record of the run carries them: with the places of the pictures in it, the head of the dispute and the Decision lines of its record, since the frame names mean nothing there."""
    found: dict[int, tuple[Record, Record, list[int]]] = {}
    for place, (record, item) in held.items():
        for entry in entry_disputes(record, item):
            found.setdefault(id(entry), (record, entry, []))[2].append(place + 1)
    return [
        {
            "carried_from": record.get("head"),
            "decisions": record.get("decisions", []),
            **entry,
            "places": places,
        }
        for record, entry, places in found.values()
    ]


def _clears(dispute: Record, rule: str, element: str) -> bool:
    """Whether a dispute cleared this element under this rule."""
    from look_ends import folded

    texts = [*cast(list[str], dispute.get("items", [])), str(dispute.get("item"))]
    return (
        dispute.get("verdict") in ("disproved", "decision")
        and rule in cast(list[str], dispute.get("rules", []))
        and any(
            (shown := part_item(text)[1]) and folded(shown.element) == element
            for text in texts
        )
    )


def _repeated(record: Record) -> dict[str, list[tuple[str, str]]]:
    """The items, (rule, folded element) each, that this run did not count because they are new in a later read, by the frame of their picture."""
    from look_ends import DELTA, NEW, folded

    found: dict[str, list[tuple[str, str]]] = {}
    for entry in cast(list[dict[str, str]], record.get("not_counted", [])):
        shown = part_item(entry["item"])[1]
        if shown and entry["reason"] in (NEW, DELTA):
            point = (entry["rule"], folded(shown.element))
            found.setdefault(shown.frame, []).append(point)
    return found


def repeated_disputes(
    root: Path, record: Record, records: list[Record], held: Held
) -> list[Record]:
    """The disputes that a read of this run rests on: the reviewer repeated an item that an earlier dispute cleared on the same picture, and code did not count it because the dispute took it off the earlier points. Each such entry keeps the newest of these disputes with its cites, also when it does not hold any more, so it covers no later head then."""
    repeated = _repeated(record)
    if not repeated:
        return []
    known = Pictures.read(root)
    judged = list(zip(records, known.held(records), strict=True))
    found: list[Record] = []
    for place, item in enumerate(_images(record)):
        points = repeated.get(f"image-{place + 1}.png", []) if place not in held else []
        file, route = known.entry(item)
        names = {file, str(item.get("was") or file)}
        earlier = (
            entry
            for source, entries in judged
            for other, picture in entries
            if points and any(same_picture(picture, (name, route)) for name in names)
            for entry in reversed(carried_disputes({place: (source, other)}))
        )
        disputes = list(earlier)
        for rule, element in points:
            newest = next((e for e in disputes if _clears(e, rule, element)), None)
            if newest and newest not in found:
                found.append(newest)
    return found


def _failing(record: dict[str, object]) -> set[str] | None:
    """The names of the entries that a Fail names in a findings record, none in any other record, and None when the Fails name no image."""
    return failing_names(record) if record.get("outcome") == "findings" else set()


def rewritten(root: Path, head: str, passes: list[str]) -> bool:
    """Whether the newest read, the last pass, is an earlier head of this branch that a history rewrite left out of `head`: only the branch's reflog holds it, so a carry adds its own head to keep the read on another branch with the same tree. A newest read that `head` holds already travels with it, and a stamp would move it past a later branch point."""
    from look_branch import branch_heads, held_by

    newest = passes[-1] if passes else head
    return (
        newest != head
        and newest in branch_heads(root, head)
        and not held_by(root, [newest], head)
    )


def with_passes(root: Path, record: dict[str, object], head: str, held: Held) -> None:
    """Set the passes of each image entry of a record that this run writes, and the disputes that the entries rest on. `held` has the read of each place that the run did not send: that entry keeps the passes and disputes that it had there."""
    records = _verdicts(root, head)
    failing = _failing(record)
    images = _images(record)
    run = _run_of(record)
    for place, item in enumerate(images):
        if place in held:
            kept = entry_passes(*held[place])
            item["passes"] = [*kept, head] if rewritten(root, head, kept) else kept
            continue
        passes: list[str] = _earlier(run, place, records, head)
        if item.get("read") is True and (
            record.get("outcome") in VERDICTS
            or item.get("name") in cast(list[str], record.get("kept", []))
        ):
            failed = failing is None or item.get("name") in failing
            passes = [] if failed else [*passes, head]
        item["passes"] = passes
    if disputes := [
        *carried_disputes(held),
        *repeated_disputes(root, record, records, held),
    ]:
        record["disputes"] = disputes


def with_cleared(record: dict[str, object], head: str, frames: set[str]) -> None:
    """After a dispute by a Decision line, give the pass of this head to each image of these frames that its own run read and that no counted Fail names any more."""
    failing = _failing(record)
    for item in cast(list[dict[str, object]], record["images"]):
        passes = cast(list[str], item.get("passes", []))
        if (
            item.get("name") in frames
            and item.get("read") is True
            and "carried_from" not in item
            and failing is not None
            and item.get("name") not in failing
            and head not in passes
        ):
            item["passes"] = [*passes, head]


def finished(record: Record, item: Record) -> bool:
    """Whether the run of this record judged the entry: an unfinished run only the pictures that it kept, any other run each one."""
    kept = cast(list[str], record.get("kept") or [])
    return not kept or (item.get("name") in kept and not carried(item))


def covers(root: Path, head: str, point: str, record: Record, item: Record) -> bool:
    """Whether this entry lets `look` hold its picture back: its run judged and read it, no Fail names it, it has the passes, and it rests on no dispute that stopped to hold."""
    failing = _failing(record)
    return (
        finished(record, item)
        and item.get("read") is True
        and failing is not None
        and (carried(item) or item.get("name") not in failing)
        and counted(root, head, point, entry_passes(record, item)) >= NEEDED
        and disputes_hold(root, head, record, item)
    )


def _own_read(source: Record, item: Record, head: str, file: str) -> bool:
    """Whether a finished run at this head read the picture of this entry under this file name; only then a held entry stays a read of this head."""
    return (
        source.get("head") == head
        and source.get("outcome") in VERDICTS
        and item.get("read") is True
        and not carried(item)
        and read_name(item) == file
    )


def combined(
    images: list[Path],
    held: Held,
    base: Record,
    fresh: Record | None,
    root: Path | None = None,
    head: str = "",
) -> Record:
    """One record for all images: each held place keeps its earlier entry, the others come from the new review. With no review, `base` gives the verdict. A held entry is marked as carried from the head of its record, but not when `_own_read` holds: then it stays a read of this head, under a frame name that no other entry has. Each entry has the file name of its picture in this run, since a later head finds the capture record by that name."""
    record = dict(fresh if fresh is not None else base)
    index = _LegacyIndex()
    reviewed = _images(fresh) if fresh is not None else []
    names = {item.get("name") for item in reviewed}
    free = (name for n in count(1) if (name := f"image-{n}.png") not in names)
    rest = iter(reviewed)
    entries: list[Record] = []
    for place, image in enumerate(images):
        source, item = held[place] if place in held else ({}, next(rest))
        entry = {**item, "file": image.name}
        if place in held:
            if read_name(item) != image.name:
                entry.pop("was", None)
            if _own_read(source, item, head, image.name):
                entry["name"] = next(free)
            else:
                entry["carried_from"] = source.get("head") or item.get("carried_from")
                entry["carried_heads"] = _carried_heads(item, source, root, index)
        entries.append(entry)
    record["images"] = entries
    if held or any("skipped" in entry for entry in entries):
        _with_uncounted(record, held)
    if fresh is None:
        for key in ("plan", "plan_sha256", "disputes", "carried_from"):
            record.pop(key, None)
    return record


def _with_uncounted(record: Record, held: Held) -> None:
    """Keep the items that did not count of each entry, from its own record and with its place in this one. `look_ends.carry_uncounted` matches by digest, so each call gets the place of an entry as its digest."""
    from look_ends import carry_uncounted

    images = _images(record)
    new = [
        {"sha256": "", "name": "" if place in held else entry.get("name")}
        for place, entry in enumerate(images)
    ]
    part: Record = {"images": new, "not_counted": record.pop("not_counted", [])}
    carry_uncounted(part, {}, set())
    moved = cast(list[dict[str, str]], part.get("not_counted", []))
    for source in _sources(held):
        old = _images(source)
        tags = {id(item): str(n) for n, item in enumerate(old)}
        part = {
            "images": [
                {
                    "sha256": tags.get(id(held[n][1]), "") if n in held else "",
                    "name": "",
                }
                for n in range(len(images))
            ]
        }
        view: Record = {
            "images": [{"sha256": tag} for tag in tags.values()],
            "not_counted": source.get("not_counted", []),
        }
        carry_uncounted(part, view, set(tags.values()))
        moved += cast(list[dict[str, str]], part.get("not_counted", []))
    if moved:
        moved.sort(key=lambda entry: int(entry["item"].partition(".")[0][6:]))
        record["not_counted"] = moved


def _sources(held: Held) -> list[Record]:
    """Each record that holds a picture of the run back, once."""
    return list({id(record): record for record, _ in held.values()}.values())


def kept_verdict(
    root: Path,
    head: str,
    run: list[RunEntry],
    old: set[str],
    same: Collection[str] = (),
    point: str = "",
) -> dict[str, object] | None:
    """The first clean or findings record of this head for these images, when each of its images has the key of this run; a run that ended `not done` never holds a head, and neither does one that skipped an image whose findings are now old (`look_skipped.old_findings`) or one whose drift Fail is not the present one (`look_skipped.drift_moved`). A findings record stays also when equal pictures took each other's captures, since a rerun cannot pick another result."""
    from look import record_path

    path = record_path(root, head, [entry.digest for entry in run])
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict) or record.get("outcome") not in VERDICT_OUTCOMES:
        return None
    entries = record.get("images")
    if not isinstance(entries, list) or any(
        not isinstance(item, dict)
        or (item.get("skipped") and item.get("sha256") in old)
        for item in entries
    ):
        return None
    saved = sorted((str(i.get("sha256")), str(i.get("inputs"))) for i in entries)
    kept = saved == sorted((entry.digest, entry.key) for entry in run) and (
        record["outcome"] == "findings"
        or all(speaking(run, place, [record], head) for place in range(len(run)))
    )
    if not kept:
        return None
    from look_skipped import drift_moved

    rules = cast(list[object], record.get("rules") or [])
    return None if drift_moved(root, head, rules, same, point) else record


def same_names(record: Record, run: list[RunEntry]) -> bool:
    """The one answer to whether the stored file names of a record are the picture names of this run; only then a run may leave the record as it is."""
    return sorted(e.file for e in _run_of(record)) == sorted(e.file for e in run)


def _stored_places(record: Record, run: list[RunEntry]) -> list[int]:
    """For each picture of the run, the place of its entry in a record of the same bytes and keys: the entry with its own name, else one whose name no picture of the run has."""
    stored = _run_of(record)
    left = list(range(len(stored)))
    found: dict[int, int] = {}
    for skip in (0, 1):
        for place, entry in enumerate(run):
            same = (n for n in left if stored[n][skip:] == entry[skip:])
            if place not in found and (n := next(same, None)) is not None:
                found[place] = n
                left.remove(n)
    return [found[place] for place in range(len(run))]


def with_run_names(
    root: Path, head: str, kept: Record | None, run: list[RunEntry]
) -> Record | None:
    """The kept verdict of this head, saved with the pictures of this run when their names are not the stored ones (see `same_names`), before the run can end on that verdict or ask the reviewer: a later head finds the capture record of each picture by its stored name. The verdict, the reads and the time of the file stay, and no reviewer is asked."""
    if not kept or same_names(kept, run):
        return kept
    from look import record_path

    places = _stored_places(kept, run)
    images = [_images(kept)[n] for n in places]
    record: Record = {
        **kept,
        "images": [
            item if item.get("file") == entry.file else renamed_entry(item, entry.file)
            for item, entry in zip(images, run, strict=True)
        ],
    }
    if places != sorted(places):
        _with_uncounted(record, {n: (kept, item) for n, item in enumerate(images)})
        record["disputes"] = [
            {**each, "places": sorted(places.index(n - 1) + 1 for n in stated)}
            if (stated := cast(list[int], each.get("places", [])))
            else each
            for each in cast(list[Record], kept.get("disputes", []))
        ]
    path = record_path(root, head, [entry.digest for entry in run])
    times = path.stat()
    path.write_text(json.dumps(record, indent=2) + "\n")
    os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))
    return record


def held_from(
    root: Path,
    head: str,
    point: str,
    kept: Record | None,
    run: list[RunEntry],
    every: bool = False,
) -> tuple[Record, Held]:
    """The record that gives the verdict when no picture is left to read, and the read that holds back each place of the run. A kept verdict of this head decides alone. Else the deciding record of each entry holds it back (see `speaking`) when each entry that speaks for it covers (see `covers`), and nothing is held back when the run writes the record of this head for the same images again. The verdict comes from the clean record that covers the most pictures, the newest on a tie. Without a clean one nothing gives a verdict for the whole set: then a record that covers it alone holds nothing back, and of several only the one that covers the most. With `every` (`look --all`) nothing is held back."""
    if every:
        return {}, {}
    outcomes = (*VERDICTS, "partial")
    records = [kept] if kept else [r for _, r in branch_records(root, head, outcomes)]
    digests = sorted(entry.digest for entry in run)
    if not kept and any(
        record.get("head") == head
        and not record.get("kept")
        and sorted(str(item.get("sha256")) for item in _images(record)) == digests
        for record in records
    ):
        return {}, {}
    held: Held = {}
    for place in range(len(run)):
        found = speaking(run, place, records, head)
        if found and all(covers(root, head, point, found[0], i) for i in found[1]):
            held[place] = found[0], _own(run, place, found[1])
    if not held:
        return {}, {}
    used = [record for record in records if any(record is r for r, _ in held.values())]
    clean = [record for record in used if record.get("outcome") == "clean"]
    base = max(
        clean or used, key=lambda record: sum(record is r for r, _ in held.values())
    )
    if not clean and len(held) == len(run):
        only = {place: read for place, read in held.items() if read[0] is base}
        return ({}, {}) if len(used) == 1 else (base, only)
    return base, held


def sent_line(sent: int, total: int, held: int) -> str:
    """How many pictures of the run the reviewer gets, an earlier read holds back and code refused; the three counts add up to the pictures of the run."""
    refused = total - sent - held
    return (
        f"Hard Eng: look: sent {sent} of {total} pictures to the reviewer; held back {held}"
        + (f"; {refused} not sent because of measured findings" if refused else "")
    )


def announce_carry(held: Held, head: str, tree: str) -> None:
    """Name each earlier commit with the tree of this head whose record holds images back, once."""
    same = (r.get("head") for r in _sources(held) if r.get("tree") == tree)
    for source in dict.fromkeys(same):
        if source != head:
            print(
                f"Hard Eng: look: carried across an equal tree from {source}: the code is the same."
            )


def short_images(root: Path, head: str, point: str, record: dict[str, object]) -> int:
    """How many images of a record have no counted pass."""
    return sum(
        counted(root, head, point, cast(list[str], item.get("passes", []))) < NEEDED
        for item in cast(list[dict[str, object]], record["images"])
    )


def findings_rounds(root: Path, head: str, point: str) -> int:
    """How many commits of this branch have a look run that ended with findings."""
    from look_ends import heads_before
    from look_records import branch_records

    records = [record for _, record in branch_records(root, head, ("findings",))]
    owners = {str(record["head"]) for record in records}
    return len(owners - heads_before(root, head, point, records))


def read_notice(root: Path, head: str, point: str, record: dict[str, object]) -> None:
    """Print the step that gives a clean read when a clean record has images with no counted pass."""
    if short := short_images(root, head, point, record):
        total = len(cast(list[object], record["images"]))
        print(
            f"Hard Eng: look: {short} of {total} images have no clean read at their "
            "current content. Run `look` on the same images again."
        )


def clean_read_problem(
    root: Path,
    head: str,
    backing: dict[str, object],
    digests: list[str],
    point: str,
) -> str | None:
    """None when each entry of these After images has a counted pass in the record that backs the head: a clean read on this branch at its current content, by a look run after the branch left the base at `point`. A record that names a renamed picture backs nothing (see `renamed_problem`)."""
    if renamed := renamed_problem(root, backing):
        return f"Look review: {renamed}"
    wanted = set(digests)
    entries = {
        digest: [i for i in _images(backing) if i.get("sha256") == digest]
        for digest in wanted
    }

    def read(digest: str, start: str) -> bool:
        return bool(entries[digest]) and all(
            counted(root, head, start, entry_passes(backing, item)) >= NEEDED
            for item in entries[digest]
        )

    short = [digest for digest in wanted if not read(digest, point)]
    if not short:
        return None
    own = branch_point(root, head)
    again = " --all" if any(read(digest, own) for digest in short) else ""
    return (
        f"Look review: {len(short)} of {len(wanted)} After images lack a clean read on this branch; "
        f"run `python3 .hooks/hard-eng.py look{plan_options(backing)}{again} <After images>` again, "
        "paste its block into the PR body, then run ready again"
    )
