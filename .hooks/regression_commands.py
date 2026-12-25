"""Build single-test commands and prepare stack dependencies for pre-fix Regression red checks (#1106)."""

import json
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

from gate_config import Gate, Group
from gitleaks_scan import ROLE_ENVIRONMENT
from process_group import GIT_ENV_STRIP
from project_files import SANDBOX_UV_TOOLS
from regression_js_dart import (
    DART_FILE_FLAGS,
    bun_command,
    bun_overlay_entries,
    bun_parts,
    dart_command,
)
from regression_shell import (
    SHELL_DYNAMIC,
    rewrite_shell_pytest,
    shell_segments,
)
from regression_shell import (
    apply_shell_export as _apply_shell_export,
)
from regression_shell import (
    assign_expanded as _assign_expanded,
)
from regression_shell import (
    expand_shell_env as _expand_shell_env,
)
from regression_shell import (
    expand_shell_value as _expand_shell_value,
)
from regression_shell import (
    flag_values as _flag_values,
)
from regression_shell import (
    is_shell_wrapper as _is_shell_wrapper,
)
from regression_shell import (
    split_env_prefix as _split_env_prefix,
)
from regression_shell import (
    split_env_prefix_full as _split_env_prefix_full,
)
from regression_swift import swift_command
from shard_discovery import (
    _addopts_from_table,
    _pytest_table,
    pytest_config_for_paths,
)
from tool_setup import command_uv_env, managed_command

QUIET_FLAG = re.compile(r"^-q+$")
PY_JUNIT_FILE = "_he_junit.xml"
PY_ISOLATE_CODE = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "_r = Path(os.environ['_HARD_ENG_LIVE_ROOT']).resolve() if os.environ.get('_HARD_ENG_LIVE_ROOT') else None\n"
    "_v = Path(os.environ['_HARD_ENG_LIVE_VENV']).resolve() if os.environ.get('_HARD_ENG_LIVE_VENV') else (Path(sys.prefix).resolve() if sys.prefix != sys.base_prefix else None)\n"
    "_h = Path(__file__).resolve().parent\n"
    "def _live(p):\n"
    "    if not p or _r is None:\n"
    "        return False\n"
    "    try:\n"
    "        q = Path(p).resolve()\n"
    "    except OSError:\n"
    "        return False\n"
    "    return q != _h and q.is_relative_to(_r) and (_v is None or not q.is_relative_to(_v))\n"
    "if _r is not None:\n"
    "    sys.path[:] = [p for p in sys.path if not _live(p)]\n"
    "    sys.meta_path[:] = [f for f in sys.meta_path if not getattr(f, '__module__', '').startswith('__editable__')]\n"
)
UV_GLOBAL_VALUE = frozenset(
    {"--directory", "--project", "--config-file", "--cache-dir", "--color"}
    | {"--python-preference", "--default-index", "--index", "--index-url"}
    | {"--extra-index-url", "--find-links", "--allow-insecure-host"}
)
PYTEST_CONFIG_FLAGS = frozenset({"-c", "--config-file"})
PYTEST_DROP_VALUE = frozenset(
    {"--cov-report", "--cov-fail-under", "--cov-config", "-n", "--numprocesses"}
    | {"--dist", "--junitxml", "--junit-xml", "-k", "-m", "--ignore", "--ignore-glob"}
    | {"--deselect", "--maxfail", "--tb"}
)
PYTEST_DROP_BARE = frozenset(
    {"--cov-branch", "--cov-append", "--no-cov", "--no-cov-on-fail", "-q", "--quiet"}
    | {"-v", "--verbose", "--lf", "--last-failed", "--ff", "--failed-first"}
    | {"--sw", "--stepwise"}
)
PYTEST_KNOWN_BARE = frozenset(
    {"-x", "--exitfirst", "-s", "--strict-markers", "--strict-config", "--no-header"}
    | {"--reuse-db", "--create-db", "--nomigrations", "--pdb", "--co", "--collect-only"}
    | {"--setup-show", "--noconftest", "--doctest-modules"}
)
PYTEST_KEEP_VALUE = frozenset(
    {"-c", "--config-file", "--rootdir", "-p", "--import-mode", "--confcutdir"}
    | {"--asyncio-mode", "-o", "--override-ini", "--basetemp", "--timeout"}
    | {"--timeout-method", "--pythonpath"}
)


def git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in GIT_ENV_STRIP}


CHECKOUT_PATH_VARS = ("GITHUB_WORKSPACE", "CI_PROJECT_DIR", "BUILD_SOURCESDIRECTORY")


def test_env(tree: Path | None = None) -> dict[str, str]:
    env = {**git_env(), **ROLE_ENVIRONMENT.get("tests", {})}
    if tree is not None:
        tree_str = str(tree.resolve())
        for var in CHECKOUT_PATH_VARS:
            if var in env:
                env[var] = tree_str
    return env


def pytest_tokens(cmd: list[str]) -> tuple[list[str], int] | None:
    for raw in shell_segments(cmd):
        _, tokens = _split_env_prefix(raw)
        indices = [
            i for i, tok in enumerate(tokens) if Path(tok).name in {"pytest", "py.test"}
        ]
        if indices:
            return tokens, indices[-1]
    return None


def supported_runner(root_pkg: Path, group: Group, gate: Gate) -> bool:
    lang = group.get("language")
    cmd = gate["command"]
    if lang == "python":
        return pytest_tokens(cmd) is not None
    if lang == "javascript":
        _, args, _, _ = bun_parts(cmd, root_pkg)
        return bool(args and Path(args[0]).name == "bun" and "test" in args[1:])
    if lang == "dart":
        return True
    if lang == "swift":
        joined = " ".join(cmd)
        if "xcodebuild" in joined and "test" in joined.split():
            return True
        return any(Path(seg[0]).name == "swift" for seg in shell_segments(cmd))
    return False


def setup_overlay_paths(root: Path, group: Group, gate: Gate) -> set[str]:
    lang = group.get("language")
    root_pkg = root / group["path"]
    entries: list[tuple[Path, str]] = []
    if lang == "javascript":
        entries.extend(
            bun_overlay_entries(
                gate["command"],
                root_pkg,
                _flag_values,
                _expand_shell_env,
                _expand_shell_value,
            )
        )
    elif lang == "python":
        for shell_env, _, exec_cwd, tokens, idx, _, _ in _python_shell_contexts(
            gate["command"], root_pkg, os.environ, repo_root=root
        ):
            lookup = {**os.environ, **shell_env}
            eff_cwd = _uv_exec_dir(tokens[: idx + 1], exec_cwd, lookup, root)
            entries.extend(
                (
                    eff_cwd,
                    _expand_shell_value(p, eff_cwd, lookup, root),
                )
                for p in _flag_values(tokens[idx + 1 :], PYTEST_CONFIG_FLAGS)
            )
    elif lang == "dart":
        wrapped = _is_shell_wrapper(gate["command"])
        dart_env: dict[str, str] = {}
        for seg in shell_segments(gate["command"]):
            pref, unsets, toks = _split_env_prefix_full(seg)
            if not toks:
                _assign_expanded(dart_env, pref, root_pkg, os.environ, root)
                continue
            if toks[0] == "export":
                _apply_shell_export(dart_env, toks, root_pkg, os.environ, root)
                continue
            seg_env = {k: v for k, v in dart_env.items() if k not in unsets}
            _assign_expanded(seg_env, pref, root_pkg, os.environ, root)
            lookup = {**os.environ, **seg_env}
            entries.extend(
                (
                    root_pkg,
                    _expand_shell_value(p, root_pkg, lookup, root) if wrapped else p,
                )
                for p in _flag_values(seg, DART_FILE_FLAGS)
            )
    paths: set[str] = set()
    root_resolved = root.resolve()
    for base_dir, raw in entries:
        candidate = (Path(raw) if Path(raw).is_absolute() else base_dir / raw).resolve()
        if candidate.is_relative_to(root_resolved):
            paths.add(candidate.relative_to(root_resolved).as_posix())
    return paths


def _looks_like_py_path(tok: str, cwd: Path | None) -> bool:
    base = tok.split("::", 1)[0]
    if base.endswith(".py") or "::" in tok or "/" in base or base in {"tests", "test"}:
        return True
    return cwd is not None and (cwd / base).exists()


def pytest_split_args(
    args: list[str], cwd: Path | None = None
) -> tuple[list[str], list[str]]:
    """Split pytest arguments into `(kept_setup_flags, positional_paths)`."""
    kept: list[str] = []
    paths: list[str] = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "--cov":
            i += 2 if i + 1 < len(args) and not args[i + 1].startswith("-") else 1
        elif tok in PYTEST_DROP_VALUE:
            i += 2
        elif tok in PYTEST_KEEP_VALUE:
            kept.extend(args[i : i + 2])
            i += 2
        elif (
            tok.startswith("-")
            and tok not in PYTEST_DROP_BARE
            and not QUIET_FLAG.match(tok)
        ):
            head = tok.split("=", 1)[0]
            if not head.startswith("--cov") and head not in PYTEST_DROP_VALUE:
                kept.append(tok)
                if (
                    "=" not in tok
                    and tok not in PYTEST_KNOWN_BARE
                    and i + 1 < len(args)
                    and not args[i + 1].startswith("-")
                    and not _looks_like_py_path(args[i + 1], cwd)
                ):
                    kept.append(args[i + 1])
                    i += 1
            i += 1
        elif not tok.startswith("-"):
            paths.append(tok.split("::", 1)[0])
            i += 1
        else:
            i += 1
    return kept, paths


UV_ONLINE_VALUE = frozenset({"--upgrade-package", "--refresh-package"})
UV_ONLINE_BARE = frozenset({"--upgrade", "-U", "--refresh"})


def _strip_uv_online_flags(tail: list[str]) -> list[str]:
    cleaned: list[str] = []
    i = 0
    while i < len(tail):
        tok = tail[i]
        if tok in UV_ONLINE_VALUE:
            i += 2
            continue
        if tok in UV_ONLINE_BARE or tok.split("=", 1)[0] in UV_ONLINE_VALUE:
            i += 1
            continue
        cleaned.append(tok)
        i += 1
    return cleaned


def _pytest_prefix(prefix: list[str], *, detached: bool) -> list[str]:
    if not detached:
        return prefix
    for idx, tok in enumerate(prefix):
        if Path(tok).name != "uv":
            continue
        j = idx + 1
        while j < len(prefix) and prefix[j].startswith("-"):
            j += 2 if prefix[j] in UV_GLOBAL_VALUE else 1
        if j < len(prefix) and prefix[j] == "run":
            tail = _strip_uv_online_flags(prefix[j + 1 :])
            extra = [f for f in ("--no-sync", "--offline") if f not in tail]
            return [*prefix[: j + 1], *extra, *tail]
    return prefix


def poetry_venv(root_pkg: Path) -> Path | None:
    cmd = managed_command(["poetry", "env", "info", "--path"], root_pkg)
    environment = command_uv_env(cmd, git_env(), directory=root_pkg)
    done = subprocess.run(
        cmd,
        cwd=root_pkg,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        if environment and "UV_TOOL_DIR" in environment:
            from sandbox_uv_cache import cache_failure_note

            if note := cache_failure_note(cmd, root_pkg, environment, done.stderr):
                raise ValueError(done.stderr.strip() + note)
        return None
    found = Path(done.stdout.strip())
    return found if found.is_dir() else None


def _pth_roots(site: Path, root_resolved: Path, tree_resolved: Path) -> list[str]:
    mapped: list[str] = []
    for pth in sorted(site.glob("*.pth")):
        for line in pth.read_text(errors="replace").splitlines():
            raw = line.strip()
            if not raw or raw.startswith(("#", "import ")):
                continue
            cand = Path(raw).resolve()
            if cand.is_relative_to(root_resolved):
                dst = tree_resolved / cand.relative_to(root_resolved)
                if dst.is_dir():
                    mapped.append(str(dst))
    return mapped


def _direct_url_roots(
    site: Path, root_resolved: Path, tree_resolved: Path
) -> list[str]:
    mapped: list[str] = []
    for info in sorted(site.glob("*.dist-info/direct_url.json")):
        try:
            data = json.loads(info.read_text())
        except (OSError, ValueError):
            continue
        if not (isinstance(data, dict) and data.get("dir_info", {}).get("editable")):
            continue
        url = str(data.get("url") or "")
        if not url.startswith("file://"):
            continue
        cand = Path(unquote(urlparse(url).path)).resolve()
        if cand.is_relative_to(root_resolved):
            dst = tree_resolved / cand.relative_to(root_resolved)
            mapped.extend(str(sub) for sub in (dst / "src", dst) if sub.is_dir())
    return mapped


def _workspace_pythonpaths(root: Path, tree: Path, venv: Path | None) -> list[str]:
    if venv is None or not venv.is_dir():
        return []
    root_resolved, tree_resolved = root.resolve(), tree.resolve()
    paths: list[str] = []
    for site in sorted(venv.glob("lib/python*/site-packages")):
        if site.is_dir():
            paths.extend(_pth_roots(site, root_resolved, tree_resolved))
            paths.extend(_direct_url_roots(site, root_resolved, tree_resolved))
    return list(dict.fromkeys(paths))


def _uv_exec_dir(
    launcher: list[str],
    exec_cwd: Path,
    env: Mapping[str, str],
    repo_root: Path | None = None,
) -> Path:
    if not any(Path(t).name == "uv" for t in launcher):
        return exec_cwd
    dirs = _flag_values(launcher, frozenset({"--directory"}))
    if not dirs:
        return exec_cwd
    exp = _expand_shell_value(dirs[-1], exec_cwd, env, repo_root)
    return (Path(exp) if Path(exp).is_absolute() else exec_cwd / exp).resolve()


PyContext = tuple[dict[str, str], set[str], Path, list[str], int, int, bool]


def _python_shell_contexts(
    cmd: list[str],
    work_pkg: Path,
    base_env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
) -> list[PyContext]:
    env_base = base_env or {}
    shell_env: dict[str, str] = {}
    exec_cwd = work_pkg
    work_resolved = work_pkg.resolve()
    has_setup = False
    found: list[PyContext] = []
    for seg_idx, seg in enumerate(shell_segments(cmd)):
        prefix_env, unsets, tokens = _split_env_prefix_full(seg)
        indices = [
            i for i, tok in enumerate(tokens) if Path(tok).name in {"pytest", "py.test"}
        ]
        if indices:
            seg_env = {k: v for k, v in shell_env.items() if k not in unsets}
            _assign_expanded(seg_env, prefix_env, exec_cwd, env_base, repo_root)
            found.append(
                (seg_env, unsets, exec_cwd, tokens, indices[-1], seg_idx, has_setup)
            )
            continue
        if not tokens:
            _assign_expanded(shell_env, prefix_env, exec_cwd, env_base, repo_root)
        elif tokens[0] == "export":
            _apply_shell_export(shell_env, tokens, exec_cwd, env_base, repo_root)
        elif tokens[0] == "cd" and len(tokens) == 2:
            cand = (
                exec_cwd
                / _expand_shell_value(
                    tokens[1], exec_cwd, {**env_base, **shell_env}, repo_root
                )
            ).resolve()
            if cand.is_relative_to(work_resolved):
                exec_cwd = work_pkg / cand.relative_to(work_resolved)
        else:
            has_setup = True
    return found


def _resolved_pos_path(
    raw: str,
    work_pkg: Path,
    exec_cwd: Path,
    env: Mapping[str, str],
    repo_root: Path | None = None,
) -> PurePosixPath | None:
    exp = _expand_shell_value(raw, exec_cwd, env, repo_root)
    cand = (Path(exp) if Path(exp).is_absolute() else exec_cwd / exp).resolve()
    pkg_res = work_pkg.resolve()
    if cand.is_relative_to(pkg_res):
        rel = cand.relative_to(pkg_res).as_posix()
        return PurePosixPath(rel)
    return None


def _cfg_raw_addopts(
    work_cwd: Path,
    args: list[str],
    lookup: Mapping[str, str],
    repo_root: Path | None,
    fallback_cwd: Path | None = None,
) -> list[str] | None:
    cfg_paths = _flag_values(args, PYTEST_CONFIG_FLAGS)
    if not cfg_paths:
        return None
    exp = _expand_shell_value(cfg_paths[-1], work_cwd, lookup, repo_root)
    for base in (work_cwd, *(p for p in (fallback_cwd,) if p is not None)):
        cfg_file = Path(exp) if Path(exp).is_absolute() else base / exp
        if cfg_file.is_file():
            try:
                table = _pytest_table(cfg_file)
            except (OSError, ValueError):
                return []
            return _addopts_from_table(table) if table is not None else []
    return None


def _implicit_pytest_addopts(
    eff_cwd: Path,
    pos: list[str],
    lookup: Mapping[str, str],
    repo_root: Path | None,
    fallback_cwd: Path | None = None,
) -> list[str]:
    for base in (eff_cwd, *(p for p in (fallback_cwd,) if p is not None)):
        targets = [
            Path(exp) if Path(exp).is_absolute() else base / exp
            for raw in pos
            if (
                exp := _expand_shell_value(
                    raw.split("::", 1)[0], base, lookup, repo_root
                )
            )
        ]
        _, name, table = pytest_config_for_paths(base, targets)
        if name:
            return _addopts_from_table(table)
    return []


def _junit_arg_matches(
    tokens: list[str],
    idx: int,
    eff_cwd: Path,
    pkg_dir: Path,
    lookup: Mapping[str, str],
    repo_root: Path | None,
    report_rel: str,
    cfg_cwd: Path | None = None,
) -> bool:
    expected = (pkg_dir / report_rel).resolve()
    args = tokens[idx + 1 :]
    raw_setup, raw_pos = pytest_split_args(args, eff_cwd)
    _, ov_raw = _split_override_addopts(raw_setup)
    if ov_raw is not None:
        cfg_opts = ov_raw
    else:
        raw_cfg = _cfg_raw_addopts(eff_cwd, args, lookup, repo_root, cfg_cwd)
        cfg_opts = (
            raw_cfg
            if raw_cfg is not None
            else _implicit_pytest_addopts(eff_cwd, raw_pos, lookup, repo_root, cfg_cwd)
        )
    env_opts: list[str]
    try:
        env_opts = shlex.split(lookup.get("PYTEST_ADDOPTS", ""))
    except ValueError:
        env_opts = []
    vals = _flag_values(
        [*cfg_opts, *env_opts, *args], frozenset({"--junitxml", "--junit-xml"})
    )
    if not vals:
        return False
    exp = _expand_shell_value(vals[-1], eff_cwd, lookup, repo_root)
    cand = (Path(exp) if Path(exp).is_absolute() else eff_cwd / exp).resolve()
    return cand == expected


def pytest_report_contexts(
    contexts: list[PyContext],
    pkg_dir: Path,
    gate: Gate,
    base_env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
    cfg_pkg: Path | None = None,
) -> list[PyContext]:
    """Narrow multiple pytest contexts to those writing `gate`'s declared JUnit report when any matches."""
    if len(contexts) <= 1:
        return contexts
    report = gate.get("report")
    report_rel = report.get("tests") if isinstance(report, dict) else None
    if not isinstance(report_rel, str) or not report_rel:
        return contexts
    matched = [
        ctx
        for ctx in contexts
        if _junit_arg_matches(
            ctx[3],
            ctx[4],
            _uv_exec_dir(
                ctx[3][: ctx[4] + 1],
                ctx[2],
                {**(base_env or {}), **ctx[0]},
                repo_root,
            ),
            pkg_dir,
            {**(base_env or {}), **ctx[0]},
            repo_root,
            report_rel,
            cfg_pkg,
        )
    ]
    return [matched[-1]] if matched else contexts


def _python_shell_context(
    cmd: list[str],
    work_pkg: Path,
    rel: str | None = None,
    base_env: Mapping[str, str] | None = None,
    *,
    repo_root: Path | None = None,
    gate: Gate | None = None,
    cfg_pkg: Path | None = None,
) -> PyContext | None:
    contexts = _python_shell_contexts(cmd, work_pkg, base_env, repo_root=repo_root)
    if not contexts:
        return None
    if gate is not None:
        contexts = pytest_report_contexts(
            contexts, work_pkg, gate, base_env, repo_root=repo_root, cfg_pkg=cfg_pkg
        )
    if len(contexts) == 1 or rel is None:
        return contexts[0]
    rel_path = PurePosixPath(rel)
    best: tuple[int, PyContext] | None = None
    for ctx in contexts:
        shell_env, _, exec_cwd, tokens, idx, _, _ = ctx
        lookup = {**(base_env or {}), **shell_env}
        eff_cwd = _uv_exec_dir(tokens[: idx + 1], exec_cwd, lookup, repo_root)
        pos = pytest_split_args(tokens[idx + 1 :], eff_cwd)[1]
        score = 1 if not pos else 0
        for raw in pos:
            target = _resolved_pos_path(raw, work_pkg, eff_cwd, lookup, repo_root)
            if target is not None and (
                rel_path == target or rel_path.is_relative_to(target)
            ):
                score = max(score, 2 + len(target.parts))
        if best is None or score > best[0]:
            best = (score, ctx)
    return best[1] if best is not None else contexts[0]


def _venv_from_executable(launcher: list[str], env: Mapping[str, str]) -> Path | None:
    if not launcher:
        return None
    exe = launcher[0]
    found = exe if Path(exe).is_file() else shutil.which(exe, path=env.get("PATH"))
    if not found:
        return None
    cand = Path(found).parent.parent
    return cand if (cand / "pyvenv.cfg").is_file() else None


def _uv_venv(
    root: Path,
    root_pkg: Path,
    live_cwd: Path,
    launcher: list[str],
    env: dict[str, str],
    raw_uv_env: str | None,
) -> Path | None:
    proj_dirs: list[Path] = []
    for raw_p in _flag_values(launcher, frozenset({"--project", "--directory"})):
        exp_p = _expand_shell_value(raw_p, live_cwd, env)
        proj_dirs.append(
            (Path(exp_p) if Path(exp_p).is_absolute() else live_cwd / exp_p).resolve()
        )
    if custom := raw_uv_env or env.get("UV_PROJECT_ENVIRONMENT"):
        exp = _expand_shell_value(custom, live_cwd, env)
        roots = (
            (Path(exp),)
            if Path(exp).is_absolute()
            else (
                *[d / exp for d in proj_dirs],
                live_cwd / exp,
                root_pkg / exp,
                root / exp,
            )
        )
        for cand in (p.resolve() for p in roots):
            if cand.is_dir():
                env["UV_PROJECT_ENVIRONMENT"] = str(cand)
                return cand
    for base in (*proj_dirs, root_pkg, root):
        if (cand := base / ".venv").is_dir():
            env.setdefault("UV_PROJECT_ENVIRONMENT", str(cand))
            return cand
    return None


def _resolve_python_venv(
    root: Path,
    root_pkg: Path,
    live_cwd: Path,
    launcher: list[str],
    env: dict[str, str],
    raw_uv_env: str | None,
) -> Path | None:
    if launcher and Path(launcher[0]).name == "poetry":
        venv = poetry_venv(root_pkg)
        if venv is not None:
            env["VIRTUAL_ENV"] = str(venv)
            env["PATH"] = f"{venv / 'bin'}{os.pathsep}{env.get('PATH', '')}"
        return venv
    if any(Path(t).name == "uv" for t in launcher) and (
        venv := _uv_venv(root, root_pkg, live_cwd, launcher, env, raw_uv_env)
    ):
        return venv
    if active := env.get("VIRTUAL_ENV"):
        cand = Path(active)
        if cand.is_dir():
            return cand
    return _venv_from_executable(launcher, env)


def _split_override_addopts(
    setup_args: list[str],
) -> tuple[list[str], list[str] | None]:
    kept: list[str] = []
    override_raw: str | None = None
    i, n = 0, len(setup_args)
    while i < n:
        tok = setup_args[i]
        if tok in {"-o", "--override-ini"} and i + 1 < n:
            if setup_args[i + 1].startswith("addopts="):
                override_raw = setup_args[i + 1].partition("=")[2]
                i += 2
                continue
            kept.extend((tok, setup_args[i + 1]))
            i += 2
            continue
        if tok.startswith("-oaddopts="):
            override_raw = tok.removeprefix("-oaddopts=")
            i += 1
            continue
        if tok.startswith("--override-ini=addopts="):
            override_raw = tok.removeprefix("--override-ini=addopts=")
            i += 1
            continue
        kept.append(tok)
        i += 1
    if override_raw is None:
        return kept, None
    parsed: list[str]
    try:
        parsed = shlex.split(override_raw)
    except ValueError:
        parsed = []
    return kept, parsed


def _extract_override_addopts(
    setup_args: list[str], work_cwd: Path
) -> tuple[list[str], list[str] | None]:
    kept, parsed = _split_override_addopts(setup_args)
    if parsed is None:
        return kept, None
    return kept, pytest_split_args(parsed, work_cwd)[0]


def _filtered_addopts(
    work_cwd: Path,
    setup_args: list[str],
    pos_args: list[str],
    env: dict[str, str],
    shell_lookup: Mapping[str, str],
    repo_root: Path | None = None,
    override_opts: list[str] | None = None,
    cfg_cwd: Path | None = None,
) -> list[str]:
    raw_cfg = (
        _cfg_raw_addopts(work_cwd, setup_args, shell_lookup, repo_root, cfg_cwd)
        if override_opts is None
        else None
    )
    cfg_opts = (
        override_opts
        if override_opts is not None
        else pytest_split_args(
            _implicit_pytest_addopts(
                work_cwd, pos_args, shell_lookup, repo_root, cfg_cwd
            )
            if raw_cfg is None
            else raw_cfg
        )[0]
    )
    if raw_env := env.get("PYTEST_ADDOPTS"):
        env_opts: list[str]
        try:
            env_opts = pytest_split_args(shlex.split(raw_env))[0]
        except ValueError:
            env_opts = []
        if env_opts:
            env["PYTEST_ADDOPTS"] = shlex.join(env_opts)
        else:
            env.pop("PYTEST_ADDOPTS", None)
    return cfg_opts


def _remap_inherited_pythonpath(
    raw: str, root_resolved: Path, tree_resolved: Path, venv: Path | None
) -> list[str]:
    venv_res = venv.resolve() if venv is not None else None
    out: list[str] = []
    for entry in raw.split(os.pathsep):
        if not entry:
            continue
        try:
            resolved = Path(entry).resolve()
        except OSError:
            continue
        if resolved.is_relative_to(root_resolved) and (
            venv_res is None or not resolved.is_relative_to(venv_res)
        ):
            mapped = tree_resolved / resolved.relative_to(root_resolved)
            if mapped.is_dir():
                out.append(str(mapped))
        else:
            out.append(entry)
    return out


def _setup_py_isolation(
    root: Path,
    tree: Path,
    work_pkg: Path,
    exec_cwd: Path,
    venv: Path | None,
    env: dict[str, str],
    scratch: Path | None,
) -> tuple[str, Path]:
    if scratch is not None:
        return str(scratch / PY_JUNIT_FILE), scratch
    root_res, tree_res = root.resolve(), tree.resolve()
    guard_dir = tree_res.parent / "_he_py"
    guard_dir.mkdir(parents=True, exist_ok=True)
    (guard_dir / "sitecustomize.py").write_text(PY_ISOLATE_CODE)
    env["_HARD_ENG_LIVE_ROOT"] = str(root_res)
    env["_HARD_ENG_LIVE_VENV"] = str(venv.resolve()) if venv is not None else ""
    paths = [str(work_pkg / "src")] if (work_pkg / "src").is_dir() else []
    paths.append(str(work_pkg))
    if exec_cwd != work_pkg:
        paths.append(str(exec_cwd))
    paths.extend(_workspace_pythonpaths(root, tree, venv))
    paths.append(str(guard_dir))
    if old := env.get("PYTHONPATH"):
        paths.extend(_remap_inherited_pythonpath(old, root_res, tree_res, venv))
    env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(paths))
    return str(tree_res.parent / PY_JUNIT_FILE), guard_dir


def _python_command(
    root: Path,
    tree: Path,
    root_pkg: Path,
    work_pkg: Path,
    gate: Gate,
    rel: str,
    node_target: str,
    scratch: Path | None,
) -> tuple[list[str], dict[str, str], Path] | None:
    env = test_env(tree)
    live_ctx = _python_shell_context(
        gate["command"], root_pkg, rel, test_env(), repo_root=root, gate=gate
    )
    ctx: PyContext | None = None
    if live_ctx is not None:
        work_contexts = _python_shell_contexts(
            gate["command"], work_pkg, env, repo_root=tree
        )
        ctx = next((c for c in work_contexts if c[5] == live_ctx[5]), None)
    if ctx is None:
        ctx = _python_shell_context(
            gate["command"],
            work_pkg,
            rel,
            env,
            repo_root=tree,
            gate=gate,
            cfg_pkg=root_pkg,
        )
    if ctx is None:
        return None
    shell_env, unsets, exec_cwd, tokens, idx, seg_idx, has_setup = ctx
    live_env = live_ctx[0] if live_ctx is not None else shell_env
    keep_shell = _is_shell_wrapper(gate["command"]) and (
        any(ch in gate["command"][2] for ch in SHELL_DYNAMIC) or has_setup
    )
    live_cwd = (
        root_pkg / exec_cwd.relative_to(work_pkg) if exec_cwd != work_pkg else root_pkg
    )
    if not keep_shell:
        for var in unsets:
            env.pop(var, None)
        env.update(shell_env)
    prefix = _pytest_prefix(
        managed_command(tokens[: idx + 1], root_pkg), detached=scratch is None
    )
    shell_lookup = {**env, **shell_env}
    eff_cwd = _uv_exec_dir(tokens[: idx + 1], exec_cwd, shell_lookup, tree)
    raw_setup, raw_pos = pytest_split_args(tokens[idx + 1 :], eff_cwd)
    setup, override_opts = _extract_override_addopts(raw_setup, eff_cwd)
    if scratch is None and SANDBOX_UV_TOOLS in env:
        from sandbox_uv_cache import cache_environment, replay_cache_options

        prefix = replay_cache_options(
            prefix,
            live_cwd,
            env,
            {**test_env(), **live_env},
            shell_cache=keep_shell and "UV_CACHE_DIR" in live_env,
        )
        env = cache_environment(
            prefix, exec_cwd, env, replay=(root.resolve(), tree.resolve())
        )
    else:
        env = command_uv_env(prefix, env, directory=exec_cwd) or env
    venv = _resolve_python_venv(
        root,
        root_pkg,
        live_cwd,
        tokens[: idx + 1],
        env,
        live_env.get("UV_PROJECT_ENVIRONMENT"),
    )
    cfg_opts = _filtered_addopts(
        eff_cwd,
        setup,
        raw_pos,
        env,
        shell_lookup,
        tree,
        override_opts=override_opts,
        cfg_cwd=live_cwd,
    )
    target_rel = rel
    if eff_cwd != work_pkg and eff_cwd.is_relative_to(work_pkg.resolve()):
        sub = PurePosixPath(eff_cwd.relative_to(work_pkg.resolve()).as_posix())
        if PurePosixPath(rel).is_relative_to(sub):
            target_rel = PurePosixPath(rel).relative_to(sub).as_posix()
    junit_xml, guard_dir = _setup_py_isolation(
        root, tree, work_pkg, eff_cwd, venv, env, scratch
    )
    shell_args = [*prefix, *setup]
    literal_args = [
        f"--junitxml={junit_xml}",
        "-o",
        f"addopts={shlex.join(cfg_opts)}",
        "-q",
        f"{target_rel}::{node_target}",
    ]
    if keep_shell:
        rebuilt = rewrite_shell_pytest(
            gate["command"][2],
            shell_args,
            literal_args,
            guard_dir,
            venv,
            seg_idx,
            eff_cwd,
            shell_lookup,
            pytest_split_args,
            has_setup=has_setup,
        )
        return (
            [gate["command"][0], gate["command"][1], rebuilt, *gate["command"][3:]],
            env,
            work_pkg,
        )
    return [*shell_args, *literal_args], env, exec_cwd


def _rel_to(path: str, base: str) -> str:
    return (
        path
        if base == "."
        else PurePosixPath(path).relative_to(PurePosixPath(base)).as_posix()
    )


def build_run(
    root: Path,
    tree: Path,
    group: Group,
    gate: Gate,
    test_path: str,
    test_name: str,
    node_target: str,
    *,
    exact: str | None = None,
    scratch: Path | None = None,
) -> tuple[list[str], dict[str, str], Path] | None:
    """Build a single-test command for the checkout or its pre-fix tree."""
    pkg = group["path"]
    root_pkg, work_pkg = root / pkg, tree / pkg
    rel = _rel_to(test_path, pkg)
    lang = group.get("language")
    if lang == "python":
        return _python_command(
            root, tree, root_pkg, work_pkg, gate, rel, node_target, scratch
        )
    if lang == "javascript":
        return bun_command(
            root,
            tree,
            root_pkg,
            gate,
            test_path,
            test_name,
            exact=exact,
            scratch=scratch,
        )
    if lang == "dart":
        return dart_command(root_pkg, work_pkg, gate, rel, test_name, tree=tree)
    if lang == "swift":
        sw_env = test_env(tree)
        built = swift_command(
            root_pkg,
            work_pkg,
            gate,
            rel,
            test_name,
            is_shell=_is_shell_wrapper,
            segments=shell_segments,
            repo_root=root,
            sw_env=sw_env,
            tree=tree,
            scratch=scratch,
        )
        if built is None:
            return None
        sw_cmd, sw_cwd, seg_env = built
        sw_env.update(seg_env)
        tree_str = str(tree.resolve())
        for var in CHECKOUT_PATH_VARS:
            if var in sw_env and sw_env[var] == str(root.resolve()):
                sw_env[var] = tree_str
        return sw_cmd, sw_env, sw_cwd
    return None
