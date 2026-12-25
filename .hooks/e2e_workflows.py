"""GitHub Actions hosted E2E workflow cleanup, ordering and run-ID checks."""

import re

from e2e_ports import E2E_WF_PREFILTER
from e2e_workflow_scope import (
    PkgInfo,
    defaults_shell,
    defaults_working_dir,
    direct_pkg_cmds,
    job_hosted_scope,
    job_is_hosted_e2e,
    job_steps,
    join_wd,
    package_scripts_and_e2e,
    run_has_tests,
    segment_cleanup_args,
    segment_is_test_cmd,
    shell_lines,
    step_runs_tests,
    step_shell,
    step_working_dir,
    str_env,
)

ALWAYS_EXPR = re.compile(
    r"^\s*(?:\$\{\{\s*)?always\s*\(\s*\)\s*(?:\}\})?\s*$", re.IGNORECASE
)
FUNC_DEF_START = re.compile(
    r"^\s*(?:function\s+[A-Za-z_]\w*(?:\s*\(\s*\))?|[A-Za-z_]\w*\s*\(\s*\))\s*\{?"
)
SHELL_VAR_BRACE = re.compile(r"\$\{[^}]*\}")
RUN_ID_VAR_REF = re.compile(r"""^['"]?\$\{?HARD_ENG_E2E_RUN_ID\}?['"]?$""")
SAFE_PREREQ_USES = (
    "actions/checkout@",
    "actions/setup-",
    "jdx/mise-action@",
    "astral-sh/setup-uv@",
    "pnpm/action-setup@",
    "oven-sh/setup-bun@",
)


def _has_always(mapping: dict[object, object]) -> bool:
    cond = mapping.get("if")
    return isinstance(cond, str) and bool(ALWAYS_EXPR.match(cond))


def _is_continue_on_error(mapping: dict[object, object]) -> bool:
    val = mapping.get("continue-on-error")
    if val is None or val is False:
        return False
    return not (isinstance(val, str) and val.strip().lower() == "false")


def _update_if_depth(tokens: list[str], if_depth: int) -> int:
    for tok in tokens:
        if tok == "if":
            if_depth += 1
        elif tok == "fi" and if_depth > 0:
            if_depth -= 1
    return if_depth


def _cd_target(tokens: list[str]) -> str | None:
    from workflow_shell import skip_launcher_prefix

    args = skip_launcher_prefix(tokens)
    if not args or args[0] != "cd":
        return None
    pos = 1
    while pos < len(args) and args[pos].startswith("-"):
        if args[pos] == "--":
            pos += 1
            break
        pos += 1
    return args[pos] if pos < len(args) else None


def _apply_named_opt(
    opt: str, enable: bool, pipefail: bool, errexit: bool
) -> tuple[bool, bool]:
    if opt == "pipefail":
        return enable, errexit
    if opt == "errexit":
        return pipefail, enable
    return pipefail, errexit


def _update_shell_opts(
    tokens: list[str], pipefail: bool, errexit: bool
) -> tuple[bool, bool]:
    if not tokens or tokens[0] != "set":
        return pipefail, errexit
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if len(tok) > 1 and tok[0] in {"-", "+"}:
            enable = tok[0] == "-"
            if tok.endswith("o") and idx + 1 < len(tokens):
                pipefail, errexit = _apply_named_opt(
                    tokens[idx + 1], enable, pipefail, errexit
                )
                if "e" in tok[1:-1]:
                    errexit = enable
                idx += 2
                continue
            if "e" in tok[1:]:
                errexit = enable
        idx += 1
    return pipefail, errexit


def _run_id_value_in_tokens(tokens: list[str]) -> str | None:
    for tok in tokens:
        if tok.startswith("HARD_ENG_E2E_RUN_ID=") and len(tok) > len(
            "HARD_ENG_E2E_RUN_ID="
        ):
            return tok.split("=", 1)[1].strip()
    return None


def _run_id_flag_value(extra: list[str]) -> str | None:
    for idx, tok in enumerate(extra):
        if tok == "--run-id" and idx + 1 < len(extra) and extra[idx + 1].strip():
            return extra[idx + 1].strip()
        if tok.startswith("--run-id=") and len(tok) > len("--run-id="):
            return tok.split("=", 1)[1].strip()
    return None


def _update_run_id_state(
    tokens: list[str],
    assigned: str | None,
    exported: str | None,
    *,
    inherited_exported: bool = False,
) -> tuple[str | None, str | None]:
    from workflow_shell import ENV_ASSIGN, SHELL_KEYWORDS

    idx = len(tokens)
    for pos, tok in enumerate(tokens):
        if tok not in SHELL_KEYWORDS:
            idx = pos
            break
    rest = tokens[idx:]
    if not rest:
        return assigned, exported
    if rest[0] == "export":
        if val := _run_id_value_in_tokens(rest[1:]):
            return val, val
        if assigned and "HARD_ENG_E2E_RUN_ID" in rest[1:]:
            return assigned, assigned
    elif all(ENV_ASSIGN.match(tok) for tok in rest) and (
        val := _run_id_value_in_tokens(rest)
    ):
        if inherited_exported or exported is not None:
            return val, val
        return val, exported
    return assigned, exported


def _brace_delta(line: str) -> int:
    cleaned = SHELL_VAR_BRACE.sub("", line)
    return cleaned.count("{") - cleaned.count("}")


def _top_level_shell_lines(run: str) -> list[str]:
    out: list[str] = []
    fn_depth = 0
    for logical in shell_lines(run):
        if fn_depth > 0:
            fn_depth = max(0, fn_depth + _brace_delta(logical))
            continue
        if FUNC_DEF_START.match(logical):
            fn_depth = max(0, _brace_delta(logical))
            continue
        out.append(logical)
    return out


def _script_cleanup_calls(
    run: str,
    wd: str = "",
    *,
    default_pipefail: bool = False,
    inherited_exported: bool = False,
) -> list[tuple[list[str], list[str], str | None]]:
    if "e2e-cleanup" not in run:
        return []
    from workflow_shell import PIPE_OPS, split_shell_segments

    lines = _top_level_shell_lines(run)
    calls: list[tuple[list[str], list[str], str | None]] = []
    if_depth = 0
    pipefail = default_pipefail
    errexit = True
    cur_wd = wd
    assigned: str | None = None
    exported: str | None = None
    for line_idx, logical in enumerate(lines):
        segs = split_shell_segments(logical)
        for idx, seg in enumerate(segs):
            if_depth = _update_if_depth(seg.tokens, if_depth)
            if if_depth > 0:
                continue
            if (target := _cd_target(seg.tokens)) is not None and seg.op != "||":
                cur_wd = join_wd(cur_wd, target)
                continue
            if seg.op in {"&&", "||"}:
                continue
            pipefail, errexit = _update_shell_opts(seg.tokens, pipefail, errexit)
            assigned, exported = _update_run_id_state(
                seg.tokens, assigned, exported, inherited_exported=inherited_exported
            )
            nxt_op = segs[idx + 1].op if idx + 1 < len(segs) else ""
            if nxt_op == "||" or (nxt_op in PIPE_OPS and not pipefail):
                continue
            has_later = any(
                s.op not in PIPE_OPS for s in segs[idx + 1 :]
            ) or line_idx + 1 < len(lines)
            if not errexit and has_later:
                continue
            if (extra := segment_cleanup_args(seg.tokens, cur_wd)) is not None:
                calls.append((seg.tokens, extra, exported))
    return calls


def _step_runs_cleanup(
    step: dict[object, object], job_wd: str, job_shell: str, pkgs: PkgInfo
) -> bool:
    run = step.get("run")
    if not isinstance(run, str):
        return False
    wd = step_working_dir(step, job_wd)
    shell = step_shell(step, job_shell)
    return bool(
        _script_cleanup_calls(run, wd, default_pipefail=(shell == "bash"))
    ) and not run_has_tests(run, wd, pkgs)


def _is_downstream_cleanup_only(
    job: dict[object, object],
    steps: list[dict[object, object]],
    job_wd: str,
    job_shell: str,
    pkgs: PkgInfo,
) -> bool:
    if not (bool(job.get("needs")) and _has_always(job)):
        return False
    first_cleanup = -1
    for idx, step in enumerate(steps):
        if step_runs_tests(step, job_wd, pkgs):
            return False
        if first_cleanup < 0 and _step_runs_cleanup(step, job_wd, job_shell, pkgs):
            first_cleanup = idx
    return first_cleanup >= 0


def _step_cleanup_run_ids(
    step: dict[object, object],
    job_wd: str,
    job_shell: str,
    inherited_env: dict[str, str],
) -> list[str | None]:
    run = step.get("run")
    if not isinstance(run, str):
        return []
    wd = step_working_dir(step, job_wd)
    shell = step_shell(step, job_shell)
    step_env = str_env(step.get("env"))
    env_fallback = (
        step_env.get("HARD_ENG_E2E_RUN_ID", "").strip()
        or inherited_env.get("HARD_ENG_E2E_RUN_ID", "").strip()
        or None
    )
    calls = _script_cleanup_calls(
        run,
        wd,
        default_pipefail=(shell == "bash"),
        inherited_exported=bool(env_fallback),
    )
    if not calls:
        return []
    resolved: list[str | None] = []
    for tokens, extra, exported_before in calls:
        explicit = _run_id_flag_value(extra) or _run_id_value_in_tokens(tokens)
        if explicit is not None and not RUN_ID_VAR_REF.match(explicit):
            resolved.append(explicit)
        else:
            resolved.append(exported_before or env_fallback)
    return resolved


def _cmd_test_run_ids(
    cmd: str, wd: str, pkgs: PkgInfo, *, inherited_exported: bool = False
) -> list[str]:
    from workflow_shell import split_shell_segments

    assigned: str | None = None
    exported: str | None = None
    test_ids: list[str] = []
    any_ids: list[str] = []
    saw_test = False
    for logical in shell_lines(cmd):
        for seg in split_shell_segments(logical):
            seg_val = _run_id_value_in_tokens(seg.tokens)
            assigned, exported = _update_run_id_state(
                seg.tokens, assigned, exported, inherited_exported=inherited_exported
            )
            if seg_val:
                any_ids.append(seg_val)
            if segment_is_test_cmd(seg.tokens, wd, pkgs):
                saw_test = True
                if eff := seg_val or exported:
                    test_ids.append(eff)
    return test_ids if saw_test else any_ids


def _step_assigned_run_ids(
    step: dict[object, object],
    job_wd: str,
    pkgs: PkgInfo,
    *,
    inherited_exported: bool = False,
) -> list[str]:
    step_val = str_env(step.get("env")).get("HARD_ENG_E2E_RUN_ID", "").strip()
    is_exported = inherited_exported or bool(step_val)
    run = step.get("run")
    if isinstance(run, str):
        step_wd = step_working_dir(step, job_wd)
        cmds = direct_pkg_cmds(run, step_wd, pkgs[0])
        pkg_found: list[str] = []
        for cmd, cmd_wd in cmds[1:]:
            if "HARD_ENG_E2E_RUN_ID=" in cmd and run_has_tests(cmd, cmd_wd, pkgs):
                pkg_found.extend(
                    _cmd_test_run_ids(cmd, cmd_wd, pkgs, inherited_exported=is_exported)
                )
        if pkg_found:
            return pkg_found
        if "HARD_ENG_E2E_RUN_ID=" in cmds[0][0] and (
            outer := _cmd_test_run_ids(
                cmds[0][0], cmds[0][1], pkgs, inherited_exported=is_exported
            )
        ):
            return outer
    return [step_val] if step_val else []


def _job_run_id_requirement(
    job: dict[object, object],
    workflow_env: object,
    workflow_wd: str,
    workflow_shell: str,
    pkgs: PkgInfo,
) -> tuple[bool, str | None]:
    strategy = job.get("strategy")
    if isinstance(strategy, dict) and "matrix" in strategy:
        return True, None
    job_wd = defaults_working_dir(job) or workflow_wd
    job_shell = defaults_shell(job) or workflow_shell
    inherited = (
        str_env(job.get("env")).get("HARD_ENG_E2E_RUN_ID", "").strip()
        or str_env(workflow_env).get("HARD_ENG_E2E_RUN_ID", "").strip()
    )
    steps = job_steps(job)
    test_steps = [s for s in steps if step_runs_tests(s, job_wd, pkgs)]
    target_steps = test_steps or [
        s for s in steps if not _step_runs_cleanup(s, job_wd, job_shell, pkgs)
    ]
    values: list[str] = []
    for step in target_steps:
        step_ids = _step_assigned_run_ids(
            step, job_wd, pkgs, inherited_exported=bool(inherited)
        )
        if step_ids:
            values.extend(step_ids)
        elif inherited and isinstance(step.get("run"), str):
            values.append(inherited)
    if not values and inherited:
        values.append(inherited)
    unique = set(values)
    if len(unique) == 1:
        return True, next(iter(unique))
    return bool(unique), None


def _cleanup_matches_run_id(
    ids: list[str | None], *, require_run_id: bool, expected_run_id: str | None
) -> bool:
    if expected_run_id is not None:
        return any(val == expected_run_id for val in ids)
    if require_run_id:
        return any(bool(val) for val in ids)
    return True


def _last_test_step_index(
    steps: list[dict[object, object]], job_wd: str, job_shell: str, pkgs: PkgInfo
) -> int:
    last = -1
    for idx, step in enumerate(steps):
        if step_runs_tests(step, job_wd, pkgs):
            last = idx
    if last >= 0:
        return last
    for idx, step in enumerate(steps):
        if isinstance(step.get("run"), str) and not _step_runs_cleanup(
            step, job_wd, job_shell, pkgs
        ):
            last = idx
    return last


def _step_may_fail_before_cleanup(step: dict[object, object]) -> bool:
    if isinstance(step.get("run"), str):
        return True
    uses = step.get("uses")
    if isinstance(uses, str):
        return not uses.startswith(SAFE_PREREQ_USES)
    return False


def _job_has_cleanup(
    job: dict[object, object],
    workflow_env: object,
    workflow_wd: str,
    workflow_shell: str,
    pkgs: PkgInfo,
    *,
    require_step_always: bool = True,
    require_run_id: bool = False,
    expected_run_id: str | None = None,
) -> bool:
    if _is_continue_on_error(job):
        return False
    job_wd = defaults_working_dir(job) or workflow_wd
    job_shell = defaults_shell(job) or workflow_shell
    steps = job_steps(job)
    last_test = (
        _last_test_step_index(steps, job_wd, job_shell, pkgs)
        if require_step_always
        else -1
    )
    inherited_env = {**str_env(workflow_env), **str_env(job.get("env"))}
    for idx, step in enumerate(steps):
        if (
            idx <= last_test
            or _is_continue_on_error(step)
            or not _step_runs_cleanup(step, job_wd, job_shell, pkgs)
        ):
            continue
        needs_always = require_step_always or any(
            _step_may_fail_before_cleanup(prev) for prev in steps[:idx]
        )
        cond_ok = (
            _has_always(step)
            if needs_always
            else ("if" not in step or _has_always(step))
        )
        if not cond_ok:
            continue
        ids = _step_cleanup_run_ids(step, job_wd, job_shell, inherited_env)
        if _cleanup_matches_run_id(
            ids, require_run_id=require_run_id, expected_run_id=expected_run_id
        ):
            return True
    return False


def _downstream_cleanup(
    jobs: dict[object, object],
    job_name: object,
    workflow_env: object,
    workflow_wd: str,
    workflow_shell: str,
    pkgs: PkgInfo,
    *,
    require_run_id: bool,
    expected_run_id: str | None,
) -> bool:
    for other in jobs.values():
        if not isinstance(other, dict):
            continue
        needs = other.get("needs")
        depends = needs == job_name or (isinstance(needs, list) and job_name in needs)
        if (
            depends
            and _has_always(other)
            and _job_has_cleanup(
                other,
                workflow_env,
                workflow_wd,
                workflow_shell,
                pkgs,
                require_step_always=False,
                require_run_id=require_run_id,
                expected_run_id=expected_run_id,
            )
        ):
            return True
    return False


def _workflow_job_hits(
    name: str,
    jobs: dict[object, object],
    workflow_env: object,
    workflow_wd: str,
    workflow_shell: str,
    texts: dict[str, str],
    pkgs: PkgInfo,
) -> tuple[list[str], bool, bool, set[str]]:
    hosted: list[tuple[object, dict[object, object]]] = []
    for job_name, job in jobs.items():
        if isinstance(job, dict) and job_is_hosted_e2e(
            str(job_name),
            job,
            workflow_env,
            workflow_wd,
            workflow_shell,
            texts,
            pkgs,
            _step_runs_cleanup,
            _is_downstream_cleanup_only,
        ):
            hosted.append((job_name, job))
    if not hosted:
        return [], False, False, set()
    found: list[str] = []
    hosted_all = False
    hosted_dirs: set[str] = set()
    for job_name, job in hosted:
        need_id, expected_id = _job_run_id_requirement(
            job, workflow_env, workflow_wd, workflow_shell, pkgs
        )
        ok = _job_has_cleanup(
            job,
            workflow_env,
            workflow_wd,
            workflow_shell,
            pkgs,
            require_step_always=True,
            expected_run_id=expected_id,
        ) or _downstream_cleanup(
            jobs,
            job_name,
            workflow_env,
            workflow_wd,
            workflow_shell,
            pkgs,
            require_run_id=need_id,
            expected_run_id=expected_id,
        )
        if not ok:
            found.append(
                f"{name} job {job_name}: hosted E2E job must run `python3 .hooks/hard-eng.py e2e-cleanup` with `if: always()` after the tests"
            )
        all_flag, job_dirs = job_hosted_scope(
            job, workflow_env, workflow_wd, texts, pkgs
        )
        hosted_all = hosted_all or all_flag
        hosted_dirs |= job_dirs
    return found, True, hosted_all, hosted_dirs


def _workflow_jobs_entry(
    name: str, text: str, all_pkg_keys: set[str]
) -> tuple[str, dict[object, object], object, str, str] | None:
    if not (
        name.startswith(".github/workflows/")
        and name.endswith((".yml", ".yaml"))
        and (E2E_WF_PREFILTER.search(text) or any(key in text for key in all_pkg_keys))
    ):
        return None
    import yaml

    try:
        wf = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    jobs = wf.get("jobs") if isinstance(wf, dict) else None
    if not isinstance(jobs, dict):
        return None
    return name, jobs, wf.get("env"), defaults_working_dir(wf), defaults_shell(wf)


def workflow_cleanup_hits(
    texts: dict[str, str],
) -> tuple[list[str], bool, bool, set[str]]:
    """Inspect GitHub Actions workflows for hosted E2E cleanup and scope."""
    pkgs = package_scripts_and_e2e(texts)
    all_pkg_keys: set[str] = set()
    for keys in pkgs[1].values():
        all_pkg_keys |= keys
    found: list[str] = []
    has_hosted, hosted_all = False, False
    hosted_dirs: set[str] = set()
    for name, text in sorted(texts.items()):
        if (entry := _workflow_jobs_entry(name, text, all_pkg_keys)) is None:
            continue
        hits, has_h, all_h, dirs = _workflow_job_hits(
            entry[0], entry[1], entry[2], entry[3], entry[4], texts, pkgs
        )
        found.extend(hits)
        has_hosted, hosted_all = has_hosted or has_h, hosted_all or all_h
        hosted_dirs |= dirs
    return found, has_hosted, hosted_all, hosted_dirs
