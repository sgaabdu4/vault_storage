"""Positional selector and coordinate click checks for UI and E2E tests."""

import io
import re
import tokenize
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import PurePosixPath

from real_clock import (
    CLOSERS,
    OPENERS,
    closing,
    covered,
    hidden_spans,
    masked_text,
    ui_test,
)
from source_scan import blank_spans, line_starts, newline_offsets, scanned_spans

POSITIONAL_TAIL = "use a role and accessible name, a label or a data attribute"
SELECTOR_KEYWORDS = frozenset({"selector"})
UI_ONLY_CALLS = frozenset({"closest", "matches", "find", "contains"})
FIRST_ARG_CALLS = frozenset(
    ("click", "hover", "evaluate", "contains", "$", "$$", "$eval", "$$eval", "$x")
)
NEW_CALLS = frozenset(
    ("contains", "$", "$$", "$eval", "$$eval", "$x", "waitForXPath", "xpath object")
    + ("find_element_by_xpath", "find_elements_by_xpath")
)
SELECTOR_MODES = {
    "className": "class",
    "xpath": "xpath",
    "evaluate": "xpath",
    "$x": "xpath",
    "xpath object": "xpath",
    "waitForXPath": "xpath",
    "find_element_by_xpath": "xpath",
    "find_elements_by_xpath": "xpath",
}
FIND_ELEMENT_CALLS = frozenset(
    {"find_element", "find_elements", "findElement", "findElements"}
)
PY_SELECTOR_METHODS = frozenset(
    {
        "locator",
        "frame_locator",
        "query_selector",
        "query_selector_all",
        "wait_for_selector",
        "find_element",
        "find_elements",
        "find_element_by_xpath",
        "find_elements_by_xpath",
        "click",
        "hover",
    }
)
CSS_STRATEGIES = ("css_selector", "css selector")
CLASS_STRATEGIES = ("class_name", "class name")
NON_SELECTOR_ENGINES = (
    "text=",
    "role=",
    "label=",
    "placeholder=",
    "alt=",
    "title=",
    "data-testid=",
    "id=",
    "internal:",
)
SKIPPED_PY_TOKENS = frozenset(
    {tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT}
)
NTH_SELECTOR = re.compile(r":(nth-child|nth-of-type)\s*\([^)]*\)?")
XPATH_HEAD = re.compile(
    r"^\s*(?:\(\s*)?(?:xpath[=/]|(?<!:)\.?//[A-Za-z_*][\w:-]*)|.*::-p-xpath\("
)
NUMERIC_PREDICATE = re.compile(r"\[\s*(?:\d+|last\s*\(\s*\))\s*\]")
HASHED_CSS_MODULE = re.compile(
    r"\.[A-Za-z][A-Za-z0-9-]*(?:_[A-Za-z0-9-]+)+___?(?:[A-Za-z0-9_]|-(?!-)){5,}(?![A-Za-z0-9_-])"
    r"|\._[A-Za-z](?:[A-Za-z0-9-]|_(?!_))*_[A-Za-z0-9]{5,}_\d+(?![A-Za-z0-9_-])"
)
HASH_MARK = re.compile(r"[A-Z0-9]")
XPATH_OBJECT = re.compile(
    r"\s*(?=\{)(?:\{\s*(['\"]?)xpath\1\s*:|\{[^{}]*?\busing['\"]?\s*:\s*(['\"`])xpath\2)"
)
QUOTED_VALUE = re.compile(r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"")
CY_CALL = re.compile(r"\bcy\s*\.")
# A statement that surely brings a value of WebdriverIO into the file.
WDIO_NAMES = ("webdriverio", "@wdio/globals")
WDIO_IMPORT = re.compile(
    r"(?<![\w$.])(?:import\s++(?!type\b)(?P<names>(?:(?!\bimport\b)[\w$*{},\s])+?)\s*from"
    r"|(?:const|let|var)\s+(?:[A-Za-z_]\w*|\{[\w$:,\s]*\})\s*=\s*(?:await\s+import|require)\s*\()"
    r"\s*(['\"])(?:webdriverio|@wdio/globals)\2"
)
IMPORTED_VALUE = re.compile(r"\s*[\w$*]|.*?[{,]\s*(?!type\s+[\w$])[\w$*]", re.DOTALL)
# The file has a dollar of another library, or a dollar name that is no plain call: it binds it, hands it on or uses a member of it.
OTHER_DOLLAR = re.compile(
    r"\bfunction\s*\*?\s*\$\$?\s*\(|(?<![\w$.])\$\$?(?![\w${/])(?!\s*[(<])"
)
OTHER_LIBRARY = re.compile(r"jquery|cheerio", re.IGNORECASE)
PAGE_SCRIPT = re.compile(
    r"\.\s*(?:execute(?:Async)?|addInitScript|evaluate\w*)\s*(?:\?\.\s*)?(?=[<(])"
)
WRITTEN_IN_PLACE = re.compile(r"\s*(?:async\b|function\b|\(|[\w$]+\s*=>|['\"`])")
MOUSE_CLICK = re.compile(r"\bmouse\s*\.\s*click\s*\(")
TAP_AT_OFFSET = re.compile(r"\.\s*tapAt\s*\(\s*(?:const\s+)?Offset\s*\(")
SELECTOR_CALL = re.compile(
    r"(?:\b(?P<by>By)\s*\.\s*(?P<by_method>css|xpath|className)"
    r"|\bcy\s*\.\s*(?P<cy_method>get|xpath)"
    r"|\b(?:cy|Cypress|\w*[pP]age|\w*[bB]rowser|\w*[fF]rame)\s*\??\.\s*"
    r"(?P<dollar>\$x|\$\$?(?:eval)?)"
    r"|(?<![\w$])(?<![^.]\.)(?P<bare>\$\$?)"
    r"|\b(?P<doc>document)\s*\.\s*(?P<doc_method>evaluate)"
    r"|\.\s*(?P<method>locator|frameLocator|frame_locator"
    r"|querySelector(?:All)?|query_selector(?:_all)?|waitForSelector|waitForXPath"
    r"|wait_for_selector|find_elements?|findElements?"
    r"|closest|matches|find|contains|click|hover))(?:\s*<[^<>()\n]+>)?\s*\("
)


@dataclass(frozen=True)
class CallArg:
    start: int
    end: int
    raw: str
    keyword: str
    string: tuple[int, str, bool] | None


@dataclass(frozen=True)
class _SlashContext:
    text: str
    masked: str
    comment_blanked: str


def _line_offsets_in(text: str, start: int, end: int) -> list[int]:
    offsets: list[int] = []
    pos = start
    while pos < end:
        line_end = text.find("\n", pos, end)
        stop = end if line_end < 0 else line_end
        segment = text[pos:stop]
        stripped = segment.lstrip()
        if stripped:
            offsets.append(pos + len(segment) - len(stripped))
        if line_end < 0:
            break
        pos = line_end + 1
    return offsets or [start]


def _unescape_literal(literal: str, offset: int) -> tuple[str, list[int]]:
    if "\\" not in literal:
        return literal, []
    chars: list[str] = []
    offsets: list[int] = []
    index = 0
    while index < len(literal):
        if literal[index] == "\\" and index + 1 < len(literal):
            nxt = literal[index + 1]
            chars.append("\n" if nxt == "n" else "\t" if nxt == "t" else nxt)
            offsets.append(offset + index)
            index += 2
        else:
            chars.append(literal[index])
            offsets.append(offset + index)
            index += 1
    return "".join(chars), offsets


def _source_offset(offset: int, offsets: list[int], pos: int) -> int:
    return offsets[min(pos, len(offsets) - 1)] if offsets else offset + pos


def _join_chunks(
    text: str, chunks: list[tuple[int, str, bool]]
) -> tuple[int, str, bool]:
    base = chunks[0][0]
    parts: list[str] = []
    cursor = base
    is_raw = all(flag for _, _, flag in chunks)
    for at, piece, _ in chunks:
        if at > cursor:
            parts.append("".join("\n" if ch == "\n" else " " for ch in text[cursor:at]))
        parts.append(piece)
        cursor = at + len(piece)
    return base, "".join(parts), is_raw


def _unwrap_python_string(raw: str) -> tuple[int, str, bool] | None:
    start = 0
    while start < len(raw) and raw[start] in "rRbBuU":
        start += 1
    if start >= len(raw) or raw[start] not in "'\"":
        return None
    is_raw = "r" in raw[:start].lower()
    quote = (
        raw[start : start + 3]
        if raw[start : start + 3] in ("'''", '"""')
        else raw[start]
    )
    return start + len(quote), raw[start + len(quote) : len(raw) - len(quote)], is_raw


def _tok_pos(point: tuple[int, int], starts: list[int]) -> int:
    return starts[point[0] - 1] + point[1]


def _python_literal_piece(
    token: tokenize.TokenInfo, starts: list[int]
) -> tuple[int, str, bool] | None:
    offset = _tok_pos(token.start, starts)
    if token.type == tokenize.FSTRING_MIDDLE:
        return offset, token.string, False
    if token.type == tokenize.STRING and (
        unwrapped := _unwrap_python_string(token.string)
    ):
        return offset + unwrapped[0], unwrapped[1], unwrapped[2]
    return None


def _flush_arg(
    text: str,
    span: tuple[int, int],
    chunks: list[tuple[int, str, bool]],
    found: list[CallArg],
    keyword: str = "",
) -> tuple[int, int]:
    arg_start, arg_end = span
    if arg_start >= 0:
        found.append(
            CallArg(
                arg_start,
                arg_end,
                text[arg_start:arg_end].strip(),
                keyword,
                _join_chunks(text, chunks) if chunks else None,
            )
        )
    chunks.clear()
    return -1, -1


def _python_call_args(
    text: str,
    tokens: list[tokenize.TokenInfo],
    open_index: int,
    starts: list[int],
) -> list[CallArg]:
    found: list[CallArg] = []
    chunks: list[tuple[int, str, bool]] = []
    depth, arg_start, arg_end, kw, prev_name = 1, -1, -1, "", ""
    for index in range(open_index + 1, len(tokens)):
        token = tokens[index]
        kind, value = token.type, token.string
        if kind in SKIPPED_PY_TOKENS:
            continue
        at = _tok_pos(token.start, starts)
        if kind == tokenize.OP:
            depth += (value in OPENERS) - (value in CLOSERS)
            if depth == 0:
                _flush_arg(text, (arg_start, arg_end), chunks, found, kw)
                break
            if depth == 1 and value == ",":
                arg_start, arg_end = _flush_arg(
                    text, (arg_start, arg_end), chunks, found, kw
                )
                kw = prev_name = ""
                continue
            if depth == 1 and value == "=" and prev_name:
                chunks.clear()
                arg_start, arg_end, kw, prev_name = -1, -1, prev_name, ""
                continue
        if arg_start < 0:
            arg_start = at
        arg_end = _tok_pos(token.end, starts)
        if depth == 1 and (piece := _python_literal_piece(token, starts)):
            chunks.append(piece)
        prev_name = value if depth == 1 and kind == tokenize.NAME else ""
    return found


def _python_tokens(text: str) -> tuple[list[int], list[tokenize.TokenInfo]]:
    starts = line_starts(text)
    tokens: list[tokenize.TokenInfo] = []
    try:
        tokens.extend(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError):
        pass
    return starts, tokens


def _prev_code_tokens(
    tokens: list[tokenize.TokenInfo], index: int, count: int
) -> list[tokenize.TokenInfo]:
    found: list[tokenize.TokenInfo] = []
    cursor = index - 1
    while cursor >= 0 and len(found) < count:
        if tokens[cursor].type not in SKIPPED_PY_TOKENS:
            found.append(tokens[cursor])
        cursor -= 1
    return found


def _python_coordinate_args(args: list[CallArg]) -> list[CallArg]:
    by_name = {arg.keyword: arg for arg in args if arg.keyword in ("x", "y")}
    positional = [arg for arg in args if not arg.keyword]
    selected: list[CallArg] = []
    for axis, pos_index in (("x", 0), ("y", 1)):
        if axis in by_name:
            selected.append(by_name[axis])
        elif pos_index < len(positional):
            selected.append(positional[pos_index])
    return selected if len(selected) == 2 else []


def _python_hits(
    text: str, has_click: bool, has_selector: bool
) -> list[tuple[int, str]]:
    starts, tokens = _python_tokens(text)
    comment_blanked = blank_spans(
        text,
        (
            (_tok_pos(token.start, starts), _tok_pos(token.end, starts))
            for token in tokens
            if token.type == tokenize.COMMENT
        ),
    )
    hits: list[tuple[int, str]] = []
    for index, token in enumerate(tokens):
        if token.type != tokenize.OP or token.string != "(":
            continue
        prev = _prev_code_tokens(tokens, index, 3)
        if len(prev) < 2 or prev[0].type != tokenize.NAME or prev[1].string != ".":
            continue
        method = prev[0].string
        if (
            has_click
            and method == "click"
            and len(prev) >= 3
            and prev[2].type == tokenize.NAME
            and prev[2].string == "mouse"
        ):
            coords = _python_coordinate_args(
                _python_call_args(text, tokens, index, starts)
            )
            for arg in coords:
                hits.extend(
                    (at, "mouse.click")
                    for at in _line_offsets_in(comment_blanked, arg.start, arg.end)
                )
            continue
        if not has_selector or method not in PY_SELECTOR_METHODS:
            continue
        args = _python_call_args(text, tokens, index, starts)
        for offset, literal, is_raw, mode in _selected_strings(method, args):
            hits.extend(
                _literal_selector_hits(
                    comment_blanked, literal, offset, is_raw, mode, method in NEW_CALLS
                )
            )
    return hits


def _unwrap_slash_literal(
    raw: str, raw_template: bool = False
) -> tuple[int, str, bool] | None:
    if not raw or raw[0] == "/":
        return None
    if raw[0] in "`}":
        tail = 2 if raw.endswith("${") else 1 if raw.endswith("`") else 0
        return 1, raw[1 : len(raw) - tail], raw_template
    lead = 1 if raw[0] == "r" and len(raw) > 1 and raw[1] in "'\"" else 0
    quote = (
        raw[lead : lead + 3]
        if raw[lead : lead + 3] in ("'''", '"""')
        else raw[lead : lead + 1]
    )
    return lead + len(quote), raw[lead + len(quote) : len(raw) - len(quote)], bool(lead)


def _scan_slash_gap(
    text: str,
    body: str,
    base: int,
    bounds: tuple[int, int],
    state: tuple[int, int, int, int],
    chunks: list[tuple[int, str, bool]],
    found: list[CallArg],
) -> tuple[int, int, int, int]:
    cursor, limit = bounds
    depth, template_depth, arg_start, arg_end = state
    for pos in range(cursor, limit):
        ch = body[pos]
        if ch in OPENERS:
            depth += 1
        elif ch in CLOSERS:
            depth -= 1
        elif ch == "," and depth == 0 and template_depth == 0:
            arg_start, arg_end = _flush_arg(text, (arg_start, arg_end), chunks, found)
            continue
        if not ch.isspace():
            if arg_start < 0:
                arg_start = base + pos
            arg_end = base + pos + 1
    return depth, template_depth, arg_start, arg_end


def _slash_call_args(
    suffix: str, text: str, masked: str, open_paren: int
) -> list[CallArg]:
    close_paren = closing(masked, open_paren)
    body = text[open_paren + 1 : close_paren]
    base = open_paren + 1
    found: list[CallArg] = []
    chunks: list[tuple[int, str, bool]] = []
    state = (0, 0, -1, -1)
    raw_template = False
    cursor = 0
    for comment, start, close, _ in scanned_spans(body, suffix):
        depth, template_depth, arg_start, arg_end = _scan_slash_gap(
            text, body, base, (cursor, start), state, chunks, found
        )
        cursor = close
        if not comment:
            if arg_start < 0:
                arg_start = base + start
            arg_end = base + close
            raw = body[start:close]
            if raw.startswith("`") and depth == 0 and template_depth == 0:
                raw_template = body[:start].rstrip().endswith("String.raw")
            if raw.startswith("}"):
                template_depth = max(0, template_depth - 1)
            if (
                depth == 0
                and template_depth == 0
                and (unwrapped := _unwrap_slash_literal(raw, raw_template))
            ):
                chunks.append((base + start + unwrapped[0], unwrapped[1], unwrapped[2]))
            if raw.endswith("${") and raw[0] in "`}":
                template_depth += 1
            elif raw.endswith("`") and template_depth == 0:
                raw_template = False
        state = (depth, template_depth, arg_start, arg_end)
    _, _, arg_start, arg_end = _scan_slash_gap(
        text, body, base, (cursor, len(body)), state, chunks, found
    )
    _flush_arg(text, (arg_start, arg_end), chunks, found)
    return found


def _find_element_strings(args: list[CallArg]) -> list[tuple[int, str, bool, str]]:
    if len(args) < 2:
        return []
    by_arg = next((arg for arg in args if arg.keyword == "by"), args[0])
    val_arg = next((arg for arg in args if arg.keyword == "value"), args[1])
    if not val_arg.string:
        return []
    lowered = by_arg.raw.lower()
    if any(token in lowered for token in CLASS_STRATEGIES):
        return [(*val_arg.string, "class")]
    if "xpath" in lowered:
        return [(*val_arg.string, "xpath")]
    if any(token in lowered for token in CSS_STRATEGIES):
        return [(*val_arg.string, "default")]
    return []


def _first_arg_strings(
    call_name: str, args: list[CallArg]
) -> list[tuple[int, str, bool, str]]:
    if call_name in ("click", "hover"):
        named = next(
            (arg for arg in args if arg.keyword == "selector" and arg.string), None
        )
        if named and named.string:
            return [(*named.string, "default")]
    if call_name == "contains" and (len(args) < 2 or args[1].raw.startswith("{")):
        return []
    mode = SELECTOR_MODES.get(call_name, "default")
    return [(*args[0].string, mode)] if args[0].string and not args[0].keyword else []


def _selected_strings(
    call_name: str, args: list[CallArg]
) -> list[tuple[int, str, bool, str]]:
    if not args:
        return []
    if call_name in FIRST_ARG_CALLS:
        return _first_arg_strings(call_name, args)
    if call_name in FIND_ELEMENT_CALLS:
        return _find_element_strings(args)
    mode = SELECTOR_MODES.get(call_name, "default")
    return [
        (*arg.string, mode)
        for arg in args
        if arg.string and (not arg.keyword or arg.keyword in SELECTOR_KEYWORDS)
    ]


def _selector_segments(cleaned: str) -> list[tuple[int, str]]:
    pos = 0
    out: list[tuple[int, str]] = []
    for part in cleaned.split(">>"):
        out.append((pos, part))
        pos += len(part) + 2
    return out


def _literal_selector_hits(
    source_text: str,
    literal: str,
    offset: int,
    is_raw: bool = False,
    mode: str = "default",
    new_call: bool = False,
) -> list[tuple[int, str]]:
    decoded = literal
    offsets: list[int] = []
    if not is_raw:
        decoded, offsets = _unescape_literal(literal, offset)
    cleaned = QUOTED_VALUE.sub(lambda m: " " * len(m[0]), decoded)
    if mode == "class":
        return [
            (
                _source_offset(offset, offsets, max(0, match.start() - 1)),
                "hashed CSS-module class",
            )
            for match in HASHED_CSS_MODULE.finditer("." + cleaned)
        ]
    found: list[tuple[int, str]] = []
    for seg_start, segment in _selector_segments(cleaned):
        if segment.lstrip().startswith(NON_SELECTOR_ENGINES):
            continue
        checks: list[tuple[re.Pattern[str], str | None]] = [(NTH_SELECTOR, None)]
        if mode == "xpath" or XPATH_HEAD.match(segment):
            checks.append((NUMERIC_PREDICATE, "indexed XPath"))
        for pattern, label in checks:
            for match in pattern.finditer(segment):
                src_start = _source_offset(offset, offsets, seg_start + match.start())
                src_end = (
                    _source_offset(
                        offset,
                        offsets,
                        max(seg_start + match.start(), seg_start + match.end() - 1),
                    )
                    + 1
                )
                found.extend(
                    (at, label or match[1])
                    for at in _line_offsets_in(source_text, src_start, src_end)
                )
        found.extend(
            (
                _source_offset(offset, offsets, seg_start + match.start()),
                "hashed CSS-module class",
            )
            for match in HASHED_CSS_MODULE.finditer(segment)
            if not new_call or HASH_MARK.search(match[0].split("__", 1)[-1])
        )
    return found


def _slash_call_name(kind: str, call: re.Match[str], is_ui: bool) -> str | None:
    if call["by"] or call["doc"]:
        return call["by_method"] or call["doc_method"]
    if kind != "javascript":
        method = call["method"]
        return method if method and method not in UI_ONLY_CALLS else None
    if named := call["cy_method"] or call["dollar"] or call["bare"]:
        return named
    method = call["method"]
    return None if method in UI_ONLY_CALLS and not is_ui else method


def _wdio_dollar(
    context: _SlashContext, spans: list[tuple[int, int, bool]]
) -> list[tuple[int, int]] | None:
    """The scripts of the page, in which a bare dollar is not WebdriverIO's; None when no bare dollar of the file surely is, because the file imports no value of WebdriverIO, can have the name from elsewhere or hands a function of its own to the page."""
    text, masked = context.comment_blanked, context.masked
    if not any(name in text for name in WDIO_NAMES) or OTHER_LIBRARY.search(text):
        return None
    own = [
        found.span()
        for found in WDIO_IMPORT.finditer(text)
        if not covered(spans, found.start(), False)
        and (found["names"] is None or IMPORTED_VALUE.match(found["names"]))
    ]
    if not own or any(
        not covered(spans, name.start(), False)
        and not any(start <= name.start() < end for start, end in own)
        for name in OTHER_DOLLAR.finditer(text)
    ):
        return None
    scripts: list[tuple[int, int]] = []
    for script in PAGE_SCRIPT.finditer(masked):
        opened = _after_type_arguments(masked, script.end())
        if opened is None or not WRITTEN_IN_PLACE.match(text, opened + 1):
            return None
        scripts.append((opened, closing(masked, opened)))
    return scripts


def _after_type_arguments(masked: str, start: int) -> int | None:
    """Where the bracket of a call opens whose type arguments, if any, start at an offset; None when it is no call."""
    depth = 0
    for at in range(start, len(masked)):
        depth += (masked[at] == "<") - (masked[at] == ">" and masked[at - 1] != "=")
        if not depth and masked[at] != ">" and not masked[at].isspace():
            return at if masked[at] == "(" else None
    return None


def _slash_selector_hits(
    kind: str,
    suffix: str,
    context: _SlashContext,
    spans: list[tuple[int, int, bool]],
    is_ui: bool,
) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    scripts = _wdio_dollar(context, spans)
    for call in SELECTOR_CALL.finditer(context.text):
        if call["bare"] and (
            scripts is None or any(start < call.start() < end for start, end in scripts)
        ):
            continue
        if covered(spans, call.start(), False):
            continue
        call_name = _slash_call_name(kind, call, is_ui)
        if call_name is None:
            continue
        opened = call.end() - 1
        if call_name in FIND_ELEMENT_CALLS and (
            strategy := XPATH_OBJECT.match(context.text, call.end())
        ):
            call_name = "xpath object"
            opened = context.text.index("{", strategy.start())
        args = _slash_call_args(suffix, context.text, context.masked, opened)
        hits.extend(
            hit
            for offset, literal, is_raw, mode in _selected_strings(call_name, args)
            for hit in _literal_selector_hits(
                context.comment_blanked,
                literal,
                offset,
                is_raw,
                mode,
                call_name in NEW_CALLS,
            )
        )
    return hits


def _slash_click_hits(
    kind: str,
    suffix: str,
    context: _SlashContext,
    spans: list[tuple[int, int, bool]],
) -> list[tuple[int, str]]:
    pattern, label = (
        (TAP_AT_OFFSET, "tapAt(Offset)")
        if kind == "dart"
        else (MOUSE_CLICK, "mouse.click")
    )
    hits: list[tuple[int, str]] = []
    for match in pattern.finditer(context.text):
        if covered(spans, match.start(), False) or covered(
            spans, match.end() - 1, False
        ):
            continue
        args = _slash_call_args(suffix, context.text, context.masked, match.end() - 1)
        for arg in args[:2] if len(args) >= 2 else ():
            hits.extend(
                (at, label)
                for at in _line_offsets_in(context.comment_blanked, arg.start, arg.end)
            )
    return hits


def positional_selector_hits(
    name: str, text: str, kind: str, has_click: bool, has_selector: bool
) -> list[str]:
    """Each line where a UI or E2E test uses a positional selector or coordinate click."""
    if kind == "python":
        hits = _python_hits(text, has_click, has_selector)
    else:
        is_ui = ui_test(kind, name, text) or (
            kind == "javascript" and (".cy." in name or bool(CY_CALL.search(text)))
        )
        spans = hidden_spans(name, text, len(text))
        masked = masked_text(text, spans)
        comment_blanked = blank_spans(
            text, ((start, close) for start, close, is_comment in spans if is_comment)
        )
        context = _SlashContext(text, masked, comment_blanked)
        suffix = PurePosixPath(name).suffix
        hits = _slash_click_hits(kind, suffix, context, spans) if has_click else []
        if has_selector:
            hits.extend(_slash_selector_hits(kind, suffix, context, spans, is_ui))
    if not hits:
        return []
    lines = newline_offsets(text)
    found = dict.fromkeys(
        (bisect_left(lines, at) + 1, label) for at, label in sorted(hits)
    )
    return [
        f"{name}:{line} uses a positional selector ({label}): {POSITIONAL_TAIL}"
        for line, label in found
    ]
