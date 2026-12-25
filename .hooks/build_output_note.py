"""The note of a failed build gate whose package held a build output folder before the run; the build tool reads that folder although git ignores it (#1537)."""

import os
import shlex
import time
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path, PurePosixPath

from gate_config import LANGUAGES, Gate, Group
from gate_times import STOPPED_AT_LIMIT
from process_group import STOPPED, rerun_note
from project_files import BUILD_OUTPUT_FOLDERS

DEV_FOLDERS = {".next": "dev"}
TYPEGEN_ONLY = {".next": frozenset({"types"})}
CONDITION = "If the error names no file that you changed"
AGES = ((86400, "day"), (3600, "hour"), (60, "minute"))
BuildNote = Callable[[str, Sequence[Group] | None], str]
Folder = tuple[str, float, bool]


def folders_before(directory: Path, language: str | None) -> list[Folder]:
    """Each build output folder that the package's manifest names and that holds more than `next typegen` writes, with its time and whether a development server folder is inside; one listing per name, and one `stat` only for a folder that holds earlier output."""
    found: list[Folder] = []
    if language is None:
        return found
    for name, manifests in BUILD_OUTPUT_FOLDERS.items():
        if not any(LANGUAGES.get(manifest) == language for manifest in manifests):
            continue
        try:
            entries = set(os.listdir(directory / name))
            if entries <= TYPEGEN_ONLY.get(name, frozenset()):
                continue
            changed = os.stat(directory / name).st_mtime
        except OSError:
            continue
        found.append((name, changed, DEV_FOLDERS.get(name) in entries))
    return found


def age(seconds: float) -> str:
    for size, unit in AGES:
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "less than a minute ago"


def note_maker(directory: Path, group: Group, gate: Gate) -> BuildNote:
    """Reads the folders now, before the build runs; the call it returns writes the note after a failure."""
    before = folders_before(directory, group.get("language"))
    return partial(build_output_note, before, (group, gate))


def build_output_note(
    before: list[Folder],
    owner: tuple[Group, Gate],
    key: str,
    groups: Sequence[Group] | None,
) -> str:
    """The steps to take by hand: stop a development server that uses the folder, remove the folder, run the gate again; none for a gate that was stopped."""
    group, gate = owner
    if not before or STOPPED.is_set() or key in STOPPED_AT_LIMIT:
        return ""
    package = PurePosixPath(group["path"])
    folders = [str(package / name) for name, _, _ in before]
    lines = [
        f"{CONDITION}, the build output in "
        + " and ".join(f"`{folder}`" for folder in folders)
        + " may have failed this build."
    ]
    now = time.time()
    for folder, (name, changed, served) in zip(folders, before, strict=True):
        lines.append(
            f"`{folder}` was there before this run and last changed {age(now - changed)}."
        )
        if served:
            lines.append(
                f"A development server used this folder (`{folder}/{DEV_FOLDERS[name]}`"
                " exists). Stop that server first."
            )
    rerun = rerun_note(group, gate, groups=groups).removeprefix("\nRerun: ")
    lines += [
        "Remove the folder by hand, then run the gate again:",
        "  rm -rf " + " ".join(shlex.quote(folder) for folder in folders),
        f"  {rerun}",
    ]
    return "\n".join(lines)
