"""Cross-provider MCP translation, TOML serialization, mirroring, and drift detection."""

import json
import tomllib
from pathlib import Path, PurePosixPath
from urllib.parse import ParseResult, parse_qsl, urlencode, urlparse, urlunparse

import agy_plugins
from gate_config import JsonObject, JsonValue, json_file
from project_files import is_plugin_mcp_path

MCP_DRIFT_HEADER = (
    "Cross-provider MCP drift: Keep `.mcp.json`, `.codex/config.toml`, "
    "`.agents/mcp_config.json`, and `.agents/plugins/<name>/mcp_config.json` "
    "aligned on the same command, args, cwd, or URL for each compatible server."
)
PROVIDER_FILES = {
    "claude": ".mcp.json",
    "codex": ".codex/config.toml",
    "agy": ".agents/mcp_config.json",
}
SECRET_FLAG_WORDS = frozenset(
    {"token", "key", "apikey", "secret", "password", "passwd", "pwd", "auth"}
)
HEADER_FLAGS = frozenset({"-h", "--header", "--headers"})
REDACT_HEADERS = agy_plugins.SECRET_HEADERS | {"proxy-authorization"}
SECRET_VALUE_PREFIXES = ("bearer ", "basic ", "token ")
CLAUDE_UNSUPPORTED_KEYS = (
    "enabled_tools",
    "disabled_tools",
    "enabledTools",
    "disabledTools",
    "tools",
    "bearer_token_env_var",
    "env_http_headers",
    "http_headers_helper",
    "headersHelper",
)
CODEX_UNSUPPORTED_KEYS = ("tools", "oauth", "headersHelper")
McpOccurrence = tuple[str, str, str, JsonObject]


def claude_server_from_peer(settings: JsonValue) -> JsonObject | None:
    base = agy_plugins.peer_base(settings, CLAUDE_UNSUPPORTED_KEYS)
    if base is None or base[0].get("environment_id") not in (None, "", "local"):
        return None
    cfg, kind, target = base
    if kind == "stdio":
        mirrored: JsonObject = {"command": target}
        agy_plugins.copy_stdio_fields(cfg, mirrored)
        return mirrored
    mirrored = {"type": "http", "url": target}
    headers = agy_plugins.string_dict(cfg.get("headers")) or agy_plugins.string_dict(
        cfg.get("http_headers")
    )
    if headers is not None:
        mirrored["headers"] = headers
    if cfg.get("oauth"):
        if (oauth := agy_plugins.valid_claude_oauth(cfg.get("oauth"))) is None:
            return None
        mirrored["oauth"] = oauth
    return mirrored


def codex_server_from_peer(settings: JsonValue) -> JsonObject | None:
    base = agy_plugins.peer_base(settings, CODEX_UNSUPPORTED_KEYS)
    if base is None:
        return None
    cfg, kind, target = base
    if kind == "stdio":
        mirrored: JsonObject = {"command": target}
        agy_plugins.copy_stdio_fields(cfg, mirrored)
    else:
        mirrored = {"url": target}
        if (headers := agy_plugins.string_dict(cfg.get("headers"))) is not None:
            mirrored["http_headers"] = headers
    for src_key, dst_key in (
        ("disabledTools", "disabled_tools"),
        ("enabledTools", "enabled_tools"),
    ):
        if (items := agy_plugins.string_list(cfg.get(src_key))) is not None:
            mirrored[dst_key] = items
    if (timeout := agy_plugins.timeout_seconds(cfg.get("timeoutSeconds"))) is not None:
        mirrored["tool_timeout_sec"] = timeout
    return mirrored


def toml_string(text: str) -> str:
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def toml_value(value: JsonValue) -> str:
    if isinstance(value, str):
        return toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(
            f"{toml_string(k)} = {toml_value(v)}" for k, v in value.items()
        )
        return f"{{ {inner} }}" if inner else "{}"
    raise TypeError(f"Unsupported TOML value: {type(value).__name__}")


def codex_table_entry(server: str, settings: JsonObject) -> str:
    body = "".join(
        f"{k if k and all(c.isascii() and (c.isalnum() or c in '-_') for c in k) else toml_string(k)} = {toml_value(v)}\n"
        for k, v in settings.items()
    )
    return f"\n[mcp_servers.{toml_string(server)}]\n{body}"


def inline_mcp_servers_span(text: str) -> tuple[int, int] | None:
    idx, length = 0, len(text)
    while idx < length:
        nl = text.find("\n", idx)
        line_end = length if nl < 0 else nl
        pos = _skip_hws(text, idx)
        if text[pos : pos + 1] == "[":
            return None
        parsed = _read_toml_key(text, pos, line_end)
        if parsed and parsed[0] == "mcp_servers":
            eq = _skip_hws(text, parsed[1])
            brace = _skip_hws(text, eq + 1) if text[eq : eq + 1] == "=" else -1
            if (
                brace >= 0
                and text[brace : brace + 1] == "{"
                and (end := _matching_brace(text, brace)) is not None
            ):
                return idx, end
        idx = line_end + 1
    return None


def _close_multiline(text: str, pos: int, quote: str) -> tuple[int, str]:
    limit, delim = len(text), quote * 3
    while pos < limit:
        if quote == '"' and text[pos] == "\\":
            pos += 2
            continue
        if text[pos : pos + 3] == delim:
            pos += 3
            while pos < limit and text[pos] == quote:
                pos += 1
            return pos, ""
        pos += 1
    return limit, quote


def skip_toml_string(text: str, pos: int) -> int:
    quote = text[pos]
    if text[pos : pos + 3] == quote * 3:
        return _close_multiline(text, pos + 3, quote)[0]
    pos += 1
    while pos < len(text):
        if quote == '"' and text[pos] == "\\":
            pos += 2
            continue
        if text[pos] == quote:
            return pos + 1
        pos += 1
    return pos


def _matching_brace(text: str, start: int) -> int | None:
    depth, pos, limit = 0, start, len(text)
    while pos < limit:
        ch = text[pos]
        if ch in {'"', "'"}:
            pos = skip_toml_string(text, pos)
            continue
        if ch == "#":
            nl = text.find("\n", pos)
            pos = limit if nl < 0 else nl + 1
            continue
        depth += (ch == "{") - (ch == "}")
        if depth == 0:
            return pos
        pos += 1
    return None


def _last_toml_code_pos(text: str, start: int, end: int) -> tuple[int, str]:
    pos, last_pos, last_ch = start, start, ""
    while pos < end:
        ch = text[pos]
        if ch in {'"', "'"}:
            pos = skip_toml_string(text, pos)
            last_pos, last_ch = pos - 1, ch
            continue
        if ch == "#":
            nl = text.find("\n", pos, end)
            pos = end if nl < 0 else nl + 1
            continue
        if not ch.isspace():
            last_pos, last_ch = pos, ch
        pos += 1
    return last_pos, last_ch


def append_codex_table(codex_config: str, server: str, settings: JsonObject) -> str:
    candidate = codex_config + codex_table_entry(server, settings)
    try:
        tomllib.loads(candidate)
        return candidate
    except tomllib.TOMLDecodeError:
        pass
    if (span := inline_mcp_servers_span(codex_config)) is None:
        raise ValueError(
            f"Cannot append Codex MCP server `{server}` to `.codex/config.toml` without producing invalid TOML"
        )
    open_brace = codex_config.find("{", span[0], span[1])
    last_pos, last_ch = _last_toml_code_pos(codex_config, open_brace, span[1])
    entry = f"{toml_string(server)} = {toml_value(settings)}"
    chunk = (
        f" {entry} "
        if last_ch == "{"
        else (f" {entry}," if last_ch == "," else f", {entry}")
    )
    updated = codex_config[: last_pos + 1] + chunk + codex_config[last_pos + 1 :]
    tomllib.loads(updated)
    return updated


def entries_disagree(first: JsonValue, second: JsonValue) -> bool:
    if (
        not isinstance(first, dict)
        or not isinstance(second, dict)
        or agy_plugins.is_disabled_entry(first)
        or agy_plugins.is_disabled_entry(second)
    ):
        return False
    t1, t2 = canonical_target(first), canonical_target(second)
    return t1 is not None and t2 is not None and t1[0] != t2[0]


def _agreed_candidate(
    server: str, sources: list[JsonObject], convert: object
) -> JsonObject | None:
    from mcp_setup import retired_server

    assert callable(convert)
    first_mirrored: JsonObject | None = None
    seen_keys: set[tuple[object, ...]] = set()
    for source in sources:
        entry = source.get(server)
        if not isinstance(entry, dict) or retired_server(server, entry):
            continue
        mirrored = convert(entry)
        if not isinstance(mirrored, dict):
            continue
        if (target := canonical_target(entry)) is not None:
            seen_keys.add(target[0])
        if first_mirrored is None:
            first_mirrored = mirrored
    return None if len(seen_keys) > 1 else first_mirrored


def _mirror_into_codex(
    changes: dict[str, str],
    skip: set[str],
    codex_config: str,
    codex_existing: JsonObject,
    sources: list[JsonObject],
) -> str:
    added = codex_config
    names = {key for src in sources for key in src} - set(codex_existing) - skip
    for server in sorted(names):
        if (
            mirrored := _agreed_candidate(server, sources, codex_server_from_peer)
        ) is not None:
            added = append_codex_table(added, server, mirrored)
    if added != codex_config:
        changes[".codex/config.toml"] = added
    return added


def _mirror_into_claude(
    root: Path,
    changes: dict[str, str],
    skip: set[str],
    claude_current: JsonObject,
    claude_existing: JsonObject,
    sources: list[JsonObject],
) -> set[str]:
    added: set[str] = set()
    names = {key for src in sources for key in src} - set(claude_existing) - skip
    for server in sorted(names):
        if (
            mirrored := _agreed_candidate(server, sources, claude_server_from_peer)
        ) is not None:
            claude_existing[server] = mirrored
            added.add(server)
    if added:
        changes[".mcp.json"] = json_file(root, claude_current)
    return added


def mirror_peer_mcp_configs(
    root: Path,
    changes: dict[str, str],
    skip: set[str],
    claude_snapshot: JsonObject,
    codex_snapshot: JsonObject,
    claude_current: JsonObject,
    claude_existing: JsonObject,
    codex_config: str,
    claude_flags: tuple[bool, bool],
    codex_flags: tuple[bool, bool],
) -> tuple[str, set[str]]:
    from supabase_setup import reject_unsafe_supabase_mcp

    tracked_claude = {} if claude_flags[0] else claude_snapshot
    tracked_codex = {} if codex_flags[0] else codex_snapshot
    agy_maps = agy_plugins.read_agy_server_maps(root)
    for agy_map in agy_maps:
        reject_unsafe_supabase_mcp(
            agy_map, ".agents/mcp_config.json", require_migration="supabase" in skip
        )
    if codex_flags[1]:
        codex_config = _mirror_into_codex(
            changes, skip, codex_config, codex_snapshot, [tracked_claude, *agy_maps]
        )
    mirrored_claude: set[str] = set()
    if claude_flags[1]:
        mirrored_claude = _mirror_into_claude(
            root,
            changes,
            skip,
            claude_current,
            claude_existing,
            [tracked_codex, *agy_maps],
        )
    return codex_config, mirrored_claude


def _url_netloc(parsed: ParseResult, drop_default: bool = False) -> str:
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if drop_default and (
        (parsed.scheme.lower() == "https" and port == 443)
        or (parsed.scheme.lower() == "http" and port == 80)
    ):
        port = None
    return f"{host}:{port}" if port is not None else host


def _scrub_url(parsed: ParseResult) -> str:
    from secret_text import URL_CREDENTIAL_PARAM_KEYS, is_secret_value, key_words

    pairs = [
        (
            k,
            "<redacted>"
            if k.lower() in URL_CREDENTIAL_PARAM_KEYS
            or (set(key_words(k)) & SECRET_FLAG_WORDS)
            or is_secret_value(v, (k,))
            else v,
        )
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
    ]
    return urlunparse(
        (parsed.scheme, _url_netloc(parsed), parsed.path, "", urlencode(pairs), "")
    )


def _scrub_header_value(arg: str) -> str | None:
    from secret_text import is_secret_value

    hdr, sep, val = arg.partition(":")
    if not sep or val.startswith("//"):
        return None
    hdr_clean, val_clean = hdr.strip().lower(), val.strip()
    is_secret = (
        hdr_clean in REDACT_HEADERS
        or val_clean.lower().startswith(SECRET_VALUE_PREFIXES)
        or is_secret_value(val_clean, (hdr_clean,))
    )
    return f"{hdr}: <redacted>" if is_secret else None


def _redact_header_arg(val: str) -> str:
    hdr, sep, rest = val.partition(":")
    return f"{hdr}: <redacted>" if sep and not rest.startswith("//") else "<redacted>"


def _scrub_arg(arg: str, prev_secret_flag: bool, prev_header_flag: bool) -> str:
    from secret_text import is_secret_value, key_words

    if prev_secret_flag:
        return "<redacted>"
    if prev_header_flag:
        return _redact_header_arg(arg)
    if "=" in arg:
        key, _, val = arg.partition("=")
        if key.lower() in HEADER_FLAGS:
            return f"{key}={_redact_header_arg(val)}"
        if (set(key_words(key.lstrip("-"))) & SECRET_FLAG_WORDS) or is_secret_value(
            val, (key,)
        ):
            return f"{key}=<redacted>"
    if (scrubbed := _scrub_header_value(arg)) is not None:
        return scrubbed
    return "<redacted>" if is_secret_value(arg) else arg


def _scrub_stdio_display(command: str, args: tuple[str, ...], cwd: str) -> str:
    shown: list[str] = [command]
    expect_secret = expect_header = False
    for arg in args:
        shown.append(_scrub_arg(arg, expect_secret, expect_header))
        if "=" not in arg and arg.startswith("-"):
            from secret_text import key_words

            cleaned = arg.lstrip("-")
            expect_secret = bool(
                cleaned and (set(key_words(cleaned)) & SECRET_FLAG_WORDS)
            )
            expect_header = arg.lower() in HEADER_FLAGS
        else:
            expect_secret = expect_header = False
    text = " ".join(shown)
    return f"{text} [cwd={cwd}]" if cwd != "." else text


def canonical_target(entry: JsonObject) -> tuple[tuple[object, ...], str] | None:
    command = agy_plugins.nonempty_str(entry.get("command"))
    url = agy_plugins.nonempty_str(entry.get("url")) or agy_plugins.nonempty_str(
        entry.get("serverUrl")
    )
    if bool(command) == bool(url):
        return None
    if command:
        raw_args = entry.get("args")
        args = (
            tuple(item for item in raw_args if isinstance(item, str))
            if isinstance(raw_args, list) and all(isinstance(i, str) for i in raw_args)
            else ()
        )
        cwd = (
            PurePosixPath(c).as_posix()
            if (c := agy_plugins.nonempty_str(entry.get("cwd")))
            else "."
        )
        return ("stdio", command, args, cwd), _scrub_stdio_display(command, args, cwd)
    assert url is not None
    parsed = urlparse(url)
    transport = (
        entry.get("type") if entry.get("type") in {"sse", "websocket"} else "http"
    )
    key = (
        transport,
        parsed.scheme.lower(),
        _url_netloc(parsed, drop_default=True),
        "" if parsed.path in ("", "/") else parsed.path,
        tuple(sorted(parse_qsl(parsed.query, keep_blank_values=True))),
    )
    return key, _scrub_url(parsed)


def _read_toml_key(text: str, pos: int, limit: int) -> tuple[str, int] | None:
    if pos >= limit:
        return None
    if text[pos] in {'"', "'"}:
        end = skip_toml_string(text, pos)
        raw = text[pos:end]
        if len(raw) < 2 or raw[-1] != raw[0]:
            return None
        try:
            key = json.loads(raw) if raw[0] == '"' else raw[1:-1]
        except ValueError:
            return None
        return (key, end) if isinstance(key, str) else None
    end = pos
    while end < limit and (text[end].isalnum() or text[end] in "-_"):
        end += 1
    return (text[pos:end], end) if end > pos else None


def _skip_hws(text: str, pos: int, chars: str = " \t") -> int:
    limit = len(text)
    while pos < limit and text[pos] in chars:
        pos += 1
    return pos


def _skip_toml_ws(text: str, pos: int, limit: int, commas: bool = False) -> int:
    chars = " \t\r\n," if commas else " \t\r\n"
    while pos < limit:
        ch = text[pos]
        if ch in chars:
            pos += 1
        elif ch == "#":
            nl = text.find("\n", pos, limit)
            pos = limit if nl < 0 else nl + 1
        else:
            break
    return pos


def _skip_inline_value(text: str, pos: int, limit: int) -> int:
    depth = 0
    while pos < limit:
        ch = text[pos]
        if ch in {'"', "'"}:
            pos = skip_toml_string(text, pos)
            continue
        if depth == 0 and ch in ",#}]":
            return pos
        if ch == "#":
            nl = text.find("\n", pos, limit)
            pos = limit if nl < 0 else nl + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        pos += 1
    return pos


def _inline_toml_server_block(
    text: str, server: str
) -> tuple[int, list[tuple[int, str]]] | None:
    if (span := inline_mcp_servers_span(text)) is None:
        return None
    open_brace = text.find("{", span[0], span[1])
    if open_brace < 0:
        return None
    pos, span_end = open_brace + 1, span[1]
    while pos < span_end:
        pos = _skip_toml_ws(text, pos, span_end, commas=True)
        parsed = _read_toml_key(text, pos, span_end)
        if parsed is None:
            break
        key, eq_pos = parsed[0], _skip_toml_ws(text, parsed[1], span_end)
        if eq_pos >= span_end or text[eq_pos] != "=":
            break
        val_end = _skip_inline_value(
            text, _skip_toml_ws(text, eq_pos + 1, span_end), span_end
        )
        if key == server:
            trimmed = val_end
            while trimmed > pos and text[trimmed - 1] in " \t\r\n":
                trimmed -= 1
            start_line = text.count("\n", 0, pos) + 1
            return start_line, [
                (start_line + off, line)
                for off, line in enumerate(text[pos:trimmed].splitlines())
            ]
        pos = val_end
    return None


def _table_entry_block(
    lines: list[str], server: str
) -> tuple[int, list[tuple[int, str]]] | None:
    in_section, depth, in_quote = False, 0, ""
    matched: list[tuple[int, str]] = []
    for idx, raw in enumerate(lines):
        if depth > 0 or in_quote:
            matched.append((idx + 1, raw))
            delta, _, in_quote = _delimiter_line_delta(raw, True, "{[", "}]", in_quote)
            depth = max(0, depth + delta)
            continue
        stripped = raw.strip()
        if stripped.startswith("["):
            if in_section:
                break
            in_section = stripped.startswith("[mcp_servers]")
            continue
        parsed = _read_toml_key(stripped, 0, len(stripped)) if in_section else None
        if parsed is not None and parsed[0] == server:
            rest = stripped[parsed[1] :].lstrip()
            if rest.startswith(("=", ".")):
                matched.append((idx + 1, raw))
                delta, _, in_quote = _delimiter_line_delta(rest, True, "{[", "}]")
                depth = max(0, delta)
    return (matched[0][0], matched) if matched else None


def _toml_server_block(
    text: str, lines: list[str], server: str
) -> tuple[int, list[tuple[int, str]]]:
    prefixes = (
        f"[mcp_servers.{server}]",
        f"[mcp_servers.{toml_string(server)}]",
        f"[mcp_servers.'{server}']",
    )
    for idx, raw in enumerate(lines):
        if raw.strip().startswith(prefixes):
            block: list[tuple[int, str]] = [(idx + 1, raw)]
            in_quote = ""
            for j in range(idx + 1, len(lines)):
                if not in_quote and lines[j].lstrip().startswith("["):
                    break
                block.append((j + 1, lines[j]))
                _, _, in_quote = _delimiter_line_delta(lines[j], True, "", "", in_quote)
            return idx + 1, block
    return (
        _inline_toml_server_block(text, server)
        or _table_entry_block(lines, server)
        or (1, [])
    )


def _json_server_block(
    lines: list[str], server: str
) -> tuple[int, list[tuple[int, str]]]:
    needle, start = f'"{server}"', -1
    for idx, raw in enumerate(lines):
        if (at := raw.find(needle)) < 0:
            continue
        rest = raw[at + len(needle) :].lstrip()
        after = rest[1:].lstrip() if rest.startswith(":") else None
        next_open = idx + 1 < len(lines) and lines[idx + 1].lstrip().startswith("{")
        if after is not None and (after.startswith("{") or (not after and next_open)):
            start = idx
            break
    if start < 0:
        return 1, []
    block: list[tuple[int, str]] = []
    depth, seen_open = 0, False
    for idx in range(start, len(lines)):
        raw = lines[idx]
        block.append((idx + 1, raw))
        depth += raw.count("{") - raw.count("}")
        seen_open = seen_open or "{" in raw
        if seen_open and depth <= 0:
            break
    return start + 1, block


def _scan_quoted_step(segment: str, pos: int, is_toml: bool) -> tuple[int, str]:
    ch = segment[pos]
    if is_toml and segment[pos : pos + 3] == ch * 3:
        return _close_multiline(segment, pos + 3, ch)
    return skip_toml_string(segment, pos), ""


def _delimiter_line_delta(
    segment: str,
    is_toml: bool,
    open_chars: str,
    close_chars: str,
    in_quote: str = "",
    start_depth: int | None = None,
) -> tuple[int, bool, str]:
    delta, seen, length = 0, False, len(segment)
    pos, in_quote = _close_multiline(segment, 0, in_quote) if in_quote else (0, "")
    while pos < length:
        ch = segment[pos]
        if ch in {'"', "'"}:
            pos, in_quote = _scan_quoted_step(segment, pos, is_toml)
            continue
        if is_toml and ch == "#":
            break
        if ch in open_chars:
            delta, seen = delta + 1, True
        elif ch in close_chars:
            delta -= 1
            if (
                start_depth is not None
                and (seen or start_depth > 0)
                and start_depth + delta <= 0
            ):
                return delta, True, ""
        pos += 1
    return delta, seen, in_quote


def _bracket_span(
    block: list[tuple[int, str]], start_idx: int, col: int, is_toml: bool
) -> list[int]:
    depth, seen, in_quote = 0, False, ""
    span: list[int] = []
    for idx in range(start_idx, len(block)):
        line_no, raw = block[idx]
        segment = raw[col:] if idx == start_idx else raw
        delta, line_seen, in_quote = _delimiter_line_delta(
            segment, is_toml, "[", "]", in_quote, depth
        )
        depth, seen = depth + delta, seen or line_seen
        span.append(line_no)
        if seen and depth <= 0:
            break
    return span


def _read_dotted_key(raw: str, pos: int, limit: int) -> tuple[list[str], int] | None:
    if (parsed := _read_toml_key(raw, pos, limit)) is None:
        return None
    parts, after = [parsed[0]], _skip_hws(raw, parsed[1])
    while raw[after : after + 1] == ".":
        if (nxt := _read_toml_key(raw, _skip_hws(raw, after + 1), limit)) is None:
            return None
        parts.append(nxt[0])
        after = _skip_hws(raw, nxt[1])
    return parts, after


def _advance_toml_value(
    raw: str, pos: int, depth: int, table_depth: int
) -> tuple[int, int, str]:
    limit = len(raw)
    while pos < limit:
        ch = raw[pos]
        if ch in {'"', "'"}:
            pos, in_quote = _scan_quoted_step(raw, pos, True)
            if in_quote:
                return pos, depth, in_quote
            continue
        if ch == "#":
            return limit, depth, ""
        if depth == table_depth and ch == ",":
            return pos + 1, depth, ""
        if depth == table_depth and ch == "}" and depth > 0:
            return pos, depth, ""
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == table_depth:
                return pos + 1, depth, ""
        pos += 1
    return pos, depth, ""


def _scan_toml_field_line(
    raw: str, key: str, server: str, depth: int, table_depth: int, in_quote: str
) -> tuple[int, int, int, str]:
    pos, limit = 0, len(raw)
    while pos < limit:
        if in_quote:
            pos, in_quote = _close_multiline(raw, pos, in_quote)
        if not in_quote and depth > table_depth:
            pos, depth, in_quote = _advance_toml_value(raw, pos, depth, table_depth)
        if in_quote or depth > table_depth:
            break
        pos = _skip_hws(raw, pos, " \t,")
        if pos >= limit or raw[pos] in "#[}":
            if pos < limit and raw[pos] == "}" and table_depth and depth == table_depth:
                depth -= 1
            break
        dotted = _read_dotted_key(raw, pos, limit)
        if dotted is None or raw[dotted[1] : dotted[1] + 1] != "=":
            break
        parts, after = dotted
        val = _skip_hws(raw, after + 1)
        if depth == 0 and parts == [server] and raw[val : val + 1] == "{":
            depth = table_depth = 1
            pos = val + 1
            continue
        if depth == table_depth and parts in ([key], [server, key]):
            return after, depth, table_depth, in_quote
        pos, depth, in_quote = _advance_toml_value(raw, val, depth, table_depth)
    return -1, depth, table_depth, in_quote


def _json_field_sep(raw: str, key: str) -> int:
    token = f'"{key}"'
    if (at := raw.find(token)) < 0:
        return -1
    after = _skip_hws(raw, at + len(token))
    return after if raw[after : after + 1] == ":" else -1


def _field_span(
    block: list[tuple[int, str]], is_toml: bool, key: str, server: str
) -> list[int]:
    depth, table_depth, in_quote = 0, 0, ""
    for idx, (line_no, raw) in enumerate(block):
        if is_toml:
            sep_col, depth, table_depth, in_quote = _scan_toml_field_line(
                raw, key, server, depth, table_depth, in_quote
            )
        else:
            sep_col = _json_field_sep(raw, key)
        if sep_col < 0:
            continue
        return (
            _bracket_span(block, idx, sep_col + 1, is_toml)
            if key == "args"
            else [line_no]
        )
    return []


def _target_lines(name: str, text: str, server: str, entry: JsonObject) -> list[int]:
    lines, is_toml = text.splitlines(), name.endswith(".toml")
    header, block = (
        _toml_server_block(text, lines, server)
        if is_toml
        else _json_server_block(lines, server)
    )
    keys = (
        [k for k in ("command", "args", "cwd") if entry.get(k)]
        if entry.get("command")
        else [k for k in ("url", "serverUrl", "type") if k in entry]
    )
    found: list[int] = []
    for key in keys:
        if not (span := _field_span(block, is_toml, key, server)):
            return sorted({ln for ln, _ in block}) if block else [header]
        found.extend(span)
    return sorted(set(found)) if found else [header]


def _parsed_mcp_sources(
    texts: dict[str, str],
) -> tuple[list[McpOccurrence], set[str]]:
    sources: list[McpOccurrence] = []
    present: set[str] = set()
    candidates = [(file, prov) for prov, file in PROVIDER_FILES.items()] + [
        (file, "agy") for file in sorted(texts) if is_plugin_mcp_path(file)
    ]
    for fname, provider in candidates:
        if (content := texts.get(fname)) is None:
            continue
        is_toml = fname.endswith(".toml")
        try:
            loaded = tomllib.loads(content) if is_toml else json.loads(content)
        except ValueError:
            continue
        key = "mcp_servers" if is_toml else "mcpServers"
        if not isinstance(loaded, dict) or not isinstance(
            servers := loaded.get(key), dict
        ):
            continue
        sources.append((fname, provider, content, servers))
        present.add(provider)
    return sources, present


def _compatible_for_provider(
    src_provider: str, target_provider: str, entry: JsonObject
) -> bool:
    if agy_plugins.is_disabled_entry(entry):
        return False
    if target_provider == "claude":
        return claude_server_from_peer(entry) is not None
    if target_provider == "codex":
        return codex_server_from_peer(entry) is not None
    if src_provider == "claude":
        return agy_plugins.agy_server_from_claude(entry) is not None
    return (
        True
        if src_provider != "codex"
        else agy_plugins.agy_server_from_codex(entry) is not None
    )


def _collect_mcp_occurrences(
    sources: list[McpOccurrence],
) -> dict[str, list[McpOccurrence]]:
    from mcp_setup import retired_server

    occurrences: dict[str, list[McpOccurrence]] = {}
    for fname, provider, content, servers in sources:
        for server, entry in servers.items():
            if not isinstance(entry, dict) or retired_server(server, entry):
                continue
            occurrences.setdefault(server, []).append((fname, provider, content, entry))
    return occurrences


def _mutually_comparable(p1: str, e1: JsonObject, p2: str, e2: JsonObject) -> bool:
    return p1 == p2 or (
        _compatible_for_provider(p1, p2, e1) and _compatible_for_provider(p2, p1, e2)
    )


def _format_mismatch_members(
    server: str, involved: list[tuple[str, str, JsonObject, str]]
) -> str:
    parts: list[str] = []
    for fname, content, entry, disp in involved:
        safe = disp.replace("(", "[").replace(")", "]")
        line_nos = _target_lines(fname, content, server, entry)
        parts.extend(f"{fname}:{ln}" for ln in line_nos[:-1])
        parts.append(f"{fname}:{line_nos[-1]} `{safe}`")
    return ", ".join(parts)


def _target_mismatch_hits(occurrences: dict[str, list[McpOccurrence]]) -> list[str]:
    hits: list[str] = []
    for server in sorted(occurrences):
        active = [
            (fname, provider, content, entry, target[0], target[1])
            for fname, provider, content, entry in occurrences[server]
            if not agy_plugins.is_disabled_entry(entry)
            and (target := canonical_target(entry)) is not None
        ]
        involved: list[tuple[str, str, JsonObject, str]] = []
        for idx, (f1, p1, c1, e1, k1, d1) in enumerate(active):
            if any(
                k1 != k2 and _mutually_comparable(p1, e1, p2, e2)
                for j, (_, p2, _, e2, k2, _) in enumerate(active)
                if j != idx
            ):
                involved.append((f1, c1, e1, d1))
        if len(involved) >= 2:
            members = _format_mismatch_members(server, involved)
            hits.append(f"server `{server}` differs across providers ({members})")
    return hits


def _eligible_missing_sources(
    items: list[McpOccurrence], providers_with: set[str], target_provider: str
) -> list[tuple[str, str, JsonObject]]:
    if target_provider == "agy" and "claude" in providers_with:
        items = [item for item in items if item[1] == "claude"]
    return [
        (fname, content, entry)
        for fname, provider, content, entry in items
        if _compatible_for_provider(provider, target_provider, entry)
    ]


def _missing_provider_hits(
    occurrences: dict[str, list[McpOccurrence]], present_providers: set[str]
) -> list[str]:
    hits: list[str] = []
    for server in sorted(occurrences):
        items = occurrences[server]
        providers_with = {provider for _, provider, _, _ in items}
        for target_provider in ("claude", "codex", "agy"):
            if (
                target_provider not in present_providers
                or target_provider in providers_with
            ):
                continue
            eligible = _eligible_missing_sources(items, providers_with, target_provider)
            if not eligible:
                continue
            target_file = PROVIDER_FILES[target_provider]
            if len(eligible) == 1:
                fname, content, entry = eligible[0]
                lno = _target_lines(fname, content, server, entry)[0]
                hits.append(
                    f"{fname}:{lno} server `{server}` is missing from {target_file}"
                )
            else:
                sources = ", ".join(
                    f"{fname}:{_target_lines(fname, content, server, entry)[0]}"
                    for fname, content, entry in eligible
                )
                hits.append(
                    f"server `{server}` is missing from {target_file} ({sources})"
                )
    return hits


def _double_transport_hits(sources: list[McpOccurrence]) -> list[str]:
    """Each Codex entry with both transport keys: Codex refuses its whole config for it, also for a switched-off entry or an empty value."""
    return [
        f"{fname}:{_transport_line(content, server)} server `{server}` has both "
        "`command` and `url`, and Codex cannot load such an entry; keep only one of them"
        for fname, provider, content, servers in sources
        if provider == "codex"
        for server, entry in servers.items()
        if isinstance(entry, dict) and "command" in entry and "url" in entry
    ]


def _transport_line(content: str, server: str) -> int:
    header, block = _toml_server_block(content, content.splitlines(), server)
    return next(iter(_field_span(block, True, "url", server)), header)


def mcp_drift_hits(texts: dict[str, str], root: Path | None = None) -> list[str]:
    """Detect a Codex entry with two transports, then target/version mismatches and missing compatible MCP entries across present providers."""
    sources, present_providers = _parsed_mcp_sources(texts)
    hits = _double_transport_hits(sources) + agy_plugins.join_hits(root, sources)
    if len(sources) < 2:
        return hits
    occurrences = _collect_mcp_occurrences(sources)
    hits.extend(_target_mismatch_hits(occurrences))
    if len(present_providers) >= 2:
        hits.extend(_missing_provider_hits(occurrences, present_providers))
    return hits
