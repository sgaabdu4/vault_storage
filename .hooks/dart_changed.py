"""The changed Dart files that a quick check analyses first."""

import posixpath
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from gate_config import Gate, Group

DART_ANALYSIS = (
    ["dart", "analyze", "--fatal-infos"],
    ["dart", "analyze", "--fatal-infos", "."],
)
ANALYSIS_SETTINGS = (".yaml", ".lock", ".arb")
PART_OF_FILE = re.compile(r"""(?m)^part\s+of\s+(?:'([^'\n]*)'|"([^"\n]*)")\s*;""")
PART_OF_NAME = re.compile(r"(?m)^part\s+of\s+[\w.]+\s*;")


def changed_dart(
    root: Path, groups: list[Group], changed: set[str] | None
) -> dict[str, list[str]]:
    """The changed Dart files that a quick check analyses first, for each Dart analysis gate; a gate with no entry analyses its package."""
    if changed is None or any(name.endswith(ANALYSIS_SETTINGS) for name in changed):
        return {}
    gates = [
        (group, gate)
        for group in groups
        for gate in group["checks"]
        if gate["command"] in DART_ANALYSIS
    ]
    # Git names a changed submodule or nested repository by its folder, not by its files.
    if not gates or any(
        not (root / name).is_file()
        if name.endswith(".dart")
        else (root / name).is_dir()
        for name in changed
    ):
        return {}
    files = sorted(PurePosixPath(name) for name in changed if name.endswith(".dart"))
    listed: dict[str, list[PurePosixPath] | None] = {}
    found: dict[str, list[str]] = {}
    for group, gate in gates:
        path = group["path"]
        if not all(file.is_relative_to(path) for file in files):
            continue
        if path not in listed:
            listed[path] = with_libraries(root, path, files)
        if (known := listed[path]) is not None:
            found[f"{path}/{gate['name']}"] = [
                str(file.relative_to(path)) for file in known
            ]
    return found


def with_libraries(
    root: Path, path: str, files: list[PurePosixPath]
) -> list[PurePosixPath] | None:
    """The changed files and the library of each changed part file; None when a library cannot be named."""
    found = set(files)
    for file in files:
        try:
            text = (root / file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        if PART_OF_NAME.search(text):
            return None
        if (part := PART_OF_FILE.search(text)) is None:
            continue
        name = part.group(1) or part.group(2)
        if ":" in name:
            return None
        library = PurePosixPath(posixpath.normpath(posixpath.join(file.parent, name)))
        if (
            library.parts[:1] == ("..",)
            or not library.is_relative_to(path)
            or not (root / library).is_file()
        ):
            return None
        found.add(library)
    return sorted(found)


def changed_pass(
    gate: Gate,
    files: list[str],
    path: str,
    passes_alone: Callable[[Gate], bool],
    limit: float,
) -> bool:
    """A quick check passes the Dart analysis on its changed files alone; a finding there leaves the verdict, and each record, to the package run."""
    if gate["command"] not in DART_ANALYSIS:
        return False
    started = time.monotonic()
    first: Gate = {**gate, "command": [*DART_ANALYSIS[0], *files]}
    try:
        passed = not files or passes_alone(first)
    except (ImportError, OSError, TypeError, ValueError, subprocess.SubprocessError):
        passed = False
    if not passed:
        print(
            f"Dart analysis of the changed files @ {path} did not pass; "
            "the package analysis decides.",
            flush=True,
        )
        return False
    timing = (
        f"; elapsed {time.monotonic() - started:.3f}s; limit {limit:g}s per gate"
        if files
        else ""
    )
    print(
        f"PASS {gate['name']} (changed Dart files only: {len(files)}{timing}) @ "
        f"{path}; the full check analyses the package.",
        flush=True,
    )
    return True
