"""Whether a change only moves dependency versions or pins: each changed file is a lock file, a known manifest whose only changes are version values, a skill submodule pointer, or an MCP file whose only change is the pinned Marionette version."""

import json
import re
import subprocess
import tomllib
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from project_files import (
    DEPENDENCY_LOCKS,
    FORCED,
    MCP_FILES,
    READ_LOCKS,
    REQUIREMENTS,
    SKILL_SUBMODULES,
    TABLE,
    VERSION_MANIFESTS,
    VERSION_READ_FILES,
    _is_dependency_file,
    _pin_file,
)

REQUIREMENT = re.compile(
    r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?([^;@]*)(.*)", re.DOTALL
)
MASK = "<version>"
VERSION = re.compile(r"\*|any|[\s^~<>=|,v]*\d[\w.+\-\s^~<>=|,*]*")
Steps = tuple[str, ...]


def load_yaml(text: str) -> object:
    import yaml

    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as error:
        raise ValueError(str(error)) from error


PARSERS: dict[str, Callable[[str], object]] = {
    ".json": json.loads,
    ".yaml": load_yaml,
    ".toml": tomllib.loads,
}


def version(value: object) -> object:
    """A version range is masked; an alias, path, URL or git source stays, so swapping one is not a bump."""
    if isinstance(value, int | float):
        return MASK
    if isinstance(value, str) and VERSION.fullmatch(value.strip()):
        return MASK
    return value


def entry(value: object) -> object:
    """A dependency's version, whether given alone or as the `version` key of its table."""
    if isinstance(value, dict) and "version" in value:
        return {**value, "version": version(value["version"])}
    return version(value)


def forced(value: object) -> object:
    """A forced version, plain or nested under a package, is masked leaf by leaf; keys and object shapes stay."""
    if isinstance(value, dict):
        return {name: forced(item) for name, item in value.items()}
    return version(value)


def requirement(value: object) -> object:
    """A requirement line keeps its name, extras and markers; its version range is masked."""
    found = REQUIREMENT.fullmatch(value) if isinstance(value, str) else None
    if found is None:
        return value
    return f"{found[1].lower()}{found[2] or ''} {MASK} {found[4].strip()}"


def masked(node: object, steps: Steps, kind: str) -> object:
    if not steps:
        if kind == TABLE and isinstance(node, dict):
            return {name: entry(value) for name, value in node.items()}
        if kind == FORCED:
            return forced(node)
        if kind == REQUIREMENTS and isinstance(node, list):
            return [requirement(item) for item in node]
        return node
    if not isinstance(node, dict):
        return node
    keys = list(node) if steps[0] == "*" else [steps[0]] if steps[0] in node else []
    return {**node, **{key: masked(node[key], steps[1:], kind) for key in keys}}


def shape(name: str, text: str) -> object:
    """The manifest with every dependency version masked."""
    document = PARSERS[PurePosixPath(name).suffix](text)
    for steps, kind in VERSION_MANIFESTS[name]:
        document = masked(document, steps, kind)
    return document


def base_blob(root: Path, base: str, name: str) -> bytes | None:
    blob = f"{base}:{name}"
    shown = subprocess.run(
        ["git", "cat-file", "blob", blob],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return shown.stdout if shown.returncode == 0 else None


def git_mode(root: Path, *arguments: str) -> str:
    listed = subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=False
    )
    return listed.stdout.partition(" ")[0]


def pointer_moved(root: Path, base: str, name: str) -> bool:
    """A skill submodule that was a pointer before and still is one; only the commit it points at moved."""
    from source_pins import GITLINK

    before = git_mode(root, "ls-tree", base, "--", name)
    return before == GITLINK == git_mode(root, "ls-files", "-s", "--", name)


def changed_only_versions(
    root: Path, base: str, name: str, *, planned: bool = False
) -> bool:
    """The file was there before and still is; it changed nothing but versions or the Marionette pin. `planned`, for the debt rule alone, also reads a requirements text file and a Deno manifest."""
    path, file = root / name, PurePosixPath(name).name
    pinned = name in MCP_FILES
    if not pinned and not _is_dependency_file(PurePosixPath(name)):
        return False
    if file in DEPENDENCY_LOCKS and file not in READ_LOCKS:
        return False
    old = base_blob(root, base, name)
    if old is None or not path.is_file():
        return False
    try:
        before, after = old.decode(), path.read_text()
        if pinned:
            from dependency_bump import MARIONETTE

            return MARIONETTE.sub(MASK, before) == MARIONETTE.sub(MASK, after)
        if file in DEPENDENCY_LOCKS:
            from lock_lines import lock_versions_only

            return lock_versions_only(file, before, after)
        if planned and file not in VERSION_MANIFESTS:
            from dependency_text import text_versions_only

            return text_versions_only(file, before, after)
        return file in VERSION_MANIFESTS and shape(file, before) == shape(file, after)
    except (TypeError, ValueError):
        return False


def pins_only(root: Path, base: str, name: str) -> bool:
    """In Hard Eng's own repository, the pin table or a workflow changed only the tool pins that the bump job moves."""
    from gate_config import SOURCE_FILE
    from tool_pins import masked_pins

    old, path = base_blob(root, base, name), root / name
    if (root / SOURCE_FILE).exists() or old is None or not path.is_file():
        return False
    return masked_pins(old.decode()) == masked_pins(path.read_text())


def versions_only(
    root: Path, base: str, changed: set[str], *, planned: bool = False
) -> bool:
    """Each changed file is a skill submodule pointer that moved, a pin file that moved only tool pins, or a file that changed only versions; a lock file changes only versions and the URLs and hashes of packages whose version moved."""
    return all(
        pointer_moved(root, base, name)
        if name.startswith(SKILL_SUBMODULES)
        else pins_only(root, base, name)
        if _pin_file(name)
        else changed_only_versions(root, base, name, planned=planned)
        for name in sorted(changed)
    )


def is_lock(name: str) -> bool:
    """A lock file of the owner's list, where a dependency file counts."""
    path = PurePosixPath(name)
    return path.name in DEPENDENCY_LOCKS and _is_dependency_file(path)


def planned_update_note(names: set[str]) -> str:
    """The step that keeps the debt exemption, said only for a change of lock files and of manifests that the content rule reads."""
    if {is_lock(name) for name in names} != {True, False} or not all(
        PurePosixPath(name).name in VERSION_READ_FILES | DEPENDENCY_LOCKS
        for name in names
    ):
        return ""
    return ". A pull request with only a plan, version updates and lock files owes no debt fixes"


def plans_of_change(root: Path, base: str, changed: set[str], plans: set[str]) -> bool:
    """Each changed plan file is one that the plan check takes for this change, with a status, and that the base does not hold."""
    if not plans:
        return True
    from change_size import judged_plans
    from plans import held_text, plan_status

    _, _, applicable = judged_plans(root, base, changed)
    judged = {
        str(path.relative_to(root))
        for path in applicable
        if path.is_file() and plan_status(path.read_text())
    }
    return plans <= judged and all(
        held_text(root, base, name) is None for name in plans
    )


def update_versions_only(
    root: Path, base: str, bumped: set[str], plans: set[str], changed: set[str]
) -> bool:
    """The debt rule's answer: where a manifest, pin file or pointer moved, only those are judged, so a lock file may hold anything. An MCP file or lock files alone get the plan rule's answer."""
    moved = {name for name in bumped if not is_lock(name)}
    if moved and moved.isdisjoint(MCP_FILES):
        return versions_only(root, base, moved, planned=True) and plans_of_change(
            root, base, changed, plans
        )
    return not plans and versions_only(root, base, bumped)
