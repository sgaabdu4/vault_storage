"""Validate and sync Antigravity plugin MCP bundles (.agents/plugins/<name>/)."""

import json
import math
import os
import subprocess
import tomllib
from contextlib import suppress
from pathlib import Path

from gate_config import JsonObject, JsonValue, json_file
from project_files import read_project_file

AGY_AUTH_PROVIDER = "google_credentials"
CODEX_DEFAULT_STARTUP_TIMEOUT = 10
CODEX_DEFAULT_TOOL_TIMEOUT = 60

AGY_PLUGIN_HEADER = (
    "Antigravity plugin MCP: Each `.agents/plugins/<name>/` bundle with "
    "`mcp_config.json` needs a valid `plugin.json`, Antigravity's native schema "
    "(no `type` field, no `${PLUGIN_ROOT}` in `command`), no committed secrets, "
    "and an executable relative launcher matching `.mcp.json` / `.codex/config.toml`."
)
PLUGINS_ROOT = ".agents/plugins"
MANIFEST_NAMES = (
    "plugin.json",
    ".antigravity-plugin/plugin.json",
    ".gemini-plugin/plugin.json",
)
SECRET_ENV_PARTS = (
    "API_KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PRIVATE_KEY",
    "ACCESS_KEY",
    "CREDENTIALS",
)
SECRET_HEADERS = frozenset(
    {"authorization", "x-api-key", "apikey", "x-auth-token", "cookie"}
)
SECRET_ENV_FINDING = "embeds secret env `"
SECRET_HEADER_FINDING = "embeds sensitive header `"
PLUGIN_SECRET_FINDINGS = (SECRET_ENV_FINDING, SECRET_HEADER_FINDING)
JOIN_FINDING = "Codex joins the two in a project that it trusts"
CLAUDE_OAUTH_KEYS = frozenset({"clientId", "callbackPort"})
UNEXPANDED_COMMAND_VARS = ("${PLUGIN_ROOT}", "${PLUGIN_DATA}")


def _contains_plugin_var(value: JsonValue) -> bool:
    if isinstance(value, str):
        return any(var in value for var in UNEXPANDED_COMMAND_VARS)
    if isinstance(value, list):
        return any(_contains_plugin_var(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_plugin_var(item) for item in value.values())
    return False


def uses_plugin_vars(settings: JsonObject) -> bool:
    return any(
        _contains_plugin_var(settings[key])
        for key in (
            "command",
            "args",
            "env",
            "cwd",
            "url",
            "serverUrl",
            "headers",
            "http_headers",
        )
        if key in settings
    )


def plugin_dirs(root: Path) -> list[Path]:
    """Direct plugin subdirectories contained inside `.agents/plugins/`."""
    base = root / PLUGINS_ROOT
    if not base.is_dir() or base.is_symlink():
        return []
    resolved_root = root.resolve()
    dirs: list[Path] = []
    for entry in sorted(base.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not entry.is_dir():
            continue
        if not entry.resolve().is_relative_to(resolved_root):
            continue
        dirs.append(entry)
    return dirs


def plugin_mcp_files(root: Path) -> list[str]:
    """Relative POSIX paths to every `.agents/plugins/<name>/mcp_config.json`."""
    resolved_root = root.resolve()
    found: list[str] = []
    for folder in plugin_dirs(root):
        cfg = folder / "mcp_config.json"
        if (
            cfg.is_file()
            and not cfg.is_symlink()
            and cfg.resolve().is_relative_to(resolved_root)
        ):
            found.append(cfg.relative_to(root).as_posix())
    return found


def _find_manifest(folder: Path) -> Path | None:
    for rel in MANIFEST_NAMES:
        candidate = folder / rel
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def _manifest_errors(root: Path, folder: Path, has_mcp: bool) -> list[str]:
    rel_dir = folder.relative_to(root).as_posix()
    manifest = _find_manifest(folder)
    if manifest is None:
        if has_mcp:
            return [
                (
                    f"{rel_dir}/mcp_config.json has no `plugin.json`; Antigravity skips "
                    "a plugin folder without a manifest"
                )
            ]
        return []
    rel_manifest = manifest.relative_to(root).as_posix()
    try:
        parsed = read_project_file(manifest, root)
    except (OSError, TypeError, ValueError) as error:
        return [f"{rel_manifest} is invalid: {error}"]
    name = parsed.get("name")
    if not isinstance(name, str) or not name.strip():
        return [f'{rel_manifest} must declare a non-empty string "name"']
    return []


def _is_env_ref(token: str) -> bool:
    if not (token.startswith("${") and token.endswith("}")):
        return False
    inner = token[2:-1]
    return (
        bool(inner)
        and inner.isascii()
        and (inner[0].isalpha() or inner[0] == "_")
        and all(ch.isalnum() or ch == "_" for ch in inner)
    )


def _is_proxy_placeholder(value: str) -> bool:
    parts = value.strip().split()
    if not parts or len(parts) > 2 or (len(parts) == 2 and not parts[0].isalpha()):
        return False
    return _is_env_ref(parts[-1])


def _is_secret_header(key: str, value: JsonValue) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    lower = key.lower()
    return lower in SECRET_HEADERS or (
        lower == "proxy-authorization" and not _is_proxy_placeholder(value)
    )


def _secret_errors(rel_cfg: str, server: str, entry: JsonObject) -> list[str]:
    hits: list[str] = []
    env = entry.get("env")
    if isinstance(env, dict):
        for key, value in sorted(env.items()):
            upper = key.upper()
            if (
                isinstance(value, str)
                and value.strip()
                and any(part in upper for part in SECRET_ENV_PARTS)
            ):
                hits.append(
                    f"{rel_cfg} server `{server}` {SECRET_ENV_FINDING}{key}`; load "
                    "secrets from a gitignored env file inside a repository launcher"
                )
    headers = entry.get("headers")
    if isinstance(headers, dict):
        for key, value in sorted(headers.items()):
            if _is_secret_header(key, value):
                hits.append(
                    f"{rel_cfg} server `{server}` {SECRET_HEADER_FINDING}{key}`; "
                    "never commit credentials in tracked MCP config"
                )
    return hits


def _command_errors(
    root: Path,
    rel_cfg: str,
    server: str,
    entry: JsonObject,
    peer_launchers: dict[str, str],
) -> list[str]:
    from mcp_setup import repository_launcher

    hits: list[str] = []
    command = entry.get("command")
    url = entry.get("url") or entry.get("serverUrl")
    if command and url:
        hits.append(
            f'{rel_cfg} server `{server}` sets both "command" and "url"; pick one transport'
        )
    if isinstance(command, str):
        if any(var in command for var in UNEXPANDED_COMMAND_VARS):
            hits.append(
                f"{rel_cfg} server `{server}` uses `${{PLUGIN_ROOT}}`/`${{PLUGIN_DATA}}` "
                'in "command"; Antigravity only expands them in "args", "env" and "cwd"'
            )
        elif command.startswith("./") and repository_launcher(root, command) is None:
            hits.append(
                f"{rel_cfg} server `{server}` points to missing or non-executable "
                f"launcher `{command}`"
            )
    expected = peer_launchers.get(server)
    if expected and command != expected:
        hits.append(
            f"{rel_cfg} server `{server}` uses `{command or url or ''}` instead of "
            f"the repository launcher `{expected}` configured in `.mcp.json`/`.codex/config.toml`"
        )
    return hits


def valid_oauth_client_id(oauth: JsonObject) -> bool:
    if "clientId" not in oauth:
        return True
    client_id = oauth["clientId"]
    return isinstance(client_id, str) and bool(client_id.strip())


def valid_agy_oauth(value: JsonValue) -> JsonObject | None:
    if not isinstance(value, dict) or not value or not valid_oauth_client_id(value):
        return None
    return dict(value)


def valid_claude_oauth(value: JsonValue) -> JsonObject | None:
    valid = valid_agy_oauth(value)
    if valid is None or not (valid.keys() <= CLAUDE_OAUTH_KEYS):
        return None
    if "callbackPort" in valid and (
        isinstance(port := valid["callbackPort"], bool)
        or not isinstance(port, int)
        or port <= 0
    ):
        return None
    return valid


def _agy_oauth_errors(rel_cfg: str, server: str, entry: JsonObject) -> list[str]:
    hits: list[str] = []
    if "authProviderType" in entry and entry["authProviderType"] != AGY_AUTH_PROVIDER:
        hits.append(
            f'{rel_cfg} server `{server}` sets invalid "authProviderType"; '
            f'Antigravity only accepts "{AGY_AUTH_PROVIDER}"'
        )
    if "oauth" in entry:
        oauth = entry["oauth"]
        if not isinstance(oauth, dict) or not valid_oauth_client_id(oauth):
            hits.append(
                f'{rel_cfg} server `{server}` sets invalid "oauth.clientId"; '
                "Antigravity requires a non-empty string"
            )
    return hits


def _server_errors(
    root: Path,
    rel_cfg: str,
    servers: JsonObject,
    peer_launchers: dict[str, str],
) -> list[str]:
    from mcp_setup import retired_server
    from supabase_setup import reject_unsafe_supabase_mcp

    hits: list[str] = []
    try:
        reject_unsafe_supabase_mcp(servers, rel_cfg)
    except ValueError as error:
        hits.append(str(error))
    for server, entry in sorted(servers.items()):
        if not isinstance(entry, dict):
            hits.append(f"{rel_cfg} server `{server}` must be a JSON object")
            continue
        if retired_server(server, entry):
            hits.append(
                f"{rel_cfg} server `{server}` is a retired integration; remove it"
            )
            continue
        if "type" in entry:
            hits.append(
                f'{rel_cfg} server `{server}` sets unknown field "type"; Antigravity '
                'infers transport from "command" or "url"'
            )
        hits.extend(_agy_oauth_errors(rel_cfg, server, entry))
        hits.extend(_secret_errors(rel_cfg, server, entry))
        hits.extend(_command_errors(root, rel_cfg, server, entry, peer_launchers))
    return hits


def _peer_launchers_from_texts(root: Path, texts: dict[str, str]) -> dict[str, str]:
    from mcp_setup import repository_launcher

    launchers: dict[str, str] = {}
    for name, section in (
        (".mcp.json", "mcpServers"),
        (".codex/config.toml", "mcp_servers"),
    ):
        if name not in texts:
            continue
        try:
            parsed = (
                tomllib.loads(texts[name])
                if name.endswith(".toml")
                else json.loads(texts[name])
            )
        except ValueError:
            continue
        servers: object = parsed.get(section) if isinstance(parsed, dict) else None
        if not isinstance(servers, dict):
            continue
        for server, entry in servers.items():
            if isinstance(entry, dict) and (
                cmd := repository_launcher(root, entry.get("command"))
            ):
                launchers.setdefault(server, cmd)
    return launchers


def _peer_launchers_from_maps(
    root: Path,
    detected: dict[str, JsonObject],
    claude_servers: JsonObject,
    codex_servers: JsonObject,
) -> dict[str, str]:
    from mcp_setup import repository_launcher

    launchers: dict[str, str] = {}
    for mapping in (detected, claude_servers, codex_servers):
        for server, entry in mapping.items():
            if isinstance(entry, dict) and (
                cmd := repository_launcher(root, entry.get("command"))
            ):
                launchers.setdefault(server, cmd)
    return launchers


def _parse_mcp_config(root: Path, cfg: Path) -> tuple[JsonObject | None, str | None]:
    rel_cfg = cfg.relative_to(root).as_posix()
    try:
        parsed = read_project_file(cfg, root)
    except (OSError, TypeError, ValueError) as error:
        return None, f"{rel_cfg} is invalid: {error}"
    servers = parsed.get("mcpServers")
    if not isinstance(servers, dict):
        return None, f'{rel_cfg} must hold a JSON object under "mcpServers"'
    return servers, None


def agy_plugin_hits(root: Path, texts: dict[str, str]) -> list[str]:
    """Validate every tracked/present Antigravity plugin bundle under `.agents/plugins/`."""
    if not any(name.startswith(f"{PLUGINS_ROOT}/") for name in texts):
        return []
    peer_launchers = _peer_launchers_from_texts(root, texts)
    hits: list[str] = []
    for folder in plugin_dirs(root):
        cfg = folder / "mcp_config.json"
        has_mcp = cfg.is_file() and not cfg.is_symlink()
        if has_mcp and cfg.relative_to(root).as_posix() not in texts:
            continue
        hits.extend(_manifest_errors(root, folder, has_mcp))
        if not has_mcp:
            continue
        servers, err = _parse_mcp_config(root, cfg)
        if err is not None:
            hits.append(err)
            continue
        assert servers is not None
        hits.extend(
            _server_errors(
                root, cfg.relative_to(root).as_posix(), servers, peer_launchers
            )
        )
    return hits


def nonempty_str(value: JsonValue) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def string_list(value: JsonValue) -> list[JsonValue] | None:
    if (
        isinstance(value, list)
        and value
        and all(isinstance(item, str) for item in value)
    ):
        return list(value)
    return None


def string_dict(value: JsonValue) -> JsonObject | None:
    if (
        isinstance(value, dict)
        and value
        and all(isinstance(item, str) for item in value.values())
    ):
        return dict(value)
    return None


def timeout_seconds(value: JsonValue) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return value if isinstance(value, int) else math.ceil(value)


def is_disabled_entry(settings: JsonObject) -> bool:
    return (
        settings.get("disabled") is True
        or settings.get("enabled") is False
        or settings.get("enabledTools") == []
        or settings.get("enabled_tools") == []
    )


def copy_stdio_fields(source: JsonObject, target: JsonObject) -> None:
    if (args := string_list(source.get("args"))) is not None:
        target["args"] = args
    if (env := string_dict(source.get("env"))) is not None:
        target["env"] = env
    if (cwd := nonempty_str(source.get("cwd"))) is not None:
        target["cwd"] = cwd


def join_hits(
    root: Path | None, sources: list[tuple[str, str, str, JsonObject]]
) -> list[str]:
    """Each project Codex entry whose user entry holds the other transport: Codex joins the two in a trusted project and then loads no config. Only names are printed, because a value can hold a key."""
    single = [
        (name, content, server, "command" if "command" in entry else "url")
        for name, provider, content, servers in sources
        if provider == "codex"
        for server, entry in servers.items()
        if isinstance(entry, dict) and ("command" in entry) != ("url" in entry)
    ]
    if root is None or not single:
        return []
    home = os.environ.get("CODEX_HOME")
    try:
        user = Path(home) if home else Path.home() / ".codex"
        config = tomllib.loads((user / "config.toml").read_text())
    except (OSError, ValueError, RuntimeError):
        # No home folder, no such file, or a file that Codex cannot read either.
        return []
    servers = config.get("mcp_servers")
    if not isinstance(servers, dict):
        return []
    clashes = [
        (name, content, server, own, other)
        for name, content, server, own in single
        for other in ["url" if own == "command" else "command"]
        if isinstance(entry := servers.get(server), dict)
        and other in entry
        and own not in entry
    ]
    if not clashes or not _codex_trusts(config, root.resolve()):
        return []
    from mcp_sync import _transport_line

    label = "$CODEX_HOME/config.toml" if home else "~/.codex/config.toml"
    return [
        f"{name}:{_transport_line(content, server)} server `{server}` has `{own}` and "
        f"{label} gives the same server `{other}`; {JOIN_FINDING}, and then cannot load "
        "its config: use one transport in both files, or another name in one"
        for name, content, server, own, other in clashes
    ]


def _codex_trusts(config: JsonObject, root: Path) -> bool:
    """Whether Codex reads the project's config: the folder's own trust level decides, else that of the main checkout of its worktree."""
    projects = config.get("projects")
    if not isinstance(projects, dict):
        return False
    folders = [root]
    link = root / ".git"
    # A `.git` file that cannot be read names no main checkout.
    with suppress(OSError, ValueError):
        if link.is_file():
            gitdir = (root / link.read_text().removeprefix("gitdir:").strip()).resolve()
            if gitdir.parent.name == "worktrees" and len(gitdir.parents) > 2:
                folders.append(gitdir.parents[2])
    for folder in folders:
        entry = projects.get(str(folder))
        if isinstance(entry, dict) and "trust_level" in entry:
            return entry["trust_level"] == "trusted"
    return False


def peer_transport_target(settings: JsonObject) -> tuple[str, str] | None:
    transport = settings.get("type")
    if transport not in (None, "stdio", "http"):
        return None
    command = nonempty_str(settings.get("command"))
    url = nonempty_str(settings.get("url")) or nonempty_str(settings.get("serverUrl"))
    if transport is None and command and url:
        return None
    if command and transport in (None, "stdio"):
        return ("stdio", command)
    if url and transport in (None, "http"):
        return ("http", url)
    return None


def peer_base(
    settings: JsonValue, blocked_keys: tuple[str, ...]
) -> tuple[JsonObject, str, str] | None:
    if (
        not isinstance(settings, dict)
        or is_disabled_entry(settings)
        or uses_plugin_vars(settings)
        or settings.get("authProviderType") == AGY_AUTH_PROVIDER
        or any(bool(settings.get(key)) for key in blocked_keys)
    ):
        return None
    resolved = peer_transport_target(settings)
    return None if resolved is None else (settings, resolved[0], resolved[1])


def _copy_agy_common_fields(source: JsonObject, target: JsonObject) -> None:
    if isinstance(disabled := source.get("disabled"), bool):
        target["disabled"] = disabled
    for key in ("disabledTools", "enabledTools"):
        if (items := string_list(source.get(key))) is not None:
            target[key] = items
    if (timeout := timeout_seconds(source.get("timeoutSeconds"))) is not None:
        target["timeoutSeconds"] = timeout
    if isinstance(tools := source.get("tools"), dict) and tools:
        target["tools"] = dict(tools)


def _agy_stdio_from_claude(settings: JsonObject, command: str) -> JsonObject:
    mirrored: JsonObject = {"command": command}
    copy_stdio_fields(settings, mirrored)
    _copy_agy_common_fields(settings, mirrored)
    return mirrored


def _agy_http_from_claude(settings: JsonObject, url: str) -> JsonObject | None:
    if settings.get("headersHelper"):
        return None
    mirrored: JsonObject = {"url": url}
    if (headers := string_dict(settings.get("headers"))) is not None:
        mirrored["headers"] = headers
    _copy_agy_common_fields(settings, mirrored)
    if settings.get("authProviderType") == AGY_AUTH_PROVIDER:
        mirrored["authProviderType"] = AGY_AUTH_PROVIDER
    if (oauth := valid_agy_oauth(settings.get("oauth"))) is not None:
        mirrored["oauth"] = oauth
    return mirrored


def agy_server_from_claude(settings: JsonValue) -> JsonObject | None:
    if not isinstance(settings, dict) or settings.get("enabledTools") == []:
        return None
    resolved = peer_transport_target(settings)
    if resolved is None:
        return None
    kind, target = resolved
    return (
        _agy_stdio_from_claude(settings, target)
        if kind == "stdio"
        else _agy_http_from_claude(settings, target)
    )


def merge_codex_tool_filters(target: JsonObject, codex: JsonValue) -> None:
    if not isinstance(codex, dict):
        return
    if "enabledTools" not in target and codex.get("enabled_tools") == []:
        target["disabled"] = True
    for codex_key, agy_key in (
        ("disabled_tools", "disabledTools"),
        ("enabled_tools", "enabledTools"),
    ):
        if (
            agy_key not in target
            and (items := string_list(codex.get(codex_key))) is not None
        ):
            target[agy_key] = items


def _codex_timeout(settings: JsonObject) -> int | None:
    tool = timeout_seconds(settings.get("tool_timeout_sec"))
    startup = timeout_seconds(settings.get("startup_timeout_sec"))
    if tool is None and startup is None:
        return None
    return max(
        tool if tool is not None else CODEX_DEFAULT_TOOL_TIMEOUT,
        startup if startup is not None else CODEX_DEFAULT_STARTUP_TIMEOUT,
    )


def _agy_http_from_codex(settings: JsonObject, url: str) -> JsonObject | None:
    if (
        settings.get("bearer_token_env_var")
        or settings.get("env_http_headers")
        or settings.get("http_headers_helper")
    ):
        return None
    mirrored: JsonObject = {"url": url}
    if (headers := string_dict(settings.get("http_headers"))) is not None:
        mirrored["headers"] = headers
    return mirrored


def agy_server_from_codex(settings: JsonValue) -> JsonObject | None:
    if (
        not isinstance(settings, dict)
        or settings.get("enabled_tools") == []
        or settings.get("environment_id") not in (None, "", "local")
    ):
        return None
    command = nonempty_str(settings.get("command"))
    url = nonempty_str(settings.get("url"))
    if command and url:
        return None
    if command:
        stdio: JsonObject = {"command": command}
        copy_stdio_fields(settings, stdio)
        mirrored: JsonObject | None = stdio
    elif url:
        mirrored = _agy_http_from_codex(settings, url)
    else:
        return None
    if mirrored is None:
        return None
    if settings.get("enabled") is False:
        mirrored["disabled"] = True
    merge_codex_tool_filters(mirrored, settings)
    if (timeout := _codex_timeout(settings)) is not None:
        mirrored["timeoutSeconds"] = timeout
    return mirrored


def _mirrored_for_plugin(
    service: str, claude_servers: JsonObject, codex_servers: JsonObject
) -> JsonObject | None:
    from mcp_setup import retired_server
    from mcp_sync import entries_disagree

    claude_entry = claude_servers.get(service)
    if claude_entry is not None and not retired_server(service, claude_entry):
        mirrored = agy_server_from_claude(claude_entry)
        if mirrored is None:
            return None
        codex_entry = codex_servers.get(service)
        if codex_entry is not None and not retired_server(service, codex_entry):
            if (
                entries_disagree(claude_entry, codex_entry)
                and agy_server_from_codex(codex_entry) is not None
            ):
                return None
            merge_codex_tool_filters(mirrored, codex_entry)
        return mirrored
    codex_entry = codex_servers.get(service)
    if codex_entry is not None and not retired_server(service, codex_entry):
        return agy_server_from_codex(codex_entry)
    return None


def _plugin_fill_candidate(
    service: str,
    existing: JsonObject,
    detected: dict[str, JsonObject],
    peer_launchers: dict[str, str],
    claude_servers: JsonObject,
    codex_servers: JsonObject,
    pending: set[str],
    agy_defined: set[str],
) -> JsonObject | None:
    if service in existing:
        return None
    if service in detected:
        return detected[service]
    if service in agy_defined:
        return None
    if service in pending and service not in peer_launchers:
        return None
    return _mirrored_for_plugin(service, claude_servers, codex_servers)


def _sync_one_plugin(
    root: Path,
    folder: Path,
    changes: dict[str, str],
    detected: dict[str, JsonObject],
    peer_launchers: dict[str, str],
    claude_servers: JsonObject,
    codex_servers: JsonObject,
    pending: set[str],
    agy_defined: set[str],
) -> tuple[list[str], set[str]]:
    from mcp_setup import retired_server

    cfg = folder / "mcp_config.json"
    rel_cfg = cfg.relative_to(root).as_posix()
    has_mcp = cfg.is_file()
    if manifest_errs := _manifest_errors(root, folder, has_mcp):
        raise ValueError("; ".join(manifest_errs))
    current: JsonObject = read_project_file(cfg, root) if has_mcp else {}
    before = json.dumps(current)
    existing = current.setdefault("mcpServers", {})
    if not isinstance(existing, dict):
        raise TypeError(f"Conflicting MCP servers in {rel_cfg}; expected an object")
    for server in {k for k, v in existing.items() if retired_server(k, v)}:
        del existing[server]
    if errors := _server_errors(root, rel_cfg, existing, peer_launchers):
        raise ValueError("; ".join(errors))
    service = folder.name.lower()
    candidate = _plugin_fill_candidate(
        service,
        existing,
        detected,
        peer_launchers,
        claude_servers,
        codex_servers,
        pending,
        agy_defined,
    )
    if candidate is not None and not _server_errors(
        root, rel_cfg, {service: candidate}, peer_launchers
    ):
        existing[service] = candidate
    if json.dumps(current) != before:
        if current == {"mcpServers": {}}:
            return ([rel_cfg] if has_mcp else []), set()
        changes[rel_cfg] = json_file(root, current)
    return [], set(existing.keys())


def _existing_bundle_servers(root: Path, folders: list[Path]) -> set[str]:
    from mcp_setup import retired_server

    found: set[str] = set()
    for folder in folders:
        cfg = folder / "mcp_config.json"
        if not cfg.is_file():
            continue
        servers, _ = _parse_mcp_config(root, cfg)
        if servers is not None:
            found.update(k for k, v in servers.items() if not retired_server(k, v))
    return found


def sync_agy_plugins(
    root: Path,
    changes: dict[str, str],
    detected: dict[str, JsonObject],
    claude_servers: JsonObject,
    codex_servers: JsonObject,
    pending: set[str],
    agy_existing: set[str],
) -> tuple[list[str], set[str]]:
    """Validate, retire and sync Antigravity plugin MCP bundles during setup."""
    eligible = [
        folder
        for folder in plugin_dirs(root)
        if not is_git_ignored(root, f"{PLUGINS_ROOT}/{folder.name}/mcp_config.json")
        and not is_symlink_destination(
            root, f"{PLUGINS_ROOT}/{folder.name}/mcp_config.json"
        )
    ]
    if not eligible:
        return [], set()
    peer_launchers = _peer_launchers_from_maps(
        root, detected, claude_servers, codex_servers
    )
    all_bundle_servers = _existing_bundle_servers(root, eligible)
    retired: list[str] = []
    covered: set[str] = set()
    for folder in eligible:
        if _find_manifest(folder) is None and not (folder / "mcp_config.json").exists():
            continue
        plugin_retired, plugin_servers = _sync_one_plugin(
            root,
            folder,
            changes,
            detected,
            peer_launchers,
            claude_servers,
            codex_servers,
            pending,
            agy_existing | all_bundle_servers | covered,
        )
        retired.extend(plugin_retired)
        covered.update(plugin_servers)
    return retired, covered


def _git_tracked(root: Path, relative: str) -> bool:
    done = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", ":(literal)" + relative],
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return done.returncode == 0


def is_git_ignored(root: Path, name: str) -> bool:
    path = root / name
    if path.exists() or path.is_symlink():
        resolved = path.resolve()
        root_resolved = root.resolve()
        if not resolved.is_relative_to(root_resolved):
            return True
        target = resolved.relative_to(root_resolved).as_posix()
        if target != name:
            return not (_git_tracked(root, name) and _git_tracked(root, target))
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "--", name],
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if ignored.returncode == 1:
        return False
    if ignored.returncode != 0:
        return (root / ".git").exists()
    return not _git_tracked(root, name)


def is_symlink_destination(root: Path, name: str) -> bool:
    path = root / name
    while path != root:
        if path.is_symlink():
            return True
        path = path.parent
    return False


def read_agy_server_maps(root: Path) -> list[JsonObject]:
    maps: list[JsonObject] = []
    for name in (".agents/mcp_config.json", *plugin_mcp_files(root)):
        if is_git_ignored(root, name):
            continue
        path = root / name
        if not path.is_file():
            continue
        parsed = read_project_file(path, root)
        if isinstance(parsed, dict) and isinstance(
            found := parsed.get("mcpServers"), dict
        ):
            maps.append(found)
    return maps
