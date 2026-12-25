"""The route a capture record keeps with credentials and email addresses redacted."""

import re
from urllib.parse import SplitResult

EMBEDDED_URL_SCHEME = re.compile(
    r"[a-z][a-z0-9+.-]*://|(?<!:)//(?=[^/])", re.IGNORECASE
)
JWT_FILENAME_START = re.compile(r"(?<=[_ -])e[wxyz]")


def route_location(parts: SplitResult) -> str:
    query = f"?{parts.query}" if parts.query else ""
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    return (parts.path or "/") + query + fragment


def _secret_pair(pair: str, nesting: int = 0) -> bool:
    from urllib.parse import unquote_plus

    from secret_text import (
        URL_CREDENTIAL_PARAM_KEYS,
        is_secret_key,
    )

    raw_key, _, value = pair.partition("=")
    key = unquote_plus(raw_key)
    if key.lower() in URL_CREDENTIAL_PARAM_KEYS or is_secret_key((key,)):
        return True
    return _secret_redirect(value.replace("+", " "), nesting)


def _url_has_userinfo(value: str) -> bool:
    from urllib.parse import urlsplit

    try:
        return "@" in value and urlsplit(value).username is not None
    except ValueError:
        return True


def _secret_redirect(value: str, nesting: int, remaining: int = 8) -> bool:
    from urllib.parse import unquote

    from browser import EMAIL
    from secret_text import is_secret_value

    if (
        _url_has_userinfo(value)
        or is_secret_value(value)
        or re.search(EMAIL, value)
        or _jwt_in_filename(value)
    ):
        return True
    if any(mark in value for mark in "/?#;") and (
        nesting >= 8 or _recorded_route(value, nesting + 1) != value
    ):
        return True
    decoded = unquote(value)
    return decoded != value and (
        not remaining or _secret_redirect(decoded, nesting, remaining - 1)
    )


def _public_pairs(text: str, nesting: int) -> str:
    return "&".join(pair for pair in text.split("&") if not _secret_pair(pair, nesting))


def _fragment_pairs(fragment: str, nesting: int) -> str:
    if _url_has_userinfo(fragment):
        return "[hidden]"
    hash_path = fragment.startswith(("/", "!/"))
    prefix = fragment.split("?", 1)[0]
    separator = "&" if hash_path and "&" in prefix else "?"
    view, split, pairs = fragment.partition(separator)
    if not hash_path and "=" in prefix:
        return _public_pairs(fragment, nesting)
    view = _redact_path(view, nesting)
    if split:
        pairs = _public_pairs(pairs, nesting)
        return f"{view}{split}{pairs}" if pairs else view
    return view


def _safe_fragment(fragment: str, nesting: int) -> str:
    from urllib.parse import quote, unquote

    value = fragment
    for _ in range(8):
        safe = _fragment_pairs(value, nesting)
        if safe != value:
            return safe if value == fragment else quote(safe, safe="")
        decoded = unquote(value)
        if decoded == value:
            return fragment
        value = decoded
    return "[hidden]"


def _without_secret_pairs(route: str, nesting: int) -> str:
    before, hash_mark, fragment = route.partition("#")
    path, query_mark, query = before.partition("?")
    safe_query = _public_pairs(query, nesting) if query else ""
    safe_fragment = _safe_fragment(fragment, nesting)
    return (
        path
        + (query_mark + safe_query if safe_query or not query else "")
        + (hash_mark + safe_fragment if safe_fragment or not fragment else "")
    )


def _jwt_in_filename(filename: str) -> bool:
    from secret_text import is_jwt_token

    parts = filename.split(".")
    for header, payload, signature in zip(parts, parts[1:], parts[2:], strict=False):
        starts = [
            0,
            *(match.start() for match in JWT_FILENAME_START.finditer(header)),
        ]
        if any(
            is_jwt_token(f"{header[start:]}.{payload}.{signature}") for start in starts
        ):
            return True
    return False


def _secret_segment(segment: str, nesting: int) -> bool:
    from secret_text import is_secret_value

    path, _, query = segment.partition("?")
    value, *parameters = path.split(";")
    return any(
        is_secret_value(part) or _jwt_in_filename(part) for part in value.split("#")
    ) or any(_secret_pair(pair, nesting) for pair in [*parameters, *query.split("&")])


def _secret_path_piece(segment: str, nesting: int, remaining: int = 8) -> bool:
    from urllib.parse import unquote

    from browser import EMAIL
    from secret_text import is_secret_value

    decoded = unquote(segment)
    _, _, fragment = decoded.partition("#")
    if (
        re.search(EMAIL, decoded)
        or _embedded_secret_start(segment) is not None
        or _embedded_secret_start(decoded) is not None
        or _url_has_userinfo(decoded)
        or is_secret_value(decoded)
        or bool(
            fragment
            and (nesting >= 8 or _safe_fragment(fragment, nesting + 1) != fragment)
        )
        or any(_secret_segment(component, nesting) for component in decoded.split("/"))
    ):
        return True
    return decoded != segment and (
        not remaining or _secret_path_piece(decoded, nesting, remaining - 1)
    )


def _embedded_secret_start(path: str) -> int | None:
    from urllib.parse import unquote

    from browser import EMAIL
    from secret_text import is_secret_value

    if "//" in path:
        for match in EMBEDDED_URL_SCHEME.finditer(path):
            url = path[match.start() :]
            if url.startswith("//"):
                url = "https:" + url
            if (
                _url_has_userinfo(url)
                or is_secret_value(url)
                or re.search(EMAIL, unquote(url))
            ):
                return match.start()
    return None


def _redact_path(path: str, nesting: int) -> str:
    from urllib.parse import unquote

    start = _embedded_secret_start(path)
    prefix = path if start is None else path[:start]
    redacted = "/".join(
        "[hidden]" if _secret_path_piece(segment, nesting) else segment
        for segment in prefix.split("/")
    )
    if start is not None:
        return redacted + "[hidden]"
    if _embedded_secret_start(unquote(redacted)) is not None:
        return "/[hidden]" if path.startswith("/") else "[hidden]"
    return redacted


def _recorded_route(route: str, nesting: int) -> str:
    from urllib.parse import unquote, urlsplit

    from browser import EMAIL

    if "?" in route or "#" in route:
        route = _without_secret_pairs(route, nesting)
    relative = route.startswith("/")
    try:
        parts = urlsplit("https://route.invalid" + route if relative else route)
    except ValueError:
        parts = None
    if parts is not None:
        path = _redact_path(parts.path, nesting)
        if path != parts.path:
            redacted = parts._replace(path=path)
            route = route_location(redacted) if relative else redacted.geturl()
    plain = unquote(route)
    return re.sub(EMAIL, "[hidden]", plain) if re.search(EMAIL, plain) else route


def _webhook_route(url: str) -> bool:
    from urllib.parse import unquote

    from secret_text import SECRET_WEBHOOK_URL_RE

    return bool(SECRET_WEBHOOK_URL_RE.search(unquote(url)))


def recorded_route(route: str) -> str:
    return "/[hidden]" if _webhook_route(route) else _recorded_route(route, 0)


def capture_location(url: str) -> tuple[str, bool]:
    from urllib.parse import urlsplit

    if _webhook_route(url):
        return "/[hidden]", True
    parts = (
        urlsplit(url)
        if url[:8].lower().startswith(("http://", "https://", "file://"))
        else None
    )
    route = route_location(parts) if parts else url
    saved = _recorded_route(route, 0)
    return saved, saved != route or (parts is not None and parts.username is not None)
