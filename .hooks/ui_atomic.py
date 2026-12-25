"""HE-UI-SOURCE atomic design checks: screen styling ban, library near-copies, atomic layers, and Flutter/SwiftUI screen styling."""

import posixpath
import re
from collections.abc import Collection
from pathlib import PurePosixPath

LAYERS = ("atom", "molecule", "organism", "template")
LAYER_ORDER = {layer: idx for idx, layer in enumerate(LAYERS)}
TEMPLATE_ROLES = frozenset({"page frame", "list with side panel"})
ORGANISM_ROLES = frozenset(
    {"card", "list card", "form card", "detail dialog", "destructive confirm"}
)

STYLESHEET_IMPORT = re.compile(
    r"""(?:^|\s)(?:import\s+(?:[^'"]+\s+from\s+)?|require\(\s*)(['"])([^'"]+\.(?:css|scss|less))\1""",
    re.MULTILINE,
)
STYLE_PROP = re.compile(r"""\bstyle\s*=\s*(?:\{\{?|\s*['"])""")
CLASS_STRING = re.compile(
    r"""(?:(?:className|class)\s*=\s*(?:\{\s*)?|\b(?:cn|clsx|classNames|twMerge)\(\s*)(["'`])([^"'`]+)\1"""
)
CSS_CLASS_DEF = re.compile(r"\.([A-Za-z_][\w-]*)")
TW_UTILITY = re.compile(
    r"^(?:[\w-]+:)*-?(?:"
    r"p[xytrblse]?|m[xytrblse]?|space-[xy]|gap(?:-[xy])?|inset(?:-[xy])?"
    r"|top|right|bottom|left|w|h|min-[wh]|max-[wh]|size|basis"
    r"|bg|text|font|leading|tracking|rounded|border|shadow|ring|outline|divide"
    r"|opacity|overflow|z|flex|inline-flex|grid|inline-grid|col|row|grid-cols|grid-rows"
    r"|items|justify|self|place|order|grow|shrink"
    r"|block|inline-block|inline|hidden|relative|absolute|fixed|sticky|static"
    r"|cursor|transition|duration|ease|scale|translate|rotate|fill|stroke|from|via|to"
    r"|truncate|whitespace|break|select|pointer-events|sr-only|aspect|object|align"
    r")(?:$|-[\w/.[\]()%-]+$)"
)
JS_IMPORT_FROM = re.compile(
    r"""(?:^|\s)import\s+(?:type\s+)?(?:[^'"]+\s+from\s+)?(['"])(\.[^'"]+)\1""",
    re.MULTILINE,
)
DART_IMPORT = re.compile(r"""^\s*import\s+(['"])([^'"]+\.dart)\1""", re.MULTILINE)
VARIANT_PROP = re.compile(
    r"""\b(?:variant|size|tone|kind|intent|appearance|status)\??\s*:\s*((?:['"][\w-]+['"]\s*\|\s*)+['"][\w-]+['"])"""
)
VARIANT_LITERAL = re.compile(r"""['"]([\w-]+)['"]""")
CVA_VARIANTS = re.compile(r"\bvariants\s*:\s*\{")
CVA_KEY = re.compile(r"""\s*(?:([A-Za-z_$][\w$-]*)|'([^'\n]*)'|"([^"\n]*)")\s*:""")
QUOTES = "'\"`"
ROOT_TAG = re.compile(r"<(button|input|select|textarea|dialog|a|table|form)\b")
DART_SCREEN_STYLE = re.compile(
    r"\b(?:Padding|BoxDecoration|BoxShadow|TextStyle)\s*\("
    r"|\b(?:EdgeInsets|BorderRadius)\.\w+"
    r"|\bBorder\.(?:all|fromBorderSide|symmetric)\s*\("
)
SWIFT_SCREEN_STYLE = re.compile(
    r"\.(?:padding|cornerRadius|shadow|foregroundColor|foregroundStyle|background|border)\s*\("
    r"|\.clipShape\(\s*RoundedRectangle\s*\("
    r"|\.font\(\s*\.(?:system|custom)\s*\("
)
NEAR_COPY_MIN_TOKENS = 3
NEAR_COPY_THRESHOLD = 0.6


def part_layer(name: str, part: str, text: str) -> str:
    """Derive a library part's atomic layer from path hints, fixed roles, or composition."""
    from ui_library import CONTROL_ROLES, _layout_role_of

    lowered_parts = {segment.lower() for segment in PurePosixPath(name).parts[:-1]}
    for layer, folder in (
        ("template", "templates"),
        ("organism", "organisms"),
        ("molecule", "molecules"),
        ("atom", "atoms"),
    ):
        if folder in lowered_parts or layer in lowered_parts:
            return layer
    if role := _layout_role_of(part):
        return "template" if role in TEMPLATE_ROLES else "organism"
    for role, words in CONTROL_ROLES.items():
        if any(word in part for word in words):
            return "organism" if role in ORGANISM_ROLES else "molecule"
    return "atom"


def part_variants(text: str) -> list[str]:
    """Extract typed variant values from TypeScript union props or cva() variant maps."""
    found: list[str] = []
    for match in VARIANT_PROP.finditer(text):
        for literal in VARIANT_LITERAL.findall(match[1]):
            if literal not in found:
                found.append(literal)
    if not found:
        for start in CVA_VARIANTS.finditer(text):
            found += [key for key in axis_values(text, start.end()) if key not in found]
    return found


def axis_values(text: str, at: int) -> list[str]:
    """The keys one level inside a `variants: {` object, read outside string literals: each axis's values, never the axis names."""
    keys: list[str] = []
    depth, expect = 1, True
    while at < len(text) and depth:
        if expect and depth == 2 and (key := CVA_KEY.match(text, at)):
            keys.append(next(group for group in key.groups() if group is not None))
            at, expect = key.end(), False
            continue
        char = text[at]
        if char in QUOTES:
            at = string_end(text, at)
            expect = False
            continue
        if char in "{,":
            depth += char == "{"
            expect = True
        elif char == "}":
            depth -= 1
        elif not char.isspace():
            expect = False
        at += 1
    return keys


def string_end(text: str, at: int) -> int:
    quote, at = text[at], at + 1
    while at < len(text) and text[at] != quote:
        at += 2 if text[at] == "\\" else 1
    return at + 1


def exposed_layout_classes(texts: dict[str, str], library: list[str]) -> set[str]:
    """CSS class names explicitly defined in stylesheets inside `ui_library`."""
    from ui_raw import STYLE_SUFFIXES
    from ui_whole import inside

    classes: set[str] = set()
    for name, text in texts.items():
        if inside(name, library) and name.endswith(STYLE_SUFFIXES):
            classes.update(CSS_CLASS_DEF.findall(text))
    return classes


def _resolve_relative(src: str, target: str, known: Collection[str]) -> str | None:
    base_dir = posixpath.dirname(src)
    joined = posixpath.normpath(posixpath.join(base_dir, target))
    if joined in known:
        return joined
    for ext in (
        ".tsx",
        ".ts",
        ".jsx",
        ".js",
        ".vue",
        ".svelte",
        ".astro",
        ".dart",
        ".css",
    ):
        if joined + ext in known:
            return joined + ext
        if f"{joined}/index{ext}" in known:
            return f"{joined}/index{ext}"
    return None


def screen_style_findings(
    texts: dict[str, str],
    web_judged: list[str],
    library: list[str],
    token_files: set[str],
    exempt_files: set[str],
) -> list[str]:
    """Screens inside `ui_paths` and outside `ui_library` hold no styling of their own."""
    from ui_raw import CLASS_WORDS, STYLE_SUFFIXES, holds_word
    from ui_whole import (
        code_lines,
        held_class_findings,
        imported_class_strings,
        inside,
        library_class_exports,
        without_block_comments,
    )

    allowed_classes = exposed_layout_classes(texts, library)
    exports = library_class_exports(texts, library, allowed_classes)
    known = set(texts)
    found: list[str] = []
    for name in web_judged:
        if (
            inside(name, library)
            or name in token_files
            or name in exempt_files
            or name.endswith(STYLE_SUFFIXES)
        ):
            continue
        lines = code_lines(texts[name])
        classes = holds_word(without_block_comments(texts[name]), CLASS_WORDS)
        for line_no, line in lines:
            sheets = "css" in line or ".less" in line
            for match in STYLESHEET_IMPORT.finditer(line) if sheets else ():
                target = match[2]
                resolved = (
                    _resolve_relative(name, target, known)
                    if target.startswith(".")
                    else None
                )
                if resolved and resolved in token_files:
                    continue
                found.append(
                    f"{name}:{line_no}: a screen imports a stylesheet ({target}); move styling into the library"
                )
            for match in CLASS_STRING.finditer(line) if classes else ():
                bad = [
                    tok
                    for tok in match[2].split()
                    if tok not in allowed_classes and TW_UTILITY.fullmatch(tok)
                ]
                if bad:
                    sample = " ".join(bad[:4])
                    found.append(
                        f"{name}:{line_no}: a screen uses utility classes ({sample}); compose library parts instead"
                    )
            if "style" in line and STYLE_PROP.search(line):
                found.append(
                    f"{name}:{line_no}: a screen sets a style prop; pass library part props instead"
                )
        found += held_class_findings(name, lines, texts[name], allowed_classes)
        if exports:
            found += imported_class_strings(name, texts[name], exports)
    return found


def _part_style_tokens(name: str, text: str, texts: dict[str, str]) -> set[str]:
    from ui_raw import DECLARATION, kebab

    tokens: set[str] = set()
    for match in CLASS_STRING.finditer(text):
        for tok in match[2].split():
            if TW_UTILITY.fullmatch(tok):
                tokens.add(tok)
    stem = name.rsplit(".", 1)[0]
    for css_ext in (".css", ".module.css"):
        css_name = stem + css_ext
        if css_name in texts:
            for match in DECLARATION.finditer(texts[css_name]):
                tokens.add(
                    f"{kebab(match[1])}:{match[2].split(';', 1)[0].strip().lower()}"
                )
    return tokens


def _root_kind(part: str, text: str) -> str | None:
    from ui_library import _layout_role_of

    if role := _layout_role_of(part):
        return role
    if hit := ROOT_TAG.search(text):
        return hit[1]
    return None


def _library_root_groups(
    texts: dict[str, str], library: list[str]
) -> dict[str, list[tuple[str, str, set[str]]]]:
    from ui_library import library_parts
    from ui_whole import inside

    by_root: dict[str, list[tuple[str, str, set[str]]]] = {}
    for name in sorted(texts):
        if not inside(name, library):
            continue
        parts = library_parts(name, texts[name])
        root = _root_kind(parts[0], texts[name]) if parts else None
        styles = _part_style_tokens(name, texts[name], texts) if root else set()
        if root and len(styles) >= NEAR_COPY_MIN_TOKENS:
            by_root.setdefault(root, []).append((parts[0], name, styles))
    return by_root


def near_copy_findings(texts: dict[str, str], library: list[str]) -> list[str]:
    """Two library parts with the same root element/role and mostly the same styles fail as copies."""
    found: list[str] = []
    for root, entries in sorted(_library_root_groups(texts, library).items()):
        for idx, (part_a, file_a, styles_a) in enumerate(entries):
            for part_b, file_b, styles_b in entries[idx + 1 :]:
                union = styles_a | styles_b
                if (
                    union
                    and len(styles_a & styles_b) / len(union) >= NEAR_COPY_THRESHOLD
                ):
                    found.append(
                        f"{part_a} ({file_a}) and {part_b} ({file_b}) share the same root ({root}) "
                        "and mostly the same styles; make one part with a variant"
                    )
    return found


def layer_import_findings(
    texts: dict[str, str],
    library: list[str],
    index_layers: dict[str, dict[str, str]],
) -> list[str]:
    """Fail when a lower atomic layer in `ui_library` imports a higher atomic layer."""
    from ui_library import library_entry, library_parts, row_value

    known = set(texts)
    file_layer: dict[str, str] = {}
    for name, text in texts.items():
        entry = library_entry(name, library)
        parts = library_parts(name, text) if entry is not None else []
        if entry is None or not parts:
            continue
        layer = row_value(index_layers.get(entry, {}), parts[0], name) or part_layer(
            name, parts[0], text
        )
        if layer in LAYER_ORDER:
            file_layer[name] = layer
    found: list[str] = []
    for name in sorted(file_layer):
        src_layer = file_layer[name]
        pattern = DART_IMPORT if name.endswith(".dart") else JS_IMPORT_FROM
        for match in pattern.finditer(texts[name]):
            target = match[2]
            if not target.startswith(".") and not name.endswith(".dart"):
                continue
            resolved = _resolve_relative(name, target, known)
            if not resolved or resolved not in file_layer:
                continue
            dst_layer = file_layer[resolved]
            if LAYER_ORDER[src_layer] < LAYER_ORDER[dst_layer]:
                found.append(
                    f"{name} ({src_layer}) imports {resolved} ({dst_layer}); "
                    "a lower atomic layer must not import a higher layer"
                )
    return found


def native_screen_style_findings(
    texts: dict[str, str],
    native_judged: list[str],
    library: list[str],
) -> list[str]:
    """Flutter and SwiftUI screens outside `ui_library` must not set direct padding, box decoration, shadow or text style."""
    from ui_rules import is_theme_path
    from ui_whole import code_lines, inside

    found: list[str] = []
    for name in native_judged:
        if inside(name, library) or is_theme_path(name):
            continue
        pattern = DART_SCREEN_STYLE if name.endswith(".dart") else SWIFT_SCREEN_STYLE
        noun = "widget" if name.endswith(".dart") else "view"
        for line_no, line in code_lines(texts[name]):
            seen_on_line: set[str] = set()
            for match in pattern.finditer(line):
                token = match[0].strip()
                if token in seen_on_line:
                    continue
                seen_on_line.add(token)
                found.append(
                    f"{name}:{line_no}: a screen sets direct styling ({token}); use a library {noun} instead"
                )
    return found


DETAILS_TAG = re.compile(r"<details(?![\w-])")
EXPANDED = re.compile(r"(?<![\w-])aria-expanded(?![\w:-])")
STYLE_BLOCK = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.DOTALL | re.IGNORECASE)
TAG_START = re.compile(r"<([A-Za-z][\w.]*)")
CHEVRON = re.compile(
    r"chevron|caret|expand_?(?:more|less)|arrow-?down|angle-?down|[\u25be\u25bc\u2304]",
    re.IGNORECASE,
)
POPUP = re.compile(r"\baria-haspopup\b|\brole\s*=\s*[{]?\s*['\"]combobox")
POPUP_STEP = ", or add aria-haspopup to a toggle that opens a popup"


def _toggle_span(text: str, at: int) -> tuple[str, str]:
    """The whole opening tag that holds the attribute at `at`, past any `>` inside quotes or braces, and the element text up to its closing tag."""
    start = text.rfind("<", 0, at)
    tag = TAG_START.match(text, start) if start >= 0 else None
    if not tag:
        return "", ""
    quote, depth, end = "", 0, len(text)
    for index in range(tag.end(), len(text)):
        char = text[index]
        if quote:
            quote = "" if char == quote else quote
        elif char in "\"'`":
            quote = char
        elif char in "{}":
            depth += 1 if char == "{" else -1
        elif char == ">" and depth <= 0:
            end = index + 1
            break
    head = text[start:end]
    if head.endswith("/>"):
        return head, head
    close = text.find(f"</{tag[1]}", at)
    return head, text[start : close if close >= 0 else len(text)]


def disclosure_hits(text: str) -> list[tuple[int, str]]:
    """Each `<details>` element, and each `aria-expanded` toggle with a chevron icon that opens no popup, with its line."""
    from ui_whole import LINE_COMMENT_START, without_block_comments

    styled = STYLE_BLOCK.sub(lambda hit: "\n" * hit[0].count("\n"), text)
    blocks = without_block_comments(styled)
    if "<details" not in blocks and "aria-expanded" not in blocks:
        return []
    code = "\n".join(
        "" if LINE_COMMENT_START.match(line) else line for line in blocks.split("\n")
    )
    found = [(match.start(), "<details>") for match in DETAILS_TAG.finditer(code)]
    for match in EXPANDED.finditer(code):
        head, element = _toggle_span(code, match.start())
        if CHEVRON.search(element) and not POPUP.search(head):
            found.append((match.start(), "aria-expanded with a chevron"))
    return [(code.count("\n", 0, at) + 1, what) for at, what in sorted(found)]


def disclosure_findings(
    texts: dict[str, str],
    web_judged: list[str],
    library: list[str],
    token_files: set[str],
    exempt_files: set[str],
) -> list[str]:
    """One shared disclosure part for each app: a hand-made toggle outside the library fails, and so does a second file of one `ui_library` entry that holds one."""
    from ui_library import library_entry
    from ui_raw import STYLE_SUFFIXES

    found: list[str] = []
    holders: dict[str, list[str]] = {}
    for name in web_judged:
        if name in token_files or name in exempt_files or name.endswith(STYLE_SUFFIXES):
            continue
        hits = disclosure_hits(texts[name])
        entry = library_entry(name, library)
        if hits and entry:
            holders.setdefault(entry, []).append(name)
        elif hits:
            found += [
                f"{name}:{line}: a hand-made disclosure toggle ({what}) outside the shared disclosure part; use that library part"
                + ("" if what == "<details>" else POPUP_STEP)
                for line, what in hits
            ]
    found += [
        f"disclosure: {len(names)} library files in {entry} hold a disclosure toggle ({', '.join(sorted(names))}). Keep one disclosure part"
        for entry, names in holders.items()
        if len(names) > 1
    ]
    return found


type LookMap = dict[tuple[str, str, str, str], list[tuple[str, str]]]
BOX_STEP = "make it a library part"
ZERO_OR_NONE = frozenset(
    {
        "",
        "0",
        "0px",
        "0rem",
        "0em",
        "0%",
        "none",
        "transparent",
        "inherit",
        "initial",
        "unset",
        "revert",
        "currentcolor",
        "auto",
    }
)
WIDTH_IGNORED = ZERO_OR_NONE | frozenset(
    {"100%", "100vw", "fit-content", "max-content", "min-content"}
)
TW_BG_NON_PAINT = frozenset(
    {
        "bg-transparent",
        "bg-none",
        "bg-current",
        "bg-inherit",
        "bg-auto",
        "bg-cover",
        "bg-contain",
        "bg-center",
        "bg-top",
        "bg-bottom",
        "bg-left",
        "bg-right",
        "bg-no-repeat",
        "bg-repeat",
        "bg-repeat-x",
        "bg-repeat-y",
        "bg-repeat-round",
        "bg-repeat-space",
        "bg-fixed",
        "bg-local",
        "bg-scroll",
    }
)
TW_BG_NON_PAINT_PREFIX = ("bg-clip-", "bg-origin-", "bg-opacity-", "bg-blend-")
TW_PAGE_MAX_W = frozenset(
    {
        "max-w-3xl",
        "max-w-4xl",
        "max-w-5xl",
        "max-w-6xl",
        "max-w-7xl",
        "max-w-page",
        "max-w-content",
        "max-w-container",
    }
)


SPACE = re.compile(r"\s+")
CSS_NO_RULES = re.compile(
    r"^@(?:-[a-z]+-)?keyframes\b|^@(?:font-face|page|property|theme)\b", re.IGNORECASE
)
PSEUDO_STATE = re.compile(
    r":(?:hover|focus|focus-visible|focus-within|active|disabled|checked|visited|before|after)\b|::"
)
NON_WRAPPER_TARGET = re.compile(
    r"^(?:img|svg|video|canvas|picture|iframe|figure|audio|h[1-6]|p|blockquote|figcaption|label|span|a|li|dd|dt)(?:[.:#[\s]|$)",
    re.IGNORECASE,
)
WRAPPER_SELECTOR = re.compile(
    r"(?:^|[.#_-])(?:page|shell|frame|container|wrapper|main|content|layout|app|body)(?:$|[.#_-])",
    re.IGNORECASE,
)
COMBINATOR_SPLIT = re.compile(r"[\s>~+]+")
PAGE_VAR = re.compile(
    r"var\(--[^)]*(?:page|content|container|layout|shell|max)[^)]*\)",
    re.IGNORECASE,
)
TW_BORDER_WIDTH = re.compile(r"^border(?:-[trblxyse])?(?:-(?:[1248]|\[[^\]]+\]))?$")
TW_SHADOW_SIZE = re.compile(
    r"^shadow(?:-(?:2xs|xs|sm|md|lg|xl|2xl|inner|\[[^\]]+\]))?$"
)
TW_ARBITRARY_MAX_W = re.compile(r"^max-w-\[([^\]]+)\]$")
TW_STATE_PREFIX = re.compile(
    r"(?:^|:)(?:hover|focus|focus-visible|focus-within|active|disabled|group-hover|peer-hover|placeholder|before|after):"
)
CLASS_ATTR = re.compile(r"""(?:className|class)\s*=\s*(?:\{\s*)?(["'`])([^"'`]+)\1""")
CLASS_HELPER = re.compile(
    r"""\b(?:cn|clsx|classNames|twMerge)\(\s*(["'`])([^"'`]+)\1"""
)


def _final_selector(selector: str) -> str:
    first = selector.split(",", 1)[0].strip()
    parts = [part for part in COMBINATOR_SPLIT.split(first) if part]
    return parts[-1] if parts else first


PAGE_WIDTH_PX = 800.0


def _norm(value: str) -> str:
    return SPACE.sub(" ", value.strip().strip("\"'")).lower()


def _is_page_width_value(value: str) -> bool:
    from ui_scale import length_px

    norm = _norm(value)
    if norm in WIDTH_IGNORED:
        return False
    if PAGE_VAR.search(norm):
        return True
    length = length_px(norm)
    return length is not None and length >= PAGE_WIDTH_PX


def _declarations_look(props: dict[str, str]) -> tuple[str, str, str, str] | None:
    bg = ""
    radius = ""
    border = ""
    shadow = ""
    for prop, raw in props.items():
        val = _norm(raw)
        if prop in ("background", "background-color") and val not in ZERO_OR_NONE:
            bg = val
        elif (
            prop == "border-radius"
            or (prop.startswith("border-") and prop.endswith("-radius"))
        ) and val not in ZERO_OR_NONE:
            radius = val
        elif (
            prop
            in (
                "border",
                "border-top",
                "border-right",
                "border-bottom",
                "border-left",
                "border-width",
            )
            and val not in ZERO_OR_NONE
            and not val.startswith(("0 ", "0px ", "none "))
        ):
            border = val
        elif prop == "box-shadow" and val not in ZERO_OR_NONE:
            shadow = val
    if bg and (radius or border or shadow):
        return (bg, radius, border, shadow)
    return None


def _tailwind_scan(
    class_str: str,
) -> tuple[tuple[str, str, str, str] | None, str | None]:
    bg: list[str] = []
    radius: list[str] = []
    border: list[str] = []
    shadow: list[str] = []
    width_hit: str | None = None
    for token in class_str.split():
        if TW_STATE_PREFIX.search(token):
            continue
        base = token.rsplit(":", 1)[-1]
        if (
            base.startswith("bg-")
            and base not in TW_BG_NON_PAINT
            and not base.startswith(TW_BG_NON_PAINT_PREFIX)
        ):
            bg.append(token)
        elif (
            base == "rounded" or base.startswith("rounded-")
        ) and base != "rounded-none":
            radius.append(token)
        elif TW_BORDER_WIDTH.fullmatch(base):
            border.append(token)
        elif TW_SHADOW_SIZE.fullmatch(base):
            shadow.append(token)
        if (
            base in TW_PAGE_MAX_W
            or base.startswith("max-w-screen-")
            or (match := TW_ARBITRARY_MAX_W.fullmatch(base))
            and _is_page_width_value(match[1].replace("_", " "))
        ):
            width_hit = token
    look = (
        (
            " ".join(sorted(bg)),
            " ".join(sorted(radius)),
            " ".join(sorted(border)),
            " ".join(sorted(shadow)),
        )
        if bg and (radius or border or shadow)
        else None
    )
    return look, width_hit


def _css_rules(
    lines: list[tuple[int, str]],
) -> list[tuple[int, str, dict[str, str], list[str]]]:
    from ui_raw import APPLY, DECLARATION, kebab

    rules: list[tuple[int, str, dict[str, str], list[str]]] = []
    stack: list[tuple[int, str, dict[str, str], list[str], bool]] = []
    pending_selector = ""
    pending_line = 0
    for number, line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if "{" in stripped:
            head, _, rest = stripped.partition("{")
            sel = (f"{pending_selector} {head}" if pending_selector else head).strip()
            sel_line = pending_line or number
            pending_selector = ""
            pending_line = 0
            is_at = sel.startswith("@")
            stack.append((sel_line, sel, {}, [], is_at))
            stripped = rest.strip()
        if stack and stripped:
            if "}" in stripped:
                before, _, _ = stripped.partition("}")
                if before.strip():
                    _collect_css_line(before, stack[-1], DECLARATION, APPLY, kebab)
                sel_line, sel, props, applies, is_at = stack.pop()
                inside_frames = any(CSS_NO_RULES.match(frame[1]) for frame in stack)
                if not is_at and not inside_frames and sel != ":root":
                    rules.append((sel_line, sel, props, applies))
            else:
                _collect_css_line(stripped, stack[-1], DECLARATION, APPLY, kebab)
        elif not stack and not stripped.endswith(";"):
            pending_selector = f"{pending_selector} {stripped}".strip()
            if not pending_line:
                pending_line = number
    return rules


def _collect_css_line(
    text: str,
    frame: tuple[int, str, dict[str, str], list[str], bool],
    decl_re: re.Pattern[str],
    apply_re: re.Pattern[str],
    kebab_fn: object,
) -> None:
    if frame[4]:
        return
    if apply_re.search(text):
        after = apply_re.split(text, maxsplit=1)[1].split(";", 1)[0].strip()
        if after:
            frame[3].append(after)
        return
    for match in decl_re.finditer(text):
        prop = kebab_fn(match[1])  # type: ignore[operator]
        frame[2][prop] = match[2].split(";", 1)[0].strip()


def _style_object_blocks(
    lines: list[tuple[int, str]], code: str
) -> list[tuple[int, str, dict[str, str]]]:
    from ui_raw import DECLARATION, kebab, object_depth, style_opening

    blocks: list[tuple[int, str, dict[str, str]]] = []
    opening = style_opening(lines, code)
    if opening is None:
        return blocks
    depth = 0
    start_line = 0
    header = ""
    props: dict[str, str] = {}
    for number, line in lines:
        opened = opening(line) if depth <= 0 else None
        if opened:
            start_line = number
            header = line[: opened.end()].strip()
            props = {}
            depth = object_depth(line, opened.start())
            body = line[opened.start() :]
        elif depth > 0:
            depth += object_depth(line)
            body = line
        else:
            continue
        for match in DECLARATION.finditer(body):
            props[kebab(match[1])] = match[2].split("}", 1)[0].strip()
        if depth <= 0:
            blocks.append((start_line, header, props))
            depth = 0
    return blocks


def _record_box_hit(
    found: list[str],
    seen_looks: LookMap,
    loc: str,
    key: str,
    in_lib: bool,
    box_label: str,
    look: tuple[str, str, str, str] | None,
    width_label: str | None,
) -> None:
    if look:
        seen_looks.setdefault(look, []).append((loc, key))
        if not in_lib:
            found.append(
                f"{loc}: a page-made box outside the library ({box_label}); {BOX_STEP}"
            )
    if width_label and not in_lib:
        found.append(
            f"{loc}: a page width limit outside the library ({width_label}); {BOX_STEP}"
        )


def _css_box_findings(
    name: str,
    lines: list[tuple[int, str]],
    in_lib: bool,
    seen_looks: LookMap,
) -> list[str]:
    found: list[str] = []
    for line_no, sel, props, applies in _css_rules(lines):
        if PSEUDO_STATE.search(sel):
            continue
        look = _declarations_look(props)
        target = _final_selector(sel)
        raw_mw = props.get("max-width", "")
        norm_mw = _norm(raw_mw)
        width_hit = (
            f"max-width: {raw_mw}"
            if raw_mw
            and norm_mw not in WIDTH_IGNORED
            and not norm_mw.endswith("ch")
            and not NON_WRAPPER_TARGET.match(target)
            and (WRAPPER_SELECTOR.search(target) or _is_page_width_value(raw_mw))
            else None
        )
        for applied in applies:
            tw_look, tw_width = _tailwind_scan(applied)
            look = look or tw_look
            width_hit = width_hit or tw_width
        _record_box_hit(
            found,
            seen_looks,
            f"{name}:{line_no}",
            f"{name}::{sel}",
            in_lib,
            sel,
            look,
            f"{sel}, {width_hit}" if width_hit else None,
        )
    return found


def _script_box_findings(
    name: str,
    lines: list[tuple[int, str]],
    in_lib: bool,
    seen_looks: LookMap,
) -> list[str]:
    from ui_raw import CLASS_WORDS, holds_word

    found: list[str] = []
    code = "\n".join(line for _, line in lines)
    for line_no, header, props in _style_object_blocks(lines, code):
        raw_mw = props.get("max-width", "")
        width_label = (
            f"maxWidth: {raw_mw}"
            if raw_mw
            and _norm(raw_mw) not in WIDTH_IGNORED
            and (WRAPPER_SELECTOR.search(header) or _is_page_width_value(raw_mw))
            else None
        )
        _record_box_hit(
            found,
            seen_looks,
            f"{name}:{line_no}",
            name,
            in_lib,
            "inline style",
            _declarations_look(props),
            width_label,
        )
    for line_no, line in lines if holds_word(code, CLASS_WORDS) else ():
        for word, pattern in (("class", CLASS_ATTR), ("(", CLASS_HELPER)):
            for match in pattern.finditer(line) if word in line else ():
                look, width_hit = _tailwind_scan(match[2])
                _record_box_hit(
                    found,
                    seen_looks,
                    f"{name}:{line_no}",
                    name,
                    in_lib,
                    "class",
                    look,
                    width_hit,
                )
    return found


def _duplicate_box_findings(
    seen_looks: LookMap,
) -> list[str]:
    found: list[str] = []
    for entries in seen_looks.values():
        deduped: list[str] = []
        keys: set[str] = set()
        for loc, key in entries:
            if key not in keys:
                keys.add(key)
                deduped.append(loc)
        if len(deduped) > 1:
            found.append(
                f"duplicate painted box definitions ({', '.join(deduped)}) are copies; keep one box part in the library"
            )
    return found


def box_findings(
    texts: dict[str, str],
    judged: list[str],
    library: list[str],
    token_files: set[str],
    exempt_files: set[str],
) -> list[str]:
    from ui_raw import STYLE_SUFFIXES
    from ui_whole import code_lines, inside

    found: list[str] = []
    seen_looks: LookMap = {}
    for name in judged:
        if name in token_files or name in exempt_files:
            continue
        in_lib = inside(name, library)
        lines = code_lines(texts[name])
        if name.endswith(STYLE_SUFFIXES):
            found += _css_box_findings(name, lines, in_lib, seen_looks)
        else:
            found += _script_box_findings(name, lines, in_lib, seen_looks)
    return found + _duplicate_box_findings(seen_looks)
