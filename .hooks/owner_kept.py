"""Two filled buttons that the person approved: a measured `competing-buttons` finding that a Decision line of the branch answers does not count (#1917)."""

from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from look_dispute import Owner

RULE = "competing-buttons"
# A phrase that can only mean every named button: `filled` alone also fits a choice of one.
FILLS = frozenset({"both filled", "all filled"})
JOIN = " + "


def _findings(record: Mapping[str, object]) -> list[dict[str, object]]:
    return cast(list[dict[str, object]], record.get("findings") or [])


def readings(key: str, names: frozenset[str]) -> Iterator[list[str]]:
    """Each way to read the key `A + B` as a list of these names; a name can hold the joint itself."""
    if key in names:
        yield [key]
    at = key.find(JOIN)
    while at != -1:
        if key[:at] in names:
            for rest in readings(key[at + len(JOIN) :], names):
                yield [key[:at], *rest]
        at = key.find(JOIN, at + 1)


def all_named(key: str, names: frozenset[str]) -> bool:
    """True when each button of the key is one of the names; buttons that share a name need a line about that name alone."""
    return any(
        len(set(found)) == len(found) or names == set(found)
        for found in readings(key, names)
    )


def kept_names(owner: "Owner", route: str) -> frozenset[str]:
    """The button names of a Decision line that says all of them stay filled on this route, or none: the choice holds one of `FILLS`, and no quote holds a word of refusal."""
    from decision_lines import (
        DECISION_ROUTE,
        HOME,
        exact_route,
        folded,
        normal,
        refuses,
    )

    said = [found for text in owner.said for found in DECISION_ROUTE.findall(text)]
    pages = [
        each
        for each in owner.routes
        if exact_route(route, each)
        and (each == HOME or folded(each) in map(folded, said))
    ]
    if not (route and pages and owner.proven and FILLS & owner.names) or any(
        refuses(normal(text), owner.names) for text in owner.said
    ):
        return frozenset()
    return owner.names - FILLS - {folded(each) for each in owner.routes}


def without_kept(
    root: Path, head: str, record: Mapping[str, object]
) -> Mapping[str, object]:
    """The record without each finding about filled buttons that the person's yes keeps: a Decision line at `head` that can answer (see `look_dispute.owners`) and names each button, one of `FILLS` and the exact route."""
    if not any(item.get("rule") == RULE for item in _findings(record)):
        return record
    from decision_lines import folded
    from look_dispute import branch_owners

    route = str(record.get("route") or "")
    names = [kept_names(owner, route) for owner in branch_owners(root, head)]
    left = [
        item
        for item in _findings(record)
        if item.get("rule") != RULE
        or not any(all_named(folded(str(item.get("at"))), each) for each in names)
    ]
    return {**record, "findings": left}


def ask_text(record: Mapping[str, object]) -> str:
    """What to do when the person approved the filled buttons of a finding that is left, or an empty text."""
    pairs = [str(item.get("at")) for item in _findings(record) if item["rule"] == RULE]
    if not pairs:
        return ""
    return (
        f". If the person approved these buttons as filled ({'; '.join(dict.fromkeys(pairs))}), "
        "keep the approved design: ask them one question that names each button, says "
        "`both filled` (`all filled` for three or more) and names the route, and write a Decision line in the plan's ux_reference that "
        "holds each button, that phrase and the route in backticks, the question and their yes"
    )
