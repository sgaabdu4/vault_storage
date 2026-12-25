"""Bun and Dart/Flutter single-test command and overlay builders for pre-fix Regression red checks (#1106)."""

from __future__ import annotations

import os
import re
import shlex
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath

from command_words import PACKAGE_COMMANDS
from gate_config import Gate
from project_setup import (
    package_directory,
    package_script_invocation,
    project_scripts,
)
from regression_shell import (
    ENV_ASSIGN,
    SHELL_DYNAMIC,
    apply_shell_export,
    assign_expanded,
    expand_shell_env,
    expand_shell_value,
    flag_values,
    is_shell_wrapper,
    keep_flags,
    shell_quote_arg,
    shell_segments,
    split_env_prefix_full,
)
from test_boundaries import DART_GROUPS, JS_GROUPS, match_test_title
from tool_setup import managed_command

BUN_FILE_FLAGS = frozenset(
    {"--preload", "-r", "--env-file", "--tsconfig-override", "--config", "-c"}
)
BUN_VALUE_FLAGS = BUN_FILE_FLAGS | {
    "--conditions",
    "--define",
    "-d",
    "--loader",
    "--timeout",
    "--cwd",
}
BUN_BARE_FLAGS = frozenset(
    {"--smol", "--no-env-file", "--prefer-offline", "--prefer-latest"}
)
BUN_JUNIT_FILE = ".hard-eng-red-bun.xml"
DART_FILE_FLAGS = frozenset({"--dart-define-from-file"})
DART_SETUP_VALUE = DART_FILE_FLAGS | {
    "--dart-define",
    "--flavor",
    "--enable-experiment",
    "-D",
}


def _resolve_grouped_title(
    file: Path, test_name: str, group_calls: tuple[str, ...]
) -> str:
    if file.is_file():
        matched = match_test_title(
            file.read_text(errors="replace"),
            test_name,
            is_dart=group_calls == DART_GROUPS,
            require_caps=False,
        )
        if matched is not None:
            return matched
    return test_name.replace(" › ", " ").replace(" > ", " ")


def _bunfig_overlays(
    base_dir: Path,
    root_pkg: Path,
    args: list[str],
    flag_values: Callable[[list[str], frozenset[str]], list[str]],
) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    cfgs = [base_dir / p for p in flag_values(args, frozenset({"--config", "-c"}))]
    cfgs.extend(
        folder / "bunfig.toml" for folder in dict.fromkeys((base_dir, root_pkg))
    )
    for cfg in cfgs:
        if not cfg.is_file():
            continue
        found.append((cfg.parent, cfg.name))
        try:
            data = tomllib.loads(cfg.read_text(errors="replace"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        tbl = data.get("test")
        preload = tbl.get("preload") if isinstance(tbl, dict) else None
        if isinstance(preload, str) and preload:
            found.append((cfg.parent, preload))
        elif isinstance(preload, list):
            found.extend((cfg.parent, p) for p in preload if isinstance(p, str) and p)
    return found


def _render_bun_seg(seg: list[str]) -> str:
    if seg and seg[0] == "export":
        parts = ["export"]
        for tok in seg[1:]:
            if "=" in tok:
                k, _, v = tok.partition("=")
                parts.append(f"{k}={shell_quote_arg(v)}")
            else:
                parts.append(shlex.quote(tok))
        return " ".join(parts)
    parts = []
    leading = True
    for tok in seg:
        if leading and (m := ENV_ASSIGN.match(tok)):
            parts.append(f"{m.group(1)}={shell_quote_arg(m.group(2))}")
        else:
            leading = False
            parts.append(shell_quote_arg(tok))
    return " ".join(parts)


def _split_script_tokens(tokens: list[str]) -> list[list[str]]:
    segs: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in {"&&", ";"}:
            if cur:
                segs.append(cur)
                cur = []
        elif tok.endswith(";") and len(tok) > 1:
            cur.append(tok[:-1])
            segs.append(cur)
            cur = []
        else:
            cur.append(tok)
    if cur:
        segs.append(cur)
    return segs


def _expand_bun_script_segs(
    tokens: list[str], cwd: Path
) -> tuple[list[list[str]], Path]:
    if tokens and Path(tokens[0]).name == "bun":
        args, resolved = package_directory(tokens, cwd)
        name_idx = (
            2
            if len(args) > 2 and args[1] in {"run", "run-script"}
            else (
                1
                if len(args) > 1
                and not args[1].startswith("-")
                and args[1] not in PACKAGE_COMMANDS
                else None
            )
        )
        if name_idx is not None:
            raw = project_scripts(resolved).get(args[name_idx])
            if isinstance(raw, str) and raw.strip():
                tail = args[name_idx + 1 :]
                if tail and tail[0] == "--":
                    tail = tail[1:]
                segs = shell_segments(["sh", "-c", raw])
                if tail and segs:
                    segs[-1] = [*segs[-1], *tail]
                return segs, resolved
    args, resolved = package_script_invocation(tokens, cwd, bun_only=True)
    return _split_script_tokens(args), resolved


def _bun_initial_segs(
    cmd: list[str], root_pkg: Path, exp_root: Path
) -> tuple[list[list[str]], Path, Path]:
    if is_shell_wrapper(cmd):
        return shell_segments(cmd), root_pkg, exp_root
    sub_segs, resolved = _expand_bun_script_segs(cmd, root_pkg)
    rel_exp = (
        exp_root / resolved.resolve().relative_to(root_pkg.resolve())
        if resolved.resolve() != root_pkg.resolve()
        and resolved.resolve().is_relative_to(root_pkg.resolve())
        else exp_root
    )
    return sub_segs, resolved, rel_exp


def _bun_invocation(
    cmd: list[str],
    root_pkg: Path,
    env_base: Mapping[str, str],
    exp_root: Path,
    repo_root: Path | None,
) -> tuple[dict[str, str], dict[str, str], set[str], list[str], Path, list[list[str]]]:
    raw_segs, exec_cwd, exp_cwd = _bun_initial_segs(cmd, root_pkg, exp_root)
    if not is_shell_wrapper(cmd) and len(raw_segs) <= 1:
        bun_env, unsets, clean = split_env_prefix_full(raw_segs[0] if raw_segs else [])
        return bun_env, bun_env, unsets, clean, exec_cwd, []
    shell_env: dict[str, str] = {}
    exp_res = exp_root.resolve()
    ordered_segs: list[list[str]] = []
    has_cmd_setup = False
    for seg in raw_segs:
        pref, unsets, tokens = split_env_prefix_full(seg)
        if not tokens:
            assign_expanded(shell_env, pref, exp_cwd, env_base, repo_root)
            ordered_segs.append(seg)
            continue
        if tokens[0] == "export":
            apply_shell_export(shell_env, tokens, exp_cwd, env_base, repo_root)
            ordered_segs.append(seg)
            continue
        if tokens[0] == "cd" and len(tokens) == 2:
            raw_dir = expand_shell_value(
                tokens[1], exp_cwd, {**env_base, **shell_env}, repo_root
            )
            cand = (
                Path(raw_dir) if Path(raw_dir).is_absolute() else exp_cwd / raw_dir
            ).resolve()
            if cand.is_relative_to(exp_res):
                sub = cand.relative_to(exp_res)
                exec_cwd = root_pkg / sub
                exp_cwd = exp_root / sub
            ordered_segs.append(seg)
            continue
        expanded_subs, resolved = _expand_bun_script_segs(tokens, exec_cwd)
        for sub_idx, sub_toks in enumerate(expanded_subs):
            inv_env, inv_unsets, clean = split_env_prefix_full(sub_toks)
            if clean and Path(clean[0]).name == "bun" and "test" in clean[1:]:
                all_unsets = unsets | inv_unsets
                merged = {k: v for k, v in shell_env.items() if k not in all_unsets}
                assign_expanded(merged, pref, exp_cwd, env_base, repo_root)
                merged.update(inv_env)
                inline: dict[str, str] = {}
                assign_expanded(
                    inline, pref, exp_cwd, {**env_base, **shell_env}, repo_root
                )
                inline.update(inv_env)
                if (
                    has_cmd_setup
                    and resolved.resolve() != exec_cwd.resolve()
                    and resolved.resolve().is_relative_to(exec_cwd.resolve())
                ):
                    rel_sub = (
                        resolved.resolve().relative_to(exec_cwd.resolve()).as_posix()
                    )
                    ordered_segs.append(["cd", rel_sub])
                return (
                    merged,
                    inline if has_cmd_setup else merged,
                    all_unsets,
                    clean,
                    resolved,
                    ordered_segs if has_cmd_setup else [],
                )
            has_cmd_setup = True
            ordered_segs.append(
                seg if sub_idx == 0 and len(expanded_subs) == 1 else sub_toks
            )
    return {}, {}, set(), [], root_pkg, []


def bun_parts(
    cmd: list[str],
    root_pkg: Path,
    base_env: Mapping[str, str] | None = None,
    *,
    expand_pkg: Path | None = None,
    repo_root: Path | None = None,
) -> tuple[dict[str, str], list[str], Path, list[list[str]]]:
    """Locate the Bun test invocation, resolved directory, env assignments, and setup segments."""
    merged, _, _, clean, resolved, prefix_segs = _bun_invocation(
        cmd, root_pkg, base_env or os.environ, expand_pkg or root_pkg, repo_root
    )
    return merged, clean, resolved, prefix_segs


def bun_overlay_entries(
    cmd: list[str],
    root_pkg: Path,
    flag_values: Callable[[list[str], frozenset[str]], list[str]],
    expand_env: Callable[[Mapping[str, str], Path, Mapping[str, str]], dict[str, str]],
    expand_val: Callable[[str, Path, Mapping[str, str]], str],
) -> list[tuple[Path, str]]:
    bun_env, args, base_dir, _ = bun_parts(cmd, root_pkg)
    exp_env = expand_env(bun_env, base_dir, os.environ)
    entries = [
        (base_dir, expand_val(p, base_dir, exp_env))
        for p in flag_values(args, BUN_FILE_FLAGS)
    ]
    entries.extend(_bunfig_overlays(base_dir, root_pkg, args, flag_values))
    return entries


def bun_command(
    root: Path,
    tree: Path,
    root_pkg: Path,
    gate: Gate,
    test_path: str,
    test_name: str,
    *,
    exact: str | None = None,
    scratch: Path | None = None,
) -> tuple[list[str], dict[str, str], Path] | None:
    """Build a single-test `bun test` command, expanding dynamic env/flag values in the detached tree."""
    from gate_schedule import CI_LEAVES
    from regression_commands import _rel_to, test_env

    env = test_env(tree)
    pkg_rel = root_pkg.resolve().relative_to(root.resolve())
    work_pkg = tree / pkg_rel
    bun_env, tail_env, unsets, args, resolved_dir, prefix_segs = _bun_invocation(
        gate["command"], root_pkg, env, work_pkg, tree
    )
    if not args or Path(args[0]).name != "bun" or "test" not in args[1:]:
        return None
    sub_rel = resolved_dir.resolve().relative_to(root.resolve())
    sub_posix = sub_rel.as_posix()
    if sub_posix != "." and not PurePosixPath(test_path).is_relative_to(
        PurePosixPath(sub_posix)
    ):
        return None
    exec_cwd = tree / sub_rel
    js_rel = _rel_to(test_path, sub_posix)
    test_idx = args.index("test", 1)
    if exact is None:
        exact = _resolve_grouped_title(exec_cwd / js_rel, test_name, JS_GROUPS)
    exp_env = expand_shell_env(bun_env, exec_cwd, env, tree)
    lookup = {**env, **exp_env}
    pre_flags = [
        expand_shell_value(t, exec_cwd, lookup, tree)
        for t in keep_flags(args[1:test_idx], BUN_VALUE_FLAGS, BUN_BARE_FLAGS)
    ]
    post_flags = [
        expand_shell_value(t, exec_cwd, lookup, tree)
        for t in keep_flags(args[test_idx + 1 :], BUN_VALUE_FLAGS, BUN_BARE_FLAGS)
    ]
    bun_file = js_rel if js_rel.startswith(("./", "../", "/")) else f"./{js_rel}"
    bun_junit = str((scratch or tree.resolve().parent) / BUN_JUNIT_FILE)
    if CI_LEAVES.is_set():
        from bun_reach import pinned_bun

        folder = pinned_bun()[1]
        env["PATH"] = os.pathsep.join([str(folder), env.get("PATH", "")])
        runner = [str(folder / "bun")]
    else:
        runner = managed_command(["bun"], resolved_dir)
    cmd = [
        *runner,
        *pre_flags,
        "test",
        *post_flags,
        "--reporter=junit",
        f"--reporter-outfile={bun_junit}",
        bun_file,
        "-t",
        f"^{re.escape(exact)}$",
    ]
    if prefix_segs or any("`" in val or "$(" in val for val in exp_env.values()):
        assigns = " ".join(f"{k}={shell_quote_arg(v)}" for k, v in tail_env.items())
        unset_lead = (
            " ".join(f"-u {shlex.quote(u)}" for u in sorted(unsets)) if unsets else ""
        )
        run_cmd = (
            f"env {unset_lead} {shlex.join(cmd)}" if unset_lead else shlex.join(cmd)
        )
        lead = " && ".join(_render_bun_seg(s) for s in prefix_segs)
        tail = f"{assigns} {run_cmd}".strip()
        script = f"{lead} && {tail}" if lead else tail
        return ["sh", "-c", script], env, (work_pkg if prefix_segs else exec_cwd)
    for var in unsets:
        env.pop(var, None)
    env.update(exp_env)
    return cmd, env, exec_cwd


def _dart_is_browser(file: Path) -> bool:
    if not file.is_file():
        return False
    return any(
        (s := ln.strip()).startswith("@TestOn(") and ("browser" in s or "chrome" in s)
        for ln in file.read_text(errors="replace").splitlines()
    )


def _seg_uses_chrome(seg: list[str]) -> bool:
    for i, tok in enumerate(seg):
        if tok in {"--platform", "-p"} and i + 1 < len(seg) and "chrome" in seg[i + 1]:
            return True
        if tok.startswith(("--platform=", "-p=")) and "chrome" in tok.partition("=")[2]:
            return True
    return False


DART_OPT_VALUE = DART_SETUP_VALUE | frozenset(
    {
        "--platform",
        "-p",
        "--reporter",
        "-r",
        "--file-reporter",
        "--concurrency",
        "-j",
        "--timeout",
        "--tags",
        "-t",
        "--exclude-tags",
        "-x",
        "--name",
        "-n",
        "--plain-name",
        "-N",
        "--coverage-path",
        "--test-randomize-ordering-seed",
    }
)


def _dart_pos_paths(toks: list[str]) -> list[PurePosixPath]:
    if "test" not in toks:
        return []
    args = toks[toks.index("test") + 1 :]
    pos: list[PurePosixPath] = []
    skip = False
    for tok in args:
        if skip:
            skip = False
            continue
        if tok in DART_OPT_VALUE:
            skip = True
            continue
        if tok.startswith("-") or any(ch in tok for ch in SHELL_DYNAMIC):
            continue
        norm = PurePosixPath(tok.rstrip("/"))
        if norm.parts:
            pos.append(norm)
    return pos


def _dart_name_score(toks: list[str], exact: str) -> int:
    regex_vals = flag_values(toks, frozenset({"--name", "-n"}))
    plain_vals = flag_values(toks, frozenset({"--plain-name", "-N"}))
    if not regex_vals and not plain_vals:
        return 1
    for pat in regex_vals:
        try:
            if not re.search(pat, exact):
                return 0
        except re.error:
            if pat not in exact:
                return 0
    return 2 if all(sub in exact for sub in plain_vals) else 0


def _pick_dart_seg(
    test_segs: list[tuple[list[str], dict[str, str], set[str]]],
    rel: str,
    test_file: Path,
    exact: str,
) -> tuple[list[str], dict[str, str], set[str]]:
    if len(test_segs) == 1:
        return test_segs[0]
    rel_posix = PurePosixPath(rel)
    is_browser = _dart_is_browser(test_file)
    best_key: tuple[int, int, int, int, int] = (-1, -1, -1, -1, -1)
    best = test_segs[0]
    for idx, entry in enumerate(test_segs):
        toks = entry[0]
        pos = _dart_pos_paths(toks)
        if not pos:
            path_score = 1
        else:
            path_score = max(
                (
                    2 + len(target.parts)
                    if rel_posix == target
                    or rel_posix.is_relative_to(target)
                    or (
                        len(rel_posix.parts) == len(target.parts)
                        and rel_posix.match(str(target))
                    )
                    else 0
                )
                for target in pos
            )
        name_score = _dart_name_score(toks, exact)
        browser_score = 1 if _seg_uses_chrome(toks) == is_browser else 0
        runner_score = 0 if "$vm_tests" in toks else 1
        key = (path_score, name_score, browser_score, runner_score, idx)
        if key > best_key:
            best_key = key
            best = entry
    return best


def started_program(name: str, env: Mapping[str, str], cwd: Path) -> str:
    """The path that a start of this name in this environment runs: the first executable file on its `PATH`; the name itself when there is none."""
    for folder in os.get_exec_path(env):
        path = os.path.join(cwd, folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return name


def dart_command(
    root_pkg: Path,
    work_pkg: Path,
    gate: Gate,
    rel: str,
    test_name: str,
    *,
    tree: Path | None = None,
) -> tuple[list[str], dict[str, str], Path]:
    """Build a single-test `dart test` or `flutter test` command while preserving gate env exports."""
    from regression_commands import test_env

    exact = _resolve_grouped_title(work_pkg / rel, test_name, DART_GROUPS)
    pattern = f"^{re.escape(exact)}$"
    wrapped = is_shell_wrapper(gate["command"])
    segs = shell_segments(gate["command"])
    env = test_env(tree)
    shell_env: dict[str, str] = {}
    exp_segs: list[tuple[list[str], dict[str, str], set[str]]] = []
    for seg in segs:
        pref, unsets, tokens = split_env_prefix_full(seg)
        if not tokens:
            assign_expanded(shell_env, pref, work_pkg, env, tree)
            continue
        if tokens[0] == "export":
            apply_shell_export(shell_env, tokens, work_pkg, env, tree)
            continue
        seg_env = {k: v for k, v in shell_env.items() if k not in unsets}
        assign_expanded(seg_env, pref, work_pkg, env, tree)
        lookup = {**env, **seg_env}
        exp_toks = (
            [expand_shell_value(tok, work_pkg, lookup, tree) for tok in tokens]
            if wrapped
            else tokens
        )
        exp_segs.append((exp_toks, seg_env, unsets))
    test_segs = [
        item
        for item in exp_segs
        if any(Path(t).name in {"dart", "flutter"} for t in item[0])
        and "test" in item[0]
    ] or exp_segs
    chosen_toks, chosen_env, chosen_unsets = _pick_dart_seg(
        test_segs, rel, work_pkg / rel, exact
    )
    for var in chosen_unsets:
        env.pop(var, None)
    env.update(chosen_env)
    flags = DART_SETUP_VALUE | {"--platform", "-p"}
    setup = keep_flags(chosen_toks, flags)
    uses_flutter = any(Path(t).name == "flutter" for t in chosen_toks)
    runner = (
        [*managed_command(["flutter"], root_pkg), "test", "--no-pub"]
        if uses_flutter
        else [*managed_command(["dart"], root_pkg), "test"]
    )
    runner[0] = started_program(runner[0], env, work_pkg)
    return [*runner, *setup, "--reporter=json", rel, "--name", pattern], env, work_pkg
