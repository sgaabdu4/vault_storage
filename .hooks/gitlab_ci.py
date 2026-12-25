"""GitLab CI workflow generation, blocking validation, and CI runtime checks."""

import os
import re
import shlex
import subprocess
import sys
from collections.abc import Iterator
from functools import reduce
from pathlib import Path

from forge import is_gitlab_ci, require_ci_checkout
from gate_config import GateConfig

GITLAB_CI_FILE = ".gitlab-ci.yml"
GITLAB_MANAGED_MARKER = "# Managed by Hard Eng — rerun setup to regenerate.\n"
GITLAB_GLOBAL_KEYS = frozenset(
    (
        "stages",
        "variables",
        "default",
        "workflow",
        "include",
        "image",
        "services",
        "before_script",
        "after_script",
        "cache",
        "spec",
    )
)
SAFE_FALSE = {False, "false", "False"}
OWN_CI = "Existing GitLab CI retained: integrate missing Hard Eng checks into .gitlab-ci.yml and require those results in shipping.checks; do not add a duplicate pipeline."
KEPT_CI = f"Existing GitLab CI kept: {GITLAB_CI_FILE} runs Hard Eng but has no Hard Eng managed marker, so setup leaves it as it is and later Hard Eng fixes to the job do not reach it; copy later changes of the generated job into it by hand."
TOOL_CACHE = "{head}    - key:\n        files:\n          - .hooks/tool_setup.py\n        prefix: {job}\n      paths:\n        - .git/hard-eng/tools\n      when: always\n"
GATE_RECORD = "  cache:\n    - key: hard-eng-gates-$CI_COMMIT_REF_SLUG\n      fallback_keys:\n        - hard-eng-gates-$CI_DEFAULT_BRANCH\n      paths:\n        - .git/hard-eng/gate-cache\n      when: always\n"
CHECK_CACHES = GATE_RECORD + TOOL_CACHE.format(head="", job="hard-eng")
TOKEN_HINT = "set a read-only GitHub token in the CI variable GITHUB_TOKEN: without one, GitHub allows 60 calls an hour for each address"
ZERO_SHA = "0" * 40
FIX = (
    "the Hard Eng GitLab CI job must be blocking and run on every merge request; "
    "restore the generated .gitlab-ci.yml job or run setup again"
)
MR_SOURCE_EQ = re.compile(
    r"""^\$CI_PIPELINE_SOURCE\s*==\s*['"]merge_request_event['"]$"""
)
MR_IID_TRUTHY = re.compile(r"^\$CI_MERGE_REQUEST_IID$")
MR_SOURCE_NE = re.compile(
    r"""^\$CI_PIPELINE_SOURCE\s*!=\s*['"]merge_request_event['"]$"""
)
NON_MR_SOURCE_EQ = re.compile(
    r"""^\$CI_PIPELINE_SOURCE\s*==\s*['"](?!merge_request_event['"])[A-Za-z0-9_-]+['"]$"""
)
BRANCH_ONLY_EQ = re.compile(
    r"""^\$CI_COMMIT_BRANCH\s*==\s*(?:\$[A-Za-z_][A-Za-z0-9_]*|['"][^'"]+['"])$"""
)
LANGUAGE_FLAG = re.compile(r"--(only|skip)-language (\w+)")
FORBIDDEN_WHEN = frozenset(("manual", "never", "delayed", "on_failure"))
FORBIDDEN_VARS = frozenset(
    (
        "PATH",
        "BASH_ENV",
        "ENV",
        "CDPATH",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "PYTHONHOME",
        "CI",
        "CI_MERGE_REQUEST_DIFF_BASE_SHA",
        "CI_COMMIT_SHA",
        "CI_PIPELINE_SOURCE",
        "CI_PROJECT_DIR",
        "CI_NODE_INDEX",
        "CI_NODE_TOTAL",
    )
)
ALLOWED_BASE_VARS = frozenset(
    (
        "${CI_MERGE_REQUEST_DIFF_BASE_SHA:-$CI_COMMIT_BEFORE_SHA}",
        "$CI_MERGE_REQUEST_DIFF_BASE_SHA",
    )
)
ALLOWED_BASE_ARGS = ALLOWED_BASE_VARS | {"$BASE_SHA", "${BASE_SHA}"}
SHADOW_PATTERN = re.compile(
    r"(?m)(?:^|[;&|]\s*)(?:"
    r"(?:function\s+)?(?:python3?|uv|mise|env)\s*\(\s*\)"
    r"|function\s+(?:python3?|uv|mise|env)\b"
    r"|alias\s+(?:python3?|uv|mise|env)="
    r"|set\s+\+e\b|set\s+\+o\s+errexit\b)"
)
TEXT_ASSIGNMENT = re.compile(
    r"(?<![A-Za-z0-9_$])([A-Za-z_][A-Za-z0-9_]*)(?=(?:\[[^\]]*\])?[+:]?=)"
)
SETUP_LINES = (
    "set -euo pipefail",
    'TOOL_ROOT="$CI_PROJECT_DIR/.git/hard-eng/tools"',
    'export UV_CACHE_DIR="${UV_CACHE_DIR:-$TOOL_ROOT/uv}"',
    'export MISE_DATA_DIR="${MISE_DATA_DIR:-$TOOL_ROOT/mise/data}"',
    'export MISE_CACHE_DIR="${MISE_CACHE_DIR:-$TOOL_ROOT/mise/cache}"',
    'export MISE_STATE_DIR="${MISE_STATE_DIR:-$TOOL_ROOT/mise/state}"',
    'export BUN_INSTALL_CACHE_DIR="${BUN_INSTALL_CACHE_DIR:-$TOOL_ROOT/bun/cache}"',
    'export GITHUB_TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"',
    'export BASE_SHA="${CI_MERGE_REQUEST_DIFF_BASE_SHA:-$CI_COMMIT_BEFORE_SHA}"',
)
IMPACT_TOOLS_LINE = (
    "SDK_TOOLS=$(python3 -c 'import os, subprocess; "
    'r = subprocess.run(["python3", ".hooks/hard-eng.py", "impact", "--base", os.environ.get("BASE_SHA", "")], capture_output=True, text=True); '
    'd = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l); '
    't = "uv@{uv}" if d.get("docs_only") == "true" else d.get("tools") or os.environ["DEFAULT_SDK_TOOLS"]; '
    'h = any(x.startswith("bun@") for x in t.split()); n = t.split() + [x for x in os.environ.get("EXTRA_SDK_TOOLS", "").split() if not (h and x.startswith("bun@"))]; '
    'print(" ".join(n if any(x.startswith("bun@") for x in n) else n + ["bun@" + (d.get("bun") or "{bun}")]))\')'
)
PR_TEXT_COMMAND = (
    'python3 -I -c \'import sys; sys.path.insert(0, ".hooks"); '
    "from gitlab_ship import gitlab_event_problem; sys.exit(gitlab_event_problem())'"
)


def _runner_block(config: GateConfig) -> str:
    from ci_jobs import has_swift

    if has_swift(config.get("packages", [])):
        return "  tags:\n    - macos\n"
    return "  image: python:3.12-bookworm\n"


def mise_lines() -> list[str]:
    """The shell lines that put the pinned mise and its tool folders in place in a job."""
    from tool_setup import TOOL_VERSIONS

    folder = f"$TOOL_ROOT/mise-{TOOL_VERSIONS['mise']}"
    return [
        *SETUP_LINES,
        f'[ -x "{folder}/mise" ] || curl -fsSL https://mise.run | MISE_VERSION=v{TOOL_VERSIONS["mise"]} MISE_INSTALL_PATH="{folder}/mise" sh',
        f'export PATH="{folder}:$PATH"',
    ]


def _script_block(shard_arg: str, default_tools: str, extra_tools: str) -> str:
    from tool_setup import TOOL_VERSIONS

    check_args = f" --shard {shard_arg}" if shard_arg else ""
    lines = [
        *mise_lines(),
        IMPACT_TOOLS_LINE.format(uv=TOOL_VERSIONS["uv"], bun=TOOL_VERSIONS["bun"]),
        'read -r -a tools <<< "$SDK_TOOLS"',
        'mise --no-config install "${tools[@]}" &&',
        f'MISE_FETCH_REMOTE_VERSIONS_CACHE=1h mise --no-config exec "${{tools[@]}}" -- uv run --no-project --with pyyaml python .hooks/hard-eng.py check --base "$BASE_SHA"{check_args}',
    ]
    body = "\n".join(f"      {line}" for line in lines)
    return (
        "  variables:\n"
        f'    EXTRA_SDK_TOOLS: "{extra_tools}"\n'
        f'    DEFAULT_SDK_TOOLS: "{default_tools}"\n'
        "  script:\n"
        "    - |\n"
        f"{body}\n"
    )


def render_gitlab_ci(
    root: Path, config: GateConfig, base_branch: str, ci_seconds: float
) -> str:
    """Render a blocking .gitlab-ci.yml matching Hard Eng's policy and shards."""
    from ci_setup import workflow_extra_tools, workflow_tools
    from gate_times import job_minutes
    from shards import shard_count

    timeout = job_minutes(ci_seconds)
    default_tools = " ".join(workflow_tools(root, config))
    extra_tools = " ".join(workflow_extra_tools(root, config))
    shards = shard_count(config)
    runner = _runner_block(config)
    stages = "  - verify\n  - merge\n" if shards else "  - verify\n"
    header = (
        GITLAB_MANAGED_MARKER + "workflow:\n"
        "  rules:\n"
        "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'\n"
        f"    - if: '$CI_COMMIT_BRANCH == \"{base_branch}\"'\n\n"
        f"stages:\n{stages}\n"
        "variables:\n"
        '  GIT_DEPTH: "0"\n'
        "  GIT_SUBMODULE_STRATEGY: recursive\n"
        "  MISE_FETCH_REMOTE_VERSIONS_CACHE: 1h\n"
        '  MISE_PREFER_OFFLINE: "false"\n'
        '  MISE_USE_VERSIONS_HOST: "true"\n'
        "  MISE_MINIMUM_RELEASE_AGE: 2d\n\n"
    )
    pr_text_job = (
        "pr-text:\n"
        "  stage: verify\n"
        "  image: python:3.12-bookworm\n"
        "  timeout: 2m\n"
        "  rules:\n"
        "    - if: '$CI_PIPELINE_SOURCE == \"merge_request_event\"'\n"
        "  script:\n"
        f"    - {PR_TEXT_COMMAND}\n"
    )
    fallow = (
        "  artifacts:\n"
        "    when: always\n"
        "    expire_in: 3 days\n"
        '    paths:\n      - "**/fallow.json"\n'
        "      - .git/hard-eng/gate-cache\n"
    )
    if not shards:
        job = (
            "hard-eng:\n"
            "  stage: verify\n" + runner + f"  timeout: {timeout}m\n"
            "  interruptible: true\n"
            + _script_block("", default_tools, extra_tools)
            + CHECK_CACHES
            + fallow
            + "\n"
        )
        return header + job + pr_text_job
    checks_job = (
        "hard-eng-checks:\n"
        "  stage: verify\n" + runner + f"  timeout: {timeout}m\n"
        "  interruptible: true\n"
        + _script_block("rest", default_tools, extra_tools)
        + CHECK_CACHES
        + fallow
        + "\n"
    )
    tests_job = (
        "hard-eng-tests:\n"
        "  stage: verify\n" + runner + f"  timeout: {timeout}m\n"
        "  interruptible: true\n"
        f"  parallel: {shards}\n"
        + _script_block('"$CI_NODE_INDEX"', default_tools, extra_tools)
        + TOOL_CACHE.format(head="  cache:\n", job="hard-eng-tests")
        + "  artifacts:\n"
        "    when: always\n"
        "    expire_in: 1 day\n"
        "    paths:\n"
        "      - coverage/shards\n\n"
    )
    merge_job = (
        "hard-eng:\n"
        "  stage: merge\n"
        "  image: python:3.12-bookworm\n"
        "  timeout: 5m\n"
        "  interruptible: true\n"
        "  needs:\n"
        "    - hard-eng-checks\n"
        "    - hard-eng-tests\n"
        "  script:\n"
        "    - |\n"
        "      set -euo pipefail\n"
        '      export BASE_SHA="${CI_MERGE_REQUEST_DIFF_BASE_SHA:-$CI_COMMIT_BEFORE_SHA}"\n'
        '      python3 .hooks/hard-eng.py check --base "$BASE_SHA" --shard merge\n\n'
    )
    return header + checks_job + tests_job + merge_job + pr_text_job


def configure_gitlab_ci(
    root: Path, config: GateConfig, changes: dict[str, str]
) -> None:
    """Generate, update managed, or preserve custom .gitlab-ci.yml for a GitLab repository."""
    from ci_setup import require_shipping_checks
    from local_stack_setup import gitlab_local_stack_job
    from shipping import load_policy

    target = root / GITLAB_CI_FILE
    existing = target.read_text() if target.is_file() else None
    if existing is not None and not existing.startswith(GITLAB_MANAGED_MARKER):
        print(KEPT_CI if ".hooks/hard-eng.py" in existing else OWN_CI, file=sys.stderr)
        return
    policy = load_policy(root, required=False)
    if policy is None:
        if existing is None:
            print(
                "CI setup pending: add a `shipping` block with the project's checks and a "
                "measured ci_seconds budget to hard-eng.gates.json. After it is on the base "
                "branch, rerun setup; the update then adds .gitlab-ci.yml. The source "
                "repository's timeout is not a project budget.",
                file=sys.stderr,
            )
        return
    require_shipping_checks(config)
    rendered = render_gitlab_ci(root, config, policy["base"], policy["ci_seconds"])
    rendered += gitlab_local_stack_job(
        root, config, changes, _runner_block(config), policy["ci_seconds"]
    )
    if rendered != existing:
        changes[GITLAB_CI_FILE] = rendered
        print(f"GitLab CI: {TOKEN_HINT}.", file=sys.stderr)


def _load_gitlab_yaml(text: str) -> object:
    import yaml

    class _GitLabLoader(yaml.SafeLoader):
        pass

    def _construct_reference(
        loader: yaml.SafeLoader, node: yaml.SequenceNode
    ) -> dict[str, object]:
        return {"!reference": loader.construct_sequence(node)}

    _GitLabLoader.add_constructor("!reference", _construct_reference)
    return yaml.load(text, Loader=_GitLabLoader)


def _is_unresolved_ref(value: object) -> bool:
    return isinstance(value, dict) and set(value) == {"!reference"}


def _has_unresolved_ref(value: object) -> bool:
    stack: list[object] = [value]
    while stack:
        item = stack.pop()
        if _is_unresolved_ref(item):
            return True
        if isinstance(item, list):
            stack.extend(item)
        elif isinstance(item, dict):
            stack.extend(item.values())
    return False


def _resolve_references(
    data: dict[object, object], value: object, hops: int = 0, depth: int = 0
) -> object:
    if hops > 12 or depth > 64:
        return value
    if isinstance(value, dict):
        if _is_unresolved_ref(value):
            ref = value["!reference"]
            if isinstance(ref, list) and ref:
                cur: object = data
                for part in ref:
                    if isinstance(cur, dict) and part in cur:
                        cur = cur[part]
                    else:
                        return value
                return _resolve_references(data, cur, hops + 1, depth + 1)
            return value
        return {
            key: _resolve_references(data, item, hops, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        resolved: list[object] = []
        for item in value:
            part = _resolve_references(data, item, hops, depth + 1)
            if _is_unresolved_ref(item) and isinstance(part, list):
                resolved.extend(part)
            else:
                resolved.append(part)
        return resolved
    return value


def _flatten_rules(rules: list[object]) -> list[object]:
    flat: list[object] = []
    stack: list[object] = list(reversed(rules))
    while stack:
        item = stack.pop()
        if isinstance(item, list):
            stack.extend(reversed(item))
        else:
            flat.append(item)
    return flat


def _flatten_script(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        out.extend(_flatten_script(item))
    return out


def _merge_job_layer(merged: dict[object, object], layer: dict[object, object]) -> None:
    for key, value in layer.items():
        parent = merged.get(key)
        if isinstance(parent, dict) and isinstance(value, dict):
            combined = {**parent}
            _merge_job_layer(combined, value)
            value = combined
        merged[key] = value


def _resolve_job(
    data: dict[object, object], job: dict[object, object], seen: frozenset[str]
) -> dict[object, object]:
    merged: dict[object, object] = {}
    extends = job.get("extends")
    parents = [extends] if isinstance(extends, str) else extends
    if isinstance(parents, list):
        for parent_name in parents:
            if not isinstance(parent_name, str) or parent_name in seen:
                continue
            parent = data.get(parent_name)
            if isinstance(parent, dict):
                _merge_job_layer(
                    merged, _resolve_job(data, parent, seen | {parent_name})
                )
    _merge_job_layer(merged, job)
    for key in ("before_script", "script", "after_script", "rules", "variables"):
        if key in merged:
            merged[key] = _resolve_references(data, merged[key])
    return merged


def _strip_outer_parens(expr: str) -> str:
    text = expr.strip()
    while text.startswith("(") and text.endswith(")"):
        inner = text[1:-1].strip()
        if inner.count("(") != inner.count(")"):
            break
        text = inner
    return text


def _matches_every_mr(cond: str) -> bool:
    cleaned = _strip_outer_parens(cond)
    if not cleaned:
        return True
    for branch in cleaned.split("||"):
        part = _strip_outer_parens(branch)
        if "&&" in part:
            continue
        if MR_SOURCE_EQ.fullmatch(part) or MR_IID_TRUTHY.fullmatch(part):
            return True
    return False


def _disjoint_from_mr(cond: str) -> bool:
    cleaned = _strip_outer_parens(cond)
    if (
        not cleaned
        or "||" in cleaned
        or "=~" in cleaned
        or "CI_MERGE_REQUEST" in cleaned
    ):
        return False
    return any(
        pattern.fullmatch(_strip_outer_parens(part))
        for part in cleaned.split("&&")
        for pattern in (MR_SOURCE_NE, NON_MR_SOURCE_EQ, BRANCH_ONLY_EQ)
    )


def _is_safe_false(value: object) -> bool:
    return isinstance(value, (bool, str)) and value in SAFE_FALSE


def _rule_precheck_hits(name: str, label: str, flat: list[object]) -> list[str]:
    hits: list[str] = []
    for rule in flat:
        if _is_unresolved_ref(rule):
            hits.append(f"{name}:1 {label} uses unresolved !reference: {FIX}")
        elif isinstance(rule, dict):
            hits += _job_variable_hits(name, f"{label} rule", rule)
    return hits


def _evaluate_rules(
    name: str,
    label: str,
    rules: list[object],
    *,
    default_when: str,
    check_allow_failure: bool,
) -> list[str]:
    flat = _flatten_rules(rules)
    hits = _rule_precheck_hits(name, label, flat)
    for rule in flat:
        if not isinstance(rule, dict) or _is_unresolved_ref(rule):
            continue
        cond = str(rule.get("if") or "")
        when = str(rule.get("when") or default_when)
        if _disjoint_from_mr(cond):
            continue
        if when in FORBIDDEN_WHEN:
            hits.append(
                f"{name}:1 {label} rule can skip merge requests (when: {when}): {FIX}"
            )
            continue
        filtered = False
        if "changes" in rule or "exists" in rule:
            hits.append(
                f"{name}:1 {label} rule filters merge requests by changes/exists: {FIX}"
            )
            filtered = True
        if check_allow_failure and not _is_safe_false(rule.get("allow_failure", False)):
            hits.append(f"{name}:1 {label} rule sets allow_failure: {FIX}")
            filtered = True
        if not filtered and _matches_every_mr(cond):
            return hits
    hits.append(
        f"{name}:1 {label} does not unconditionally run on merge_request_event: {FIX}"
    )
    return hits


def _workflow_rules_hits(name: str, data: dict[object, object]) -> list[str]:
    workflow = data.get("workflow")
    if _is_unresolved_ref(workflow):
        return [f"{name}:1 workflow uses unresolved !reference: {FIX}"]
    if not isinstance(workflow, dict) or "rules" not in workflow:
        return []
    rules = workflow.get("rules")
    if not isinstance(rules, list):
        return [f"{name}:1 workflow.rules is not a list: {FIX}"]
    return _evaluate_rules(
        name, "workflow.rules", rules, default_when="always", check_allow_failure=False
    )


def _only_filter_hits(name: str, job_name: str, only: object) -> list[str]:
    if isinstance(only, list):
        return (
            []
            if "merge_requests" in only
            else [f"{name}:1 job {job_name} only omits merge_requests: {FIX}"]
        )
    if isinstance(only, dict):
        refs = only.get("refs")
        if (
            any(k in only for k in ("changes", "variables", "kubernetes"))
            or not isinstance(refs, list)
            or "merge_requests" not in refs
        ):
            return [f"{name}:1 job {job_name} filters only on merge requests: {FIX}"]
        return []
    return [f"{name}:1 job {job_name} uses unsupported only filter: {FIX}"]


def _except_filter_hits(name: str, job_name: str, exc: object) -> list[str]:
    if _is_unresolved_ref(exc):
        return [f"{name}:1 job {job_name} except uses unresolved !reference: {FIX}"]
    if isinstance(exc, list) and "merge_requests" in exc:
        return [f"{name}:1 job {job_name} excludes merge_requests: {FIX}"]
    if isinstance(exc, dict):
        refs = exc.get("refs")
        if any(k in exc for k in ("changes", "variables", "kubernetes")) or (
            isinstance(refs, list) and "merge_requests" in refs
        ):
            return [
                f"{name}:1 job {job_name} excludes or filters merge requests: {FIX}"
            ]
    return []


def _legacy_filter_hits(
    name: str, job_name: str, job: dict[object, object]
) -> list[str]:
    hits: list[str] = []
    when = job.get("when")
    if when is not None and str(when) in FORBIDDEN_WHEN:
        hits.append(f"{name}:1 job {job_name} sets when: {when}: {FIX}")
    if "only" in job:
        hits += _only_filter_hits(name, job_name, job["only"])
    if "except" in job:
        hits += _except_filter_hits(name, job_name, job["except"])
    return hits


def _job_rules_hits(name: str, job_name: str, job: dict[object, object]) -> list[str]:
    hits = _legacy_filter_hits(name, job_name, job)
    rules = job.get("rules")
    if _is_unresolved_ref(rules):
        return [
            *hits,
            f"{name}:1 job {job_name} rules uses unresolved !reference: {FIX}",
        ]
    if not isinstance(rules, list):
        return hits
    return hits + _evaluate_rules(
        name,
        f"job {job_name} rules",
        rules,
        default_when="on_success",
        check_allow_failure=True,
    )


def _valid_gitlab_base_arg(command: str) -> bool:
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    for idx, word in enumerate(words):
        if word == "--base":
            if idx + 1 >= len(words):
                return False
            val = words[idx + 1].strip()
            if val not in ALLOWED_BASE_ARGS:
                return False
        elif (
            word.startswith("--base=")
            and word.partition("=")[2].strip() not in ALLOWED_BASE_ARGS
        ):
            return False
    return True


def _forbidden(name: str) -> bool:
    from ship_record import GITLAB_RUN_FACTS

    return name in FORBIDDEN_VARS or name in GITLAB_RUN_FACTS


def _allowed_base_text(text: str, at: int) -> bool:
    return any(
        text.startswith(form, at)
        and text[at + len(form) : at + len(form) + 1]
        in ("", " ", "\t", "\n", ";", "&", "|")
        for value in ALLOWED_BASE_VARS
        for form in (f"BASE_SHA={value}", f'BASE_SHA="{value}"')
    )


def _shell_tamper_hits(name: str, scope: str, text: str) -> list[str]:
    from ci_jobs import without_comment

    cleaned = "\n".join(without_comment(line) for line in text.splitlines())
    hits: list[str] = []
    if SHADOW_PATTERN.search(cleaned):
        hits.append(
            f"{name}:1 {scope} shadows launcher commands or disables errexit: {FIX}"
        )
    joined = text.replace("\\\n", "")
    for match in TEXT_ASSIGNMENT.finditer(joined):
        var = match[1]
        if var == "BASE_SHA":
            if not _allowed_base_text(joined, match.start()):
                hits.append(
                    f"{name}:1 {scope} assigns BASE_SHA in a form that the check "
                    f"does not accept; write it as the generated job writes it, "
                    f"`{SETUP_LINES[-1]}`: {FIX}"
                )
        elif _forbidden(var) and var != "PATH":
            hits.append(
                f"{name}:1 {scope} holds `{var}=`, which sets or prints a variable "
                f"that the check relies on; remove the assignment, or print the "
                f'value without the `{var}=` form, for example `echo "value: ${var}"`: '
                f"{FIX}"
            )
    return hits


def _script_check_scopes(script_items: list[str]) -> tuple[set[str], list[str]]:
    from ci_jobs import (
        HARD_ENG_CHECK_COMMAND,
        check_scope,
        ends_the_command,
        shell_runs_it,
        whole_check_arguments,
        without_comment,
    )

    scopes: set[str] = set()
    problems: list[str] = []
    for item in script_items:
        raw = item.replace("\\\n", " ")
        cleaned = "\n".join(without_comment(line) for line in raw.splitlines())
        for match in HARD_ENG_CHECK_COMMAND.finditer(cleaned):
            command = match[0]
            if (
                whole_check_arguments(command)
                and _valid_gitlab_base_arg(command)
                and ends_the_command(cleaned[match.end() :])
                and shell_runs_it(raw, cleaned, match.start())
            ):
                scopes.add(check_scope(command))
            else:
                problems.append(f"non-blocking or filtered check command {command!r}")
    return scopes, problems


def _job_variable_hits(name: str, scope: str, body: dict[object, object]) -> list[str]:
    if not isinstance(variables := body.get("variables"), dict):
        return []
    if _is_unresolved_ref(variables):
        return [f"{name}:1 {scope} uses unresolved !reference in variables: {FIX}"]
    hits: list[str] = []
    for key, value in variables.items():
        if _forbidden(key):
            hits.append(f"{name}:1 {scope} overrides {key}: {FIX}")
        elif key == "BASE_SHA" and str(value).strip() not in ALLOWED_BASE_VARS:
            hits.append(f"{name}:1 {scope} overrides BASE_SHA to {value!r}: {FIX}")
    return hits


def _matrix_variable_hits(
    name: str, scope: str, job: dict[object, object]
) -> list[str]:
    """Each entry of `parallel:matrix` sets its names as job variables."""
    if not isinstance(parallel := job.get("parallel"), dict):
        return []
    if _has_unresolved_ref(parallel):
        return [f"{name}:1 {scope} uses unresolved !reference in parallel: {FIX}"]
    entries = parallel.get("matrix")
    return [
        hit
        for entry in _flatten_rules(entries if isinstance(entries, list) else [])
        if isinstance(entry, dict)
        for hit in _job_variable_hits(name, f"{scope} matrix", {"variables": entry})
    ]


def gitlab_job_items(
    data: dict[object, object],
) -> Iterator[tuple[str, dict[object, object]]]:
    return (
        (k, v)
        for k, v in data.items()
        if isinstance(k, str)
        and k not in GITLAB_GLOBAL_KEYS
        and not k.startswith(".")
        and isinstance(v, dict)
    )


def _gitlab_jobs(data: dict[object, object]) -> dict[str, dict[object, object]]:
    return {
        k: _resolve_job(data, v, frozenset((k,))) for k, v in gitlab_job_items(data)
    }


def _job_triggers_mr_pipeline(job: dict[object, object]) -> bool:
    if isinstance(rules := job.get("rules"), list) and any(
        isinstance(rule, dict)
        and not _is_unresolved_ref(rule)
        and str(rule.get("when") or "on_success") != "never"
        and not _disjoint_from_mr(str(rule.get("if") or ""))
        for rule in _flatten_rules(rules)
    ):
        return True
    refs = only.get("refs") if isinstance(only := job.get("only"), dict) else only
    return isinstance(refs, list) and "merge_requests" in refs


def _pipeline_has_mr_jobs_without_workflow(data: dict[object, object]) -> bool:
    return not (isinstance(wf := data.get("workflow"), dict) and "rules" in wf) and any(
        _job_triggers_mr_pipeline(job) for job in _gitlab_jobs(data).values()
    )


def _check_job_hits(
    name: str,
    job_name: str,
    job: dict[object, object],
    default_allow: object,
    default_before: object,
    *,
    require_mr_opt_in: bool = False,
) -> tuple[list[str], set[str], list[tuple[str, str]]]:
    from ci_jobs import STEP_ENDING, without_comment

    hits: list[str] = []
    if not _is_safe_false(job.get("allow_failure", default_allow)):
        hits.append(f"{name}:1 job {job_name} sets allow_failure: {FIX}")
    if require_mr_opt_in and "rules" not in job and "only" not in job:
        hits.append(
            f"{name}:1 job {job_name} lacks rules/only for MR pipelines while another job triggers MR pipelines without workflow.rules: {FIX}"
        )
    hits += _job_rules_hits(name, job_name, job)
    hits += _job_variable_hits(name, f"job {job_name}", job)
    hits += _matrix_variable_hits(name, f"job {job_name}", job)
    raw_before = job.get("before_script", default_before)
    if _has_unresolved_ref(raw_before):
        hits.append(
            f"{name}:1 job {job_name} before_script uses unresolved !reference: {FIX}"
        )
    before_raw = "\n".join(_flatten_script(raw_before))
    before_text = "\n".join(without_comment(line) for line in before_raw.splitlines())
    if STEP_ENDING.search(before_text):
        hits.append(
            f"{name}:1 job {job_name} before_script can exit early before the check: {FIX}"
        )
    hits += _shell_tamper_hits(name, f"job {job_name} before_script", before_raw)
    raw_script = job.get("script")
    if _has_unresolved_ref(raw_script):
        hits.append(f"{name}:1 job {job_name} script uses unresolved !reference: {FIX}")
    script_items = _flatten_script(raw_script)
    script_text = "\n".join(script_items)
    hits += _shell_tamper_hits(name, f"job {job_name} script", script_text)
    scopes, script_problems = _script_check_scopes(script_items)
    hits += [
        f"{name}:1 job {job_name} has {problem}: {FIX}" for problem in script_problems
    ]
    words = [(m[1], m[2]) for m in LANGUAGE_FLAG.finditer(script_text)]
    return hits, scopes, words


def _scan_gitlab_jobs(
    name: str,
    data: dict[object, object],
    default_allow: object,
    default_before: object,
) -> tuple[list[str], set[str], list[tuple[str, str]]]:
    found: list[str] = []
    scopes: set[str] = set()
    words: list[tuple[str, str]] = []
    require_mr_opt_in = _pipeline_has_mr_jobs_without_workflow(data)
    for job_name, job in _gitlab_jobs(data).items():
        script_text = "\n".join(_flatten_script(job.get("script")))
        after_text = "\n".join(_flatten_script(job.get("after_script")))
        if (
            ".hooks/hard-eng.py" in after_text
            and ".hooks/hard-eng.py" not in script_text
        ):
            found.append(
                f"{name}:1 job {job_name} runs hard-eng.py only in after_script, "
                f"whose exit code GitLab ignores: {FIX}"
            )
        elif ".hooks/hard-eng.py" in script_text and " check" in script_text:
            job_found, job_scopes, job_words = _check_job_hits(
                name,
                job_name,
                job,
                default_allow,
                default_before,
                require_mr_opt_in=require_mr_opt_in,
            )
            found += job_found
            scopes |= job_scopes
            words += job_words
    return found, scopes, words


def _joined(first: object, second: object) -> object:
    """The keys of two included files, where the second one wins below each key."""
    if not isinstance(first, dict) or not isinstance(second, dict):
        return second
    own = {key: _joined(first.get(key), value) for key, value in second.items()}
    return {**first, **own}


def _parse_pipeline(*texts: str) -> dict[object, object]:
    """The mapping of the pipeline files, a later one over an earlier one, with its `!reference` values resolved. Raises ValueError or TypeError with the reason when it does not read, and ImportError without PyYAML."""
    import yaml

    try:
        raw = reduce(_joined, map(_load_gitlab_yaml, texts))
    except yaml.YAMLError as error:
        raise ValueError("cannot be read as YAML") from error
    resolved = _resolve_references(raw, raw) if isinstance(raw, dict) else None
    if not isinstance(resolved, dict):
        raise TypeError("is not a GitLab CI configuration")
    return resolved


def gitlab_workflow_hits(
    name: str,
    text: str,
    *,
    require_sharded: bool = False,
    config: str | Path | None = None,
) -> list[str]:
    """Findings for a .gitlab-ci.yml that runs Hard Eng checks; with a sharded gate, which the caller knows or `config` tells, the join is judged too."""
    try:
        data = _parse_pipeline(text)
    except ImportError:
        return []
    except (TypeError, ValueError) as error:
        return [f"{name}:1 {error}: {FIX}"]
    found = _workflow_rules_hits(name, data) + _job_variable_hits(
        name, "pipeline", data
    )
    if data.get("include"):
        found.append(
            f"{name}:1 uses include:, which can override blocking Hard Eng settings: {FIX}"
        )
    default = data.get("default")
    if _is_unresolved_ref(default):
        found.append(f"{name}:1 default uses unresolved !reference: {FIX}")
    default_allow = (
        default.get("allow_failure", False) if isinstance(default, dict) else False
    )
    default_before = (
        default.get("before_script", data.get("before_script"))
        if isinstance(default, dict)
        else data.get("before_script")
    )
    job_found, scopes, words = _scan_gitlab_jobs(
        name, data, default_allow, default_before
    )
    found += job_found
    only = {lang for kind, lang in words if kind == "only"}
    found += [
        f"{name}:1 skips {lang} with no job that checks only {lang}: {FIX}"
        for kind, lang in words
        if kind == "skip" and lang not in only
    ]
    covered = "" in scopes or (
        "rest" in scopes and (not require_sharded or "merge" in scopes)
    )
    if not covered:
        found.append(f"{name}:1 holds no blocking Hard Eng check job: {FIX}")
    if not found and "--shard" in text and (require_sharded or config):
        from workflow_blocking import pipeline_job, pipeline_lines

        jobs, stages = _gitlab_jobs(data), data.get("stages")
        facts = {key: pipeline_job(job, stages) for key, job in jobs.items()}
        found = pipeline_lines(name, facts, None if require_sharded else config)
    return found


def gitlab_pipeline(
    *texts: str,
) -> tuple[dict[object, object], dict[str, dict[object, object]]] | None:
    """The pipeline with its `!reference` values resolved, and its jobs with `extends` merged; None when it does not read."""
    try:
        data = _parse_pipeline(*texts)
    except (ImportError, TypeError, ValueError):
        return None
    return data, _gitlab_jobs(data)


def gitlab_script(*parts: object) -> str:
    """The script lines of these `script` values, one per line."""
    return "\n".join(line for part in parts for line in _flatten_script(part))


def gitlab_ci_check_gap(root: Path, sharded: bool = False) -> str | None:
    """Why .gitlab-ci.yml does not run the full check on every MR, or None when it does."""
    path = root / GITLAB_CI_FILE
    if not path.is_file():
        return "no .gitlab-ci.yml runs hard-eng.py check on every merge request"
    hits = gitlab_workflow_hits(
        GITLAB_CI_FILE, path.read_text(), require_sharded=sharded
    )
    return hits[0] if hits else None


def resolve_push_base(
    root: Path, base: str | None, *, allow_zero: bool = False
) -> str | None:
    if not base:
        return base
    if (not allow_zero or base != ZERO_SHA) and (
        subprocess.run(
            ["git", "cat-file", "-e", base + "^{commit}"],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    ):
        return base
    parent = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", "HEAD^"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if parent.returncode:
        return base
    print(
        f"Push base {base[:12]} is not in this history (force push); "
        "checking changes since HEAD's parent.",
        file=sys.stderr,
    )
    return parent.stdout.strip()


def require_gitlab_ci_base(base: str | None, root: Path) -> None:
    """Verify checkout HEAD matches CI_COMMIT_SHA and --base is present in GitLab CI."""
    if not is_gitlab_ci():
        return
    require_ci_checkout(
        root,
        "CI_COMMIT_SHA",
        "CI_PROJECT_DIR",
        "CI_PROJECT_PATH",
        "remove steps that move HEAD before the check",
    )
    if os.environ.get("CI_PIPELINE_SOURCE") in {"push", "merge_request_event"} and (
        base is None or not base.strip()
    ):
        raise ValueError(
            "GitLab push/MR checks require --base with the comparison commit; "
            "pass ${CI_MERGE_REQUEST_DIFF_BASE_SHA:-$CI_COMMIT_BEFORE_SHA}. "
            "Manual full checks may omit --base."
        )


def gitlab_push_base(root: Path, base: str | None) -> str | None:
    """Resolve zero/force-pushed CI_COMMIT_BEFORE_SHA on GitLab push/web/schedule pipelines."""
    if not is_gitlab_ci():
        return base
    source = os.environ.get("CI_PIPELINE_SOURCE", "")
    if source in {"web", "schedule", "api", "trigger"} and (
        not base or base == ZERO_SHA
    ):
        return None
    if source != "push":
        return base
    return resolve_push_base(root, base, allow_zero=True)
