"""The review question about an error of an outside call that an added `catch` or `except` turns into an empty or fixed result. Code picks the lines, so a change with no such line asks nothing."""

import ast
import re
from bisect import bisect_left
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from posixpath import splitext

from plan_texts import batch_git_blobs
from plans import _is_test
from silent_drops import _closing, _py_client
from source_scan import (
    JAVASCRIPT,
    code_without_comments,
    newline_offsets,
    without_literals,
)

LISTED = 20
CALL_LENGTH = 2000
QUESTION = (
    " Answer one more question in this review. At each place listed here, code that the "
    "change adds turns the failure of an outside call into an empty or fixed result: "
    "{places}. Can the caller tell that failure from a normal answer? If not, what does "
    "the user or the operator see during an outage? Report a place only when that is "
    "wrong or when nobody learns of a failure that matters. A harmless fallback is no "
    "finding, and a comment beside the code does not settle it. "
)
HANDLER_WORD = re.compile(
    r"\b(?:catch|catchError|except|on|return|pass|continue|break)\b|\{\s*\}|\.\.\."
)
NAME = re.compile(r"[\w$]+")
RETURN = re.compile(r"return\b")
TRY = re.compile(r"\btry\s*\{")
HANDLER = re.compile(
    r"\s*+(?:on\s++([\w.<>?,]+(?: [\w.<>?,]+)*?)\s*+)?"
    r"(?:catch\s*+(?:\(([^)]*)\)\s*+)?)?\{"
)
PROMISE = re.compile(r"\.catch(?:Error)?\s*\(")
ARROW = re.compile(
    r"\s*(?:async\b\s*)?(?:function\b\s*[\w$]*\s*)?(?:\(([^()]*)\)(?:\s*:[^=(){}]+)?|([\w$]+))"
    r"\s*(?:async\s*)?(?:=>\s*|(?=\{))"
)
AWAIT = re.compile(r"\bawait\b")
INNER = r"[^<>()]*(?:<[^<>()]*>[^<>()]*)*"
CALLED = re.compile(rf"([\w$]+)\s*(?:<{INNER}(?:<{INNER}>{INNER})*>)?\(")
FILE_READ = re.compile(r"\bread\w*Sync\s*\(")
QUIET = re.compile(
    r"(?:json|text|formData|arrayBuffer|blob|bytes|clone|then|catch|finally|resolve"
    r"|play|if|for|while|switch|function|clean"
    r"|(?:delete|remove|unlink|rm|close|cancel|dispose|abort|rollback|clean[uU]p)"
    r"(?:[A-Z_]\w*)?)"
)
CLEANUP = re.compile(r"""\brollback\s*:\s*true|\bmethod\s*:\s*['"]DELETE['"]""")
EXPECTED = re.compile(
    r"Format|Parse|Syntax|Decode|NotFound|ValueError|KeyError|TypeError|ImportError"
)
TELLS = re.compile(
    r"error|fail|status|reason|message(?!s)|['\"`][^'\"`]*\s[^'\"`]*['\"`]",
    re.IGNORECASE,
)
EMPTY_NEW = re.compile(
    r"(?:(?:new|const)\s+[\w.<>?,\[\] ]+|dict|list|set|Set|Map|[\w<>?, ]+\.empty)\(\s*\)"
)
RESOLVED = re.compile(r"(?:Promise\.resolve|Future\.value)\((.*)\)", re.DOTALL)
PY_READS = frozenset({"urlopen", "open", "read_text", "read_bytes"})


def fixed(value: str, caught: str) -> bool:
    """A value that says nothing about the failure: no call, no caught error and no word for a failure."""
    value = value.strip()
    while value.startswith("(") and _closing(value, 0, "(", ")") == len(value) - 1:
        value = value[1:-1].strip()
    if resolved := RESOLVED.fullmatch(value):
        value = resolved[1]
    names = NAME.findall(caught.partition(":")[0])
    return not TELLS.search(value) and (
        bool(EMPTY_NEW.fullmatch(value))
        or "(" not in value
        and not any(re.search(rf"\b{re.escape(name)}\b", value) for name in names)
    )


def hides(body: str, caught: str) -> bool:
    """Whether the handler does nothing, continues, breaks or returns a `fixed` value."""
    body = body.strip().removesuffix(";").strip()
    if body in ("", "continue", "break"):
        return True
    return (
        ";" not in body
        and bool(RETURN.match(body))
        and fixed(body.removeprefix("return"), caught)
    )


def expression_end(masked: str, start: int) -> int:
    """The end of the expression at start: a `;`, a closing bracket that it did not open, or a line break after which no `.` goes on."""
    depth = 0
    for at in range(start, len(masked)):
        sign = masked[at]
        depth += (sign in "([{") - (sign in ")]}")
        if (
            depth < 0
            or not depth
            and (
                sign == ";"
                or sign == "\n"
                and masked[start:at].strip()
                and not masked[at:].lstrip().startswith((".", "?."))
            )
        ):
            return at
    return len(masked)


def expression_start(masked: str, end: int) -> int:
    """The start of the expression that ends at end: after a `;`, `=`, `}`, a bracket that it did not close, or a line break before a line with no leading `.`."""
    depth, first = 0, max(end - CALL_LENGTH, 0)
    for at in range(end - 1, first - 1, -1):
        sign = masked[at]
        depth += (sign in ")]}") - (sign in "([{")
        if depth < 0 or not depth and sign in ";=}":
            return at + 1
        after = masked[at:end].lstrip() if not depth and sign == "\n" else ""
        if after and not after.startswith((".", "?.")):
            return at + 1
    return first


def outside(code: str, masked: str) -> bool:
    """Whether the expression calls something other than a cleanup, a body reader or a media start."""
    return not CLEANUP.search(code) and any(
        not QUIET.fullmatch(name) for name in CALLED.findall(masked)
    )


def waits(code: str, masked: str) -> bool:
    if FILE_READ.search(masked):
        return True
    return any(
        outside(code[found.end() : end], masked[found.end() : end])
        for found in AWAIT.finditer(masked)
        for end in (expression_end(masked, found.end()),)
    )


def try_places(code: str, masked: str) -> Iterator[tuple[int, int]]:
    for found in TRY.finditer(masked):
        start = found.end()
        end = _closing(masked, start - 1, "{", "}")
        waiting = end >= 0 and waits(code[start:end], masked[start:end])
        while waiting and (handler := HANDLER.match(masked, end + 1)):
            opened = handler.end()
            end = _closing(masked, opened - 1, "{", "}")
            if end < 0 or handler[0].strip() == "{":
                break
            if not EXPECTED.search(handler[1] or "") and hides(
                code[opened:end], handler[2] or ""
            ):
                yield handler.start() + 1, end


def promise_places(code: str, masked: str) -> Iterator[tuple[int, int]]:
    for found in PROMISE.finditer(masked):
        end = _closing(masked, found.end() - 1, "(", ")")
        arrow = ARROW.match(masked, found.end(), end) if end >= 0 else None
        if not arrow:
            continue
        caught = arrow[1] or arrow[2] or ""
        body = code[arrow.end() : end].strip().removesuffix(",").strip()
        hidden = (
            hides(body[1:-1], caught) if body.startswith("{") else fixed(body, caught)
        )
        start = expression_start(masked, found.start())
        if hidden and outside(
            code[start : found.start()], masked[start : found.start()]
        ):
            yield found.start(), end


def brace_lines(name: str, text: str) -> list[tuple[int, int]]:
    """The first and last line of each place in JavaScript, TypeScript or Dart."""
    if "catch" not in text and not (name.endswith(".dart") and " on " in text):
        return []
    code = code_without_comments(text, splitext(name)[1])
    masked = without_literals(name, code)
    found = [*try_places(code, masked), *promise_places(code, masked)]
    breaks = newline_offsets(code)
    return [
        (bisect_left(breaks, start) + 1, bisect_left(breaks, end) + 1)
        for start, end in found
    ]


def python_waits(body: list[ast.stmt]) -> bool:
    for node in (inner for step in body for inner in ast.walk(step)):
        if isinstance(node, ast.Call):
            called = node.func
            name = (
                called.attr
                if isinstance(called, ast.Attribute)
                else called.id
                if isinstance(called, ast.Name)
                else ""
            )
            owner = called.value if isinstance(called, ast.Attribute) else None
            command = isinstance(owner, ast.Name) and owner.id == "subprocess"
            client = owner is not None and _py_client(owner)
            if name in PY_READS or command or client and not QUIET.fullmatch(name):
                return True
        elif isinstance(node, ast.Await):
            text = ast.unparse(node.value)
            if outside(text, without_literals("a.py", text)):
                return True
    return False


def python_hides(handler: ast.ExceptHandler) -> bool:
    only, kind = handler.body[0], handler.type
    kinds = kind.elts if isinstance(kind, ast.Tuple) else [kind] if kind else []
    expected = kinds and all(EXPECTED.search(ast.unparse(one)) for one in kinds)
    if len(handler.body) != 1 or expected:
        return False
    if isinstance(only, ast.Return):
        value = ast.unparse(only.value) if only.value else ""
        return fixed(value, handler.name or "")
    dots = isinstance(only, ast.Expr) and ast.unparse(only) == "..."
    return dots or isinstance(only, (ast.Pass, ast.Continue, ast.Break))


def python_lines(text: str) -> list[tuple[int, int]]:
    if "except" not in text:
        return []
    try:
        return [
            (handler.lineno, handler.end_lineno or handler.lineno)
            for node in ast.walk(ast.parse(text.removeprefix("\ufeff")))
            if isinstance(node, (ast.Try, ast.TryStar)) and python_waits(node.body)
            for handler in node.handlers
            if python_hides(handler)
        ]
    except (SyntaxError, ValueError, RecursionError):
        return []


def hidden_error_question(root: Path, places: Iterable[str], revision: str) -> str:
    """The question for the review, with the first changed line of each hidden error on the changed `places` (`file:line`); empty when there is none."""
    changed: dict[str, set[int]] = {}
    for place in places:
        name, _, line = place.rpartition(":")
        suffix = splitext(name)[1]
        read = suffix in JAVASCRIPT or suffix in (".dart", ".py")
        if read and line.isdigit() and not _is_test(PurePosixPath(name)):
            changed.setdefault(name, set()).add(int(line))
    if not changed:
        return ""
    specs = {f"{revision}:{name}": name for name in sorted(changed)}
    texts = {
        specs[spec]: blob.decode(errors="replace")
        for spec, blob in batch_git_blobs(root, [*specs]).items()
    }
    found = [
        f"{name}:{min(asked)}"
        for name, text in texts.items()
        for first, last in sorted(
            python_lines(text) if name.endswith(".py") else brace_lines(name, text)
        )
        if (asked := changed[name].intersection(range(first, last + 1)))
    ]
    if not found:
        return ""
    more = f" and {len(found) - LISTED} more" if len(found) > LISTED else ""
    return QUESTION.format(places=", ".join(found[:LISTED]) + more)
