"""Fail-closed verification of a GitHub pull request and its delivery proof."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast
from urllib.parse import urlparse

from agent_hooks import reject_attribution
from gate_config import JsonValue
from project_files import KEPT, NIGHTLY_UNCONFIGURED, kept_text, parse_project_text

if TYPE_CHECKING:
    from delivered_wait import FailedCheck

REPOSITORY_NAME_PART = re.compile(r"[A-Za-z0-9_.-]+")
Delivery = TypedDict("Delivery", {"name": str, "command": list[str]})

ShippingPolicy = TypedDict(
    "ShippingPolicy",
    {
        "base": str,
        "checks": list[str],
        "ui_paths": list[str],
        "ui_library": list[str],
        "ci_seconds": float,
        "pre_push_seconds": float,
        "pre_push_mutation_seconds": float,
        "pre_push_checks": str,
        "delivery": list[Delivery],
    },
)


@dataclass(frozen=True)
class Shipment:
    root: Path
    plan: Path | None
    pr_url: str
    repository: str
    remote: str
    remote_url: str
    branch: str
    head_sha: str
    base: str
    merged_sha: str | None
    delivery_target: str
    review_bypass: bool = False
    rule_note: str | None = None
    method: str = "rebase"
    opened_at: str | None = None


class ShippingError(ValueError):
    pass


class PendingCheck(ShippingError):
    """A required check has not concluded yet; it has not failed."""

    def __init__(self, message: str, check: str) -> None:
        super().__init__(message)
        self.check = check


class NotOpen(ShippingError):
    """The ready proof refused a request that is not open; it keeps the request it read."""

    def __init__(self, noun: str, pull: _PullRequest) -> None:
        super().__init__(f"{noun} must be open and ready for review")
        self.pull = pull


_CONFIG_KEYS = {
    "base",
    "checks",
    "ui_paths",
    "ci_seconds",
    "pre_push_seconds",
    "delivery",
}
_OPTIONAL_KEYS = {
    "pre_push_mutation_seconds",
    "pre_push_checks",
    "ui_library",
    "forge",
    "environments",
    "config_owners",
}  # older policies lack them
_DELIVERY_KEYS = {"name", "command"}
_BRANCH_PARTS = re.compile(r"^[A-Za-z0-9._/-]+$")
_SHA = re.compile(r"^[0-9a-fA-F]{40}$")
_PR_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)/?$"
)
_GH_TIMEOUT = 30.0
_GIT_TIMEOUT = 30.0
FETCH_TIMEOUT = 120.0
_THREADS_QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){"
    "repository(owner:$owner,name:$name){pullRequest(number:$number){"
    "reviewThreads(first:100){totalCount nodes{isResolved}}}}}"
)


@dataclass(frozen=True)
class _PullRequest:
    state: str
    draft: bool
    head_ref: str
    head_sha: str
    head_repository: str
    base_ref: str
    base_repository: str
    body: str
    mergeable: bool | None
    mergeable_state: str | None
    merged: bool
    merged_at: str | None
    merge_commit_sha: str | None
    commits: int
    rebaseable: bool | None = field(compare=False)
    default_branch: str | None = field(default=None, compare=False)
    base_sha: str | None = field(default=None, compare=False)
    created_at: str | None = field(default=None, compare=False)
    stack: JsonValue = field(default=None, compare=False)


def _run(
    root: Path,
    executable: str,
    args: tuple[str, ...],
    timeout: float,
    env: dict[str, str] | None = None,
) -> str:
    try:
        result = subprocess.run(
            [executable, *args],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ShippingError(
            f"{executable} timed out after {timeout:g} seconds"
        ) from error
    except OSError as error:
        raise ShippingError(f"{executable} query unavailable") from error
    if result.returncode != 0:
        reason = result.stderr.strip().rpartition("\n")[2]
        raise ShippingError(f"{executable} query failed: {reason}".removesuffix(": "))
    return result.stdout


def git(root: Path, *args: str, timeout: float = _GIT_TIMEOUT) -> str:
    env = os.environ | {"PYTHONDONTWRITEBYTECODE": "1"}
    return _run(root, "git", args, timeout, env=env)


def gh(root: Path, *args: str) -> str:
    return _run(root, "gh", args, _GH_TIMEOUT)


def merge_settings(
    root: Path, repository: str, names: tuple[str, ...]
) -> dict[str, JsonValue]:
    return _object(
        _json(
            gh(root, "repo", "view", repository, "--json", ",".join(names)),
            "repository",
        ),
        "repository merge settings",
    )


def _json(text: str, description: str) -> JsonValue:
    try:
        value = json.loads(text)
    except (json.JSONDecodeError, TypeError) as error:
        raise ShippingError(f"{description} returned invalid JSON") from error
    return cast(JsonValue, value)


def _object(value: JsonValue, description: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise ShippingError(f"{description} must be an object")
    return value


def _text(mapping: dict[str, JsonValue], key: str, description: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ShippingError(f"{description} has no valid {key}")
    return value


def _optional_text(
    mapping: dict[str, JsonValue], key: str, description: str
) -> str | None:
    value = mapping.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ShippingError(f"{description} has invalid {key}")
    return value


def _sha(value: JsonValue, description: str) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ShippingError(f"{description} has invalid commit SHA")
    return value.lower()


def _repo(value: JsonValue, description: str) -> str:
    if not isinstance(value, str):
        raise ShippingError(f"{description} has no repository")
    owner, separator, name = value.partition("/")
    if (
        not separator
        or not owner
        or not name
        or "/" in name
        or not REPOSITORY_NAME_PART.fullmatch(owner)
        or not REPOSITORY_NAME_PART.fullmatch(name)
    ):
        raise ShippingError(f"{description} has an invalid repository")
    return f"{owner}/{name}".lower()


def _pr_url(pr_url: str) -> tuple[str, str, int]:
    match = _PR_URL.fullmatch(pr_url)
    if match is None:
        raise ShippingError("PR URL must be an https://github.com pull request URL")
    return match.group(1), match.group(2), int(match.group(3))


def _branch(value: str, description: str) -> str:
    if (
        not value
        or not _BRANCH_PARTS.fullmatch(value)
        or value.startswith("-")
        or ".." in value
        or "@{" in value
        or value.endswith(("/", ".", ".lock"))
    ):
        raise ShippingError(f"{description} is not a safe branch name")
    return value


def _number(value: JsonValue, description: str, zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ShippingError(f"{description} must be a positive number")
    try:
        number = float(value)
    except OverflowError as error:
        raise ShippingError(f"{description} must be a positive number") from error
    if not math.isfinite(number) or number < 0 or (number == 0 and not zero):
        raise ShippingError(f"{description} must be a positive number")
    return number


def _strings(value: JsonValue, description: str, required: bool = False) -> list[str]:
    if (
        not isinstance(value, list)
        or (required and not value)
        or any(not isinstance(item, str) or not item.strip() for item in value)
    ):
        raise ShippingError(f"{description} must be strings")
    return cast(list[str], value)


def _check_names(value: JsonValue) -> list[str]:
    names = _strings(value, "shipping checks", required=True)
    if len(set(names)) != len(names):
        raise ShippingError("shipping checks must be unique")
    return names


def _delivery_entries(value: JsonValue) -> list[Delivery]:
    if not isinstance(value, list):
        raise ShippingError("shipping delivery must be a list")
    commands: list[Delivery] = []
    names: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != _DELIVERY_KEYS:
            raise ShippingError("shipping delivery entries need name and command")
        name = item["name"]
        command = item["command"]
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ShippingError("shipping delivery entries are malformed")
        if (
            not isinstance(command, list)
            or not command
            or any(not isinstance(arg, str) for arg in command)
        ):
            raise ShippingError("shipping delivery entries are malformed")
        args = cast(list[str], command)
        if not args[0].strip():
            raise ShippingError("shipping delivery entries are malformed")
        names.add(name)
        commands.append({"name": name, "command": args})
    return commands


_NEWER_KEYS_OK: ContextVar[bool] = ContextVar("newer_policy_keys_ok", default=False)


@contextmanager
def reading_newer_policy_keys() -> Generator[None]:
    """Skip policy keys this release does not know, for a step that proves only a merge, such as cleanup run from a checkout older than the task."""
    token = _NEWER_KEYS_OK.set(True)
    try:
        yield
    finally:
        _NEWER_KEYS_OK.reset(token)


def _policy(raw: dict[str, JsonValue]) -> ShippingPolicy:
    if _NEWER_KEYS_OK.get():
        raw = {key: raw[key] for key in raw if key in _CONFIG_KEYS | _OPTIONAL_KEYS}
    if not _CONFIG_KEYS <= set(raw) <= _CONFIG_KEYS | _OPTIONAL_KEYS:
        raise ShippingError("shipping policy has unknown or missing keys")
    if "forge" in raw and raw["forge"] not in ("github", "gitlab"):
        raise ShippingError('shipping forge must be "github" or "gitlab"')
    if "environments" in raw or "config_owners" in raw:
        from env_config import validate_shipping_env_keys

        validate_shipping_env_keys(raw)
    if not isinstance(raw["base"], str):
        raise ShippingError("shipping base must be a string")
    return {
        "base": _branch(raw["base"], "shipping base"),
        "checks": _check_names(raw["checks"]),
        "ui_paths": _strings(raw["ui_paths"], "shipping ui_paths"),
        "ui_library": _strings(raw.get("ui_library", []), "shipping ui_library"),
        "ci_seconds": _number(raw["ci_seconds"], "shipping ci_seconds"),
        "pre_push_seconds": _number(
            raw["pre_push_seconds"], "shipping pre_push_seconds"
        ),
        # Zero skips the mutation report; the default caps it at two minutes.
        "pre_push_mutation_seconds": _number(
            raw.get("pre_push_mutation_seconds", 120), "pre_push_mutation_seconds", True
        ),
        "pre_push_checks": _pre_push_checks(raw.get("pre_push_checks", "local")),
        "delivery": _delivery_entries(raw["delivery"]),
    }


def _pre_push_checks(value: JsonValue) -> str:
    if value not in ("local", "ci"):
        raise ShippingError('shipping pre_push_checks must be "local" or "ci"')
    return cast(str, value)


def load_policy(
    root: Path, required: bool = True, *, nightly: bool = True
) -> ShippingPolicy | None:
    """Load and strictly validate the existing project's shipping policy."""
    records = KEPT.get("records")
    key = ("policy" if nightly else "policy_without_nightly", str(root))
    if records is not None and key in records:
        cached = cast(ShippingPolicy | None, records[key])
        if cached is not None or not required:
            return cached
    path = root / "hard-eng.gates.json"
    if not path.is_file():
        if required:
            raise ShippingError("hard-eng.gates.json is required for shipping")
        return None
    try:
        payload = parse_project_text(kept_text(path), "hard-eng.gates.json")
    except (OSError, ValueError) as error:
        raise ShippingError(str(error)) from error
    policy = _policy_block(payload, required)
    if nightly and NIGHTLY_UNCONFIGURED[0] is not root:
        if "nightly_e2e" not in payload:
            NIGHTLY_UNCONFIGURED[0] = root
        else:
            from project_files import register_nightly

            register_nightly(root, payload["nightly_e2e"], once=True)
    if records is not None:
        records[key] = policy
    return policy


def _policy_block(payload: object, required: bool) -> ShippingPolicy | None:
    if not isinstance(payload, dict):
        raise ShippingError("hard-eng.gates.json must be an object")
    if "shipping" not in payload:
        if required:
            raise ShippingError(
                "shipping policy is required. Add a `shipping` block to hard-eng.gates.json; the block is described in .agents/skills/he-ship/references/checks.md"
            )
        return None
    if not isinstance(raw := payload["shipping"], dict):
        raise ShippingError("shipping policy must be an object")
    return _policy(cast(dict[str, JsonValue], raw))


def pushed_policy(root: Path, revision: str) -> ShippingPolicy:
    """The shipping policy that the pushed commit holds, not the one in the working tree."""
    short = revision[:12]
    try:
        text = git(root, "cat-file", "blob", f"{revision}:hard-eng.gates.json")
    except ShippingError:
        text = None
    policy = None
    if text is not None:
        try:
            policy = _policy_block(
                parse_project_text(text, "hard-eng.gates.json"), False
            )
        except ValueError as error:
            raise ShippingError(
                f"Pushed commit {short} has an invalid hard-eng.gates.json: {error}; fix it, commit it and push again."
            ) from error
    if policy is None:
        raise ShippingError(
            f"Pushed commit {short} has no shipping policy in hard-eng.gates.json; add the shipping block (.agents/skills/he-ship/references/checks.md), commit it and push again."
        )
    return policy


def _pull(root: Path, owner: str, name: str, number: int) -> _PullRequest:
    endpoint = f"repos/{owner}/{name}/pulls/{number}"
    value = _json(gh(root, "api", endpoint), "PR query")
    data = _object(value, "PR response")
    head = _object(data.get("head"), "PR head")
    base = _object(data.get("base"), "PR base")
    mergeable = data.get("mergeable")
    if mergeable is not None and not isinstance(mergeable, bool):
        raise ShippingError("PR mergeability is invalid")
    draft = data.get("draft")
    if not isinstance(draft, bool):
        raise ShippingError("PR draft state is invalid")
    merged = data.get("merged")
    if not isinstance(merged, bool):
        raise ShippingError("PR merged state is invalid")
    body = data.get("body")
    if body is None:
        body = ""
    if not isinstance(body, str):
        raise ShippingError("PR body is invalid")
    commits = data.get("commits")
    if not isinstance(commits, int) or isinstance(commits, bool):
        raise ShippingError("PR commit count is invalid")
    rebaseable = data.get("rebaseable")
    if rebaseable is not None and not isinstance(rebaseable, bool):
        raise ShippingError("PR rebaseability is invalid")
    return _PullRequest(
        state=_text(data, "state", "PR"),
        draft=draft,
        head_ref=_branch(_text(head, "ref", "PR head"), "PR head"),
        head_sha=_sha(head.get("sha"), "PR head"),
        head_repository=_repo(
            _object(head.get("repo"), "PR head repository").get("full_name"),
            "PR head repository",
        ),
        base_ref=_branch(_text(base, "ref", "PR base"), "PR base"),
        base_repository=_repo(
            _object(base.get("repo"), "PR base repository").get("full_name"),
            "PR base repository",
        ),
        body=body,
        mergeable=mergeable,
        mergeable_state=_optional_text(data, "mergeable_state", "PR"),
        merged=merged,
        merged_at=_optional_text(data, "merged_at", "PR"),
        merge_commit_sha=(
            None
            if data.get("merge_commit_sha") is None
            else _sha(data.get("merge_commit_sha"), "PR merge")
        ),
        commits=commits,
        rebaseable=rebaseable,
        default_branch=_optional_text(
            _object(base.get("repo"), "PR base repository"),
            "default_branch",
            "PR base repository",
        ),
        base_sha=(
            None if base.get("sha") is None else _sha(base.get("sha"), "PR base")
        ),
        created_at=_optional_text(data, "created_at", "PR"),
        stack=data.get("stack"),
    )


def _page_sequence(value: JsonValue, key: str, description: str) -> list[JsonValue]:
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, list):
        raise ShippingError(f"{description} pagination is invalid")
    if not value:
        return []
    if all(isinstance(item, list) for item in value):
        return value
    if all(isinstance(item, dict) and key in item for item in value):
        return value
    if all(isinstance(item, dict) for item in value):
        return [value]
    raise ShippingError(f"{description} pagination is invalid")


def _pages(value: JsonValue, key: str, description: str) -> list[JsonValue]:
    pages = _page_sequence(value, key, description)
    output: list[JsonValue] = []
    totals: list[int] = []
    for page in pages:
        if isinstance(page, list):
            items: JsonValue = page
        else:
            if not isinstance(page, dict):
                raise ShippingError(f"{description} pagination is invalid")
            if page.get("truncated") is True or page.get("incomplete_results") is True:
                raise ShippingError(f"{description} response is truncated")
            items = page.get(key)
            total = page.get("total_count")
            if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
                totals.append(total)
        if not isinstance(items, list):
            raise ShippingError(f"{description} response has no {key}")
        output.extend(items)
    if totals and len(output) < max(totals):
        raise ShippingError(f"{description} pagination is incomplete")
    return output


def _api_items(
    root: Path, endpoint: str, key: str, description: str
) -> list[dict[str, JsonValue]]:
    value = _json(gh(root, "api", "--paginate", "--slurp", endpoint), description)
    items = _pages(value, key, description)
    if any(not isinstance(item, dict) for item in items):
        raise ShippingError(f"{description} contains an invalid item")
    return cast(list[dict[str, JsonValue]], items)


def _timestamp(value: JsonValue, description: str) -> float:
    if not isinstance(value, str) or not value.strip():
        raise ShippingError(f"{description} has no timestamp")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ShippingError(f"{description} has an invalid timestamp") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _run_identity(run: dict[str, JsonValue], field: str) -> int:
    run_id = run.get(field)
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise ShippingError("required check has no valid run identity")
    return run_id


def newest_run(
    runs: list[dict[str, JsonValue]], field: str = "id"
) -> dict[str, JsonValue]:
    """The run with the largest identity; the newest run of a check decides."""
    return max(runs, key=lambda run: _run_identity(run, field))


def _check_revision(run: dict[str, JsonValue], revision: str) -> None:
    value = run.get("head_sha")
    if not isinstance(value, str) or value.lower() != revision:
        raise ShippingError("required check is stale")


def _pending(
    root: Path, repository: str, run: dict[str, JsonValue], budget: float, explain: bool
) -> PendingCheck:
    note = ""
    if explain and run.get("status") == "queued":
        from ci_usage import queue_note

        note = queue_note(root, repository, run, budget)
    name = str(run["name"])
    return PendingCheck(f"required check has not completed: {name}{note}", name)


def _push_runs(
    root: Path, repository: str, revision: str, base: str
) -> list[dict[str, JsonValue]]:
    endpoint = (
        f"repos/{repository}/actions/runs?head_sha={revision}&event=push&per_page=100"
    )
    runs = _api_items(root, endpoint, "workflow_runs", "push runs query")
    return [run for run in runs if run.get("head_branch") == base]


def _run_state(run: dict[str, JsonValue]) -> tuple[str, bool, bool]:
    label = f"'{run.get('name')}' run {run.get('id')}"
    return label, run.get("status") == "completed", run.get("conclusion") == "cancelled"


def _from_push(
    candidates: list[dict[str, JsonValue]], suites: set[int]
) -> list[dict[str, JsonValue]]:
    pushed = [
        item
        for item in candidates
        if isinstance(suite := item.get("check_suite"), dict)
        and suite.get("id") in suites
    ]
    return pushed or candidates


def _checks(
    root: Path,
    repository: str,
    revision: str,
    policy: ShippingPolicy,
    explain: bool,
    *,
    completed_only: bool = False,
    push_only: bool = False,
    branch: str | None = None,
    allowed_suites: set[int] | None = None,
) -> None:
    endpoint = (
        f"repos/{repository}/commits/{revision}/check-runs?per_page=100&filter=all"
    )
    items = _api_items(root, endpoint, "check_runs", "check-runs query")
    by_name: dict[str, list[dict[str, JsonValue]]] = {
        name: [] for name in policy["checks"]
    }
    for item in items:
        name = item.get("name")
        finished = item.get("status") == "completed" and (
            item.get("conclusion") != "cancelled"
        )
        if (
            isinstance(name, str)
            and name in by_name
            and (finished or not completed_only)
        ):
            by_name[name].append(item)
    base = branch or policy["base"]
    runs = _push_runs(root, repository, revision, base) if push_only else []
    suites = {
        suite for run in runs if isinstance(suite := run.get("check_suite_id"), int)
    }
    waiting: PendingCheck | None = None
    failed: FailedCheck | None = None
    running: PendingCheck | None = None
    judged = list(by_name.items())
    if allowed_suites is not None:
        from ci_usage import own_then_newest

        judged = own_then_newest(by_name, allowed_suites)
    for name, candidates in judged:
        run = newest_run(_from_push(candidates, suites)) if candidates else {}
        stopped = push_only and run.get("conclusion") == "cancelled"
        if not candidates or stopped:
            from delivered_wait import held

            states = [_run_state(found) for found in runs]
            waiting = held(waiting, name, states, stopped)
            continue
        if run.get("truncated") is True or (
            isinstance(run.get("output"), dict)
            and run["output"].get("truncated") is True
        ):
            raise ShippingError(f"required check truncated: {name}")
        _check_revision(run, revision)
        if run.get("status") != "completed":
            running = running or _pending(
                root, repository, run, policy["ci_seconds"], explain
            )
            waiting = waiting or running
            continue
        finished = _finished_check(run, name, policy["ci_seconds"])
        failed = failed or finished
    raise_first(failed, waiting, running)


def raise_first(
    failed: FailedCheck | None,
    waiting: PendingCheck | None,
    running: PendingCheck | None,
) -> None:
    """A failure comes first and carries a check still running beside it, which can still end skipped; then a missing, cancelled or running check."""
    if failed is not None:
        failed.running = running
        raise failed
    if waiting is not None:
        raise waiting


def _finished_check(
    run: dict[str, JsonValue], name: str, budget: float
) -> FailedCheck | None:
    if run.get("conclusion") == "skipped":
        raise ShippingError(
            f"required check was skipped; gate its steps, not the job: {name}"
        )
    if run.get("conclusion") in ("failure", "timed_out"):
        from delivered_wait import FailedCheck

        return FailedCheck(name)
    if run.get("conclusion") != "success":
        raise ShippingError(f"required check is not successful: {name}")
    started = _timestamp(run.get("started_at"), f"check {name}")
    completed = _timestamp(run.get("completed_at"), f"check {name}")
    duration = completed - started
    if duration < 0 or duration > budget:
        raise ShippingError(f"required check is outside the CI budget: {name}")
    return None


def passed_branch_point(root: Path) -> str | None:
    """The shipping-base commit HEAD left, when its required checks passed in CI."""
    from forge import detect_forge
    from plans import default_branch_point

    try:
        policy = load_policy(root, required=False)
        point = default_branch_point(root)
        if policy is None or point is None:
            return None
        if detect_forge(root) == "gitlab":
            from gitlab_ship import gitlab_passed_branch_point

            return point if gitlab_passed_branch_point(root, point, policy) else None
        remote = git(root, "remote", "get-url", "origin").strip()
        _checks(root, origin_repository(remote), point, policy, False)
    except ShippingError:
        return None
    return point


def _root_and_branch(root: Path) -> tuple[Path, str, str]:
    resolved = root.resolve()
    actual = Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve()
    if actual != resolved:
        raise ShippingError("shipping root is not the repository checkout")
    try:
        branch = git(root, "symbolic-ref", "--quiet", "--short", "HEAD").strip()
    except ShippingError:
        branch = ""
    head = _sha(git(root, "rev-parse", "HEAD").strip(), "local checkout")
    return resolved, branch, head


def origin_repository(remote_url: str) -> str:
    value = remote_url
    if value.startswith("git@github.com:"):
        location = value.removeprefix("git@github.com:")
    else:
        parsed = urlparse(value)
        if parsed.scheme not in {"https", "ssh"} or parsed.hostname != "github.com":
            raise ShippingError("origin must be a GitHub remote")
        location = parsed.path.lstrip("/")
    location = location.removesuffix(".git").strip("/")
    return _repo(location, "origin")


def _clean(root: Path) -> None:
    status = git(root, "status", "--porcelain", "-uall", "--ignore-submodules=none")
    names = [line[3:] for line in status.splitlines()]
    if names:
        more = f" and {len(names) - 5} more" if len(names) > 5 else ""
        raise ShippingError(
            "shipping requires a clean task checkout; these files changed: "
            + ", ".join(names[:5])
            + more
        )


def _remote_sha(root: Path, base: str, remote_url: str) -> str:
    ref = f"refs/heads/{base}"
    output = git(root, "ls-remote", "--heads", remote_url, ref).strip()
    rows = [line.split() for line in output.splitlines() if line.strip()]
    if len(rows) != 1 or len(rows[0]) < 2 or rows[0][1] != ref:
        raise ShippingError("current remote base is unavailable")
    return _sha(rows[0][0], "current remote base")


def remote_ref(name: str) -> str:
    return f"refs/remotes/origin/{name}"


def _fetch_remote_base(root: Path, base: str, remote_url: str, *others: str) -> str:
    specs = [f"refs/heads/{name}:{remote_ref(name)}" for name in (base, *others)]
    fetch = ("fetch", "--no-tags", remote_url, *specs)
    try:
        git(root, *fetch, timeout=FETCH_TIMEOUT)
    except ShippingError as error:
        if error.__cause__ is not None:
            raise
        # A fetch in a linked worktree can move the shared ref in between.
        git(root, *fetch, timeout=FETCH_TIMEOUT)
    return remote_ref(base)


def _remote_base(root: Path, base: str, remote_url: str) -> str:
    expected = _remote_sha(root, base, remote_url)
    _fetch_remote_base(root, base, remote_url)
    current = _remote_sha(root, base, remote_url)
    if current != expected:
        raise ShippingError("remote base changed during verification")
    return current


def _delivered(root: Path, pull: _PullRequest, base: str, remote_url: str) -> str:
    if pull.state != "closed" or not pull.merged or pull.merged_at is None:
        raise ShippingError("PR is not confirmed merged")
    if pull.merge_commit_sha is None:
        raise ShippingError("merged PR has no merge commit")
    remote_base = _remote_base(root, base, remote_url)
    try:
        git(root, "merge-base", "--is-ancestor", pull.merge_commit_sha, remote_base)
    except ShippingError as error:
        raise ShippingError(
            "merge commit is not reachable from current remote base"
        ) from error
    return pull.merge_commit_sha


def _complete_nodes(value: JsonValue) -> list[dict[str, JsonValue]] | None:
    nodes = value.get("nodes") if isinstance(value, dict) else None
    if not isinstance(value, dict) or not isinstance(nodes, list):
        return None
    if value.get("totalCount") != len(nodes):
        return None
    return [node for node in nodes if isinstance(node, dict)]


def _graphql_pull(
    root: Path, owner: str, name: str, number: int, query: str
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """The query's data and its pull request object."""
    fields = [f"owner={owner}", f"name={name}", f"number={number}"]
    flags = [part for field in fields for part in ("-F", field)]
    value = _json(gh(root, "api", "graphql", *flags, "-f", f"query={query}"), "query")
    data = _object(_object(value, "review response").get("data"), "review data")
    repository = _object(data.get("repository"), "review repository")
    return data, _object(repository.get("pullRequest"), "review PR")


def _compare(root: Path, repository: str, base: str, head: str) -> dict[str, JsonValue]:
    endpoint = f"repos/{repository}/compare/{base}...{head}"
    return _object(_json(gh(root, "api", endpoint), "base comparison"), "base")


def _current_with_base(
    root: Path, identity: tuple[str, str, int], pull: _PullRequest, shipping_base: str
) -> None:
    from ship_record import route

    if route(root, pull, shipping_base) in ("release", "join"):
        return
    repository, base = "/".join(identity[:2]), pull.base_ref
    behind = _compare(root, repository, base, pull.head_sha).get("behind_by")
    if type(behind) is not int:
        raise ShippingError("PR comparison with its base is invalid")
    if behind:
        raise ShippingError(
            f"PR is {behind} commit(s) behind {base}; rebase on it, push and rerun the checks"
        )


def _ready_state(
    root: Path,
    pull: _PullRequest,
    policy: ShippingPolicy,
    branch: str,
    local_head: str,
    identity: tuple[str, str, int],
) -> bool:
    """Verify the open PR; True when only an author-unsatisfiable review blocks it."""
    from review_bypass import merge_bypass
    from ship_actions import require_checkout
    from ship_record import route
    from ship_scope import ready_threads_and_text, run_parallel_when

    require_checkout(root, pull, "PR", branch, local_head)
    if branch == policy["base"] and pull.base_ref == policy["base"]:
        raise ShippingError("shipping requires a task branch distinct from base")
    found = route(root, pull, policy["base"])
    needs_rebase_check = pull.rebaseable is False and found is None
    run_parallel_when(
        not needs_rebase_check,
        lambda: _current_with_base(root, identity, pull, policy["base"]),
        lambda: ready_threads_and_text(root, pull, identity, found, needs_rebase_check),
    )
    return merge_bypass(root, identity, pull, policy)


def verify(root: Path, plan: Path | None, pr_url: str, stage: str) -> Shipment:
    from forge import verify_forge_match

    if verify_forge_match(root, pr_url):
        from gitlab_ship import verify_gitlab

        return verify_gitlab(root, plan, pr_url, stage)
    return _verify_github(root, plan, pr_url, stage)


def _verify_github(root: Path, plan: Path | None, pr_url: str, stage: str) -> Shipment:
    from ship_record import base_matches, merge_method
    from ship_scope import resolve_scope, verify_stage_files_and_checks

    if stage not in {"ready", "delivered"}:
        raise ShippingError("shipping stage must be ready or delivered")
    policy = cast(ShippingPolicy, load_policy(root, required=True))
    owner, name, number = _pr_url(pr_url)
    resolved_root, branch, local_head = _root_and_branch(root)
    origin_url = git(root, "remote", "get-url", "origin").strip()
    repository = origin_repository(origin_url)
    url = f"https://github.com/{owner}/{name}/pull/{number}"
    if repository != f"{owner}/{name}".lower():
        raise ShippingError("PR URL repository does not match origin")
    _clean(resolved_root)
    resolved_plan, target, pull = resolve_scope(
        resolved_root,
        plan,
        policy,
        lambda: _pull(resolved_root, owner, name, number),
        stage == "ready",
    )
    reject_attribution(resolved_root, "pr", pull.body, "PR body", ShippingError)
    if not base_matches(resolved_root, pull, policy["base"]):
        raise ShippingError("PR base branch does not match shipping policy")
    if pull.base_repository != repository or pull.head_repository != repository:
        raise ShippingError("PR repository or head repository does not match origin")
    from review_bypass import Noted, branch_rule_note

    review_bypass, identity = False, (owner, name, number)
    rule_note = (
        branch_rule_note(resolved_root, policy, identity, pull.base_ref)
        if stage == "ready"
        else None
    )
    with Noted(rule_note):
        if stage == "ready":
            review_bypass = _ready_state(
                resolved_root, pull, policy, branch, local_head, identity
            )
            revision, merged_sha = pull.head_sha, None
        else:
            revision = _delivered(resolved_root, pull, pull.base_ref, origin_url)
            merged_sha = revision

        verify_stage_files_and_checks(
            resolved_root,
            pull,
            identity,
            policy,
            resolved_plan,
            stage,
            repository,
            revision,
            merged_sha,
            origin_url,
        )
        if stage == "delivered" and target == "Deploy":
            from delivered_wait import delivery

            delivery(resolved_root, policy, revision, url, pull.base_ref, origin_url)
        current = _pull(resolved_root, owner, name, number)
        if current != pull:
            raise ShippingError("PR changed during shipping verification")
    method = merge_method(resolved_root, repository, pull, policy["base"])
    return Shipment(
        resolved_root,
        resolved_plan,
        url,
        f"{owner}/{name}",
        "origin",
        origin_url,
        pull.head_ref,
        pull.head_sha,
        policy["base"],
        merged_sha,
        target,
        review_bypass,
        rule_note,
        method,
        pull.created_at,
    )
