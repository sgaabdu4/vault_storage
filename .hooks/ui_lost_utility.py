"""Spacing utilities that lose to an unlayered rule of another class on the same element. Tailwind layers every utility, so any unlayered rule wins whatever its load order. Only the full check loads this module."""

import re
from pathlib import Path

from ui_css_imports import (
    CSS_COMMENT,
    css_entrypoint_orders,
    css_import_targets,
    package_dir,
)

LAYERED_UTILITIES = re.compile(
    r"""@import\s+(?:url\(\s*)?["']tailwindcss["'](?![^;]*\bimportant\b)"""
)
CLASS_ATTR = re.compile(
    r"""(?<![\w-])(?:className|class)\s*=\s*\{?\s*(["'`])([^"'`]+)\1"""
)
LAYER_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?["'][^"']+["']\s*\)?\s*layer\b""")
SPACING_UTILITY = re.compile(
    r"-?(p|m)([xytrblse]?)-(?:\d+(?:\.\d+)?|px|auto|\[[^\]]+\]|\([^)]+\))"
)
FAMILIES = {"p": "padding", "m": "margin"}
EVERY_SIDE = frozenset(("top", "right", "bottom", "left", "inline-start", "inline-end"))
SIDES = {
    "": EVERY_SIDE,
    "x": frozenset(("left", "right", "inline-start", "inline-end")),
    "y": frozenset(("top", "bottom")),
    "t": frozenset(("top",)),
    "r": frozenset(("right",)),
    "b": frozenset(("bottom",)),
    "l": frozenset(("left",)),
    "s": frozenset(("inline-start",)),
    "e": frozenset(("inline-end",)),
}
SPACING_PROPERTY = re.compile(
    r"(padding|margin)(?:-(top|right|bottom|left|inline|block)(?:-(start|end))?)?"
)
LOGICAL = {
    ("inline", ""): SIDES["x"],
    ("block", ""): SIDES["y"],
    ("inline", "start"): SIDES["s"],
    ("inline", "end"): SIDES["e"],
    ("block", "start"): SIDES["t"],
    ("block", "end"): SIDES["b"],
}
BLOCK_MARK = re.compile(r"[{};]")
INNER_BLOCK = re.compile(r"\{[^{}]*\}")
ONE_CLASS = re.compile(r"\.([\w-]+)")
CLASS_WORD = re.compile(r"[A-Za-z_][\w-]*")
LOST_STEP = "Put the value in that rule, or move the rule into `@layer components`."


def unlayered_rules(text: str) -> list[tuple[str, str]]:
    """Each top-level rule, as (selector list, declarations); a rule inside `@layer`, `@media` or another rule has a scope that a class list cannot show."""
    found: list[tuple[str, str]] = []
    stack: list[tuple[str, int]] = []
    last = 0
    for mark in BLOCK_MARK.finditer(text):
        if mark[0] == "{":
            stack.append((text[last : mark.start()].strip(), mark.end()))
        elif mark[0] == "}" and stack:
            prelude, start = stack.pop()
            if not stack and not prelude.startswith("@"):
                body = text[start : mark.start()]
                while (own := INNER_BLOCK.sub(";", body)) != body:
                    body = own
                found.append((prelude, body))
        last = mark.end()
    return found


def spacing_sides(body: str) -> set[tuple[str, str]]:
    """The (family, side) pairs that the padding and margin declarations of a rule set."""
    found: set[tuple[str, str]] = set()
    for part in body.split(";"):
        if hit := SPACING_PROPERTY.fullmatch(part.partition(":")[0].strip().lower()):
            family, side, end = hit[1], hit[2] or "", hit[3] or ""
            sides = LOGICAL.get((side, end)) or (
                frozenset((side,)) if side else EVERY_SIDE
            )
            found.update((family, each) for each in sides)
    return found


def layered_files(files: list[Path], texts: dict[Path, str]) -> set[Path]:
    """The stylesheets that an `@import ... layer(...)` puts in a layer, with every file they import."""
    by_resolved = {path.resolve(): path for path in files}
    layered = {
        target
        for path in files
        for hit in LAYER_IMPORT.finditer(texts[path])
        for target in css_import_targets(path, hit[0], by_resolved)
    }
    waiting = list(layered)
    while waiting:
        for target in css_import_targets(
            path := waiting.pop(), texts[path], by_resolved
        ):
            if target not in layered:
                layered.add(target)
                waiting.append(target)
    return layered


def class_properties(
    root: Path, files: list[Path], texts: dict[Path, str]
) -> dict[str, list[tuple[str, set[tuple[str, str]]]]]:
    """For each class with an unlayered one-class rule in a build that layers its Tailwind utilities: the stylesheet and the spacing sides of each such rule."""
    found: dict[str, list[tuple[str, set[tuple[str, str]]]]] = {}
    layered = layered_files(files, texts)
    for group in css_entrypoint_orders(files, texts):
        if not any(LAYERED_UTILITIES.search(texts[path]) for path in group):
            continue
        for path in group:
            if path in layered:
                continue
            for selectors, body in unlayered_rules(texts[path]):
                if not (props := spacing_sides(body)):
                    continue
                for selector in selectors.split(","):
                    if one := ONE_CLASS.fullmatch(selector.strip()):
                        found.setdefault(one[1], []).append(
                            (path.relative_to(root).as_posix(), props)
                        )
    return found


def lost_utilities(
    line: str,
) -> list[tuple[str, str, frozenset[str], list[str]]]:
    """Each spacing utility of a class attribute that also holds another class, as (utility, property family, sides, other classes)."""
    found: list[tuple[str, str, frozenset[str], list[str]]] = []
    for attr in CLASS_ATTR.finditer(line):
        tokens = attr[2].split()
        utilities = {
            token: (FAMILIES[hit[1]], SIDES[hit[2]])
            for token in tokens
            if (hit := SPACING_UTILITY.fullmatch(token.rpartition(":")[2]))
        }
        others = [
            token
            for token in tokens
            if token not in utilities and CLASS_WORD.fullmatch(token)
        ]
        found.extend(
            (token, family, sides, others)
            for token, (family, sides) in utilities.items()
            if others
        )
    return found


def lost_utility_whole(
    root: Path, texts: dict[str, str], names: list[str]
) -> list[str]:
    """Each spacing utility in the judged screen files that an unlayered rule of another class on the same element overrides. Unlayered utility builds and compound selectors are not checked."""
    from ui_rules import MARKUP_TOKEN_SUFFIXES, _css_files

    marked = {
        (name, number): hits
        for name in names
        if name.endswith(MARKUP_TOKEN_SUFFIXES)
        for number, text in enumerate(texts[name].splitlines(), 1)
        if "class" in text and (hits := lost_utilities(text))
    }
    entries = [name for name in texts if name.endswith(".css")]
    rules: dict[Path, dict[str, list[tuple[str, set[tuple[str, str]]]]]] = {}
    found: list[str] = []
    for (name, number), hits in marked.items():
        package = package_dir(root, name)
        if package not in rules:
            files = _css_files(root, package, entries)
            css = {
                path: CSS_COMMENT.sub("", texts[path.relative_to(root).as_posix()])
                for path in files
            }
            rules[package] = class_properties(root, files, css)
        found.extend(
            lost_text(f"{name}:{number}", utility, family, sides, other, sheet, props)
            for utility, family, sides, others in hits
            for other in others
            for sheet, props in rules[package].get(other, [])
            if any((family, side) in props for side in sides)
        )
    return found


def lost_text(
    place: str,
    utility: str,
    family: str,
    sides: frozenset[str],
    other: str,
    sheet: str,
    props: set[tuple[str, str]],
) -> str:
    """The refusal for one utility; a rule that sets only some of its sides names them."""
    lost = sorted(side for side in sides if (family, side) in props)
    names = ", ".join(f"{family}-{side}" for side in lost)
    whole = len(lost) == len(sides)
    return (
        f"{place}: `{utility}` sets {family}, but the unlayered `.{other}` rule in {sheet} "
        f"sets {'it' if whole else names} too and wins over every Tailwind utility, so "
        f"`{utility}` {'does nothing' if whole else 'does not set ' + names}. {LOST_STEP}"
    )
