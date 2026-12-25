"""What `ship cleanup` removes beside the task worktree: each removed worktree's local stack, merged worktrees that no session uses (and the merged, work and use tests that judge them), old backend image tags of this project that nothing uses, and old browser copies."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from project_files import OUTPUT_FOLDERS
from shipping import ShippingError, git
from tidy_guards import (
    ITEM_ERRORS,
    RESCUE,
    logged_ids,
    make_scratch,
    rescue_stamp,
    tidy_run,
    tree_holds,
)

UNFINISHED = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
    "BISECT_START",
    "sequencer",
)

PullMerged = Callable[[str, str | None], bool]


class Ran(NamedTuple):
    code: int
    out: str


Runner = Callable[[list[str], Path], Ran]


class LongLived(NamedTuple):
    tips: list[str]
    names: set[str]


class Scratch:
    """The scratch repository of the merge test, made on first use and removed at the end."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.path: Path | None = None

    def __call__(self) -> Path:
        if self.path is None:
            self.path = make_scratch(self.root)
        return self.path

    def close(self) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)
            self.path = None


def long_lived(root: Path, base: str, run: Runner) -> LongLived:
    """The commits of the base that ship passes, the base of the shipping policy and the default branch; a repository with a remote reads only the remote's copy, which others share."""
    from shipping import ShippingError, load_policy, reading_newer_policy_keys

    names: list[str] = []
    try:
        with reading_newer_policy_keys():
            policy = load_policy(root, required=False)
    except ShippingError:
        policy = None
    if policy:
        names.append(policy["base"])
    default = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root)
    if default.code == 0:
        names.append(default.out.strip().removeprefix("origin/"))
    shared = bool(run(["git", "remote"], root).out.split())
    refs = [base, *(_branch_ref(name, shared) for name in dict.fromkeys(names))]
    tips = [_tip(root, ref, run) for ref in dict.fromkeys(refs)]
    return LongLived(list(dict.fromkeys(tip for tip in tips if tip)), set(names))


def _branch_ref(name: str, shared: bool) -> str:
    return f"refs/remotes/origin/{name}" if shared else f"refs/heads/{name}"


def _tip(root: Path, ref: str, run: Runner) -> str:
    found = run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], root)
    return found.out.strip() if found.code == 0 else ""


def merged_by(
    root: Path,
    longs: LongLived,
    head: str,
    run: Runner,
    scratch: Scratch,
) -> bool:
    """Some long-lived branch holds every change of the head: its patches all reached it, or merging the head into it changes nothing; `git cherry` skips merge commits, so a head with one needs the content proof."""
    for tip in longs.tips:
        cherry = run(["git", "cherry", tip, head], root)
        if cherry.code == 0 and not any(
            line.startswith("+") for line in cherry.out.splitlines()
        ):
            merges = run(["git", "rev-list", "--merges", "-n1", head, "^" + tip], root)
            if merges.code == 0 and not merges.out.strip():
                return True
    return any(tree_holds(root, scratch(), tip, head) for tip in longs.tips)


def unfinished(git_dir: Path) -> str:
    """The name of a rebase, merge, pick, revert or bisect that the worktree has not finished, or an empty string."""
    return next((name for name in UNFINISHED if (git_dir / name).exists()), "")


def log_work(
    root: Path,
    git_dir: Path,
    longs: LongLived,
    run: Runner,
    scratch: Scratch,
) -> list[str]:
    """Commits that the HEAD log of the worktree names, that no branch, remote branch or tag holds, and that no long-lived branch holds either; removing the worktree would lose them."""
    named = {i for i in logged_ids(git_dir / "logs/HEAD") if i.strip("0")}
    if not named:
        return []
    listed = tidy_run(
        root,
        120,
        "git",
        "rev-list",
        "--stdin",
        "--not",
        "--branches",
        "--remotes",
        "--tags",
        lines="\n".join(sorted(named)) + "\n",
    )
    if listed.returncode:
        raise ValueError(f"`git rev-list` exited {listed.returncode}")
    loose = [commit for commit in listed.stdout.split() if commit in named]
    return [
        commit for commit in loose if not merged_by(root, longs, commit, run, scratch)
    ]


PROOF_FOLDER = "!! .hard-eng/"
IGNORED = "!! "
TAGS = ("CACHEDIR.TAG", "pyvenv.cfg")


def _local_status(root: Path, checkout: Path) -> tuple[set[str], set[str]]:
    from ship_actions import local_files, within_root

    placed: set[str] = set()
    copied_files: set[str] = set()
    resolved: Path | None = None
    for name, copied in local_files(root):
        path, source = checkout / name, root / name
        if copied:
            if name.endswith("/"):
                if not path.is_symlink() and path.is_dir():
                    placed.add(f"!! {name}")
            else:
                copied_files.add(name)
                if (
                    not path.is_symlink()
                    and path.is_file()
                    and source.is_file()
                    and within_root(source, (resolved := resolved or root.resolve()))
                    and path.read_bytes() == source.read_bytes()
                ):
                    placed.add(f"!! {name}")
        elif path.resolve() == source.resolve():
            placed.add(f"!! {name}")
    return placed, copied_files


def placed_by_hard_eng(root: Path, checkout: Path) -> set[str]:
    """Status lines for what link_local_files put in this worktree."""
    return _local_status(root, checkout)[0]


def changed_copies(
    root: Path,
    checkout: Path,
    folder: str,
    copied_files: set[str] | frozenset[str] = frozenset(),
    own: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Paths in a copied folder that the main checkout does not hold with the same content."""
    changed = []
    for path in sorted((checkout / folder).rglob("*")):
        name = path.relative_to(checkout)
        rel = name.as_posix()
        if rel in copied_files:
            if f"!! {rel}" not in own:
                changed.append(str(name))
        elif not same_copy(path, root / name):
            changed.append(str(name))
    return changed


def same_copy(path: Path, source: Path) -> bool:
    """The path is a copy of the source: the same link target, or the same bytes; a folder matches by being a folder."""
    if path.is_symlink() or source.is_symlink():
        return (
            path.is_symlink()
            and source.is_symlink()
            and path.readlink() == source.readlink()
        )
    return path.is_dir() or (
        source.is_file() and path.read_bytes() == source.read_bytes()
    )


def report_folders(root: Path) -> list[PurePosixPath]:
    """The folders that the checks of the project's gate file write their reports to, from `hard-eng.gates.json`."""
    try:
        payload = json.loads((root / "hard-eng.gates.json").read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    groups = payload.get("packages", []) + [
        {"path": ".", "checks": payload.get("shared", [])}
    ]
    found = []
    for group in groups:
        for check in group.get("checks", []):
            report = check.get("report", {})
            for key in ("path", "tests", "coverage"):
                if isinstance(report.get(key), str):
                    folder = PurePosixPath(group.get("path", ".")) / report[key]
                    if folder.parent != PurePosixPath("."):
                        found.append(folder.parent)
    return found


def regenerable(target: Path, name: str, reports: list[PurePosixPath]) -> bool:
    """An ignored folder that a tool writes again: it holds a cache tag or a virtual environment file, it is bytecode, it is the output folder of a manifest that sits beside it, or a check of the project writes its report there."""
    entry = PurePosixPath(name.rstrip("/"))
    folder = target / entry
    if not folder.is_dir():
        return False
    return (
        entry.name == "__pycache__"
        or any((folder / tag).is_file() for tag in TAGS)
        or any(
            (target / entry.parent / manifest).is_file()
            for manifest in OUTPUT_FOLDERS.get(entry.name, ())
        )
        or any(entry.is_relative_to(parent) for parent in reports)
    )


def kept_groups(kept: list[str]) -> list[str]:
    """Each kept top-level path once; Git lists an ignored folder as one entry, so a file count would mislead."""
    return list(dict.fromkeys("".join(name.partition("/")[:2]) for name in kept))


def other_proof_files(target: Path) -> list[str]:
    """What `.hard-eng/` holds besides the proof, session and update files that Hard Eng writes; Git lists the ignored folder as one entry."""
    from failures import open_problems
    from project_files import PROBLEMS_FILE, SANDBOX_UV_FOLDER
    from update_runner import FAILURE_FILE, LOG_FILE, RESULT_FILE

    own = {
        "browser",
        "sessions",
        "failures.json",
        SANDBOX_UV_FOLDER,
        *(Path(name).name for name in (FAILURE_FILE, LOG_FILE, RESULT_FILE)),
        *([] if open_problems(target) else [Path(PROBLEMS_FILE).name]),
    }
    return [
        f".hard-eng/{path.name}"
        for path in sorted((target / ".hard-eng").iterdir())
        if path.name not in own
    ]


def loose_ignored(
    main: Path,
    target: Path,
    name: str,
    reports: list[PurePosixPath],
    copied_files: set[str] | frozenset[str] = frozenset(),
    own: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """An ignored path that is no work: a regenerable folder, or a copy of the main checkout's path."""
    if regenerable(target, name, reports):
        return True
    path = target / name.rstrip("/")
    if path.is_dir() and not path.is_symlink():
        return not changed_copies(main, target, name.rstrip("/"), copied_files, own)
    return same_copy(path, main / name.rstrip("/"))


def checkout_work(target: Path) -> list[str]:
    """Each changed, untracked or ignored path that is not a file Hard Eng or the local stack placed."""
    from ship_actions import worktrees

    main = Path(worktrees(target)[0]["worktree"])
    own, copied_files = _local_status(main, target)
    status = status_lines(
        git(
            target,
            "--no-optional-locks",
            "status",
            "--porcelain",
            "-z",
            "--untracked-files=all",
            "--ignored=matching",
            "--ignore-submodules=none",
        )
    )
    folders = tuple(line for line in own if line.endswith("/"))
    reports = report_folders(main)
    kept = [
        line[3:]
        for line in status
        if line not in own | STACK_STATE | {PROOF_FOLDER}
        and not line.startswith(folders)
        and not (
            line.startswith(IGNORED)
            and line[3:].rstrip("/") not in copied_files
            and loose_ignored(main, target, line[3:], reports, copied_files, own)
        )
    ]
    if PROOF_FOLDER in status:
        kept += other_proof_files(target)
    for folder in folders:
        kept += changed_copies(main, target, folder[3:])
    return kept


def status_lines(status: str) -> list[str]:
    """The entries of `git status --porcelain -z`, with the old name that follows a rename or copy dropped; the paths come unquoted."""
    entries = iter(status.split("\0"))
    lines = []
    for entry in entries:
        if entry[:1] in "RC" or entry[1:2] in "RC":
            next(entries, "")
        if entry:
            lines.append(entry)
    return lines


SUBMODULE_STATUS = re.compile(r"^(.)([0-9a-f]+) (.+?)(?: \(.*\))?$")


def module_work(cwd: Path, scope: tuple[str, ...], recorded: str) -> bool:
    """A module repository holds a commit that a branch or its log names and no remote branch and not the recorded commit holds, or a stash."""
    try:
        git(cwd, *scope, "rev-parse", "--verify", "--quiet", f"{recorded}^{{commit}}")
        held = [recorded]
    except ShippingError:
        held = list[str]()
    return bool(
        git(
            cwd,
            *scope,
            "rev-list",
            "--branches",
            "--reflog",
            "--not",
            "--remotes",
            *held,
        ).strip()
        or git(cwd, *scope, "stash", "list").strip()
    )


def module_name(target: Path, path: str) -> str:
    """The name that Git keeps the submodule at `path` under, which `.gitmodules` lists and which can differ from the path."""
    listed = git(
        target, "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"
    )
    for line in listed.splitlines():
        key, _, value = line.partition(" ")
        if value == path:
            return key.removeprefix("submodule.").removesuffix(".path")
    return path


def submodule_work(target: Path) -> list[str]:
    """Each submodule that holds work no remote has: a moved commit, a local or logged commit, a stash, or untracked or ignored files, whether it is initialized or only kept in the module folder. A shallow clone has no remote ref for the recorded commit, so that commit is not tested against the remotes."""
    kept = []
    entries = [
        found.groups()
        for line in git(target, "submodule", "status", "--recursive").splitlines()
        if (found := SUBMODULE_STATUS.match(line))
    ]
    started = [path for state, _, path in entries if state != "-"]
    for state, recorded, path in entries:
        if state == "-":
            parent = max(
                (up for up in started if path.startswith(f"{up}/")),
                key=len,
                default="",
            )
            owner = target / parent if parent else target
            below = path.removeprefix(f"{parent}/") if parent else path
            kept_folder = Path(
                git(
                    owner,
                    "rev-parse",
                    "--git-path",
                    f"modules/{module_name(owner, below)}",
                ).strip()
            )
            folder = kept_folder if kept_folder.is_absolute() else owner / kept_folder
            if (folder / "HEAD").is_file() and module_work(
                owner, ("--git-dir", str(folder)), recorded
            ):
                kept.append(path)
            continue
        inner = target / path
        if (
            state != " "
            or module_work(inner, (), recorded)
            or git(
                inner,
                "--no-optional-locks",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--ignored=matching",
            ).strip()
        ):
            kept.append(path)
    return kept


NAME_FILE = ".local-stack/name"
NAME_SHAPE = re.compile(r"ls(?:[0-9a-f]{8}|-[1-9][0-9]*-[1-9][0-9]*)")
FOLDER_LABELS = {
    "com.supabase.cli.project": "com.supabase.cli.workdir",
    "com.docker.compose.project": "com.docker.compose.project.working_dir",
}
STACK_STATE = frozenset(
    {
        "!! .local-stack/",
        "!! .local-stack.appwrite.json",
        "!! supabase/.branches/",
        "!! supabase/.temp/",
    }
)
IDLE_SECONDS = 24 * 3600
TIMEOUT = 120
DIFF_MARK = re.compile(r"(?m)^[+ -]")
SUPABASE_LIMIT = "Supabase images: not checked, because no command lists the images that a Supabase CLI version uses"


class Action(NamedTuple):
    what: str
    commands: list[list[str]]
    recheck: Callable[[], str] | None = None


class Plan(NamedTuple):
    actions: list[Action]
    kept: list[str]
    worktrees: tuple[Path, ...]


def run_command(command: list[str], cwd: Path) -> Ran:
    try:
        done = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Ran(127, str(error))
    return Ran(done.returncode, done.stdout if done.returncode == 0 else done.stderr)


def _name(worktree: Path) -> str | None:
    try:
        return (worktree / NAME_FILE).read_text().strip()
    except OSError:
        return None


def stack_commands(worktree: Path, others: list[Path], run: Runner) -> list[list[str]]:
    """The commands that remove the worktree's own stack, found by exact label; a ValueError names why the worktree must stay."""
    from local_stack_layout import SCRIPT

    name = _name(worktree)
    if name is None or not (worktree / SCRIPT).is_file():
        return []
    if not NAME_SHAPE.fullmatch(name):
        raise ValueError(
            f"its stack name `{name[:40]}` is not one the start script makes"
        )
    if any(_name(other) == name for other in others):
        raise ValueError(f"another checkout uses the stack name `{name}`")
    found: dict[str, list[str]] = {"container": [], "volume": [], "network": []}
    home = worktree.resolve()
    for label, folder_label in FOLDER_LABELS.items():
        listed = _docker(
            run,
            worktree,
            "ps",
            "-a",
            "--filter",
            f"label={label}={name}",
            "--format",
            f'{{{{.ID}}}}\t{{{{.Label "{folder_label}"}}}}',
        )
        for line in listed.splitlines():
            ident, _, folder = line.partition("\t")
            if folder and not Path(folder).resolve().is_relative_to(home):
                raise ValueError(f"its stack `{name}` runs from {folder}")
            found["container"].append(ident)
        for kind in ("volume", "network"):
            found[kind] += _docker(
                run, worktree, kind, "ls", "-q", "--filter", f"label={label}={name}"
            ).split()
    removal = {
        "container": ["docker", "rm", "-f", "-v"],
        "volume": ["docker", "volume", "rm"],
        "network": ["docker", "network", "rm"],
    }
    return [
        [*removal[kind], *dict.fromkeys(items)]
        for kind, items in found.items()
        if items
    ]


def _docker(run: Runner, cwd: Path, *args: str) -> str:
    done = run(["docker", *args], cwd)
    if done.code:
        raise ValueError(
            f"Docker did not answer `docker {args[0]}` ({done.out.strip()[:120]}); start Docker and run cleanup again"
        )
    return done.out


def stop_stack(
    worktree: Path, coordinator: Path, run: Runner | None = None
) -> set[str]:
    """Stop and remove the task worktree's own local stack before its worktree goes; any doubt keeps the worktree. Returns the images its compose files pin."""
    from ship_actions import worktrees

    run = run or run_command
    others = [
        Path(record["worktree"])
        for record in worktrees(coordinator)
        if Path(record["worktree"]).resolve() != worktree.resolve()
    ]
    try:
        commands = stack_commands(worktree, others, run)
    except ValueError as error:
        raise ValueError(f"Cleanup keeps {worktree}: {error}") from error
    for command in commands:
        done = run(command, worktree)
        if done.code:
            raise ValueError(
                f"Cleanup keeps {worktree}: `{' '.join(command[:3])}` failed: {done.out.strip()[:200]}"
            )
    if commands:
        print(f"Removed the local stack `{_name(worktree)}` of {worktree}", flush=True)
    return pins(worktree)


def busy_folders(run: Runner) -> list[Path] | None:
    """The working folder or open file of each running process this user can see, or None when `lsof` gives no answer."""
    done = run(["lsof", "-n", "-P", "-w", "-F", "n"], Path.cwd())
    folders = [Path(line[1:]) for line in done.out.splitlines() if line[:2] == "n/"]
    return folders or None


def _recent(worktree: Path, git_dir: Path, now: float) -> bool:
    marks = [
        git_dir / "index",
        git_dir / "logs/HEAD",
        *(worktree / ".hard-eng/sessions").glob("*.json"),
    ]
    return any(
        mark.is_file() and now - mark.stat().st_mtime < IDLE_SECONDS for mark in marks
    )


class Judge(NamedTuple):
    root: Path
    longs: LongLived
    busy: list[Path]
    run: Runner
    now: float
    scratch: Scratch
    pull_merged: PullMerged | None


def _keep_reason(record: dict[str, str], judge: Judge) -> str:

    path = Path(record["worktree"])
    branch = record.get("branch", "").removeprefix("refs/heads/")
    run, root = judge.run, judge.root
    git_dir = Path(run(["git", "rev-parse", "--absolute-git-dir"], path).out.strip())
    head = run(["git", "rev-parse", "HEAD"], path).out.strip()

    def when(failed: bool, why: str) -> str:
        return why if failed else ""

    def pending() -> str:
        name = unfinished(git_dir)
        return when(
            bool(name), f"a rebase, merge, pick or bisect is not finished ({name})"
        )

    def work() -> str:
        found = checkout_work(path)
        return when(
            bool(found),
            "it holds uncommitted or ignored work: "
            + ", ".join(kept_groups(found)[:5]),
        )

    checks: list[Callable[[], str]] = [
        lambda: when(
            "locked" in record or "prunable" in record, "it is locked or gone"
        ),
        lambda: when(
            branch in judge.longs.names, f"it is on the long-lived branch {branch}"
        ),
        pending,
        lambda: when(not _merged(judge, head, branch), "its branch is not merged"),
        lambda: when(
            any(folder.is_relative_to(path.resolve()) for folder in judge.busy),
            "a running process works in it",
        ),
        lambda: when(
            (git_dir / "index.lock").exists() or _recent(path, git_dir, judge.now),
            "a session used it in the last 24 hours",
        ),
        work,
        lambda: when(bool(submodule_work(path)), "a submodule holds work"),
        lambda: when(
            bool(log_work(root, git_dir, judge.longs, run, judge.scratch)),
            "its HEAD log names commits that no branch holds",
        ),
    ]
    return next((why for check in checks if (why := check())), "")


def _merged(judge: Judge, head: str, branch: str) -> bool:
    if merged_by(judge.root, judge.longs, head, judge.run, judge.scratch):
        return True
    return judge.pull_merged is not None and judge.pull_merged(head, branch or None)


def removal_command(path: Path, run: Runner = run_command) -> list[str]:
    """Git refuses to remove a worktree that holds submodules; the plan forces only that case, after it has found no work in them."""
    git_dir = Path(run(["git", "rev-parse", "--absolute-git-dir"], path).out.strip())
    force = ["--force"] * _holds_submodules(path, git_dir, run)
    return ["git", "worktree", "remove", *force, str(path)]


def _fresh(path: Path, run: Runner) -> Callable[[], str]:
    """The last read before the removal: a worktree whose commit moved, or that holds work now, stays."""

    head = run(["git", "rev-parse", "HEAD"], path).out.strip()

    def check() -> str:
        git_dir = Path(
            run(["git", "rev-parse", "--absolute-git-dir"], path).out.strip()
        )
        if run(["git", "rev-parse", "HEAD"], path).out.strip() != head:
            return "its commit moved after the plan"
        if (git_dir / "index.lock").exists():
            return "a Git command runs in it"
        if found := checkout_work(path):
            return "it holds uncommitted or ignored work: " + ", ".join(
                kept_groups(found)[:5]
            )
        return "a submodule holds work" if submodule_work(path) else ""

    return check


def _holds_submodules(path: Path, git_dir: Path, run: Runner) -> bool:
    if (git_dir / "modules").is_dir():
        return True
    listed = run(["git", "ls-files", "--stage", "-z"], path).out.split("\0")
    return any(
        (path / entry.split("\t", 1)[1] / ".git").exists()
        for entry in listed
        if entry.startswith("160000 ")
    )


def plan_tidy(
    coordinator: Path,
    base: str,
    run: Runner = run_command,
    now: float | None = None,
    used: frozenset[str] = frozenset(),
    pull_merged: PullMerged | None = None,
    images: bool = True,
    session: Path | None = None,
) -> Plan:
    """Read-only: which merged worktrees and old backend images go, and what stays with its reason; `used` holds the images the removed task worktree pinned, `pull_merged` tells whether the forge merged a pull request with that head, the sweep that runs with no ship step plans no images, and the `session` checkout stays with its own reason and is not judged."""
    from ship_actions import worktrees

    listed = worktrees(coordinator)
    recorded = tuple(Path(record["worktree"]) for record in listed)
    main = recorded[0]
    here = Path.cwd().resolve()
    others = listed[1:]
    actions: list[Action] = []
    kept: list[str] = []
    stays = list(recorded)
    pinned = set(used)
    busy: list[Path] | None = busy_folders(run) if others else []
    plain = not others or run(
        ["git", "config", "--get", "extensions.refstorage"], coordinator
    ).out.strip() in {"", "files"}
    scratch = Scratch(coordinator)
    moment = now or time.time()
    judge = Judge(
        coordinator,
        long_lived(coordinator, base, run),
        busy or [],
        run,
        moment,
        scratch,
        pull_merged,
    )
    for record in others:
        path = Path(record["worktree"])
        if not plain:
            kept.append(f"{path}: its reflog is not a plain file (reftable storage)")
            continue
        if busy is None:
            kept.append(f"{path}: `lsof` gave no answer, so its use is unknown")
            continue
        try:
            why = (
                "cleanup runs inside it"
                if here.is_relative_to(path.resolve())
                or path.resolve() == coordinator.resolve()
                else "the ship that started this tidy still needs it"
                if path.resolve() == session
                else _keep_reason(record, judge)
            )
        except ITEM_ERRORS as error:
            why = f"it could not be checked: {error}"
        stack: list[list[str]] = []
        if not why:
            rest = [Path(other["worktree"]) for other in listed if other is not record]
            try:
                stack = stack_commands(path, rest, run)
            except ValueError as error:
                why = str(error)
        if why:
            kept.append(f"{path}: {why}")
            continue
        stays.remove(path)
        pinned |= pins(path)
        head = run(["git", "rev-parse", "HEAD"], path).out.strip()
        rescue = ["git", "update-ref", f"{RESCUE}/{rescue_stamp(moment)}/{head}", head]
        actions.append(
            Action(
                f"merged worktree {path}",
                [*stack, rescue, removal_command(path, run)],
                _fresh(path, run),
            )
        )
    scratch.close()
    if not images:
        return Plan(actions, kept, recorded)
    try:
        image_actions, limits = image_plan(main, stays, pinned, base, run)
    except ValueError as error:
        image_actions: list[Action] = []
        limits = [f"images: not checked, because {error}"]
    return Plan(actions + image_actions, kept + limits, recorded)


def pins(root: Path) -> set[str]:
    """The images that the compose files of the root's start script pin."""
    found: set[str] = set()
    for compose in _compose_files(root):
        found |= _images(compose.read_text())
    return found


def _compose_files(root: Path) -> list[Path]:
    from local_stack import COMPOSE_FILE
    from local_stack_layout import SCRIPT

    script = root / SCRIPT
    text = script.read_text() if script.is_file() else ""
    return [
        root / name for name in COMPOSE_FILE.findall(text) if (root / name).is_file()
    ]


def _images(text: str) -> set[str]:
    from local_stack import IMAGE, code_lines

    return {_plain(image) for image in IMAGE.findall(code_lines(text))}


def _forms(reference: str) -> set[str]:
    """`repo:tag` and `repo@digest` of a pin, so a pin by either form matches a listed image."""
    name, _, digest = reference.partition("@")
    repository = _repository(name)
    return {
        name if name != repository else "",
        f"{repository}@{digest}" if digest else "",
    } - {""}


def _repository(name: str) -> str:
    head, _, last = name.rpartition("/")
    return f"{head}/{last.split(':')[0]}" if head else last.split(":")[0]


def image_plan(
    main: Path, roots: list[Path], used: set[str], base: str, run: Runner
) -> tuple[list[Action], list[str]]:
    """Image tags in a repository that the removed worktrees used, which this project once pinned, which no staying checkout pins and no container uses; another project's tag stays."""
    from local_stack_layout import SCRIPT

    script = (main / SCRIPT).read_text() if (main / SCRIPT).is_file() else ""
    limits = [SUPABASE_LIMIT] if "supabase" in script else []
    repositories = {_repository(ref.partition("@")[0]) for ref in used}
    if not repositories:
        return [], limits
    files = [str(path.relative_to(main)) for path in _compose_files(main)]
    if not files:
        return [], limits
    history = run(["git", "log", "-p", "--format=", base, "--", *files], main)
    if history.code:
        raise ValueError(f"`git log` of the compose files failed: {history.out[:120]}")
    once = set().union(*map(_forms, _images(DIFF_MARK.sub("", history.out))))
    staying = set().union(*(_forms(ref) for root in roots for ref in pins(root)))
    containers = set(
        map(_plain, _docker(run, main, "ps", "-a", "--format", "{{.Image}}").split())
    )
    listed = _docker(
        run,
        main,
        "image",
        "ls",
        "--digests",
        "--format",
        "{{.Repository}}\t{{.Tag}}\t{{.Digest}}\t{{.ID}}\t{{.Size}}",
    )
    actions = []
    for line in listed.splitlines():
        repository, tag, digest, ident, size = (line.split("\t") + [""] * 5)[:5]
        repository = _plain(repository)
        forms = {f"{repository}:{tag}", f"{repository}@{digest}", ident}
        if repository not in repositories or not forms & once:
            continue
        if forms & (staying | containers):
            continue
        reference = ident if tag == "<none>" else f"{repository}:{tag}"
        actions.append(
            Action(
                f"image {reference} ({size})", [["docker", "image", "rm", reference]]
            )
        )
    return actions, limits


def _plain(reference: str) -> str:
    for prefix in ("docker.io/library/", "docker.io/", "library/"):
        if reference.startswith(prefix):
            return reference[len(prefix) :]
    return reference


def apply_plan(plan: Plan, cwd: Path, run: Runner = run_command) -> list[str]:
    """Run each action's commands in order; a failed command stops that action, which is then reported as kept."""
    removed: list[str] = []
    kept = list(plan.kept)
    for action in plan.actions:
        if action.recheck is not None and (why := action.recheck()):
            kept.append(f"{action.what}: {why}")
            continue
        failed = next(
            (done for command in action.commands if (done := run(command, cwd)).code),
            None,
        )
        if failed is None:
            removed.append(action.what)
        else:
            kept.append(f"{action.what}: {failed.out.strip()[:200]}")
    return [
        *(f"Cleanup removed {what}" for what in removed),
        *(f"Cleanup kept {why}" for why in kept),
    ]


def _removed_worktrees(lines: list[str]) -> list[Path]:
    prefix = "Cleanup removed merged worktree "
    return [
        Path(line.removeprefix(prefix)) for line in lines if line.startswith(prefix)
    ]


def _staying_worktrees(recorded: Iterable[Path], removed: Iterable[Path]) -> list[Path]:
    dead = {path.resolve() for path in removed}
    return [path for path in recorded if path.resolve() not in dead]


def stale_namespace_lines(
    keep: Iterable[Path],
    removed: Iterable[Path],
    commands: list[str] | None = None,
) -> list[str]:
    """Remove stale Hard Eng browser namespaces while keeping every staying checkout and live session."""
    from browser_engine import remove_stale_namespaces

    gone = remove_stale_namespaces(keep, dead_checkouts=removed, commands=commands)
    return [f"Cleanup removed stale browser namespace {path}" for path in gone]


def tidy_worktrees(
    coordinator: Path,
    base: str,
    pull_merged: PullMerged | None = None,
    session: Path | None = None,
) -> int:
    """Remove the merged worktrees, never the resolved `session` checkout, and print each removal and each kept item; returns how many went."""
    plan = plan_tidy(
        coordinator, base, pull_merged=pull_merged, images=False, session=session
    )
    lines = apply_plan(plan, coordinator)
    gone = _removed_worktrees(lines)
    ns_lines = (
        stale_namespace_lines(_staying_worktrees(plan.worktrees, gone), gone)
        if gone
        else []
    )
    for line in [*lines, *ns_lines]:
        print(line, file=sys.stderr, flush=True)
    return len(gone)


def tidy(
    coordinator: Path,
    base: str,
    used: set[str] | None = None,
    run: Runner | None = None,
    removed: Iterable[Path] = (),
) -> None:
    run = run or run_command
    plan = plan_tidy(coordinator, base, run, used=frozenset(used or ()))
    lines = apply_plan(plan, coordinator, run)
    gone = [*_removed_worktrees(lines), *removed]
    browser_lines = old_browser_lines(_staying_worktrees(plan.worktrees, gone), gone)
    for line in [*lines, *browser_lines]:
        print(line, flush=True)


def old_browser_lines(keep: Iterable[Path], removed: Iterable[Path]) -> list[str]:
    """Remove the browser copies that the pinned shell replaced and stale Hard Eng namespaces; with no list of running processes, keep them all."""
    from browser_engine import agent_browser, remove_old_browsers, running_commands
    from tool_setup import shared_tool_folder

    commands = running_commands()
    if commands is None:
        return [
            "Cleanup kept old browser copies: the running processes could not be listed"
        ]
    tool = agent_browser() or ""
    gone = remove_old_browsers(tool, shared_tool_folder(), commands)
    ns_lines = stale_namespace_lines(keep, removed, commands)
    return [*(f"Cleanup removed old browser copy {path}" for path in gone), *ns_lines]
