"""GitLab support for update-pr, ci-usage, reused-MR check skipping, and idle-branch tidying."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, unquote

from forge import (
    gitlab_ci_api_json,
    gitlab_origin,
    glab,
    glab_api_items,
    glab_api_json,
    glab_failure,
    glab_host_args,
    glab_host_env,
    glab_read,
    glab_repo_arg,
    is_gitlab_ci,
    parse_gitlab_mr_url,
    project_api_path,
)
from gate_config import JsonValue
from shipping import ShippingError, ShippingPolicy, _sha, git

if TYPE_CHECKING:
    from collections.abc import Callable

GITLAB_FAILED = frozenset(("failed", "canceled"))
GITLAB_SKIPPED = frozenset(("skipped", "manual"))
GITLAB_PENDING = frozenset(
    (
        "created",
        "waiting_for_resource",
        "preparing",
        "pending",
        "running",
        "scheduled",
        "waiting_for_callback",
        "canceling",
    )
)


def gitlab_open_mr(
    root: Path, update_branch: str, base: str | None = None
) -> dict[str, JsonValue] | None:
    """Return the open same-project hard-eng/update MR matching base (if given), or None."""
    host, project = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    enc = project_api_path(project)
    endpoint = (
        f"projects/{enc}/merge_requests?state=opened"
        f"&source_branch={quote(update_branch, safe='')}"
        + (f"&target_branch={quote(base, safe='')}" if base else "")
    )
    rows = glab_api_items(root, endpoint, "update MR query", hostname=host)
    for row in rows:
        if row.get("source_project_id") == row.get("target_project_id") and (
            base is None or row.get("target_branch") == base
        ):
            return row
    return None


def _numeric_id(entry: dict[str, JsonValue]) -> int:
    raw = entry.get("id")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else 0


def _latest_jobs_by_name(
    jobs: list[dict[str, JsonValue]],
) -> dict[str, dict[str, JsonValue]]:
    by_name: dict[str, dict[str, JsonValue]] = {}
    for job in jobs:
        name = job.get("name")
        if isinstance(name, str):
            prev = by_name.get(name)
            if prev is None or _numeric_id(job) > _numeric_id(prev):
                by_name[name] = job
    return by_name


def _mr_newest_pipeline_jobs(
    root: Path, host: str, project: str, iid: int, head: str
) -> tuple[dict[str, JsonValue], list[dict[str, JsonValue]]] | None:
    from gitlab_ship import matching_mr_pipelines

    matched, _ = matching_mr_pipelines(root, host, project, iid, head)
    if not matched:
        return None
    newest = max(matched, key=_numeric_id)
    enc = project_api_path(project)
    jobs = glab_api_items(
        root,
        f"projects/{enc}/pipelines/{newest['id']}/jobs?include_retried=true",
        "MR pipeline jobs",
        hostname=host,
    )
    return newest, jobs


def _mr_pipeline_jobs(
    root: Path, host: str, project: str, iid: int, head: str
) -> list[dict[str, JsonValue]] | None:
    found = _mr_newest_pipeline_jobs(root, host, project, iid, head)
    return found[1] if found is not None else None


def _mr_head_target(
    root: Path, mr: dict[str, JsonValue]
) -> tuple[str, str, int, str] | None:
    host, project = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    iid = mr.get("iid")
    head = str(mr.get("sha") or "").lower()
    if not isinstance(iid, int) or isinstance(iid, bool) or not head:
        return None
    return host, project, iid, head


def _gitlab_mr_jobs(
    root: Path, mr: dict[str, JsonValue]
) -> dict[str, dict[str, JsonValue]] | None:
    target = _mr_head_target(root, mr)
    if target is None:
        return None
    jobs = _mr_pipeline_jobs(root, *target)
    return _latest_jobs_by_name(jobs) if jobs is not None else None


def gitlab_mr_check_state(
    root: Path,
    mr: dict[str, JsonValue],
    required: list[str] | None = None,
) -> str:
    """Return 'passing', 'pending', or 'failing' for a GitLab update MR."""
    by_name = _gitlab_mr_jobs(root, mr)
    if by_name is None:
        return "pending"
    entries = list(by_name.values())
    req_set = set(required or [])
    if any(
        e.get("status") in GITLAB_FAILED
        and (e.get("allow_failure") is not True or e.get("name") in req_set)
        for e in entries
    ):
        return "failing"
    named = (
        [by_name[name] for name in required if name in by_name] if required else entries
    )
    if required and any(
        e.get("status") in GITLAB_SKIPPED or e.get("allow_failure") is True
        for e in named
    ):
        return "failing"
    pending = not entries or (bool(required) and len(named) < len(req_set))
    if any(e.get("status") in GITLAB_PENDING for e in entries):
        pending = True
    if not pending and not any(e.get("status") == "success" for e in named):
        return "pending"
    return "pending" if pending else "passing"


_FORBIDDEN_SHARD_KEYS = frozenset(
    ("rules", "when", "only", "except", "allow_failure", "extends")
)


def gitlab_sharded_hard_eng_prereqs(
    tree: Path,
) -> tuple[frozenset[str], frozenset[str]] | None:
    """Prerequisite and allowed pipeline job names for the managed sharded `hard-eng` aggregate job in `tree`, or None unless proven from a managed sharded `.gitlab-ci.yml` and `hard-eng.gates.json`."""
    from gate_config import parse_config
    from gitlab_ci import (
        GITLAB_CI_FILE,
        GITLAB_MANAGED_MARKER,
        _parse_pipeline,
        gitlab_job_items,
    )
    from shards import shard_count

    ci_path = tree / GITLAB_CI_FILE
    gates_path = tree / "hard-eng.gates.json"
    if (
        not ci_path.is_file()
        or ci_path.is_symlink()
        or not gates_path.is_file()
        or gates_path.is_symlink()
    ):
        return None
    text = ci_path.read_text()
    if not text.startswith(GITLAB_MANAGED_MARKER):
        return None
    shards = shard_count(
        parse_config(gates_path.read_text(), require_impact_review=False)
    )
    if shards < 2:
        return None
    try:
        data = _parse_pipeline(text)
    except (ImportError, TypeError, ValueError):
        return None
    if "default" in data or "include" in data:
        return None
    managed = ("hard-eng-checks", "hard-eng-tests", "hard-eng")
    jobs: dict[str, dict[object, object]] = {}
    for name in managed:
        raw = data.get(name)
        if not isinstance(raw, dict) or (_FORBIDDEN_SHARD_KEYS & set(raw)):
            return None
        jobs[name] = raw
    if (
        "needs" in jobs["hard-eng-checks"]
        or "needs" in jobs["hard-eng-tests"]
        or jobs["hard-eng-tests"].get("parallel") != shards
        or isinstance(jobs["hard-eng-tests"].get("parallel"), bool)
        or jobs["hard-eng"].get("needs") != ["hard-eng-checks", "hard-eng-tests"]
    ):
        return None
    prereqs = frozenset(
        {
            "hard-eng-checks",
            *(f"hard-eng-tests {i}/{shards}" for i in range(1, shards + 1)),
        }
    )
    extra_jobs = {k for k, _ in gitlab_job_items(data)} - set(managed)
    return prereqs, prereqs | {"hard-eng"} | extra_jobs


def _uses_default_gitlab_ci(root: Path, host: str, project: str) -> bool:
    info = glab_api_json(
        root, f"projects/{project_api_path(project)}", "project settings", hostname=host
    )
    if not isinstance(info, dict):
        return False
    config_path = info.get("ci_config_path")
    return config_path is None or config_path in {"", ".gitlab-ci.yml"}


def _sharded_prereqs_failed(
    root: Path,
    host: str,
    project: str,
    by_name: dict[str, dict[str, JsonValue]],
    sharded: tuple[frozenset[str], frozenset[str]] | None,
) -> bool:
    if sharded is None:
        return False
    prereqs_names, allowed_jobs = sharded
    job_names = set(by_name)
    if not prereqs_names <= job_names or not job_names <= allowed_jobs:
        return False
    prereqs = [by_name[name] for name in prereqs_names]
    if any(
        job.get("allow_failure") is True
        or job.get("status") not in {"success", "failed"}
        for job in prereqs
    ):
        return False
    return any(job.get("status") == "failed" for job in prereqs) and (
        _uses_default_gitlab_ci(root, host, project)
    )


def _required_jobs_ok(
    root: Path,
    host: str,
    project: str,
    by_name: dict[str, dict[str, JsonValue]],
    req_set: set[str],
    sharded_prereqs: tuple[frozenset[str], frozenset[str]] | None,
) -> bool:
    if not req_set <= set(by_name):
        return False
    for name in req_set:
        job = by_name[name]
        status = job.get("status")
        if job.get("allow_failure") is True:
            return False
        if status not in {"success", "failed"} and not (
            name == "hard-eng"
            and status == "skipped"
            and _sharded_prereqs_failed(root, host, project, by_name, sharded_prereqs)
        ):
            return False
    return True


def gitlab_mr_failed_jobs(
    root: Path,
    mr: dict[str, JsonValue],
    required: list[str] | None = None,
    sharded_prereqs: tuple[frozenset[str], frozenset[str]] | None = None,
) -> set[str] | None:
    """Failed (not canceled) job names on the MR's newest non-canceled head pipeline; None when passing, pending, or any required job is missing, canceled, skipped, or allow_failure (excusing a proven managed sharded `hard-eng` aggregate only when GitLab runs `.gitlab-ci.yml`, every pipeline job is declared there, every prerequisite shard completed without skip/cancel, and at least one failed)."""
    target = _mr_head_target(root, mr)
    if target is None:
        return None
    found = _mr_newest_pipeline_jobs(root, *target)
    if found is None or found[0].get("status") == "canceled":
        return None
    by_name = _latest_jobs_by_name(found[1])
    req_set = set(required or [])
    if req_set and not _required_jobs_ok(
        root, target[0], target[1], by_name, req_set, sharded_prereqs
    ):
        return None
    failed = {
        name
        for name, job in by_name.items()
        if job.get("status") == "failed" and job.get("allow_failure") is not True
    }
    return failed or None


def gitlab_base_failed_jobs(root: Path, base: str, tip: str) -> set[str]:
    """Failed (not canceled) job names on the newest non-canceled push pipeline for `tip` on `base`."""
    from gitlab_ship import _pipelines_for_revision

    host, project = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    enc = project_api_path(project)
    pipelines, _ = _pipelines_for_revision(
        root, host, project, tip, push_only=True, branch=base
    )
    candidates = [
        pipeline
        for pipeline in pipelines
        if _numeric_id(pipeline) > 0 and pipeline.get("status") != "canceled"
    ]
    if not candidates:
        return set()
    newest = max(candidates, key=_numeric_id)
    jobs = glab_api_items(
        root,
        f"projects/{enc}/pipelines/{newest['id']}/jobs?include_retried=true",
        "base pipeline jobs",
        hostname=host,
    )
    return {
        name
        for name, job in _latest_jobs_by_name(jobs).items()
        if job.get("status") == "failed" and job.get("allow_failure") is not True
    }


def own_task(root: Path, task: str) -> tuple[str, str, int] | None:
    """Host, project and number of the MR at `task` when it is one of the origin project."""
    from forge import pr_address

    parsed = parse_gitlab_mr_url(pr_address(root, task))
    if parsed is None:
        return None
    origin = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    return parsed if origin == (parsed[0], parsed[1].lower()) else None


def task_into(
    root: Path, found: tuple[str, str, int], base: str, update_branch: str
) -> bool:
    """Whether that MR brings work of its own from a branch of its project into `base`."""
    from forge import gitlab_mr

    mr = gitlab_mr(root, *found)
    return (
        isinstance(mr, dict)
        and mr.get("target_branch") == base
        and _own_project(mr)
        and mr.get("source_branch") != update_branch
    )


def _own_project(mr: dict[str, JsonValue]) -> bool:
    source = mr.get("source_project_id")
    return (
        isinstance(source, int)
        and not isinstance(source, bool)
        and source == mr.get("target_project_id")
    )


def gitlab_open_mrs(
    root: Path, host: str, project: str, base: str
) -> list[dict[str, JsonValue]]:
    """The open MRs of this project from its own branches into `base`."""
    endpoint = (
        f"projects/{project_api_path(project)}/merge_requests?state=opened"
        f"&target_branch={quote(base, safe='')}"
    )
    rows = glab_api_items(root, endpoint, "open MR query", hostname=host)
    return [
        row for row in rows if row.get("target_branch") == base and _own_project(row)
    ]


def gitlab_merged_heads(root: Path, source_branch: str) -> list[str]:
    """The head of each merged MR of this project from its own `source_branch`."""
    host, project = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    endpoint = (
        f"projects/{project_api_path(project)}/merge_requests?state=merged"
        f"&source_branch={quote(source_branch, safe='')}"
    )
    rows = glab_api_items(root, endpoint, "merged MR query", hostname=host)
    return [
        str(row.get("sha")).lower()
        for row in rows
        if row.get("state") == "merged" and _own_project(row)
    ]


def gitlab_blocked_mr(
    root: Path, task: str, base: str, update_branch: str
) -> tuple[str, str, dict[str, JsonValue]] | None:
    """Open same-project update MR targeting `base` when `task` is a distinct same-project MR targeting `base`."""
    if (found := own_task(root, task)) is None:
        return None
    mr = gitlab_open_mr(root, update_branch, base)
    if (
        mr is None
        or mr.get("target_branch") != base
        or not _own_project(mr)
        or mr.get("source_branch") != update_branch
        or mr.get("iid") == found[2]
    ):
        return None
    url = mr.get("web_url")
    if not isinstance(url, str) or not url:
        return None
    if not task_into(root, found, base, update_branch):
        return None
    return url, _sha(mr.get("sha"), "update MR head"), mr


def gitlab_create_or_update_mr(
    root: Path,
    base: str,
    update_branch: str,
    title: str,
    body: str,
) -> tuple[str, dict[str, JsonValue] | None]:
    host, project = gitlab_origin(git(root, "remote", "get-url", "origin").strip())
    mr = gitlab_open_mr(root, update_branch, base)
    if mr is None:
        created = glab(
            root,
            "mr",
            "create",
            "--repo",
            glab_repo_arg(host, project),
            "--source-branch",
            update_branch,
            "--target-branch",
            base,
            "--title",
            title,
            "--description",
            body,
            "--push=false",
            "--yes",
            hostname=host,
        )
        mr = gitlab_open_mr(root, update_branch, base)
        url = (
            str(mr.get("web_url"))
            if mr and mr.get("web_url")
            else created.strip().splitlines()[-1]
        )
        return url, mr
    url = str(mr["web_url"])
    iid = str(mr["iid"])
    if mr.get("title") != title:
        glab(
            root,
            "mr",
            "update",
            iid,
            "--repo",
            glab_repo_arg(host, project),
            "--title",
            title,
            "--yes",
            hostname=host,
        )
    return url, gitlab_open_mr(root, update_branch, base)


def gitlab_settle_mr(
    root: Path,
    url: str,
    head: str,
    state: str,
    merge: bool,
    fix_steps: str,
    update_command: str,
) -> int:
    print(f"Hard Eng update MR {url}: checks {state}.")
    if state == "failing":
        print(fix_steps)
        return 1
    if state != "passing":
        option = "" if merge else " --no-merge"
        print(
            f"Not merged yet. Run `{update_command}{option}` again once the checks pass."
        )
        return 0
    parsed = parse_gitlab_mr_url(url)
    if parsed is None:
        raise ShippingError("update MR URL is invalid")
    host, project, iid = parsed
    merging = [
        "mr",
        "merge",
        str(iid),
        "--repo",
        glab_repo_arg(host, project),
        "--auto-merge=false",
        "--yes",
        "--sha",
        head,
    ]
    if not merge:
        prefix = f"GITLAB_HOST={shlex.quote(f'https://{host}')} " if ":" in host else ""
        print(
            "Not merged (--no-merge); ask the user to merge it with "
            f"`{prefix}{shlex.join(['glab', *merging])}`."
        )
        return 0
    glab(root, *merging, hostname=host)
    print(f"Merge requested for {head[:12]}.")
    return 0


def gitlab_publish_mr(
    root: Path,
    base: str,
    update_branch: str,
    title: str,
    body: str,
    merge: bool,
    fix_steps: Callable[[], str],
    update_command: str,
) -> int:
    from shipping import load_policy

    url, mr = gitlab_create_or_update_mr(root, base, update_branch, title, body)
    head = git(root, "rev-parse", f"refs/heads/{update_branch}").strip()
    policy = load_policy(root, required=False)
    state = (
        gitlab_mr_check_state(root, mr, policy["checks"] if policy else None)
        if mr is not None
        else "pending"
    )
    if mr is not None and str(mr.get("sha") or "").lower() != head.lower():
        state = "pending"
    steps = fix_steps() if state == "failing" else ""
    return gitlab_settle_mr(root, url, head, state, merge, steps, update_command)


def _collect_gitlab_usage(
    root: Path, host: str, enc: str, pipelines: list[dict[str, JsonValue]]
) -> tuple[dict[tuple[str, str], list[float]], dict[str, float], dict[str, int]]:
    from project_files import parallel_map

    grouped: dict[tuple[str, str], list[float]] = {}
    minutes = {"total": 0.0, "canceled": 0.0, "failed": 0.0}
    counts = {"running": 0, "jobs": 0}
    valid = [
        (pid, str(pipeline.get("source") or "unknown"))
        for pipeline in pipelines
        if isinstance(pid := pipeline.get("id"), int) and not isinstance(pid, bool)
    ]

    def fetch_jobs(item: tuple[int, str]) -> tuple[str, list[dict[str, JsonValue]]]:
        pid, source = item
        return source, glab_api_items(
            root,
            f"projects/{enc}/pipelines/{pid}/jobs?per_page=100",
            "jobs",
            hostname=host,
        )

    for source, jobs in parallel_map(fetch_jobs, valid):
        for job in jobs:
            counts["jobs"] += 1
            status = str(job.get("status") or "")
            if status in GITLAB_PENDING:
                counts["running"] += 1
                continue
            raw_dur = job.get("duration")
            seconds = (
                float(raw_dur)
                if isinstance(raw_dur, (int, float)) and not isinstance(raw_dur, bool)
                else 0.0
            )
            mins = seconds / 60.0
            minutes["total"] += mins
            if status in {"canceled", "failed"}:
                minutes[status] += mins
            grouped.setdefault((source, str(job.get("name") or "")), []).append(seconds)
    return grouped, minutes, counts


def gitlab_ci_usage(
    root: Path, repository: str | None, days: int, limit: int | None = None
) -> int:
    """Report GitLab pipeline/job durations, cancellations, failures, and push+MR overlap."""
    host, default_project = gitlab_origin(
        git(root, "remote", "get-url", "origin").strip()
    )
    project = repository or default_project
    enc = project_api_path(project)
    if limit is None:
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        endpoint = f"projects/{enc}/pipelines?per_page=100&updated_after={quote(since, safe='')}"
    else:
        endpoint = f"projects/{enc}/pipelines?per_page={min(limit, 100)}"
    pipelines = glab_api_items(root, endpoint, "pipelines", hostname=host)
    if limit is not None:
        pipelines = pipelines[:limit]
    grouped, minutes, counts = _collect_gitlab_usage(root, host, enc, pipelines)
    window = f"last {limit} pipelines" if limit else f"last {days} days"
    print(
        f"{project}, {window}: {len(pipelines)} pipelines, {counts['jobs']} jobs. "
        f"Total {minutes['total']:.1f} min; canceled {minutes['canceled']:.1f}, "
        f"failed {minutes['failed']:.1f}; {counts['running']} jobs still running."
    )
    print("  min  runs  median s  p90 s  source / job")
    for (source, name), durations in sorted(
        grouped.items(), key=lambda item: -sum(item[1])
    )[:25]:
        ordered = sorted(durations)
        print(
            f"{sum(ordered) / 60:5.1f}  {len(ordered):4}  "
            f"{ordered[len(ordered) // 2]:8.0f}  "
            f"{ordered[int(0.9 * (len(ordered) - 1))]:5.0f}  {source} / {name}"
        )
    repeated = {
        name
        for source, name in grouped
        if source == "push" and ("merge_request_event", name) in grouped
    }
    for name in sorted(repeated):
        push_m = sum(grouped["push", name]) / 60
        mr_m = sum(grouped["merge_request_event", name]) / 60
        print(
            f"Runs on push and merge_request_event: {name} "
            f"(push {push_m:.1f} min, merge_request_event {mr_m:.1f} min)"
        )
    return 0


def gitlab_reused_pull_request(
    root: Path, base: str, policy: ShippingPolicy
) -> str | None:
    """Return covering MR head SHA when a GitLab base push lands one already-passed MR."""
    from gitlab_ship import gitlab_checks

    if not is_gitlab_ci() or os.environ.get("CI_PIPELINE_SOURCE") != "push":
        return None
    branch = os.environ.get("CI_COMMIT_BRANCH", "")
    project = os.environ.get("CI_PROJECT_PATH", "")
    host = os.environ.get("CI_SERVER_HOST", "gitlab.com")
    if not branch or not project or git(root, "status", "--porcelain"):
        return None
    try:
        revision = _sha(git(root, "rev-parse", "HEAD").strip(), "HEAD")
        enc = project_api_path(project)
        mrs = glab_api_items(
            root,
            f"projects/{enc}/repository/commits/{revision}/merge_requests",
            "commit MRs",
            hostname=host,
        )
        merged = [
            mr
            for mr in mrs
            if mr.get("state") == "merged" and mr.get("target_branch") == branch
        ]
        if len(merged) != 1:
            return None
        mr = merged[0]
        head = _sha(mr.get("sha"), "MR head")
        iid = mr.get("iid")
        if not isinstance(iid, int):
            return None
        if (
            git(root, "rev-parse", f"{head}^{{tree}}").strip()
            != git(root, "rev-parse", "HEAD^{tree}").strip()
        ):
            return None
        gitlab_checks(root, host, project, head, policy, mr_iid=iid)
        from project_files import KEPT

        if "references" in KEPT:
            KEPT["references"][("proven_gitlab", str(root))] = (
                host,
                project,
                iid,
                head,
            )
        return head
    except ShippingError as error:
        print(
            f"Running the checks again; the merged MR's checks do not cover this push: {error}",
            flush=True,
        )
        return None


def _extract_gate_cache(archive: bytes, target: Path) -> bool:
    import io
    import stat
    import zipfile
    from pathlib import PurePosixPath

    prefix = (".git", "hard-eng", "gate-cache")
    wrote = False
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        for info in bundle.infolist():
            if info.is_dir() or stat.S_ISLNK(info.external_attr >> 16):
                continue
            parts = PurePosixPath(info.filename).parts
            if len(parts) <= len(prefix) or parts[: len(prefix)] != prefix:
                continue
            relative = parts[len(prefix) :]
            if any(part in {"", ".", ".."} for part in relative):
                continue
            destination = target.joinpath(*relative)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(bundle.read(info))
            wrote = True
    return wrote


def carry_gitlab_gate_cache(
    root: Path, host: str, project: str, iid: int, head: str
) -> bool:
    """Download the covering MR job's gate-cache artifact into this checkout's store so GitLab saves it on the base branch."""
    import zipfile

    from forge import gitlab_ci_api_bytes
    from gate_times import gate_store

    enc = project_api_path(project)
    try:
        jobs = _mr_pipeline_jobs(root, host, project, iid, head)
        if not jobs:
            return False
        passed = [job for job in jobs if job.get("status") == "success"]
        candidates = [
            job for job in passed if job.get("name") == "hard-eng-checks"
        ] or [job for job in passed if job.get("name") == "hard-eng"]
        if not candidates or not (
            job_id := _numeric_id(max(candidates, key=_numeric_id))
        ):
            return False
        archive = gitlab_ci_api_bytes(
            f"projects/{enc}/jobs/{job_id}/artifacts", "MR gate cache artifact"
        )
        return bool(archive) and _extract_gate_cache(archive, gate_store(root))
    except (ShippingError, zipfile.BadZipFile, OSError) as error:
        print(f"Skipping GitLab base gate cache carry: {error}", flush=True)
        return False


def event_mr_fields() -> tuple[str, str, str, str, bool]:
    """Read MR branch, author, description, and truncation flag from GitLab CI API or env."""
    source_branch = os.environ.get("CI_MERGE_REQUEST_SOURCE_BRANCH_NAME", "")
    target_branch = os.environ.get("CI_MERGE_REQUEST_TARGET_BRANCH_NAME", "")
    author = os.environ.get("GITLAB_USER_LOGIN", "")
    body = os.environ.get("CI_MERGE_REQUEST_DESCRIPTION", "")
    pid = os.environ.get("CI_PROJECT_ID", "")
    iid = os.environ.get("CI_MERGE_REQUEST_IID", "")
    if pid and iid:
        try:
            mr = gitlab_ci_api_json(f"projects/{pid}/merge_requests/{iid}", "MR query")
        except ShippingError:
            mr = None
        if isinstance(mr, dict):
            desc = mr.get("description")
            body = desc if isinstance(desc, str) else ""
            if isinstance(sb := mr.get("source_branch"), str):
                source_branch = sb
            if isinstance(tb := mr.get("target_branch"), str):
                target_branch = tb
            mr_author = mr.get("author")
            if isinstance(mr_author, dict) and isinstance(
                username := mr_author.get("username"), str
            ):
                author = username
            return source_branch, target_branch, author, body, False
    return source_branch, target_branch, author, body, len(body) >= 2700


def tidy_gitlab_mrs(
    root: Path, host: str, project: str, state: str, branch: str, base: str
) -> list[dict[str, JsonValue]] | None:
    """Query GitLab MRs for stale-branch tidying; return None on failure."""
    enc = project_api_path(project)
    gl_state = "opened" if state == "open" else "merged"
    endpoint = (
        f"projects/{enc}/merge_requests?state={gl_state}"
        f"&source_branch={quote(branch, safe='')}"
        + (f"&target_branch={quote(base, safe='')}" if gl_state == "merged" else "")
    )
    try:
        return glab_api_items(root, endpoint, "MR tidying query", hostname=host)
    except ShippingError:
        return None


_UPLOAD_BY_ID = re.compile(
    r"^/(?:[^/?#\s]+/)*-/project/(\d+)/uploads/([0-9a-f]{32})/([^/?#\s]+)$"
)
_UPLOAD_BY_PATH = re.compile(
    r"^/([^/?#\s]+(?:/[^/?#\s]+)*)/uploads/([0-9a-f]{32})/([^/?#\s]+)$"
)


def gitlab_upload_api_endpoint(path: str) -> str | None:
    """Map a GitLab upload URL path to the REST API uploads endpoint."""
    if ".." in unquote(path).split("/"):
        return None
    if match := _UPLOAD_BY_ID.fullmatch(path):
        pid, secret, filename = match.groups()
        return f"projects/{pid}/uploads/{secret}/{quote(unquote(filename), safe='')}"
    if match := _UPLOAD_BY_PATH.fullmatch(path):
        project, secret, filename = match.groups()
        enc = project_api_path(unquote(project).strip("/"))
        return f"projects/{enc}/uploads/{secret}/{quote(unquote(filename), safe='')}"
    return None


def sniff_media_type(data: bytes) -> str | None:
    """Identify image or video media type from leading file bytes."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return "video/mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    return None


def split_http_response(raw: bytes) -> tuple[str, bytes]:
    """Split one or more HTTP response header blocks from the binary body."""
    headers: list[bytes] = []
    rest = raw
    while rest.startswith(b"HTTP/"):
        sep = b"\r\n\r\n" if b"\r\n\r\n" in rest else b"\n\n"
        if sep not in rest:
            headers.append(rest)
            rest = b""
            break
        head, _, rest = rest.partition(sep)
        headers.append(head)
    return b"\r\n\r\n".join(headers).decode("latin-1"), rest


def glab_api_bytes(
    root: Path,
    endpoint: str,
    *,
    hostname: str | None = None,
    extra: tuple[str, ...] = (),
    timeout: float = 120.0,
) -> bytes:
    """Run `glab api` in binary mode for non-UTF-8 attachment payloads."""
    cmd = ["glab", "api", *glab_host_args(hostname), *extra, endpoint]

    def read() -> bytes:
        try:
            result = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                timeout=timeout,
                env=glab_host_env(hostname),
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise ShippingError(f"glab timed out after {timeout:g} seconds") from error
        except OSError as error:
            raise ShippingError("glab query unavailable") from error
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            reason = stderr.rpartition("\n")[2]
            raise glab_failure(
                root, hostname, f"glab query failed: {reason}".removesuffix(": ")
            )
        return result.stdout

    return glab_read(read, root, hostname)
