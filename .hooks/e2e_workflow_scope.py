"""Hosted E2E workflow command classification, target detection and config-dir scope."""

import json
import posixpath
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from e2e_accounts import (
    HOSTED_TARGET_WORD,
    HOSTED_URL_RE,
    config_is_hosted,
    config_test_dirs,
)
from e2e_ports import (
    DELEGATED_SCRIPT,
    E2E_SCRIPT_KEY,
    E2E_SCRIPT_STEM,
    manifest_scripts,
    strip_comments,
)
from project_files import name_path

E2E_JOB_RE = re.compile(
    r"(?:^|[^a-z])(?:playwright|cypress|e2e|browser[-_\s]+tests?)(?:[^a-z]|$)",
    re.IGNORECASE,
)
STEM_WORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z0-9]|$)|[A-Z]?[a-z]+|\d+")
BROWSER_TEST_WORDS = frozenset(
    {"browser", "ui", "smoke"}
    | {
        f"{p}{s}"
        for p in ("browser", "ui", "smoke")
        for s in ("test", "tests", "spec", "specs")
    }
)
MAKE_TARGET_HEADER = re.compile(r"^([^:=#\t][^:=#]*?):(?!=)(.*)$")
_MAKE_OPTS: dict[
    str, tuple[set[str], tuple[str, ...], set[str], tuple[str, ...], tuple[str, ...]]
] = {
    "make": (
        {"-C", "--directory"},
        ("--directory=",),
        {"-f", "--file", "--makefile"},
        ("--file=", "--makefile="),
        ("GNUmakefile", "makefile", "Makefile"),
    ),
    "just": (
        {"-d", "--working-directory"},
        ("--working-directory=",),
        {"-f", "--justfile"},
        ("--justfile=",),
        ("justfile", "Justfile", ".justfile"),
    ),
}
PY_RUNNER_RE = re.compile(r"\b(?:pytest|unittest)\b", re.IGNORECASE)
JS_PW_CMD_RE = re.compile(
    r"""(?:^|[\s/"'])playwright(?:@[^\s/"']+)?(?:\s|$)""", re.IGNORECASE
)
JS_CY_CMD_RE = re.compile(
    r"""(?:^|[\s/"'])cypress(?:@[^\s/"']+)?(?:\s|$)""", re.IGNORECASE
)
CONFIG_BASE_URL_VAL = re.compile(
    r"""['"]?(?:baseURL|baseUrl)['"]?\s*[:=]\s*([^;,}\n]+)""", re.IGNORECASE
)
DEFAULT_PW_CONFIG = re.compile(r"^playwright\.config\.[^/]+$", re.IGNORECASE)
DEFAULT_CY_CONFIG = re.compile(r"^cypress\.config\.[^/]+$", re.IGNORECASE)
LOCAL_URL_RE = re.compile(
    r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::|/|\s|['\"`]|$)",
    re.IGNORECASE,
)
TARGET_KEY = re.compile(
    r"(?:^|_)(?:BASE_?URL|APP_URL|SITE_URL|TARGET_URL|STAGING_URL|PREVIEW_URL|PROD_URL|DEPLOYED_URL|HOSTED_URL)$"
    r"|^(?:E2E|PLAYWRIGHT|CYPRESS)_(?:BASE_?|APP_|SITE_|TARGET_|STAGING_|PREVIEW_|PROD_|DEPLOYED_|HOSTED_)?URL$",
    re.IGNORECASE,
)
TARGET_FLAG = re.compile(r"--(?:base-?url|baseURL)[= ]+(\S+)", re.IGNORECASE)
CYPRESS_CONFIG_URL = re.compile(
    r"""--config(?:=|\s+)['"]?[^'"\n]*\bbaseUrl\s*=\s*([^\s,'"]+)""",
    re.IGNORECASE,
)
CONFIG_FLAG = re.compile(
    r"(?:--config-file|--config|-c)(?:=|\s+)['\"]?([^\s'\"]+)['\"]?"
)
LOCAL_STACK_E2E = re.compile(r"\bscripts/local-stack\.sh\s+e2e\b")
NON_TEST_TARGET = re.compile(
    r"report|archive|upload|clean|summary|publish|notify|artifact", re.IGNORECASE
)
UNIT_PYTEST_ARG = re.compile(r"(?:^|/)unit(?:/|$)", re.IGNORECASE)
E2E_PY_ARG = re.compile(
    r"(?:e2e|browser|playwright|cypress|acceptance|smoke|staging|integration|spec)",
    re.IGNORECASE,
)
PYTEST_VALUE_FLAGS = frozenset({"-c", "-k", "-m", "-o", "-n", "-p", "--rootdir"})
UNITTEST_DIR_FLAGS = frozenset(
    {"-s", "--start-directory", "-t", "--top-level-directory"}
)
PY_SKIP_FLAGS = frozenset({"-u", "-B", "-E", "-s", "-S", "-O", "-OO", "-I"})
UV_DIR_FLAGS = frozenset({"-C", "--directory"})
UV_RUN_VALUE_FLAGS = (
    UV_DIR_FLAGS
    | frozenset({"-f", "-p", "--cache-dir", "--config-file", "--default-index"})
    | frozenset({"--env-file", "--exclude-newer", "--extra", "--extra-index-url"})
    | frozenset({"--find-links", "--group", "--index", "--index-url", "--link-mode"})
    | frozenset({"--package", "--prerelease", "--project", "--python", "--resolution"})
    | frozenset({"--with", "--with-editable", "--with-requirements"})
)
PKG_DIR_FLAGS = frozenset({"-C", "--cwd", "--dir", "--prefix"})
PKG_MGR_VALUE_FLAGS = PKG_DIR_FLAGS | frozenset({"-w", "--workspace"})
WORKSPACE_HARD_ENG = re.compile(
    r"^(?:\$GITHUB_WORKSPACE|\$\{GITHUB_WORKSPACE\}|\$\{\{\s*github\.workspace\s*\}\})/\.hooks/hard-eng\.py$"
)
PkgInfo = tuple[dict[str, dict[str, str]], dict[str, set[str]]]


def str_env(mapping: object) -> dict[str, str]:
    if not isinstance(mapping, dict):
        return {}
    return {str(k): str(v) for k, v in mapping.items() if v is not None}


def _defaults_run_str(mapping: dict[object, object], key: str) -> str:
    defaults = mapping.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    val = run.get(key) if isinstance(run, dict) else None
    return val.strip() if isinstance(val, str) else ""


def defaults_working_dir(mapping: dict[object, object]) -> str:
    return _defaults_run_str(mapping, "working-directory")


def defaults_shell(mapping: dict[object, object]) -> str:
    return _defaults_run_str(mapping, "shell").lower()


def step_working_dir(step: dict[object, object], default_wd: str) -> str:
    wd = step.get("working-directory")
    return wd.strip() if isinstance(wd, str) and wd.strip() else default_wd


def step_shell(step: dict[object, object], default_shell: str) -> str:
    shell = step.get("shell")
    return (
        shell.strip().lower()
        if isinstance(shell, str) and shell.strip()
        else default_shell
    )


def join_wd(wd: str, raw: str) -> str:
    joined = posixpath.join(wd, raw) if wd else raw
    return posixpath.normpath(joined).strip("/")


def norm_wd_key(wd: str) -> str:
    normed = posixpath.normpath(wd).strip("/") if wd else ""
    return "" if normed == "." else normed


def job_steps(job: dict[object, object]) -> list[dict[object, object]]:
    listed = job.get("steps")
    return (
        [item for item in listed if isinstance(item, dict)]
        if isinstance(listed, list)
        else []
    )


def _step_quote_char(
    ch: str, state: tuple[str, bool, bool, str]
) -> tuple[str, tuple[str, bool, bool, str]]:
    quote, escaped, in_comment, prev = state
    if in_comment:
        return ch, ("", False, ch != "\n", ch)
    if escaped:
        return ch, (quote, False, False, ch)
    if not quote and ch == "#" and (not prev or prev.isspace() or prev in ";|&("):
        return ch, ("", False, True, ch)
    if ch == "\\" and quote != "'":
        return ch, (quote, True, False, ch)
    if not quote and ch in ("'", '"'):
        return ch, (ch, False, False, ch)
    if quote and ch == quote:
        return ch, ("", False, False, ch)
    return (" " if quote and ch == "\n" else ch), (quote, False, False, ch)


def _flatten_shell_quotes(run: str) -> str:
    if "\n" not in run or ("'" not in run and '"' not in run):
        return run
    state: tuple[str, bool, bool, str] = ("", False, False, "")
    out: list[str] = []
    for ch in run:
        emitted, state = _step_quote_char(ch, state)
        out.append(emitted)
    return "".join(out)


def shell_lines(run: str) -> list[str]:
    from workflow_shell import logical_shell_lines

    joined = "\n".join(line for _, line, _ in logical_shell_lines(run))
    return _flatten_shell_quotes(joined).splitlines()


def scan_dir_flags(
    args: list[str],
    start: int,
    wd: str,
    value_flags: frozenset[str],
    dir_flags: frozenset[str] = frozenset(),
    dir_eq: tuple[str, ...] = (),
) -> tuple[int, str]:
    pos, eff_wd = start, wd
    while pos < len(args) and args[pos].startswith("-"):
        flag = args[pos]
        if flag == "--":
            return pos + 1, eff_wd
        if flag in dir_flags and pos + 1 < len(args):
            eff_wd = join_wd(eff_wd, args[pos + 1])
            pos += 2
        elif dir_eq and flag.startswith(dir_eq):
            eff_wd = join_wd(eff_wd, flag.split("=", 1)[1])
            pos += 1
        else:
            pos += 2 if flag in value_flags else 1
    return pos, eff_wd


def strip_uv_run_with_dir(args: list[str], wd: str) -> tuple[list[str], str]:
    if not (
        len(args) >= 3
        and PurePosixPath(args[0]).name.lower() == "uv"
        and args[1] == "run"
    ):
        return args, wd
    pos, eff_wd = scan_dir_flags(
        args, 2, wd, UV_RUN_VALUE_FLAGS, UV_DIR_FLAGS, ("--directory=",)
    )
    return args[pos:], eff_wd


def _is_repo_hard_eng_script(arg: str, wd: str) -> bool:
    if WORKSPACE_HARD_ENG.match(arg):
        return True
    if arg.startswith("/"):
        return False
    return join_wd(wd, arg) == ".hooks/hard-eng.py"


def segment_cleanup_args(tokens: list[str], wd: str = "") -> list[str] | None:
    from workflow_shell import skip_launcher_prefix

    args, eff_wd = strip_uv_run_with_dir(skip_launcher_prefix(tokens), wd)
    if not args:
        return None
    head = PurePosixPath(args[0]).name.lower()
    if (
        head == "hard-eng.py"
        and _is_repo_hard_eng_script(args[0], eff_wd)
        and len(args) >= 2
        and args[1] == "e2e-cleanup"
    ):
        return args[2:]
    if not head.startswith("python"):
        return None
    idx = next(
        (pos for pos in range(1, len(args)) if args[pos] not in PY_SKIP_FLAGS),
        len(args),
    )
    if (
        idx + 1 < len(args)
        and _is_repo_hard_eng_script(args[idx], eff_wd)
        and args[idx + 1] == "e2e-cleanup"
    ):
        return args[idx + 2 :]
    return None


def _calls_any_script(
    cmds: dict[str, str],
    key: str,
    targets: set[str],
    seen: frozenset[str] = frozenset(),
) -> bool:
    if key in seen or key not in cmds:
        return False
    for ref in DELEGATED_SCRIPT.findall(cmds[key]):
        if ref in targets or _calls_any_script(cmds, ref, targets, seen | {key}):
            return True
    return False


def _pkg_e2e_keys(cmds: dict[str, str]) -> set[str]:
    direct = {k for k, cmd in cmds.items() if run_has_tests(cmd, "", ({}, {}))}
    if not direct:
        return set()
    return {k for k in cmds if k in direct or _calls_any_script(cmds, k, direct)}


def package_scripts_and_e2e(texts: dict[str, str]) -> PkgInfo:
    pkg_cmds: dict[str, dict[str, str]] = {}
    pkg_e2e: dict[str, set[str]] = {}
    for name, text in texts.items():
        path = name_path(name)
        if path.name != "package.json":
            continue
        cmds = manifest_scripts(text)
        if not cmds:
            continue
        parent = path.parent.as_posix()
        key = "" if parent == "." else parent
        pkg_cmds[key] = cmds
        if e2e_keys := _pkg_e2e_keys(cmds):
            pkg_e2e[key] = e2e_keys
    return pkg_cmds, pkg_e2e


def _base_runner_name(name: str) -> str:
    return name.split("@", 1)[0] if "@" in name and not name.startswith("@") else name


def _pkg_mgr_call(
    head: str, rest: list[str], wd: str
) -> tuple[str, str | None, list[str] | None]:
    idx, eff_wd = scan_dir_flags(
        rest,
        0,
        wd,
        PKG_MGR_VALUE_FLAGS,
        PKG_DIR_FLAGS,
        ("--prefix=", "--dir=", "--cwd="),
    )
    if idx >= len(rest):
        return eff_wd, None, None
    sub = rest[idx]
    if sub == "exec":
        exec_args = rest[idx + 1 :]
        if exec_args and exec_args[0] == "--":
            exec_args = exec_args[1:]
        return eff_wd, None, exec_args
    if sub in {"test", "t"}:
        return eff_wd, "test", None
    if sub == "run":
        script_idx, eff_wd = scan_dir_flags(rest, idx + 1, eff_wd, PKG_MGR_VALUE_FLAGS)
        return eff_wd, (rest[script_idx] if script_idx < len(rest) else None), None
    if head in {"pnpm", "yarn", "bun"}:
        if _base_runner_name(sub) in {"playwright", "cypress"}:
            return eff_wd, None, rest[idx:]
        return eff_wd, sub, None
    return eff_wd, None, None


def _pkg_mgr_runs_test(
    head: str,
    rest: list[str],
    wd: str,
    pkgs: PkgInfo,
    *,
    delegated_only: bool,
) -> bool:
    pkg_cmds, pkg_e2e = pkgs
    eff_wd, script, exec_args = _pkg_mgr_call(head, rest, wd)
    if exec_args is not None:
        return not delegated_only and segment_is_test_cmd(
            exec_args, eff_wd, pkgs, delegated_only=False
        )
    if not script:
        return False
    wd_key = norm_wd_key(eff_wd)
    if script in pkg_e2e.get(wd_key, set()):
        return True
    if script in pkg_cmds.get(wd_key, {}):
        return False
    return not delegated_only and (
        script == "test" or bool(E2E_SCRIPT_KEY.search(script))
    )


def _is_e2e_script_stem(stem: str) -> bool:
    if NON_TEST_TARGET.search(stem):
        return False
    if E2E_SCRIPT_STEM.search(stem):
        return True
    return any(tok.lower() in BROWSER_TEST_WORDS for tok in STEM_WORD_RE.findall(stem))


def _is_python_e2e_args(
    runner: str, args: list[str], wd: str = "", *, require_explicit: bool = False
) -> bool:
    targets: list[str] = []
    idx = 1
    while idx < len(args):
        tok = args[idx]
        if runner == "unittest" and tok in UNITTEST_DIR_FLAGS and idx + 1 < len(args):
            targets.append(args[idx + 1])
            idx += 2
            continue
        if runner == "pytest" and tok in PYTEST_VALUE_FLAGS:
            idx += 2
            continue
        if not tok.startswith("-") and not (runner == "unittest" and tok == "discover"):
            targets.append(tok)
        idx += 1
    if any(UNIT_PYTEST_ARG.search(tok) for tok in targets):
        return False
    if require_explicit or targets:
        return any(E2E_PY_ARG.search(tok) for tok in targets)
    return not wd or bool(E2E_PY_ARG.search(wd))


def _runner_segment_is_test(
    head: str, args: list[str], wd: str = "", *, require_explicit: bool = False
) -> bool:
    runner = _base_runner_name(head)
    if runner in {"playwright", "cypress"}:
        sub = next((a for a in args[1:] if not a.startswith("-")), "")
        return sub in ({"", "test"} if runner == "playwright" else {"", "run", "open"})
    if head == "pytest":
        return _is_python_e2e_args(
            "pytest", args, wd, require_explicit=require_explicit
        )
    if head.startswith("python") and "-m" in args[1:]:
        pos = args.index("-m")
        return (
            pos + 1 < len(args)
            and args[pos + 1] in {"pytest", "unittest"}
            and _is_python_e2e_args(
                args[pos + 1], args[pos + 1 :], wd, require_explicit=require_explicit
            )
        )
    if _is_e2e_script_stem(PurePosixPath(args[0]).stem):
        return True
    if head in {"make", "just"}:
        return any(not a.startswith("-") and _is_e2e_script_stem(a) for a in args[1:])
    if head in {"sh", "bash", "zsh", "node", "tsx", "ts-node"} or head.startswith(
        "python"
    ):
        operand = next((a for a in args[1:] if not a.startswith("-")), "")
        return bool(operand and _is_e2e_script_stem(PurePosixPath(operand).stem))
    return False


def segment_is_test_cmd(
    tokens: list[str],
    wd: str,
    pkgs: PkgInfo,
    *,
    delegated_only: bool = False,
) -> bool:
    from workflow_shell import skip_launcher_prefix

    if segment_cleanup_args(tokens, wd) is not None:
        return False
    args, eff_wd = strip_uv_run_with_dir(skip_launcher_prefix(tokens), wd)
    if not args:
        return False
    head = PurePosixPath(args[0]).name.lower()
    if head in {"npm", "pnpm", "yarn", "bun"}:
        return _pkg_mgr_runs_test(
            head, args[1:], eff_wd, pkgs, delegated_only=delegated_only
        )
    return _runner_segment_is_test(head, args, eff_wd, require_explicit=delegated_only)


def run_has_tests(
    run: str,
    wd: str,
    pkgs: PkgInfo,
    *,
    delegated_only: bool = False,
) -> bool:
    from workflow_shell import split_shell_segments

    for logical in shell_lines(run):
        for seg in split_shell_segments(logical):
            if segment_is_test_cmd(seg.tokens, wd, pkgs, delegated_only=delegated_only):
                return True
    return False


def step_runs_tests(
    step: dict[object, object],
    job_wd: str,
    pkgs: PkgInfo,
    *,
    delegated_only: bool = False,
) -> bool:
    run = step.get("run")
    if not isinstance(run, str):
        return False
    return run_has_tests(
        run, step_working_dir(step, job_wd), pkgs, delegated_only=delegated_only
    )


def _expanded_pkg_script(
    tokens: list[str], wd: str, pkg_cmds: dict[str, dict[str, str]]
) -> tuple[str, str] | None:
    from workflow_shell import skip_launcher_prefix

    args, eff_wd = strip_uv_run_with_dir(skip_launcher_prefix(tokens), wd)
    if not args:
        return None
    head = PurePosixPath(args[0]).name.lower()
    if head not in {"npm", "pnpm", "yarn", "bun"}:
        return None
    pkg_dir, script, _ = _pkg_mgr_call(head, args[1:], eff_wd)
    if script and (cmd := pkg_cmds.get(norm_wd_key(pkg_dir), {}).get(script)):
        return cmd, pkg_dir
    return None


def direct_pkg_cmds(
    run: str, wd: str, pkg_cmds: dict[str, dict[str, str]]
) -> list[tuple[str, str]]:
    from workflow_shell import split_shell_segments

    found: list[tuple[str, str]] = [(run, wd)]
    for logical in shell_lines(run):
        for seg in split_shell_segments(logical):
            if expanded := _expanded_pkg_script(seg.tokens, wd, pkg_cmds):
                found.append(expanded)
    return found


def _segment_target_env(tokens: list[str]) -> tuple[bool, dict[str, str]]:
    from workflow_shell import ENV_ASSIGN, SHELL_KEYWORDS

    is_export = False
    found: dict[str, str] = {}
    for tok in tokens:
        if tok in SHELL_KEYWORDS or tok == "env":
            continue
        if tok == "export":
            is_export = True
            continue
        if ENV_ASSIGN.match(tok):
            key, val = tok.split("=", 1)
            if TARGET_KEY.search(key):
                found[key] = val
        else:
            break
    return is_export, found


def _flag_val(
    args: list[str], idx: int, flags: set[str], eq_prefixes: tuple[str, ...]
) -> tuple[str | None, int]:
    tok = args[idx]
    if tok in flags and idx + 1 < len(args):
        return args[idx + 1], idx + 2
    if tok.startswith(eq_prefixes):
        return tok.split("=", 1)[1], idx + 1
    return None, idx


def _parse_make_call(
    head: str, rest: list[str], wd: str
) -> tuple[str, str | None, set[str]]:
    dir_flags, dir_eq, file_flags, file_eq, _ = _MAKE_OPTS[head]
    eff_wd, makefile, targets, idx = wd, None, set(), 0
    while idx < len(rest):
        tok = rest[idx]
        if tok == "--":
            targets.update(a for a in rest[idx + 1 :] if "=" not in a)
            break
        val, nxt = _flag_val(rest, idx, dir_flags, dir_eq)
        if val is not None:
            eff_wd, idx = join_wd(eff_wd, val), nxt
            continue
        val, nxt = _flag_val(rest, idx, file_flags, file_eq)
        if val is not None:
            makefile, idx = val, nxt
            continue
        if tok.startswith("-"):
            idx += 2 if tok in {"-I", "--include-dir"} and idx + 1 < len(rest) else 1
            continue
        if "=" not in tok:
            targets.add(tok)
        idx += 1
    return eff_wd, makefile, targets


def _extract_make_recipes(content: str, targets: set[str], *, is_make: bool) -> str:
    lines: list[str] = []
    in_recipe = False
    prefix_chars = "@-+" if is_make else "@-"
    for raw in content.splitlines():
        if raw.startswith("\t") or (in_recipe and raw.startswith(" ")):
            if in_recipe:
                lines.append(raw.lstrip(" \t").lstrip(prefix_chars))
            continue
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        hit = MAKE_TARGET_HEADER.match(raw)
        if hit is None or hit[1].lstrip().startswith("."):
            in_recipe = False
            continue
        words = hit[1].split()
        in_recipe = bool((set(words) if is_make else set(words[:1])) & targets)
        if in_recipe and ";" in hit[2] and (inline := hit[2].split(";", 1)[1].strip()):
            lines.append(inline.lstrip(prefix_chars))
    return "\n".join(lines)


def _make_recipe_text(
    tokens: list[str], wd: str, texts: dict[str, str]
) -> tuple[str, str] | None:
    from workflow_shell import skip_launcher_prefix

    args, eff_wd = strip_uv_run_with_dir(skip_launcher_prefix(tokens), wd)
    if not args or (head := PurePosixPath(args[0]).name.lower()) not in _MAKE_OPTS:
        return None
    eff_wd, makefile, targets = _parse_make_call(head, args[1:], eff_wd)
    if not targets:
        return None
    names = (makefile,) if makefile else _MAKE_OPTS[head][4]
    content = next(
        (texts[rel] for name in names if (rel := join_wd(eff_wd, name)) in texts), None
    )
    if content is None:
        return None
    recipe = _extract_make_recipes(content, targets, is_make=(head == "make"))
    return (recipe, eff_wd) if recipe else None


def _segment_ref_script_text(tokens: list[str], wd: str, texts: dict[str, str]) -> str:
    return "\n".join(
        texts[rel]
        for tok in tokens
        if not tok.startswith("-") and (rel := join_wd(wd, tok)) in texts
    )


def _explicit_configs(text: str, wd: str, texts: dict[str, str]) -> list[str]:
    explicit: list[str] = []
    for raw in CONFIG_FLAG.findall(text):
        resolved = join_wd(wd, raw)
        if resolved in texts and resolved not in explicit:
            explicit.append(resolved)
    return explicit


def _default_configs_in_dir(
    wd: str, texts: dict[str, str], *, want_pw: bool, want_cy: bool
) -> list[str]:
    target_dir = norm_wd_key(wd)
    found: list[str] = []
    for name in texts:
        path = name_path(name)
        parent = "" if path.parent.as_posix() == "." else path.parent.as_posix()
        if parent == target_dir and (
            (want_pw and DEFAULT_PW_CONFIG.match(path.name))
            or (want_cy and DEFAULT_CY_CONFIG.match(path.name))
        ):
            found.append(name)
    return found


def _segment_configs(
    seg_tokens: list[str], seg_text: str, wd: str, texts: dict[str, str]
) -> list[str]:
    if explicit := _explicit_configs(seg_text, wd, texts):
        return explicit
    want_pw, want_cy = (
        bool(JS_PW_CMD_RE.search(seg_text)),
        bool(JS_CY_CMD_RE.search(seg_text)),
    )
    if not (want_pw or want_cy):
        if PY_RUNNER_RE.search(seg_text) or not (
            ref_text := _segment_ref_script_text(seg_tokens, wd, texts)
        ):
            return []
        if explicit := _explicit_configs(ref_text, wd, texts):
            return explicit
        want_pw, want_cy = (
            bool(JS_PW_CMD_RE.search(ref_text)),
            bool(JS_CY_CMD_RE.search(ref_text)),
        )
        if not (want_pw or want_cy):
            return []
    return _default_configs_in_dir(wd, texts, want_pw=want_pw, want_cy=want_cy)


def _cmd_configs(cmd: str, wd: str, texts: dict[str, str]) -> list[str]:
    from workflow_shell import split_shell_segments

    found: list[str] = []
    for logical in shell_lines(cmd):
        for seg in split_shell_segments(logical):
            for cfg in _segment_configs(seg.tokens, " ".join(seg.tokens), wd, texts):
                if cfg not in found:
                    found.append(cfg)
    return found


@dataclass(frozen=True)
class _ScopeCtx:
    deploy_env: str
    texts: dict[str, str]
    pkgs: PkgInfo


def _job_environment_name(job: dict[object, object]) -> str:
    env_val = job.get("environment")
    if isinstance(env_val, dict):
        env_val = env_val.get("name")
    return str(env_val) if env_val else ""


def _target_values_hosted(targets: list[str]) -> bool | None:
    for t in targets:
        if not LOCAL_URL_RE.search(t) and (
            HOSTED_URL_RE.search(t) or HOSTED_TARGET_WORD.search(t)
        ):
            return True
    return False if any(LOCAL_URL_RE.search(t) for t in targets) else None


def _env_target_verdict(
    eff_env: dict[str, str], deploy_env: str
) -> tuple[bool | None, set[str]]:
    env_pairs = [(key, val) for key, val in eff_env.items() if TARGET_KEY.search(key)]
    targets = [val for _, val in env_pairs] + ([deploy_env] if deploy_env else [])
    verdict = _target_values_hosted(targets)
    local_keys = (
        {key for key, val in env_pairs if LOCAL_URL_RE.search(val)}
        if verdict is False
        else set()
    )
    return verdict, local_keys


def _segment_target_verdict(
    seg_tokens: list[str],
    seg_text: str,
    step_env: dict[str, str],
    exported: dict[str, str],
    deploy_env: str,
) -> tuple[bool | None, bool, set[str]]:
    is_exp, seg_env = _segment_target_env(seg_tokens)
    if is_exp:
        exported.update(seg_env)
    cli_verdict = _target_values_hosted(
        [*TARGET_FLAG.findall(seg_text), *CYPRESS_CONFIG_URL.findall(seg_text)]
    )
    if cli_verdict is not None:
        return cli_verdict, not cli_verdict, set()
    verdict, local_keys = _env_target_verdict(
        {**step_env, **exported, **seg_env}, deploy_env
    )
    return verdict, False, local_keys


def _local_overrides_config(cfg_code: str, local_env_keys: set[str]) -> bool:
    if not local_env_keys:
        return False
    base_vals = CONFIG_BASE_URL_VAL.findall(cfg_code)
    return any(key in val for val in base_vals for key in local_env_keys)


def _configs_scope(
    cfgs: list[str], wd: str, texts: dict[str, str]
) -> tuple[bool, set[str]]:
    dirs: set[str] = set()
    for cfg_name in cfgs:
        dirs |= config_test_dirs(cfg_name, texts[cfg_name])
    if not dirs and (norm_wd := norm_wd_key(wd)):
        dirs.add(norm_wd)
    return (not dirs), dirs


def _hosted_for_configs(
    cfgs: list[str],
    wd: str,
    verdict: bool | None,
    local_env_keys: set[str],
    texts: dict[str, str],
) -> tuple[bool, bool, set[str]]:
    if verdict is True:
        return True, *_configs_scope(cfgs, wd, texts)
    saw_local = verdict is False
    hosted_cfgs = [
        cfg_name
        for cfg_name in cfgs
        if config_is_hosted(cfg_code := strip_comments(cfg_name, texts[cfg_name]))
        and (not saw_local or not _local_overrides_config(cfg_code, local_env_keys))
    ]
    if not hosted_cfgs:
        return False, False, set()
    return True, *_configs_scope(hosted_cfgs, wd, texts)


def _pkg_segment_hosted(
    seg_tokens: list[str],
    wd: str,
    pkg: tuple[str, str],
    env_pair: tuple[dict[str, str], dict[str, str]],
    ctx: _ScopeCtx,
    *,
    expand_make: bool,
) -> tuple[bool, bool, set[str]]:
    seg_text = " ".join(seg_tokens)
    cli_verdict = _target_values_hosted(
        [*TARGET_FLAG.findall(seg_text), *CYPRESS_CONFIG_URL.findall(seg_text)]
    )
    if cli_verdict is False:
        return False, False, set()
    outer_cfgs = _explicit_configs(seg_text, pkg[1], ctx.texts) or _explicit_configs(
        seg_text, wd, ctx.texts
    )
    if cli_verdict is True:
        cfgs = outer_cfgs or _cmd_configs(pkg[0], pkg[1], ctx.texts)
        return True, *_configs_scope(cfgs, pkg[1], ctx.texts)
    _, seg_env = _segment_target_env(seg_tokens)
    eff_env = {**env_pair[0], **env_pair[1], **seg_env}
    if outer_cfgs:
        verdict, local_keys = _env_target_verdict(eff_env, ctx.deploy_env)
        return _hosted_for_configs(outer_cfgs, pkg[1], verdict, local_keys, ctx.texts)
    return _cmd_hosted_info(
        pkg[0], pkg[1], eff_env, ctx, expand_pkg=False, expand_make=expand_make
    )


def _eval_segment_hosted(
    seg_tokens: list[str],
    wd: str,
    env_pair: tuple[dict[str, str], dict[str, str]],
    ctx: _ScopeCtx,
    *,
    expand_pkg: bool,
    expand_make: bool,
) -> tuple[bool, bool, set[str]]:
    if expand_pkg and (pkg := _expanded_pkg_script(seg_tokens, wd, ctx.pkgs[0])):
        return _pkg_segment_hosted(
            seg_tokens, wd, pkg, env_pair, ctx, expand_make=expand_make
        )
    if expand_make and (recipe := _make_recipe_text(seg_tokens, wd, ctx.texts)):
        _, seg_env = _segment_target_env(seg_tokens)
        eff_env = {**env_pair[0], **env_pair[1], **seg_env}
        return _cmd_hosted_info(
            recipe[0], recipe[1], eff_env, ctx, expand_pkg=expand_pkg, expand_make=False
        )
    seg_text = " ".join(seg_tokens)
    verdict, from_cli, local_env_keys = _segment_target_verdict(
        seg_tokens, seg_text, env_pair[0], env_pair[1], ctx.deploy_env
    )
    if verdict is False and from_cli:
        return False, False, set()
    cfgs = _segment_configs(seg_tokens, seg_text, wd, ctx.texts)
    return _hosted_for_configs(cfgs, wd, verdict, local_env_keys, ctx.texts)


def _split_cmd_segs(
    cmd: str, wd: str, pkgs: PkgInfo
) -> tuple[list[list[str]], set[int], bool]:
    from workflow_shell import split_shell_segments

    all_segs: list[list[str]] = []
    test_set: set[int] = set()
    saw_local_stack = False
    for logical in shell_lines(cmd):
        for seg in split_shell_segments(logical):
            idx = len(all_segs)
            all_segs.append(seg.tokens)
            if LOCAL_STACK_E2E.search(" ".join(seg.tokens)):
                saw_local_stack = True
            elif segment_is_test_cmd(seg.tokens, wd, pkgs):
                test_set.add(idx)
    return all_segs, test_set, saw_local_stack


def _cmd_hosted_info(
    cmd: str,
    wd: str,
    step_env: dict[str, str],
    ctx: _ScopeCtx,
    *,
    expand_pkg: bool = True,
    expand_make: bool = True,
) -> tuple[bool, bool, set[str]]:
    all_segs, test_set, saw_local_stack = _split_cmd_segs(cmd, wd, ctx.pkgs)
    if saw_local_stack and not test_set:
        return False, False, set()
    exported: dict[str, str] = {}
    any_hosted, hosted_all = False, False
    hosted_dirs: set[str] = set()
    for idx, tokens in enumerate(all_segs):
        if LOCAL_STACK_E2E.search(" ".join(tokens)):
            continue
        if test_set and idx not in test_set:
            is_exp, seg_env = _segment_target_env(tokens)
            if is_exp:
                exported.update(seg_env)
            continue
        is_h, all_h, dirs = _eval_segment_hosted(
            tokens,
            wd,
            (step_env, exported),
            ctx,
            expand_pkg=expand_pkg,
            expand_make=expand_make,
        )
        if is_h:
            any_hosted, hosted_all = True, hosted_all or all_h
            hosted_dirs |= dirs
    return any_hosted, hosted_all, hosted_dirs


def _step_hosted_info(
    step: dict[object, object], base_env: dict[str, str], job_wd: str, ctx: _ScopeCtx
) -> tuple[bool, bool, set[str]]:
    run = step.get("run")
    if not isinstance(run, str):
        return False, False, set()
    step_wd = step_working_dir(step, job_wd)
    return _cmd_hosted_info(run, step_wd, {**base_env, **str_env(step.get("env"))}, ctx)


def job_is_hosted_e2e(
    job_name: str,
    job: dict[object, object],
    workflow_env: object,
    workflow_wd: str,
    workflow_shell: str,
    texts: dict[str, str],
    pkgs: PkgInfo,
    step_runs_cleanup_fn: object,
    is_downstream_cleanup_fn: object,
) -> bool:
    assert callable(step_runs_cleanup_fn) and callable(is_downstream_cleanup_fn)
    job_wd = defaults_working_dir(job) or workflow_wd
    job_shell = defaults_shell(job) or workflow_shell
    steps = job_steps(job)
    if is_downstream_cleanup_fn(job, steps, job_wd, job_shell, pkgs):
        return False
    serialized = json.dumps(job, default=str)
    is_e2e = bool(E2E_JOB_RE.search(job_name) or E2E_JOB_RE.search(serialized)) or any(
        step_runs_tests(s, job_wd, pkgs, delegated_only=True) for s in steps
    )
    if not is_e2e:
        return False
    test_steps: list[dict[object, object]] = []
    other_run_steps: list[dict[object, object]] = []
    for s in steps:
        if step_runs_tests(s, job_wd, pkgs):
            test_steps.append(s)
        elif isinstance(s.get("run"), str) and not step_runs_cleanup_fn(
            s, job_wd, job_shell, pkgs
        ):
            other_run_steps.append(s)
    base_env = {**str_env(workflow_env), **str_env(job.get("env"))}
    ctx = _ScopeCtx(_job_environment_name(job), texts, pkgs)
    if check_steps := test_steps or other_run_steps:
        return any(_step_hosted_info(s, base_env, job_wd, ctx)[0] for s in check_steps)
    return _env_target_verdict(base_env, ctx.deploy_env)[0] is True


def job_hosted_scope(
    job: dict[object, object],
    workflow_env: object,
    workflow_wd: str,
    texts: dict[str, str],
    pkgs: PkgInfo,
) -> tuple[bool, set[str]]:
    job_wd = defaults_working_dir(job) or workflow_wd
    base_env = {**str_env(workflow_env), **str_env(job.get("env"))}
    ctx = _ScopeCtx(_job_environment_name(job), texts, pkgs)
    saw_hosted = False
    dirs: set[str] = set()
    for step in job_steps(job):
        if not step_runs_tests(step, job_wd, pkgs):
            continue
        is_h, all_h, step_dirs = _step_hosted_info(step, base_env, job_wd, ctx)
        if not is_h:
            continue
        saw_hosted = True
        if all_h:
            return True, set()
        dirs |= step_dirs
    return (True, set()) if not saw_hosted else (False, dirs)
