"""The checks the tidy runs before it removes anything, and the commands they use."""

import fcntl
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from pathlib import Path

from bun_reach import UNNAMED_TOOL_MARK, unmark_tools


def idle(stamp: float) -> bool:
    """Nothing touched the thing for a day."""
    return time.time() - stamp > 24 * 3600


CARGO_SIGNATURE = "Signature: 8a477f597d28d172789f06886806bc55"
REFLOG_SELECTOR = re.compile(r"@\{(\d+)\}$")
PAUSED_BRANCH_FILES = (
    "rebase-merge/head-name",
    "rebase-apply/head-name",
    "BISECT_START",
)


class TidyStop(Exception):
    pass


ITEM_ERRORS = (TidyStop, ValueError, OSError, subprocess.SubprocessError)


def note(text: str) -> None:
    print(f"Tidy {text}", file=sys.stderr, flush=True)


def tidy_run(
    cwd: Path,
    limit: float,
    *command: str,
    env: dict[str, str] | None = None,
    lines: str | None = None,
) -> subprocess.CompletedProcess[str]:
    if command[0] == "git":
        env = {
            **(os.environ if env is None else env),
            "GIT_NO_REPLACE_OBJECTS": "1",
        }
    try:
        return subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=limit,
            check=False,
            input=lines,
            stdin=None if lines is not None else subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise TidyStop(f"`{' '.join(command[:3])}` did not run: {error}") from error


def tidy_git(cwd: Path, *arguments: str) -> str:
    done = tidy_run(cwd, 120, "git", *arguments)
    if done.returncode:
        raise TidyStop(f"`git {' '.join(arguments[:3])}` exited {done.returncode}")
    return done.stdout


def reflog_time(cwd: Path, ref: str) -> float | None:
    """When the ref last moved; None when it has no log."""
    selector = tidy_git(
        cwd, "log", "-g", "-1", "--date=unix", "--format=%gd", ref
    ).strip()
    found = REFLOG_SELECTOR.search(selector)
    return float(found[1]) if found else None


def foreign_user(process: Path) -> bool:
    """A person's account other than ours owns the process; system accounts cannot sit in a worktree."""
    try:
        owner = process.stat().st_uid
    except OSError:
        return False
    return owner != os.getuid() and owner >= 1000


def process_links(process: Path) -> set[str] | None:
    """Where one process stands; None when a foreign user's process cannot be read."""
    found: set[str] = set()
    try:
        names = [process / "cwd"]
        with suppress(FileNotFoundError):
            names += [Path(entry.path) for entry in os.scandir(process / "fd")]
    except PermissionError:
        return None if foreign_user(process) else found
    for link in names:
        try:
            found.add(os.readlink(link))
        except PermissionError:
            if foreign_user(process):
                return None
        except OSError:
            continue
    return found


def mine(process: Path) -> bool:
    try:
        return process.stat().st_uid == os.getuid()
    except OSError:
        return False


def proc_files(
    proc: Path = Path("/proc"), own: bool = False
) -> list[tuple[int, str]] | None:
    found: list[tuple[int, str]] = []
    for process in proc.iterdir():
        if process.name.isdigit() and int(process.name) != os.getpid():
            if own and not mine(process):
                continue
            links = process_links(process)
            if links is None:
                return None
            found += [(int(process.name), name) for name in sorted(links)]
    return found


def open_files(own: bool = False) -> list[tuple[int, str]] | None:
    """Each process (not this one) with a path as its folder or open file, as (process, path), or only those of our account with `own`; None when the host cannot say."""
    if os.name != "posix":
        return None
    if Path("/proc/self/cwd").exists():
        return proc_files(own=own)
    if shutil.which("lsof") is None:
        return None
    account = ["-u", str(os.getuid())] if own else []
    done = tidy_run(Path("/"), 60, "lsof", "-n", "-P", "-w", *account, "-F", "pn")
    if done.returncode not in {0, 1}:
        raise TidyStop(f"`lsof` exited {done.returncode}")
    found: list[tuple[int, str]] = []
    process = os.getpid()
    for line in done.stdout.splitlines():
        if line.startswith("p"):
            process = int(line[1:])
        elif line.startswith("n/") and process != os.getpid():
            found.append((process, line[1:]))
    return found or None


def open_paths() -> set[str] | None:
    """Every path a process has as its folder or open file; None when the host cannot say."""
    files = open_files()
    return None if files is None else {name for _, name in files}


def stop_inside(path: Path, seconds: float = 3) -> None:
    """Stop every process of our account that has the folder as its working folder or holds a file in it, so nothing writes there while it is removed. A host that cannot list them stops none; each pass also signals a child that a stopped process forked meanwhile."""
    left: set[int] = set()
    where = {fold(path), fold(path.resolve())}

    def holders() -> set[int]:
        try:
            files = open_files(own=True) or []
        except TidyStop:
            return set()
        return {process for process, name in files if under(where, name)} - left

    for signum in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + seconds
        while found := holders():
            for process in found:
                try:
                    os.kill(process, signum)
                except PermissionError:
                    left.add(process)
                except ProcessLookupError:
                    continue
            time.sleep(0.1)
            if time.monotonic() >= deadline:
                break
        else:
            return


def fold(path: str | Path) -> str:
    """A path as text that ignores letter case and Unicode form, as macOS volumes do."""
    return unicodedata.normalize("NFC", str(path)).casefold()


def same_place(first: Path, second: Path) -> bool:
    return fold(first) == fold(second)


def under(prefixes: set[str], name: str) -> bool:
    folded = fold(name)
    return any(
        folded == prefix or folded.startswith(prefix + os.sep) for prefix in prefixes
    )


def inside(path: Path, names: set[str]) -> bool:
    prefixes = {fold(path), fold(path.resolve())}
    return any(under(prefixes, name) for name in names)


def foreign_folder(worktree: Path, target: Path) -> bool:
    """The folder is a link, a mount point or on another device than its worktree, so removing it reaches something else."""
    return (
        target.is_symlink()
        or os.path.ismount(target)
        or target.stat().st_dev != worktree.stat().st_dev
    )


def holds_repository(folder: Path) -> bool:
    """A nested repository, with a `.git` entry or bare, is below the folder; the walk stops at the first one, follows no link, and counts an unreadable folder as one."""
    pending = [folder]
    try:
        while pending:
            with os.scandir(pending.pop()) as entries:
                found = list(entries)
            names = {entry.name for entry in found}
            if ".git" in names or {"HEAD", "objects", "refs"} <= names:
                return True
            pending += [
                Path(entry.path)
                for entry in found
                if entry.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return True
    return False


def cargo_target(worktree: Path) -> bool:
    tag = worktree / "target/CACHEDIR.TAG"
    with suppress(OSError):
        return tag.read_text().startswith(CARGO_SIGNATURE)
    return False


def flutter_build_cache(worktree: Path) -> bool:
    return (worktree / "pubspec.yaml").is_file() and (
        worktree / ".dart_tool/flutter_build"
    ).is_dir()


def next_build_cache(worktree: Path) -> bool:
    return (worktree / "package.json").is_file() and (worktree / ".next/cache").is_dir()


DART_PLUGIN_DAYS = 7
SHARED_CACHE_DAYS = 30
CACHE_PRUNE_STAMP = "cache-pruned"


def _prune_uv_dir(cache_dir: Path, uv: str) -> bool:
    """Whether the prune ran; a cache in use is left for the next tidy."""
    if not cache_dir.is_dir():
        return False
    with (cache_dir / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            note(f"skipped uv cache prune ({cache_dir}): cache in use")
            return False
    arguments = ("cache", "prune", "--cache-dir", str(cache_dir))
    # uv refuses to prune a cache that holds its working folder.
    done = tidy_run(cache_dir.parent, 120, uv, *arguments)
    if done.returncode == 0:
        note(f"pruned uv cache {cache_dir}")
    return done.returncode == 0


def _own(path: Path, root: Path) -> bool:
    """Whether the path, with each link followed, is inside the shared tool folder."""
    return path.resolve().is_relative_to(root.resolve())


def _data_folders(root: Path, storage: Path) -> set[Path]:
    """The store's own mise data folder, and the one that checks use."""
    from tool_setup import native_data_dir

    return {storage / "mise/data", native_data_dir(root)}


def _pinned_uv(root: Path, storage: Path) -> str | None:
    """The uv that the scanners use, as the tool store holds it."""
    from tool_setup import TOOL_VERSIONS

    for data in _data_folders(root, storage):
        install = data / "installs/uv" / TOOL_VERSIONS["uv"]
        for found in (*install.glob("*/uv"), install / "bin/uv", install / "uv"):
            if found.is_file() and os.access(found, os.X_OK):
                return str(found.resolve())
    return None


def _prune_scanner_uv(root: Path, storage: Path, cache: Path) -> bool:
    """uv removes each folder that it does not know, so only the pinned uv prunes the scanners' cache, while no check holds it. The warmed marks stay when uv keeps each folder."""
    uv = _pinned_uv(root, storage)
    if uv is None or not cache.is_dir() or not _own(cache, root):
        return False

    def prune() -> bool:
        warmed = cache / "hard-eng-warmed"
        marks = [mark.name for mark in warmed.iterdir()] if warmed.is_dir() else []
        folders = [path for path in cache.iterdir() if path.is_dir() and path != warmed]
        ran = _prune_uv_dir(cache, uv)
        if marks and all(folder.is_dir() for folder in folders):
            warmed.mkdir(exist_ok=True)
            for mark in marks:
                (warmed / mark).touch()
        return ran

    return _while_no_check_runs(storage, prune)


def once_a_day(stamp: Path, prune: Callable[[], bool]) -> None:
    """Run the prune unless it ran within a day; only a prune that ran writes the stamp."""
    with suppress(OSError):
        if stamp.is_file() and not idle(stamp.stat().st_mtime):
            return
    with suppress(*ITEM_ERRORS):
        if prune():
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.write_text(f"{time.time()}\n")


def entry_stale(entry: Path, cutoff: float) -> bool:
    try:
        if entry.stat().st_mtime > cutoff:
            return False
        with os.scandir(entry) as children:
            for child in children:
                if child.stat(follow_symlinks=False).st_mtime > cutoff:
                    return False
                if child.is_dir(follow_symlinks=False):
                    with os.scandir(child.path) as nested:
                        if any(
                            item.stat(follow_symlinks=False).st_mtime > cutoff
                            for item in nested
                        ):
                            return False
        return True
    except OSError:
        return False


def _prune_dart_plugins(home: Path, opened: set[str] | None, now: float) -> None:
    plugins = home / ".dartServer/.plugin_manager"
    if opened is None or plugins.is_symlink() or not plugins.is_dir():
        return
    cutoff = now - DART_PLUGIN_DAYS * 86400
    for entry in plugins.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if inside(entry, opened) or not entry_stale(entry, cutoff):
            continue
        shutil.rmtree(entry, ignore_errors=True)
        note(f"removed stale dart plugin cache {entry}")


def _while_no_check_runs(storage: Path, prune: Callable[[], object]) -> bool:
    """Each check, of an older revision too, holds the store's use lock, so an exclusive lock shows that none runs."""
    storage.mkdir(parents=True, exist_ok=True)
    with (storage / "use.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            note(f"kept {storage}: a check is using it")
            return False
        return prune() is not False


def _prune_bun_cache(cache: Path, cutoff: float) -> None:
    """Bun keeps one folder for each release, below its scope folder for a scoped name, so a folder goes whole. Installed files are hard links or copies. `links` is Bun's own store and stays."""
    scopes = [p for p in cache.glob("@*") if p.is_dir() and not p.is_symlink()]
    for folder in (cache, *scopes):
        for entry in folder.iterdir():
            if entry in scopes or entry.name == "links" or entry.is_symlink():
                continue
            if entry.is_dir():
                if entry_stale(entry, cutoff):
                    shutil.rmtree(entry, ignore_errors=True)
            elif entry.stat().st_mtime < cutoff:
                entry.unlink()


def _prune_mise_cache(cache: Path, cutoff: float) -> None:
    """Each mise cache file stands alone, so old files go one by one, and then the folders that they leave empty."""
    for folder, _, files in os.walk(cache, topdown=False):
        for name in files:
            path = Path(folder, name)
            if path.lstat().st_mtime < cutoff:
                path.unlink()
        if folder != str(cache):
            with suppress(OSError):
                os.rmdir(folder)


def _prune_aged(
    root: Path, storage: Path, cache: Path, prune: Callable[[Path, float], None]
) -> bool:
    if not cache.is_dir() or cache.is_symlink() or not _own(cache, root):
        return False
    cutoff = time.time() - SHARED_CACHE_DAYS * 86400
    return _while_no_check_runs(storage, lambda: prune(cache, cutoff))


def _named_tools() -> set[str]:
    from tool_setup import PACKAGES, install_folder

    return {install_folder(package) for package in PACKAGES.values()} | {"bun"}


def _old_contents(tool: Path, cutoff: float) -> bool:
    """Nothing in the tool folder was written after the cutoff; the age mark does not count."""
    return all(
        entry_stale(entry, cutoff)
        if entry.is_dir() and not entry.is_symlink()
        else entry.lstat().st_mtime <= cutoff
        for entry in tool.iterdir()
        if entry.name != UNNAMED_TOOL_MARK
    )


def _prune_unnamed_tools(installs: Path) -> None:
    """A tool folder that the table does not name goes 30 days after it was first seen so, when its contents are that old too. That gives a checkout on an older revision time to update; a check that provisions the tool, or a tidy that names it, takes the mark away."""
    named = _named_tools()
    cutoff = time.time() - SHARED_CACHE_DAYS * 86400
    marked = False
    for tool in installs.iterdir():
        if tool.name in named or tool.is_symlink() or not tool.is_dir():
            continue
        mark = tool / UNNAMED_TOOL_MARK
        marked = True
        if not mark.exists():
            mark.touch()
        elif mark.stat().st_mtime < cutoff and _old_contents(tool, cutoff):
            shutil.rmtree(tool, ignore_errors=True)
            note(f"removed tool folder {tool}: no pinned tool is named so")
    if marked:
        (installs / UNNAMED_TOOL_MARK).touch()
    else:
        (installs / UNNAMED_TOOL_MARK).unlink(missing_ok=True)


def _own_installs(root: Path, storage: Path) -> list[Path]:
    """The installs folders that are inside the shared tool folder; a MISE_DATA_DIR outside it is the person's own mise store."""
    found = [data / "installs" for data in _data_folders(root, storage)]
    return [
        installs for installs in found if installs.is_dir() and _own(installs, root)
    ]


def _prune_tools(root: Path, storage: Path) -> bool:
    from tool_setup import prune_tool_versions

    ran = []
    storage.mkdir(parents=True, exist_ok=True)
    for installs in _own_installs(root, storage):
        prune_tool_versions(storage, installs)
        ran.append(
            _while_no_check_runs(
                storage, lambda found=installs: _prune_unnamed_tools(found)
            )
        )
    return bool(ran) and all(ran)


def _prune_browser_namespaces(keep_checkouts: Iterable[Path]) -> None:
    from browser_engine import remove_stale_namespaces

    for entry in remove_stale_namespaces(keep_checkouts):
        note(f"removed stale browser namespace {entry}")


def prune_shared_caches(
    shared: Path | None = None,
    home: Path | None = None,
    opened: set[str] | None = None,
    keep_checkouts: Iterable[Path] | None = None,
    sweep_namespaces: bool = True,
) -> None:
    """Each at most once a day: prune Hard Eng's own uv cache, never the person's, old entries of the shared Bun and mise caches, old tool folders, stale Dart analyzer plugin caches and stale browser namespaces."""
    from tool_setup import shared_tool_folder, tool_storage

    root = shared_tool_folder() if shared is None else shared
    user_home = Path.home() if home is None else home
    uv_cache, storage = root / "uv-cache", tool_storage(root)

    def sweep() -> bool:
        with suppress(*ITEM_ERRORS):
            _prune_dart_plugins(
                user_home, open_paths() if opened is None else opened, time.time()
            )
        if sweep_namespaces and keep_checkouts is not None:
            with suppress(*ITEM_ERRORS):
                _prune_browser_namespaces(keep_checkouts)
        return True

    # On each tidy: the day's stamp may be of a revision that does not name the tool.
    with suppress(*ITEM_ERRORS):
        for installs in _own_installs(root, storage):
            unmark_tools(str(installs.parent), _named_tools())
    once_a_day(
        root / "uv-cache-pruned", lambda: _prune_scanner_uv(root, storage, uv_cache)
    )
    once_a_day(
        root / "bun-cache-pruned",
        lambda: _prune_aged(root, storage, root / "bun/cache", _prune_bun_cache),
    )
    once_a_day(
        root / "mise-cache-pruned",
        lambda: _prune_aged(root, storage, storage / "mise/cache", _prune_mise_cache),
    )
    once_a_day(root / "tools-pruned", lambda: _prune_tools(root, storage))
    once_a_day(root / CACHE_PRUNE_STAMP, sweep)


def quiet_folders(target: Path) -> bool:
    """No folder in the top two levels of a build folder changed within a day."""
    try:
        level, seen = [target], [target]
        for _ in range(2):
            level = [
                Path(entry.path)
                for folder in level
                for entry in os.scandir(folder)
                if entry.is_dir(follow_symlinks=False)
            ]
            seen += level
        return all(idle(folder.stat().st_mtime) for folder in seen)
    except OSError:
        return False


def idle_worktree(path: Path) -> bool:
    """The HEAD log, the top level and every tracked file, submodules too, are a day old; status, fetch and this tidy touch none of them."""
    logged = reflog_time(path, "HEAD")
    listing = tidy_git(path, "ls-files", "-z", "-v", "--recurse-submodules")
    entries = [(r[0], path / r[2:]) for r in listing.split("\0") if r]
    entries += [("H", path / e.name) for e in os.scandir(path) if e.name != ".git"]
    times = []
    for tag, name in entries:
        try:
            times.append(os.lstat(name).st_mtime)
        except FileNotFoundError:
            if tag not in "Ss":
                return False
    return logged is not None and idle(max(times, default=0)) and idle(logged)


OBJECT_ID = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")


def logged_ids(log: Path) -> set[str]:
    """Both commit ids of every line of a log file; a line ends only at a newline, and a field that is no full lowercase id stops the check."""
    found: set[str] = set()
    with suppress(FileNotFoundError):
        for line in log.read_bytes().split(b"\n"):
            if line:
                for field in line.split(b" ", 2)[:2]:
                    if OBJECT_ID.fullmatch(field) is None:
                        raise TidyStop(
                            f"{log.name} has a line that starts with no commit ids"
                        )
                    found.add(field.decode())
    return found


def paused_branches(common: Path) -> set[str]:
    """Branches that a rebase or bisect in any worktree will return to, though HEAD is detached now."""
    folders = [common, *sorted((common / "worktrees").glob("*"))]
    found: set[str] = set()
    for folder in folders:
        for name in PAUSED_BRANCH_FILES:
            with suppress(FileNotFoundError, NotADirectoryError):
                found.add(
                    (folder / name).read_text().strip().removeprefix("refs/heads/")
                )
        with suppress(FileNotFoundError, NotADirectoryError):
            for line in (folder / "rebase-merge/update-refs").read_text().splitlines():
                if line.startswith("refs/heads/"):
                    found.add(line.removeprefix("refs/heads/"))
    return found


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
RESCUE = "refs/hard-eng/tidy"
RESCUE_DAYS = 30


def rescue_stamp(now: float) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))


def save_commits(root: Path, commits: list[str], now: float) -> None:
    """One ref for each commit that a removal would leave unnamed, written together or not at all."""
    stamp = rescue_stamp(now)
    lines = "".join(
        f"update {RESCUE}/{stamp}/{commit} {commit}\n" for commit in commits
    )
    if lines:
        done = tidy_run(root, 120, "git", "update-ref", "--stdin", lines=lines)
        if done.returncode:
            raise TidyStop("the rescue refs could not be written")


def expire_rescues(root: Path, now: float) -> None:
    """Rescue refs go after the same days as the removal record."""
    listing = tidy_git(root, "for-each-ref", "--format=%(refname)", RESCUE)
    limit = rescue_stamp(now - RESCUE_DAYS * 86400)
    old = [
        name
        for name in listing.split()
        if name.removeprefix(f"{RESCUE}/").partition("/")[0] < limit
    ]
    if old:
        done = tidy_run(
            root,
            120,
            "git",
            "update-ref",
            "--stdin",
            lines="".join(f"delete {n}\n" for n in old),
        )
        if done.returncode:
            raise TidyStop("old rescue refs could not be removed")


def scratch_git(
    scratch: Path, *arguments: str, repository: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Every Git command of the scratch repository: nothing from the user's environment, settings, templates or attributes."""
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
    }
    if repository is not None:
        env["GIT_DIR"] = str(repository)
    return tidy_run(
        scratch,
        120,
        "git",
        f"--attr-source={EMPTY_TREE}",
        "-c",
        f"core.attributesFile={os.devnull}",
        *arguments,
        env=env,
    )


MERGE_REPOSITORY = "merge.git"


def make_scratch(root: Path, place: Path | None = None) -> Path:
    """An empty bare repository that reads the root's objects, where a merge test can write with no setting, attribute or merge driver of the project; at `place` when given, which a killed earlier run may have left, else in a new temporary folder."""
    objects = tidy_git(
        root, "rev-parse", "--path-format=absolute", "--git-path", "objects"
    ).strip()
    if place is None:
        scratch = Path(tempfile.mkdtemp(prefix="hard-eng-tidy-"))
    else:
        shutil.rmtree(place, ignore_errors=True)
        place.mkdir()
        scratch = place
    made = scratch_git(
        scratch, "init", "--bare", "--quiet", "--template=", MERGE_REPOSITORY
    )
    if made.returncode:
        shutil.rmtree(scratch, ignore_errors=True)
        raise TidyStop("the scratch repository could not be made")
    (scratch / MERGE_REPOSITORY / "objects/info/alternates").write_text(f"{objects}\n")
    return scratch


def tree_holds(root: Path, scratch: Path, base: str, head: str) -> bool:
    """Merging the head into the base changes nothing, so the base holds every change of the head."""
    done = scratch_git(
        scratch,
        "merge-tree",
        "--write-tree",
        base,
        head,
        repository=scratch / MERGE_REPOSITORY,
    )
    if done.returncode == 1:
        return False
    if done.returncode:
        raise TidyStop(f"`git merge-tree` exited {done.returncode}")
    tree = tidy_git(root, "rev-parse", f"{base}^{{tree}}").strip()
    return done.stdout.split()[0] == tree


OWNER_LOCK = "owner.lock"


def ended(copy: Path) -> bool:
    """A copy with no lock file is still starting, so only a free lock means the owner ended."""
    try:
        descriptor = os.open(copy / OWNER_LOCK, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(descriptor)
    return True


def locked(copy: Path) -> bool:
    """A new-format copy whose owner still holds its lock; a copy with no lock file is legacy or starting."""
    return (copy / OWNER_LOCK).exists() and not ended(copy)


def left_behind(path: Path) -> bool:
    """A temporary folder of an ended Hard Eng run: a real folder of this account, unchanged for a day, that is itself no Git checkout (the debt check makes one itself), and no process holds its lock."""
    found = path.lstat()
    entry = path / ".git"
    checkout = entry.exists() and not (
        entry.is_dir() and path.name.startswith("hard-eng-debt-base-")
    )
    return (
        stat.S_ISDIR(found.st_mode)
        and found.st_uid == os.getuid()
        and idle(found.st_mtime)
        and not checkout
        and not locked(path)
    )


def remove_left_behind(path: Path) -> None:
    """Remove the folder, and first the red-proof tree in it with its entry in the repository that made it; Git never gets a linked tree, because it would remove the folder behind the link."""
    tree = path / "tree"
    if (tree / ".git").is_file() and not tree.is_symlink():
        with suppress(TidyStop):
            remove = ("git", "worktree", "remove", "--force", "--force")
            tidy_run(tree, 120, *remove, str(tree))
    shutil.rmtree(path)


def push_copies(root: Path) -> Path:
    """One push-copy folder for each account, because a shared temp root lets the first account's folder lock out the rest."""
    return root / f"hard-eng-pushes-{os.getuid()}"


def copies_folder(root: Path, environment: dict[str, str]) -> Path:
    """The folder for a new copy, after removing the copies whose owner ended."""
    from project_files import temporary_root

    folder = push_copies(temporary_root())
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    gone = [copy for copy in folder.iterdir() if ended(copy)]
    for copy in gone:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(copy / "project")],
            cwd=root,
            env=environment,
            capture_output=True,
            check=False,
        )
        shutil.rmtree(copy, ignore_errors=True)
    return folder


@contextmanager
def owned(copy: Path) -> Generator[None]:
    with (copy / OWNER_LOCK).open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def group_exists(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS refuses signals to a group holding only unreaped zombies.
        return True
    return True


def stop_group(update: "subprocess.Popen[bytes]") -> None:
    """Stop the update's whole process group, killing anything that ignores SIGTERM."""
    for signum in (signal.SIGTERM, signal.SIGKILL):
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(update.pid, signum)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            update.poll()
            if not group_exists(update.pid):
                return
            time.sleep(0.1)
