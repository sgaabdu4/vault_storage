"""AST-based splicing of Python tests, class/module fixtures, helpers, test data, and imports (#1106)."""

from __future__ import annotations

import ast
from collections.abc import Mapping

from py_test_boundaries import (
    PY_MOD_SETUP_NAMES,
    _assign_target_names,
    _closure_prod_used,
    _exported_all_names,
    _fixture_meta,
    _func_param_names,
    _is_fixture_method,
    _is_module_fixture,
    _stmt_names,
    _strip_py_tests,
)


def _py_test_nodes(
    tree: ast.Module, wanted: set[str]
) -> dict[tuple[str | None, str], tuple[int, int, ast.AST]]:
    spans: dict[tuple[str | None, str], tuple[int, int, ast.AST]] = {}
    for node in tree.body:
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in wanted
            and node.end_lineno is not None
        ):
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            spans[(None, node.name)] = (start, node.end_lineno, node)
        elif isinstance(node, ast.ClassDef):
            for item in node.body:
                if (
                    isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and (item.name in wanted or f"{node.name}::{item.name}" in wanted)
                    and item.end_lineno is not None
                ):
                    start = min([item.lineno, *(d.lineno for d in item.decorator_list)])
                    spans[(node.name, item.name)] = (start, item.end_lineno, item)
    return spans


def _top_bound_names(tree: ast.Module) -> set[str]:
    bound: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            bound.update(a.asname or a.name.split(".", 1)[0] for a in stmt.names)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(stmt.name)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name):
                    bound.add(target.id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            bound.add(stmt.target.id)
    return bound


def _missing_test_imports(
    pre_tree: ast.Module, head_tree: ast.Module, test_nodes: list[ast.AST]
) -> list[str]:
    existing = _top_bound_names(pre_tree)
    needed = {n for node in test_nodes for n in _stmt_names(node)} - existing
    if not needed:
        return []
    added: list[str] = []
    for stmt in head_tree.body:
        if isinstance(stmt, ast.Import):
            aliases = [
                a for a in stmt.names if (a.asname or a.name.split(".", 1)[0]) in needed
            ]
            if aliases:
                added.append(ast.unparse(ast.Import(names=aliases)) + "\n")
        elif isinstance(stmt, ast.ImportFrom) and stmt.module != "__future__":
            aliases = [
                a for a in stmt.names if (a.asname or a.name.split(".", 1)[0]) in needed
            ]
            if aliases:
                node = ast.ImportFrom(
                    module=stmt.module, names=aliases, level=stmt.level
                )
                added.append(ast.unparse(node) + "\n")
    return added


def _py_classes(tree: ast.Module) -> dict[str, ast.ClassDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}


def _class_dec_lines(
    cls_node: ast.ClassDef, lines: list[str]
) -> tuple[int, int, list[str]]:
    if not cls_node.decorator_list:
        return cls_node.lineno - 1, cls_node.lineno - 1, []
    start = min(d.lineno for d in cls_node.decorator_list) - 1
    end = cls_node.lineno - 1
    return start, end, lines[start:end]


def _class_body_items(
    cls_node: ast.ClassDef,
) -> tuple[dict[str, tuple[int, int, ast.AST]], set[str]]:
    items: dict[str, tuple[int, int, ast.AST]] = {}
    attrs: set[str] = set()
    for stmt in cls_node.body:
        if stmt.end_lineno is None:
            continue
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            start = min([stmt.lineno, *(d.lineno for d in stmt.decorator_list)])
            items[stmt.name] = (start, stmt.end_lineno, stmt)
        elif (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            items[stmt.targets[0].id] = (stmt.lineno, stmt.end_lineno, stmt)
            attrs.add(stmt.targets[0].id)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            items[stmt.target.id] = (stmt.lineno, stmt.end_lineno, stmt)
            attrs.add(stmt.target.id)
    return items, attrs


def _class_needed_items(
    cls_node: ast.ClassDef, selected: dict[str, ast.AST]
) -> dict[str, tuple[int, int, ast.AST]]:
    all_items, attrs = _class_body_items(cls_node)
    chosen: dict[str, tuple[int, int, ast.AST]] = {
        name: entry
        for name, entry in all_items.items()
        if name not in selected
        and isinstance(entry[2], (ast.FunctionDef, ast.AsyncFunctionDef))
        and _is_fixture_method(entry[2])
    }
    owners = {"self", "cls", cls_node.name}
    queue: list[ast.AST] = [*selected.values(), *(e[2] for e in chosen.values())]
    while queue:
        for sub in ast.walk(queue.pop()):
            ref: str | None = None
            if (
                isinstance(sub, ast.Attribute)
                and isinstance(sub.value, ast.Name)
                and sub.value.id in owners
            ):
                ref = sub.attr
            elif isinstance(sub, ast.Name) and sub.id in attrs:
                ref = sub.id
            if ref and ref in all_items and ref not in chosen and ref not in selected:
                chosen[ref] = all_items[ref]
                queue.append(all_items[ref][2])
    return dict(sorted(chosen.items(), key=lambda kv: kv[1][0]))


def _class_body_insert_line(cls_node: ast.ClassDef) -> int:
    if not cls_node.body:
        return cls_node.lineno
    first = cls_node.body[0]
    decs = getattr(first, "decorator_list", [])
    return min([first.lineno, *(d.lineno for d in decs)]) - 1


def _append_new_classes(
    head_nodes: dict[tuple[str | None, str], tuple[int, int, ast.AST]],
    pre_classes: dict[str, ast.ClassDef],
    head_classes: dict[str, ast.ClassDef],
    head_lines: list[str],
) -> tuple[list[str], list[ast.AST]]:
    by_cls: dict[str, list[tuple[str, str, ast.AST]]] = {}
    extra_nodes: list[ast.AST] = []
    for (cls_name, fn_name), (h_start, h_end, ast_node) in head_nodes.items():
        if cls_name is not None and cls_name not in pre_classes:
            by_cls.setdefault(cls_name, []).append(
                (fn_name, "".join(head_lines[h_start - 1 : h_end]), ast_node)
            )
    chunks: list[str] = []
    for cls_name, entries in by_cls.items():
        cls_node = head_classes[cls_name]
        _, _, decs = _class_dec_lines(cls_node, head_lines)
        needed = _class_needed_items(cls_node, {n: a for n, _, a in entries})
        setup_text = "".join(
            "".join(head_lines[s - 1 : e]) for s, e, _ in needed.values()
        )
        extra_nodes.extend(node for _, _, node in needed.values())
        hdr_end = _class_body_insert_line(cls_node)
        header = "".join(decs) + "".join(head_lines[cls_node.lineno - 1 : hdr_end])
        chunks.append(
            "\n" + header + setup_text + "".join(src for _, src, _ in entries)
        )
    return chunks, extra_nodes


def _class_decorator_edits(
    head_nodes: dict[tuple[str | None, str], tuple[int, int, ast.AST]],
    pre_classes: dict[str, ast.ClassDef],
    head_classes: dict[str, ast.ClassDef],
    pre_lines: list[str],
    head_lines: list[str],
) -> tuple[list[tuple[int, int, list[str]]], list[ast.AST]]:
    edits: list[tuple[int, int, list[str]]] = []
    extra_nodes: list[ast.AST] = []
    for cls_name in dict.fromkeys(k[0] for k in head_nodes if k[0] in head_classes):
        if cls_name is None:
            continue
        head_cls = head_classes[cls_name]
        extra_nodes.extend(head_cls.decorator_list)
        if cls_name not in pre_classes:
            continue
        pre_cls = pre_classes[cls_name]
        p_start, p_end, _ = _class_dec_lines(pre_cls, pre_lines)
        _, _, h_decs = _class_dec_lines(head_cls, head_lines)
        edits.append((p_start, p_end, h_decs))
        pre_items, _ = _class_body_items(pre_cls)
        selected = {
            fn: node for (c, fn), (_, _, node) in head_nodes.items() if c == cls_name
        }
        inserts: list[str] = []
        for name, (h_s, h_e, node) in _class_needed_items(head_cls, selected).items():
            extra_nodes.append(node)
            snippet = head_lines[h_s - 1 : h_e]
            if name in pre_items:
                ps, pe, _ = pre_items[name]
                edits.append((ps - 1, pe, snippet))
            else:
                inserts.extend(snippet)
        if inserts:
            at = _class_body_insert_line(pre_cls)
            edits.append((at, at, inserts))
    return edits, extra_nodes


def _module_fixtures(
    tree: ast.Module,
) -> dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef, bool]]:
    found: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef, bool]] = {}
    for stmt in tree.body:
        if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if stmt.end_lineno is None:
            continue
        start = min([stmt.lineno, *(d.lineno for d in stmt.decorator_list)])
        if stmt.name in PY_MOD_SETUP_NAMES:
            found[stmt.name] = (start, stmt.end_lineno, stmt, True)
        elif (meta := _fixture_meta(stmt)) is not None:
            found[meta[0]] = (start, stmt.end_lineno, stmt, meta[1])
    return found


_SpliceEdits = tuple[
    list[tuple[int, int, list[str]]],
    list[tuple[int, list[str]]],
    list[ast.AST],
    list[tuple[int, int]],
]


def _collect_named_edits(
    chosen: Mapping[str, tuple[int, int, ast.AST]],
    pre_map: Mapping[str, tuple[int, int]],
    head_lines: list[str],
) -> _SpliceEdits:
    edits: list[tuple[int, int, list[str]]] = []
    anchors: list[tuple[int, int]] = []
    new_items: list[tuple[int, list[str]]] = []
    extra: list[ast.AST] = []
    for name, (h_s, h_e, node) in sorted(chosen.items(), key=lambda kv: kv[1][0]):
        extra.append(node)
        snippet = head_lines[h_s - 1 : h_e]
        if name in pre_map:
            ps, pe = pre_map[name]
            edits.append((ps - 1, pe, snippet))
            anchors.append((ps - 1, h_s))
        else:
            new_items.append((h_s, snippet))
    return edits, new_items, extra, anchors


def _module_fixture_edits(
    pre_tree: ast.Module,
    head_tree: ast.Module,
    seed_nodes: list[ast.AST],
    head_lines: list[str],
) -> _SpliceEdits:
    head_fx = _module_fixtures(head_tree)
    if not head_fx:
        return [], [], [], []
    pre_fx = _module_fixtures(pre_tree)
    chosen: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef, bool]] = {
        name: entry for name, entry in head_fx.items() if entry[3]
    }
    queue: list[ast.AST] = [*seed_nodes, *(e[2] for e in chosen.values())]
    while queue:
        for param in _func_param_names(queue.pop()):
            if param in head_fx and param not in chosen:
                chosen[param] = head_fx[param]
                queue.append(head_fx[param][2])
    return _collect_named_edits(
        {name: (h_s, h_e, node) for name, (h_s, h_e, node, _) in chosen.items()},
        {name: (ps, pe) for name, (ps, pe, _, _) in pre_fx.items()},
        head_lines,
    )


def _top_assign_map(tree: ast.Module) -> dict[str, tuple[int, int, ast.stmt]]:
    return {
        name: (stmt.lineno, stmt.end_lineno, stmt)
        for stmt in tree.body
        if stmt.end_lineno is not None
        for name in _assign_target_names(stmt)
    }


def _transitive_prod_used(
    tree: ast.Module, test_names: set[str], candidate_funcs: set[str]
) -> set[str]:
    prod_body, _ = _strip_py_tests(tree.body, test_names)
    defs: list[tuple[ast.stmt, set[str]]] = []
    base_used = _exported_all_names(tree.body)
    for st in prod_body:
        if isinstance(st, (ast.Import, ast.ImportFrom)):
            continue
        if targets := _assign_target_names(st):
            defs.append((st, targets))
        elif (
            isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
            and st.name in candidate_funcs
        ):
            defs.append((st, {st.name}))
        else:
            base_used |= _stmt_names(st)
    return _closure_prod_used(defs, base_used)


def _top_funcs(
    tree: ast.Module,
) -> dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]]:
    found: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for st in tree.body:
        if (
            isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef))
            and st.end_lineno is not None
        ):
            start = min([st.lineno, *(d.lineno for d in st.decorator_list)])
            found[st.name] = (start, st.end_lineno, st)
    return found


def _eligible_module_helpers(
    pre_funcs: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]],
    head_funcs: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]],
    fix_funcs: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]],
    test_names: set[str],
) -> dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]]:
    eligible: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]] = {}
    for name, entry in head_funcs.items():
        if name in test_names or _is_module_fixture(entry[2]):
            continue
        if name not in pre_funcs or (
            name in fix_funcs
            and ast.dump(pre_funcs[name][2]) == ast.dump(fix_funcs[name][2])
            and ast.dump(pre_funcs[name][2]) != ast.dump(entry[2])
        ):
            eligible[name] = entry
    return eligible


def _module_dep_closure(
    seed_nodes: list[ast.AST],
    eligible_funcs: dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]],
    head_assigns: dict[str, tuple[int, int, ast.stmt]],
    prod_used: set[str],
) -> tuple[
    dict[str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]],
    dict[int, tuple[int, int, ast.stmt]],
]:
    chosen_funcs: dict[
        str, tuple[int, int, ast.FunctionDef | ast.AsyncFunctionDef]
    ] = {}
    chosen_assigns: dict[int, tuple[int, int, ast.stmt]] = {}
    queue: list[ast.AST] = list(seed_nodes)
    while queue:
        for name in _stmt_names(queue.pop()):
            if name in prod_used:
                continue
            if name in eligible_funcs and name not in chosen_funcs:
                chosen_funcs[name] = eligible_funcs[name]
                queue.append(eligible_funcs[name][2])
            if name in head_assigns:
                entry = head_assigns[name]
                if id(entry[2]) not in chosen_assigns:
                    chosen_assigns[id(entry[2])] = entry
                    queue.append(entry[2])
    return chosen_funcs, chosen_assigns


def _module_dep_edits(
    pre_tree: ast.Module,
    head_tree: ast.Module,
    fix_tree: ast.Module | None,
    seed_nodes: list[ast.AST],
    head_lines: list[str],
    test_names: set[str],
) -> _SpliceEdits:
    pre_funcs, head_funcs = _top_funcs(pre_tree), _top_funcs(head_tree)
    fix_funcs = _top_funcs(fix_tree) if fix_tree is not None else {}
    eligible_funcs = _eligible_module_helpers(
        pre_funcs, head_funcs, fix_funcs, test_names
    )
    head_assigns = _top_assign_map(head_tree)
    if not eligible_funcs and not head_assigns:
        return [], [], [], []
    cand_names = set(eligible_funcs)
    prod_used = _transitive_prod_used(
        head_tree, test_names, cand_names
    ) | _transitive_prod_used(pre_tree, test_names, cand_names)
    chosen_funcs, chosen_assigns = _module_dep_closure(
        seed_nodes, eligible_funcs, head_assigns, prod_used
    )
    pre_assigns = _top_assign_map(pre_tree)
    edits, new_items, extra, anchors = _collect_named_edits(
        chosen_funcs,
        {name: (ps, pe) for name, (ps, pe, _) in pre_funcs.items()},
        head_lines,
    )
    for h_s, h_e, stmt in sorted(chosen_assigns.values(), key=lambda e: e[0]):
        extra.append(stmt)
        snippet = head_lines[h_s - 1 : h_e]
        matched = next(
            (pre_assigns[n] for n in _assign_target_names(stmt) if n in pre_assigns),
            None,
        )
        if matched is not None:
            edits.append((matched[0] - 1, matched[1], snippet))
            anchors.append((matched[0] - 1, h_s))
        else:
            new_items.append((h_s, snippet))
    return edits, sorted(new_items, key=lambda item: item[0]), extra, anchors


def _place_new_deps(
    new_items: list[tuple[int, list[str]]],
    anchors: list[tuple[int, int]],
) -> tuple[list[tuple[int, int, list[str]]], list[str]]:
    by_pos: dict[int, list[str]] = {}
    tail: list[str] = []
    for h_s, snippet in sorted(new_items, key=lambda item: item[0]):
        lines = (
            [
                *snippet[:-1],
                snippet[-1] if snippet[-1].endswith("\n") else snippet[-1] + "\n",
            ]
            if snippet
            else []
        )
        after = [pre_s for pre_s, head_s in anchors if head_s > h_s]
        if after:
            by_pos.setdefault(min(after), []).extend(["\n", *lines])
        else:
            tail.append("\n" + "".join(lines))
    inserts = [(pos, pos, lines) for pos, lines in by_pos.items()]
    return inserts, tail


def _parse_optional_ast(source: str | None) -> ast.Module | None:
    if source is None:
        return None
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def splice_python_tests(
    pre_fix_source: str,
    head_source: str,
    nodes: set[str],
    *,
    fix_source: str | None = None,
) -> str | None:
    """Replace named tests in `pre_fix_source` with `head_source` bodies, class/module fixtures, helpers, test data, and missing imports."""
    wanted = {n.split("[", 1)[0] for n in nodes}
    pre_tree = _parse_optional_ast(pre_fix_source)
    head_tree = _parse_optional_ast(head_source)
    if pre_tree is None or head_tree is None:
        return None
    fix_tree = _parse_optional_ast(fix_source)
    head_nodes = _py_test_nodes(head_tree, wanted)
    if not head_nodes:
        return None
    pre_nodes = _py_test_nodes(pre_tree, wanted)
    pre_classes, head_classes = _py_classes(pre_tree), _py_classes(head_tree)
    pre_lines = pre_fix_source.splitlines(keepends=True)
    head_lines = head_source.splitlines(keepends=True)
    replacements: list[tuple[int, int, list[str]]] = []
    anchors: list[tuple[int, int]] = []
    appends: list[str] = []
    for key, (h_start, h_end, _ast_node) in head_nodes.items():
        snippet = head_lines[h_start - 1 : h_end]
        if key in pre_nodes:
            p_start, p_end, _ = pre_nodes[key]
            replacements.append((p_start - 1, p_end, snippet))
            if key[0] is None:
                anchors.append((p_start - 1, h_start))
            elif key[0] in pre_classes and key[0] in head_classes:
                anchors.append(
                    (
                        _class_dec_lines(pre_classes[key[0]], pre_lines)[0],
                        _class_dec_lines(head_classes[key[0]], head_lines)[0] + 1,
                    )
                )
        elif key[0] is None:
            appends.append("\n" + "".join(snippet))
    cls_edits, cls_extra = _class_decorator_edits(
        head_nodes, pre_classes, head_classes, pre_lines, head_lines
    )
    replacements.extend(cls_edits)
    new_chunks, new_extra = _append_new_classes(
        head_nodes, pre_classes, head_classes, head_lines
    )
    appends.extend(new_chunks)
    seed = [*(e[2] for e in head_nodes.values()), *cls_extra, *new_extra]
    fx_edits, fx_new, fx_extra, fx_anchors = _module_fixture_edits(
        pre_tree, head_tree, seed, head_lines
    )
    dep_edits, new_items, dep_extra, dep_anchors = _module_dep_edits(
        pre_tree, head_tree, fix_tree, [*seed, *fx_extra], head_lines, wanted
    )
    replacements.extend(fx_edits)
    replacements.extend(dep_edits)
    dep_inserts, dep_tail = _place_new_deps(
        [*fx_new, *new_items], [*anchors, *fx_anchors, *dep_anchors]
    )
    replacements.extend(dep_inserts)
    appends = [*dep_tail, *appends]
    for start, end, snippet in sorted(
        replacements, key=lambda x: (x[0], x[1]), reverse=True
    ):
        pre_lines[start:end] = snippet
    imports = _missing_test_imports(pre_tree, head_tree, [*seed, *fx_extra, *dep_extra])
    insert_at = max(
        (
            i + 1
            for i, ln in enumerate(pre_lines)
            if ln.startswith("from __future__ import ")
        ),
        default=0,
    )
    if imports:
        pre_lines[insert_at:insert_at] = imports
    return "".join(pre_lines) + "".join(appends)
