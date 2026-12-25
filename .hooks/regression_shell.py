"""Quote-aware POSIX shell splitting, `env` prefix parsing, and variable expansion for pre-fix red checks (#1106)."""

import re
import shlex
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple

GIT_TOPLEVEL_SUBST = re.compile(
    r"(?:\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)|`\s*git\s+rev-parse\s+--show-toplevel\s*`)"
)
ENV_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
ENV_OPT_VALUE = frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"})
ENV_OPT_BARE = frozenset({"-i", "-0", "-v", "--ignore-environment", "--null", "--"})
SHELL_VAR_REF = re.compile(
    r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?:(:-|-(?!})|:\+|\+(?!}))([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))"
)
SHELL_NAMES = frozenset({"sh", "bash", "zsh"})
SHELL_DYNAMIC = ("$", "`")
_ASSIGN_TOK = r"[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|\S+)"
_ENV_OPT = r"(?:-[i0v]|-[uCS]\s+\S+|--ignore-environment|--null|--(?:unset|chdir|split-string)(?:=|\s+)\S+|--)"
SHELL_ENV_LEAD = re.compile(
    rf"^(\s*(?:{_ASSIGN_TOK}\s+)*(?:env(?:\s+{_ENV_OPT})*\s+)?(?:{_ASSIGN_TOK}\s+)*)"
)
SHELL_ASSIGN_TOK = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)=(?:'[^']*'|\"(?:\\.|[^\"\\])*\"|\S+)"
)


def is_shell_wrapper(cmd: list[str]) -> bool:
    return (
        len(cmd) >= 3 and Path(cmd[0]).name in SHELL_NAMES and cmd[1] in {"-c", "-lc"}
    )


def shell_quote_arg(tok: str) -> str:
    if any(ch in tok for ch in SHELL_DYNAMIC):
        return '"' + tok.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return shlex.quote(tok)


def _advance_sep(script: str, end_sep: int, is_and: bool) -> int:
    n = len(script)
    ws = {" ", "\t", "\n", "\r"} if is_and else {" ", "\t"}
    while end_sep < n:
        if script[end_sep] in ws:
            end_sep += 1
        elif is_and and script[end_sep] == "#":
            nl = script.find("\n", end_sep)
            end_sep = n if nl < 0 else nl + 1
        else:
            break
    return end_sep


def split_shell_script(script: str) -> list[tuple[str, str]]:
    """Split a POSIX shell script on unquoted `;` or `&&`, returning `(segment, trailing_sep)` pairs."""
    out: list[tuple[str, str]] = []
    i, n, start = 0, len(script), 0
    quote: str | None = None
    while i < n:
        ch = script[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            i += 2 if ch == "\\" and i + 1 < n else 1
            if ch == '"':
                quote = None
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in {"'", '"'}:
            quote = ch
            i += 1
            continue
        if ch == "#" and (i == start or script[i - 1] in {" ", "\t", "\n", ";", "&"}):
            nl = script.find("\n", i)
            i = n if nl < 0 else nl
            continue
        if ch in {";", "\n"} or (ch == "&" and i + 1 < n and script[i + 1] == "&"):
            is_and = ch == "&"
            seg = script[start:i]
            end_sep = _advance_sep(script, i + (2 if is_and else 1), is_and)
            out.append((seg, script[i:end_sep]))
            start = i = end_sep
            continue
        i += 1
    out.append((script[start:], ""))
    return out


def shell_segments(cmd: list[str]) -> list[list[str]]:
    if is_shell_wrapper(cmd):
        found: list[list[str]] = []
        for part, _ in split_shell_script(cmd[2]):
            try:
                tokens = shlex.split(part)
            except ValueError:
                continue
            if tokens:
                found.append(tokens)
        return found or [cmd]
    return [cmd]


def _scan_env_opts(tokens: list[str], start: int) -> tuple[int, set[str]]:
    j, unsets = start, set()
    while j < len(tokens):
        tok = tokens[j]
        if tok in ENV_OPT_VALUE:
            if tok in {"-u", "--unset"} and j + 1 < len(tokens):
                unsets.add(tokens[j + 1])
            j += 2
        elif tok in ENV_OPT_BARE or tok.split("=", 1)[0] in ENV_OPT_VALUE:
            if tok.startswith("--unset="):
                unsets.add(tok.partition("=")[2])
            j += 1
        else:
            break
    return j, unsets


def split_env_prefix_full(
    tokens: list[str],
) -> tuple[dict[str, str], set[str], list[str]]:
    assigned: dict[str, str] = {}
    i = 0
    while i < len(tokens) and (match := ENV_ASSIGN.match(tokens[i])):
        assigned[match.group(1)] = match.group(2)
        i += 1
    if i < len(tokens) and Path(tokens[i]).name == "env":
        j, unsets = _scan_env_opts(tokens, i + 1)
        env_vars: dict[str, str] = {}
        while j < len(tokens) and (match := ENV_ASSIGN.match(tokens[j])):
            env_vars[match.group(1)] = match.group(2)
            j += 1
        if (env_vars or j > i + 1) and j < len(tokens):
            assigned.update(env_vars)
            return assigned, unsets, tokens[j:]
    return assigned, set(), tokens[i:]


def split_env_prefix(tokens: list[str]) -> tuple[dict[str, str], list[str]]:
    assigned, _, rest = split_env_prefix_full(tokens)
    return assigned, rest


def _sub_shell_var(
    match: re.Match[str],
    lookup: Mapping[str, str],
    base_cwd: Path,
    repo_root: Path | None,
) -> str:
    braced, op, arg, bare = match.groups()
    name = braced or bare or ""
    if op is None:
        return lookup.get(name, match.group(0))
    val = lookup.get(name)
    is_set = val is not None and (val != "" if op.startswith(":") else True)
    if op in {":-", "-"}:
        return (
            val
            if is_set and val is not None
            else expand_shell_value(arg or "", base_cwd, lookup, repo_root)
        )
    return expand_shell_value(arg or "", base_cwd, lookup, repo_root) if is_set else ""


def expand_shell_value(
    raw: str,
    base_cwd: Path,
    env: Mapping[str, str],
    repo_root: Path | None = None,
) -> str:
    text = raw
    if repo_root is not None and "git" in text and ("$" in text or "`" in text):
        top = str(repo_root.resolve())
        text = GIT_TOPLEVEL_SUBST.sub(lambda _: top, text)
    if "$" not in text:
        return text
    lookup = {**env, "PWD": str(base_cwd.resolve())}
    return SHELL_VAR_REF.sub(
        lambda m: _sub_shell_var(m, lookup, base_cwd, repo_root), text
    )


def expand_shell_env(
    raw_env: Mapping[str, str],
    base_cwd: Path,
    base_env: Mapping[str, str],
    repo_root: Path | None = None,
) -> dict[str, str]:
    merged = dict(base_env)
    expanded: dict[str, str] = {}
    for key, val in raw_env.items():
        val_exp = expand_shell_value(val, base_cwd, merged, repo_root)
        expanded[key] = val_exp
        merged[key] = val_exp
    return expanded


def assign_expanded(
    target: dict[str, str],
    raw_vars: Mapping[str, str],
    cwd: Path,
    base_env: Mapping[str, str],
    repo_root: Path | None = None,
) -> None:
    for key, val in raw_vars.items():
        target[key] = expand_shell_value(val, cwd, {**base_env, **target}, repo_root)


def apply_shell_export(
    shell_env: dict[str, str],
    tokens: list[str],
    exec_cwd: Path,
    env_base: Mapping[str, str],
    repo_root: Path | None = None,
) -> None:
    exports = {m.group(1): m.group(2) for t in tokens[1:] if (m := ENV_ASSIGN.match(t))}
    assign_expanded(shell_env, exports, exec_cwd, env_base, repo_root)


def flag_values(args: list[str], flags: frozenset[str]) -> list[str]:
    values: list[str] = []
    take = False
    for tok in args:
        if take:
            values.append(tok)
            take = False
        elif tok in flags:
            take = True
        elif "=" in tok:
            flag, _, value = tok.partition("=")
            if flag in flags and value:
                values.append(value)
    return values


def keep_flags(
    args: list[str],
    value_flags: frozenset[str],
    bare_flags: frozenset[str] = frozenset(),
) -> list[str]:
    kept: list[str] = []
    take = False
    for tok in args:
        if take:
            kept.append(tok)
            take = False
        elif tok in value_flags:
            kept.append(tok)
            take = True
        elif tok.split("=", 1)[0] in value_flags or tok in bare_flags:
            kept.append(tok)
    return kept


def shell_post_setup_guard(guard_str: str) -> str:
    """Emit POSIX shell statements re-sanitizing PYTEST_ADDOPTS and prepending `guard_str` to PYTHONPATH."""
    import sys as _sys

    hooks_dir = str(Path(__file__).resolve().parent)
    py_code = (
        f"import shlex,sys;sys.path.insert(0,{hooks_dir!r});"
        "from regression_commands import pytest_split_args;"
        "print(shlex.join(pytest_split_args(shlex.split(sys.argv[1]))[0]))"
    )
    py_exe = shlex.quote(_sys.executable)
    return (
        f'if [ -n "${{PYTEST_ADDOPTS:-}}" ]; then '
        f'PYTEST_ADDOPTS="$({py_exe} -c {shlex.quote(py_code)} "$PYTEST_ADDOPTS")"; '
        f"export PYTEST_ADDOPTS; fi; "
        f'PYTHONPATH="{guard_str}"${{PYTHONPATH:+":$PYTHONPATH"}}; export PYTHONPATH; '
    )


class _ShellRewriteCtx(NamedTuple):
    guard_prefix: str
    resolved_venv: Path | None
    exec_cwd: Path
    shell_lookup: Mapping[str, str]
    split_pytest_args: Callable[[list[str], Path | None], tuple[list[str], list[str]]]


def _rewrite_shell_assigns(text: str, ctx: _ShellRewriteCtx) -> str:
    def repl(match: re.Match[str]) -> str:
        full, key = match.group(0), match.group(1)
        if key == "UV_PROJECT_ENVIRONMENT":
            if ctx.resolved_venv is None:
                return full
            return f"UV_PROJECT_ENVIRONMENT={shlex.quote(str(ctx.resolved_venv))}"
        if key == "PYTHONPATH":
            val = full.partition("=")[2]
            return f'PYTHONPATH="{ctx.guard_prefix}":' + val + ':"${PYTHONPATH}"'
        if key == "PYTEST_ADDOPTS":
            val = full.partition("=")[2]
            parsed: list[str]
            try:
                raw_tokens = shlex.split(val)
                joined = raw_tokens[0] if len(raw_tokens) == 1 else " ".join(raw_tokens)
                parsed = shlex.split(
                    expand_shell_value(joined, ctx.exec_cwd, ctx.shell_lookup)
                )
            except ValueError:
                parsed = []
            kept = ctx.split_pytest_args(parsed, ctx.exec_cwd)[0]
            return f"PYTEST_ADDOPTS={shell_quote_arg(' '.join(kept))}"
        return full

    return SHELL_ASSIGN_TOK.sub(repl, text)


def _render_target_pytest(
    seg: str,
    rendered: str,
    ctx: _ShellRewriteCtx,
    *,
    has_setup: bool,
    chain_guard: bool,
) -> str:
    lead = SHELL_ENV_LEAD.match(seg)
    raw_lead = lead.group(1) if lead else ""
    cleaned = _rewrite_shell_assigns(raw_lead, ctx).strip()
    body = f"{cleaned} {rendered}" if cleaned else rendered
    if not has_setup:
        return body
    guarded = shell_post_setup_guard(ctx.guard_prefix) + body
    return f"{{ {guarded}; }}" if chain_guard else guarded


def rewrite_shell_pytest(
    script: str,
    shell_args: list[str],
    literal_args: list[str],
    guard_dir: Path,
    resolved_venv: Path | None,
    target_seg: int,
    exec_cwd: Path,
    shell_lookup: Mapping[str, str],
    split_pytest_args: Callable[[list[str], Path | None], tuple[list[str], list[str]]],
    *,
    has_setup: bool = False,
) -> str:
    """Rewrite a shell-wrapped pytest script to run the single detached target while guarding post-setup state."""
    pieces = split_shell_script(script)
    rendered = " ".join(
        [
            *(shell_quote_arg(t) for t in shell_args),
            *(shlex.quote(t) for t in literal_args),
        ]
    )
    ctx = _ShellRewriteCtx(
        str(guard_dir), resolved_venv, exec_cwd, shell_lookup, split_pytest_args
    )
    kept: list[str] = []
    seg_no = 0
    prev_sep = ""
    for seg, next_sep in pieces:
        tokens: list[str]
        try:
            tokens = shlex.split(seg)
        except ValueError:
            tokens = []
        if not tokens:
            if not prev_sep.strip().startswith("&&"):
                prev_sep = next_sep
            continue
        _, clean = split_env_prefix(tokens)
        is_pytest = any(Path(tok).name in {"pytest", "py.test"} for tok in clean)
        if seg_no == target_seg:
            body = _render_target_pytest(
                seg,
                rendered,
                ctx,
                has_setup=has_setup,
                chain_guard=bool(kept and prev_sep.strip().startswith("&&")),
            )
            if kept and prev_sep:
                kept.append(prev_sep)
            kept.append(body)
            break
        if not is_pytest:
            if kept and prev_sep:
                kept.append(prev_sep)
            kept.append(_rewrite_shell_assigns(seg, ctx))
        prev_sep = next_sep
        seg_no += 1
    return "".join(kept)
