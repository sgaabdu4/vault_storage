"""HE-UI-SOURCE loading states: no Loading text on screen, a skeleton in each loading branch, and the static frame outside it."""

import json
import re
from pathlib import PurePosixPath

from plans import _is_test as is_test_path
from ui_audit_rules import blanked, line_of
from ui_exempt import STRING

TEXT_STEP = (
    "show a skeleton shaped like the content that will arrive, with no Loading words"
)
SKELETON_STEP = (
    "show a skeleton shaped like the content (a skeleton library, a Skeleton part "
    "or placeholder shapes) in place of text, a spinner or nothing"
)
FRAME_STEP = (
    "render the header, navigation and title at once and put the skeleton "
    "only on the parts that wait for data"
)
NO_SKELETON = "a loading branch that shows no skeleton"
STRINGS = re.compile(STRING)
LOADING_TEXT = re.compile(r"^\s*Loading\b|\b[Ll]oading(?:\.\.\.|…|&hellip;)\s*$")
HIDDEN_VALUE = re.compile(
    r"(?:(?:aria-[\w-]+|ariaLabel|semanticsLabel|semanticLabel)\s*[=:]\s*\{?"
    r"|\b(?:console\.\w+|debugPrint|print|logger\.\w+)\s*\((?:[^()\"'`\n]|\([^()]*\))*)\s*$"
)
MARKUP_TEXT = re.compile(r"[>}]([^<>{}]+)[<{]")
MARKUP_SUFFIXES = (".tsx", ".jsx", ".js", ".vue", ".svelte", ".html", ".astro")
SCRIPT_SUFFIXES = (".tsx", ".jsx", ".js", ".dart")
QUICK = re.compile(
    r"[Ll]oading|[Pp]ending|Suspense|#await|ConnectionState|Skeleton|Shimmer|animate-pulse"
)
QUICK_WORDS = ("oading", "ending", "Suspense", "#await", "ConnectionState") + (
    ("Skeleton", "Shimmer", "animate-pulse")
)
TEXT_QUICK = re.compile(r"[\"'`>]\s*Loading\b|[Ll]oading(?:\.\.\.|…|&hellip;)")
SKELETON_MARK = re.compile(r"[Ss]keleton|[Ss]himmer|animate-pulse")
TAG = re.compile(r"<([A-Za-z][\w.-]*)")
TAG_BEFORE = re.compile(r"<(/?)([A-Za-z][\w.-]*)")
BUSY_WORD = re.compile(r"(?i)spin|progress|loader|loading")
SHAPE_LOOK = re.compile(r"\b(?:class|className|style)\s*=")
CHILD_VALUE = re.compile(r"(?<!=)\{\s*[\"'`]|[>}]\s*\{[^<]*?\}\s*[<{]")
VUE_DIRECTIVE = re.compile(r"\bv-[\w:.-]+\s*=\s*(?:\"[^\"]*\"|'[^']*')")
CONDITION = re.compile(
    r"(?<![\w$.])(!\s*)?(?:[\w$]+\??\.)*(?!has[A-Z])[\w$]*"
    r"(?:Loading|Pending|loading|pending)\b"
    r"(?!\s*\(|\s*[!=]==?\s*(?:null|undefined)\b|\??\.(?!value\b))"
    r"|ConnectionState\.waiting|\bis\s+AsyncLoading\b"
)
STATE_COMPARE = re.compile(r"(?:(!)=|==)=?\s*[\"']loading[\"']")
STATUS_PENDING = re.compile(
    r"(?:[Ss]tatus|[Ss]tate|[Vv]iew|[Ss]tep|[Pp]hase)\s*(?:(!)=|==)=?\s*[\"']pending[\"']"
)
LOGIC = re.compile(r"&&|\|\|")
NO_DATA = re.compile(
    r"\s*\(?\s*(?:![\w$?.]+|[\w$?.]+\s*[!=]==?\s*(?:null|undefined))\s*\)?\s*$"
)
LOADING_WORD = re.compile(r"[Ll]oading|[Pp]ending|ConnectionState|AsyncLoading")
QUESTION = re.compile(r"(?<!\?)\?")
NOT_TERNARY = re.compile(r"[?.]|\s*[:),;=]")
IF_RETURN = re.compile(r"\bif\s*\(")
EARLY_RETURN = re.compile(r"\s*\{?\s*return\b")
MARKUP_RETURN = re.compile(r"\breturn\s*\(?\s*<")
RETURN_VALUE = re.compile(r"\breturn\b\s*\(?\s*")
NEXT_STATEMENT = re.compile(r"\n\s*(?:return|if|const|let|var|throw|final)\b")
FALLBACK = re.compile(
    r"<(?:React\.)?Suspense\b(?:[^>{]|\{[^{}]*\})*?\bfallback\s*=\s*(?=[{\"'])"
)
DART_LOADING = re.compile(
    r"\bAsyncLoading\s*\(\s*\)\s*=>|\b(case)\s+AsyncLoading\s*\(\s*\)\s*:"
    r"|\bloading\s*:\s*\(\s*\)\s*=>"
)
DART_WIDGET = re.compile(r"(?:return\s+)?(?:const\s+)?(?!Async[A-Z])[A-Z]")
NOTHING = frozenset(("null", "undefined", "false", "<></>"))
WEB_BUTTON = re.compile(r"<(button|(?:[A-Z][\w$.]*)?Button)\b")
DART_BUTTON = re.compile(r"\b(?:[A-Z]\w*)?Button(?:\.\w+)?\s*\(")
BUTTON_REACH = 800
CONDITION_REACH = 400
VUE_BRANCH = re.compile(
    r"<([\w.-]+)\b[^>]*?\bv-(?:if|else-if|show)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')"
    r"[^>]*?(/?)>"
)
VUE_FALLBACK = re.compile(r"<template\b[^>]*(?:#fallback|v-slot:fallback)[^>]*>")
SVELTE_AWAIT = re.compile(r"\{#await\b[^}]*\}")
SVELTE_IF = re.compile(r"\{#if\s+([^}]*)\}")
SVELTE_BLOCK = re.compile(r"\{([#:/])")
SVELTE_SHORT = re.compile(r"\s(?:then|catch)\b")
NOT_NEWLINE = re.compile(r"[^\n]")
AND = re.compile(r"&&")
NEXT_LOADING = re.compile(
    r"(?:^|/)app/(?!(?:.*/)?src/)(?:.*/)?loading\.(?:tsx|jsx|js)$"
)
NAME = re.compile(r"\b[A-Z][\w$]*")
WEB_FRAME = re.compile(r"<(header|nav|h1)\b")
DART_FRAME = re.compile(r"\b(Scaffold|AppBar|SliverAppBar|NavigationBar)\s*\(")
WEB_WRAPPER = re.compile(
    r"<((?:[A-Z][\w$.]*)?(?:Skeleton|Shimmer)[\w$.]*"
    r"|[a-z][\w-]*(?=[^>]*\b(?:class|className)\s*=[^>]*(?:animate-pulse|[Ss]keleton|[Ss]himmer)))"
    r"\b[^>]*?(?<!/)>"
)
DART_WRAPPER = re.compile(r"\b(?:Skeletonizer|Shimmer(?:\.\w+)?)\s*\(")
DEFINITION_PREFIX = frozenset(("export", "default", "async"))
IMPORT_ALIAS = re.compile(r"\b([A-Z][\w$]*)\s+as\s+([A-Z][\w$]*)\b")
DEFAULT_IMPORT = re.compile(r"\bimport\s+([A-Z][\w$]*)\s+from\s+[\"'](\.[^\"']*)[\"']")
DEFAULT_EXPORT = re.compile(
    r"\bexport\s+default\s+(?:async\s+)?(?:function\s+|class\s+)?([A-Z][\w$]*)"
)
WEB_DEFINITION = re.compile(r"\b(?:function|class|const|let)\s+([A-Z][\w$]*)")
WEB_EXPORT = re.compile(
    r"\bexport\s+(?:default\s+)?(?:async\s+)?(?:function|class|const|let)\s+([A-Z][\w$]*)"
)
DART_DEFINITION = re.compile(r"\bclass\s+([A-Z]\w*)")
OPEN, CLOSE = "([{", ")]}"

Branch = tuple[int, str, str | None]


def expression_end(code: str, start: int, stops: str) -> int:
    depth = 0
    for at in range(start, len(code)):
        char = code[at]
        if char in OPEN:
            depth += 1
        elif char in CLOSE:
            if depth == 0:
                return at
            depth -= 1
        elif depth == 0 and char in stops:
            return at
    return len(code)


def condition_start(code: str, end: int, logic: bool) -> int:
    """Where the condition before `end` starts; `logic` stops at `&&` and `||` as well."""
    depth = 0
    for at in range(end - 1, max(end - CONDITION_REACH, 0) - 1, -1):
        char = code[at]
        if char in CLOSE:
            depth += 1
        elif char in OPEN:
            if depth == 0:
                return at + 1
            depth -= 1
        elif depth == 0 and code.startswith("return", at):
            return at + len("return")
        elif depth == 0 and (
            (char in ";,?:" and not code.startswith("?.", at))
            or (logic and code.startswith(("&&", "||"), at - 1))
        ):
            return at + 1
    return max(end - CONDITION_REACH, 0)


def blank_string(text: str) -> str:
    if "\n" in text:
        return text[0] + NOT_NEWLINE.sub(" ", text[1:-1]) + text[-1]
    return text[0] + " " * (len(text) - 2) + text[-1]


def without_strings(code: str) -> str:
    return STRINGS.sub(lambda hit: blank_string(hit[0]), code)


def condition_sense(text: str) -> bool | None:
    """True for a loading condition, False for one that is only negated, None for neither."""
    hits = [
        *CONDITION.finditer(without_strings(text)),
        *STATE_COMPARE.finditer(text),
        *STATUS_PENDING.finditer(text),
    ]
    negated = [bool(hit[1]) for hit in hits]
    if not hits or (any(negated) and not all(negated)):
        return None
    return not negated[0]


def mixed_or(text: str) -> bool:
    """An `||` with a part that is neither a loading test nor a "no data yet" test, so its arm also shows when nothing loads."""
    parts = without_strings(text).split("||")
    return len(parts) > 1 and any(
        not condition_sense(part) and not NO_DATA.match(part) for part in parts
    )


def loading_condition(text: str) -> bool:
    """A condition that holds only while data loads: a loading flag, alone or with "no data yet" tests."""
    return condition_sense(text) is True and not mixed_or(text)


def string_part(text: str) -> bool:
    return len(text) > 1 and text[0] in "\"'`" and text[-1] == text[0]


def shown_part(body: str, dart: bool) -> bool:
    """A widget or markup, or nothing at all: each is what the screen shows while it waits."""
    text = blanked(body).strip().lstrip("(").strip()
    if dart:
        return bool(DART_WIDGET.match(text))
    return text.startswith("<") or text in NOTHING


def child_brace(bare: str, start: int) -> bool:
    """The condition opens a JSX child brace (after a tag or another child), not an attribute value, a call or a block."""
    before = bare[:start].rstrip()
    after = before[:-1].rstrip()
    return (
        before.endswith("{") and after.endswith((">", "}")) and not after.endswith("=>")
    )


def action_swap(body: str, other: str, dart: bool) -> bool:
    """A busy mark with no text that takes the place of a button is the state of an action."""
    shown = any(text.strip() for text in MARKUP_TEXT.findall(body))
    return bool(BUSY_WORD.search(body)) and not shown and button_at(other, dart)


def button_at(text: str, dart: bool) -> bool:
    text = text.strip().lstrip("(").strip()
    return bool(
        (DART_BUTTON if dart else WEB_BUTTON).match(text.removeprefix("const "))
    )


def closing_tag(code: str, tag: str, start: int) -> int:
    depth = 1
    for hit in re.finditer(rf"<(/?){re.escape(tag)}\b[^>]*?(/?)>", code[start:]):
        if hit[1]:
            depth -= 1
            if depth == 0:
                return start + hit.end()
        elif not hit[2]:
            depth += 1
    return len(code)


def in_button(bare: str, start: int, dart: bool) -> bool:
    """A busy mark inside a button is the state of an action, not of content that loads."""
    reach = max(start - BUTTON_REACH, 0)
    if dart:
        return any(
            expression_end(bare, hit.end(), "") > start
            for hit in DART_BUTTON.finditer(bare, reach, start)
        )
    for hit in WEB_BUTTON.finditer(bare, reach, start):
        close = expression_end(bare, hit.end(), ">")
        if not bare.startswith(">", close):
            continue
        shut = bare.startswith("/", close - 1)
        end = close + 1 if shut else closing_tag(bare, hit[1], close + 1)
        if end > start:
            return True
    return False


def arms_shown(body: str, other: str, child: bool, dart: bool) -> bool:
    """Both arms show a part, and at least one is markup or a widget, not two plain values; in a JSX child the loaded arm can be any render expression."""
    if dart:
        return shown_part(body, True) and shown_part(other, True)
    arms = [blanked(arm).strip().lstrip("(").strip() for arm in (body, other)]
    if child and arms[1] and (arms[0].startswith("<") or arms[0] in NOTHING):
        return True
    return any(arm.startswith("<") for arm in arms) and all(
        shown_part(arm, False) or (child and string_part(arm)) for arm in arms
    )


def ternary_branches(bare: str, code: str, dart: bool) -> list[Branch]:
    found: list[Branch] = []
    for at in (hit.start() for hit in QUESTION.finditer(bare)):
        if NOT_TERNARY.match(bare, at + 1) or not LOADING_WORD.search(
            code, max(at - CONDITION_REACH, 0), at
        ):
            continue
        start = condition_start(bare, at, logic=False)
        sense = condition_sense(code[start:at])
        mixed = mixed_or(code[start:at]) if sense else LOGIC.search(bare, start, at)
        if sense is None or mixed:
            continue
        colon = expression_end(bare, at + 1, ":;,")
        end = expression_end(bare, colon + 1, ":;,")
        body, other = code[at + 1 : colon], code[colon + 1 : end]
        if not sense:
            body, other = other, body
        if (
            arms_shown(body, other, child_brace(bare, start), dart)
            and not action_swap(body, other, dart)
            and not in_button(bare, start, dart)
        ):
            found.append((start, body, other))
    return found


def fallback_body(bare: str, code: str, start: int) -> str:
    if bare[start] == "{":
        return code[start + 1 : expression_end(bare, start + 1, "")]
    return code[start : bare.find(bare[start], start + 1) + 1]


def jsx_branches(bare: str, code: str) -> list[Branch]:
    found: list[Branch] = []
    for hit in AND.finditer(bare):
        start = condition_start(bare, hit.start(), logic=True)
        if not loading_condition(code[start : hit.start()]):
            continue
        body = code[hit.end() : expression_end(bare, hit.end(), ";,")]
        shown = body.strip().lstrip("(").strip()
        if (
            shown.startswith("<") or (string_part(shown) and child_brace(bare, start))
        ) and not in_button(bare, start, False):
            found.append((start, body, None))
    found.extend(
        (hit.start(), fallback_body(bare, code, hit.end()), None)
        for hit in FALLBACK.finditer(bare)
    )
    return found


def early_returns(bare: str, code: str, dart: bool) -> list[Branch]:
    """Each `if (loading) return <part>;` with the rest of its function, where the static frame would render."""
    found: list[Branch] = []
    for hit in IF_RETURN.finditer(bare):
        if not LOADING_WORD.search(code, hit.end(), hit.end() + CONDITION_REACH):
            continue
        close = expression_end(bare, hit.end(), "")
        returned = EARLY_RETURN.match(bare, close + 1)
        if returned is None or not loading_condition(code[hit.end() : close]):
            continue
        body_end = expression_end(bare, returned.end(), ";")
        statement = NEXT_STATEMENT.search(bare, returned.end(), body_end)
        if statement:
            body_end = statement.start()
        body = code[returned.end() : body_end]
        if not shown_part(body, dart):
            continue
        block_end = expression_end(bare, body_end, "")
        if returned[0].strip().startswith("{"):
            block_end = expression_end(bare, block_end + 1, "")
        rest = code[body_end:block_end]
        value = RETURN_VALUE.search(rest)
        if value and action_swap(body, rest[value.end() :], dart):
            continue
        if body.strip() not in NOTHING or MARKUP_RETURN.search(rest):
            found.append((hit.start(), body, rest))
    return found


def script_branches(name: str, code: str, bare: str) -> list[Branch]:
    dart = name.endswith(".dart")
    found = ternary_branches(bare, code, dart) + early_returns(bare, code, dart)
    if dart:
        for hit in DART_LOADING.finditer(bare):
            end = expression_end(bare, hit.end(), ";" if hit[1] else ",;")
            body = code[hit.end() : end]
            if shown_part(body, dart) and not in_button(bare, hit.start(), dart):
                found.append((hit.start(), body, None))
    else:
        found += jsx_branches(bare, code)
    if NEXT_LOADING.search(name):
        start = max(bare.find("export default"), 0)
        found.append((start, code[start:], None))
    return found


def suspense_slot(code: str, at: int) -> bool:
    """A slot template whose own parent is `<Suspense>`: the tag just before it opens Suspense or closes a sibling template."""
    start = code.rfind("<Suspense", 0, at)
    tags = TAG_BEFORE.findall(code, 0, at)
    return (
        start >= 0
        and closing_tag(code, "Suspense", code.find(">", start) + 1) > at
        and bool(tags)
        and tags[-1] in (("", "Suspense"), ("/", "template"))
    )


def svelte_end(code: str, start: int) -> int:
    """The end of a block's first part: its first `{:` or `{/` at the same depth."""
    depth = 0
    for hit in SVELTE_BLOCK.finditer(code, start):
        if hit[1] == "#":
            depth += 1
        elif depth == 0:
            return hit.start()
        elif hit[1] == "/":
            depth -= 1
    return len(code)


def markup_branches(name: str, code: str) -> list[Branch]:
    found: list[Branch] = []
    if name.endswith(".vue"):
        for hit in VUE_BRANCH.finditer(code):
            if loading_condition(hit[2] or hit[3] or ""):
                end = hit.end() if hit[4] else closing_tag(code, hit[1], hit.end())
                found.append((hit.start(), code[hit.start() : end], None))
        found.extend(
            (
                hit.start(),
                code[hit.end() : closing_tag(code, "template", hit.end())],
                None,
            )
            for hit in VUE_FALLBACK.finditer(code)
            if suspense_slot(code, hit.start())
        )
    if name.endswith(".svelte"):
        blocks = [*SVELTE_AWAIT.finditer(code)] + [
            hit for hit in SVELTE_IF.finditer(code) if loading_condition(hit[1])
        ]
        for hit in blocks:
            body = code[hit.end() : svelte_end(code, hit.end())]
            found.append(
                (hit.start(), "" if SVELTE_SHORT.search(hit[0]) else body, None)
            )
    return [branch for branch in found if not in_button(code, branch[0], False)]


def text_findings(name: str, code: str) -> list[str]:
    lines: dict[int, str] = {}
    for hit in STRINGS.finditer(code):
        line_start = code.rfind("\n", 0, hit.start()) + 1
        if LOADING_TEXT.search(hit[0][1:-1]) and not HIDDEN_VALUE.search(
            code, line_start, hit.start()
        ):
            lines.setdefault(line_of(code, hit.start()), hit[0][1:-1].strip())
    if name.endswith(MARKUP_SUFFIXES):
        for hit in MARKUP_TEXT.finditer(code):
            if LOADING_TEXT.search(hit[1]):
                shown = hit[1].lstrip()
                lines.setdefault(line_of(code, hit.end(1) - len(shown)), shown.strip())
    return [
        f"{name}:{line}: Loading text ({shown[:60]}) on screen; {TEXT_STEP}"
        for line, shown in sorted(lines.items())
    ]


def arb_findings(name: str, text: str) -> list[str]:
    try:
        values = json.loads(text)
    except ValueError:
        return []
    return [
        f"{name}:{line_of(text, max(text.find(json.dumps(key)), 0))}: "
        f"Loading text ({value[:60]}) on screen; {TEXT_STEP}"
        for key, value in (values.items() if isinstance(values, dict) else [])
        if not key.startswith("@")
        and isinstance(value, str)
        and LOADING_TEXT.search(value)
    ]


def placeholder_shapes(body: str) -> bool:
    """Plain markup tags with a look, no text and no busy mark draw the shapes of the content that will arrive."""
    tags = TAG.findall(body)
    return (
        bool(tags)
        and all(tag[0].islower() for tag in tags)
        and bool(SHAPE_LOOK.search(body))
        and not any(text.strip() for text in MARKUP_TEXT.findall(body))
        and not CHILD_VALUE.search(body)
        and not BUSY_WORD.search(VUE_DIRECTIVE.sub("", body))
    )


def skeleton_mark(body: str) -> bool:
    """A skeleton word outside comments; a pulse counts only on shapes with no text and no busy mark."""
    plain = not BUSY_WORD.search(body) and not any(
        text.strip() for text in MARKUP_TEXT.findall(body)
    )
    return any(
        hit[0] != "animate-pulse" or plain for hit in SKELETON_MARK.finditer(body)
    )


def definitions(name: str, text: str, every: bool) -> list[tuple[int, str]]:
    if name.endswith((".vue", ".svelte")):
        return [(0, PurePosixPath(name).stem)]
    if name.endswith(".dart"):
        pattern = DART_DEFINITION
    else:
        pattern = WEB_DEFINITION if every else WEB_EXPORT
        if not every and "export" not in text:
            return []
    return [(hit.start(), hit[1]) for hit in pattern.finditer(text)]


def top_level(text: str, start: int) -> bool:
    prefix = text[text.rfind("\n", 0, start) + 1 : start]
    return prefix == prefix.lstrip() and set(prefix.split()) <= DEFINITION_PREFIX


class Parts:
    """The UI parts each file defines, so a branch can follow a part to its own text."""

    def __init__(self, texts: dict[str, str], names: list[str]) -> None:
        self.texts = texts
        self.owner: dict[str, str] = {}
        for name in names:
            for _, part in definitions(name, texts[name], every=False):
                self.owner.setdefault(part, name)

    def part_text(self, name: str, part: str) -> str:
        """From the part's definition to the next definition in its file."""
        text = self.texts[name]
        starts = [
            (start, defined)
            for start, defined in definitions(name, text, every=True)
            if top_level(text, start)
        ]
        for index, (start, defined) in enumerate(starts):
            if defined == part:
                end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
                return text[start:end]
        return ""

    def skeleton(self, body: str, name: str, depth: int = 2) -> bool:
        """A skeleton mark in the branch, or in a part it shows, followed two parts deep."""
        if skeleton_mark(blanked(body)) or placeholder_shapes(body):
            return True
        if not depth:
            return False
        text = self.texts[name]
        local = {part for _, part in definitions(name, text, every=True)}
        imported: dict[str, tuple[str, str | None]] = {
            alias: (original, None)
            for original, alias in (
                IMPORT_ALIAS.findall(text) if " as " in text else []
            )
        }
        imported |= {
            alias: export
            for alias, spec in DEFAULT_IMPORT.findall(text)
            if (export := self.default_export(name, spec))
        }
        for shown in set(NAME.findall(without_strings(body))):
            part, owner = imported.get(shown, (shown, None))
            owner = owner or (name if part in local else self.owner.get(part))
            if owner and self.skeleton(self.part_text(owner, part), owner, depth - 1):
                return True
        return False

    def default_export(self, name: str, spec: str) -> tuple[str, str] | None:
        """The part a relative default import names, and the file that defines it."""
        from ui_atomic import _resolve_relative

        path = _resolve_relative(name, spec, self.texts)
        if path is None:
            return None
        if path.endswith((".vue", ".svelte")):
            return PurePosixPath(path).stem, path
        hit = DEFAULT_EXPORT.search(self.texts[path])
        return (hit[1], path) if hit else None


def frame_findings(name: str, code: str, bare: str) -> list[str]:
    if name.endswith(".dart"):
        wrapped = [
            hit.start()
            for hit in DART_WRAPPER.finditer(bare)
            if DART_FRAME.search(bare[hit.end() : expression_end(bare, hit.end(), "")])
        ]
    else:
        wrapped = [
            hit.start()
            for hit in WEB_WRAPPER.finditer(code)
            if WEB_FRAME.search(code[hit.end() : closing_tag(code, hit[1], hit.end())])
        ]
    return [
        f"{name}:{line_of(code, at)}: a skeleton that wraps the static frame; {FRAME_STEP}"
        for at in wrapped
    ]


def file_findings(name: str, parts: Parts) -> list[str]:
    code = parts.texts[name]
    route_fallback = bool(NEXT_LOADING.search(name))
    if not route_fallback and not any(word in code for word in QUICK_WORDS):
        return []
    if not route_fallback and not QUICK.search(code):
        return []
    found = text_findings(name, blanked(code)) if TEXT_QUICK.search(code) else []
    if PurePosixPath(name).stem.lower().endswith("button"):
        return found
    bare = without_strings(code)
    if name.endswith(SCRIPT_SUFFIXES):
        branches = script_branches(name, code, bare)
    else:
        branches = markup_branches(name, code)
    frame = DART_FRAME if name.endswith(".dart") else WEB_FRAME
    for start, body, rest in branches:
        line = line_of(code, start)
        if not parts.skeleton(body, name):
            found.append(f"{name}:{line}: {NO_SKELETON}; {SKELETON_STEP}")
        if rest is not None and set(frame.findall(rest)) - set(frame.findall(body)):
            found.append(
                f"{name}:{line}: a loading branch that hides the static frame; {FRAME_STEP}"
            )
    return found + frame_findings(name, code, bare)


def skeleton_parts(name: str, text: str) -> set[str]:
    """The skeleton parts that other files can use from this one."""
    from ui_exports import EXPORT_LIST

    parts = {part for _, part in definitions(name, text, every=False)}
    if not name.endswith((".dart", ".vue", ".svelte")):
        for listed in EXPORT_LIST.findall(text):
            parts |= set(NAME.findall(listed))
        parts |= set(DEFAULT_EXPORT.findall(text))
    return {part for part in parts if "skeleton" in part.lower()}


def shared_skeleton(texts: dict[str, str]) -> tuple[str, str] | None:
    """The skeleton part that other UI files use, with its file: `Skeleton` first, then the one that the most files use."""
    code = {
        name: text
        for name, text in texts.items()
        if name.endswith((*MARKUP_SUFFIXES, ".dart"))
        and not is_test_path(PurePosixPath(name))
    }
    owners: dict[str, str] = {}
    for name in sorted(code):
        for part in skeleton_parts(name, code[name]):
            owners.setdefault(part, name)
    ranked: list[tuple[bool, int, str, str]] = []
    for part, owner in owners.items():
        used = sum(
            name != owner
            and part in text
            and re.search(rf"\b{re.escape(part)}\b", text) is not None
            for name, text in code.items()
        )
        if used:
            ranked.append((part != "Skeleton", -used, part, owner))
    return min(ranked)[2:] if ranked else None


def skeleton_note(texts: dict[str, str], found: list[str]) -> str:
    """The words that follow the header of the UI findings and name the shared skeleton part; no finding line changes, so recorded findings stay old."""
    marks = (TEXT_STEP, SKELETON_STEP, FRAME_STEP)
    if not any(mark in hit for hit in found for mark in marks):
        return ""
    shared = shared_skeleton(texts)
    if shared is None:
        return ""
    return f" The project's shared skeleton part is `{shared[0]}` in {shared[1]}."


def loading_findings(
    texts: dict[str, str], judged: list[str], ui_paths: list[str]
) -> list[str]:
    from ui_whole import inside

    names = [name for name in judged if name.endswith((*MARKUP_SUFFIXES, ".dart"))]
    parts = Parts(texts, names)
    found = [item for name in names for item in file_findings(name, parts)]
    for name in sorted(texts):
        if (
            name.endswith(".arb")
            and inside(name, ui_paths)
            and not is_test_path(PurePosixPath(name))
        ):
            found.extend(arb_findings(name, texts[name]))
    return found
