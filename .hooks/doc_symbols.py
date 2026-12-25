"""HE-LIVING-DOCS: extract CLI flags, exported symbols and config keys removed by a branch diff and flag core docs that still name them."""

from pathlib import Path, PurePosixPath

from plans import _is_test as is_test_path
from source_scan import JAVASCRIPT

STYLE_SUFFIXES = frozenset({".css", ".scss", ".less"})
DOC_SUFFIXES = frozenset({".md", ".markdown", ".rst", ".adoc", ".txt"})
SKIP_CONFIGS = frozenset(
    {"package-lock.json", "hard-eng.debt.json", "hard-eng.shard-times.json"}
)
SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})
DECL_SKIP = frozenset(
    {
        "export",
        "default",
        "async",
        "pub",
        "public",
        "open",
        "abstract",
        "sealed",
        "final",
        "base",
        "declare",
        "unsafe",
        "extern",
    }
)
DECL_KEYWORDS = frozenset(
    {
        "def",
        "class",
        "function",
        "fn",
        "func",
        "struct",
        "enum",
        "trait",
        "interface",
        "mixin",
        "extension",
        "protocol",
        "actor",
        "typedef",
        "type",
        "const",
        "let",
        "var",
        "static",
        "mod",
    }
)
EXPORT_PREFIXES: dict[str, tuple[str, ...]] = {
    ".py": ("def ", "async def ", "class "),
    ".pyi": ("def ", "async def ", "class "),
    ".rs": ("pub ", "pub("),
    ".dart": ("",),
    ".go": ("func ", "type ", "const ", "var "),
    ".swift": ("",),
    **{suffix: ("export ",) for suffix in JAVASCRIPT},
}


def _is_source_or_config(name: str) -> bool:
    pure = PurePosixPath(name)
    if pure.suffix.lower() in DOC_SUFFIXES:
        return False
    if pure.name in SKIP_CONFIGS or pure.suffix == ".lock":
        return False
    return not (is_test_path(pure) or pure.name.endswith("_test.go"))


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _is_ident_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_-")


def _is_flag_char(ch: str) -> bool:
    return ch.isascii() and (ch.islower() or ch.isdigit() or ch == "-")


def _is_ident(word: str) -> bool:
    return (
        len(word) >= 3
        and word[0].isascii()
        and word[0].isalpha()
        and all(_is_ident_char(ch) for ch in word)
    )


def _is_toml_segment(part: str) -> bool:
    return (
        bool(part)
        and part[0].isascii()
        and part[0].isalpha()
        and all(_is_ident_char(ch) for ch in part)
    )


def _is_boundary_char(ch: str, *, include_dot: bool) -> bool:
    return _is_ident_char(ch) or (include_dot and ch == ".")


def _contains_bounded(text: str, item: str, *, include_dot: bool = False) -> bool:
    start = 0
    size = len(item)
    limit = len(text)
    while (pos := text.find(item, start)) != -1:
        before_ok = pos == 0 or not _is_boundary_char(
            text[pos - 1], include_dot=include_dot
        )
        after_ok = pos + size == limit or not _is_boundary_char(
            text[pos + size], include_dot=include_dot
        )
        if before_ok and after_ok:
            return True
        start = pos + 1
    return False


def _cli_flags(text: str) -> list[str]:
    found: list[str] = []
    pos = 0
    limit = len(text)
    while (at := text.find("--", pos)) != -1:
        if (
            (at == 0 or not _is_ident_char(text[at - 1]))
            and at + 2 < limit
            and text[at + 2].isascii()
            and text[at + 2].islower()
        ):
            end = at + 3
            while end < limit and _is_flag_char(text[end]):
                end += 1
            if end - at >= 5 and (end == limit or not _is_ident_char(text[end])):
                found.append(text[at:end])
            pos = end
        else:
            pos = at + 2
    return found


def _leading_word(raw: str) -> str:
    end = 0
    while end < len(raw) and _is_word_char(raw[end]):
        end += 1
    return raw[:end]


def _top_level_assign(line: str) -> int:
    depth = 0
    limit = len(line)
    for idx, ch in enumerate(line):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif (
            ch == "="
            and depth == 0
            and (idx == 0 or line[idx - 1] not in "=!<>")
            and (idx + 1 == limit or line[idx + 1] != "=")
        ):
            return idx
    return -1


def _dart_declared(line: str) -> list[str]:
    assign_pos = _top_level_assign(line)
    text = line if assign_pos == -1 else line[:assign_pos]
    if "(" in text and (assign_pos == -1 or line.startswith("=>", assign_pos)):
        head = text.partition("(")[0].split()
    elif assign_pos != -1:
        head = text.split()
    else:
        return []
    word = _leading_word(head[-1]) if head else ""
    if len(word) >= 3 and word[0].isascii() and word[0].isalpha():
        return [word]
    return []


def _declared_name(suffix: str, line: str) -> list[str]:
    parts = line.split(None, 5)
    index = 0
    while index < len(parts):
        token = parts[index]
        if token in DECL_SKIP or token.startswith("pub("):
            index += 1
            continue
        break
    if (
        suffix == ".dart"
        and (index >= len(parts) or parts[index] in {"const", "var"} or "(" in line)
        and (found := _dart_declared(line))
    ):
        return found
    if index + 1 < len(parts) and parts[index] in DECL_KEYWORDS:
        word = _leading_word(parts[index + 1])
        if (
            len(word) >= 3
            and word[0].isascii()
            and word[0].isalpha()
            and (suffix != ".go" or word[0].isupper())
        ):
            return [word]
    return []


def _py_binding(line: str) -> list[str]:
    if not (line and line[0].isascii() and line[0].isalpha()):
        return []
    end = 1
    while end < len(line) and _is_word_char(line[end]):
        end += 1
    if end < 3:
        return []
    rest = line[end:].lstrip()
    if rest.startswith(":"):
        _, eq, after = rest.partition("=")
        return [line[:end]] if eq and not after.startswith("=") else []
    return [line[:end]] if rest.startswith("=") and not rest.startswith("==") else []


def _js_reexports(line: str) -> list[str]:
    if not line.startswith("export") or len(line) < 7 or not line[6].isspace():
        return []
    rest = line[6:].lstrip()
    if rest.startswith("type") and len(rest) > 4 and rest[4].isspace():
        rest = rest[4:].lstrip()
    if not rest.startswith("{"):
        return []
    body, close, _ = rest[1:].partition("}")
    if not close:
        return []
    found: list[str] = []
    for item in body.split(","):
        alias = item.split(" as ")[-1].strip().removeprefix("type ").strip()
        if _is_ident(alias):
            found.append(alias)
    return found


def _py_reexports(line: str, is_init: bool) -> list[str]:
    if not line.startswith("from "):
        return []
    head, found_import, rest = line.partition(" import ")
    if not found_import or len(head.split()) != 2:
        return []
    body = rest.split("#", 1)[0].strip().strip("()")
    found: list[str] = []
    for item in body.split(","):
        part = item.strip()
        if " as " in part:
            alias = part.split(" as ", 1)[1].strip()
            if _is_ident(alias):
                found.append(alias)
        elif is_init and _is_ident(part):
            found.append(part)
    return found


def _exported_names(suffix: str, line: str, is_init: bool) -> list[str]:
    if not line or line[0].isspace() or line.startswith(("#", "//", "/*", "*")):
        return []
    if suffix in {".py", ".pyi"}:
        if binding := _py_binding(line):
            return binding
        if reexported := _py_reexports(line, is_init):
            return reexported
    if suffix in JAVASCRIPT and (reexported := _js_reexports(line)):
        return reexported
    if (prefixes := EXPORT_PREFIXES.get(suffix)) is not None:
        return _declared_name(suffix, line) if line.startswith(prefixes) else []
    return []


def _json_string_end(line: str, start: int) -> int:
    pos = start + 1
    while pos < len(line):
        if line[pos] == "\\":
            pos += 2
            continue
        if line[pos] == '"':
            return pos
        pos += 1
    return -1


def _json_keys(line: str) -> list[str]:
    found: list[str] = []
    pos = 0
    while (start := line.find('"', pos)) != -1:
        end = _json_string_end(line, start)
        if end == -1:
            break
        key = line[start + 1 : end]
        if _is_ident(key) and line[end + 1 :].lstrip().startswith(":"):
            found.append(key)
        pos = end + 1
    return found


def _toml_parts(raw: str) -> list[str]:
    parts = [part.strip().strip("\"'") for part in raw.split(".")]
    return parts if parts and all(_is_toml_segment(part) for part in parts) else []


def _toml_inline_keys(line: str) -> tuple[list[str], list[str]] | None:
    present = _toml_present_keys(line)
    if present is None:
        return None
    exact: list[str] = []
    scoped: list[str] = []
    for key in present:
        leaf = key.rsplit(".", 1)[-1]
        if _is_ident(leaf):
            if "." in key:
                scoped.append(key)
                exact.append(leaf)
            else:
                exact.append(key)
    return exact, scoped


def _toml_keys(line: str) -> tuple[list[str], list[str]]:
    stripped = line.lstrip()
    if stripped.startswith("["):
        inner, close, _ = stripped.lstrip("[").partition("]")
        parts = _toml_parts(inner) if close else []
    elif "=" in stripped:
        left, _, right = stripped.partition("=")
        rhs = right.lstrip()
        if (
            not right.startswith("=")
            and rhs.startswith(("{", "["))
            and "{" in rhs
            and (inline := _toml_inline_keys(stripped))
        ):
            return inline
        parts = _toml_parts(left.strip()) if not right.startswith("=") else []
    else:
        return [], []
    if not parts or not _is_ident(parts[-1]):
        return [], []
    return ([".".join(parts), parts[-1]] if len(parts) > 1 else [parts[0]]), []


def _yaml_keys(line: str) -> list[str]:
    left, colon, _ = line.partition(":")
    if not colon:
        return []
    key = left.strip()
    if len(key) >= 2 and key[0] == key[-1] and key[0] in "\"'":
        key = key[1:-1]
    return [key] if _is_ident(key) else []


def _walk_toml(value: object, prefix: str, out: set[str]) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            full = f"{prefix}.{key}" if prefix else str(key)
            out.add(full)
            _walk_toml(child, full, out)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                _walk_toml(item, prefix, out)


def _toml_present_keys(text: str) -> set[str] | None:
    import tomllib

    try:
        loaded = tomllib.loads(text)
    except ValueError:
        return None
    present: set[str] = set()
    _walk_toml(loaded, "", present)
    return present


def _config_keys(suffix: str, line: str) -> tuple[list[str], list[str]]:
    if suffix in {".json", ".jsonc"}:
        return _json_keys(line), []
    if suffix == ".toml":
        return _toml_keys(line)
    if suffix in {".yml", ".yaml"}:
        return _yaml_keys(line), []
    return [], []


def _extract_candidates(
    removed: dict[str, list[tuple[int, str]]],
    renames: dict[str, str] | None = None,
) -> tuple[set[str], set[str], set[str]]:
    flags: set[str] = set()
    names: set[str] = set()
    scoped: set[str] = set()
    for path, lines in removed.items():
        source_path = renames.get(path, path) if renames else path
        if not _is_source_or_config(source_path):
            continue
        pure = PurePosixPath(source_path)
        suffix = pure.suffix.lower()
        is_init = pure.name == "__init__.py"
        for _, line in lines:
            if suffix not in STYLE_SUFFIXES and "--" in line:
                flags.update(_cli_flags(line))
            names.update(_exported_names(suffix, line, is_init))
            cfg_exact, cfg_scoped = _config_keys(suffix, line)
            names.update(cfg_exact)
            scoped.update(cfg_scoped)
    return flags, names, scoped


def _drop_dotted(
    path: str, text: str, exact: set[str], scoped: set[str]
) -> tuple[set[str], set[str]]:
    if (
        path.lower().endswith(".toml")
        and (present := _toml_present_keys(text)) is not None
    ):
        exact.difference_update(present)
        scoped = {
            item
            for item in scoped
            if item not in present
            and not any(key.endswith("." + item) for key in present)
        }
    elif "." in text:
        exact = {
            item
            for item in exact
            if not _contains_bounded(text, item, include_dot=True)
        }
        scoped = {
            item
            for item in scoped
            if not _contains_bounded(text, item, include_dot=True)
        }
    return exact, scoped


def _filter_still_present(
    texts: dict[str, str], flags: set[str], names: set[str], scoped: set[str]
) -> tuple[set[str], set[str]]:
    remaining_flags = set(flags)
    remaining_plain = {name for name in names if "." not in name}
    remaining_dotted = {name for name in names if "." in name}
    remaining_scoped = set(scoped)
    for path, text in texts.items():
        if (
            not remaining_flags
            and not remaining_plain
            and not remaining_dotted
            and not remaining_scoped
        ):
            break
        if not _is_source_or_config(path):
            continue
        if remaining_flags and "--" in text:
            remaining_flags = {
                flag for flag in remaining_flags if not _contains_bounded(text, flag)
            }
        if remaining_plain:
            remaining_plain = {
                name for name in remaining_plain if not _contains_bounded(text, name)
            }
        if remaining_dotted or remaining_scoped:
            remaining_dotted, remaining_scoped = _drop_dotted(
                path, text, remaining_dotted, remaining_scoped
            )
    return remaining_flags, remaining_plain | remaining_dotted | remaining_scoped


def _strip_script_prefix(span: str) -> str:
    parts = span.split(None, 3)
    if len(parts) >= 3 and parts[0] in SCRIPT_RUNNERS and parts[1] == "run":
        return parts[3] if len(parts) == 4 else ""
    if len(parts) >= 2 and parts[0] == "make":
        tail = span.split(None, 2)
        return tail[2] if len(tail) == 3 else ""
    return span


def _doc_matches(line: str, flags: set[str], names: set[str]) -> list[str]:
    found: set[str] = set()
    if flags and "--" in line:
        found.update(flag for flag in flags if _contains_bounded(line, flag))
    if names and "`" in line:
        plain = {name for name in names if "." not in name}
        dotted = [name for name in names if "." in name]
        for span in line.split("`")[1::2]:
            stripped = _strip_script_prefix(span.strip())
            matched_dotted = [
                item
                for item in dotted
                if _contains_bounded(stripped, item, include_dot=True)
            ]
            found.update(matched_dotted)
            leaves = {item.rsplit(".", 1)[-1] for item in matched_dotted}
            found.update(
                item for item in plain - leaves if _contains_bounded(stripped, item)
            )
    return sorted(found)


def _texts_at(
    root: Path, revision: str | None, paths: dict[str, str]
) -> dict[str, list[str]]:
    """The lines of each path at `revision`, there perhaps still under its old name, or in the checkout; a missing file has none."""
    from plan_texts import batch_git_blobs

    if revision is None:
        read = {p: (root / p).read_bytes() for p in paths if (root / p).is_file()}
    else:
        both = [name for pair in paths.items() for name in dict.fromkeys(pair)]
        blobs = batch_git_blobs(root, [f"{revision}:{name}" for name in both])
        read = {
            path: blobs.get(f"{revision}:{path}", blobs.get(f"{revision}:{old}", b""))
            for path, old in paths.items()
        }
    return {p: read.get(p, b"").decode(errors="replace").splitlines() for p in paths}


def _update_steps(root: Path, base: str) -> list[tuple[str, str | None]]:
    """The spans of this branch that no update made, each from a start to an end revision, None for the checkout; an update is a change of the install record, committed or still in the checkout. Empty with no update."""
    from project_files import SOURCE_FILE, git_file, git_stdout

    log = ["log", "--reverse", "--topo-order", "--format=%H", f"{base}..HEAD"]
    updates = (git_stdout(root, *log, "--", SOURCE_FILE) or "").split()
    marker = root / SOURCE_FILE
    now = marker.read_text(errors="replace") if marker.is_file() else None
    waiting = now != git_file(root, "HEAD", SOURCE_FILE)
    if not updates and not waiting:
        return []
    ends = [*(f"{update}^" for update in updates), "HEAD" if waiting else None]
    return list(zip([base, *updates], ends, strict=True))


def _removed_by_hand(
    root: Path, steps: list[tuple[str, str | None]], paths: dict[str, str]
) -> dict[str, list[tuple[int, str]]]:
    """The lines that each path, given with its old name, lost in the spans outside the updates."""
    by_hand: dict[str, list[tuple[int, str]]] = {path: [] for path in paths}
    for start, end in steps:
        after = _texts_at(root, end, paths)
        for path, lines in _texts_at(root, start, paths).items():
            left = set(after[path])
            by_hand[path] += [
                (number, line)
                for number, line in enumerate(lines, 1)
                if line not in left
            ]
    return by_hand


def _listed_by_record(root: Path, base: str, names: set[str]) -> set[str]:
    """The names that the install record at `base` lists: a removed line stood there, so a newer record cannot claim its file."""
    import json

    from project_files import SOURCE_FILE, git_file, scan_exclusions

    try:
        record = json.loads(git_file(root, base, SOURCE_FILE) or "null")
    except ValueError:
        return set()
    if not isinstance(record, dict):
        return set()
    files, folders = scan_exclusions(root, legacy_hooks=True, record=record)
    return {name for name in names if name in files or name.startswith(folders)}


def _written_by_update(root: Path, base: str, names: set[str]) -> set[str]:
    """The names that a verified update of this branch wrote exactly, such as a generated workflow that no record lists."""
    from local_edits import setup_may_write
    from project_files import SOURCE_FILE, keeping

    if not (candidates := {name for name in names if setup_may_write(name)}):
        return set()
    from update import update_since, update_wrote

    if (found := update_since(root, base)) is None:
        return set()
    # One proof per file: a project's own file must not void the proof of the others.
    with keeping("references", "listings"):
        return {
            name
            for name in candidates
            if name in update_wrote(root, base, {name, SOURCE_FILE}, found)
        }


def removed_symbol_hits(
    root: Path,
    listed: list[str],
    texts: dict[str, str],
    docs: list[str],
    removed: dict[str, list[tuple[int, str]]],
    renames: dict[str, str] | None = None,
    base: str | None = None,
) -> list[str]:
    """Core doc lines naming a CLI flag, exported symbol or config key that this branch removed from all remaining sources; lines that a Hard Eng update since `base` took out of its own files do not count."""
    from doc_checks import doc_lines

    flags, names, scoped = _extract_candidates(removed, renames)
    if not flags and not names and not scoped:
        return []
    gone_flags, gone_names = _filter_still_present(texts, flags, names, scoped)
    if not gone_flags and not gone_names:
        return []
    matches = [
        (doc, number, item)
        for doc in docs
        for number, line in doc_lines(texts[doc])
        for item in _doc_matches(line, gone_flags, gone_names)
    ]
    named_flags = gone_flags.intersection(item for _, _, item in matches)
    present_flags: set[str] = set()
    if named_flags:
        from whole_project import text_files

        unread = [
            name for name in listed if name not in texts and _is_source_or_config(name)
        ]
        still_gone, _ = _filter_still_present(
            text_files(root, unread), named_flags, set(), set()
        )
        present_flags = named_flags - still_gone
    hits = [
        f"`{item}` was removed by this branch but a core doc still names it at {doc}:{number}"
        for doc, number, item in matches
        if item not in present_flags
    ]
    if base is None or not hits:
        return hits
    origin = {path: (renames or {}).get(path, path) for path in removed}
    steps, names = _update_steps(root, base), set(origin.values())
    installed = _listed_by_record(root, base, names) if steps else set()
    paths = {path: old for path, old in origin.items() if old in installed}
    removed = {**removed, **_removed_by_hand(root, steps, paths)}
    hits = removed_symbol_hits(root, listed, texts, docs, removed, renames)
    if hits and (written := _written_by_update(root, base, names - installed)):
        paths = {path: old for path, old in origin.items() if old in written}
        removed = {**removed, **_removed_by_hand(root, steps, paths)}
        hits = removed_symbol_hits(root, listed, texts, docs, removed, renames)
    return hits
