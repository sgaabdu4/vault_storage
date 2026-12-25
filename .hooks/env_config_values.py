"""HE-ENV-CONFIG: strict JSON parsing, URL/loopback checks and key classification; secret key and value checks live in secret_text."""

from __future__ import annotations

import ipaddress
import json
import math
import re
import socket
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from env_config_names import ENV_DIR, PRODUCTION
from project_files import is_link, name_path
from secret_text import (
    SCHEME_RE,
    KeyPath,
    is_secret_value,
    key_words,
    parse_url_safe,
)

SECRET_VALUE = "stores a secret value at"
SECRET_KEY = "stores secret key"
TRACKED_LOCAL_ENV = "must stay untracked and gitignored; never commit local env files"
SECRET_FINDINGS = (SECRET_VALUE, SECRET_KEY, TRACKED_LOCAL_ENV)
MAX_JSON_DEPTH = 64

STRIPE_TEST_KEY_RE = re.compile(r"^(?:pk|rk)_test_")
STRIPE_LIVE_KEY_RE = re.compile(r"^pk_live_")
PLACEHOLDER_RE = re.compile(
    r"^(?:TODO|FIXME|TBD|CHANGEME|REPLACE[-_]?ME|PLACEHOLDER|YOUR[_-].*|<[^<>\n]+>)$",
    re.IGNORECASE,
)
PLACEHOLDER_HOST_RE = re.compile(r"<[^<>\n]+>")
BARE_DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,24}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)$",
    re.IGNORECASE,
)
HOST_KEY_WORDS = frozenset(
    {"host", "hostname", "domain", "origin", "url", "uri", "endpoint"}
)
SHARED_API_ROOT_KEYS = frozenset({"apiurl", "baseurl", "endpoint"})
PROJECT_ID_KEYS = frozenset(
    {"projectid", "projectref", "tenantid", "accountid", "appid"}
)
ISOLATING_KEY_COMPOUNDS = frozenset(
    [
        "appurl",
        "siteurl",
        "weburl",
        "frontendurl",
        "baseurl",
        "apiurl",
        "origin",
        "domain",
        "hostname",
        "webhookurl",
        "callbackurl",
        "redirecturl",
        "redirecturi",
        "supabaseurl",
        "projectid",
        "projectref",
        "siteid",
        "appid",
        "wabaid",
        "phonenumberid",
        "measurementid",
        "workername",
        "publishablekey",
        "anonkey",
        "vapidpublickey",
        "sitekey",
    ]
)
PER_PROJECT_HOST_RE = re.compile(
    r"(?:\.supabase\.co|\.workers\.dev|\.pages\.dev|\.vercel\.app|"
    r"\.netlify\.app|\.fly\.dev|\.run\.app|\.firebaseapp\.com|\.web\.app)$",
    re.IGNORECASE,
)
DEFAULT_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21}

type FlatEnv = dict[KeyPath, tuple[str, object]]


def escape_unsafe_chars(text: str) -> str:
    """Escape control characters and lone UTF-16 surrogates for safe diagnostics."""
    if not any(
        0xD800 <= ord(ch) <= 0xDFFF or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text
    ):
        return text
    return "".join(
        f"\\u{ord(ch):04x}"
        if 0xD800 <= ord(ch) <= 0xDFFF or ord(ch) < 0x20 or ord(ch) == 0x7F
        else ch
        for ch in text
    )


def has_symlink_component(root: Path, name: str) -> bool:
    """True when `name` or any parent directory under `root` is a symlink."""
    parts = [part for part in name_path(name).parts if part != "."]
    return any(is_link(root, "/".join(parts[:end])) for end in range(1, len(parts) + 1))


def _reject_json_constant(constant: str) -> object:
    raise ValueError(f"unsupported JSON constant {constant}")


def _unique_json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key in JSON object")
        result[key] = value
    return result


def _has_lone_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _check_json_structure(root_value: object) -> str | None:
    stack: list[tuple[object, int]] = [(root_value, 0)]
    while stack:
        value, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            return f"exceeds maximum nesting depth ({MAX_JSON_DEPTH})"
        if isinstance(value, str) and _has_lone_surrogate(value):
            return "contains an invalid UTF-16 surrogate"
        if isinstance(value, float) and not math.isfinite(value):
            return "holds a non-finite number"
        if isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
        elif isinstance(value, dict):
            for key, item in value.items():
                if isinstance(key, str) and _has_lone_surrogate(key):
                    return "contains an invalid UTF-16 surrogate"
                stack.append((item, depth + 1))
    return None


def load_env_json(path: str, text: str) -> tuple[dict[str, object] | None, list[str]]:
    """Parse one `environments/<name>.json` string strictly as a non-empty JSON object."""
    try:
        parsed = json.loads(
            text,
            parse_constant=_reject_json_constant,
            object_pairs_hook=_unique_json_pairs,
        )
    except json.JSONDecodeError as error:
        return None, [
            f"{path}:1 is not valid JSON (line {error.lineno} column {error.colno}: {error.msg})"
        ]
    except (ValueError, RecursionError) as error:
        return None, [f"{path}:1 is not valid JSON ({escape_unsafe_chars(str(error))})"]
    if not isinstance(parsed, dict):
        return None, [f"{path}:1 must hold a JSON object"]
    if not parsed:
        return None, [f"{path}:1 must not be empty"]
    if struct_error := _check_json_structure(parsed):
        return None, [f"{path}:1 {struct_error}"]
    return parsed, []


def json_type(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    return "object"


def flatten_json(data: dict[str, object], prefix: KeyPath = ()) -> FlatEnv:
    """Flatten nested JSON objects to tuple leaf key paths with `(type_name, value)`."""
    leaves: FlatEnv = {}
    for key, value in data.items():
        path = (*prefix, key)
        if isinstance(value, dict):
            if not value:
                leaves[path] = ("object", {})
            else:
                leaves.update(flatten_json(value, path))
        else:
            leaves[path] = (json_type(value), value)
    return leaves


def find_leaf(
    leaves: dict[tuple[str, ...], tuple[str, object]], *options: set[str]
) -> tuple[str, str] | None:
    """The first text leaf whose key path holds every word of an option, options in order."""
    words = {
        path: {word for part in path for word in key_words(part)} for path in leaves
    }
    for option in options:
        for path, (_, value) in leaves.items():
            if option <= words[path] and isinstance(value, str) and value:
                return ".".join(path), value
    return None


def deployed_url(root: Path, *options: set[str]) -> str | None:
    """The first matching http(s) URL in the deployed environment's file, then in staging's."""
    for name in (PRODUCTION, "staging"):
        try:
            data = json.loads((root / ENV_DIR / f"{name}.json").read_text())
        except (OSError, ValueError):
            continue
        found = (
            find_leaf(flatten_json(data), *options) if isinstance(data, dict) else None
        )
        if found is None:
            continue
        parts = urlsplit(found[1])
        if parts.scheme in {"http", "https"} and parts.hostname:
            return found[1]
    return None


def display_key(key_path: KeyPath) -> str:
    return ".".join(
        "<redacted-key>" if is_secret_value(part) else escape_unsafe_chars(part)
        for part in key_path
    )


def raw_url_authority(text: str) -> str | None:
    candidate = f"https:{text}" if text.startswith("//") else text
    if not SCHEME_RE.match(candidate):
        return None
    after = candidate.split("://", 1)[1]
    end = min(
        (pos for sep in "/?#" if (pos := after.find(sep)) >= 0),
        default=len(after),
    )
    return after[:end]


def parse_valid_port(port_part: str) -> int | None:
    if not (port_part and port_part.isascii() and port_part.isdigit()):
        return None
    trimmed = port_part.lstrip("0")
    if not trimmed or len(trimmed) > 5:
        return None
    val = int(trimmed)
    return val if 1 <= val <= 65535 else None


def _parse_ipv4_shorthand(host: str) -> ipaddress.IPv4Address | None:
    if not host or not host.isascii() or "/" in host:
        return None
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except OSError:
        return None


def is_loopback_host(host: str) -> bool:
    """True for localhost, *.localhost, IPv4/IPv6 loopback, 0.0.0.0, IPv4-mapped IPv6, and shorthand IPv4."""
    clean = host.strip()
    if clean.startswith("[") and clean.endswith("]"):
        clean = clean[1:-1]
    clean = clean.rstrip(".").lower()
    if not clean:
        return False
    if clean == "localhost" or clean.endswith(".localhost"):
        return True
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        addr4 = _parse_ipv4_shorthand(clean)
        return addr4 is not None and (addr4.is_loopback or addr4.is_unspecified)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        mapped = addr.ipv4_mapped
        return mapped.is_loopback or mapped.is_unspecified
    return addr.is_loopback or addr.is_unspecified


def bare_host_candidate(key_path: KeyPath, text: str) -> str | None:
    if not key_path or any(ch.isspace() for ch in text) or "/" in text:
        return None
    if not (set(key_words(key_path[-1])) & HOST_KEY_WORDS):
        return None
    if text.startswith("[") and "]" in text:
        host_part, rest = text[1:].split("]", 1)
        if not rest or (
            rest.startswith(":") and parse_valid_port(rest[1:]) is not None
        ):
            return host_part
        return None
    if text.count(":") == 1:
        host_part, port_part = text.split(":", 1)
        return host_part if parse_valid_port(port_part) is not None else None
    return text


def canonical_url_and_host(text: str) -> tuple[str | None, str | None]:
    """Return `(canonical_url, lowercase_host)` for valid URLs."""
    stripped = text.strip()
    scheme, host, port, _, _, malformed = parse_url_safe(stripped)
    if malformed or not scheme or not host:
        return None, None
    clean_host = host.rstrip(".").lower()
    if ":" in clean_host:
        try:
            clean_host = str(ipaddress.IPv6Address(clean_host))
        except ValueError:
            pass
        host_part = f"[{clean_host}]"
    else:
        if (ipv4 := _parse_ipv4_shorthand(clean_host)) is not None:
            clean_host = str(ipv4)
        host_part = clean_host
    candidate = f"https:{stripped}" if stripped.startswith("//") else stripped
    parsed = urlsplit(candidate)
    port_part = (
        f":{port}" if port is not None and port != DEFAULT_PORTS.get(scheme) else ""
    )
    path_part = parsed.path.rstrip("/")
    query_part = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{host_part}{port_part}{path_part}{query_part}", clean_host


def canonical_bare_domain(value: str) -> str | None:
    """Return lowercase bare DNS hostname (without trailing dot or port) when `value` is a bare domain."""
    stripped = value.strip()
    if not stripped or any(ch.isspace() for ch in stripped) or "/" in stripped:
        return None
    cand = stripped
    if cand.count(":") == 1:
        host_part, port_part = cand.split(":", 1)
        if parse_valid_port(port_part) is None:
            return None
        cand = host_part
    cand = cand.rstrip(".").lower()
    return cand if BARE_DOMAIN_RE.fullmatch(cand) else None


def per_project_hosts(value: str) -> list[str]:
    """Return lowercase per-project vendor hosts from a URL or bare host[:port]."""
    stripped = value.strip()
    if not stripped:
        return []
    _, host = canonical_url_and_host(stripped)
    if host and PER_PROJECT_HOST_RE.search(host):
        return [host]
    cand = canonical_bare_domain(stripped)
    return [cand] if cand and PER_PROJECT_HOST_RE.search(cand) else []


def is_isolating_key(key_path: KeyPath) -> bool:
    """True when a key identifies an environment-specific host, project, or public key."""
    if not key_path:
        return False
    words = key_words(key_path[-1])
    if "".join(words) in ISOLATING_KEY_COMPOUNDS:
        return True
    if len(words) >= 2 and "".join(words[-2:]) in ISOLATING_KEY_COMPOUNDS:
        return True
    return words[-1:] == ["domain"]


def _batch_base_blobs(
    root: Path, base: str, paths: list[str]
) -> tuple[set[str], dict[str, str]]:
    import subprocess

    payload = "".join(f"{base}:{path}\n" for path in paths).encode()
    done = subprocess.run(
        ["git", "-c", "core.fsmonitor=", "cat-file", "--batch"],
        cwd=root,
        input=payload,
        capture_output=True,
        check=True,
    )
    out = done.stdout
    pos = 0
    present: set[str] = set()
    decoded: dict[str, str] = {}
    for path in paths:
        end = out.index(b"\n", pos)
        header = out[pos:end].decode("utf-8", errors="replace")
        pos = end + 1
        if header.endswith(" missing"):
            continue
        parts = header.rsplit(" ", 2)
        size = int(parts[2])
        raw = out[pos : pos + size]
        pos += size + 1
        if parts[1] == "blob":
            present.add(path)
            try:
                decoded[path] = raw.decode("utf-8")
            except UnicodeDecodeError:
                pass
    return present, decoded


def load_base_envs(
    root: Path,
    base: str,
    paths: list[str],
    valid_stem: Callable[[str], object],
) -> tuple[set[str], dict[str, FlatEnv]]:
    """Read and parse valid `environments/<name>.json` blobs from `base` in one git cat-file call."""
    present, decoded = _batch_base_blobs(root, base, paths)
    parsed: dict[str, FlatEnv] = {}
    for path, text in sorted(decoded.items()):
        stem = PurePosixPath(path).stem
        if valid_stem(stem):
            data, _ = load_env_json(path, text)
            if data is not None:
                parsed[stem] = flatten_json(data)
    return present, parsed


SCHEMA_SUFFIX = ".schema.json"


def is_schema_file(name: str) -> bool:
    base = PurePosixPath(name).name.lower()
    return base == "schema.json" or base.endswith(SCHEMA_SUFFIX)


def env_json_files(names: list[str]) -> list[str]:
    """Direct `environments/*.json` files (excluding schemas)."""
    return sorted(
        name
        for name in names
        if name.startswith(f"{ENV_DIR}/")
        and name.count("/") == 1
        and name.endswith(".json")
        and not is_schema_file(name)
    )
