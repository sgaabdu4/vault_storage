"""One way to open an https URL: no other scheme can load, including file."""

import urllib.parse
import urllib.request
from http.client import HTTPMessage, HTTPResponse
from typing import IO, override

SENSITIVE_HEADERS = frozenset({"authorization", "private-token", "job-token"})


def _origin(url: str) -> tuple[str, str, int | None]:
    parsed = urllib.parse.urlsplit(url)
    return (parsed.scheme.lower(), (parsed.hostname or "").lower(), parsed.port)


class _SameOriginAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        target = urllib.parse.urljoin(req.full_url, newurl)
        if not target.startswith("https://"):
            raise ValueError(f"Only https URLs open here, not {target}")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and _origin(req.full_url) != _origin(target):
            for mapping in (redirected.headers, redirected.unredirected_hdrs):
                for key in list(mapping):
                    if key.lower() in SENSITIVE_HEADERS:
                        del mapping[key]
        return redirected


def https_opener(*, follow_redirects: bool = True) -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    secure = {
        scheme: proxy
        for scheme, proxy in urllib.request.getproxies().items()
        if scheme == "https"
    }
    opener.add_handler(urllib.request.ProxyHandler(secure))
    handlers: tuple[type[urllib.request.BaseHandler], ...] = (
        (
            urllib.request.HTTPSHandler,
            _SameOriginAuthRedirectHandler,
            urllib.request.HTTPDefaultErrorHandler,
            urllib.request.HTTPErrorProcessor,
            urllib.request.UnknownHandler,
        )
        if follow_redirects
        else (
            urllib.request.HTTPSHandler,
            urllib.request.HTTPDefaultErrorHandler,
            urllib.request.HTTPErrorProcessor,
            urllib.request.UnknownHandler,
        )
    )
    for handler in handlers:
        opener.add_handler(handler())
    return opener


def open_https(
    request: urllib.request.Request, timeout: float, *, follow_redirects: bool = True
) -> HTTPResponse:
    if not request.full_url.startswith("https://"):
        raise ValueError(f"Only https URLs open here, not {request.full_url}")
    return https_opener(follow_redirects=follow_redirects).open(
        request, timeout=timeout
    )
