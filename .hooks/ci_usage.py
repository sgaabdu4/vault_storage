"""Billed GitHub Actions minutes and where each job's time goes."""

import math
import os
import re
from collections.abc import Callable
from pathlib import Path
from statistics import median
from time import sleep
from typing import TYPE_CHECKING

from gate_config import JsonValue

if TYPE_CHECKING:
    from shipping import ShippingPolicy

SERVER_ERROR = re.compile(r"HTTP 5\d\d")
DELIVERY_EDIT = re.compile(r"[+-](?:Delivery target|Authority):")
DIFF_HEAD = re.compile(r"(?:index |--- a/|\+\+\+ b/)")
LOOKUP_WAITS = (2.0, 6.0)
RUNNER_MULTIPLIERS = {"windows": 2, "macos": 10}
SETUP_STEP = re.compile(
    r"(?i)^(?:set up job|complete job|post )|checkout|set ?up|install|cache|restore|download"
)


def billed_job(job: dict[str, JsonValue]) -> tuple[int, float, int] | None:
    """Billed whole minutes, actual minutes and runner multiplier; None when never started."""
    from shipping import _timestamp

    if not job.get("runner_name") or not job.get("steps"):
        return None
    minutes = (
        _timestamp(job.get("completed_at"), "job")
        - _timestamp(job.get("started_at"), "job")
    ) / 60
    labels = job.get("labels")
    names = " ".join(map(str, labels if isinstance(labels, list) else [])).lower()
    multiplier = (
        0
        if "self-hosted" in names
        else next(
            (value for name, value in RUNNER_MULTIPLIERS.items() if name in names), 1
        )
    )
    return math.ceil(minutes) * multiplier, minutes, multiplier


def phases(job: dict[str, JsonValue]) -> tuple[float, float, float] | None:
    """Seconds waiting for a runner, setting up and running; None without timings."""
    from shipping import ShippingError, _timestamp

    try:
        created, started, completed = (
            _timestamp(job.get(key), "job")
            for key in ("created_at", "started_at", "completed_at")
        )
    except ShippingError:
        return None
    steps = job.get("steps")
    work = 0.0
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or SETUP_STEP.search(str(step.get("name"))):
            continue
        try:
            work += _timestamp(step.get("completed_at"), "step") - _timestamp(
                step.get("started_at"), "step"
            )
        except ShippingError:
            continue
    total = completed - started
    work = min(work, total)
    return max(started - created, 0.0), total - work, work


def utc_seconds() -> float:
    from datetime import UTC, datetime

    return datetime.now(UTC).timestamp()


def queue_note(
    root: Path, repository: str, run: dict[str, JsonValue], budget: float
) -> str:
    """Text to add to a queued check's message when no runner took it past the budget."""
    from shipping import ShippingError, _json, _object, _timestamp, gh

    try:
        job = _object(
            _json(
                gh(root, "api", f"repos/{repository}/actions/jobs/{run.get('id')}"),
                "job",
            ),
            "job",
        )
        waited = utc_seconds() - _timestamp(job.get("created_at"), "job")
    except ShippingError:
        return ""
    labels = job.get("labels")
    names = ", ".join(map(str, labels)) if isinstance(labels, list) else ""
    if job.get("status") != "queued" or "self-hosted" not in names:
        return ""
    if job.get("runner_name") or waited <= budget:
        return ""
    return (
        f"; no runner has taken it for {int(waited // 60)} min (labels: {names}). "
        "Start a runner with those labels, or ask its owner whether it serves this "
        "PR's author. GitHub fails a job queued over 24 hours."
    )


def recent_runs(
    root: Path, repository: str, days: int, limit: int | None
) -> list[dict[str, JsonValue]]:
    """Runs from the last days, or the newest limit runs when a limit is set."""
    from datetime import UTC, datetime, timedelta

    from shipping import ShippingError, _api_items, _json, gh

    if limit is None:
        since = (datetime.now(UTC) - timedelta(days=days)).date().isoformat()
        return _api_items(
            root,
            f"repos/{repository}/actions/runs?per_page=100&created=>={since}",
            "workflow_runs",
            "workflow runs",
        )
    runs: list[dict[str, JsonValue]] = []
    page = 1
    while len(runs) < limit:
        endpoint = f"repos/{repository}/actions/runs?per_page=100&page={page}"
        value = _json(gh(root, "api", endpoint), "workflow runs")
        page_runs = value.get("workflow_runs") if isinstance(value, dict) else None
        if not isinstance(page_runs, list):
            raise ShippingError("workflow runs page has no run list")
        items = [item for item in page_runs if isinstance(item, dict)]
        runs += items
        if len(items) < 100:
            break
        page += 1
    return runs[:limit]


def workflow_jobs(
    root: Path, repository: str, days: int, limit: int | None = None
) -> tuple[int, list[tuple[str, str, dict[str, JsonValue]]]]:
    from concurrent.futures import ThreadPoolExecutor

    from shipping import _api_items

    runs = recent_runs(root, repository, days, limit)

    def jobs(run: dict[str, JsonValue]) -> list[tuple[str, str, dict[str, JsonValue]]]:
        endpoint = f"repos/{repository}/actions/runs/{run.get('id')}/jobs?per_page=100&filter=all"
        event = str(run.get("event"))
        name = run.get("path") if event == "dynamic" else run.get("name")
        return [
            (str(name), event, job)
            for job in _api_items(root, endpoint, "jobs", "workflow jobs")
        ]

    with ThreadPoolExecutor(max_workers=8) as pool:
        return len(runs), [row for rows in pool.map(jobs, runs) for row in rows]


def print_phases(rows: list[tuple[str, str, dict[str, JsonValue]]]) -> None:
    timings: dict[tuple[str, str], list[tuple[float, float, float]]] = {}
    for workflow, _, job in rows:
        completed = job.get("status") == "completed" and billed_job(job)
        if completed and (split := phases(job)) is not None:
            timings.setdefault((workflow, str(job.get("name"))), []).append(split)
    slowest = sorted(
        timings.items(), key=lambda item: -median(sum(split) for split in item[1])
    )[:5]
    print("Slowest jobs, median s:  queue  setup    run  total  runs  workflow / job")
    for (workflow, name), splits in slowest:
        queue, setup, work = (median(values) for values in zip(*splits, strict=True))
        print(
            f"{'':24}{queue:6.0f} {setup:6.0f} {work:6.0f} {queue + setup + work:6.0f}"
            f"  {len(splits):4}  {workflow} / {name}"
        )


def ci_usage(
    root: Path, repository: str | None, days: int, limit: int | None = None
) -> int:
    """Print billed Actions minutes by workflow, event and job, the slowest jobs' queue,
    setup and run time, and jobs run on both push and PR."""
    from forge import detect_forge

    if detect_forge(root) == "gitlab":
        from gitlab_tools import gitlab_ci_usage

        return gitlab_ci_usage(root, repository, days, limit)
    from shipping import git, origin_repository

    repository = repository or origin_repository(
        git(root, "remote", "get-url", "origin").strip()
    )
    count, rows = workflow_jobs(root, repository, days, limit)
    billed: dict[tuple[str, str, str], list[tuple[int, float, int]]] = {}
    totals = {
        "billed": 0,
        "cancelled": 0,
        "failure": 0,
        "unstarted": 0,
        "running": 0,
        "own": 0,
    }
    actual = 0.0
    for workflow, event, job in rows:
        if job.get("status") != "completed":
            totals["running"] += 1
            continue
        usage = billed_job(job)
        if usage is None:
            totals["unstarted"] += 1
            continue
        billed.setdefault((workflow, event, str(job.get("name"))), []).append(usage)
        totals["own"] += usage[2] == 0
        totals["billed"] += usage[0]
        actual += usage[1] * usage[2]
        if job.get("conclusion") in {"cancelled", "failure"}:
            totals[str(job.get("conclusion"))] += usage[0]
    window = f"last {limit} runs" if limit else f"last {days} days"
    print(
        f"{repository}, {window}: {count} runs, {len(rows)} jobs. "
        f"Billed {totals['billed']} min ({totals['billed'] - actual:.0f} rounding up to whole minutes); "
        f"cancelled {totals['cancelled']}, failed {totals['failure']}; "
        f"{totals['unstarted']} jobs never got a runner and are not billed; "
        f"{totals['own']} self-hosted jobs are not billed; "
        f"{totals['running']} jobs still running are not counted. "
        "Standard runners on public repositories are free."
    )
    print("billed  runs  median s  p90 s  workflow / event / job")
    for (workflow, event, name), usages in sorted(
        billed.items(), key=lambda item: -sum(usage[0] for usage in item[1])
    )[:25]:
        seconds = sorted(usage[1] * 60 for usage in usages)
        print(
            f"{sum(usage[0] for usage in usages):6}  {len(usages):4}  "
            f"{seconds[len(seconds) // 2]:8.0f}  {seconds[int(0.9 * (len(seconds) - 1))]:5.0f}  "
            f"{workflow} / {event} / {name}"
        )
    print_phases(rows)
    repeated = {
        (workflow, name)
        for workflow, event, name in billed
        if event == "push" and (workflow, "pull_request", name) in billed
    }
    for workflow, name in sorted(repeated):
        minutes = [
            sum(usage[0] for usage in billed[workflow, event, name])
            for event in ("push", "pull_request")
        ]
        print(
            f"Runs on push and pull_request: {workflow} / {name} "
            f"(push {minutes[0]} min, pull_request {minutes[1]} min)"
        )
    return 0


def _compared_tree(comparison: dict[str, JsonValue], side: str) -> str | None:
    """The tree of one commit of a compare reply. A merge commit on the branch is not in the PR head, but its files are when the merge base has the same tree."""
    value: JsonValue = comparison.get(side)
    for key in ("commit", "tree", "sha"):
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, str) else None


def _single_request(
    root: Path,
    repository: str,
    pull: dict[str, JsonValue],
    opened: float,
    revision: str,
) -> bool:
    from urllib.parse import quote

    from shipping import _api_items, _object, _run_identity, _text, _timestamp

    source = _object(pull.get("head"), "head")
    label = quote(_text(source, "label", "head"), safe="")
    endpoint = f"repos/{repository}/pulls?state=all&head={label}&per_page=100"
    candidates = _api_items(root, endpoint, "pulls", "head requests")
    numbers = [
        _run_identity(item, "number")
        for item in candidates
        if item.get("closed_at") is None
        or _timestamp(item.get("closed_at"), "request") >= opened
    ]
    number = _run_identity(pull, "number")
    if numbers != [number]:
        return False
    endpoint = f"repos/{repository}/issues/{number}/events?per_page=100"
    events = _api_items(root, endpoint, "events", "request events")
    return not any(
        event.get("event") == "base_ref_changed" for event in events
    ) and any(
        event.get("event") == "merged" and event.get("commit_id") == revision
        for event in events
    )


def _base_stayed(
    root: Path,
    repository: str,
    pull: dict[str, JsonValue],
    revision: str,
    base: str,
) -> bool:
    """Whether the merge push is the one base change since the request opened."""
    from urllib.parse import quote

    from shipping import _json, _object, _text, _timestamp, gh

    ref = f"refs/heads/{_text(_object(pull.get('base'), 'base'), 'ref', 'base')}"
    endpoint = f"repos/{repository}/activity?ref={quote(ref, safe='')}&per_page=100"
    activity = _json(gh(root, "api", endpoint), "branch activity")
    if not isinstance(activity, list) or len(activity) < 2:
        return False
    changes = [_object(item, "branch activity") for item in activity]
    merge, earlier = changes[:2]
    opened = _timestamp(pull.get("created_at"), "PR")
    return (
        all(change.get("ref") == ref for change in changes)
        and (merge.get("before"), merge.get("after")) == (base, revision)
        and earlier.get("after") == base
        and _timestamp(earlier.get("timestamp"), "base change") < opened
        and _timestamp(merge.get("timestamp"), "base change") >= opened
    )


def _request_suites(
    root: Path, repository: str, pull: dict[str, JsonValue]
) -> set[int]:
    """The check suites of the request's own runs that started while it was open."""
    from shipping import _api_items, _object, _repo, _run_identity, _text, _timestamp

    source = _object(pull.get("head"), "head")
    head = _text(source, "sha", "head")
    wanted = ("pull_request", head, _text(source, "ref", "head"))
    home = _repo(_object(source.get("repo"), "PR head").get("full_name"), "PR head")
    opened = _timestamp(pull.get("created_at"), "PR")
    merged = _timestamp(pull.get("merged_at"), "PR")
    endpoint = f"repos/{repository}/actions/runs?head_sha={head}&per_page=100"
    suites = set()
    for run in _api_items(root, endpoint, "workflow_runs", "workflow runs"):
        fork = run.get("head_repository")
        if (
            (run.get("event"), run.get("head_sha"), run.get("head_branch")) == wanted
            and isinstance(fork, dict)
            and _repo(fork.get("full_name"), "run head") == home
            and opened <= _timestamp(run.get("created_at"), "workflow run") < merged
            and _timestamp(run.get("run_started_at"), "workflow run") < merged
        ):
            suites.add(_run_identity(run, "check_suite_id"))
    return suites


def _equal_base_suites(
    root: Path,
    repository: str,
    pulls: list[dict[str, JsonValue]],
    revision: str,
    base: str,
) -> set[int]:
    """The check suites that tested the head on this base; empty when the base moved while the one request was open."""
    from shipping import _timestamp

    if len(pulls) != 1:
        return set()
    pull = pulls[0]
    opened = _timestamp(pull.get("created_at"), "PR")
    if _base_stayed(root, repository, pull, revision, base) and _single_request(
        root, repository, pull, opened, revision
    ):
        return _request_suites(root, repository, pull)
    return set()


def own_then_newest(
    by_name: dict[str, list[dict[str, JsonValue]]], allowed_suites: set[int]
) -> list[tuple[str, list[dict[str, JsonValue]]]]:
    """Each required check's runs in the request's own suites; when all of those passed, also its runs in any suite, so a newer failure still stops the proof."""
    from shipping import ShippingError, newest_run

    own = {
        name: [
            run
            for run in runs
            if isinstance(suite := run.get("check_suite"), dict)
            and suite.get("id") in allowed_suites
        ]
        for name, runs in by_name.items()
    }
    if not all(own.values()):
        raise ShippingError("PR checks do not prove the previous base tree")
    passed = all(
        newest_run(runs).get("conclusion") == "success" for runs in own.values()
    )
    return [*own.items(), *(by_name.items() if passed else ())]


def _pull_request_head(
    root: Path,
    repository: str,
    base: str | None,
    branch: str,
    revision: str = "HEAD",
) -> tuple[str, str, set[int] | None]:
    """The head and tree of the one PR merged into the push of `revision`, whatever the merge method; a base of None takes the head whatever its base. The set names the only check suites that count, when the head does not contain the base."""
    from shipping import ShippingError, _compare, _json, _object, _sha, _text, gh, git

    revision = git(root, "rev-parse", revision).strip()
    endpoint = f"repos/{repository}/commits/{revision}/pulls"
    value = _json(gh(root, "api", endpoint), "commit PRs")
    if not isinstance(value, list):
        raise ShippingError("commit PRs response is invalid")
    pulls = [
        pull
        for pull in (_object(item, "PR") for item in value)
        if pull.get("merged_at")
        and _object(pull.get("base"), "PR base").get("ref") == branch
    ]
    heads = {
        _sha(_object(pull.get("head"), "PR head").get("sha"), "PR head")
        for pull in pulls
    }
    if len(heads) != 1:
        raise ShippingError("push merges no single PR")
    head = heads.pop()
    suites = None
    if base is not None and (comparison := _compare(root, repository, base, head)).get(
        "status"
    ) not in {"ahead", "identical"}:
        tree = _compared_tree(comparison, "base_commit")
        if (
            comparison.get("status") != "diverged"
            or not tree
            or tree != _compared_tree(comparison, "merge_base_commit")
        ):
            raise ShippingError("PR head does not contain the previous base")
        suites = _equal_base_suites(root, repository, pulls, revision, base)
    endpoint = f"repos/{repository}/git/commits/{head}"
    commit = _object(_json(gh(root, "api", endpoint), "PR commit"), "PR commit")
    tree = _text(_object(commit.get("tree"), "PR tree"), "sha", "PR tree")
    return head, tree, suites


def _event() -> dict[str, JsonValue]:
    from shipping import ShippingError, _json, _object

    try:
        text = Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text()
    except OSError as error:
        raise ShippingError("the event file is unreadable") from error
    return _object(_json(text, "event"), "event")


def _release_revision(event: dict[str, JsonValue], base_branch: str) -> str | None:
    """The head commit of a PR from the base branch into another branch of this repository."""
    from shipping import _object, _repo, _sha, _text

    pull = _object(event.get("pull_request"), "PR")
    head = _object(pull.get("head"), "PR head")
    base = _object(pull.get("base"), "PR base")
    if (
        _text(head, "ref", "PR head") != base_branch
        or _text(base, "ref", "PR base") == base_branch
    ):
        return None
    repositories = {
        _repo(_object(side.get("repo"), "PR repository").get("full_name"), "PR")
        for side in (head, base)
    }
    return _sha(head.get("sha"), "PR head") if len(repositories) == 1 else None


def covering_revision(
    root: Path,
    base: str | None,
    ref: str,
    release: str,
    revision: str = "HEAD",
    *,
    policy: "ShippingPolicy | None" = None,
) -> str:
    """The merged PR head of a branch push, or the release PR head, when its tree is this checkout's; a base of None takes the merged head whatever its base; a ShippingError says why none is."""
    from shipping import ShippingError, _checks, _repo, _sha, git

    if git(root, "status", "--porcelain"):
        raise ShippingError("the checkout has uncommitted changes")
    suites = None
    if not release:
        head, tree, suites = _pull_request_head(
            root,
            _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow"),
            None if base is None else _sha(base, "push base"),
            ref.removeprefix("refs/heads/"),
            revision,
        )
    else:
        head = release
        tree = git(root, "rev-parse", f"{head}^{{tree}}").strip()
    if tree != git(root, "rev-parse", "HEAD^{tree}").strip():
        raise ShippingError("the covering PR tested a different tree")
    if policy is not None:
        repository = _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow")
        _checks(
            root,
            repository,
            head,
            policy,
            False,
            completed_only=bool(release),
            allowed_suites=suites,
        )
    return head


def _covering_head(
    root: Path, base: str, policy: "ShippingPolicy", ref: str, release: str
) -> str:
    """The commit whose passed checks cover this tree; a ShippingError says why none does."""
    head = covering_revision(root, base, ref, release, policy=policy)
    if release:
        from project_files import KEPT

        _release_pushes(root, base, head, policy["base"])
        if "references" in KEPT:
            KEPT["references"][("release", str(root))] = head
    return head


def _passed_push(root: Path, repository: str, branch: str, head: str) -> str:
    """The commit before the push of `head`, when each run of this workflow file on that push passed."""
    from shipping import (
        ShippingError,
        _json,
        _object,
        _push_runs,
        _run_identity,
        _sha,
        gh,
        newest_run,
    )

    wanted = ("push", head, _workflow_path())
    runs = [
        run
        for run in _push_runs(root, repository, head, branch)
        if (run.get("event"), run.get("head_sha"), run.get("path")) == wanted
    ]
    if not runs or any(run.get("status") != "completed" for run in runs):
        raise ShippingError("base push history is incomplete")
    for run in runs:
        if run.get("conclusion") != "success":
            raise ShippingError(
                f"push run {_run_identity(run, 'id')} ended {run.get('conclusion')}"
            )
    suite = _run_identity(newest_run(runs), "check_suite_id")
    endpoint = f"repos/{repository}/check-suites/{suite}"
    push = _object(_json(gh(root, "api", endpoint), "push suite"), "push suite")
    if push.get("after") != head or push.get("head_branch") != branch:
        raise ShippingError("base push history is incomplete")
    return _sha(push.get("before"), "push suite")


def _release_pushes(root: Path, base: str, head: str, branch: str) -> None:
    from shipping import ShippingError, _repo, _sha, git

    span = f"{_sha(base, 'release base')}..{head}"
    unproven = set(git(root, "rev-list", span).split())
    repository = _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow")
    while head in unproven:
        unproven.remove(head)
        head = _passed_push(root, repository, branch, head)
    try:
        git(root, "merge-base", "--is-ancestor", head, base)
    except ShippingError as error:
        raise ShippingError("base push history is incomplete") from error


def _delivery_plan(diff: str) -> str | None:
    """The plan path when the diff changes only Delivery target and Authority lines of one file."""
    names: list[str] = []
    files = hunks = 0
    in_hunk = False
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            files += 1
            in_hunk = False
        elif line.startswith("@@ "):
            hunks += 1
            in_hunk = True
        elif in_hunk:
            if not DELIVERY_EDIT.match(line):
                return None
        elif not DIFF_HEAD.match(line):
            return None
        elif line.startswith("+++ b/"):
            names.append(line.removeprefix("+++ b/"))
    return names[0] if files == len(names) == 1 and hunks else None


def _promoted_plan(
    root: Path, event: dict[str, JsonValue]
) -> tuple[str, str, str] | None:
    """The earlier head, the new head and the plan of a push that adds one commit moving only delivery lines; None for any other update."""
    from shipping import _object, _repo, _sha, git

    if event.get("action") != "synchronize":
        return None
    before, after = (
        _sha(event.get("before"), "before"),
        _sha(event.get("after"), "after"),
    )
    pull = _object(event.get("pull_request"), "PR")
    sides = [_object(pull.get(side), f"PR {side}") for side in ("head", "base")]
    repositories = {
        _repo(_object(side.get("repo"), "PR repository").get("full_name"), "PR")
        for side in sides
    }
    if len(repositories) != 1 or _sha(sides[0].get("sha"), "PR head") != after:
        return None
    if git(root, "rev-list", "--parents", "-n", "1", after).split() != [after, before]:
        return None
    diff = git(
        root,
        "diff",
        "-U0",
        "--no-renames",
        "--no-ext-diff",
        "--ignore-submodules=none",
        before,
        after,
    )
    name = _delivery_plan(diff)
    if not name:
        return None
    from plans import is_plan_path

    if not is_plan_path(Path(name)) or _package_input(root, before, name):
        return None
    return before, after, name


def _package_input(root: Path, base: str, name: str) -> bool:
    """Whether a package's checks read the plan, by the package selection that `check` uses."""
    from gate_config import packages_for, parse_config

    try:
        config = parse_config(
            (root / "hard-eng.gates.json").read_text(), require_impact_review=False
        )
        by_path = {group["path"]: group for group in config["packages"]}
        return packages_for(root, base, {name}, by_path) != set()
    except (TypeError, KeyError, OSError, ValueError):
        return True


def _promoted_head(
    root: Path, base: str, policy: "ShippingPolicy", promoted: tuple[str, str, str]
) -> str:
    """The earlier head when its passed checks cover this plan-line commit; a ShippingError says why not."""
    from gate_config import changed_files
    from plans import plan_stage
    from shipping import ShippingError, _checks, _repo, git

    before, after, name = promoted
    if git(root, "status", "--porcelain"):
        raise ShippingError("the checkout has uncommitted changes")
    merge = git(root, "rev-list", "--parents", "-n", "1", "HEAD").split()
    if len(merge) != 3 or merge[2] != after:
        raise ShippingError("the checkout is not the merge of the PR head")
    try:
        git(root, "merge-base", "--is-ancestor", merge[1], before)
    except ShippingError as error:
        raise ShippingError("the base moved since the earlier head") from error
    changed = changed_files(root, base)
    if changed is None:
        raise ShippingError("the changed files cannot be listed")
    try:
        plan_stage(root, root / name, changed, base)
    except (ValueError, KeyError, OSError) as error:
        raise ShippingError(str(error)) from error
    repository = _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow")
    _checks(root, repository, before, policy, False, completed_only=True)
    print(
        f"Only the Delivery target and Authority lines of {name} changed since {before}; "
        "the checks that passed there cover this change.",
        flush=True,
    )
    return before


def _covered_by(cover: Callable[[], str], who: str, where: str) -> str | None:
    from shipping import ShippingError

    waits = list(LOOKUP_WAITS)
    while True:
        try:
            return cover()
        except ShippingError as error:
            if waits and SERVER_ERROR.search(str(error)):
                sleep(waits.pop(0))
                continue
            print(
                f"Running the checks again; the {who} checks do not cover this {where}: {error}",
                flush=True,
            )
            return None


def _workflow_path() -> str:
    ref = os.environ.get("GITHUB_WORKFLOW_REF", "").partition("@")[0]
    parts = ref.split("/", 2)
    return parts[2] if len(parts) == 3 else ""


def _candidate_runs(
    runs: list[dict[str, JsonValue]], workflow: str, current_run: str
) -> list[int]:
    if not workflow:
        return []
    ordered = sorted(
        (
            run
            for run in runs
            if isinstance(run_id := run.get("id"), int)
            and not isinstance(run_id, bool)
            and str(run_id) != current_run
            and run.get("event") in {"pull_request", "push"}
            and run.get("path") == workflow
        ),
        key=lambda run: int(str(run["id"])),
        reverse=True,
    )
    return [int(str(run["id"])) for run in ordered]


def carry_base_cache(root: Path, head: str) -> bool:
    """Download the covering PR run's gate-cache artifact into this checkout's store so the base push saves it."""
    from gate_times import gate_store
    from shipping import ShippingError, _api_items, _repo, gh

    runner_os = os.environ.get("RUNNER_OS", "").strip()
    if not runner_os:
        return False
    try:
        repository = _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow")
        runs = _api_items(
            root,
            f"repos/{repository}/actions/runs?head_sha={head}&status=success&per_page=100",
            "workflow_runs",
            "PR workflow runs",
        )
    except ShippingError as error:
        print(f"Skipping base gate cache carry: {error}", flush=True)
        return False
    artifact = f"hard-eng-gates-{runner_os}"
    target = gate_store(root)
    candidates = _candidate_runs(
        runs, _workflow_path(), os.environ.get("GITHUB_RUN_ID", "")
    )
    last_error = "no passing pull_request run found"
    for run_id in candidates:
        try:
            gh(
                root,
                "run",
                "download",
                str(run_id),
                "-R",
                repository,
                "-n",
                artifact,
                "-D",
                str(target),
            )
        except ShippingError as error:
            last_error = str(error)
            continue
        if target.is_dir() and any(target.iterdir()):
            print(
                f"Carried gate cache artifact {artifact} from run {run_id}.",
                flush=True,
            )
            return True
    print(f"Skipping base gate cache carry for {artifact}: {last_error}", flush=True)
    return False


def carry_proven_cache(root: Path) -> bool:
    """Carry a proven base push's PR or MR gate-cache artifact into this checkout's store."""
    from project_files import KEPT

    references = KEPT.get("references", {})
    if isinstance(head := references.get(("proven_head", str(root))), str):
        return carry_base_cache(root, head)
    if (
        isinstance(gitlab := references.get(("proven_gitlab", str(root))), tuple)
        and len(gitlab) == 4
    ):
        host, project, iid, gl_head = gitlab
        if (
            isinstance(host, str)
            and isinstance(project, str)
            and isinstance(iid, int)
            and isinstance(gl_head, str)
        ):
            from gitlab_tools import carry_gitlab_gate_cache

            carry_gitlab_gate_cache(root, host, project, iid, gl_head)
    return False


def reused_check(root: Path, base: str) -> bool:
    """A commit whose required checks passed covers this change, so the check says so and stops."""
    if head := reused_pull_request(root, base):
        from project_files import KEPT

        if KEPT.get("references", {}).get(("release", str(root))) == head:
            print(
                f"Commit {head} passed the tree checks. Checking release history.",
                flush=True,
            )
            return True
        if (
            os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("GITHUB_EVENT_NAME") == "push"
            and os.environ.get("GITHUB_REF", "").startswith("refs/heads/")
            and "references" in KEPT
        ):
            KEPT["references"][("proven_head", str(root))] = head
        print(
            f"Commit {head} passed the required checks and covers this change; "
            "not repeating them.",
            flush=True,
        )
    return head is not None


def _open_run(root: Path, base: str) -> bool:
    """Whether the change holds a plan with a dated real-service run still open: a pass of its PR allowed that run to wait, so it covers no later run."""
    from plan_runs import changed_plan_names, open_runs
    from shipping import ShippingError

    try:
        names = changed_plan_names(root, "AM", base, "HEAD")
    except ShippingError:
        return False
    waiting = open_runs(root, [root / name for name in names])
    if waiting:
        print(
            f"Running the checks again; no earlier pass covers {', '.join(waiting)}, "
            "whose Real service run is still open.",
            flush=True,
        )
    return bool(waiting)


def reused_pull_request(root: Path, base: str) -> str | None:
    """The commit whose passed required checks already cover this branch push or release PR; a GitHub server error is asked again."""
    from shipping import ShippingError, load_policy

    if (
        os.environ.get("GITLAB_CI") == "true"
        and os.environ.get("GITHUB_ACTIONS") != "true"
    ):
        try:
            policy = load_policy(root, required=False)
        except ShippingError:
            return None
        if policy is None or _open_run(root, base):
            return None
        from gitlab_tools import gitlab_reused_pull_request

        return gitlab_reused_pull_request(root, base, policy)
    try:
        policy = load_policy(root, required=False)
        if policy is None:
            return None
        case = reuse_case(root, policy["base"])
        if case is None:
            return None
    except ShippingError:
        return None
    if _open_run(root, base):
        return None
    ref, release, promoted = case
    if promoted:
        return _covered_by(
            lambda: _promoted_head(root, base, policy, promoted), "earlier", "PR"
        )
    return _covered_by(
        lambda: _covering_head(root, base, policy, ref, release),
        "earlier" if release else "merged PR's",
        "PR" if release else "push",
    )


def reuse_case(
    root: Path, base_branch: str
) -> tuple[str, str, tuple[str, str, str] | None] | None:
    """The pushed ref, the release PR head and the promoted plan of a GitHub Actions run that may reuse passed results; None for any other run."""
    event = os.environ.get("GITHUB_EVENT_NAME")
    ref = os.environ.get("GITHUB_REF", "")
    on_push = event == "push" and ref.startswith("refs/heads/")
    if os.environ.get("GITHUB_ACTIONS") != "true" or not (
        on_push or event == "pull_request"
    ):
        return None
    release, promoted = "", None
    if not on_push:
        pull_event = _event()
        release = _release_revision(pull_event, base_branch) or ""
        promoted = None if release else _promoted_plan(root, pull_event)
    return (ref, release, promoted) if on_push or release or promoted else None
