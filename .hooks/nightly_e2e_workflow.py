"""Nightly staging E2E GitHub Actions workflow template rendering and validation."""

from __future__ import annotations

import calendar
import json
import math
import os
import re
import shlex
import sys
import urllib.parse as urlparse
from argparse import Namespace
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from nightly_e2e import ConfirmResult, CorsProbeSpec, Finding, NightlyConfig

CHECKOUT_ACTION = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1"
CORS_REPORT_PATH = ".hard-eng/nightly-cors-findings.json"
SUITE_REPORT_PATH = ".hard-eng/nightly-suite-findings.json"
CRON_BOUNDS = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
MONTH_NAMES = {m.upper(): i for i, m in enumerate(calendar.month_abbr) if m}
WEEKDAY_NAMES = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}
CRON_NAMES: tuple[dict[str, int], ...] = ({}, {}, {}, MONTH_NAMES, WEEKDAY_NAMES)

PINNED_CHECKOUT_RE = re.compile(r"actions/checkout@[0-9a-f]{40}")
NIGHTLY_ENTRY_RE = re.compile(
    r"\b(?:\.hooks/)?hard-eng\.py\s+nightly-e2e\s+(file-issues|cors-check)\b"
)
FORGE_TOKEN_RE = re.compile(
    r"""\b(?:github|secrets)\s*(?:\.\s*(?:token|github_token)\b|\[\s*['"](?:token|github_token)['"]\s*\])""",
    re.IGNORECASE,
)
LINE_CONT_RE = re.compile(r"\\\n\s*")
CORS_CMD = f"python3 .hooks/hard-eng.py nightly-e2e cors-check --out {CORS_REPORT_PATH}"
CLEANUP_CMD = "python3 .hooks/hard-eng.py e2e-cleanup"
FILE_ISSUES_IF = "always() && steps.validate.outcome == 'success'"
FILE_ISSUES_STEP_RE = re.compile(
    r"(?m)^\s*python3\s+\.hooks/hard-eng\.py\s+nightly-e2e\s+file-issues(?:\s|$)"
)
SCRUB_PIPE = (
    'python3 -c \'import sys; sys.path.insert(0, ".hooks"); '
    "from nightly_e2e import scrub_text; "
    'sys.stdout.write(scrub_text(sys.stdin.buffer.read().decode("utf-8", errors="replace")))\''
)
CLEANUP_RUN = (
    '          if [ "$NIGHTLY_VALIDATION_OUTCOME" != success ]; then exit 0; fi\n'
    "          set -o pipefail\n"
    f"          {CLEANUP_CMD} |& {SCRUB_PIPE}\n"
)

WORKFLOW_TEMPLATE = (
    "name: Nightly Staging E2E\n\non:\n  schedule:\n    - cron: {schedule}\n\npermissions: {{}}\n\n"
    "concurrency:\n  group: nightly-e2e-${{{{ github.ref }}}}\n  cancel-in-progress: false\n\n"
    "jobs:\n  nightly-e2e:\n    name: nightly-e2e\n    runs-on: ubuntu-latest\n    timeout-minutes: 35\n"
    "    permissions:\n      contents: read\n      issues: write  # file deduplicated nightly-e2e issues\n"
    '{env_block}    env:\n      HARD_ENG_E2E_RUN_ID: "nightly-${{{{ github.run_id }}}}"\n      E2E_BASE_URL: {url}\n'
    "    steps:\n      - uses: {checkout}\n        timeout-minutes: 4\n        with:\n          persist-credentials: false\n"
    "      - name: Validate nightly_e2e workflow matches config\n        id: validate\n        timeout-minutes: 2\n"
    "        run: python3 .hooks/hard-eng.py nightly-e2e validate-workflow\n{cors_step}{cmd_step}"
    f"      - name: File deduplicated nightly E2E issues\n        if: {FILE_ISSUES_IF}\n        timeout-minutes: 3\n"
    "        env:\n          GH_TOKEN: ${{{{ github.token }}}}\n        run: |\n          files=()\n"
    f'          for f in {CORS_REPORT_PATH} {SUITE_REPORT_PATH}; do\n            if [ -f "$f" ]; then files+=("$f"); fi\n'
    '          done\n          if [ "${{#files[@]}}" -gt 0 ]; then\n'
    '            python3 .hooks/hard-eng.py nightly-e2e file-issues --findings "${{files[@]}}"\n          fi\n'
    "{fail_step}      - name: Verify no tagged E2E leftovers remain\n        if: always()\n"
    "        env:\n          NIGHTLY_VALIDATION_OUTCOME: ${{{{ steps.validate.outcome }}}}\n"
    "        timeout-minutes: 2\n        run: |\n{cleanup_run}"
)


def _scrubbed_run(cmd: str, note: str = "") -> str:
    head = f"          # {note}\n" if note else ""
    body = "\n".join(
        f"          {ln}" if ln else "" for ln in f'{cmd} >"$log" 2>&1'.split("\n")
    )
    return (
        f"{head}          mkdir -p .hard-eng\n          log=$(mktemp)\n          trap 'rm -f \"$log\"' EXIT\n"
        f'          set +e\n{body}\n          rc=$?\n          {SCRUB_PIPE} <"$log"\n          exit "$rc"\n'
    )


def render_nightly_workflow(config: NightlyConfig) -> str:
    """Render an actionlint/zizmor-clean opt-in nightly staging E2E GitHub Actions workflow."""
    has_cors, cmd = bool(config["cors_error_endpoints"]), shlex.join(config["command"])
    if not has_cors and not cmd:
        raise ValueError(
            "nightly_e2e requires at least one of command or cors_error_endpoints to render a workflow"
        )
    env = (
        f"    environment: {json.dumps(config['environment'])}\n"
        if config["environment"]
        else ""
    )
    cors_note = "HE-SEND-LIMIT: configure only non-metered error routes (401/403/404) or sandbox/capped staging endpoints; check metered or mutating endpoints offline via --responses."
    cors = (
        "      - name: Check CORS headers on 4xx/429/5xx error responses\n        id: cors\n"
        f"        timeout-minutes: 5\n        run: |\n          # {cors_note}\n          {CORS_CMD}\n"
        "        continue-on-error: true\n"
        if has_cors
        else ""
    )
    note = "HE-SEND-LIMIT: command must provision prerequisites and use sandbox/capture or isolated staging provider accounts."
    run = (
        "      - name: Run deterministic nightly E2E suite\n        id: suite\n        timeout-minutes: 16\n"
        f"        env:\n          HARD_ENG_NIGHTLY_FINDINGS: {SUITE_REPORT_PATH}\n        run: |\n"
        f"{_scrubbed_run(cmd, note)}        continue-on-error: true\n"
        if cmd
        else ""
    )
    outcomes = [
        *(["steps.cors.outcome == 'failure'"] if has_cors else []),
        *(["steps.suite.outcome == 'failure'"] if cmd else []),
    ]
    fail = f"      - name: Fail job when nightly checks failed\n        if: {' || '.join(outcomes)}\n        run: exit 1\n"
    return WORKFLOW_TEMPLATE.format(
        schedule=json.dumps(config["schedule"]),
        url=json.dumps(config["url"]),
        checkout=CHECKOUT_ACTION,
        env_block=env,
        cors_step=cors,
        cmd_step=run,
        cleanup_run=CLEANUP_RUN,
        fail_step=fail,
    )


def _strip_shell_line(raw: str, quote: str) -> tuple[str, str]:
    buf: list[str] = []
    esc = False
    for i, ch in enumerate(raw):
        if esc:
            buf.append(ch)
            esc = False
        elif ch == "\\" and quote != "'":
            buf.append(ch)
            esc = True
        elif quote:
            buf.append(ch)
            if ch == quote:
                quote = ""
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == "#" and (i == 0 or raw[i - 1].isspace()):
            break
        else:
            buf.append(ch)
    line = "".join(buf)
    return (line if quote else line.rstrip()), quote


def _active_shell(run: str) -> str:
    lines: list[str] = []
    quote = ""
    for raw in run.splitlines():
        if not quote and (not raw.strip() or raw.lstrip().startswith("#")):
            continue
        cleaned, quote = _strip_shell_line(raw, quote)
        if quote or cleaned.strip():
            lines.append(cleaned)
    return "\n".join(lines)


def _forbids_soft_fail(step: object) -> bool:
    return isinstance(step, dict) and (
        "continue-on-error" not in step or step["continue-on-error"] is False
    )


def _step_run_matches(step: object, expected: Mapping[object, object]) -> bool:
    return (
        isinstance(step, dict)
        and isinstance(run := step.get("run"), str)
        and isinstance(exp_run := expected.get("run"), str)
        and _active_shell(run) == _active_shell(exp_run)
    )


def _is_pos_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _check_schedule(wf: str, parsed: dict[object, object], want_cron: str) -> list[str]:
    triggers = parsed.get("on", parsed.get(True))
    if not isinstance(triggers, dict) or set(triggers) != {"schedule"}:
        return [f"{wf}: `on` must declare only `schedule` (no push or manual triggers)"]
    sched = triggers.get("schedule")
    if (
        not isinstance(sched, list)
        or len(sched) != 1
        or not isinstance(sched[0], dict)
        or set(sched[0]) != {"cron"}
        or str(sched[0].get("cron") or "").strip() != want_cron
    ):
        return [
            f"{wf}: `on.schedule` must contain only the configured schedule `{want_cron}`"
        ]
    return []


def _scope_issues(wf: str, scope: str, obj: Mapping[object, object]) -> list[str]:
    defs = obj.get("defaults")
    run = defs.get("run") if isinstance(defs, dict) else None
    options = run if isinstance(run, dict) else {}
    wd = options.get("working-directory")
    issues = [
        f"{wf}: {scope} {message}"
        for bad, message in (
            (
                wd is not None and str(wd).strip() not in ("", ".", "./"),
                "working-directory must stay at checkout root",
            ),
            (options.get("shell", "bash") != "bash", "shell must be bash"),
            (
                _exports_forge_token(obj),
                "GitHub token must stay in the file-issues step",
            ),
        )
        if bad
    ]
    return issues


def _exports_forge_token(obj: Mapping[object, object]) -> bool:
    env = obj.get("env")
    return isinstance(env, dict) and any(
        str(key).upper() in {"GH_TOKEN", "GITHUB_TOKEN"}
        or FORGE_TOKEN_RE.search(str(value))
        for key, value in env.items()
    )


def _timeout_budget_issues(wf: str, job_to: object, steps: list[object]) -> list[str]:
    if not _is_pos_int(job_to):
        return [f"{wf}: nightly-e2e job must set positive integer timeout-minutes"]
    total = 0
    for s in steps:
        if not isinstance(s, dict):
            continue
        r = s.get("run")
        if isinstance(r, str) and _active_shell(r).strip() == "exit 1":
            continue
        if not _is_pos_int(st := s.get("timeout-minutes")):
            return [f"{wf}: workflow step missing integer timeout-minutes"]
        total += cast(int, st)
    if total + 2 > cast(int, job_to):
        return [
            f"{wf}: sum of step timeouts ({total}m + 2m margin) exceeds job timeout ({job_to}m)"
        ]
    return []


def _expected_step_map(config: NightlyConfig) -> dict[str, dict[object, object]]:
    import yaml

    parsed = cast(dict[object, object], yaml.safe_load(render_nightly_workflow(config)))
    jobs = cast(dict[object, dict[object, object]], parsed["jobs"])
    steps = cast(list[dict[object, object]], jobs["nightly-e2e"]["steps"])
    out: dict[str, dict[object, object]] = {}
    for s in steps:
        if (sid := s.get("id")) in ("validate", "cors", "suite"):
            out[str(sid)] = s
        elif isinstance(r := s.get("run"), str):
            key = (
                "file"
                if "file-issues" in r
                else (
                    "cleanup"
                    if CLEANUP_CMD in r
                    else ("fail" if r.strip() == "exit 1" else "")
                )
            )
            if key:
                out[key] = s
    return out


def _checkout_step_ok(steps: list[object], idxs: list[int]) -> bool:
    if len(idxs) != 1 or not isinstance(step := steps[idxs[0]], dict):
        return False
    if "if" in step or not _forbids_soft_fail(step):
        return False
    opts = step.get("with")
    return (
        isinstance(opts, dict)
        and opts.get("persist-credentials") is False
        and set(opts) <= {"persist-credentials", "fetch-depth", "submodules"}
        and not _exports_forge_token(step)
    )


def _single_step_ok(
    steps: list[object],
    idxs: list[int],
    expected: Mapping[object, object],
    *,
    soft_fail: bool,
    want_if: str | None = None,
    want_env: Mapping[object, object] | None = None,
) -> bool:
    if len(idxs) != 1 or not isinstance(step := steps[idxs[0]], dict):
        return False
    if not _step_run_matches(step, expected):
        return False
    wd = step.get("working-directory")
    if wd is not None and str(wd).strip() not in ("", ".", "./"):
        return False
    soft_ok = (
        (step.get("continue-on-error") is True)
        if soft_fail
        else _forbids_soft_fail(step)
    )
    if_ok = (
        ("if" not in step)
        if want_if is None
        else (str(step.get("if") or "").strip() == want_if)
    )
    env_ok = want_env is None or (
        isinstance(actual := (step.get("env") or {}), dict) and actual == want_env
    )
    return soft_ok and if_ok and env_ok


def _extra_step_issues(
    wf: str, steps: list[object], roles: Mapping[str, list[int]]
) -> list[str]:
    assigned = {idx for indexes in roles.values() for idx in indexes}
    if len(assigned) != len(steps):
        return [
            f"{wf}: unexpected step outside the generated scrubbed steps may expose a raw report"
        ]
    if any(
        isinstance(step, dict) and step.get("shell", "bash") != "bash" for step in steps
    ):
        return [f"{wf}: nightly step shell must be bash"]
    return []


def _order_issue(wf: str, roles: Mapping[str, list[int]]) -> list[str]:
    req = ("checkout", "validate", "file", "cleanup", "fail")
    prods = [*roles["cors"], *roles["suite"]]
    if any(not roles[k] for k in req) or not prods:
        return []
    co, val, fi, cl, fl = (roles[k][0] for k in req)
    if co < val < min(prods) and max(prods) < fi < fl < cl:
        return []
    return [
        f"{wf}: nightly-e2e steps are out of order; required order is checkout -> validate -> producers -> file-issues -> fail -> e2e-cleanup"
    ]


def _step_roles(steps: list[object]) -> dict[str, list[int]]:
    roles: dict[str, list[int]] = {
        k: []
        for k in ("checkout", "validate", "cors", "suite", "file", "cleanup", "fail")
    }
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            continue
        if PINNED_CHECKOUT_RE.fullmatch(str(s.get("uses") or "")):
            roles["checkout"].append(i)
        if (sid := s.get("id")) in ("validate", "cors", "suite"):
            roles[str(sid)].append(i)
        if isinstance(r := s.get("run"), str):
            sh = _active_shell(r)
            if FILE_ISSUES_STEP_RE.search(sh):
                roles["file"].append(i)
            if CLEANUP_CMD in sh:
                roles["cleanup"].append(i)
            if sh.strip() == "exit 1":
                roles["fail"].append(i)
    return roles


def _producer_contract_issues(
    wf: str,
    steps: list[object],
    roles: Mapping[str, list[int]],
    exp: Mapping[str, dict[object, object]],
    config: NightlyConfig,
) -> list[str]:
    from nightly_e2e import CORS_PROBE_TIMEOUT

    issues: list[str] = []
    rerun = "rerun nightly-e2e render-workflow --write"
    if "cors" in exp:
        if not _single_step_ok(
            steps, roles["cors"], exp["cors"], soft_fail=True, want_env={}
        ):
            issues.append(
                f"{wf}: CORS step mismatch with configured cors_error_endpoints or --out {CORS_REPORT_PATH}; {rerun}"
            )
        else:
            n = len(config["cors_error_endpoints"])
            need = math.ceil((n * 2 * CORS_PROBE_TIMEOUT + 60) / 60)
            ct = cast(dict[object, object], steps[roles["cors"][0]]).get(
                "timeout-minutes"
            )
            if not _is_pos_int(ct) or cast(int, ct) < need:
                issues.append(
                    f"{wf}: CORS step timeout-minutes ({ct!r}) below minimum {need}m for {n} probe(s)"
                )
    elif roles["cors"]:
        issues.append(
            f"{wf}: CORS step must be removed when cors_error_endpoints is empty; {rerun}"
        )
    if "suite" in exp:
        senv = cast(Mapping[object, object], exp["suite"]["env"])
        if not _single_step_ok(
            steps, roles["suite"], exp["suite"], soft_fail=True, want_env=senv
        ):
            issues.append(
                f"{wf}: suite step must run configured command with scrubbed output and HARD_ENG_NIGHTLY_FINDINGS={SUITE_REPORT_PATH}; {rerun}"
            )
    elif roles["suite"]:
        issues.append(
            f"{wf}: suite step must be removed when nightly_e2e.command is empty; {rerun}"
        )
    return issues


def _step_contract_issues(
    wf: str, job: dict[object, object], steps: list[object], config: NightlyConfig
) -> list[str]:
    exp, roles = _expected_step_map(config), _step_roles(steps)
    issues = (
        []
        if _checkout_step_ok(steps, roles["checkout"])
        else [
            f"{wf}: nightly-e2e job requires one strict SHA-pinned actions/checkout step with persist-credentials: false"
        ]
    )
    fenv = cast(Mapping[object, object], exp["file"]["env"])
    checks: tuple[tuple[str, str | None, Mapping[object, object], str], ...] = (
        (
            "validate",
            None,
            {},
            "missing strict `validate` step; rerun nightly-e2e render-workflow --write",
        ),
        (
            "file",
            FILE_ISSUES_IF,
            fenv,
            "missing active failure-path `hard-eng.py nightly-e2e file-issues` step",
        ),
        (
            "cleanup",
            "always()",
            cast(Mapping[object, object], exp["cleanup"]["env"]),
            "missing active failure-path scrubbed `hard-eng.py e2e-cleanup` step",
        ),
        (
            "fail",
            str(exp["fail"]["if"]),
            {},
            "missing strict failure step checking configured producer outcomes",
        ),
    )
    issues.extend(
        f"{wf}: nightly-e2e job {msg}"
        for k, wif, wenv, msg in checks
        if not _single_step_ok(
            steps, roles[k], exp[k], soft_fail=False, want_if=wif, want_env=wenv
        )
    )
    return [
        *issues,
        *_producer_contract_issues(wf, steps, roles, exp, config),
        *_extra_step_issues(wf, steps, roles),
        *_order_issue(wf, roles),
        *_timeout_budget_issues(wf, job.get("timeout-minutes"), steps),
    ]


def _job_contract_issues(
    wf: str, job: dict[object, object], config: NightlyConfig
) -> list[str]:
    env = job.get("env") if isinstance(job.get("env"), dict) else {}
    rules = (
        ("if" in job, "must not set `if`"),
        (
            "strategy" in job,
            "must not declare `strategy` (matrix fan-out races HE-SEND-LIMIT)",
        ),
        (not _forbids_soft_fail(job), "must not set `continue-on-error`"),
        (
            job.get("permissions") != {"contents": "read", "issues": "write"},
            "must declare exact permissions contents: read and issues: write",
        ),
        (
            str(env.get("E2E_BASE_URL") or "").rstrip("/") != config["url"],
            f"env.E2E_BASE_URL must match configured url ({config['url']})",
        ),
        (
            str(env.get("HARD_ENG_E2E_RUN_ID") or "") != "nightly-${{ github.run_id }}",
            "env.HARD_ENG_E2E_RUN_ID must equal `nightly-${{ github.run_id }}`",
        ),
        (
            str(job.get("environment") or "") != config["environment"],
            f"environment must match configured environment ({config['environment']!r})",
        ),
    )
    issues = [f"{wf}: nightly-e2e job {msg}" for bad, msg in rules if bad]
    steps = raw if isinstance(raw := job.get("steps"), list) else []
    return [
        *issues,
        *_scope_issues(wf, "nightly-e2e job", job),
        *_step_contract_issues(wf, job, steps, config),
    ]


def _jobs_contract_issues(wf: str, jobs: object, config: NightlyConfig) -> list[str]:
    if not isinstance(jobs, dict) or not jobs:
        return [f"{wf}: workflow has no jobs"]
    target = jobs.get("nightly-e2e")
    if not isinstance(target, dict):
        return [f"{wf}: workflow must define a `nightly-e2e` job"]
    issues = _job_contract_issues(wf, target, config)
    if extra := sorted(str(name) for name in jobs if name != "nightly-e2e"):
        issues.append(
            f"{wf}: workflow must define only the `nightly-e2e` job (unexpected: {', '.join(extra)})"
        )
    return issues


def canonical_workflow_path(wf: str) -> str:
    """Normalize relative workflow path spellings such as `./.github/workflows/a.yml`."""
    return Path(wf).as_posix()


def _running_workflow_from_env() -> str | None:
    before_at = os.environ.get("GITHUB_WORKFLOW_REF", "").strip().split("@", 1)[0]
    idx = before_at.find(".github/workflows/")
    return canonical_workflow_path(before_at[idx:]) if idx >= 0 else None


def _running_nightly_workflow(root: Path, cfg: NightlyConfig | None) -> str | None:
    if os.environ.get("GITHUB_EVENT_NAME") != "schedule":
        return None
    path = _running_workflow_from_env()
    if not path or not valid_workflow_path(path):
        return None
    if cfg and path == cfg["workflow"]:
        return path
    file = root / path
    return (
        path
        if file.is_file()
        and _is_nightly_workflow_text(
            file.read_text(encoding="utf-8", errors="replace")
        )
        else None
    )


def _step_is_nightly_entry(step: object) -> bool:
    if not isinstance(step, dict) or not isinstance(run := step.get("run"), str):
        return False
    flat = " ".join(LINE_CONT_RE.sub(" ", _active_shell(run)).split())
    return any(
        m.group(1) == "file-issues"
        or ("--responses" not in flat and "--url" not in flat)
        for m in NIGHTLY_ENTRY_RE.finditer(flat)
    )


def _is_nightly_workflow_text(text: str) -> bool:
    if "schedule" not in text or "hard-eng.py" not in text or "nightly-e2e" not in text:
        return False
    import yaml

    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(parsed, dict) or not isinstance(jobs := parsed.get("jobs"), dict):
        return False
    tr = parsed.get("on", parsed.get(True))
    if not (tr == "schedule" or (isinstance(tr, (list, dict)) and "schedule" in tr)):
        return False
    return any(
        _step_is_nightly_entry(step)
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(steps := job.get("steps"), list)
        for step in steps
    )


def _other_nightly_workflows(root: Path, configured_wf: str) -> list[str]:
    wdir = root / ".github/workflows"
    if not wdir.is_dir():
        return []
    return [
        rel
        for path in sorted(wdir.iterdir())
        if (rel := f".github/workflows/{path.name}") != configured_wf
        and path.suffix in (".yml", ".yaml")
        and path.is_file()
        and _is_nightly_workflow_text(
            path.read_text(encoding="utf-8", errors="replace")
        )
    ]


def _missing_workflow(wf: str) -> str:
    return f"{wf}: missing; run nightly-e2e render-workflow --write"


def validate_nightly_workflow(
    root: Path,
    config: NightlyConfig,
    text: str | None = None,
    *,
    running_workflow: str | None = None,
) -> list[str]:
    """Validate the nightly E2E workflow schedule, config parity, permissions, timeouts, filing, and cleanup."""
    import yaml

    wf = canonical_workflow_path(config["workflow"])
    if running_workflow and (actual := canonical_workflow_path(running_workflow)) != wf:
        return [
            f"{actual}: obsolete workflow does not match configured nightly_e2e.workflow ({wf}); delete {actual}"
        ]
    if not config["command"] and not config["cors_error_endpoints"]:
        return [
            f"{wf}: nightly_e2e requires at least one of command or cors_error_endpoints"
        ]
    extras: list[str] = []
    if text is None:
        extras = [
            f"{o}: obsolete nightly workflow found alongside {wf}; delete {o}"
            for o in _other_nightly_workflows(root, wf)
        ]
        if not (wf_path := root / wf).is_file():
            return [*extras, _missing_workflow(wf)]
        text = wf_path.read_text(encoding="utf-8")
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as err:
        return [*extras, f"{wf}: invalid YAML: {err}"]
    if not isinstance(parsed, dict):
        return [*extras, f"{wf}: workflow must be a YAML mapping"]
    issues = [*extras, *_check_schedule(wf, parsed, config["schedule"])]
    if parsed.get("permissions") != {}:
        issues.append(f"{wf}: declare top-level `permissions: {{}}`")
    return [
        *issues,
        *_scope_issues(wf, "workflow", parsed),
        *_jobs_contract_issues(wf, parsed.get("jobs"), config),
    ]


def nightly_workflow_hits(root: Path, texts: Mapping[str, str]) -> list[str]:
    """Check `.github/workflows/*.y*ml` nightly E2E files against `hard-eng.gates.json`."""
    from project_files import nightly_config_for

    cfg = nightly_config_for(root)
    configured = canonical_workflow_path(cfg["workflow"]) if cfg else None
    hits: list[str] = []
    if (
        cfg
        and (cfg["command"] or cfg["cors_error_endpoints"])
        and not (root / cfg["workflow"]).is_file()
        and cfg["workflow"] not in texts
    ):
        hits.append(_missing_workflow(cfg["workflow"]))
    for name in sorted(texts):
        if not (
            name.startswith(".github/workflows/") and name.endswith((".yml", ".yaml"))
        ):
            continue
        canon, text = canonical_workflow_path(name), texts[name]
        if canon == configured and cfg is not None:
            hits.extend(validate_nightly_workflow(root, cfg, text))
        elif _is_nightly_workflow_text(text):
            hits.append(
                f"{canon}: obsolete nightly workflow does not match configured nightly_e2e.workflow ({configured}); delete {canon}"
                if configured
                else f"{canon}: nightly_e2e is disabled or unconfigured; delete {canon} to stop scheduled GitHub Actions runs"
            )
    return hits


def _cron_atom(token: str, lo: int, hi: int, names: dict[str, int]) -> int | None:
    if token.isdigit():
        return val if lo <= (val := int(token)) <= hi else None
    return names.get(token.upper())


def _valid_cron_part(part: str, lo: int, hi: int, names: dict[str, int]) -> bool:
    if not part or part.count("/") > 1:
        return False
    base, sep, step = part.partition("/")
    if sep and (not step.isdigit() or int(step) < 1):
        return False
    if base == "*":
        return True
    if "-" in base:
        a, _, b = base.partition("-")
        va, vb = _cron_atom(a, lo, hi, names), _cron_atom(b, lo, hi, names)
        return va is not None and vb is not None and va <= vb
    return _cron_atom(base, lo, hi, names) is not None


def valid_cron(fields: list[str]) -> bool:
    """Validate once-daily 5-field GitHub Actions cron (fixed minute and hour, optional named months/weekdays)."""
    return (
        len(fields) == 5
        and _cron_atom(fields[0], 0, 59, {}) is not None
        and _cron_atom(fields[1], 0, 23, {}) is not None
        and all(
            bool(f) and all(_valid_cron_part(p, lo, hi, names) for p in f.split(","))
            for f, (lo, hi), names in zip(
                fields[2:], CRON_BOUNDS[2:], CRON_NAMES[2:], strict=True
            )
        )
    )


def valid_workflow_path(wf: str) -> bool:
    """Require a direct YAML child under `.github/workflows/` with no traversal."""
    parts = Path(wf).parts
    return (
        len(parts) == 3
        and parts[:2] == (".github", "workflows")
        and parts[2] not in (".yml", ".yaml")
        and wf.endswith((".yml", ".yaml"))
        and ".." not in parts
        and "\\" not in wf
    )


def workflow_command(
    root: Path,
    cfg: NightlyConfig,
    action: str,
    write: bool,
    *,
    running_workflow: str | None = None,
) -> int:
    """Handle `nightly-e2e render-workflow` and `nightly-e2e validate-workflow`."""
    if action == "render-workflow":
        rendered = render_nightly_workflow(cfg)
        if not write:
            sys.stdout.write(rendered)
            return 0
        from project_files import replace_file

        target = root / cfg["workflow"]
        target.parent.mkdir(parents=True, exist_ok=True)
        replace_file(target, rendered)
        print(cfg["workflow"])
        return 0
    if problems := validate_nightly_workflow(
        root, cfg, running_workflow=running_workflow
    ):
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"{cfg['workflow']}: valid.")
    return 0


def _load_json_list(path: Path, key: str, flag: str) -> list[object]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get(key), list):
        raise TypeError(f"{flag} JSON must be an object {{{key!r}: [...]}}")
    return cast(list[object], raw[key])


def _finding_from_json(raw: object) -> tuple[Finding, bool]:
    from nightly_e2e import Finding, _is_int

    if not isinstance(raw, dict):
        raise TypeError("Each finding entry must be a JSON object")
    route, kind = raw.get("route"), raw.get("kind")
    if not isinstance(route, str) or not route.strip():
        raise ValueError("Each finding entry requires a nonempty 'route' string")
    if not isinstance(kind, str) or not kind.strip():
        raise ValueError("Each finding entry requires a nonempty 'kind' string")
    st, hdrs, errs = (
        raw.get("status"),
        raw.get("cors_headers"),
        raw.get("console_errors"),
    )
    f = Finding(
        route,
        kind,
        str(raw.get("url") or route),
        str(raw.get("detail") or f"{kind} on {route}"),
        cast(int, st) if _is_int(st) else None,
        {str(k): str(v) for k, v in hdrs.items()} if isinstance(hdrs, dict) else None,
        tuple(str(e) for e in errs) if isinstance(errs, list) else (),
        str(raw.get("network_summary") or ""),
        "infra" if raw.get("category") == "infra" else "product",
    )
    return f, raw.get("confirmed") is not True


def _finding_to_dict(f: Finding, *, confirmed: bool) -> dict[str, object]:
    import nightly_e2e as ne

    hdrs = (
        {k: ne.scrub_text(v) for k, v in f.cors_headers.items()}
        if f.cors_headers is not None
        else None
    )
    return {
        "fingerprint": ne.failure_fingerprint(f.route, f.kind),
        "route": ne.normalize_route(f.route),
        "kind": ne.normalize_kind(f.kind),
        "url": ne.scrub_url(f.url),
        "status": f.status,
        "cors_headers": hdrs,
        "console_errors": [ne.scrub_text(e) for e in f.console_errors],
        "network_summary": ne.scrub_text(f.network_summary),
        "detail": ne.scrub_text(f.detail),
        "category": f.category,
        "confirmed": confirmed,
    }


def _require_config(root: Path) -> NightlyConfig:
    from nightly_e2e import load_nightly_config

    if (cfg := load_nightly_config(root)) is None:
        raise ValueError("nightly_e2e is not enabled in hard-eng.gates.json")
    return cfg


def _run_live_cors_probes(base: str, specs: Sequence[CorsProbeSpec]) -> ConfirmResult:
    import nightly_e2e

    pairs = [
        (s, h) for s in specs if (h := nightly_e2e.probe_cors_error_endpoint(base, s))
    ]
    by_id = {id(h): s for s, h in pairs}
    return nightly_e2e.confirm_findings(
        [h for _, h in pairs],
        lambda it: nightly_e2e.probe_cors_error_endpoint(base, by_id[id(it)]),
    )


def _cors_check_source(root: Path, args: Namespace) -> tuple[ConfirmResult, bool]:
    import nightly_e2e as ne

    if args.responses is not None:
        raw = _load_json_list(Path(args.responses), "responses", "--responses")
        return ne.ConfirmResult(
            ne.evaluate_recorded_responses(raw, args.origin), [], []
        ), True
    if args.url:
        u = urlparse.urlsplit(args.url)
        if u.scheme != "https" or not u.netloc or u.username or u.password:
            raise ValueError("--url must be a credential-free https:// URL")
        if not args.origin:
            raise ValueError("--url requires an explicit cross-origin --origin")
        origin = ne._origin_of(ne._hosted_url(args.origin, "--origin"))
        base = f"{u.scheme}://{u.netloc}"
        if origin == ne._origin_of(base):
            raise ValueError(
                "--origin must differ from --url host (cross-origin required)"
            )
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        return _run_live_cors_probes(base, [{"path": path, "origin": origin}]), False
    cfg = _require_config(root)
    return _run_live_cors_probes(cfg["url"], cfg["cors_error_endpoints"]), False


def _cmd_cors_check(root: Path, args: Namespace) -> int:
    from nightly_e2e import normalize_kind, normalize_route, scrub_text

    res, is_rec = _cors_check_source(root, args)
    if args.out is not None:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "findings": [
                _finding_to_dict(f, confirmed=not is_rec) for f in res.confirmed
            ],
            "infra_failures": [
                _finding_to_dict(f, confirmed=True) for f in res.infra_failures
            ],
            "transient_blips": [
                _finding_to_dict(f, confirmed=False) for f in res.transient_blips
            ],
        }
        out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    failures = [*res.confirmed, *res.infra_failures]
    for it in failures:
        print(
            f"FAIL {normalize_route(it.route)} {normalize_kind(it.kind)}: {scrub_text(it.detail)}",
            file=sys.stderr,
        )
    if not failures:
        print("Nightly E2E CORS error check passed (0 confirmed findings).")
    return 1 if failures else 0


def _cmd_file_issues(root: Path, args: Namespace) -> int:
    from nightly_e2e import file_nightly_issues, scrub_text

    if not (paths := [Path(p) for p in (args.findings or ())]):
        raise ValueError("nightly-e2e file-issues requires --findings <path>")
    cfg = _require_config(root)
    confirmed: list[Finding] = []
    report_failed = False
    for path in paths:
        try:
            entries = _load_json_list(path, "findings", "--findings")
            confirmed.extend(_confirmed_from_entries(entries))
        except (OSError, TypeError, ValueError) as err:
            print(
                f"{scrub_text(str(path))}: invalid nightly report ({type(err).__name__})",
                file=sys.stderr,
            )
            report_failed = True
    res = file_nightly_issues(root, cfg, confirmed)
    print(
        f"Nightly E2E issues: {len(res.filed)} filed, {len(res.skipped_duplicates)} duplicate(s) skipped, {len(res.deferred_by_cap)} deferred by HE-SEND-LIMIT cap (max {cfg['max_issues_per_run']})."
    )
    for fp, url in res.filed:
        print(f"  {fp} -> {url}")
    return 1 if confirmed or report_failed else 0


def _confirmed_from_entries(entries: list[object]) -> list[Finding]:
    from nightly_e2e import _is_infra

    return [
        f
        for f, skip in map(_finding_from_json, entries)
        if not skip and not _is_infra(f)
    ]


def _validate_command(root: Path) -> int:
    from nightly_e2e import load_nightly_config
    from tool_setup import ensure_python_runtime

    ensure_python_runtime()
    cfg = load_nightly_config(root)
    running_wf = _running_nightly_workflow(root, cfg)
    if running_wf and os.environ.get("GITHUB_ACTIONS") == "true":
        from forge import require_ci_checkout

        hint = "remove `ref:` from the checkout step and any step that moves HEAD before the check"
        require_ci_checkout(
            root, "GITHUB_SHA", "GITHUB_WORKSPACE", "GITHUB_REPOSITORY", hint
        )
    if cfg is not None:
        return workflow_command(
            root, cfg, "validate-workflow", False, running_workflow=running_wf
        )
    if retained := _other_nightly_workflows(root, ""):
        for wf in retained:
            print(
                f"{wf}: nightly_e2e is disabled; delete {wf} to stop scheduled GitHub Actions runs",
                file=sys.stderr,
            )
        return 1
    raise ValueError("nightly_e2e is not enabled in hard-eng.gates.json")


def run_nightly_command(root: Path, args: Namespace) -> int:
    """Dispatch `python3 .hooks/hard-eng.py nightly-e2e <action>`."""
    action = str(args.action)
    if action == "render-workflow":
        return workflow_command(root, _require_config(root), action, bool(args.write))
    if action == "validate-workflow":
        return _validate_command(root)
    return (
        _cmd_cors_check(root, args)
        if action == "cors-check"
        else _cmd_file_issues(root, args)
    )
