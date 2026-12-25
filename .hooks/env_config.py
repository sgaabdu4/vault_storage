"""HE-ENV-CONFIG: stdlib-only entry point for policy, activation, full/quick checks, and CLI."""

from __future__ import annotations

import re
import sys
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple, NoReturn

from env_config_names import ENV_DIR, PRODUCTION
from project_files import project_names

if TYPE_CHECKING:
    from collections.abc import Callable

    from env_config_scan import HardcodedMatch, SourceScan
    from env_config_values import FlatEnv
    from gate_config import JsonValue

ENV_CONFIG_HEADER = (
    "HE-ENV-CONFIG: A project that declares environments or deploys from CI keeps non-secret settings per environment in "
    "environments/<name>.json (local always, plus each declared environment), "
    "keeps secrets out of Git, and reads environment values through declared config owners; "
    "fix the cause, never suppress it."
)
ENV_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
DEPLOYS = " deploys to the "
HOSTED_ENVS = frozenset({"production", "staging"})
GITLAB_GLOBALS = frozenset({"default", "include", "stages", "variables", "workflow"})
WORKFLOW_FILES = "/.github/workflows/*.y*ml"
SENTRY_STEPS = ".agents/skills/he/references/env-config.md#sentry-project"
HOST_CONFIG_NAMES = frozenset(
    {
        "vercel.json",
        "wrangler.toml",
        "wrangler.json",
        "wrangler.jsonc",
        "codemagic.yaml",
    }
)
APPWRITE_HOST_CONFIGS = frozenset({"appwrite.json", "appwrite.config.json"})
HOST_SKIP_FOLDERS = frozenset(
    {
        ".hooks",
        ".agents",
        ".claude",
        ".codex",
        "node_modules",
        "vendor",
        "test",
        "tests",
        "__tests__",
        "integration_test",
        "test_driver",
        "e2e",
        "fixtures",
        "fixture",
        "mocks",
        "mock",
        "testdata",
        "__mocks__",
        "__fixtures__",
    }
)
FOLDED_SCALARS = frozenset({">", ">-", ">+", "|", "|-", "|+"})
GITLAB_CMD_KEYS = frozenset({"script", "before_script", "after_script"})


def _bad_policy(message: str) -> NoReturn:
    from shipping import ShippingError

    raise ShippingError(message)


def _validate_owner_entries(owners: object) -> None:
    from env_config_parity import safe_owner_pattern

    if not isinstance(owners, list) or any(
        not isinstance(item, str) or not item.strip() for item in owners
    ):
        _bad_policy("shipping config_owners must be non-empty path strings")
    for item in owners:
        pattern = str(item).strip()
        parts = PurePosixPath(pattern).parts
        if pattern.startswith("/") or ".." in parts:
            _bad_policy(
                f"shipping config_owners entry {safe_owner_pattern(pattern)} must stay inside the repository"
            )
        if "**" in parts or "**" in pattern:
            _bad_policy(
                f"shipping config_owners entry {safe_owner_pattern(pattern)} cannot use '**'"
            )
        if pattern in {"*", "./*"}:
            _bad_policy(
                f"shipping config_owners entry {safe_owner_pattern(pattern)} cannot match the whole repository"
            )


def validate_shipping_env_keys(raw: dict[str, JsonValue]) -> None:
    """Validate optional `environments` and `config_owners` keys inside `shipping`."""
    if "environments" in raw:
        envs = raw["environments"]
        if not isinstance(envs, list) or any(
            not isinstance(item, str) or not ENV_NAME_RE.fullmatch(item)
            for item in envs
        ):
            _bad_policy(
                "shipping environments must be lowercase names (letters, digits, hyphens)"
            )
        names = [str(item) for item in envs]
        if len(set(names)) != len(names):
            _bad_policy("shipping environments must be unique")
        if names and "local" not in names:
            _bad_policy('shipping environments must include "local"')
    if "config_owners" in raw:
        _validate_owner_entries(raw["config_owners"])


def read_env_policy(
    root: Path, *, strict: bool = False
) -> tuple[bool, list[str] | None, list[str], str | None]:
    """Return `(has_shipping, environments_or_none, config_owners, policy_error)`."""
    from project_files import read_project_file

    path = root / "hard-eng.gates.json"
    if not path.is_file():
        return False, None, [], None
    try:
        payload = read_project_file(path, root)
    except (OSError, ValueError, TypeError, RecursionError) as error:
        return False, None, [], str(error) if strict else None
    if not isinstance(payload, dict):
        return (
            False,
            None,
            [],
            "hard-eng.gates.json must be a JSON object" if strict else None,
        )
    if "shipping" not in payload:
        return False, None, [], None
    shipping = payload["shipping"]
    if not isinstance(shipping, dict):
        return True, None, [], "shipping policy must be an object" if strict else None
    if strict:
        try:
            validate_shipping_env_keys(shipping)
        except ValueError as error:
            return True, None, [], str(error)
    raw_envs = shipping.get("environments")
    envs = (
        [item for item in raw_envs if isinstance(item, str)]
        if isinstance(raw_envs, list)
        else None
    )
    raw_owners = shipping.get("config_owners")
    owners = (
        [item for item in raw_owners if isinstance(item, str)]
        if isinstance(raw_owners, list)
        else []
    )
    return True, envs, owners, None


def all_env_entries(root: Path, names: list[str]) -> list[str]:
    """All live tracked/untracked entries at or under `environments/` (excluding schemas)."""
    from env_config_values import has_symlink_component, is_schema_file

    found: list[str] = []
    seen: set[str] = set()
    env_dir = root / ENV_DIR
    if env_dir.is_symlink():
        found.append(ENV_DIR)
        seen.add(ENV_DIR)
    elif env_dir.is_dir():
        for child in sorted(env_dir.iterdir(), key=lambda p: p.name):
            if child.is_symlink():
                rel = f"{ENV_DIR}/{child.name}"
                found.append(rel)
                seen.add(rel)
    for name in sorted(names):
        if name in seen or not (name == ENV_DIR or name.startswith(f"{ENV_DIR}/")):
            continue
        is_link = has_symlink_component(root, name)
        if is_schema_file(name) and name.count("/") == 1 and not is_link:
            continue
        if is_link or (root / name).exists():
            found.append(name)
            seen.add(name)
    return found


def load_env_json_file(
    root: Path, path: str, fallback_text: str | None = None
) -> tuple[dict[str, object] | None, list[str]]:
    """Decode `environments/<name>.json` as strict UTF-8 and parse as a non-empty JSON object."""
    from env_config_values import has_symlink_component, load_env_json

    if has_symlink_component(root, path):
        return None, [
            f"{path}:1 is a symlink; keep environment configs as regular files"
        ]
    full = root / path
    if full.is_file():
        try:
            text = full.read_bytes().decode("utf-8")
        except UnicodeDecodeError as error:
            return None, [f"{path}:1 is not valid UTF-8 ({error.reason})"]
    elif fallback_text is not None:
        text = fallback_text
    else:
        return None, [f"{path}:1 cannot be read"]
    return load_env_json(path, text)


def _env_layout_findings(root: Path, entries: list[str]) -> tuple[list[str], list[str]]:
    from env_config_values import has_symlink_component

    findings: list[str] = []
    valid_paths: list[str] = []
    env_dir_is_link = (root / ENV_DIR).is_symlink()
    if env_dir_is_link:
        findings.append(
            f"{ENV_DIR}:1 is a symlink; keep environment configs as regular files"
        )
    for name in entries:
        if name == ENV_DIR or env_dir_is_link:
            continue
        if has_symlink_component(root, name):
            findings.append(
                f"{name}:1 is a symlink; keep environment configs as regular files"
            )
            continue
        if name.count("/") != 1 or not name.endswith(".json"):
            findings.append(
                f"{name}:1 is unsupported inside {ENV_DIR}/; store environments as flat {ENV_DIR}/<name>.json files"
            )
            continue
        valid_paths.append(name)
    return valid_paths, findings


def validate_env_files(
    root: Path,
    names: list[str],
    texts: dict[str, str],
    required: list[str],
    declared: list[str] | None,
) -> tuple[dict[str, FlatEnv], list[str]]:
    """Validate required/present `environments/*.json` files, returning parsed leaves and findings."""
    from env_config_parity import (
        collision_findings,
        parity_findings,
        sentry_findings,
        value_findings,
    )
    from env_config_values import flatten_json

    entries = all_env_entries(root, names)
    valid_paths, findings = _env_layout_findings(root, entries)
    present_by_env: dict[str, str] = {}
    for path in valid_paths:
        stem = PurePosixPath(path).stem
        if not ENV_NAME_RE.fullmatch(stem):
            findings.append(
                f"{path}:1 has invalid environment name {stem!r}; use lowercase letters, digits and hyphens"
            )
            continue
        present_by_env[stem] = path
    for env in required:
        if env not in present_by_env:
            or_declare = (
                ", or list this project's environments in shipping.environments"
                if declared is None and env == PRODUCTION
                else ""
            )
            findings.append(
                f"{ENV_DIR}/{env}.json:1 is missing; create non-secret config for the {env} environment{or_declare}"
            )
    if declared is not None:
        for env in sorted(set(present_by_env) - set(declared)):
            findings.append(
                f"{present_by_env[env]}:1 is not listed in shipping.environments"
            )
    parsed: dict[str, FlatEnv] = {}
    for env, path in sorted(present_by_env.items()):
        data, errors = load_env_json_file(root, path, texts.get(path))
        findings.extend(errors)
        if data is not None:
            leaves = flatten_json(data)
            parsed[env] = leaves
            findings.extend(value_findings(env, path, leaves))
    findings.extend(parity_findings(parsed))
    findings.extend(collision_findings(parsed))
    findings.extend(sentry_findings(parsed))
    return parsed, findings


def activation_state(
    root: Path, names: list[str], *, strict_policy_file: bool = False
) -> tuple[bool, list[str] | None, list[str], list[str]]:
    """Return `(active, declared, owners, early_findings)`; a project opts in by declaring environments."""
    has_shipping, declared, owners, policy_error = read_env_policy(root, strict=True)
    env_entries = all_env_entries(root, names)
    if policy_error and (has_shipping or env_entries or strict_policy_file):
        return True, declared, owners, [f"hard-eng.gates.json: {policy_error}"]
    return bool(env_entries or declared), declared or None, owners, []


def _present(root: Path, name: str) -> bool:
    return (root / name).exists() or (root / name).is_symlink()


def required_environments(
    root: Path, declared: list[str] | None
) -> tuple[list[str], str | None]:
    """Required environment names, plus the declaration that requires staging when one does."""
    reasons = {
        "hard-eng.gates.json (shipping.environments)": "staging" in (declared or ()),
        f"{ENV_DIR}/staging.json": _present(root, f"{ENV_DIR}/staging.json"),
        "trello.json": _present(root, "trello.json"),
    }
    staging = next((reason for reason, holds in reasons.items() if holds), None)
    required = ["local"] if declared else ["local", PRODUCTION]
    if staging is not None:
        required.append("staging")
    for env in declared or ():
        if env not in required:
            required.append(env)
    return required, staging


def _runs_notarytool(code: str) -> bool:
    if "notarytool" not in code:
        return False
    text = code[2:].lstrip() if code.startswith("- ") else code
    for sep in ("&&", "||", ";", "|"):
        text = text.replace(sep, "\n")
    for part in text.split("\n"):
        tokens = [
            tok.strip("\"'[](),") for tok in part.split() if tok.strip("\"'[](),")
        ]
        while tokens and (
            tokens[0] == "env" or ("=" in tokens[0] and not tokens[0].startswith("-"))
        ):
            tokens.pop(0)
        if tokens and (
            tokens[0] == "notarytool"
            or (
                tokens[0] == "xcrun"
                and "notarytool" in tokens[1:]
                and not ({"-f", "--find"} & set(tokens[1 : tokens.index("notarytool")]))
            )
        ):
            return True
    return False


def _split_inline_map(text: str) -> list[str]:
    parts: list[str] = []
    start = depth = 0
    quote = ""
    for idx, ch in enumerate(text):
        if quote:
            if ch == quote and text[idx - 1 : idx] != "\\":
                quote = ""
        elif ch in "'\"" and (idx == 0 or text[idx - 1] in " \t,:[{"):
            quote = ch
        elif ch in "{([":
            depth += 1
        elif ch in "})]":
            depth = max(0, depth - 1)
        elif ch == "," and not depth:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def _inline_env_name(value: str) -> str:
    stripped = value.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return value
    for part in _split_inline_map(stripped[1:-1]):
        key, sep, item = part.partition(":")
        if sep and key.strip().strip("'\"") == "name":
            return item
    return ""


def _without_ref_paths(text: str) -> str:
    out = text
    for prefix in ("refs/heads/", "refs/tags/"):
        while (at := out.lower().find(prefix)) >= 0:
            end = at + len(prefix)
            while end < len(out) and out[end] not in " \t'\"`)}],":
                end += 1
            out = out[:at] + " " + out[end:]
    return out


def _record_env_words(
    found: str, deployed: dict[str, str], name: str, job: str
) -> None:
    cleaned = _without_ref_paths(_inline_env_name(found))
    words = "".join(c if c.isalpha() else " " for c in cleaned.lower()).split()
    for env in HOSTED_ENVS.intersection(words):
        deployed.setdefault(env, f"{name}: job `{job}`")


def _command_line(
    code: str,
    depth: int,
    gitlab: bool,
    notary: bool,
    deployed: dict[str, str],
    name: str,
    job: str,
) -> int:
    if not notary:
        return -1
    if code.startswith("- "):
        item = code[2:].lstrip()
        key_depth = depth + len(code) - len(item)
    else:
        item, key_depth = code, depth
    key, sep, value = item.partition(":")
    if not sep or (key not in GITLAB_CMD_KEYS if gitlab else key != "run"):
        return -1
    val = value.strip()
    if val and _runs_notarytool(val):
        deployed.setdefault("production", f"{name}: job `{job}`")
    return key_depth if not val or val in FOLDED_SCALARS else -1


def _job_line(
    code: str,
    depth: int,
    keys_at: int,
    pending: bool,
    gitlab: bool,
    notary: bool,
    deployed: dict[str, str],
    name: str,
    job: str,
) -> tuple[int, bool, int, str]:
    key, sep, value = code.partition(":")
    if not sep:
        return keys_at, pending, -1, ""
    cmd_at = _command_line(code, depth, gitlab, notary, deployed, name, job)
    cmd_kind = "gitlab-cmd" if gitlab else "cmd"
    val = value.strip()
    if depth == (keys_at := depth if keys_at < 0 else keys_at):
        if cmd_at >= 0:
            return keys_at, False, cmd_at, cmd_kind
        if key != "environment":
            return keys_at, False, -1, ""
        if not val or val in FOLDED_SCALARS:
            return keys_at, not val, depth if val else -1, "env" if val else ""
        _record_env_words(val, deployed, name, job)
        return keys_at, False, -1, ""
    if cmd_at >= 0:
        return keys_at, pending, cmd_at, cmd_kind
    if pending and key == "name":
        if val in FOLDED_SCALARS:
            return keys_at, pending, depth, "env"
        _record_env_words(val, deployed, name, job)
    return keys_at, pending, -1, ""


def _record_block_line(
    kind: str, code: str, deployed: dict[str, str], name: str, job: str
) -> None:
    if kind == "env":
        _record_env_words(code, deployed, name, job)
    elif _runs_notarytool(code):
        deployed.setdefault("production", f"{name}: job `{job}`")


def _in_block(depth: int, block_at: int, block_kind: str, code: str) -> bool:
    return depth > block_at or (
        block_kind == "gitlab-cmd" and depth == block_at and code.startswith("- ")
    )


def _workflow_deploys(
    name: str, text: str, deployed: dict[str, str], *, notary: bool = True
) -> None:
    if "environment" not in text and not (notary and "notarytool" in text):
        return
    gitlab = name == ".gitlab-ci.yml"
    inside, pending = gitlab, False
    job, jobs_at, keys_at, block_at, block_kind = "", 0 if gitlab else -1, -1, -1, ""
    for line in text.split("\n"):
        code = line.split(" #")[0].strip()
        if not code or code.startswith("#"):
            continue
        depth = len(line) - len(line.lstrip())
        if block_at >= 0:
            if _in_block(depth, block_at, block_kind, code):
                _record_block_line(block_kind, code, deployed, name, job)
                continue
            block_at = -1
        key = code.partition(":")[0]
        if depth == 0 and not gitlab:
            inside, jobs_at, job, pending = key == "jobs", -1, "", False
        elif inside and depth == (jobs_at := depth if jobs_at < 0 else jobs_at):
            job = "" if gitlab and key in GITLAB_GLOBALS else key
            keys_at, pending = -1, False
        elif job:
            keys_at, pending, block_at, block_kind = _job_line(
                code, depth, keys_at, pending, gitlab, notary, deployed, name, job
            )


def _is_host_skipped(name: str) -> bool:
    return bool(HOST_SKIP_FOLDERS & set(PurePosixPath(name).parts[:-1]))


def _has_appwrite_hosting(text: str) -> bool:
    import json

    try:
        data = json.loads(text)
    except ValueError:
        return False
    return isinstance(data, dict) and any(
        isinstance(data.get(key), list) and bool(data[key])
        for key in ("functions", "sites")
    )


def _is_hosted_file(name: str, text: str) -> bool:
    if _is_host_skipped(name):
        return False
    path = PurePosixPath(name)
    if path.name in HOST_CONFIG_NAMES or path.suffix.lower() == ".iss":
        return True
    return path.name in APPWRITE_HOST_CONFIGS and _has_appwrite_hosting(text)


def deploy_environments(
    texts: dict[str, str], *, tracked: set[str] | None = None
) -> dict[str, str]:
    """Each hosted environment a CI job or tracked host config deploys to; read without a YAML library, as the CI gate job has none."""
    deployed: dict[str, str] = {}
    hosted_files: list[str] = []
    for name, text in sorted(texts.items()):
        is_tracked = tracked is None or name in tracked
        if name == ".gitlab-ci.yml" or PurePosixPath(f"/{name}").match(WORKFLOW_FILES):
            _workflow_deploys(name, text, deployed, notary=is_tracked)
        elif is_tracked and _is_hosted_file(name, text):
            hosted_files.append(name)
    for name in hosted_files:
        deployed.setdefault("production", name)
    return deployed


def _deploy_findings(deployed: dict[str, str], parsed: dict[str, FlatEnv]) -> list[str]:
    from env_config_parity import sentry_findings

    return [
        f'{where}{DEPLOYS}{env} environment, so {ENV_DIR}/{env}.json must hold a Sentry DSN tagged "{env}"'
        for env, where in sorted(deployed.items())
        if env not in parsed or sentry_findings({env: parsed[env]})
    ]


def _host_config_texts(root: Path) -> tuple[dict[str, str], set[str] | None]:
    from env_config_dotenv import tracked_git_paths

    tracked = tracked_git_paths(root)
    if tracked is not None:
        names = sorted(tracked)
    else:
        names = [
            path.relative_to(root).as_posix()
            for path in sorted(root.iterdir())
            if path.is_file()
        ]
    texts: dict[str, str] = {}
    for name in names:
        if _is_host_skipped(name):
            continue
        path = PurePosixPath(name)
        if (
            path.name in HOST_CONFIG_NAMES
            or path.name in APPWRITE_HOST_CONFIGS
            or path.suffix.lower() == ".iss"
        ):
            full = root / name
            if full.is_file() and not full.is_symlink():
                texts[name] = (
                    full.read_text(errors="replace")
                    if path.name in APPWRITE_HOST_CONFIGS
                    else ""
                )
    return texts, tracked


def sentry_notice(root: Path, ci_texts: dict[str, str]) -> str | None:
    """Setup's notice for a deploying project whose deployed environment files hold no Sentry DSN."""
    from env_config_values import flatten_json

    host_texts, tracked = _host_config_texts(root)
    deployed = deploy_environments({**ci_texts, **host_texts}, tracked=tracked)
    parsed: dict[str, FlatEnv] = {}
    for env in deployed:
        data, _ = load_env_json_file(root, f"{ENV_DIR}/{env}.json")
        if data is not None:
            parsed[env] = flatten_json(data)
    if gaps := _deploy_findings(deployed, parsed):
        return f"Sentry setup pending: {'; '.join(gaps)}. Create the Sentry project and read its DSN: {SENTRY_STEPS}"
    return None


class _EnvScanState(NamedTuple):
    live: list[str]
    all_names: list[str]
    all_texts: dict[str, str]
    declared: list[str] | None
    deployed: dict[str, str]
    required: list[str]
    dotenv_state: tuple[list[str], list[str]]
    stack: tuple[list[str], bool]
    source: SourceScan


def _empty_env_state(
    findings: list[str],
    all_names: list[str],
    all_texts: dict[str, str],
    declared: list[str] | None,
    deployed: dict[str, str],
) -> _EnvScanState:
    from env_config_scan import EMPTY_SOURCE_SCAN

    return _EnvScanState(
        findings,
        all_names,
        all_texts,
        declared,
        deployed,
        [],
        ([], []),
        ([], False),
        EMPTY_SOURCE_SCAN,
    )


def _scan_env_state(
    root: Path,
    names: list[str] | None,
    texts: dict[str, str] | None,
    stack: bool,
    tracked: set[str] | None,
) -> _EnvScanState:
    from env_config_dotenv import dotenv_scan_state, tracked_git_paths
    from env_config_scan import (
        SourceScan,
        collect_source_facts,
        evaluate_source_facts,
        extract_hardcoded_targets,
    )
    from whole_project import listed_names, text_files

    all_names = listed_names(root) if names is None else names
    all_texts = (
        text_files(root, project_names(root, all_names, legacy_hooks=False))
        if texts is None
        else texts
    )
    active, declared, owners, early = activation_state(root, all_names)
    if early:
        return _empty_env_state(early, all_names, all_texts, declared, {})
    if stack and tracked is None:
        tracked = tracked_git_paths(root)
    deployed: dict[str, str] = (
        deploy_environments(all_texts, tracked=tracked) if stack else {}
    )
    if not active and not deployed:
        return _empty_env_state([], all_names, all_texts, declared, deployed)
    required, staging = required_environments(root, declared)
    required.extend(env for env in sorted(deployed) if env not in required)
    findings: list[str] = []
    if declared is not None and staging is not None and "staging" not in declared:
        findings.append(
            f'hard-eng.gates.json: {staging} requires staging; add "staging" to shipping.environments'
        )
    parsed, file_errors = validate_env_files(
        root, all_names, all_texts, required, declared
    )
    findings.extend(_deploy_findings(deployed, parsed))
    findings.extend(file_errors)
    from env_config_values import env_json_files

    dotenv_envs = sorted(
        set(required)
        | set(parsed)
        | {PurePosixPath(p).stem.lower() for p in env_json_files(all_names)}
    )
    dotenv_hits, dotenv_fixed, dotenv_candidates = dotenv_scan_state(
        root, all_names, dotenv_envs, tracked_paths=tracked
    )
    findings.extend(dotenv_hits)
    source_facts = collect_source_facts(root, all_names, all_texts, owners)
    live_targets = extract_hardcoded_targets(parsed)
    source_hits, hardcoded = evaluate_source_facts(
        source_facts, all_texts, live_targets
    )
    findings.extend(source_hits)
    stack_hits: list[str] = []
    backends: list[str] = []
    if stack:
        from local_stack import local_stack_findings, project_backends

        backends = project_backends(all_names)
        stack_hits = local_stack_findings(backends, all_names, all_texts)
        findings.extend(stack_hits)
    return _EnvScanState(
        findings,
        all_names,
        all_texts,
        declared,
        deployed,
        required,
        (dotenv_fixed, dotenv_candidates),
        (stack_hits, bool(backends)),
        SourceScan(source_facts, live_targets, source_hits, hardcoded),
    )


def _cached_env_state(
    root: Path,
    names: list[str] | None = None,
    texts: dict[str, str] | None = None,
    tracked: set[str] | None = None,
) -> _EnvScanState:
    from project_files import keep

    return keep(
        "references",
        ("env_config_state", str(root)),
        lambda: _scan_env_state(root, names, texts, True, tracked),
    )


def companion_env_findings(
    root: Path,
    base: str,
    changed_env: set[str],
    *,
    has_recorded: bool,
    blocking: Callable[[str], bool],
) -> tuple[list[str], list[str], list[HardcodedMatch], list[HardcodedMatch]] | None:
    """Return `(live, base_hits, live_hardcoded, base_hardcoded)` for a companion pre-debt env branch, or `None` when blocked or inactive on `base`."""
    state = _cached_env_state(root)
    stack_hits, backed = state.stack
    extra = _recording_hits(state) if backed else []
    live = [*state.live, *extra]
    dotenv_fixed, dotenv_candidates = state.dotenv_state
    if any(blocking(hit) for hit in live):
        return None
    base_already_active = state.declared is not None or bool(state.deployed)
    if not live and not has_recorded and base_already_active:
        return [], [], [], []
    from project_files import keep

    def compute_base() -> tuple[bool, list[str], list[HardcodedMatch]]:
        from env_config_values import env_json_files, load_base_envs

        paths = sorted(set(env_json_files(state.all_names)) | changed_env)
        present, base_parsed = load_base_envs(root, base, paths, ENV_NAME_RE.fullmatch)
        if not (present or base_already_active):
            return False, [], []
        if not live:
            return True, [], []
        from env_config_dotenv import variant_findings
        from env_config_scan import evaluate_source_facts, extract_hardcoded_targets

        base_dotenv_envs = sorted(
            set(state.required)
            | set(base_parsed)
            | {PurePosixPath(p).stem.lower() for p in present}
        )
        hits = [*dotenv_fixed, *variant_findings(dotenv_candidates, base_dotenv_envs)]
        base_targets = extract_hardcoded_targets(base_parsed)
        source_hits, base_hardcoded = (
            (state.source.hits, state.source.hardcoded)
            if base_targets == state.source.targets
            else evaluate_source_facts(
                state.source.facts, state.all_texts, base_targets
            )
        )
        hits.extend(source_hits)
        hits.extend([*stack_hits, *extra])
        return True, hits, base_hardcoded

    base_active, base_hits, base_hardcoded = keep(
        "references", ("base_companion_findings", str(root), base), compute_base
    )
    if not base_active:
        return None
    return live, base_hits, state.source.hardcoded, base_hardcoded


def _recording_hits(state: _EnvScanState) -> list[str]:
    from local_stack import recording_hits

    return recording_hits(state.all_names, state.all_texts)


def env_config_findings(
    root: Path,
    names: list[str] | None = None,
    texts: dict[str, str] | None = None,
    *,
    stack: bool = True,
    tracked: set[str] | None = None,
    recording: Callable[[], bool] | None = None,
) -> list[str]:
    """Run all whole-project HE-ENV-CONFIG checks; empty list when clean or inactive. The edit hook skips the local stack rules, which read the script, README and CI files; the read of the CI jobs' recording on failure stays out of the kept scan and runs only for a project with a backend, when `recording` is None or answers True."""
    if not stack:
        return _scan_env_state(root, names, texts, False, tracked)[0]
    state = _cached_env_state(root, names, texts, tracked)
    if state.stack[1] and (recording is None or recording()):
        return [*state.live, *_recording_hits(state)]
    return state.live


def _is_config_path(name: str) -> bool:
    from project_files import PACKAGE_MANIFESTS

    base = PurePosixPath(name).name
    low = base.lower()
    if name in {"hard-eng.gates.json", "trello.json", ENV_DIR} or name.startswith(
        f"{ENV_DIR}/"
    ):
        return True
    if base in {".gitignore", ".gitattributes"} or base in PACKAGE_MANIFESTS:
        return True
    return low == ".env" or low.startswith(".env.")


def _cached_repo_names(root: Path, changed: set[str]) -> list[str] | None:
    gm = sys.modules.get("generated_marks")
    if gm is None or (listed := gm.LISTINGS.get(root.resolve())) is None:
        return None
    all_set = gm.listed_paths(listed)
    if any(name not in all_set and (root / name).exists() for name in changed):
        return None
    return sorted(all_set)


def _quick_source_findings(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    changed: set[str],
    changed_sources: list[str],
) -> list[str]:
    from env_config_scan import is_exempt_source, scan_source_findings
    from env_config_values import env_json_files, flatten_json
    from whole_project import listed_names, text_files

    all_names = _cached_repo_names(root, changed)
    if all_names is None:
        all_names = listed_names(root)
    active, _, owners, early = activation_state(root, all_names)
    if early:
        return early
    if not active:
        return []
    needed = sorted(
        set(changed_sources)
        | set(env_json_files(all_names))
        | {name for name in all_names if not is_exempt_source(name)}
    )
    texts = text_files(root, needed)
    parsed: dict[str, FlatEnv] = {}
    for path in env_json_files(all_names):
        data, _ = load_env_json_file(root, path, texts.get(path))
        if data is not None:
            parsed[PurePosixPath(path).stem] = flatten_json(data)
    return scan_source_findings(root, all_names, texts, parsed, owners, added=added)


def _shifted_hardcoded_hits(
    root: Path, target: str, state: _EnvScanState, changed_env: list[str]
) -> list[str]:
    from env_config_scan import shifted_hardcoded_hits
    from env_config_values import env_json_files, load_base_envs

    paths = sorted(set(env_json_files(state.all_names)) | set(changed_env))
    _, base_parsed = load_base_envs(root, target, paths, ENV_NAME_RE.fullmatch)
    return shifted_hardcoded_hits(state.source, state.all_texts, base_parsed)


def env_config_quick_check(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    changed: set[str],
    base: str | None = None,
) -> None:
    """Fast quick-mode gate: full check on config edits, changed-line scan on source edits."""
    env_dir = root / ENV_DIR
    has_env_dir = env_dir.exists() or env_dir.is_symlink()
    has_shipping = read_env_policy(root, strict=False)[0]
    if not has_env_dir and not has_shipping:
        return
    state: _EnvScanState | None = None
    if any(_is_config_path(name) for name in changed):
        state = _scan_env_state(root, None, None, False, None)
        found = list(state.live)
    else:
        from env_config_scan import is_exempt_source

        changed_sources = [name for name in sorted(added) if not is_exempt_source(name)]
        found = (
            _quick_source_findings(root, added, changed, changed_sources)
            if changed_sources
            else []
        )
    if found and (root / "hard-eng.debt.json").is_file():
        from debt_rules import recorded_rules

        before_found = found
        found = [
            hit
            for _, hits in recorded_rules(
                root,
                [(ENV_CONFIG_HEADER, found)],
                added,
                base,
                changed,
                check_fixed=False,
            )
            for hit in hits
        ]
        if state is not None and base is not None:
            remaining = set(found)
            if any(
                " hard-codes " in hit and hit not in remaining for hit in before_found
            ):
                from debt_change import resolved_update_base
                from env_config_values import env_json_files

                if changed_env := env_json_files(sorted(changed)):
                    target = resolved_update_base(root, base)
                    found.extend(
                        hit
                        for hit in _shifted_hardcoded_hits(
                            root, target, state, changed_env
                        )
                        if hit not in remaining
                    )
    if found:
        raise ValueError(
            "\n".join([ENV_CONFIG_HEADER, *(f"  {item}" for item in found)])
        )


def env_config_command(root: Path) -> int:
    """CLI entry point for `python3 .hooks/hard-eng.py env-config`."""
    from env_config_dotenv import tracked_git_paths
    from env_config_values import escape_unsafe_chars
    from tool_setup import ensure_python_runtime
    from whole_project import listed_names, text_files

    ensure_python_runtime()

    names = listed_names(root)
    texts = text_files(root, project_names(root, names, legacy_hooks=False))
    active, _, _, early = activation_state(root, names, strict_policy_file=True)
    if early:
        print(
            "\n".join(
                escape_unsafe_chars(line)
                for line in [ENV_CONFIG_HEADER, *(f"  {item}" for item in early)]
            )
        )
        return 1
    tracked = tracked_git_paths(root)
    if not active and not deploy_environments(texts, tracked=tracked):
        print(
            "HE-ENV-CONFIG: inactive (no environments/ files and no shipping.environments)."
        )
        return 0
    if found := env_config_findings(root, names, texts, tracked=tracked):
        print(
            "\n".join(
                escape_unsafe_chars(line)
                for line in [ENV_CONFIG_HEADER, *(f"  {item}" for item in found)]
            )
        )
        return 1
    print("HE-ENV-CONFIG: clean.")
    return 0
