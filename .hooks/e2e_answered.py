"""Which account changes of an E2E test the test answers itself, so that no real account changes (#1715); loaded only when a spec with a finding has a route or an intercept."""

import ast
import re
from bisect import bisect_right
from collections.abc import Iterator
from operator import itemgetter
from pathlib import PurePosixPath

from clock_scope import FUNCTIONS, Offsets
from e2e_accounts import (
    ACCOUNT_MUTATIONS,
    UI_MUTATION_LABELS,
    VAR_UI_ACTION,
    _blank_string_literals,
    _closing_delim,
    _stmt_left,
    _string_literal_spans,
)
from e2e_accounts_py import Span

ADDRESSES = {
    "password": re.compile(
        r"[\w*/.:-]*?(?:^|/)(?:(?:change|update|reset|set)[-_]?)?passwords?\*{0,2}"
    ),
    "role": re.compile(
        r"[\w*/.:-]*?(?:(?:^|/)(?:change|update|reset|set|revoke)[-_]?(?:role|permission|membership)s?"
        r"|/(?:users|members|accounts)/[\w*:.-]+/role)\*{0,2}"
    ),
    "session": re.compile(r"[\w*/.:-]*?(?:^|/)revoke[-_]?sessions?\*{0,2}"),
    "sign-out": re.compile(r"[\w*/.:-]*?(?:^|/)(?:sign-?out|log-?out)\*{0,2}"),
}
ENDS_SESSIONS = re.compile(
    r"(?<![a-z])(?:revoke|invalidate|end|terminate)(?![a-z])", re.IGNORECASE
)
EVERY_REQUEST = ("**", "**/*")
OTHER_WAYS = re.compile(
    r"\b(?:request|requests|httpx|urllib|axios|fetch|continue_?|fallback|abort"
    r"|unroute\w*|newPage|newContext|new_page|new_context|browser)\b"
    r"|(?<!expect\()\b(?:page|context)\b(?!\s*\.)"
)
JS_TEST = re.compile(r"\btest\s*(?:\.\s*only\s*)?\(")
JS_CALLBACK = re.compile(
    r"\s*,\s*async\s*\(\s*\{\s*(?:page|context)(?:\s*,\s*(?:page|context))*\s*,?\s*\}\s*\)\s*=>\s*\{"
)
JS_ROUTE = re.compile(r"\broute\s*\(")
JS_PLAIN_ROUTE = re.compile(
    r"await\s+(?:page|context)\s*\.\s*route\s*\(\s*(['\"`])([\w*/.:-]+)\1\s*,\s*"
    r"(?:async\s*)?\(?\s*(\w+)\s*\)?\s*=>\s*(\{\s*)?(?:(?:await|return)\s+)?\3\s*\.\s*fulfill\s*\("
)
JS_ROUTE_END = re.compile(
    r"\)\s*;?\s*(\}\s*)?,?\s*\)[ \t]*(?:;|\n\s*(?!in\b|instanceof\b)[\w$}])"
)
JS_OPEN_HEAD = re.compile(r"\b(?:if|for|while|with|else|do)\b")
JS_ENDS_A_VALUE = re.compile(
    r"(?<![\w$.])(?!(?:typeof|void|delete|await|async|new|in|of|instanceof|return|throw|yield|case|default|extends)$)"
    r"[\w$]+$|[)\]'\"`]$|\.\w+$"
)
BARE_NAME = re.compile(
    r"(?<!expect\()(?<![\w$.])([A-Za-z_$][\w$]*)\b(?!\s*\.)(?:\s*=(?![=>])\s*(page\s*\.)?)?"
)
OF_THE_PAGE = re.compile(r"\s*(?:await\s+)?(?:\(\s*)?page\s*\.")
OF_CY = re.compile(r"\s*cy\s*\.")
CY_TEST = re.compile(r"\b(?:it|specify)\s*(?:\.\s*only\s*)?\(")
CY_CALLBACK = re.compile(r"\s*,\s*(?:\(\s*\)\s*=>|function\s*\(\s*\))\s*\{")
# A test body is read only when each call in it is one of these steps with plain values or a function written in place, so no custom command and no function hides a request.
CY_STEPS = re.compile(
    r"(?:intercept|visit|get|contains|find|within|wait|then|each|should|and|as|wrap|its|log"
    r"|click|dblclick|rightclick|type|clear|check|uncheck|select|submit|focus|blur|trigger"
    r"|first|last|eq|filter|not|next|prev|children|parents?|closest|siblings|scrollTo"
    r"|scrollIntoView|location|url|title|hash|go|reload|viewport|screenshot"
    r"|find(?:All)?By[A-Z]\w*)"
)
CHAI = re.compile(r"equal|eql|include|contain|match")
CY_CALLED = re.compile(
    r"(?:(?P<chain>\)|(?<![\w$.])cy|\.\s*(?P<chai>to|be|not|have|deep))\s*\.\s*)?(?<![\w$])"
    r"(?P<name>[\w$]+)\s*(?:\?\.\s*)?\("
)
CY_UNREAD = re.compile(
    r"[\])]\s*(?:\?\.\s*)?\((?!\s*\)?\s*=>)|\bnew\b"
    # A call with type arguments, or of a name with `!`.
    r"|(?:(?<!=)>|!)\s*(?:\?\.\s*)?\("
    # A set address or handler can send a request.
    r"|(?:\.\s*[\w$]+|\]|\blocation)\s*(?:[+|&?]{1,3})?=(?![=>])"
)
CY_FUNCTION = re.compile(
    r"\s*(?:async\b\s*)?(?:function\s*\(|(?:\([^()]*\)|[\w$]+)\s*=>)"
)
# In code with blank texts: an operator, a call or a name that is no key, so the value can hold a function.
CY_BUILT = re.compile(
    r"[^\w\s\[\]{},:.-]"
    r"|(?<![\w$])(?!(?:true|false|null|undefined)\b|\d)\w+\b(?!\s*:)"
)
CY_PATTERN = re.compile(r"\s*/(?![/*])")
PATTERN_FLAGS = re.compile(r"\s*[dgimsuvy]*\s*")
CY_TAG = re.compile(r"[\w$)\]]\s*$")
CY_INTERCEPT = re.compile(r"\bintercept\b")
CY_REPLY = re.compile(
    r"cy\s*\.\s*intercept\s*\(\s*(?:(['\"`])(?i:post|put|patch|delete)\1\s*,\s*)?"
    r"(['\"`])([\w*/.:-]+)\2\s*,\s*\{"
)
CY_REPLY_END = re.compile(
    r"\s*,?\s*\)(?:\s*\.\s*as\s*\(\s*(['\"`])[^'\"`\n]*\1\s*\))?"
    r"[ \t]*(?:;|\n\s*(?!in\b|instanceof\b)(?=[\w$}]))"
)
CY_REPLY_KEY = re.compile(
    r"\s*(['\"]?)(?:(statusCode|body|fixture)|headers|delay|log)\1\s*(?::|$)"
)
PROMISE_ALL = re.compile(r"\bPromise\s*\.\s*all\s*\(\s*(?=\[)")
# Up to its label, an element of a list is one chain of the page, and the label is an argument of the last call or a key of its options.
PAGE_CHAIN = re.compile(
    r"\s*page(?:\s*\.\s*\w+)+\s*\((?:[^()\[\]{}=]*\{)?[^()\[\]{}=]*"
)
CHAIN_CALL = re.compile(r"\([^()]*\)")
PY_TAKES = frozenset(("self", "page", "context"))
Route = tuple[int, str]


def answered(name: str, code: str, kind: str, positions: set[int]) -> set[int]:
    """The positions of changes through the page of a test that fulfils each request to the address of that kind itself."""
    path = PurePosixPath(name)
    python = path.suffix == ".py"
    read, own = _python_tests if python else _js_tests, OF_THE_PAGE
    if "cy.intercept" in code and (".cy." in path.name or "cypress" in path.parts):
        read, own = _cypress_tests, OF_CY
    flat = _blank_string_literals(code, ".py" if python else ".ts")
    elements = [] if python else _elements(flat)
    return {
        at
        for (start, end), routes in read(code)
        for at in positions
        if start <= at < end
        and (
            changed := _changed_through_the_page(
                code, flat, elements, (start, end), kind, at, own
            )
        )
        and any(
            before < at
            and (address in EVERY_REQUEST or ADDRESSES[changed].fullmatch(address))
            for before, address in routes
        )
    }


def _changed_through_the_page(
    code: str,
    flat: str,
    elements: list[Span],
    test: Span,
    kind: str,
    at: int,
    own: re.Pattern[str],
) -> str | None:
    """The key of the addresses that name the change at an offset, when it is an act on `page` or a `cy` chain, or on a name that the test sets once, from `page`, and does not hand on; a sign-out has its own addresses, by its label."""
    if ACCOUNT_MUTATIONS[kind].match(code, at):
        return None
    if code[at] in "'\"/":
        near = bisect_right(elements, at, key=itemgetter(0))
        inside = next(
            (start for start, end in reversed(elements[:near]) if at < end), None
        )
        if inside is not None:
            before = flat[inside:at]
            while (shorter := CHAIN_CALL.sub("", before)) != before:
                before = shorter
            mine = PAGE_CHAIN.fullmatch(before)
        else:
            start = _chain_left(code, flat, at)
            mine = own.match(code, start)
            if own is OF_THE_PAGE and "=>" in flat[start:at]:
                mine = None
        label = at if mine else None
    else:
        member = flat[test[0] : at].rstrip().endswith(".")
        act = (
            VAR_UI_ACTION.match(code, at) if own is OF_THE_PAGE and not member else None
        )
        named = [
            name
            for name in BARE_NAME.finditer(flat, *test)
            if act and name[1] == act[1]
        ]
        label = named[0].start() if len(named) == 1 and named[0][2] else None
    text = (
        None if label is None else UI_MUTATION_LABELS[kind].search(code, label, test[1])
    )
    if text is None:
        return None
    return (
        "sign-out" if kind == "session" and not ENDS_SESSIONS.search(text[0]) else kind
    )


def _chain_left(code: str, flat: str, at: int) -> int:
    """The start of the statement at an offset; a line that starts with a dot goes on with the call chain of the line above."""
    start = _stmt_left(code, at)
    while code[start:at].lstrip().startswith("."):
        above = len(code[:start].rstrip())
        if flat[above - 1] == ")":
            above = _opening_paren(flat, above)
        start, before = _stmt_left(code, above), start
        if start >= before:
            break
    return start


def _opening_paren(flat: str, end: int) -> int:
    """The place of the parenthesis that the last character before the end closes; 0 when none does."""
    depth = 0
    for at in range(end - 1, -1, -1):
        depth += (flat[at] == ")") - (flat[at] == "(")
        if depth == 0:
            return at
    return 0


def _elements(flat: str) -> list[Span]:
    """The spans of the elements of each `Promise.all` list, by their starts."""
    found: list[Span] = []
    for call in PROMISE_ALL.finditer(flat):
        close = _closing_delim(flat, call.end(), "[", "]")
        if close is not None:
            found.extend(_parts(flat, call.end() + 1, close))
    return sorted(found)


def _test_bodies(
    flat: str, test: re.Pattern[str], callback: re.Pattern[str]
) -> list[Span]:
    """The body of each test call whose callback has the given form."""
    found: list[Span] = []
    for call in test.finditer(flat):
        opened = callback.match(flat, call.end())
        close = _closing_delim(flat, opened.end() - 1, "{", "}") if opened else None
        if opened is not None and close is not None:
            found.append((opened.end(), close))
    return found


def _js_tests(code: str) -> list[tuple[Span, list[Route]]]:
    flat = _blank_string_literals(code, ".ts")
    found: list[tuple[Span, list[Route]]] = []
    for body in _test_bodies(flat, JS_TEST, JS_CALLBACK):
        if OTHER_WAYS.search(flat, *body):
            continue
        routes = [
            _js_route(code, flat, body[0], call.start())
            for call in JS_ROUTE.finditer(flat, *body)
        ]
        read = [route for route in routes if route is not None]
        if len(read) == len(routes):
            found.append((body, read))
    return found


def _js_route(code: str, flat: str, body: int, at: int) -> Route | None:
    """The place and address of the route call at an offset when it is a statement of the test body whose handler only fulfils; else None."""
    start = _statement_of_the_body(code, flat, body, at)
    plain = None if start is None else JS_PLAIN_ROUTE.match(code, start)
    if start is None or plain is None:
        return None
    close = _closing_delim(flat, plain.end() - 1, "(", ")")
    end = JS_ROUTE_END.match(flat, close) if close is not None else None
    if (
        end is None
        or bool(end[1]) != bool(plain[4])
        or "=>" in flat[plain.end() : close]
    ):
        return None
    return start, plain[2]


def _statement_of_the_body(code: str, flat: str, body: int, at: int) -> int | None:
    """Where the statement that holds an offset starts, when it is a statement of the test body itself; else None."""
    start = max(flat.rfind(mark, body - 1, at) for mark in ";{}") + 1
    line = flat.rfind("\n", start, at) + 1
    last = code[start:line].rstrip()
    if JS_ENDS_A_VALUE.search(last) and not JS_OPEN_HEAD.search(flat[start:line]):
        start = line
    start += len(flat[start:]) - len(flat[start:].lstrip())
    before = flat[body:start]
    if before.count("{") != before.count("}") or before.count("(") != before.count(")"):
        return None
    return start


def _cypress_tests(code: str) -> list[tuple[Span, list[Route]]]:
    """Each `it` body whose every intercept is a static reply; a middleware or a step that the file replaces can still send the request."""
    if "middleware" in code or "overwrite" in code:
        return []
    flat = _blank_string_literals(code, ".ts")
    tags = [
        start
        for start, _ in _string_literal_spans(code, ".ts")
        if code[start] == "`" and CY_TAG.search(code[max(0, start - 40) : start])
    ]
    found: list[tuple[Span, list[Route]]] = []
    for body in _test_bodies(flat, CY_TEST, CY_CALLBACK):
        if any(body[0] <= tag < body[1] for tag in tags):
            continue
        if not _only_steps(code, flat, body):
            continue
        replies = [
            _cypress_reply(code, flat, body[0], call.start())
            for call in CY_INTERCEPT.finditer(flat, *body)
        ]
        read = [reply for reply in replies if reply is not None]
        if len(read) == len(replies):
            found.append((body, read))
    return found


def _only_steps(code: str, flat: str, body: Span) -> bool:
    """Whether each call of a test body is a step of Cypress that gets no function from elsewhere, so the page sends every request of the test."""
    if CY_UNREAD.search(flat, *body):
        return False
    ends: set[int] = set()
    for call in CY_CALLED.finditer(flat, *body):
        name, opened = call["name"], call.end() - 1
        close = _closing_delim(flat, opened, "(", ")")
        if close is None:
            return False
        ends.add(close)
        if call["chain"] is None:
            known = name in ("expect", "function", "async")
        elif call["chai"]:
            known = CHAI.fullmatch(name) is not None
        else:
            # A closing bracket that ends no call belongs to a value in brackets.
            own = call["chain"] == "cy" or call.start("chain") in ends
            known = (
                own
                and CY_STEPS.fullmatch(name) is not None
                and _plain_step(code, flat, name, (opened + 1, close))
            )
        if not known:
            return False
    return True


def _plain_step(code: str, flat: str, name: str, given: Span) -> bool:
    """Whether a step gets only plain values and functions written in place; an intercept has its own reader."""
    if name == "intercept":
        return True
    parts = list(_parts(flat, *given))
    if name == "visit":
        return len(parts) == 1 and not flat[slice(*parts[0])].strip()
    return all(
        CY_FUNCTION.match(flat, start, end)
        or not CY_BUILT.search(flat, start, end)
        or (
            CY_PATTERN.match(code, start, end)
            and PATTERN_FLAGS.fullmatch(flat, start, end)
        )
        for start, end in parts
    )


def _parts(flat: str, start: int, end: int) -> Iterator[Span]:
    """The spans between the commas of a list of arguments or keys."""
    depth, left = 0, start
    for at in range(start, end + 1):
        depth += (flat[at] in "([{") - (flat[at] in ")]}")
        if at == end or (not depth and flat[at] == ","):
            yield left, at
            left = at + 1


def _cypress_reply(code: str, flat: str, body: int, at: int) -> Route | None:
    """The place and address of the intercept at an offset when it is a statement of the test body with a static reply; else None."""
    start = _statement_of_the_body(code, flat, body, at)
    plain = None if start is None else CY_REPLY.match(code, start)
    if start is None or plain is None:
        return None
    close = _closing_delim(flat, plain.end() - 1, "{", "}")
    if (
        close is None
        or not CY_REPLY_END.match(code, close + 1)
        or not _static_reply(code, flat, plain.end(), close)
    ):
        return None
    return start, plain[3]


def _static_reply(code: str, flat: str, start: int, end: int) -> bool:
    """Whether the object between two offsets has only keys of a static reply, one of them a reply, and no function."""
    if "=>" in flat[start:end] or "function" in flat[start:end]:
        return False
    replies = False
    for span in _parts(flat, start, end):
        if part := code[slice(*span)].strip():
            key = CY_REPLY_KEY.match(part)
            if key is None:
                return False
            replies = replies or bool(key[2])
    return replies


def _python_tests(code: str) -> list[tuple[Span, list[Route]]]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return []
    offsets = Offsets(code)
    holders = [tree, *(node for node in tree.body if isinstance(node, ast.ClassDef))]
    found: list[tuple[Span, list[Route]]] = []
    for test in (node for holder in holders for node in holder.body):
        if not isinstance(test, FUNCTIONS) or not test.name.startswith("test"):
            continue
        body = offsets.at(test.body[0].lineno, test.body[0].col_offset)
        span = body, offsets.span(test)[1]
        if not _takes_only_the_page(test) or OTHER_WAYS.search(
            _blank_string_literals(code[slice(*span)], ".py")
        ):
            continue
        routes = _python_routes(test, offsets)
        if routes is not None:
            found.append((span, routes))
    return found


def _takes_only_the_page(test: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    taken = test.args
    names = {arg.arg for arg in (*taken.posonlyargs, *taken.args, *taken.kwonlyargs)}
    return names <= PY_TAKES and taken.vararg is None and taken.kwarg is None


def _python_routes(
    test: ast.FunctionDef | ast.AsyncFunctionDef, offsets: Offsets
) -> list[Route] | None:
    """The routes that the test body sets as its own statements; None when the test has a route of another form."""
    calls = sum(
        isinstance(node, ast.Attribute) and node.attr == "route"
        for node in ast.walk(test)
    )
    helpers = [node for node in test.body if isinstance(node, FUNCTIONS)]
    routes: list[Route] = []
    for statement in test.body:
        call = _act(statement, isinstance(test, ast.AsyncFunctionDef))
        match call:
            case ast.Call(
                func=ast.Attribute(value=ast.Name(id="page" | "context"), attr="route"),
                args=[ast.Constant(value=str(address)), handler],
                keywords=[],
            ) if _only_fulfils(handler, helpers):
                routes.append((offsets.span(statement)[0], address))
    return routes if len(routes) == calls else None


def _act(statement: ast.stmt, awaited: bool) -> ast.expr | None:
    """The call of an expression statement: awaited in an async function, and not awaited in a plain one."""
    if not isinstance(statement, ast.Expr):
        return None
    value = statement.value
    if awaited:
        return value.value if isinstance(value, ast.Await) else None
    return value


def _only_fulfils(
    handler: ast.expr, helpers: list[ast.FunctionDef | ast.AsyncFunctionDef]
) -> bool:
    if isinstance(handler, ast.Lambda):
        return _fulfils(handler.args, handler.body)
    named = [
        node
        for node in helpers
        if isinstance(handler, ast.Name) and node.name == handler.id
    ]
    if len(named) != 1 or named[0].decorator_list or len(named[0].body) != 1:
        return False
    act = _act(named[0].body[0], isinstance(named[0], ast.AsyncFunctionDef))
    return _fulfils(named[0].args, act)


def _fulfils(taken: ast.arguments, act: ast.expr | None) -> bool:
    match act:
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id=owner), attr="fulfill"), args=[]
        ):
            return (
                [arg.arg for arg in taken.args] == [owner]
                and all(keyword.arg for keyword in act.keywords)
                and not any(isinstance(node, ast.Lambda) for node in ast.walk(act))
            )
    return False
