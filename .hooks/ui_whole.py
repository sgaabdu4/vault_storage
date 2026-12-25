"""HE-UI-SOURCE for the whole project: every UI file under `ui_paths` is judged, old lines included."""

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from flutter_screens import flutter_packages
from generated_marks import generated_sources
from plans import _is_test as is_test_path
from project_files import UNOWNED, name_path
from source_scan import once
from ui_audit_rules import whole_design_findings
from ui_exempt import STRING_OR_COMMENT, code_of, exemption, image_parts, pdf_scripts
from ui_library import (
    BASE_STEP,
    INDEX_NAME,
    base_element_hits,
    box_findings,
    index_findings,
    part_findings,
    read_index,
    read_index_layers,
)
from ui_raw import (
    COLOUR_STEP,
    PALETTE_STEP,
    SIZE_STEP,
    STYLE_SUFFIXES,
    raw_value_hits,
)
from ui_rules import (
    DART_COLOUR,
    SWIFT_COLOUR,
    is_theme_path,
)
from ui_scale import DESIGN_NAME, length_px
from ui_tokens import (
    WEB_SUFFIXES,
    colours_in,
    has_token_reader,
    token_facts,
    token_findings,
)

if TYPE_CHECKING:
    from gate_config import GateConfig

NATIVE_SUFFIXES = (".dart", ".swift")
COPIED_FOLDERS = frozenset(
    {"public", "dist", "build", "out", ".output", "node_modules"}
)
JS_TYPES = frozenset({"", "text/javascript", "application/javascript", "module"})
NAMED_DART_COLOUR = re.compile(r"Colors\.\w+")
DART_RAW = re.compile(DART_COLOUR.pattern + r"|\bColor(?:\.new)?\(\s*0[xX]")
SYSTEM_COLOURS = "red|orange|yellow|green|mint|teal|cyan|blue|indigo|purple|pink|brown|gray|black|white"
SWIFT_RAW = re.compile(
    SWIFT_COLOUR.pattern
    + rf"|\b(?:UI|NS)?Color\.(?:{SYSTEM_COLOURS})\b"
    + r"|\.(?:foregroundColor|foregroundStyle|background|tint|fill|stroke|accentColor"
    + rf"|border|shadow)\(\s*\.(?:{SYSTEM_COLOURS})\b"
)


def inside(name: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(name, pattern) for pattern in patterns)


def owned_texts(root: Path, texts: dict[str, str]) -> dict[str, str]:
    """The files that a person writes for the project: no tool folder, test or generated file."""
    names = [
        name
        for name in texts
        if not name.startswith(UNOWNED) and not is_test_path(name_path(name))
    ]
    skipped = generated_sources(root, names)
    return {name: texts[name] for name in names if name not in skipped}


def judged_names(root: Path, texts: dict[str, str], ui_paths: list[str]) -> list[str]:
    names = [
        name
        for name in texts
        if name.endswith(WEB_SUFFIXES + NATIVE_SUFFIXES)
        and not name.startswith(UNOWNED)
        and inside(name, ui_paths)
        and not is_test_path(name_path(name))
    ]
    skipped = generated_sources(root, names)
    return [name for name in names if name not in skipped]


TOKEN_BLOCK = re.compile(
    r"\s*(?:@media[^{}]*\{\s*)?(?::root|@theme(?:\s+\w+)?)\s*\{"
    r"(?:\s*(?:--[\w-]+\s*:[^;{}]*|--(?:[\w-]+-)?\*\s*:\s*initial)\s*;)*\s*\}"
    r"(?:\s*\})?"
)
CSS_IMPORT = re.compile(r"@import[^;]*;")
THEME_COLOUR = re.compile(r"--color-([\w-]+)\s*:")
THEME_BLOCK = re.compile(r"@theme[^{]*\{([^}]*)\}")
CONFIG_VALUE_END = re.compile(r"[,\n}]")


def only_custom_properties(name: str, text: str) -> bool:
    if not name.endswith(STYLE_SUFFIXES):
        return False
    return once("ui properties", text, lambda: _only_custom_properties(text))


def _only_custom_properties(text: str) -> bool:
    rest = CSS_IMPORT.sub("", code_of(text))
    return bool(rest.strip()) and not TOKEN_BLOCK.sub("", rest).strip()


TOKEN_SUFFIXES = (*STYLE_SUFFIXES, ".ts", ".js", ".mjs", ".cjs")


def token_file(name: str, text: str) -> bool:
    return only_custom_properties(name, text) or (
        name.endswith(TOKEN_SUFFIXES) and is_theme_path(name)
    )


def config_value(rest: str) -> str:
    """The value after a key: a whole braced block, else the text up to the next comma, line end or brace."""
    if not rest.lstrip().startswith("{"):
        return CONFIG_VALUE_END.split(rest, maxsplit=1)[0]
    depth = 0
    for position, char in enumerate(rest):
        depth += (char == "{") - (char == "}")
        if char == "}" and depth == 0:
            return rest[:position]
    return rest


CONFIG_TOKEN = re.compile(
    r"(?P<key>['\"]?[\w-]+['\"]?)\s*:\s*(?P<open>\{)?|(?P<close>\})"
)


def config_colour_names(text: str) -> set[str]:
    """Each palette name as its path of nested keys down to a leaf that holds a literal colour (blue-50)."""
    code = code_of(text)
    names: set[str] = set()
    path: list[str] = []
    for token in CONFIG_TOKEN.finditer(code):
        if token["close"]:
            path = path[:-1]
            continue
        key = token["key"].strip("'\"")
        if token["open"]:
            path.append(key)
        elif colours_in(config_value(code[token.end() :])):
            full = path if key == "DEFAULT" else [*path, key]
            if "colors" in full:
                full = full[len(full) - full[::-1].index("colors") :]
            if full:
                names.add("-".join(full))
    return names


def defined_colours(texts: dict[str, str]) -> set[str]:
    names: set[str] = set()
    for name, text in texts.items():
        if name_path(name).name.startswith("tailwind.config."):
            names |= config_colour_names(text)
        elif name.endswith(STYLE_SUFFIXES):
            code = code_of(text)
            blocks = (
                code if token_file(name, text) else "".join(THEME_BLOCK.findall(code))
            )
            names |= set(THEME_COLOUR.findall(blocks))
    return names


def token_values(
    texts: dict[str, str], ui_paths: list[str]
) -> set[tuple[str, str | float]]:
    """The colours and lengths of the token files that the DESIGN.md compare reads, as values, so 28px equals 1.75rem."""
    facts = token_facts(
        [
            text
            for name, text in texts.items()
            if name.endswith(TOKEN_SUFFIXES)
            and compared_token_file(name, text, ui_paths)
        ]
    )
    values: set[tuple[str, str | float]] = {("c", colour) for colour in facts.colours}
    values |= {("l", length) for length in facts.lengths}
    return values


ARBITRARY_VALUE = re.compile(r"-\[([^\]]*)\]$")


def is_token_literal(hit: str, tokens: set[tuple[str, str | float]]) -> bool:
    typed = hit.rsplit(": ", 1)[-1]
    if bracket := ARBITRARY_VALUE.search(typed):
        typed = bracket[1].replace("_", " ")
    length = length_px(typed)
    return any(("c", colour) in tokens for colour in colours_in(typed)) or (
        length is not None and ("l", length) in tokens
    )


def shown_colour(line: str, hit: re.Match[str]) -> str:
    named = NAMED_DART_COLOUR.match(line, hit.start())
    return named[0] if named else hit[0].strip()


BLOCK_COMMENT = re.compile(STRING_OR_COMMENT + r"|<!--.*?-->", re.DOTALL)
LINE_COMMENT_START = re.compile(r"\s*//")


def blank_comment(hit: re.Match[str]) -> str:
    """A block comment becomes its line breaks; a string is kept whole, so a /* inside it opens nothing, and a line comment is kept as it is, so a /* inside it opens nothing."""
    if hit[0].startswith(("/*", "<!--")):
        return "\n" * hit[0].count("\n")
    return hit[0]


def without_block_comments(text: str) -> str:
    if "/*" not in text and "<!--" not in text:
        return text
    return once("ui blocks", text, lambda: BLOCK_COMMENT.sub(blank_comment, text))


def code_lines(text: str) -> list[tuple[int, str]]:
    """The lines that hold code: block comments are cut with their line breaks kept, and a whole `//` line is skipped."""
    return once("ui lines", text, lambda: _code_line_list(text))


def _code_line_list(text: str) -> list[tuple[int, str]]:
    return [
        (number, line)
        for number, line in enumerate(without_block_comments(text).splitlines(), 1)
        if line.strip() and not LINE_COMMENT_START.match(line)
    ]


def native_findings(name: str, lines: list[tuple[int, str]]) -> list[str]:
    if is_theme_path(name):
        return []
    pattern = DART_RAW if name.endswith(".dart") else SWIFT_RAW
    return [
        f"{name}:{number}: a colour typed in the file ({shown_colour(line, hit)}). {COLOUR_STEP}"
        for number, line in lines
        if (hit := pattern.search(line))
    ]


def file_findings(
    name: str,
    text: str,
    library: list[str],
    defined: set[str],
    tokens: set[tuple[str, str | float]],
    image_names: frozenset[str] = frozenset(),
) -> list[str]:
    kind = exemption(name, text, image_names=image_names)
    if kind == "pdf":
        return []
    lines = code_lines(text)
    if name.endswith(NATIVE_SUFFIXES):
        return native_findings(name, lines)
    found: list[str] = []
    if not token_file(name, text):
        for number, what, hit in raw_value_hits(name, lines, defined):
            if kind and what != "palette" and is_token_literal(hit, tokens):
                continue
            step = {"colour": COLOUR_STEP, "palette": PALETTE_STEP}.get(what, SIZE_STEP)
            noun = "size" if what == "size" else "colour"
            found.append(f"{name}:{number}: a {noun} typed in the file ({hit}). {step}")
    if kind != "email" and not inside(name, library):
        found += [
            f"{name}:{number}: a base element ({tag}) outside the library. {BASE_STEP}"
            for number, tag in base_element_hits(lines)
        ]
    return found


WIDGET_WORD = re.compile(r"Widget\b")
COMPONENT_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte", ".astro", *STYLE_SUFFIXES)


def coverage_findings(
    root: Path, texts: dict[str, str], ui_paths: list[str]
) -> list[str]:
    libs = flutter_packages(root)
    pdf_names = pdf_scripts(texts)
    names = [
        name
        for name, text in texts.items()
        if not name.startswith(UNOWNED)
        and not inside(name, ui_paths)
        and not is_test_path(name_path(name))
        and (
            name.endswith(COMPONENT_SUFFIXES)
            or (
                name.endswith(".dart")
                and WIDGET_WORD.search(text)
                and any(name.startswith(f"{base}lib/") for base in libs)
            )
        )
        and exemption(name, text, pdf_names) != "pdf"
    ]
    skipped = generated_sources(root, names)
    return [
        f"{name}: {'a stylesheet' if name.endswith(STYLE_SUFFIXES) else 'a component file'} outside ui_paths. If users receive it, add its folder to ui_paths in hard-eng.gates.json; if it is only a preview, remove it from git and list its folder in .gitignore"
        for name in names
        if name not in skipped
    ]


def setting_findings(
    root: Path, texts: dict[str, str], ui_paths: list[str], library: list[str]
) -> list[str]:
    if not library:
        named = list(read_index(texts.get(INDEX_NAME, "")))
        value = named or guessed_library(root, list(texts), ui_paths) or ["<folder>/*"]
        known = f"{INDEX_NAME} already names {', '.join(named)}. " if named else ""
        return [
            f'hard-eng.gates.json: ui_library is missing or empty. {known}Add shipping "ui_library": {json.dumps(value)}, the folder of the shared parts; screens stay outside it'
        ]
    found: list[str] = []
    for entry in library:
        matched = [name for name in texts if fnmatchcase(name, entry)]
        if not matched:
            found.append(
                f"hard-eng.gates.json: ui_library entry {entry} matches no file"
            )
        elif not all(inside(name, ui_paths) for name in matched):
            found.append(
                f"hard-eng.gates.json: ui_library entry {entry} is outside ui_paths"
            )
    return found


def library_covers_screens(
    root: Path, texts: dict[str, str], ui_paths: list[str], library: list[str]
) -> list[str]:
    outside = [
        name
        for name in judged_names(root, texts, ui_paths)
        if not inside(name, library)
    ]
    if library and not outside:
        return [
            "hard-eng.gates.json: ui_library holds every UI file of ui_paths; screens must lie outside the library"
        ]
    return []


def passing_library(
    root: Path, names: list[str], ui_paths: list[str], entries: list[str]
) -> list[str]:
    texts = dict.fromkeys(names, "")
    if not entries or setting_findings(root, texts, ui_paths, entries):
        return []
    return [] if library_covers_screens(root, texts, ui_paths, entries) else entries


def indexed_library(
    root: Path, names: list[str], ui_paths: list[str], index: str
) -> list[str]:
    """The sections of UI-LIBRARY.md as library entries, when they pass the library rules; else none."""
    return passing_library(root, names, ui_paths, list(read_index(index)))


def guessed_library(root: Path, names: list[str], ui_paths: list[str]) -> list[str]:
    """The `ui` folders among the project's UI files as library entries, when they pass the library rules; else none."""
    entries = {
        "/".join(parts[: parts.index("ui") + 1]) + "/*"
        for name in names
        if inside(name, ui_paths) and "ui" in (parts := PurePosixPath(name).parts[:-1])
    }
    return passing_library(root, names, ui_paths, sorted(entries))


def default_library(root: Path, names: list[str], ui_paths: list[str]) -> list[str]:
    index = (root / INDEX_NAME).read_text() if INDEX_NAME in names else ""
    return indexed_library(root, names, ui_paths, index) or guessed_library(
        root, names, ui_paths
    )


def add_ui_library(root: Path, config: "GateConfig") -> None:
    """A first install gives a project with UI paths and no library setting the shared `ui` folders that pass the library rules; an update leaves the key to the project, because a release that does not read it refuses the pushed policy."""
    from gate_config import repository_files

    shipping = config.get("shipping")
    paths = shipping.get("ui_paths") if isinstance(shipping, dict) else None
    if (
        not isinstance(shipping, dict)
        or shipping.get("ui_library")
        or not isinstance(paths, list)
        or not paths
    ):
        return
    ui_paths = [path for path in paths if isinstance(path, str)]
    names = [path.relative_to(root).as_posix() for path in repository_files(root)]
    if library := default_library(root, names, ui_paths):
        shipping["ui_library"] = list(library)


MIXED_TOKENS = re.compile(r"(?:@theme|:root)[^{}]*\{[^{}]*--[\w-]+\s*:")


def mixed_token_note(
    texts: dict[str, str], ui_paths: list[str], findings: list[str]
) -> list[str]:
    """One line before the token findings that name each stylesheet which defines tokens beside other rules: it is no token file, so its tokens are not compared, and the findings read as if no token existed."""
    if not any("is missing from the token files" in line for line in findings):
        return []
    mixed = [
        name
        for name, text in texts.items()
        if name.endswith(STYLE_SUFFIXES)
        and inside(name, ui_paths)
        and not token_file(name, text)
        and MIXED_TOKENS.search(code_of(text))
    ]
    return [
        f"{name} holds @theme tokens and other rules, so it is not a token file and {DESIGN_NAME} is not compared with it; "
        "move the tokens to a stylesheet of custom properties only (a :root or @theme block and @import lines), "
        "and keep the other rules in their own stylesheet"
        for name in mixed
    ]


def compared_token_file(name: str, text: str, ui_paths: list[str]) -> bool:
    if name_path(name).name.startswith("tailwind.config."):
        return True
    return (
        inside(name, ui_paths)
        and not is_test_path(name_path(name))
        and (
            (
                name.endswith(NATIVE_SUFFIXES)
                and has_token_reader(name)
                and is_theme_path(name)
            )
            or token_file(name, text)
        )
    )


def _tag_boundary(low: str, pos: int) -> bool:
    return pos == len(low) or low[pos] in " \t\r\n/>"


def _tag_end(text: str, pos: int) -> int:
    quote = ""
    while pos < len(text):
        char = text[pos]
        if quote:
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
        elif char == ">":
            return pos
        pos += 1
    return -1


def _attr_value(tag: str, pos: int) -> tuple[str, int]:
    while pos < len(tag) and tag[pos] in " \t\r\n":
        pos += 1
    if pos < len(tag) and tag[pos] in ("'", '"'):
        end = tag.find(tag[pos], pos + 1)
        return (
            (tag[pos + 1 :], len(tag)) if end == -1 else (tag[pos + 1 : end], end + 1)
        )
    start = pos
    while pos < len(tag) and tag[pos] not in " \t\r\n>":
        pos += 1
    return tag[start:pos], pos


def _is_loader_attrs(values: dict[str, str]) -> bool:
    """Whether a script tag's attributes load a JS module or Flutter web app."""
    kind = values.get("type", "").strip().lower().partition(";")[0].strip()
    if kind == "module":
        return True
    if kind not in JS_TYPES:
        return False
    src = values.get("src", "").partition("?")[0].rsplit("/", 1)[-1].lower()
    return src in ("flutter.js", "flutter_bootstrap.js")


def _is_loader_tag(tag: str) -> bool:
    values: dict[str, str] = {}
    pos, size = 0, len(tag)
    while pos < size:
        while pos < size and tag[pos] in " \t\r\n/":
            pos += 1
        start = pos
        while pos < size and tag[pos] not in " \t\r\n=/":
            pos += 1
        name = tag[start:pos]
        while pos < size and tag[pos] in " \t\r\n":
            pos += 1
        value = ""
        if pos < size and tag[pos] == "=":
            value, pos = _attr_value(tag, pos + 1)
        if name:
            values[name] = value
    return _is_loader_attrs(values)


def _skip_other_tag(low: str, start: int) -> int:
    if start + 1 >= len(low):
        return start + 1
    nxt = low[start + 1]
    if nxt in "!?":
        end = _tag_end(low, start + 2)
        return start + 1 if end == -1 else end + 1
    pos = start + 2 if nxt == "/" else start + 1
    if pos >= len(low) or not ("a" <= low[pos] <= "z"):
        return start + 1
    while pos < len(low) and (
        "a" <= low[pos] <= "z" or "0" <= low[pos] <= "9" or low[pos] in ":-"
    ):
        pos += 1
    if not _tag_boundary(low, pos):
        return start + 1
    end = _tag_end(low, pos)
    return start + 1 if end == -1 else end + 1


def _find_raw_close(low: str, pos: int, tag: str) -> int:
    marker = f"</{tag}"
    while (close := low.find(marker, pos)) != -1:
        after = close + len(marker)
        if _tag_boundary(low, after):
            end = _tag_end(low, after)
            return len(low) if end == -1 else end + 1
        pos = after
    return len(low)


def _advance_html_tag(low: str, start: int, templates: int) -> tuple[int, int]:
    if low.startswith("<!--", start):
        end = low.find("-->", start + 4)
        return (len(low), templates) if end == -1 else (end + 3, templates)
    if low.startswith("<template", start) and _tag_boundary(low, start + 9):
        end = _tag_end(low, start + 9)
        return (len(low), templates) if end == -1 else (end + 1, templates + 1)
    if low.startswith("</template", start) and _tag_boundary(low, start + 10):
        end = _tag_end(low, start + 10)
        return (
            (len(low), max(0, templates - 1))
            if end == -1
            else (end + 1, max(0, templates - 1))
        )
    if low.startswith("<style", start) and _tag_boundary(low, start + 6):
        end = _tag_end(low, start + 6)
        return (
            (len(low), templates)
            if end == -1
            else (_find_raw_close(low, end + 1, "style"), templates)
        )
    return _skip_other_tag(low, start), templates


def _has_app_script(text: str) -> bool:
    low, pos, templates = text.lower(), 0, 0
    while (start := low.find("<", pos)) != -1:
        if low.startswith("<script", start) and _tag_boundary(low, start + 7):
            end = _tag_end(low, start + 7)
            if end == -1:
                return False
            if not templates and _is_loader_tag(low[start + 7 : end]):
                return True
            pos = _find_raw_close(low, end + 1, "script")
        else:
            pos, templates = _advance_html_tag(low, start, templates)
    return False


def html_entry(name: str, text: str) -> bool:
    """An HTML file that can be a client-rendered app entry: not in a copied folder, and holding an active module or Flutter loader script tag."""
    path = name_path(name)
    return (
        path.suffix == ".html"
        and not COPIED_FOLDERS & set(path.parts[:-1])
        and _has_app_script(text)
    )


def shell_entry_findings(owned: dict[str, str]) -> list[str]:
    """`ui_shell.shell_findings`, loaded only when a project holds a candidate app HTML entry, so projects without one compile none of its patterns."""
    entries = [name for name, text in owned.items() if html_entry(name, text)]
    if not entries:
        return []
    from ui_shell import shell_findings

    return shell_findings(owned, entries)


def ui_findings_whole(
    root: Path, texts: dict[str, str], ui_paths: list[str], library: list[str]
) -> list[str]:
    owned = owned_texts(root, texts)
    defined = defined_colours(owned)
    tokens = token_values(owned, ui_paths)
    token_texts = [
        owned[name]
        for name in owned
        if compared_token_file(name, owned[name], ui_paths)
    ]
    library_files = {
        name: text for name, text in owned.items() if inside(name, library)
    }
    judged = judged_names(root, texts, ui_paths)
    gaps = token_findings(
        texts.get(DESIGN_NAME),
        token_texts,
        compared=bool(token_texts) or any(has_token_reader(name) for name in judged),
    )
    web_judged = [name for name in judged if not name.endswith(NATIVE_SUFFIXES)]
    native_judged = [name for name in judged if name.endswith(NATIVE_SUFFIXES)]
    token_set = {name for name in web_judged if token_file(name, texts[name])}
    pdf_names, image_names = pdf_scripts(texts), image_parts(texts)
    kinds = {
        name: exemption(name, texts[name], pdf_names, image_names)
        for name in web_judged
    }
    exempt_set = {name for name, kind in kinds.items() if kind}
    from ui_atomic import (
        disclosure_findings,
        layer_import_findings,
        native_screen_style_findings,
        near_copy_findings,
        screen_style_findings,
    )
    from ui_loading import loading_findings
    from ui_lost_utility import lost_utility_whole
    from ui_page_template import page_template_findings
    from ui_part_style import part_style_findings

    index_layers = read_index_layers(owned.get("UI-LIBRARY.md", ""))
    return (
        setting_findings(root, texts, ui_paths, library)
        + library_covers_screens(root, texts, ui_paths, library)
        + coverage_findings(root, texts, ui_paths)
        + part_findings(library_files)
        + index_findings(owned, library)
        + mixed_token_note(owned, ui_paths, gaps)
        + gaps
        + whole_design_findings(
            texts,
            [name for name in judged if kinds.get(name) != "pdf"],
            texts.get(DESIGN_NAME),
        )
        + [
            item
            for name in judged
            if kinds.get(name) != "pdf"
            for item in file_findings(
                name, texts[name], library, defined, tokens, image_names
            )
        ]
        + box_findings(texts, web_judged, library, token_set, exempt_set)
        + screen_style_findings(texts, web_judged, library, token_set, exempt_set)
        + disclosure_findings(texts, web_judged, library, token_set, exempt_set)
        + lost_utility_whole(root, texts, web_judged)
        + part_style_findings(root, texts, web_judged, library, token_set, exempt_set)
        + near_copy_findings(owned, library)
        + layer_import_findings(owned, library, index_layers)
        + page_template_findings(
            root, owned, web_judged, library, index_layers, exempt_set
        )
        + native_screen_style_findings(
            texts,
            [name for name in native_judged if not exemption(name, texts[name])],
            library,
        )
        + loading_findings(texts, judged, ui_paths)
        + shell_entry_findings(owned)
    )


def ui_kind(
    header: str, texts: dict[str, str], hits: list[str]
) -> tuple[str, list[str]]:
    """The header and the lines of the UI findings; a missing `ui_paths` is one line with no header, and a loading finding adds the shared skeleton part to the header."""
    if hits[0].startswith("UI files found"):
        return "", hits[:1]
    from ui_loading import skeleton_note

    return header + skeleton_note(texts, hits), hits


HOLDER = re.compile(
    r"""^(?:(export\s+)?const\s+(\w+)\s*(?::[^=\n]+)?=\s*(?:(?:cn|clsx|classNames|twMerge)\(([^)]*)\)|\{((?:(?!^export\b).)*?)(?:\}(?:\s*as\s+const)?\s*;?\s*$|^\})|((["'`])(?:\\.|(?!\6)[^\\])*\6))|export\s+default\s+((["'`])(?:\\.|(?!\8)[^\\])*\8))""",
    re.MULTILINE | re.DOTALL,
)
IMPORT_CLAUSE = re.compile(
    r"""^[ \t]*import\s+(?!type\b)([^'";]+?)\s*\bfrom\s*(['"])([^'"]+)\2""",
    re.MULTILINE,
)
NAMESPACE = re.compile(r"\*\s*as\s+(\w+)")
BARE_UTILITY = re.compile(
    r"flex|grid|block|inline|hidden|relative|absolute|fixed|sticky|static"
    r"|grow|shrink|truncate|border|rounded|shadow|ring|outline|transition"
    r"|italic|underline|overline|uppercase|lowercase|capitalize|contents"
    r"|table|container|visible|invisible|isolate|antialiased|grayscale|invert"
    r"|blur"
)
SCALE = re.compile(
    r"[\d[]|-(?:xs|sm|base|md|lg|\d?xl|full|screen|auto|none|px|min|max|fit)$"
)
CLASS_WORD = re.compile(r"[a-z_][a-z0-9_-]*")
SIZED = re.compile(
    r"-?(?:p[xytrblse]?|m[xytrblse]?|gap|space|w|h|size|min|max|text|bg|rounded"
    r"|border|shadow|font|leading|tracking|opacity|inset|translate|scale|rotate"
    r"|basis|grid|ring|outline|duration|aspect)-"
)
TEMPLATE_PAIR = re.compile(r"`[^`]*`")


def _utility(token: str) -> bool:
    from ui_atomic import TW_UTILITY

    if "-" in token or ":" in token:
        return bool(TW_UTILITY.fullmatch(token))
    return bool(BARE_UTILITY.fullmatch(token))


def held_classes(body: str, allowed: set[str]) -> list[str]:
    """The utility classes of a string of class names: one sized spacing, size or paint utility, two or more utilities, or two or more utilities with a size beside custom class names; ids such as `row-1`, CSS values such as `ease-in-out` and prose hold none."""
    if "${" in body:
        from ui_rules import TEMPLATE_EXPR

        body = TEMPLATE_EXPR.sub(" ", body)
    tokens = body.split()
    bad: list[str] = []
    custom = False
    for tok in tokens:
        if tok in allowed:
            custom = True
        elif _utility(tok):
            bad.append(tok)
        elif CLASS_WORD.fullmatch(tok):
            custom = True
        else:
            return []
    if not bad:
        return []
    if len(tokens) == 1:
        sized = ":" in bad[0] or (SIZED.match(bad[0]) and SCALE.search(bad[0]))
        return bad if sized else []
    if custom:
        scaled = any(":" in tok or SCALE.search(tok) for tok in bad)
        return bad if len(bad) > 1 and scaled else []
    return bad


def library_class_exports(
    texts: dict[str, str], library: list[str], allowed: set[str]
) -> dict[str, set[str]]:
    from ui_exports import listed_exports
    from ui_raw import SCRIPT_SUFFIXES

    exports: dict[str, set[str]] = {}
    for name, text in texts.items():
        if name.endswith(SCRIPT_SUFFIXES) and inside(name, library):
            listed = {
                local: own for local, own in listed_exports(text) if own != "default"
            }
            held = {
                "default" if hit[2] is None else hit[2] if hit[1] else listed[hit[2]]
                for hit in HOLDER.finditer(text)
                if (hit[1] or hit[2] is None or hit[2] in listed)
                and _holds_classes(hit[3] or hit[4] or hit[5] or hit[7] or "", allowed)
            }
            if held:
                exports[name] = held
    return exports


def _holds_classes(code: str, allowed: set[str]) -> bool:
    from ui_rules import STRING_TOKEN

    flat = code.replace("\n", " ")
    return any(held_classes(hit[2], allowed) for hit in STRING_TOKEN.finditer(flat))


def _import_target(src: str, spec: str, exports: dict[str, set[str]]) -> str | None:
    from ui_atomic import _resolve_relative

    if spec.startswith("."):
        return _resolve_relative(src, spec, exports.keys())
    if not spec.startswith(("@/", "~/")):
        return None
    tail = "/" + spec[2:].removesuffix("/index")
    return next(
        (
            name
            for name in exports
            if ("/" + name.rsplit(".", 1)[0]).removesuffix("/index").endswith(tail)
        ),
        None,
    )


def imported_class_strings(
    name: str, text: str, exports: dict[str, set[str]]
) -> list[str]:
    found: list[str] = []
    for hit in IMPORT_CLAUSE.finditer(text):
        target = _import_target(name, hit[3], exports)
        if target is None:
            continue
        held = exports[target]
        clause = hit[1]
        named, _, after = clause.partition("{")
        shown = [
            words[0]
            for item in after.partition("}")[0].split(",")
            if (words := item.split()) and words[0] in held
        ]
        lead = named.split(",")[0].strip()
        if (space := NAMESPACE.search(clause)) is not None:
            used = re.findall(rf"\b{space[1]}\.(\w+)", text)
            shown += [
                f"{space[1]}.{member}"
                for member in dict.fromkeys(used)
                if member in held
            ]
        elif lead and "default" in held:
            shown.append(lead)
        line = text.count("\n", 0, hit.start()) + 1
        found += [
            f"{name}:{line}: a screen imports a class string ({item}) from the library; use a library part instead"
            for item in shown
        ]
    return found


def _code_lines(name: str, text: str) -> dict[int, str]:
    from source_scan import code_without_comments

    suffix = PurePosixPath(name).suffix
    return dict(enumerate(code_without_comments(text, suffix).splitlines(), 1))


DECLARED = re.compile(r"(?:\b(?:const|let|var)\s+|\.)$")


def _attribute_value(line: str, start: int) -> bool:
    """The string at `start` is the value of a non-class attribute, directly or inside the attribute's `{...}` expression."""
    from ui_rules import NON_CLASS_ATTR_OPEN

    ends = [start]
    depth = 0
    for at in range(start - 1, -1, -1):
        if line[at] == "}":
            depth += 1
        elif line[at] == "{":
            depth, ends = (depth - 1, ends) if depth else (0, [*ends, at])
    for end in ends:
        before = line[:end].rstrip()
        last = None
        for last in NON_CLASS_ATTR_OPEN.finditer(before):
            pass
        if (
            last is not None
            and last.end() == len(before)
            and not DECLARED.search(before, 0, last.start())
        ):
            return True
    return False


def _bare_lead(body: str, allowed: set[str]) -> bool:
    first = (body.split(None, 1) or [""])[0]
    return first in allowed or bool(BARE_UTILITY.fullmatch(first))


def template_lines(text: str, suffix: str) -> list[tuple[int, str]]:
    """Each line of every multi-line template literal, with `${x}` where a value was, so a line reads as it would on one line."""
    from source_scan import scanned_spans

    found: list[tuple[int, str]] = []
    open_templates: list[list[tuple[int, int]]] = []
    last = text.rfind("`")
    for comment, start, close, _ in scanned_spans(text, suffix):
        if start > last and not open_templates:
            break
        if comment or text[start] not in "`}":
            continue
        if text[start] == "`":
            open_templates.append([])
        elif not open_templates:
            continue
        pieces = open_templates[-1]
        pieces.append((start, close))
        if text.endswith("${", start, close) and close - start > 1:
            continue
        open_templates.pop()
        if "\n" not in text[pieces[0][0] : close]:
            continue
        joined = ""
        for index, (begin, end) in enumerate(pieces):
            if index:
                joined += "${x}" + "\n" * text.count("\n", pieces[index - 1][1], begin)
            joined += text[
                begin + 1 : end - (2 if text.endswith("${", begin, end) else 1)
            ]
        first = text.count("\n", 0, pieces[0][0]) + 1
        found += [
            (first + offset, part)
            for offset, part in enumerate(joined.split("\n"))
            if part.strip()
        ]
    return found


def held_class_findings(
    name: str,
    lines: list[tuple[int, str]],
    text: str,
    allowed: set[str],
) -> list[str]:
    """Class strings on a screen outside class attributes and helpers: constants, object values, helper returns and templates."""
    from ui_atomic import CLASS_STRING
    from ui_rules import STRING_TOKEN

    found: list[tuple[int, list[str], str, bool]] = []
    for line_no, line in lines:
        if '"' not in line and "'" not in line and "`" not in line:
            continue
        judged: set[int] | None = None
        for match in STRING_TOKEN.finditer(line):
            body = match[2]
            if (
                "-" in body
                or ":" in body
                or (" " in body and _bare_lead(body, allowed))
            ) and (bad := held_classes(body, allowed)):
                if judged is None:
                    judged = {hit.start(2) for hit in CLASS_STRING.finditer(line)}
                if match.start(2) not in judged and not _attribute_value(
                    line, match.start()
                ):
                    found.append((line_no, bad, match[0], "//" in line))
    code: dict[int, str] = (
        _code_lines(name, text) if any(item[3] for item in found) else {}
    )
    held = [
        (line_no, bad)
        for line_no, bad, quoted, commented in found
        if not commented or quoted in code.get(line_no, "")
    ]
    if "`" in text and any("\n" in hit[0] for hit in TEMPLATE_PAIR.finditer(text)):
        every = {number for number, _ in lines}
        held += [
            (line_no, bad)
            for line_no, part in template_lines(text, PurePosixPath(name).suffix)
            if line_no in every and (bad := held_classes(part, allowed))
        ]
    return [
        f"{name}:{line_no}: a screen holds utility classes in a string ({' '.join(bad[:4])}); compose library parts instead"
        for line_no, bad in held
    ]
