"""How the check tools reach Bun: a link outside the mise data folder, and the `node` shim that runs on Bun. Also what Hard Eng needs before those tools run: the pinned mise install, its lock, the age mark of a tool folder, the PyYAML that uv's cache holds and the offline restart that uses it."""

import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Mapping
from contextlib import suppress
from itertools import pairwise
from pathlib import Path
from typing import IO, TYPE_CHECKING

if TYPE_CHECKING:
    from gate_config import Group

TEST_ROLES = frozenset({"tests", "tests-behind-utc"})
BUN_NAMES = frozenset({"bun", "bunx"})
SHELLS = frozenset({"sh", "bash"})
PASSED_OVER = frozenset({"exec", "command", "env", "time"})
SETS_UP = frozenset({"install", "i", "add", "remove", "update", "pm"}) | frozenset(
    {"--version", "-v", "--revision"}
)
MAKES, STARTS = "makes coverage only with", "starts Bun through a shell and needs"
# The prune of the shared tool folder writes it in a tool folder that it may remove later.
UNNAMED_TOOL_MARK = ".hard-eng-unnamed"
MISSING_PIN = (
    "The tests gate {does} the pinned Bun {pin}, and the tool store "
    "has no bun of it; the gate's own {name} is Bun {found}. Run "
    "`python3 .hooks/hard-eng.py check --full` once with a network connection to "
    "install the pinned tools."
)
INCOMPLETE_PIN = (
    "The tests gate {does} the pinned Bun {pin}, and the tool "
    "store's Bun {pin} is incomplete: its {name} is absent or cannot run. Remove "
    "the folder `{folder}`, then run `python3 .hooks/hard-eng.py check --full` once "
    "with a network connection to install the pinned tools."
)


BUN_MOVED = (
    "\nHard Eng moves its pinned Bun from {old} to {new}. It gives that Bun to these "
    "tests gates: {gates}. Other gates use the Bun on PATH."
)


def script_bun(script: str) -> str | None:
    """The first command of a shell script that is `bunx`, or `bun` with a word that can start tests, both without a path."""
    if "bun" not in script:
        return None
    from workflow_shell import (
        ENV_ASSIGN,
        SHELL_KEYWORDS,
        logical_shell_lines,
        split_shell_segments,
    )

    for _, line, _ in logical_shell_lines(script):
        for segment in split_shell_segments(line):
            for word, after in pairwise([*segment.tokens, ""]):
                # With no word after it, the name is a pattern of `case` or a function, or Bun prints its help.
                if word in BUN_NAMES and (
                    not after or (word == "bun" and after in SETS_UP)
                ):
                    break
                if word in BUN_NAMES:
                    return word
                if not (
                    word in SHELL_KEYWORDS
                    or word in PASSED_OVER
                    or ENV_ASSIGN.match(word)
                ):
                    break
    return None


def bun_start(command: list[str]) -> tuple[str, list[str], list[str] | None] | None:
    """How a command starts Bun: its name, the command that asks the gate's own Bun for its version, and Bun's own words, or None when a shell starts it."""
    first, program = command[0], Path(command[0]).name
    if program in BUN_NAMES:
        return (program, [first, "--version"], command[1:])
    if program == "npx":
        at = 2 if command[1:2] in (["--yes"], ["-y"]) else 1
        if command[at : at + 1] == ["bun"]:
            # npx runs its own copy of the npm package and does not read PATH.
            version = [first, "--no", "--offline", "bun", "--version"]
            return ("bun", version, command[at + 1 :])
    elif program in SHELLS and any("bun" in word for word in command[2:]):
        return shell_bun_start(command)
    return None


def shell_bun_start(
    command: list[str],
) -> tuple[str, list[str], list[str] | None] | None:
    from update_gates import _shell_script

    script = _shell_script(command)
    name = script_bun(script) if script else None
    if script is None or name is None:
        return None
    shell = command[: command.index(script)]
    for before, word in pairwise(shell):
        # Any other word is a script file, and the rest are its arguments.
        if word[:1] not in "-+" and before[-1:] not in "oO":
            return None
    return (name, [*shell, f"{name} --version"], None)


def starts_bun_tests(role: object, command: list[str]) -> bool:
    return role in TEST_ROLES and bool(command) and bun_start(command) is not None


def bun_move_note(root: Path, changes: Mapping[str, str | None]) -> str:
    """The line that an update adds to its text when it moves the pinned Bun of a project whose tests gates start Bun, else an empty string; `changes` are not written yet."""
    from update_gates import PIN_FILE, gate_table, pins

    planned = changes.get(PIN_FILE)
    if planned is None:
        return ""
    old, new = pins((root / PIN_FILE).read_text()).get("bun"), pins(planned).get("bun")
    if not old or not new or old == new:
        return ""
    table = changes.get("hard-eng.gates.json")
    gates = gate_table(table or (root / "hard-eng.gates.json").read_text())
    names = [
        key
        for key, (_, gate) in gates.items()
        if starts_bun_tests(gate.get("role"), gate["command"])
    ]
    if not names:
        return ""
    return BUN_MOVED.format(old=old, new=new, gates=", ".join(names))


def pinned_bun() -> tuple[str, Path]:
    """The one Bun version that makes coverage, and its folder in the tool store."""
    from project_files import shared_tool_folder
    from tool_setup import TOOL_VERSIONS, native_data_dir

    pin = TOOL_VERSIONS["bun"]
    return pin, native_data_dir(shared_tool_folder()) / "installs" / "bun" / pin / "bin"


def bun_tests_batch(groups: Iterable["Group"]) -> list[str]:
    """The pinned Bun joins the tool batch when a selected tests gate starts Bun."""
    if not any(
        starts_bun_tests(gate.get("role"), gate["command"])
        for group in groups
        for gate in group["checks"]
    ):
        return []
    return [f"bun@{pinned_bun()[0]}"]


def without_store_bun(paths: list[str]) -> list[str]:
    """The store folders that a tool batch adds to the check's PATH, less the pinned Bun: the check keeps its own Bun, and only a tests gate gets the store's."""
    from tool_setup import TOOL_VERSIONS

    folder = os.path.join(os.sep, "installs", "bun", TOOL_VERSIONS["bun"], "bin")
    return [path for path in paths if not path.endswith(folder)]


def pinned_test_command(
    command: list[str], directory: Path, environment: dict[str, str]
) -> list[str]:
    """A tests gate that starts Bun runs the store's `bun`, `bunx` as `bun x`, with the store first on PATH for its children, as CI does; a shell keeps its command and finds the store's Bun on PATH."""
    start = bun_start(command)
    if start is None:
        return command
    pin, folder = pinned_bun()
    name, version, words = start
    needed = "bun" if words is not None else name
    program, does = folder / needed, STARTS if words is None else MAKES
    if program.is_file() and os.access(program, os.X_OK):
        environment["PATH"] = os.pathsep.join([str(folder), environment["PATH"]])
        if words is None:
            return command
        return [str(program), *(["x"] if name == "bunx" else []), *words]
    if folder.parent.is_dir():
        raise ValueError(
            INCOMPLETE_PIN.format(does=does, pin=pin, name=needed, folder=folder.parent)
        )
    try:
        answer = subprocess.run(
            version,
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        found = answer.stdout.strip() or "none"
    except OSError:
        found = "none"
    raise ValueError(MISSING_PIN.format(does=does, pin=pin, name=name, found=found))


def unmark_tools(data: str, folders: Iterable[str]) -> None:
    """A tool that a revision names or provisions is in use, so its folder loses the age mark. The installs folder holds a mark of its own while any tool folder has one, so a check with none looks at one file only."""
    installs = f"{data}{os.sep}installs"
    if not os.path.lexists(f"{installs}{os.sep}{UNNAMED_TOOL_MARK}"):
        return
    for folder in folders:
        with suppress(OSError):
            os.unlink(os.path.join(installs, folder, UNNAMED_TOOL_MARK))


def shared_lock(path: Path) -> IO[str]:
    """Share-lock the file that the path names once the lock is held: a prune may have removed the one first opened, and a lock on it holds nothing."""
    import fcntl

    while True:
        handle = path.open("a")
        fcntl.flock(handle, fcntl.LOCK_SH)
        try:
            if os.fstat(handle.fileno()).st_ino == os.stat(path).st_ino:
                return handle
        except FileNotFoundError:
            pass
        handle.close()


def report_start(restarted: str) -> None:
    """Tell the waiting start, when one waits, that the restarted program runs."""
    if restarted.startswith("fd="):
        with suppress(OSError):
            os.write(int(restarted[3:]), b"1")
            os.close(int(restarted[3:]))


def restart_if_it_starts(command: list[str], restarted: str) -> None:
    """Run the restart as a child, and end as it ends once the program in it has started. Return when it ends before that, so the caller can restart another way."""
    import signal

    reading, writing = os.pipe()
    try:
        # The child gets each descriptor that this program got, as with `execvp`.
        os.set_inheritable(writing, True)
        os.environ[restarted] = f"fd={writing}"
        child = subprocess.Popen(command, close_fds=False)
    except BaseException:
        os.close(reading)
        raise
    finally:
        os.close(writing)

    asked: list[int] = []

    def forward(number: int, _frame: object) -> None:
        asked.append(number)
        # A terminal sends Ctrl-C and Ctrl-\\ to the child too.
        if number not in typed or not os.isatty(0):
            child.send_signal(number)

    names = ("SIGHUP", "SIGINT", "SIGQUIT", "SIGTERM", "SIGUSR1", "SIGUSR2")
    signals = [getattr(signal, name) for name in names if hasattr(signal, name)]
    typed = {signal.SIGINT, getattr(signal, "SIGQUIT", signal.SIGINT)}
    before = {number: signal.signal(number, forward) for number in signals}
    code = child.wait()
    for number, handler in before.items():
        signal.signal(number, handler or signal.SIG_DFL)
    os.set_blocking(reading, False)
    try:
        started = os.read(reading, 1) == b"1"
    except BlockingIOError:
        started = False
    os.close(reading)
    if not (started or asked) and code >= 0:
        return
    sys.stdout.flush()
    sys.stderr.flush()
    if code < 0:
        signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
    os._exit(code if code >= 0 else 128 - code)


def link_bun_outside_mise(storage: Path, environment: dict[str, str]) -> None:
    """mise runs an npm install without the paths of its own tools; a Bun that only mise installed gets a link in a folder outside its data."""
    bun = shutil.which("bun", path=environment.get("PATH"))
    data = environment.get("MISE_DATA_DIR")
    if bun is None or data is None:
        return
    real = Path(bun).resolve()
    if not real.is_relative_to(Path(data).resolve()):
        return
    folder = storage / "bun-link"
    link = folder / "bun"
    if not (link.is_symlink() and link.resolve() == real):
        folder.mkdir(parents=True, exist_ok=True)
        fresh = folder / f".bun-{os.getpid()}"
        fresh.unlink(missing_ok=True)
        fresh.symlink_to(real)
        fresh.replace(link)
    environment["PATH"] = os.pathsep.join([str(folder), environment["PATH"]])


def install_launcher(
    installation: Path, environment: dict[str, str], timeout: float
) -> None:
    """Install the pinned mise with Bun into its version folder; a failed or wrong install leaves none."""
    from tool_setup import MISE_BINARY, MISE_PACKAGE

    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=installation.parent))
    try:
        (staging / "package.json").write_text('{"private": true}\n')
        package = f"{MISE_PACKAGE}@{installation.name}"
        result = subprocess.run(
            ["bun", "add", "--minimum-release-age=0", package],
            cwd=staging,
            env=environment,
            text=True,
            timeout=timeout,
            capture_output=True,
            check=False,
        )
        print(result.stderr, file=sys.stderr, end="")
        result.check_returncode()
        reported = subprocess.run(
            [str(staging / MISE_BINARY), "--version"],
            text=True,
            timeout=timeout,
            capture_output=True,
            check=False,
        ).stdout.split()
        if reported[:1] != [installation.name]:
            raise ValueError(f"mise {installation.name} failed its installation check")
        staging.rename(installation)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def listed(*parts: str | Path) -> list[Path]:
    folder = Path(*parts)
    try:
        return [folder / name for name in os.listdir(folder)]
    except OSError:
        return []


def uv_cache_setting() -> str:
    """The cache folder that uv reads from its environment."""
    return os.environ.get("UV_CACHE_DIR") or str(
        Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache", "uv")
    )


def cached_indexes(kind: str) -> list[Path]:
    """The folders of uv's cache that hold what the index in use gave: `wheels-v` or `simple-v` answers, one for each cache layout."""
    mirror = os.environ.get("UV_DEFAULT_INDEX") or os.environ.get("UV_INDEX_URL")
    return [
        index
        for bucket in listed(uv_cache_setting())
        if bucket.name.startswith(kind)
        for index in (listed(bucket, "index") if mirror else [bucket / "pypi"])
    ]


def index_answers() -> list[str]:
    """The answers of the index about PyYAML that uv's cache holds."""
    answers = [index / "pyyaml.rkyv" for index in cached_indexes("simple-v")]
    return sorted(str(answer) for answer in answers if answer.is_file())


def cached_yaml() -> str:
    """The newest PyYAML release that uv's cache holds for this Python, with the index answer that an offline start needs; else empty. It runs on hook starts, so it compiles no pattern."""
    if os.environ.get("UV_NO_CACHE"):
        return ""
    # Windows has no `sys.abiflags` before Python 3.14.
    build = f"_yaml.{sys.implementation.cache_tag}{getattr(sys, 'abiflags', '')}-"
    stored = {
        release: release.lstat().st_ctime
        for index in cached_indexes("wheels-v")
        for release in listed(index, "pyyaml")
        for module in listed(release, "yaml")
        if module.name.startswith(build) and module.name.endswith(".so")
    }
    newest = max(stored, key=stored.__getitem__, default=None)
    # Offline, uv also needs the index's answer; a lockfile install caches a wheel without one.
    if newest is None or not index_answers():
        return ""
    return f"pyyaml=={newest.name.partition('-')[0]}"


def offline_guess(requirement: str, options: tuple[str, ...]) -> str:
    """One word for this offline start: the uv file, the cache, its answers of the index, the release, and the settings that can change uv's answer. It is a hash, because a setting can hold a password."""
    import hashlib

    uv = shutil.which("uv") or "uv"
    here = Path.cwd()
    config = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    files = [
        folder / name
        for folder in (here, *here.parents)
        for name in ("uv.toml", "pyproject.toml")
    ]
    files += [Path(config, "uv/uv.toml"), Path("/etc/uv/uv.toml")]
    if named := os.environ.get("UV_CONFIG_FILE"):
        files.append(Path(named))
    parts = (
        (uv, os.stat(uv).st_ctime_ns),
        (uv_cache_setting(), index_answers(), requirement, sys.executable, options),
        [
            (str(path), path.stat().st_mtime_ns)
            for path in files
            if os.path.isfile(path)
        ],
        sorted(
            item
            for item in os.environ.items()
            # uv counts its own nested starts in this one.
            if item[0].startswith("UV_") and item[0] != "UV_RUN_RECURSION_DEPTH"
        ),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def restart_from_cache(options: tuple[str, ...], restarted: str) -> None:
    """Restart offline with the cached PyYAML, unless the same start failed before. Return when the index must be asked."""
    requirement = cached_yaml()
    if not requirement:
        return
    from project_files import shared_tool_folder
    from tool_setup import yaml_python

    record = shared_tool_folder() / "offline-restart-failed"
    failed: list[str] = []
    with suppress(OSError, ValueError):
        failed = record.read_text().split()
    if failed and offline_guess(requirement, options) in failed:
        return
    offline = ("--offline", *options)
    command = yaml_python(*sys.argv, options=offline, requirement=requirement)
    restart_if_it_starts(command, restarted)
    with suppress(OSError):
        record.parent.mkdir(parents=True, exist_ok=True)
        with record.open("a") as out:
            out.write(f"{offline_guess(requirement, options)}\n")


def bun_node(storage: Path, environment: dict[str, str]) -> None:
    """Run `#!/usr/bin/env node` tools on Bun, so checks prove the Bun runtime."""
    bun = shutil.which("bun", path=environment.get("PATH"))
    if bun is None:
        return
    from tool_setup import replace_file

    shims = storage / "bun-node"
    search = os.pathsep.join(
        entry
        for entry in environment.get("PATH", "").split(os.pathsep)
        if Path(entry).parent != shims
    )
    node = shutil.which("node", path=search)
    script = "#!/bin/sh\n"
    if node is not None:
        # Under Bun, miniflare's typegen fetch reaches a real parked domain, not workerd.
        script += (
            'case "$*" in *node_modules/.bin/wrangler*|*node_modules/wrangler/*|'
            "*node_modules/.bin/miniflare*|*node_modules/miniflare/*) "
            f'exec {shlex.quote(node)} "$@";; esac\n'
        )
        # Under Bun, React Doctor waits 30 s for an idle worker before it exits.
        script += (
            'case "$*" in *npm-react-doctor/*|*node_modules/.bin/react-doctor*|'
            f'*node_modules/react-doctor/*) exec {shlex.quote(node)} "$@";; esac\n'
        )
    # Node runs a piped script when no script or -e/-p is named; Bun prints help and exits 0.
    script += (
        "piped=1\nvalue=0\n"
        'for argument in "$@"; do\n  [ "$value" = 1 ] && { value=0; continue; }\n'
        '  case "$argument" in\n'
        "    -r|--require|--import|--loader) value=1;;\n"
        "    -e*|-p*|-c|-i|-h|-v|-|--eval*|--print*|--check|--interactive|--help"
        "|--version|--test*) piped=0;;\n    -*) ;;\n    *) piped=0;;\n  esac\ndone\n"
        'if [ "$piped" = 1 ]; then\n  source=$(cat)\n  [ -z "$source" ] && exit 0\n'
        f'  printf "%s\\n" "$source" | {shlex.quote(bun)} "$@" -\n  exit $?\nfi\n'
    )
    script += f'exec {shlex.quote(bun)} "$@"\n'
    import hashlib

    # Another Hard Eng revision in this checkout, such as a pushed update, writes its own.
    directory = shims / hashlib.sha256(script.encode()).hexdigest()[:16]
    directory.mkdir(parents=True, exist_ok=True)
    shim = directory / "node"
    if shim.is_symlink() or not shim.is_file() or shim.read_text() != script:
        replace_file(shim, script, 0o755)
    for target in (environment, os.environ):
        target["PATH"] = os.pathsep.join(
            [str(directory), target.get("PATH", os.defpath)]
        )
