"""The pinned headless shell that every browser step runs on: its path, its checked install, its AppArmor sandbox profile, the removal of old browser copies, and the removal of a checkout's namespace folder after its last session."""

import errno
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple

SHELL = "chrome-headless-shell"
SHELL_URL = "https://storage.googleapis.com/chrome-for-testing-public/{version}/{platform}/chrome-headless-shell-{platform}.zip"
PLATFORMS = {
    ("darwin", "arm64"): "mac-arm64",
    ("darwin", "x86_64"): "mac-x64",
    ("linux", "x86_64"): "linux64",
    ("linux", "aarch64"): "linux-arm64",
    ("linux", "arm64"): "linux-arm64",
}
NATIVE_ARCHES = {
    "x64": "x64",
    "x86_64": "x64",
    "amd64": "x64",
    "arm64": "arm64",
    "aarch64": "arm64",
}
SHIM_TARGET = re.compile(
    r'"(?:%(?:~dp0|dp0%)\\|\$basedir[/\\])([^"\r\n]+?)"\s+(?:%\*|\$args|"\$@")'
)
OWN_NAMESPACE = re.compile(r"^he-(?:[0-9a-f]{10}|test-(\d+))$")
NAMESPACE_IDLE_SECONDS = 24 * 60 * 60
DEAD_SOCKET_ERRNOS = frozenset(
    {
        errno.ECONNREFUSED,
        errno.ENOENT,
        errno.ENAMETOOLONG,
        errno.ENOTSOCK,
        errno.EPROTOTYPE,
        errno.EINVAL,
    }
)


class NativeTarget(NamedTuple):
    package_name: str
    file: str
    candidates: tuple[str, ...]


LINUX_SHELLS = f"@{{HOME}}/.agent-browser/browsers/{SHELL}-*/{SHELL}-linux*/{SHELL}"
CHROME_PROFILE = Path("/etc/apparmor.d/agent-browser-chrome")
LOADED_PROFILES = Path("/sys/kernel/security/apparmor/policy/profiles")
LOADER_FOLDERS = ("/usr/sbin", "/sbin")
PROFILE = (
    "abi <abi/4.0>,\\ninclude <tunables/global>\\nprofile agent-browser-chrome "
    "{shells} flags=(unconfined) {{\\n  userns,\\n}}\\n"
)
FETCH_WAITS = (2, 4, 8, 16)
FETCH_AGAIN = 75
FETCH = (
    "import errno, http.client, shutil, socket, ssl, sys, urllib.error, urllib.request\n"
    "lost = (ConnectionError, TimeoutError, socket.gaierror, ssl.SSLEOFError, http.client.IncompleteRead)\n"
    "try:\n"
    "    with urllib.request.urlopen(sys.argv[1], timeout=60) as reply, open(sys.argv[2], 'wb') as out:\n"
    "        shutil.copyfileobj(reply, out, 1 << 20)\n"
    "        if out.tell() < int(reply.headers.get('Content-Length') or 0):\n"
    "            raise ConnectionError('the connection closed before the end of the file')\n"
    "except (OSError, http.client.HTTPException) as error:\n"
    "    status = getattr(error, 'code', 0)\n"
    "    cause = error.reason if isinstance(error, urllib.error.URLError) else error\n"
    "    unreached = getattr(cause, 'errno', None) in (errno.ENETUNREACH, errno.EHOSTUNREACH)\n"
    "    if status == 429 or 500 <= status < 600 or unreached or isinstance(cause, lost):\n"
    "        print(f'{type(error).__name__}: {error}', file=sys.stderr)\n"
    f"        sys.exit({FETCH_AGAIN})\n"
    "    raise"
)


def host_libc(arch: str) -> str:
    """Match agent-browser's scripts/native.js hostLibc() without spawning ldd."""
    if platform.libc_ver()[0] == "glibc":
        return "glibc"
    loader = "aarch64" if arch == "arm64" else "x86_64"
    return "musl" if Path(f"/lib/ld-musl-{loader}.so.1").exists() else "glibc"


def native_target() -> NativeTarget | None:
    """Native binary package and bin/ candidate names, matching agent-browser's scripts/native.js."""
    current_os = sys.platform
    arch = NATIVE_ARCHES.get(platform.machine().lower())
    if arch is None:
        return None
    if current_os == "darwin":
        return NativeTarget(
            f"@agent-browser/cli-darwin-{arch}",
            "agent-browser",
            (f"agent-browser-darwin-{arch}",),
        )
    if current_os == "linux":
        musl = host_libc(arch) == "musl"
        name = f"agent-browser-linux-{'musl-' if musl else ''}{arch}"
        return NativeTarget(
            f"@agent-browser/cli-linux-{arch}-{'musl' if musl else 'gnu'}",
            "agent-browser",
            (name,),
        )
    if current_os == "win32":
        candidates = (
            ("agent-browser-win32-arm64.exe", "agent-browser-win32-x64.exe")
            if arch == "arm64"
            else ("agent-browser-win32-x64.exe",)
        )
        return NativeTarget(
            "@agent-browser/cli-win32-x64-msvc",
            "agent-browser.exe",
            candidates,
        )
    return None


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _ensure_executable(path: Path) -> bool:
    if sys.platform == "win32":
        return True
    if not os.access(path, os.X_OK):
        with suppress(OSError):
            path.chmod(0o755)
    return os.access(path, os.X_OK)


def _pkg_from_launcher(path: Path) -> Path | None:
    if (
        path.parent.name == "bin"
        and path.parent.parent.name == "agent-browser"
        and (path.parent.parent / "package.json").is_file()
    ):
        return path.parent.parent
    return None


def _shim_package_root(tool: Path) -> Path | None:
    try:
        if not tool.is_file() or tool.stat().st_size > 8192:
            return None
        text = tool.read_text(errors="replace")
    except OSError:
        return None
    match = SHIM_TARGET.search(text)
    if not match:
        return None
    target = (tool.parent / match[1].replace("\\", "/")).resolve()
    if pkg := _pkg_from_launcher(target):
        return pkg
    if (
        target.parent.name == "bin"
        and len(target.parents) > 3
        and target.parents[2].name == "@agent-browser"
        and (candidate := target.parents[3] / "agent-browser")
        .joinpath("package.json")
        .is_file()
    ):
        return candidate
    return None


def _package_root(tool: Path) -> Path | None:
    with suppress(OSError):
        if pkg := _pkg_from_launcher(tool.resolve()):
            return pkg
    if tool.is_symlink() and tool.parent.name == "bin":
        sibling = tool.parent.parent / "node_modules/agent-browser"
        if (sibling / "package.json").is_file():
            return sibling
    return _shim_package_root(tool)


def _native_candidates(pkg: Path, target: NativeTarget) -> Iterable[Path]:
    for name in target.candidates:
        yield pkg / "bin" / name
    for directory in (pkg, *pkg.parents):
        if directory.name == "node_modules":
            continue
        yield directory / "node_modules" / target.package_name / "bin" / target.file


def _resolve_native(tool: str, store: Path | None = None) -> str:
    target = native_target()
    pkg = _package_root(Path(tool))
    if target is None or pkg is None:
        return tool
    if store is not None and not pkg.resolve().is_relative_to(store):
        raise FileNotFoundError(f"native binary outside tool store: {pkg}")
    for candidate in _native_candidates(pkg, target):
        if not _nonempty_file(candidate):
            continue
        if store is not None and not candidate.resolve().is_relative_to(store):
            raise FileNotFoundError(f"native binary outside tool store: {candidate}")
        if _ensure_executable(candidate):
            return str(candidate)
    return tool


def resolve_native_browser(tool: str) -> str:
    """Resolve an agent-browser PATH entry directly to its native platform binary, or return tool unchanged."""
    return _resolve_native(tool)


def native_browser_within(tool: str, store: Path) -> str:
    """Resolve tool to its native binary inside store; fail when lookup escapes store."""
    resolved_store = store.resolve()
    candidate = _resolve_native(tool, resolved_store)
    if not Path(candidate).resolve().is_relative_to(resolved_store):
        raise FileNotFoundError(f"native binary outside tool store: {candidate}")
    return candidate


def agent_browser() -> str | None:
    """The native agent-browser binary from the install PATH finds, or that entry when no native binary sits beside it."""
    found = shutil.which("agent-browser")
    return None if found is None else resolve_native_browser(found)


def browsers_folder() -> Path:
    """agent-browser's own browser folder; it outlives a CI job on a self-hosted runner."""
    return Path.home() / ".agent-browser/browsers"


def shell_platform() -> str:
    key = (sys.platform, platform.machine().lower())
    if key not in PLATFORMS:
        raise ValueError(
            f"browser: no pinned {SHELL} for {sys.platform} {platform.machine()}"
        )
    return PLATFORMS[key]


def shell_path() -> Path:
    from tool_setup import SHELL_VERSION

    name = f"{SHELL}-{shell_platform()}"
    return browsers_folder() / f"{SHELL}-{SHELL_VERSION}" / name / SHELL


def _download(url: str, archive: Path, timeout: float) -> None:
    """Fetch the URL in a child process; a refused or lost try is repeated after each wait that still fits in the total time limit."""
    deadline = time.monotonic() + timeout
    for tries, wait in enumerate((*FETCH_WAITS, float("inf")), 1):
        done = subprocess.run(
            [sys.executable, "-I", "-c", FETCH, url, str(archive)],
            capture_output=True,
            text=True,
            check=False,
            timeout=deadline - time.monotonic(),
        )
        if not done.returncode:
            return
        if done.returncode != FETCH_AGAIN or wait >= deadline - time.monotonic():
            reason = (done.stderr.strip().splitlines() or ["no reason given"])[-1]
            count = f" ({tries} tries)" if tries > 1 else ""
            raise ValueError(f"browser: {url} did not download: {reason}{count}")
        time.sleep(wait)


def check_libraries(shell: Path) -> None:
    """Refuse a shell whose shared libraries this Linux lacks, in one line with the install step; a pass is noted beside the shell, so ldd does not run again for it."""
    import shlex

    note = shell.parent / ".libraries-found"
    current_os = sys.platform
    if current_os != "linux" or note.is_file():
        return
    try:
        done = subprocess.run(
            ["ldd", str(shell)],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    lines = done.stdout.splitlines()
    missing = dict.fromkeys(
        line.split()[0] for line in lines if line.endswith("=> not found")
    )
    if not missing:
        if not done.returncode:
            with suppress(OSError):
                note.touch()
        return
    deps = shell.parent / "deb.deps"
    if deps.is_file() and shutil.which("apt-get"):
        step = (
            "Ask the user to run once: sudo apt-get update && sudo apt-get satisfy "
            f'"$(paste -sd, {shlex.quote(str(deps))})"'
        )
    else:
        step = "Ask the user to install the packages that hold them."
    raise ValueError(
        f"browser: {SHELL} cannot start, because this machine lacks {', '.join(missing)}. {step}"
    )


def install_shell(timeout: float) -> bool:
    """Download the pinned shell in a child process with a total time limit when it is missing, check its sha256, unpack it beside its folder and move it in whole, then check its libraries; True when it was installed now."""
    import tempfile
    import zipfile

    from tool_setup import SHELL_SHA256, SHELL_VERSION

    path = shell_path()
    if path.is_file():
        check_libraries(path)
        return False
    folder = path.parent.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    name = shell_platform()
    url = SHELL_URL.format(version=SHELL_VERSION, platform=name)
    with tempfile.TemporaryDirectory(dir=folder.parent) as work:
        archive, unpacked = Path(work) / "shell.zip", Path(work) / "unpacked"
        _download(url, archive, timeout)
        with archive.open("rb") as data:
            digest = hashlib.file_digest(data, "sha256").hexdigest()
        if digest != SHELL_SHA256[name]:
            raise ValueError(
                f"browser: {url} has sha256 {digest}, not the pinned {SHELL_SHA256[name]}"
            )
        with zipfile.ZipFile(archive) as bundle:
            for item in bundle.infolist():
                bundle.extract(item, unpacked)
                if mode := item.external_attr >> 16 & 0o777:
                    (unpacked / item.filename).chmod(mode)
        unpacked.rename(folder)
    check_libraries(path)
    return True


def profile_current() -> bool:
    """The AppArmor profile file lets the pinned headless shell keep its sandbox, and the kernel loaded it. Only root reads the kernel's one-file list, so this lists the folder of each loaded profile; when it cannot, the file decides."""
    try:
        if LINUX_SHELLS not in CHROME_PROFILE.read_text():
            return False
    except OSError:
        return False
    try:
        loaded = os.listdir(LOADED_PROFILES)
    except OSError:
        return True
    return any(name.startswith(f"{CHROME_PROFILE.name}.") for name in loaded)


def root_step() -> str:
    """The one-time step that lets the downloaded headless shell keep its sandbox under AppArmor; with no loader it installs the package that holds it first."""
    step = (
        f"printf '{PROFILE.format(shells=LINUX_SHELLS)}' | sudo tee {CHROME_PROFILE} >/dev/null"
        f" && sudo apparmor_parser -r {CHROME_PROFILE}"
    )
    search = os.pathsep.join((os.environ.get("PATH", os.defpath), *LOADER_FOLDERS))
    if shutil.which("apparmor_parser", path=search):
        return step
    return f"sudo apt-get update && sudo apt-get install -y apparmor && {step}"


def read_site(error: BaseException) -> str:
    """Where a Hard Eng line read bytes as text, so a decode fault names its file read or command."""
    import traceback

    if not isinstance(error, UnicodeDecodeError):
        return ""
    own = Path(__file__).parent
    frames = traceback.extract_tb(error.__traceback__)
    site = [frame for frame in frames if Path(frame.filename).parent == own][-1:]
    return "".join(
        f"; read at {Path(frame.filename).name}:{frame.lineno}: {frame.line}"
        for frame in site
    )


def drop_namespace(tool: str, folder: Path, env: dict[str, str]) -> list[str] | None:
    """Remove the checkout's agent-browser namespace folder once none of its sessions is open, and give the sessions still open; None when the tool cannot say. The tool names the folder; one that is not the namespace's own stays."""

    def ask(step: str) -> dict[str, object]:
        from process_group import run_in_group

        done = run_in_group(
            [tool, "session", step, "--json"],
            cwd=folder,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            errors="replace",
            timeout=60,
        )
        payload = json.loads(done.stdout)
        return payload.get("data") or payload

    errors = (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        subprocess.SubprocessError,
    )
    try:
        sessions = ask("list")["sessions"]
        if not isinstance(sessions, list):
            return None
        if sessions:
            return [str(name) for name in sessions]
        run = Path(str(ask("info")["socketDir"]))
    except errors:
        return None
    if run.name == "run" and run.parent.name == env.get("AGENT_BROWSER_NAMESPACE"):
        shutil.rmtree(run.parent, ignore_errors=True)
    return []


def running_commands() -> list[str] | None:
    try:
        done = subprocess.run(
            ["ps", "-axww", "-o", "command="],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def in_use(path: Path, commands: Iterable[str]) -> bool:
    forms = {f"{path}/", f"{path.resolve()}/"}
    return any(form in command for command in commands for form in forms)


def remove_old_copies(
    folder: Path,
    keep: str,
    commands: list[str],
    gone: list[Path],
    older: Callable[[str], bool] | None = None,
) -> None:
    """Remove each copy in the folder other than the kept name that no running process runs from; a link left pointing at nothing goes too."""
    if not folder.is_dir():
        return
    copies = sorted(folder.iterdir())
    for copy in copies:
        if copy.name == keep or copy.is_symlink() or not copy.is_dir():
            continue
        if older is not None and not older(copy.name):
            continue
        if not in_use(copy, commands):
            shutil.rmtree(copy, ignore_errors=True)
            gone.append(copy)
    for link in copies:
        if link.is_symlink() and not link.exists():
            link.unlink()


def _version_key(name: str) -> tuple[int, ...] | None:
    parts = name.split(".")
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _tool_version_folder(tool: str, markers: Path) -> Path | None:
    if not tool:
        return None
    from tool_setup import TOOL_VERSIONS, native_data_dir

    expected = TOOL_VERSIONS["agent-browser"]
    version = (
        native_data_dir(markers).resolve() / "installs/npm-agent-browser" / expected
    )
    path = Path(tool).resolve()
    if not path.is_relative_to(version):
        return None
    parts = path.relative_to(version).parts
    return version if parts and parts[0] in {"bin", "node_modules"} else None


def remove_old_browsers(
    tool: str, markers: Path, commands: list[str] | None = None
) -> list[Path]:
    """Every browser copy but the pinned shell and each newer shell, and every older agent-browser version in the managed store, unless a running process uses it; a newer shell belongs to a newer Hard Eng revision. Older Hard Eng revisions skip their Chrome install while their marker stands, so the markers go too."""
    from tool_setup import SHELL_VERSION

    found = running_commands() if commands is None else commands
    gone: list[Path] = []
    if found is None:
        return gone
    shell = f"{SHELL}-"
    pinned = _version_key(SHELL_VERSION) or ()

    def replaced(name: str) -> bool:
        key = _version_key(name[len(shell) :]) if name.startswith(shell) else None
        return key is None or key < pinned

    remove_old_copies(
        browsers_folder(), f"{shell}{SHELL_VERSION}", found, gone, older=replaced
    )
    if (version := _tool_version_folder(tool, markers)) and (
        current := _version_key(version.name)
    ):

        def is_older(name: str) -> bool:
            key = _version_key(name)
            return key is not None and key < current

        remove_old_copies(version.parent, version.name, found, gone, older=is_older)
    for marker in markers.glob("browser-chrome-*"):
        marker.unlink(missing_ok=True)
    return gone


def checkout_namespace(folder: Path) -> str:
    """The agent-browser namespace name that Hard Eng gives a checkout folder."""
    return "he-" + hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:10]


def checkout_namespaces(checkouts: Iterable[Path]) -> set[str]:
    return {checkout_namespace(path / ".hard-eng/browser") for path in checkouts}


def namespace_roots() -> list[Path]:
    """Every agent-browser namespaces directory on this host; AGENT_BROWSER_SOCKET_DIR seals callers to that root."""
    if sock := os.environ.get("AGENT_BROWSER_SOCKET_DIR", "").strip():
        return [Path(sock) / "namespaces"]
    roots: list[Path] = []
    if xdg := os.environ.get("XDG_RUNTIME_DIR", "").strip():
        roots.append(Path(xdg) / "agent-browser/namespaces")
    roots.append(Path.home() / ".agent-browser/namespaces")
    return roots


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    from stale_updates import alive

    return alive(pid)


def _pid_file_live(path: Path) -> bool:
    try:
        raw = path.read_text().strip()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if not raw or not raw.isdigit():
        return True
    return _pid_alive(int(raw))


def _socket_live(path: Path) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.2)
        probe.connect(str(path))
        return True
    except (PermissionError, TimeoutError):
        return True
    except OSError as error:
        return error.errno not in DEAD_SOCKET_ERRNOS
    finally:
        probe.close()


def _lock_held(path: Path) -> bool:
    import fcntl

    try:
        with path.open("r") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(handle, fcntl.LOCK_UN)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


def _run_dir_live(run_dir: Path) -> bool:
    if run_dir.is_symlink():
        return True
    if not run_dir.is_dir():
        return False
    try:
        with os.scandir(run_dir) as entries:
            for entry in entries:
                entry_path = Path(entry.path)
                if entry.name.endswith(".pid") and _pid_file_live(entry_path):
                    return True
                if entry.name.endswith(".sock") and _socket_live(entry_path):
                    return True
                if entry.name.endswith(".lock") and _lock_held(entry_path):
                    return True
    except OSError:
        return True
    return False


def _namespace_live(
    space: Path,
    match: re.Match[str],
    commands: list[str],
) -> bool:
    if match[1] and _pid_alive(int(match[1])):
        return True
    if in_use(space, commands):
        return True
    return _run_dir_live(space / "run")


def _should_remove_namespace(
    space: Path,
    match: re.Match[str],
    *,
    keep_ns: set[str],
    dead_ns: set[str],
    cutoff: float,
) -> bool:
    if space.name in keep_ns:
        return False
    if space.name in dead_ns or match[1]:
        return True
    from tidy_guards import entry_stale

    return entry_stale(space, cutoff)


def _namespace_candidates(roots: Iterable[Path]) -> list[tuple[Path, re.Match[str]]]:
    found: list[tuple[Path, re.Match[str]]] = []
    seen_roots: set[Path] = set()
    for root in roots:
        if root.is_symlink() or not root.is_dir():
            continue
        resolved = root.resolve()
        if resolved in seen_roots:
            continue
        seen_roots.add(resolved)
        with suppress(OSError):
            for entry in sorted(root.iterdir()):
                if entry.is_symlink() or not entry.is_dir():
                    continue
                if match := OWN_NAMESPACE.fullmatch(entry.name):
                    found.append((entry, match))
    return found


def remove_stale_namespaces(
    keep_checkouts: Iterable[Path],
    *,
    dead_checkouts: Iterable[Path] = (),
    commands: list[str] | None = None,
) -> list[Path]:
    """Remove Hard Eng `he-*` namespaces of removed checkouts, dead test workers or stale (>24h) idle leftovers; never remove live sessions, staying checkouts of this repository, recent namespaces, symlinks or non-Hard-Eng folders."""
    candidates = _namespace_candidates(namespace_roots())
    if not candidates:
        return []
    keep_ns = checkout_namespaces(keep_checkouts)
    dead_ns = checkout_namespaces(dead_checkouts)
    cutoff = time.time() - NAMESPACE_IDLE_SECONDS
    due = [
        (space, match)
        for space, match in candidates
        if _should_remove_namespace(
            space, match, keep_ns=keep_ns, dead_ns=dead_ns, cutoff=cutoff
        )
    ]
    if not due:
        return []
    found_commands = running_commands() if commands is None else commands
    if found_commands is None:
        return []
    gone: list[Path] = []
    for space, match in due:
        if _namespace_live(space, match, found_commands):
            continue
        shutil.rmtree(space, ignore_errors=True)
        if not space.exists():
            gone.append(space)
    return gone
