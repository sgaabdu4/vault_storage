"""HE-UI-SOURCE: the names that a script exports in a line of its own, after or before it declares them. Loaded only for a script of a shared library."""

import re

from ui_library import COMPONENT_NAME, _code

EXPORT_LIST = re.compile(r"^export\s*\{([^}]*)\}(?!\s*from\b)", re.MULTILINE)
EXPORT_DEFAULT = re.compile(
    r"^export\s+default\s+([A-Z]\w*)[ \t\r]*(?:;|$|(?:as|satisfies)\b)", re.MULTILINE
)
SCRIPT_DECLARED = re.compile(
    r"^(?:async\s+)?(?:function\b\s*\*?|class\b|const\b|let\b|var\b)\s*(\w+)",
    re.MULTILINE,
)
LATER = re.compile(r"^export\s*(?:\{|default\s)", re.MULTILINE)


def named_items(clause: str) -> list[tuple[str, str]]:
    """Each name of a `{ a, b as c }` list with the name that it gets; a type gets none."""
    items = [item.split() for item in clause.split(",")]
    return [(item[0], item[-1]) for item in items if item and item[0] != "type"]


def listed_exports(code: str) -> list[tuple[str, str]]:
    """The own name and the exported name of each item in the `export { a, b as c }` lists of a script."""
    return [pair for hit in EXPORT_LIST.findall(code) for pair in named_items(hit)]


def exported_later(text: str) -> list[tuple[str, int]]:
    """The parts that a script declares first and exports in a line of its own; one declaration is one part, with its own name when a screen can import that one."""
    if not LATER.search(text):
        return []
    code = _code(text)
    names = {local: local for local in EXPORT_DEFAULT.findall(code)}
    for local, own in listed_exports(code):
        if own in ("default", local) and COMPONENT_NAME.fullmatch(local):
            names[local] = local
        elif COMPONENT_NAME.fullmatch(own):
            names.setdefault(local, own)
    starts: dict[str, int] = {}
    for hit in SCRIPT_DECLARED.finditer(text) if names else ():
        starts.setdefault(hit[1], hit.start())
    return [(own, starts[local]) for local, own in names.items() if local in starts]
