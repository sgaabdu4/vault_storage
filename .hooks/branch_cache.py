"""A passing run of the branch history checks, kept per state, so a repeat full check at the same state reads no history."""

import hashlib
import subprocess
from pathlib import Path

from plans import is_plan_path


def state_key(root: Path, point: str, plans: list[Path]) -> tuple[Path, str] | None:
    """The cache file for HEAD, the base tip and the plan contents; None when a file other than a plan has uncommitted changes or is untracked, since the checks also read those."""
    done = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--no-renames"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode or any(
        not is_plan_path(Path(line[3:])) for line in done.stdout.splitlines()
    ):
        return None
    found = subprocess.run(
        [
            "git",
            "rev-parse",
            "HEAD",
            point,
            "--path-format=absolute",
            "--git-common-dir",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = found.stdout.splitlines()
    if found.returncode or len(lines) != 3:
        return None
    digest = hashlib.sha256()
    for path in plans:
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    name = f"{lines[0]}-{lines[1]}-{digest.hexdigest()[:32]}"
    return Path(lines[2]) / "hard-eng" / "branch-checks" / name, name


def branch_blobs(root: Path, point: str) -> list[tuple[str, dict[str, list[str]]]]:
    """Each commit of the branch, oldest first, with the blob id of each file that it changed, before and after it; a missing file has an empty id."""
    log = ["log", "--reverse", "--raw", "--no-abbrev", "--no-renames", "-z"]
    log += ["--no-show-signature", "--format=%x01%H", f"{point}..HEAD"]
    done = subprocess.run(
        ["git", *log],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    )
    commits: list[tuple[str, dict[str, list[str]]]] = []
    for chunk in done.stdout.split("\x01")[1:]:
        sha, *parts = (part.lstrip("\n") for part in chunk.split("\0"))
        blobs = {
            name: [blob.strip("0") and blob for blob in facts.split()[2:4]]
            for facts, name in zip(parts[::2], parts[1::2], strict=False)
            if facts.startswith(":")
        }
        commits.append((sha, blobs))
    return commits


def passed(key: tuple[Path, str] | None) -> bool:
    return key is not None and key[0].is_file()


def scoped(root: Path, key: tuple[Path, str] | None) -> tuple[Path, str] | None:
    """The key of a pass that judged only the commits that this CI target's shipping-base ref lacked; None outside such a run or when no such pass is kept."""
    from ship_record import ci_target_branch, shipped_scope

    if (
        key is None
        or not ci_target_branch()
        or not any(key[0].parent.glob(key[1] + "-*"))
    ):
        return None
    scope = shipped_scope(root)
    return _scoped(key, "\0".join(scope)) if scope else None


def kept(root: Path, key: tuple[Path, str] | None) -> tuple[Path, str] | None:
    """The key to keep this run's pass under: a pass that used the filter is kept under its target and ref."""
    from project_files import KEPT

    scope = KEPT.get("references", {}).get(("filtered", str(root)))
    return _scoped(key, scope) if key is not None and isinstance(scope, str) else key


def _scoped(key: tuple[Path, str], scope: str) -> tuple[Path, str]:
    name = f"{key[1]}-{hashlib.sha256(scope.encode()).hexdigest()[:16]}"
    return key[0].with_name(name), name


def remember(key: tuple[Path, str] | None) -> None:
    """Keep only passing runs: a failure can turn into a pass with no new commit, such as a `look` record made later."""
    if key is None:
        return
    key[0].parent.mkdir(parents=True, exist_ok=True)
    key[0].write_text(key[1] + "\n")
