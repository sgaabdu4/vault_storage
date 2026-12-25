"""HE-UI-SOURCE: a page style that changes a library part, and many paint rules under one root switch over the parts. Only the full check loads this module."""

import re
from dataclasses import dataclass, field
from pathlib import Path

from ui_atomic import (
    CLASS_STRING,
    _resolve_relative,
    _toggle_span,
    exposed_layout_classes,
)
from ui_css_imports import package_dir
from ui_exempt import QUOTED
from ui_library import FILE_PARTS, component_files, parts_by_language
from ui_raw import STYLE_SUFFIXES, kebab
from ui_rules import STRING_TOKEN, TEMPLATE_EXPR
from ui_whole import IMPORT_CLAUSE, _import_target, inside, without_block_comments

MANY_RULES = 10
SHOWN_FILES = 5
MOST_SELECTORS = 1000
DEEPEST_BLOCK = 30
PAINT = r"color|fill|stroke|background(?:-[\w-]+)?|border(?!-(?:collapse|spacing)\b)(?:-[\w-]+)?|box-shadow"
PAINT_PROPERTY = re.compile(PAINT)
LOOK_PROPERTY = re.compile(
    rf"{PAINT}|padding(?:-[\w-]+)?|font(?:-[\w-]+)?|letter-spacing|line-height"
    r"|text-(?:transform|shadow|decoration(?:-[\w-]+)?)"
)
PARENS = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
MARK = re.compile(rf"{QUOTED}|#\{{[^{{}}]*\}}|[{{}};]")
LINE_COMMENT = re.compile(r"(?<![:\w\"'(])//[^\n]*")
OTHER_MEDIUM = re.compile(r"@media\b.*\b(?:print|forced-colors)\b", re.DOTALL)
NO_ELEMENT = re.compile(
    r"@(?:-\w+-)?(?:keyframes|font-face|page|property|mixin|function|at-root)\b"
    r"|[.#][\w-]+\s*\("
)
LIST_ITEM = re.compile(rf"(?:[^,(]|{PARENS}|\()+")
FUNCTIONAL = re.compile(rf":[\w-]+{PARENS}")
COMPOUND = re.compile(r"(?:\[[^\]]*\]|\\.|[^\s>+~\[\]\\])+")
ATTRIBUTE = re.compile(
    r"\[\s*([\w-]+)\s*(?:[~|^$*]?=\s*[\"']?([^\"'\]]*)[\"']?[^\]]*)?\]"
)
CLASS_NAME = re.compile(r"\.((?:\\.|[\w-])+)")
ROOT = re.compile(r"(?:html|body|:root)(?![\w-])")
THEME_WORD = re.compile(
    r"dark|light|contrast|(?<![a-z])(?:dir|rtl|ltr|lang|locale)(?![a-z])", re.IGNORECASE
)
ROOT_TAG = re.compile(r"<(?:html|body)\b")
ROOT_SCRIPT = re.compile(r"\b(?:documentElement|document\.body)\b([^;\n]*)")
DATASET = re.compile(r"\bdataset\.(\w+)")
DATA_NAME = re.compile(r"(?<![\w-])data-[\w-]+")
TAG_TOKEN = re.compile(
    rf"{QUOTED}|(?P<open>\{{)|(?P<close>\}})|(?<![\w:-])(?P<class>class(?:Name)?)\s*="
)
OPEN_BRACE = re.compile(r"\s*\{\s*")
BRACES = r"\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}"
CLASS_PLACE = re.compile(
    rf"\bclass(?:Name|List)?\s*=\s*(?:\"[^\"]*\"|'[^']*'|{BRACES}|[\w-]+)"
    rf"|\b(?:cn|cx|clsx|cva|classNames|classnames|twMerge){PARENS}|\bclass:[\w-]+"
)
COMPARED = re.compile(r"[=!]=\s*$")
NAME = re.compile(r"[\w-]+")
BASE_CLASS = re.compile(r"(?<![\w&)\]-])\.([A-Za-z_][\w-]*)")
PART_TAG = re.compile(r"<([A-Z]\w*)")
TYPE_NAME = re.compile(r"[A-Za-z][\w-]*(?=$|[.:\[]|#(?!\{))")
ELEMENT = re.compile(r"<(/?)([A-Za-z_$][\w$.:-]*)")
NO_COMBINATOR = re.compile(r",\s*|\[[^\[\]]*\]|:nth-[\w-]+\([^()]*\)")
COMBINATOR = re.compile(r"[\s>+~]")
PASSED_ON = re.compile(
    r"\b(?:asChild|Slot|Slottable|createElement|cloneElement|styled|dangerouslySetInnerHTML|innerHTML|useRender|render\w*)\b"
    r"|\bchildren\s*\(|\bexport\s*(?:\*|\{[^{}]*\})\s*from\b"
    r"|\b(?:const|let)\s+[A-Z]\w*(?:\s*:[^=;\n]{0,200}|\s*)=\s*(?:[\w.]+\(\s*)?[A-Z](?=\w*[a-z])[\w.]*[ \t]*[,);\n]"
)
HANDED_ON = re.compile(
    r"(?:\b(?:const|let)\s+[A-Z]\w*(?:\s*:[^=;\n]{0,200}|\s*)=|\bexport\s+default\b)"
    r"\s*(?:[\w.]+(?:<[^<>()]{0,200}>)?\(\s*){0,3}([A-Z]\w*)\b(?!\s*[(<.])"
    r"|\bexport\s*\{([^{}]*)\}"
)
CARRIES = re.compile(r"class|\{\s*\.\.\.", re.IGNORECASE)
PART_STEP = (
    "Add a kind to the part in its own file, or use a kind that the part has. "
    "Outside the library, a stylesheet sets only the place of a part, such as its margin."
)
SWITCH_STEP = (
    "Write each part again with the new look in its own rules, then delete these rules. "
    "A theme changes token values under the switch, not parts."
)


@dataclass
class Block:
    """One open `{` of a stylesheet; no selector means that its declarations style no element of a page."""

    line: int
    selectors: list[str]
    properties: list[str] = field(default_factory=list)


@dataclass
class Parts:
    """The library parts of one package: the parts by file, the classes that each part file holds, and those of them in a class attribute or call."""

    named: dict[str, str] = field(default_factory=dict)
    classes: dict[str, set[str]] = field(default_factory=dict)
    placed: dict[str, set[str]] = field(default_factory=dict)
    texts: list[str] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)
    drawn: dict[str, frozenset[str] | None] = field(default_factory=dict)


def nested(outer: list[str], head: str) -> list[str]:
    """The whole selectors of a rule inside others; none past a size that only a file with blocks that never close reaches."""
    items = LIST_ITEM.findall(head)
    inner = [" ".join(item.split()) for item in items if item.strip()]
    if len(outer) > 1 and len(outer) * len(inner) > MOST_SELECTORS:
        return []
    return [
        item.replace("&", parent) if "&" in item else f"{parent} {item}".strip()
        for parent in outer
        for item in inner
    ]


def style_rules(name: str, text: str) -> list[Block]:
    """Each block of a stylesheet that declares something, with its whole selectors and its line; an at-rule block belongs to the rule around it."""
    code = without_block_comments(text)
    if not name.endswith(".css"):
        code = LINE_COMMENT.sub("", code)
    found: list[Block] = []
    stack = [Block(0, [""])]
    last, line = 0, 1
    for mark in MARK.finditer(code):
        if mark[0] not in "{};":
            continue
        chunk = code[last : mark.start()]
        head = chunk.strip()
        start = line + chunk[: len(chunk) - len(chunk.lstrip())].count("\n")
        if mark[0] == "{":
            outer = stack[-1].selectors
            if (
                OTHER_MEDIUM.match(head)
                or NO_ELEMENT.match(head)
                or len(stack) > DEEPEST_BLOCK
            ):
                stack.append(Block(start, []))
            else:
                at_rule = head.startswith("@")
                stack.append(Block(start, outer if at_rule else nested(outer, head)))
        else:
            if ":" in head and not head.startswith("@"):
                stack[-1].properties.append(head.partition(":")[0].strip().lower())
            if mark[0] == "}" and len(stack) > 1:
                block = stack.pop()
                if block.properties and any(block.selectors):
                    found.append(block)
        line += code.count("\n", last, mark.end())
        last = mark.end()
    return found


def compounds(selector: str) -> list[str]:
    return COMPOUND.findall(FUNCTIONAL.sub("", selector))


def classes_of(compound: str) -> set[str]:
    plain = ATTRIBUTE.sub("", compound)
    return {hit.replace("\\", "") for hit in CLASS_NAME.findall(plain)}


def hands_on(code: str, imported: set[str]) -> bool:
    """The file may give its class to another component or to an element of the caller."""
    return bool(PASSED_ON.search(code)) or any(
        imported & set(NAME.findall(f"{hit[1]} {hit[2]}"))
        for hit in HANDED_ON.finditer(code)
    )


def after_text(code: str, hit: re.Match[str], depth: int) -> bool:
    """A `<name` right after a word or a bracket that is an element and no type argument."""
    in_text = depth and hit[2][0].isupper() and f"</{hit[2]}" in code
    return bool(in_text) or _toggle_span(code, hit.end())[0].endswith("/>")


def drawn_tags(name: str, text: str) -> frozenset[str] | None:
    """The element names that a JSX file draws; none when it may pass a tag on or this reader cannot tell."""
    code = LINE_COMMENT.sub("", without_block_comments(text))
    imported = {
        word for hit in IMPORT_CLAUSE.finditer(code) for word in NAME.findall(hit[1])
    }
    if not name.endswith((".tsx", ".jsx")) or hands_on(code, imported):
        return None
    tags: set[str] = set()
    depth = 0
    for hit in ELEMENT.finditer(code):
        closing, tag = hit[1], hit[2]
        before = code[hit.start() - 1 : hit.start()]
        if not closing and (before.isalnum() or before in {"_", "$", ".", ")", "]"}):
            if after_text(code, hit, depth):
                return None
            continue
        if {".", ":"} & set(tag):
            return None
        if closing:
            depth -= tag[0].islower()
            continue
        head = _toggle_span(code, hit.end())[0]
        if not plain_element(head, tag, depth, imported):
            return None
        if tag[0].islower():
            tags.add(tag.lower())
            depth += not head.endswith("/>")
    return frozenset(tags) if tags and not depth else None


def plain_element(head: str, tag: str, depth: int, imported: set[str]) -> bool:
    """An element whose name says what is drawn, or an imported component inside one that gets no class."""
    if head[len(tag) + 1 :][:1] == "<":
        return False
    if tag[0].islower():
        return head.endswith(">")
    return (
        head.endswith(">")
        and depth > 0
        and tag in imported
        and not CARRIES.search(head)
    )


def may_draw(parts: Parts, file: str, tag: str) -> bool:
    """Whether this part file can draw an element of this name; a selector with no name fits each file."""
    if not tag:
        return True
    if file not in parts.drawn:
        parts.drawn[file] = drawn_tags(file, parts.sources[file])
    drawn = parts.drawn[file]
    return drawn is None or tag in drawn


def set_properties(block: Block, wanted: re.Pattern[str]) -> list[str]:
    return [item for item in dict.fromkeys(block.properties) if wanted.fullmatch(item)]


def words(value: str) -> set[str]:
    return set(TEMPLATE_EXPR.sub("$", value).split())


def string_words(text: str) -> set[str]:
    return {word for hit in STRING_TOKEN.finditer(text) for word in words(hit[2])}


def class_words(text: str) -> set[str]:
    """Each word in a class attribute or a class call: also an object key, a string over several lines and a value with no quotes."""
    return {word for hit in CLASS_PLACE.finditer(text) for word in NAME.findall(hit[0])}


def own_classes(head: str) -> frozenset[str]:
    """The literal class names that an opening tag itself carries, not those of a tag inside one of its values and not a string that the value compares with."""
    depth = 0
    for token in TAG_TOKEN.finditer(head):
        depth += bool(token["open"]) - bool(token["close"])
        if token["class"] and not depth:
            hit = CLASS_STRING.match(head, token.start("class"))
            if hit is None and (brace := OPEN_BRACE.match(head, token.end())):
                hit = CLASS_STRING.match(head, brace.end())
            found = words(hit[2]) if hit else set()
            place = CLASS_PLACE.match(head, token.start("class"))
            value = place[0] if place else ""
            for item in STRING_TOKEN.finditer(value):
                if not COMPARED.search(value[: item.start()]):
                    found |= words(item[2])
            return frozenset(found)
    return frozenset()


def package_parts(
    root: Path,
    texts: dict[str, str],
    names: list[str],
    library: list[str],
    styled: set[str],
) -> dict[Path, Parts]:
    """The web parts of the library by package. A part file holds the names in its class strings, and each other string that a library stylesheet defines as a class."""
    files = {
        name: texts[name]
        for name in names
        if inside(name, library) and not name.endswith(STYLE_SUFFIXES)
    }
    found: dict[Path, Parts] = {}
    holders: dict[str, list[str]] = {}
    for (language, part), held in component_files(parts_by_language(files)).items():
        for name in held if language == "web" else ():
            holders.setdefault(name, []).append(part)
    for name, text in files.items():
        parts = found.setdefault(package_dir(root, name), Parts())
        parts.texts.append(text)
        parts.sources[name] = text
        parts.named[name] = ", ".join(holders.get(name, []))
        if name in holders:
            code = without_block_comments(text)
            literal = {w for hit in CLASS_STRING.finditer(code) for w in words(hit[2])}
            parts.classes[name] = literal | (string_words(code) & styled)
            parts.placed[name] = parts.classes[name] & class_words(code)
    return found


def imported_parts(name: str, text: str, parts: Parts) -> dict[str, tuple[str, str]]:
    """Each local tag name that an import of this file binds to a library part, with the part and its file."""
    found: dict[str, tuple[str, str]] = {}
    known: dict[str, set[str]] = {file: set() for file in parts.named}
    files_of: dict[str, list[str]] = {}
    for file, held in parts.named.items():
        for part in held.split(", "):
            files_of.setdefault(part, []).append(file)
    for hit in IMPORT_CLAUSE.finditer(text):
        target = (
            _resolve_relative(name, hit[3], known)
            if hit[3].startswith(".")
            else _import_target(name, hit[3], known)
        )
        if target is None:
            continue
        lead, _, after = hit[1].partition("{")
        items = [item.split() for item in after.partition("}")[0].split(",")]
        bound = {item[-1]: item[0] for item in items if item}
        if local := lead.strip(" ,\n"):
            single = target.endswith(FILE_PARTS)
            bound[local] = parts.named[target] if single else local
        for local, part in bound.items():
            holders = files_of.get(part, [])
            if target in holders:
                found[local] = (part, target)
            elif len(holders) == 1:
                found[local] = (part, holders[0])
    return found


def given_classes(
    name: str, text: str, parts: Parts
) -> dict[tuple[str, str], set[frozenset[str]]]:
    """The class names that a screen gives to each library part it imports, one set for each kind of tag."""
    imported = imported_parts(name, text, parts)
    found: dict[tuple[str, str], set[frozenset[str]]] = {}
    code = without_block_comments(text) if imported else ""
    for tag in PART_TAG.finditer(code):
        if (part := imported.get(tag[1])) and (
            given := own_classes(_toggle_span(code, tag.end())[0])
        ):
            found.setdefault(part, set()).add(given)
    return found


def root_names(texts: list[str]) -> set[str]:
    """Each class (`.name`) and `data-` attribute that the code itself puts on the root element or on the body."""
    found: set[str] = set()
    for text in texts:
        if "<html" in text or "<body" in text:
            for tag in ROOT_TAG.finditer(text):
                head = _toggle_span(text, tag.end())[0]
                found |= {f".{word}" for word in own_classes(head)}
                found.update(DATA_NAME.findall(head))
        if "documentElement" in text or "document.body" in text:
            for hit in ROOT_SCRIPT.finditer(text):
                found |= {f"data-{kebab(key)}" for key in DATASET.findall(hit[1])}
                found.update(DATA_NAME.findall(hit[1]))
                if "class" in hit[1]:
                    found |= {f".{word}" for word in string_words(hit[1])}
    return found


def root_switch(outer: list[str], on_root: set[str]) -> str | None:
    """The first class or attribute of these selector parts that switches the whole page; a theme, a direction and a language are none."""
    for compound in outer:
        names = [(f".{name}", f".{name}") for name in sorted(classes_of(compound))]
        for hit in ATTRIBUTE.finditer(compound):
            value = f"={hit[2].strip()}" if hit[2] else ""
            names.append((hit[1], f"[{hit[1]}{value}]"))
        for name, label in names:
            if ROOT.match(compound) or name in on_root:
                return None if THEME_WORD.search(label) else label
    return None


def class_file(classes: set[str], parts: Parts, tag: str = "") -> str | None:
    """The part file that holds all these classes and can draw the tag; one that uses them as classes comes before one that holds the words in another string."""
    for held in (parts.placed, parts.classes):
        for file, own in held.items():
            if classes <= own and may_draw(parts, file, tag):
                return file
    return None


def changed_part(
    classes: set[str],
    parts: Parts,
    given: dict[tuple[str, str], set[frozenset[str]]],
    owned: set[str],
    tag: str,
) -> tuple[str, str] | None:
    """The part, with its file, whose element carries all these classes and can have this tag."""
    for (part, file), tags in given.items():
        own = parts.classes.get(file, set())
        fits = any(classes & held and classes <= held | own for held in tags)
        if fits and may_draw(parts, file, tag):
            return part, file
    if classes & owned and (file := class_file(classes, parts, tag)):
        return parts.named[file], file
    return None


def part_text(part: str, file: str) -> str:
    """The part and its file; a file with several parts does not show which one carries the class."""
    several = "one of the library parts" if ", " in part else "the library part"
    return f"{several} {part} ({file})"


def page_findings(
    name: str,
    rules: list[Block],
    parts: Parts,
    given: dict[tuple[str, str], set[frozenset[str]]],
    owned: set[str],
) -> list[str]:
    found: list[str] = []
    for block in rules:
        if not (look := set_properties(block, LOOK_PROPERTY)):
            continue
        for selector in block.selectors:
            last = (compounds(selector) or [""])[-1]
            classes = classes_of(last)
            named = TYPE_NAME.match(last)
            tag = named[0].lower() if named else ""
            if classes and (hit := changed_part(classes, parts, given, owned, tag)):
                outer = COMBINATOR.search(NO_COMBINATOR.sub("", selector))
                verb = "can set" if outer else "sets"
                found.append(
                    f"{name}:{block.line}: `{selector}` {verb} {', '.join(look)} on {part_text(*hit)}. {PART_STEP}"
                )
                break
    return found


def painted_parts(
    block: Block, on_root: set[str], parts: Parts, used: set[str]
) -> dict[str, str]:
    """The part file that this rule paints under each root switch of its selectors."""
    found: dict[str, str] = {}
    for selector in block.selectors if set_properties(block, PAINT_PROPERTY) else ():
        *outer, last = compounds(selector) or [""]
        classes = classes_of(last)
        if not classes or classes & used or not (label := root_switch(outer, on_root)):
            continue
        if file := class_file(classes, parts):
            found[label] = file
    return found


def file_text(files: set[str]) -> str:
    shown = sorted(files)
    more = len(shown) - SHOWN_FILES
    return ", ".join(shown[:SHOWN_FILES]) + (f" and {more} more" if more > 0 else "")


def switch_findings(
    sheets: dict[str, list[Block]], on_root: set[str], parts: Parts, used: set[str]
) -> list[str]:
    """Each stylesheet with paint rules under a root switch that has many of them in the package."""
    hits: dict[str, dict[str, list[tuple[int, str]]]] = {}
    for name in sorted(sheets):
        for block in sheets[name]:
            for label, file in painted_parts(block, on_root, parts, used).items():
                by_sheet = hits.setdefault(label, {})
                by_sheet.setdefault(name, []).append((block.line, file))
    return [
        f"{name}:{places[0][0]}: {len(places)} rules under the root switch `{label}` paint over the library parts in "
        f"{file_text({file for _, file in places})}. {SWITCH_STEP}"
        for label, by_sheet in hits.items()
        if sum(map(len, by_sheet.values())) >= MANY_RULES
        for name, places in by_sheet.items()
    ]


def package_findings(
    sheets: dict[str, list[Block]],
    page_sheets: list[str],
    screens: dict[str, str],
    no_screens: set[str],
    parts: Parts,
    based: set[str],
) -> list[str]:
    """The findings of one package. `based` holds the classes that begin a selector part in a library stylesheet, not a state such as `.active` in `.tab.active`, and `no_screens` the files that no page stylesheet reaches."""
    used = {
        word
        for text in screens.values()
        for word in string_words(text) | class_words(text)
    }
    given: dict[tuple[str, str], set[frozenset[str]]] = {}
    for name, text in screens.items():
        if name in no_screens:
            continue
        for part, tags in given_classes(name, text, parts).items():
            given.setdefault(part, set()).update(tags)
    found: list[str] = []
    for name in page_sheets:
        found += page_findings(name, sheets[name], parts, given, based - used)
    on_root = root_names([*screens.values(), *parts.texts])
    return found + switch_findings(sheets, on_root, parts, used)


def part_style_findings(
    root: Path,
    texts: dict[str, str],
    names: list[str],
    library: list[str],
    token_files: set[str],
    exempt_files: set[str],
) -> list[str]:
    """The page styles that change a library part, and the root switches that paint over the parts, for each package of the judged web files. `ui-source.md` holds what is not read."""
    sheets: dict[Path, dict[str, list[Block]]] = {}
    screens: dict[Path, dict[str, str]] = {}
    for name in sorted(names):
        if not name.endswith(STYLE_SUFFIXES):
            if not inside(name, library):
                screens.setdefault(package_dir(root, name), {})[name] = texts[name]
        elif ".module." not in name and (rules := style_rules(name, texts[name])):
            sheets.setdefault(package_dir(root, name), {})[name] = rules
    if not sheets:
        return []
    plain = {name: texts[name] for name in names if ".module." not in name}
    styled = exposed_layout_classes(plain, library)
    based = {
        word
        for name, text in plain.items()
        if inside(name, library) and name.endswith(STYLE_SUFFIXES)
        for word in BASE_CLASS.findall(text)
    }
    parts_of = package_parts(root, texts, names, library, styled)
    return [
        line
        for package, by_name in sheets.items()
        if package in parts_of
        for line in package_findings(
            by_name,
            [n for n in by_name if not inside(n, library) and n not in token_files],
            screens.get(package, {}),
            exempt_files,
            parts_of[package],
            based,
        )
    ]
