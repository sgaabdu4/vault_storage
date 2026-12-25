"""What ship says about a Hard Eng release that is newer than the installed one."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from update_runner import (
    LOG_FILE,
    NO_NEWER,
    UPDATE_BRANCH,
    UPDATE_COMMAND,
    UPDATE_REF,
    UpdateNeeded,
    installed_revision,
    last_result,
    revision_at,
    update_base,
    update_running,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    import debt
    from gate_config import Gate

OTHER_CODE = (
    f"The push of {UPDATE_BRANCH} failed. The pre-push hook {{hook}} is a link to the "
    "Hard Eng code in {checkout}. That code is release {held}, and this push is release "
    "{pushed}. So a failed check above is no result for the pushed release: do not fix "
    "it yet. First delete the link: `rm {hook}`. Then run setup again in the root folder "
    "of this project, which installs the hook as a file: `{setup}`. Then run "
    f"`{UPDATE_COMMAND}` again."
)


def fix_steps(root: Path, repair: bool | None = None) -> str:
    """What to do about a failed check of the update branch."""
    from debt import base_record, repair_counts
    from debt_change import own_record
    from gate_config import BASE_FIRST, DEBT_FILE

    base = update_base(root)
    tip = f"origin/{base}"
    if repair is None:
        release = revision_at(root, f"origin/{UPDATE_BRANCH}")
        repair = release is not None and release == revision_at(root, tip)
    if repair:
        from forge import request_word
        from update_checkout import holds_alone

        counted, alone = repair_counts(root, tip), holds_alone(root, tip)
        return repair_fix_steps(base, request_word(root), counted, alone)
    again = f"After it merges, run `{UPDATE_COMMAND}` again."
    if base_record(root, tip) is None:
        return (
            f"{base} holds no {DEBT_FILE} yet, so the first record refuses most fixes beside "
            f"the update (only `environments/*.json` fixes for HE-ENV-CONFIG and their plan may "
            f"be committed on {UPDATE_BRANCH}): fix other checks on {base}, in a separate pull "
            f"request. {BASE_FIRST} {again}"
        )
    if own_record(root, tip) is None:
        return f"Fix its checks on {base}, in a separate pull request. {BASE_FIRST} {again}"
    where, unavailable = update_place(root)
    return unavailable or counted_fix_steps(base, where)


def counted_fix_steps(base: str, where: str) -> str:
    """The record of the base can hold lines that are fixed there already, so only the refusal of the debt rule names a count."""
    from debt import ADOPT
    from gate_config import DEBT_FILE

    return (
        f"Fix its checks on branch {UPDATE_BRANCH} only with clean non-schema `environments/*.json` fixes for "
        f"HE-ENV-CONFIG and their plan, which stay uncounted in {DEBT_FILE}: commit them {where}, "
        f"then run `{UPDATE_COMMAND}` from that worktree to push them. Fix other checks on {base} first, "
        f"in a separate pull request. In that pull request, also run {ADOPT} and commit its changes. "
        f"If HE-DEBT-SHRINK-ONLY still refuses that pull request, do the step that the refusal names. "
        f"After the pull request merges, run `{UPDATE_COMMAND}` again."
    )


def update_place(root: Path) -> tuple[str, str | None]:
    """Where the update branch takes a commit, else why its worktree cannot."""
    from update_pr import publishing_checkout

    existing, unavailable = publishing_checkout(root)
    if existing is not None:
        return f"in {existing}", unavailable
    return own_worktree(root), unavailable


def own_worktree(root: Path) -> str:
    folder = root.parent / f"{root.name}-hard-eng-update"
    return f"in its own worktree (`git worktree add {folder} {UPDATE_BRANCH}`)"


def repair_fix_steps(base: str, request: str, counted: bool, alone: bool) -> str:
    """A repair brings no other release, so the debt rule judges it with any fix beside it as ordinary work; the fix goes on the base, and setup builds the repair there again. Setup keeps a branch that `alone` holds commits of a person, so that branch gets another name first."""
    from debt import ADOPT
    from hook_chain import SETUP_COMMAND

    adopt = f"Then run {ADOPT} on that branch and commit what it changes. "
    refused = f"If HE-DEBT-SHRINK-ONLY fails on that {request}, do the step that its message names. "
    rename = (
        f"rename {UPDATE_BRANCH}, because it also holds commits that are not part of the repair; "
        f"they stay on the new name: `git branch -m {UPDATE_BRANCH} <name>`. Then "
    )
    return (
        f"{UPDATE_BRANCH} holds a repair of the Hard Eng install. Do not commit the fix there: make "
        f"a new branch from {base} and fix the failing checks on it. {adopt if counted else ''}Open a "
        f"{request} into {base}. {refused if counted else ''}After that {request} merges, "
        f"{rename if alone else ''}run setup again in the root folder of this project: "
        f'`{SETUP_COMMAND}`. If setup prints "ready on {UPDATE_BRANCH}", run `{UPDATE_COMMAND}` '
        'again. If setup prints "Installed files are not committed", this project refused the commit '
        f"of the repair: remove the cause that the brackets name, with a {request} into {base} when a "
        "tracked file holds it. Do not commit the files yourself: the repair is not in this folder. Then run setup again. If setup prints "
        f'"{NO_NEWER}" and not "Installed files are not committed", no repair is needed: close the '
        f"{request} of {UPDATE_BRANCH} if one is open. In each other case, do the step that setup "
        "names, then run setup again."
    )


def other_code_note(root: Path, hook: Path | None) -> str:
    """The text for a push that `hook` refused, when the hook is the linked form of the Hard Eng launcher and starts the code of a checkout with another release than the pushed one; empty else. A launcher file starts the code of the pushed checkout, and a project's own hook is not judged here."""
    from hook_chain import SETUP_COMMAND
    from hook_launchers import is_own

    if hook is None or not hook.is_symlink():
        return ""
    checkout = hook.resolve().parent.parent
    held = installed_revision(checkout) if is_own(checkout, hook) else None
    pushed = revision_at(root, UPDATE_REF)
    if not isinstance(held, str) or not pushed or held == pushed:
        return ""
    return OTHER_CODE.format(
        hook=shlex.quote(str(hook)),
        checkout=checkout,
        held=held[:12],
        pushed=pushed[:12],
        setup=SETUP_COMMAND,
    )


def _git_changed_paths(root: Path, tip: str, head: str) -> set[str] | None:
    import subprocess

    done = subprocess.run(
        ["git", "diff", "--name-only", "--no-renames", "-z", tip, head],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return None
    return set(done.stdout.split("\0")) - {""}


def _linear_commits(
    root: Path, tip: str, head: str
) -> list[tuple[str, str, list[str], set[str]]] | None:
    import subprocess

    from update_pr import generated_commits

    span = f"{tip}..{head}"
    merges = subprocess.run(
        ["git", "rev-list", "--merges", span],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if merges.returncode != 0 or merges.stdout.strip():
        return None
    done = subprocess.run(
        [
            "git",
            "-c",
            "core.quotepath=off",
            "log",
            "--reverse",
            "--topo-order",
            "--no-renames",
            "--format=%x01%H%x1f%s",
            "--name-only",
            span,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        return None
    out: list[tuple[str, str, list[str], set[str]]] = []
    for sha, subject, files in generated_commits(done.stdout.splitlines()):
        names = [name for name in files if name]
        out.append((sha, subject, names, {name for name in names}))
    return out


def _valid_first_record_blob(
    record: debt.Record,
    head_gate_table: Callable[[], dict[str, tuple[str, Gate]]],
) -> bool:
    if (
        record.pending
        or not record.lines()
        or record.schedules != [(record.lines(), 0)]
    ):
        return False
    return _recordable_record(head_gate_table(), record)


def _load_debt_commit(tree: Path, sha: str) -> tuple[str, debt.Record] | None:
    import json

    import debt
    import update_drops
    from gate_config import DEBT_FILE
    from project_files import git_file

    if (
        update_drops.git_blob_mode(tree, sha, DEBT_FILE)
        not in update_drops.REGULAR_MODES
    ):
        return None
    raw = git_file(tree, sha, DEBT_FILE)
    if raw is None:
        return None
    return raw, debt.parse(json.loads(raw))


def _valid_first_debt_commit(
    tree: Path,
    tip: str,
    sha: str,
    companion: bool,
    head_gate_table: Callable[[], dict[str, tuple[str, Gate]]],
) -> bool:
    import debt
    from gate_config import WAITING_HEAD

    loaded = _load_debt_commit(tree, sha)
    if loaded is None:
        return False
    raw, record = loaded
    if record.pending:
        if not raw.startswith(WAITING_HEAD):
            return False
        before = debt.base_record(tree, tip)
        if before is None:
            return not record.gates and not record.rules and not record.schedules
        return (
            record.gates == before.gates
            and record.rules == before.rules
            and record.schedules == before.schedules
        )
    return companion and _valid_first_record_blob(record, head_gate_table)


def _commit_zero_valid(
    subject: str, files: set[str], rev_base: str, rev_update: str
) -> bool:
    from gate_config import SOURCE_FILE
    from project_files import UPDATE_SUBJECT
    from update_runner import REPAIR_SUBJECT

    if rev_update != rev_base:
        return SOURCE_FILE in files and subject.startswith(UPDATE_SUBJECT)
    return subject == REPAIR_SUBJECT


def _valid_debt_commits(
    tree: Path,
    tip: str,
    changed: set[str],
    debt_commits: list[tuple[int, str, str, set[str]]],
    revision_update: bool,
    companion: bool,
    head_gate_table: Callable[[], dict[str, tuple[str, Gate]]],
) -> bool:
    from gate_config import DEBT_FILE
    from update_pr import RECORD_SUBJECT

    if not debt_commits:
        return True
    if len(debt_commits) == 1:
        return DEBT_FILE in changed
    first_idx, first_sha, _, _ = debt_commits[0]
    follow = debt_commits[1:]
    if len(follow) > 1 and not companion:
        return False
    return (
        revision_update
        and first_idx == 0
        and _valid_first_debt_commit(tree, tip, first_sha, companion, head_gate_table)
        and all(
            subject == RECORD_SUBJECT and files == {DEBT_FILE}
            for _, _, subject, files in follow
        )
        and all(
            (loaded := _load_debt_commit(tree, sha)) is not None
            and _valid_first_record_blob(loaded[1], head_gate_table)
            for _, sha, _, _ in follow[:-1]
        )
    )


def _commits_pure(
    tree: Path,
    tip: str,
    head: str,
    rev_base: str,
    rev_update: str,
    changed: set[str],
    non_debt: set[str],
    deleted_refs: set[str],
    companion: set[str],
    head_gate_table: Callable[[], dict[str, tuple[str, Gate]]],
) -> bool:
    from gate_config import DEBT_FILE
    from update_pr import RECORD_SUBJECT, generated

    commits = _linear_commits(tree, tip, head)
    if not commits:
        return False
    if not _commit_zero_valid(commits[0][1], commits[0][3], rev_base, rev_update):
        return False
    non_debt_seen: set[str] = set()
    debt_commits: list[tuple[int, str, str, set[str]]] = []
    debt_only = {DEBT_FILE}
    allowed_paths = changed | debt_only
    extra_follow = deleted_refs | companion
    for index, (sha, subject, files, file_set) in enumerate(commits):
        if not file_set or not file_set <= allowed_paths:
            return False
        if index > 0 and (
            generated(subject, files)
            or not (
                (subject == RECORD_SUBJECT and file_set == debt_only)
                or file_set <= extra_follow
            )
        ):
            return False
        commit_non_debt = file_set - debt_only
        if (
            commit_non_debt - companion
        ) & non_debt_seen or not commit_non_debt <= non_debt:
            return False
        non_debt_seen |= commit_non_debt
        if DEBT_FILE in file_set:
            debt_commits.append((index, sha, subject, file_set))
    return non_debt_seen == non_debt and _valid_debt_commits(
        tree,
        tip,
        changed,
        debt_commits,
        rev_update != rev_base,
        bool(companion),
        head_gate_table,
    )


def _recordable_record(
    table: dict[str, tuple[str, Gate]], current: debt.Record
) -> bool:
    import debt
    import debt_rules

    if current.pending:
        return False
    for key, lines in current.gates.items():
        entry = table.get(key)
        if entry is None or not debt.recordable(entry[1]) or debt.never_recorded(lines):
            return False
    for rule, lines in current.rules.items():
        if any(debt_rules.never_recorded(rule, hit) for hit in lines):
            return False
    return True


def _valid_update_debt(
    tree: Path,
    tip: str,
    rev_base: str,
    rev_update: str,
    non_debt: set[str],
    head_gate_table: Callable[[], dict[str, tuple[str, Gate]]],
) -> bool:
    import debt
    import update_drops
    import update_gates
    from gate_config import DEBT_FILE

    mode = update_drops.git_blob_mode(tree, "HEAD", DEBT_FILE)
    before = debt.base_record(tree, tip)
    table = head_gate_table()
    changed_gates = update_gates.changed_gate_keys(
        tree, tip, non_debt, current_table=table
    )
    hook_changed = any(name.startswith(".hooks/") for name in non_debt)
    if mode is None:
        return (
            before is not None
            and set(before.gates) <= changed_gates
            and (not before.rules or hook_changed)
        )
    if mode not in update_drops.REGULAR_MODES:
        return False
    if before is None and rev_update == rev_base:
        return False
    current = debt.load_record(tree)
    if current is None or not current.lines() or not _recordable_record(table, current):
        return False
    if before is None:
        return current.schedules == [(current.lines(), 0)]
    if any(
        current.gates.get(key) != before.gates.get(key) and key not in changed_gates
        for key in current.gates.keys() | before.gates.keys()
    ):
        return False
    if not hook_changed and any(
        current.rules.get(rule) != before.rules.get(rule)
        for rule in current.rules.keys() | before.rules.keys()
    ):
        return False
    return current.schedules == debt.added_schedule(current, before)


def _required_checks(tree: Path, tip: str) -> list[str]:
    from project_files import git_file, parse_project_text
    from shipping import _policy_block, load_policy

    checks: set[str] = set()
    policy = load_policy(tree, required=False)
    if policy:
        checks.update(policy["checks"])
    base_text = git_file(tree, tip, "hard-eng.gates.json")
    if base_text is not None:
        base_policy = _policy_block(
            parse_project_text(base_text, "hard-eng.gates.json"), False
        )
        if base_policy:
            checks.update(base_policy["checks"])
    return sorted(checks)


def _classify_update_tree(
    tree: Path, tip: str, non_debt: set[str]
) -> tuple[tuple[str, str, set[str]], set[str]] | None:
    import debt
    import debt_change
    import update_drops

    kind, proven, companion = debt_change.classify_first_record(tree, tip, non_debt)
    if proven is None:
        return None
    if kind == "sole":
        return proven, set()
    if debt.base_record(tree, tip) is not None:
        return None
    allowed_modes = update_drops.REGULAR_MODES | {None}
    if any(
        update_drops.git_blob_mode(tree, "HEAD", path) not in allowed_modes
        for path in companion
    ):
        return None
    return proven, companion


def _companion_env_clean(tree: Path, tip: str) -> bool:
    import debt
    import debt_rules

    return debt_rules.clean_env_fix(
        tree, tip, debt.load_record(tree) or debt.Record({}, {}), check_disk=True
    )


def _verified_update_tree(
    root: Path, tip: str, head_sha: str, is_gitlab: bool
) -> tuple[str, str, list[str], tuple[frozenset[str], frozenset[str]] | None] | None:
    from gate_config import DEBT_FILE
    from shipping import _sha
    from update_pr import fetch_update_branch, git_lines, holds
    from update_runner import candidate_worktree, installed_revision, revision_at

    head = _sha(head_sha, "update head")
    if not fetch_update_branch(root):
        return None
    remote_ref = f"refs/remotes/origin/{UPDATE_BRANCH}"
    remote_tip = (
        git_lines(root, "rev-parse", "--verify", "--quiet", remote_ref) or [""]
    )[0]
    if remote_tip.lower() != head or not holds(root, tip, head):
        return None
    installed, rev_base = installed_revision(root), revision_at(root, tip)
    if installed is None or rev_base is None or rev_base != installed:
        return None
    changed = _git_changed_paths(root, tip, head)
    if not changed or not (non_debt := changed - {DEBT_FILE}):
        return None
    with candidate_worktree(root, head, hooks=False) as tree:
        classified = _classify_update_tree(tree, tip, non_debt)
        if classified is None:
            return None
        proven, companion = classified
        update_paths = non_debt - companion
        rev_update, base_rev, deleted_refs = proven
        table_cache: list[dict[str, tuple[str, Gate]]] = []

        def head_gate_table() -> dict[str, tuple[str, Gate]]:
            if not table_cache:
                import update_gates

                table_cache.append(
                    update_gates.gate_table((tree / "hard-eng.gates.json").read_text())
                )
            return table_cache[0]

        if (
            base_rev != rev_base
            or not _commits_pure(
                tree,
                tip,
                head,
                rev_base,
                rev_update,
                changed,
                non_debt,
                deleted_refs,
                companion,
                head_gate_table,
            )
            or (
                DEBT_FILE in changed
                and not _valid_update_debt(
                    tree, tip, rev_base, rev_update, update_paths, head_gate_table
                )
            )
            or (companion and not _companion_env_clean(tree, tip))
        ):
            return None
        required = _required_checks(tree, tip)
        sharded: tuple[frozenset[str], frozenset[str]] | None = None
        if is_gitlab:
            from gitlab_tools import gitlab_sharded_hard_eng_prereqs

            sharded = gitlab_sharded_hard_eng_prereqs(tree)
        return rev_base, rev_update, required, sharded


def github_task(root: Path, repository: str, task: str, base: str) -> bool:
    """Whether the PR at `task` brings work of its own from a branch of this repository into `base`."""
    import json

    from shipping import _pr_url, gh

    owner, name, number = _pr_url(task)
    if f"{owner}/{name}".lower() != repository:
        return False
    fields = "baseRefName,headRefName,isCrossRepository"
    viewed = json.loads(
        gh(root, "pr", "view", str(number), "-R", repository, "--json", fields)
    )
    return (
        isinstance(viewed, dict)
        and viewed.get("baseRefName") == base
        and viewed.get("headRefName") != UPDATE_BRANCH
        and viewed.get("isCrossRepository") is False
    )


def _github_blocked_pr(root: Path, task: str, base: str) -> tuple[str, str, str] | None:
    import json

    from shipping import _sha, gh, git, origin_repository

    repository = origin_repository(git(root, "remote", "get-url", "origin").strip())
    rows = json.loads(
        gh(
            root,
            "pr",
            "list",
            "-R",
            repository,
            "--head",
            UPDATE_BRANCH,
            "--state",
            "open",
            "--json",
            "url,headRefOid,headRefName,isCrossRepository,baseRefName",
        )
    )
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    pull = next(
        (
            row
            for row in rows
            if row.get("isCrossRepository") is False
            and row.get("baseRefName") == base
            and row.get("headRefName") == UPDATE_BRANCH
        ),
        None,
    )
    if pull is None or not isinstance(url := pull.get("url"), str) or not url:
        return None
    if not github_task(root, repository, task, base):
        return None
    return url, repository, _sha(pull.get("headRefOid"), "update PR head")


def _github_commit_statuses(
    root: Path, repository: str, sha: str, description: str
) -> dict[str, str]:
    from shipping import ShippingError, _json, _pages, gh

    endpoint = f"repos/{repository}/commits/{sha}/status?per_page=100"
    value = _json(gh(root, "api", "--paginate", "--slurp", endpoint), description)
    if not isinstance(value, list) or not value:
        raise ShippingError(f"{description} pagination is invalid")
    for page in value:
        if not isinstance(page, dict):
            raise ShippingError(f"{description} pagination is invalid")
        reported = page.get("sha")
        if not isinstance(reported, str) or reported.lower() != sha:
            raise ShippingError(f"{description} is stale")
    statuses: dict[str, str] = {}
    for row in _pages(value, "statuses", description):
        if not isinstance(row, dict):
            raise ShippingError(f"{description} must contain status objects")
        context = row.get("context")
        if not isinstance(context, str) or not context:
            raise ShippingError(f"{description} has invalid context")
        statuses[context] = str(row.get("state") or "").upper()
    return statuses


def _suite_matches_pr(prs: object, pr_number: int) -> bool:
    if not isinstance(prs, list) or not prs:
        return True
    return any(isinstance(pr, dict) and pr.get("number") == pr_number for pr in prs)


def _github_head_suites(
    root: Path, repository: str, head: str, pr_number: int, source: str
) -> dict[int, tuple[int, str, str]]:
    from shipping import _api_items

    runs = _api_items(
        root,
        f"repos/{repository}/actions/runs?head_sha={head}&per_page=100",
        "workflow_runs",
        "update workflow runs",
    )
    applicable_events = {"pull_request", "pull_request_target", "push"}
    applicable: dict[int, tuple[int, str, str]] = {}
    for run in runs:
        run_sha = run.get("head_sha")
        if run_sha is not None and (
            not isinstance(run_sha, str) or run_sha.lower() != head
        ):
            continue
        suite_id, wf_id = run.get("check_suite_id"), run.get("workflow_id")
        if not (
            isinstance(suite_id, int)
            and not isinstance(suite_id, bool)
            and isinstance(wf_id, int)
            and not isinstance(wf_id, bool)
        ):
            continue
        event = str(run.get("event") or "")
        branch = str(run.get("head_branch") or "")
        pr_ok = event not in {
            "pull_request",
            "pull_request_target",
        } or _suite_matches_pr(run.get("pull_requests"), pr_number)
        if event in applicable_events and branch == source and pr_ok:
            applicable[suite_id] = (wf_id, event, branch)
    return applicable


def _suite_id_of(suite: object) -> int | None:
    if isinstance(suite, dict):
        raw = suite.get("id")
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
    return None


def _app_id_of(app: object) -> tuple[int | None, bool]:
    if not isinstance(app, dict):
        return None, False
    is_actions = app.get("slug") == "github-actions"
    raw = app.get("id")
    app_id = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
    return app_id, is_actions


def _required_github_checks_ok(
    latest: dict[tuple[str, tuple[int, str, str]], tuple[str, str]],
    statuses: dict[str, str],
    required: list[str],
    blocked_outcomes: set[str],
) -> bool:
    req_set = set(required)
    if not req_set <= ({name for name, _ in latest} | set(statuses)):
        return False
    for (name, _), (status, conclusion) in latest.items():
        if name not in req_set:
            continue
        if status != "completed" or conclusion in blocked_outcomes:
            return False
    return all(
        state in {"SUCCESS", "FAILURE", "ERROR"}
        for context, state in statuses.items()
        if context in req_set
    )


def github_failed_checks(
    root: Path,
    repository: str,
    head: str,
    required: list[str],
    pr_number: int,
    source: str = UPDATE_BRANCH,
) -> set[str] | None:
    from gate_config import JsonValue
    from shipping import _api_items, _check_revision, newest_run
    from update_pr import FAILED, SKIPPED

    applicable = _github_head_suites(root, repository, head, pr_number, source)
    endpoint = f"repos/{repository}/commits/{head}/check-runs?per_page=100&filter=all"
    listed = _api_items(root, endpoint, "check_runs", "update checks")
    grouped: dict[tuple[str, tuple[int, str, str]], list[dict[str, JsonValue]]] = {}
    app_grouped: dict[
        tuple[str, int | None, int | None], list[dict[str, JsonValue]]
    ] = {}
    for run in listed:
        name = run.get("name")
        if not isinstance(name, str) or not name:
            return None
        _check_revision(run, head)
        suite_id = _suite_id_of(run.get("check_suite"))
        if suite_id is not None and suite_id in applicable:
            grouped.setdefault((name, applicable[suite_id]), []).append(run)
            continue
        app_id, is_actions = _app_id_of(run.get("app"))
        if is_actions:
            continue
        app_grouped.setdefault((name, app_id, suite_id), []).append(run)
    latest: dict[tuple[str, tuple[int, str, str]], tuple[str, str]] = {}
    for key, runs in grouped.items():
        newest = newest_run(runs)
        latest[key] = (
            str(newest.get("status") or "").lower(),
            str(newest.get("conclusion") or "").upper(),
        )
    statuses = _github_commit_statuses(root, repository, head, "update statuses")
    if not _required_github_checks_ok(
        latest, statuses, required, SKIPPED | {"CANCELLED"}
    ):
        return None
    real_failures = FAILED - {"CANCELLED"}
    confirmed = {
        f"actions:{wf_id}:{name}"
        for (name, (wf_id, _, _)), (status, conclusion) in latest.items()
        if status == "completed" and conclusion in real_failures
    } | {
        f"status:{ctx}"
        for ctx, state in statuses.items()
        if state in {"FAILURE", "ERROR"}
    }
    if not confirmed:
        return None
    app_failed = {
        f"app:{app_id}:{name}"
        for (name, app_id, _), runs in app_grouped.items()
        for newest in (newest_run(runs),)
        if str(newest.get("status") or "").lower() == "completed"
        and str(newest.get("conclusion") or "").upper() in real_failures
    }
    return confirmed | app_failed


def _github_base_failed_checks(
    root: Path, repository: str, base: str, tip: str
) -> set[str]:
    from gate_config import JsonValue
    from shipping import _api_items, _check_revision, _push_runs, newest_run
    from update_pr import FAILED

    failed = {
        f"status:{ctx}"
        for ctx, state in _github_commit_statuses(
            root, repository, tip, "base statuses"
        ).items()
        if state in {"FAILURE", "ERROR"}
    }
    suite_workflows: dict[int, int] = {}
    for run in _push_runs(root, repository, tip, base):
        suite_id, wf_id = run.get("check_suite_id"), run.get("workflow_id")
        if (
            isinstance(suite_id, int)
            and not isinstance(suite_id, bool)
            and isinstance(wf_id, int)
            and not isinstance(wf_id, bool)
        ):
            suite_workflows[suite_id] = wf_id
    endpoint = f"repos/{repository}/commits/{tip}/check-runs?per_page=100&filter=all"
    listed = _api_items(root, endpoint, "check_runs", "base checks")
    by_key: dict[str, list[dict[str, JsonValue]]] = {}
    for run in listed:
        name = run.get("name")
        if not isinstance(name, str) or not name:
            continue
        suite_id = _suite_id_of(run.get("check_suite"))
        if suite_id in suite_workflows:
            by_key.setdefault(f"actions:{suite_workflows[suite_id]}:{name}", []).append(
                run
            )
    real_failures = FAILED - {"CANCELLED"}
    for key, candidates in by_key.items():
        latest = newest_run(candidates)
        _check_revision(latest, tip)
        if (
            str(latest.get("status") or "").lower() == "completed"
            and str(latest.get("conclusion") or "").upper() in real_failures
        ):
            failed.add(key)
    return failed


def _block_reason(
    root: Path,
    tip: str,
    rev_base: str,
    rev_update: str,
    failed: set[str],
    on_base: set[str],
) -> str | None:
    import update_drops
    from gate_config import DEBT_FILE

    if failed <= on_base:
        return "base"
    if rev_base != rev_update:
        return "upgrade"
    if update_drops.git_blob_mode(root, tip, DEBT_FILE) is None:
        return "first_debt"
    return None


def _base_blocked_detail(root: Path, task: str) -> tuple[str, str, str] | None:
    """Return `(url, base, reason)` when a failing verified update PR/MR needs a base repair first."""
    import subprocess

    from forge import detect_forge
    from update_runner import fetch_base, update_base

    is_gitlab = detect_forge(root) == "gitlab"
    try:
        base = update_base(root)
        tip = fetch_base(root, base)
        if is_gitlab:
            from gitlab_tools import (
                gitlab_base_failed_jobs,
                gitlab_blocked_mr,
                gitlab_mr_failed_jobs,
            )

            blocked_mr = gitlab_blocked_mr(root, task, base, UPDATE_BRANCH)
            if blocked_mr is None:
                return None
            url, head, mr = blocked_mr
            verified = _verified_update_tree(root, tip, head, True)
            if verified is None:
                return None
            rev_base, rev_update, required, sharded = verified
            failed = gitlab_mr_failed_jobs(root, mr, required, sharded)
            if not failed:
                return None
            on_base = gitlab_base_failed_jobs(root, base, tip)
        else:
            from shipping import _pr_url

            blocked_pr = _github_blocked_pr(root, task, base)
            if blocked_pr is None:
                return None
            url, repository, head = blocked_pr
            verified = _verified_update_tree(root, tip, head, False)
            if verified is None:
                return None
            rev_base, rev_update, required, _ = verified
            failed = github_failed_checks(
                root, repository, head, required, _pr_url(url)[2]
            )
            if not failed:
                return None
            on_base = _github_base_failed_checks(root, repository, base, tip)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    reason = _block_reason(root, tip, rev_base, rev_update, failed, on_base)
    return (url, base, reason) if reason is not None else None


def base_blocked(root: Path, task: str) -> tuple[str, str] | None:
    """The update PR/MR and its base when a repair PR/MR at `task` targeting the update base may ship ahead of a failing verified `hard-eng/update` PR/MR."""
    detail = _base_blocked_detail(root, task)
    return (detail[0], detail[1]) if detail is not None else None


def after_merge_steps(base: str) -> str:
    """What brings the open update onto `base` after another PR/MR merged there first."""
    return (
        f"After it merges, run `{UPDATE_COMMAND}`. "
        f"If `{UPDATE_BRANCH}` or `origin/{UPDATE_BRANCH}` stays behind `origin/{base}` "
        f"with cleanup or debt-record commits, save each tip locally first "
        f"(`git branch <remote-backup> origin/{UPDATE_BRANCH}` before running `{UPDATE_COMMAND}`, "
        f"and `git branch <local-backup> {UPDATE_BRANCH}` for local-only cleanup). "
        f"Then detach any worktree, delete local `{UPDATE_BRANCH}`, "
        f"run `python3 .hooks/hard-eng.py update`, cherry-pick only cleanup commits that "
        f"`origin/{base}` does not already carry onto `{UPDATE_BRANCH}` "
        f"(never old debt-record commits; `{UPDATE_COMMAND}` regenerates debt), "
        f"and run `{UPDATE_COMMAND}`. "
        f"Only if `{UPDATE_COMMAND}` refuses to replace `origin/{UPDATE_BRANCH}` "
        f"because remote cleanup or debt-record commits sit on it, delete remote `{UPDATE_BRANCH}` with "
        f"`git push --force-with-lease={UPDATE_BRANCH}:$(git rev-parse <remote-backup>) origin --delete {UPDATE_BRANCH}` "
        f"and run `{UPDATE_COMMAND}` again."
    )


def base_first_note(root: Path, revision: str, task: str) -> str | None:
    """Ship goes on for the task PR/MR at `task` when it targets the update base and a failing verified update needs a base repair first."""
    if update_running(root):
        return None
    if (blocked := _base_blocked_detail(root, task)) is None:
        return None
    url, base, reason = blocked
    follow = after_merge_steps(base)
    if reason == "base":
        return (
            f"Hard Eng: newer verified revision {revision} came before this PR opened, but the update "
            f"PR {url} fails only on checks that also fail on origin/{base}, so this PR ships first. "
            f"{follow}"
        )
    if reason == "upgrade":
        return (
            f"Hard Eng: newer verified revision {revision} came before this PR opened. "
            f"The verified update {url} fails checks on the newer Hard Eng revision, "
            f"so this repair ships first. {follow}"
        )
    from gate_config import DEBT_FILE

    return (
        f"Hard Eng: newer verified revision {revision} came before this PR opened. "
        f"The verified update {url} fails checks while origin/{base} has no {DEBT_FILE} yet, "
        f"so this repair ships first. {follow}"
    )


def stale_error(root: Path, revision: str) -> ValueError:
    if update_running(root):
        return ValueError(
            f"Hard Eng update to newer verified revision {revision} is still running in the "
            f"background ({LOG_FILE}). Wait for it to finish without starting another update, "
            "then reverify before shipping or claiming completion."
        )
    from update_pr import next_step

    return UpdateNeeded(
        f"Hard Eng freshness check found newer verified revision {revision}, published "
        f"before this PR was opened. Last update result: {last_result(root).rstrip('.')}. "
        f"{next_step(root)} "
        "Shipping stays blocked until this branch contains the current Hard Eng; then reverify."
    )


def newer_notice(root: Path, revision: str) -> str:
    if update_running(root):
        return (
            f"Hard Eng notice: an update to newer verified revision {revision} is running "
            f"in the background ({LOG_FILE}); this ship goes on with the installed revision."
        )
    return (
        f"Hard Eng notice: newer verified revision {revision} exists; this ship goes on with "
        f"the installed revision. To update, run `{UPDATE_COMMAND}`, then reverify."
    )
