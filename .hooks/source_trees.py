"""Keep each fetched pair of Hard Eng source trees for the rest of the run."""

import atexit
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

Trees = tuple[Path, Path]
Key = tuple[str, str, str]
HELD: dict[Key, tuple[tempfile.TemporaryDirectory[str], Trees]] = {}
FAILED: dict[Key, Exception] = {}
TOLD: set[str] = set()
VERIFIED: set[str] = set()
VERIFIED_ENV = "HARD_ENG_VERIFIED_REVISIONS"


def release_scaffold(revision: str, previous: str) -> tuple[set[str], Path, Path]:
    from update import INSTALLED_FILES, scaffold_files, shared_sources

    source, old = shared_sources(revision, previous)
    allowed = scaffold_files(source) | scaffold_files(old) | INSTALLED_FILES
    allowed |= {
        ".claude/skills/" + path.name
        for tree in (source, old)
        for path in (tree / ".agents/skills").iterdir()
        if path.is_dir()
    }
    return allowed, source, old


def pristine(tree: Path, revision: str) -> bool:
    """Whether the tree still sits on the revision with nothing changed, submodules included."""
    state = [
        subprocess.run(
            ["git", *arguments],
            cwd=tree,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        for arguments in (
            ["rev-parse", "HEAD"],
            ["status", "--porcelain", "--untracked-files=all"],
        )
    ]
    return (
        all(result.returncode == 0 for result in state)
        and state[0].stdout.strip() == revision
        and not state[1].stdout
    )


def forget(key: Key) -> None:
    held = HELD.pop(key, None)
    if held is not None:
        held[0].cleanup()


def forget_all() -> None:
    FAILED.clear()
    TOLD.clear()
    VERIFIED.clear()
    for key in list(HELD):
        forget(key)


def verified(revision: str, ask: Callable[[str], bool]) -> bool:
    """Whether upstream CI passed this revision: handed over by the run that started this one, outside CI, else asked one time while `references` is kept."""
    import os

    from project_files import is_ci_env, keep

    handed = "" if is_ci_env() else os.environ.get(VERIFIED_ENV, "")
    if revision in handed.split() or keep(
        "references", ("verified", revision), lambda: ask(revision)
    ):
        VERIFIED.add(revision)
        return True
    return False


def handover() -> dict[str, str]:
    """The environment of a child run, with the revisions this run knows upstream CI passed."""
    import os

    return {**os.environ, VERIFIED_ENV: " ".join(sorted(VERIFIED))}


def shared(
    repository: str,
    revision: str,
    previous: str,
    fetch: Callable[[Path, str, str], Trees],
) -> Trees:
    """The trees for these revisions, fetched once; a tree a caller changed is fetched again."""
    key = (repository, revision, previous)
    if key in FAILED:
        raise FAILED[key]
    held = HELD.get(key)
    if held is not None:
        if all(map(pristine, held[1], (revision, previous))):
            return held[1]
        forget(key)
    directory = tempfile.TemporaryDirectory(
        prefix="hard-eng-scaffold-check-", ignore_cleanup_errors=True
    )
    try:
        trees = fetch(Path(directory.name), revision, previous)
    except BaseException as error:
        directory.cleanup()
        if isinstance(error, Exception):
            FAILED[key] = error
        raise
    HELD[key] = (directory, trees)
    return trees


def tell_unproven(error: Exception) -> None:
    """Print once why an update could not be proven; a later check judges its files as ordinary changes."""
    reason = str(error).strip().rstrip(".") or type(error).__name__
    if reason not in TOLD:
        TOLD.add(reason)
        print(
            f"Hard Eng could not prove the update: {reason}. Its files are judged as ordinary changes; "
            "fix the cause and run the check again.",
            file=sys.stderr,
        )


atexit.register(forget_all)
