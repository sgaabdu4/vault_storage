"""The plan and the delivery target that a shipment is judged against."""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from gate_config import JsonValue
from shipping import (
    _THREADS_QUERY,
    Delivery,
    Shipment,
    ShippingError,
    ShippingPolicy,
    _checks,
    _compare,
    _complete_nodes,
    _graphql_pull,
    _PullRequest,
    load_policy,
    merge_settings,
)

HTTP_STATUS_LINE = re.compile(r"(?im)^HTTP/\S+\s+(\d{3})\b")
CONTENT_TYPE_HEADER = re.compile(r"(?im)^content-type:\s*([^\r\n]+)")
CONTENT_LENGTH_HEADER = re.compile(r"(?im)^content-length:\s*([^\r\n]+)")


def rebase_step(base: str) -> str:
    return (
        f"GitHub cannot rebase this PR onto {base}, so nothing was merged. "
        f"Rebase the branch on origin/{base} and push it with --force-with-lease. "
        "If GitHub still cannot rebase it, cut its commits (HE-PR-COMMITS). "
        "Then wait for the checks and run ship again."
    )


def _stale_rebase_report(root: Path, repository: str, base: str, head: str) -> bool:
    """True when the branch is current with base and has no merge commit."""
    try:
        comparison = _compare(root, repository, base, head)
    except ShippingError:
        return False
    commits = comparison.get("commits")
    return (
        type(comparison.get("behind_by")) is int
        and comparison["behind_by"] == 0
        and isinstance(commits, list)
        and comparison.get("total_commits") == len(commits)
        and all(
            isinstance(commit, dict)
            and isinstance(commit.get("parents"), list)
            and len(commit["parents"]) <= 1
            for commit in commits
        )
    )


def rebase_problem(root: Path, repository: str, base: str, head: str) -> str | None:
    """Why a PR GitHub cannot rebase is refused; None when the repository allows another method."""
    from ship_record import SETTING_NAMES

    try:
        allowed = merge_settings(root, repository, SETTING_NAMES)
    except ShippingError:
        return rebase_step(base)
    if allowed.get("rebaseMergeAllowed") is not False:
        if _stale_rebase_report(root, repository, base, head):
            return (
                f"GitHub reports that it cannot rebase this PR onto {base}, but the "
                f"branch is current with {base} and has no merge commit, so that "
                "report can be stale. Close the pull request and open it again, wait "
                "for the checks, then run ship again. If GitHub still cannot rebase "
                "it, cut its commits (HE-PR-COMMITS)."
            )
        return rebase_step(base)
    if any(allowed.get(name) is True for name in SETTING_NAMES[1:]):
        return None
    return (
        "This repository does not allow rebase merges, and Hard Eng merges by "
        "rebase only, so nothing was merged. Allow rebase merges in the "
        "repository settings, then run ship again."
    )


DELIVERY_TARGET_LINE = re.compile(
    r"(?im)^\s*(?:[-*+]\s+)?Delivery target:\s*(PR|Merge|Deploy)\s*$"
)
ONE_TARGET = (
    "Verification needs one Delivery target: PR, Merge or Deploy, alone on its line"
)


DEFERRED = re.compile(
    r"(?i)\bafter\W+(?:\w+\W+){0,3}?(?:merg(?:e[sd]?|ing)|deploy\w*|releas(?:e[sd]?|ing)"
    r"|launch\w*|go(?:es)?\s+live)\b"
    r"|\b(?:on|at|during)\s+(?:the\s+)?(?:next\s+|first\s+)?deploy(?:ment)?\b"
    r"|\bdeploy\s+(?:run|job|workflow|pipeline)\b"
    r"|\bpost-(?:deploy|merge|release)\w*"
    r"|\bonce\s+(?:it\s+is\s+|it's\s+)?(?:deployed|merged|released|live)\b"
    r"|\bis\s+the\s+real\s+(?:[\w-]+\s+){0,3}?run\b"
    r"|\blater\b(?!\s+(?:steps?|stages?|plans?|changes?|tasks?|PRs?|work|versions?)\b)"
)


def deferred_run(verification: str) -> str | None:
    """The words of a `N/A — user` reason that put the real run off until a merge, deploy or later time."""
    from plan_runs import REAL, USER_SKIP, run_line

    try:
        kind, text = run_line(verification, REAL, "Complete")
    except ValueError:
        return None
    if kind != "N/A" or not USER_SKIP.match(text):
        return None
    found = DEFERRED.search(text)
    return found[0] if found else None


def merged_open_runs(root: Path, pull: _PullRequest) -> tuple[list[str], bool]:
    """The plans that a merged request changed and that leave a dated real-service run open on the fetched base branch, a parent of another one left out; when this clone lacks a commit of the request, each such plan of the base branch and False."""
    from plan_parent import named_parents
    from plan_runs import changed_plan_names, open_run
    from plan_texts import batch_git_texts, held_plans
    from project_files import git_stdout
    from shipping import remote_ref

    ref, known = remote_ref(pull.base_ref), True
    try:
        if not pull.base_sha:
            raise ShippingError("the request names no base commit")
        span = f"{pull.base_sha}...{pull.head_sha}"
        names = changed_plan_names(root, "AM", span)
    except ShippingError:
        known = False
        fetched = git_stdout(root, "rev-parse", "--verify", "-q", ref)
        held = held_plans(root, ref) if fetched else []
        names = [path.relative_to(root).as_posix() for path in held]
    found = batch_git_texts(root, [f"{ref}:{name}" for name in names])
    texts = {spec.removeprefix(f"{ref}:"): text for spec, text in found.items()}
    parents = named_parents(texts)
    waiting = [
        name for name, text in texts.items() if open_run(text) and name not in parents
    ]
    return waiting, known


def deferred_problem(root: Path, plan: Path | None, pull: _PullRequest) -> str | None:
    """Why delivery is not proven: a plan on the fetched base branch leaves the real run open or puts it off."""
    base = pull.base_ref
    waiting, known = merged_open_runs(root, pull)
    if waiting:
        start = f"{', '.join(waiting)}: the Real service run is still open on {base}"
        if not known:
            commits = " ".join(filter(None, (pull.base_sha, pull.head_sha)))
            start += (
                ", and this clone lacks a commit of this request, so ship cannot tell "
                f"whether the plan is part of it. Run `git fetch origin {commits}` and "
                "run ship again. If the plan is part of it, or the fetch fails"
            )
        return (
            f"{start}{'. Do' if known else ', do'} "
            "the run, write Passed and set the plan to Complete, merge that plan "
            f"change into {base} through a PR, then run ship again for this PR "
            "(HE-REAL-SERVICE-RUN)"
        )
    if plan is None:
        return None
    from plans import plan_sections
    from shipping import git

    name = plan.resolve().relative_to(root.resolve()).as_posix()
    try:
        text = git(root, "show", f"refs/remotes/origin/{base}:{name}")
    except ShippingError:
        return None
    try:
        verification = plan_sections(text).get("Verification", "")
    except ValueError:
        return None
    words = deferred_run(verification)
    if words is None:
        return None
    return (
        f"the plan on {base} puts the real run off ('{words}'); run the changed "
        "calls now in an approved test project, never production; change the "
        "line to `Real service: "
        "Passed — <service>: <what ran and what it returned>`, merge that plan "
        f"change into {base} through a PR, then run ship again for this PR: "
        "--stage delivered if --stage merge refused, else the stage that refused "
        "(HE-REAL-SERVICE-RUN)"
    )


def plan_target(root: Path, plan: Path) -> tuple[Path, str]:
    resolved_root = root.resolve()
    resolved_plan = plan.resolve()
    if not resolved_plan.is_relative_to(resolved_root):
        raise ShippingError("shipping plan must be inside the repository")
    if not resolved_plan.is_file():
        raise ShippingError(
            "shipping plan not found in this checkout; before the merge, check out "
            "the PR's head branch; after it, pull the base branch, which then holds "
            "the plan"
        )
    try:
        from plan_controls import WithoutIgnoreCheck, plan_root, tracked_problem
        from plan_runs import staging_skip_problem
        from plans import plan_sections, validate_plan

        with WithoutIgnoreCheck():
            if validate_plan(resolved_plan) != "Complete":
                raise ShippingError("shipping requires a Complete plan")
        if problem := tracked_problem(
            resolved_plan.read_text(), plan_root(resolved_plan)
        ) or staging_skip_problem(resolved_plan):
            raise ShippingError(problem)
        sections = plan_sections(resolved_plan.read_text())
    except ShippingError:
        raise
    except (OSError, UnicodeError, ValueError) as error:
        raise ShippingError(
            "shipping plan failed native Complete validation"
        ) from error
    if (target := _verification_target(sections["Verification"])) is None:
        raise ShippingError(ONE_TARGET)
    return resolved_plan, target


def _verification_target(verification: str) -> str | None:
    targets = DELIVERY_TARGET_LINE.findall(verification)
    return targets[0] if len(targets) == 1 else None


def target_problem(target: str, delivery: list[Delivery]) -> str | None:
    if target.lower() == "deploy" and not delivery:
        return "Deploy target requires configured delivery checks"
    if target.lower() == "merge" and delivery:
        return "configured delivery checks need Delivery target: Deploy"
    return None


def missing_target_problem(root: Path) -> str | None:
    """A Complete plan in a repo with a valid shipping policy needs a Delivery target line."""
    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return None
    return None if policy is None else ONE_TARGET


def plan_target_problem(root: Path, verification: str) -> str | None:
    """Why the delivery target in a plan's Verification does not fit the shipping policy."""
    if (target := _verification_target(verification)) is None:
        return ONE_TARGET
    policy = load_policy(root)
    return None if policy is None else target_problem(target, policy["delivery"])


def target_notes(root: Path, base: str | None) -> list[str]:
    """One line for each changed plan whose target stops at the PR, beside the target that the shipping settings give."""
    from change_size import judged_point
    from gate_config import changed_files
    from plans import _parse_sections, is_plan_path

    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return []
    if policy is None:
        return []
    fits = "Deploy" if policy["delivery"] else "Merge"
    changed = changed_files(root, base or judged_point(root) or "HEAD") or set()
    notes: list[str] = []
    for name in sorted(changed):
        if not is_plan_path(Path(name)) or not (root / name).is_file():
            continue
        sections, _ = _parse_sections((root / name).read_text(errors="replace"))
        if _verification_target(sections.get("Verification", "")) == "PR":
            notes.append(
                f"{name}: the delivery target is PR, and the shipping settings of this "
                f"repository deliver with {fits}. ship --stage merge refuses PR. If the "
                f"person asked for the merge, write `Delivery target: {fits}` before "
                "the review."
            )
    return notes


def ship_size(root: Path, hotfix: str | None = None) -> tuple[bool, str]:
    """The size verdict `ship` reads: a big change that only moves dependency versions or pins is small, by the rule `check` applies, so it ships with no plan and no review. A hotfix's waiver compares with the commit of its target that `hotfix_point` names."""
    from change_size import merge_point, size_verdict

    verdict = size_verdict(root)
    if verdict[0]:
        return verdict
    from debt_change import dependency_bump
    from plans import default_branch_point

    point = (
        _merge_base(root, hotfix)
        if hotfix
        else merge_point(root) or default_branch_point(root)
    )
    if point is not None and dependency_bump(root, point):
        return True, "only dependency versions or pins changed"
    return verdict


def _merge_base(root: Path, commit: str) -> str | None:
    from shipping import git

    try:
        return git(root, "merge-base", "HEAD", commit).strip()
    except ShippingError:
        return None


def hotfix_point(root: Path, pull: _PullRequest, base: str) -> str | None:
    """For a hotfix, the target commit its waiver compares with: the target's tip before the merge once merged, else the pull request's base commit, else its tracking ref."""
    from ship_record import base_before_merge, route
    from shipping import remote_ref

    if not pull.head_ref.startswith("hotfix/") or route(root, pull, base) != "hotfix":
        return None
    before = (
        base_before_merge(root, pull.head_sha, pull.merge_commit_sha)
        if pull.merged
        else None
    )
    return before or pull.base_sha or remote_ref(pull.base_ref)


def review_point(shipment: Shipment) -> str | None:
    """`hotfix_point` for the review waiver; only a `hotfix/` branch fetches its pull request again, so every other shipment makes no call."""
    if not shipment.branch.startswith("hotfix/"):
        return None
    from forge import parse_gitlab_mr_url

    if found := parse_gitlab_mr_url(shipment.pr_url):
        from gitlab_ship import fetch_gitlab_pull

        pull = fetch_gitlab_pull(shipment.root, *found)[0]
    else:
        from shipping import _pr_url, _pull

        pull = _pull(shipment.root, *_pr_url(shipment.pr_url))
    return hotfix_point(shipment.root, pull, shipment.base)


def delivery_scope(
    root: Path,
    plan: Path | None,
    delivery: list[Delivery],
    infer: bool,
    hotfix: str | None = None,
) -> tuple[Path | None, str]:
    if plan is not None:
        return plan_target(root, plan)
    small, reason = ship_size(root, hotfix)
    if not small:
        found = branch_plans(root, hotfix) if infer else []
        if len(found) == 1:
            return plan_target(root, found[0])
        raise ShippingError(
            f"a big change needs a plan: {reason}; pass --plan <the branch's PLAN.md>"
        )
    return None, "Deploy" if delivery else "Merge"


def branch_plans(root: Path, hotfix: str | None = None) -> list[Path]:
    """The plans that the branch adds or changes since it left the base branch, or, for a hotfix, its target."""
    from plan_runs import changed_plan_names
    from plans import default_branch_point

    point = _merge_base(root, hotfix) if hotfix else default_branch_point(root)
    if point is None:
        return []
    return [root / name for name in changed_plan_names(root, "AM", point, "HEAD")]


def plan_scope(
    root: Path,
    plan: Path | None,
    policy: ShippingPolicy,
    pull: _PullRequest,
    hotfix: str | None,
    infer: bool,
) -> tuple[Path | None, str]:
    """The plan and delivery target; with infer, the branch's one plan when none is passed; a release or join needs no plan even when the branch is big. A hotfix's waiver compares with `hotfix`, from `hotfix_point`, before any judgment."""
    from ship_record import route

    try:
        found = delivery_scope(root, plan, policy["delivery"], infer, hotfix)
    except ShippingError:
        if plan is not None or route(root, pull, policy["base"]) not in (
            "release",
            "join",
        ):
            raise
        found = None, "Deploy" if policy["delivery"] else "Merge"
    refuse_open_runs(root, pull)
    return found


def refuse_open_runs(root: Path, pull: _PullRequest) -> None:
    """Refuse a request that is not merged while a plan of the branch leaves its run open; `deferred_problem` judges a merged one by the base branch, where the run can have passed later."""
    from plan_runs import open_runs

    if not pull.merged and (waiting := open_runs(root, branch_plans(root))):
        raise ShippingError(
            f"{', '.join(waiting)}: the Real service run is still open. Do the run, "
            "write Passed and set the plan to Complete, then run ship again "
            "(HE-REAL-SERVICE-RUN)"
        )


def resolve_scope(
    root: Path,
    plan: Path | None,
    policy: ShippingPolicy,
    fetch: Callable[[], _PullRequest],
    infer: bool,
) -> tuple[Path | None, str, _PullRequest]:
    """Validate an explicit plan and its delivery target before calling the forge; when no plan is passed, fetch the pull request so a hotfix's waiver compares with its target before any judgment."""
    if plan is not None:
        resolved_plan, target = plan_target(root, plan)
        pull = None
    else:
        pull = fetch()
        resolved_plan, target = plan_scope(
            root, None, policy, pull, hotfix_point(root, pull, policy["base"]), infer
        )
    if problem := target_problem(target, policy["delivery"]):
        raise ShippingError(problem)
    if infer and resolved_plan is not None:
        from plans import default_branch_point
        from real_service import record_problem

        name = resolved_plan.resolve().relative_to(root.resolve()).as_posix()
        if problem := record_problem(root, name, default_branch_point(root)):
            raise ShippingError(problem)
    if pull is None:
        pull = fetch()
        refuse_open_runs(root, pull)
    return resolved_plan, target, pull


def _plan_reader(
    root: Path, read_remote: Callable[[str, str], str | None] | None
) -> Callable[[str, str], str | None]:
    from plans import held_text

    seen: dict[tuple[str, str], str | None] = {}

    def _read(ref: str, name: str) -> str | None:
        key = (ref, name)
        if key not in seen:
            text = held_text(root, ref, name)
            seen[key] = (
                text
                if text is not None or read_remote is None
                else read_remote(ref, name)
            )
        return seen[key]

    return _read


def _remote_text(root: Path, owner: str, repo: str, ref: str, name: str) -> str | None:
    from pr_text import _read_remote

    try:
        return _read_remote(root, owner, repo, name, ref)
    except (OSError, ValueError):
        return None


def _github_base(
    root: Path, owner: str, repo: str, base_sha: str, head_sha: str
) -> str:
    from pr_text import _merge_base_ref

    done = subprocess.run(
        ["git", "merge-base", base_sha, head_sha],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode == 0 and (found := done.stdout.strip()):
        return found
    return _merge_base_ref(root, owner, repo, base_sha, head_sha) or base_sha


def _before_reader(
    read: Callable[[str, str], str | None],
    base_sha: str | None,
    resolve_base: Callable[[], str | None] | None,
) -> Callable[[str], str | None] | None:
    if not base_sha:
        return None
    resolved: list[str] = []

    def _read_before(old_name: str) -> str | None:
        if not resolved:
            resolved.append((resolve_base() if resolve_base else None) or base_sha)
        return read(resolved[0], old_name)

    return _read_before


def plan_in(
    root: Path,
    base_sha: str | None,
    head_sha: str,
    files: list[dict[str, JsonValue]],
    read_remote: Callable[[str, str], str | None] | None = None,
    resolve_base: Callable[[], str | None] | None = None,
) -> str | None:
    """The one plan that the PR adds, else the first plan that it adds or edits; a change that needed a plan changes one. A plan that only repoints test names or changes its layout is no such plan."""
    from plan_tests import plan_item_unchanged, plan_text_unchanged
    from plans import is_plan_path

    read = _plan_reader(root, read_remote)
    read_before = _before_reader(read, base_sha, resolve_base)
    listed = [
        (cast(str, item["filename"]), item)
        for item in files
        if item.get("status") != "removed"
        and is_plan_path(Path(cast(str, item["filename"])))
    ]
    edited = [name for name, item in listed if item.get("status") == "modified"]
    added = [name for name, item in listed if item.get("status") == "added"]
    if read_before is not None and edited and added:
        sources = [read_before(name) for name in edited]

        def _carried(name: str) -> bool:
            after = read(head_sha, name)
            return after is not None and any(
                plan_text_unchanged(before, after) for before in sources
            )

        added = [name for name in added if not _carried(name)]
        listed = [
            (name, item)
            for name, item in listed
            if item.get("status") != "added" or name in added
        ]
    if len(added) == 1:
        return added[0]
    for name, item in listed:
        if item.get("status") in {"added", "copied"}:
            return name
        after = read(head_sha, name)
        if after is None or not plan_item_unchanged(item, after, read_before):
            return name
    return None


def delivered_files(
    root: Path,
    pull: _PullRequest,
    identity: tuple[str, str, int],
    policy: ShippingPolicy,
    plan: Path | None,
    stage: str,
) -> list[dict[str, JsonValue]]:
    """The files of the PR when screens need them or the delivered stage has no plan; a delivered stage with no `--plan` for an ordinary PR that changed a plan is refused."""
    from ship_record import base_before_merge, route
    from ui_proof import changed_files

    before = base_before_merge(root, pull.head_sha, pull.merge_commit_sha)
    unplanned = (
        stage == "delivered"
        and plan is None
        and route(root, pull, policy["base"], before) is None
    )
    if not (policy["ui_paths"] or unplanned):
        return []
    files = changed_files(root, *identity)
    base_sha = pull.base_sha
    resolve_base = (
        (lambda: _github_base(root, identity[0], identity[1], base_sha, pull.head_sha))
        if base_sha
        else None
    )
    if unplanned and (
        named := plan_in(
            root,
            base_sha,
            pull.head_sha,
            files,
            lambda ref, name: _remote_text(root, identity[0], identity[1], ref, name),
            resolve_base,
        )
    ):
        raise ShippingError(
            f"--plan is missing: this PR changed {named}; pass --plan {named}"
        )
    return files


def ready_threads_and_text(
    root: Path,
    pull: _PullRequest,
    identity: tuple[str, str, int],
    found: str | None,
    needs_rebase_check: bool,
) -> None:
    from change_size import commits_problem
    from pr_text import body_problem, ready_problem

    threads = _complete_nodes(
        _graphql_pull(root, *identity, _THREADS_QUERY)[1].get("reviewThreads")
    )
    unresolved = threads is None or any(
        node.get("isResolved") is not True for node in threads
    )
    text = ready_problem(pull, root, identity[2])
    said = text.split("\n") if text else []
    extra = [
        line
        for line in (body_problem(pull.body) or "").split("\n")
        if not any(shown.startswith(line) for shown in said)
    ]
    problems = [
        "a review conversation is unresolved or uncounted" if unresolved else None,
        text,
        *extra,
        None if found in ("release", "join") else commits_problem(pull.commits),
        rebase_problem(root, "/".join(identity[:2]), pull.base_ref, pull.head_sha)
        if needs_rebase_check
        else None,
    ]
    if lines := [
        line for problem in problems if problem for line in problem.split("\n")
    ]:
        raise ShippingError("\n".join(dict.fromkeys(lines)))


def run_parallel_when(
    parallel: bool, background: Callable[[], None], foreground: Callable[[], None]
) -> None:
    """Run `background` alongside `foreground` when `parallel`, else after it."""
    if not parallel:
        foreground()
        background()
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(background)
        foreground()
        job.result()


def check_attachment(root: Path, url: str) -> str:
    """The content type of a PR attachment on GitHub; refuses a missing, empty or non-image, non-video one."""
    from shipping import gh

    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.query
        or parsed.fragment
        or not parsed.path.startswith("/user-attachments/assets/")
    ):
        raise ShippingError("UI evidence URL is not an allowed GitHub attachment")
    # Signed attachment redirects can reject HEAD; keep binary data out of stdout.
    request = ("api", "--method", "GET", "--include", "--silent")
    try:
        response = gh(root, *request, "-H", "Range: bytes=0-0", url)
    except ShippingError:
        # GitHub can time out ranged requests while a plain GET succeeds.
        try:
            response = gh(root, *request, url)
        except ShippingError as error:
            raise ShippingError(
                f"UI evidence attachment is unavailable: {url} ({error})"
            ) from error
    statuses = HTTP_STATUS_LINE.findall(response)
    if not statuses or not 200 <= int(statuses[-1]) < 300:
        raise ShippingError(f"UI evidence attachment is unavailable: {url}")
    content_types = CONTENT_TYPE_HEADER.findall(response)
    content_type = content_types[-1].lower() if content_types else ""
    if not content_type.startswith(("image/", "video/")):
        raise ShippingError("UI evidence attachment is not image or video")
    lengths = CONTENT_LENGTH_HEADER.findall(response)
    if lengths:
        try:
            if int(lengths[-1]) <= 0:
                raise ValueError
        except ValueError as error:
            raise ShippingError("UI evidence attachment has invalid length") from error
    return content_type


def _ui_evidence(
    root: Path,
    pull: _PullRequest,
    files: list[dict[str, JsonValue]],
    policy: ShippingPolicy,
    plan: Path | None,
    merged: str | None,
) -> None:
    from local_ui_proof import shown_ui_evidence

    try:
        shown_ui_evidence(
            root, pull, files, policy["ui_paths"], plan, check_attachment, merged
        )
    except ValueError as error:
        raise ShippingError(str(error)) from error


def _stage_checks(
    root: Path,
    repository: str,
    revision: str,
    policy: ShippingPolicy,
    stage: str,
    branch: str,
    remote: str,
    head: str,
) -> None:
    """Ready judges the PR head at once; delivered waits while a base check is not done."""
    if stage != "delivered":
        return _checks(root, repository, revision, policy, True)
    from delivered_wait import head_proves, wait_for_delivered_checks

    wait_for_delivered_checks(
        root,
        policy["ci_seconds"],
        revision,
        branch,
        remote,
        lambda commit: _checks(
            root, repository, commit, policy, True, push_only=True, branch=branch
        ),
        lambda: head_proves(
            root,
            revision,
            head,
            lambda: _checks(root, repository, head, policy, True),
        ),
    )


def verify_stage_files_and_checks(
    root: Path,
    pull: _PullRequest,
    identity: tuple[str, str, int],
    policy: ShippingPolicy,
    plan: Path | None,
    stage: str,
    repository: str,
    revision: str,
    merged_sha: str | None,
    remote: str,
) -> None:
    """Verify delivered files and UI evidence before reading required CI checks; a release shows no screens, because each came in through a PR into the base that showed them."""
    from ship_record import route

    if stage == "delivered" and (problem := deferred_problem(root, plan, pull)):
        raise ShippingError(problem)
    files = delivered_files(root, pull, identity, policy, plan, stage)
    if policy["ui_paths"] and route(root, pull, policy["base"]) != "release":
        _ui_evidence(root, pull, files, policy, plan, merged_sha)
    _stage_checks(
        root, repository, revision, policy, stage, pull.base_ref, remote, pull.head_sha
    )
    if (
        stage == "ready"
        and pull.base_ref == pull.default_branch
        and route(root, pull, policy["base"]) == "hotfix"
    ):
        hotfix_join(root, policy["base"], pull.base_ref, remote)


PLAN_PROBLEM = 3
JUDGE = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from pathlib import Path\n"
    "import branch_cache\n"
    "import plans\n"
    "from change_size import judged_stage\n"
    "branch_cache.passed = lambda key: False\n"
    "branch_cache.remember = lambda key: None\n"
    "plans._references = lambda root: (f'origin/{sys.argv[3]}',)\n"
    "try:\n"
    "    judged_stage(Path.cwd(), sys.argv[2], None, quick=False)\n"
    "except ValueError as error:\n"
    "    print(error)\n"
    f"    sys.exit({PLAN_PROBLEM})\n"
)


def _merged(root: Path, ours: str, theirs: str) -> list[str]:
    """The merged tree, then the files that conflict, made without the checkout or the shared rerere cache."""
    found = subprocess.run(
        ["git", "-c", "rerere.enabled=false", "merge-tree", "--write-tree"]
        + ["--name-only", "--no-messages", ours, theirs],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode not in (0, 1):
        raise ShippingError(f"a trial join failed: {found.stderr.strip()}")
    return found.stdout.splitlines()


def hotfix_join(root: Path, base: str, default: str, remote: str) -> None:
    """#1221: the base branch's own plan check, isolated from the checkout's modules, with no stored pass and the default branch as the release point, judges the hotfix's checkout from its branch point; a file of the hotfix that conflicts in the join is only named, since the join ports it."""
    from ship_actions import snapshot, snapshot_environment
    from shipping import _fetch_remote_base, git, remote_ref

    develop = _fetch_remote_base(root, base, remote, default)
    main = remote_ref(default)
    point = git(root, "merge-base", "HEAD", main).strip()
    own = set(git(root, "diff", "--name-only", point, "HEAD").splitlines())
    joined = dict.fromkeys(_merged(root, develop, "HEAD")[1:])
    if conflicts := [name for name in joined if name in own]:
        print(
            f"Hard Eng: this hotfix conflicts with {base} in {', '.join(conflicts)}; "
            "port the change there in the join."
        )
    with snapshot(root, develop, snapshot_environment(root), prepare=False) as checkout:
        hooks = checkout / ".hooks"
        if not (hooks / "change_size.py").is_file():
            raise ShippingError(
                f"{base} holds no Hard Eng plan check, so this hotfix cannot meet its plan rules"
            )
        judged = subprocess.run(
            [sys.executable, "-I", "-c", JUDGE, str(hooks), point, default],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    if judged.returncode == PLAN_PROBLEM:
        raise ShippingError(
            f"this hotfix fails {base}'s plan rules: {judged.stdout.strip()}"
        )
    if judged.returncode:
        raise ShippingError(
            f"{base}'s plan check could not run on this hotfix; {base} and {default} hold different Hard Eng versions: {judged.stderr.strip()}"
        )
