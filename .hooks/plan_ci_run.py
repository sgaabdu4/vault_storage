"""A plan's E2E line may cite the CI run of the full suite; the run counts only for the commit that it tested."""

import re
from pathlib import Path

CITE = re.compile(
    r"\bCI https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/actions/runs/([1-9][0-9]*)"
    r" on ([0-9a-f]{40})\b"
)
FORM = "`CI <run URL> on <40-character commit>: <journey and result>`"


def ci_run_errors(root: Path, text: str) -> list[str]:
    """No error when the text cites no run. A cited run must have passed on this commit, or on one that only plan files differ from."""
    if "/actions/runs/" not in text:
        return []
    cited = CITE.search(text)
    if cited is None:
        return [f"plan E2E cites a CI run; write it as {FORM}"]
    from shipping import ShippingError

    try:
        _prove(root, f"{cited[1]}/{cited[2]}".lower(), int(cited[3]), cited[4])
    except ShippingError as error:
        return [f"plan E2E cites a CI run that is not proof: {error}"]
    return []


def _prove(root: Path, repository: str, run_id: int, sha: str) -> None:
    from shipping import ShippingError, git, origin_repository

    if repository != origin_repository(
        git(root, "remote", "get-url", "origin").strip()
    ):
        raise ShippingError("the run belongs to a repository other than origin")
    head = git(root, "rev-parse", "HEAD").strip()
    _same_code(root, sha, head)
    cache = Path(git(root, "rev-parse", "--git-path", "hard-eng-cited-runs").strip())
    if not cache.is_absolute():
        cache = root / cache
    key = f"e2e {repository} {run_id} {sha} {head}"
    if cache.is_file() and key in cache.read_text().splitlines():
        return
    _ask_github(root, repository, run_id, sha)
    with cache.open("a") as record:
        record.write(key + "\n")


def _same_code(root: Path, sha: str, head: str) -> None:
    from plans import is_plan_path
    from shipping import ShippingError, git

    if sha == head:
        return
    try:
        git(root, "merge-base", "--is-ancestor", sha, head)
    except ShippingError as error:
        raise ShippingError("the cited commit is not in this branch") from error
    later = [
        name
        for name in git(root, "diff", "--name-only", sha, head).splitlines()
        if not is_plan_path(Path(name))
    ]
    if later:
        raise ShippingError(
            f"{later[0]} changed after the cited run, so the run is another commit"
        )


def _ask_github(root: Path, repository: str, run_id: int, sha: str) -> None:
    """A passing run of a commit never changes, so only a pass is kept."""
    from shipping import (
        ShippingError,
        _checks,
        _json,
        _object,
        _sha,
        gh,
        load_policy,
    )

    run = _object(
        _json(
            gh(root, "api", f"repos/{repository}/actions/runs/{run_id}"), "run query"
        ),
        "run",
    )
    if _sha(run.get("head_sha"), "run") != sha:
        raise ShippingError("the run tested another commit than the one cited")
    if run.get("status") != "completed":
        raise ShippingError("the run has not finished")
    if run.get("conclusion") != "success":
        raise ShippingError("the run did not pass")
    policy = load_policy(root)
    assert policy is not None
    _checks(root, repository, sha, policy, False)
    if _has_local_stack_job(root, policy["checks"]):
        _e2e_ran(root, repository, run_id)


def _has_local_stack_job(root: Path, checks: list[str]) -> bool:
    from local_stack import E2E_STEP, JOB

    step = f"name: {E2E_STEP}"
    return JOB in checks or any(
        step in path.read_text(errors="replace")
        for path in (root / ".github/workflows").glob("*.y*ml")
    )


def _e2e_ran(root: Path, repository: str, run_id: int) -> None:
    """The `local-stack` job skips its E2E step when nothing it covers changed, so a run counts only when that step passed."""
    from local_stack import E2E_STEP, JOB
    from shipping import ShippingError, _api_items

    endpoint = f"repos/{repository}/actions/runs/{run_id}/jobs?per_page=100"
    jobs = [
        job
        for job in _api_items(root, endpoint, "jobs", "jobs query")
        if job.get("name") == JOB
    ]
    if not jobs:
        raise ShippingError(f"the run has no `{JOB}` job, so its E2E suite never ran")
    if jobs[0].get("conclusion") != "success":
        raise ShippingError(
            f"the `{JOB}` job did not run or did not pass, so its E2E suite is not proof"
        )
    steps = jobs[0].get("steps")
    found = [
        step
        for step in (steps if isinstance(steps, list) else [])
        if isinstance(step, dict) and step.get("name") == E2E_STEP
    ]
    if not found:
        raise ShippingError(
            f"the `{JOB}` job has no step `{E2E_STEP}`; keep that step name so the check can find the E2E run"
        )
    if found[0].get("conclusion") != "success":
        raise ShippingError(
            f"the `{JOB}` job skipped its step `{E2E_STEP}`; cite a run where the E2E suite ran"
        )
