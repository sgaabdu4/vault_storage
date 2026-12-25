"""The text of `hard-eng.gates.json` after setup or an update: each part that did not change keeps its old text, so a branch that adds to its own list rebases over it."""

import json
from collections.abc import Callable
from difflib import SequenceMatcher
from functools import partial
from pathlib import Path
from typing import NamedTuple

from gate_config import json_file
from json_layout import json_layout, json_text

GATES_FILE = "hard-eng.gates.json"
DECODER = json.JSONDecoder()
Layout = tuple[str, int, int]


class Member(NamedTuple):
    gap: str
    name: str
    value: object
    text: str


def _skip(text: str, at: int) -> int:
    """The place after the spaces, commas and colons at this place."""
    while at < len(text) and text[at] in " \t\r\n,:":
        at += 1
    return at


def members(text: str) -> tuple[list[Member], str]:
    """The members of an object or list, each with the text before it, and the text after the last one."""
    found: list[Member] = []
    at = 1
    while text[start := _skip(text, at)] not in "]}":
        begin = start
        if text[0] == "{":
            begin = _skip(text, DECODER.raw_decode(text, start)[1])
        value, end = DECODER.raw_decode(text, begin)
        found.append(Member(text[at:start], text[start:begin], value, text[begin:end]))
        at = end
    return found, text[at:]


def _pairs(old: list[Member], new: object) -> list[tuple[Member | None, str, object]]:
    """Each new member with the old one that it had: by key in an object, by equal text order in a list."""
    if isinstance(new, dict):
        named = {json.loads(member.name.rstrip(" \t\r\n:")): member for member in old}
        return [
            (named.get(key), f"{json.dumps(key)}: ", value)
            for key, value in new.items()
        ]
    assert isinstance(new, list)
    before = [json.dumps(member.value) for member in old]
    after = [json.dumps(value) for value in new]
    found: list[tuple[Member | None, str, object]] = []
    matcher = SequenceMatcher(None, before, after, autojunk=False)
    for _, start, stop, first, last in matcher.get_opcodes():
        held = [*old[start:stop], *[None] * (last - first)]
        found += [
            (member, "", value)
            for member, value in zip(held, new[first:last], strict=False)
        ]
    return found


def _writer(
    gap: str, name: str, comma: bool, layout: Layout
) -> Callable[[object], str]:
    """The written layout for a member on its own line; one line of text for a member inside a line."""
    if "\n" not in gap:
        return json.dumps
    line = gap.rpartition("\n")[2]
    indent = line[: len(line) - len(line.lstrip())]
    used = len((line + name).expandtabs(layout[1])) + comma
    return partial(json_text, layout=layout, indent=indent, used=used)


def _objects(value: object) -> int:
    if isinstance(value, dict):
        return bool(value) + sum(map(_objects, value.values()))
    return sum(map(_objects, value)) if isinstance(value, list) else 0


def _outgrown(member: Member, value: object, line: str, layout: Layout) -> bool:
    """Whether a one-line member no longer fits its line, or holds a new object, which a formatter lays out in its own way."""
    _, tab, width = layout
    old, new = (len(text.expandtabs(tab)) for text in (member.text, line))
    return "\n" not in member.text and (
        old <= width < new or _objects(member.value) < _objects(value)
    )


def edited(
    text: str, old: object, new: object, write: Callable[[object], str], layout: Layout
) -> str:
    """The new value: its old text when it is equal, the written layout when the old text had it, else the old text with only the changed members edited."""
    if json.dumps(old) == json.dumps(new):
        return text
    if type(old) is not type(new) or not isinstance(new, (dict, list)) or not new:
        return write(new)
    held, closing = members(text)
    if not held or write(old) == text:
        return write(new)
    opening = held[0].gap
    more = held[-1].gap if len(held) > 1 else "," + (opening or " ")
    pairs, body = _pairs(held, new), ""
    for index, (member, name, value) in enumerate(pairs):
        gap = member.gap if member and member is not held[0] else more
        gap = gap if index else opening
        name = member.name if member else name
        inner = _writer(gap, name, index < len(pairs) - 1, layout)
        body += gap + name
        part = edited(member.text, member.value, value, inner, layout) if member else ""
        if member and "\n" in gap:
            start = (gap.rpartition("\n")[2] + name).expandtabs(layout[1])
            comma = "," * (index < len(pairs) - 1)
            if _outgrown(member, value, start + part + comma, layout):
                part = ""
        body += part or inner(value)
    return text[0] + body + closing


def gates_text(root: Path, text: str, config: object) -> str:
    """The gates file for this configuration, made from its old text."""
    old = json.loads(text)
    if "\n" not in text.strip() or text == json_file(root, old):
        return json_file(root, config)
    unit, tab, width = json_layout(root)
    start, end = _skip(text, 0), len(text.rstrip())
    held, _ = members(text[start:end])
    own = held[0].gap.rpartition("\n")[2] if held and "\n" in held[0].gap else unit
    layout = (own, tab, width)
    write = partial(json_text, layout=layout)
    return (
        text[:start] + edited(text[start:end], old, config, write, layout) + text[end:]
    )


def plan_gates(root: Path, config: object, changes: dict[str, str]) -> None:
    """Plan the gates file when it changed: a regenerated file is written whole."""
    if GATES_FILE in changes:
        changes[GATES_FILE] = json_file(root, config)
        return
    text = (root / GATES_FILE).read_text()
    if config != json.loads(text):
        changes[GATES_FILE] = gates_text(root, text, config)


def without_workflow_gates(root: Path, changes: dict[str, str | None]) -> str | None:
    """The planned gates file without the workflow gates the project lacks, while no workflow file exists."""
    planned = changes.get(GATES_FILE)
    workflows = root / ".github/workflows"
    if (
        planned is None
        or not any(name.startswith(".github/workflows/") for name in changes)
        or any(path.is_file() for path in workflows.rglob("*"))
    ):
        return None
    config = json.loads(planned)
    held = {
        gate["name"] for gate in json.loads((root / GATES_FILE).read_text())["shared"]
    }
    config["shared"] = [
        gate
        for gate in config["shared"]
        if gate.get("role") not in {"workflows", "ci-security"} or gate["name"] in held
    ]
    return gates_text(root, planned, config)
