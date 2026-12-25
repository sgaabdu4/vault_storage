"""The base of a session's check when the branch no longer holds the commit that the session stored."""

import os
import subprocess
from pathlib import Path


def _output(root: Path, *words: str) -> bytes:
    return subprocess.check_output(["git", *words], cwd=root)


def _changed(root: Path, *revisions: str) -> set[bytes]:
    listing = ["diff", "--name-only", "--no-renames", "-z", *revisions, "--"]
    return set(_output(root, *listing).split(b"\0")) - {b""}


def _renamed(root: Path, stored: str) -> list[tuple[bytes, bytes]]:
    kind = ["-M", "--no-rename-empty", "--diff-filter=R", "--name-status"]
    fields = _output(root, "diff", *kind, "-z", stored, "--").split(b"\0")
    return list(zip(fields[1::3], fields[2::3], strict=False))


def check_base(root: Path, stored: str, point: str, untracked: list[str]) -> str:
    """The newest pushed commit of the branch, when the branch and the stored commit part there and the checkout holds nothing that the stored side made after it: a compare with the stored commit would count the reverse of that work. In each other case the stored commit, so that old work never counts as new."""
    parts = _output(root, "merge-base", "--all", stored, "HEAD").decode().split()
    if parts != [point]:
        return stored
    made = _changed(root, point, stored)
    if made & (_changed(root, point) | set(map(os.fsencode, untracked))):
        return stored
    moved = _renamed(root, stored)
    return stored if any(a in made and b not in made for a, b in moved) else point
