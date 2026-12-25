"""Provision current native tools before concurrent gate execution."""

import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import IO

from bun_reach import (
    bun_node,
    bun_tests_batch,
    install_launcher,
    link_bun_outside_mise,
    report_start,
    restart_from_cache,
    shared_lock,
    unmark_tools,
    without_store_bun,
)
from fallow_report import native_scanner_command, partial_required_scan
from gate_config import Gate, Group
from project_files import SANDBOX_UV_TOOLS, parallel_map, shared_tool_folder
from project_setup import package_script_invocation

RELEASE_AGE_SECONDS = 2 * 24 * 60 * 60
KEPT_OTHER_VERSIONS = 2
# Released code before the pins keeps only npm's newest mise in "mise-launcher".
LAUNCHER_FOLDER = "pinned-mise-launcher"
LOCAL_STORAGE = "shared"
UV_LOST_SCANNER = " was not found in the cache and you require "
TOOL_VERSION_SUFFIX = re.compile(r"@[^@/]+$")
MISSING_MODULE_NAME = re.compile(r"Cannot find module '([^']+)'")
# mise names each tool that no config file lists; Hard Eng runs it with no config on purpose.
ACTIVATION_NOTE = re.compile(
    r"(?m)^mise WARN .* installed but not activated .*\n"
    r"(?:To install and activate, run:\n(?: +mise use .*\n)*)?"
)

NATIVE_SCANNERS = {"dart-decimate": "dart-decimate", "react-doctor": "React Doctor"}
PACKAGES = {
    "uv": "uv",
    "gitleaks": "aqua:gitleaks/gitleaks",
    "osv-scanner": "aqua:google/osv-scanner",
    "actionlint": "aqua:rhysd/actionlint",
    "shellcheck": "aqua:koalaman/shellcheck",
    "trivy": "aqua:aquasecurity/trivy",
    "biome": "npm:@biomejs/biome",
    "tsc": "npm:typescript",
    "tsgo": "npm:@typescript/native-preview",
    "fallow": "npm:fallow",
    "dart-decimate": "npm:dart-decimate",
    "react-doctor": "npm:react-doctor",
    "jscpd": "npm:jscpd",
    "lhci": "npm:@lhci/cli",
    "k6": "aqua:grafana/k6",
    "agent-browser": "npm:agent-browser",
    "deno": "deno",
    "stryker": "npm:@stryker-mutator/core",
}
MANAGED_PYTHON_SCANNERS = {"ruff", "pyrefly", "vulture", "semgrep", "zizmor", "poetry"}
UVX_TOOLS = MANAGED_PYTHON_SCANNERS | {"skylos"}
TOOL_VERSIONS: dict[str, str] = {
    "actionlint": "1.7.12",
    "agent-browser": "0.45.1",
    "appwrite-cli": "29.0.1",
    "biome": "2.6.12",
    "bun": "1.5.0",
    "dart-decimate": "0.0.82",
    "deno": "2.9.10",
    "fallow": "3.59.1",
    "gitleaks": "8.30.1",
    "jscpd": "5.4.4",
    "k6": "2.4.0",
    "lhci": "0.18.0",
    "mcp-server-appwrite": "3.2.1",
    "mise": "2026.12.15",
    "osv-scanner": "2.8.1",
    "poetry": "2.5.3",
    "pyrefly": "1.5.3",
    "react-doctor": "0.9.23",
    "ruff": "0.17.8",
    "semgrep": "1.187.0",
    "shellcheck": "0.12.0",
    "skylos": "5.13.0",
    "stryker": "10.2.0",
    "supabase": "3.8.0",
    "trivy": "0.77.0",
    "tsc": "7.1.2",
    "tsgo": "7.0.0-dev.20260707.2",
    "uv": "0.14.0",
    "vulture": "2.16",
    "zizmor": "1.33.1",
}
SHELL_VERSION = "159.0.8154.112"
SHELL_SHA256 = {
    "linux64": "698e182d4e1144476a76e1453057a7cd8b4a5532270ff8813942df620b02a802",
    "linux-arm64": "c9133d3f2ab193c266b6b5611e65d30813c8168896e15d00440df4030757bd00",
    "mac-arm64": "8f64b835cbc04ab0a6f6cf014fcf5b1acd97bc386045e96d5e3d8fddc9714a54",
    "mac-x64": "07deeee4d25bd2e561f7c5c215dd777e0d691f2088956f73d473323a8d3075a8",
}
ROLE_TOOLS: dict[str, dict[str, tuple[str, ...]]] = {
    "python": {
        "format": ("ruff", "format"),
        "lint": ("ruff", "check"),
        "complexity": ("ruff", "check"),
        "annotations": ("ruff", "check"),
        "types": ("pyrefly", "check"),
        "dead-code": ("vulture",),
    },
    "javascript": {
        "format-lint": ("biome", "ci"),
        "focused-tests": ("biome", "lint"),
        "typing-style": ("biome", "lint"),
        "types": ("tsc",),
        "dead-code-duplicates": ("fallow",),
    },
    "dart": {"format": ("dart", "format"), "types": ("dart", "analyze")},
    "swift": {"format-lint": ("swift", "format", "lint")},
    "deno": {
        "lockfiles": ("deno", "install"),
        "format": ("deno", "fmt"),
        "lint": ("deno", "lint"),
        "types": ("deno", "check"),
        "typing-style": ("biome", "lint"),
        "vulnerabilities": ("deno", "audit"),
    },
    "shared": {
        "workflows": ("actionlint",),
        "ci-security": ("zizmor",),
        "shell": ("shellcheck",),
    },
}
# Vulture cannot see a route or a model field that a framework calls; uvx installs this scanner, which fails on a finding only with its flag.
OTHER_ROLE_TOOLS: dict[tuple[str, str], tuple[tuple[str, ...], str]] = {
    ("python", "dead-code"): (("uvx", "skylos"), "--strict"),
    ("javascript", "types"): (("tsgo",), ""),
}
# The platform package installs without the npm-only preinstall of @jdxcode/mise.
_ARCH = {"aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}
_MACHINE = platform.machine().lower()
MISE_PACKAGE = f"@jdxcode/mise-{sys.platform}-{_ARCH.get(_MACHINE, _MACHINE)}"
MISE_BINARY = Path("node_modules", MISE_PACKAGE, "bin/mise")
CHECKOUT = Path(__file__).resolve().parents[1]
TOOL_OWNER = "HARD_ENG_TOOL_OWNER"
DART_CACHE = "HARD_ENG_DART_CACHE"
RESTARTED = "HARD_ENG_RESTARTED"
HELD: list[IO[str]] = []
NOT_INSTALLED = (
    "Tools are not installed yet and cannot be fetched now: {error}. "
    "Connect once or run the full check (`python3 .hooks/hard-eng.py check`; during a build, `python3 .hooks/hard-eng.py check --plan-stage Ready`) to install them."
)


def quick_mode() -> bool:
    return "--quick" in sys.argv


def yaml_python(
    *arguments: str, options: tuple[str, ...] = (), requirement: str = "pyyaml"
) -> list[str]:
    command = ["uv", "run", *options, "--no-project", "--with", requirement, "--python"]
    return [*command, sys.executable, "python", *arguments]


def ensure_python_runtime(*, options: tuple[str, ...] = ()) -> None:
    if restarted := os.environ.pop(RESTARTED, None):
        report_start(restarted)
        # uv run set VIRTUAL_ENV to its throwaway; Poetry would sync and run gates there.
        os.environ.pop("VIRTUAL_ENV", None)
    if importlib.util.find_spec("yaml") is None:
        try:
            if "--offline" not in options:
                # Returns when uv could not start the program; then ask the index.
                restart_from_cache(options, RESTARTED)
            os.environ[RESTARTED] = "1"
            os.execvp("uv", yaml_python(*sys.argv, options=options))
        except FileNotFoundError as error:
            raise FileNotFoundError(
                "uv is not on PATH; Hard Eng needs it. Install uv, then run again."
            ) from error


def require_role_tool(language: str, gate: Gate, command: list[str]) -> None:
    """A required check that writes no report proves itself only by the tool it names."""
    role = str(gate.get("role"))
    tool = ROLE_TOOLS.get(language, {}).get(role)
    if tool is None:
        return
    words = [
        Path(word.strip("'\"();")).name.split("@", 1)[0]
        for word in " ".join(command).split()
    ]
    other, flag = OTHER_ROLE_TOOLS.get((language, role), (tool, ""))
    if not any(
        tuple(words[at : at + len(accepted)]) == accepted
        for accepted in (tool, *([other] if not flag or flag in words else []))
        for at in range(len(words))
    ):
        raise ValueError(
            f"{gate['name']}: the {gate['role']} check must run `{' '.join(tool)}`; "
            f"this command does not name it: {' '.join(gate['command'])}"
        )
    required = (language, role) == ("javascript", "dead-code-duplicates")
    if required and (problem := partial_required_scan(command, words)):
        raise ValueError(f"{gate['name']}: the {role} check must run {problem}")


def package_spec(name: str) -> str:
    return f"{PACKAGES[name]}@{TOOL_VERSIONS[name]}"


def uvx_scanner(command: list[str]) -> list[str]:
    """A bare or `@latest` `uvx ruff …` gate runs like `ruff …`; a version the gate names stays."""
    tool = command[1] if len(command) > 1 and command[0] == "uvx" else ""
    name = tool.removesuffix("@latest")
    if name in UVX_TOOLS:
        return [name, *command[2:]]
    return command


def release_cutoff(now: datetime | None = None) -> str:
    """Newest release time uvx may use, floored to the UTC day so uv's cache stays warm."""
    moment = (now or datetime.now(UTC)) - timedelta(seconds=RELEASE_AGE_SECONDS)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def scanner_uv_cache() -> Path:
    return shared_tool_folder() / "uv-cache"


def scanner_uv_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Point managed uvx scanners at Hard Eng's prunable cache outside CI; a relative cache is the check's own, not each package's."""
    environment = dict(os.environ if base is None else base)
    if "CI" not in environment and "UV_CACHE_DIR" not in environment:
        environment["UV_CACHE_DIR"] = str(scanner_uv_cache())
    elif cache := environment.get("UV_CACHE_DIR"):
        environment["UV_CACHE_DIR"] = str(Path(cache).absolute())
    return environment


def command_uv_env(
    command: list[str],
    base: Mapping[str, str] | None = None,
    *,
    directory: Path | None = None,
) -> dict[str, str] | None:
    environment = os.environ if base is None else base
    if directory is not None and SANDBOX_UV_TOOLS in environment:
        from sandbox_uv_cache import cache_environment

        return cache_environment(command, directory, environment)
    if command[:1] == ["uvx"]:
        return scanner_uv_env(base)
    return None if base is None else dict(base)


def managed_command(command: list[str], directory: Path | None = None) -> list[str]:
    command = uvx_scanner(command)
    if directory is not None:
        from python_setup import with_entry_points

        command = with_entry_points(
            managed_scanner_command(command, directory), directory
        )
    if command[0] in UVX_TOOLS:
        offline = ["--offline"] if quick_mode() else []
        tool = f"{command[0]}@{TOOL_VERSIONS[command[0]]}"
        if command[0] == "poetry" and SANDBOX_UV_TOOLS in os.environ:
            from sandbox_uv_cache import uvx_cache_options

            offline += uvx_cache_options(os.environ)
        return ["uvx", *offline, tool, *command[1:]]
    if command[:2] == ["dart", "analyze"] and not any(
        argument == "--cache" or argument.startswith("--cache=")
        for argument in command[2:]
    ):
        cache = os.environ.get(DART_CACHE)
        if cache:
            return ["dart", "analyze", f"--cache={cache}", *command[2:]]
    return command


def managed_scanner_command(command: list[str], directory: Path) -> list[str]:
    """Keep supported scanner arguments without a stale package-local binary."""
    arguments, resolved = package_script_invocation(command, directory)
    invocation = native_scanner_command(arguments)
    if invocation is not None:
        scanner = (
            "Fallow" if invocation[0] == "fallow" else NATIVE_SCANNERS[invocation[0]]
        )
        if resolved.resolve() != directory.resolve():
            raise ValueError(
                f"Configure the {scanner} gate in its explicit package directory"
            )
        if any(value in arguments for value in ("&&", "||", ";", "|", ">", "2>")):
            label = "Fallow audit" if scanner == "Fallow" else scanner
            raise ValueError(
                f"{label} must be one native invocation with its arguments"
            )
        return invocation
    return command


def gate_scanner(group: Group, gate: Gate, scanner: str | None) -> str | None:
    scanner = {
        "secrets-files": "gitleaks",
        "secrets-history": "gitleaks",
        "security": "semgrep",
        "vulnerabilities": "osv",
        "freshness": "freshness",
        "container-vulnerabilities": "osv-image",
        "react": "react-doctor",
        "deployment": "trivy",
    }.get(gate.get("role", ""), scanner)
    if (
        gate.get("role") == "vulnerabilities"
        and gate.get("command")
        and Path(gate["command"][0]).name == "deno"
        and "audit" in gate["command"][1:]
    ):
        return "deno-audit"
    return {
        ("python", "imports"): "import-linter",
        ("python", "dependencies"): "deptry",
        ("python", "duplicates"): "jscpd",
        ("swift", "duplicates"): "jscpd",
        ("deno", "duplicates"): "jscpd",
        ("deno", "vulnerabilities"): "deno-audit",
        ("dart", "dead-code-duplicates"): "dart-decimate",
        ("javascript", "dead-code-duplicates"): "fallow",
    }.get((group.get("language", ""), gate.get("role", "")), scanner)


def _uv_from_mise() -> bool:
    mise_data = os.environ.get("MISE_DATA_DIR")
    if not mise_data or not (
        "__MISE_DIFF" in os.environ or os.environ.get("CI") == "true"
    ):
        return False
    uv = shutil.which("uv")
    return uv is not None and Path(uv).resolve().is_relative_to(
        Path(mise_data).resolve()
    )


def _group_executables(root: Path, groups: list[Group]) -> tuple[set[str], set[str]]:
    commands = []
    for group in groups:
        directory = root / group["path"]
        for gate in group["checks"]:
            command = managed_scanner_command(gate["command"], directory)
            commands.append(
                uvx_scanner(package_script_invocation(command, directory)[0])
            )
    first = {command[0] for command in commands}
    executables = set(first)
    if executables & UVX_TOOLS:
        executables.add("uv")
    executables.update(
        argument
        for command in commands
        for argument in command[1:]
        if argument in PACKAGES
    )
    return first, executables


def required_native_packages(root: Path, groups: list[Group]) -> list[str]:
    _, executables = _group_executables(root, groups)
    executables.discard("uv")
    native = sorted(package_spec(name) for name in executables & PACKAGES.keys())
    return native + bun_tests_batch(groups)


def provision_tools(
    root: Path,
    groups: list[Group],
    timeout: float,
    *,
    offline: bool | None = None,
) -> None:
    targets = None
    quick = quick_mode() if offline is None else offline
    if quick and SANDBOX_UV_TOOLS in os.environ:
        from sandbox_uv_cache import gate_tool_inventory

        first, executables, targets = gate_tool_inventory(root, groups)
    else:
        first, executables = _group_executables(root, groups)
    if "uv" in executables and _uv_from_mise():
        executables.discard("uv")
    selected = sorted(package_spec(name) for name in executables & PACKAGES.keys())
    selected += bun_tests_batch(groups)
    if selected and offline is not None:
        provision_batch(selected, timeout, offline=offline)
    elif selected:
        provision_batch(selected, timeout)
    if targets is not None:
        from sandbox_uv_cache import warm_gate_tools

        warm_gate_tools(targets, timeout)
    elif quick and (names := sorted(first & UVX_TOOLS)):
        warm_scanner_cache(names, timeout)


def warm_scanner_cache(names: list[str], timeout: float) -> None:
    environment = scanner_uv_env()
    cache = environment.get("UV_CACHE_DIR")
    stamps = (Path(cache) if cache else scanner_uv_cache()) / "hard-eng-warmed"
    parallel_map(
        lambda name: warm_tool_version(
            f"{name}@{TOOL_VERSIONS[name]}", environment, timeout, stamps
        ),
        names,
    )


def warm_tool_version(
    tool: str,
    environment: dict[str, str],
    timeout: float,
    stamps: Path | None,
    directory: Path | None = None,
) -> None:
    stamp = stamps / tool if stamps is not None else None
    if stamp is not None and stamp.exists():
        return
    for flags in (("--offline",),) if directory is not None else (("--offline",), ()):
        try:
            subprocess.run(
                ["uvx", *flags, tool, "--version"],
                cwd=directory,
                capture_output=True,
                timeout=timeout,
                check=True,
                env=environment,
            )
        except (subprocess.SubprocessError, OSError):
            continue
        if stamp is not None:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.touch()
        return
    raise ValueError(NOT_INSTALLED.format(error=f"{tool} could not be run"))


def persistent_tool_folder() -> Path:
    if custom := os.environ.get("HARD_ENG_TOOLS_DIR"):
        return Path(custom)
    if runner_temp := os.environ.get("RUNNER_TEMP"):
        temp = Path(runner_temp).resolve()
        for key in ("MISE_STATE_DIR", "MISE_DATA_DIR", "MISE_CACHE_DIR"):
            if (val := os.environ.get(key)) and not Path(val).resolve().is_relative_to(
                temp
            ):
                return Path(val) / "hard-eng"
    return shared_tool_folder()


def install_folder(package: str) -> str:
    """The folder that mise installs a tool in, below `installs`."""
    return package.replace(":", "-").replace("/", "-").replace("@", "")


def tool_name(tool: str) -> str:
    """The tool without its version, as mise names it."""
    return TOOL_VERSION_SUFFIX.sub("", tool)


def tool_storage(shared: Path) -> Path:
    return shared if "RUNNER_TEMP" in os.environ else shared / LOCAL_STORAGE


def native_data_dir(shared: Path) -> Path:
    for key in ("HARD_ENG_NATIVE_DATA_DIR", "MISE_DATA_DIR"):
        if value := os.environ.get(key, "").strip():
            return Path(value)
    return tool_storage(shared) / "mise/data"


def provision_batch(
    batch: list[str], timeout: float, offline: bool | None = None
) -> None:
    shared, persistent = shared_tool_folder(), persistent_tool_folder()
    # Checkouts on other Hard Eng revisions rewrite these files while this one runs.
    storage = tool_storage(shared)
    if storage != shared:
        _hold_storage(shared, storage)
    launchers = (persistent if persistent != shared else storage) / LAUNCHER_FOLDER
    environment = os.environ.copy()
    environment.setdefault("MISE_CACHE_DIR", str(storage / "mise/cache"))
    environment.setdefault("MISE_STATE_DIR", str(storage / "mise/state"))
    environment.setdefault("BUN_INSTALL_CACHE_DIR", str(shared / "bun/cache"))
    environment["MISE_DATA_DIR"] = str(native_data_dir(shared))
    used = (install_folder(tool_name(spec)) for spec in batch)
    unmark_tools(environment["MISE_DATA_DIR"], used)
    bun_node(storage, environment)
    if shutil.which("gh"):
        cmd = 'gh auth token --hostname "$MISE_CREDENTIAL_HOST"'
        environment.setdefault("MISE_GITHUB_CREDENTIAL_COMMAND", cmd)
    if quick_mode() if offline is None else offline:
        try:
            if use_installed_tools(batch, storage, environment, timeout, launchers):
                return
            print("Install missing native tools: " + ", ".join(batch), flush=True)
            provision_pinned(
                batch, storage, environment, timeout, launchers, try_offline=False
            )
        except (subprocess.SubprocessError, OSError, ValueError) as error:
            raise ValueError(NOT_INSTALLED.format(error=error)) from error
        return
    print("Prepare native tools: " + ", ".join(batch), flush=True)
    provision_pinned(batch, storage, environment, timeout, launchers)
    print_started(batch)


def print_started(batch: list[str]) -> None:
    """The version and the path of each native tool that the check just prepared; the setup proved that the path holds this version."""
    names = {f"{pack}@{TOOL_VERSIONS[name]}": name for name, pack in PACKAGES.items()}
    for spec in batch:
        if (name := names.get(spec)) and (path := shutil.which(name)):
            print(f"Tool: {name} {TOOL_VERSIONS[name]} at {path}", flush=True)


def _flock(handle: IO[str], exclusive: bool = False, nonblock: bool = False) -> bool:
    import fcntl

    mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
    try:
        fcntl.flock(handle, mode | (fcntl.LOCK_NB if nonblock else 0))
    except BlockingIOError:
        return False
    return True


def _hold_storage(shared: Path, storage: Path) -> None:
    if not HELD:
        snapshot, _, owner = os.environ.get(TOOL_OWNER, "").partition(os.pathsep)
        checkout = Path(owner) if snapshot == str(CHECKOUT) else CHECKOUT
        storage.mkdir(parents=True, exist_ok=True)
        prune_tool_versions(storage)
        lock = (storage / "use.lock").open("a")
        if not _flock(lock, nonblock=True):
            wait = "Waiting for a prune of the shared tool folder to end."
            print(wait, file=sys.stderr, flush=True)
            _flock(lock)
        HELD.append(lock)
        prune_checkouts(shared / "checkouts", checkout)


def checkout_storage(shared: Path) -> Path:
    """One shared local tool store held until exit; legacy per-checkout copies are pruned."""
    storage = shared / LOCAL_STORAGE
    _hold_storage(shared, storage)
    return storage


def _ours(tool: Path, storage: Path | None) -> bool:
    """A link out of the store leads to files that are not Hard Eng's; a caller that names the folder has checked it."""
    return not tool.is_symlink() and (
        storage is None or tool.resolve().is_relative_to(storage.resolve())
    )


def prune_tool_versions(storage: Path, installs: Path | None = None) -> None:
    """Drop installed tool versions that the table no longer names when no check holds the shared store."""
    bound = storage if installs is None else None
    installs = installs or storage / "mise/data/installs"
    if not installs.is_dir():
        return
    pinned = set(TOOL_VERSIONS.values())
    with (storage / "use.lock").open("a") as lock:
        if not _flock(lock, exclusive=True, nonblock=True):
            return
        for tool in installs.iterdir():
            if not tool.is_dir():
                continue
            entries = list(tool.iterdir())
            if not any(entry.name in pinned for entry in entries):
                continue
            installed = [
                entry for entry in entries if entry.is_dir() and not entry.is_symlink()
            ]
            old = unneeded_versions(installed, pinned)
            for entry in old if old and _ours(tool, bound) else ():
                shutil.rmtree(entry, ignore_errors=True)
            for entry in entries:
                if entry.is_symlink() and not entry.exists() and _ours(tool, bound):
                    entry.unlink()


def unneeded_versions(installed: list[Path], pinned: set[str]) -> list[Path]:
    """Checkouts on other Hard Eng revisions run other pins, so the newest installs stay too."""
    others = sorted(
        (path for path in installed if path.name not in pinned),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    return others[KEPT_OTHER_VERSIONS:]


def prune_checkouts(checkouts: Path, current: Path | None = None) -> None:
    """Drop legacy per-checkout tool folders of deleted or migrated checkouts that no running check holds."""
    if not checkouts.is_dir():
        return
    migrated = current.resolve() if current is not None else None
    for path in checkouts.iterdir():
        try:
            owner = Path((path / "checkout").read_text())
            keep = owner.exists() and (migrated is None or owner.resolve() != migrated)
        except OSError:
            continue
        if keep:
            continue
        try:
            lock = (path / "lock").open("a")
        except FileNotFoundError:
            continue
        with lock:
            if not _flock(lock, exclusive=True, nonblock=True):
                continue
            shutil.rmtree(path, ignore_errors=True)


def pinned_launcher(launchers: Path) -> Path | None:
    path = launchers / TOOL_VERSIONS["mise"]
    return path if (path / MISE_BINARY).is_file() else None


@contextmanager
def held_launcher(launchers: Path) -> Generator[Path | None]:
    """Hold LOCK_SH on the pinned mise launcher so pruning cannot drop it."""
    for _ in range(2):
        launcher = pinned_launcher(launchers)
        if launcher is None:
            yield None
            return
        launchers.mkdir(parents=True, exist_ok=True)
        with shared_lock(launchers / f"{launcher.name}.lock"):
            if (launcher / MISE_BINARY).is_file():
                yield launcher
                return
    yield None


VERSION_ARGS = {"k6": "version"}


def pinned_folder(installs: Path, spec: str) -> Path | None:
    name, sep, version = spec.rpartition("@")
    if not sep or not version or version == "latest":
        return None
    folder = installs / install_folder(name) / version
    return folder if folder.is_dir() else None


def _resolve_offline(
    batch: list[str],
    executable: Path,
    storage: Path,
    environment: dict[str, str],
    timeout: float,
    *,
    all_tools: bool = False,
) -> bool:
    data_directory = Path(environment["MISE_DATA_DIR"])
    installs = data_directory / "installs"
    if all_tools and not (batch and all(pinned_folder(installs, s) for s in batch)):
        return False
    prefix = (
        ["env", "MISE_NPM_PACKAGE_MANAGER=bun", "MISE_OFFLINE=1", "mise"]
        if all_tools
        else [str(executable)]
    )
    result = subprocess.run(
        [*prefix, "--no-config", "env", "--json", *batch],
        cwd=storage,
        text=True,
        timeout=timeout,
        capture_output=True,
        check=False,
        env={
            **environment,
            "MISE_OFFLINE": "1",
            "MISE_NPM_PACKAGE_MANAGER": "bun",
            "MISE_FETCH_REMOTE_VERSIONS_CACHE": "1h",
        },
    )
    if result.returncode != 0 or "Failed to resolve tool version" in result.stderr:
        return False
    try:
        paths = parsed_tool_paths(result.stdout, data_directory)
    except (ValueError, TypeError):
        return False
    if all_tools and (
        len(paths) < len(batch) or not all(Path(path).is_dir() for path in paths)
    ):
        return False
    previous_path = os.environ["PATH"]
    os.environ["PATH"] = os.pathsep.join([*without_store_bun(paths), previous_path])
    if not broken_tools(
        batch, data_directory, timeout, all_tools=all_tools or bool(paths)
    ):
        return True
    os.environ["PATH"] = previous_path
    return False


def use_installed_tools(
    batch: list[str],
    storage: Path,
    environment: dict[str, str],
    timeout: float,
    launchers: Path | None = None,
) -> bool:
    """Resolve already-installed tool versions without any network request."""
    with held_launcher(launchers or storage / LAUNCHER_FOLDER) as launcher:
        if launcher is None:
            return False
        storage.mkdir(parents=True, exist_ok=True)
        with (storage / "install.lock").open("a") as install:
            _flock(install)
            return _resolve_offline(
                batch, launcher / MISE_BINARY, storage, environment, timeout
            )


def _installed_version(executable: Path, resolved: Path, data: Path) -> str:
    parts = resolved.relative_to(data).parts
    if len(parts) > 3 and parts[0] == "installs":
        return parts[2]
    return executable.parents[1].resolve().name


def broken_tools(
    batch: list[str], data_directory: Path, timeout: float, *, all_tools: bool = False
) -> dict[str, tuple[str, str]]:
    """Each installed tool that fails its version check, mapped to `(version, reason)`."""
    names = {spec: name for name, spec in PACKAGES.items()}
    resolved_data = data_directory.resolve()
    probes = {}
    broken: dict[str, tuple[str, str]] = {}
    for tool in batch:
        if not (name := names.get(tool_name(tool))):
            continue
        executable = shutil.which(name)
        resolved = Path(executable).resolve() if executable else None
        if executable and resolved and resolved.is_relative_to(resolved_data):
            version = _installed_version(Path(executable), resolved, resolved_data)
            try:
                if name == "agent-browser":
                    from browser_engine import native_browser_within

                    executable = native_browser_within(executable, resolved_data)
                proc = subprocess.Popen(
                    [executable, VERSION_ARGS.get(name, "--version")],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                probes[tool] = (name, version, proc)
            except OSError as error:
                broken[tool] = version, f"tool install broken: {name} {version} {error}"
        elif all_tools:
            broken[tool] = (tool.rpartition("@")[2], f"tool install missing: {name}")
    for tool, (name, version, probe) in probes.items():
        try:
            _, error = probe.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            from gate_times import drained

            probe.kill()
            error = drained(probe)[1] + "\nno answer to --version"
        if probe.returncode == 0:
            continue
        reason = (
            f"missing {m[1]}"
            if (m := MISSING_MODULE_NAME.search(error))
            else (error.strip().splitlines() or [f"exit code {probe.returncode}"])[-1]
        )
        broken[tool] = (version, f"tool install broken: {name} {version} {reason}")
    return broken


GITHUB_DENIED = "403 Forbidden) for url (https://api.github.com/repos/"


def run_mise(
    command: list[str],
    arguments: list[str],
    storage: Path,
    environment: dict[str, str],
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*command, *arguments],
        # The project's packageManager pin would otherwise pick the Bun mise drives.
        cwd=storage,
        text=True,
        timeout=timeout,
        capture_output=True,
        check=False,
        env={
            **environment,
            "MISE_FETCH_REMOTE_VERSIONS_CACHE": "0s"
            if arguments[0] == "install"
            else "1h",
        },
    )
    result.stderr = ACTIVATION_NOTE.sub("", result.stderr)
    return result


def provision_pinned(
    batch: list[str],
    storage: Path,
    environment: dict[str, str],
    timeout: float,
    launchers: Path | None = None,
    *,
    try_offline: bool = True,
) -> None:
    with mise_launcher(
        launchers or storage / LAUNCHER_FOLDER, environment, timeout
    ) as mise:
        storage.mkdir(parents=True, exist_ok=True)
        with (storage / "install.lock").open("a") as install:
            _flock(install, exclusive=True)
            _install_and_export(
                batch, storage, environment, mise, timeout, try_offline=try_offline
            )


def _install_and_export(
    batch: list[str],
    storage: Path,
    environment: dict[str, str],
    mise: Path,
    timeout: float,
    *,
    try_offline: bool = True,
) -> None:
    environment["PATH"] = os.pathsep.join(
        [str(mise.parent), environment.get("PATH", os.defpath)]
    )
    link_bun_outside_mise(storage, environment)
    data_directory = Path(environment["MISE_DATA_DIR"])
    if try_offline and _resolve_offline(
        batch, mise, storage, environment, timeout, all_tools=True
    ):
        return
    command = [
        "env",
        "MISE_NPM_PACKAGE_MANAGER=bun",
        "MISE_PREFER_OFFLINE=false",
        "MISE_USE_VERSIONS_HOST=false",
        "mise",
        "--no-config",
    ]
    for arguments in (["install", *batch], ["env", "--json", *batch]):
        result = run_mise(command, arguments, storage, environment, timeout)
        if arguments[0] == "install" and GITHUB_DENIED in result.stderr:
            # A cloud GitHub proxy refuses other repositories' release lists; mise's host mirrors them.
            command[3] = "MISE_USE_VERSIONS_HOST=true"
            result = run_mise(command, arguments, storage, environment, timeout)
        print(result.stderr, file=sys.stderr, end="")
        result.check_returncode()
        if "Failed to resolve tool version" in result.stderr:
            raise ValueError("Tool versions could not be resolved; retry provisioning")
    exported = export_tool_paths(result.stdout, data_directory)
    broken = broken_tools(batch, data_directory, timeout, all_tools=bool(exported))
    if not broken:
        return
    print(
        "Reinstall: " + "; ".join(reason for _, reason in broken.values()),
        file=sys.stderr,
        flush=True,
    )
    remove = [f"{tool_name(tool)}@{version}" for tool, (version, _) in broken.items()]
    retry = list(broken)
    for arguments in (
        ["uninstall", *remove],
        ["install", *retry],
        ["env", "--json", *retry],
    ):
        result = run_mise(command, arguments, storage, environment, timeout)
        print(result.stderr, file=sys.stderr, end="")
        result.check_returncode()
    exported = export_tool_paths(result.stdout, data_directory)
    broken = broken_tools(retry, data_directory, timeout, all_tools=bool(exported))
    if broken:
        raise ValueError("; ".join(reason for _, reason in broken.values()))


def replace_file(
    target: Path,
    content: bytes | str,
    mode: int | None = None,
    *,
    follow_symlink: bool = False,
) -> None:
    """Swap in the whole file atomically via mkstemp so readers never see partial writes."""
    data = content.encode() if isinstance(content, str) else content
    target.parent.mkdir(parents=True, exist_ok=True)
    if follow_symlink and target.is_symlink():
        target.write_bytes(data)
        return
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}-", dir=target.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(data)
        if mode is not None:
            os.chmod(temporary, mode)
        elif target.exists() and not target.is_symlink():
            shutil.copymode(target, temporary)
        else:
            os.chmod(temporary, 0o644)
        Path(temporary).replace(target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def parsed_tool_paths(output: str, data_directory: Path) -> list[str]:
    environment = json.loads(output)
    if not isinstance(environment, dict) or not isinstance(
        environment.get("PATH"), str
    ):
        raise TypeError("Native tool setup did not return an executable PATH")
    resolved_data = data_directory.resolve()
    return [
        str(resolved)
        for path in environment["PATH"].split(os.pathsep)
        if (resolved := Path(path).resolve()).is_relative_to(resolved_data)
        and resolved.parts[-2:] != ("node_modules", ".bin")
    ]


def export_tool_paths(output: str, data_directory: Path) -> list[str]:
    tool_paths = parsed_tool_paths(output, data_directory)
    added = without_store_bun(tool_paths)
    os.environ["PATH"] = os.pathsep.join([*added, os.environ["PATH"]])
    return tool_paths


@contextmanager
def mise_launcher(
    launchers: Path, environment: dict[str, str], timeout: float
) -> Generator[Path]:
    """Yield the pinned mise, installed once and held while used."""
    if shutil.which("bun", path=environment.get("PATH")) is None:
        raise ValueError(
            "Hard Eng installs its tools with Bun: install Bun, or in CI add an "
            "oven-sh/setup-bun step before the check"
        )
    launchers.mkdir(parents=True, exist_ok=True)
    version = TOOL_VERSIONS["mise"]
    installation = launchers / version
    with shared_lock(launchers / f"{version}.lock"):
        with (launchers / "install.lock").open("a") as install:
            if _flock(install, True, (installation / MISE_BINARY).is_file()):
                if not (installation / MISE_BINARY).is_file():
                    shutil.rmtree(installation, ignore_errors=True)
                    install_launcher(installation, environment, timeout)
                prune_launchers(launchers, version)
        yield installation / MISE_BINARY


def prune_launchers(launchers: Path, current: str) -> None:
    """Under the install lock, drop interrupted installs and unheld versions past those kept."""
    versions: list[Path] = []
    for path in launchers.iterdir():
        if path.name.startswith(".staging-"):
            shutil.rmtree(path, ignore_errors=True)
        elif path.is_dir():
            versions.append(path)
    for path in unneeded_versions(versions, {current}):
        with (launchers / f"{path.name}.lock").open("a") as lock:
            if not _flock(lock, exclusive=True, nonblock=True):
                continue
            shutil.rmtree(path, ignore_errors=True)
            (launchers / f"{path.name}.lock").unlink()
