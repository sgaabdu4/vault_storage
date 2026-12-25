"""The look records that back a head: its own, the clean verdicts and the no-Fail images of findings records that carry from earlier heads one image at a time, and the owner-check line of each rule that the reviewer does not decide."""

import json
import os
import re
import subprocess
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from challenge import store
from decision_lines import for_route
from look_answer import (
    KIND_TAG,
    Item,
    fail_parts,
    part_item,
    with_opening,
    without_opening_quotes,
)
from look_facts import claimed_state, decided_by_code
from look_facts import verdict as code_verdict
from look_pictures import Pictures, carried, matched_name, with_bytes
from plans import split_rule_line, usability_rules
from project_files import json_record, keep, keeping

STORE = "look"
CODE_FIX = "Fix: bring each item to its measured limit"
CODE_STAMP = " — code:"
FRAME = re.compile(r"image-\d+\.png")


def _newest_paths(root: Path) -> list[Path]:
    return sorted(
        _record_paths(root), key=lambda path: path.stat().st_mtime_ns, reverse=True
    )


def _record_paths(root: Path) -> list[Path]:
    folder = store(root, "records", STORE).parent
    return sorted(folder.glob("*-*.json")) if folder.is_dir() else []


def record_heads(root: Path, digests: set[str]) -> set[str]:
    """The commits that hold a look record of an image with one of these digests."""
    heads: set[str] = set()
    for path in _record_paths(root):
        record = json_record(path)
        images = (
            cast(list[dict[str, object]], record.get("images", [])) if record else []
        )
        if any(item.get("sha256") in digests for item in images):
            heads.add(path.stem.rpartition("-")[0])
    return heads


def image_keys(
    root: Path | None,
    scope: str,
    design_digest: str,
    digests: list[str],
    unmeasured: bool,
    decisions: list[str] | None = None,
    files: list[str] | None = None,
    head: str = "",
) -> list[str]:
    """One key for each image, including its full measured values: a summary can stay the same when a value used to clear an old item changes. The key also holds its bytes, rings, capture notes, the judged rules, the design documents and the plan lines for its screen."""
    import look
    from look_answer import judged_lines
    from look_ends import decision_text

    known = Pictures.read(root)
    selected = known.files(root, head, digests, files or [""] * len(digests))
    rules = judged_lines(unmeasured)
    texts = [decision_text(entry) for entry in decisions or []]
    lines = scope.splitlines()
    return [
        look.sha256(
            json.dumps(
                [
                    rules,
                    design_digest,
                    for_route(texts, route, True),
                    for_route(lines, route, False),
                    digest,
                    inputs.rings,
                    inputs.values,
                ]
                + ([inputs.note] if inputs.note else [])
                + ([inputs.measurement_key] if inputs.measurement_key else []),
                sort_keys=True,
            ).encode()
        )
        for digest, file in zip(digests, selected, strict=True)
        for route in [known.scope_route(digest) if scope or decisions else ""]
        for inputs in [known.inputs(digest, file)]
    ]


def _same(recorded: object, wanted: object) -> bool:
    """A recorded field that is missing never equals anything, so an old-format record cannot match by lacking the field."""
    return recorded is not None and recorded == wanted


def carried_record(
    root: Path,
    head: str,
    record: dict[str, object],
    evidence: Path | None = None,
    design_rev: str = "",
) -> dict[str, object] | None:
    """A clean or findings record of another head, with its disputes, set to this head, when each dispute holds (see `look_passes.dispute_holds`) and each image has the same key now; a findings record also needs each image's captures to count at this head, since a dispute does not check them. The browser records come from `evidence`, the design documents from `design_rev` or the disk."""
    images = record.get("images")
    outcome = record.get("outcome")
    if (
        outcome not in ("clean", "findings")
        or not isinstance(images, list)
        or not all(isinstance(item, dict) and "inputs" in item for item in images)
    ):
        return None
    import look
    from look_dispute import carries
    from look_passes import dispute_holds

    disputes = cast(list[dict[str, object]], record.get("disputes", []))
    if not all(
        dispute_holds(root, head, record, dispute) for dispute in disputes
    ) or not carries(root, head, {**record, "disputes": []}):
        return None
    entries = look.listed_images(record)
    digests = [str(item["sha256"]) for item in entries]
    if outcome == "findings":
        known = Pictures.read(evidence or root)
        if any(
            known.by_digest.get(digest)
            and not known.current(root, head, str(item.get("file")), digest)
            for item, digest in zip(entries, digests, strict=True)
        ):
            return None
    plan = record.get("plan")
    try:
        rel, scope, digest = (
            look.plan_scope(root, Path(plan), head)
            if isinstance(plan, str) and plan
            else ("", "", "")
        )
        further = cast(list[str], record.get("plans", []))
        decisions = [
            entry
            for name in dict.fromkeys([rel, *further] if rel else [])
            for entry in look.plan_decisions(root, Path(name), head)
        ]
    except ValueError:
        return None
    try:
        look.design_text(root, design_rev)
    except look.DesignTooLarge:
        return None
    keys = image_keys(
        evidence or root,
        scope,
        look.design_hash(root, design_rev),
        digests,
        lacks_record(evidence or root, digests),
        decisions,
        [str(item.get("file")) for item in entries],
        head,
    )
    if keys != [item["inputs"] for item in entries]:
        return None
    carried = {**record, "carried_from": record.get("head"), "head": head}
    carried.pop("tree", None)
    if rel:
        carried["plan_sha256"] = digest
    if decisions:
        carried["decisions"] = decisions
    return carried


def branch_records(
    root: Path, head: str, outcomes: tuple[str, ...] = ("clean", "findings")
) -> Iterator[tuple[Path, dict[str, object]]]:
    """The record files, newest first, of a run on the branch of `head` that ended in one of these outcomes; a record that rests on a Decision line reused since its own head does not count (see `look_dispute.rests_on_reuse`)."""
    found = []
    for path in _newest_paths(root):
        record = json_record(path)
        owner = record.get("head") if record else None
        if (
            record is not None
            and (
                record.get("outcome") in outcomes
                or ("partial" in outcomes and record.get("kept"))
            )
            and isinstance(owner, str)
        ):
            found.append((path, record, owner))
    owners = {owner for _, _, owner in found}
    held, void = owners, set()
    if not owners <= {head}:
        from look_branch import branch_commits
        from look_dispute import reused_records

        held = branch_commits(root, owners, head)
        void = reused_records(root, head, found, held)
    for path, record, owner in found:
        if owner in held and path not in void:
            yield path, record


def _newest_earlier(
    root: Path, paths: list[Path], head: str, own_sets: set[str], reader: Path
) -> list[Path]:
    """For each image set that this head has no record for, the newest record file of an earlier head of its branch (see `of_branch`); `reader` is the checkout whose branch holds the reflog."""
    candidates = [
        (path, *path.stem.rpartition("-")[::2])
        for path in paths
        if path.stem.rpartition("-")[0] != head
        and path.stem.rpartition("-")[2] not in own_sets
    ]
    if not candidates:
        return []
    from look_branch import branch_heads, equal_tree, held_by

    owners = {owner for _, owner, _ in candidates}
    held = held_by(root, owners, head)
    if held != owners:
        from push_text import PUSH_REF

        held |= owners & branch_heads(reader, head, os.environ.get(PUSH_REF, ""))
        held |= equal_tree(root, owners - held, head)
    newest: dict[str, tuple[int, Path]] = {}
    for path, owner, image_set in candidates:
        if owner not in held:
            continue
        mtime = path.stat().st_mtime_ns
        if image_set not in newest or mtime > newest[image_set][0]:
            newest[image_set] = (mtime, path)
    return [path for _, path in newest.values()]


@keeping("records")
def record_files(
    root: Path,
    head: str,
    evidence: Path | None = None,
    design_rev: str = "",
    outcomes: tuple[str, ...] = ("clean",),
) -> list[tuple[Path, dict[str, object]]]:
    """The records that back this head: its own, and for each image set without one, the newest record of an earlier head whose images all have the same key, when it ended in one of these outcomes: clean for every check, findings only for `look --dispute`. Found once for each capture folder while a check keeps `records` open."""
    from ui_proof import KEPT_CAPTURES

    def find() -> list[tuple[Path, dict[str, object]]]:
        paths = _record_paths(evidence or root)
        found: list[tuple[Path, dict[str, object]]] = []
        for path in paths:
            if path.stem.rpartition("-")[0] == head and (
                (record := json_record(path)) is not None
            ):
                found.append((path, record))
        own_sets = {path.stem.rpartition("-")[2] for path, _ in found}
        for path in _newest_earlier(root, paths, head, own_sets, evidence or root):
            record = json_record(path)
            owned = bool(record) and record.get("head") == path.stem.rpartition("-")[0]
            carried = (
                carried_record(root, head, record, evidence, design_rev)
                if record and owned and record.get("outcome") in outcomes
                else None
            )
            if carried:
                found.append((path, carried))
        return found

    key = (str(root), head, str(evidence), design_rev, ",".join(outcomes))
    kept = keep("records", ("backing", *key, str(KEPT_CAPTURES.get())), find)
    return [(path, {**record}) for path, record in kept]


def records_for(root: Path, head: str) -> list[dict[str, object]]:
    return [record for _, record in record_files(root, head, design_rev=head)]


def failing_images(record: dict[str, object]) -> set[str] | None:
    """The digests of the entries that `failing_names` finds."""
    names = failing_names(record)
    entries = cast(list[dict[str, object]], record.get("images", []))
    return (
        None
        if names is None
        else {
            str(item["sha256"])
            for item in entries
            if not carried(item) and item.get("name") in names
        }
    )


def failing_names(record: dict[str, object]) -> set[str] | None:
    """The names of the entries that own a Fail item of the record: the image that each item names first, found through the entries of this record's own review. An owner-check line is left out, since code writes it again at each head. A piece with no image name (an opening sentence, or words after an item) belongs to the item before it. None when a Fail line names no image of that review at all, or an image that is not in it, or an entry that the reviewer got has no name, or the record holds no Fail line at all (a findings verdict with only Pass lines), so no image can be told apart."""
    entries = [
        item
        for item in cast(list[dict[str, object]], record.get("images", []))
        if "skipped" not in item
    ]
    if not all(item.get("name") and item.get("sha256") for item in entries):
        return None
    own = {str(item["name"]) for item in entries if not carried(item)}
    prefixes = owner_prefixes()
    lines = [
        *(
            line
            for line in cast(list[str], record.get("rules", []))
            if not split_rule_line(line)[2].startswith(prefixes)
        ),
        *cast(list[str], record.get("reviewer_fails", [])),
    ]
    failing: set[str] = set()
    if not any(
        split_rule_line(line)[1] == "Fail"
        for line in (*cast(list[str], record.get("rules", [])), *lines)
    ):
        return None
    for line in lines:
        if split_rule_line(line)[1] != "Fail":
            continue
        named = [
            found[0] for part in fail_parts(line)[0] if (found := FRAME.search(part))
        ]
        if not named or any(name not in own for name in named):
            return None
        failing.update(named)
    return failing


@dataclass
class _LegacyIndex:
    by_head: dict[str, list[Path]] | None = None
    records: dict[str, list[dict[str, object]]] = field(default_factory=dict)

    def for_origin(self, root: Path, origin: str) -> list[dict[str, object]]:
        if origin not in self.records:
            if self.by_head is None:
                grouped: dict[str, list[Path]] = {}
                for path in _record_paths(root):
                    grouped.setdefault(path.stem.rpartition("-")[0], []).append(path)
                self.by_head = grouped
            self.records[origin] = [
                record
                for path in self.by_head.get(origin, ())
                if (record := json_record(path)) is not None
                and record.get("head") == origin
            ]
        return self.records[origin]


def legacy_carried_heads(
    root: Path,
    pending: list[tuple[str, str, object]],
    index: _LegacyIndex | None = None,
) -> list[str]:
    """Earlier heads reachable via owned records matching exact `(sha256, read_at)`."""
    lookup = index if index is not None else _LegacyIndex()
    found: list[str] = []
    seen: set[tuple[str, str, object]] = set()
    while pending:
        hop = pending.pop()
        if hop in seen:
            continue
        seen.add(hop)
        origin, digest, read_at = hop
        for earlier in lookup.for_origin(root, origin):
            images = earlier.get("images")
            for item in images if isinstance(images, list) else ():
                if (
                    not isinstance(item, dict)
                    or item.get("sha256") != digest
                    or item.get("read_at") != read_at
                ):
                    continue
                if isinstance(heads := item.get("carried_heads"), list):
                    found.extend(v for v in heads if isinstance(v, str) and v)
                elif isinstance(parent := item.get("carried_from"), str) and parent:
                    found.append(parent)
                    pending.append((parent, digest, read_at))
    return list(dict.fromkeys(found))


def _carried_heads(
    item: dict[str, object],
    base: dict[str, object],
    root: Path | None = None,
    index: _LegacyIndex | None = None,
) -> list[str]:
    prior = item.get("carried_heads")
    legacy: list[str] = []
    if root is not None and not isinstance(prior, list):
        parent = item.get("carried_from")
        if isinstance(parent, str) and parent:
            legacy = legacy_carried_heads(
                root, [(parent, str(item["sha256"]), item.get("read_at"))], index
            )
    raw = (
        *legacy,
        *(prior if isinstance(prior, list) else ()),
        item.get("carried_from"),
        base.get("carried_from"),
        base.get("head"),
    )
    return list(dict.fromkeys(v for v in raw if isinstance(v, str) and v))


UNKNOWN_PICTURE = "an earlier picture"
UNKNOWN_FRAME = "image-0.png"


def earlier_findings(
    pairs: list[tuple[str, str, str]],
    judged: list[str],
    measured: dict[str, dict[str, object] | None],
    known: Pictures,
    *,
    records: list[dict[str, object]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The Fail lines of the newest clean or findings record on this branch for each picture (see `Pictures`): the (rule, text) items for the reviewer to recheck, and the (rule, item) Fails that code still finds in the record of this run. A measured item that code finds is decided by code now and is not listed; one that code cannot find stays on the list. A later clean record of a picture ends its list. Frame names in a line are set to the names of this run. No line claims that a finding is fixed. `pairs` holds (prompt name, file name, digest)."""
    prefixes = owner_prefixes()
    owned: dict[tuple[str, str], None] = {}
    current = {name: known.picture(file, digest) for name, file, digest in pairs}
    items: dict[str, tuple[str, list[str]]] = {}
    held = known.held(records)
    decider = {
        name: known.best_match(picture, held) for name, picture in current.items()
    }
    for index, record in enumerate(records):
        if record.get("outcome") != "findings":
            continue
        then = {
            str(item.get("name")): matched_name(picture, current)
            for item, picture in held[index]
            if not carried(item)
        }
        decided = {name for name, at in decider.items() if at and at[0] == index}
        names = [name for name in current if name in decided and name in then.values()]
        if not names:
            continue

        lines = [
            *cast(list[str], record.get("rules", [])),
            *cast(list[str], record.get("reviewer_fails", [])),
        ]
        for line in lines:
            label, verdict, text, _ = split_rule_line(line)
            live = _without_held(line, then, decided)
            if (
                verdict == "Fail"
                and split_rule_line(live)[1] == "Fail"
                and label in judged
                and not text.startswith(prefixes)
            ):
                shown, fails = earlier_split(
                    _marked(_reframed(live, _namer(then))), measured
                )
                owned.update({(label, fail): None for fail in fails})
                if tied := _tied(shown, names) if shown else []:
                    items.setdefault(shown, (label, []))[1].extend(
                        name for name in tied if name not in items[shown][1]
                    )
    return (
        [
            (label, f"{line} (frames: {', '.join(names)})")
            for line, (label, names) in items.items()
        ],
        list(owned),
    )


def _reframed(line: str, rename: Callable[[str], str]) -> str:
    """The Fail line with `rename` applied to the frame field of each item and to the frames in the opening words or a part that has no item; the element and the Fix part stay as they are."""
    text = split_rule_line(line)[2]
    pieces: list[str] = []
    cursor = 0
    for part in fail_parts(line)[0]:
        start = text.index(part, cursor)
        prose, item = part_item(part)
        pieces.append(text[cursor:start])
        pieces.append(FRAME.sub(lambda found: rename(found[0]), prose))
        if item:
            pieces.append(rename(item.frame) + part[len(prose) + len(item.frame) :])
        cursor = start + len(part)
    return line[: line.rindex(text)] + "".join(pieces) + text[cursor:]


def _tied(line: str, names: list[str]) -> list[str]:
    """The pictures of `names` that the parts of a Fail line name; a part that names no frame is for all of them. Empty when no part names a picture of this run, so no recheck is asked for a finding that the reviewer cannot tie to a screenshot."""
    named: set[str] = set()
    for part in fail_parts(line)[0]:
        frames = _frames_of(part)
        named.update(names if not frames else [f for f in frames if f in names])
    return [name for name in names if name in named]


def _marked(line: str) -> str:
    """The line with a note that the frame names in its Fix text are from the earlier run, since that text stays as written while the item's frame is renamed."""
    if not FRAME.search(fail_parts(line)[1]):
        return line
    return f"{line} (frame names in this Fix are from the earlier run)"


def _namer(then: dict[str, str]) -> Callable[[str], str]:
    return lambda frame: then.get(frame) or UNKNOWN_FRAME


def shown_line(text: str) -> str:
    """The earlier Fail text as the reviewer reads it: a frame that no picture of this run has is `an earlier picture`, and the opening words hold no quote (see `without_opening_quotes`)."""
    return _reframed(
        without_opening_quotes(text),
        lambda frame: UNKNOWN_PICTURE if frame == UNKNOWN_FRAME else frame,
    )


def _frames_of(part: str) -> list[str]:
    """The frames that a part names: those in its opening words and the frame field of its item, never a file name inside the element."""
    prose, item = part_item(part)
    return [*FRAME.findall(prose), *([item.frame] if item else [])]


def _without_held(line: str, then: dict[str, str], current: Collection[str]) -> str:
    """The Fail line without the items of an image that this run does not hold, since that image has its own record with no Fail on it; a line with no part left is a Pass line, so no Fail parts reach the list."""
    parts, fix = fail_parts(line)
    if split_rule_line(line)[1] != "Fail":
        return line
    live = [
        part
        for part in parts
        if not (frames := _frames_of(part))
        or any(frame not in then or then[frame] in current for frame in frames)
    ]
    if len(live) == len(parts):
        return line
    head = line.partition(": Fail")[0]
    kept = "; ".join(with_opening(parts, live))
    return f"{head}: Fail — {kept} {fix}" if live else f"{head}: Pass"


def _lost_stamp(part: str) -> bool:
    item = part_item(part)[1]
    return CODE_STAMP in part and item is not None and not decided_by_code(item.kind)


def earlier_split(
    line: str, measured: dict[str, dict[str, object] | None]
) -> tuple[str, list[str]]:
    """The text of an earlier Fail line to recheck (its judgement items, other parts and the measured items that code cannot find; empty when none is left), and the item text of each measured item that code still fails now. A measured item that code passes is dropped, and so is a code-stamped part that code no longer decides (an old align Fail): code stamped it, not the reviewer, so nothing is left to recheck."""
    kept, passed, failed, fix = sort_parts(line, measured)
    stamped = [part for part in kept if _lost_stamp(part)]
    if not passed and not failed and not stamped:
        return line, []
    head = line.partition(": Fail")[0]
    own = [part for part in kept if part not in stamped]
    return (f"{head}: Fail — {'; '.join(own)} {fix}" if own else ""), failed


def on_branch(root: Path, ancestor: str, head: str) -> bool:
    done = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, head],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


def owner_prefixes() -> tuple[str, ...]:
    """The text starts that mark a line from an owner check, not from the reviewer."""
    from ui_measure import PROOF_KINDS

    kinds = {kind for found in PROOF_KINDS.values() for kind in found}
    return tuple(f"{kind}:" for kind in sorted(kinds - {"judgement"}))


def plan_options(record: dict[str, object], *more: str) -> str:
    """The `--plan` options of a `look` run that reads the plans of this record and these further ones, the first plan first."""
    further = cast(list[str], record.get("plans", []))
    names = dict.fromkeys([record.get("plan"), *further, *more])
    return "".join(f" --plan {name}" for name in names if name)


def renamed_problem(root: Path, record: dict[str, object]) -> str | None:
    """Why a record with equal pictures cannot be used: a picture whose name held its bytes at the read has no capture of them under that name now, while a capture of those bytes has a name that the record lacks, as after a rename that no look run followed."""
    entries = cast(list[dict[str, object]], record.get("images", []))
    digests = [str(item.get("sha256")) for item in entries]
    if len(set(digests)) == len(digests):
        return None
    captures = Pictures.read(root).captures
    held = {(str(c.get("image")), str(c.get("sha256"))) for c in captures}
    listed = {str(item.get("file")) for item in entries}
    for item, digest in zip(entries, digests, strict=True):
        name = str(item.get("file"))
        if (
            not item.get("uncaptured")
            and (name, digest) not in held
            and any(sha == digest and image not in listed for image, sha in held)
        ):
            found = (
                "the capture with that name now shows another picture"
                if any(image == name for image, _ in held)
                else "no capture has that name now"
            )
            return (
                f"the record names the picture {name}, but {found}; "
                "run `python3 .hooks/hard-eng.py look <After images>` again at this commit"
            )
    return None


def mark_uncaptured(root: Path, record: dict[str, object]) -> dict[str, object]:
    """Note each entry whose name has no capture of its bytes at this run, as a copy or a mockup has none: such a name was never a capture's, so `renamed_problem` does not wait for it."""
    held = {
        (str(capture.get("image")), str(capture.get("sha256")))
        for capture in Pictures.read(root).captures
    }
    for item in cast(list[dict[str, object]], record.get("images", [])):
        item.pop("uncaptured", None)
        if (str(item.get("file")), str(item.get("sha256"))) not in held:
            item["uncaptured"] = True
    return record


def lacks_record(root: Path | None, digests: list[str]) -> bool:
    """True when an image has no `.hard-eng/browser` measure record, as a mockup or a native screen has none."""
    if root is None:
        return True
    from ui_proof import browser_record_files

    recorded = {record["sha256"] for _, record in browser_record_files(root)}
    return any(digest not in recorded for digest in digests)


def stale_problem(
    root: Path, images: list[Path], digests: list[str], head: str
) -> str | None:
    """Each input image that is a stale copy: its digest has `.hard-eng/browser` capture records and none that counts at the head (see `capture_fresh.capture_current`). An image with no record is a mockup or a native screen and stays allowed."""
    from capture_fresh import capture_current, not_current_reason

    known = Pictures.read(root)
    stale = []
    for image, digest in zip(images, digests, strict=True):
        candidates = known.by_digest.get(digest, [])
        if not candidates or known.current(root, head, image.name, digest):
            continue
        old = with_bytes(candidates, digest, image.name)[0]
        newer = sorted(
            str(record["image"])
            for record in known.captures
            if capture_current(root, record, head, allow_dirty=True)
            and record.get("width") == old.get("width")
            and record.get("route") == old.get("route")
        )
        use = (
            f"use .hard-eng/browser/{newer[0]}"
            if newer
            else "run `browser capture` again at this head"
        )
        taken = str(old.get("commit", ""))[:12]
        stale.append(
            f"{image} is a stale copy of the capture {old['image']} taken at {taken}, not at the head{not_current_reason(root, old, head)}; {use}"
        )
    return "; ".join(stale) or None


def code_fails(
    root: Path, head: str, digests: list[str], old: Collection[str] = ()
) -> dict[str, str]:
    """A Fail text for each judged rule that code decides: a measure finding of a rule that owns it, unless the image's findings are old (`look_skipped.old_findings`). A rule without a fault is absent, so the reviewer's line for it stands."""
    from ui_measure import FINDING_RULES
    from ui_proof import measure_found

    found: dict[str, list[str]] = {}
    for _, record in measure_found(root, head, digests):
        if str(record["sha256"]) in old:
            continue
        names: dict[str, set[str]] = {}
        for item in cast(list[dict[str, object]], record.get("findings") or []):
            if rule := FINDING_RULES.get(str(item.get("rule"))):
                names.setdefault(rule, set()).add(str(item["rule"]))
        for rule, kinds in names.items():
            found.setdefault(rule, []).append(
                f"{record['image']} has findings ({', '.join(sorted(kinds))})"
            )
    fails = {
        rule: "; ".join(texts) + "; fix the screen and capture it again"
        for rule, texts in found.items()
    }
    return fails


def measure_verdict(
    root: Path,
    head: str,
    digests: list[str],
    old: Collection[str] = (),
    same: Collection[str] = (),
    point: str = "",
) -> tuple[str, str]:
    """The verdict of the browser records of the head on the images with these digests: Fail with the findings, Pass with the widths measured, N/A when no image has a record. Findings of an image in `old` (`look_skipped.old_findings`) fail nothing, and the Pass text counts them; an image in `same` leaves the drift check, and a pair that is old at `point` fails nothing there."""
    from look_skipped import drift_fail, drift_lines
    from ui_proof import finding_rules, measure_found, sha256

    found = measure_found(root, head, digests)
    if not found:
        return "N/A", "no measure record for these images; `browser capture` writes one"
    flagged = [record for _, record in found if record.get("findings")]
    if failed := [record for record in flagged if str(record["sha256"]) not in old]:
        return "Fail", "; ".join(
            f"{record['image']} has findings ({finding_rules(record)})"
            for record in failed
        ) + "; fix the screen and capture it again"
    if drift := drift_lines(root, head, same, point):
        return "Fail", drift_fail(drift)
    widths = sorted({int(str(record["width"])) for _, record in found})
    seen = ", ".join(map(str, widths[:-1]))
    where = f"{seen} and {widths[-1]}" if seen else str(widths[-1])
    texts = b"".join(path.read_bytes() for path in sorted(path for path, _ in found))
    shown = f"{where} (record {sha256(texts)[:12]})"
    if canvas := [
        str(record["image"])
        for _, record in found
        if isinstance(values := record.get("measured"), dict)
        and values.get("canvas_app") is True
    ]:
        shown += f"; frame checks not checked: canvas app in {', '.join(canvas)}"
    if driven := [
        str(record["image"])
        for _, record in found
        if isinstance(values := record.get("measured"), dict)
        and values.get("script_motion")
    ]:
        shown += f"; motion by script not checked in {', '.join(driven)}"
    if not flagged:
        return "Pass", f"0 findings at {shown}"
    count = sum(len(cast(list[object], record["findings"])) for record in flagged)
    return (
        "Pass",
        f"no new findings at {shown}; {count} old findings on {len(flagged)} pictures do not count",
    )


def owner_lines(
    root: Path,
    head: str,
    digests: list[str],
    plan: dict[str, tuple[str, str]] | None,
    old: Collection[str] = (),
    same: Collection[str] = (),
    point: str = "",
) -> dict[str, str]:
    """One line for each rule that code decides, from its owner check: a measured rule from the browser records, a test rule from the plan's Rules line, which a finding of a rule that owns it fails. A finding in a record fails a measured rule always; a measured rule with an unmeasured image keeps the reviewer's line unless a record fails. A rule with the judgement kind gets a line only for a code Fail, which the reviewer cannot overrule."""
    from ui_measure import PROOF_KINDS

    measure = measure_verdict(root, head, digests, old, same, point)
    reviewed = lacks_record(root, digests)
    fails = code_fails(root, head, digests, old)
    lines: dict[str, str] = {}
    for name, _ in usability_rules():
        kinds = PROOF_KINDS[name]
        if name in fails and ("judgement" in kinds or "measured" not in kinds):
            lines[name] = f"{name}: Fail — measured: {fails[name]}"
            continue
        if "judgement" in kinds:
            continue
        if "measured" in kinds:
            verdict, text = measure
            if verdict == "N/A" or (verdict == "Pass" and reviewed):
                continue
        elif plan is None:
            verdict, text = "N/A", "no plan given; the plan check decides"
        else:
            verdict, text = plan.get(
                name,
                ("N/A", "the plan has no line for this rule; the plan check decides"),
            )
        lines[name] = f"{name}: {verdict} — {kinds[0]}: {text or 'no text'}"
    return lines


def with_owner_lines(
    record: dict[str, object],
    root: Path,
    head: str,
    digests: list[str],
    plan: dict[str, tuple[str, str]] | None,
    pages: tuple[Collection[str], Collection[str]] = ((), ()),
    point: str = "",
) -> None:
    """Give the record one line for each Usability rule, in rule order: the reviewer's line for a judged rule, the owner's line for the others. An owner Fail makes the run findings, and the reviewer's own Fail that it replaces stays under `reviewer_fails`, so the next run still rechecks it. `pages` are the old and the same-byte pages of `look_skipped.old_findings`, judged at `point`."""
    if record["outcome"] not in ("clean", "findings"):
        return
    owned = owner_lines(root, head, digests, plan, *pages, point)
    own = {split_rule_line(line)[0]: line for line in cast(list[str], record["rules"])}
    if replaced := [
        own[name]
        for name in owned
        if name in own and split_rule_line(own[name])[1] == "Fail"
    ]:
        record["reviewer_fails"] = replaced
    record["rules"] = [owned.get(name) or own[name] for name, _ in usability_rules()]
    if any(split_rule_line(line)[1] == "Fail" for line in owned.values()):
        record["outcome"] = "findings"


def decide_item(
    item: Item, measured: dict[str, dict[str, object] | None]
) -> tuple[bool, str] | None:
    """Code's Pass (True) or Fail (False) for an item of a measured kind whose element it finds in the record of that image; None leaves the item to the reviewer."""
    values = measured.get(item.frame)
    return code_verdict(item.kind, item.element, values, item.note) if values else None


def code_item(item: Item, why: str) -> str:
    state = claimed_state(item.kind, item.note)
    claim = f" {state}" if state else ""
    return f"{item.frame}: {item.element} [{item.kind}]{claim}{CODE_STAMP} {why}"


def sort_parts(
    line: str, measured: dict[str, dict[str, object] | None]
) -> tuple[list[str], list[str], list[str], str]:
    """The parts of a Fail line that code does not decide, the text of each item that code passes, the text of each item that code fails, and the Fix part."""
    parts, fix = fail_parts(line)
    kept: list[str] = []
    failed: list[str] = []
    passed: list[str] = []
    for part in parts:
        prose, item = part_item(part)
        decided = (
            decide_item(item, measured)
            if item
            and not any(
                (
                    FRAME.search(prose),
                    FRAME.search(item.note),
                    KIND_TAG.search(item.note),
                )
            )
            else None
        )
        if item is None or decided is None:
            kept += [part.strip()] if part.strip() else []
        elif decided[0]:
            passed.append(f"{item.frame}: {item.element} [{item.kind}] {decided[1]}")
        else:
            failed.append(code_item(item, decided[1]))
    return with_opening(parts, kept), passed, failed, fix


def decide_line(line: str, measured: dict[str, dict[str, object] | None]) -> str:
    """A reviewer Fail line with each item that code decides replaced by code's verdict: a Pass item leaves the line, a Fail item stays with code's reason, every other item and part stays. A line with no item left to fail becomes a Pass."""
    kept, passed, failed, fix = sort_parts(line, measured)
    if not passed and not failed:
        return line
    head = line.partition(": Fail")[0]
    if not any(kept) and not failed:
        return f"{head}: Pass — code checked: {'; '.join(passed)}"
    own = "; ".join((*kept, *failed))
    return f"{head}: Fail — {own} {fix if kept else CODE_FIX}"


def decide_lines(
    rule_lines: list[str],
    measured: dict[str, dict[str, object] | None],
) -> list[str]:
    """The reviewer's rule lines with the measured items that code decides replaced by code's verdict."""
    return [
        decide_line(line, measured) if split_rule_line(line)[1] == "Fail" else line
        for line in rule_lines
    ]


def with_code_decisions(
    outcome: str,
    rule_lines: list[str],
    measured: dict[str, dict[str, object] | None],
) -> tuple[str, list[str]]:
    """The outcome and the rule lines after code decides the measured items: findings while a Fail line remains, else clean."""
    decided = decide_lines(rule_lines, measured)
    if decided == rule_lines:
        return outcome, rule_lines
    failed = any(split_rule_line(line)[1] == "Fail" for line in decided)
    return ("findings" if failed else "clean"), decided


def with_earlier_fails(
    outcome: str, rule_lines: list[str], fails: list[tuple[str, str]]
) -> tuple[str, list[str]]:
    """The rule lines with each earlier measured Fail that code still finds: added to the Fail line of its rule, or turning a Pass line into a Fail line. The outcome is findings when any was added."""
    lines = list(rule_lines)
    for rule, text in fails:
        for index, line in enumerate(lines):
            label, verdict, _, _ = split_rule_line(line)
            if label != rule or text.partition(CODE_STAMP)[0] in line:
                continue
            head = line.partition(f": {verdict}")[0]
            if verdict == "Fail":
                parts, fix = fail_parts(line)
                own = "; ".join([*(p.strip() for p in parts if p.strip()), text])
                lines[index] = f"{head}: Fail — {own} {fix}"
            else:
                lines[index] = f"{head}: Fail — {text} {CODE_FIX}"
            outcome = "findings"
    return outcome, lines


def changed_input(
    root: Path, head: str, digests: list[str], design_digest: str, scope: str
) -> str:
    """The notice for the newest clean record of an earlier head on this branch that holds one of these images, when it cannot carry because DESIGN.md or a line of the plan's Outcome + scope that names a screen changed since; empty when that record still matches or none qualifies."""
    wanted = set(digests)
    for _, record in branch_records(root, head, ("clean",)):
        owner = str(record["head"])
        entries = cast(list[dict[str, object]], record.get("images", []))
        if owner == head or not wanted & {str(item.get("sha256")) for item in entries}:
            continue
        changed = [
            name
            for name, differs in (
                ("DESIGN.md", record.get("design_doc", "") != design_digest),
                (
                    "the plan's Outcome + scope",
                    _scope_changed(root, record, owner, scope),
                ),
            )
            if differs
        ]
        if not changed:
            return ""
        return (
            f"Hard Eng: look: {' and '.join(changed)} changed since {owner[:12]}, so the "
            "clean verdict of that head does not carry. All {count} images are reviewed again."
        )
    return ""


def _scope_changed(
    root: Path, record: dict[str, object], owner: str, scope: str
) -> bool:
    import look

    plan = record.get("plan")
    if not isinstance(plan, str) or not plan:
        return False
    spec = f"{owner}:{plan}"
    shown = subprocess.run(
        ["git", "show", spec], cwd=root, capture_output=True, check=False
    )
    try:
        return shown.returncode == 0 and for_route(
            look.bounded_scope(shown.stdout, plan).splitlines(), "", False
        ) != for_route(scope.splitlines(), "", False)
    except ValueError:
        return False
