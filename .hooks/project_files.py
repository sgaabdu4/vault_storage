"""Read a project file that a person edits; a syntax error names the file."""

import json
import os
import subprocess
import sys
import threading
from collections.abc import Callable, Container, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from gate_config import Group
    from nightly_e2e import NightlyConfig

INSTALL_LOCKS = {
    "uv": "uv.lock",
    "poetry": "poetry.lock",
    "bun": "bun.lock",
    "dart": "pubspec.lock",
    "flutter": "pubspec.lock",
    "deno": "deno.lock",
}
PACKAGE_MANIFESTS = frozenset(
    {
        "package.json",
        "pubspec.yaml",
        "pyproject.toml",
        "deno.json",
        "deno.jsonc",
        "Cargo.toml",
        "go.mod",
        "Package.swift",
    }
)
BUILD_OUTPUT_FOLDERS = {
    "build": ("pubspec.yaml", "build.gradle", "build.gradle.kts"),
    ".gradle": ("build.gradle", "build.gradle.kts"),
    "target": ("Cargo.toml",),
    ".next": ("package.json",),
}
OUTPUT_FOLDERS = {
    "node_modules": ("package.json",),
    ".dart_tool": ("pubspec.yaml",),
    "Pods": ("Podfile",),
    "vendor": ("composer.json",),
    **BUILD_OUTPUT_FOLDERS,
}
MCP_FILES = (
    ".mcp.json",
    ".github/mcp.json",
    ".codex/config.toml",
    ".agents/mcp_config.json",
)


def is_plugin_mcp_path(name: str) -> bool:
    return (
        name[-16:] == "/mcp_config.json"
        and name[:16] == ".agents/plugins/"
        and len(name) > 32
        and name.count("/") == 3
    )


SKILL_SUBMODULES = ".agents/skill-sources/"
PIN_TABLE = ".hooks/tool_setup.py"
DEPENDENCY_LOCKS = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "bun.lock",
        "bun.lockb",
        "uv.lock",
        "poetry.lock",
        "Pipfile.lock",
        "pubspec.lock",
        "deno.lock",
        "Cargo.lock",
        "go.sum",
        "Package.resolved",
        "Podfile.lock",
        "Gemfile.lock",
        "composer.lock",
    }
)
TABLE, REQUIREMENTS, FORCED = "table", "requirements", "forced"
VERSION_MANIFESTS: dict[str, tuple[tuple[tuple[str, ...], str], ...]] = {
    "package.json": (
        (("dependencies",), TABLE),
        (("devDependencies",), TABLE),
        (("peerDependencies",), TABLE),
        (("optionalDependencies",), TABLE),
        (("overrides",), FORCED),
        (("resolutions",), FORCED),
        (("pnpm", "overrides"), FORCED),
    ),
    "pubspec.yaml": (
        (("dependencies",), TABLE),
        (("dev_dependencies",), TABLE),
        (("dependency_overrides",), TABLE),
    ),
    "pyproject.toml": (
        (("project", "dependencies"), REQUIREMENTS),
        (("project", "optional-dependencies", "*"), REQUIREMENTS),
        (("dependency-groups", "*"), REQUIREMENTS),
        (("tool", "uv", "dev-dependencies"), REQUIREMENTS),
        (("tool", "uv", "constraint-dependencies"), REQUIREMENTS),
        (("tool", "uv", "override-dependencies"), REQUIREMENTS),
        (("build-system", "requires"), REQUIREMENTS),
        (("tool", "poetry", "dependencies"), TABLE),
        (("tool", "poetry", "group", "*", "dependencies"), TABLE),
    ),
    "Cargo.toml": (
        (("dependencies",), TABLE),
        (("dev-dependencies",), TABLE),
        (("build-dependencies",), TABLE),
        (("workspace", "dependencies"), TABLE),
        (("target", "*", "dependencies"), TABLE),
        (("target", "*", "dev-dependencies"), TABLE),
        (("target", "*", "build-dependencies"), TABLE),
    ),
}
READ_LOCKS = {
    "Cargo.lock",
    "bun.lock",
    "go.sum",
    "package-lock.json",
    "pnpm-lock.yaml",
    "poetry.lock",
    "pubspec.lock",
    "uv.lock",
    "yarn.lock",
}
VERSION_READ_FILES = frozenset(VERSION_MANIFESTS) | READ_LOCKS
DEPENDENCY_MANIFEST_FILES = (
    VERSION_READ_FILES
    | DEPENDENCY_LOCKS
    | {
        "Pipfile",
        "setup.cfg",
        "deno.json",
        "deno.jsonc",
        "go.mod",
        "Package.swift",
        "Podfile",
        "Gemfile",
        "composer.json",
    }
)
PYTEST_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)
PROTECTED_DIRECTORIES = {
    ".github",
    ".gitlab",
    ".hooks",
    ".agents",
    ".claude",
    "environments",
    "migrations",
}


def _is_dependency_file(path: PurePosixPath) -> bool:
    if PROTECTED_DIRECTORIES.intersection(path.parts[:-1]):
        return False
    return path.name in DEPENDENCY_MANIFEST_FILES or (
        path.suffix == ".txt" and path.name.startswith(("requirements", "constraints"))
    )


def _pin_file(name: str) -> bool:
    """A file that holds the tool pins the bump job moves: the pin table or a workflow."""
    return name == PIN_TABLE or (name.startswith(".github/") and name.endswith(".yml"))


def _bump_candidate(name: str) -> bool:
    """A first look by path alone: a dependency file, an MCP file, a pin file or a skill submodule."""
    return (
        _is_dependency_file(PurePosixPath(name))
        or name in MCP_FILES
        or _pin_file(name)
        or name.startswith(SKILL_SUBMODULES)
    )


INSTALL_STEP = "run the project's install to write the file, "
KINDS = {".toml": "TOML", ".yaml": "YAML", ".yml": "YAML"}
KEPT: dict[str, dict[tuple[str, ...], object]] = {}
MAKING: dict[str, dict[tuple[str, ...], threading.Lock]] = {}
MAKING_LOCK = threading.Lock()
# A file watcher answers late on a busy Mac; a listing gains nothing from it.
GIT_LISTING = ("git", "-c", "core.fsmonitor=")
LEFT_OUT: set[str] = set()
SANDBOX_UV_CACHE = "HARD_ENG_SANDBOX_UV_CACHE"
SANDBOX_UV_TOOLS = "HARD_ENG_SANDBOX_UV_TOOLS"
SANDBOX_UV_FOLDER = "sandbox-uv-cache"
VISIBLE_TEMP = Path("/tmp")
SOURCE_FILE = ".hooks/hard-eng-source.json"
UNOWNED = (".hooks/", ".agents/", ".claude/")
UPDATE_BRANCH = "hard-eng/update"
UPDATE_REF = f"refs/heads/{UPDATE_BRANCH}"
UPDATE_SUBJECT = "Update Hard Eng to "
UPDATE_ORIGIN = "From release "
NIGHTLY_CONFIGS: dict[Path, "NightlyConfig | None"] = {}
NIGHTLY_UNCONFIGURED: list[Path | None] = [None]


def register_nightly(
    root: Path, raw: object, *, once: bool = False
) -> "NightlyConfig | None":
    if once and (NIGHTLY_UNCONFIGURED[0] is root or root in NIGHTLY_CONFIGS):
        return None if NIGHTLY_UNCONFIGURED[0] is root else NIGHTLY_CONFIGS[root]
    if isinstance(raw, dict) and raw.get("enabled") is False:
        NIGHTLY_UNCONFIGURED[0] = root
        if NIGHTLY_CONFIGS:
            NIGHTLY_CONFIGS[root] = None
        return None
    from nightly_e2e import sync_nightly

    return sync_nightly(root, raw)


def nightly_config_for(root: Path) -> "NightlyConfig | None":
    if NIGHTLY_UNCONFIGURED[0] == root:
        return None
    if root in NIGHTLY_CONFIGS:
        return NIGHTLY_CONFIGS[root]
    path = root / "hard-eng.gates.json"
    if not path.is_file():
        NIGHTLY_UNCONFIGURED[0] = root
        return None
    raw_text = path.read_text(encoding="utf-8")
    if '"nightly_e2e"' not in raw_text:
        NIGHTLY_UNCONFIGURED[0] = root
        return None
    data = json.loads(raw_text)
    if not isinstance(data, dict) or "nightly_e2e" not in data:
        NIGHTLY_UNCONFIGURED[0] = root
        return None
    return register_nightly(root, data["nightly_e2e"])


def nightly_status(root: Path) -> str:
    try:
        cfg = nightly_config_for(root)
    except (OSError, ValueError, TypeError) as error:
        return f"\nNightly E2E: invalid config ({error})."
    if cfg is None:
        return ""
    from nightly_e2e import session_nightly_notice

    note = session_nightly_notice(root, cfg)
    return f"\n{note}" if note else ""


def check_nightly_plan(
    root: Path,
    applicable: Sequence[Path],
    base: str,
    stage: str,
    changed: Sequence[str] | set[str] = (),
) -> None:
    if (cfg := nightly_config_for(root)) is not None:
        from nightly_e2e_repair import check_nightly_repair

        check_nightly_repair(root, cfg, applicable, base, stage, changed)


def installed_record(root: Path) -> dict[str, object] | None:
    marker = root / SOURCE_FILE
    return (json_record(marker) or {}) if marker.is_file() else None


def installed_skill_folders(record: dict[str, object]) -> tuple[str, ...]:
    names = record.get("skills")
    if isinstance(names, list):
        return tuple(
            sorted(
                f".agents/skills/{name}/"
                for name in names
                if isinstance(name, str) and "/" not in name
            )
        )
    return ()


def installed_paths(root: Path) -> list[str]:
    """Folders Hard Eng installed at the repository root, as its install record lists them; an older record lists no skills."""
    if (record := installed_record(root)) is None:
        return []
    return [".hooks/", *installed_skill_folders(record)]


def scan_exclusions(
    root: Path, *, legacy_hooks: bool = False, record: dict[str, object] | None = None
) -> tuple[set[str], tuple[str, ...]]:
    """The files and folders that an install record lists: `record`, or the one in the checkout."""
    if record is None and (record := installed_record(root)) is None:
        return set(), ()
    files = record.get("files")
    if isinstance(files, list):
        return {
            SOURCE_FILE,
            *(
                name
                for name in files
                if isinstance(name, str) and name.startswith(UNOWNED)
            ),
        }, ()
    skills = installed_skill_folders(record)
    return {SOURCE_FILE}, (".hooks/", *skills) if legacy_hooks else skills


def project_names(
    root: Path, names: list[str], *, legacy_hooks: bool = True
) -> list[str]:
    files, folders = scan_exclusions(root, legacy_hooks=legacy_hooks)
    if not files and not folders:
        return names
    return [
        name for name in names if name not in files and not name.startswith(folders)
    ]


def official_file_hashes(folder: Path) -> dict[str, str]:
    from hashlib import sha256

    files: dict[str, str] = {}
    pending = [folder]
    source = folder / "SOURCE.json"
    while pending:
        for path in pending.pop().iterdir():
            if path == source:
                continue
            if path.is_symlink():
                raise ValueError(f"{path} must be a regular file or directory")
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                data = path.read_bytes()
                if path.suffix == ".md" or path.name == "LICENSE":
                    data = data.replace(b"\r\n", b"\n")
                digest = sha256(data).hexdigest()
                files[path.relative_to(folder).as_posix()] = f"sha256:{digest}"
            else:
                raise ValueError(f"{path} must be a regular file or directory")
    return dict(sorted(files.items()))


def official_inventory_pin(source: Mapping[str, object]) -> str:
    from hashlib import sha256

    pin = [
        source.get("repo"),
        source.get("path"),
        source.get("commit"),
        source.get("drop", []),
    ]
    return "sha256:" + sha256(json.dumps(pin).encode()).hexdigest()


def official_copy_matches(root: Path, copy: str) -> bool:
    folder = root / copy
    record = folder / "SOURCE.json"
    try:
        if record.is_symlink() or folder.resolve() != root.resolve() / copy:
            return False
        source = json.loads(record.read_text())
        if not isinstance(source, dict) or source.get(
            "inventory_pin"
        ) != official_inventory_pin(source):
            return False
        if not all(
            isinstance(value, str) and value.strip()
            for value in (source.get("repo"), source.get("path"), source.get("commit"))
        ):
            return False
        return bool(source.get("files")) and source["files"] == official_file_hashes(
            folder
        )
    except (OSError, ValueError, RuntimeError):
        return False


def official_copy(name: str) -> str | None:
    if name[:15] != ".agents/skills/":
        return None
    skill, marker, rest = name[15:].partition("/references/official/")
    copy, under, _ = rest.partition("/")
    if not under or not copy or not skill or "/" in skill:
        return None
    return f".agents/skills/{skill}{marker}{copy}"


def matches_official_copy(
    root: Path, name: str, checked: dict[str, bool] | None = None
) -> bool:
    if (copy := official_copy(name)) is None:
        return False
    if checked is None:
        return official_copy_matches(root, copy)
    if copy not in checked:
        checked[copy] = official_copy_matches(root, copy)
    return checked[copy]


def gate_input_names(root: Path, names: list[str], *, starting: bool) -> list[str]:
    kept: list[str] = []
    start = 0
    end = len(names)
    for record in [
        name
        for name in names
        if name[-1:] == "n"
        and name[-12:] == "/SOURCE.json"
        and name[:15] == ".agents/skills/"
        and "/references/official/" in name[:-12]
    ]:
        skill, _, copy = record[15:-12].partition("/references/official/")
        if "/" in skill or "/" in copy or not os.path.isfile(f"{root}/{record}"):
            continue
        folder = record[:-11]
        size = len(folder)
        low = high = names.index(record, start)
        while low > start and names[low - 1][:size] == folder:
            low -= 1
        while high < end and names[high][:size] == folder:
            high += 1
        if not starting and not official_copy_matches(root, record[:-12]):
            continue
        kept += names[start:low]
        if starting:
            # Inline, as a session start counts every call; guide prose and licenses wait for verification.
            kept += [
                name
                for name in names[low:high]
                if name != record and name[-3:] != ".md" and name[-8:] != "/LICENSE"
            ]
        start = high
    kept += names[start:]
    if not starting:
        return kept
    return [
        name
        for name in kept
        if not name.endswith((".md", ".yaml", ".yml"))
        or name.startswith(".github/workflows/")
        or (filename := name.rpartition("/")[2]) in PACKAGE_MANIFESTS
        or filename == "Chart.yaml"
        or "." not in filename.lstrip(".")
    ]


def is_gitlab_ci() -> bool:
    return os.environ.get("GITLAB_CI") == "true"


def is_ci_env() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true" or is_gitlab_ci()


def runs_as_ci() -> bool:
    """This process runs as CI: a hosted runner, or any other job that sets `CI`."""
    return is_ci_env() or bool(os.environ.get("CI"))


def name_path(name: str) -> PurePosixPath:
    """The path of a listed name, parsed one time for all rules of one scan."""
    return keep("folders", ("path", name), lambda: PurePosixPath(name))


def is_link(root: Path, name: str) -> bool:
    return os.path.islink(os.path.join(root, name))


def git_folder(root: Path) -> Path:
    """The work tree's own Git folder: `.git`, or the folder that its `gitdir:` line names."""
    folder = root / ".git"
    if folder.is_file():
        folder = root / folder.read_text().split("gitdir:", 1)[1].strip()
    return folder


def log_size(root: Path) -> int:
    """The size of the log of each move of this work tree's HEAD; 0 with no log."""
    try:
        return (git_folder(root) / "logs/HEAD").stat().st_size
    except FileNotFoundError:
        return 0


@contextmanager
def keeping(*scopes: str) -> Generator[None]:
    """Keep what keep() answers in each named scope until the block ends, also on an error."""
    opened = [name for name in scopes if name not in KEPT]
    for name in opened:
        KEPT[name] = {}
        MAKING[name] = {}
    try:
        yield
    finally:
        stop_keeping(*opened)


def stop_keeping(*scopes: str) -> None:
    """End these scopes before their block ends."""
    for scope in scopes:
        KEPT.pop(scope, None)
        MAKING.pop(scope, None)


def keep[T](scope: str, key: tuple[str, ...], make: Callable[[], T]) -> T:
    """The answer of make() for this key, asked one time while the scope is open, also when threads ask at once; asked each time when it is not."""
    store = KEPT.get(scope)
    if store is None:
        return make()
    if key not in store:
        with MAKING_LOCK:
            making = MAKING.get(scope, {}).setdefault(key, threading.Lock())
        with making:
            if key not in store:
                store[key] = make()
    return cast(T, store[key])


def json_record(path: Path) -> dict[str, object] | None:
    """The JSON object of a record file, or None when the file cannot be read or holds no object; read one time while a check keeps `records` open."""

    def read() -> dict[str, object] | None:
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    return keep("records", (str(path),), read)


def kept_text(path: Path) -> str:
    """Read a UTF-8 file once while `records` is open."""
    return keep("records", ("text", str(path)), path.read_text)


def tell_once(text: str) -> None:
    """Write the text to the error stream; while a check keeps its listings, each line only one time."""
    if "listings" not in KEPT:
        sys.stderr.write(text)
        return
    told: set[str] = keep("listings", ("told",), set)
    for line in text.splitlines(keepends=True):
        if line not in told:
            told.add(line)
            sys.stderr.write(line)


def background[T](
    work: Callable[[], T], errors: tuple[type[Exception], ...]
) -> Callable[[], T]:
    """Start work on its own thread now; the returned call waits, then gives the answer or raises the named error that ended the work."""
    done: list[T | Exception] = []

    def run() -> None:
        try:
            done.append(work())
        except errors as error:
            done.append(error)

    thread = threading.Thread(target=run)
    thread.start()

    def answer() -> T:
        thread.join()
        outcome = done[0] if done else OSError("background work stopped")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return answer


def parallel_map[T, U](
    work: Callable[[T], U], items: Sequence[T], max_workers: int = 8
) -> list[U]:
    """Run work across items with a bounded thread pool when there is more than one item."""
    if len(items) <= 1:
        return [work(item) for item in items]
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
        return list(pool.map(work, items))


def clean_tree(root: Path) -> tuple[str, bool] | None:
    """The commit that HEAD names and whether Git sees no change, submodules included."""
    status = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "status",
            "--porcelain=v2",
            "--branch",
            "--no-ahead-behind",
            "--ignore-submodules=none",
            "--untracked-files=normal",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    lines = status.stdout.splitlines()
    heads = [line.split()[2] for line in lines if line.startswith("# branch.oid ")]
    if status.returncode or len(heads) != 1 or not heads[0].isalnum():
        return None
    return heads[0], all(line.startswith("# ") for line in lines)


def syntax_errors() -> tuple[type[Exception], ...]:
    """PyYAML's error is no ValueError, and PyYAML is loaded only when a caller parses YAML."""
    yaml = sys.modules.get("yaml")
    return (ValueError, yaml.YAMLError) if yaml else (ValueError,)


def syntax_error(name: str, error: Exception) -> ValueError:
    mark = getattr(error, "problem_mark", None)
    where = f": line {mark.line + 1} column {mark.column + 1}" if mark else ""
    reason = getattr(error, "problem", None) or (str(error).splitlines() or [""])[0]
    kind = KINDS.get(Path(name).suffix, "JSON")
    return ValueError(f"{name} is not valid {kind}: {reason}{where}")


def parse_project_text[T](
    text: str,
    name: str,
    parse: Callable[[str], T] = json.loads,
    *,
    root: Path | None = None,
) -> T:
    try:
        parsed = parse(text)
    except syntax_errors() as error:
        raise syntax_error(name, error) from error
    if root is not None:
        if '"nightly_e2e"' not in text or not (
            isinstance(parsed, dict) and "nightly_e2e" in parsed
        ):
            NIGHTLY_UNCONFIGURED[0] = root
            if NIGHTLY_CONFIGS:
                NIGHTLY_CONFIGS[root] = None
        elif not (
            NIGHTLY_UNCONFIGURED[0] is root
            and isinstance(raw := parsed["nightly_e2e"], dict)
            and raw.get("enabled") is False
        ):
            register_nightly(root, parsed["nightly_e2e"])
    return parsed


def repository_name(path: Path, root: Path | None) -> str:
    if root is None:
        root = next(
            (
                parent
                for parent in path.parents
                if (parent / "hard-eng.gates.json").exists()
                or (parent / ".git").exists()
            ),
            path.parent,
        )
    return path.relative_to(root).as_posix()


def read_project_file[T](
    path: Path, root: Path | None = None, parse: Callable[[str], T] = json.loads
) -> T:
    try:
        return parse(path.read_text())
    except syntax_errors() as error:
        raise syntax_error(repository_name(path, root), error) from error


def group_locks(root: Path, groups: Iterable["Group"]) -> Generator[Path]:
    """The lock file that the install command of each group's lockfile gate reads."""
    for group in groups:
        for check in group["checks"]:
            name = INSTALL_LOCKS.get(check["command"][0])
            if check.get("role") == "lockfiles" and name:
                directory = root / group["path"]
                if name == "deno.lock":
                    from deno_setup import deno_workspace_root

                    directory = deno_workspace_root(directory, root)
                yield directory / name


def ignored_text(relative: object, step: str) -> str:
    return (
        f"{relative} is ignored by Git, so the install fails in a fresh clone. "
        f"`git check-ignore -v {relative}` names the rule, often in .gitignore; "
        f"remove that rule, {step}then commit {relative}"
    )


def missing_lock_error(directory: Path, name: str, message: str) -> ValueError:
    """The missing-lockfile message; when Git ignores the file, which need not exist, it names the rule to remove too."""
    ignored = not subprocess.run(
        ["git", "check-ignore", "-q", name], cwd=directory, check=False
    ).returncode
    if not ignored:
        return ValueError(message)
    prefix = subprocess.run(
        ["git", "rev-parse", "--show-prefix"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return ValueError(f"{message}. {ignored_text(prefix + name, '')}")


def refuse_ignored_locks(
    root: Path, locks: Iterable[Path], listed: Container[str], *, ask_git: bool
) -> None:
    """A lock file that Git ignores is missing from a fresh clone; ask Git when the file is not on disk yet or is a link at setup."""
    pending: list[tuple[Path, bool]] = []
    for lockfile in locks:
        relative = lockfile.relative_to(root)
        written = lockfile.is_file()
        if written and not (ask_git and lockfile.is_symlink()):
            if str(relative) not in listed:
                raise ValueError(ignored_text(relative, ""))
        elif ask_git:
            pending.append((relative, written))
    if not pending:
        return
    done = subprocess.run(
        ["git", "check-ignore", "-z", "--stdin"],
        cwd=root,
        input="\0".join(relative.as_posix() for relative, _ in pending) + "\0",
        capture_output=True,
        text=True,
        check=False,
    )
    ignored = set(done.stdout.split("\0")) - {""}
    for relative, written in pending:
        if relative.as_posix() in ignored:
            raise ValueError(ignored_text(relative, "" if written else INSTALL_STEP))


def resolve_file_url(base: Path, spec: str) -> Path | None:
    """Resolve a local file path or file: URL relative to base; None for non-file schemes."""
    from urllib.parse import unquote, urljoin, urlparse

    base_uri = base.resolve().as_uri().rstrip("/") + "/"
    parsed = urlparse(urljoin(base_uri, spec))
    if parsed.scheme != "file":
        return None
    return Path(unquote(parsed.path)).resolve()


def replace_file(
    target: Path,
    content: bytes | str,
    mode: int | None = None,
    *,
    follow_symlink: bool = False,
) -> None:
    """Swap in the whole file atomically via mkstemp so readers never see partial writes."""
    from tool_setup import replace_file as atomic_replace

    atomic_replace(target, content, mode, follow_symlink=follow_symlink)


def left_out() -> list[str]:
    """What each Git listing adds at its end, so that the second look of a Stop sees no path of `LEFT_OUT`; nothing while no path is hidden."""
    return [f":(exclude,top,literal){name}" for name in sorted(LEFT_OUT)]


def git_stdout(root: Path, *args: str, env: dict[str, str] | None = None) -> str | None:
    """Run git in root and return stdout when exit code is 0, else None; a guarded check (`env`) starts it through the guarded runner, which refuses any other exit."""
    if env is not None:
        from worktree_guard import guarded_run

        return guarded_run(["git", *args], root, env, answers=(0,))[1]
    done = subprocess.run(
        ["git", *args],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def update_branch_tip(root: Path) -> str:
    return (
        git_stdout(root, "rev-parse", "--verify", "--quiet", UPDATE_REF) or ""
    ).strip()


def moved_from(read: "Callable[[str], str | None]", new: str, old: object) -> bool:
    """The update commit says that it moved `old` to `new`: the search for a commit without these words then leaves it."""
    subject = f"^{UPDATE_SUBJECT}{new}"
    words = f"{subject}..{UPDATE_ORIGIN}{old}[.]"
    before = read(f"{UPDATE_REF}^{{/{subject}}}^{{/!-{words}}}")
    return before not in (None, new)


def dependency_free(directory: Path) -> bool:
    """Bun deletes the lockfile of a package that declares nothing to install."""
    path = directory / "package.json"
    manifest = read_project_file(path) if path.is_file() else None
    fields = (
        "dependencies",
        "devDependencies",
        "optionalDependencies",
        "peerDependencies",
    )
    return (
        isinstance(manifest, dict)
        and not manifest.get("workspaces")
        and not any(manifest.get(key) for key in fields)
    )


def workspace_matches(relative: str, members: list[str]) -> bool:
    return any(
        fnmatchcase(relative, pattern)
        for pattern in members
        if not pattern.startswith("!")
    ) and not any(
        fnmatchcase(relative, pattern[1:])
        for pattern in members
        if pattern.startswith("!")
    )


SIZED_SUFFIXES = (".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts")
SIZED_SUFFIXES += (".cts", ".dart", ".sh", ".bash")


DISK_TEMPORARY = Path("/var/tmp")


def temporary_root() -> Path:
    """Biome skips its React rules for files below a hidden folder, so avoid one."""
    import tempfile

    root = Path(tempfile.gettempdir())
    hidden = any(part.startswith(".") for part in root.resolve().parts)
    return VISIBLE_TEMP if hidden else root


def shared_tool_folder() -> Path:
    runner_temp = os.environ.get("RUNNER_TEMP")
    return (Path(runner_temp) if runner_temp else temporary_root()) / "hard-eng-tools"


def sized_source(name: str) -> bool:
    if not name.endswith(SIZED_SUFFIXES):
        return False
    if "/." not in name and ("/" in name or name[0] != "."):
        return True
    base = name.rpartition("/")[2]
    return base[0] != "." or PurePosixPath(base).suffix in SIZED_SUFFIXES


PROBLEMS_FILE = ".hard-eng/problems.jsonl"
PROBLEMS_HEADER = "Hard Eng: open problems; close each with `python3 .hooks/hard-eng.py problem close <number>`:"
PROBLEM_KINDS = ("missing-file", "credential", "silent-tool-failure", "blocked")
CLAUDE_TEXT = (
    ".claude/rules/",
    ".claude/commands/",
    ".claude/agents/",
    ".claude/output-styles/",
)


def instruction_name(
    root: Path, name: str, checked: dict[str, bool] | None = None
) -> bool:
    if not name.endswith(".md"):
        return False
    base = name.rpartition("/")[2]
    if base == "SKILL.md" or base.startswith(("AGENTS", "CLAUDE")):
        return True
    if name.startswith(CLAUDE_TEXT):
        return True
    skill, found, rest = f"/{name}".partition("/references/")
    if not found:
        return False
    if rest.startswith("official/") and matches_official_copy(root, name, checked):
        return False
    return (root / skill[1:] / "SKILL.md").is_file()


def instruction_lint(
    root: Path, added: dict[str, list[tuple[int, str]]], changed: set[str]
) -> None:
    checked: dict[str, bool] = {}
    lint = {
        name: lines
        for name, lines in added.items()
        if instruction_name(root, name, checked)
    }
    skills = [
        name
        for name in changed
        if name.startswith(".agents/skills/")
        and name.count("/") > 2
        and name.endswith(".md")
    ]
    if lint or skills:
        from rule_files import instruction_check

        instruction_check(root, lint, skills)


def problem_note(root: Path | str) -> str:
    if not os.access(f"{root}/{PROBLEMS_FILE}", os.F_OK):
        return ""
    from failures import problem_notice

    return problem_notice(Path(root))


def git_file(root: Path, base: str, name: str) -> str | None:
    """Read a committed file from `base`, cached while `references` is kept."""
    return keep(
        "references",
        ("git_file", str(root), base, name),
        lambda: git_stdout(root, "show", f"{base}:{name}"),
    )
