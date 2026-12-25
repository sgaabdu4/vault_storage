"""Comments and literals of slash-comment sources and Python, found by one scanner that skips strings, templates and regexes."""

import io
import re
import tokenize
from bisect import bisect_right
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

CONTROL_KEYWORD_BEFORE = re.compile(r"(?<![.$])\b(if|while|for|with)\s*$")
JAVASCRIPT = {".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"}
SLASH = {".dart", ".rs", ".swift", *JAVASCRIPT}
HASH = {".py", ".pyi", ".sh", ".bash", ".zsh"}
CHARACTER = re.compile(r"'(\\.[^']{0,8}|[^'\\\n])'")
NESTED_BLOCKS = {".dart", ".rs", ".swift"}
REPLY_SUFFIXES = frozenset({*JAVASCRIPT, ".dart", ".py"})
REPLY_MARKS = ("Query.", ".from(", ".ok", ".status")
NOT_NEWLINE = re.compile(r"[^\n]")
NOT_LINE_BREAK = re.compile(r"[^\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]")
RAW = {".rs": re.compile(r'b?r(#*)"'), ".dart": re.compile(r"r('''|\"\"\"|'|\")")}
INTERPOLATION_STOP = re.compile(r"[{}'\"]|/[/*]")
STRING_STOP = re.compile(r"[\\'\"`$\n]")
QUOTE = re.compile(r"'''|\"\"\"|['\"]")
QUOTE_MARKS = ("'", '"', "`")
KEYWORD_BEFORE = r"(?<![.$])\b(return|typeof|case|default|do|else|in|of|new|delete|void|throw|yield|await)"
REGEX_BEFORE = re.compile(
    rf"(^|[(,=:\[!&|?{{}};+\-*%<>~^]|\.\.\.|{KEYWORD_BEFORE})\s*$"
)
PREFIX_NOT = re.compile(rf"{KEYWORD_BEFORE}!$")
REGEX_BODY = r"(?:\\[^\n]|\[(?:\\[^\n]|[^\]\\\n])*\]|[^/\\\[\n])+/"
REGEX = re.compile(rf"/(?![/*]){REGEX_BODY}")

KEPT_CHARACTERS = 128_000_000
KEPT: dict[tuple[str, str], object] = {}
ROOM = [0]


@contextmanager
def keeping_scans() -> Generator[None]:
    """Until the block ends, each text is scanned one time for every rule; a text that no longer fits in KEPT_CHARACTERS is scanned at each use."""
    outer = ROOM[0]
    ROOM[0] = outer or KEPT_CHARACTERS
    try:
        yield
    finally:
        if not outer:
            ROOM[0] = 0
            KEPT.clear()


def once[T](kind: str, text: str, make: Callable[[], T]) -> T:
    """What make() reads from the text, made one time while keeping_scans is open."""
    key = (kind, text)
    if key in KEPT:
        return cast(T, KEPT[key])
    made = make()
    if len(text) < ROOM[0]:
        KEPT[key] = made
        ROOM[0] -= len(text)
    return made


def lacks(text: str, words: Iterable[str]) -> bool:
    """Whether the text holds none of the lower-case words in any letter case, also not with one of the four letters outside ASCII that a pattern without case reads as ASCII."""
    lowered = text.lower()
    return not any(word in lowered for word in words) and (
        text.isascii()
        or not any(letter in text for letter in "\u0130\u0131\u017f\u212a")
    )


def token_start(suffix: str, inside: bool) -> re.Pattern[str]:
    """Where a comment or literal of the language can start, with each plain one-line string, and each comment of JavaScript, taken whole; inside a `${...}` of JavaScript a brace counts too."""
    quoted = "|".join(
        rf"{q}(?!{q}{q})(?:[^{q}\\\n$]+|\\.|\$(?!\{{))*+{q}" for q in "'\""
    )
    if suffix in JAVASCRIPT:
        comment = r"//[^\n]*|/\*(?:.*?\*/|.*)"
        opens = rf"{comment}|/(?={REGEX_BODY})|['\"`{'{}' if inside else ''}]"
        return re.compile(f"{quoted}|{opens}", re.DOTALL)
    raw = r"/(?=[/*])|['\"]|b?r#*['\"]"
    return re.compile(raw if suffix == ".rs" else f"{quoted}|{raw}", re.DOTALL)


def interpolation_end(text: str, index: int, found: list[tuple[int, int]]) -> int:
    """Index just past the `${...}` expression of a Dart string, whose body starts at index; nested strings and braces count, and each comment in it joins found."""
    depth = 1
    while depth and (stop := INTERPOLATION_STOP.search(text, index)):
        at = stop.start()
        if text[at] == "/" and text[at - 1 : at] == "~":
            index = at + 1
            continue
        if text[at] == "/":
            index = comment_end(text, at, ".dart")
            found.append((at, index))
            continue
        raw = (
            string_at(text, at - 1, ".dart", found)
            if text[at - 1 : at] == "r"
            else None
        )
        if (close := raw or string_at(text, at, ".dart", found)) is not None:
            index = close
        else:
            depth += (text[at] == "{") - (text[at] == "}")
            index = at + 1
    return index if depth == 0 else len(text)


def string_end(
    text: str,
    index: int,
    quote: str,
    raw: bool,
    line: bool = False,
    found: list[tuple[int, int]] | None = None,
) -> int:
    """Index just past the string that opens at index with quote; a line string stops at a newline, and an interpolated Dart string skips its `${...}` expressions."""
    while stop := STRING_STOP.search(text, index):
        index = stop.start()
        if text[index] == "\\" and not raw:
            index += 2
        elif found is not None and text.startswith("${", index):
            index = interpolation_end(text, index + 2, found)
        elif text.startswith(quote, index):
            return index + len(quote)
        elif line and text[index] == "\n":
            return index
        else:
            index += 1
    return len(text)


def string_at(
    text: str, index: int, suffix: str, found: list[tuple[int, int]] | None = None
) -> int | None:
    """Index just past a string or regex literal starting at index, else None; comments inside a Dart `${...}` join found."""
    previous = text[index - 1 : index]
    raw = None if previous.isalnum() or previous == "_" else RAW.get(suffix)
    opened = raw.match(text, index) if raw is not None else None
    if opened is not None:
        closing = '"' + opened.group(1) if suffix == ".rs" else opened.group(1)
        return string_end(text, opened.end(), closing, True)
    quote = QUOTE.match(text, index)
    if quote is not None and (quote.group(0) != "'" or suffix != ".rs"):
        line = len(quote.group(0)) == 1 and suffix != ".rs"
        interpolated = ([] if found is None else found) if suffix == ".dart" else None
        return string_end(text, quote.end(), quote.group(0), False, line, interpolated)
    regex = REGEX.match(text, index) if suffix in JAVASCRIPT else None
    return regex.end() if regex and regex_allowed(text, index) else None


def regex_allowed(text: str, index: int) -> bool:
    """Whether `/` at index starts a regex: after an operator, keyword or control condition; a postfix `++`, `--` or non-null `!` ends a value, so `/` there divides."""
    before = text[max(0, index - 200) : index].rstrip()
    if before.endswith(("++", "--")) or (
        before.endswith("!")
        and (before[-2:-1].isalnum() or before[-2:-1] in "_$)]")
        and not PREFIX_NOT.search(before[-16:])
    ):
        return False
    if not before.endswith(")"):
        return REGEX_BEFORE.search(before[-16:]) is not None
    depth = 0
    for position in range(len(before) - 1, -1, -1):
        depth += {")": 1, "(": -1}.get(before[position], 0)
        if depth == 0:
            return CONTROL_KEYWORD_BEFORE.search(before[:position]) is not None
    return False


def template_end(text: str, index: int) -> tuple[int, bool]:
    """Index just past a template's text, and whether a ${ expression opened there."""
    while stop := STRING_STOP.search(text, index):
        index = stop.start()
        if text[index] == "\\":
            index += 2
        elif text[index] == "`":
            return index + 1, False
        elif text.startswith("${", index):
            return index + 2, True
        else:
            index += 1
    return len(text), False


def code_step(
    text: str,
    index: int,
    suffix: str,
    depths: list[int],
    found: list[tuple[int, int]] | None = None,
) -> int | None:
    """Index past a template segment, interpolation brace or literal at index, else None; comments inside a Dart `${...}` join found."""
    character = text[index]
    if suffix in JAVASCRIPT and (
        character == "`" or (character == "}" and depths[-1:] == [0])
    ):
        if character == "}":
            depths.pop()
        close, interpolating = template_end(text, index + 1)
        depths.extend([0] if interpolating else [])
        return close
    if depths and character in "{}":
        depths[-1] += 1 if character == "{" else -1
        return index + 1
    return string_at(text, index, suffix, found)


def comment_end(text: str, index: int, suffix: str) -> int:
    """Index just past the comment at index; Dart, Rust and Swift block comments nest."""
    if text[index + 1] == "/":
        close = text.find("\n", index + 2)
        return len(text) if close < 0 else close
    if suffix not in NESTED_BLOCKS:
        close = text.find("*/", index + 2)
        return len(text) if close < 0 else close + 2
    depth, at = 1, index + 2
    while depth and at < len(text):
        if text.startswith("*/", at):
            depth, at = depth - 1, at + 2
        elif text.startswith("/*", at):
            depth, at = depth + 1, at + 2
        else:
            at += 1
    return at if not depth else len(text)


def scanned_spans(text: str, suffix: str) -> tuple[tuple[bool, int, int, bool], ...]:
    """(whether a comment, start, end, whether it is a comment that only blanks precede on its line) of each comment and literal."""
    return once(f"spans {suffix}", text, lambda: tuple(scan(text, suffix)))


def leads(text: str, last: int, start: int) -> bool:
    """Whether only blanks lie between start and its line's start, given the end of the last comment or literal before it."""
    line = text.rfind("\n", last, start) + 1
    return bool(line or not last) and not text[line:start].strip(" \t\r")


def scan(text: str, suffix: str) -> Iterator[tuple[bool, int, int, bool]]:
    index, last = 0, 0
    depths: list[int] = []
    found: list[tuple[int, int]] = []
    starts = token_start(suffix, False), token_start(suffix, True)
    while stop := starts[bool(depths)].search(text, index):
        index, close = stop.span()
        character = text[index]
        if character in "'\"" and close > index + 1:
            yield False, index, close, False
        elif text.startswith(("//", "/*"), index) and not (
            suffix == ".dart" and text[index - 1 : index] == "~"
        ):
            if suffix not in JAVASCRIPT:
                close = comment_end(text, index, suffix)
            yield True, index, close, leads(text, last, index)
        elif (end := code_step(text, index, suffix, depths, found)) is not None:
            close = end
            if character not in "{}" or close > index + 1:
                yield False, index, close, False
            yield from ((True, start, end, False) for start, end in found)
            found.clear()
        else:
            literal = CHARACTER.match(text, index) if character == "'" else None
            index = literal.end() if literal else index + 1
            last = index if literal else last
            continue
        index = last = close


def comment_spans(text: str, suffix: str) -> Iterator[tuple[int, int, bool]]:
    """(start, end, whether only blanks precede it on its line) of each comment outside literals."""
    opened = "//" in text or "/*" in text
    return (
        (start, close, blank)
        for comment, start, close, blank in (
            scanned_spans(text, suffix) if opened else ()
        )
        if comment
    )


def may_hold_block(name: str, text: str, open_comment: re.Pattern[str]) -> bool:
    """Whether two comment lines may follow each other; most files hold no such sign and need no scan."""
    suffix = PurePosixPath(name).suffix
    slash = suffix in SLASH
    starred = slash and "/*" in text
    if starred and (suffix not in JAVASCRIPT or open_comment.search(text)):
        return True
    token = "//" if slash else "#"
    previous_marked = False
    for line in text.split("\n") if starred else text.splitlines():
        marked = token in line or (starred and "/*" in line)
        if previous_marked and marked:
            return True
        previous_marked = marked
    return False


def blank_spans(
    text: str, spans: Iterable[tuple[int, int]], kept: re.Pattern[str] = NOT_NEWLINE
) -> str:
    """The text with each span turned to spaces, except the characters that kept leaves."""
    parts: list[str] = []
    last = 0
    for start, close in spans:
        span = text[start:close]
        one_line = len(f"{span}.".splitlines()) == 1
        blank = " " * len(span) if one_line else kept.sub(" ", span)
        parts += [text[last:start], blank]
        last = close
    return "".join([*parts, text[last:]])


def code_without_comments(text: str, suffix: str) -> str:
    """The text with each comment turned to spaces, line breaks kept."""
    return once(
        f"code {suffix}",
        text,
        lambda: blank_spans(
            text, [(start, close) for start, close, _ in comment_spans(text, suffix)]
        ),
    )


def outside(
    start: int, close: int, comments: list[tuple[int, int]]
) -> Iterator[tuple[int, int]]:
    """Parts of the literal from start to close that no comment inside a Dart `${...}` covers; comments are in file order."""
    at = bisect_right(comments, start, key=lambda comment: comment[0])
    while at < len(comments) and comments[at][0] < close:
        begin, end = comments[at]
        if end < close:
            yield start, begin
            start = end
        at += 1
    yield start, close


PYTHON_LITERALS = frozenset(
    {
        tokenize.STRING,
        tokenize.FSTRING_MIDDLE,
        getattr(tokenize, "TSTRING_MIDDLE", tokenize.STRING),
    }
)


def line_starts(text: str) -> list[int]:
    """The offset where each line starts, for turning a token's (row, column) into an offset."""
    starts = [0]
    for line in text.split("\n"):
        starts.append(starts[-1] + len(line) + 1)
    return starts


class PythonMark(NamedTuple):
    """A comment or literal token of Python: its offsets, its line, its text and whether only blanks precede it on its line."""

    kind: int
    start: int
    close: int
    line: int
    string: str
    alone: bool


def python_marks(text: str) -> tuple[list[PythonMark], bool]:
    """The comments and literals of Python source up to the first token that cannot be read, and whether every token was read."""
    return once("python marks", text, lambda: _python_marks(text))


def _python_marks(text: str) -> tuple[list[PythonMark], bool]:
    starts = line_starts(text)
    marks: list[PythonMark] = []
    try:
        for kind, string, (row, column), (
            end_row,
            end,
        ), line in tokenize.generate_tokens(io.StringIO(text).readline):
            if kind == tokenize.COMMENT or kind in PYTHON_LITERALS:
                start, close = starts[row - 1] + column, starts[end_row - 1] + end
                alone = kind == tokenize.COMMENT and line.strip().startswith("#")
                marks.append(PythonMark(kind, start, close, row, string, alone))
    except (tokenize.TokenError, SyntaxError):
        return marks, False
    return marks, True


def python_literal_spans(text: str) -> list[tuple[int, int]]:
    marks, whole = python_marks(text)
    literals = [mark for mark in marks if mark.kind in PYTHON_LITERALS]
    return [(mark.start, mark.close) for mark in literals] if whole else []


def without_literals(name: str, text: str) -> str:
    """The text with the inside of each string and regex literal turned to spaces, its first and last character and every line break kept, so a form that names the opening quote still matches."""
    suffix = PurePosixPath(name).suffix
    return once(f"masked {suffix}", text, lambda: _without_literals(suffix, text))


def _without_literals(suffix: str, text: str) -> str:
    if suffix in SLASH:
        scanned = scanned_spans(text, suffix)
        comments = [(start, close) for comment, start, close, _ in scanned if comment]
        spans = [
            piece
            for comment, start, close, _ in scanned
            if not comment
            for piece in outside(start, close, comments)
        ]
    elif suffix in {".py", ".pyi"}:
        spans = python_literal_spans(text)
    else:
        return text
    inside = ((start + 1, close - 1) for start, close in spans if close - start > 2)
    return blank_spans(text, inside, NOT_LINE_BREAK)


UNMASKED = {".js", ".jsx", ".tsx", ".swift"}
LITERAL_SIGNS = frozenset("'\"`/")
MULTI_LINE_OPENERS = {
    ".py": ("'''", '"""', "\\\n"),
    ".pyi": ("'''", '"""', "\\\n"),
    ".dart": ("'''", '"""', "\\\n"),
    **dict.fromkeys(JAVASCRIPT, ("`", "\\\n")),
    ".rs": ('"', "/*"),
}


def literal_free_lines(root: Path, name: str) -> Callable[[int, str, str | None], str]:
    """Each line of the file with its literals blanked; a line that differs on disk stays as given. Tools that read JSX text or Swift raw strings are not read by the scanner, so those files keep the line as given. Given the text before a hit, a line with no quote or slash there and a file with no multi-line opener stays as given without a scan."""
    suffix = PurePosixPath(name).suffix
    openers = MULTI_LINE_OPENERS.get(suffix)
    read: list[tuple[str, list[str], bool]] = []
    blanked: list[list[str]] = []

    def line(number: int, text: str, before: str | None = None) -> str:
        if openers is None or suffix in UNMASKED:
            return text
        if not read:
            try:
                raw = (root / name).read_text(errors="replace")
            except OSError:
                raw = ""
            raw = raw.replace("\r\n", "\n").replace("\r", "\n")
            read.append((raw, raw.splitlines(), any(o in raw for o in openers)))
        raw, lines, multi = read[0]
        if before is not None and not multi and LITERAL_SIGNS.isdisjoint(before):
            return text
        if not blanked:
            code = code_without_comments(raw, suffix) if suffix == ".rs" else raw
            blanked.append(without_literals(name, code).splitlines())
        same = len(blanked[0]) == len(lines) and lines[number - 1 : number] == [text]
        return blanked[0][number - 1] if same else text

    return line


JS_SIMPLE_ESCAPES = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
}


def _decode_js_hex(text: str) -> str | None:
    try:
        code = int(text, 16)
    except ValueError:
        return None
    return chr(code) if 0 <= code <= 0x10FFFF else None


def _decode_js_unicode(raw: str, idx: int) -> tuple[str, int] | None:
    if raw[idx : idx + 1] == "{" and (close := raw.find("}", idx + 1)) > idx + 1:
        decoded = _decode_js_hex(raw[idx + 1 : close])
        return (decoded, close + 1) if decoded is not None else None
    if (
        idx + 4 <= len(raw)
        and (decoded := _decode_js_hex(raw[idx : idx + 4])) is not None
    ):
        return decoded, idx + 4
    return None


def _decode_js_escape(raw: str, idx: int) -> tuple[str, int]:
    ch = raw[idx]
    if ch in "\r\n\u2028\u2029":
        return "", idx + (2 if raw[idx : idx + 2] == "\r\n" else 1)
    if (
        ch == "x"
        and idx + 3 <= len(raw)
        and (decoded := _decode_js_hex(raw[idx + 1 : idx + 3])) is not None
    ):
        return decoded, idx + 3
    if ch == "u" and (uni := _decode_js_unicode(raw, idx + 1)) is not None:
        return uni
    return JS_SIMPLE_ESCAPES.get(ch, ch), idx + 1


def unescape_js_string(raw: str) -> str:
    """Decode JavaScript/TypeScript string literal escapes (\\uXXXX, \\u{...}, \\xXX, continuations, simple escapes)."""
    if "\\" not in raw:
        return raw
    out: list[str] = []
    idx, length = 0, len(raw)
    while idx < length:
        if raw[idx] == "\\" and idx + 1 < length:
            decoded, idx = _decode_js_escape(raw, idx + 1)
            out.append(decoded)
        else:
            out.append(raw[idx])
            idx += 1
    return "".join(out)


def newline_offsets(text: str) -> list[int]:
    """Byte/char offsets of each newline in text for O(log N) line lookup."""
    return once("newlines", text, lambda: _newline_offsets(text))


def _newline_offsets(text: str) -> list[int]:
    offsets: list[int] = []
    pos = text.find("\n")
    while pos != -1:
        offsets.append(pos)
        pos = text.find("\n", pos + 1)
    return offsets


def reply_candidates(
    root: Path,
    names: Iterable[str],
    skip: tuple[str, ...],
    texts: dict[str, str] | None = None,
) -> dict[str, str]:
    """The sources among `names` that hold a backend query or a reply check, each read once: from `texts` when the caller holds every file, else from disk."""
    found: dict[str, str] = {}
    for name in names:
        if PurePosixPath(name).suffix not in REPLY_SUFFIXES or name.startswith(skip):
            continue
        if texts is not None:
            text = texts.get(name)
        elif (path := root / name).is_file() and not path.is_symlink():
            text = path.read_text(errors="replace")
        else:
            text = None
        if text is not None and any(mark in text for mark in REPLY_MARKS):
            found[name] = text
    return found


HOME_ROOTS = ("/home/", "/Users/", "\\Users\\")


def has_home_root(text: str) -> bool:
    return HOME_ROOTS[0] in text or HOME_ROOTS[1] in text or HOME_ROOTS[2] in text


def text_home_paths(name: str, text: str, document: bool = False) -> list[str]:
    if not has_home_root(text):
        return []
    from secret_text import home_paths

    return home_paths(name, enumerate(text.splitlines(), 1), document)


def private_body_text(body: str) -> list[str]:
    """The refusals of private text in a pull request body; the closing footer that Claude Code writes keeps its session link, which `reject_attribution` judges."""
    from agent_hooks import without_attribution_footer
    from plan_private import marked_lines

    lines = body.rstrip().splitlines()
    end = len(lines)
    # A tool can write a hidden comment after the footer; the comment itself is judged.
    while end and (not lines[end - 1].strip() or lines[end - 1].startswith("<!--")):
        end -= 1
    kept = without_attribution_footer("\n".join(lines[:end])).splitlines()
    judged = [*enumerate(kept, 1), *enumerate(lines[end:], end + 1)]
    return text_home_paths("PR body", body) + marked_lines("PR body", judged)


def home_diff_headers(diff: str) -> Iterator[str]:
    """New file headers for patches with a home root on an added line."""
    for root in HOME_ROOTS:
        pos = diff.find(root)
        while pos != -1:
            line = diff.rfind("\n", 0, pos) + 1
            if diff[line] == "+":
                patch = diff.rfind("\ndiff --git ", 0, line) + 1
                header = diff.find("\n+++ ", patch, line)
                if header != -1 and header + 1 < line:
                    yield diff[header + 5 : diff.index("\n", header + 1)]
                    pos = diff.find("\ndiff --git ", pos)
                    if pos == -1:
                        break
            pos = diff.find(root, pos + 1)


def split_outside(line: str) -> list[str]:
    """Split a line at semicolons that are outside quotes and brackets."""
    parts: list[str] = []
    depth = 0
    closer = ""
    start = 0
    for index, char in enumerate(line):
        if closer:
            closer = "" if char == closer else closer
        elif char in '"“':
            closer = "”" if char == "“" else '"'
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(depth - 1, 0)
        elif char == ";" and depth == 0:
            parts.append(line[start:index])
            start = index + 1
    return [*parts, line[start:]]


def shell_code(
    line: str, quote: str | None, sub: list[str | None]
) -> tuple[str, set[int], str | None]:
    """The line before any comment, its quoted positions and the quote still open."""
    code, quoted, escaped, dollar = "", set(), False, False
    for i, ch in enumerate(line):
        if quote is None and ch == "#" and (not code or code[-1] in " \t;|&\n()"):
            break
        prev, dollar = dollar, False
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif prev and ch == "(" and line[i : i + 2] != "((":
            sub.append(quote)
            quote = None
        elif sub and quote is None and ch in "()":
            quote = sub.pop() if ch == ")" else (sub.append(None) or None)
        elif ch in "\"'" and quote in {None, ch}:
            quote = None if quote else ch
        elif ch == "$" and quote != "'":
            dollar = True
        if quote is not None:
            quoted.add(len(code))
        code += ch
    return code, quoted, quote
