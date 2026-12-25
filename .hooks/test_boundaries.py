"""Test-source inspection shared by plan_order_full and regression_red: grouped JS/Dart titles, loop-scoped template matching, and inline Rust/Python boundaries."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from py_test_boundaries import has_py_test, same_py_non_test, same_py_test
from requirement_registry import RUST_TEST_ATTR

if TYPE_CHECKING:
    from plan_order import Branch

RUST_CFG_TEST = re.compile(r"#\s*\[\s*cfg\s*\(\s*test\s*\)\s*\]")
RUST_OUTER_ATTR = re.compile(r"^\s*#\s*\[")
RUST_NOISE = re.compile(r'"(?:\\.|[^"\\])*"|//.*$')
INTERP_PART = re.compile(r"\$\{[^}\n]*\}")
JS_GROUPS = ("describe",)
DART_GROUPS = ("group",)
TEMPLATE_SUFFIXES = frozenset(
    {".dart", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"}
)
REGEX_PREV_CHARS = frozenset("([=,;:!?&|+-*~%^<>{}\n")
REGEX_PREV_WORDS = frozenset(
    {"return", "case", "throw", "typeof", "void", "delete", "in", "of", "new"}
    | {"await", "yield", "else", "do"}
)
_MOD = r"(?:\.(?:only|each|concurrent|serial|failing|if|skipIf))*"
_MOD_JS = r"(?:\.(?:only|skip|todo|each|concurrent|serial|failing|if|skipIf))*"
SKIP_MOD = re.compile(r"\.(?:skip|todo)(?:\.|$)")
_ARG_MODS = (".each", ".if", ".skipIf")
_SKIP = (
    r"//[^\n]*|/\*[\s\S]*?\*/|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"
)
TITLE_TOKENS: dict[tuple[str, ...], re.Pattern[str]] = {
    JS_GROUPS: re.compile(
        rf"(?:{_SKIP})|([{{}}])|(?<![\w.$])(describe|test|it)({_MOD_JS})\b"
    ),
    DART_GROUPS: re.compile(
        rf"(?:{_SKIP})|([{{}}])|(?<![\w.$])(group|test|testWidgets)({_MOD})\b"
    ),
}
FOR_LOOP_EXPR = re.compile(
    r"\bfor\s*\(\s*(?:(?:const|let|var|final)\s+)?([^()]*?)\s+\b(?:of|in)\s+([^);]+)\)"
)
FOREACH_EXPR = re.compile(
    r"(\[[^\]]*\]|[A-Za-z_$][\w$.]*)\s*\.\s*forEach\s*\(\s*(?:async\s+)?(?:\(([^)]*)\)|([A-Za-z_$][\w$]*))"
)
DESTRUCT_OBJ = re.compile(r"\{([^}]+)\}")
DESTRUCT_ARR = re.compile(r"\[([^\]]+)\]")
IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
ASI_CONT = ("=", ",", "+", "?", ":", "(", "[", "{", "&&", "||", "??")


def _scan_regex_end(text: str, start: int) -> int | None:
    i, n, in_class = start + 1, len(text), False
    while i < n:
        ch = text[i]
        if ch == "\n":
            return None
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            return i + 1
        i += 1
    return None


def _scan_quoted_end(text: str, start: int, quote: str) -> int:
    i, n = start + 1, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        i += 1
    return n


def _regex_allowed(text: str, pos: int) -> bool:
    j = pos - 1
    while j >= 0 and text[j] in " \t\r":
        j -= 1
    if j < 0 or text[j] in REGEX_PREV_CHARS:
        return True
    if text[j].isalnum() or text[j] in "_$":
        start = j
        while start > 0 and (text[start - 1].isalnum() or text[start - 1] in "_$"):
            start -= 1
        return text[start : j + 1] in REGEX_PREV_WORDS
    return False


def _mask_js_regex(text: str) -> str:
    """Replace JS/TS regex literals with spaces so braces inside `/\\}/` do not skew group depth."""
    if "/" not in text:
        return text
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in "\"'`":
            end = _scan_quoted_end(text, i, ch)
            out.append(text[i:end])
            i = end
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            end = text.find("\n", i)
            end = n if end < 0 else end
            out.append(text[i:end])
            i = end
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out.append(text[i:end])
            i = end
        elif ch == "/" and _regex_allowed(text, i):
            end = _scan_regex_end(text, i)
            if end is not None:
                out.append(" " * (end - i))
                i = end
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n:
        if text[pos] in " \t\r\n":
            pos += 1
        elif text.startswith("//", pos):
            nl = text.find("\n", pos + 2)
            pos = n if nl < 0 else nl + 1
        elif text.startswith("/*", pos):
            end = text.find("*/", pos + 2)
            pos = n if end < 0 else end + 2
        else:
            break
    return pos


def _skip_call_arg(text: str, pos: int) -> int | None:
    i, n = _skip_ws(text, pos), len(text)
    if i >= n:
        return None
    if text[i] == "`":
        return _scan_quoted_end(text, i, "`")
    if text[i] != "(":
        return None
    depth = 0
    while i < n:
        ch = text[i]
        if ch in "\"'`":
            i = _scan_quoted_end(text, i, ch)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def _read_call_title(text: str, pos: int) -> tuple[str, bool, int, int] | None:
    i, n = _skip_ws(text, pos), len(text)
    if i >= n or text[i] != "(":
        return None
    i = _skip_ws(text, i + 1)
    if i >= n or text[i] not in "\"'`":
        return None
    quote = text[i]
    end = _scan_quoted_end(text, i, quote)
    if end <= i + 2 or text[end - 1] != quote or "\n" in text[i + 1 : end - 1]:
        return None
    return text[i + 1 : end - 1], quote == "`", i, end


def _parse_decl_title(
    text: str, scanned: str, pos: int, mods: str
) -> tuple[str, bool, int, int, str | None] | None:
    table_arg: str | None = None
    parsed = _read_call_title(scanned, pos)
    if (
        parsed is None
        and any(m in mods for m in _ARG_MODS)
        and (after := _skip_call_arg(scanned, pos)) is not None
    ):
        table_arg = text[pos:after] if ".each" in mods else None
        parsed = _read_call_title(scanned, after)
    return (*parsed, table_arg) if parsed is not None else None


def _pop_closed_groups(
    stack: list[tuple[int, str]], depth: int, skip_depth: int | None
) -> int | None:
    while stack and depth <= stack[-1][0]:
        stack.pop()
    return None if (skip_depth is not None and depth <= skip_depth) else skip_depth


def _push_group(
    stack: list[tuple[int, str]],
    depth: int,
    title: str,
    is_skipped: bool,
    skip_depth: int | None,
    scanned: str,
    t_end: int,
) -> int | None:
    nxt = _skip_ws(scanned, t_end)
    if nxt < len(scanned) and scanned[nxt] == ")":
        return skip_depth
    stack.append((depth, title))
    return depth if (is_skipped and skip_depth is None) else skip_depth


def _extract_declarations(
    text: str, group_calls: tuple[str, ...], *, todo_only: bool = False
) -> list[tuple[tuple[str, ...], str, bool, tuple[int, int], str | None]]:
    scanned = text if group_calls == DART_GROUPS else _mask_js_regex(text)
    stack: list[tuple[int, str]] = []
    found: list[tuple[tuple[str, ...], str, bool, tuple[int, int], str | None]] = []
    depth = 0
    skip_depth: int | None = None
    for match in TITLE_TOKENS[group_calls].finditer(scanned):
        brace, call, mods = match.group(1), match.group(2), match.group(3) or ""
        if brace == "{":
            depth += 1
            continue
        if brace == "}":
            depth = max(0, depth - 1)
            skip_depth = _pop_closed_groups(stack, depth, skip_depth)
            continue
        if not call:
            continue
        parsed = _parse_decl_title(text, scanned, match.end(), mods)
        if parsed is None:
            continue
        title, is_backtick, t_start, t_end, table_arg = parsed
        is_skipped = group_calls == JS_GROUPS and bool(SKIP_MOD.search(mods))
        if call in group_calls:
            skip_depth = _push_group(
                stack, depth, title, is_skipped, skip_depth, scanned, t_end
            )
        elif (is_skipped or skip_depth is not None) == todo_only:
            found.append(
                (
                    tuple(t for _, t in stack),
                    title,
                    is_backtick,
                    (t_start, t_end),
                    table_arg,
                )
            )
    return found


def _parts_match(parts: list[str], target: str) -> list[str] | None:
    if not target.startswith(parts[0]) or not target.endswith(parts[-1]):
        return None
    pos = len(parts[0])
    limit = len(target) - len(parts[-1])
    if pos > limit:
        return None
    caps: list[str] = []
    for middle in parts[1:-1]:
        found = target.find(middle, pos, limit)
        if found < 0:
            return None
        caps.append(target[pos:found])
        pos = found + len(middle)
    caps.append(target[pos:limit])
    return caps


def _resolve_var_init(prefix: str, var_name: str) -> str | None:
    pat = re.compile(
        rf"\b(?:const|let|var|final)\s+{re.escape(var_name)}\b[^=;\n]*=\s*"
    )
    matches = list(pat.finditer(prefix))
    if not matches:
        return None
    start = matches[-1].end()
    i, n, depth = start, len(prefix), 0
    while i < n:
        ch = prefix[i]
        if ch in "\"'`":
            i = _scan_quoted_end(prefix, i, ch)
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == ";" and depth == 0:
            return prefix[start:i]
        elif ch == "\n" and depth == 0:
            so_far = prefix[start:i].rstrip()
            if so_far and not so_far.endswith(ASI_CONT):
                return prefix[start:i]
        i += 1
    return prefix[start:]


def _parse_destruct_map(binding: str) -> tuple[dict[str, str], dict[str, int]]:
    obj_map: dict[str, str] = {}
    arr_map: dict[str, int] = {}
    if match := DESTRUCT_OBJ.search(binding):
        for raw in match.group(1).split(","):
            part = raw.strip().lstrip(".")
            if not part:
                continue
            if ":" in part:
                prop, local = part.split(":", 1)
                prop_name = prop.strip().strip("'\"")
                local_name = local.strip().split("=", 1)[0].strip()
            else:
                prop_name = local_name = part.split("=", 1)[0].strip()
            if IDENT_RE.match(local_name) and prop_name:
                obj_map[local_name] = prop_name
    elif amatch := DESTRUCT_ARR.search(binding):
        for idx, raw in enumerate(amatch.group(1).split(",")):
            local_name = raw.strip().lstrip(".").split("=", 1)[0].strip()
            if IDENT_RE.match(local_name):
                arr_map[local_name] = idx
    return obj_map, arr_map


def _enclosing_loop(
    prefix: str,
) -> tuple[str, dict[str, str], dict[str, int], str | None] | None:
    candidates: list[tuple[int, str, str]] = []
    for match in FOR_LOOP_EXPR.finditer(prefix):
        tail = prefix[match.end() :]
        balance = tail.count("{") - tail.count("}")
        if balance >= 0 and not (balance == 0 and "}" in tail):
            candidates.append((match.start(), match.group(2).strip(), match.group(1)))
    for match in FOREACH_EXPR.finditer(prefix):
        tail = prefix[match.end() :]
        balance = tail.count("{") - tail.count("}")
        if balance >= 0 and not (balance == 0 and "}" in tail):
            binding = match.group(2) or match.group(3) or ""
            candidates.append((match.start(), match.group(1).strip(), binding))
    if not candidates:
        return None
    _, expr, binding = max(candidates, key=lambda item: item[0])
    obj_map, arr_map = _parse_destruct_map(binding)
    b_clean = binding.strip()
    loop_var = b_clean if IDENT_RE.match(b_clean) else None
    return expr, obj_map, arr_map, loop_var


def _template_scope(
    text: str, span: tuple[int, int], table_arg: str | None
) -> tuple[str | None, dict[str, str], dict[str, int], str | None]:
    prefix = text[: span[0]]
    obj_map: dict[str, str] = {}
    arr_map: dict[str, int] = {}
    loop_var: str | None = None
    if table_arg:
        expr = table_arg.strip()
        after = text[span[1] : span[1] + 120]
        if cb := re.search(r",\s*(?:async\s+)?\(([^)]*)\)\s*=>", after):
            obj_map, arr_map = _parse_destruct_map(cb.group(1))
    else:
        loop = _enclosing_loop(prefix)
        if loop is None:
            return None, {}, {}, None
        expr, obj_map, arr_map, loop_var = loop
    inner = expr
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1].strip()
    if IDENT_RE.match(inner):
        return _resolve_var_init(prefix, inner), obj_map, arr_map, loop_var
    return inner, obj_map, arr_map, loop_var


INTERP_EXPR = re.compile(r"\$\{([^}]+)\}")
PROP_ACCESS = re.compile(
    r"""(?:\.([A-Za-z_$][\w$]*)|\[['"]([A-Za-z_$][\w$]*)['"]\])$"""
)
PRIMITIVE_LIT = re.compile(r"^(?:-?\d+(?:\.\d+)?|true|false|null|undefined)$")
DART_CONST_PREFIX = re.compile(r"^(?:const\s+)?(?:<[^>\n]+>\s*)?")
TS_AS_CONST = re.compile(r"\s+as\s+const\s*$")


def _skip_comment(text: str, pos: int) -> int | None:
    n = len(text)
    if text[pos] == "/" and pos + 1 < n:
        if text[pos + 1] == "/":
            end = text.find("\n", pos + 2)
            return n if end < 0 else end + 1
        if text[pos + 1] == "*":
            end = text.find("*/", pos + 2)
            return n if end < 0 else end + 2
    return None


def _clean_expr(expr: str) -> str:
    text = TS_AS_CONST.sub("", expr.strip()).strip()
    text = DART_CONST_PREFIX.sub("", text, count=1).strip()
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        inner = text[1:-1].strip()
        if not inner:
            break
        text = inner
    return text


def _unescape_quoted(inner: str) -> str:
    return re.sub(
        r"\\([\\'\"`ntr])",
        lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m.group(1), m.group(1)),
        inner,
    )


def _parse_literal_value(expr: str, prefix: str | None = None) -> str | None:
    text = _clean_expr(expr).rstrip("!").strip()
    if not text:
        return None
    if text[0] in "\"'`":
        end = _scan_quoted_end(text, 0, text[0])
        if end != len(text) or text[-1] != text[0]:
            return None
        inner = text[1:-1]
        if text[0] == "`" and "${" in inner:
            return None
        return _unescape_quoted(inner)
    if PRIMITIVE_LIT.match(text):
        return text
    if prefix is not None and IDENT_RE.match(text):
        init = _resolve_var_init(prefix, text)
        return _parse_literal_value(init) if init is not None else None
    return None


def _split_top_level(inner: str) -> list[str]:
    parts: list[str] = []
    i, n, depth, start = 0, len(inner), 0, 0
    while i < n:
        ch = inner[i]
        if ch in "\"'`":
            i = _scan_quoted_end(inner, i, ch)
            continue
        if (after := _skip_comment(inner, i)) is not None:
            i = after
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            if item := inner[start:i].strip():
                parts.append(item)
            start = i + 1
        i += 1
    if tail := inner[start:].strip():
        parts.append(tail)
    return parts


def _matching_close(text: str, open_ch: str, close_ch: str) -> bool:
    if not text.startswith(open_ch) or not text.endswith(close_ch):
        return False
    i, n, depth = 0, len(text), 0
    while i < n:
        ch = text[i]
        if ch in "\"'`":
            i = _scan_quoted_end(text, i, ch)
            continue
        if (after := _skip_comment(text, i)) is not None:
            i = after
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i == n - 1
        i += 1
    return False


def _array_elements(scope: str) -> list[str] | None:
    text = _clean_expr(scope)
    if not _matching_close(text, "[", "]"):
        return None
    return _split_top_level(text[1:-1])


def _find_top_colon(entry: str) -> int:
    i, n, depth = 0, len(entry), 0
    while i < n:
        ch = entry[i]
        if ch in "\"'`":
            i = _scan_quoted_end(entry, i, ch)
            continue
        if (after := _skip_comment(entry, i)) is not None:
            i = after
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == ":" and depth == 0:
            return i
        i += 1
    return -1


def _object_fields(block: str) -> dict[str, str] | None:
    text = _clean_expr(block)
    if not _matching_close(text, "{", "}"):
        return None
    fields: dict[str, str] = {}
    for entry in _split_top_level(text[1:-1]):
        if entry.startswith("..."):
            continue
        colon = _find_top_colon(entry)
        if colon < 0:
            if IDENT_RE.match(entry):
                fields[entry] = entry
            continue
        raw_key = entry[:colon].strip()
        key = (
            _parse_literal_value(raw_key)
            if raw_key and raw_key[0] in "\"'`"
            else (raw_key if IDENT_RE.match(raw_key) else None)
        )
        if key is not None:
            fields[key] = entry[colon + 1 :].strip()
    return fields


def _obj_prop_matches(
    block: str, prop: str, cap: str, prefix: str | None = None
) -> bool:
    fields = _object_fields(block)
    if fields is None or prop not in fields:
        return False
    return _parse_literal_value(fields[prop], prefix) == cap


def _prop_pairs_present(
    scope: str, prop_pairs: list[tuple[str, str]], prefix: str | None = None
) -> bool:
    items = _array_elements(scope)
    blocks = items if items is not None else [scope]
    return any(
        all(_obj_prop_matches(blk, prop, cap, prefix) for prop, cap in prop_pairs)
        for blk in blocks
    )


def _plain_cap_in_scope(scope: str, cap: str, prefix: str | None = None) -> bool:
    items = _array_elements(scope)
    if items is not None:
        return any(_parse_literal_value(item, prefix) == cap for item in items)
    return _parse_literal_value(scope, prefix) == cap


def _arr_pairs_present(
    scope: str, arr_pairs: list[tuple[int, str]], prefix: str | None = None
) -> bool:
    rows = _array_elements(scope)
    if not rows:
        return False
    for row in rows:
        cols = _array_elements(row)
        if cols is not None and all(
            idx < len(cols) and _parse_literal_value(cols[idx], prefix) == cap
            for idx, cap in arr_pairs
        ):
            return True
    return False


def _standalone_cap_matches(prefix: str, expr: str, cap: str) -> bool:
    name = expr.strip()
    if m := PROP_ACCESS.search(name):
        base = name[: m.start()].strip()
        if not IDENT_RE.match(base):
            return False
        init = _resolve_var_init(prefix, base)
        return init is not None and _obj_prop_matches(
            init, m.group(1) or m.group(2), cap, prefix
        )
    if not IDENT_RE.match(name):
        return False
    init = _resolve_var_init(prefix, name)
    return init is not None and _parse_literal_value(init, prefix) == cap


def _classify_loop_cap(
    prefix: str,
    clean: str,
    cap: str,
    destr: dict[str, str],
    arr_destr: dict[str, int],
    loop_var: str | None,
) -> tuple[str, object] | None:
    if (m := PROP_ACCESS.search(clean)) is not None:
        base = clean[: m.start()].strip()
        if (
            loop_var is not None
            and base != loop_var
            and IDENT_RE.match(base)
            and _resolve_var_init(prefix, base) is not None
        ):
            return ("ok", None) if _standalone_cap_matches(prefix, clean, cap) else None
        return ("prop", (m.group(1) or m.group(2), cap))
    if clean in destr:
        return ("prop", (destr[clean], cap))
    if clean in arr_destr:
        return ("arr", (arr_destr[clean], cap))
    if (
        clean != loop_var
        and IDENT_RE.match(clean)
        and _resolve_var_init(prefix, clean) is not None
    ):
        return ("ok", None) if _standalone_cap_matches(prefix, clean, cap) else None
    return ("plain", cap)


def _caps_present(
    text: str,
    span: tuple[int, int],
    table_arg: str | None,
    exprs: list[str],
    caps: list[str],
) -> bool:
    prefix = text[: span[0]]
    scope, destr, arr_destr, loop_var = _template_scope(text, span, table_arg)
    if scope is None:
        return (
            False
            if table_arg
            else all(
                _standalone_cap_matches(prefix, e, c)
                for e, c in zip(exprs, caps, strict=False)
                if c
            )
        )
    prop_pairs: list[tuple[str, str]] = []
    arr_pairs: list[tuple[int, str]] = []
    plain_caps: list[str] = []
    for expr, cap in zip(exprs, caps, strict=False):
        if not cap:
            continue
        res = _classify_loop_cap(prefix, expr.strip(), cap, destr, arr_destr, loop_var)
        if res is None:
            return False
        kind, payload = res
        if kind == "prop" and isinstance(payload, tuple):
            prop_pairs.append(payload)
        elif kind == "arr" and isinstance(payload, tuple):
            arr_pairs.append(payload)
        elif kind == "plain" and isinstance(payload, str):
            plain_caps.append(payload)
    if prop_pairs and not _prop_pairs_present(scope, prop_pairs, prefix):
        return False
    if arr_pairs and not _arr_pairs_present(scope, arr_pairs, prefix):
        return False
    return all(_plain_cap_in_scope(scope, cap, prefix) for cap in plain_caps)


def _title_matches(
    text: str,
    raw_title: str,
    span: tuple[int, int],
    table_arg: str | None,
    wanted: str,
    *,
    allow_template: bool,
    require_caps: bool = True,
) -> bool:
    if raw_title == wanted:
        return True
    if allow_template and "${" in raw_title:
        parts = INTERP_PART.split(raw_title)
        if len(parts) > 1 and "".join(parts).strip():
            caps = _parts_match(parts, wanted)
            if caps is not None:
                if not require_caps:
                    return True
                exprs = INTERP_EXPR.findall(raw_title)
                if _caps_present(text, span, table_arg, exprs, caps):
                    return True
    return False


def grouped_name(name: str) -> tuple[tuple[str, ...], str] | None:
    if " > " not in name and " › " not in name:
        return None
    parts = tuple(p.strip() for p in name.replace(" › ", " > ").split(" > "))
    return parts[:-1], parts[-1]


def ends_with_groups(groups: tuple[str, ...], need_groups: tuple[str, ...]) -> bool:
    return (
        len(groups) >= len(need_groups) and groups[-len(need_groups) :] == need_groups
    )


def match_test_title(
    text: str, name: str, *, is_dart: bool, require_caps: bool = True
) -> str | None:
    """Resolve `name` (exact literal, grouped `a > b`, or loop-scoped template) to the full runner title declared in `text`."""
    decls = _extract_declarations(text, DART_GROUPS if is_dart else JS_GROUPS)
    for groups, title, _, _, _ in decls:
        if title == name:
            return " ".join([*groups, name])
    if grouped := grouped_name(name):
        need_groups, leaf = grouped
        for groups, title, is_bt, span, table_arg in decls:
            if ends_with_groups(groups, need_groups) and _title_matches(
                text,
                title,
                span,
                table_arg,
                leaf,
                allow_template=is_dart or is_bt,
                require_caps=require_caps,
            ):
                return " ".join([*groups, leaf])
        return None
    for groups, title, is_bt, span, table_arg in decls:
        if _title_matches(
            text,
            title,
            span,
            table_arg,
            name,
            allow_template=is_dart or is_bt,
            require_caps=require_caps,
        ):
            return " ".join([*groups, name])
    return None


def _string_step(text: str, pos: int, waits: list[str], is_dart: bool) -> int | None:
    mark = waits[-1]
    if text.startswith(mark, pos):
        waits.pop()
        return pos + len(mark)
    if text.startswith("${", pos) and (is_dart or mark == "`"):
        waits.append("}")
        return pos + 2
    if text[pos] == "\n" and mark in ("'", '"'):
        return None
    return pos + (2 if text[pos] == "\\" else 1)


def _string_start(text: str, pos: int, waits: list[str], is_dart: bool) -> int | None:
    char = text[pos]
    mark = char * 3 if is_dart and text.startswith(char * 3, pos) else char
    start = pos + len(mark)
    if not (is_dart and re.search(r"(?<!\w)r$", text[max(0, pos - 2) : pos])):
        waits.append(mark)
        return start
    end = text.find(mark, start)
    if end < 0 or (len(mark) == 1 and "\n" in text[start:end]):
        return None
    return end + len(mark)


def _code_step(text: str, pos: int, waits: list[str], is_dart: bool) -> int | None:
    char = text[pos]
    if text.startswith(("//", "/*"), pos):
        return _skip_ws(text, pos)
    if char in "\"'`":
        return _string_start(text, pos, waits, is_dart)
    if closer := {"(": ")", "[": "]", "{": "}"}.get(char):
        waits.append(closer)
    elif char in ")]}" and char != waits.pop():
        return None
    return pos + 1


def _call_end(text: str, pos: int | None, *, is_dart: bool) -> int | None:
    """The end of the JS/TS or Dart call whose arguments go on at `pos`; None when a bracket, string or comment in it does not close."""
    waits = [")"]
    while waits and pos is not None and pos < len(text):
        step = _string_step if waits[-1][0] in "\"'`" else _code_step
        pos = step(text, pos, waits, is_dart)
    return None if waits else pos


def _title_test_lines(text: str, name: str, *, is_dart: bool) -> list[str]:
    """The lines of the call that is the one JS/TS or Dart test titled `name`, from its first word to its closing parenthesis, as they are when a string can span lines; empty when not exactly one has that title, its end is not found or code follows it."""
    calls = DART_GROUPS if is_dart else JS_GROUPS
    groups, leaf = grouped_name(name) or ((), name)
    spans = [
        span
        for held, title, _, span, _ in _extract_declarations(text, calls)
        if title == name
        or (groups and title == leaf and ends_with_groups(held, groups))
    ]
    if len(spans) != 1:
        return []
    title_at, title_end = spans[0]
    scanned = text if is_dart else _mask_js_regex(text)
    end = _call_end(scanned, title_end, is_dart=is_dart)
    for token in TITLE_TOKENS[calls].finditer(scanned, 0, title_at):
        if end is None or not token.group(2):
            continue
        parsed = _parse_decl_title(text, scanned, token.end(), token.group(3) or "")
        if parsed is not None and parsed[2] == title_at:
            call = text[token.start() : end]
            if scanned[end:].lstrip(" \t")[:1] not in tuple("\r\n;,)}/") + ("",):
                return []
            if any(mark in call for mark in ("`", "'''", '"""')):
                return call.splitlines()
            return [line.strip() for line in call.splitlines() if line.strip()]
    return []


def holds_test(path: str, text: str | None, node: str) -> bool:
    """Whether a text holds the test of this full title or node, in a language whose test bodies are read."""
    if path.endswith(".py"):
        from py_test_boundaries import binds_py_test

        return binds_py_test(text or "", node)
    is_dart = path.lower().endswith(".dart")
    return match_test_title(text or "", node, is_dart=is_dart) is not None


def same_test(path: str, before: str, after: str, node: str) -> bool:
    """Whether both texts hold the test `node` with the same body; False in a language whose test bodies are not read."""
    if path.endswith(".py"):
        return same_py_test(before, after, node)
    if (suffix := PurePosixPath(path).suffix.lower()) not in TEMPLATE_SUFFIXES:
        return False
    is_dart = suffix == ".dart"
    lines = _title_test_lines(before, node, is_dart=is_dart)
    return bool(lines) and lines == _title_test_lines(after, node, is_dart=is_dart)


def _strip_rust_tests(source: str) -> str:
    kept: list[str] = []
    pending: list[str] = []
    in_test, saw_brace, depth = False, False, 0
    for line in source.splitlines():
        clean = RUST_NOISE.sub("", line)
        if not in_test:
            if RUST_CFG_TEST.search(clean) or RUST_TEST_ATTR.match(clean):
                pending.clear()
                in_test, saw_brace, depth = True, False, 0
            elif RUST_OUTER_ATTR.match(clean) or (
                pending and (not clean.strip() or clean.strip().startswith("///"))
            ):
                pending.append(line)
                continue
            else:
                kept.extend(pending)
                pending.clear()
                kept.append(line)
                continue
        if "{" in clean:
            saw_brace = True
        depth += clean.count("{") - clean.count("}")
        if (saw_brace and depth <= 0) or (
            not saw_brace and clean.rstrip().endswith(";")
        ):
            in_test = False
    kept.extend(pending)
    return "\n".join(kept).strip()


def same_non_test_code(path: str, before: str, after: str, names: set[str]) -> bool:
    """True when `before` and `after` hold identical non-test code in an inline-test file."""
    if path.endswith(".rs"):
        return _strip_rust_tests(before) == _strip_rust_tests(after)
    if not names:
        return False
    if path.endswith(".py"):
        return same_py_non_test(before, after, names)
    return False


def _first_blob_match(
    branch: Branch,
    path: str,
    matches: Callable[[str], bool],
) -> int | None:
    import plan_order

    for index, commit in enumerate(branch.commits):
        touch = commit.files.get(path)
        if touch is None or not any(line[:1] == "+" for line in touch.patch):
            continue
        after = plan_order._held(branch.root, commit.sha, path) or ""
        if not matches(after):
            continue
        before = plan_order._held(branch.root, f"{commit.sha}^", path) or ""
        if not matches(before):
            return index
    return None


def _mask_todo_decls(text: str) -> str:
    spans = [
        span
        for _, _, _, span, _ in _extract_declarations(text, JS_GROUPS, todo_only=True)
    ]
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


def has_todo_placeholder(text: str, name: str) -> bool:
    """True when `text` only declares `name` as a JS/TS `test.todo`/`it.todo` placeholder with no runnable test."""
    if match_test_title(text, name, is_dart=False) is not None:
        return False
    decls = _extract_declarations(text, JS_GROUPS, todo_only=True)
    if grouped := grouped_name(name):
        need_groups, leaf = grouped
        return any(
            title == leaf and ends_with_groups(groups, need_groups)
            for groups, title, _, _, _ in decls
        )
    return any(title == name for _, title, _, _, _ in decls)


def first_test_commit(
    branch: Branch, path: str, name: str, raw_node: str = ""
) -> int | None:
    """First branch commit introducing `path::name` (AST Python defs/nodes, exact JS/Dart titles, grouped chains, and loop-scoped templates)."""
    import plan_order

    if path.endswith(".py"):
        found = _first_blob_match(
            branch, path, lambda s: has_py_test(s, raw_node or name)
        )
        if found is None and raw_node in ("", name):
            declares = re.compile(rf"^[+-]\s*(?:async\s+)?def\s+{re.escape(name)}\s*\(")
            return plan_order.first(
                branch.commits,
                path,
                lambda touch: (
                    {line[0] for line in touch.patch if declares.match(line)} == {"+"}
                ),
            )
        return found
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in TEMPLATE_SUFFIXES:
        is_dart = suffix == ".dart"
        found = _first_blob_match(
            branch,
            path,
            lambda s: match_test_title(s, name, is_dart=is_dart) is not None,
        )
        if found is not None:
            return found
        pat = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)")
        return _first_blob_match(
            branch,
            path,
            lambda s: bool(pat.search(s if is_dart else _mask_todo_decls(s))),
        )
    return plan_order.first(branch.commits, path, plan_order._test_line(name))


def test_only_commit(root: Path, sha: str, path: str, names: set[str]) -> bool:
    """True when `sha` changes only inline test code in `path` (Rust `#[cfg(test)]`/`#[test]` or Python named tests and fixtures)."""
    if not names and not path.endswith(".rs"):
        return False
    import plan_order

    before = plan_order._held(root, f"{sha}^", path) or ""
    after = plan_order._held(root, sha, path) or ""
    return same_non_test_code(path, before, after, names)
