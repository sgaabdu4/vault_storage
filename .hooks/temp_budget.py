"""HE-TEST-SETUP-ONCE: the pytest tests gate keeps its temporary folders in one folder it owns and measures it once, and task cleanup removes old test folders that no run holds."""

import getpass
import os
import shlex
import shutil
import signal
import stat
import tempfile
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from gate_config import Gate

MIB = 1024**2
BUDGET_MB = 2048
FOLDER = "pytest-temp"
SHOWN = 5
CAP_ROLES = frozenset({"tests", "tests-behind-utc"})
AUTOMATIC = ("auto", "logical")
OWN_LAUNCHERS = (
    ("uv", "run", "--no-sync"),
    ("poetry", "run", "uv", "run", "--active", "--no-sync"),
)
OWN_PACKAGES = frozenset({"pytest", "pytest-cov", "pytest-xdist"})
KILLED = frozenset({-signal.SIGKILL, 128 + signal.SIGKILL})
MOUNTS = Path("/proc/self/mounts")
MEMORY_SYSTEMS = frozenset({"tmpfs", "ramfs", "devtmpfs"})


def budget_bytes(gate: "Gate") -> int:
    return gate.get("temp_budget_mb", BUDGET_MB) * MIB


def validate_budget(gate: "Gate") -> None:
    value = gate.get("temp_budget_mb", BUDGET_MB)
    if "temp_budget_mb" in gate and not (
        gate.get("role") == "tests" and type(value) is int and 1 <= value <= BUDGET_MB
    ):
        raise ValueError(
            f"{gate['name']}: temp_budget_mb must be 1 to {BUDGET_MB} on a tests gate"
        )


def memory_backed(folder: Path) -> bool:
    """The mount that holds `folder` keeps its files in memory; False where no mount table can be read."""
    try:
        rows = [line.split() for line in MOUNTS.read_text().splitlines()]
    except OSError:
        return False
    place = folder.resolve()
    system, depth = "", 0
    for _, point, kind, *_ in rows:
        mount = Path(point.replace("\\040", " "))
        # A later mount on the same point hides the earlier one.
        if place.is_relative_to(mount) and len(mount.parts) >= depth:
            system, depth = kind, len(mount.parts)
    return system in MEMORY_SYSTEMS


def gate_parent(
    role: object, command: list[str], environment: dict[str, str]
) -> Path | None:
    """The disk folder for the folder of a pytest tests gate, when the temporary folder is memory-backed and the project names no temporary folder of its own; None keeps the default."""
    from project_files import DISK_TEMPORARY

    if (
        role != "tests"
        or "pytest" not in command
        or any(environment.get(name) for name in ("TMPDIR", "TEMP", "TMP"))
        or not memory_backed(Path(tempfile.gettempdir()))
        or memory_backed(DISK_TEMPORARY)
        or not os.access(DISK_TEMPORARY, os.W_OK)
    ):
        return None
    return DISK_TEMPORARY


def owned_command(command: list[str], temporary: Path) -> tuple[list[str], Path | None]:
    """A pytest command gets the gate's folder as its base; a command that names its own base keeps it, unmeasured."""
    if "pytest" not in command or any(
        word == "--basetemp" or word.startswith("--basetemp=") for word in command
    ):
        return command, None
    folder = temporary / FOLDER
    return [*command, f"--basetemp={folder}"], folder


def worker_count(arguments: list[str]) -> str | None:
    """The last pytest-xdist count of `arguments`, in each spelling that pytest takes; None when they hold none."""
    count = None
    for index, word in enumerate(arguments):
        if word in ("-n", "--numprocesses"):
            count = "".join(arguments[index + 1 : index + 2])
        elif word.startswith(("-n", "--numprocesses=")):
            count = word.removeprefix("--numprocesses=").removeprefix("-n")
            count = count.removeprefix("=")
    return count


def own_launcher(words: list[str]) -> bool:
    """The words before `pytest` are none, or a launcher that Hard Eng's setup writes with only its own pytest packages added."""
    if not words:
        return True
    for launcher in OWN_LAUNCHERS:
        if tuple(words[: len(launcher)]) == launcher:
            added = words[len(launcher) :]
            pairs = list(zip(added[::2], added[1::2], strict=False))
            return len(added) == 2 * len(pairs) and all(
                flag in ("--with", "--upgrade-package") and package in OWN_PACKAGES
                for flag, package in pairs
            )
    return False


def path_words(words: list[str], directory: Path) -> set[int] | None:
    """The indexes of the words that name a test path; None when another word names an argument file, which can hold any option, or a path that the reader does not take. Pytest looks for its settings file only beside paths that exist, so each other word, such as the value of `--log-level`, changes nothing."""
    from zone_rerun import pytest_word_indexes

    # A word too long for a file name is no path; a lookup of it is an error before Python 3.14.
    known = [
        word
        if max(len(part.encode()) for part in word.split("::")[0].split("/")) < 256
        else "-"
        for word in words
    ]
    found, others = pytest_word_indexes(known, directory)
    unread = any(
        words[index].startswith("@")
        or (directory / words[index].split("::")[0]).exists()
        for index in others
    )
    return None if unread else found


def settings_options(words: list[str], directory: Path) -> list[str] | None:
    """The addopts of the settings file that a pytest run with these words reads; None when Hard Eng cannot tell which file that is."""
    from shard_discovery import (
        _addopts_from_table,
        override_given,
        pytest_addopts,
        pytest_config_for_paths,
    )
    from zone_rerun import _moves_pytest_config

    found = path_words(words, directory)
    if (
        found is None
        or _moves_pytest_config(words)
        or any(override_given(words, index) for index in range(len(words)))
    ):
        return None

    def options_beside(indexes: set[int]) -> list[str] | None:
        if not indexes:
            return pytest_addopts(directory)[1]
        paths = [directory / words[index].split("::")[0] for index in sorted(indexes)]
        _, name, table = pytest_config_for_paths(directory, paths)
        if not name and len(paths) > 1:
            # pytest then takes the first settings file that each named path finds.
            return None
        return _addopts_from_table(table)

    # A path behind an option can be the value of that option, as in `-k tests`.
    values = {index for index in found if index and words[index - 1].startswith("-")}
    options = options_beside(found)
    same = not values or options == options_beside(found - values)
    return options if same else None


def read_in_full(
    command: list[str], environment: dict[str, str], directory: Path
) -> bool:
    """The worker count of this pytest run is automatic, and Hard Eng reads every place where the run can take a worker limit: its own launcher, no settings move or override, and no limit in its words, its environment or its settings file. A count in the words takes no added options, so `PYTEST_ADDOPTS` then stops the read."""
    from shard_discovery import runner_arguments

    arguments = runner_arguments(command)
    launcher = command[: len(command) - len(arguments) - 1]
    added = environment.get("PYTEST_ADDOPTS", "")
    counted = worker_count(arguments) is not None
    if (
        not own_launcher(launcher)
        or "PYTEST_XDIST_AUTO_NUM_WORKERS" in environment
        or (counted and added)
    ):
        return False
    try:
        words = [*shlex.split(added), *arguments]
        if worker_count(words) not in (None, *AUTOMATIC) or limited(words):
            return False
        if not counted and count_in_short_options(words):
            return False
        settings = settings_options(words, directory)
        if settings is None or limited(settings):
            return False
        if counted:
            return True
        return (
            worker_count([*settings, *words]) in AUTOMATIC
            and not count_in_short_options(settings)
            and path_words(settings, directory) is not None
        )
    except (OSError, ValueError):
        return False


def count_in_short_options(words: list[str]) -> bool:
    """Whether a word can join the count to other short options, as `-vn4` does; `worker_count` does not read those. An `n` behind an option that takes a value, as in `-rn`, is part of that value."""
    joined = [word[1:].partition("n") for word in words if word[:1] == "-" != word[1:2]]
    return any(
        before and found and not set(before) & set("ckmoprW")
        for before, found, _ in joined
    )


def limited(words: list[str]) -> bool:
    return any(word.startswith("--maxprocesses") for word in words)


def capped_command(
    role: object, command: list[str], environment: dict[str, str], directory: Path
) -> list[str]:
    """A tests gate's pytest run with an automatic worker count, on a machine whose memory books fewer workers than its CPUs, gets that cap when Hard Eng reads the run in full; the cap waits on `process_group.TRACKING` for the signal note."""
    import process_group

    process_group.TRACKING.cap = None
    count = worker_count(command)
    if (
        role not in CAP_ROLES
        or "pytest" not in command
        or count not in (None, *AUTOMATIC)
    ):
        return command
    run = (command, environment, directory)
    if count is None and not read_in_full(*run):
        return command
    from gate_memory import worker_cap
    from gate_schedule import available_memory_bytes

    memory = available_memory_bytes()
    cpus = os.cpu_count()
    if memory is None or cpus is None:
        return command
    cap = worker_cap(memory)
    if cap >= cpus or (count is not None and not read_in_full(*run)):
        return command
    from shard_discovery import runner_arguments

    arguments = runner_arguments(command)
    process_group.TRACKING.cap = cap
    return [*command[: -len(arguments) or None], f"--maxprocesses={cap}", *arguments]


def run_measured(
    command: list[str],
    temporary: Path,
    space: int | None,
    run: Callable[[list[str]], int],
    stderr: IO[str],
) -> int:
    """Run the gate; a tests gate with a `space` budget runs pytest in a folder below `temporary` and fails when the passed tests left more than the budget there."""
    folder = None
    if space is not None:
        command, folder = owned_command(command, temporary)
    code = run(command)
    problem = None
    if code == 0 and folder is not None and space is not None:
        problem = space_problem(folder, space)
    if problem is None:
        return code
    stderr.write(problem + "\n")
    return 1


def killed_line(role: object, command: list[str], code: int) -> str:
    """What a pytest tests gate prints when a kill that is not the check's own stop ends it; empty for each other end."""
    from process_group import STOPPED

    if (
        role != "tests"
        or "pytest" not in command
        or code not in KILLED
        or STOPPED.is_set()
    ):
        return ""
    return (
        "\nHard Eng: the kill ended pytest early, so names of failed tests can be missing "
        "from the output above.\n"
    )


def folder_sizes(top: Path) -> tuple[dict[Path, int], dict[Path, int]]:
    """Each folder's total size and the size of its largest child folder, from one walk that follows no link."""
    sizes: dict[Path, int] = {}
    biggest: dict[Path, int] = {}
    for folder, children, files in os.walk(top, topdown=False):
        here = Path(folder)
        total = 0
        for name in files:
            try:
                total += (here / name).lstat().st_size
            except OSError:
                continue
        inner = [sizes.get(here / name, 0) for name in children]
        sizes[here] = total + sum(inner)
        biggest[here] = max(inner, default=0)
    return sizes, biggest


def largest(sizes: dict[Path, int], biggest: dict[Path, int], top: Path) -> list[Path]:
    """The biggest folders, each named where its size still sits, so a copied install is named and not only its parents."""
    held = [
        folder
        for folder, size in sizes.items()
        if folder != top and biggest[folder] * 10 < size * 9
    ]
    return sorted(held, key=lambda folder: -sizes[folder])[:SHOWN]


def space_problem(folder: Path, budget: int) -> str | None:
    sizes, biggest = folder_sizes(folder)
    total = sizes.get(folder, 0)
    if total <= budget:
        return None
    shown = ", ".join(
        f"{path.relative_to(folder)} ({sizes[path] / MIB:.1f} MB)"
        for path in largest(sizes, biggest, folder)
    )
    return (
        f"HE-TEST-SETUP-ONCE: the tests left {total / MIB:.1f} MB in their temporary "
        f"folders, over the {budget // MIB} MB budget. Largest: {shown}. Set up a "
        "tool install, browser download, build, container or seeded database once "
        "for the session (a session-scoped fixture) and share it."
    )


def live(lock: Path) -> bool:
    try:
        pid = int(lock.read_text().strip())
        os.kill(pid, 0)
    except FileNotFoundError:
        return False
    except ProcessLookupError:
        return False
    except (OSError, ValueError):
        return True
    return True


def pytest_account() -> str:
    """The account name pytest puts in its folder name: getpass.getuser(), or `unknown` when that fails."""
    try:
        return getpass.getuser() or "unknown"
    except (OSError, KeyError):
        return "unknown"


def old_test_folders(temporary: Path | None = None) -> list[Path]:
    """pytest's numbered run folders whose lock is gone or names a finished process; a folder with a live run stays. pytest falls back to `pytest-of-unknown` when it cannot make its own folder, so that folder is read too."""
    top = temporary or Path(tempfile.gettempdir())
    return sorted(
        run
        for account in {pytest_account(), "unknown"}
        for run in (top / f"pytest-of-{account}").glob("pytest-*")
        if not run.is_symlink() and run.is_dir() and not live(run / ".lock")
    )


def _allow_removal(
    run: Path, function: Callable[[str], object], path: str, _error: BaseException
) -> None:
    """Give the owner the rights to remove a read-only part of the run folder, as pytest's own cleanup does, and try again; nothing outside the run folder changes."""
    target = Path(path)
    for part in (target.parent, target):
        if run in (part, *part.parents) and not part.is_symlink():
            mode = part.lstat().st_mode
            wanted = stat.S_IRWXU if stat.S_ISDIR(mode) else stat.S_IRUSR | stat.S_IWUSR
            part.chmod(stat.S_IMODE(mode) | wanted)
    if function in (os.open, os.scandir):
        shutil.rmtree(target, onexc=partial(_allow_removal, run))
    else:
        function(path)


def remove_old_test_folders(temporary: Path | None = None) -> str | None:
    removed, freed = 0, 0
    for run in old_test_folders(temporary):
        size = folder_sizes(run)[0].get(run, 0)
        with suppress(OSError):
            shutil.rmtree(run, onexc=partial(_allow_removal, run))
        if not run.exists():
            removed, freed = removed + 1, freed + size
    if not removed:
        return None
    return f"Removed {removed} old test folders ({freed / MIB:.1f} MB)."
