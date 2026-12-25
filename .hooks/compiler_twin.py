"""A project compiler check that repeats the strict check reports the strict result when both compilers are byte-identical."""

import os
import threading
from collections.abc import Callable
from pathlib import Path

from gate_config import Gate, Group

Check = tuple[Group, Gate]
MAX_COMPILER_BYTES = 256 * 1024**2
IDENTITIES: dict[Path, str | None] = {}
LOCK = threading.Lock()
PROJECT_COMPILERS = (["./node_modules/.bin/tsc"], ["node_modules/.bin/tsc"])


def typescript_twin(strict: Gate, copy: Gate) -> bool:
    """A project compiler check that repeats the strict check: the same flags, run by the package's own `tsc`."""
    return (
        strict.get("role") == "types"
        and copy.get("role") == "project-types"
        and strict["command"][:1] == ["tsc"]
        and copy["command"][:1] in PROJECT_COMPILERS
        and strict["command"][1:] == copy["command"][1:]
    )


def twin_of(ordered: list[Check], index: int) -> int | None:
    """The index of the earlier strict check that the project compiler check at `index` repeats."""
    group, gate = ordered[index]
    for earlier in range(index):
        if ordered[earlier][0] is group and typescript_twin(ordered[earlier][1], gate):
            return earlier
    return None


def package_folder(entry: Path) -> Path | None:
    """The `node_modules/typescript` folder that a compiler entry file belongs to."""
    for folder in entry.parents:
        if folder.name == "typescript" and folder.parent.name == "node_modules":
            return folder
    return None


def compiler_folders(entry: Path) -> list[Path] | None:
    """Every folder that holds the compiler's files: the `typescript` package and the `@typescript` packages beside it, such as the native compiler of version 7."""
    try:
        package = package_folder(entry.resolve(strict=True))
        if package is None:
            return None
        scoped = package.parent / "@typescript"
        beside = sorted(scoped.iterdir()) if scoped.is_dir() else []
        return [package, *(folder.resolve(strict=True) for folder in beside)]
    except OSError:
        return None


def identity(entry: Path) -> str | None:
    """A hash over the path and bytes of each file of the compiler; None when anything cannot be read."""
    folders = compiler_folders(entry)
    if folders is None:
        return None
    import hashlib

    key = folders[0]
    with LOCK:
        if key in IDENTITIES:
            return IDENTITIES[key]
    digest, total = hashlib.sha256(), 0
    try:
        for folder in folders:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    total += path.stat().st_size
                    if total > MAX_COMPILER_BYTES:
                        return None
                    digest.update(str(path.relative_to(folder.parent)).encode())
                    with path.open("rb") as handle:
                        digest.update(hashlib.file_digest(handle, "sha256").digest())
    except OSError:
        return None
    result = digest.hexdigest()
    with LOCK:
        IDENTITIES[key] = result
    return result


def has_debt(root: Path, group: Group, strict: Gate, copy: Gate) -> bool:
    """True when `hard-eng.debt.json` holds an entry for either gate, or cannot be trusted."""
    from debt import DEBT_FILE, load

    debt_path = root / DEBT_FILE
    if debt_path.is_symlink():
        return True
    if not debt_path.is_file():
        return False
    try:
        recorded = load(root)
    except (OSError, ValueError):
        return True
    return any(f"{group['path']}/{gate['name']}" in recorded for gate in (strict, copy))


def same_compiler(root: Path, group: Group, strict: Gate, copy: Gate) -> bool:
    """True when neither gate has recorded debt, the strict check runs its command as it stands and both compilers are byte-identical, so the two runs give the same result; any doubt says no."""
    if has_debt(root, group, strict, copy):
        return False
    from untrusted_input import typescript_projects

    directory = root / group["path"]
    try:
        alone = all(
            typescript_projects(root, gate["command"], directory) == [[]]
            for gate in (strict, copy)
        )
    except (OSError, ValueError):
        return False
    import shutil

    managed = shutil.which(strict["command"][0])
    project = directory / copy["command"][0]
    if not alone or managed is None or not os.access(project, os.X_OK):
        return False
    first = identity(Path(managed))
    return first is not None and first == identity(project)


def reusing(
    run: Callable[[Group, Gate], bool],
    strict: Gate,
    failed: bool,
    same: Callable[[Group, Gate, Gate], bool],
    on_failed: Callable[[Group, Gate], None] | None = None,
) -> Callable[[Group, Gate], bool]:
    """Report the result of the finished strict check as the result of its twin when `same` says so; else run the twin."""

    def reuse(group: Group, gate: Gate) -> bool:
        if not same(group, strict, gate):
            return run(group, gate)
        print(f"CHECK {group['path']}/{gate['name']}", flush=True)
        print(
            f"{'FAIL' if failed else 'PASS'} {gate['name']} (same compiler and flags as "
            f"{strict['name']}; elapsed 0.000s) @ {group['path']}",
            flush=True,
        )
        if failed and on_failed is not None:
            on_failed(group, gate)
        return failed

    return reuse
