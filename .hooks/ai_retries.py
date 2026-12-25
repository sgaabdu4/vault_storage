"""Flag OpenAI/Anthropic SDK clients left with retries on beside custom retry code."""

import ast
import re
from pathlib import PurePosixPath

from source_scan import JAVASCRIPT

AI_RETRY_HEADER = (
    "AI stacked retries: When code counts its own tries, turn off the model SDK's "
    "built-in retries (`max_retries=0` in Python, `maxRetries: 0` in JS/TS) so one "
    "timed-out attempt cannot pay more than once."
)
PY_CLIENT_MODULES: dict[str, frozenset[str]] = {
    "openai": frozenset({"OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}),
    "anthropic": frozenset(
        {"Anthropic", "AsyncAnthropic", "AnthropicBedrock", "AnthropicVertex"}
    ),
}
PY_RETRY_MODULES: dict[str, frozenset[str]] = {
    "tenacity": frozenset({"retry", "Retrying", "AsyncRetrying"}),
    "backoff": frozenset({"on_exception", "on_predicate"}),
}
JS_CLIENT_MODULES: dict[str, frozenset[str]] = {
    "openai": frozenset({"OpenAI", "AzureOpenAI"}),
    "@anthropic-ai/sdk": frozenset({"Anthropic"}),
}
JS_CLIENT_CLASSES = frozenset({"OpenAI", "AzureOpenAI", "Anthropic"})
JS_RETRY_MODULES = frozenset({"p-retry", "async-retry"})

JS_COMMENT_OR_STRING = re.compile(
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"
)
JS_NON_NEWLINE = re.compile(r"[^\n]")
JS_IMPORT_RE = re.compile(r"""(?m)^\s*import\s+([^;\n]+?)\s+from\s+["']([^"']+)["']""")
JS_NEW_CLIENT_RE = re.compile(
    r"""(?:(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*)?new\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)?)\s*\("""
)
JS_MAX_RETRIES_RE = re.compile(r"\bmaxRetries\s*:\s*([^,\n}]+)")
JS_RETRY_LOOP_RE = re.compile(
    r"\b(?:for\s*\([^;()]*;[^;()]*;[^()]*\)|while\s*\([^)]*\))\s*\{"
)
JS_TRY_RE = re.compile(r"\btry\s*\{")
JS_CATCH_RE = re.compile(r"\bcatch\s*(?:\([^)]*\))?\s*\{")
JS_EXIT_RE = re.compile(r"\b(?:return|break)\b")
JS_ONLY_THROW_RE = re.compile(r"^\s*throw\b[^;]*;?\s*$")
JS_CALL_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\s*\(")
JS_MEMBER_RE = re.compile(r"\b([A-Za-z_$][\w$]*)\.")


def _py_imports(
    tree: ast.Module,
) -> tuple[dict[str, set[str]], dict[str, set[str]], set[str], set[str]]:
    client_mods: dict[str, set[str]] = {}
    retry_mods: dict[str, set[str]] = {}
    client_names: set[str] = set()
    retry_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            _collect_py_import(node, client_mods, retry_mods)
        elif isinstance(node, ast.ImportFrom) and node.module:
            _collect_py_from(node, client_names, retry_names)
    return client_mods, retry_mods, client_names, retry_names


def _collect_py_import(
    node: ast.Import,
    client_mods: dict[str, set[str]],
    retry_mods: dict[str, set[str]],
) -> None:
    for alias in node.names:
        local = alias.asname or alias.name.split(".")[0]
        if alias.name in PY_CLIENT_MODULES:
            client_mods[local] = set(PY_CLIENT_MODULES[alias.name])
        if alias.name in PY_RETRY_MODULES:
            retry_mods[local] = set(PY_RETRY_MODULES[alias.name])


def _collect_py_from(
    node: ast.ImportFrom, client_names: set[str], retry_names: set[str]
) -> None:
    assert node.module is not None
    mod = node.module.split(".")[0]
    for alias in node.names:
        local = alias.asname or alias.name
        if mod in PY_CLIENT_MODULES and alias.name in PY_CLIENT_MODULES[mod]:
            client_names.add(local)
        if mod in PY_RETRY_MODULES and alias.name in PY_RETRY_MODULES[mod]:
            retry_names.add(local)


def _is_sdk_call(
    call: ast.Call, client_mods: dict[str, set[str]], client_names: set[str]
) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in client_names
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.attr in client_mods.get(func.value.id, set())
    )


def _sdk_retries_left_on(call: ast.Call) -> bool:
    if any(kw.arg is None for kw in call.keywords):
        return False
    for kw in call.keywords:
        if kw.arg != "max_retries":
            continue
        if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
            return not isinstance(kw.value.value, bool) and kw.value.value > 0
        return False
    return True


def _is_retry_decorator(
    node: ast.expr, retry_mods: dict[str, set[str]], retry_names: set[str]
) -> bool:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id in retry_names
    return (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.attr in retry_mods.get(target.value.id, set())
    )


def _node_uses_name(node: ast.AST, names: set[str]) -> bool:
    return bool(names) and any(
        isinstance(child, ast.Name) and child.id in names for child in ast.walk(node)
    )


def _always_raises(body: list[ast.stmt]) -> bool:
    return (
        bool(body)
        and isinstance(body[-1], ast.Raise)
        and not any(_continues(stmt) for stmt in body)
    )


def _continues(node: ast.AST) -> bool:
    """Whether this statement holds a `continue` of the loop around it, not of a loop or function inside it."""
    if isinstance(node, ast.Continue):
        return True
    if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
        return any(_continues(stmt) for stmt in node.orelse)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return False
    return any(_continues(child) for child in ast.iter_child_nodes(node))


def _is_counting_loop(loop: ast.AST) -> bool:
    if isinstance(loop, ast.While):
        return True
    return (
        isinstance(loop, ast.For)
        and isinstance(loop.iter, ast.Call)
        and isinstance(loop.iter.func, ast.Name)
        and loop.iter.func.id == "range"
    )


def _loop_retries_client(loop: ast.AST, client_uses: set[str]) -> bool:
    if not _is_counting_loop(loop):
        return False
    for stmt in ast.walk(loop):
        if not isinstance(stmt, ast.Try) or not stmt.handlers:
            continue
        exits = any(
            isinstance(inner, (ast.Return, ast.Break))
            for item in stmt.body
            for inner in ast.walk(item)
        )
        retries = any(not _always_raises(handler.body) for handler in stmt.handlers)
        uses = any(_node_uses_name(item, client_uses) for item in stmt.body)
        if exits and retries and uses:
            return True
    return False


def _py_retrying_names(
    tree: ast.Module,
    retry_mods: dict[str, set[str]],
    retry_names: set[str],
    client_vars: set[str],
) -> set[str]:
    functions = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    uses = {
        var: {var} | {node.name for node in functions if _node_uses_name(node, {var})}
        for var in client_vars
    }
    retried: set[str] = set()
    for node in ast.walk(tree):
        is_decorated = isinstance(
            node, (ast.FunctionDef, ast.AsyncFunctionDef)
        ) and any(
            _is_retry_decorator(dec, retry_mods, retry_names)
            for dec in node.decorator_list
        )
        is_retry_iter = (
            isinstance(node, (ast.For, ast.AsyncFor))
            and isinstance(node.iter, ast.Call)
            and _is_retry_decorator(node.iter, retry_mods, retry_names)
        )
        is_loop = isinstance(node, (ast.For, ast.While))
        retried.update(
            var
            for var, names in uses.items()
            if (
                (is_decorated or is_retry_iter)
                and _node_uses_name(node, names)
                or is_loop
                and _loop_retries_client(node, names)
            )
        )
    return retried


def _py_client_assignments(
    tree: ast.Module, client_mods: dict[str, set[str]], client_names: set[str]
) -> list[tuple[int, str]]:
    clients: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if _is_sdk_call(
                node.value, client_mods, client_names
            ) and _sdk_retries_left_on(node.value):
                clients.extend(
                    (node.value.lineno, target.id)
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.value, ast.Call)
            and isinstance(node.target, ast.Name)
            and _is_sdk_call(node.value, client_mods, client_names)
            and _sdk_retries_left_on(node.value)
        ):
            clients.append((node.value.lineno, node.target.id))
    return clients


def _python_hits(name: str, text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    client_mods, retry_mods, client_names, retry_names = _py_imports(tree)
    if not (client_mods or client_names):
        return []
    clients = _py_client_assignments(tree, client_mods, client_names)
    if not clients:
        return []
    retried = _py_retrying_names(
        tree, retry_mods, retry_names, {var for _, var in clients}
    )
    return [
        f"{name}:{line} constructs AI SDK client `{var}` with retries left on "
        "alongside custom retry logic; pass `max_retries=0`"
        for line, var in sorted(set(clients))
        if var in retried
    ]


def _strip_js_comments(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        token = match.group(0)
        return (
            JS_NON_NEWLINE.sub(" ", token) if token.startswith(("//", "/*")) else token
        )

    return JS_COMMENT_OR_STRING.sub(replace, text)


def _balanced_slice(text: str, start: int, opener: str, closer: str) -> str | None:
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return text[start + 1 : index]
    return None


def _parse_js_named(spec: str, allowed: frozenset[str], target: set[str]) -> None:
    if "{" not in spec or "}" not in spec:
        return
    inner = spec.split("{", 1)[1].split("}", 1)[0]
    for item in inner.split(","):
        parts = [part.strip() for part in item.strip().split(" as ")]
        if parts[0] in allowed and parts[-1]:
            target.add(parts[-1])


def _js_imports(text: str) -> tuple[set[str], set[str], set[str]]:
    client_names: set[str] = set()
    client_mods: set[str] = set()
    retry_names: set[str] = set()
    for clause, module in JS_IMPORT_RE.findall(text):
        spec = clause.strip()
        default = spec.split("{", 1)[0].strip().rstrip(",")
        if module in JS_CLIENT_MODULES:
            if spec.startswith("* as "):
                client_mods.add(spec.removeprefix("* as ").strip())
            else:
                if default:
                    client_names.add(default)
                _parse_js_named(spec, JS_CLIENT_MODULES[module], client_names)
        elif module in JS_RETRY_MODULES and default:
            retry_names.add(default)
    return client_names, client_mods, retry_names


def _js_args_leave_retries_on(args_text: str) -> bool:
    stripped = args_text.strip()
    if not stripped:
        return True
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return False
    inner = stripped[1:-1]
    if "..." in inner:
        return False
    match = JS_MAX_RETRIES_RE.search(inner)
    if match is None:
        return True
    val = match.group(1).strip()
    return val.isdigit() and int(val) > 0


def _body_uses_member(body: str, var: str) -> bool:
    return var in set(JS_MEMBER_RE.findall(body))


def _js_retry_loop_uses(body: str, var: str) -> bool:
    try_match = JS_TRY_RE.search(body)
    if not try_match:
        return False
    try_body = _balanced_slice(body, try_match.end() - 1, "{", "}")
    if not (
        try_body and _body_uses_member(try_body, var) and JS_EXIT_RE.search(try_body)
    ):
        return False
    after_try = body[try_match.end() + len(try_body) + 1 :]
    catch_match = JS_CATCH_RE.search(after_try)
    if not catch_match:
        return False
    catch_body = _balanced_slice(after_try, catch_match.end() - 1, "{", "}")
    return catch_body is not None and not JS_ONLY_THROW_RE.match(catch_body)


def _js_client_uses_retry(text: str, var: str, retry_names: set[str]) -> bool:
    if retry_names:
        for call in JS_CALL_RE.finditer(text):
            if call.group(1) not in retry_names:
                continue
            body = _balanced_slice(text, call.end() - 1, "(", ")")
            if body and _body_uses_member(body, var):
                return True
    for loop in JS_RETRY_LOOP_RE.finditer(text):
        body = _balanced_slice(text, loop.end() - 1, "{", "}")
        if body and _js_retry_loop_uses(body, var):
            return True
    return False


def _is_js_sdk_callee(
    callee: str, client_names: set[str], client_mods: set[str]
) -> bool:
    if callee in client_names:
        return True
    if "." not in callee:
        return False
    mod, attr = callee.split(".", 1)
    return mod in client_mods and attr in JS_CLIENT_CLASSES


def _js_hits(name: str, text: str) -> list[str]:
    clean = _strip_js_comments(text)
    client_names, client_mods, retry_names = _js_imports(clean)
    if not (client_names or client_mods):
        return []
    hits: list[str] = []
    for match in JS_NEW_CLIENT_RE.finditer(clean):
        var, callee = match.group(1), match.group(2)
        if not var or not _is_js_sdk_callee(callee, client_names, client_mods):
            continue
        args = _balanced_slice(clean, match.end() - 1, "(", ")")
        if args is None or not _js_args_leave_retries_on(args):
            continue
        if _js_client_uses_retry(clean, var, retry_names):
            line = clean.count("\n", 0, match.start()) + 1
            hits.append(
                f"{name}:{line} constructs AI SDK client `{var}` with retries left on "
                "alongside custom retry logic; pass `maxRetries: 0`"
            )
    return hits


def ai_retry_hits(texts: dict[str, str], candidates: list[str]) -> list[str]:
    """Return stacked-retry findings for candidate non-test source files."""
    hits: list[str] = []
    for name in sorted(candidates):
        suffix = PurePosixPath(name).suffix
        if suffix == ".py":
            hits.extend(_python_hits(name, texts[name]))
        elif suffix in JAVASCRIPT:
            hits.extend(_js_hits(name, texts[name]))
    return hits
