"""HE-UI-SOURCE: web base elements live only in the shared library."""

import re
from fnmatch import fnmatchcase
from pathlib import Path

from ui_exempt import COMMENT, kept_string

BASE_ELEMENTS = ("button", "input", "select", "textarea", "dialog")
_NAMES = "|".join(BASE_ELEMENTS)
BASE_ELEMENT = re.compile(rf"<({_NAMES})\b|createElement\(\s*(['\"])({_NAMES})\2")
BASE_STEP = "Make it a part of the shared library and use that part"


def base_element_hits(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [
        (number, f"<{hit[1]}" if hit[1] else f"createElement('{hit[3]}')")
        for number, text in lines
        if "<" in text or "createElement" in text
        for hit in BASE_ELEMENT.finditer(text)
    ]


CONTROL_ROLES = {
    "password field": ("PasswordField", "PasswordInput"),
    "search field": ("SearchField", "SearchBar", "SearchInput"),
    "empty state": ("EmptyState",),
    "error message": ("ErrorMessage", "FieldError"),
    "destructive confirm": ("ConfirmDialog", "ConfirmationDialog"),
}
LAYOUT_ROLES = {
    "page frame": ("PageFrame", "PageShell", "PageLayout", "Page"),
    "card": ("Card",),
    "list card": ("ListCard",),
    "form card": ("FormCard",),
    "list with side panel": (
        "SplitView",
        "SidePanel",
        "MasterDetail",
        "ListWithSidePanel",
    ),
    "detail dialog": ("DetailDialog", "DetailModal"),
}
FIXED_ROLES = {**CONTROL_ROLES, **LAYOUT_ROLES}
# The parts of shadcn/ui whose last word looks like a layout role: a pop-over, and the text of the current crumb.
NO_LAYOUT_ROLE = ("HoverCard", "BreadcrumbPage")
COMPONENT_EXPORT = re.compile(
    r"^export\s+(?:default\s+)?(?:async\s+)?(?:function|const|class)\s+([A-Z]\w*)",
    re.MULTILINE,
)
SCRIPT_EXPORT = re.compile(
    r"^export\s+(?:async\s+)?(?:function|const|class)\s+(\w+)", re.MULTILINE
)
TYPE_PARAMETERS = r"<(?:[^<>]|<(?:[^<>]|<(?:[^<>]|<[^<>]*>)*>)*>)*>"
LINE_PARAMETERS = TYPE_PARAMETERS.replace("[^<>]", r"[^<>\n]")
DART_MODIFIERS = "base|final|interface"
KOTLIN_MODIFIERS = "public|internal|private|inline|expect"
DART_PART = re.compile(
    rf"^(?:(?:{DART_MODIFIERS})[ \t]+)?class\s+([A-Z]\w*)(?:{TYPE_PARAMETERS})?"
    r"\s+extends\s+(?:(?P<prefix>\w+)\.)?\w*Widget\b",
    re.MULTILINE,
)
FILE_PARTS = (".vue", ".svelte", ".astro")
NATIVE_PART_FILES = (".swift", ".kt")
SWIFT_PART = re.compile(
    r"^(?:@[\w.]+(?:\([^()]*\))?[ \t]+)*(?:(?:public|internal|package)[ \t]+)?"
    r"struct[ \t]+([A-Z]\w*)(?:<[^{\n]*?>)?[ \t]*:(?:(?!\bwhere\b)[^{\n])*?\bView\b",
    re.MULTILINE,
)
KOTLIN_PART = re.compile(
    r"^(?P<notes>(?:@[\w.]+(?:\((?:[^()]|\([^()]*\))*\))?\s+)+)"
    rf"(?P<mods>(?:(?:{KOTLIN_MODIFIERS})[ \t]+)*)"
    rf"fun[ \t]+(?:{LINE_PARAMETERS}[ \t]+)?(?:[A-Z][\w.]*(?:{LINE_PARAMETERS})?\.)?(?P<name>[A-Z]\w*)[ \t]*\(",
    re.MULTILINE,
)
COMPONENT_NAME = re.compile(r"[A-Z][A-Za-z0-9]*")
NO_COMPONENT_FILES = (".ts", ".mts", ".cts")
COMPOSABLE = re.compile(r"@Composable\b")
PREVIEW = re.compile(r"@Preview\w*")


JSX_TAG = re.compile(r"<([A-Z]\w*)")
CALL = re.compile(r"(?<![\w$.])([A-Z]\w*)(?:<[^<>()]*>)?(?:\.\w+)?\s*\(")
NATIVE_CALL = re.compile(
    r"(?<![\w$])(?<!struct\s)(?<!class\s)(?<!extension\s)(?<!enum\s)(?<!object\s)"
    r"(?:\w+\.)*([A-Z]\w*)(?:<[^<>()]*>)?\s*[({]"
)
MULTILINE_STRING = re.compile(r"\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''")
RENDERS = {"web": JSX_TAG, "Dart": CALL, "Swift": NATIVE_CALL, "Kotlin": NATIVE_CALL}


def _declarations(name: str) -> re.Pattern[str] | None:
    if name.endswith((".tsx", ".jsx")):
        return COMPONENT_EXPORT
    if name.endswith((".js", ".ts")):
        return SCRIPT_EXPORT
    if name.endswith(".dart"):
        return DART_PART
    if name.endswith(".swift"):
        return SWIFT_PART
    if name.endswith(".kt"):
        return KOTLIN_PART
    return None


def _code(text: str) -> str:
    return COMMENT.sub(
        lambda hit: '""' if kept_string(hit) else "", MULTILINE_STRING.sub('""', text)
    )


def _pdf_prefix(prefix: str | None, code: str) -> bool:
    """Whether this import prefix names the PDF package, whose widgets draw no screen."""
    return prefix is not None and bool(
        re.search(rf"import\s+['\"]package:pdf/[^'\"]*['\"]\s+as\s+{prefix}\b", code)
    )


def _declared(name: str, code: str) -> list[tuple[str, int]]:
    pattern = _declarations(name)
    if pattern is None:
        return []
    if name.endswith((".tsx", ".jsx", ".js")) and "export" in code:
        from ui_exports import exported_later

        held = [(hit[1], hit.start()) for hit in pattern.finditer(code)]
        return sorted(held + exported_later(code), key=lambda part: part[1])
    if pattern is KOTLIN_PART:
        return [
            (hit["name"], hit.start())
            for hit in pattern.finditer(code)
            if COMPOSABLE.search(hit["notes"])
            and not PREVIEW.search(hit["notes"])
            and "private" not in hit["mods"]
        ]
    return [
        (hit[1], hit.start())
        for hit in pattern.finditer(code)
        if pattern is not DART_PART or not _pdf_prefix(hit["prefix"], code)
    ]


def _body_elsewhere(name: str, text: str, part: str) -> bool:
    """Whether the Kotlin part is an `expect` function: its `actual` bodies are in other files, so this file cannot show what it renders."""
    return name.endswith(".kt") and any(
        hit["name"] == part and "expect" in hit["mods"]
        for hit in KOTLIN_PART.finditer(_code(text))
    )


def library_parts(name: str, text: str) -> list[str]:
    if ".stories." in name:
        return []
    if name.endswith(FILE_PARTS):
        return [name.rsplit("/", 1)[-1].rsplit(".", 1)[0]]
    code = _code(text) if name.endswith(NATIVE_PART_FILES) else text
    return [part for part, _ in _declared(name, code)]


LANGUAGES = {".dart": "Dart", ".swift": "Swift", ".kt": "Kotlin"}


def parts_by_language(files: dict[str, str]) -> dict[str, dict[str, list[str]]]:
    found: dict[str, dict[str, list[str]]] = {}
    for name, text in sorted(files.items()):
        language = LANGUAGES.get(name[name.rfind(".") :], "web")
        for part in dict.fromkeys(library_parts(name, text)):
            found.setdefault(language, {}).setdefault(part, []).append(name)
    return found


def component_files(
    by_language: dict[str, dict[str, list[str]]],
) -> dict[tuple[str, str], list[str]]:
    """The files that hold each component, by language and name; a name that is no component name and a file that holds none are left out."""
    return {
        (language, part): named
        for language in sorted(by_language)
        for part, names in sorted(by_language[language].items())
        if COMPONENT_NAME.fullmatch(part)
        and (named := [n for n in names if not n.endswith(NO_COMPONENT_FILES)])
    }


def part_findings(files: dict[str, str]) -> list[str]:
    by_language = parts_by_language(files)
    found = [
        f"UI library: {len(named)} library files hold a part named {part} ({', '.join(named)}). Merge them into one part or rename one"
        for (_, part), named in component_files(by_language).items()
        if len(named) > 1
    ]
    for language, parts in sorted(by_language.items()):
        found += _role_findings(language, parts, files)
    return found


def _layout_role_of(part: str) -> str | None:
    if part.endswith(NO_LAYOUT_ROLE):
        return None
    best: tuple[int, str] | None = None
    for role, words in LAYOUT_ROLES.items():
        for word in words:
            if part.endswith(word) and (best is None or len(word) > best[0]):
                best = (len(word), role)
    return best[1] if best else None


def _role_holders(parts: dict[str, list[str]]) -> list[tuple[str, str, list[str]]]:
    by_layout: dict[str, list[str]] = {}
    for part in parts:
        if role := _layout_role_of(part):
            by_layout.setdefault(role, []).append(part)
    return [
        (role, "control", sorted(p for p in parts if any(w in p for w in words)))
        for role, words in CONTROL_ROLES.items()
    ] + [
        (role, "layout role", sorted(by_layout.get(role, []))) for role in LAYOUT_ROLES
    ]


def _file_renders(name: str, text: str, render: re.Pattern[str]) -> dict[str, set[str]]:
    code = _code(text)
    hits = _declared(name, code)
    if len(hits) < 2:
        names = set(render.findall(code))
        return {part: names for part in library_parts(name, text)}
    cuts = [0, *(start for _, start in hits[1:]), len(code)]
    found: dict[str, set[str]] = {}
    for index, (part, _) in enumerate(hits):
        found.setdefault(part, set()).update(
            render.findall(code, cuts[index], cuts[index + 1])
        )
    return found


def _role_findings(
    language: str, parts: dict[str, list[str]], files: dict[str, str]
) -> list[str]:
    render = RENDERS[language]
    file_renders: dict[str, dict[str, set[str]]] = {}

    def builds_on(part: str, holders: set[str]) -> bool:
        for name in parts[part]:
            if _body_elsewhere(name, files[name], part):
                return True
            if name not in file_renders:
                file_renders[name] = _file_renders(name, files[name], render)
            if (file_renders[name].get(part, set()) & holders) - {part}:
                return True
        return False

    found = []
    for role, kind, holders in _role_holders(parts):
        if len(holders) < 2:
            continue
        holder_set = set(holders)
        kept = [part for part in holders if not builds_on(part, holder_set)]
        if len(kept) > 1:
            found.append(
                f"{role}: {len(kept)} {language} library parts ({', '.join(kept)}). Keep one part for this {kind}"
            )
    return found


INDEX_NAME = "UI-LIBRARY.md"
INDEX_HEAD = (
    "# UI library\n\n"
    "One section for each library entry of `ui_library`, grouped by atomic layer\n"
    "(`atom`, `molecule`, `organism`, `template`); one row for each part. Written by\n"
    "`python3 .hooks/hard-eng.py ui-library --write`; the use lines are written by\n"
    "hand.\n"
)
INDEX_ROW = re.compile(r"^- `([^`]+)`(?: in `([^`]+)`)? — ?(.*)$")
INDEX_SECTION = re.compile(r"^## (.+)$")
INDEX_LAYER = re.compile(r"^### (atom|molecule|organism|template)$")
VARIANTS_TAG = re.compile(r"\s*\(variants: [^)]*\)$")


def library_entry(name: str, library: list[str]) -> str | None:
    return next((entry for entry in library if fnmatchcase(name, entry)), None)


def _entry_files(texts: dict[str, str], library: list[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {entry: [] for entry in library}
    for name in sorted(texts):
        if (entry := library_entry(name, library)) is not None:
            found[entry].append(name)
    return found


def _row_key(part: str, name: str | None) -> str:
    return f"{part} in {name}" if name else part


def row_value(rows: dict[str, str], part: str, name: str) -> str:
    return rows.get(_row_key(part, name)) or rows.get(part) or ""


def _entry_rows(texts: dict[str, str], names: list[str]) -> dict[str, tuple[str, str]]:
    holders: dict[str, list[str]] = {}
    for name in names:
        for part in dict.fromkeys(library_parts(name, texts[name])):
            holders.setdefault(part, []).append(name)
    return {
        _row_key(part, name if len(files) > 1 else None): (part, name)
        for part, files in holders.items()
        for name in files
    }


def expected_index(texts: dict[str, str], library: list[str]) -> dict[str, list[str]]:
    return {
        entry: sorted(_entry_rows(texts, names))
        for entry, names in _entry_files(texts, library).items()
    }


def read_index(text: str) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    section = ""
    for line in text.splitlines():
        if heading := INDEX_SECTION.match(line):
            section = heading[1].strip("`")
            found[section] = {}
        elif (row := INDEX_ROW.match(line)) and section:
            use = VARIANTS_TAG.sub("", row[3].strip()).strip()
            found[section][_row_key(row[1], row[2])] = use
    return found


def read_index_layers(text: str) -> dict[str, dict[str, str]]:
    layers: dict[str, dict[str, str]] = {}
    section = layer = ""
    for line in text.splitlines():
        if section_heading := INDEX_SECTION.match(line):
            section, layer = section_heading[1].strip("`"), ""
            layers[section] = {}
        elif heading := INDEX_LAYER.match(line):
            layer = heading[1]
        elif (row := INDEX_ROW.match(line)) and layer and section:
            layers[section][_row_key(row[1], row[2])] = layer
    return layers


def index_text(
    texts: dict[str, str],
    library: list[str],
    old: dict[str, dict[str, str]],
    old_layers: dict[str, dict[str, str]] | None = None,
) -> str:
    from ui_atomic import LAYERS, part_layer, part_variants

    blocks = [INDEX_HEAD]
    prior_layers = old_layers or {}
    variants: dict[str, list[str]] = {}
    for entry, names in _entry_files(texts, library).items():
        grouped: dict[str, list[str]] = {layer: [] for layer in LAYERS}
        for key, (part, name) in sorted(_entry_rows(texts, names).items()):
            text = texts[name]
            layer = row_value(prior_layers.get(entry, {}), part, name) or part_layer(
                name, part, text
            )
            if name not in variants:
                variants[name] = part_variants(text)
            use = row_value(old.get(entry, {}), part, name)
            place = f" in `{name}`" if key != part else ""
            suffix = (
                f" (variants: {', '.join(variants[name])})" if variants[name] else ""
            )
            grouped[layer].append(f"- `{part}`{place} — {use}{suffix}\n")
        sections = [
            f"### {layer}\n\n{''.join(grouped[layer])}"
            for layer in LAYERS
            if grouped[layer]
        ]
        blocks.append(
            f"## `{entry}`\n" + "".join(f"\n{section}" for section in sections)
        )
    return "\n".join(blocks)


def index_findings(texts: dict[str, str], library: list[str]) -> list[str]:
    if INDEX_NAME not in texts:
        return [
            f"{INDEX_NAME} is missing. Run `python3 .hooks/hard-eng.py ui-library --write`"
        ]
    old = read_index(texts[INDEX_NAME])
    found: list[str] = []
    for entry, parts in expected_index(texts, library).items():
        rows = old.get(entry, {})
        found += [
            f"{INDEX_NAME}: {part} is missing from {INDEX_NAME}"
            for part in parts
            if part not in rows
        ]
        found += [
            f"{INDEX_NAME} lists {part}, which no library file holds"
            for part in rows
            if part not in parts
        ]
        found += [
            f"{INDEX_NAME}: the use line of {part} is empty"
            for part in parts
            if part in rows and not rows[part]
        ]
    return found


def write_index(root: Path) -> int:
    from shipping import load_policy
    from ui_whole import owned_texts
    from whole_project import text_files

    policy = load_policy(root)
    texts = owned_texts(root, text_files(root))
    raw_index = texts.get(INDEX_NAME, "")
    old = read_index(raw_index)
    old_layers = read_index_layers(raw_index)
    (root / INDEX_NAME).write_text(
        index_text(texts, policy["ui_library"] if policy else [], old, old_layers)
    )
    return 0


def box_findings(
    texts: dict[str, str],
    judged: list[str],
    library: list[str],
    token_files: set[str],
    exempt_files: set[str],
) -> list[str]:
    from ui_atomic import box_findings as _box_findings

    return _box_findings(texts, judged, library, token_files, exempt_files)
