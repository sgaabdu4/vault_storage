"""Hosted E2E spec check: mutations to passwords, roles or sessions must restore state in an always-run block."""

import posixpath
import re
import tokenize
from pathlib import PurePosixPath

from e2e_accounts_py import (
    AlwaysPair,
    Span,
    py_always_pairs,
    py_imports_playwright,
)
from e2e_ports import (
    E2E_FOLDERS,
    JS_SUFFIXES,
    SPEC_NAME,
    is_e2e_config,
    line_of,
    strip_comments,
)
from project_files import UNOWNED, name_path

HOSTED_URL_RE = re.compile(
    r"https?://(?!(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['\"`]|$))[^\s'\"`]+",
    re.IGNORECASE,
)
HOSTED_TARGET_WORD = re.compile(
    r"(?:^|[^a-z])(?:staging|preview|prod|production|deployed)(?:[^a-z]|$)",
    re.IGNORECASE,
)
HOSTED_CONFIG_ENV = re.compile(
    r"""(?:['"]?(?:baseURL|baseUrl)['"]?\s*[:=]|\b(?:E2E|PLAYWRIGHT|CYPRESS)_BASE_?URL\b\s*[:=])\s*[^;,}]{0,160}?\b(?:STAGING|PREVIEW|PROD|DEPLOYED|HOSTED)_(?:BASE_?|APP_|SITE_|TARGET_)?URL\b""",
    re.IGNORECASE,
)
CONFIG_TARGET_URL = re.compile(
    r"""(?:['"]?(?:baseURL|baseUrl)['"]?\s*[:=]|\b(?:E2E|PLAYWRIGHT|CYPRESS|BASE|APP|SITE|TARGET)_\w*URL\b\s*[:=])\s*[^;,}]{0,160}?(https?://(?!(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['"`]|$))[^\s'"`]+)""",
    re.IGNORECASE,
)
CONFIG_LOCAL_URL = re.compile(
    r"""['"]?(?:baseURL|baseUrl)['"]?\s*[:=]\s*[^;,}]{0,160}?https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['"`]|$)""",
    re.IGNORECASE,
)
SPEC_TARGET_URL = re.compile(
    r"""(?:\.(?:goto|visit)\s*\(|\b(?:baseURL|baseUrl)\s*:\s*)\s*['"`](https?://(?!(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['"`]|$))[^\s'"`]+)""",
    re.IGNORECASE,
)
SPEC_CONST_HOSTED_URL = re.compile(
    r"""\b(?:const|let|var)\s+([A-Za-z_$]\w*)\s*=\s*['"`](https?://(?!(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['"`]|$))[^\s'"`]+)['"`]"""
    r"""|^\s*([A-Za-z_]\w*)\s*=\s*['"](https?://(?!(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['"`]|$))[^\s'"`]+)['"]""",
    re.IGNORECASE | re.MULTILINE,
)
SPEC_TARGET_IDENT = re.compile(
    r"(?:\.(?:goto|visit)\s*\(\s*|\b(?:baseURL|baseUrl)\s*:\s*)(?:`?\$\{\s*)?([A-Za-z_$]\w*)\b",
    re.IGNORECASE,
)
PROJECTS_OPEN = re.compile(r"\bprojects\s*:\s*\[")
CONFIG_TEST_DIR = re.compile(r"""\btestDir\s*:\s*(['"])(?:\./)?([^'"\\]+)\1""")
CONFIG_SPEC_DIR = re.compile(
    r"""\bspecPattern\s*:\s*(['"])(?:\./)?([A-Za-z0-9_./-]+?)/\*"""
)
TRY_OPEN = re.compile(r"\btry\s*\{")
CATCH_OPEN = re.compile(r"\s*catch\b")
FINALLY_OPEN = re.compile(r"\s*finally\s*\{")
NON_SPACE = re.compile(r"\S")
DESCRIBE_CALL = re.compile(
    r"\b(?:[A-Za-z_$]\w*\s*\.\s*)?(?:describe|context)(?:\s*\.\s*(?:only|skip|serial|parallel|configure))*\s*\("
)
AFTER_HOOK = re.compile(
    r"(?:(?<!\.)\b(?:afterEach|afterAll|after)|\b([A-Za-z_$]\w*)\s*\.\s*(?:afterEach|afterAll))\s*\("
)
BARE_HOOK_CB = re.compile(
    r"""^\s*(?:[A-Za-z_$]\w*\s*\.\s*)*(?:afterEach|afterAll|after)\s*\(\s*(?:['"`][^'"`\n]*['"`]\s*,\s*)?([A-Za-z_$]\w*(?:\.[A-Za-z_$]\w*)*)\s*\)\s*$"""
)
E2E_SPEC_EXT = re.compile(r"\.(?:e2e|cy)\.[^/]+$", re.IGNORECASE)
UI_ACTION = re.compile(
    r"\.(?:fill|type|click|dblclick|tap|press|selectOption|select_option|"
    r"check|uncheck|submit|setValue|set_value|clear|send_keys)\s*\("
)
NEXT_TEST_START = re.compile(
    r"(?:^|\n)\s*(?:(?:[A-Za-z_$]\w*\s*\.\s*)?(?:test|it)|[A-Za-z_$]\w*Test)\s*(?:\.\s*(?:only|skip|fixme|slow|fail)\s*)*\(|(?:^|\n)\s*(?:async\s+)?def\s+test_"
)
TEST_PARAM_NAMES = re.compile(r"\{\s*([^}\n]{1,120})\}")
SQL_START = re.compile(r"^(?:UPDATE|DELETE)\s", re.IGNORECASE)
VAR_UI_ACTION = re.compile(r"\b([A-Za-z_$]\w*)\s*" + UI_ACTION.pattern)
LOCATOR_ASSIGN = re.compile(
    r"(?:\b(?:const|let|var)\s+|^\s*)([A-Za-z_$]\w*)(?:\s*:\s*[^=\n]+)?\s*=",
    re.MULTILINE,
)
BLOCK_BEFORE_BRACE = re.compile(r"(?:=>|\)|\b(?:try|catch|finally|else|do))\s*\{\s*$")
CY_REQUEST_OPT = re.compile(r"\bcy\.request\s*\(\s*\{", re.IGNORECASE)
CY_METHOD_PROP = re.compile(
    r"""(?<![\w$])(['"]?)method\1\s*:\s*(['"`])([A-Z]+)\2""", re.IGNORECASE
)
CY_URL_PROP = re.compile(
    r"""(?<![\w$])(['"]?)url\1\s*:\s*(?:'([^'\\\n]*(?:\\.[^'\\\n]*)*)'|"([^"\\\n]*(?:\\.[^"\\\n]*)*)"|`([^`\\]*(?:\\.[^`\\]*)*)`)""",
    re.IGNORECASE,
)
CY_OPT_URLS: dict[str, tuple[tuple[frozenset[str], re.Pattern[str]], ...]] = {
    "password": (
        (frozenset({"POST", "PUT", "PATCH"}), re.compile(r"password", re.IGNORECASE)),
    ),
    "role": (
        (
            frozenset({"POST", "PUT", "PATCH", "DELETE"}),
            re.compile(r"/(?:roles?|permissions?|memberships?)\b", re.IGNORECASE),
        ),
    ),
    "session": (
        (
            frozenset({"DELETE", "PUT", "PATCH"}),
            re.compile(r"/sessions?(?:/|\b)", re.IGNORECASE),
        ),
        (
            frozenset({"POST"}),
            re.compile(
                r"/sessions?/(?:revoke|invalidate|delete|terminate|expire|rotate)\b",
                re.IGNORECASE,
            ),
        ),
    ),
}
MUTATION_WORDS = {
    "password": (("password",),),
    "role": (
        ("role", "permission", "label", "membership"),
        ("update", "change", "set", "assign", "revoke", "grant", "promote", "demote")
        + ("post", "put", "patch", "delete", "cy.request"),
    ),
    "session": (("session", "signout", "sign_out", "cy.request"),),
}
ACCOUNT_MUTATIONS: dict[str, re.Pattern[str]] = {
    "password": re.compile(
        r"\b(?:update|change|reset|set|rotate)(?:_?user)?_?password\s*\("
        r"|\bupdate_?user(?:_?by_?id)?\s*\([^;{}]{0,120}\{[^}]{0,200}(?:['\"]password['\"]|\bpassword)(?:\s*[:=]|\s*[,}])"
        r"|\bupdate_?user(?:_?by_?id)?\s*\([^;)]{0,120}\bpassword\s*[:=]"
        r"|\b(?:post|put|patch)\s*\(\s*['\"`][^'\"`]*password[^'\"`]*['\"`]"
        r"|\bcy\.request\s*\(\s*['\"](?:POST|PUT|PATCH)['\"]\s*,\s*['\"`][^'\"`]*password[^'\"`]*['\"`]"
        r"|\.update\s*\(\s*\{[^}]{0,200}(?:['\"]password(?:_hash)?['\"]|\bpassword(?:_hash)?)(?:\s*:|\s*[,}])"
        r"|\bUPDATE\s+\w+\s+SET\b[^;\n]*\bpassword\b",
        re.IGNORECASE,
    ),
    "role": re.compile(
        r"\b(?:update|change|set|assign|revoke|grant|promote|demote)(?:_?(?:user|staff|member))?_?(?:roles?|permissions?|labels|membership)\s*\("
        r"|\bupdate_?user(?:_?by_?id)?\s*\([^;{}]{0,120}\{[^}]{0,200}(?:['\"]roles?['\"]|\broles?)(?:\s*[:=]|\s*[,}])"
        r"|\bupdate_?user(?:_?by_?id)?\s*\([^;)]{0,120}\broles?\s*[:=]"
        r"|\b(?:post|put|patch|delete)\s*\(\s*['\"`][^'\"`]*/(?:roles?|permissions?|memberships?)\b"
        r"|\bcy\.request\s*\(\s*['\"](?:POST|PUT|PATCH|DELETE)['\"]\s*,\s*['\"`][^'\"`]*/(?:roles?|permissions?|memberships?)\b"
        r"|\.update\s*\(\s*\{[^}]{0,200}(?:['\"]roles?['\"]|\broles?)(?:\s*:|\s*[,}])"
        r"|\bUPDATE\s+\w+\s+SET\b[^;\n]*\broles?\s*=",
        re.IGNORECASE,
    ),
    "session": re.compile(
        r"\b(?:delete|revoke|invalidate|terminate|expire|rotate|update|clear)_?sessions?\s*\("
        r"|\badmin\.sign_?out\s*\("
        r"|\bsupabase\.auth\.sign_?out\s*\(\s*\)"
        r"|\bsign_?out\s*\([^)]{0,120}\bscope\s*[:=]\s*['\"](?:global|others)['\"]"
        r"|\b(?:delete|put|patch)\s*\(\s*['\"`][^'\"`]*/sessions?(?:/|\b)"
        r"|\bpost\s*\(\s*['\"`][^'\"`]*/sessions?/(?:revoke|invalidate|delete|terminate|expire|rotate)\b"
        r"|\bcy\.request\s*\(\s*['\"](?:DELETE|PUT|PATCH)['\"]\s*,\s*['\"`][^'\"`]*/sessions?(?:/|\b)"
        r"|\bcy\.request\s*\(\s*['\"]POST['\"]\s*,\s*['\"`][^'\"`]*/sessions?/(?:revoke|invalidate|delete|terminate|expire|rotate)\b"
        r"|\.from\s*\(\s*['\"]\w*sessions?\w*['\"]\s*\)\s*\.\s*(?:delete|update)\s*\("
        r"|\b(?:DELETE\s+FROM|UPDATE)\s+\w*sessions?\w*\b",
        re.IGNORECASE,
    ),
}


def _ui_label_re(core: str) -> re.Pattern[str]:
    regex_core = core.replace(r"[\s_-]+", r"(?:[\s_-]|\\s[+*?]?)+")
    return re.compile(
        rf"['\"][^'\"\n]*(?:{core})[^'\"\n]*['\"]|/[^/\n]*(?:{regex_core})[^/\n]*/[gimsuy]*",
        re.IGNORECASE,
    )


UI_MUTATION_LABELS: dict[str, re.Pattern[str]] = {
    "password": _ui_label_re(
        r"new[\s_-]+password|confirm[\s_-]+password|(?:change|update|reset|save)[\s_-]+password"
    ),
    "role": _ui_label_re(r"(?:change|update|set|assign|revoke)[\s_-]+role"),
    "session": _ui_label_re(
        r"(?:revoke|invalidate|end|terminate)[\s_-]+(?:all[\s_-]+)?sessions?|(?:sign|log)[\s_-]+out[\s_-]+(?:all|everywhere|other)"
    ),
}
GENERIC_ACCOUNT_RESTORE = re.compile(
    r"\b(?:restore|reset|revert)(?:_?(?:account|user|staff|member|auth|credentials?))\s*\(",
    re.IGNORECASE,
)
ACCOUNT_RESTORES: dict[str, re.Pattern[str]] = {
    "password": re.compile(
        r"\b(?:restore|reset|revert)(?:_?(?:user|staff))?_?password\s*\(",
        re.IGNORECASE,
    ),
    "role": re.compile(
        r"\b(?:restore|reset|revert)(?:_?(?:user|staff))?_?(?:roles?|permissions?|labels|membership)\s*\(",
        re.IGNORECASE,
    ),
    "session": re.compile(
        r"\b(?:restore|reset|recreate|create|refresh)_?sessions?\s*\("
        r"|\b(?:sign_?in|log_?in|authenticate|reauthenticate)\w*\s*\(",
        re.IGNORECASE,
    ),
}


def _normalize_dir(base_dir: str, raw: str) -> str:
    joined = posixpath.join(base_dir, raw) if base_dir and base_dir != "." else raw
    return posixpath.normpath(joined).strip("/")


def _dirs_in_snippet(base: str, code: str) -> set[str]:
    dirs: set[str] = set()
    for pattern in (CONFIG_TEST_DIR, CONFIG_SPEC_DIR):
        for match in pattern.finditer(code):
            dirs.add(_normalize_dir(base, match[2]))
    return dirs


def _const_hosted_url_used(code: str, const_code: str | None = None) -> bool:
    source = code if const_code is None else const_code
    hosted_vars: set[str] = set()
    for match in SPEC_CONST_HOSTED_URL.finditer(source):
        if ident := match[1] or match[3]:
            hosted_vars.add(ident)
    return bool(hosted_vars) and any(
        match[1] in hosted_vars for match in SPEC_TARGET_IDENT.finditer(code)
    )


def config_test_dirs(name: str, text: str) -> set[str]:
    code = strip_comments(name, text)
    base = PurePosixPath(name).parent.as_posix()
    fallback = {base} if base and base != "." else set()
    dirs = _dirs_in_snippet(base, code)
    return dirs or fallback


def config_is_hosted(code: str, const_code: str | None = None) -> bool:
    return bool(
        CONFIG_TARGET_URL.search(code)
        or HOSTED_CONFIG_ENV.search(code)
        or _const_hosted_url_used(code, const_code)
    )


def _next_project_object(
    flat: str, code: str, pos: int, end: int
) -> tuple[str, int] | None:
    brace = flat.find("{", pos, end)
    if brace < 0:
        return None
    close = _closing_delim(flat, brace, "{", "}")
    if close is None or close >= end:
        return None
    return code[brace : close + 1], close + 1


def _project_objects(flat: str, code: str, start: int, end: int) -> list[str]:
    items: list[str] = []
    pos = start
    while (found := _next_project_object(flat, code, pos, end)) is not None:
        item, pos = found
        items.append(item)
    return items


def _split_projects(name: str, text: str, code: str) -> tuple[str, list[str]]:
    suffix = PurePosixPath(name).suffix.lower()
    if "projects" not in code or suffix not in JS_SUFFIXES:
        return code, []
    from source_scan import blank_spans, scanned_spans

    flat = blank_spans(
        text, ((start, close) for _, start, close, _ in scanned_spans(text, suffix))
    )
    found = PROJECTS_OPEN.search(flat)
    if found is None:
        return code, []
    open_br = found.end() - 1
    close_br = _closing_delim(flat, open_br, "[", "]")
    if close_br is None:
        return code, []
    projects = _project_objects(flat, code, open_br + 1, close_br)
    root_code = f"{code[: found.start()]}{code[close_br + 1 :]}"
    return root_code, projects


def _config_scope_entry(
    name: str, text: str
) -> tuple[bool, set[str], set[str], set[str]]:
    code = strip_comments(name, text)
    base = PurePosixPath(name).parent.as_posix()
    fallback = {base} if base and base != "." else set()
    root_code, projects = _split_projects(name, text, code)
    root_hosted = config_is_hosted(root_code)
    root_dirs = _dirs_in_snippet(base, root_code)
    if not projects:
        dirs = root_dirs or fallback
        return (
            root_hosted and not dirs,
            dirs if root_hosted else set(),
            set(),
            dirs,
        )
    configured = set(root_dirs)
    hosted: set[str] = set()
    local_overrides: set[str] = set()
    hosted_all = False
    for proj in projects:
        proj_dirs = _dirs_in_snippet(base, proj)
        eff = proj_dirs or root_dirs or fallback
        configured |= eff
        proj_has_hosted = config_is_hosted(proj, code)
        proj_local_override = (
            bool(CONFIG_LOCAL_URL.search(proj)) and not proj_has_hosted
        )
        if proj_has_hosted or (root_hosted and not proj_local_override):
            hosted |= eff
            hosted_all = hosted_all or not eff
        elif proj_local_override and proj_dirs:
            local_overrides |= proj_dirs
    return hosted_all, hosted, local_overrides - hosted, configured


def hosted_config_scope(
    texts: dict[str, str],
) -> tuple[bool, set[str], set[str], set[str]]:
    hosted_all = False
    hosted_dirs: set[str] = set()
    local_overrides: set[str] = set()
    configured_dirs: set[str] = set()
    for name, text in texts.items():
        if not name.startswith(UNOWNED) and is_e2e_config(name_path(name)):
            flag, h_dirs, l_dirs, c_dirs = _config_scope_entry(name, text)
            hosted_all = hosted_all or flag
            hosted_dirs |= h_dirs
            local_overrides |= l_dirs
            configured_dirs |= c_dirs
    return hosted_all, hosted_dirs, local_overrides, configured_dirs


def _path_in_dirs(name: str, dirs: set[str]) -> bool:
    return any(d == "." or name == d or name.startswith(f"{d}/") for d in dirs)


def _js_imports_playwright(name: str, text: str, code: str) -> bool:
    if "@playwright/test" not in code:
        return False
    from coverage_sources import PLAYWRIGHT_IMPORT
    from source_scan import scanned_spans

    suffix = PurePosixPath(name).suffix.lower()
    literals = [
        (s, e) for is_comment, s, e, _ in scanned_spans(text, suffix) if not is_comment
    ]
    return any(
        not any(s <= match.start() < e for s, e in literals)
        for match in PLAYWRIGHT_IMPORT.finditer(code)
    )


def _is_e2e_spec(name: str, text: str, code: str, configured_dirs: set[str]) -> bool:
    if name.startswith(UNOWNED):
        return False
    path = name_path(name)
    suffix = path.suffix.lower()
    if suffix not in JS_SUFFIXES | {".py"}:
        return False
    if E2E_SPEC_EXT.search(path.name):
        return True
    if not SPEC_NAME.search(path.name):
        return False
    if any(part.lower() in E2E_FOLDERS for part in path.parts[:-1]):
        return True
    if suffix == ".py":
        return py_imports_playwright(text)
    if _path_in_dirs(name, configured_dirs):
        return True
    return _js_imports_playwright(name, text, code) or "cypress" in path.name.lower()


def _step_delim(ch: str, opener: str, closer: str, depth: int) -> int:
    if ch == opener:
        return depth + 1
    return depth - 1 if ch == closer else depth


def _closing_delim(flat: str, start: int, opener: str, closer: str) -> int | None:
    depth = 0
    for index in range(start, len(flat)):
        depth = _step_delim(flat[index], opener, closer, depth)
        if depth == 0:
            return index
    return None


def _next_non_space(flat: str, pos: int) -> int:
    found = NON_SPACE.search(flat, pos)
    return len(flat) if found is None else found.start()


def _skip_catch(flat: str, pos: int) -> int | None:
    catch = CATCH_OPEN.match(flat, pos)
    if catch is None:
        return pos
    pos = _next_non_space(flat, catch.end())
    if flat[pos : pos + 1] == "(":
        paren_end = _closing_delim(flat, pos, "(", ")")
        if paren_end is None:
            return None
        pos = _next_non_space(flat, paren_end + 1)
    if flat[pos : pos + 1] != "{":
        return pos
    catch_end = _closing_delim(flat, pos, "{", "}")
    return None if catch_end is None else catch_end + 1


def _try_finally_at(flat: str, try_brace: int) -> tuple[Span, Span] | None:
    try_end = _closing_delim(flat, try_brace, "{", "}")
    if try_end is None:
        return None
    pos = _skip_catch(flat, try_end + 1)
    if pos is None:
        return None
    fin = FINALLY_OPEN.match(flat, pos)
    if fin is None:
        return None
    fin_brace = fin.end() - 1
    fin_end = _closing_delim(flat, fin_brace, "{", "}")
    if fin_end is None:
        return None
    return (try_brace, fin.start()), (fin_brace, fin_end + 1)


def _hook_restore_text(raw: str) -> str:
    if bare := BARE_HOOK_CB.match(raw):
        return f"{bare[1]}()"
    return raw


def _receiver_test_spans(flat: str, receiver: str, scope: Span) -> list[Span]:
    pat = re.compile(
        rf"\b{re.escape(receiver)}(?:\s*\.\s*(?:only|skip|fixme|slow|fail))*\s*\("
    )
    spans: list[Span] = []
    for match in pat.finditer(flat, scope[0], scope[1]):
        if (end := _closing_delim(flat, match.end() - 1, "(", ")")) is not None:
            spans.append((match.start(), end + 1))
    return spans


def _after_hook_pair(
    flat: str, match: re.Match[str], describes: list[Span], length: int
) -> tuple[Span, Span, str | None] | None:
    end = _closing_delim(flat, match.end() - 1, "(", ")")
    if end is None:
        return None
    enclosing = [d for d in describes if d[0] < match.start() < d[1]]
    scope = max(enclosing, key=lambda d: d[0]) if enclosing else (0, length)
    return scope, (match.start(), end + 1), match[1]


def _js_always_pairs(name: str, text: str, code: str) -> list[AlwaysPair]:
    from source_scan import blank_spans, scanned_spans

    suffix = PurePosixPath(name).suffix.lower()
    flat = blank_spans(
        text, ((start, close) for _, start, close, _ in scanned_spans(text, suffix))
    )
    describes: list[Span] = []
    for match in DESCRIBE_CALL.finditer(flat):
        if (end := _closing_delim(flat, match.end() - 1, "(", ")")) is not None:
            describes.append((match.start(), end + 1))
    pairs: list[AlwaysPair] = []
    for match in TRY_OPEN.finditer(flat):
        if (found := _try_finally_at(flat, match.end() - 1)) is not None:
            scope, restore = found
            pairs.append(AlwaysPair(scope, (restore,), code[restore[0] : restore[1]]))
    for match in AFTER_HOOK.finditer(flat):
        if (found := _after_hook_pair(flat, match, describes, len(text))) is None:
            continue
        scope, restore, receiver = found
        rtext = _hook_restore_text(code[restore[0] : restore[1]])
        if receiver and receiver != "test":
            for test_span in _receiver_test_spans(flat, receiver, scope):
                pairs.append(AlwaysPair(test_span, (restore,), rtext))
            continue
        pairs.append(AlwaysPair(scope, (restore,), rtext))
    return pairs


def _step_stmt_left(code: str, limit: int, pos: int) -> tuple[int, bool]:
    semi = code.rfind(";", limit, pos)
    nl = code.rfind("\n", limit, pos)
    cut = max(semi, nl)
    if cut < 0:
        return limit, True
    if cut == semi:
        return cut + 1, True
    prev_start = code.rfind("\n", limit, cut) + 1
    prev_line = code[prev_start:cut].rstrip(" \t\r")
    if (
        not prev_line
        or prev_line[-1] not in ("(", ",", "=", "{", "[", ".")
        or BLOCK_BEFORE_BRACE.search(prev_line)
    ):
        return cut + 1, True
    return cut, False


def _stmt_left(code: str, start: int) -> int:
    limit = max(0, start - 240)
    pos = start
    while pos > limit:
        pos, done = _step_stmt_left(code, limit, pos)
        if done:
            return pos
    return limit


def _step_stmt_right(code: str, limit: int, pos: int) -> tuple[int, bool]:
    semi = code.find(";", pos, limit)
    nl = code.find("\n", pos, limit)
    hits = [p for p in (semi, nl) if p >= 0]
    if not hits:
        return limit, True
    cut = min(hits)
    if cut == semi:
        return cut, True
    nxt = code[cut + 1 : limit].lstrip(" \t")
    if not nxt or nxt[0] not in (".", ")", "}", "]"):
        return cut, True
    return cut + 1, False


def _stmt_right(code: str, end: int) -> int:
    limit = min(len(code), end + 240)
    pos = end
    while pos < limit:
        pos, done = _step_stmt_right(code, limit, pos)
        if done:
            return pos
    return limit


def _statement_around(code: str, start: int, end: int) -> str:
    return code[_stmt_left(code, start) : _stmt_right(code, end)]


def _string_literal_spans(text: str, suffix: str) -> tuple[Span, ...]:
    if suffix in JS_SUFFIXES:
        from source_scan import scanned_spans

        spans: list[Span] = []
        for is_comment, start, close, _ in scanned_spans(text, suffix):
            if not is_comment:
                spans.append((start, close))
        return tuple(spans)
    if suffix == ".py":
        from source_scan import python_marks

        marks, whole = python_marks(text)
        strings = [mark for mark in marks if mark.kind == tokenize.STRING]
        return tuple((mark.start, mark.close) for mark in strings) if whole else ()
    return ()


def _blank_string_literals(code: str, suffix: str) -> str:
    spans = _string_literal_spans(code, suffix)
    if not spans:
        return code
    from source_scan import blank_spans

    return blank_spans(code, spans)


def _test_boundaries(code: str) -> list[tuple[int, frozenset[str]]]:
    bounds: list[tuple[int, frozenset[str]]] = []
    for match in NEXT_TEST_START.finditer(code):
        header = code[match.start() : min(len(code), match.end() + 180)]
        names: set[str] = set()
        if pmatch := TEST_PARAM_NAMES.search(header):
            for part in pmatch[1].split(","):
                tok = part.split(":")[-1].split("=")[0].strip()
                if tok.isidentifier():
                    names.add(tok)
        bounds.append((match.start(), frozenset(names)))
    return bounds


def _locator_var_bindings(
    code: str, kind: str
) -> dict[str, list[tuple[int, str | None]]]:
    bindings: dict[str, list[tuple[int, str | None]]] = {}
    for match in LOCATOR_ASSIGN.finditer(code):
        stmt = code[match.start() : _stmt_right(code, match.end())]
        label = UI_MUTATION_LABELS[kind].search(stmt)
        bindings.setdefault(match[1], []).append(
            (match.start(), label[0] if label else None)
        )
    return bindings


def _nearest_locator_label(
    var_name: str,
    decls: list[tuple[int, str | None]],
    action_pos: int,
    test_bounds: list[tuple[int, frozenset[str]]],
) -> str | None:
    first_test = test_bounds[0][0] if test_bounds else 0
    cur_start = 0
    cur_params: frozenset[str] = frozenset()
    for t_start, t_params in test_bounds:
        if t_start > action_pos:
            break
        cur_start = t_start
        cur_params = t_params
    label: str | None = None
    for decl_pos, decl_label in decls:
        if decl_pos >= action_pos:
            break
        if test_bounds and first_test <= decl_pos < cur_start:
            continue
        if decl_pos < cur_start and var_name in cur_params:
            continue
        label = decl_label
    return label


def _cy_request_top_level(
    code: str, open_brace: int, string_spans: tuple[Span, ...]
) -> str | None:
    depth = 1
    parts: list[str] = []
    for idx in range(open_brace + 1, len(code)):
        ch = code[idx]
        if ch in "{}" and not _in_spans(idx, string_spans):
            depth += 1 if ch == "{" else -1
            if depth == 0:
                return "".join(parts)
            continue
        if depth == 1:
            parts.append(ch)
    return None


def _cy_request_opt_positions(
    code: str, kind: str, string_spans: tuple[Span, ...]
) -> list[int]:
    found: list[int] = []
    rules = CY_OPT_URLS[kind]
    for match in CY_REQUEST_OPT.finditer(code):
        if string_spans and _in_spans(match.start(), string_spans):
            continue
        top = _cy_request_top_level(code, match.end() - 1, string_spans)
        if not top:
            continue
        method_m = CY_METHOD_PROP.search(top)
        url_m = CY_URL_PROP.search(top)
        if not (method_m and url_m):
            continue
        method = method_m[3].upper()
        url_val = url_m[2] or url_m[3] or url_m[4] or ""
        if any(method in methods and pat.search(url_val) for methods, pat in rules):
            found.append(match.start())
    return found


def _called_mutations(
    code: str, kind: str, string_spans: tuple[Span, ...]
) -> list[int]:
    return [
        match.start()
        for match in ACCOUNT_MUTATIONS[kind].finditer(code)
        if not _in_spans(match.start(), string_spans) or SQL_START.match(match[0])
    ] + _cy_request_opt_positions(code, kind, string_spans)


def _kind_mutation_positions(
    code: str, kind: str, string_spans: tuple[Span, ...] = ()
) -> list[int]:
    from source_scan import lacks

    barren = any(lacks(code, words) for words in MUTATION_WORDS[kind])
    if barren and (kind != "session" or lacks(code, ("out",))):
        return []
    positions = set(() if barren else _called_mutations(code, kind, string_spans))
    labels = list(UI_MUTATION_LABELS[kind].finditer(code))
    if not labels:
        return sorted(positions)
    for match in labels:
        stmt = _statement_around(code, match.start(), match.end())
        if UI_ACTION.search(stmt):
            positions.add(match.start())
    bindings = _locator_var_bindings(code, kind)
    test_bounds = _test_boundaries(code)
    for act in VAR_UI_ACTION.finditer(code):
        decls = bindings.get(act[1])
        if not decls:
            continue
        if _nearest_locator_label(act[1], decls, act.start(), test_bounds):
            positions.add(act.start())
    return sorted(positions)


def _call_signature_at(code: str, pos: int) -> str:
    open_paren = code.find("(", pos, min(len(code), pos + 80))
    semi_or_nl = min(
        [p for p in (code.find(";", pos), code.find("\n", pos)) if p >= 0]
        or [len(code)]
    )
    if 0 <= open_paren < semi_or_nl:
        close = _closing_delim(code, open_paren, "(", ")")
        if close is not None:
            return " ".join(code[pos : close + 1].split())
    return " ".join(_statement_around(code, pos, pos).split())


def _restores_kind(block: str, kind: str, suffix: str, exclude_sig: str = "") -> bool:
    code_only = _blank_string_literals(block, suffix)
    block_strings = _string_literal_spans(block, suffix)
    if kind == "session":
        if _kind_mutation_positions(block, "session", block_strings):
            return False
        return bool(
            GENERIC_ACCOUNT_RESTORE.search(code_only)
            or ACCOUNT_RESTORES["session"].search(code_only)
        )
    if GENERIC_ACCOUNT_RESTORE.search(code_only) or ACCOUNT_RESTORES[kind].search(
        code_only
    ):
        return True
    restore_positions = _kind_mutation_positions(block, kind, block_strings)
    if not exclude_sig:
        return bool(restore_positions)
    return any(_call_signature_at(block, p) != exclude_sig for p in restore_positions)


def _in_spans(pos: int, spans: tuple[Span, ...]) -> bool:
    return any(s <= pos < e for s, e in spans)


def _pair_covers_mutation(
    code: str,
    pair: AlwaysPair,
    pos: int,
    kind: str,
    suffix: str,
    all_positions: list[int],
    exempt_spans: tuple[Span, ...] = (),
) -> bool:
    pos_sig = _call_signature_at(code, pos)
    if _in_spans(pos, pair.restore_spans):
        if kind == "session":
            return False
        return any(
            pair.scope[0] <= other < pair.scope[1]
            and not _in_spans(other, pair.restore_spans)
            and not _in_spans(other, exempt_spans)
            and _call_signature_at(code, other) != pos_sig
            for other in all_positions
        )
    return pair.scope[0] <= pos < pair.scope[1] and _restores_kind(
        pair.restore_text, kind, suffix, pos_sig
    )


def _uncovered_kind_hits(
    name: str,
    code: str,
    kind: str,
    suffix: str,
    positions: list[int],
    pairs: list[AlwaysPair],
    exempt_spans: tuple[Span, ...] = (),
) -> list[str]:
    uncovered: set[int] = set()
    for pos in positions:
        if exempt_spans and _in_spans(pos, exempt_spans):
            continue
        if not any(
            _pair_covers_mutation(
                code, pair, pos, kind, suffix, positions, exempt_spans
            )
            for pair in pairs
        ):
            uncovered.add(pos)
    if uncovered and (".route" in code or "cy.intercept" in code):
        from e2e_answered import answered

        uncovered -= answered(name, code, kind, uncovered)
    hits: list[str] = []
    for line_no in sorted({line_of(code, pos) for pos in uncovered}):
        hits.append(
            f"{name}:{line_no} mutates {kind} in a hosted E2E spec without restoring it in finally, afterEach or afterAll"
        )
    return hits


def _spec_has_hosted_target(code: str) -> bool:
    return bool(SPEC_TARGET_URL.search(code) or _const_hosted_url_used(code))


def _maybe_spec_path(name: str) -> bool:
    if name.startswith(UNOWNED):
        return False
    path = name_path(name)
    if path.suffix.lower() not in JS_SUFFIXES | {".py"}:
        return False
    return bool(E2E_SPEC_EXT.search(path.name) or SPEC_NAME.search(path.name))


def _conftest_covers_spec(conftest_path: str, spec_path: str) -> bool:
    parent = PurePosixPath(conftest_path).parent.as_posix()
    return parent == "." or spec_path.startswith(f"{parent}/")


def _record_conftest_credits(
    code: str,
    kind: str,
    string_spans: tuple[Span, ...],
    pairs: list[AlwaysPair],
    credited: dict[tuple[str, str], set[Span]],
) -> None:
    positions = _kind_mutation_positions(code, kind, string_spans)
    for pos in positions:
        covering = [
            pair
            for pair in pairs
            if _pair_covers_mutation(code, pair, pos, kind, ".py", positions)
        ]
        explicit = [pair for pair in covering if not pair.autouse]
        chosen = explicit or covering
        for pair in chosen:
            if pair.origin and pair.origin_spans:
                credited.setdefault((pair.origin, kind), set()).update(
                    pair.origin_spans
                )


def _hosted_py_spec_mutations(
    texts: dict[str, str],
    *,
    hosted_all: bool,
    hosted_dirs: set[str],
    local_overrides: set[str],
    configured_dirs: set[str],
) -> tuple[set[str], dict[tuple[str, str], set[Span]]]:
    hosted_py_files: set[str] = set()
    credited: dict[tuple[str, str], set[Span]] = {}
    for name, text in texts.items():
        path = name_path(name)
        if path.suffix.lower() != ".py" or path.name.lower() == "conftest.py":
            continue
        if not _maybe_spec_path(name):
            continue
        code = strip_comments(name, text)
        if not _is_e2e_spec(name, text, code, configured_dirs):
            continue
        if _path_in_dirs(name, local_overrides) and not _spec_has_hosted_target(code):
            continue
        is_hosted = (
            hosted_all
            or _path_in_dirs(name, hosted_dirs)
            or _spec_has_hosted_target(code)
        )
        if not is_hosted:
            continue
        hosted_py_files.add(name)
        string_spans = _string_literal_spans(code, ".py")
        all_pairs = py_always_pairs(name, text, code, texts)
        for kind in ACCOUNT_MUTATIONS:
            _record_conftest_credits(code, kind, string_spans, all_pairs, credited)
    return hosted_py_files, credited


def _spec_hits(
    name: str,
    text: str,
    texts: dict[str, str],
    *,
    hosted_all: bool,
    hosted_dirs: set[str],
    local_overrides: set[str],
    configured_dirs: set[str],
    hosted_py_files: set[str],
    conftest_credited: dict[tuple[str, str], set[Span]],
) -> list[str]:
    if not _maybe_spec_path(name):
        return []
    path = name_path(name)
    is_conftest = path.name.lower() == "conftest.py"
    code = strip_comments(name, text)
    if is_conftest:
        if not any(_conftest_covers_spec(name, spec) for spec in hosted_py_files):
            return []
        is_hosted = True
    else:
        if not _is_e2e_spec(name, text, code, configured_dirs):
            return []
        if _path_in_dirs(name, local_overrides) and not _spec_has_hosted_target(code):
            return []
        is_hosted = (
            hosted_all
            or _path_in_dirs(name, hosted_dirs)
            or _spec_has_hosted_target(code)
        )
    if not is_hosted:
        return []
    suffix = path.suffix.lower()
    string_spans = _string_literal_spans(code, suffix)
    mutations = {
        kind: _kind_mutation_positions(code, kind, string_spans)
        for kind in ACCOUNT_MUTATIONS
    }
    if not any(mutations.values()):
        return []
    pairs = (
        py_always_pairs(name, text, code, texts)
        if suffix == ".py"
        else _js_always_pairs(name, text, code)
    )
    hits: list[str] = []
    for kind, positions in mutations.items():
        exempt = tuple(conftest_credited.get((name, kind), ())) if is_conftest else ()
        hits.extend(
            _uncovered_kind_hits(name, code, kind, suffix, positions, pairs, exempt)
        )
    return hits


def hosted_spec_hits(
    texts: dict[str, str],
    *,
    hosted_all: bool,
    hosted_dirs: set[str],
) -> list[str]:
    """Fail when a hosted E2E spec mutates a password, role or session without an always-run restore."""
    cfg_all, cfg_hosted_dirs, cfg_local_overrides, configured_dirs = (
        hosted_config_scope(texts)
    )
    all_hosted = hosted_all or cfg_all
    dirs = hosted_dirs | cfg_hosted_dirs
    local_overrides = cfg_local_overrides - hosted_dirs
    hosted_py_files, conftest_credited = _hosted_py_spec_mutations(
        texts,
        hosted_all=all_hosted,
        hosted_dirs=dirs,
        local_overrides=local_overrides,
        configured_dirs=configured_dirs,
    )
    hits: list[str] = []
    for name, text in sorted(texts.items()):
        hits.extend(
            _spec_hits(
                name,
                text,
                texts,
                hosted_all=all_hosted,
                hosted_dirs=dirs,
                local_overrides=local_overrides,
                configured_dirs=configured_dirs,
                hosted_py_files=hosted_py_files,
                conftest_credited=conftest_credited,
            )
        )
    return hits
