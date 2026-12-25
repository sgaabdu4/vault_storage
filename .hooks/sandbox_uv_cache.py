import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

from gate_config import Group
from project_files import (
    SANDBOX_UV_CACHE,
    SANDBOX_UV_FOLDER,
    SANDBOX_UV_TOOLS,
)

UV_SHORT_VALUES = frozenset({"-C", "-P", "-f", "-i", "-p", "-w"})
SIMPLE_SHELL_COMMAND = re.compile(r"[\w./@:=+,% \t-]+")


def start_check(workspace: Path, *, bootstrap_only: bool = False) -> None:
    from tool_setup import ensure_python_runtime

    missing = importlib.util.find_spec("yaml") is None
    options = (
        prepare_sandbox_uv_cache(workspace, bootstrap=missing)
        if missing or not bootstrap_only
        else ()
    )
    ensure_python_runtime(options=options)


def link_uv_cache(
    source: Path,
    target: Path,
    *,
    descend: bool,
) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for entry in source.iterdir():
        if entry.name.startswith(".") or entry.suffix == ".lock":
            continue
        destination = target / entry.name
        try:
            if descend and not entry.is_symlink() and entry.is_dir():
                if entry.name == "src":
                    copy_cache_directory(entry, destination)
                else:
                    link_uv_cache(entry, destination, descend=True)
            else:
                seed_link(entry, destination)
        except (FileExistsError, FileNotFoundError):
            continue


def copy_cache_directory(source: Path, destination: Path) -> None:
    if destination.exists():
        return
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        copy = Path(temporary) / destination.name
        shutil.copytree(source, copy, symlinks=True)
        try:
            copy.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise


def seed_link(source: Path, destination: Path) -> None:
    try:
        destination.symlink_to(source)
    except FileExistsError:
        if destination.is_symlink() and not destination.exists() and source.exists():
            with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
                replacement = Path(temporary) / destination.name
                replacement.symlink_to(source)
                replacement.replace(destination)


def seed_yaml_cache(source: Path, cache: Path) -> None:
    for bucket in source.glob("*"):
        if bucket.name.startswith("files-"):
            link_uv_cache(bucket, cache / bucket.name, descend=False)
        elif bucket.name.startswith("flat-index-"):
            link_uv_cache(bucket, cache / bucket.name, descend=True)
        elif bucket.name.startswith(("simple-", "wheels-", "sdists-")):
            for pattern in ("*/pyyaml*", "*/*/pyyaml*"):
                for entry in bucket.glob(pattern):
                    if entry.name.partition(".")[0] != "pyyaml":
                        continue
                    target = cache / entry.relative_to(source)
                    if entry.is_dir():
                        link_uv_cache(entry, target, descend=True)
                        copy_yaml_archives(entry, source, cache)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        seed_link(entry, target)


def copy_yaml_archives(package: Path, source: Path, cache: Path) -> None:
    for link in package.rglob("*"):
        if not link.is_symlink():
            continue
        entry = link.resolve()
        if not entry.is_relative_to(source):
            continue
        stored = entry.relative_to(source)
        if not stored.parts or not stored.parts[0].startswith("archive-"):
            continue
        target = cache / stored
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            copy_cache_directory(entry, target)
        except FileNotFoundError:
            pass


def uv_working_directory(
    options: list[str], directory: Path, environment: Mapping[str, str]
) -> Path:
    from shards import option_value

    change = option_value(options, "--directory") or environment.get("UV_WORKING_DIR")
    return (directory / change).resolve() if change else directory.resolve()


def uv_cache_options(command: list[str]) -> list[str]:
    from shards import option_value

    _, options, _ = uv_arguments(command)
    selected = ["--no-config"] if "--no-config" in options else []
    for flag in ("--config-file", "--directory", "--project"):
        if value := option_value(options, flag):
            selected.extend((flag, value))
    return selected


def replay_cache_options(
    prefix: list[str],
    directory: Path,
    environment: dict[str, str],
    live_environment: Mapping[str, str],
    *,
    shell_cache: bool = False,
) -> list[str]:
    from shards import option_value

    for start, word in enumerate(prefix):
        if Path(word).name == "uv":
            break
    else:
        return prefix
    _, options, program = uv_arguments(prefix[start:])
    cwd = uv_working_directory(options, directory, live_environment)
    if value := option_value(options, "--cache-dir"):
        limit = len(prefix) - len(program)
        index = next(
            i
            for i in range(start + 1, limit)
            if prefix[i].partition("=")[0] == "--cache-dir"
        )
        end = index + (1 if "=" in prefix[index] else 2)
        return [*prefix[:index], f"--cache-dir={cwd / value}", *prefix[end:]]
    if value := live_environment.get("UV_CACHE_DIR"):
        if not Path(value).is_absolute():
            value = str(cwd / value)
            if shell_cache:
                return [
                    *prefix[: start + 1],
                    f"--cache-dir={value}",
                    *prefix[start + 1 :],
                ]
        environment["UV_CACHE_DIR"] = value
    return prefix


def cache_environment(
    command: list[str],
    directory: Path,
    environment: Mapping[str, str],
    *,
    replay: tuple[Path, Path] | None = None,
) -> dict[str, str]:
    resolved = dict(environment)
    tools = environment[SANDBOX_UV_TOOLS]
    resolved.setdefault("UV_TOOL_DIR", tools)
    if "UV_CACHE_DIR" in environment:
        if command[:1] == ["uvx"]:
            from tool_setup import scanner_uv_env

            return scanner_uv_env(resolved)
        return resolved
    if shared := scanner_cache_for(command):
        resolved["UV_CACHE_DIR"] = shared
    elif (cache := environment.get(SANDBOX_UV_CACHE)) or replay:
        default = Path(tools).parent / ".default"
        # Only the probe gets a distinct default so it can identify an explicit cache.
        configured = uv_cache_directory(
            configured=True,
            directory=directory,
            environment={**environment, "XDG_CACHE_HOME": str(default)},
            options=uv_cache_options(command),
        )
        if cache and configured == default / "uv":
            resolved["UV_CACHE_DIR"] = cache
        elif configured and replay and configured.is_relative_to(replay[1]):
            resolved["UV_CACHE_DIR"] = str(
                replay[0] / configured.relative_to(replay[1])
            )
    return resolved


def uvx_cache_options(environment: Mapping[str, str]) -> list[str]:
    """uvx skips a package's cache-dir, so Poetry's launch names the writable cache unless uvx's own settings name a cache."""
    cache = environment.get(SANDBOX_UV_CACHE)
    if not cache or "UV_CACHE_DIR" in environment:
        return []
    default = Path(environment[SANDBOX_UV_TOOLS]).parent / ".default"
    # A gate drops XDG_CONFIG_HOME, and `/` holds no project settings.
    read = uv_cache_directory(
        configured=True,
        directory=Path("/"),
        environment={
            **{k: v for k, v in environment.items() if k != "XDG_CONFIG_HOME"},
            "XDG_CACHE_HOME": str(default),
        },
    )
    return ["--cache-dir", cache] if read == default / "uv" else []


def scanner_cache_for(command: list[str]) -> str | None:
    from tool_setup import UVX_TOOLS, scanner_uv_cache

    tool, _ = uvx_request(command)
    if tool and tool.partition("@")[0] in UVX_TOOLS - {"poetry"}:
        return str(scanner_uv_cache())
    return None


def uvx_request(command: list[str]) -> tuple[str | None, str | None]:
    if command[:1] != ["uvx"]:
        return None, None
    cache = None
    arguments = iter(command[1:])
    for word in arguments:
        if word == "--cache-dir":
            cache = next(arguments, None)
        elif word.startswith("--cache-dir="):
            cache = word.partition("=")[2]
        elif word != "--offline":
            return (None if word.startswith("-") else word), cache
    return None, cache


def gate_tool_inventory(
    root: Path, groups: list[Group]
) -> tuple[set[str], set[str], dict[Path, set[str]]]:
    from tool_setup import UVX_TOOLS, _group_executables

    first: set[str] = set()
    executables: set[str] = set()
    targets: dict[Path, set[str]] = {}
    for group in groups:
        launches, used = _group_executables(root, [group])
        first.update(launches)
        executables.update(used)
        if tools := launches & UVX_TOOLS:
            targets.setdefault(root / group["path"], set()).update(tools)
    return first, executables, targets


def warm_gate_tools(targets: dict[Path, set[str]], timeout: float) -> None:
    from project_files import parallel_map
    from tool_setup import TOOL_VERSIONS, warm_tool_version

    warmups: dict[tuple[str, str | None, str], tuple[str, Path, dict[str, str]]] = {}
    for directory, names in targets.items():
        for name in sorted(names):
            tool = f"{name}@{TOOL_VERSIONS[name]}"
            env = cache_environment(["uvx", tool], directory, os.environ)
            if name == "poetry" and uvx_cache_options(env):
                env["UV_CACHE_DIR"] = env[SANDBOX_UV_CACHE]
            key = (tool, env.get("UV_CACHE_DIR"), env["UV_TOOL_DIR"])
            warmups.setdefault(key, (tool, directory, env))

    def warm(item: tuple[str, Path, dict[str, str]]) -> None:
        tool, directory, env = item
        cache = env.get("UV_CACHE_DIR")
        stamps = Path(directory, cache, "hard-eng-warmed") if cache else None
        try:
            warm_tool_version(tool, env, timeout, stamps, directory)
        except ValueError as error:
            raise ValueError(
                outside_command(["uvx", tool, "--version"], directory, env)
            ) from error

    parallel_map(warm, list(warmups.values()))


def cache_failure_note(
    command: list[str], directory: Path, environment: Mapping[str, str], output: str
) -> str:
    if SANDBOX_UV_TOOLS not in environment:
        return ""
    message = output.lower()
    tool, _ = uvx_request(command)
    if (
        "creating virtualenv" in message
        and "virtualenv: error:" in message
        and ("not write-able" in message or "permission denied" in message)
    ):
        launcher = command[: command.index(tool) + 1] if tool else ["poetry"]
        return "\n" + outside_command([*launcher, "sync"], directory, environment)
    if not any(
        phrase in message
        for phrase in (
            "was not found in the cache",
            "wasn't found in the cache",
            "failed to initialize cache",
            "failed to fetch commit",
            "failed to download",
            "failed to fetch:",
        )
    ):
        return ""
    note = outside_command(command, directory, environment)
    if "failed to initialize cache" in message:
        note += (
            "\nIf uv failed on a read-only cache after this gate changed directory, "
            "set cache-dir to a writable path in that package's uv.toml or launch from its gate directory."
        )
    return "\n" + note


def outside_command(
    command: list[str], directory: Path, environment: Mapping[str, str]
) -> str:
    from regression_shell import is_shell_wrapper

    note = "To fill the cache, run this gate once outside the sandbox:"
    if is_shell_wrapper(command):
        script = command[2]
        words = script.split()
        if (
            words
            and SIMPLE_SHELL_COMMAND.fullmatch(script)
            and Path(words[0]).name in {"uv", "uvx"}
        ):
            command = [*command[:2], shlex.join(online_uv_command(words)), *command[3:]]
        elif "--offline" in script:
            note = "Remove uv's --offline switch inside this shell command, then run it once outside the sandbox:"
    else:
        command = online_uv_command(command)
    return (
        f"{note}\n  {fill_prefix(directory, environment)}{shlex.join(command)}"
        "\nIf uv's configuration sets offline = true, use uv's --no-offline option."
    )


def online_uv_command(command: list[str]) -> list[str]:
    from doc_checks import _skip_flags

    if not command:
        return command
    binary = Path(command[0]).name
    if binary == "uv":
        subcommand, _, program = uv_arguments(command)
        if subcommand == "tool":
            run = command.index("tool") + 1
            if command[run : run + 1] == ["run"]:
                return [
                    *[word for word in command[: run + 1] if word != "--offline"],
                    *online_uv_command(["uvx", *command[run + 1 :]])[1:],
                ]
        boundary = len(command) - len(program)
    elif binary == "uvx":
        boundary = _skip_flags(command, 1, uv_value_flags())
    elif binary == "poetry" and command[1:3] == ["run", "uv"]:
        return [*command[:2], *online_uv_command(command[2:])]
    else:
        return command
    head = [word for word in command[:boundary] if word != "--offline"]
    tail = command[boundary:]
    if (
        binary == "uvx"
        and tail
        and tail[0].partition("@")[0] == "poetry"
        and tail[1:3] == ["run", "uv"]
    ):
        tail = [*tail[:2], *online_uv_command(tail[2:])]
    return head + tail


def uv_value_flags() -> frozenset[str]:
    from doc_checks import UV_VALUE_FLAGS

    return (
        UV_VALUE_FLAGS
        | UV_SHORT_VALUES
        | {
            "--allow-insecure-host",
            "--color",
            "--config-file",
            "--config-setting",
            "--config-settings-package",
            "--index",
            "--default-index",
            "--extra-index-url",
            "--exclude-newer",
            "--exclude-newer-package",
            "--find-links",
            "--from",
            "--fork-strategy",
            "--index-strategy",
            "--keyring-provider",
            "--link-mode",
            "--no-binary-package",
            "--no-build-isolation-package",
            "--no-build-package",
            "--no-editable-package",
            "--no-extra",
            "--no-group",
            "--no-sources-package",
            "--only-group",
            "--prerelease",
            "--prerelease-package",
            "--python-platform",
            "--reinstall-package",
            "--resolution",
            "--upgrade-group",
        }
    )


def uv_arguments(command: list[str]) -> tuple[str, list[str], list[str]]:
    if not command or Path(command[0]).name != "uv":
        return "", [], []
    from doc_checks import _skip_flags

    value_flags = uv_value_flags()
    index = _skip_flags(command, 1, value_flags)
    subcommand = command[index] if index < len(command) else ""
    limit = (
        _skip_flags(command, index + 1, value_flags)
        if subcommand == "run"
        else len(command)
    )
    return subcommand, command[1:index] + command[index + 1 : limit], command[limit:]


def probe_output(
    command: list[str], directory: Path, environment: dict[str, str], timeout: float
) -> str:
    try:
        return subprocess.check_output(
            command,
            cwd=directory,
            env=environment,
            text=True,
            timeout=timeout,
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as error:
        if not error.stderr:
            raise
        note = cache_failure_note(command, directory, environment, error.stderr)
        raise ValueError(error.stderr.strip() + note) from error


def fill_prefix(directory: Path, environment: Mapping[str, str]) -> str:
    fill = f"cd {shlex.quote(str(directory))} && UV_OFFLINE=false "
    for setting in (
        "UV_CONFIG_FILE",
        "UV_NO_CONFIG",
        "UV_WORKING_DIR",
        "UV_PROJECT",
        "UV_CACHE_DIR",
        "UV_TOOL_DIR",
    ):
        if value := environment.get(setting):
            fill += f"{setting}={shlex.quote(value)} "
    return fill


def uv_cache_directory(
    *,
    configured: bool = False,
    directory: Path | None = None,
    environment: Mapping[str, str] | None = None,
    options: list[str] | None = None,
) -> Path | None:
    environment = os.environ if environment is None else environment
    arguments = options or []
    if not configured:
        arguments = ["--no-config"]
        environment = {k: v for k, v in environment.items() if k != "UV_CONFIG_FILE"}
    try:
        location = subprocess.check_output(
            ["uv", "cache", "dir", *arguments],
            cwd=directory,
            env=environment,
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=10,
        ).strip()
    except FileNotFoundError:
        return Path(environment.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "uv"
    except subprocess.SubprocessError:
        return None
    return (
        (
            uv_working_directory(arguments, directory or Path.cwd(), environment)
            / location
        ).resolve()
        if location
        else None
    )


def writable_parent(path: Path) -> bool:
    parent = next(parent for parent in (path, *path.parents) if parent.exists())
    try:
        with tempfile.TemporaryFile(dir=parent):
            return True
    except OSError:
        return False


def clear_inherited_uv_cache() -> None:
    for marker, setting in (
        (SANDBOX_UV_CACHE, "UV_CACHE_DIR"),
        (SANDBOX_UV_TOOLS, "UV_TOOL_DIR"),
    ):
        previous = os.environ.pop(marker, None)
        if previous and os.environ.get(setting) == previous:
            os.environ.pop(setting)


def yaml_cache_options(source: Path, cache: Path) -> tuple[str, ...]:
    configured = uv_cache_directory(configured=True) or source
    if configured == source and writable_parent(source):
        return "--cache-dir", str(source)
    for warm in dict.fromkeys((configured, source)):
        if warm != cache:
            seed_yaml_cache(warm, cache)
    return "--link-mode", "copy", "--cache-dir", str(cache)


def prepare_sandbox_uv_cache(
    workspace: Path, *, bootstrap: bool = True
) -> tuple[str, ...]:
    clear_inherited_uv_cache()
    if os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") != "1" or "CI" in os.environ:
        return ()
    offline = ("--offline",)
    home = (workspace / ".hard-eng" / SANDBOX_UV_FOLDER).resolve()
    if not home.is_relative_to(workspace):
        return offline
    tools = (home / "tools").resolve()
    if not bootstrap and tools.is_relative_to(home):
        os.environ[SANDBOX_UV_TOOLS] = str(tools)
    if "UV_CACHE_DIR" in os.environ:
        return offline
    source = uv_cache_directory()
    if source is None:
        return offline

    cache = (home / ("bootstrap" if bootstrap else "uv")).resolve()
    if not cache.is_relative_to(workspace):
        return offline
    if bootstrap:
        return (*offline, *yaml_cache_options(source, cache))
    if not writable_parent(source):
        os.environ[SANDBOX_UV_CACHE] = str(cache)
    return offline
