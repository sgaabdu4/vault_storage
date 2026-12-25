"""Detect Dart patches whose only non-comment changes are import/export path rewrites."""

import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

_TOKEN_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*|==|\S")
_BODY_TOKEN_RE = re.compile(
    r"[A-Za-z0-9_$]+|>>>=|<<=|>>=|~/=|\.\.\.\?|\.\.\.|\?\?=|\?\?|\?\.|==|!=|<=|>=|&&|\|\||\+\+|--|=>|~/|[+\-*/%&|^]=|<<|>>|>>>|\S"
)
_PKG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


_BRACKETS = {"(": ")", "<": ">"}
_DIFF_HEADERS = (
    "diff ",
    "index ",
    "--- ",
    "+++ ",
    "old mode ",
    "new mode ",
    "similarity ",
    "rename ",
)

_Token = tuple[str, str, int]
_CondKey = tuple[str, str | None]
_Combinator = tuple[str, tuple[str, ...]]
_LibraryPrefix = tuple[tuple[tuple[str, ...], ...], str]
_Packages = Mapping[str, str | None]
_Owner = tuple[str, tuple[str, ...]]
_DirectiveShape = tuple[
    str,
    tuple[tuple[str, ...], ...],
    bool,
    str,
    tuple[_Combinator, ...],
    tuple[_CondKey, ...],
]
_DirectiveKey = tuple[_DirectiveShape, tuple[str, ...]]


@dataclass(frozen=True)
class DartPending:
    file_path: str
    pubspecs: tuple[str, ...]
    base_dirs: tuple[str, ...]
    raw_removed: tuple["_Directive", ...]
    raw_added: tuple["_Directive", ...]
    potential_swap: bool
    old_text: str
    new_text: str
    old_spans: tuple[tuple[bool, int, int], ...]
    new_spans: tuple[tuple[bool, int, int], ...]


@dataclass(frozen=True)
class _Directive:
    kind: str
    metadata: tuple[tuple[str, ...], ...]
    uris: tuple[str, ...]
    conds: tuple[_CondKey, ...]
    deferred: bool
    prefix: str
    combinators: tuple[_Combinator, ...]

    def shape(self) -> _DirectiveShape:
        return (
            self.kind,
            self.metadata,
            self.deferred,
            self.prefix,
            self.combinators,
            self.conds,
        )

    def key(self) -> _DirectiveKey:
        return (self.shape(), tuple(_canonical_uri_key(uri) for uri in self.uris))


def _decode_string(raw: str) -> str | None:
    is_raw = raw.startswith(("r'", 'r"'))
    body = raw[1:] if is_raw else raw
    if body.startswith(("'''", '"""')) or len(body) < 2:
        return None
    quote = body[0]
    if quote not in {"'", '"'} or body[-1] != quote:
        return None
    inner = body[1:-1]
    if "\n" in inner or "\r" in inner or "\\" in inner:
        return None
    if not is_raw and "$" in inner:
        return None
    return inner


def _uri_parts(uri: str) -> tuple[str | None, str] | None:
    if not uri or any(ch.isspace() or ch in "?#\\" for ch in uri):
        return None
    if uri.startswith("package:"):
        parts = uri.removeprefix("package:").split("/")
        if len(parts) < 2 or not _PKG_NAME.match(parts[0]):
            return None
        sub = parts[1:]
        if any(seg in {"", ".", ".."} for seg in sub):
            return None
        name = sub[-1]
        return (parts[0], name) if name.endswith(".dart") and name != ".dart" else None
    if ":" in uri:
        return None
    parts = uri.split("/")
    if any(not seg for seg in parts):
        return None
    name = parts[-1]
    if name in {".", "..", ".dart"} or not name.endswith(".dart"):
        return None
    return None, name


def _lib_candidate_bases(file_path: str) -> list[tuple[str, ...]]:
    parts = PurePosixPath(file_path).parts
    return [
        parts[idx + 1 : -1]
        for idx in range(len(parts) - 2, -1, -1)
        if parts[idx] == "lib"
    ]


def _candidate_pubspecs(file_path: str) -> tuple[str, ...]:
    parts = PurePosixPath(file_path).parts
    return tuple(
        "/".join((*parts[:idx], "pubspec.yaml"))
        for idx in range(len(parts) - 2, -1, -1)
        if parts[idx] == "lib"
    )


def _owning_package(file_path: str, packages: _Packages | None) -> _Owner | None:
    if packages is None:
        return None
    parts = PurePosixPath(file_path).parts
    for idx in range(len(parts) - 2, -1, -1):
        if parts[idx] != "lib":
            continue
        pubspec = "/".join((*parts[:idx], "pubspec.yaml"))
        pkg = packages.get(pubspec)
        if pkg is not None:
            return (pkg, parts[idx + 1 : -1]) if _PKG_NAME.match(pkg) else None
    return None


def _resolve_relative_in_lib(uri: str, base_dirs: tuple[str, ...]) -> str | None:
    stack = list(base_dirs)
    for seg in uri.split("/"):
        if seg == ".":
            continue
        if seg == "..":
            if not stack:
                return None
            stack.pop()
        else:
            stack.append(seg)
    return "/".join(stack)


def _canonical_uri(uri: str, base_dirs: tuple[str, ...], owner: _Owner | None) -> str:
    parts = _uri_parts(uri)
    if parts is None:
        return f"raw:{uri}"
    pkg, _ = parts
    if pkg is not None:
        return uri
    resolved = _resolve_relative_in_lib(uri, base_dirs)
    if resolved is not None:
        return (
            f"package:{owner[0]}/{resolved}"
            if owner is not None
            else f"rel_in:{resolved}"
        )
    return f"rel_out:{uri}"


def _canonical_uri_key(canon: str) -> str:
    if canon.startswith("package:"):
        pkg, _, tail = canon.removeprefix("package:").partition("/")
        return f"pkg:{pkg}:{tail.rsplit('/', 1)[-1]}"
    if canon.startswith("rel_in:"):
        return f"rel_in:{canon.rsplit('/', 1)[-1]}"
    return canon


def _apply_hunk_row(
    raw: str,
    new_lines: list[str],
    old_lines: list[str],
    cursor: int,
    seen_old: int,
    seen_new: int,
) -> tuple[int, int, int] | None:
    if raw.startswith("\\"):
        return cursor, seen_old, seen_new
    prefix, content = raw[:1], raw[1:]
    if prefix == "-":
        old_lines.append(content)
        return cursor, seen_old + 1, seen_new
    if (
        prefix not in {" ", "+"}
        or cursor >= len(new_lines)
        or new_lines[cursor] != content
    ):
        return None
    if prefix == " ":
        old_lines.append(content)
        seen_old += 1
    return cursor + 1, seen_old, seen_new + 1


def _reconstruct_strict_old_lines(patch: str, new_lines: list[str]) -> list[str] | None:
    from native_ui import HUNK_HEADER

    old_lines: list[str] = []
    cursor = expect_old = expect_new = seen_old = seen_new = 0
    saw_hunk = False
    for raw in patch.splitlines():
        if match := HUNK_HEADER.match(raw):
            if saw_hunk and (seen_old != expect_old or seen_new != expect_new):
                return None
            expect_old = 1 if match[2] is None else int(match[2])
            expect_new = 1 if match[4] is None else int(match[4])
            new_target = int(match[3]) if expect_new == 0 else int(match[3]) - 1
            if new_target < cursor or new_target > len(new_lines):
                return None
            old_lines.extend(new_lines[cursor:new_target])
            cursor = new_target
            old_target = int(match[1]) if expect_old == 0 else int(match[1]) - 1
            if len(old_lines) != old_target:
                return None
            saw_hunk, seen_old, seen_new = True, 0, 0
        elif not saw_hunk:
            if not raw.startswith(_DIFF_HEADERS):
                return None
        else:
            step = _apply_hunk_row(
                raw, new_lines, old_lines, cursor, seen_old, seen_new
            )
            if step is None:
                return None
            cursor, seen_old, seen_new = step
    if not saw_hunk or seen_old != expect_old or seen_new != expect_new:
        return None
    old_lines.extend(new_lines[cursor:])
    return old_lines


def _iter_code_tokens(text: str, offset: int) -> Iterator[_Token]:
    for hit in _TOKEN_RE.finditer(text):
        word = hit.group(0)
        kind = "ID" if (word[0].isalpha() or word[0] in "_$") else "OP"
        yield (kind, word, offset + hit.end())


def _iter_header_tokens(
    source: str, spans: list[tuple[bool, int, int]]
) -> Iterator[_Token]:
    pos = 0
    for is_comment, start, end in spans:
        if start > pos:
            yield from _iter_code_tokens(source[pos:start], pos)
        if not is_comment:
            yield ("STR", source[start:end], end)
        pos = end
    if pos < len(source):
        yield from _iter_code_tokens(source[pos:], pos)


class _TokenStream:
    def __init__(self, source: str, spans: list[tuple[bool, int, int]]) -> None:
        self._iter = _iter_header_tokens(source, spans)
        self._buf: list[_Token] = []

    def at(self, idx: int) -> _Token | None:
        while len(self._buf) <= idx:
            nxt = next(self._iter, None)
            if nxt is None:
                return None
            self._buf.append(nxt)
        return self._buf[idx]


def _consume_balanced(
    stream: _TokenStream, idx: int, opener: str, out: list[str]
) -> int | None:
    closer = _BRACKETS[opener]
    depth = 0
    while (tok := stream.at(idx)) is not None:
        kind, value, _ = tok
        out.append(value)
        idx += 1
        if kind == "OP" and value == opener:
            depth += 1
        elif kind == "OP" and value == closer:
            depth -= 1
            if depth == 0:
                return idx
    return None


def _parse_dotted(stream: _TokenStream, idx: int) -> tuple[str, int] | None:
    first = stream.at(idx)
    if first is None or first[0] != "ID":
        return None
    parts = [first[1]]
    idx += 1
    while (
        (dot := stream.at(idx)) is not None
        and dot[:2] == ("OP", ".")
        and (nxt := stream.at(idx + 1)) is not None
        and nxt[0] == "ID"
    ):
        parts.append(nxt[1])
        idx += 2
    return ".".join(parts), idx


def _parse_annotations(
    stream: _TokenStream, idx: int
) -> tuple[tuple[tuple[str, ...], ...], int] | None:
    items: list[tuple[str, ...]] = []
    while (tok := stream.at(idx)) is not None and tok[:2] == ("OP", "@"):
        raw = ["@"]
        dotted = _parse_dotted(stream, idx + 1)
        if dotted is None:
            return None
        name, idx = dotted
        raw.append(name)
        for opener in ("<", "("):
            if (cur := stream.at(idx)) is not None and cur[:2] == ("OP", opener):
                next_idx = _consume_balanced(stream, idx, opener, raw)
                if next_idx is None:
                    return None
                idx = next_idx
        items.append(tuple(raw))
    return tuple(items), idx


def _parse_uri_literal(stream: _TokenStream, idx: int) -> tuple[str, int] | None:
    first = stream.at(idx)
    if first is None or first[0] != "STR":
        return None
    parts: list[str] = []
    while (tok := stream.at(idx)) is not None and tok[0] == "STR":
        decoded = _decode_string(tok[1])
        if decoded is None:
            return None
        parts.append(decoded)
        idx += 1
    return "".join(parts), idx


def _parse_conditionals(
    stream: _TokenStream, idx: int
) -> tuple[list[_CondKey], list[str], int] | None:
    conds: list[_CondKey] = []
    uris: list[str] = []
    while (tok := stream.at(idx)) is not None and tok[:2] == ("ID", "if"):
        idx += 1
        if (lp := stream.at(idx)) is None or lp[:2] != ("OP", "("):
            return None
        dotted = _parse_dotted(stream, idx + 1)
        if dotted is None:
            return None
        name, idx = dotted
        expected: str | None = None
        if (eq := stream.at(idx)) is not None and eq[:2] == ("OP", "=="):
            val = _parse_uri_literal(stream, idx + 1)
            if val is None:
                return None
            expected, idx = val
        if (rp := stream.at(idx)) is None or rp[:2] != ("OP", ")"):
            return None
        uri_res = _parse_uri_literal(stream, idx + 1)
        if uri_res is None:
            return None
        uri, idx = uri_res
        conds.append((name, expected))
        uris.append(uri)
    return conds, uris, idx


def _parse_combinators(
    stream: _TokenStream, idx: int
) -> tuple[tuple[_Combinator, ...], int] | None:
    combinators: list[_Combinator] = []
    while (
        (tok := stream.at(idx)) is not None
        and tok[0] == "ID"
        and tok[1] in {"show", "hide"}
    ):
        kind = tok[1]
        idx += 1
        first = stream.at(idx)
        if first is None or first[0] != "ID":
            return None
        names = [first[1]]
        idx += 1
        while (comma := stream.at(idx)) is not None and comma[:2] == ("OP", ","):
            idx += 1
            nxt = stream.at(idx)
            if nxt is None or nxt[0] != "ID":
                return None
            names.append(nxt[1])
            idx += 1
        combinators.append((kind, tuple(names)))
    return tuple(combinators), idx


def _parse_directive(
    stream: _TokenStream,
    idx: int,
    metadata: tuple[tuple[str, ...], ...],
) -> tuple[_Directive, int, int] | None:
    head = stream.at(idx)
    assert head is not None
    kind = head[1]
    uri_res = _parse_uri_literal(stream, idx + 1)
    if uri_res is None:
        return None
    main_uri, idx = uri_res
    cond_res = _parse_conditionals(stream, idx)
    if cond_res is None:
        return None
    conds, cond_uris, idx = cond_res
    deferred = False
    prefix = ""
    if (
        kind == "import"
        and (cur := stream.at(idx)) is not None
        and cur[:2] == ("ID", "deferred")
    ):
        deferred = True
        idx += 1
        if (as_tok := stream.at(idx)) is None or as_tok[:2] != ("ID", "as"):
            return None
    if (
        kind == "import"
        and (cur := stream.at(idx)) is not None
        and cur[:2] == ("ID", "as")
    ):
        idx += 1
        name_tok = stream.at(idx)
        if name_tok is None or name_tok[0] != "ID":
            return None
        prefix = name_tok[1]
        idx += 1
    comb_res = _parse_combinators(stream, idx)
    if comb_res is None:
        return None
    combinators, idx = comb_res
    semi = stream.at(idx)
    if semi is None or semi[:2] != ("OP", ";"):
        return None
    directive = _Directive(
        kind=kind,
        metadata=metadata,
        uris=(main_uri, *cond_uris),
        conds=tuple(conds),
        deferred=deferred,
        prefix=prefix,
        combinators=combinators,
    )
    return directive, idx + 1, semi[2]


def _parse_library_prefix(
    stream: _TokenStream,
) -> tuple[_LibraryPrefix | None, int, int] | None:
    ann = _parse_annotations(stream, 0)
    if ann is None:
        return None, 0, 0
    metadata, idx = ann
    tok = stream.at(idx)
    if tok is None or tok[:2] != ("ID", "library"):
        return None, 0, 0
    idx += 1
    name = ""
    if (dotted := _parse_dotted(stream, idx)) is not None:
        name, idx = dotted
    semi = stream.at(idx)
    if semi is None or semi[:2] != ("OP", ";"):
        return None
    return (metadata, name), idx + 1, semi[2]


def _body_tokens(
    source: str, spans: list[tuple[bool, int, int]], body_start: int
) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = body_start
    for is_comment, start, end in spans:
        if end <= pos:
            continue
        if start > pos:
            out.extend(
                ("CODE", m.group(0)) for m in _BODY_TOKEN_RE.finditer(source[pos:start])
            )
        if not is_comment:
            out.append(("STR", source[start:end]))
        pos = end
    if pos < len(source):
        out.extend(("CODE", m.group(0)) for m in _BODY_TOKEN_RE.finditer(source[pos:]))
    return out


def _parse_dart_file(
    source: str, spans: list[tuple[bool, int, int]]
) -> tuple[_LibraryPrefix | None, list[_Directive], list[tuple[str, str]]] | None:
    stream = _TokenStream(source, spans)
    lib_res = _parse_library_prefix(stream)
    if lib_res is None:
        return None
    library_prefix, idx, body_start = lib_res
    directives: list[_Directive] = []
    while True:
        ann = _parse_annotations(stream, idx)
        if ann is None:
            break
        metadata, next_idx = ann
        nxt = stream.at(next_idx)
        if nxt is None or nxt[0] != "ID" or nxt[1] not in {"import", "export"}:
            break
        parsed = _parse_directive(stream, next_idx, metadata)
        if parsed is None:
            return None
        directive, idx, body_start = parsed
        directives.append(directive)
    return library_prefix, directives, _body_tokens(source, spans, body_start)


def _active_side_slots(
    raw_removed: Sequence[_Directive], raw_added: Sequence[_Directive]
) -> tuple[
    list[tuple[_DirectiveShape, int, str]],
    list[tuple[_DirectiveShape, int, str]],
]:
    removed_slots = Counter(
        (item.shape(), idx, uri)
        for item in raw_removed
        for idx, uri in enumerate(item.uris)
    )
    added_slots = Counter(
        (item.shape(), idx, uri)
        for item in raw_added
        for idx, uri in enumerate(item.uris)
    )
    return list(removed_slots - added_slots), list(added_slots - removed_slots)


def _collect_side_uri_sets(
    slots: list[tuple[_DirectiveShape, int, str]],
    bases: list[tuple[str, ...]],
) -> tuple[
    set[tuple[_DirectiveShape, int, str]],
    set[tuple[_DirectiveShape, int, str]],
    set[str],
    set[str],
    bool,
]:
    rel_idx: set[tuple[_DirectiveShape, int, str]] = set()
    pkg_idx: set[tuple[_DirectiveShape, int, str]] = set()
    rel_sub: set[str] = set()
    pkg_sub: set[str] = set()
    escapes_inner = False
    for shape, idx, uri in slots:
        parts = _uri_parts(uri)
        if parts is None:
            continue
        pkg, name = parts
        if pkg is None:
            inner = _resolve_relative_in_lib(uri, bases[0])
            resolved = [
                path
                for base in bases[1:]
                if (path := _resolve_relative_in_lib(uri, base)) is not None
            ]
            if inner is not None:
                resolved.append(inner)
            if resolved:
                rel_idx.add((shape, idx, name))
                rel_sub.update(resolved)
                if inner is None:
                    escapes_inner = True
        else:
            pkg_idx.add((shape, idx, name))
            pkg_sub.add(uri.removeprefix(f"package:{pkg}/"))
    return rel_idx, pkg_idx, rel_sub, pkg_sub, escapes_inner


def _owner_requirement(
    raw_removed: Sequence[_Directive],
    raw_added: Sequence[_Directive],
    file_path: str,
) -> tuple[bool, bool, tuple[str, ...]]:
    bases = _lib_candidate_bases(file_path)
    rem_slots, add_slots = _active_side_slots(raw_removed, raw_added)
    r_rel_i, r_pkg_i, r_rel_s, r_pkg_s, r_esc = _collect_side_uri_sets(rem_slots, bases)
    a_rel_i, a_pkg_i, a_rel_s, a_pkg_s, a_esc = _collect_side_uri_sets(add_slots, bases)
    potential_swap = bool(r_rel_s & a_pkg_s) or bool(r_pkg_s & a_rel_s)
    needs_owner = (
        r_esc
        or a_esc
        or potential_swap
        or bool(r_rel_i & a_pkg_i)
        or bool(r_pkg_i & a_rel_i)
    )
    return needs_owner, potential_swap, bases[0]


def _canon_directive(
    item: _Directive, dirs: tuple[str, ...], owner: _Owner | None
) -> _Directive:
    return _Directive(
        item.kind,
        item.metadata,
        tuple(_canonical_uri(uri, dirs, owner) for uri in item.uris),
        item.conds,
        item.deferred,
        item.prefix,
        item.combinators,
    )


def _finish_directives(
    raw_removed: Sequence[_Directive],
    raw_added: Sequence[_Directive],
    base_dirs: tuple[str, ...],
    owner: _Owner | None,
    potential_swap: bool,
) -> bool:
    if potential_swap and owner is None:
        return False
    dirs = owner[1] if owner is not None else base_dirs
    canon_old = Counter(_canon_directive(item, dirs, owner) for item in raw_removed)
    canon_new = Counter(_canon_directive(item, dirs, owner) for item in raw_added)
    removed = list((canon_old - canon_new).elements())
    added = list((canon_new - canon_old).elements())
    if not removed:
        return True
    removed_slots = Counter(
        (uri, idx, item.key()) for item in removed for idx, uri in enumerate(item.uris)
    )
    added_slots = Counter(
        (uri, idx, item.key()) for item in added for idx, uri in enumerate(item.uris)
    )
    if {slot[0] for slot in (removed_slots - added_slots)} & {
        slot[0] for slot in (added_slots - removed_slots)
    }:
        return False
    return Counter(item.key() for item in removed) == Counter(
        item.key() for item in added
    )


def _check_directives(
    old_directives: list[_Directive],
    new_directives: list[_Directive],
    file_path: str,
    defer_manifests: bool,
) -> (
    bool | tuple[tuple[str, ...], tuple[_Directive, ...], tuple[_Directive, ...], bool]
):
    if not old_directives or len(old_directives) != len(new_directives):
        return False
    old_counts, new_counts = Counter(old_directives), Counter(new_directives)
    raw_removed = list((old_counts - new_counts).elements())
    raw_added = list((new_counts - old_counts).elements())
    if not raw_removed:
        return False
    needs_owner, potential_swap, base_dirs = _owner_requirement(
        raw_removed, raw_added, file_path
    )
    if needs_owner and defer_manifests:
        return base_dirs, tuple(raw_removed), tuple(raw_added), potential_swap
    return _finish_directives(raw_removed, raw_added, base_dirs, None, potential_swap)


def _fallback_dart_visible(
    file_path: str,
    old_text: str,
    new_text: str,
    old_spans: Sequence[tuple[bool, int, int]],
    new_spans: Sequence[tuple[bool, int, int]],
    is_theme: Callable[[str], bool],
) -> tuple[bool, bool]:
    from native_ui import _canonical_stream, is_dart_visible

    if _canonical_stream(old_text, old_spans) == _canonical_stream(new_text, new_spans):
        return False, False
    return (
        is_theme(file_path) or is_dart_visible(new_text) or is_dart_visible(old_text)
    ), False


def finish_dart_pending(
    pending: DartPending,
    packages: _Packages | None,
    is_theme: Callable[[str], bool],
) -> tuple[bool, bool]:
    """Finish a deferred Dart import check once revision manifests have been loaded."""
    owner = _owning_package(pending.file_path, packages)
    if _finish_directives(
        pending.raw_removed,
        pending.raw_added,
        pending.base_dirs,
        owner,
        pending.potential_swap,
    ):
        return False, True
    return _fallback_dart_visible(
        pending.file_path,
        pending.old_text,
        pending.new_text,
        pending.old_spans,
        pending.new_spans,
        is_theme,
    )


def dart_patch_check(
    patch: str,
    text: str,
    file_path: str,
    is_theme: Callable[[str], bool],
    *,
    defer_manifests: bool = False,
) -> tuple[bool, bool] | DartPending | None:
    """Classify a unified Dart patch over `text` once: `(visible, dart_uri_only)`, `DartPending`, or `None` when reconstruction fails."""
    from native_ui import _interp_spans

    new_lines = text.splitlines()
    old_lines = _reconstruct_strict_old_lines(patch, new_lines)
    if old_lines is None:
        return None
    old_text = "\n".join(old_lines)
    new_text = "\n".join(new_lines)
    old_spans = _interp_spans(old_text, ".dart")
    new_spans = _interp_spans(new_text, ".dart")
    old_parsed = _parse_dart_file(old_text, old_spans)
    new_parsed = _parse_dart_file(new_text, new_spans)
    if old_parsed is not None and new_parsed is not None:
        old_lib, old_directives, old_body = old_parsed
        new_lib, new_directives, new_body = new_parsed
        if old_lib == new_lib and old_body == new_body:
            checked = _check_directives(
                old_directives, new_directives, file_path, defer_manifests
            )
            if checked is True:
                return False, True
            if isinstance(checked, tuple):
                base_dirs, raw_removed, raw_added, potential_swap = checked
                return DartPending(
                    file_path=file_path,
                    pubspecs=_candidate_pubspecs(file_path),
                    base_dirs=base_dirs,
                    raw_removed=raw_removed,
                    raw_added=raw_added,
                    potential_swap=potential_swap,
                    old_text=old_text,
                    new_text=new_text,
                    old_spans=tuple(old_spans),
                    new_spans=tuple(new_spans),
                )
    return _fallback_dart_visible(
        file_path, old_text, new_text, old_spans, new_spans, is_theme
    )
