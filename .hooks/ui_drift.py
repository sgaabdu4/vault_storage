"""One repeated part drawn the same way on every captured screen, and a shared library change shown on more than one screen."""

import fnmatch
import json
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import cast

TOLERANCE_PX = 1
PROPERTIES = ("padding", "gap", "radius", "offset")


def measured_parts(record: Mapping[str, object]) -> list[Mapping[str, object]]:
    measured = record.get("measured")
    parts = measured.get("parts") if isinstance(measured, dict) else None
    return cast(list[Mapping[str, object]], parts) if isinstance(parts, list) else []


def values_of(part: Mapping[str, object], name: str) -> list[float | None]:
    value = part.get(name)
    return cast(list[float | None], value if isinstance(value, list) else [value])


Slots = dict[tuple[str, int], set[float]]
OldPair = Callable[[object, Mapping[str, Slots], set[tuple[str, int]]], bool]


def slot_values(parts: Sequence[Mapping[str, object]]) -> Slots:
    slots: Slots = {}
    for part in parts:
        for name in PROPERTIES:
            for index, value in enumerate(values_of(part, name)):
                if value is not None:
                    slots.setdefault((name, index), set()).add(value)
    return slots


def lone_value(own: set[float], other: set[float]) -> tuple[float, float] | None:
    """The first value of `own` more than 1px from every value of `other`, with the nearest value of `other`."""
    ordered = sorted(other)
    for value in sorted(own):
        at = bisect_left(ordered, value)
        near = min(ordered[max(at - 1, 0) : at + 1], key=lambda y: abs(value - y))
        if abs(value - near) > TOLERANCE_PX:
            return value, near
    return None


def slot_drift(own: Slots, other: Slots) -> list[tuple[str, int, float, float]]:
    """Each slot where neither picture's values lie within the other's, with a value of `own` that `other` lacks and its nearest value there; a slot that one picture does not hold is not compared."""
    hits: list[tuple[str, int, float, float]] = []
    for (name, index), values in own.items():
        theirs = other.get((name, index))
        if (
            theirs
            and (hit := lone_value(values, theirs))
            and lone_value(theirs, values)
        ):
            hits.append((name, index, *hit))
    return hits


def _sides_text(kind: str, indexes: Sequence[int]) -> str:
    if kind != "padding" or len(indexes) >= 4:
        return ""
    from ui_spacing import SIDES

    names = [SIDES[index] for index in indexes]
    return " " + (f"{', '.join(names[:-1])} and {names[-1]}" if names[1:] else names[0])


def part_for(
    parts: Sequence[Mapping[str, object]], name: str, index: int, value: float
) -> Mapping[str, object]:
    return next(
        part for part in parts if values_of(part, name)[index : index + 1] == [value]
    )


def _part_label(part: Mapping[str, object]) -> str:
    return f"{part.get('at')} `{part['selector']}`"


def _drift_line(
    first: str,
    second: str,
    width: object,
    first_parts: Sequence[Mapping[str, object]],
    second_parts: Sequence[Mapping[str, object]],
    hits: Sequence[tuple[str, int, float, float]],
) -> str:
    by_pair: dict[tuple[str, str], dict[tuple[str, float, float], list[int]]] = {}
    for kind, index, a, b in hits:
        pair = (
            _part_label(part_for(first_parts, kind, index, a)),
            _part_label(part_for(second_parts, kind, index, b)),
        )
        by_pair.setdefault(pair, {}).setdefault((kind, a, b), []).append(index)
    clauses = [
        f"({fl} and {sl}) with "
        + " and ".join(
            f"{kind}{_sides_text(kind, indexes)} {a:g} against {b:g}"
            for (kind, a, b), indexes in items.items()
        )
        for (fl, sl), items in by_pair.items()
    ]
    return (
        f"{first} and {second} draw the same part {' and '.join(clauses)} "
        f"(limit {TOLERANCE_PX} px) at {width} px; "
        "use one part on both screens, or give one of them a different region, structure, border or background"
    )


def drift_problem(
    records: Sequence[Mapping[str, object]], old: OldPair | None = None
) -> list[str]:
    """One line for each part that two records at one width draw with lengths where neither record's set lies within 1px of the other's, by width and part, naming the first two images that differ, both elements and selectors for each drifted measurement, each such length once, and the 1 px limit; parts match when region, tag and role, list container, lead size (a first child with no text, or a picture before the first text), line count, control count, child tags (a run of one tag counts once), an own border or background and the largest shown text size match, and siblings that differ inside one record or a list with fewer cells are not drift. A pair that `old` accepts is passed over: it gets the part key, the slot values of both images and the drifted slots."""
    seen: dict[tuple[object, str], dict[str, list[Mapping[str, object]]]] = {}
    for record in records:
        for part in measured_parts(record):
            key = (record.get("width"), json.dumps(part.get("key")))
            seen.setdefault(key, {}).setdefault(str(record["image"]), []).append(part)
    lines: list[str] = []
    for (width, _), pictures in sorted(seen.items(), key=lambda item: str(item[0])):
        images = list(pictures)
        slots = {image: slot_values(pictures[image]) for image in images}
        for index, first in enumerate(images):
            for second in images[index + 1 :]:
                if not (hits := slot_drift(slots[first], slots[second])) or (
                    old
                    and old(
                        pictures[first][0].get("key"),
                        {image: slots[image] for image in (first, second)},
                        {(name, side) for name, side, *_ in hits},
                    )
                ):
                    continue
                lines.append(
                    _drift_line(
                        first, second, width, pictures[first], pictures[second], hits
                    )
                )
                break
            else:
                continue
            break
    return lines


def library_file(root: Path, visible: Iterable[str]) -> str | None:
    """The first visible changed file in the shared UI library, whose change shows on every screen that uses it."""
    from capture_fresh import ui_patterns

    patterns = ui_patterns(root, "ui_library")
    return next(
        (
            name
            for name in sorted(visible)
            if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)
        ),
        None,
    )


def library_problem(
    hit: str | None,
    routes: Sequence[str] | None,
    records: Sequence[Mapping[str, object]],
    named: Collection[str] = (),
) -> str | None:
    """A visible change to a shared library file `hit` shows on many screens: the Surface of the visual plan names 2 or more routes, and each has a capture. `routes` is None when no visual plan judges the change; a route in `named` is left out, as another line of the same refusal names it."""
    if routes is None or hit is None:
        return None
    from ui_proof import Problem, on_route, problem_text

    if len(routes) < 2:
        return (
            f"{hit} is in the shared UI library, so the change shows on many screens; "
            "the plan's Surface must name 2 or more routes, and each needs a `browser capture`"
        )
    return problem_text(
        "the shared UI library rule",
        [
            Problem(
                route,
                f"{hit} is in the shared UI library, but no capture shows the route {route}; capture every route that the plan's Surface names",
            )
            for route in routes
            if route not in named
            and not any(
                on_route(str(record.get("route", "")), route) for record in records
            )
        ],
    )


def current_records(
    root: Path, head: str, evidence: Path, *, allow_dirty: bool = False
) -> list[Mapping[str, object]]:
    """The browser records of the evidence folder that count at the head."""
    from capture_fresh import ask_changes, capture_current
    from ui_proof import browser_record_files

    records = [record for _, record in browser_record_files(evidence)]
    ask_changes(root, {str(record.get("commit")) for record in records}, head)
    return [
        record
        for record in records
        if capture_current(root, record, head, allow_dirty=allow_dirty)
    ]


def screens_problem(
    root: Path,
    head: str,
    evidence: Path,
    library: str | None,
    routes: Sequence[str] | None,
    point: Callable[[], str] | None = None,
    *,
    allow_dirty: bool = False,
    named: Collection[str] = (),
) -> str | None:
    """The drift between the current captures that is not old at the branch point `point` (see `look_skipped.new_drift`), then the library route rule for the changed library file `library`, without the routes in `named`."""
    records = current_records(root, head, evidence, allow_dirty=allow_dirty)
    drift = drift_problem(records)
    if drift and point and (base := point()):
        from look_skipped import new_drift

        drift = new_drift((root, base, head), evidence, records)
    problems = [
        *drift,
        library_problem(library, routes, records, named),
    ]
    return "\n".join(filter(None, problems)) or None
