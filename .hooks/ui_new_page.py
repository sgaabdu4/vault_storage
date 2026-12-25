"""Old faults of the shared header, nav and footer, and of a missing reduced-motion guard, on a new page: a new route has no base capture, so the base capture of another route at the same width shows them (#1479)."""

import json
import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from ui_regress import (
    FIX_SCREEN,
    NO_BASE_SCREEN,
    _base_steps,
    base_capture_recovery,
    clean_records,
)

SHARED_RULES = frozenset(
    (
        "tap-size",
        "text-size",
        "press-style",
        "off-scale-radius",
        "nested-radius",
        "off-scale-space",
        "motion-limits",
        "wrapped-label",
        "clipped-control",
    )
)
SAME_STATE = ("width", "start_scripts", "steps", "replay", "viewport_height")
STATE_FACTS = frozenset(("state", "state_route", "element_path"))
GUARD_RULE = "motion-guard"
MOTION_WORDS = re.compile(rb"prefers-reduced-motion|motion-safe:|motion-reduce:")
STYLE_LINE = re.compile(
    rb"""\.(?:css|scss|sass|less|styl|pcss|sss)(?![\w-])|stylesheet|(?:\bimport|@import)\s*["'`]"""
)
COMMENT_OPENERS = re.compile(rb"""/\*|<!--|\{#|<%#|\{\{--|\"\"\"|'''""")


class BranchChange(NamedTuple):
    """The first changed file of each kind, or an empty text: a design file or a held style source or submodule (`blocks`), another file that the base holds (`held`), and a style source, a new one too (`style`)."""

    blocks: str
    held: str
    style: str


class Fault(NamedTuple):
    """A finding in the shared frame: its part and facts, its name, itself and the kind of its part."""

    key: str
    name: str
    item: dict[str, object]
    part: str


def new_page_problem(
    commits: tuple[Path, str, str],
    evidence: Path,
    record: Mapping[str, object],
    problem: str,
) -> str | None:
    """`problem`, the refusal of the findings of a record, unless a changed plan calls its route new. Then the refusal names no capture of that route, and a finding in the shared frame, or a missing reduced-motion guard, that the base capture of another route records is old: None when each finding is."""
    root, base, tip = commits
    route = str(record.get("route") or "")
    if not _new_route(root, base, tip, route):
        return problem
    findings = cast(list[dict[str, object]], record.get("findings") or [])
    frame = _frame(record)
    guard = [item for item in findings if item.get("rule") == GUARD_RULE]
    if not frame and not guard:
        return _own_faults(findings, [])
    change = _branch_change(root, base, tip)
    if change.blocks:
        return (
            f"{FIX_SCREEN}. The old faults of the shared header, nav or footer, and a missing reduced-motion "
            "guard (motion-guard), count only when the branch changes no design file, and no stylesheet, style source or "
            f"submodule that the base holds; it changes {change.blocks}"
        )
    framed = [fault.item for fault in frame]
    shared = Counter(fault.key for fault in frame)
    old, unmoving = _base_faults(
        commits, evidence, record, change.held, shared, bool(guard) and not change.style
    )
    matched = shared & old
    if sum(matched.values()) + (len(guard) if unmoving else 0) == len(findings):
        return None
    left = [fault.name for fault in frame if shared[fault.key] > matched[fault.key]]
    if not unmoving and not change.style:
        left += [_name(item) for item in guard]
    own = _own_names(findings, framed + guard)
    styled = (
        f". The missing reduced-motion guard (motion-guard) counts as old only when the branch changes no stylesheet, style source or dependency file and drops no style import; it changes {change.style}"
        if guard and change.style
        else ""
    )
    if not left:
        return f"{FIX_SCREEN}{styled}" + (f". {own}" if own else "")
    other: dict[str, object] = {
        "route": "/<existing-route>",
        **{key: record.get(key) for key in SAME_STATE},
    }
    steps = base_capture_recovery(root, base, tip, "frame", other) or _base_steps(
        base, "frame", other
    )
    equal = (
        ". That capture must also show each such part with equal pixels and equal boxes, "
        f"as the branch edits a file that the base holds; it changes {change.held}"
        if change.held and frame
        else ""
    )
    where = " in its shared header, nav or footer" if frame else ""
    moving = (
        " For motion-guard, take a route that has no such guard either and that moves in each way this page moves."
        if GUARD_RULE in left
        else ""
    )
    return (
        f"{FIX_SCREEN}. No base capture of another route at {record.get('width')} px records "
        f"{_listed(left)}{equal}{styled}. When an existing route shows the same faults{where}, "
        f"take its capture so they count as old: {steps}{_replay_route(record)}{moving}"
        + (f". {own}" if own else "")
    )


def _own_faults(
    findings: list[dict[str, object]], counted: list[dict[str, object]]
) -> str:
    """The refusal for the findings that no base capture can count as old."""
    return f"{FIX_SCREEN}. {_own_names(findings, counted)}"


def _own_names(
    findings: list[dict[str, object]], counted: list[dict[str, object]]
) -> str:
    own = [_name(item) for item in findings if item not in counted]
    return (
        f"These findings are not old faults of the shared header, nav or footer: {_listed(own)}"
        if own
        else ""
    )


def _replay_route(record: Mapping[str, object]) -> str:
    """The route of the states file entry, which the step of a replay leaves to the head capture."""
    replay = record.get("replay")
    steps = isinstance(replay, dict) and (
        replay.get("steps") or replay.get("steps_hash")
    )
    return (
        ". Here the states file entry opens `<url>/<existing-route>`" if steps else ""
    )


def _name(item: Mapping[str, object]) -> str:
    return f"{item['rule']} at {item['at']}" if "at" in item else str(item["rule"])


def _listed(names: list[str]) -> str:
    unique = sorted(set(names))
    more = f" and {len(unique) - 5} more" if len(unique) > 5 else ""
    return ", ".join(unique[:5]) + more


def _new_route(root: Path, base: str, tip: str, route: str) -> bool:
    """Whether each changed plan that names the route on its `Surface:` line calls it New, and one does. The path of commits that the refusal already keeps lists each changed file while no commit of it is a merge."""
    from capture_fresh import tree_changes, update_chain
    from plans import is_plan_path
    from ui_plan_owner import section_routes
    from ui_proof import on_route, reference_section

    kinds: list[bool] = []
    rows = update_chain(root, base, tip).values()
    straight = rows and all(len(parents) == 1 for parents, _ in rows)
    changed = (
        {name for _, names in rows for name in names}
        if straight
        else tree_changes(root, base, tip) or ()
    )
    for name in sorted(changed):
        if not is_plan_path(Path(name)) or not (root / name).is_file():
            continue
        section = reference_section((root / name).read_text())
        if any(on_route(route, item) for item in section_routes(section)[0]):
            kinds.append(bool(NO_BASE_SCREEN.search(section)))
    return bool(route) and bool(kinds) and all(kinds)


def _branch_change(root: Path, base: str, tip: str) -> BranchChange:
    """What the branch changes, at the tip or in the checkout, among the files that can change a screen and the design files."""
    from project_files import keep

    return keep(
        "records",
        ("branch_change", str(root), base, tip),
        lambda: _read_branch_change(root, base, tip),
    )


def _read_branch_change(root: Path, base: str, tip: str) -> BranchChange:
    from capture_fresh import (
        STYLE_SUFFIXES,
        committed_plan_folders,
        screen_neutral,
        tool_file,
        ui_patterns,
    )
    from look import DESIGN_DOC_NAMES
    from plan_texts import batch_git_blobs
    from project_files import DEPENDENCY_MANIFEST_FILES, PACKAGE_MANIFESTS
    from ui_rules import is_theme_path

    specs = {f"{base}:{name}": name for name in DESIGN_DOC_NAMES}
    held = batch_git_blobs(root, list(specs))
    for spec, name in specs.items():
        path = root / name
        if (path.read_bytes() if path.is_file() else None) != held.get(spec):
            return BranchChange(name, "", name)
    if (changed := _changed_files(root, base, tip)) is None:
        unread = "files that git could not read"
        return BranchChange(unread, "", unread)
    patterns = ui_patterns(root)
    folders = committed_plan_folders(root, tip)
    first = {"blocks": "", "held": "", "style": ""}
    rewritten: list[str] = []
    for meta, name in changed:
        design = PurePosixPath(name).name in DESIGN_DOC_NAMES
        # Which base captures count after a change of the capture tool is judged where they are read.
        if tool_file(name) or (not design and screen_neutral(name, patterns, folders)):
            continue
        # ":000000" is the mode of a new file, which the base does not hold.
        kept = not meta.startswith(":000000")
        style = (
            design
            or "160000" in meta.lstrip(":").split()[:2]
            or PurePosixPath(name).suffix.lower() in STYLE_SUFFIXES | {".pcss", ".sss"}
            or PurePosixPath(name).name.startswith(("postcss.config.", ".postcssrc"))
            or is_theme_path(name)
        )
        package = PurePosixPath(name).name in (
            DEPENDENCY_MANIFEST_FILES | PACKAGE_MANIFESTS | {"npm-shrinkwrap.json"}
        )
        if kind := "blocks" if design or (kept and style) else "held" if kept else "":
            first[kind] = first[kind] or name
        if style or package:
            first["style"] = first["style"] or name
        if kept:
            rewritten.append(name)
    if not first["style"]:
        first["style"] = _motion_source(root, base, tip, rewritten)
    return BranchChange(**first)


def _changed_files(root: Path, base: str, tip: str) -> list[tuple[str, str]] | None:
    """The status line and the name of each file that differs from the base, at the tip or in the checkout, or None when git could not list them."""
    from project_files import git_stdout

    changed: list[tuple[str, str]] = []
    for ends in ([base, tip], [base]):
        raw = git_stdout(
            root,
            *("diff", "--raw", "--no-renames", "--ignore-submodules=none", "-z"),
            *ends,
            "--",
        )
        if raw is None:
            return None
        parts = raw.split("\0")
        changed += zip(parts[::2], parts[1::2], strict=False)
    return changed


def _style_lines(text: bytes) -> list[bytes]:
    return [line.strip() for line in text.splitlines() if STYLE_LINE.search(line)]


def _motion_source(root: Path, base: str, tip: str, names: list[str]) -> str:
    """The first of these changed files that can have taken the guard away: it holds a reduced-motion rule at the base, in any code form, or the tip or the checkout has other style import lines than the base, or another number of comment openers in a file with such a line."""
    from plan_texts import batch_git_blobs

    listed = [name for name in names if "\n" not in name]
    held = batch_git_blobs(
        root, [f"{end}:{name}" for end in (base, tip) for name in listed]
    )
    for name in listed:
        before = held.get(f"{base}:{name}") or b""
        if MOTION_WORDS.search(before):
            return name
        lines = _style_lines(before)
        openers = len(COMMENT_OPENERS.findall(before))
        path = root / name
        ends = (
            held.get(f"{tip}:{name}") or b"",
            path.read_bytes() if path.is_file() else b"",
        )
        if any(
            _style_lines(text) != lines
            or (lines and len(COMMENT_OPENERS.findall(text)) != openers)
            for text in ends
        ):
            return name
    return ""


def _frame(record: Mapping[str, object]) -> list[Fault]:
    """Each finding of the shared frame: a rule whose label names the one faulty element, on a label that the capture saw only in one shared part. The reduced-motion run comes after the capture noted its parts, so its findings count for none."""
    measured = record.get("measured")
    parts = measured.get("shared_parts") if isinstance(measured, dict) else None
    if not isinstance(parts, dict):
        return []
    return [
        Fault(
            json.dumps([part, item], sort_keys=True),
            f"{_name(item)} in the {part}",
            item,
            str(part),
        )
        for item in cast(list[dict[str, object]], record.get("findings") or [])
        if item.get("rule") in SHARED_RULES
        and not STATE_FACTS & item.keys()
        and item.get("why") != "reduced-motion"
        and (part := parts.get(str(item.get("at"))))
    ]


def _spots(record: Mapping[str, object], item: Mapping[str, object]) -> int:
    """On how many elements the capture saw this finding, with these facts; the findings name equal ones once."""
    measured = record.get("measured")
    counts = measured.get("spot_counts") if isinstance(measured, dict) else None
    if not isinstance(counts, dict):
        return 1
    seen = {
        json.dumps(json.loads(key), sort_keys=True): int(n) for key, n in counts.items()
    }
    return seen.get(json.dumps(item, sort_keys=True), 1)


def _motions(record: Mapping[str, object]) -> set[str] | None:
    """The ways the page of the capture moves, or None when the record does not list them."""
    measured = record.get("measured")
    listed = measured.get("motions") if isinstance(measured, dict) else None
    return set(map(str, listed)) if isinstance(listed, list) else None


def _part_areas(record: Mapping[str, object]) -> dict[str, list[tuple[int, ...]]]:
    """The areas of the shared parts of each kind, by their place."""
    measured = record.get("measured")
    rows = measured.get("part_boxes") if isinstance(measured, dict) else None
    areas: dict[str, list[tuple[int, ...]]] = {}
    for row in cast(list[list[object]], rows or []):
        areas.setdefault(str(row[0]), []).append(tuple(cast(list[int], row[1:5])))
    for found in areas.values():
        found.sort(key=lambda area: (area[1], area[0]))
    return areas


def _equal_parts(
    evidence: Path, record: Mapping[str, object], other: Mapping[str, object]
) -> set[str]:
    """The kinds of shared part that both captures show with equal boxes and equal pixels."""
    from look_region import NOT_CUT, Scan, picture_of, same_area, view_of

    if record.get("unmoved") is not True or other.get("unmoved") is not True:
        return set()
    head, base = view_of(record), view_of(other)
    after, before = picture_of(evidence, record), picture_of(evidence, other)
    if not (head and base and after and before):
        return set()
    if (head[0][0], base[0][0]) != (after.width, before.width):
        return set()

    def inside(
        view: Mapping[str, list[tuple[int, int, int, int, str, str]]],
        area: tuple[int, ...],
    ) -> list[tuple[object, ...]]:
        left, top, width, height = area
        return sorted(
            (name, x - left, y - top, w, h, "" if cut in NOT_CUT else cut, cover)
            for name, boxes in view.items()
            for x, y, w, h, cut, cover in boxes
            if left - 1 <= x
            and top - 1 <= y
            and x + w <= left + width + 1
            and y + h <= top + height + 1
        )

    def drawn(
        area: tuple[int, ...], picture: Scan, window: int
    ) -> tuple[int, int, int, int]:
        """Where the picture of a long page draws a fixed bar of the lower half of its window: in its last window, which holds no part below the window."""
        left, top, width, height = area
        if not (top < window and window / 2 < top + height / 2):
            return area[0], area[1], area[2], area[3]
        down = max(0, picture.height - window)
        return left, top + down, width, min(height, window - top) if down else height

    def equal(kind: str, mine: tuple[int, ...], theirs: tuple[int, ...]) -> bool:
        x, y, width, height = mine
        left, top, wide, high = theirs
        was, now = drawn(theirs, before, base[0][1]), drawn(mine, after, head[0][1])
        return (
            (x, width, height) == (left, wide, high)
            and (kind == "footer" or y == top)
            and inside(head[1], mine) == inside(base[1], theirs)
            and same_area(before, after, (left, top, wide, high), (x, y, width, height))
            and ((was, now) == (theirs, mine) or same_area(before, after, was, now))
        )

    old = _part_areas(other)
    return {
        kind
        for kind, areas in _part_areas(record).items()
        if len(areas) == len(old.get(kind, []))
        and all(equal(kind, *pair) for pair in zip(areas, old[kind], strict=True))
    }


def _base_faults(
    commits: tuple[Path, str, str],
    evidence: Path,
    record: Mapping[str, object],
    edited: str,
    shared: Counter[str],
    guard: bool,
) -> tuple[Counter[str], bool]:
    """What the base captures of other routes at the width of the record show: the faults of `shared`, each as often as the one capture that shows it most, and, when `guard` asks for it, whether one lacks the reduced-motion guard and moves in each way this page does. With an `edited` file that the base holds, a capture shows only the faults of the parts that it has equal to this page."""
    from capture_fresh import newest_captures

    root, base, tip = commits
    others = (
        other
        for _, other in clean_records(evidence)
        if other.get("width") == record.get("width")
        and other.get("route")
        and other.get("route") != record.get("route")
    )
    moves = _motions(record) if guard else None
    found: Counter[str] = Counter()
    unmoving = False
    for other in newest_captures(root, base, tip, others, require_ancestor=True):
        faults = [
            fault
            for fault in _frame(other)
            if fault.key in shared
            and _spots(record, fault.item) <= _spots(other, fault.item)
        ]
        if edited and faults:
            equal = _equal_parts(evidence, record, other)
            faults = [fault for fault in faults if fault.part in equal]
        found |= Counter(fault.key for fault in faults)
        theirs = _motions(other)
        unmoving = unmoving or bool(
            moves
            and theirs is not None
            and moves <= theirs
            and any(
                item.get("rule") == GUARD_RULE
                for item in cast(list[dict[str, object]], other.get("findings") or [])
            )
        )
    return found, unmoving
