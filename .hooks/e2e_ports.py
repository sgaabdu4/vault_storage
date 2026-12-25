"""Local E2E server port and teardown checks: require env or free ports and own-process teardown."""

import json
import posixpath
import re
import tokenize
from pathlib import PurePosixPath

from project_files import UNOWNED, name_path

E2E_PORT_HEADER = "E2E-PORTS: Local E2E configs and scripts must take a server port from the environment or a free-port helper, and stop only the process they started:"
JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx"})
SHELL_SUFFIXES = frozenset({".sh", ".bash", ".zsh"})
SCRIPT_SUFFIXES = JS_SUFFIXES | SHELL_SUFFIXES | {".py"}
E2E_FOLDERS = frozenset({"e2e", "playwright", "cypress"})
UNIT_TEST_DIRS = frozenset({"tests", "__tests__"})
E2E_CONFIG_NAME = re.compile(
    r"^(?:playwright|cypress)(?:\.[A-Za-z0-9_-]+)?\.config\.[^/]+$", re.IGNORECASE
)
E2E_SCRIPT_STEM = re.compile(r"(?:^|[-_.])e2e(?:[-_.]|$)", re.IGNORECASE)
E2E_SCRIPT_KEY = re.compile(r"(?:^|[:_-])e2e(?:[:_-]|$)", re.IGNORECASE)
SPEC_NAME = re.compile(
    r"\.(?:spec|test|cy|e2e)\.[^/]+$|^test_.*\.py$|_test\.py$|^conftest\.py$",
    re.IGNORECASE,
)
HASH_COMMENT = re.compile(
    r"('[^'\n]*'|\"(?:\\.|[^\"\\\n])*\")|((?:^|(?<=[ \t]))#[^\r\n]*)",
    re.MULTILINE,
)
LOCAL_PORT_URL = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):([1-9]\d{1,4})\b",
    re.IGNORECASE,
)
LOCAL_VAR_URL = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):\$\{\s*([A-Za-z_$]\w*)\s*\}",
    re.IGNORECASE,
)
PORT_PROP = re.compile(
    r"""(?<![\w$])(['"]?)(?:port|(?:E2E_|APP_|SERVER_|WEB_|DEV_)?PORT)\1\s*:\s*([^,\n};]+(?:\n[ \t]*(?:[?:]|&&|\|\|)[^,\n};]+)*)"""
)
SHORTHAND_PORT_PROP = re.compile(r"(?<=[{,\s])port(?=\s*[,}])")
POS_PORT_LITERAL = re.compile(r"^['\"]?([1-9]\d{1,4})['\"]?$")
COND_LOCAL_URL = re.compile(
    r"""\?\s*['"`]https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):([1-9]\d{1,4})[^'"`\n]*['"`]\s*:\s*['"`]https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):([1-9]\d{1,4})""",
    re.IGNORECASE,
)
ENV_PORT_VAR = re.compile(
    r"(?:process\.env|Bun\.env|Deno\.env\.get|import\.meta\.env|os\.environ(?:\.get)?|os\.getenv)"
    r"\s*(?:\.\s*|\[\s*['\"]|\(\s*['\"])?\w*(?:PORT|URL|HOST|ORIGIN|ENDPOINT|SERVER)\w*"
    r"|\$\{\s*\w*(?:PORT|URL|HOST|ORIGIN|ENDPOINT|SERVER)\w*\s*(?::[-=?+]|[-=?+])",
    re.IGNORECASE,
)
ENV_DESTRUCTURE = re.compile(
    r"\{\s*[^}\n]*\b\w*(?:PORT|URL|HOST|ORIGIN|ENDPOINT|SERVER)\w*\s*=[^}\n]*\}\s*=\s*(?:process|Bun)\.env\b",
    re.IGNORECASE,
)
FREE_PORT_CALL_END = re.compile(
    r"\b(?:get|find|allocate|pick|next|choose)?_?(?:free_?)?port(?:s|Promise|Sync|Numbers)?\s*\(\s*$"
    r"|\bmetadata\s*:\s*$",
    re.IGNORECASE,
)
FREE_PORT_HELPER = re.compile(
    r"\b(?:get|find|allocate|pick|next|choose)?_?(?:free_?)?port(?:s|Promise|Sync|Numbers)?\s*\("
    r"|\bportfinder\b|\.listen\s*\(\s*0\b|\.bind\s*\([^)]*,\s*0\s*\)|(?<![\w$])port\s*:\s*0\b",
    re.IGNORECASE,
)
CONST_NUM_PORT = re.compile(
    r"""\b(?:const|let|var)\s+([A-Za-z_$]\w*)(?:\s*:\s*[^=\n]+)?\s*=\s*['"]?([1-9]\d{1,4})['"]?\s*(?:[;\n]|$)"""
)
CONST_TERNARY_PORT = re.compile(
    r"""\b(?:const|let|var)\s+([A-Za-z_$]\w*)(?:\s*:\s*[^=\n]+)?\s*=([^;]{0,200})"""
)
CONST_PORT_USE = re.compile(
    r"(?:PORT=|--port(?:=|\s+))\$\{\s*([A-Za-z_$]\w*)\s*\}|\.listen\s*\(\s*([A-Za-z_$]\w*)\s*[,)]"
)
FIXED_BIND_LISTEN = re.compile(
    r"""\.listen\s*\(\s*['"]?([1-9]\d{1,4})['"]?\s*[,)]"""
    r"""|\.bind\s*\(\s*\(?\s*['"](?:localhost|127\.0\.0\.1|0\.0\.0\.0|::1|)['"]\s*,\s*([1-9]\d{1,4})\s*\)"""
    r"""|\.run\s*\([^)\n]*\bport\s*=\s*([1-9]\d{1,4})\b"""
)
FIXED_PORT_ASSIGN = re.compile(
    r"(?<![\w$])(?:export\s+)?(?:E2E_|APP_|SERVER_|WEB_|DEV_)?PORT=['\"]?([1-9]\d{1,4})['\"]?(?=\s|$|[;&|])"
)
FIXED_PORT_FLAG = re.compile(
    r"""--port(?:=|\s+)['"]?([1-9]\d{1,4})['"]?(?=\s|$|[;&|'"})])"""
    r"""|['"]--port['"]\s*,\s*['"]([1-9]\d{1,4})['"]"""
    r"""|\bhttp\.server\s+['"]?([1-9]\d{1,4})['"]?(?=\s|$|[;&|'"])"""
    r"""|\brunserver\s+['"]?(?:(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]):)?([1-9]\d{1,4})['"]?(?=\s|$|[;&|'"])"""
)
SHORT_PORT_CMD = re.compile(
    r"""\b(?:vite|next|nuxt|astro|serve|http-server|live-server|uvicorn|gunicorn|flask|rails|webpack|parcel|storybook|wrangler)\b[^\n;|&]*?(?:(?<!\w)-p(?:=|\s+)['"]?([1-9]\d{2,4})['"]?(?=\s|$|[;&|'"])|['"]-p['"]\s*,\s*['"]([1-9]\d{2,4})['"])""",
    re.IGNORECASE,
)
KILL_BY_NAME = re.compile(
    r"\b(?:pkill|killall)\b"
    r"|\btaskkill\b[^\n;|&]*/im\b"
    r"|\bpgrep\b[^\n;&]*(?<!\|)\|(?!\|)(?:[ \t]*\n)?[^\n;&]*\bkill\b"
    r"|\bkill\b[^\n;|&]*(?:\$\([^)]{0,160}|`[^`\n]{0,160})\b(?:pgrep|pidof)\b"
    r"|\bps\b[^\n;&]*(?<!\|)\|(?!\|)(?:[ \t]*\n)?[^\n;&]*\bgrep\b[^\n;&]*(?<!\|)\|(?!\|)(?:[ \t]*\n)?[^\n;&]*\bkill\b",
    re.IGNORECASE,
)
KILL_BY_PORT = re.compile(
    r"\bfuser\b[^\n;|&]*(?:-[a-zA-Z]*k[a-zA-Z]*\b|--kill\b)"
    r"|\blsof\b[^\n;&]*(?<!\|)\|(?!\|)(?:[ \t]*\n)?[^\n;&]*\bkill\b"
    r"|\bkill\b[^\n;|&]*(?:\$\([^)]{0,160}|`[^`\n]{0,160})\b(?:lsof|ss|netstat|fuser)\b"
    r"|\bkill-port\b"
    r"|\bkillPort\s*\("
    r"|\b(?:ss|netstat)\b[^\n;&]*(?<!\|)\|(?!\|)(?:[ \t]*\n)?[^\n;&]*\bkill\b",
    re.IGNORECASE,
)
PORT_LOOKUP_ASSIGN = re.compile(
    r"\b(?:(?:const|let|var)\s+)?([A-Za-z_$]\w*)\s*=[^\n;]*\b(?:lsof|ss|netstat|fuser)\b",
    re.IGNORECASE,
)
NAME_LOOKUP_ASSIGN = re.compile(
    r"\b(?:(?:const|let|var)\s+)?([A-Za-z_$]\w*)\s*=[^\n;]*\b(?:pgrep|pidof)\b",
    re.IGNORECASE,
)
MULTILINE_PORT_LOOKUP = re.compile(
    r"\b([A-Za-z_$]\w*)\s*=\s*['\"]?\$\([^)]{0,160}\b(?:lsof|ss|netstat|fuser)\b",
    re.IGNORECASE,
)
MULTILINE_NAME_LOOKUP = re.compile(
    r"\b([A-Za-z_$]\w*)\s*=\s*['\"]?\$\([^)]{0,160}\b(?:pgrep|pidof)\b",
    re.IGNORECASE,
)
LOCAL_DECL_END = re.compile(r"\blocal\s+(?:-[A-Za-z]+\s+)*$")
PLAIN_VAR_ASSIGN = re.compile(
    r"""^\s*(?:export\s+)?([A-Za-z_$]\w*)=(?!['"]?['"]?(?:\s|$|[;#]))\S"""
)
KILL_STMT = re.compile(
    r"\b(?:kill|taskkill)\b[^\n;&|]*|(?:process|os)\.kill\s*\([^)\n]*\)",
    re.IGNORECASE,
)
IDENT_RE = re.compile(r"[A-Za-z_$]\w*")
DELEGATED_SCRIPT = re.compile(
    r"\b(?:(?:npm|pnpm|yarn|bun)\s+run|(?:pnpm|yarn|bun))\s+([A-Za-z0-9:_-]+)\b"
)
DELEGATED_WITH_ARGS = re.compile(
    r"""\b(?:(?:npm|pnpm|yarn|bun)\s+run\s+([A-Za-z0-9:_-]+)\s+--\s+"""
    r"""|(?:pnpm|yarn|bun)\s+(?:run\s+)?([A-Za-z0-9:_-]+)\s+(?:--\s+)?)([^;&|\n"'`]+)"""
)
CONFIG_CWD_RE = re.compile(r"""\bcwd\s*:\s*(['"])(?:\./)?([^'"\\]+)\1""")
CONFIG_COMMAND_RE = re.compile(
    r"""\bcommand\s*:\s*(?:'([^'\n]+)'|"([^"\n]+)"|`([^`\n]+)`)"""
)
CONFIG_TEST_MATCH_RE = re.compile(
    r"""\btestMatch\s*:\s*(?:\[([^\]]+)\]|(['"])([^'"\n]+)\2)"""
)
QUOTED_GLOB_RE = re.compile(r"""(['"])([^'"\n]+)\1""")
WEBSERVER_KEY_RE = re.compile(r"\bwebServer\s*:\s*([\[{])")
E2E_SPEC_FILENAME = re.compile(r"\.e2e\.[^/]+$", re.IGNORECASE)
E2E_WF_PREFILTER = re.compile(
    r"(?:^|[^a-z])(?:playwright|cypress|e2e|browser|acceptance)(?:[^a-z]|$)",
    re.IGNORECASE,
)
CONFIG_DIR_RE = re.compile(
    r"""\b(?:testDir\s*:\s*(['"])(?:\./)?([^'"\\]+)\1|specPattern\s*:\s*(['"])(?:\./)?([A-Za-z0-9_./-]+?)/\*)"""
)
PKG_E2E_CMD = re.compile(r"\b(?:playwright|cypress)\b", re.IGNORECASE)
TERNARY_Q = re.compile(r"(?<!\?)\?(?![?.])")
SHELL_VAR_BRACE = re.compile(r"\$\{[^}]*\}")
SHELL_ECHO_LINE = re.compile(
    r"""^([ \t]*(?:echo|printf)\b)((?:"[^"\n`$]*"|'[^'\n]*'|[^\n;|&`$])*)""",
    re.MULTILINE,
)
JS_CONSOLE_CALL = re.compile(r"\bconsole\.(?:log|warn|info|error|debug)\s*\([^;\n]*\)")
CONTINUATION_END = frozenset({"|", "?", ":", "=", ",", "(", "+", "\\"})
SCRIPT_RUNNERS = frozenset(
    {"sh", "bash", "zsh", "node", "tsx", "ts-node", "bun", "deno"}
)


def _blank_python_comments(text: str) -> str:
    from source_scan import blank_spans, python_marks

    marks, whole = python_marks(text)
    spans = [
        (mark.start, mark.close) for mark in marks if mark.kind == tokenize.COMMENT
    ]
    if not whole:
        return HASH_COMMENT.sub(lambda m: m[1] or (" " * len(m[2])), text)
    return blank_spans(text, spans) if spans else text


def strip_comments(name: str, text: str) -> str:
    suffix = name_path(name).suffix.lower()
    if suffix in JS_SUFFIXES:
        from source_scan import code_without_comments

        return code_without_comments(text, suffix)
    if suffix == ".py":
        return _blank_python_comments(text)
    if suffix in SHELL_SUFFIXES:
        return HASH_COMMENT.sub(lambda m: m[1] or (" " * len(m[2])), text)
    return text


def is_e2e_config(path: PurePosixPath) -> bool:
    return bool(E2E_CONFIG_NAME.match(path.name))


def _has_dir(path: PurePosixPath, names: frozenset[str]) -> bool:
    return any(part.lower() in names for part in path.parts[:-1])


def _is_e2e_script(path: PurePosixPath) -> bool:
    if path.suffix.lower() not in SCRIPT_SUFFIXES or SPEC_NAME.search(path.name):
        return False
    if _has_dir(path, E2E_FOLDERS):
        return True
    return not _has_dir(path, UNIT_TEST_DIRS) and bool(
        E2E_SCRIPT_STEM.search(path.stem)
    )


def _matches_test_glob(path: PurePosixPath, test_matches: set[tuple[str, str]]) -> bool:
    posix = path.as_posix()
    for base, pat in test_matches:
        if base in {"", "."}:
            rel = path
        elif posix.startswith(f"{base}/"):
            rel = PurePosixPath(posix[len(base) + 1 :])
        else:
            continue
        if rel.match(pat.removeprefix("./").removeprefix("**/")):
            return True
    return False


def _is_e2e_teardown_file(
    path: PurePosixPath,
    configured_dirs: set[str] | None = None,
    test_matches: set[tuple[str, str]] | None = None,
) -> bool:
    if is_e2e_config(path) or _is_e2e_script(path):
        return True
    if path.suffix.lower() not in SCRIPT_SUFFIXES:
        return False
    if _has_dir(path, E2E_FOLDERS) or (
        test_matches and _matches_test_glob(path, test_matches)
    ):
        return True
    if _has_dir(path, UNIT_TEST_DIRS):
        return False
    if E2E_SPEC_FILENAME.search(path.name):
        return True
    if not configured_dirs:
        return False
    posix = path.as_posix()
    return any(
        d == "." or posix == d or posix.startswith(f"{d}/") for d in configured_dirs
    )


def line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _is_assign_eq(text: str, index: int) -> bool:
    prev = text[index - 1 : index]
    nxt = text[index + 1 : index + 2]
    return prev not in ("=", "!", "<", ">", ":") and nxt not in ("=", ">")


def _is_stmt_boundary(text: str, index: int, pos: int) -> bool:
    ch = text[index]
    if ch in (";", "}"):
        return True
    if ch == "\n":
        next_line = text[index + 1 : pos].lstrip(" \t")
        if next_line.startswith(("?", ":", "&&", "||")):
            return False
        prev_start = text.rfind("\n", 0, index) + 1
        prev_line = text[prev_start:index].rstrip(" \t\r")
        return not prev_line or prev_line[-1] not in CONTINUATION_END
    if ch == "{":
        return text[index - 1 : index] != "$"
    if ch == "&":
        return text[index - 1 : index] == "&" and not TERNARY_Q.search(text[index:pos])
    return ch == "=" and _is_assign_eq(text, index)


def _step_prefix(text: str, index: int, paren: int, pos: int) -> tuple[int, bool]:
    ch = text[index]
    if ch == ")":
        return paren + 1, False
    if ch == "(" and paren > 0:
        return paren - 1, False
    return paren, paren == 0 and _is_stmt_boundary(text, index, pos)


def _prefix_start(text: str, pos: int) -> int:
    paren = 0
    for index in range(pos - 1, -1, -1):
        paren, stop = _step_prefix(text, index, paren, pos)
        if stop:
            return index + 1
    return 0


def _statement_prefix(text: str, pos: int) -> str:
    segment = text[_prefix_start(text, pos) : pos]
    comma = segment.rfind(",")
    if comma >= 0 and "os.environ.get(" not in segment and "os.getenv(" not in segment:
        segment = segment[comma + 1 :]
    return segment


def _env_port_cond(cond: str) -> bool:
    parts = [part.strip() for part in cond.split("&&") if part.strip()]
    return bool(parts) and all(ENV_PORT_VAR.search(part) for part in parts)


def _has_env_guard(text: str, pos: int) -> bool:
    prefix = _statement_prefix(text, pos)
    if FREE_PORT_HELPER.search(prefix):
        return True
    ternary_hits = list(TERNARY_Q.finditer(prefix))
    if ternary_hits:
        last_q = ternary_hits[-1]
        cond = prefix[: last_q.start()]
        after_q = prefix[last_q.end() :]
        if ":" in after_q:
            env_part = prefix if _env_port_cond(cond) else after_q.rsplit(":", 1)[-1]
        else:
            env_part = after_q
    else:
        env_part = prefix
    if ENV_PORT_VAR.search(env_part):
        return True
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    line = text[line_start : len(text) if line_end < 0 else line_end]
    return bool(ENV_DESTRUCTURE.search(line))


def _ternary_fixed_port(expr: str) -> str | None:
    hit = TERNARY_Q.search(expr)
    if hit is None:
        return None
    cond = expr[: hit.start()]
    true_br, sep, false_br = expr[hit.end() :].partition(":")
    if not sep:
        return None
    if t_lit := POS_PORT_LITERAL.match(true_br.strip()):
        return t_lit[1]
    if (f_lit := POS_PORT_LITERAL.match(false_br.strip())) and not _env_port_cond(cond):
        return f_lit[1]
    return None


def _step_brace(ch: str, brace: int) -> tuple[int, bool]:
    if ch == "}":
        return brace + 1, False
    if ch == "{":
        return (brace, True) if brace == 0 else (brace - 1, False)
    return brace, False


def _inside_free_port_call(code: str, pos: int) -> bool:
    brace = 0
    for index in range(pos - 1, -1, -1):
        brace, hit = _step_brace(code[index], brace)
        if hit:
            return bool(FREE_PORT_CALL_END.search(code[max(0, index - 80) : index]))
    return False


def _port_prop_literal(
    code: str, match: re.Match[str], consts: dict[str, tuple[int, str]]
) -> str | None:
    value = match[2].strip()
    if _inside_free_port_call(code, match.start()):
        return None
    if cond := _ternary_fixed_port(value):
        return cond
    if ENV_PORT_VAR.search(value) or FREE_PORT_HELPER.search(value):
        return None
    if value in consts:
        return consts[value][1]
    literal = POS_PORT_LITERAL.match(value)
    return None if literal is None else literal[1]


_PORT_HINT = "read the port from an env var or a free-port helper"
_URL_HINT = "read the port or base URL from an env var or a free-port helper"
_KILL_HINT = "stop only the PID or process group started by this run"


def _add_line_hit(
    hits: list[str], seen_lines: set[int], line: int, message: str
) -> None:
    if line not in seen_lines:
        seen_lines.add(line)
        hits.append(message)


def _const_port_use_hits(
    name: str,
    code: str,
    consts: dict[str, tuple[int, str]],
    seen_lines: set[int],
) -> list[str]:
    hits: list[str] = []
    for match in LOCAL_VAR_URL.finditer(code):
        if match[1] in consts and not _has_env_guard(code, match.start()):
            line = line_of(code, match.start())
            msg = f"{name}:{line} hard-codes localhost port {consts[match[1]][1]} via `{match[1]}`; {_PORT_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    for match in CONST_PORT_USE.finditer(code):
        if (ident := match[1] or match[2]) in consts:
            line = line_of(code, match.start())
            msg = f"{name}:{line} hard-codes server port {consts[ident][1]} via `{ident}`; {_PORT_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    return hits


def _js_port_prop_hits(name: str, code: str, seen_lines: set[int]) -> list[str]:
    consts: dict[str, tuple[int, str]] = {}
    for match in CONST_NUM_PORT.finditer(code):
        consts[match[1]] = (line_of(code, match.start()), match[2])
    for match in CONST_TERNARY_PORT.finditer(code):
        if match[1] not in consts and (port := _ternary_fixed_port(match[2])):
            consts[match[1]] = (line_of(code, match.start()), port)
    hits: list[str] = []
    for match in PORT_PROP.finditer(code):
        if port := _port_prop_literal(code, match, consts):
            line = line_of(code, match.start())
            msg = f"{name}:{line} hard-codes server port {port}; {_PORT_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    if "port" in consts:
        for match in SHORTHAND_PORT_PROP.finditer(code):
            if not _inside_free_port_call(code, match.start()) and not _has_env_guard(
                code, match.start()
            ):
                line = line_of(code, match.start())
                msg = f"{name}:{line} hard-codes server port {consts['port'][1]} via `port`; {_PORT_HINT}"
                _add_line_hit(hits, seen_lines, line, msg)
    return hits + (
        _const_port_use_hits(name, code, consts, seen_lines) if consts else []
    )


def _fixed_command_port(line: str) -> str | None:
    if assign := FIXED_PORT_ASSIGN.search(line):
        return assign[1]
    if flag := FIXED_PORT_FLAG.search(line):
        return next(group for group in flag.groups() if group)
    if short := SHORT_PORT_CMD.search(line):
        return short[1] or short[2]
    if bind := FIXED_BIND_LISTEN.search(line):
        return bind[1] or bind[2] or bind[3]
    return None


def _joined_command_lines(code: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    start_no = 0
    buf = ""
    for line_no, raw in enumerate(code.splitlines(), 1):
        if not buf:
            start_no = line_no
        stripped = raw.rstrip(" \t")
        if (
            stripped.endswith("\\")
            and (len(stripped) - len(stripped.rstrip("\\"))) % 2 == 1
        ):
            buf = f"{buf} {stripped[:-1]}" if buf else stripped[:-1]
            continue
        out.append((start_no, f"{buf} {raw}" if buf else raw))
        buf = ""
    if buf:
        out.append((start_no, buf))
    return out


def _command_port_hits(name: str, code: str, seen_lines: set[int]) -> list[str]:
    hits: list[str] = []
    for line_no, line in _joined_command_lines(code):
        if line_no not in seen_lines and (port := _fixed_command_port(line)):
            msg = f"{name}:{line_no} hard-codes server port {port}; {_PORT_HINT}"
            _add_line_hit(hits, seen_lines, line_no, msg)
    return hits


def _bind_listen_hits(name: str, code: str, seen_lines: set[int]) -> list[str]:
    hits: list[str] = []
    for match in FIXED_BIND_LISTEN.finditer(code):
        if port := match[1] or match[2] or match[3]:
            line = line_of(code, match.start())
            msg = f"{name}:{line} hard-codes server port {port}; {_PORT_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    return hits


def _port_hits_in_text(name: str, code: str, *, is_js: bool) -> list[str]:
    seen_lines: set[int] = set()
    hits: list[str] = []
    for match in COND_LOCAL_URL.finditer(code):
        line = line_of(code, match.start())
        msg = f"{name}:{line} hard-codes localhost port {match[1]}; {_URL_HINT}"
        _add_line_hit(hits, seen_lines, line, msg)
    for match in LOCAL_PORT_URL.finditer(code):
        if not _has_env_guard(code, match.start()):
            line = line_of(code, match.start())
            msg = f"{name}:{line} hard-codes localhost port {match[1]}; {_URL_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    if is_js:
        hits += _js_port_prop_hits(name, code, seen_lines)
    hits += _bind_listen_hits(name, code, seen_lines)
    return hits + _command_port_hits(name, code, seen_lines)


def _stmt_tainted_kind(body: str, tainted: dict[str, str]) -> str | None:
    return next(
        (
            tainted[key]
            for ident in IDENT_RE.findall(body)
            if (key := ident if ident in tainted else ident.lstrip("$")) in tainted
        ),
        None,
    )


def _tainted_kill_kind(line: str, tainted: dict[str, str]) -> str | None:
    if not tainted:
        return None
    for stmt in KILL_STMT.finditer(line):
        if kind := _stmt_tainted_kind(stmt[0], tainted):
            return kind
    return None


RESERVED_TAINT_NAMES = frozenset({"kill", "taskkill", "process", "os"})


def _multiline_taint_map(code: str) -> dict[int, list[tuple[str, str]]]:
    grouped: dict[int, list[tuple[str, str]]] = {}
    for pattern, kind in (
        (MULTILINE_PORT_LOOKUP, "port"),
        (MULTILINE_NAME_LOOKUP, "process name"),
    ):
        for match in pattern.finditer(code):
            if match[1] not in RESERVED_TAINT_NAMES:
                grouped.setdefault(line_of(code, match.end()), []).append(
                    (match[1], kind)
                )
    return grouped


def _is_local_shell_decl(code: str, pos: int) -> bool:
    return bool(LOCAL_DECL_END.search(code[max(0, pos - 24) : pos]))


def _file_lookup_taints(code: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for pattern, kind in (
        (PORT_LOOKUP_ASSIGN, "port"),
        (MULTILINE_PORT_LOOKUP, "port"),
        (NAME_LOOKUP_ASSIGN, "process name"),
        (MULTILINE_NAME_LOOKUP, "process name"),
    ):
        for match in pattern.finditer(code):
            if match[1] not in RESERVED_TAINT_NAMES and not _is_local_shell_decl(
                code, match.start()
            ):
                found[match[1]] = kind
    return found


def _update_tainted_vars(
    line_no: int,
    line: str,
    tainted: dict[str, str],
    local_tainted: set[str],
    multiline_taints: dict[int, list[tuple[str, str]]],
) -> None:
    if extra := multiline_taints.get(line_no):
        tainted.update(extra)
    for pattern, kind in (
        (PORT_LOOKUP_ASSIGN, "port"),
        (NAME_LOOKUP_ASSIGN, "process name"),
    ):
        if (hit := pattern.search(line)) and hit[1] not in RESERVED_TAINT_NAMES:
            tainted[hit[1]] = kind
            if _is_local_shell_decl(line, hit.start()):
                local_tainted.add(hit[1])
            return
    if plain := PLAIN_VAR_ASSIGN.match(line):
        tainted.pop(plain[1], None)
        local_tainted.discard(plain[1])


def _direct_kill_hits(name: str, code: str, seen_lines: set[int]) -> list[str]:
    hits: list[str] = []
    suffix = PurePosixPath(name).suffix.lower()
    if suffix in SHELL_SUFFIXES:
        scan_code = SHELL_ECHO_LINE.sub(lambda m: f"{m[1]}{' ' * len(m[2])}", code)
    elif suffix in JS_SUFFIXES:
        scan_code = JS_CONSOLE_CALL.sub(lambda m: " " * len(m[0]), code)
    else:
        scan_code = code
    for pattern, label in ((KILL_BY_PORT, "port"), (KILL_BY_NAME, "process name")):
        for match in pattern.finditer(scan_code):
            line = line_of(scan_code, match.start())
            msg = f"{name}:{line} kills servers by {label}; {_KILL_HINT}"
            _add_line_hit(hits, seen_lines, line, msg)
    return hits


def _teardown_kill_hits(name: str, code: str) -> list[str]:
    from source_scan import lacks

    if lacks(code, ("kill", "fuser")):
        return []
    seen_lines: set[int] = set()
    hits = _direct_kill_hits(name, code, seen_lines)
    tainted = _file_lookup_taints(code)
    if not (
        tainted or PORT_LOOKUP_ASSIGN.search(code) or NAME_LOOKUP_ASSIGN.search(code)
    ):
        return hits
    local_tainted: set[str] = set()
    multiline_taints = _multiline_taint_map(code)
    for line_no, line in enumerate(code.splitlines(), 1):
        _update_tainted_vars(line_no, line, tainted, local_tainted, multiline_taints)
        if line_no not in seen_lines and (kind := _tainted_kill_kind(line, tainted)):
            msg = f"{name}:{line_no} kills servers by {kind}; {_KILL_HINT}"
            _add_line_hit(hits, seen_lines, line_no, msg)
        if local_tainted and "}" in SHELL_VAR_BRACE.sub("", line):
            for var in local_tainted:
                tainted.pop(var, None)
            local_tainted.clear()
    return hits


def _package_script_hits(name: str, lines: list[str], key: str, cmd: str) -> list[str]:
    quoted = f'"{key}"'
    line_no = next((n for n, line in enumerate(lines, 1) if quoted in line), 1)
    hits: list[str] = []
    if _teardown_kill_hits(name, cmd):
        hits.append(
            f"{name}:{line_no} script `{key}` kills servers by port or name; {_KILL_HINT}"
        )
    if port := _fixed_command_port(cmd):
        hits.append(
            f"{name}:{line_no} script `{key}` hard-codes server port {port}; {_PORT_HINT}"
        )
    elif url := next(
        (u for u in LOCAL_PORT_URL.finditer(cmd) if not _has_env_guard(cmd, u.start())),
        None,
    ):
        hits.append(
            f"{name}:{line_no} script `{key}` hard-codes localhost port {url[1]}; {_PORT_HINT}"
        )
    return hits


def _collect_script_keys(
    scripts: dict[str, str], key: str, seen: frozenset[str] = frozenset()
) -> set[str]:
    if key not in scripts or key in seen:
        return set()
    next_seen = seen | {key}
    collected = {key}
    for ref in DELEGATED_SCRIPT.findall(scripts[key]):
        if ref in scripts:
            collected |= _collect_script_keys(scripts, ref, next_seen)
    return collected


def manifest_scripts(text: str) -> dict[str, str]:
    try:
        manifest = json.loads(text)
    except ValueError:
        return {}
    scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
    if not isinstance(scripts, dict):
        return {}
    return {
        key: cmd
        for key, cmd in scripts.items()
        if isinstance(key, str) and isinstance(cmd, str)
    }


def _package_e2e_scripts(
    text: str,
    extra_seeds: set[str] | None = None,
    extra_calls: list[tuple[str, str]] | None = None,
) -> list[tuple[str, str]]:
    str_scripts = manifest_scripts(text)
    if not str_scripts:
        return []
    seeds = set(extra_seeds or ())
    selected: set[str] = set()
    for key, cmd in str_scripts.items():
        if key in seeds or E2E_SCRIPT_KEY.search(key) or PKG_E2E_CMD.search(cmd):
            selected |= _collect_script_keys(str_scripts, key)
    entries: list[tuple[str, str]] = []
    for key, cmd in str_scripts.items():
        if key in selected:
            entries.append((key, cmd))
            for match in DELEGATED_WITH_ARGS.finditer(cmd):
                child = match[1] or match[2]
                if child in str_scripts:
                    entries.append((key, f"{str_scripts[child]} {match[3].strip()}"))
    for child, fwd in extra_calls or ():
        if child in str_scripts:
            entries.append((child, f"{str_scripts[child]} {fwd}"))
    return entries


TARGET_SUFFIXES = ("", ".ts", ".js", ".mjs", ".cjs", ".mts", ".cts", ".sh", ".py")


def _resolve_repo_target(base_dir: str, raw: str, texts: dict[str, str]) -> str | None:
    joined = posixpath.normpath(
        posixpath.join(base_dir, raw) if base_dir and base_dir != "." else raw
    )
    return next(
        (
            f"{joined}{suffix}"
            for suffix in TARGET_SUFFIXES
            if f"{joined}{suffix}" in texts
        ),
        None,
    )


def _is_script_target(resolved: str) -> bool:
    path = PurePosixPath(resolved)
    return (
        path.suffix.lower() in SCRIPT_SUFFIXES
        and not SPEC_NAME.search(path.name)
        and not is_e2e_config(path)
        and path.name != "hard-eng.py"
    )


def _segment_script_operand(tokens: list[str]) -> str | None:
    from workflow_shell import skip_launcher_prefix

    args = skip_launcher_prefix(tokens)
    if not args:
        return None
    head = PurePosixPath(args[0]).name.lower()
    if head in SCRIPT_RUNNERS or head.startswith("python"):
        rest = args[1:]
        if head in {"bun", "deno"} and rest and rest[0] == "run":
            rest = rest[1:]
        if head in {"sh", "bash", "zsh"} and "-c" in rest:
            return None
        if head.startswith("python") and "-m" in rest:
            return None
        return next((tok for tok in rest if not tok.startswith("-")), None)
    if "/" in args[0] or PurePosixPath(args[0]).suffix.lower() in SCRIPT_SUFFIXES:
        return args[0]
    return None


def _norm_config_dir(base: str, raw: str) -> str:
    joined = posixpath.join(base, raw) if base and base != "." else raw
    normed = posixpath.normpath(joined).strip("/")
    return "." if not normed else normed


def _balanced_end(text: str, start: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for idx in range(start, len(text)):
        if text[idx] == open_ch:
            depth += 1
        elif text[idx] == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def _webserver_blocks(code: str) -> list[str]:
    blocks: list[str] = []
    for hit in WEBSERVER_KEY_RE.finditer(code):
        open_pos = hit.end() - 1
        if hit[1] == "{":
            end = _balanced_end(code, open_pos, "{", "}")
            if end > open_pos:
                blocks.append(code[open_pos : end + 1])
            continue
        arr_end = _balanced_end(code, open_pos, "[", "]")
        pos = open_pos + 1
        while arr_end > open_pos and (obj_start := code.find("{", pos, arr_end)) >= 0:
            obj_end = _balanced_end(code, obj_start, "{", "}")
            if obj_end < 0 or obj_end >= arr_end:
                break
            blocks.append(code[obj_start : obj_end + 1])
            pos = obj_end + 1
    return blocks


def _collect_config_test_matches(
    code: str, match_bases: list[str], test_matches: set[tuple[str, str]]
) -> None:
    for match in CONFIG_TEST_MATCH_RE.finditer(code):
        globs = (
            [m[2] for m in QUOTED_GLOB_RE.finditer(match[1])]
            if match[1]
            else [match[3]]
        )
        for glob in globs:
            if glob and not glob.startswith("*/*") and "*" in glob:
                for match_base in match_bases:
                    test_matches.add((match_base, glob))


def _collect_one_config_meta(
    name: str,
    text: str,
    seeds: dict[str, set[str]],
    calls: dict[str, list[tuple[str, str]]],
    test_dirs: set[str],
    test_matches: set[tuple[str, str]],
) -> None:
    base = PurePosixPath(name).parent.as_posix()
    code = strip_comments(name, text)
    match_bases: list[str] = []
    for match in CONFIG_DIR_RE.finditer(code):
        if raw_dir := match[2] or match[4]:
            normed = _norm_config_dir(base, raw_dir)
            match_bases.append(normed)
            if normed != ".":
                test_dirs.add(normed)
    _collect_config_test_matches(code, match_bases or [base], test_matches)
    for block in _webserver_blocks(code) or [code]:
        cwd_m = CONFIG_CWD_RE.search(block)
        target_dir = _norm_config_dir(base, cwd_m[2]) if cwd_m else base
        if found := DELEGATED_SCRIPT.findall(block):
            seeds.setdefault(target_dir, set()).update(found)
        for m in DELEGATED_WITH_ARGS.finditer(block):
            calls.setdefault(target_dir, []).append((m[1] or m[2], m[3].strip()))


_ConfigMeta = tuple[
    dict[str, set[str]],
    dict[str, list[tuple[str, str]]],
    set[str],
    set[tuple[str, str]],
]


def _config_script_metadata(texts: dict[str, str]) -> _ConfigMeta:
    seeds: dict[str, set[str]] = {}
    calls: dict[str, list[tuple[str, str]]] = {}
    test_dirs: set[str] = set()
    test_matches: set[tuple[str, str]] = set()
    for name, text in texts.items():
        if not name.startswith(UNOWNED) and is_e2e_config(name_path(name)):
            _collect_one_config_meta(name, text, seeds, calls, test_dirs, test_matches)
    return seeds, calls, test_dirs, test_matches


def _cmd_script_targets(cmd: str, base: str, texts: dict[str, str]) -> set[str]:
    from workflow_shell import split_shell_segments

    found: set[str] = set()
    for line in cmd.splitlines():
        for seg in split_shell_segments(line):
            operand = _segment_script_operand(seg.tokens)
            if (
                operand
                and (resolved := _resolve_repo_target(base, operand, texts))
                and _is_script_target(resolved)
            ):
                found.add(resolved)
    return found


def _config_targets(name: str, base: str, text: str, texts: dict[str, str]) -> set[str]:
    from coverage_sources import PLAYWRIGHT_GLOBAL

    code = strip_comments(name, text)
    found: set[str] = set()
    for match in PLAYWRIGHT_GLOBAL.finditer(code):
        if resolved := _resolve_repo_target(base, match[2], texts):
            found.add(resolved)
    for block in _webserver_blocks(code) or [code]:
        cwd_m = CONFIG_CWD_RE.search(block)
        cmd_base = _norm_config_dir(base, cwd_m[2]) if cwd_m else base
        for cmd_match in CONFIG_COMMAND_RE.finditer(block):
            found |= _cmd_script_targets(
                cmd_match[1] or cmd_match[2] or cmd_match[3], cmd_base, texts
            )
    return found


def _workflow_script_targets(text: str, texts: dict[str, str]) -> set[str]:
    if not E2E_WF_PREFILTER.search(text):
        return set()
    import yaml

    from e2e_workflow_scope import defaults_working_dir

    try:
        wf = yaml.safe_load(text)
    except yaml.YAMLError:
        return set()
    jobs = wf.get("jobs") if isinstance(wf, dict) else None
    if not isinstance(jobs, dict):
        return set()
    wf_wd = defaults_working_dir(wf)
    found: set[str] = set()
    for job_name, job in jobs.items():
        if not isinstance(job, dict) or not isinstance(steps := job.get("steps"), list):
            continue
        job_body = {k: v for k, v in job.items() if k != "needs"}
        if not E2E_WF_PREFILTER.search(
            f"{job_name} {json.dumps(job_body, default=str)}"
        ):
            continue
        job_wd = defaults_working_dir(job) or wf_wd or "."
        for step in steps:
            if isinstance(step, dict) and isinstance(run := step.get("run"), str):
                wd = step.get("working-directory")
                base = wd.strip() if isinstance(wd, str) and wd.strip() else job_wd
                found |= _cmd_script_targets(run, base, texts)
    return found


def _file_targets(
    name: str, text: str, texts: dict[str, str], meta: _ConfigMeta
) -> set[str]:
    if name.startswith(UNOWNED):
        return set()
    path = name_path(name)
    base = path.parent.as_posix()
    if path.name == "package.json":
        entries = _package_e2e_scripts(
            text, meta[0].get(base, set()), meta[1].get(base, [])
        )
        return set().union(
            *(_cmd_script_targets(cmd, base, texts) for _, cmd in entries)
        )
    if is_e2e_config(path):
        return _config_targets(name, base, text, texts)
    if name.startswith(".github/workflows/") and name.endswith((".yml", ".yaml")):
        return _workflow_script_targets(text, texts)
    return set()


def _file_port_and_teardown_hits(
    name: str, text: str, referenced: set[str], meta: _ConfigMeta
) -> list[str]:
    if name.startswith(UNOWNED):
        return []
    path = name_path(name)
    if path.name == "package.json":
        base = path.parent.as_posix()
        entries = _package_e2e_scripts(
            text, meta[0].get(base, set()), meta[1].get(base, [])
        )
        if not entries:
            return []
        lines = text.splitlines()
        return [h for k, c in entries for h in _package_script_hits(name, lines, k, c)]
    is_ref = name in referenced
    check_ports = is_ref or is_e2e_config(path) or _is_e2e_script(path)
    check_teardown = is_ref or _is_e2e_teardown_file(path, meta[2], meta[3])
    if not (check_ports or check_teardown):
        return []
    code = strip_comments(name, text)
    hits = (
        _port_hits_in_text(name, code, is_js=path.suffix.lower() in JS_SUFFIXES)
        if check_ports
        else []
    )
    return hits + (_teardown_kill_hits(name, code) if check_teardown else [])


def e2e_port_hits(texts: dict[str, str]) -> list[str]:
    """Fail when an E2E config or script hard-codes a localhost port or kills servers by port or name."""
    meta = _config_script_metadata(texts)
    referenced: set[str] = set().union(
        *(_file_targets(name, text, texts, meta) for name, text in texts.items())
    )
    return [
        hit
        for name, text in sorted(texts.items())
        for hit in _file_port_and_teardown_hits(name, text, referenced, meta)
    ]
