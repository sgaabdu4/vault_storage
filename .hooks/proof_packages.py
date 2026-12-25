"""What a kept proof depends on, with no key when a part has no known form, and the rows of a quick run that their records still prove."""

import hashlib
import json
import os
import platform
import re
import shutil
import sys
from collections.abc import Callable, Collection, Iterator, Sequence
from functools import partial
from pathlib import Path, PurePosixPath
from typing import NamedTuple, TypedDict, cast

from gate_cache import UNNAMED as UNREADABLE
from gate_cache import (
    digest,
    environment_values,
    file_digest,
    file_entry,
    read_entry,
    verdict_code,
    write_entry,
)
from gate_config import (
    Gate,
    Group,
    changed_files,
    config_groups,
    parse_config,
)
from gate_schedule import CI_LEAVES, Check
from gate_times import known_store
from generated_marks import held_listing, listing_pairs
from plans import default_branch_point
from project_files import (
    KEPT,
    PYTEST_FILES,
    git_folder,
    is_ci_env,
    keep,
    keeping,
    read_project_file,
)
from project_setup import project_scripts
from run_recap import (
    JS_SUFFIXES,
    NO_DART,
    Tally,
    _all_test_groups,
    _is_test_input,
    _test_language,
)
from tool_setup import managed_command
from untrusted_input import jsonc_config

BUN_LOCKS = ("bun.lock", "bun.lockb")


SETTINGS = frozenset(
    {*PYTEST_FILES, *BUN_LOCKS, "uv.lock", "uv.toml", "poetry.lock", "package.json"}
    | {"bunfig.toml", "pubspec.yaml", "pubspec.lock", "build.yaml", "l10n.yaml"}
)
DART_RECORDS = ("package_config.json", "package_graph.json", "build/asset_graph.json")
NAMED_VARIABLE = re.compile(r"\$\{?(\w+)")


TOOL_VARIABLES = tuple(
    f"{tool}_" for tool in ("UV", "PYTEST", "BUN", "NODE", "DART", "FLUTTER", "PUB")
)


NARROW_FLAGS = (
    "--without-dependents",
    "--related-tests",
    "--only-language",
    "--skip-language",
)


PINNED = re.compile(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?")


BUN_HASH = re.compile(r"sha\d+-[A-Za-z0-9+/]+=*")


COMMIT = re.compile(r"[0-9a-f]{40}")


HEX_HASH = re.compile(r"[0-9a-f]{64}")


ADDRESS = re.compile(r"(?:file://|\.\.)(?:/[\w.~!$&'()*+,;=:@-]+)*/?", re.ASCII)


BUN_LOCK_KEYS = frozenset(
    {"lockfileVersion", "configVersion", "workspaces", "packages", "overrides"}
    | {"trustedDependencies", "patchedDependencies", "catalog", "catalogs"}
)


BUN_CODE = JS_SUFFIXES | {".wasm", ".node"}


type PackageReader = Callable[[Path, Group, Gate], list[object]]


type SdkReader = Callable[[Path], list[str]]


type BunInstall = tuple[set[Path], list[object]]


type BunReader = Callable[[Path, Path], BunInstall]


class Unnamed(ValueError):
    """An input that the key cannot name."""


def _need(known: object) -> None:
    if not known:
        raise Unnamed


def _program(command: str) -> list[object]:
    _need(all(map(os.path.isabs, os.get_exec_path())))
    found = shutil.which(command)
    if found is None:
        raise Unnamed
    path = Path(found).resolve()
    facts = path.stat()
    return [str(path), facts.st_size, facts.st_mtime_ns]


class Covered:
    """The files of the checkout that a key names."""

    def __init__(self, root: Path) -> None:
        _need(root.is_absolute())
        self.top = root.resolve()
        self.names = {name for _, name in listing_pairs(held_listing(root) or "")}
        self.packages: set[Path] = set()
        self.modules: set[Path] = set()

    def lists(self, file: Path) -> bool:
        return (
            file.is_relative_to(self.top)
            and file.relative_to(self.top).as_posix() in self.names
        )

    def above(self, home: Path, name: str) -> Path:
        """The nearest folder from the package up to the checkout that holds the file."""
        for folder in (home.resolve(), *home.resolve().parents):
            if folder.is_relative_to(self.top) and (folder / name).is_file():
                return folder
        raise Unnamed

    def real(self, path: Path) -> Path:
        """This folder of the checkout, when its path is absolute and no part of it is a link."""
        place = Path(os.path.normpath(path))
        _need(place.is_relative_to(self.top) and place.is_dir())
        _need(path.resolve() == place)
        return place

    def walk(self, folder: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        """Each folder with its files, but dot folders and `node_modules`, whose places it keeps."""
        for here, folders, files in os.walk(folder):
            if "node_modules" in (*folders, *files):
                self.modules.add(Path(here))
            folders[:] = [n for n in folders if n != "node_modules" and n[0] != "."]
            yield here, folders, files

    def folder(
        self, base: Path, path: str, manifest: str, code: frozenset[str] = frozenset()
    ) -> Path:
        """The folder of a path package, when the path is relative and Git lists the manifest and each code file in it."""
        folder = (base / path).resolve()
        _need(not Path(path).is_absolute() and self.lists(folder / manifest))
        for here, folders, files in self.walk(folder):
            links = [n for n in folders if Path(here, n).is_symlink()]
            wanted = [*links, *(n for n in files if Path(n).suffix in code)]
            _need(all(self.lists(Path(here, name).resolve()) for name in wanted))
            self.packages.update((Path(here), *(Path(here, name) for name in wanted)))
        return folder


def _bun_lock(covered: Covered, base: Path) -> set[Path]:
    """The folders that a `bun.lock` installs for, each other than its own covered by the key; each other entry is a pinned registry entry."""
    _need(not (base / "bun.lockb").exists())
    lock = cast(
        dict[str, dict[str, list[str]]],
        jsonc_config("bun.lock", (base / "bun.lock").read_text()),
    )
    _need(lock.keys() <= BUN_LOCK_KEYS)
    names = {name for name in lock["workspaces"] if name}
    for entry in lock["packages"].values():
        _need(entry[0].count("@", 1) == 1)
        place = entry[0].rpartition("@")[2]
        if place.startswith("workspace:") and len(entry) == 1:
            names.add(place.removeprefix("workspace:"))
        else:
            _need(len(entry) == 4 and PINNED.fullmatch(place))
            _need(BUN_HASH.fullmatch(entry[3]))
    for name in names:
        covered.real(base / name)
    return {
        base,
        *(covered.folder(base, name, "package.json", BUN_CODE) for name in names),
    }


def _in_store(reached: Path, stores: Collection[Path]) -> bool:
    """The path lies in a part of a `node_modules` folder that the key names."""
    inside = [reached.relative_to(s).parts for s in stores if reached.is_relative_to(s)]
    return any(parts and (parts[0] == ".bun" or parts[0][0] != ".") for parts in inside)


def _installed(
    modules: str, stores: Collection[Path], paths: Collection[Path]
) -> Iterator[object]:
    """Each package in a real `node_modules` folder with the time of its install; a link must reach a part of a path package that the key names, or an installed package."""
    _need(not os.path.islink(modules))
    if not os.path.exists(modules):
        return
    with os.scandir(modules) as entries:
        for entry in sorted(entries, key=lambda found: found.name):
            if entry.is_symlink():
                reached = Path(entry.path).resolve()
                _need(entry.name[0] != ".")
                _need(reached in paths or _in_store(reached, stores))
                yield entry.name, os.readlink(entry.path)
                continue
            _need(entry.is_dir())
            if entry.name == ".bun":
                for kept in sorted(os.listdir(entry.path)):
                    shared = "" if kept == "node_modules" else "node_modules"
                    yield kept
                    place = os.path.join(entry.path, kept)
                    _need(not os.path.islink(place))
                    yield from _installed(os.path.join(place, shared), stores, ())
            elif entry.name == ".bin":
                yield from _installed(entry.path, stores, ())
            elif entry.name[0] == "@":
                yield from _installed(entry.path, stores, paths)
            else:
                yield entry.name, entry.stat().st_mtime_ns
                nested = os.path.join(entry.path, "node_modules")
                yield from _installed(nested, stores, ())


def _bun_install(root: Path, base: Path) -> BunInstall:
    """The workspaces of the lock in this folder, and what each `node_modules` holds for them; one at any other place must belong to a lock of its own."""
    covered = Covered(root)
    spaces = _bun_lock(covered, base)
    for _ in covered.walk(base):
        pass
    stores, found = [space / "node_modules" for space in sorted(spaces)], list[object]()
    for modules in stores:
        found.append(os.path.relpath(modules, base))
        found.extend(_installed(str(modules), stores, covered.packages))
    for other in sorted(covered.modules - spaces):
        if other not in spaces:
            more, inner = _bun_install(root, other)
            spaces |= more
            found.append(inner)
    return spaces, found


def _held_install(root: Path, base: Path) -> BunInstall:
    key = ("bun install", str(root), str(base))
    return keep("references", key, partial(_bun_install, root, base))


def _bun_packages(
    root: Path, group: Group, gate: Gate, install: BunReader
) -> list[object]:
    home, top = root / group["path"], root.resolve()
    folder = _bun_home(root, group, gate)

    def above(*starts: Path) -> list[Path]:
        folders = (f for start in starts for f in (start, *start.parents))
        return [f for f in dict.fromkeys(folders) if f.is_relative_to(top)]

    homes = above(folder.resolve(), home.resolve())
    bases = [h for h in homes if any((h / name).exists() for name in BUN_LOCKS)]
    installs = [install(root, base) for base in bases]
    owned = {space for spaces, _ in installs for space in spaces}
    held = {h for h in above(*homes, *owned) if os.path.lexists(h / "node_modules")}
    _need(folder.resolve() in owned and held <= owned)
    bun = managed_command(["bun"], folder)[0]
    if CI_LEAVES.is_set():
        from bun_reach import pinned_bun

        bun = str(pinned_bun()[1] / "bun")
    patches = [file_entry(h / str(patch)) for h in homes for patch in _patches(h)]
    return [_program(bun), patches, [found for _, found in installs]]


def _patches(home: Path) -> list[object]:
    if not (home / "package.json").is_file():
        return []
    patched = read_project_file(home / "package.json").get("patchedDependencies")
    return sorted(patched.values()) if isinstance(patched, dict) else []


class DartSource(TypedDict):
    path: str
    relative: bool
    sha256: str


class DartEntry(TypedDict):
    source: str
    version: str
    description: DartSource


def _address(raw: str) -> str:
    """The path that an address of the package records names, absolute or from the folder of the records. An address with an escape is refused, so the text of the file is the path; a `..` stands only at its start."""
    _need(ADDRESS.fullmatch(raw))
    path = raw.removeprefix("file://")
    _need(os.path.normpath(path) == path.rstrip("/"))
    return path


def _dart_packages(
    root: Path, group: Group, gate: Gate, sdk: SdkReader
) -> list[object]:
    """Each entry of the lock is a pinned hosted package, a path package or a package of a named Flutter SDK, and each installed record agrees with the lock."""
    home, command = root / group["path"], " ".join(gate["command"])
    covered = Covered(root)
    base = covered.above(home, ".dart_tool/package_config.json")
    covered.real(base / ".dart_tool")
    lock = _pub_lock(base / "pubspec.lock")
    config = json.loads((base / ".dart_tool/package_config.json").read_text())
    records = {r["name"]: _address(r["rootUri"]) for r in config["packages"]}
    _need("chrome" not in command and lock.keys() <= records.keys())
    of_sdk = {name for name, entry in lock.items() if entry["source"] == "sdk"}
    for name in records.keys() - of_sdk:
        _dart_record(covered, base, name, records[name], lock.get(name))
    facts = [""]
    if of_sdk:
        place = _address(config["flutterRoot"])
        for name in of_sdk:
            _need(lock[name]["description"] == "flutter")
            folders = (f"{place}/packages/{name}", f"{place}/bin/cache/pkg/{name}")
            _need(records[name] in folders)
        _need(os.path.isabs(place))
        facts = [place, *sdk(Path(place))]
    return [*facts]


def _dart_record(
    covered: Covered, base: Path, name: str, path: str, entry: DartEntry | None
) -> None:
    if entry is not None and entry["source"] == "hosted":
        _need(PINNED.fullmatch(entry["version"]))
        _need(HEX_HASH.fullmatch(entry["description"]["sha256"]))
        *_, hosted, _, installed = path.rstrip("/").split("/")
        _need((hosted, installed) == ("hosted", f"{name}-{entry['version']}"))
        _need(os.path.isabs(path) and not os.path.islink(path.rstrip("/")))
        return
    folder = covered.folder(base / ".dart_tool", path, "pubspec.yaml")
    if entry is not None:
        place = entry["description"]
        _need(entry["source"] == "path" and place["relative"] is True)
        _need((base / place["path"]).resolve() == folder)


def _flutter_sdk(root: Path) -> list[str]:
    """The version and revision in the file that Flutter's own tool reads; Flutter renews that file only at its next start, so the revision must also be the commit of the SDK's checkout."""
    facts = json.loads((root / "bin/cache/flutter.version.json").read_text())
    version, revision = facts["frameworkVersion"], facts["frameworkRevision"]
    _need(PINNED.fullmatch(version) and COMMIT.fullmatch(revision))
    _need(_checked_out(root) == revision)
    return [version, revision]


def _checked_out(root: Path) -> str:
    """The commit of a checkout, read from Git's own files."""
    from forge import common_folder

    head = (git_folder(root) / "HEAD").read_text().strip()
    if not head.startswith("ref: "):
        return head
    branch, common = head.removeprefix("ref: "), common_folder(root)
    if (common / branch).is_file():
        return (common / branch).read_text().strip()
    packed = map(str.split, (common / "packed-refs").read_text().splitlines())
    return {words[1]: words[0] for words in packed if len(words) == 2}[branch]


def _held_sdk(root: Path) -> list[str]:
    return keep("references", ("flutter sdk", str(root)), partial(_flutter_sdk, root))


def _pub_lock(path: Path) -> dict[str, DartEntry]:
    try:
        import yaml
    except ImportError:
        raise Unnamed from None
    try:
        return yaml.safe_load(path.read_text())["packages"]
    except yaml.YAMLError:
        raise Unnamed from None


def _packages(
    root: Path,
    group: Group,
    gate: Gate,
    sdk: SdkReader = _flutter_sdk,
    install: BunReader = _bun_install,
) -> list[object]:
    """What the test run takes from the installed tools and packages; `Unnamed` when a part of it is not of a known form."""
    if group.get("language") == "javascript":
        return _bun_packages(root, group, gate, install)
    _need(group.get("language") == "dart")
    return _dart_packages(root, group, gate, sdk)


def _python_packages(root: Path, home: Path) -> list[object]:
    """The `uv` program, the named environment and each package of the `.venv` folders from the package up to the checkout, with the time of its install."""
    top = root.resolve()
    folders = [f for f in (home, *home.parents) if f.is_relative_to(top)]
    found = [
        (os.path.relpath(place, top), place.stat().st_mtime_ns)
        for folder in folders
        for place in sorted(folder.glob(".venv/lib/python*/site-packages/*.dist-info"))
    ]
    uv = _program("uv") if shutil.which("uv") else []
    return [uv, os.environ.get("VIRTUAL_ENV", ""), found]


def row_packages(
    read: PackageReader, root: Path, group: Group, gate: Gate
) -> list[object]:
    """The packages that the record of a proved row names; a language with no reader of its packages names none."""
    if group.get("language") == "python":
        return _python_packages(root, (root / group["path"]).resolve())
    return read(root, group, gate) if group.get("language") == "javascript" else []


def _held_packages(root: Path, group: Group, gate: Gate) -> list[object]:
    """The packages as this check first read them, for every key but the one that proves that a run changed nothing."""
    key = ("packages", str(root), group["path"], json.dumps(gate))
    read = partial(_packages, root, group, gate, _held_sdk, _held_install)
    return keep("references", key, read)


type TestName = tuple[str, str, str]


type ProgramReader = Callable[[Path, Check, TestName, str], list[object]]


type ProvedRow = tuple[str, list[list[object]] | None]


# What the modules of the proof read from the command of a gate. A repeat takes it from its record, so it loads none of them.
DERIVED = "derived"


FROM_RECORD = ("from the record", "")


def derived[T](
    kind: str, root: Path, group: Group, gate: Gate, make: Callable[[], T]
) -> T:
    key = (kind, str(root), group["path"], json.dumps(gate, sort_keys=True))
    held = KEPT.get(DERIVED, {})
    _need(FROM_RECORD not in held or key in held)
    return keep(DERIVED, key, make)


def _overlays(root: Path, group: Group, gate: Gate) -> list[str]:
    def read() -> list[str]:
        from regression_commands import setup_overlay_paths

        return sorted(setup_overlay_paths(root, group, gate))

    return derived("settings", root, group, gate, read)


def _bun_home(root: Path, group: Group, gate: Gate) -> Path:
    """The folder that `bun test` runs in."""
    home = root / group["path"]

    def read() -> str:
        from regression_js_dart import bun_parts

        folder = bun_parts(gate["command"], home)[2]
        return "" if folder.resolve() == home.resolve() else str(folder)

    return home / derived("bun folder", root, group, gate, read)


def _no_program(*_args: object) -> list[object]:
    """A quick run proves no Dart row, so its record holds no Dart program."""
    raise Unnamed


def _dart_files(root: Path) -> Iterator[Path]:
    """Each file that the generator rules compare with the pre-fix tree, also when Git ignores it."""
    for folder, folders, names in os.walk(root):
        folders[:] = [n for n in folders if n != "node_modules" and n[0] != "."]
        for name in names:
            if name in SETTINGS or name.endswith((".dart", ".arb")):
                yield Path(folder, name)
        if "pubspec.yaml" in names:
            yield from (Path(folder, ".dart_tool", record) for record in DART_RECORDS)


def _settings(root: Path, checks: Sequence[tuple[Check, str]]) -> list[object]:
    """Each settings, lock and generator file that a proof reads outside its own tree: in the folders from its test and its package up to the top of the disk."""
    paths: set[Path] = set()
    for (group, gate), test in checks:
        for start in ((root / test).parent, root / group["path"]):
            folders = (start.resolve(), *start.resolve().parents)
            paths.update(folder / name for folder in folders for name in SETTINGS)
        paths.update(root / name for name in _overlays(root, group, gate))
        if group.get("language") == "dart":
            paths.update(_dart_files(root.resolve()))
    top = root.resolve()
    return [
        (os.path.relpath(path, top), entry)
        for path in sorted(paths)
        if (entry := file_entry(path)) is not None
    ]


def _environment(root: Path, group: Group, gate: Gate) -> list[tuple[str, str]]:
    """The variables of the test tools and those that the gate's own command names."""
    homes = {root / group["path"]}
    if group.get("language") == "javascript":
        homes.add(_bun_home(root, group, gate))
    scripts = [text for home in homes for text in project_scripts(home).values()]
    text = " ".join([*gate["command"], *map(str, scripts)])
    return environment_values("PYTHON", *TOOL_VARIABLES, *NAMED_VARIABLE.findall(text))


def proof_inputs(
    root: Path,
    checks: Sequence[tuple[Check, TestName]],
    packages: PackageReader,
    program: ProgramReader = _no_program,
) -> list[object]:
    installed = [packages(root, *check) for check, _ in checks]
    return [
        verdict_code(),
        platform.system(),
        platform.machine(),
        installed,
        [
            program(root, check, test, str(found[0]))
            for (check, test), found in zip(checks, installed, strict=True)
            if check[0].get("language") == "dart"
        ],
        _settings(root, [(check, test[0]) for check, test in checks]),
        [
            (
                group["path"],
                group.get("language"),
                gate,
                _environment(root, group, gate),
            )
            for (group, gate), _ in checks
        ],
    ]


class FixedRow(NamedTuple):
    """A row with its fix; an open fix has no commit yet. `code` holds the blob ids before the fix, and `heads` those of its files at the last commit."""

    path: str
    leaf: str
    node: str
    files: frozenset[str]
    fix_sha: str
    code: dict[str, str]
    heads: dict[str, str]


def in_tests(path: str, files: frozenset[str], name: str) -> bool:
    """The tree before the fix takes this file from the checkout."""
    return name == path or (_is_test_input(name) and name not in files)


def blob_id(path: Path, like: str) -> str:
    """The id that Git gives to the bytes of this file, in the hash of `like`."""
    if not path.is_file():
        return ""
    body = path.read_bytes()
    name = "sha256" if len(like) == 64 else "sha1"
    return hashlib.new(
        name, b"blob %d\0" % len(body) + body, usedforsecurity=False
    ).hexdigest()


def changed_now(root: Path, row: FixedRow, changed: set[str]) -> bool:
    """The work tree holds the open fix: a file of the row differs from the last commit."""
    return bool(row.fix_sha) or any(
        blob_id(root / name, blob) != blob
        for name, blob in row.heads.items()
        if name in changed
    )


def row_key(root: Path, row: FixedRow, changed: set[str]) -> str:
    """The content of a row: its tests as they are now and the code before its fix, so an edit or the commit of an open fix changes nothing."""
    tests = sorted(
        {row.path, *(n for n in changed if in_tests(row.path, row.files, n))}
    )
    return digest(
        "row",
        (row.path, row.leaf, row.node, sorted(row.files)),
        [(name, file_entry(root / name)) for name in tests],
        row.heads | row.code,
    )


def head_moved(row: FixedRow, present: dict[str, str], proved: object) -> bool:
    """A file of the row with no open edit has other content than when its test last passed at the head."""
    held = cast(dict[str, str], proved)
    return any(
        present[name] == blob != held.get(name) for name, blob in row.heads.items()
    )


def tests_gates(root: Path) -> list[Check]:
    config = root / "hard-eng.gates.json"
    return _all_test_groups(config_groups(parse_config(config.read_text())))


def row_owners(gates: list[Check], path: str) -> list[Check]:
    """The tests gates of the nearest package above a test."""
    language = _test_language(path)
    if language is None:
        return []
    languages = {"javascript", "deno"} if language == "javascript" else {language}
    rel = PurePosixPath(path)
    candidates = [
        (group, gate)
        for group, gate in gates
        if group.get("language") in languages and rel.is_relative_to(group["path"])
    ]
    depth = max((len(PurePosixPath(g["path"]).parts) for g, _ in candidates), default=0)
    return [
        (g, t) for g, t in candidates if len(PurePosixPath(g["path"]).parts) == depth
    ]


def row_inputs(
    root: Path,
    gates: list[Check],
    row: FixedRow,
    read: PackageReader,
) -> ProvedRow | None:
    """A digest of what a proof takes from outside the branch, with what its modules read from the gate for the next check; None when a part of it has no name."""
    test = (row.path, row.leaf, row.node)
    checks = [(owner, test) for owner in row_owners(gates, row.path)]
    try:
        with keeping(DERIVED):
            found = digest(proof_inputs(root, checks, partial(row_packages, read)))
            held = [[[k, *key], v] for (k, _, *key), v in KEPT[DERIVED].items() if key]
            elsewhere = any(
                k[0] == "bun folder" and v for k, v in KEPT[DERIVED].items()
            )
    except UNREADABLE:
        return None
    # Settings in another folder than the package's are no part of the inputs, so they cannot stand for a new read.
    return found, None if elsewhere else held


def place(root: Path) -> str:
    """What the modules of the proof read beside the inputs."""
    return digest("place", str(root), os.environ.get("PATH"), os.environ.get("HOME"))


def _from_record(
    root: Path, gates: list[Check], row: FixedRow, entry: dict[str, object]
) -> ProvedRow | None:
    held = cast(list[tuple[list[str], object]] | None, entry.get(DERIVED))
    if held is None or entry.get("place") != place(root):
        return None
    with keeping(DERIVED):
        KEPT[DERIVED][FROM_RECORD] = True
        for (kind, *key), value in held:
            KEPT[DERIVED][(kind, str(root), *key)] = value
        read = partial(_packages, install=_held_install)
        return row_inputs(root, gates, row, read)


class Noted(NamedTuple):
    """The changed plans with a `Regression:` row that the plan checks of a quick run noted, the changed files and the branch point."""

    plans: list[Path]
    changed: set[str]
    point: str


def noted_plans(root: Path) -> Noted | None:
    plans, noted = cast(
        tuple[list[Path], set[str] | None],
        KEPT["references"][("regression rows", str(root))],
    )
    point = default_branch_point(root)
    if point is None:
        return None
    return Noted(plans, noted or changed_files(root, point) or set(), point)


def rows_file(root: Path, noted: Noted) -> tuple[Path, str] | None:
    """The record of the rows that a search found for these plans at this commit."""
    folder = known_store(root)
    try:
        plans = [
            (str(path.relative_to(root)), file_digest(path)) for path in noted.plans
        ]
        found = (verdict_code(), _checked_out(root), noted.point, sorted(noted.changed))
        key = digest("rows", found, plans)
    except UNREADABLE:
        return None
    return (folder / f"rows-{key}.json", key) if folder else None


def keep_rows(path: Path, key: str, rows: list[FixedRow]) -> None:
    held = [
        ((*row[:3], sorted(row.files)), row.fix_sha, row.code, row.heads)
        for row in rows
    ]
    write_entry(path, {"key": key, "rows": held})


def held_rows(entry: dict[str, object]) -> list[FixedRow]:
    held = cast(
        list[
            tuple[tuple[str, str, str, list[str]], str, dict[str, str], dict[str, str]]
        ],
        entry["rows"],
    )
    return [
        FixedRow(path, leaf, node, frozenset(files), sha, code, heads)
        for (path, leaf, node, files), sha, code, heads in held
    ]


def narrow_run(shard: str | None) -> bool:
    """A run that starts no proof."""
    cut = 2 if os.environ.get("CI") or is_ci_env() else 4
    return shard == "merge" or any(
        arg.startswith(NARROW_FLAGS[:cut]) for arg in sys.argv[1:]
    )


def _row_held(
    root: Path, folder: Path, gates: list[Check], row: FixedRow, noted: Noted
) -> str | None:
    """Nothing when a record still proves the row, the reason when it still owes it, else None; each Dart row is owed."""
    if _test_language(row.path) == "dart":
        return NO_DART
    key = row_key(root, row, noted.changed)
    entry = read_entry(folder / f"row-{key}.json", key)
    if entry is None or (made := _from_record(root, gates, row, entry)) is None:
        return None
    present = {name: blob_id(root / name, noted.point) for name in row.files}
    owed = str(entry.get("owed", ""))
    # An owed row whose record holds the whole checkout is compared in `proof_owner.py`.
    if owed and (present != entry["heads"] or entry["checkout"] is not None):
        return None
    if made[0] != entry["inputs"] or head_moved(row, present, entry["heads"]):
        return None
    return owed


def rows_hold(root: Path) -> bool:
    """Each fixed row of a quick run is still proved or owed by its record, so no search and no proof starts, and none of their modules loads."""
    if narrow_run(None):
        return True
    noted = noted_plans(root)
    if noted is None:
        return True
    record = rows_file(root, noted)
    entry = read_entry(*record) if record else None
    if record is None or entry is None:
        return False
    rows = [r for r in held_rows(entry) if changed_now(root, r, noted.changed)]
    gates = tests_gates(root) if rows else []
    tally = Tally()
    for row in rows:
        owed = _row_held(root, record[0].parent, gates, row, noted)
        if owed is None:
            return False
        if owed:
            tally.owe(owed, row[:5])
        else:
            tally.ran += 1
            tally.kept += 1
    tally.report(0)
    return True
