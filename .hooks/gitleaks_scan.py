"""Run current-files scans without ignored build output."""

import errno
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from bun_reach import pinned_test_command, starts_bun_tests
from gate_config import Gate, Group
from process_group import base_follows, run_in_group
from project_files import (
    GIT_LISTING,
    PIN_TABLE,
    SANDBOX_UV_TOOLS,
    git_file,
    runs_as_ci,
)

FALLBACK_ERRNOS = frozenset({errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EACCES})
PUSHABLE = "--log-opts=--remotes --tags HEAD"
WIDE_HISTORY = (
    "Secret history scan covers every remote branch, every tag and HEAD, as no base "
    "resolved; `check --base <remote default branch>` scans only this branch's commits."
)
EVERY_REF = "Secret history scan covers every commit of every ref."

BIOME_CONFIG = "BIOME_CONFIG_PATH"
TOOL_VARIABLES = re.compile(
    r"GITLEAKS_CONFIG(?:_TOML)?|FALLOW_\w+|CARGO_ALIAS_\w+|CLIPPY_CONF_DIR|SHELLCHECK_OPTS"
    r"|CARGO_HOME|RUFF_(?!CACHE_DIR\b|NO_CACHE\b)\w+"
)
CONFIG_ASSIGNMENT = re.compile(rf"\b(?:{TOOL_VARIABLES.pattern})[\"']?\s*[:=]")


def scan_environment(base: dict[str, str] | None = None) -> dict[str, str]:
    """The environment of a gate run, without the variables that change what a judged tool reports: `BIOME_CONFIG_PATH`, the Gitleaks config, every `FALLOW_` variable (a newer release may read more), a Cargo alias, the Clippy config folder, `SHELLCHECK_OPTS`, `CARGO_HOME` (Cargo reads an alias from its config file), `XDG_CONFIG_HOME` (ShellCheck reads a `shellcheckrc` there) and the Ruff variables other than its two cache ones."""
    return {
        key: value
        for key, value in (os.environ if base is None else base).items()
        if not TOOL_VARIABLES.fullmatch(key)
        and key != "XDG_CONFIG_HOME"
        and key != BIOME_CONFIG
    }


def sets_biome_config(text: str) -> bool:
    before, key, after = text.partition(BIOME_CONFIG)
    while key:
        word_boundary = not before or not (before[-1].isalnum() or before.endswith("_"))
        if word_boundary and after.lstrip(" \t\"'").startswith(("=", ":")):
            return True
        before, key, after = after.partition(BIOME_CONFIG)
    return False


def config_variable_hits(name: str, text: str) -> list[str]:
    found = [
        f"{name}:{number} sets {match[0].rstrip(':= "\'')}, which changes a checked tool's config or diagnostics"
        for number, line in enumerate(text.splitlines(), 1)
        if not line.lstrip().startswith("#")
        and (match := CONFIG_ASSIGNMENT.search(line))
    ]
    if BIOME_CONFIG in text:
        found.extend(
            f"{name}:{number} sets {BIOME_CONFIG}; use a tracked Biome config or --config-path"
            for number, line in enumerate(text.splitlines(), 1)
            if BIOME_CONFIG in line
            and not line.lstrip().startswith("#")
            and sets_biome_config(line)
        )
    return found


def validate_config_variables(command: list[str]) -> None:
    found = [
        piece
        for word in command
        for piece in word.split()
        if CONFIG_ASSIGNMENT.match(piece)
        or (BIOME_CONFIG in piece and sets_biome_config(piece))
    ]
    if found:
        raise ValueError(
            "HE-NO-SWITCH-OFF: A gate must not set variables that change a checked tool's config or diagnostics: "
            + ", ".join(found)
        )


def scan_paths(repository: Path) -> list[Path]:
    """Return tracked files plus nonignored working-tree files that still exist."""
    result = subprocess.run(
        [*GIT_LISTING, "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    paths = {
        Path(value)
        for value in result.stdout.split("\0")
        if value and os.path.lexists(repository / value)
    }
    if any(path.is_absolute() or ".." in path.parts for path in paths):
        raise ValueError("Scan inventory contains an unsafe repository path")
    return sorted(paths)


def git_owner(folder: Path) -> Path | None:
    """Return the nearest folder at or above this one that holds a .git entry."""
    return next(
        (parent for parent in (folder, *folder.parents) if (parent / ".git").exists()),
        None,
    )


class ScanCache:
    """One Git listing per repository, shared by every link that reaches it."""

    def __init__(self) -> None:
        self.listings: dict[Path, list[Path]] = {}
        self.tracked: dict[Path, set[str]] = {}
        self.linkable = True

    def paths(self, root: Path) -> list[Path]:
        if root not in self.listings:
            owner = git_owner(root)
            if owner is None or owner == root or owner not in self.listings:
                self.listings[root] = scan_paths(root)
            else:
                prefix = root.relative_to(owner).parts
                self.listings[root] = [
                    Path(*path.parts[len(prefix) :])
                    for path in self.listings[owner]
                    if path.parts[: len(prefix)] == prefix
                    and len(path.parts) > len(prefix)
                ]
        return self.listings[root]

    def is_tracked(self, path: Path) -> bool:
        """Ask the repository owning the file, which may be a submodule."""
        if path.parent not in self.tracked:
            result = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=path.parent,
                check=True,
                capture_output=True,
                text=True,
            )
            self.tracked[path.parent] = set(result.stdout.split("\0"))
        return path.name in self.tracked[path.parent]


def is_gitlink(repository: Path, relative_path: Path) -> bool:
    """Identify a tracked submodule without following an arbitrary directory."""
    result = subprocess.run(
        ["git", "ls-files", "--stage", "-z", "--", str(relative_path)],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return any(
        entry.startswith("160000 ") for entry in result.stdout.split("\0") if entry
    )


def validate_current_files_command(command: list[str]) -> None:
    """Limit snapshot wrapping to Gitleaks' native current-directory scan."""
    if (
        command[:3] != ["gitleaks", "dir", "."]
        or command.count("--report-path") != 1
        or command.index("--report-path") == len(command) - 1
    ):
        raise ValueError(
            "secrets-files requires native `gitleaks dir .` with one report path"
        )


NARROWING_FLAGS = {
    "-b",
    "--baseline-path",
    "-i",
    "--gitleaks-ignore-path",
    "--enable-rule",
    "--max-target-megabytes",
    "--max-decode-depth",
    "--exit-code",
    "--pre-commit",
    "--staged",
}
SCAN_REFUSAL = (
    "HE-NO-SWITCH-OFF: A secret scan must not narrow, baseline or mute itself: "
    "fix the finding at its cause instead; "
)


def narrowing_flags(command: list[str]) -> list[str]:
    """Flags that hide findings, and a config path other than `.gitleaks.toml`."""
    found = []
    for index, argument in enumerate(command):
        if not argument.startswith("-") or argument == "-":
            continue
        name, equals, value = argument.partition("=")
        if not argument.startswith("--") and len(argument) > 2:
            name, value = argument[:2], argument[2:]
        elif not equals and index + 1 < len(command):
            value = command[index + 1]
        if name in NARROWING_FLAGS or (
            name in {"-c", "--config"} and os.path.normpath(value) != ".gitleaks.toml"
        ):
            found.append(argument)
    return found


def validate_history_command(command: list[str]) -> None:
    """Keep the history gate on every commit, never a range."""
    if (
        command[:3] != ["gitleaks", "git", "."]
        or command.count("--log-opts=--all") != 1
        or any(a.startswith("--log-opts") and a != "--log-opts=--all" for a in command)
    ):
        raise ValueError(
            "secrets-history requires native `gitleaks git .` over `--log-opts=--all`"
        )


def validate_current_files_gate(role: object, command: list[str]) -> None:
    """Apply the native scan constraints to the two secret gate roles."""
    if role not in {"secrets-files", "secrets-history"}:
        return
    if found := narrowing_flags(command):
        raise ValueError(
            f"{SCAN_REFUSAL}the {role} gate holds {', '.join(found)}; keep the config `.gitleaks.toml`"
        )
    if role == "secrets-files":
        validate_current_files_command(command)
    else:
        validate_history_command(command)


def copy_link_target(
    source: Path,
    target: Path,
    ancestors: frozenset[Path],
    cache: ScanCache,
    *,
    from_symlink: bool = False,
) -> None:
    """Copy a safe tracked alias without preserving an executable link; hardlink regular files when supported."""
    if source.is_dir():
        copy_scan_tree(source, target, ancestors, cache)
        return
    if not source.is_file():
        raise ValueError(f"Scan source is not a regular file: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if not from_symlink and cache.linkable and not source.is_symlink():
        try:
            os.link(source, target)
            return
        except OSError as error:
            if error.errno in FALLBACK_ERRNOS:
                cache.linkable = False
    shutil.copy2(source, target)


def copy_scan_entry(
    root: Path,
    destination: Path,
    relative_path: Path,
    ancestors: frozenset[Path],
    cache: ScanCache,
) -> None:
    """Copy one inventory entry, recursing only into known source directories."""
    entry = root / relative_path
    try:
        source = entry.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"Scan source is missing: {relative_path}") from error
    if not source.is_relative_to(root):
        raise ValueError(f"Scan source escapes the repository: {relative_path}")
    target = destination / relative_path
    if entry.is_symlink():
        if source.is_file() and not cache.is_tracked(source):
            return
        copy_link_target(source, target, ancestors, cache, from_symlink=True)
        return
    if source.is_dir():
        if not is_gitlink(root, relative_path):
            raise ValueError(f"Scan source is not a tracked submodule: {relative_path}")
        if not (source / ".git").exists():
            raise ValueError(
                f"Scan submodule is uninitialized: {relative_path}; run git submodule update --init --recursive"
            )
        copy_scan_tree(source, target, ancestors, cache)
        return
    copy_link_target(source, target, ancestors, cache)


def copy_scan_tree(
    repository: Path,
    destination: Path,
    ancestors: frozenset[Path] = frozenset(),
    cache: ScanCache | None = None,
) -> None:
    """Copy scan inputs, recursively scanning tracked submodules."""
    cache = cache or ScanCache()
    root = repository.resolve()
    if root in ancestors:
        raise ValueError("Scan source contains a directory symlink cycle")
    next_ancestors = ancestors | {root}
    for relative_path in cache.paths(root):
        copy_scan_entry(root, destination, relative_path, next_ancestors, cache)


def snapshot_command(command: list[str], repository: Path) -> list[str]:
    """Keep the Gitleaks SARIF report outside the disposable scan tree."""
    try:
        report_index = command.index("--report-path") + 1
    except ValueError as error:
        raise ValueError("Gitleaks requires an explicit SARIF report path") from error
    if report_index == len(command):
        raise ValueError("Gitleaks report path is missing")
    report = Path(command[report_index])
    report = (repository / report) if not report.is_absolute() else report
    report = report.resolve()
    if not report.is_relative_to(repository):
        raise ValueError("Gitleaks report path escapes the repository")
    rewritten = list(command)
    rewritten[report_index] = str(report)
    return rewritten


def run_current_files(
    command: list[str],
    repository: Path,
    timeout: float,
    stdout: IO[str] | None,
    stderr: IO[str],
) -> subprocess.CompletedProcess[bytes]:
    """Scan current source inputs and return the native Gitleaks result."""
    rewritten = snapshot_command(command, repository.resolve())
    with tempfile.TemporaryDirectory(prefix="hard-eng-gitleaks-") as temporary:
        snapshot = Path(temporary)
        copy_scan_tree(repository, snapshot)
        return subprocess.run(
            rewritten,
            cwd=snapshot,
            env=scan_environment(),
            check=False,
            timeout=timeout,
            stdout=stdout,
            stderr=stderr,
        )


def new_commits_command(command: list[str], base: str | None) -> list[str]:
    """Scan only the commits a known base lacks, which the scan resolves when it runs; earlier ones were scanned on entry. With no base, every commit a push can carry."""
    if "--log-opts=--all" not in command:
        return command
    scope = PUSHABLE if base is None else f"--log-opts={base}..HEAD"
    return [
        scope if argument == "--log-opts=--all" else argument for argument in command
    ]


def branch_point(root: Path) -> str | None:
    """The commit where HEAD left a remote-tracking shipping base, once Hard Eng is on it; older commits were scanned on entry. A local base branch proves nothing about the remote. An update that refuses nothing starts no Git call for this: it asks for the point and for this file anyway."""
    from plans import point_and_reference, release_references

    point, found = point_and_reference(root)
    if point is None or git_file(root, point, PIN_TABLE) is None:
        return None
    if found.startswith("origin/") or any(
        base_follows(root, point, f"refs/remotes/{name}")
        for name in release_references(root)
        if name.startswith("origin/")
    ):
        return point
    return None


def own_history(root: Path, groups: list[Group]) -> list[Group]:
    """For a caller that has no base: its shared history scan reads only the commits since the branch point, so a secret on another task's branch or tag does not fail it (#1455). A push and a CI run keep the wide scan, and so does a clone where no point is found."""
    wide = [
        gate
        for group in groups
        if group["path"] == "."
        for gate in group["checks"]
        if gate.get("role") == "secrets-history" and PUSHABLE in gate["command"]
    ]
    if not wide or runs_as_ci() or os.environ.get("HARD_ENG_PUSH_REF"):
        return groups
    if point := branch_point(root):
        for gate in wide:
            gate["command"] = [
                f"--log-opts={point}..HEAD" if word == PUSHABLE else word
                for word in gate["command"]
            ]
    return groups


def history_range(role: object, command: list[str], repository: Path) -> list[str]:
    """Resolve the base of a history scan as it starts, and print the range it reads; other gates run as they are."""
    if role != "secrets-history":
        return command
    at = next(
        (
            index
            for index, argument in enumerate(command)
            if argument.startswith("--log-opts=") and argument.endswith("..HEAD")
        ),
        None,
    )
    if at is None:
        print(WIDE_HISTORY if PUSHABLE in command else EVERY_REF, flush=True)
        return command
    base = command[at].removeprefix("--log-opts=").removesuffix("..HEAD")
    resolved = subprocess.run(
        [
            "git",
            "rev-parse",
            "--verify",
            "--quiet",
            "--end-of-options",
            base + "^{commit}",
        ],
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )
    revision = resolved.stdout.strip()
    if resolved.returncode or set(revision) == {"0"}:
        print(WIDE_HISTORY, flush=True)
        return [*command[:at], PUSHABLE, *command[at + 1 :]]
    print(f"Secret history scan covers commits since {revision[:7]}.", flush=True)
    return [*command[:at], f"--log-opts={revision}..HEAD", *command[at + 1 :]]


ROLE_ENVIRONMENT = {
    "freshness": {"POETRY_SOLVER_MIN_RELEASE_AGE": "2"},
    "tests": {"TZ": "Pacific/Kiritimati"},
    "tests-behind-utc": {"TZ": "Etc/GMT+12"},
}


def with_pinned_bun(
    role: object, command: list[str], directory: Path, environment: dict[str, str]
) -> list[str]:
    if not starts_bun_tests(role, command):
        return command
    return pinned_test_command(command, directory, environment)


@contextmanager
def nothing_left_at_limit(folder: str, stderr: IO[str]) -> Generator[None]:
    """A gate that stops at its limit also stops the processes that carry the mark of its folder."""
    try:
        yield
    except subprocess.TimeoutExpired:
        from gate_leftovers import leftovers_note

        stderr.write(leftovers_note(folder))
        raise


def run_gate_command(
    role: object,
    command: list[str],
    directory: Path,
    timeout: float,
    stdout: IO[str] | None,
    stderr: IO[str],
    space: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run ordinary gates directly and point current-file scans at a snapshot; a tests gate with a `space` budget keeps pytest's temporary folders in its own folder and measures them once."""
    if role == "secrets-files":
        return run_current_files(command, directory, timeout, stdout, stderr)
    command = history_range(role, command, directory)
    environment = {**scan_environment(), "PNPM_CONFIG_DLX_CACHE_MAX_AGE": "0"}
    if command[:1] == ["uvx"] or SANDBOX_UV_TOOLS in environment:
        from tool_setup import command_uv_env

        environment = (
            command_uv_env(command, environment, directory=directory) or environment
        )
    environment.update(ROLE_ENVIRONMENT.get(str(role), {}))
    command = with_pinned_bun(role, command, directory, environment)
    from temp_budget import capped_command, gate_parent, killed_line, run_measured

    parent = gate_parent(role, command, environment)
    with tempfile.TemporaryDirectory(prefix="hard-eng-gate-", dir=parent) as temporary:
        if role == "ci-security":
            from update import github_token

            if os.environ.get("CCR_AGENT_PROXY_ENABLED"):
                # The cloud agent proxy serves anonymous GitHub git reads but rejects its token there.
                environment.pop("GH_TOKEN", None)
                environment.pop("GITHUB_TOKEN", None)
            elif token := github_token():
                environment["GH_TOKEN"] = token
            environment["ZIZMOR_CONFIG"] = zizmor_config(directory, Path(temporary))
        if role == "deployment":
            copy_scan_tree(directory, Path(temporary))
            command = [temporary if value == "." else value for value in command]
        command = capped_command(role, command, environment, directory)
        with nothing_left_at_limit(temporary, stderr):
            result = subprocess.CompletedProcess(
                command,
                run_measured(
                    command,
                    Path(temporary),
                    space,
                    lambda words: (
                        run_in_group(
                            words,
                            cwd=directory,
                            timeout=timeout,
                            env=environment,
                            stdout=stdout,
                            stderr=stderr,
                            gate=True,
                            mark=temporary,
                        ).returncode
                    ),
                    stderr,
                ),
            )
    stderr.write(killed_line(role, command, result.returncode))
    if role == "ci-security" and result.returncode == 3:
        from gate_config import has_workflows, repository_files

        zizmor = any(
            Path(part).name.partition("@")[0] == "zizmor" for part in command[:5]
        )
        if zizmor and not has_workflows(directory, repository_files(directory)):
            stderr.write("No GitHub workflows to audit: zizmor collected no inputs.\n")
            result.returncode = 0
    if result.returncode and SANDBOX_UV_TOOLS in environment:
        append_cache_hint(command, directory, environment, stderr)
    return result


def append_cache_hint(
    command: list[str], directory: Path, environment: dict[str, str], stderr: IO[str]
) -> None:
    from sandbox_uv_cache import cache_failure_note

    if not stderr.readable() or not stderr.seekable():
        return
    stderr.seek(0)
    output = stderr.read()
    if note := cache_failure_note(command, directory, environment, output):
        stderr.write(f"{note}\n")


def private_repository(directory: Path) -> bool:
    """Outside forks cannot run jobs on a private repository's self-hosted runners."""
    try:
        found = subprocess.run(
            ["gh", "repo", "view", "--json", "visibility", "-q", ".visibility"],
            cwd=directory,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return found.returncode == 0 and found.stdout.strip() == "PRIVATE"


def zizmor_config(directory: Path, temporary: Path) -> str:
    """actionlint rejects `$/`, zizmor's only fix for self-repository, so that audit is off."""
    import yaml

    empty: dict[str, object] = {}
    config: object = empty
    for name in ("zizmor.yml", ".github/zizmor.yml"):
        if (directory / name).is_file():
            config = yaml.safe_load((directory / name).read_text()) or empty
            break
    rules = config.setdefault("rules", {}) if isinstance(config, dict) else None
    if not isinstance(rules, dict):
        raise TypeError("zizmor configuration must map rules to settings")
    rules["self-repository"] = {"disable": True}
    if "self-hosted-runner" not in rules and private_repository(directory):
        rules["self-hosted-runner"] = {"disable": True}
    path = temporary / "zizmor.yml"
    path.write_text(yaml.safe_dump(config))
    return str(path)


def _validated_history_group(
    root: Path,
    root_resolved: Path,
    group: Group,
    base: str | None,
    report_paths: set[Path],
) -> Group | None:
    from gate_config import validate_gate

    if (
        not isinstance(group, dict)
        or not isinstance(group.get("path"), str)
        or not isinstance(group.get("checks"), list)
    ):
        raise TypeError("Each gate group must contain a path and checks list")
    checks = [
        gate
        for gate in group["checks"]
        if isinstance(gate, dict) and gate.get("role") == "secrets-history"
    ]
    if not checks:
        return None
    directory = (root / group["path"]).resolve()
    if not directory.is_relative_to(root_resolved) or not directory.is_dir():
        raise ValueError(
            f"Gate directory must exist inside the project: {group['path']}"
        )
    rewrite_range = os.path.normpath(group["path"]) == "."
    validated: list[Gate] = []
    for gate in checks:
        validate_gate(gate, directory, report_paths, group.get("language"))
        command = (
            new_commits_command(gate["command"], base)
            if rewrite_range
            else gate["command"]
        )
        validated.append({**gate, "command": command})
    return {**group, "checks": validated}


def _workflow_files(root: Path) -> list[Path]:
    folder = root / ".github/workflows"
    if not folder.is_dir():
        return []
    return [
        path
        for path in sorted(folder.iterdir())
        if path.suffix in {".yml", ".yaml"} and path.is_file()
    ]


def _has_package_manifest(root: Path) -> bool:
    from gate_config import LANGUAGES, package_manifests, regular_file

    root_files = [root / name for name in LANGUAGES if regular_file(root / name)]
    if root_files and package_manifests(root, root_files):
        return True
    if not (root / ".git").exists():
        return False
    patterns = [f"*{name}" for name in LANGUAGES]
    listed = subprocess.run(
        [*GIT_LISTING, "ls-files", "-z", "--cached", "--", *patterns],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode != 0:
        return True
    files = [
        root / name
        for name in sorted(set(listed.stdout.split("\0")) - {""})
        if Path(name).name in LANGUAGES and regular_file(root / name)
    ]
    return bool(files and package_manifests(root, files))


def secret_history_groups(root: Path, base: str | None) -> list[Group]:
    """Validate shared and secret-history gates without scanning every file in the repository."""
    from dependency_graph import require_shared_roles
    from gate_config import parse_config, validate_gate

    config = parse_config((root / "hard-eng.gates.json").read_text())
    if config.get("scan_git_history", True) is not True:
        raise ValueError(
            "HE-NO-SWITCH-OFF: The Git-history secret scan must stay on: remove scan_git_history "
            "from hard-eng.gates.json. Move each history finding to an exact line in the root "
            ".gitleaksignore (the full check judges each line), or fix it at its cause; never suppress."
        )
    if "shipping" in config:
        from ci_jobs import load_checked_policy

        load_checked_policy(root, config)
    report_paths: set[Path] = set()
    root_resolved = root.resolve()
    for gate in config["shared"]:
        validate_gate(gate, root_resolved, report_paths, check_excludes=False)
    shared_roles = {gate.get("role") for gate in config["shared"]}
    secrets = bool(config["packages"]) or (
        not ({"secrets-files", "secrets-history"} <= shared_roles)
        and _has_package_manifest(root)
    )
    require_shared_roles(root, config, _workflow_files(root), secrets=secrets)
    shared_history: list[Gate] = [
        {**gate, "command": new_commits_command(gate["command"], base)}
        for gate in config["shared"]
        if gate.get("role") == "secrets-history"
    ]
    groups: list[Group] = [
        validated
        for group in config["packages"]
        if (
            validated := _validated_history_group(
                root, root_resolved, group, base, report_paths
            )
        )
        is not None
    ]
    if shared_history:
        groups.append({"path": ".", "checks": shared_history})
    return groups


def commit_secret_scan(root: Path, base: str | None, timeout: float) -> int:
    """Only the secret scan of the commits since base: the part of a push that CI cannot do, as it starts after the push."""
    from ci_setup import push_base, require_ci_base
    from gate_runner import run_gates
    from tool_setup import provision_tools

    require_ci_base(base, root)
    base = push_base(root, base)
    groups = secret_history_groups(root, base)
    if not any(group["checks"] for group in groups):
        print("Hard Eng: the commit secret scan did not run; no secrets-history gate.")
        return 1
    provision_tools(root, groups, timeout, offline=os.environ.get("CI") != "true")
    return int(run_gates(groups, timeout, None) is not False)
