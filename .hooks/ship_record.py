"""The passed ship record that the merge hook reads, and the merge method that the record names."""

import json
import os
import subprocess
import time
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from challenge_tree import JoinComparison, MergePatch

# The GitLab run facts that the shipped scope reads; gitlab_ci refuses a project file that sets one.
GITLAB_RUN_FACTS = frozenset(
    (
        "GITLAB_CI",
        "CI_MERGE_REQUEST_IID",
        "CI_MERGE_REQUEST_TARGET_BRANCH_NAME",
        "CI_MERGE_REQUEST_PROJECT_PATH",
        "CI_COMMIT_BRANCH",
        "CI_PROJECT_PATH",
        "CI_COMMIT_BEFORE_SHA",
        "CI_SERVER_HOST",
    )
)
METHODS = (("squashMergeAllowed", "squash"), ("mergeCommitAllowed", "merge"))
SETTING_NAMES = ("rebaseMergeAllowed", *(name for name, _ in METHODS))


class Pull(Protocol):
    @property
    def head_sha(self) -> str: ...
    @property
    def head_ref(self) -> str: ...
    @property
    def base_ref(self) -> str: ...
    @property
    def rebaseable(self) -> bool | None: ...
    @property
    def default_branch(self) -> str | None: ...


def is_release(pull: Pull, base: str) -> bool:
    """A release pull request merges the base branch itself into another branch."""
    return pull.head_ref == base and pull.base_ref != base


def _is_ancestor(root: Path, ancestor: str, commit: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, commit],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def _remote_tip(root: Path, branch: str) -> str | None:
    ref = "refs/remotes/origin/" + branch + "^{commit}"
    done = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", ref],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else None


def skips_local_proof(root: Path, base: str | None) -> bool:
    """Whether this checkout is a release head, for which `ship` and CI ask no local plan proof; says so one time. `_release_base` also accepts a feature branch, so HEAD must be on the remote shipping base, or hold the same files as its tip, with nothing uncommitted. The policy at `base` must name the same shipping base, so a branch cannot move it for itself. Ask only when a proof was found missing, so a check that passes does no more work."""
    if base is None:
        return False
    from debt_change import committed_base
    from pr_text import _release_base, load_pr_policy
    from project_files import git_stdout, tell_once
    from shipping import ShippingError

    try:
        policy = load_pr_policy(root, guarded=False)
    except ShippingError:
        return False
    if policy is None or not _release_base(root, base, policy["base"]):
        return False
    tip = _remote_tip(root, policy["base"])
    if tip is None or committed_base(root, base) != policy["base"]:
        return False
    ref = f"origin/{policy['base']}"
    if _is_ancestor(root, "HEAD", tip):
        reason = f"{ref} holds each of its commits"
    elif (tree := tree_of(root, "HEAD")) and tree == tree_of(root, tip):
        reason = f"it has the same files as {ref}"
    else:
        return False
    if git_stdout(root, "status", "--porcelain", "--untracked-files=all") != "":
        return False
    head = (git_stdout(root, "rev-parse", "HEAD") or "").strip()[:12]
    tell_once(
        "Hard Eng: skipped the local plan proof (captures, `look` records, mock pictures and "
        f"Real service records), because {head} is a release into {base}: {reason}, "
        "and `ship` and CI ask no such proof of a release.\n"
    )
    return True


def _carries_own_work(root: Path, head: str, tip: str, base_tip: str) -> bool:
    """Whether a non-merge commit between the base and the head is not on the default branch."""
    span = base_tip + ".." + head
    done = subprocess.run(
        ["git", "rev-list", "--no-merges", span, "--not", tip],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode != 0 or bool(done.stdout.strip())


def base_before_merge(root: Path, head_sha: str, merge_sha: str | None) -> str | None:
    """The base tip that a merged pull request joined: the first parent of its merge commit, when the head is the second parent."""
    if not merge_sha:
        return None
    done = subprocess.run(
        ["git", "rev-list", "--parents", "-n", "1", merge_sha],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    parents = done.stdout.split()[1:]
    return parents[0] if len(parents) == 2 and parents[1] == head_sha else None


def is_join(root: Path, pull: Pull, default: str, before: str | None = None) -> bool:
    """The head holds the default branch's tip, which the base lacks, and adds no work of its own; `before` is the base tip before a merge; local refs, so fetch first."""
    tip = _remote_tip(root, default)
    base_tip = before or _remote_tip(root, pull.base_ref)
    return (
        tip is not None
        and base_tip is not None
        and _adds_only(root, pull.head_sha, tip, base_tip)
    )


def _adds_only(root: Path, head: str, tip: str, base_tip: str) -> bool:
    return (
        _is_ancestor(root, tip, head)
        and not _is_ancestor(root, tip, base_tip)
        and not _carries_own_work(root, head, tip, base_tip)
    )


def _github_event() -> str:
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return ""
    return os.environ.get("GITHUB_EVENT_NAME", "")


def ci_request_target() -> str | None:
    """The target branch of the pull or merge request that this CI run checks; None when the run checks no request."""
    event = _github_event()
    if event == "pull_request":
        return os.environ.get("GITHUB_BASE_REF", "")
    if event != "push" and os.environ.get("CI_MERGE_REQUEST_IID"):
        return os.environ.get("CI_MERGE_REQUEST_TARGET_BRANCH_NAME", "")
    return None


def ci_target_branch() -> str:
    if (target := ci_request_target()) is not None:
        return target
    if _github_event() == "push":
        return os.environ.get("GITHUB_REF_NAME") or os.environ.get(
            "GITHUB_REF", ""
        ).removeprefix("refs/heads/")
    if os.environ.get("GITLAB_CI") == "true":
        return os.environ.get("CI_COMMIT_BRANCH", "")
    return ""


def _ci_repository() -> str:
    """The project that this run names: for a GitLab merge request only its own project, so a fork's pipeline never names its fork."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return os.environ.get("GITHUB_REPOSITORY", "")
    if os.environ.get("GITLAB_CI") != "true":
        return ""
    if os.environ.get("CI_MERGE_REQUEST_IID"):
        return os.environ.get("CI_MERGE_REQUEST_PROJECT_PATH", "")
    return os.environ.get("CI_PROJECT_PATH", "")


def _policy_commit(target: str) -> str:
    """The commit whose policy is in force for this CI event: the target's tip for a PR or merge request, the commit before the push for a push; empty when the run names none."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        if os.environ.get("CI_MERGE_REQUEST_IID"):
            return "refs/remotes/origin/" + target
        return os.environ.get("CI_COMMIT_BEFORE_SHA", "")
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        return "refs/remotes/origin/" + target
    try:
        before = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())["before"]
    except (KeyError, OSError, TypeError, ValueError):
        return ""
    return before if isinstance(before, str) else ""


def shipped_scope(root: Path) -> tuple[str, str] | None:
    """The CI target and the commit of the base repository's shipping-base ref, named by the policy in force for the CI event, so neither the head nor a push picks it; None, so the whole range is judged, outside GitHub Actions and GitLab CI, when origin is not the run's base repository, when the target is the shipping base, or when a ref or the policy is missing."""
    from project_files import keep

    return keep("references", ("shipped scope", str(root)), lambda: _scope(root))


def _scope(root: Path) -> tuple[str, str] | None:
    from debt_change import committed_base
    from forge import is_ci_host, parse_remote_url, remote_origin_url

    target, named = ci_target_branch(), _ci_repository()
    if not target or not named:
        return None
    parsed = parse_remote_url(remote_origin_url(root))
    if (
        parsed is None
        or not is_ci_host(parsed[1])
        or parsed[2].lower() != named.lower()
    ):
        return None
    policy = _policy_commit(target)
    base = committed_base(root, policy) if policy else ""
    if not base or base == target:
        return None
    tip = _remote_tip(root, base)
    return (target, tip) if tip else None


def unshipped_commits(
    root: Path, point: str, shipped: str, head: str = "HEAD"
) -> frozenset[str] | None:
    """The commits from `point` to `head` that the `shipped` commit lacks; None, so every commit is judged, when git cannot list them."""
    done = subprocess.run(
        ["git", "rev-list", head, "--not", point, shipped, "--"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return frozenset(done.stdout.split()) if done.returncode == 0 else None


def _joins_other_base(root: Path, head: str, base: str, default: str, tip: str) -> bool:
    """Whether `(base, head)` targets a shipping base other than `default`, never `default` itself."""
    from debt_change import committed_base
    from project_files import keep

    ci_target = ci_target_branch()
    if ci_target == default:
        return False
    named = keep(
        "references",
        ("base branch", str(root), base),
        lambda: committed_base(root, base),
    )
    if named == default:
        return False
    if head == "HEAD":
        branch = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if branch == default:
            return False
    if named and _is_ancestor(root, base, tip):
        target_tip = _remote_tip(root, named)
        if target_tip is not None and not _is_ancestor(root, base, target_tip):
            return False
    return True


def join_tip(root: Path, head: str, base: str, merging: str = "") -> str | None:
    """The remote default-branch tip when `head` (or an in-progress merge of `merging`) joins it into `base` with no own non-merge commits; else None."""
    from forge import release_branch

    default = release_branch(root)
    tip = _remote_tip(root, default) if default else None
    if tip is None or _is_ancestor(root, tip, base):
        return None
    matched = (
        _is_ancestor(root, tip, head) and not _carries_own_work(root, head, tip, base)
    ) or (
        bool(merging)
        and _is_ancestor(root, tip, merging)
        and not _carries_own_work(root, head, tip, base)
        and not _carries_own_work(root, merging, tip, base)
    )
    if not matched or not _joins_other_base(root, head, base, default, tip):
        return None
    return tip


def join_history(head: str, *inherited: str) -> tuple[str, ...]:
    return "--merges", head, "--not", *inherited


def join_merges(root: Path, head: str, *inherited: str) -> list[list[str]]:
    merges = subprocess.run(
        [
            "git",
            "rev-list",
            "--topo-order",
            "--parents",
            *join_history(head, *inherited),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if merges.returncode != 0:
        raise ValueError("Git could not list the join's merges for review.")
    return [line.split() for line in merges.stdout.splitlines()]


def remerge_diff(root: Path, merge: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.quotePath=true",
            "show",
            "--remerge-diff",
            "--format=",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--src-prefix=a/",
            "--dst-prefix=b/",
            merge,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if result.returncode == 129:
        raise ValueError(
            "Join review needs Git 2.38 or newer for remerge diffs and merge-tree."
        )
    result.check_returncode()
    return result.stdout


def diff_sections(raw: str) -> tuple[str, list[tuple[str, str]]]:
    """Split `git diff --stat -p` output into its leading stat text and `(path, chunk)` pairs."""
    from comments import _diff_header_paths

    lines = raw.splitlines(keepends=True)
    stat_lines: list[str] = []
    chunks: list[tuple[str, list[str]]] = []
    for line in lines:
        if line.startswith("diff --git "):
            if not (paths := _diff_header_paths(line.rstrip("\r\n"))):
                raise ValueError("Git returned an unrecognized diff path for review.")
            chunks.append((paths[-1], [line]))
        elif chunks:
            chunks[-1][1].append(line)
        else:
            stat_lines.append(line)
    return "".join(stat_lines).strip(), [(name, "".join(body)) for name, body in chunks]


def merge_patches(root: Path, merges: "Sequence[Sequence[str]]") -> "list[MergePatch]":
    from challenge_tree import MergePatch

    patches = []
    for merge, *parents in merges:
        if len(parents) != 2:
            raise ValueError("Join review requires merges with two parents.")
        _, entries = diff_sections(remerge_diff(root, merge).replace("\0", "\\0"))
        patches.extend(MergePatch(merge, name, patch) for name, patch in entries)
    return patches


def _refresh_paths(
    root: Path, paths: set[str], bases: list[str], incoming: str
) -> set[str]:
    carried: set[str] = set()
    for base in bases:
        names = subprocess.run(
            [
                "git",
                "diff",
                "-M",
                "--diff-filter=R",
                "--name-status",
                "-z",
                base,
                incoming,
            ],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            check=True,
        ).stdout.split("\0")
        renamed = dict(zip(names[1::3], names[2::3], strict=True))
        carried.update(renamed.get(path, path) for path in paths)
    return carried


def _renamed_conflicts(
    root: Path,
    head: str,
    disputed: set[str],
    merges: list[list[str]],
    patches: "list[MergePatch]",
) -> set[str]:
    if not disputed:
        return set()
    edits: dict[str, set[str]] = {}
    for patch in patches:
        edits.setdefault(patch.merge, set()).add(patch.path)
    for merge, left, right in reversed(merges):
        left_edits, right_edits = edits.get(left), edits.get(right)
        if not (left_edits or right_edits):
            continue
        bases = subprocess.check_output(
            ["git", "merge-base", "--all", left, right], cwd=root, text=True
        ).splitlines()
        paths = edits.setdefault(merge, set())
        if left_edits:
            paths.update(_refresh_paths(root, left_edits, bases, right))
        if right_edits:
            paths.update(_refresh_paths(root, right_edits, bases, left))
    return disputed.intersection(edits.get(head, ()))


def join_review_scope(
    root: Path, head: str, point: str | None
) -> "JoinComparison | None":
    if point is None or (tip := join_tip(root, head, point)) is None:
        return None
    from challenge_tree import JoinComparison

    merges = join_merges(root, head, point, tip)
    patches = merge_patches(root, merges)
    if not patches:
        return JoinComparison(head, tip)
    merged = _merge_tree(root, (point, tip))
    if merged is None:
        raise ValueError("Git could not compare the join's two inherited tips.")
    tree, _, paths = merged
    disputed = set(paths)
    conflicts = {
        patch.path for patch in patches if patch.conflicted or patch.path in disputed
    }
    conflicts |= _renamed_conflicts(root, head, disputed - conflicts, merges, patches)
    return JoinComparison(
        tree, tip, tuple(sorted(conflicts)), tuple(sorted(disputed - conflicts))
    )


def _merge_tree(
    root: Path, parents: "Sequence[str]"
) -> tuple[str, bool, tuple[str, ...]] | None:
    joined = subprocess.run(
        [
            "git",
            "merge-tree",
            "--write-tree",
            "-z",
            "--name-only",
            "--no-messages",
            *parents,
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if joined.returncode == 129:
        raise ValueError(
            "Join review needs Git 2.38 or newer for remerge diffs and merge-tree."
        )
    tree, *paths = joined.stdout.rstrip("\0").split("\0")
    if tree and joined.returncode in (0, 1):
        return tree, joined.returncode == 1, tuple(paths)
    return None


def tree_of(root: Path, commit: str) -> str:
    """The tree id of a commit, or empty if Git cannot resolve it."""
    done = subprocess.run(
        ["git", "rev-parse", "--verify", "-q", commit + "^{tree}"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def route(root: Path, pull: Pull, base: str, before: str | None = None) -> str | None:
    """release, hotfix or join when the pull request moves work between the base and the default branch; else None. After a merge, `before` is the base tip that it joined."""
    default = pull.default_branch
    if is_release(pull, base) and default in (None, pull.base_ref):
        return "release"
    if default is None or default == base:
        return None
    if pull.base_ref == default and pull.head_ref.startswith("hotfix/"):
        return "hotfix"
    if pull.base_ref == base and is_join(root, pull, default, before):
        return "join"
    return None


def base_matches(root: Path, pull: Pull, base: str) -> bool:
    return pull.base_ref == base or route(root, pull, base) is not None


def merge_method(root: Path, repository: str, pull: Pull, base: str) -> str:
    """rebase; a merge commit for a release or hotfix; join for a join, which needs its protection step; or the method a rebase-forbidding repository allows."""
    from shipping import ShippingError, merge_settings

    found = route(root, pull, base)
    if found is not None:
        return "join" if found == "join" else "merge"
    if pull.rebaseable is not False:
        return "rebase"
    try:
        allowed = merge_settings(root, repository, SETTING_NAMES)
    except ShippingError:
        return "rebase"
    if allowed.get("rebaseMergeAllowed") is False:
        for key, method in METHODS:
            if allowed.get(key) is True:
                return method
    return "rebase"


def record_ship(
    root: Path,
    number: int,
    head: str,
    method: str,
    delivery_target: str | None = None,
) -> None:
    """Write the record `ship ready` leaves for the merge hook: head, time, result and method."""
    path = subprocess.run(
        ["git", "rev-parse", "--git-path", "hard-eng/ship"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    folder = root / path
    folder.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "head": head,
        "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "result": "passed",
        "method": method,
    }
    if delivery_target is not None:
        payload["delivery_target"] = delivery_target
    (folder / f"{number}.json").write_text(json.dumps(payload))


def has_merge_head(root: Path) -> bool:
    """Whether `root` has an in-progress git merge (`MERGE_HEAD`), checked without starting a subprocess."""
    dot = root / ".git"
    if dot.is_dir():
        return (dot / "MERGE_HEAD").is_file()
    if dot.is_file():
        line = dot.read_text().strip()
        if line.startswith("gitdir:"):
            path = Path(line.split(":", 1)[1].strip())
            return (
                (path if path.is_absolute() else root / path) / "MERGE_HEAD"
            ).is_file()
    return False


SHIPPED_REV_FILTER = ("--ignore-missing", "--not", "refs/remotes/origin/HEAD")


def branch_history(root: Path, point: str) -> list[str] | None:
    """`rev-list --parents` lines of `point..HEAD` excluding `origin/HEAD`, cached while `references` is kept."""
    from plans import _git_output
    from project_files import keep

    def read() -> list[str] | None:
        try:
            return _git_output(
                root, "rev-list", "--parents", f"{point}..HEAD", *SHIPPED_REV_FILTER
            ).splitlines()
        except (subprocess.CalledProcessError, OSError):
            return None

    return keep("references", ("branch_history", str(root), point), read)


def forget_ship(root: Path, number: int) -> None:
    """Remove the record of an earlier `ship ready` before the review check can refuse this head."""
    path = subprocess.run(
        ["git", "rev-parse", "--git-path", "hard-eng/ship"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (root / path / f"{number}.json").unlink(missing_ok=True)


def require_stage_options(
    stage: str, worktree: str | None, merge_method: str | None
) -> None:
    if stage not in {"ready", "merge", "delivered", "cleanup"}:
        raise ValueError("Unknown shipping stage")
    if stage == "merge" and merge_method != "rebase":
        raise ValueError(
            "Hard Eng merges by rebase only; squash and merge commits are refused"
        )
    if stage == "cleanup" and not worktree:
        raise ValueError(
            "Cleanup needs --worktree <path of the task's worktree>; "
            "run it from the repository's main checkout."
        )


def common_directory(root: Path) -> Path:
    from shipping import git

    return Path(
        git(root, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
    ).resolve()
