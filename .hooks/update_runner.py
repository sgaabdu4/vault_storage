"""Run the scaffold update detached from agent startup, one per repository."""

import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

from gate_config import BASE_FIRST, SOURCE_FILE
from project_files import UPDATE_BRANCH, UPDATE_REF, moved_from, update_branch_tip

if TYPE_CHECKING:
    from argparse import Namespace

    from update_checkout import Releases

RESULT_FILE = ".hard-eng/update-result.txt"
LOG_FILE = ".hard-eng/update.log"
TIDY_LOG = "hard-eng-tidy.log"
FAILURE_FILE = ".hard-eng/update-failure.json"
LOCAL_INPUTS = (".claude/settings.local.json", "CLAUDE.local.md")
UPDATE_COMMAND = "python3 .hooks/hard-eng.py update-pr"
REPAIR_SUBJECT = "Install Hard Eng"
WAITING = f"{UPDATE_BRANCH} holds Hard Eng update {{}}. This note cannot tell if it can be published: run `python3 .hooks/hard-eng.py update`, which names the next step if there is one."
ON_DEFAULT = "Hard Eng update {} is already on the default branch of origin; this checkout does not hold it yet. On that branch: `git pull`. On another branch: `git rebase origin/HEAD`."
READY_THEN = " That was true then. If the base branch took another Hard Eng release since, run `python3 .hooks/hard-eng.py update` first."
NOT_PUBLISHED = "Hard Eng updates start after the Hard Eng install is on the base branch of a remote."
NO_NEWER = "No newer CI-verified Hard Eng revision is available"
UP_TO_DATE = "Hard Eng already matches the verified source."
CI_STEP = "CI setup pending: add a `shipping` block with the project's checks and a measured ci_seconds budget to hard-eng.gates.json and merge it to the base branch, then rerun setup"
HEX_REVISION = re.compile(r"[0-9a-f]{40}")


class UpdateRunning(ValueError):
    pass


class UpdateNeeded(ValueError):
    pass


def update_blocker(root: Path) -> str | None:
    marker = root / SOURCE_FILE
    if not marker.exists():
        return "Auto-update unavailable: no installed source revision."
    metadata = json.loads(marker.read_text())
    if not isinstance(metadata, dict):
        raise TypeError("Installed source metadata must be an object")
    previous = metadata.get("revision")
    if not isinstance(previous, str) or not HEX_REVISION.fullmatch(previous):
        return "Installed from an uncommitted copy; publish a verified revision to enable auto-updates."
    return None


def lock_file(root: Path) -> Path:
    """One lock per repository, because every worktree shares its registered worktrees."""
    common = subprocess.check_output(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        text=True,
    )
    return Path(common.strip()) / "hard-eng-update.lock"


def update_running(root: Path) -> bool:
    lock = lock_file(root)
    if not lock.is_file():
        return False
    with lock.open() as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def last_result(root: Path) -> str:
    result = root / RESULT_FILE
    return result.read_text().strip() if result.is_file() else "none recorded yet"


@contextmanager
def source_reader(root: Path) -> Generator[Callable[..., str | None]]:
    """One Git process gives the source revision at each ref when it is asked."""
    git = subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    stdin, stdout = git.stdin, git.stdout

    def read(ref: str, path: str = f":{SOURCE_FILE}") -> str | None:
        if stdin is None or stdout is None:
            return None
        name = f"{ref}{path}\n".encode()
        with suppress(OSError, ValueError, AttributeError):
            stdin.write(name)
            stdin.flush()
            fields = stdout.readline().split()
            if len(fields) == 3 and fields[2].isdigit():
                body = stdout.read(int(fields[2]) + 1)
                revision = json.loads(body).get("revision") if path else ref
                return revision if isinstance(revision, str) else None
        return None

    try:
        yield read
    finally:
        git.communicate()


def revision_at(root: Path, ref: str) -> str | None:
    with source_reader(root) as read:
        return read(ref)


def shipping_base(root: Path) -> str | None:
    try:
        gates = json.loads((root / "hard-eng.gates.json").read_text())
        base = gates["shipping"]["base"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return base if isinstance(base, str) else None


def waiting_note(root: Path) -> str | None:
    # The base is read only when an update waits, so the usual Stop pays for one Git start alone.
    with source_reader(root) as read:
        waiting = read(f"refs/heads/{UPDATE_BRANCH}")
        if waiting is None or waiting == installed_revision(root):
            return None
        order = (named,) if (named := shipping_base(root)) else ("HEAD", "main")
        found = ((name, read(f"refs/remotes/origin/{name}")) for name in order)
        base, landed = next((pair for pair in found if pair[1]), ("main", None))
        # The base is clear when it is the named one; with no name, when `origin/main` agrees with `origin/HEAD`, or this clone has no `origin/HEAD`.
        head = read("refs/remotes/origin/HEAD", "") if base == "main" else None
        clear = base == named if named else next(found, ("", head))[1] in (None, landed)
        ready = clear and moved_from(read, waiting, landed)
    if not clear or landed != waiting:
        return ready_message(waiting) if ready else WAITING.format(waiting)
    if base == "HEAD":
        return ON_DEFAULT.format(waiting)
    return (
        f"Hard Eng update {waiting} is already on origin/{base}; this checkout does not "
        f"hold it yet. On {base}: `git pull`. On another branch: `git rebase origin/{base}`."
    )


def ready_message(revision: str) -> str:
    return (
        f"Hard Eng update {revision} ready on {UPDATE_BRANCH} → `{UPDATE_COMMAND}` "
        "(own PR beside the task's; merges on green)."
    )


def freshness_note(root: Path) -> str:
    """What the session-start update already found, read without any network request."""
    if not (root / SOURCE_FILE).exists():
        return ""
    try:
        if (blocker := update_blocker(root)) is not None:
            return blocker
        if update_running(root):
            return f"Hard Eng update still running ({LOG_FILE}); scaffold may be stale."
        if (waiting := waiting_note(root)) is not None:
            return waiting
        result = last_result(root)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        return f"Hard Eng freshness unknown: {error}."
    first, _, rest = result.partition("\n")
    if NOT_PUBLISHED in first:
        return NOT_PUBLISHED
    if result == "none recorded yet":
        return "Hard Eng freshness unknown: no update result yet."
    if "failed" in first:
        more = f" (the rest is in {RESULT_FILE})" if rest else ""
        return f"Scaffold may be stale. Last Hard Eng update: {first}{more}"
    return ""


def current_head(root: Path) -> str:
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.strip()


def tree_entries(
    root: Path, command: list[str], column: int, names: list[str]
) -> dict[str, tuple[str, str]]:
    listing = subprocess.check_output(
        [*command, "-z", "--", *names], cwd=root, text=True
    )
    return {
        path: (fields[0], fields[column])
        for entry in listing.split("\0")
        if entry
        for meta, _, path in [entry.partition("\t")]
        for fields in [meta.split()]
    }


def undo_hooked_commit(
    root: Path,
    head: str,
    staged: dict[str, tuple[str, str]],
    expected: dict[str, str | None],
    names: list[str],
) -> list[str]:
    """Undo the install commit when a project commit hook rewrote it; return the changed paths."""
    from update import write_changes

    commit = current_head(root)
    parent = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD^"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not commit or commit == head or parent != head:
        return []
    committed = tree_entries(root, ["git", "ls-tree", "-r", commit], 2, names)
    changed = sorted(
        path
        for path in {*staged, *committed}
        if staged.get(path) != committed.get(path)
    )
    if not changed:
        return []
    undo = ["git", "reset", "--soft", head]
    subprocess.run(
        undo if head else ["git", "update-ref", "-d", "HEAD"], cwd=root, check=True
    )
    write_changes(
        root,
        {
            n: expected[n]
            for n in changed
            if n in expected and not (root / n).is_symlink()
        },
    )
    subprocess.run(["git", "reset", "--quiet", "--", *names], cwd=root, check=False)
    return changed


def rebase_sessions(root: Path, head: str) -> bool:
    """Sessions based on the install commit's parent must not count that commit as their work."""
    if not head:
        return False
    found = subprocess.run(
        [
            "git",
            "rev-list",
            "--first-parent",
            "--reverse",
            "--parents",
            head + "..HEAD",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.splitlines()
    commit, *parents = found[0].split() if found else [""]
    if not commit or parents[:1] != [head]:
        return False
    for state in (root / ".hard-eng/sessions").glob("*.json"):
        try:
            saved = json.loads(state.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(saved, dict) and saved.get("base") == head:
            state.write_text(json.dumps({**saved, "base": commit}))
    return True


def git_commit(
    root: Path, names: list[str], changes: dict[str, str | None], message: str
) -> None:
    result = subprocess.run(
        [
            "git",
            "--literal-pathspecs",
            "commit",
            "--only",
            "-m",
            message,
            "--",
            *(
                name
                for name in names
                if not any(other.startswith(f"{name}/") for other in changes)
            ),
        ],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
        timeout=3500,
    )
    sys.stderr.write(result.stdout)
    if result.returncode != 0:
        # SessionStart stderr never reaches the agent, so the error carries the reason.
        tail = " | ".join(result.stdout.strip().splitlines()[-5:])
        raise subprocess.SubprocessError(
            f"git commit exited {result.returncode}: {tail}".removesuffix(": ")
            + ". A project commit hook that rejects it ran in a fresh checkout with no package install; "
            "fix that hook in the project, not Hard Eng, and leave verification to the pre-push gate"
        )


def commit_update(
    root: Path,
    changes: dict[str, str | None],
    links: dict[str, str | None],
    revision: str,
) -> None:
    from hook_chain import keep_copy_mode
    from project_files import UPDATE_ORIGIN, UPDATE_SUBJECT
    from update import write_changes, write_links

    origin = f"{UPDATE_ORIGIN}{installed_revision(root)}."
    names = sorted({*changes, *links})
    write_links(root, links)
    write_changes(root, changes)
    keep_copy_mode(root, names)
    stage = ["git", "--literal-pathspecs", "add", "--force", "--", *names]
    subprocess.run(stage, cwd=root, check=True)
    git_commit(root, names, changes, f"{UPDATE_SUBJECT}{revision}\n\n{origin}")


def uv_run(source: Path) -> list[str]:
    return [
        "uv",
        "run",
        "--quiet",
        "--project",
        str(source),
        "--locked",
        "--no-dev",
        "--python",
        sys.executable,
        "python",
    ]


def exclusive(handle: TextIO) -> bool:
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def locked_update(
    root: Path, repair: bool = False, *, take_update: bool = False
) -> str:
    if (blocker := update_blocker(root)) is not None:
        return blocker
    with lock_file(root).open("a") as handle:
        if not exclusive(handle):
            raise UpdateRunning(
                "Another Hard Eng update is already running for this repository; "
                "wait for its result instead of starting another"
            )
        from stale_updates import remove_stale_candidates

        remove_stale_candidates(root)
        try:
            outcome = prepare_update(root, repair, take_update=take_update)
        except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
            if repair:
                record_result(root, failed_update(error))
            raise
        if repair:
            record_result(root, outcome)
        return outcome


def update_attempt(head: str, revision: str) -> str:
    """What a refused update would see again: the release and the base tip it builds on."""
    import hashlib

    return f"{revision} {hashlib.sha256(head.encode()).hexdigest()}"


def known_failure(root: Path, attempt: str) -> str | None:
    try:
        saved = json.loads((root / FAILURE_FILE).read_text())
    except (OSError, ValueError):
        return None
    if (
        not isinstance(saved, dict)
        or saved.get("attempt") != attempt
        or not isinstance(saved.get("at"), (int, float))
        or time.time() - saved["at"] > 24 * 3600
    ):
        return None
    failed = time.strftime("%Y-%m-%d %H:%M %Z", time.localtime(saved["at"]))
    return failed_update(
        f"{saved.get('error')} (at {failed}; it is not retried before 24 hours unless "
        "a new release or a new base-branch commit appears; run the published setup "
        "command to retry now)"
    )


def remember_failure(root: Path, attempt: str, error: Exception) -> None:
    failure = root / FAILURE_FILE
    failure.parent.mkdir(parents=True, exist_ok=True)
    failure.write_text(
        json.dumps({"attempt": attempt, "at": time.time(), "error": str(error)})
    )


def failed_update(error: Exception | str) -> str:
    from update_checkout import UpdateWorktreeBlocked

    if isinstance(error, UpdateWorktreeBlocked):
        return f"Hard Eng update failed: {error}"
    cause, start, note = str(error).partition("This checkout")
    return (
        f"Hard Eng update failed: {cause.strip().rstrip('.')}. Fix that cause first. {BASE_FIRST} "
        "Cause outside repo → tell user. Installed gates still apply."
        + (f" {start}{note}" if start else "")
    )


def record_result(root: Path, outcome: str) -> None:
    result = root / RESULT_FILE
    result.parent.mkdir(parents=True, exist_ok=True)
    pending = result.with_suffix(".tmp")
    pending.write_text(f"{time.strftime('%Y-%m-%d %H:%M %Z')}: {outcome}\n")
    pending.replace(result)


def interrupt_update(signum: int, _frame: object) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise subprocess.SubprocessError(f"interrupted by signal {signum}")


def installed_revision(root: Path) -> object:
    try:
        return json.loads((root / SOURCE_FILE).read_text()).get("revision")
    except (OSError, ValueError, AttributeError):
        return None


def lookup_failure(
    found: "subprocess.CompletedProcess[str]",
) -> subprocess.SubprocessError:
    lines = (found.stderr or "").strip().splitlines()
    fatal = [line for line in lines if line.startswith("fatal:")]
    reason = fatal[0] if fatal else "".join(lines[-1:])
    return subprocess.SubprocessError(
        f"git ls-remote exited {found.returncode}" + (f": {reason}" if reason else "")
    )


def update_base(root: Path) -> str:
    return update_bases(root)[0]


def update_bases(root: Path) -> tuple[str, str]:
    """The branch that the update is built on, and the default branch when that is another one, from one look; else empty."""
    from debt_change import default_branch

    seen, base = default_branch(root)
    if base:
        return base, seen if seen != base else ""
    return unnamed_base(root, seen), ""


def unnamed_base(root: Path, seen: str) -> str:
    from debt_change import recorded_default

    if not seen and (
        subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        != 0
    ):
        return "main"
    found = subprocess.run(
        ["git", "ls-remote", "--symref", "origin", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if found.returncode != 0:
        raise lookup_failure(found)
    for line in found.stdout.splitlines():
        if line.startswith("ref: refs/heads/"):
            default = line.partition("\t")[0].removeprefix("ref: refs/heads/")
            return default if seen else recorded_default(root, default)
    return "main"


def fetch_base(root: Path, base: str) -> str:
    """The base tip on origin, read from the base's own tracking ref: another fetch in this checkout can rewrite FETCH_HEAD with its current branch first."""
    tracking = f"refs/remotes/origin/{base}"
    refspec = f"refs/heads/{base}:{tracking}"
    tip = f"{tracking}^{{commit}}"
    fetch = ["git", "fetch", "--quiet", "--no-tags", "--force", "origin", refspec]
    subprocess.run(fetch, cwd=root, check=True, timeout=120)
    return subprocess.check_output(
        ["git", "rev-parse", tip], cwd=root, text=True
    ).strip()


def landed(root: Path, base: str, branch: str) -> bool:
    """Every file the branch changed already matches the base, as after a squash merge; a branch whose commits change nothing has landed too."""
    span = f"{base}...{branch}"
    changed = subprocess.run(
        ["git", "diff", "--name-only", "-z", span],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    names = [name for name in changed.stdout.split("\0") if name]
    if changed.returncode != 0:
        return False
    if not names:
        return True
    same = subprocess.run(
        ["git", "diff", "--quiet", base, branch, "--", *names], cwd=root, check=False
    )
    return same.returncode == 0


def published(root: Path, base: str) -> bool:
    """Whether origin exists and has the base branch; any other lookup failure raises."""
    remote = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if remote.returncode != 0:
        return False
    found = subprocess.run(
        ["git", "ls-remote", "--exit-code", "--heads", "origin", base],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if found.returncode not in {0, 2}:
        raise lookup_failure(found)
    return found.returncode == 0


def ci_step_notes(root: Path) -> list[str]:
    """The CI step that a project without a shipping block still owes."""
    try:
        gates = json.loads((root / "hard-eng.gates.json").read_text())
    except (OSError, ValueError):
        return []
    return [] if "shipping" in gates else [CI_STEP]


def repair_checkout(root: Path, previous: str) -> tuple[str, frozenset[str]]:
    """A setup rerun fixes this checkout's pre-push hook, its gates file and the project files that are missing, and names the files it wrote; the update path owns the rest."""
    import tempfile

    import hook_chain
    import update
    from gates_layout import GATES_FILE, without_workflow_gates

    hook_chain.install_worktree_hook(root)
    needs_hook = update.pre_push_missing(root) or hook_chain.foreign_hook(
        root, hook_chain.locate(root)[1]
    )
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        try:
            source, old = update.fetch_sources(Path(temporary), previous, previous)
            changes, _, hook, _ = update.update_plan(root, source, old)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if needs_hook:
                raise
            refused = isinstance(error, ValueError)
            reason = "" if refused else "the installed release could not be fetched: "
            parts = [str(error).rstrip("."), *(ci_step_notes(root) if refused else [])]
            return (
                f"This checkout is unchanged: {reason}{'; '.join(parts)}.",
                frozenset(),
            )
    notes = []
    if needs_hook:
        update.install_planned_hook(root, hook)
        notes.append("installed the missing pre-push hook")
    planned = changes.get(GATES_FILE)
    waits = without_workflow_gates(root, changes)
    if waits is not None and waits != planned:
        changes[GATES_FILE] = (
            None if waits == (root / GATES_FILE).read_text() else waits
        )
    from ci_mise_cache import is_caller_permission_migration

    def _checkout_writable(name: str, content: str) -> bool:
        target = root / name
        if name == GATES_FILE or (not target.exists() and not target.is_symlink()):
            return True
        return (
            update.is_sibling_workflow(name)
            and target.is_file()
            and not target.is_symlink()
            and update.contained(root, target)
            and is_caller_permission_migration(
                target.read_text(errors="replace"), content
            )
        )

    written = {
        name: content
        for name, content in sorted(changes.items())
        if content is not None
        and not update.maybe_installed(name)
        and _checkout_writable(name, content)
    }
    added = frozenset(name for name in written if not os.path.lexists(root / name))
    for name, content in written.items():
        update.replace_file(root / name, content.encode())
    if written:
        notes.append(
            f"setup wrote {', '.join(written)}; "
            f"review and commit {'it' if len(written) == 1 else 'them'}"
        )
    notes.extend(ci_step_notes(root))
    if waits is not None and waits != planned:
        notes.append(
            "the update brings the workflow files and their gates when the `shipping` block of hard-eng.gates.json is on the base branch"
        )
    return f"This checkout: {'; '.join(notes)}." if notes else "", added


def prepare_update(
    root: Path, repair: bool = False, *, take_update: bool = False
) -> str:
    """Build the update as one commit on its own branch from the remote base; it first undoes what earlier reruns left in the main hooks folder."""
    from stale_updates import settle_worktree_hook
    from update_checkout import failure_kind

    settle_worktree_hook(root)
    note = ""
    written: frozenset[str] | None = None
    if repair:
        note, written = repair_checkout(
            root, json.loads((root / SOURCE_FILE).read_text())["revision"]
        )
    try:
        base, default = update_bases(root)
        if not published(root, base):
            return f"{NOT_PUBLISHED} {note}".strip()
        built = build_update(
            root, base, repair, default, take_update=take_update, written=written
        )
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        if not note:
            raise
        raise failure_kind(error)(f"{str(error).rstrip('.')}. {note}") from error
    head, sep, tail = built.partition("\n")
    return f"{head} {note}".strip() + sep + tail


@contextmanager
def candidate_worktree(
    root: Path,
    revision: str,
    claim: bool = False,
    hooks: bool = True,
) -> Generator[Path]:
    """A detached worktree of the revision in its own temporary folder; `claim` locks it with this process as its owner, and without `hooks` no post-checkout hook prepares it. A git hook may leave a child that still writes there, so whatever runs inside is stopped before the worktree is removed."""
    import tempfile
    from functools import partial

    from tidy_guards import stop_inside

    owner = f"hard-eng-update {os.getpid()}"
    off = [] if hooks else ["-c", "core.hooksPath=/dev/null"]
    run = partial(subprocess.run, cwd=root)
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        candidate = Path(temporary) / "candidate"
        try:
            run(
                [
                    "git",
                    *off,
                    "worktree",
                    "add",
                    "--quiet",
                    "--detach",
                    str(candidate),
                    revision,
                ],
                check=True,
                timeout=120,
            )
            if claim:
                run(
                    [
                        "git",
                        "worktree",
                        "lock",
                        "--reason",
                        owner,
                        str(candidate),
                    ],
                    check=True,
                )
            yield candidate
        finally:
            if candidate.exists():
                stop_inside(candidate)
                if claim:
                    run(["git", "worktree", "unlock", str(candidate)], check=False)
                run(
                    ["git", "worktree", "remove", "--force", str(candidate)],
                    check=False,
                    timeout=120,
                )


def existing_update(
    root: Path,
    tip: str,
    worktree: Path | None,
    primary: bool,
    unavailable: ValueError | None = None,
    default: str = "",
    same: bool = False,
    releases: "Releases | None" = None,
) -> str | None:
    """Why the update branch is kept as it is; None when the newest release may replace it. The default branch and the forge are asked only when the shipping base lacks the commits, so only before a refusal."""
    from update_carriers import update_landed
    from update_checkout import (
        UpdateWorktreeBlocked,
        refuse_running_checkout,
        save_worktree_edits,
        update_worktree_dirty,
    )
    from update_pr import generated_update, local_update_commits, unrecorded_update

    commits = local_update_commits(root, tip)
    generated = generated_update(commits)
    unfinished = (
        not generated
        and not landed(root, tip, UPDATE_REF)
        and not update_landed(root, default, commits, same)
    )
    if not unfinished and branch_current(root, tip):
        ready = ready_message(revision_at(root, UPDATE_REF) or "")
        first, sep, tail = last_result(root).partition("\n")
        return ready + sep + tail if sep and ready in first else ready
    # Before the edits: their step takes the checkout off the branch, and the next run would no longer see this commit of a person.
    unrecorded = (
        generated
        and worktree is not None
        and (not primary or update_worktree_dirty(worktree))
        and unrecorded_update(root, tip, commits)
        and not update_landed(root, default, commits, same)
    )
    if not unrecorded and worktree is not None and update_worktree_dirty(worktree):
        raise save_worktree_edits(worktree)
    if unavailable is not None:
        raise unavailable
    if unfinished or unrecorded:
        if worktree is not None:
            raise UpdateWorktreeBlocked(
                f"{worktree} holds unfinished work. Preserve its commits on another branch, then rerun `python3 .hooks/hard-eng.py update`."
            )
        from update_checkout import unfinished_note

        subjects = [subject for _, subject, _ in commits]
        return unfinished_note(root, tip, subjects, same, releases)
    if worktree is not None:
        refuse_running_checkout(root, worktree, primary)
    return None


def build_update(
    root: Path,
    base: str,
    repair: bool,
    default: str = "",
    *,
    take_update: bool = False,
    written: frozenset[str] | None = None,
) -> str:
    from hook_chain import use_own_hooks
    from local_edits import refuse_untracked_overlap
    from update import update
    from update_checkout import (
        built_commit,
        held_releases,
        land_prepared_update,
        read_update_checkout,
        refuse_changed_checkout,
    )

    tip = fetch_base(root, base)
    same, releases = False, None
    if update_blocker(root) is None:
        releases = held_releases(root, tip)
        if releases.base is None:
            return NOT_PUBLISHED
        same = releases.base == releases.branch
    expected = update_branch_tip(root)
    worktree, primary, unavailable = read_update_checkout(root)
    if outcome := existing_update(
        root, tip, worktree, primary, unavailable, default, same, releases
    ):
        return outcome
    with candidate_worktree(root, tip, claim=True) as candidate:
        use_own_hooks(root, candidate)
        for name in LOCAL_INPUTS:
            if (candidate / name).is_symlink():
                (candidate / name).unlink()
        outcome = update(
            candidate,
            repair,
            remember=None if (repair or take_update) else root,
            take_update=take_update,
        )
        revision = installed_revision(candidate)
        landed = built_commit(candidate, tip)
    if landed is None or not isinstance(revision, str):
        head, sep, tail = outcome.partition("\n")
        if head.startswith(NO_NEWER):
            head += f" The installed release was read from origin/{base}."
        return head + sep + tail
    refuse_untracked_overlap(
        root,
        tip,
        landed,
        revision,
        repair or take_update,
        ignored_only=worktree is not None,
        written=written,
    )
    if not land_prepared_update(root, worktree, landed, expected):
        refuse_changed_checkout(root, worktree)
        return (
            f"{UPDATE_BRANCH} changed while the update was prepared, so it was kept; "
            f"rerun `python3 .hooks/hard-eng.py update` once that work is finished."
        )
    _, sep, detail = outcome.partition("\n")
    return ready_message(revision) + sep + detail


def current_commits(root: Path, tip: str) -> list[tuple[str, str, list[str]]] | None:
    """The update branch's commits when it sits on `tip` with only update commits and holds the newest verified release, else None."""
    from update import latest_verified
    from update_pr import branch_commits, generated, holds

    with source_reader(root) as read:
        current, waiting = read(tip), read(UPDATE_REF)
    ready = (
        current
        and HEX_REVISION.fullmatch(current)
        and holds(root, tip, UPDATE_REF)
        and waiting == (latest_verified(current) or current)
        and (waiting != current or not landed(root, tip, UPDATE_REF))
    )
    commits = branch_commits(root, tip, UPDATE_REF) if ready else None
    if commits is not None and all(generated(s, f) for _, s, f in commits):
        return commits
    return None


def branch_current(root: Path, tip: str) -> bool:
    return current_commits(root, tip) is not None


def apply_update(root: Path, *, take_update: bool = False) -> int:
    """Prepare the update branch and record the outcome; the supervising process holds the lock."""
    signal.signal(signal.SIGTERM, interrupt_update)
    try:
        outcome = prepare_update(root, take_update=take_update)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        outcome = failed_update(error)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    record_result(root, outcome)
    return 0


def update_command(*options: str) -> list[str]:
    return [
        sys.executable,
        str(Path(__file__).with_name("hard-eng.py")),
        "update",
        *options,
    ]


def run_update(root: Path, *, take_update: bool = False) -> int:
    """Hold the repository's update lock while one update runs in its own process group."""
    from stale_updates import remove_stale_candidates
    from tidy_guards import stop_group

    with lock_file(root).open("a") as handle:
        if not exclusive(handle):
            print(
                "Another Hard Eng update is already running for this repository; "
                f"its result will be in {RESULT_FILE}."
            )
            return 0
        try:
            remove_stale_candidates(root)
            update = subprocess.Popen(
                update_command("--apply", *(["--take-update"] if take_update else [])),
                cwd=root,
                process_group=0,
                pass_fds=(handle.fileno(),),
            )
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            record_result(root, failed_update(error))
            print(last_result(root))
            return 1
        signal.signal(signal.SIGTERM, interrupt_update)
        interrupted = False
        try:
            update.wait()
        except subprocess.SubprocessError:
            interrupted = True
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stop_group(update)
        if update.returncode != 0:
            record_result(root, failed_update(f"update exited {update.returncode}"))
        with suppress(OSError, ValueError, subprocess.SubprocessError):
            remove_stale_candidates(root)
    if not interrupted and update_blocker(root) is None:
        from stale_updates import tidy

        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        tidy(root)
    result = last_result(root)
    print(result)
    return 1 if "Hard Eng update failed" in result.partition("\n")[0] else 0


def start_update(root: Path) -> str:
    """Report the last update and start the next one detached, so session start never waits on it."""
    if (blocker := update_blocker(root)) is not None:
        return "Hard Eng update result: " + blocker
    if update_running(root):
        status = "Hard Eng update already running in the background"
    else:
        log = root / LOG_FILE
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a") as output:
            subprocess.Popen(
                update_command(),
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        status = "Hard Eng update started in the background"
    first, end, rest = last_result(root).partition("\n")
    then = READY_THEN if f" ready on {UPDATE_BRANCH} " in first else ""
    return (
        f"{status} ({LOG_FILE}); installed gates apply; next start reports it; no setup meanwhile. "
        f"Last: {first}{then}{end}{rest}"
    )


def update_main(root: Path, args: "Namespace") -> int:
    if args.command == "update-pr":
        from update_pr import publish

        return publish(root, args.merge)
    return (
        apply_update(root, take_update=args.take_update)
        if args.apply
        else run_update(root, take_update=args.take_update)
    )
