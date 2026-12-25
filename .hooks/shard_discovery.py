"""Stdlib pytest config and test-file discovery for CI shards."""

import os
import shlex
from collections.abc import Sequence
from fnmatch import fnmatchcase
from glob import has_magic
from pathlib import Path

from coverage_sources import file_sections
from gate_config import Group
from project_files import PYTEST_FILES

OVERRIDE_OPTIONS = ("-o", "--override-ini")
SKIP_TEST_DIRS = frozenset(
    {".git", ".venv", "venv", "node_modules", "__pycache__", "build", "dist"}
)
COLLECTION_FLAGS = frozenset(
    {
        "--doctest-modules",
        "--doctest-glob",
        "--pyargs",
        "--rootdir",
        "--confcutdir",
        "--noconftest",
    }
)
COLLECTION_INI = frozenset(
    {
        "testpaths",
        "python_files",
        "norecursedirs",
        "python_classes",
        "python_functions",
        "doctest_modules",
    }
)
CONFTEST_COLLECT_HOOKS = (
    "collect_ignore",
    "pytest_ignore_collect",
    "pytest_collect_file",
    "pytest_collect_directory",
    "pytest_pycollect_makemodule",
    "pytest_plugins",
)


def runner_arguments(command: list[str]) -> list[str]:
    return command[len(command) - command[::-1].index("pytest") :]


def override_given(arguments: list[str], index: int) -> tuple[str, str] | None:
    """The option and the setting that a -o or --override-ini item gives, in each written form."""
    argument = arguments[index]
    if argument.startswith("--override-ini="):
        return "--override-ini", argument.partition("=")[2]
    if argument.startswith("-o") and not argument.startswith("--") and argument != "-o":
        return "-o", argument[2:]
    if argument in OVERRIDE_OPTIONS:
        return argument, "".join(arguments[index + 1 : index + 2])
    return None


def _pytest_table(path: Path) -> dict[str, object] | None:
    section = file_sections(path)
    if path.suffix == ".toml":
        table = section("tool.pytest") or {}
        legacy = table.get("ini_options")
        native = {key: table[key] for key in table if key != "ini_options"}
        return (
            native
            or (legacy if isinstance(legacy, dict) else None)
            or (None if path.name == "pyproject.toml" else section("pytest"))
        )
    if path.name == "setup.cfg":
        return section("tool:pytest")
    found = section("pytest")
    return section("tool:pytest") if found is None and path.suffix == ".cfg" else found


def _string_list(value: object, default: list[str]) -> list[str]:
    if isinstance(value, list):
        items = [str(item) for item in value if str(item).strip()]
        return items or default
    if isinstance(value, str) and value.strip():
        return value.split()
    return default


def _addopts_from_table(table: dict[str, object]) -> list[str]:
    value = table.get("addopts", [])
    return (
        [str(item) for item in value]
        if isinstance(value, list)
        else shlex.split(str(value))
    )


def pytest_config(directory: Path) -> tuple[Path, str, dict[str, object]]:
    folder = directory.resolve()
    for base in (folder, *folder.parents):
        for name in PYTEST_FILES:
            candidate = base / name
            if not candidate.is_file():
                continue
            found = _pytest_table(candidate)
            if found is None and not name.endswith(("pytest.toml", "pytest.ini")):
                continue
            return base, os.path.relpath(candidate, folder), found or {}
    return folder, "", {}


def pytest_config_for_paths(
    directory: Path, paths: Sequence[Path]
) -> tuple[Path, str, dict[str, object]]:
    """Pytest config resolved from the common ancestor of existing collection `paths`, or `directory`."""
    dirs = [
        (p if p.is_dir() else p.parent).resolve()
        for p in paths
        if p.exists() or p.parent.exists()
    ]
    start = directory
    if dirs:
        try:
            start = Path(os.path.commonpath(dirs))
        except ValueError:
            start = directory
    return pytest_config(start)


def pytest_addopts(directory: Path) -> tuple[str, list[str]]:
    """The settings file that pytest reads for a run in this folder, by pytest's own search, with its addopts arguments."""
    _, name, table = pytest_config(directory)
    if not name:
        return "", []
    return name, _addopts_from_table(table)


def _testpath_starts(base: Path, entry: str) -> list[Path]:
    raw = (
        sorted(base.glob(entry))
        if has_magic(entry) and not Path(entry).is_absolute()
        else [base / entry]
    )
    return [
        resolved
        for path in raw
        if (resolved := path.resolve()).exists() and resolved.is_relative_to(base)
    ]


def _pruned_dir(
    dirname: str,
    child_dir: Path,
    children: list[Path],
    *,
    skip_fixtures: bool,
) -> bool:
    return (
        dirname in SKIP_TEST_DIRS
        or (skip_fixtures and dirname == "fixtures")
        or dirname.startswith(".")
        or dirname.endswith(".egg")
        or any(child_dir.is_relative_to(child) for child in children)
    )


def _record_ancestors(base: Path, folder: Path, conftests: set[Path]) -> None:
    current = folder
    while current.is_relative_to(base):
        candidate = current / "conftest.py"
        if candidate.is_file():
            conftests.add(candidate)
        if current == base:
            break
        current = current.parent


def _scan_file(
    base: Path,
    start: Path,
    patterns: list[str],
    *,
    skip_fixtures: bool,
    sizes: dict[str, int],
) -> bool:
    if start.suffix != ".py" or start.name in {"conftest.py", "__init__.py"}:
        return False
    rel = start.relative_to(base)
    if "fixtures" in rel.parts[:-1]:
        return not skip_fixtures
    sizes[rel.as_posix()] = start.stat().st_size
    return not any(fnmatchcase(start.name, pattern) for pattern in patterns)


def _scan_start(
    base: Path,
    start: Path,
    patterns: list[str],
    children: list[Path],
    *,
    skip_fixtures: bool,
    sizes: dict[str, int],
    conftests: set[Path] | None,
) -> bool:
    if any(start.is_relative_to(child) for child in children):
        return False
    if conftests is not None:
        _record_ancestors(base, start.parent if start.is_file() else start, conftests)
    if start.is_file():
        return _scan_file(
            base, start, patterns, skip_fixtures=skip_fixtures, sizes=sizes
        )
    ambiguous = False
    for root_str, dirnames, filenames in os.walk(start):
        current = Path(root_str)
        dirnames[:] = [
            dirname
            for dirname in sorted(dirnames)
            if not _pruned_dir(
                dirname, current / dirname, children, skip_fixtures=skip_fixtures
            )
        ]
        if conftests is not None and "conftest.py" in filenames:
            conftests.add(current / "conftest.py")
        in_fixtures = "fixtures" in current.relative_to(base).parts
        for filename in sorted(filenames):
            if not filename.endswith(".py") or not any(
                fnmatchcase(filename, pattern) for pattern in patterns
            ):
                continue
            if in_fixtures:
                ambiguous = True
                continue
            path = current / filename
            if path.is_file():
                sizes[path.relative_to(base).as_posix()] = path.stat().st_size
    return ambiguous


def _scan_testpaths(
    base: Path,
    table: dict[str, object],
    patterns: list[str],
    children: list[Path],
    *,
    skip_fixtures: bool,
    conftests: set[Path] | None = None,
) -> tuple[dict[str, int], bool]:
    testpaths = _string_list(table.get("testpaths"), ["."])
    sizes: dict[str, int] = {}
    ambiguous = False
    for entry in testpaths:
        for start in _testpath_starts(base, entry):
            if _scan_start(
                base,
                start,
                patterns,
                children,
                skip_fixtures=skip_fixtures,
                sizes=sizes,
                conftests=conftests,
            ):
                ambiguous = True
    return sizes, ambiguous


def discover_files(
    root: Path, group: Group, every: list[Group] | None = None
) -> tuple[Path, dict[str, int], bool]:
    directory = (root / group["path"]).resolve()
    base, _, table = pytest_config(directory)
    patterns = _string_list(table.get("python_files"), ["test_*.py", "*_test.py"])
    children = [
        (root / child["path"]).resolve()
        for child in (every or [])
        if (root / child["path"]).resolve() != directory
        and (root / child["path"]).resolve().is_relative_to(directory)
    ]
    sizes, ambiguous = _scan_testpaths(
        base, table, patterns, children, skip_fixtures=True
    )
    return base, sizes, ambiguous


def _loads_plugin(arguments: list[str], index: int) -> bool:
    arg = arguments[index]
    if arg == "-p":
        value = arguments[index + 1] if index + 1 < len(arguments) else ""
        return not value.startswith("no:")
    if arg.startswith("-p") and not arg.startswith("--"):
        return not arg[2:].startswith("no:")
    return False


def _collection_ignores(directory: Path, arguments: list[str]) -> list[Path] | None:
    """Resolved `--ignore=` paths from pytest args, or None when an option alters collection."""
    ignores: list[Path] = []
    for index, arg in enumerate(arguments):
        if arg.startswith("--ignore="):
            ignores.append((directory / arg.partition("=")[2]).resolve())
        elif (
            arg.partition("=")[0] in COLLECTION_FLAGS
            or _loads_plugin(arguments, index)
            or (
                (ov := override_given(arguments, index)) is not None
                and ov[1].partition("=")[0] in COLLECTION_INI
            )
        ):
            return None
    return ignores


def _has_conftest_hook(conftests: set[Path]) -> bool:
    return any(
        any(hook in text for hook in CONFTEST_COLLECT_HOOKS)
        for path in conftests
        if (text := path.read_text(errors="replace"))
    )


def reporting_bases(directory: Path, names: list[str]) -> list[Path]:
    """The folders that pytest can report these files from, nearest first: the package folder or one above it."""
    return [
        base
        for base in (directory, *directory.parents)
        if all((base / name).is_file() for name in names)
    ]


def discovered_files(
    root: Path, group: Group, command: list[str]
) -> tuple[Path, dict[str, int]] | None:
    """Stdlib test discovery matching `collected()`, or None when pytest collection is needed."""
    directory = (root / group["path"]).resolve()
    base, _, table = pytest_config(directory)
    if base != directory or table.keys() & (
        COLLECTION_INI - {"testpaths", "python_files"}
    ):
        return None
    patterns = _string_list(table.get("python_files"), ["test_*.py", "*_test.py"])
    if any("/" in pattern or "\\" in pattern for pattern in patterns):
        return None
    ignores = _collection_ignores(
        directory, [*_addopts_from_table(table), *runner_arguments(command)]
    )
    if ignores is None:
        return None
    conftests: set[Path] = set()
    sizes, ambiguous = _scan_testpaths(
        base, table, patterns, ignores, skip_fixtures=False, conftests=conftests
    )
    if ambiguous or not sizes or _has_conftest_hook(conftests):
        return None
    if ignores:
        sizes = {
            name: size
            for name, size in sizes.items()
            if not any((base / name).resolve().is_relative_to(ign) for ign in ignores)
        }
    if not sizes:
        return None
    return root / group["path"], sizes
