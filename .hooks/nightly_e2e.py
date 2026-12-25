"""Opt-in nightly staging E2E: config, CORS error checks, fingerprinting, confirm retry, scrubbing, workflow CLI, and repair-first gate."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import subprocess
import urllib.error
import urllib.parse as urlparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple, NotRequired, TypedDict, cast
from urllib.request import Request

import secret_text

DEFAULT_SCHEDULE = "0 3 * * *"
DEFAULT_LABEL = "nightly-e2e"
DEFAULT_MAX_ISSUES_PER_RUN = 5
MAX_CORS_PROBES = 10
MAX_ISSUE_PAGES = 5
CORS_PROBE_TIMEOUT = 10.0
DEFAULT_WORKFLOW = ".github/workflows/nightly-e2e.yml"

ALLOWED_METHODS = frozenset({"GET", "HEAD"})
PROD_ENV_NAMES = frozenset({"prod", "production", "live"})
INFRA_KINDS = frozenset(
    {"timeout", "infra-error", "network-timeout", "dns-error", "runner-error"}
)
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})
EXTRA_QUERY_KEYS = secret_text.URL_CREDENTIAL_PARAM_KEYS | frozenset(
    {"key", "auth", "code", "session", "email", "phone", "token_hash"}
)
ACAO = "access-control-allow-origin"
CORS_HEADERS = (
    ACAO,
    "access-control-allow-credentials",
    "access-control-allow-methods",
    "access-control-allow-headers",
    "vary",
)

FINGERPRINT_RE = re.compile(r"\bnightly-e2e:[0-9a-f]{12}\b")
NEXT_PAGE_LINK_RE = re.compile(r'^link:.*\brel="next"', re.IGNORECASE | re.MULTILINE)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,5}\)|\d{2,5})[\s.-]?\d{3,5}(?:[\s.-]?\d{3,5})?(?!\d)"
)
JWT_CANDIDATE_RE = re.compile(
    r"\b[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*\b"
)
HOME_PATH_RE = re.compile(r"(?:/Users/|/home/|C:\\Users\\)[^\s'\"`,;)]+")
URL_TEXT_PART = r"(?:\[redacted[^\]]*\]|\[[A-Za-z0-9_-]*\]|[^\s'\"<>)\]])"
URL_IN_TEXT_RE = re.compile(rf"https?://(?:\[[0-9a-fA-F:.]+\])?{URL_TEXT_PART}*")
REL_URL_QUERY_RE = re.compile(
    rf"(?<![A-Za-z0-9:/])/(?:\[redacted[^\]]*\]|[A-Za-z0-9._~/%-])+\?{URL_TEXT_PART}+"
)
SENSITIVE_PATH_SEG_RE = re.compile(
    r"(?i)(/(?:reset(?:-?password)?|password-?reset|verify(?:-?email)?|confirm(?:-?email)?|magic-?link|invite|invitations?|activate|activation|auth/callback|oauth/callback|unsubscribe|token|tokens|session|sessions)/)((?:\[redacted-secret\]|[^?#\s'\"<>)\]])+)"
)
STATIC_VERSION_SEG_RE = re.compile(r"^[a-z]{1,12}(?:-[a-z]{1,12})*[0-9]$")
PROVIDER_SLUG_RE = re.compile(r"[a-z]{2,12}(?:-[a-z][a-z0-9]{0,11})+")
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
CMD_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
KIND_SEP_RE = re.compile(r"[\s_]+")
SLASH_COLLAPSE_RE = re.compile(r"/{2,}")
JSON_SECRET_KEY = (
    r"(?:authorization|cookie|set-cookie|password|passwd|pwd|passphrase|secret|"
    r"token|jwt|api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"auth[_-]?token|client[_-]?secret|session(?:[_-]?id|[_-]?token)?|"
    r"private[_-]?key|csrf[_-]?token|x-api-key|"
    r"recipient(?:[_-]?name)?|(?:full|first|last)[_-]?name|"
    r"(?:street|shipping|billing)[_-]?address)"
)
HEADER_TAIL = r"[ \t]*:(?:[ \t]*[^\s#][^\r\n]*|[ \t]*(?:#[^\r\n]*)?(?:\r?\n[ \t]*-[ \t][^\r\n]*)*)"
JSON_DQ_VAL = r'(?:\\.|[^"\\\r\n])*'
JSON_SQ_VAL = r"(?:\\.|[^'\\\r\n])*"
ESC_JSON_BODY = r'(?:\\\\\\\\|\\\\\\"|\\\\[^"\\\r\n]|\\[^"\\\r\n]|[^"\\\r\n])*'
ADDRESS_OBJECT_RE = re.compile(
    r'"(?:street|shipping|billing)[_-]?address"\s*:\s*(?=[{\[])', re.IGNORECASE
)


def _build_json_scrub_subs() -> tuple[tuple[re.Pattern[str], str], ...]:
    k = JSON_SECRET_KEY
    out: list[tuple[re.Pattern[str], str]] = []
    for q, rq, v in (
        ('"', '"', JSON_DQ_VAL),
        ("'", "'", JSON_SQ_VAL),
        (r'\\"', r"\"", ESC_JSON_BODY),
    ):
        out.extend(
            (
                (
                    re.compile(rf"(?i)({q}{k}{q}\s*:\s*{q}){v}({q})"),
                    r"\1[redacted-secret]\2",
                ),
                (
                    re.compile(
                        rf"(?i)({q}{k}{q}\s*:\s*\[\s*){q}{v}{q}(?:\s*,\s*{q}{v}{q})*(\s*\])"
                    ),
                    rf"\1{rq}[redacted-secret]{rq}\2",
                ),
                (
                    re.compile(
                        rf"(?i)({q}name{q}\s*:\s*{q}{k}{q}\s*,\s*{q}value{q}\s*:\s*{q}){v}({q})"
                    ),
                    r"\1[redacted-secret]\2",
                ),
                (
                    re.compile(
                        rf"(?i)({q}value{q}\s*:\s*{q}){v}({q}\s*,\s*{q}name{q}\s*:\s*{q}{k}{q})"
                    ),
                    r"\1[redacted-secret]\2",
                ),
                (
                    re.compile(rf"(?i)(\[\s*{q}{k}{q}\s*,\s*{q}){v}({q}\s*\])"),
                    r"\1[redacted-secret]\2",
                ),
            )
        )
    header_name = rf"""\bname\s*:\s*['"]{k}['"]"""
    for quote, value in (('"', JSON_DQ_VAL), ("'", JSON_SQ_VAL)):
        out.extend(
            (
                (
                    re.compile(
                        rf"(?i)({header_name}\s*,\s*value\s*:\s*{quote}){value}({quote})"
                    ),
                    r"\1[redacted-secret]\2",
                ),
                (
                    re.compile(
                        rf"(?i)(\bvalue\s*:\s*{quote}){value}({quote}\s*,\s*{header_name})"
                    ),
                    r"\1[redacted-secret]\2",
                ),
            )
        )
    return tuple(out)


JSON_SCRUB_SUBS = _build_json_scrub_subs()
SECRET_PATS = (
    re.compile(r"""(?i)\b[a-z][a-z0-9+.-]*://[^:/@\s'"]+:[^/@\s'"]+@[^\s'"><)\]]+"""),
    re.compile(rf"(?i)\b{JSON_SECRET_KEY}{HEADER_TAIL}"),
    re.compile(r"(?i)\b(?:Bearer|Basic|Token)\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(
        secret_text.SECRET_WEBHOOK_URL_RE.pattern.removeprefix("^"), re.IGNORECASE
    ),
    re.compile(f"(?:{secret_text.SECRET_VALUE_RE.pattern})[A-Za-z0-9_.+/=-]*"),
    re.compile(
        r"\b" + secret_text.GOOGLE_API_KEY_RE.pattern.lstrip("^").rstrip("$") + r"\b"
    ),
)


CorsProbeSpec = TypedDict(
    "CorsProbeSpec",
    {
        "path": str,
        "origin": str,
        "method": NotRequired[str],
        "expected_statuses": NotRequired[list[int]],
    },
)
NightlyConfig = TypedDict(
    "NightlyConfig",
    {
        "enabled": bool,
        "url": str,
        "schedule": str,
        "label": str,
        "max_issues_per_run": int,
        "command": list[str],
        "cors_error_endpoints": list[CorsProbeSpec],
        "workflow": str,
        "environment": str,
    },
)


@dataclass(frozen=True)
class Finding:
    route: str
    kind: str
    url: str
    detail: str
    status: int | None = None
    cors_headers: dict[str, str] | None = None
    console_errors: tuple[str, ...] = ()
    network_summary: str = ""
    category: str = "product"


class OpenIssue(NamedTuple):
    number: int
    fingerprints: frozenset[str]


class ConfirmResult(NamedTuple):
    confirmed: list[Finding]
    transient_blips: list[Finding]
    infra_failures: list[Finding]


class FilingPlan(NamedTuple):
    to_file: list[tuple[str, Finding]]
    skipped_duplicates: list[tuple[str, Finding, int]]
    deferred_by_cap: list[tuple[str, Finding]]


class FilingResult(NamedTuple):
    filed: list[tuple[str, str]]
    skipped_duplicates: list[tuple[str, Finding, int]]
    deferred_by_cap: list[tuple[str, Finding]]


HeadersInput = Sequence[tuple[str, str]] | Mapping[str, str]
HttpOpener = Callable[[Request, float], tuple[int, HeadersInput]]


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _text(v: object, name: str, *, empty: bool = False) -> str:
    if not isinstance(v, str) or CONTROL_CHAR_RE.search(v):
        raise ValueError(f"nightly_e2e.{name}: single-line string required")
    out = v.strip()
    if not empty and not out:
        raise ValueError(f"nightly_e2e.{name}: nonempty string required")
    return out


def _flag(raw: Mapping[object, object], key: str, default: bool) -> bool:
    if type(val := raw.get(key, default)) is not bool:
        raise ValueError(f"nightly_e2e.{key}: boolean required")
    return val


def _is_secret_query_param(k: str, v: str, uv: str) -> bool:
    return (
        k.lower() in EXTRA_QUERY_KEYS
        or secret_text.is_secret_key((k,))
        or secret_text.is_secret_value(v, (k,))
        or secret_text.is_secret_value(uv, (k,))
        or bool(EMAIL_RE.search(uv))
    )


def _route_path(raw: object, name: str) -> str:
    path = _text(raw, name)
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "#" in path
        or any(c.isspace() for c in path)
    ):
        raise ValueError(
            f"nightly_e2e.{name}: single-host path starting with '/' required ({path!r})"
        )
    parts = urlparse.urlsplit(path)
    has_cred = (
        _has_embedded_secret(path)
        or _has_credential_path(parts.path)
        or any(
            _is_secret_query_param(k, v, urlparse.unquote(v))
            for k, v in urlparse.parse_qsl(parts.query, keep_blank_values=True)
        )
    )
    if has_cred:
        raise ValueError(
            f"nightly_e2e.{name}: unauthenticated probe path required (credential or secret segment/query forbidden)"
        )
    return path


def _is_non_public_ip(host: str) -> bool:
    try:
        return not ipaddress.ip_address(host.strip("[]")).is_global
    except ValueError:
        return False


def _has_embedded_secret(url: str) -> bool:
    dec = urlparse.unquote(url)
    return (
        secret_text.is_secret_value(url)
        or secret_text.is_secret_value(dec)
        or any(p.search(dec) for p in SECRET_PATS)
        or any(secret_text.is_jwt_token(m[0]) for m in JWT_CANDIDATE_RE.finditer(dec))
        or any(
            secret_text.is_secret_value(seg)
            for seg in urlparse.urlsplit(dec).path.split("/")
            if seg
        )
    )


def _hosted_url(raw: object, name: str) -> str:
    url = _text(raw, name)
    if _has_embedded_secret(url):
        raise ValueError(f"nightly_e2e.{name}: must not contain secrets")
    u = urlparse.urlsplit(url)
    if _has_credential_path(u.path):
        raise ValueError(f"nightly_e2e.{name}: path must not contain credentials")
    scheme, host, _, user, pwd, bad = secret_text.parse_url_safe(url)
    if bad or scheme != "https" or not host or user or pwd:
        raise ValueError(f"nightly_e2e.{name}: hosted https:// URL required")
    if u.query or u.fragment:
        raise ValueError(f"nightly_e2e.{name}: query strings and fragments forbidden")
    if host in LOCAL_HOSTS or host.endswith(".localhost") or _is_non_public_ip(host):
        raise ValueError(f"nightly_e2e.{name}: hosted target required, not local IP")
    return url.rstrip("/")


def _origin_of(url: str) -> str:
    u = urlparse.urlsplit(url)
    if not u.scheme or not u.hostname:
        return url.rstrip("/")
    scheme = u.scheme.lower()
    host = f"[{u.hostname.lower()}]" if ":" in u.hostname else u.hostname.lower()
    try:
        port = u.port
    except ValueError:
        return url.rstrip("/")
    default_port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    netloc = f"{host}:{port}" if port is not None and port != default_port else host
    return f"{scheme}://{netloc}"


def _bounded_int(raw: object, name: str, low: int, high: int) -> int:
    if not _is_int(raw):
        raise ValueError(f"nightly_e2e.{name}: whole number ({low}..{high}) required")
    if not (low <= (n := cast(int, raw)) <= high):
        raise ValueError(f"nightly_e2e.{name}: must be {low}..{high}")
    return n


def _cors_spec(item: object, base_origin: str) -> CorsProbeSpec:
    if not isinstance(item, dict):
        raise TypeError(
            "nightly_e2e.cors_error_endpoints: objects with path and origin required"
        )
    if bad := sorted(set(item) - set(CorsProbeSpec.__annotations__)):
        raise ValueError(f"nightly_e2e.cors_error_endpoints: unknown key {bad[0]!r}")
    origin = _origin_of(
        _hosted_url(item.get("origin"), "cors_error_endpoints[].origin")
    )
    if origin == base_origin:
        raise ValueError(
            "nightly_e2e.cors_error_endpoints[].origin: must be a cross-origin client origin, not nightly_e2e.url"
        )
    spec: CorsProbeSpec = {
        "path": _route_path(item.get("path"), "cors_error_endpoints[].path"),
        "origin": origin,
    }
    if "method" in item:
        method = _text(item["method"], "cors_error_endpoints[].method").upper()
        if method not in ALLOWED_METHODS:
            raise ValueError(
                f"nightly_e2e.cors_error_endpoints[].method: GET/HEAD only, got {method!r}"
            )
        spec["method"] = method
    if "expected_statuses" in item:
        codes = item["expected_statuses"]
        if not isinstance(codes, list) or not all(
            _is_int(c) and 400 <= cast(int, c) <= 599 for c in codes
        ):
            raise ValueError(
                "nightly_e2e.expected_statuses: 400..599 integers required"
            )
        spec["expected_statuses"] = [cast(int, c) for c in codes]
    return spec


def _config_lists(
    raw: Mapping[object, object], base_origin: str
) -> tuple[list[str], list[CorsProbeSpec]]:
    cmd, cors = raw.get("command", []), raw.get("cors_error_endpoints", [])
    if not isinstance(cmd, list) or not all(
        isinstance(p, str) and p.strip() and not CMD_CONTROL_CHAR_RE.search(p)
        for p in cmd
    ):
        raise ValueError("nightly_e2e.command: list of nonempty strings required")
    if any("${{" in p for p in cmd):
        raise ValueError(
            "nightly_e2e.command: literal arguments required (GitHub expressions forbidden)"
        )
    if not isinstance(cors, list):
        raise TypeError("nightly_e2e.cors_error_endpoints must be a list")
    if len(cors) > MAX_CORS_PROBES:
        raise ValueError(
            f"nightly_e2e.cors_error_endpoints: max {MAX_CORS_PROBES} endpoints per run (HE-SEND-LIMIT)"
        )
    return list(cmd), [_cors_spec(x, base_origin) for x in cors]


def validate_nightly_config(raw: object) -> NightlyConfig | None:
    """Validate optional `nightly_e2e` block in hard-eng.gates.json; None when disabled."""
    if not isinstance(raw, dict):
        raise TypeError("nightly_e2e must be a JSON object")
    if not _flag(raw, "enabled", True):
        return None
    if bad := sorted(set(raw) - set(NightlyConfig.__annotations__)):
        raise ValueError(f"nightly_e2e has unknown key {bad[0]!r}")
    import nightly_e2e_workflow as nwf

    fields = _text(raw.get("schedule", DEFAULT_SCHEDULE), "schedule").split()
    if not nwf.valid_cron(fields):
        raise ValueError("nightly_e2e.schedule: valid once-daily 5-field cron required")
    if len(label := _text(raw.get("label", DEFAULT_LABEL), "label")) > 50:
        raise ValueError("nightly_e2e.label: max 50 chars")
    wf = _text(raw.get("workflow", DEFAULT_WORKFLOW), "workflow")
    if not nwf.valid_workflow_path(wf):
        raise ValueError(
            "nightly_e2e.workflow: must be directly under .github/workflows/*.yml"
        )
    wf = nwf.canonical_workflow_path(wf)
    env = _text(raw.get("environment", ""), "environment", empty=True)
    if "${{" in env or "}}" in env:
        raise ValueError(
            "nightly_e2e.environment: literal staging environment name required (GitHub expressions forbidden)"
        )
    if env.lower() in PROD_ENV_NAMES:
        raise ValueError(
            "nightly_e2e.environment: production targets forbidden; use staging or sandbox"
        )
    url = _hosted_url(raw.get("url"), "url")
    cmd, cors = _config_lists(raw, _origin_of(url))
    cap_raw = raw.get("max_issues_per_run", DEFAULT_MAX_ISSUES_PER_RUN)
    return {
        "enabled": True,
        "url": url,
        "schedule": " ".join(fields),
        "label": label,
        "max_issues_per_run": _bounded_int(cap_raw, "max_issues_per_run", 1, 20),
        "command": cmd,
        "cors_error_endpoints": cors,
        "workflow": wf,
        "environment": env,
    }


def sync_nightly(root: Path, raw: object) -> NightlyConfig | None:
    from project_files import NIGHTLY_CONFIGS, NIGHTLY_UNCONFIGURED

    cfg = validate_nightly_config(raw)
    if NIGHTLY_UNCONFIGURED[0] == root:
        NIGHTLY_UNCONFIGURED[0] = None
    NIGHTLY_CONFIGS[root] = cfg
    return cfg


def load_nightly_config(root: Path) -> NightlyConfig | None:
    if not (path := root / "hard-eng.gates.json").is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return (
        validate_nightly_config(data["nightly_e2e"])
        if isinstance(data, dict) and "nightly_e2e" in data
        else None
    )


def _is_token_segment(seg: str, provider: bool) -> bool:
    if (
        not seg
        or seg == "[redacted-secret]"
        or (len(seg) < 20 and STATIC_VERSION_SEG_RE.fullmatch(seg))
        or (provider and len(seg) <= 24 and PROVIDER_SLUG_RE.fullmatch(seg))
    ):
        return False
    return (
        any(c.isdigit() or c.isupper() for c in seg)
        or len(seg) >= 20
        or secret_text.is_secret_value(seg)
    )


def _scrub_sensitive_path(m: re.Match[str]) -> str:
    prefix, tail = m.group(1), m.group(2)
    callback = prefix.lower().endswith(("auth/callback/", "oauth/callback/"))
    cleaned = [
        "[redacted-secret]" if _is_token_segment(seg, callback and i == 0) else seg
        for i, seg in enumerate(tail.split("/"))
    ]
    return prefix + "/".join(cleaned)


def _has_credential_path(path: str) -> bool:
    decoded = urlparse.unquote(path)
    return SENSITIVE_PATH_SEG_RE.sub(_scrub_sensitive_path, decoded) != decoded


def _scrub_addresses(text: str) -> str:
    if not ADDRESS_OBJECT_RE.search(text):
        return text
    decoder, cursor = json.JSONDecoder(), 0
    parts: list[str] = []
    for match in ADDRESS_OBJECT_RE.finditer(text):
        if (start := match.end()) < cursor:
            continue
        try:
            _, end = decoder.raw_decode(text, start)
        except ValueError:
            continue
        parts.extend((text[cursor:start], '"[redacted-secret]"'))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def _scrub_plain(text: str) -> str:
    text = _scrub_addresses(SENSITIVE_PATH_SEG_RE.sub(_scrub_sensitive_path, text))
    for pat, repl in JSON_SCRUB_SUBS:
        text = pat.sub(repl, text)
    for pat in SECRET_PATS:
        text = pat.sub("[redacted-secret]", text)
    text = JWT_CANDIDATE_RE.sub(
        lambda m: "[redacted-secret]" if secret_text.is_jwt_token(m[0]) else m[0], text
    )
    text = EMAIL_RE.sub("[redacted-email]", text)
    text = PHONE_RE.sub(
        lambda m: "[redacted-phone]" if sum(c.isdigit() for c in m[0]) >= 9 else m[0],
        text,
    )
    return HOME_PATH_RE.sub("[redacted-path]", text)


def _scrub_query(query: str, depth: int) -> str:
    pairs: list[tuple[str, str]] = []
    for k, v in urlparse.parse_qsl(query, keep_blank_values=True):
        uv = urlparse.unquote(v)
        if _is_secret_query_param(k, v, uv):
            cleaned = "[redacted]"
        elif depth < 2 and ("://" in uv or ("?" in uv and "=" in uv)):
            cleaned = (
                scrub_url(uv, _depth=depth + 1)
                if uv.startswith(("http://", "https://", "/"))
                else scrub_text(uv)
            )
        else:
            cleaned = _scrub_plain(uv)
        pairs.append((k, cleaned))
    return urlparse.urlencode(pairs)


def scrub_url(url: str, *, _depth: int = 0) -> str:
    if not (s := url.strip()):
        return ""
    if secret_text.SECRET_WEBHOOK_URL_RE.search(s):
        return "[redacted-secret]"
    try:
        u = urlparse.urlsplit(s)
    except ValueError:
        return _scrub_plain(urlparse.unquote(s))
    clean_path = _scrub_plain(urlparse.unquote(u.path))
    clean_query = _scrub_query(u.query, _depth) if u.query else ""
    if not u.scheme or not u.hostname:
        if u.query:
            return urlparse.urlunsplit(("", "", clean_path, clean_query, ""))
        return _scrub_plain(urlparse.unquote(s))
    host = f"[{u.hostname.lower()}]" if ":" in u.hostname else u.hostname.lower()
    try:
        port = u.port
    except ValueError:
        return _scrub_plain(urlparse.unquote(s))
    netloc = f"{host}:{port}" if port is not None else host
    return urlparse.urlunsplit((u.scheme.lower(), netloc, clean_path, clean_query, ""))


def scrub_text(text: str) -> str:
    out = URL_IN_TEXT_RE.sub(lambda m: scrub_url(m[0]), text)
    out = REL_URL_QUERY_RE.sub(lambda m: scrub_url(m[0]), out)
    return _scrub_plain(out)


def normalize_route(route: str) -> str:
    """Normalize and scrub a route or full URL into a stable path without query or fragment."""
    s = route.strip()
    if "://" in s or s.startswith("//"):
        try:
            path = urlparse.urlsplit(s).path or "/"
        except ValueError:
            path = s.split("#", 1)[0].split("?", 1)[0]
    else:
        path = s.split("#", 1)[0].split("?", 1)[0]
    out = SLASH_COLLAPSE_RE.sub("/", _scrub_plain(urlparse.unquote(path)))
    out = out if out.startswith("/") else "/" + out
    return out.rstrip("/") if len(out) > 1 else out


def normalize_kind(kind: str) -> str:
    return (
        KIND_SEP_RE.sub("-", scrub_text(kind.strip()).lower()).strip("-") or "unknown"
    )


def failure_fingerprint(route: str, kind: str) -> str:
    """Deterministic `nightly-e2e:<12-hex>` fingerprint from scrubbed route and error kind."""
    key = f"{normalize_route(route)}\0{normalize_kind(kind)}".encode()
    return f"nightly-e2e:{hashlib.sha256(key).hexdigest()[:12]}"


def extract_fingerprints(text: str) -> frozenset[str]:
    return frozenset(FINGERPRINT_RE.findall(text))


def _is_infra(f: Finding) -> bool:
    return f.category == "infra" or normalize_kind(f.kind) in INFRA_KINDS


def confirm_findings(
    initial: Sequence[Finding], rerun: Callable[[Finding], Finding | None]
) -> ConfirmResult:
    """Confirm failures with one retry pass; require the retry to reproduce the same product finding."""
    confirmed: list[Finding] = []
    blips: list[Finding] = []
    infra: list[Finding] = []
    for item in initial:
        latest = rerun(item)
        if latest is None:
            blips.append(item)
        elif _is_infra(latest):
            infra.append(latest)
        elif _is_infra(item) or failure_fingerprint(
            item.route, item.kind
        ) != failure_fingerprint(latest.route, latest.kind):
            blips.append(item)
        else:
            confirmed.append(latest)
    return ConfirmResult(confirmed, blips, infra)


def format_issue_title(f: Finding) -> str:
    return f"[nightly-e2e] {normalize_route(f.route)} {normalize_kind(f.kind)}"[:120]


def _format_cors_headers(status: int | None, headers: Mapping[str, str]) -> str:
    low = {k.lower(): scrub_text(v.strip()) for k, v in headers.items() if v.strip()}
    shown = [f"{k}: {low[k]}" for k in CORS_HEADERS if k in low]
    if status is not None and 400 <= status <= 599 and ACAO not in low:
        shown.append("Access-Control-Allow-Origin missing")
    return ", ".join(shown) if shown else "none"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 16] + "... [truncated]"


def format_issue_body(f: Finding) -> str:
    lines = [
        f"Fingerprint: {failure_fingerprint(f.route, f.kind)}",
        f"Route: {normalize_route(f.route)}",
        f"Rule: {normalize_kind(f.kind)}",
        f"Category: {'infra' if _is_infra(f) else 'product'}",
        f"URL: {_clip(scrub_url(f.url), 1000)}",
        *([f"HTTP status: {f.status}"] if f.status is not None else []),
        *(
            [f"CORS headers: {_format_cors_headers(f.status, f.cors_headers)}"]
            if f.cors_headers is not None
            else []
        ),
        f"Detail: {_clip(scrub_text(f.detail), 2000)}",
        *(
            [f"Network summary: {_clip(scrub_text(f.network_summary), 2000)}"]
            if f.network_summary.strip()
            else []
        ),
        *(
            [
                "Console errors:",
                *(f"- {_clip(scrub_text(e), 500)}" for e in f.console_errors[:10]),
            ]
            if f.console_errors
            else []
        ),
    ]
    return "\n".join(lines) + "\n"


def plan_issue_filings(
    confirmed: Sequence[Finding],
    open_issues: Sequence[OpenIssue],
    *,
    max_new: int = DEFAULT_MAX_ISSUES_PER_RUN,
    already_sent: int = 0,
) -> FilingPlan:
    existing = {fp: issue.number for issue in open_issues for fp in issue.fingerprints}
    budget, seen = max(0, max_new - max(0, already_sent)), set()
    to_file: list[tuple[str, Finding]] = []
    skipped: list[tuple[str, Finding, int]] = []
    deferred: list[tuple[str, Finding]] = []
    for item in confirmed:
        fp = failure_fingerprint(item.route, item.kind)
        if fp in existing:
            skipped.append((fp, item, existing[fp]))
        elif fp in seen:
            skipped.append((fp, item, 0))
        else:
            seen.add(fp)
            (to_file if len(to_file) < budget else deferred).append((fp, item))
    return FilingPlan(to_file, skipped, deferred)


def _gh_issue_items(
    root: Path, label: str | None, *, include_closed: bool, since: str = ""
) -> list[dict[object, object]]:
    from shipping import gh

    state = "all" if include_closed else "open"
    lbl = f"&labels={urlparse.quote(label, safe='')}" if label else ""
    extra = f"&since={since}" if since else ""
    ep = f"repos/{{owner}}/{{repo}}/issues?state={state}{lbl}{extra}&per_page=100"
    items: list[dict[object, object]] = []
    for page in range(1, MAX_ISSUE_PAGES + 1):
        headers, _, body = gh(root, "api", "--include", f"{ep}&page={page}").partition(
            "\n\n"
        )
        rows: object = json.loads(body)
        if not isinstance(rows, list):
            raise TypeError("GitHub issue listing must return a JSON list")
        items.extend(
            row for row in rows if isinstance(row, dict) and "pull_request" not in row
        )
        if not NEXT_PAGE_LINK_RE.search(headers):
            return items
    raise ValueError("Nightly E2E issue lookup exceeded the GitHub page budget")


def list_open_nightly_issues(root: Path, label: str = DEFAULT_LABEL) -> list[OpenIssue]:
    return [
        OpenIssue(
            cast(int, num),
            extract_fingerprints(f"{it.get('title') or ''}\n{it.get('body') or ''}"),
        )
        for it in _gh_issue_items(root, label, include_closed=False)
        if _is_int(num := it.get("number"))
    ]


def _count_sent_today(root: Path) -> int:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    items = _gh_issue_items(root, None, include_closed=True, since=f"{today}T00:00:00Z")
    return sum(
        1
        for row in items
        if str(row.get("created_at") or "").startswith(today)
        and (
            FINGERPRINT_RE.search(str(row.get("body") or ""))
            or str(row.get("title") or "").startswith("[nightly-e2e] ")
        )
    )


def create_nightly_issue(root: Path, label: str, title: str, body: str) -> str:
    from shipping import _GH_TIMEOUT, ShippingError

    cmd = [
        "gh",
        "issue",
        "create",
        "--label",
        label,
        "--title",
        title,
        "--body-file",
        "-",
    ]
    try:
        res = subprocess.run(
            cmd,
            cwd=root,
            input=body,
            capture_output=True,
            text=True,
            timeout=_GH_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired as err:
        raise ShippingError(f"gh timed out after {_GH_TIMEOUT:g} seconds") from err
    except OSError as err:
        raise ShippingError("gh query unavailable") from err
    if res.returncode != 0:
        reason = res.stderr.strip().rpartition("\n")[2]
        raise ShippingError(f"gh query failed: {reason}".removesuffix(": "))
    return res.stdout.strip()


def _ensure_gh_label(root: Path, label: str) -> None:
    from shipping import ShippingError, gh

    desc = "Automated nightly staging E2E failure"
    try:
        gh(root, "label", "create", label, "--description", desc, "--color", "d93f0b")
    except ShippingError as err:
        if "already exists" not in str(err).lower():
            raise


def file_nightly_issues(
    root: Path, config: NightlyConfig, confirmed: Sequence[Finding]
) -> FilingResult:
    if not confirmed:
        return FilingResult([], [], [])
    from shipping import ShippingError

    label = config["label"]
    plan = plan_issue_filings(
        confirmed,
        list_open_nightly_issues(root, label),
        max_new=config["max_issues_per_run"],
        already_sent=_count_sent_today(root),
    )
    if plan.to_file:
        _ensure_gh_label(root, label)
    filed: list[tuple[str, str]] = []
    errors: list[str] = []
    for fp, it in plan.to_file:
        try:
            url = create_nightly_issue(
                root, label, format_issue_title(it), format_issue_body(it)
            )
            filed.append((fp, url))
        except (ShippingError, OSError) as err:
            errors.append(f"{fp}: {_first_err_line(err)}")
    if errors:
        raise ShippingError(
            f"Nightly E2E issue creation failed for {len(errors)}/{len(plan.to_file)} finding(s): {'; '.join(errors)}"
        )
    return FilingResult(filed, plan.skipped_duplicates, plan.deferred_by_cap)


def _header_pairs(headers: HeadersInput) -> list[tuple[str, str]]:
    return list(headers.items()) if isinstance(headers, Mapping) else list(headers)


def _cors_header_dict(pairs: Sequence[tuple[str, str]]) -> dict[str, str]:
    grouped: dict[str, list[str]] = {}
    for k, v in pairs:
        if (lk := k.lower()) in CORS_HEADERS and (sv := v.strip()):
            grouped.setdefault(lk, []).append(sv)
    return {k: ", ".join(grouped[k]) for k in CORS_HEADERS if k in grouped}


def evaluate_cors_response(
    url: str,
    origin: str,
    status: int,
    headers: HeadersInput,
    *,
    serves_cors: bool = True,
    route: str | None = None,
) -> Finding | None:
    if not serves_cors or not (400 <= status <= 599):
        return None
    pairs = _header_pairs(headers)
    acaos = [v.strip() for k, v in pairs if k.lower() == ACAO]
    acacs = [
        v.strip().lower()
        for k, v in pairs
        if k.lower() == "access-control-allow-credentials" and v.strip()
    ]
    expected = _origin_of(origin)
    if not acaos or (len(acaos) == 1 and not acaos[0]):
        kind = "cors-missing-on-error"
        msg = f"HTTP {status} lacks Access-Control-Allow-Origin for {origin}; browsers turn this into an opaque network TypeError"
    elif len(acaos) > 1 or "," in acaos[0]:
        kind = "cors-invalid-on-error"
        msg = f"HTTP {status} returned duplicate Access-Control-Allow-Origin headers ({', '.join(acaos)!r}) for {origin}"
    else:
        acao, acac = acaos[0], acacs[0] if acacs else ""
        if acao == expected:
            return None
        kind = "cors-invalid-on-error"
        msg = f"HTTP {status} returned invalid CORS headers (ACAO={acao!r}, ACAC={acac!r}) for {origin}"
    return Finding(
        normalize_route(route or url),
        kind,
        scrub_url(url),
        msg,
        status,
        _cors_header_dict(pairs),
    )


def _send_probe(
    req: Request, opener: HttpOpener | None, timeout: float
) -> tuple[int, list[tuple[str, str]]]:
    try:
        if opener is not None:
            status, hdrs = opener(req, timeout)
            return status, _header_pairs(hdrs)
        from https_open import open_https

        with open_https(req, timeout, follow_redirects=False) as resp:
            return resp.status, list(resp.headers.items())
    except urllib.error.HTTPError as err:
        return err.code, (list(err.headers.items()) if err.headers else [])


def probe_cors_error_endpoint(
    base_url: str,
    spec: CorsProbeSpec,
    *,
    opener: HttpOpener | None = None,
    timeout: float = CORS_PROBE_TIMEOUT,
) -> Finding | None:
    path = _route_path(spec["path"], "cors_error_endpoints[].path")
    origin, url = _origin_of(spec["origin"]), base_url.rstrip("/") + path
    if _origin_of(url) != _origin_of(base_url):
        raise ValueError(f"CORS probe URL left configured staging host: {url!r}")
    try:
        req = Request(url, method=spec.get("method", "GET"), headers={"Origin": origin})
        status, resp_hdrs = _send_probe(req, opener, timeout)
    except (OSError, ValueError) as err:
        msg = f"CORS probe request failed: {scrub_text(str(err))}"
        return Finding(
            normalize_route(url), "infra-error", scrub_url(url), msg, category="infra"
        )
    if hit := evaluate_cors_response(url, origin, status, resp_hdrs):
        return hit
    exp = spec.get("expected_statuses")
    if (exp and status not in exp) or (not exp and not (400 <= status <= 599)):
        msg = f"Expected error status {exp or '4xx/5xx'}, got HTTP {status}"
        return Finding(
            normalize_route(url),
            "cors-probe-unexpected-status",
            scrub_url(url),
            msg,
            status,
            _cors_header_dict(resp_hdrs),
        )
    return None


def _parse_recorded_headers(raw_h: object) -> list[tuple[str, str]]:
    if isinstance(raw_h, dict):
        return [(str(k), str(v)) for k, v in raw_h.items()]
    if isinstance(raw_h, list) and all(
        isinstance(p, list) and len(p) == 2 for p in raw_h
    ):
        return [(str(p[0]), str(p[1])) for p in raw_h]
    raise TypeError("Recorded response headers must be an object or [name, value] list")


def evaluate_recorded_responses(
    entries: Sequence[object], default_origin: str | None
) -> list[Finding]:
    """Evaluate recorded HTTP responses JSON marked `serves_cors: true` for cross-origin CORS faults."""
    hits: list[Finding] = []
    for e in entries:
        if not isinstance(e, dict):
            raise TypeError("Recorded response entry must be a JSON object")
        url, status = str(e.get("url") or ""), e.get("status")
        if not url or not _is_int(status):
            raise ValueError("Recorded response needs nonempty url and integer status")
        if not (orig := str(e.get("origin") or default_origin or "").strip()):
            raise ValueError(
                "Recorded response requires an entry 'origin' or --origin flag"
            )
        code = cast(int, status)
        if (
            e.get("serves_cors") is not True
            or _origin_of(url) == _origin_of(orig)
            or not (400 <= code <= 599)
        ):
            continue
        if e.get("headers") is None:
            raise ValueError(
                "Recorded CORS response missing required 'headers' capture (incomplete evidence)"
            )
        hdrs = _parse_recorded_headers(e["headers"])
        route = r if isinstance(r := e.get("route"), str) else None
        if hit := evaluate_cors_response(url, orig, code, hdrs, route=route):
            hits.append(hit)
    return hits


def _first_err_line(err: BaseException) -> str:
    return " ".join(str(err).strip().splitlines()[:1]) or type(err).__name__


def session_nightly_notice(root: Path, config: NightlyConfig) -> str:
    label = config["label"]
    try:
        open_issues = list_open_nightly_issues(root, label)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as err:
        return f"Nightly E2E: could not check open `{label}` issues ({_first_err_line(err)}); inspect open issues before starting new feature work."
    if not open_issues:
        return ""
    preview = ", ".join(f"#{i.number}" for i in open_issues[:5])
    more = f" +{len(open_issues) - 5} more" if len(open_issues) > 5 else ""
    return f'Nightly E2E: {len(open_issues)} open `{label}` issue(s): {preview}{more}. Fix one first (`Closes #<n>`) or get explicit user deferral in the plan (`Nightly E2E: N/A — user, this session: <reason> (#<n>), "<user words>"`) before starting new feature work.'
