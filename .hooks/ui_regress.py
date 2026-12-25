"""A changed screen at the head against the same screen at the base: an element that the base shows whole or uncovered and the head cuts or covers fails, unless the plan's approved mock shows it so."""

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple, cast

if TYPE_CHECKING:
    from ui_proof import Problems

NO_BASE_SCREEN = re.compile(r"(?m)^Surface: *New — ")
KEEP = (
    "Keep each element as whole and as uncovered as the base shows it, or show the change in the plan's "
    "approved mock (`Proposed:`, a `browser measure` capture at each width that changes)"
)
COVER_RULE_UPGRADE = "Update Hard Eng on the target branch, rebase onto it, and recapture the base and head."
ABSENT_EXIT = (
    "If a click step's control does not exist at {point}, take the head state with "
    "`python3 .hooks/hard-eng.py browser capture --states <file> --session <fresh-name>`, "
    "then run it at {point} with an entry named {name}, so the head records stay: "
    "the capture records the missing control, and this check then counts each finding of that state as new."
)
OLD_BASE_TAIL = (
    " A base with an older Hard Eng records nothing, so first update Hard Eng on the base branch, "
    "then rebase this branch on it, then take the base capture."
)
DIGEST_TAIL = " Update the base branch to this release, rebase onto it, and take the base capture again."
HIDDEN_REPLAY = (
    "This state's record keeps no URL, or only the hash of its steps, as its URL or a step holds a secret, "
    "so no absent record can prove its control missing at {point}; capture it with a URL and steps that hold no secret."
)
NO_START = (
    "The base records the control of click step {step} as absent, but the route group has no capture of {what} "
    "at {width} px that matches a base capture, so one added click would skip the base compare; "
    "capture {it} with {how} at the head and at the base."
)
START_CAPTURE = {
    "what": "its start route",
    "it": "the start route",
    "how": "`python3 .hooks/hard-eng.py browser capture <url> --session <fresh-name>`",
}
LEAD_CAPTURE = {
    "what": "the state after the steps before that click",
    "it": "that state",
    "how": "`python3 .hooks/hard-eng.py browser capture --states <file> --session <fresh-name>` "
    "and an entry that holds only those steps",
}
Box = list[int]
Records = list[tuple[Path, dict[str, object]]]
FIX_SCREEN = "fix the screen and capture it again"
FindingScope = tuple[str, str, str, str]


class View(NamedTuple):
    window: list[int]
    items: dict[tuple[str, int], tuple[Box, str, str | None]]
    counts: Counter[str]
    versioned_covers: set[tuple[str, int]]


def _view_data(record: Mapping[str, object] | None) -> Mapping[str, object]:
    measured = record.get("measured") if record else None
    view = measured.get("view") if isinstance(measured, dict) else None
    return view if isinstance(view, dict) else {}


def same_cover_rule(
    base: Mapping[str, object] | None, head: Mapping[str, object]
) -> bool:
    return _view_data(base).get("coverRule") == _view_data(head).get("coverRule")


def comparable_findings(
    base: Mapping[str, object], head: Mapping[str, object]
) -> list[dict[str, object]]:
    findings = cast(list[dict[str, object]], base.get("findings") or [])
    if same_cover_rule(base, head):
        return findings
    return [item for item in findings if item.get("rule") != "covered-text"]


def _finding_scope(item: Mapping[str, object]) -> FindingScope:
    state, route = _finding_phase(item)
    return str(item.get("rule")), str(item.get("frames")), state, route if state else ""


def _finding_phase(item: Mapping[str, object]) -> tuple[str, str]:
    return str(item.get("state") or ""), str(item.get("state_route") or "")


def _finding_key(
    item: Mapping[str, object], positioned: set[FindingScope]
) -> tuple[FindingScope, str, str]:
    scope = _finding_scope(item)
    path = item.get("element_path")
    if scope in positioned and isinstance(path, str) and path:
        return (
            scope,
            "position",
            f"{item.get('state_route', '')}\n{item.get('above_path', '')}\n{path}",
        )
    return scope, "label", str(item.get("check") or item.get("at"))


def compare_findings(
    record: Mapping[str, object],
    base: Mapping[str, object],
    *,
    same_bytes: bool = False,
) -> tuple[list[dict[str, object]], bool]:
    """The findings of `record` that `base` does not hold, and whether positions compare; two pictures with the same bytes at the same route, width and height show the same page, so their positions compare."""
    from ui_position import has_position, same_location

    before = comparable_findings(base, record)
    after = cast(list[dict[str, object]], record.get("findings") or [])
    same_position_state = (
        (same_bytes and same_location(base, record))
        or not has_position(after)
        or _same_positional_screen(base, record)
    )
    positioned = {_finding_scope(item) for item in before if item.get("element_path")}
    positioned.intersection_update(
        _finding_scope(item) for item in after if item.get("element_path")
    )
    held = Counter(_finding_key(item, positioned) for item in before)
    new = []
    for item in after:
        if (
            item.get("element_path")
            and (not same_position_state or item.get("state_route", "") is None)
        ) or not held[key := _finding_key(item, positioned)]:
            new.append(item)
        else:
            held[key] -= 1
    return new, same_position_state


def cover_rule_recovery(
    base: Mapping[str, object],
    head: Mapping[str, object],
    findings: Sequence[Mapping[str, object]] | None = None,
) -> str:
    if findings is None:
        findings = [
            *cast(list[dict[str, object]], base.get("findings") or []),
            *cast(list[dict[str, object]], head.get("findings") or []),
        ]
    if not same_cover_rule(base, head) and any(
        item.get("rule") == "covered-text" for item in findings
    ):
        return COVER_RULE_UPGRADE
    return ""


def view_of(record: Mapping[str, object] | None) -> View | None:
    """The view facts that the measure script recorded: per element key and index, its box, the box that cuts it (empty when whole) and what covers its centre (empty when nothing, or for a text when each layer over it paints nothing; None when the test cannot reach it)."""
    view = _view_data(record)
    if not isinstance(view.get("items"), list):
        return None
    rows = cast(list[list[object]], view["items"])
    return View(
        cast(list[int], view.get("window") or [0, 0]),
        {
            (str(row[0]), cast(int, row[1])): (
                cast(Box, row[2:6]),
                str(row[6]),
                "" if row[9:] == [True] else cast(str | None, row[7]),
            )
            for row in rows
        },
        Counter(str(row[0]) for row in rows),
        {
            (str(row[0]), cast(int, row[1]))
            for row in rows
            if len(row) > 8 and row[8] is True
        },
    )


def _plain(text: str) -> str:
    return " ".join(text.split())


def _box(box: Box) -> str:
    return f"box {box[0]}, {box[1]}, {box[2]} x {box[3]}"


def _label(key: tuple[str, int], count: int) -> str:
    return (
        _plain(key[0]) if count == 1 else f"{_plain(key[0])} ({key[1] + 1} of {count})"
    )


def _worse(base: View, head: View, key: tuple[str, int]) -> list[tuple[str, str]]:
    """Each way the head is worse for this element, as its kind (cut or covered) and its text; a cut and a cover are judged apart."""
    base_box, base_cut, base_cover = base.items[key]
    head_box, head_cut, head_cover = head.items[key]
    found = []
    if not base_cut and head_cut:
        by = (
            "the window"
            if head_cut == "the window"
            else f'the box "{_plain(head_cut)}"'
        )
        found.append(
            (
                "cut",
                f"whole at the base ({_box(base_box)}) and cut by {by} at the head ({_box(head_box)})",
            )
        )
    if base_cover == "" and head_cover:
        found.append(
            (
                "covered",
                f'uncovered at the base ({_box(base_box)}) and covered by "{_plain(head_cover)}" at the head ({_box(head_box)})',
            )
        )
    return found


def _shown_in(mock: View | None, key: tuple[str, int], count: int, kind: str) -> bool:
    """Whether the approved mock shows this element cut, or covered, as the head does."""
    if mock is None or mock.counts[key[0]] != count or key not in mock.items:
        return False
    _, cut, cover = mock.items[key]
    return bool(cover) if kind == "covered" else bool(cut)


def worse_lines(
    base: Mapping[str, object],
    head: Mapping[str, object],
    mock: Mapping[str, object] | None = None,
) -> list[str]:
    """One line for each element present at the base and the head whose label occurs as often on both, that the base shows whole and the head cuts, or that the base leaves uncovered and the head covers, unless the mock shows the same; nothing when the two views are equal."""
    old, new = view_of(base), view_of(head)
    if old is None or new is None or old.items == new.items:
        return []
    shown = view_of(mock)
    same_mock_rule = same_cover_rule(mock, head)
    where = f"at {head.get('width')} px in a {new.window[0]} x {new.window[1]} window"
    lines: list[str] = []
    for key in new.items:
        count = new.counts[key[0]]
        if key not in old.items or old.counts[key[0]] != count:
            continue
        lines += [
            f"{_label(key, count)} {where}: {text}"
            for kind, text in _worse(old, new, key)
            if not (
                _shown_in(shown, key, count, kind)
                and (
                    kind != "covered"
                    or same_mock_rule
                    or key not in new.versioned_covers
                )
            )
        ]
    return lines


def _same_screen(base: Mapping[str, object], head: Mapping[str, object]) -> bool:
    from ui_position import same_location, state_key

    return (
        same_location(base, head)
        and base.get("steps") == head.get("steps")
        and (state := state_key(base)) == state_key(head)
        and (state[0] != "measured" or _same_targets(base, head))
    )


def _same_targets(base: Mapping[str, object], head: Mapping[str, object]) -> bool:
    """Two measured states compare the digests of their step targets; a head with digests needs a base with the same digests, and a head from an older Hard Eng keeps only the verbs."""
    after = head.get("step_targets")
    return after is None or base.get("step_targets") == after


def _digest_upgrade(
    root: Path, base: str, tip: str, head: Mapping[str, object], items: Records
) -> str:
    """The update message when the only base capture of a measured head with step digests comes from an older Hard Eng, which kept no digests."""
    from capture_fresh import base_capture_counts
    from ui_position import same_location, state_key

    if head.get("step_targets") is None or state_key(head)[0] != "measured":
        return ""
    for _, record in items:
        if (
            record.get("step_targets") is None
            and same_location(record, head)
            and record.get("steps") == head.get("steps")
            and state_key(record)[0] == "measured"
            and base_capture_counts(root, record, base, tip)
        ):
            return (
                f"the base capture {record['image']} of {head.get('route')} keeps no digest of its step targets, "
                "as an older Hard Eng took it."
            )
    return ""


def absent_records(evidence: Path) -> Records:
    """The records of a click step whose control was absent (see `browser_states.absent_record`); they hold no image, so `browser_record_files` leaves them out."""
    from project_files import json_record, keep
    from ui_proof import KEPT_CAPTURES

    folder = KEPT_CAPTURES.get() or evidence / ".hard-eng/browser"

    def read() -> Records:
        found: Records = []
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            record = json_record(path)
            if record is not None and isinstance(record.get("absent"), dict):
                found.append((path, record))
        return found

    return keep("records", ("absent", str(folder)), read)


def _absent_step(
    root: Path, base: str, tip: str, head: Mapping[str, object], evidence: Path
) -> int | None:
    """The click step whose control a clean capture at the base recorded as absent, replaying the same steps from the same start at the same size; None when no such record exists."""
    from capture_fresh import newest_captures
    from ui_position import replay_opening, state_key

    opening = replay_opening(head)
    if opening is None or opening[1]:
        return None
    state = state_key(head)
    matches = []
    for _, record in absent_records(evidence):
        replay = cast(dict[str, object], record.get("replay") or {})
        steps = replay.get("steps")
        step = cast(dict[str, object], record["absent"]).get("step")
        if (
            isinstance(steps, list)
            and type(step) is int
            and 0 <= step < len(steps)
            and cast(list[object], steps[step])[:1] == ["click"]
            and state_key(record) == state
            and replay_opening(record) == opening
            and all(
                record.get(name) == head.get(name)
                for name in ("width", "viewport_height")
            )
            and (record.get("start_scripts") or []) == (head.get("start_scripts") or [])
            and record.get("dirty") is False
        ):
            matches.append(record)
    eligible = newest_captures(root, base, tip, matches, require_ancestor=True)
    return cast(dict[str, int], eligible[0]["absent"])["step"] if eligible else None


def _lead_acts(head: Mapping[str, object], step: int) -> bool:
    """Whether a step before the absent click can change the page; `browser_notes.INPUT_VERBS` names the step kinds that act on it."""
    from browser_notes import INPUT_VERBS

    steps = cast(list[list[str]], cast(dict[str, object], head["replay"])["steps"])
    return any(lead[0] in INPUT_VERBS for lead in steps[:step])


def _no_start(head: Mapping[str, object], step: int, width: int) -> str:
    capture = LEAD_CAPTURE if _lead_acts(head, step) else START_CAPTURE
    return NO_START.format(step=step + 1, width=width, **capture)


def _anchored(
    commits: tuple[Path, str, str],
    head: Mapping[str, object],
    step: int,
    group: tuple[Sequence[str], Mapping[str, dict[str, object]]],
    items: Records,
) -> bool:
    """Whether the route group holds a head capture at the same width, opened at the same route, that matches a base capture: with no steps when no step before the absent click acts on the page, else with exactly the steps before it; without it, one added click would skip a base compare."""
    from ui_position import replay_opening

    opening = replay_opening(head)
    steps = cast(list[object], cast(dict[str, object], head["replay"])["steps"])
    stems, by_image = group
    acts = _lead_acts(head, step)
    for stem in stems:
        peer = by_image.get(f"{stem}-{head.get('width')}.png")
        if peer is None or peer is head or opening is None:
            continue
        start = replay_opening(peer)
        replay = peer.get("replay")
        before = replay.get("steps") if isinstance(replay, dict) else None
        if (
            start is not None
            and start[0] == opening[0]
            and ((before or []) == steps[:step] or not (before or acts))
            and _base_record(commits, stem, peer, items) is not None
        ):
            return True
    return False


def _same_positional_screen(
    base: Mapping[str, object], head: Mapping[str, object]
) -> bool:
    from ui_position import same_location, same_position_state

    return same_location(base, head) and same_position_state(base, head)


def retain_comparison_screen(
    base: Mapping[str, object], head: Mapping[str, object]
) -> bool:
    from ui_position import has_position

    return _same_screen(base, head) or (
        has_position(cast(list[dict[str, object]], head.get("findings") or []))
        and _same_positional_screen(base, head)
    )


def _mock_set(
    evidence: Path, plans: Mapping[str, str], items: Records
) -> tuple[str, list[dict[str, object]]]:
    """The approved mock of the plans, as the plan names it, and the measure records of its capture set at every width: the `Proposed:` image of a plan with a `Mock approval:` line."""
    import hashlib

    from plan_order import MOCK_APPROVAL, PROPOSED
    from ui_proof import _stem, reference_section

    for plan, text in plans.items():
        lines = reference_section(text).splitlines()
        image = next((m[1] for line in lines if (m := PROPOSED.match(line))), "")
        if not image or not any(MOCK_APPROVAL.match(line) for line in lines):
            continue
        found = [
            p
            for p in (evidence / image, evidence / PurePosixPath(plan).parent / image)
            if p.is_file()
        ]
        digest = hashlib.sha256(found[0].read_bytes()).hexdigest() if found else ""
        name = PurePosixPath(image).name
        matches = [r for _, r in items if digest and r.get("sha256") == digest]
        approved = next((r for r in matches if r.get("image") == name), None)
        if (
            approved is None
            and len({_stem(record) for record in matches}) == 1
            and not any(r.get("image") == name for _, r in items)
        ):
            approved = matches[0]
        if approved is None:
            return image, []
        stem = _stem(approved)
        return image, [r for _, r in items if _stem(r) == stem]
    return "", []


def _base_record(
    commits: tuple[Path, str, str],
    stem: str,
    head: Mapping[str, object],
    items: Records,
    *,
    positional: bool = False,
    prefer_cover: bool = True,
    require_ancestor: bool = False,
    phase: tuple[str, str] = ("", ""),
) -> dict[str, object] | None:
    """The preferred ordinary capture, unless a nearer update capture qualifies."""
    from capture_fresh import newest_captures
    from ui_position import has_position
    from ui_proof import _stem

    root, base, tip = commits
    same_screen = _same_positional_screen if positional else _same_screen
    found = [
        (
            not prefer_cover or same_cover_rule(record, head),
            phase == ("", "")
            or any(
                _finding_phase(item) == phase
                for item in cast(list[dict[str, object]], record.get("findings") or [])
            ),
            not positional
            or has_position(
                cast(list[dict[str, object]], record.get("findings") or [])
            ),
            _stem(record) == f"{stem}-base",
            path.stat().st_mtime_ns,
            record,
        )
        for path, record in items
        if record.get("image") != head.get("image") and same_screen(record, head)
    ]
    found.sort(key=lambda item: item[:5], reverse=True)
    eligible = newest_captures(
        root, base, tip, (item[5] for item in found), require_ancestor=require_ancestor
    )
    return eligible[0] if eligible else None


def branch_base(root: Path, base_branch: str, head: str) -> str:
    """The commit the local proof compares with: the merge base with the base branch, else the local default branch point; read one time while the capture records are kept."""
    from plans import default_branch_point
    from project_files import keep
    from ui_proof import merge_base

    return keep(
        "records",
        ("branch_base", str(root), base_branch, head),
        lambda: (
            merge_base(root, base_branch, head=head) or default_branch_point(root) or ""
        ),
    )


def clean_records(evidence: Path) -> Records:
    """The capture records of each commit that has a clean capture."""
    from ui_proof import browser_record_files

    items = [
        (path, r)
        for path, r in browser_record_files(evidence)
        if isinstance(r.get("commit"), str)
    ]
    clean = {r.get("commit") for _, r in items if r.get("dirty") is False}
    return [(path, r) for path, r in items if r.get("commit") in clean]


def old_finder(
    root: Path, evidence: Path, point: Callable[[], str], head: str
) -> Callable[[Mapping[str, object]], str | None]:
    """How to clear the findings of a record: None when the person's yes keeps them (see `owner_kept`) or the base capture of its screen records each of them, so none is new and none blocks; the base steps when that capture is missing; else fix the screen."""
    fix = FIX_SCREEN

    def judged(record: Mapping[str, object]) -> str | None:
        from ui_position import position_replay_recovery
        from ui_proof import _stem

        if not (base := point()):
            return fix
        stem = _stem(record)

        if recovery := position_replay_recovery(
            record, cast(list[dict[str, object]], record.get("findings") or [])
        ):
            advice = base_capture_recovery(
                root, base, head, stem, record, positional=True, finding=True
            )
            return f"{advice}. {recovery}" if advice else recovery
        items = clean_records(evidence)
        changed = False
        for key, findings in _finding_groups(record).items():
            problem, worse = _group_problem(
                (root, base, head),
                record,
                findings,
                (stem, evidence, items),
                key,
            )
            if problem is not None:
                return problem
            changed = changed or worse
        return fix if changed else None

    def new_findings(record: Mapping[str, object]) -> str | None:
        from owner_kept import ask_text, without_kept

        record = without_kept(root, head, record)
        if not record.get("findings") or (problem := judged(record)) is None:
            return None
        if base := point():
            from ui_new_page import new_page_problem

            problem = new_page_problem((root, base, head), evidence, record, problem)
        return problem and problem + ask_text(record)

    return new_findings


def _finding_groups(
    record: Mapping[str, object],
) -> dict[tuple[bool, bool, tuple[str, str]], list[dict[str, object]]]:
    groups: dict[tuple[bool, bool, tuple[str, str]], list[dict[str, object]]] = {}
    for item in cast(list[dict[str, object]], record.get("findings") or []):
        positional = bool(item.get("element_path"))
        phase = _finding_phase(item) if positional else ("", "")
        groups.setdefault(
            (positional, item.get("rule") == "covered-text", phase), []
        ).append(item)
    return groups


def _group_problem(
    commits: tuple[Path, str, str],
    record: Mapping[str, object],
    findings: list[dict[str, object]],
    screen: tuple[str, Path, Records],
    key: tuple[bool, bool, tuple[str, str]],
) -> tuple[str | None, bool]:
    """The refusal for one group of findings, else whether the group holds a finding the base capture lacks."""
    root, base, tip = commits
    stem, _, items = screen
    positional, cover, phase = key
    kept = {"positional": positional, "prefer_cover": cover, "phase": phase}
    found = _base_record(commits, stem, record, items, require_ancestor=True, **kept)
    if found is None:
        return _without_base(commits, record, screen, positional=positional), False
    missing, comparable = compare_findings({**record, "findings": findings}, found)
    if recovery := cover_rule_recovery(found, record, missing):
        recovery = (
            base_capture_recovery(
                root, base, tip, stem, record, positional=positional, finding=True
            )
            or recovery
        )
        return f"The base capture uses a different cover rule. {recovery}", False
    if missing:
        advice = base_capture_recovery(
            root,
            base,
            tip,
            stem,
            record,
            positional=positional,
            finding=True,
            taken=found.get("commit") if comparable else None,
        )
        if advice:
            return advice, False
    return None, bool(missing)


def _without_base(
    commits: tuple[Path, str, str],
    record: Mapping[str, object],
    screen: tuple[str, Path, Records],
    *,
    positional: bool,
) -> str:
    """The advice for a missing base record, or a finding in a state known to be absent at the base."""
    root, base, tip = commits
    stem, evidence, items = screen
    if (step := _absent_step(root, base, tip, record, evidence)) is not None:
        return (
            f"the state {stem} does not exist at the base {base[:12]}: its click step {step + 1} "
            f"finds no element there, so each of its findings is new; {FIX_SCREEN}"
        )
    if advice := base_capture_recovery(
        root, base, tip, stem, record, positional=positional, finding=True
    ):
        return advice
    if upgrade := _digest_upgrade(root, base, tip, record, items):
        return f"{upgrade}{DIGEST_TAIL}"
    from capture_fresh import NO_BASE_REVISION, update_commit

    _, stuck = update_commit(root, base, tip)
    prefix = f"{stuck} " if stuck == NO_BASE_REVISION else ""
    steps = _base_steps(base, stem, record, positional=positional)
    return f"{prefix}{FIX_SCREEN}. When the base has the same findings, take its capture so they count as old: {steps}"


def base_capture_recovery(
    root: Path,
    base: str,
    tip: str,
    stem: str,
    record: Mapping[str, object],
    *,
    positional: bool = False,
    before: bool = False,
    finding: bool = False,
    taken: object = None,
) -> str:
    from capture_fresh import NO_BASE_REVISION, update_commit

    update, stuck = update_commit(root, base, tip)
    if stuck == NO_BASE_REVISION or update == taken or not (update or stuck):
        return ""
    steps = _base_steps(
        base,
        stem,
        record,
        positional=positional,
        update=update,
        stuck=stuck,
        before=before,
    )
    if update and finding:
        return f"{steps}. If this change introduced the finding, {FIX_SCREEN}"
    return steps


def _at_update(update: str, take: str) -> str:
    return (
        f"Commit your work, check out the Hard Eng update commit of this branch with `git switch --detach {update[:12]}` "
        "(it shows the base app with this branch's capture tool), serve it with the same data and signed-in role, "
        f"{take}, then switch back with `git switch -` and serve the branch again"
    )


def _base_steps(
    base: str,
    stem: str,
    head: Mapping[str, object],
    *,
    positional: bool = False,
    update: str = "",
    stuck: str = "",
    before: bool = False,
) -> str:
    """How to take the base capture of this head capture: at the base, or at the update commit of this branch when `update` names it."""
    ring = " --ring '<selector>'" if before and head.get("ring_boxes") else ""
    from ui_base_steps import capture_step

    take = capture_step(
        head, stem if before else f"{stem}-base", positional or before, ring=ring
    )
    if ring:
        take += ", using one `--ring` for each selector from the After command"
    if update:
        return _at_update(update, take)
    if stuck:
        return f"This branch changes the capture tool. {stuck}"
    steps = (
        f"Commit your work, check out the base with `git switch --detach {base[:12]}`, serve it with the same data and signed-in role, "
        f"{take}, then switch back to the branch and serve it again"
    )
    return f"{steps}. If the base's Hard Eng is older than the branch's, rebase the branch on the base branch first"


def _update_anchor(
    head: Mapping[str, object], stem: str, step: int, update: str
) -> str:
    from ui_position import replay_opening

    lead = _lead_acts(head, step)
    opening = replay_opening(head)
    anchor = (
        head
        if lead
        else {
            "route": opening[0] if opening else head.get("route"),
            "start_scripts": head.get("start_scripts"),
        }
    )
    name = f"{stem}-start"
    from ui_base_steps import capture_step

    here = capture_step(anchor, name, False, step)
    there = capture_step(anchor, f"{name}-base", False, step)
    what = (LEAD_CAPTURE if lead else START_CAPTURE)["what"]
    return (
        f"Click step {step + 1} is absent at the Hard Eng update commit {update[:12]}, "
        f"but the route group has no capture of {what} at {head['width']} px that matches a capture there. "
        f"At the head, {here}. {_at_update(update, there)}"
    )


def _absent_advice(
    head: Mapping[str, object], stem: str, point: str, update: str, advice: str
) -> str:
    replay = head.get("replay")
    if isinstance(replay, dict) and (replay.get("steps_hash") or replay.get("steps")):
        if not replay.get("url"):
            return HIDDEN_REPLAY.format(point=point)
        if update:
            return f"If a click finds no control at {point}, keep the absent record from that command. Each finding of that state counts as new."
    return ABSENT_EXIT.format(name=f"{stem}-base", point=point) + (
        "" if advice else OLD_BASE_TAIL
    )


def _missing_base(
    commits: tuple[Path, str, str],
    stem: str,
    head: dict[str, object],
    items: Records,
    evidence: Path,
    group: tuple[Sequence[str], Mapping[str, dict[str, object]]],
) -> str | None:
    """The refusal for a head capture with no base capture; None when the base records the state as absent, so nothing is there to compare."""
    from capture_fresh import update_commit

    root, base, tip = commits
    route, width = head.get("route"), cast(int, head["width"])
    step = _absent_step(root, base, tip, head, evidence)
    if step is not None and _anchored(commits, head, step, group, items):
        return None
    update, _ = update_commit(*commits)
    if update and step is not None:
        return _update_anchor(head, stem, step, update)
    advice = base_capture_recovery(root, base, tip, stem, head)
    steps = advice or _base_steps(base, stem, head)
    if upgrade := _digest_upgrade(root, base, tip, head, items):
        return f"{upgrade} {steps}" if advice else f"{upgrade}{DIGEST_TAIL}"
    point = f"the Hard Eng update commit {update[:12]}" if update else "the base"
    if step is not None:
        exit_text = _no_start(head, step, width)
    else:
        exit_text = _absent_advice(head, stem, point, update, advice)
    if not update:
        point = f"{point} {base[:12]}"
    return (
        f"the changed screen {route} has no capture of {route} at {width} px taken at {point}, "
        f"so nothing shows whether the change makes it worse. {steps}. {exit_text}"
    )


def _old_base_problem(
    commits: tuple[Path, str, str],
    stem: str,
    head: dict[str, object],
    found: dict[str, object],
) -> str | None:
    """The refusal for a base capture that an older Hard Eng took: no view facts, or a different cover rule."""
    route = head.get("route")
    if view_of(found) is not None and same_cover_rule(found, head):
        return None
    root, base, tip = commits
    advice = base_capture_recovery(root, base, tip, stem, head)
    if view_of(found) is None:
        steps = advice or _base_steps(base, stem, head)
        return f"the base capture {found['image']} of {route} has no view facts, as an older Hard Eng took it. {steps}"
    tail = advice or COVER_RULE_UPGRADE
    return f"the base capture {found['image']} of {route} uses a different cover rule. {tail}"


class ScreenFound(NamedTuple):
    """What the base comparison finds for one screen: the widths without a base capture, those with one that an older Hard Eng took, and the lines where the head is worse."""

    missing: "Problems"
    old: "Problems"
    worse: list[str]


def _add_step(found: "Problems", steps: set[str], text: str, width: int) -> None:
    """Keep the refusal of a width unless an earlier width of the screen has the same text and step: one command takes every width."""
    from ui_proof import Problem

    step = text.replace(f"at {width} px", "").replace(f"-{width}.png", "")
    if step not in steps:
        steps.add(step)
        found.append(Problem(f"{width} px", text))


def _screen_problem(
    commits: tuple[Path, str, str],
    stem: str,
    heads: Sequence[dict[str, object]],
    mock: Callable[[], tuple[str, list[dict[str, object]]]],
    items: Records,
    evidence: Path,
    group: tuple[Sequence[str], Mapping[str, dict[str, object]]],
) -> ScreenFound:
    """The refusals for the head captures with no usable base capture, and the lines where the head is worse; a state that the base records as absent has nothing to compare; the approved mock is read only when a line is found."""
    result = ScreenFound([], [], [])
    steps: set[str] = set()
    mock_set: tuple[str, list[dict[str, object]]] | None = None
    for head in heads:
        found = _base_record(commits, stem, head, items)
        route, width = head.get("route"), cast(int, head["width"])
        if found is None:
            if missing := _missing_base(commits, stem, head, items, evidence, group):
                _add_step(result.missing, steps, missing, width)
            continue
        if problem := _old_base_problem(commits, stem, head, found):
            _add_step(result.old, steps, problem, width)
            continue
        if not (found_lines := worse_lines(found, head)):
            continue
        if mock_set is None:
            mock_set = mock()
        image, records = mock_set
        shown = next(
            (
                record
                for record in records
                if record.get("width") == width and record.get("route") == route
            ),
            None,
        )
        found_lines = worse_lines(found, head, shown)
        if found_lines and image and shown is None:
            widths = ", ".join(
                f"{r.get('route')} at {r.get('width')} px" for r in records
            )
            note = (
                f"has measure records only of {widths}"
                if records
                else "has no measure record"
            )
            found_lines.append(
                f"the approved mock {image} {note}, so it shows no change of {route} at {width} px"
            )
        result.worse.extend(found_lines)
    return result


def _compared_screens(
    groups: Sequence[tuple[Sequence[str], Sequence[str]]],
    plans: Mapping[str, str],
    by_image: Mapping[str, dict[str, object]],
) -> list[tuple[int, str, list[dict[str, object]], dict[str, str], Sequence[str]]]:
    """Each head capture with view facts of a plan whose Surface has a base screen: the number of its route group, its name, its records, its plans and the names of the group's captures."""
    from browser import WIDTHS

    screens = []
    for group, (stems, names) in enumerate(groups):
        texts = {name: plans[name] for name in names if name in plans}
        if texts and all(NO_BASE_SCREEN.search(text) for text in texts.values()):
            continue
        for stem in stems:
            heads = [
                record
                for width in WIDTHS
                if view_of(record := by_image.get(f"{stem}-{width}.png", {}))
                is not None
            ]
            if heads:
                screens.append((group, stem, heads, texts, stems))
    return screens


def regress_problem(
    root: Path,
    evidence: Path,
    groups: Sequence[tuple[Sequence[str], Sequence[str]]],
    plans: Mapping[str, str],
    point: Callable[[], str],
    head: str,
) -> str | None:
    """For each route group, given as its clean capture names and plan names, each head capture against the base capture of the same screen; a plan whose Surface is New has no base screen, and a head capture with no view facts has nothing to compare. Every screen is named in one text; of the screens of one route group that lack a base capture, only the first."""
    from ui_proof import browser_record_files, problem_text, set_problems

    items = browser_record_files(evidence)
    by_image = {str(record["image"]): record for _, record in items}
    screens = _compared_screens(groups, plans, by_image)
    if not screens:
        return None
    if not (base := point()):
        return "the base commit of this branch is unknown, so no capture can show whether the change makes a screen worse; fetch the base branch"
    from capture_fresh import ask_changes

    ask_changes(root, {str(record.get("commit")) for _, record in items}, base)
    commits = (root, base, head)
    lines: list[str] = []
    problems: Problems = []
    lacking: set[int] = set()
    for group, stem, heads, texts, stems in screens:
        found = _screen_problem(
            commits,
            stem,
            heads,
            lambda texts=texts: _mock_set(evidence, texts, items),
            items,
            evidence,
            (stems, by_image),
        )
        first = found.missing if group not in lacking else []
        if first:
            lacking.add(group)
        if first or found.old:
            problems += set_problems(stem, first + found.old)
        lines += found.worse
    if lines:
        head_line = f"the head makes a changed screen worse than the base {base[:12]}:"
        lines = [head_line, *lines, KEEP]
    refused = problem_text("the base comparison", problems)
    return "\n".join([refused, *lines] if refused else lines) or None
