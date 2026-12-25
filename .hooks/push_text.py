"""The quick judgements of a push whose full check is left to CI: plan stage, plan records and changed-line text rules."""

import json
import os
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from shipping import ShippingPolicy

EXCLUDED_PUSH_BRANCHES = frozenset(
    {
        "refs/heads/main",
        "refs/heads/master",
        "refs/heads/develop",
        "refs/heads/hard-eng/update",
    }
)


def package_in_submodule(root: Path, revision: str) -> bool:
    """A package of the pushed gates file that sits in a submodule needs its files in the copy."""
    from shipping import ShippingError, git

    try:
        config = json.loads(git(root, "show", f"{revision}:hard-eng.gates.json"))
        if not isinstance(config, dict):
            return True
        paths = [package["path"] for package in config.get("packages", [])]
        needs_check = any(
            ".." in Path(path).parts or os.path.normpath(path) != "." for path in paths
        )
    except (ShippingError, ValueError, TypeError, KeyError, AttributeError):
        return True
    if not needs_check:
        return False
    modules_blob = f"{revision}:.gitmodules"
    has_modules = subprocess.run(
        ["git", "cat-file", "-e", modules_blob],
        cwd=root,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if has_modules.returncode != 0:
        return False
    listed = subprocess.run(
        [
            "git",
            "config",
            "--blob",
            modules_blob,
            "-z",
            "--get-regexp",
            r"^submodule\..*\.path$",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode == 1 and not listed.stderr.strip():
        return False
    if listed.returncode != 0:
        return True
    modules: list[Path] = []
    for entry in filter(None, listed.stdout.split("\0")):
        _, sep, value = entry.partition("\n")
        if not sep or not value:
            return True
        modules.append(Path(os.path.normpath(value)))
    return any(
        ".." in Path(path).parts or Path(os.path.normpath(path)).is_relative_to(module)
        for path in paths
        for module in modules
    )


def runs_every_gate(root: Path, revision: str, base: str) -> bool:
    """Whether the pass that ran with an earlier base ran every gate that a full check against this base selects; any doubt is False."""
    import contextlib
    import io

    from gate_config import load_groups
    from process_group import PASSED_FILE, state_path
    from project_files import clean_tree

    try:
        ran = {
            tuple(gate)
            for gate in json.loads(state_path(root, PASSED_FILE).read_text())["gates"]
        }
        if clean_tree(root) != (revision, True):
            return False
        with contextlib.redirect_stdout(io.StringIO()):
            groups = load_groups(root, base)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        ImportError,
        subprocess.SubprocessError,
    ):
        return False
    return {
        (group["path"], gate["name"]) for group in groups for gate in group["checks"]
    } <= ran


def spared(root: Path, revision: str, base: str | None) -> tuple[bool, bool]:
    """Say so when a full check passed on this exact commit with this base, or with an earlier one that ran every gate this base selects; give whether it did and whether its base was earlier."""
    from process_group import passed_minutes, passed_note

    found = None if base is None else passed_minutes(root, revision, base)
    if (
        found is not None
        and found[1]
        and not runs_every_gate(root, revision, str(base))
    ):
        found = None
    if found is not None:
        print(passed_note(*found), flush=True)
    return found is not None, bool(found and found[1])


def _is_shallow(root: Path) -> bool:
    from challenge import git_text

    try:
        return git_text(root, "rev-parse", "--is-shallow-repository") == "true"
    except (subprocess.CalledProcessError, OSError):
        return False


def _has_complete_plan_at(root: Path, revision: str) -> bool:
    from plan_texts import _blob_text
    from plans import _git_output, is_plan_path, plan_status

    try:
        top = _git_output(root, "ls-tree", "--name-only", "-z", revision).split("\0")
    except (subprocess.CalledProcessError, OSError):
        return True
    candidates = [name for name in top if name and is_plan_path(Path(name))]
    if "features" in top:
        try:
            nested = _git_output(
                root, "ls-tree", "-r", "--name-only", "-z", revision, "--", "features"
            ).split("\0")
        except (subprocess.CalledProcessError, OSError):
            return True
        candidates.extend(name for name in nested if name and is_plan_path(Path(name)))
    return any(
        (text := _blob_text(root, revision, name)) is not None
        and plan_status(text) == "Complete"
        for name in candidates
    )


def _check_shallow_boundary(root: Path, revision: str, base_branch: str) -> None:
    if _is_shallow(root) and _has_complete_plan_at(root, revision):
        raise ValueError(
            "Cannot verify branch history for challenge on a shallow clone; "
            "run `git fetch --unshallow` and "
            f"`git fetch origin {base_branch}:refs/remotes/origin/{base_branch}` first."
        )


def branch_point(
    root: Path,
    revision: str,
    base_branch: str,
    resolve_base_tip: "Callable[[], str | None] | None" = None,
) -> str | None:
    """Local merge base of `revision` with `origin/<base_branch>`, `<base_branch>`, or lazily resolved release base tip."""
    from challenge import git_text

    for reference in (f"origin/{base_branch}", base_branch):
        try:
            point = git_text(root, "merge-base", revision, reference)
        except (subprocess.CalledProcessError, OSError):
            continue
        return None if point == revision else point
    if resolve_base_tip is not None:
        try:
            tip = resolve_base_tip()
        except (subprocess.CalledProcessError, OSError, ValueError):
            tip = None
        if tip is not None:
            try:
                point = git_text(root, "merge-base", revision, tip)
            except (subprocess.CalledProcessError, OSError):
                pass
            else:
                return None if point == revision else point
    _check_shallow_boundary(root, revision, base_branch)
    return None


def _has_clean_challenge(root: Path, revision: str, cover: str) -> bool:
    from challenge import store

    path = store(root, revision).with_suffix(".json")
    if not path.is_file():
        return False
    try:
        record = json.loads(path.read_text())
    except (OSError, ValueError):
        return False
    return (
        isinstance(record, dict)
        and record.get("revision") == revision
        and record.get("outcome") == "clean"
        and isinstance(record.get("reviewer"), str)
        and record.get("covers") == cover
    )


def _first_push_is_ordinary(root: Path, revision: str, point: str, tip: str) -> bool:
    """A known shipping merge base that is also the sole base with the default tip rules out a join."""
    from challenge import git_text

    if "GITHUB_EVENT_PATH" in os.environ or "CI_DEFAULT_BRANCH" in os.environ:
        return False
    try:
        combined = git_text(root, "merge-base", "--all", revision, tip, "origin/HEAD")
    except (subprocess.CalledProcessError, OSError):
        return False
    return combined == point


def _push_branch(
    root: Path,
    revision: str,
    base: str,
    resolve_base_tip: "Callable[[], str | None] | None",
    first_push: tuple[str, str] | None,
) -> tuple[str | None, bool]:
    from challenge import git_text

    if first_push and _first_push_is_ordinary(root, revision, *first_push):
        point = first_push[0]
        return (None if point == revision else point), False
    for reference in (f"origin/{base}", base):
        try:
            history = git_text(
                root,
                "log",
                "--boundary",
                "--left-right",
                "--format=%m%H %P%x00%D",
                "--decorate=full",
                "--decorate-refs=refs/remotes/origin/*",
                f"--decorate-refs=refs/heads/{base}",
                "--no-notes",
                "--no-show-signature",
                f"{revision}...{reference}",
            )
        except (subprocess.CalledProcessError, OSError):
            continue
        history = "\n" + history + "\n"
        if "\n<" not in history:
            return None, False
        if point := _boundary_point(history, reference):
            return point, _may_join(history, root, revision)
        break
    return branch_point(root, revision, base, resolve_base_tip), True


def _boundary_point(history: str, reference: str) -> str | None:
    previous, marker, last = history.rpartition("\n-")
    if marker and "\n-" not in previous:
        return last.partition(" ")[0]
    rows = history.splitlines()
    boundary = [line for line in rows if line.startswith("-")]
    ref = (
        "refs/remotes/" if reference.startswith("origin/") else "refs/heads/"
    ) + reference
    for line in boundary:
        commit, _, refs = line.partition("\0")
        if ref in refs.split(", "):
            return commit[1:].partition(" ")[0]
    boundary_commits = {line[1:].partition(" ")[0] for line in boundary}
    for side in ("<", ">"):
        common = boundary_commits.intersection(
            parent
            for line in rows
            if line.startswith(side)
            for parent in line.partition("\0")[0].split()[1:]
        )
        if len(common) == 1:
            return next(iter(common))
    return None


def _default_outside_push(history: str) -> bool:
    before, symbol, after = history.rpartition("refs/remotes/origin/HEAD")
    return (
        bool(symbol)
        and before.endswith(("\0", ", "))
        and after.startswith(("\n", ", "))
        and not before.startswith("<", before.rfind("\n") + 1)
        and "GITHUB_EVENT_PATH" not in os.environ
        and "CI_DEFAULT_BRANCH" not in os.environ
    )


def _may_join(history: str, root: Path, revision: str) -> bool:
    if _default_outside_push(history):
        return False
    left = [part.partition("\n")[0].split("\0", 1) for part in history.split("\n<")[1:]]
    if not any("refs/remotes/origin/" in refs for _, refs in left):
        return False
    from forge import release_branch

    default = f"refs/remotes/origin/{release_branch(root)}"
    graph: dict[str, list[str]] = {}
    tip = ""
    for commit, refs in left:
        head, *parents = commit.split()
        graph[head] = parents
        if default in refs.split(", "):
            tip = head
    if not tip or tip == revision:
        return bool(tip)
    return _inherits_all_work(tip, graph)


def _inherits_all_work(tip: str, graph: dict[str, list[str]]) -> bool:
    stack = [tip]
    seen: set[str] = set()
    while stack:
        commit = stack.pop()
        if commit not in seen:
            seen.add(commit)
            stack.extend(graph.get(commit, ()))
    return all(len(parents) >= 2 or commit in seen for commit, parents in graph.items())


def _edited_complete_plan(
    root: Path,
    point: str,
    after: str | None,
    kind: str | None,
    name: str,
    deleted_blobs: "Sequence[str]",
) -> bool:
    from plan_texts import _is_unedited_plan
    from plans import plan_status

    if after is None:
        return False
    if plan_status(after) != "Complete":
        if ", due " not in after:
            return False
        from plan_runs import open_run

        if not open_run(after):
            return False
    return kind is None or not _is_unedited_plan(
        root, point, kind, name, after, deleted_blobs
    )


def _complete_push_plan(
    root: Path, span: tuple[str, str], status: list[str], conflicts: tuple[str, ...]
) -> bool:
    from plan_texts import _blob_text, _deleted_plan_blobs, _plan_diff_entries
    from plans import is_plan_path

    point, revision = span
    changed, deleted = _plan_diff_entries(status)
    if not changed and not conflicts:
        return False
    candidates: dict[str, str | None] = {name: kind for kind, name in changed}
    candidates.update((name, None) for name in conflicts if is_plan_path(Path(name)))
    deleted_blobs = _deleted_plan_blobs(root, point, changed, deleted)
    return any(
        _edited_complete_plan(
            root, point, _blob_text(root, revision, name), kind, name, deleted_blobs
        )
        for name, kind in candidates.items()
    )


def enforce_push_challenge(
    root: Path,
    revision: str,
    target: str,
    policy: "ShippingPolicy",
    base: str | None,
    resolve_base_tip: "Callable[[], str | None] | None" = None,
    *,
    first_push_tip: str | None = None,
) -> None:
    """Refuse pushing a big change with an edited Complete plan unless `challenge` passed for `revision`."""
    if (
        set(revision) == {"0"}
        or base is None
        or not target.startswith("refs/heads/")
        or target in EXCLUDED_PUSH_BRANCHES
        or target == f"refs/heads/{policy['base']}"
    ):
        return
    from challenge import checked_review
    from change_size import _committed_change

    first_push = (base, first_push_tip) if first_push_tip else None
    point, has_merge = _push_branch(
        root, revision, policy["base"], resolve_base_tip, first_push
    )
    if point is None:
        return
    cover = comparison = point
    conflicts: tuple[str, ...] = ()
    if has_merge:
        from challenge_tree import conflict_paths, review_cover, review_tree

        cover = review_cover(root, revision, point) or point
        comparison = review_tree(cover) or point
        conflicts = conflict_paths(cover)
    if _has_clean_challenge(root, revision, cover):
        return
    if cover != point:
        from challenge_tree import join_diff

        status, counts = join_diff(root, comparison, revision, cover)
    else:
        status, counts = _committed_change(root, comparison, revision)
    if not _complete_push_plan(root, (comparison, revision), status, conflicts):
        return
    checked_review(root, revision, point=point, cover=cover, diff=(status, counts))


def runner_text(checkout: Path) -> str:
    """The text that names a pushed revision's check options: ci_jobs holds them now; an older revision has them in its runner, or has no runner module."""
    text = ""
    for name in ("ci_jobs.py", "hard-eng.py", "gate_runner.py"):
        path = checkout / ".hooks" / name
        if name == "hard-eng.py" or path.is_file():
            text += path.read_text()
        if all(option in text for option in NARROW_OPTIONS):
            break
    return text


def push_check(runner: str, base: str | None, quick: bool) -> list[str]:
    """The check for a push; a pass that stands in for the full check leaves a quick one."""
    if quick:
        return ["check", "--base", str(base), "--quick"]
    # A pushed revision older than these options runs its full check.
    narrow = [option for option in NARROW_OPTIONS if option in runner]
    return ["check", *(["--base", base, *narrow] if base else [])]


def warn_push_budget(elapsed: float, policy: "ShippingPolicy") -> None:
    if elapsed > policy["pre_push_seconds"]:
        print(
            f"Hard Eng warning: pre-push checks passed in {elapsed:.0f}s, over the "
            f"{policy['pre_push_seconds']:.0f}s pre_push_seconds budget; the push "
            "continues. The elapsed time of each gate above shows what to speed up.",
            flush=True,
        )


def attempt[Result](
    problems: list[str], check: "Callable[[], Result]"
) -> Result | None:
    """What the check returns; a refusal joins the list, so one push names every failed record."""
    try:
        return check()
    except ValueError as error:
        problems.append(str(error))
        return None


def waiting(root: Path) -> bool:
    """One fixed-size read of the debt file's head; the record is never parsed here."""
    from gate_config import DEBT_FILE, WAITING_HEAD

    try:
        with (root / DEBT_FILE).open("rb") as handle:
            return handle.read(len(WAITING_HEAD)) == WAITING_HEAD.encode()
    except OSError:
        return False


def push_text_checks(root: Path, base: str | None) -> int:
    from ci_setup import push_base, require_ci_base

    require_ci_base(base, root)
    base = push_base(root, base)
    import change_size
    import plans
    from comments import validate_rules

    problems: list[str] = []
    if waiting(root):
        from debt import shrink_problems
        from debt_change import update_base_point

        def debt_problems() -> list[str]:
            point = update_base_point(root, base) if base else base
            return shrink_problems(root, point, False)

        problems += attempt(problems, debt_problems) or []
    stage = attempt(problems, lambda: change_size.judged_stage(root, base, "Complete"))
    attempt(problems, lambda: plans.validate_records(root, base))
    changed_names = attempt(problems, lambda: validate_rules(root, base))
    if (
        stage is not None
        and not os.environ.get("GITHUB_ACTIONS")
        and not os.environ.get("CI")
    ):
        from local_ui_proof import validate_local_ui_proof

        attempt(problems, lambda: validate_local_ui_proof(root, base, changed_names))
    if problems:
        print("Hard Eng: a pre-push check failed, not the commit secret scan:")
        print("\n".join(f"Hard Eng: {problem}" for problem in problems))
        return 1
    print("Hard Eng: the plan checks and the changed-line text rules passed.")
    return 0


PUSH_REF = "HARD_ENG_PUSH_REF"
PUSH_REMOTE_REF = "HARD_ENG_PUSH_REMOTE_REF"
NARROW_OPTIONS = ("--without-dependents", "--related-tests")
PUSH_TARGET = "HARD_ENG_PUSH_TARGET"


def commit_secrets_check(root: Path, base: str | None) -> int:
    """The push judgements and the commit secret scan; the commit count over the shipping base runs beside them and prints last, and a branch over the HE-PR-COMMITS cap is refused."""
    from threading import Thread

    import change_size
    from gate_times import gate_budget
    from gitleaks_scan import commit_secret_scan
    from project_files import keeping

    target = os.environ.get(PUSH_TARGET)
    counted: list[int | None] = [None]

    def count_commits() -> None:
        counted[0] = change_size.branch_commits(root, target or base)

    worker = Thread(target=count_commits)
    with keeping("references", "listings", "records"):
        worker.start()
        try:
            budget = gate_budget(root)
            judged = push_text_checks(root, base)
            scanned = commit_secret_scan(root, base, budget)
        finally:
            worker.join()
    count = counted[0]
    refusal = None if count is None else change_size.commits_problem(count)
    if refusal:
        print(f"Hard Eng: {refusal}")
        return 1
    if note := change_size.count_note(count):
        print(note)
    return scanned or judged


STOP_MARK = "the pre-push check was stopped by"


def stopped_line(number: int) -> str:
    import signal

    return (
        f"Hard Eng: {STOP_MARK} {signal.Signals(number).name} "
        "before it finished. The stop is not a fault in the project, and neither is "
        "a gate that the stop ended. Fix any other failure printed above, then run "
        "the push again."
    )


def with_look_problem(
    root: Path, revision: str, base: str | None, error: ValueError
) -> str:
    """The missing review, plus the missing look records when this checkout is the pushed revision and clean."""
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"):
        return str(error)
    from local_ui_proof import local_ui_proof_problem
    from project_files import keeping
    from shipping import ShippingError, git

    try:
        with keeping("records"):
            if (
                git(root, "rev-parse", "HEAD").strip() == revision
                and not git(root, "status", "--porcelain").strip()
                and (problem := local_ui_proof_problem(root, base))
            ):
                return f"{error}\nUI evidence: {problem}"
    except (ShippingError, ValueError, OSError):
        pass
    return str(error)
