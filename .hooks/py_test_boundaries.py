"""Python AST test inspection: pytest parametrization and inline non-test stripping (#1106)."""

from __future__ import annotations

import ast
import copy
import itertools
import math
from collections import Counter, defaultdict

PY_CLASS_SETUP_NAMES = frozenset(
    {"setup_method", "teardown_method", "setup_class", "teardown_class"}
    | {"setUp", "tearDown", "setUpClass", "tearDownClass"}
)
PY_MOD_SETUP_NAMES = frozenset(
    {"setup_module", "teardown_module", "setup_function", "teardown_function"}
)


_PyFuncMatch = tuple[
    list[ast.expr],
    list[ast.expr],
    list[ast.stmt],
    ast.FunctionDef | ast.AsyncFunctionDef,
]


def _find_py_func(
    tree: ast.Module, cls_name: str | None, func_name: str
) -> tuple[_PyFuncMatch | None, bool]:
    for node in tree.body:
        if (
            cls_name is None
            and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == func_name
        ):
            return ([], list(node.decorator_list), [], node), False
        if (
            cls_name is not None
            and isinstance(node, ast.ClassDef)
            and node.name == cls_name
        ):
            for item in node.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and item.name == func_name
                ):
                    return (
                        list(node.decorator_list),
                        list(item.decorator_list),
                        node.body,
                        item,
                    ), False
    if cls_name is not None:
        return None, False
    matches: list[_PyFuncMatch] = [
        (list(node.decorator_list), list(item.decorator_list), node.body, item)
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for item in node.body
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
        and item.name == func_name
    ]
    if len(matches) == 1:
        return matches[0], False
    return None, len(matches) > 1


def _is_call_named(node: ast.expr, leaf: str) -> ast.Call | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if (isinstance(func, ast.Name) and func.id == leaf) or (
        isinstance(func, ast.Attribute) and func.attr == leaf
    ):
        return node
    return None


def _fixture_meta(
    item: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[str, bool] | None:
    for dec in item.decorator_list:
        if (isinstance(dec, ast.Name) and dec.id == "fixture") or (
            isinstance(dec, ast.Attribute) and dec.attr == "fixture"
        ):
            return item.name, False
        if (call := _is_call_named(dec, "fixture")) is not None:
            name = item.name
            autouse = False
            for kw in call.keywords:
                if kw.arg == "name":
                    try:
                        val = ast.literal_eval(kw.value)
                    except (ValueError, TypeError):
                        val = None
                    if isinstance(val, str) and val:
                        name = val
                elif kw.arg == "autouse":
                    try:
                        autouse = bool(ast.literal_eval(kw.value))
                    except (ValueError, TypeError):
                        autouse = False
            return name, autouse
    return None


def _is_fixture_method(item: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return item.name in PY_CLASS_SETUP_NAMES or _fixture_meta(item) is not None


def _is_module_fixture(item: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return item.name in PY_MOD_SETUP_NAMES or _fixture_meta(item) is not None


def _parse_argnames(node: ast.expr) -> list[str] | None:
    try:
        val = ast.literal_eval(node)
    except (ValueError, TypeError):
        return None
    if isinstance(val, str):
        return [part.strip() for part in val.split(",") if part.strip()]
    if isinstance(val, (list, tuple)) and all(isinstance(x, str) for x in val):
        return [x.strip() for x in val if x.strip()]
    return None


def _format_param_atom(node: ast.expr, arg_name: str, idx: int) -> str:
    try:
        val = ast.literal_eval(node)
    except (ValueError, TypeError):
        return f"{arg_name}{idx}"
    if val is None or isinstance(val, (bool, int, float, str)):
        return str(val)
    if isinstance(val, bytes):
        return val.decode(errors="replace")
    return f"{arg_name}{idx}"


def _unwrap_param(
    elt: ast.expr, argnames: list[str]
) -> tuple[str | None, list[ast.expr]]:
    if (param_call := _is_call_named(elt, "param")) is not None:
        cid: str | None = None
        for kw in param_call.keywords:
            if kw.arg == "id":
                try:
                    raw = ast.literal_eval(kw.value)
                except (ValueError, TypeError):
                    raw = None
                if isinstance(raw, str):
                    cid = raw
        return cid, list(param_call.args)
    vals = (
        list(elt.elts)
        if len(argnames) > 1 and isinstance(elt, (ast.Tuple, ast.List))
        else [elt]
    )
    return None, vals


def _entry_param_id(
    elt: ast.expr,
    argnames: list[str],
    idx: int,
    explicit_id: str | None,
    id_fn: str | None = None,
) -> str | None:
    param_id, vals = _unwrap_param(elt, argnames)
    if param_id is not None:
        return param_id
    if explicit_id is not None:
        return explicit_id
    if id_fn is not None:
        if len(vals) != len(argnames):
            return None
        parts: list[str] = []
        for v in vals:
            try:
                lit = ast.literal_eval(v)
            except (ValueError, TypeError):
                return None
            parts.append(str(lit) if id_fn == "str" else repr(lit))
        return "-".join(parts)
    if len(vals) == len(argnames):
        return "-".join(
            _format_param_atom(v, argnames[j], idx) for j, v in enumerate(vals)
        )
    return f"{argnames[0]}{idx}"


def _stmts_bindings(stmts: list[ast.stmt]) -> dict[str, ast.expr]:
    bindings: dict[str, ast.expr] = {}
    for stmt in stmts:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    bindings[target.id] = stmt.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.value is not None
        ):
            bindings[stmt.target.id] = stmt.value
    return bindings


def _resolve_ast_seq(
    node: ast.expr,
    bindings: dict[str, ast.expr],
    seen: frozenset[str] = frozenset(),
) -> list[ast.expr] | None:
    if isinstance(node, (ast.List, ast.Tuple)):
        return list(node.elts)
    if isinstance(node, ast.Name) and node.id in bindings and node.id not in seen:
        return _resolve_ast_seq(bindings[node.id], bindings, seen | {node.id})
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_ast_seq(node.left, bindings, seen)
        right = _resolve_ast_seq(node.right, bindings, seen)
        return [*left, *right] if left is not None and right is not None else None
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "range"
        and not node.keywords
        and 1 <= len(node.args) <= 3
    ):
        try:
            rargs = [int(ast.literal_eval(a)) for a in node.args]
            seq = range(*rargs)
        except (ValueError, TypeError):
            return None
        return [ast.Constant(v) for v in seq] if len(seq) <= 10_000 else None
    return None


def _parse_ids_kw(
    ids_node: ast.expr | None, bindings: dict[str, ast.expr]
) -> tuple[list[str | None] | None, str | None, bool]:
    if ids_node is None:
        return None, None, True
    if isinstance(ids_node, ast.Name):
        if ids_node.id in {"str", "repr"}:
            return None, ids_node.id, True
        if ids_node.id in bindings:
            ids_node = bindings[ids_node.id]
    try:
        raw_ids = ast.literal_eval(ids_node)
    except (ValueError, TypeError):
        return None, None, False
    if isinstance(raw_ids, (list, tuple)):
        return [None if x is None else str(x) for x in raw_ids], None, True
    return None, None, False


def _disambiguate_ids(ids: list[str]) -> list[str]:
    if len(ids) == len(set(ids)):
        return ids
    counts = Counter(ids)
    suffixes: dict[str, int] = defaultdict(int)
    out = list(ids)
    for index, item in enumerate(out):
        if counts[item] > 1:
            sep = "_" if item and item[-1].isdigit() else ""
            candidate = f"{item}{sep}{suffixes[item]}"
            while candidate in out:
                suffixes[item] += 1
                candidate = f"{item}{sep}{suffixes[item]}"
            out[index] = candidate
            suffixes[item] += 1
    return out


def _resolve_param_ids(
    elts: list[ast.expr],
    argnames: list[str],
    ids_expr: ast.expr | None,
    bindings: dict[str, ast.expr],
) -> list[str] | None:
    explicit, id_fn, ok = _parse_ids_kw(ids_expr, bindings)
    if not ok:
        return None
    out: list[str] = []
    for i, elt in enumerate(elts):
        item_id = _entry_param_id(
            elt,
            argnames,
            i,
            explicit[i] if explicit is not None and i < len(explicit) else None,
            id_fn,
        )
        if item_id is None:
            return None
        out.append(item_id)
    return _disambiguate_ids(out)


def _parametrize_ids(
    dec: ast.expr, bindings: dict[str, ast.expr]
) -> tuple[list[str] | None, bool]:
    call = _is_call_named(dec, "parametrize")
    if call is None:
        return None, False
    kw = {k.arg: k.value for k in call.keywords if k.arg is not None}
    names_node = call.args[0] if len(call.args) >= 1 else kw.get("argnames")
    vals_node = call.args[1] if len(call.args) >= 2 else kw.get("argvalues")
    if names_node is None or vals_node is None:
        return None, True
    if isinstance(names_node, ast.Name) and names_node.id in bindings:
        names_node = bindings[names_node.id]
    argnames = _parse_argnames(names_node)
    elts = _resolve_ast_seq(vals_node, bindings)
    if not argnames or elts is None:
        return None, True
    return _resolve_param_ids(elts, argnames, kw.get("ids"), bindings), True


def _fixture_param_ids(
    item: ast.FunctionDef | ast.AsyncFunctionDef, bindings: dict[str, ast.expr]
) -> tuple[list[str] | None, bool]:
    for dec in item.decorator_list:
        call = _is_call_named(dec, "fixture")
        if call is None:
            continue
        kw = {k.arg: k.value for k in call.keywords if k.arg}
        if "params" not in kw:
            return None, False
        elts = _resolve_ast_seq(kw["params"], bindings)
        if elts is None:
            return None, True
        return _resolve_param_ids(elts, [item.name], kw.get("ids"), bindings), True
    return None, False


def _func_param_list(node: ast.AST) -> list[str]:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return []
    args = node.args
    return [
        a.arg
        for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if a.arg not in {"self", "cls"}
    ]


def _collect_fixture_param_lists(
    tree: ast.Module,
    func_node: ast.FunctionDef | ast.AsyncFunctionDef,
    cls_body: list[ast.stmt],
    mod_bindings: dict[str, ast.expr],
    func_bindings: dict[str, ast.expr],
) -> tuple[list[list[str]], bool]:
    fx_map: dict[
        str, tuple[ast.FunctionDef | ast.AsyncFunctionDef, dict[str, ast.expr], bool]
    ] = {}
    for stmts, bind in ((tree.body, mod_bindings), (cls_body, func_bindings)):
        for st in stmts:
            if (
                isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (meta := _fixture_meta(st)) is not None
            ):
                fx_map[meta[0]] = (st, bind, meta[1])
    autos = [name for name, (_, _, auto) in fx_map.items() if auto]
    queue = [*autos, *_func_param_list(func_node)]
    lists: list[list[str]] = []
    has_dynamic = False
    visited: set[str] = set()
    while queue:
        name = queue.pop(0)
        if name in visited or name not in fx_map:
            continue
        visited.add(name)
        node, bind, _ = fx_map[name]
        ids, has_p = _fixture_param_ids(node, bind)
        if has_p:
            if ids is None:
                has_dynamic = True
            else:
                lists.append(ids)
        queue.extend(_func_param_list(node))
    return lists, has_dynamic


def _eval_py_parametrize(source: str, raw_node: str) -> tuple[bool, bool]:
    """Return `(matched, unresolvable_dynamic)` for a Python nodeid."""
    base_node, _, rest = raw_node.partition("[")
    param_id = rest.rstrip("]")
    cls_name, func_name = (
        tuple(base_node.split("::", 1)) if "::" in base_node else (None, base_node)
    )
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False, False
    found, ambiguous = _find_py_func(tree, cls_name, func_name)
    if found is None:
        return (True, False) if ambiguous and not param_id else (False, ambiguous)
    if not param_id:
        return True, False
    cls_decs, func_decs, cls_body, func_node = found
    mod_bindings = _stmts_bindings(tree.body)
    func_bindings = {**mod_bindings, **_stmts_bindings(cls_body)}
    scoped = [
        *((dec, func_bindings) for dec in reversed(func_decs)),
        *((dec, mod_bindings) for dec in reversed(cls_decs)),
    ]
    mark_lists: list[list[str]] = []
    has_dynamic = False
    for dec, bindings in scoped:
        ids, is_param = _parametrize_ids(dec, bindings)
        if not is_param:
            continue
        if ids is None:
            has_dynamic = True
        else:
            mark_lists.append(ids)
    fx_lists, fx_dyn = _collect_fixture_param_lists(
        tree, func_node, cls_body, mod_bindings, func_bindings
    )
    static_lists = [*fx_lists, *mark_lists]
    has_dynamic = has_dynamic or fx_dyn
    if has_dynamic or not static_lists:
        return False, True
    if math.prod(len(items) for items in static_lists) > 10_000:
        return False, True
    combined = _disambiguate_ids(
        ["-".join(combo) for combo in itertools.product(*static_lists)]
    )
    if param_id in combined:
        return True, False
    return False, True


def has_py_test(source: str, raw_node: str) -> bool:
    """True when Python `source` statically declares the full pytest node (`Cls::func`, `func[param]`, or `Cls::func[param]`)."""
    return _eval_py_parametrize(source, raw_node)[0]


def py_case_unresolvable(source: str, raw_node: str) -> bool:
    """True when `raw_node` names a parametrized Python case whose decorators cannot be resolved statically."""
    return "[" in raw_node and _eval_py_parametrize(source, raw_node)[1]


def _bindings(body: list[ast.stmt], name: str) -> int:
    """How often the statements bind a name in their own scope, also below an `if` or a `try`."""
    found, queue = 0, list[ast.AST](body)
    while queue:
        node = queue.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found += node.name == name
            continue
        if isinstance(node, ast.alias):
            found += (node.asname or node.name) == name
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            found += node.id == name
        queue.extend(ast.iter_child_nodes(node))
    return found


def binds_py_test(source: str, raw_node: str) -> bool:
    """Whether a Python file binds the name of a test in the scope of its node; True too for a file that cannot be parsed."""
    cls_name, _, func_name = raw_node.partition("[")[0].rpartition("::")
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return True
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    held = [c.body for c in classes if c.name == cls_name.rpartition("::")[2]]
    bodies = held if cls_name else [tree.body]
    return any(_bindings(body, func_name) for body in bodies)


def same_py_test(before: str, after: str, raw_node: str) -> bool:
    """True when both sources hold the test one time and with one syntax tree, its decorators and those of its class included."""
    if not has_py_test(before, raw_node) or not has_py_test(after, raw_node):
        return False
    cls_name, _, func_name = raw_node.partition("[")[0].rpartition("::")
    dumps: list[list[str]] = []
    for source in (before, after):
        tree = ast.parse(source)
        found, _ = _find_py_func(tree, cls_name or None, func_name)
        if found is None:
            return False
        held = [
            c for c in tree.body if isinstance(c, ast.ClassDef) and found[3] in c.body
        ]
        scopes = [(tree.body, c.name) for c in held] + [
            (c.body, func_name) for c in held
        ]
        if any(_bindings(*s) != 1 for s in scopes or [(tree.body, func_name)]):
            return False
        dumps.append([ast.dump(node) for node in (*found[0], found[3])])
    return dumps[0] == dumps[1]


def _assign_target_names(stmt: ast.stmt) -> set[str]:
    if isinstance(stmt, ast.Assign):
        return {t.id for t in stmt.targets if isinstance(t, ast.Name)}
    if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
        return {stmt.target.id}
    return set()


def _strip_py_tests(
    body: list[ast.stmt], names: set[str]
) -> tuple[list[ast.stmt], list[ast.AST]]:
    kept: list[ast.stmt] = []
    stripped: list[ast.AST] = []
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.name in names or _is_module_fixture(node)
        ):
            stripped.append(node)
            continue
        if isinstance(node, ast.ClassDef):
            methods: list[ast.stmt] = []
            cls_stripped: list[ast.AST] = []
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                    item.name in names
                    or f"{node.name}::{item.name}" in names
                    or _is_fixture_method(item)
                ):
                    cls_stripped.append(item)
                else:
                    methods.append(item)
            if cls_stripped:
                methods = _drop_test_only_data(
                    methods, cls_stripped, cls_name=node.name
                )
                stripped.extend(cls_stripped)
            if not methods:
                stripped.append(node)
                continue
            cls_copy = copy.copy(node)
            cls_copy.body = methods
            kept.append(cls_copy)
            continue
        kept.append(node)
    return kept, stripped


def _stmt_names(node: ast.AST) -> set[str]:
    return {sub.id for sub in ast.walk(node) if isinstance(sub, ast.Name)}


def _class_stmt_names(node: ast.AST, cls_name: str) -> set[str]:
    names = _stmt_names(node)
    for sub in ast.walk(node):
        if (
            isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id in {"self", "cls", cls_name}
        ):
            names.add(sub.attr)
    return names


def _closure_prod_used(
    assigns: list[tuple[ast.stmt, set[str]]],
    prod_used: set[str],
    cls_name: str | None = None,
) -> set[str]:
    changed = True
    while changed:
        changed = False
        for stmt, targets in assigns:
            if targets & prod_used:
                before = len(prod_used)
                prod_used |= (
                    _class_stmt_names(stmt, cls_name) if cls_name else _stmt_names(stmt)
                )
                changed = changed or len(prod_used) > before
    return prod_used


def _collect_literal_strs(
    expr: ast.expr | None,
    out: set[str],
    bindings: dict[str, list[ast.expr]],
    seen: set[str],
) -> None:
    if expr is None:
        return
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        _collect_literal_strs(expr.left, out, bindings, seen)
        _collect_literal_strs(expr.right, out, bindings, seen)
        return
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        for elt in expr.elts:
            _collect_literal_strs(elt, out, bindings, seen)
        return
    if isinstance(expr, ast.Starred):
        _collect_literal_strs(expr.value, out, bindings, seen)
        return
    if isinstance(expr, ast.Name) and expr.id in bindings and expr.id not in seen:
        seen.add(expr.id)
        for bound in bindings[expr.id]:
            _collect_literal_strs(bound, out, bindings, seen)
        return
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        out.add(expr.value)


def _top_value_bindings(body: list[ast.stmt]) -> dict[str, list[ast.expr]]:
    bindings: dict[str, list[ast.expr]] = {}
    for stmt in body:
        if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
            for name in _assign_target_names(stmt):
                if name != "__all__":
                    bindings.setdefault(name, []).append(stmt.value)
        elif (
            isinstance(stmt, ast.AugAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id != "__all__"
        ):
            bindings.setdefault(stmt.target.id, []).append(stmt.value)
    return bindings


def _exported_all_names(body: list[ast.stmt]) -> set[str]:
    exported: set[str] = set()
    bindings = _top_value_bindings(body)
    for stmt in body:
        if (
            "__all__" in _assign_target_names(stmt)
            and isinstance(stmt, (ast.Assign, ast.AnnAssign))
            and stmt.value is not None
        ) or (
            isinstance(stmt, ast.AugAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.target.id == "__all__"
        ):
            _collect_literal_strs(stmt.value, exported, bindings, set())
        elif (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Attribute)
            and isinstance(stmt.value.func.value, ast.Name)
            and stmt.value.func.value.id == "__all__"
            and stmt.value.func.attr in {"append", "extend"}
            and len(stmt.value.args) == 1
        ):
            _collect_literal_strs(stmt.value.args[0], exported, bindings, set())
    return exported


def _drop_test_only_data(
    body: list[ast.stmt],
    stripped: list[ast.AST],
    droppable_funcs: set[str] | frozenset[str] = frozenset(),
    cls_name: str | None = None,
) -> list[ast.stmt]:
    def refs(st: ast.AST) -> set[str]:
        return _class_stmt_names(st, cls_name) if cls_name else _stmt_names(st)

    test_used = {n for st in stripped for n in refs(st)}
    if not test_used:
        return body
    prod_used = _exported_all_names(body)
    candidates: list[tuple[ast.stmt, set[str]]] = []
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if targets := _assign_target_names(stmt):
            candidates.append((stmt, targets))
        elif (
            isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
            and stmt.name in droppable_funcs
        ):
            candidates.append((stmt, {stmt.name}))
        else:
            prod_used |= refs(stmt)
    prod_used = _closure_prod_used(candidates, prod_used, cls_name)
    dropped: set[int] = set()
    changed = True
    while changed:
        changed = False
        for stmt, targets in candidates:
            if (
                id(stmt) not in dropped
                and targets <= test_used
                and targets.isdisjoint(prod_used)
            ):
                dropped.add(id(stmt))
                test_used |= refs(stmt)
                changed = True
    return [stmt for stmt in body if id(stmt) not in dropped]


def _dump_py_non_test(
    tree: ast.Module,
    names: set[str],
    droppable_funcs: set[str] | frozenset[str] = frozenset(),
) -> str:
    body, stripped = _strip_py_tests(tree.body, names)
    body = _drop_test_only_data(body, stripped, droppable_funcs)
    used = {
        sub.id
        for stmt in body
        if not isinstance(stmt, (ast.Import, ast.ImportFrom))
        for sub in ast.walk(stmt)
        if isinstance(sub, ast.Name)
    }
    filtered: list[ast.stmt] = []
    for stmt in body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            aliases = [
                a for a in stmt.names if (a.asname or a.name.split(".", 1)[0]) in used
            ]
            if not aliases:
                continue
            stmt.names = aliases
        filtered.append(stmt)
    tree.body = filtered
    return ast.dump(tree)


def same_py_non_test(before: str, after: str, names: set[str]) -> bool:
    """True when `before` and `after` have identical non-test Python AST, stripping brand-new test-only helpers added with `names`."""
    try:
        before_tree, after_tree = ast.parse(before), ast.parse(after)
    except SyntaxError:
        return False
    before_funcs = {
        st.name
        for st in before_tree.body
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    new_funcs = {
        st.name
        for st in after_tree.body
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
        and st.name not in before_funcs
    }
    return _dump_py_non_test(before_tree, names) == _dump_py_non_test(
        after_tree, names, new_funcs
    )


def _func_param_names(node: ast.AST) -> set[str]:
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    args = node.args
    return {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)} - {
        "self",
        "cls",
    }
