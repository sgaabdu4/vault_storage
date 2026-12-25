"""Python AST always-run teardown analysis for hosted E2E account-restoration checks."""

import ast
from dataclasses import dataclass
from pathlib import PurePosixPath

from e2e_ports import strip_comments

PY_METHOD_TEARDOWNS = frozenset({"tearDown", "teardown_method", "asyncTearDown"})
PY_CLASS_TEARDOWNS = frozenset({"tearDownClass", "teardown_class"})
PY_MODULE_TEARDOWNS = frozenset({"teardown_module", "teardown_function"})
UNITTEST_TEARDOWN_NAMES = frozenset({"tearDown", "tearDownClass"})
ASYNC_UNITTEST_TEARDOWN_NAMES = frozenset({"asyncTearDown"})
PY_TEARDOWN_NAMES = PY_METHOD_TEARDOWNS | PY_CLASS_TEARDOWNS | PY_MODULE_TEARDOWNS
PY_METHOD_SETUPS = frozenset({"setUp", "setup_method", "asyncSetUp"})
PY_CLASS_SETUPS = frozenset({"setUpClass", "setup_class"})
PY_MODULE_SETUPS = frozenset({"setup_module", "setup_function"})
PY_SETUP_NAMES = PY_METHOD_SETUPS | PY_CLASS_SETUPS
PY_CLEANUP_CALLS = frozenset({"addfinalizer", "addCleanup"})

Span = tuple[int, int]
HelperKey = tuple[str | None, str]


@dataclass(frozen=True)
class AlwaysPair:
    scope: Span
    restore_spans: tuple[Span, ...]
    restore_text: str
    origin: str = ""
    origin_spans: tuple[Span, ...] = ()
    autouse: bool = False


@dataclass(frozen=True)
class PyFixture:
    td_text: str
    uses: tuple[str, ...]
    autouse: bool
    td_spans: tuple[Span, ...]
    origin: str = ""
    origin_spans: tuple[Span, ...] = ()


def py_imports_playwright(text: str) -> bool:
    if "playwright" not in text:
        return False
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return False
    return any(
        (
            isinstance(node, ast.Import)
            and any(
                a.name == "playwright" or a.name.startswith("playwright.")
                for a in node.names
            )
        )
        or (
            isinstance(node, ast.ImportFrom)
            and node.module is not None
            and (node.module == "playwright" or node.module.startswith("playwright."))
        )
        for node in ast.walk(tree)
    )


def _expr_span(node: ast.AST, offsets: object) -> Span:
    from clock_scope import Offsets

    assert isinstance(offsets, Offsets)
    lineno = getattr(node, "lineno", 1)
    col = getattr(node, "col_offset", 0)
    end_lineno = getattr(node, "end_lineno", lineno) or lineno
    end_col = getattr(node, "end_col_offset", col) or col
    return offsets.at(lineno, col), offsets.at(end_lineno, end_col)


def _stmt_has_yield(stmt: ast.stmt) -> bool:
    return any(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in ast.walk(stmt))


def _is_direct_yield(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Expr) and isinstance(
        stmt.value, (ast.Yield, ast.YieldFrom)
    ):
        return True
    if isinstance(stmt, (ast.Try, ast.With, ast.AsyncWith)):
        return any(_is_direct_yield(sub) for sub in stmt.body)
    return False


def _yield_after_spans(stmts: list[ast.stmt], offsets: object) -> list[Span]:
    from clock_scope import Offsets

    assert isinstance(offsets, Offsets)
    hit_idx: int | None = None
    for idx, stmt in enumerate(stmts):
        if _is_direct_yield(stmt):
            hit_idx = idx
            break
        if _stmt_has_yield(stmt):
            return []
    if hit_idx is None:
        return []
    stmt = stmts[hit_idx]
    spans: list[Span] = []
    if isinstance(stmt, (ast.Try, ast.With, ast.AsyncWith)):
        spans.extend(_yield_after_spans(stmt.body, offsets))
    if isinstance(stmt, ast.Try) and stmt.finalbody:
        spans.append(
            (offsets.span(stmt.finalbody[0])[0], offsets.span(stmt.finalbody[-1])[1])
        )
    after = stmts[hit_idx + 1 :]
    if after:
        spans.append((offsets.span(after[0])[0], offsets.span(after[-1])[1]))
    return spans


def _fixture_teardown_spans(
    node: ast.FunctionDef | ast.AsyncFunctionDef, offsets: object
) -> list[Span]:
    return _yield_after_spans(node.body, offsets)


def _call_target_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def _extra_call_args_source(
    call: ast.Call, code: str, offsets: object, start_idx: int
) -> str:
    parts: list[str] = []
    for arg in call.args[start_idx:]:
        span = _expr_span(arg, offsets)
        parts.append(code[span[0] : span[1]])
    for kw in call.keywords:
        span = _expr_span(kw.value, offsets)
        val = code[span[0] : span[1]]
        parts.append(f"{kw.arg}={val}" if kw.arg else f"**{val}")
    return ", ".join(parts)


def _partial_callback_evidence(
    cb: ast.Call,
    code: str,
    offsets: object,
    class_name: str | None,
    helpers: dict[HelperKey, tuple[Span, str]],
) -> tuple[list[Span], str] | None:
    if _call_target_name(cb) != "partial" or not cb.args:
        return None
    inner = _deferred_callback_evidence(cb.args[0], code, offsets, class_name, helpers)
    if inner is None:
        return None
    spans, cb_text = inner
    if not spans and (extra := _extra_call_args_source(cb, code, offsets, 1)):
        return [], f"{cb_text}({extra})"
    return spans, cb_text


def _deferred_callback_evidence(
    cb: ast.expr,
    code: str,
    offsets: object,
    class_name: str | None,
    helpers: dict[HelperKey, tuple[Span, str]],
) -> tuple[list[Span], str] | None:
    if isinstance(cb, ast.Call):
        return _partial_callback_evidence(cb, code, offsets, class_name, helpers)
    if isinstance(cb, ast.Lambda):
        span = _expr_span(cb, offsets)
        return [span], code[span[0] : span[1]]
    if isinstance(cb, ast.Name):
        if (found := helpers.get((None, cb.id))) is not None:
            return [found[0]], found[1]
        return [], cb.id
    if isinstance(cb, ast.Attribute):
        if isinstance(cb.value, ast.Name) and cb.value.id in {"self", "cls"}:
            if class_name and (found := helpers.get((class_name, cb.attr))) is not None:
                return [found[0]], found[1]
            return [], cb.attr
        span = _expr_span(cb, offsets)
        return [], code[span[0] : span[1]]
    return None


def _cleanup_call_entry(
    sub: ast.Call,
    scope_end: int,
    code: str,
    offsets: object,
    class_name: str | None,
    helpers: dict[HelperKey, tuple[Span, str]],
) -> tuple[Span, int, tuple[Span, ...], str] | None:
    if not sub.args:
        return None
    evidence = _deferred_callback_evidence(
        sub.args[0], code, offsets, class_name, helpers
    )
    if evidence is None:
        return None
    extra_spans, cb_text = evidence
    if not extra_spans:
        extra = _extra_call_args_source(sub, code, offsets, 1)
        if not cb_text.endswith(")"):
            cb_text = f"{cb_text}({extra})"
    call_span = _expr_span(sub, offsets)
    return call_span, scope_end, (call_span, *extra_spans), cb_text


def _scoped_cleanup_calls(
    body: list[ast.stmt], scope_end: int, offsets: object
) -> list[tuple[ast.Call, int]]:
    from clock_scope import Offsets

    assert isinstance(offsets, Offsets)
    calls: list[tuple[ast.Call, int]] = []
    for stmt in body:
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and _call_target_name(stmt.value) in PY_CLEANUP_CALLS
        ):
            calls.append((stmt.value, scope_end))
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            calls.extend(_scoped_cleanup_calls(stmt.body, scope_end, offsets))
        elif isinstance(stmt, ast.Try) and stmt.body:
            calls.extend(
                _scoped_cleanup_calls(
                    stmt.body, offsets.span(stmt.body[-1])[1], offsets
                )
            )
        elif isinstance(stmt, ast.If):
            if stmt.body:
                calls.extend(
                    _scoped_cleanup_calls(
                        stmt.body, offsets.span(stmt.body[-1])[1], offsets
                    )
                )
            if stmt.orelse:
                calls.extend(
                    _scoped_cleanup_calls(
                        stmt.orelse, offsets.span(stmt.orelse[-1])[1], offsets
                    )
                )
        elif isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)) and stmt.body:
            calls.extend(
                _scoped_cleanup_calls(
                    stmt.body, offsets.span(stmt.body[-1])[1], offsets
                )
            )
    return calls


def _cleanup_calls_in(
    body: list[ast.stmt],
    scope_end: int,
    code: str,
    offsets: object,
    class_name: str | None,
    helpers: dict[HelperKey, tuple[Span, str]],
) -> list[tuple[Span, int, tuple[Span, ...], str]]:
    entries: list[tuple[Span, int, tuple[Span, ...], str]] = []
    for sub, end in _scoped_cleanup_calls(body, scope_end, offsets):
        if (
            entry := _cleanup_call_entry(sub, end, code, offsets, class_name, helpers)
        ) is not None:
            entries.append(entry)
    return entries


def _py_helpers(
    tree: ast.Module, code: str, offsets: object
) -> dict[HelperKey, tuple[Span, str]]:
    from clock_scope import FUNCTIONS, Offsets

    assert isinstance(offsets, Offsets)
    helpers: dict[HelperKey, tuple[Span, str]] = {}
    for node in tree.body:
        if isinstance(node, FUNCTIONS):
            span = offsets.span(node)
            helpers[(None, node.name)] = (span, code[span[0] : span[1]])
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, FUNCTIONS):
                    span = offsets.span(item)
                    helpers[(node.name, item.name)] = (span, code[span[0] : span[1]])
    return helpers


def _local_fn_helpers(
    body: list[ast.stmt],
    code: str,
    offsets: object,
    helpers: dict[HelperKey, tuple[Span, str]],
) -> dict[HelperKey, tuple[Span, str]]:
    from clock_scope import FUNCTIONS, Offsets

    assert isinstance(offsets, Offsets)
    nested: dict[HelperKey, tuple[Span, str]] = {}
    for stmt in body:
        if isinstance(stmt, FUNCTIONS):
            span = offsets.span(stmt)
            nested[(None, stmt.name)] = (span, code[span[0] : span[1]])
    return {**helpers, **nested} if nested else helpers


def _fixture_registered_name(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    for dec in node.decorator_list:
        if not isinstance(dec, ast.Call):
            continue
        for kw in dec.keywords:
            if (
                kw.arg == "name"
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
                and kw.value.value
            ):
                return kw.value.value
    return node.name


def _pytestmark_fixtures(body: list[ast.stmt]) -> frozenset[str]:
    names: set[str] = set()
    for stmt in body:
        if not isinstance(stmt, ast.Assign):
            continue
        if not any(
            isinstance(t, ast.Name) and t.id == "pytestmark" for t in stmt.targets
        ):
            continue
        for sub in ast.walk(stmt.value):
            if isinstance(sub, ast.Call) and _call_target_name(sub) == "usefixtures":
                for arg in sub.args:
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                        names.add(arg.value)
    return frozenset(names)


def _fixture_from_node(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    text: str,
    code: str,
    offsets: object,
    helpers: dict[HelperKey, tuple[Span, str]],
    class_name: str | None = None,
) -> tuple[str, PyFixture] | None:
    from clock_scope import AUTOUSE, FIXTURE, Offsets, used_fixtures

    assert isinstance(offsets, Offsets)
    marks = " ".join(
        ast.get_source_segment(text, item) or "" for item in node.decorator_list
    )
    if not FIXTURE.search(marks):
        return None
    td_spans = _fixture_teardown_spans(node, offsets)
    fn_end = offsets.span(node)[1]
    scoped = _local_fn_helpers(node.body, code, offsets, helpers)
    calls = _cleanup_calls_in(node.body, fn_end, code, offsets, class_name, scoped)
    all_spans = list(td_spans)
    chunks = [code[s:e] for s, e in td_spans]
    for _, scope_end, spans, chunk in calls:
        if scope_end == fn_end:
            all_spans.extend(spans)
            chunks.append(chunk)
    td_text = "\n".join(chunks)
    return (
        _fixture_registered_name(node),
        PyFixture(
            td_text,
            tuple(used_fixtures(text, node)),
            bool(AUTOUSE.search(marks)),
            tuple(all_spans),
        ),
    )


def _py_fixtures(text: str, code: str) -> dict[str, PyFixture]:
    from clock_scope import FUNCTIONS, Offsets

    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return {}
    offsets = Offsets(text)
    helpers = _py_helpers(tree, code, offsets)
    found: dict[str, PyFixture] = {}
    for node in tree.body:
        if isinstance(node, FUNCTIONS):
            built = _fixture_from_node(node, text, code, offsets, helpers)
            if built is not None:
                found[built[0]] = built[1]
    return found


def _conftest_fixtures(name: str, texts: dict[str, str]) -> dict[str, PyFixture]:
    found: dict[str, PyFixture] = {}
    for parent in reversed(list(PurePosixPath(name).parents)):
        rel = (
            "conftest.py" if str(parent) == "." else f"{parent.as_posix()}/conftest.py"
        )
        if (raw := texts.get(rel)) is None:
            continue
        for fname, fx in _py_fixtures(raw, strip_comments(rel, raw)).items():
            found[fname] = PyFixture(
                fx.td_text, fx.uses, fx.autouse, (), rel, fx.td_spans
            )
    return found


def _resolve_fixture_teardowns(
    fname: str,
    fixtures: dict[str, PyFixture],
    seen: frozenset[str] = frozenset(),
    *,
    is_dep: bool = False,
) -> list[tuple[str, tuple[Span, ...], str, tuple[Span, ...], bool]]:
    fx = fixtures.get(fname)
    if fx is None or fname in seen:
        return []
    next_seen = seen | {fname}
    found: list[tuple[str, tuple[Span, ...], str, tuple[Span, ...], bool]] = (
        [(fx.td_text, fx.td_spans, fx.origin, fx.origin_spans, is_dep and fx.autouse)]
        if fx.td_text
        else []
    )
    for dep in fx.uses:
        found.extend(_resolve_fixture_teardowns(dep, fixtures, next_seen, is_dep=True))
    return found


def _indirect_param_names(dec: ast.Call) -> tuple[bool, set[str]]:
    for kw in dec.keywords:
        if kw.arg != "indirect":
            continue
        if isinstance(kw.value, ast.Constant) and kw.value.value is True:
            return True, set()
        if isinstance(kw.value, (ast.List, ast.Tuple)):
            return False, {
                elt.value.strip()
                for elt in kw.value.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            }
    return False, set()


def _parametrize_arg_names(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[str]:
    names: set[str] = set()
    for dec in node.decorator_list:
        if not (isinstance(dec, ast.Call) and _call_target_name(dec) == "parametrize"):
            continue
        all_indirect, indirect_set = _indirect_param_names(dec)
        if all_indirect:
            continue
        first = dec.args[0] if dec.args else None
        dec_names: list[str] = []
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            dec_names = [
                part.strip() for part in first.value.split(",") if part.strip()
            ]
        elif isinstance(first, (ast.List, ast.Tuple)):
            dec_names = [
                elt.value.strip()
                for elt in first.elts
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
            ]
        for item in dec_names:
            if item not in indirect_set:
                names.add(item)
    return names


def _teardown_target_spans(
    node_name: str,
    class_methods: list[tuple[str, Span]] | None,
    module_targets: list[tuple[str, Span, bool]],
    fixture_defs: frozenset[str] = frozenset(),
) -> list[Span]:
    if class_methods is None:
        excluded = PY_MODULE_SETUPS | PY_TEARDOWN_NAMES
        if node_name == "teardown_function":
            excluded = excluded | fixture_defs
        targets: list[Span] = []
        for mname, span, is_class in module_targets:
            if mname not in excluded and not (
                node_name == "teardown_function" and is_class
            ):
                targets.append(span)
        return targets
    excluded = (
        PY_SETUP_NAMES | PY_TEARDOWN_NAMES
        if node_name in PY_METHOD_TEARDOWNS
        else PY_CLASS_SETUPS | PY_TEARDOWN_NAMES
    )
    targets = []
    for mname, span in class_methods:
        if mname not in excluded:
            targets.append(span)
    return targets


def _cleanup_target_spans(
    node_name: str,
    call_span: Span,
    scope_end: int,
    fn_span: Span,
    class_methods: list[tuple[str, Span]] | None,
) -> list[Span]:
    spans: list[Span] = [(call_span[0], scope_end)]
    if (
        class_methods is not None
        and node_name in PY_SETUP_NAMES
        and scope_end == fn_span[1]
    ):
        for mname, span in class_methods:
            if mname not in PY_SETUP_NAMES and mname not in PY_TEARDOWN_NAMES:
                spans.append(span)
    return spans


@dataclass(frozen=True)
class _PyCtx:
    text: str
    code: str
    offsets: object
    helpers: dict[HelperKey, tuple[Span, str]]
    fixtures: dict[str, PyFixture]
    fixture_defs: frozenset[str]
    module_targets: list[tuple[str, Span, bool]]
    module_usefixtures: frozenset[str]


def _unittest_class_kind(cls: ast.ClassDef) -> tuple[bool, bool]:
    is_ut = False
    is_async = False
    for base in cls.bases:
        bname = (
            base.id
            if isinstance(base, ast.Name)
            else base.attr
            if isinstance(base, ast.Attribute)
            else ""
        )
        if "TestCase" in bname:
            is_ut = True
        if "Async" in bname:
            is_async = True
    return is_ut, is_async


def _fixture_pairs_for_fn(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    fn_span: Span,
    ctx: _PyCtx,
    active_map: dict[str, PyFixture],
    extra_usefixtures: frozenset[str],
) -> list[AlwaysPair]:
    from clock_scope import used_fixtures

    reg_name = _fixture_registered_name(node)
    explicit = set(used_fixtures(ctx.text, node)) - _parametrize_arg_names(node)
    autouse_only: set[str] = set()
    if node.name not in active_map and reg_name not in active_map:
        explicit |= ctx.module_usefixtures | extra_usefixtures
        for fname, fx in active_map.items():
            if fx.autouse and fname not in explicit:
                autouse_only.add(fname)
    pairs: list[AlwaysPair] = []
    for bucket, is_auto in ((explicit, False), (autouse_only, True)):
        bucket.discard(node.name)
        bucket.discard(reg_name)
        for fname in bucket:
            for (
                td_text,
                td_spans,
                origin,
                origin_spans,
                dep_auto,
            ) in _resolve_fixture_teardowns(fname, active_map):
                pairs.append(
                    AlwaysPair(
                        fn_span,
                        td_spans,
                        td_text,
                        origin,
                        origin_spans,
                        is_auto or dep_auto,
                    )
                )
    return pairs


def _py_fn_pairs(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    ctx: _PyCtx,
    class_name: str | None = None,
    class_methods: list[tuple[str, Span]] | None = None,
    fixtures: dict[str, PyFixture] | None = None,
    extra_usefixtures: frozenset[str] = frozenset(),
    *,
    is_unittest_cls: bool = False,
    is_async_unittest_cls: bool = False,
) -> list[AlwaysPair]:
    from clock_scope import Offsets

    assert isinstance(ctx.offsets, Offsets)
    active_map = ctx.fixtures if fixtures is None else fixtures
    fn_span = ctx.offsets.span(node)
    if node.name in PY_TEARDOWN_NAMES:
        if (node.name in UNITTEST_TEARDOWN_NAMES and not is_unittest_cls) or (
            node.name in ASYNC_UNITTEST_TEARDOWN_NAMES and not is_async_unittest_cls
        ):
            return []
        td_text = ctx.code[fn_span[0] : fn_span[1]]
        targets = _teardown_target_spans(
            node.name, class_methods, ctx.module_targets, ctx.fixture_defs
        )
        return [AlwaysPair(target, (fn_span,), td_text) for target in targets]
    scoped = _local_fn_helpers(node.body, ctx.code, ctx.offsets, ctx.helpers)
    pairs: list[AlwaysPair] = []
    for call_span, scope_end, rspans, chunk in _cleanup_calls_in(
        node.body, fn_span[1], ctx.code, ctx.offsets, class_name, scoped
    ):
        for target in _cleanup_target_spans(
            node.name, call_span, scope_end, fn_span, class_methods
        ):
            pairs.append(AlwaysPair(target, rspans, chunk))
    pairs.extend(
        _fixture_pairs_for_fn(node, fn_span, ctx, active_map, extra_usefixtures)
    )
    return pairs


def _py_class_pairs(cls: ast.ClassDef, ctx: _PyCtx) -> list[AlwaysPair]:
    from clock_scope import FUNCTIONS, Offsets

    assert isinstance(ctx.offsets, Offsets)
    methods: list[tuple[str, Span]] = []
    class_fixtures: dict[str, PyFixture] = {}
    class_marks = _pytestmark_fixtures(cls.body)
    is_unittest, is_async_unittest = _unittest_class_kind(cls)
    for item in cls.body:
        if isinstance(item, FUNCTIONS):
            methods.append((item.name, ctx.offsets.span(item)))
            built = _fixture_from_node(
                item, ctx.text, ctx.code, ctx.offsets, ctx.helpers, class_name=cls.name
            )
            if built is not None:
                class_fixtures[built[0]] = built[1]
    merged = {**ctx.fixtures, **class_fixtures} if class_fixtures else ctx.fixtures
    pairs: list[AlwaysPair] = []
    for item in cls.body:
        if isinstance(item, FUNCTIONS):
            pairs.extend(
                _py_fn_pairs(
                    item,
                    ctx,
                    cls.name,
                    methods,
                    merged,
                    class_marks,
                    is_unittest_cls=is_unittest,
                    is_async_unittest_cls=is_async_unittest,
                )
            )
    return pairs


def _py_try_pair(node: ast.Try, code: str, offsets: object) -> AlwaysPair | None:
    from clock_scope import Offsets

    assert isinstance(offsets, Offsets)
    if not (node.body and node.finalbody):
        return None
    fin_span = (
        offsets.span(node.finalbody[0])[0],
        offsets.span(node.finalbody[-1])[1],
    )
    try_span = (offsets.span(node.body[0])[0], fin_span[0])
    return AlwaysPair(try_span, (fin_span,), code[fin_span[0] : fin_span[1]])


def _module_targets_and_fixtures(
    tree: ast.Module, text: str, offsets: object
) -> tuple[list[tuple[str, Span, bool]], frozenset[str]]:
    from clock_scope import FIXTURE, FUNCTIONS, Offsets

    assert isinstance(offsets, Offsets)
    targets: list[tuple[str, Span, bool]] = []
    fixture_defs: set[str] = set()
    for item in tree.body:
        if isinstance(item, (ast.ClassDef, *FUNCTIONS)):
            targets.append(
                (item.name, offsets.span(item), isinstance(item, ast.ClassDef))
            )
            if isinstance(item, FUNCTIONS):
                marks = " ".join(
                    ast.get_source_segment(text, d) or "" for d in item.decorator_list
                )
                if FIXTURE.search(marks):
                    fixture_defs.add(item.name)
    return targets, frozenset(fixture_defs)


def py_always_pairs(
    name: str, text: str, code: str, texts: dict[str, str]
) -> list[AlwaysPair]:
    """Return always-run teardown pairs for a Python E2E test file."""
    from clock_scope import FUNCTIONS, Offsets

    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    offsets = Offsets(text)
    module_targets, fixture_defs = _module_targets_and_fixtures(tree, text, offsets)
    ctx = _PyCtx(
        text,
        code,
        offsets,
        _py_helpers(tree, code, offsets),
        {**_conftest_fixtures(name, texts), **_py_fixtures(text, code)},
        fixture_defs,
        module_targets,
        _pytestmark_fixtures(tree.body),
    )
    pairs: list[AlwaysPair] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Try)
            and (pair := _py_try_pair(node, code, offsets)) is not None
        ):
            pairs.append(pair)
    for item in tree.body:
        if isinstance(item, ast.ClassDef):
            pairs.extend(_py_class_pairs(item, ctx))
        elif isinstance(item, FUNCTIONS):
            pairs.extend(_py_fn_pairs(item, ctx))
    return pairs
