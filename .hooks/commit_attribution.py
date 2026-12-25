"""The commit author and message check for Claude attribution, which settings can turn off; the same read judges each unpublished message for a home-folder path."""

import re
import subprocess
from pathlib import Path

from gate_config import ALL_ZERO_OBJECT_ID

CLAUDE_EMAIL = re.compile(r"noreply@anthropic\.com", re.IGNORECASE)


def published_branches(root: Path) -> list[str]:
    """The names of the shipping base, when a `shipping` block declares one, and of the release branch."""
    from forge import release_branch
    from shipping import load_policy

    policy = load_policy(root, required=False, nightly=False)
    base = [policy["base"]] if policy else []
    return [*base, release_branch(root) or "main"]


def unpublished(root: Path, point: str) -> list[str]:
    """The commits of HEAD that neither `point` nor a published branch holds. It runs only before a refusal, so a clean message costs no second Git process."""
    import plans
    from shipping import ShippingError

    old = [] if ALL_ZERO_OBJECT_ID.fullmatch(point) else [point]
    names: list[str] = []
    try:
        names = [f"origin/{name}" for name in published_branches(root)]
    except ShippingError:
        pass
    listed = plans._git_output(
        root, "rev-list", "--ignore-missing", "HEAD", "--not", *old, *names
    )
    return listed.split()


def validate_attribution(root: Path, base: str | None = None) -> None:
    import plans
    from agent_hooks import attribution_off, reject_attribution
    from source_scan import text_home_paths

    if (
        not attribution_off(root, "commit")
        or subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
            cwd=root,
            stdout=subprocess.DEVNULL,
            check=False,
        ).returncode
    ):
        return
    point = base or plans.default_branch_point(root) or "HEAD"
    span = "HEAD" if ALL_ZERO_OBJECT_ID.fullmatch(point) else f"{point}..HEAD"
    try:
        log = plans._git_output(root, "log", "--format=%x1e%h%x1f%ae%x1f%ce%n%B", span)
    except subprocess.CalledProcessError as error:
        raise ValueError(
            "Cannot verify commit attribution; fetch or supply a valid Git --base"
        ) from error
    paths: dict[str, list[str]] = {}
    for entry in filter(None, log.split("\x1e")):
        header, _, text = entry.partition("\n")
        revision, *emails = header.split("\x1f")
        if any(CLAUDE_EMAIL.fullmatch(email) for email in emails):
            raise ValueError(f"Commit {revision} has a Claude author or committer")
        reject_attribution(root, "commit", text, f"Commit {revision}")
        if found := text_home_paths(f"Commit {revision} message", text, True):
            paths[revision] = found
    if not paths:
        return
    new = unpublished(root, point)
    refusals = [
        f"{path}; reword the commit to fix it"
        for revision, found in paths.items()
        if any(commit.startswith(revision) for commit in new)
        for path in found
    ]
    if refusals:
        raise ValueError("\n".join(refusals))
