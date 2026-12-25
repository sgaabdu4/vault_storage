"""Code that drops a failed HTTP reply from an outside service with no log, alert or error passed on."""

import re
from pathlib import PurePosixPath
from posixpath import splitext
from typing import TYPE_CHECKING

from plans import _is_test as is_test_path
from source_scan import JAVASCRIPT, code_without_comments

if TYPE_CHECKING:
    import ast

SILENT_DROP_HEADER = (
    "Silent drop of a failed reply: a branch that only returns, continues or "
    "breaks on a 4xx reply hides the failure. Fix: log the reply status in that "
    "branch, or pass the error on to the caller (throw it or return it)."
)
FAILED = re.compile(
    r"^\s*(?:!\s*([\w$]+)\??\.ok"
    r"|([\w$]+)\??\.ok\s*===?\s*false"
    r"|([\w$]+)\??\.(?:status|statusCode)\s*(?:>=\s*400|>\s*399|!==?\s*200))\s*$"
)
HTTP_CALL = {
    ".dart": r"(?:[\w$]+\.)*(?:get|post|put|patch|delete|head|send)\s*\(",
    "": r"(?:[\w$]+\.)*fetch\w*\s*\(",
}
HTTP_REPLY = {
    kind: (
        re.compile(rf"\b([\w$]+)\s*=\s*(?:await\s+)?{call}"),
        re.compile(rf"{call}[\s\S]{{0,600}}?\.then\(\s*(?:async\s*)?\(?\s*([\w$]+)"),
    )
    for kind, call in HTTP_CALL.items()
}
REPLY_WINDOW = 4000
TOP_LEVEL = re.compile(r"(?m)^(?=[^\s})\]])")
EMPTY_EXIT = re.compile(
    r"\s*\{?\s*(?:(?:return(?:\s+(?:null|undefined|false|\[\]|\{\}|''|\"\"|void 0))?"
    r"|continue|break)\s*;?)?\s*\}?\s*"
)
IF_START = re.compile(r"\bif\s*\(")
OK_HINT = re.compile(r"!\s*[\w$]+\??\.ok\b|\.ok\s*===?\s*false")
STATUS_HINT = re.compile(r"\.status(?:Code)?\s*(?:>=\s*400|>\s*399|!==?\s*200)\b")
PY_HINT = re.compile(
    r"\bnot\s+[\w.]+\.ok\b|\.ok\s+(?:is|==)\s+False"
    r"|\.status(?:_code)?\s*(?:>=|>|!=)\s*(?:400|399|200)\b"
)
PY_HTTP_VERBS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "request", "send"}
)
PY_HTTP_CLIENT = re.compile(
    r"(?:requests|httpx|aiohttp|session|client|http)$", re.IGNORECASE
)
PY_FAILED_STATUS = {400: ("GtE",), 399: ("Gt",), 200: ("NotEq",)}


def _closing(code: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    for index in range(start, len(code)):
        depth += (code[index] == opening) - (code[index] == closing)
        if depth == 0:
            return index
    return -1


def _from_http_call(code: str, at: int, reply: str, suffix: str) -> bool:
    """Whether the reply named in the branch is the result of an HTTP call made before it."""
    before = code[max(0, at - REPLY_WINDOW) : at]
    if tops := list(TOP_LEVEL.finditer(before)):
        before = before[tops[-1].start() :]
    patterns = HTTP_REPLY[".dart" if suffix == ".dart" else ""]
    return any(
        match[1] == reply for pattern in patterns for match in pattern.finditer(before)
    )


def _brace_hits(name: str, code: str) -> list[str]:
    if not (".ok" in code and OK_HINT.search(code)) and not (
        ".status" in code and STATUS_HINT.search(code)
    ):
        return []
    suffix = PurePosixPath(name).suffix
    hits: list[str] = []
    for match in IF_START.finditer(code):
        close = _closing(code, match.end() - 1, "(", ")")
        failed = FAILED.match(code[match.end() : close]) if close >= 0 else None
        reply = failed and next(group for group in failed.groups() if group)
        if not reply or not _from_http_call(code, match.start(), reply, suffix):
            continue
        rest = code[close + 1 :]
        body = rest.lstrip()
        if body.startswith("{"):
            end = _closing(body, 0, "{", "}")
            body = body[: end + 1] if end >= 0 else body
        else:
            body = body[: body.find(";") + 1] if ";" in body else body.split("\n", 1)[0]
        if EMPTY_EXIT.fullmatch(body):
            line = code.count("\n", 0, match.start()) + 1
            condition = " ".join(code[match.end() : close].split())
            hits.append(
                f"{name}:{line}: if ({condition}) drops the failed reply with no log or alert"
            )
    return hits


def _py_reply(test: "ast.expr") -> str | None:
    """The name of the reply that the branch tests as failed, or None."""
    import ast

    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        target = test.operand
        failed = isinstance(target, ast.Attribute) and target.attr == "ok"
    elif isinstance(test, ast.Compare) and len(test.ops) == 1:
        target, right = test.left, test.comparators[0]
        constant = right.value if isinstance(right, ast.Constant) else None
        failed = isinstance(target, ast.Attribute) and (
            (
                target.attr == "ok"
                and isinstance(test.ops[0], (ast.Is, ast.Eq))
                and constant is False
            )
            or (
                target.attr in {"status_code", "status"}
                and isinstance(constant, int)
                and type(test.ops[0]).__name__ in PY_FAILED_STATUS.get(constant, ())
            )
        )
    else:
        return None
    value = target.value if failed and isinstance(target, ast.Attribute) else None
    return value.id if isinstance(value, ast.Name) else None


def _py_scope(scope: "ast.AST") -> "list[ast.AST]":
    """The nodes of one function or module body, without the nodes of the functions inside it."""
    import ast

    found: list[ast.AST] = []
    waiting = list(ast.iter_child_nodes(scope))
    while waiting:
        node = waiting.pop()
        found.append(node)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            waiting += ast.iter_child_nodes(node)
    return found


def _py_client(receiver: "ast.expr") -> bool:
    import ast

    name = (
        receiver.attr
        if isinstance(receiver, ast.Attribute)
        else receiver.id
        if isinstance(receiver, ast.Name)
        else ""
    )
    return bool(PY_HTTP_CLIENT.search(name))


def _py_http_replies(nodes: "list[ast.AST]") -> set[str]:
    """Each name assigned from an HTTP client's verb call, such as `reply = requests.get(url)`."""
    import ast

    names: set[str] = set()
    for node in nodes:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        call = node.value.value if isinstance(node.value, ast.Await) else node.value
        if (
            isinstance(node.targets[0], ast.Name)
            and isinstance(call, ast.Call)
            and isinstance(call.func, ast.Attribute)
            and call.func.attr in PY_HTTP_VERBS
            and _py_client(call.func.value)
        ):
            names.add(node.targets[0].id)
    return names


def _py_empty_exit(body: "list[ast.stmt]") -> bool:
    import ast

    if len(body) != 1:
        return False
    only = body[0]
    if isinstance(only, (ast.Continue, ast.Break, ast.Pass)):
        return True
    if not isinstance(only, ast.Return):
        return False
    value = only.value
    return (
        value is None
        or (isinstance(value, ast.Constant) and value.value in (None, False, ""))
        or (isinstance(value, (ast.List, ast.Tuple)) and not value.elts)
        or (isinstance(value, ast.Dict) and not value.keys)
    )


def _python_hits(name: str, text: str) -> list[str]:
    """Python only: `ast` loads here, so a JS, TS or Dart change does not pay for it."""
    import ast

    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    scopes = [
        tree,
        *(
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        ),
    ]
    found: list[tuple[int, str]] = []
    for scope in scopes:
        nodes = _py_scope(scope)
        replies = _py_http_replies(nodes)
        found += [
            (node.lineno, ast.unparse(node.test))
            for node in nodes
            if isinstance(node, ast.If)
            and _py_reply(node.test) in replies
            and _py_empty_exit(node.body)
        ]
    return [
        f"{name}:{line}: if {test} drops the failed reply with no log or alert"
        for line, test in sorted(found)
    ]


def silent_drop_hits(texts: dict[str, str], sources: list[str]) -> list[str]:
    """Each branch on a failed HTTP reply whose only step is an empty return, continue or break."""
    hits: list[str] = []
    for name in sources:
        suffix = splitext(name)[1]
        text = texts[name]
        if (".ok" not in text and ".status" not in text) or is_test_path(
            PurePosixPath(name)
        ):
            continue
        if suffix == ".py":
            hits += _python_hits(name, text) if PY_HINT.search(text) else []
        elif (suffix in JAVASCRIPT or suffix == ".dart") and _brace_hits(name, text):
            hits += _brace_hits(name, code_without_comments(text, suffix))
    return hits
