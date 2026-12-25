"""The one owner of which files `linguist-generated` or `linguist-vendored` marks hide: an exact path with a folder, a fixed generator suffix, or a folder that is a byte copy of a judged package; never a catch-all."""

import os
import re
import subprocess
import sys
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from project_files import GIT_LISTING, git_folder, is_ci_env, left_out

GENERATED_KEYS = {"linguist-generated", "linguist-vendored"}
ONE_COMMIT = "HARD_ENG_ONE_COMMIT"
PROOFS: dict[tuple[Path, str], str | None] = {}
SOURCES: dict[tuple[Path, str], str] = {}
ON_DISK: dict[tuple[Path, str], bool] = {}
INDEXES: dict[Path, dict[str, str]] = {}
PUBSPECS: dict[Path, dict[str, bytes]] = {}
MARKED_PACKAGES: dict[Path, dict[str, bool]] = {}
MARKS: dict[tuple[Path, int, int, frozenset[str]], list[str]] = {}
TOPS: dict[Path, Path] = {}
AT_TOP: set[Path] = set()
CLAIMED: dict[Path, tuple[list[str], set[str]]] = {}
LISTED: dict[Path, tuple[frozenset[str], set[str]]] = {}
LISTINGS: dict[Path, str] = {}
ASKED: dict[Path, tuple[set[str], set[str]]] = {}
GENERATOR_SUFFIXES = (".g.dart", ".gr.dart", ".freezed.dart")


def has_glob(text: str) -> bool:
    return any(char in text for char in "*?[")


def generator_name(name: str) -> bool:
    return all(char.isalnum() or char in "_*-" for char in name)


def mark_kind(pattern: str) -> str | None:
    plain = pattern.strip("/")
    if not has_glob(plain):
        return "exact" if "/" in plain or pattern.startswith("/") else None
    last = plain.split("/")[-1]
    if any(
        last.endswith(suffix) and generator_name(last.removesuffix(suffix))
        for suffix in GENERATOR_SUFFIXES
    ):
        return "suffix"
    return "folder" if last == "**" and plain != "**" else None


def regex(pattern: str) -> re.Pattern[str]:
    anchored = pattern.startswith("/") or "/" in pattern.strip("/")
    text = ""
    parts = pattern.strip("/").split("/")
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if part == "**":
            text += ".*" if last else "(?:.*/)?"
            continue
        text += re.escape(part).replace(r"\*", "[^/]*").replace(r"\?", "[^/]") + (
            "" if last else "/"
        )
    return re.compile(text if anchored else f"(?:.*/)?{text}")


def marks(attribute_file: Path, keys: set[str]) -> list[str]:
    try:
        seen = attribute_file.stat()
    except OSError:
        return []
    token = (attribute_file, seen.st_mtime_ns, seen.st_size, frozenset(keys))
    if token not in MARKS:
        MARKS[token] = read_marks(attribute_file, keys)
    return MARKS[token]


def read_marks(attribute_file: Path, keys: set[str]) -> list[str]:
    import shlex

    found = []
    for line in attribute_file.read_text(errors="replace").splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            words = line.split()
        if len(words) < 2:
            continue
        if any(
            word.split("=")[0] in keys and word.split("=")[-1] != "false"
            for word in words[1:]
        ):
            found.append(words[0])
    return found


def repository_top(root: Path) -> Path:
    if root not in TOPS:
        folder = root.resolve()
        TOPS[root] = next(
            (
                parent
                for parent in (folder, *folder.parents)
                if (parent / ".git").exists()
            ),
            folder,
        )
        if TOPS[root] == folder:
            AT_TOP.add(root)
    return TOPS[root]


def package_name(text: str) -> str | None:
    for line in text.splitlines():
        if line.startswith("name:"):
            return line.partition(":")[2].strip() or None
    return None


def reset() -> None:
    PROOFS.clear()
    SOURCES.clear()
    INDEXES.clear()
    PUBSPECS.clear()
    MARKED_PACKAGES.clear()
    MARKS.clear()
    TOPS.clear()
    AT_TOP.clear()
    CLAIMED.clear()
    LISTINGS.clear()
    ASKED.clear()


def listed_with_blobs(root: Path) -> list[str]:
    """The tracked and unignored untracked paths, in one `ls-files -s` call whose blob ids the derived-copy proof reuses, so the proof asks Git for no second listing. Outside Hard Eng's pre-push snapshot and a CI job, whose checkouts are fresh, `--modified` tags each tracked file that differs from the index."""
    top = repository_top(root)
    one_commit = pre_push_snapshot(top) or is_ci_env()
    compare = [] if one_commit else ["--modified"]
    listed = subprocess.check_output(
        [
            *GIT_LISTING,
            "ls-files",
            "-v",
            "-s",
            "-z",
            "--cached",
            "--others",
            *compare,
            "--exclude-standard",
            *left_out(),
        ],
        cwd=root,
        text=True,
    )
    if root.resolve() == top:
        LISTINGS[top] = listed
        INDEXES.pop(top, None)
    return sorted(listed_paths(listed))


def pre_push_snapshot(top: Path) -> bool:
    """Hard Eng's own pre-push snapshot, which names its folder in `ONE_COMMIT`: a fresh checkout of one commit whose tracked files equal the index, so the listing skips the work tree compare that would hash every racily clean file."""
    return os.environ.get(ONE_COMMIT) == str(top)


def listing_pairs(listed: str) -> list[tuple[str, str]]:
    """The (stage facts, path) of each entry of a tagged `ls-files -v -s -z` listing, split in one pass; an untracked `? ` entry has no facts, and a path that holds a tab takes the slower split by entry."""
    tokens = ("\0" + listed).replace("\0? ", "\0\0").replace("\t", "\0").split("\0")
    if len(tokens) == 2 * listed.count("\0") + 2:
        return list(zip(tokens[1::2], tokens[2::2], strict=False))
    return [
        ("", entry[2:]) if entry[:2] == "? " else (meta, path)
        for entry in listed.split("\0")
        if entry
        for meta, _, path in [entry.partition("\t")]
    ]


def listed_paths(listed: str) -> set[str]:
    return {path for _, path in listing_pairs(listed)} - {""}


def clean_blobs(listed: str) -> dict[str, str]:
    """Each tracked path whose working copy Git found equal to the index, with its blob id: a lone `H` entry at stage 0; a changed, assume-unchanged, skip-worktree or unmerged path is left out."""
    entries = listing_pairs(listed)
    changed = {path for meta, path in entries if meta[:2] != "H " or meta[-2:] != " 0"}
    return {path: meta[9:-2] for meta, path in entries if path not in changed}


def line_counts(root: Path, sized: list[tuple[Path, str]]) -> dict[str, int]:
    """The physical line count of each file. A file that Git found equal to the index reuses the count stored for its blob id under the Git common folder; every other file is read. The store keeps only the blobs counted now. A CI job reads every file and saves nothing: its store starts empty, and a workflow step may edit tracked files."""
    top = repository_top(root)
    listed = LISTINGS.get(top) if root.resolve() == top else None
    store = None
    if listed is not None and not is_ci_env():
        store = count_store(top)
    blobs: dict[str, str] = {}
    known: dict[str, str] = {}
    if store and listed is not None:
        blobs, known = clean_blobs(listed), stored_counts(store)
    kept: dict[str, str] = {}
    counts: dict[str, int] = {}
    for path, name in sized:
        blob = ""
        try:
            blob = blobs[name]
            stored = kept[blob] if blob in kept else known[blob]
        except KeyError:
            stored = ""
        if stored:
            lines = int(stored)
        else:
            lines = len(path.read_bytes().splitlines())
            stored = str(lines)
        if blob:
            kept[blob] = stored
        counts[name] = lines
    if store and kept != known:
        write_counts(store, kept)
    return counts


def count_store(top: Path) -> Path | None:
    """The line-count record under the Git common folder, which every work tree of the repository shares; None when the top holds no Git folder."""
    try:
        folder = git_folder(top)
        common = folder / "commondir"
        if common.is_file():
            folder = folder / common.read_text().strip()
    except (OSError, IndexError):
        return None
    return folder / "hard-eng" / "line-counts" if folder.is_dir() else None


def stored_counts(store: Path) -> dict[str, str]:
    """The `<blob id> <lines>` pairs of the store; nothing when it is missing, is not UTF-8, holds an odd number of words or any count that is not a whole number."""
    try:
        words = store.read_text().split()
    except (OSError, ValueError):
        return {}
    counts = words[1::2]
    if len(words) % 2 or not all(map(str.isdecimal, counts)):
        return {}
    return dict(zip(words[::2], counts))


def write_counts(store: Path, counts: dict[str, str]) -> None:
    part = store.with_name(f"{store.name}.{os.getpid()}")
    try:
        store.parent.mkdir(exist_ok=True)
        part.write_text("".join(f"{blob} {lines}\n" for blob, lines in counts.items()))
        part.replace(store)
    except OSError:
        part.unlink(missing_ok=True)


def held_listing(root: Path) -> str | None:
    """The `listed_with_blobs` output this run already holds when root is the repository top, else None."""
    top = repository_top(root)
    return LISTINGS.get(top) if root in AT_TOP else None


def listing_names(root: Path) -> list[str]:
    """The paths of `listed_with_blobs`, from the listing this run already holds when there is one."""
    held = held_listing(root)
    return listed_with_blobs(root) if held is None else sorted(listed_paths(held))


def tracked_index(top: Path) -> dict[str, str]:
    """Every tracked path with its blob id, read once from the index so that a file deleted from disk and not staged changes nothing."""
    if top not in INDEXES:
        listed = LISTINGS.get(top)
        if listed is None:
            listed = subprocess.run(
                [*GIT_LISTING, "ls-files", "-s", "-z", *left_out()],
                cwd=top,
                capture_output=True,
                check=False,
            ).stdout.decode(errors="replace")
        INDEXES[top] = {
            path: meta.split()[-2]
            for meta, _, path in (entry.partition("\t") for entry in listed.split("\0"))
            if path and not meta.startswith("? ")
        }
    return INDEXES[top]


def ancestors(name: str) -> list[str]:
    """The folders above a tracked path, nearest first, ending in `.`."""
    found = []
    while "/" in name:
        name = name.rpartition("/")[0]
        found.append(name)
    return [*found, "."]


def folder_prefix(folder: str) -> str:
    return "" if folder in {"", "."} else folder.rstrip("/") + "/"


def tracked_under(top: Path, folder: str) -> list[str]:
    prefix = folder_prefix(folder)
    return [name for name in tracked_index(top) if name.startswith(prefix)]


def pubspec_texts(top: Path) -> dict[str, bytes]:
    """The committed text of every tracked pubspec.yaml, from one `git cat-file --batch`."""
    if top not in PUBSPECS:
        index = tracked_index(top)
        names = [
            name
            for name in index
            if name == "pubspec.yaml" or name.endswith("/pubspec.yaml")
        ]
        wanted = "".join(f"{index[name]}\n" for name in names).encode()
        batch = subprocess.run(
            [*GIT_LISTING, "cat-file", "--batch"],
            cwd=top,
            input=wanted,
            capture_output=True,
            check=False,
        ).stdout
        texts: dict[str, bytes] = {}
        at = 0
        for name in names:
            end = batch.index(b"\n", at)
            size = int(batch[at:end].split()[2])
            texts[name] = batch[end + 1 : end + 1 + size]
            at = end + size + 2
        PUBSPECS[top] = texts
    return PUBSPECS[top]


def marked_packages(
    top: Path, packages: set[str], temp_dir: str | None = None
) -> set[str]:
    """Which of the package folders hold a file that a mark exempts: one `git check-attr` for every folder not asked about yet."""
    known = MARKED_PACKAGES.setdefault(top, {})
    fresh = sorted(packages - known.keys())
    if fresh:
        wanted = set(fresh)
        files = [
            name for name in tracked_index(top) if wanted.intersection(ancestors(name))
        ]
        asked, marked = ASKED.get(top, (set(), set()))
        fresh_files = [name for name in files if name not in asked]
        held = {
            parent
            for name in [
                *(name for name in files if name in marked),
                *(
                    marked_by_git(top, fresh_files, GENERATED_KEYS, temp_dir=temp_dir)
                    if fresh_files
                    else ()
                ),
            ]
            for parent in ancestors(name)
        }
        known.update({package: package in held for package in fresh})
    return {package for package in packages if known[package]}


def claims(top: Path, temp_dir: str | None = None) -> tuple[list[str], set[str]]:
    """The folders that marks of the root `.gitattributes` claim, and the package folders outside them that share a pubspec name with one: the only sources a proof can ask about."""
    if top not in CLAIMED:
        texts = pubspec_texts(top)
        folders = [
            folder
            for pattern in marks(top / ".gitattributes", GENERATED_KEYS)
            if mark_kind(pattern) == "folder"
            for folder in marked_folders(top, pattern)
        ]
        names = {
            package_name(data.decode(errors="replace"))
            for path, data in texts.items()
            if inside(path, folders)
        }
        sources = {
            PurePosixPath(path).parent.as_posix()
            for path, data in texts.items()
            if package_name(data.decode(errors="replace")) in names
            and not inside(path, folders)
        }
        marked_packages(top, sources, temp_dir=temp_dir)
        CLAIMED[top] = (folders, sources)
    return CLAIMED[top]


def inside(path: str, folders: list[str]) -> bool:
    return any(path.startswith(folder_prefix(folder)) for folder in folders)


def runtime_text(relative: str, data: bytes) -> bytes:
    """The bytes of a file as a deployed copy keeps them: a `pubspec.yaml` without its `dev_dependencies`, which tests need and a function does not ship."""
    if relative != "pubspec.yaml":
        return data
    kept: list[bytes] = []
    skip = False
    for line in data.splitlines(keepends=True):
        if line.strip() and not line[:1].isspace() and not line.startswith(b"#"):
            skip = line.startswith(b"dev_dependencies:")
        if not skip:
            kept.append(line)
    return b"".join(kept).rstrip(b"\r\n") + b"\n"


def derived_copy(top: Path, folder: str, temp_dir: str | None = None) -> str | None:
    """None when the tracked files under the folder are byte copies of a tracked package of the same pubspec name that no mark exempts (a `pubspec.yaml` is compared without its `dev_dependencies`, and a `pubspec.lock` that the copy adds is pub's own output); otherwise what is wrong, naming the first file that differs. It reads the index, never the disk."""
    index = tracked_index(top)
    pubspecs = pubspec_texts(top)
    prefix = folder_prefix(folder)
    own = pubspecs.get(f"{prefix}pubspec.yaml")
    name = package_name(own.decode(errors="replace")) if own is not None else None
    if name is None:
        return "it holds no pubspec.yaml, so no package is its source"
    folders, _ = claims(top, temp_dir=temp_dir)
    candidates = {
        PurePosixPath(path).parent.as_posix()
        for path, data in pubspecs.items()
        if not path.startswith(prefix)
        and not inside(path, folders)
        and package_name(data.decode(errors="replace")) == name
    }
    sources = sorted(candidates - marked_packages(top, candidates, temp_dir=temp_dir))
    if not sources:
        return f"no unmarked tracked package is named {name}"
    first = ""
    for source in sources:
        for path in tracked_under(top, folder):
            relative = path[len(prefix) :]
            there = index.get(folder_prefix(source) + relative)
            if relative == "pubspec.lock":
                continue
            if there is None or (
                there != index[path]
                and (
                    relative != "pubspec.yaml"
                    or runtime_text(
                        relative, pubspecs[folder_prefix(source) + relative]
                    )
                    != runtime_text(relative, pubspecs[path])
                )
            ):
                first = first or f"{path} differs from {source}/{relative}"
                break
        else:
            SOURCES[top, folder] = source
            return None
    return first


def same_on_disk(top: Path, held: str, source: str) -> bool:
    """The index proof holds on disk too: each file that git reports as changed under the copy or its source has the same bytes at both places, by the proof's own rules."""
    if (top, held) not in ON_DISK:
        status = [*GIT_LISTING, "status", "-z", "--porcelain", "-uall", "--no-renames"]
        changed = subprocess.check_output(
            [*status, "--", held, source], cwd=top, text=True
        ).split("\0")
        ON_DISK[top, held] = all(
            same_file(top, held, source, entry[3:]) for entry in changed if entry
        )
    return ON_DISK[top, held]


def same_file(top: Path, held: str, source: str, path: str) -> bool:
    relative = PurePosixPath(path).relative_to(
        held if PurePosixPath(path).is_relative_to(held) else source
    )
    copied, original = top / held / relative, top / source / relative
    if relative.as_posix() == "pubspec.lock" or not copied.is_file():
        return True
    return original.is_file() and runtime_text(
        relative.as_posix(), copied.read_bytes()
    ) == runtime_text(relative.as_posix(), original.read_bytes())


def proven_copy(top: Path, folder: str, temp_dir: str | None = None) -> str | None:
    if (top, folder) not in PROOFS:
        PROOFS[top, folder] = derived_copy(top, folder, temp_dir=temp_dir)
    return PROOFS[top, folder]


def may_hold_copies(top: Path, folder: Path) -> bool:
    """Whether a folder mark of the root attributes file could name a folder below this one; it reads the marks alone, so a project whose attributes file holds no `**` pays one small read and no parse."""
    try:
        text = (top / ".gitattributes").read_text(errors="replace")
    except OSError:
        return False
    if "**" not in text:
        return False
    folder_marks = [
        pattern
        for pattern in marks(top / ".gitattributes", GENERATED_KEYS)
        if mark_kind(pattern) == "folder"
    ]
    if not folder_marks:
        return False
    parts = folder.resolve().relative_to(top).parts
    for pattern in folder_marks:
        named = pattern.strip("/").removesuffix("/**").split("/")
        if "**" in named or (
            len(named) > len(parts)
            and all(fnmatchcase(part, name) for part, name in zip(parts, named))
        ):
            return True
    return False


def proven_copies(root: Path, folder: Path) -> dict[str, str]:
    """The folders below this folder that a mark claims and the proof accepts, each with the package folder it copies; every path is relative to the repository top."""
    top = repository_top(root)
    if not may_hold_copies(top, folder):
        return {}
    prefix = folder_prefix(folder.resolve().relative_to(top).as_posix())
    return {
        held: SOURCES[top, held]
        for held in claims(top)[0]
        if held.startswith(prefix) and proven_copy(top, held) is None
    }


def folder_of(pattern: str, name: str) -> str | None:
    parts = pattern.strip("/").removesuffix("/**")
    pieces = name.split("/")
    for end in range(1, len(pieces)):
        if regex(parts).fullmatch("/".join(pieces[:end])):
            return "/".join(pieces[:end])
    return None


def hidden_by_exact_marks(
    root: Path,
    name: str,
    keys: set[str],
    temp_dir: str | None = None,
    prove: bool = True,
) -> bool:
    """Whether a mark that names the file exactly, or a proven copy's folder, hides it; without `prove` a folder mark counts with no proof and no Git."""
    top = repository_top(root)
    full = PurePosixPath((root.resolve() / name).relative_to(top).as_posix())
    folder = full.parent
    patterns = [
        (pattern, str(full.relative_to(base)))
        for base in (*reversed(folder.parents), folder)
        for pattern in marks(top / base / ".gitattributes", keys)
    ]
    patterns += [
        (pattern, str(full))
        for pattern in marks(top / ".git" / "info" / "attributes", keys)
    ]
    for pattern, relative in patterns:
        kind = mark_kind(pattern)
        if kind is None or not regex(pattern).fullmatch(relative):
            continue
        if kind != "folder" or not prove:
            return True
        held = folder_of(pattern, relative)
        prefix = str(full)[: len(str(full)) - len(relative)]
        if (
            held is not None
            and proven_copy(top, prefix + held, temp_dir=temp_dir) is None
        ):
            return True
    return False


def marked_folders(top: Path, pattern: str) -> list[str]:
    """The tracked folders that a folder mark names: the one folder, or each folder that its glob matches."""
    folder = pattern.strip("/").removesuffix("/**")
    if not has_glob(folder):
        return [folder]
    folders = {parent for name in tracked_index(top) for parent in ancestors(name)[:-1]}
    matcher = regex(pattern.removesuffix("/**"))
    return sorted(held for held in folders if matcher.fullmatch(held))


def copy_findings(root: Path) -> list[str]:
    """A folder mark that claims a derived copy whose files differ from their source."""
    top = repository_top(root)
    found = []
    for pattern in marks(top / ".gitattributes", GENERATED_KEYS):
        if mark_kind(pattern) != "folder":
            continue
        for folder in marked_folders(top, pattern):
            reason = proven_copy(top, folder)
            if reason and " differs from " in reason:
                found.append(
                    f".gitattributes marks {folder} as a copy: {reason}; a vendored copy must equal its source, so run the project's sync"
                )
    return found


def marked_by_git(
    root: Path, names: list[str], keys: set[str], temp_dir: str | None = None
) -> set[str]:
    import tempfile

    # A live stdin pipe deadlocked against git's per-path output on macOS (issue 375).
    with tempfile.TemporaryFile(dir=temp_dir) as paths:
        paths.write(("\0".join(names) + "\0").encode())
        paths.seek(0)
        listed = subprocess.run(
            [*GIT_LISTING, "check-attr", "-z", "--all", "--stdin"],
            cwd=root,
            capture_output=True,
            text=True,
            stdin=paths,
            check=False,
        )
    if listed.returncode:
        repository = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            capture_output=True,
            check=False,
        )
        if repository.returncode:
            return set()  # Standalone source directories have no Git attributes.
        sys.stderr.write(listed.stderr)
        listed.check_returncode()
    attributes = listed.stdout.split("\0")
    return {
        name
        for name, key, value in zip(attributes[::3], attributes[1::3], attributes[2::3])
        if key in keys and value in {"set", "true"}
    }


RECORD = "hard-eng.debt.json"


def record_skip(root: Path) -> set[str]:
    """The debt record while it holds the record alone: its lines only repeat tool output, so HE-NO-SWITCH-OFF does not read it as source."""
    from debt import holds_record_only

    return {RECORD} if holds_record_only(root / RECORD) else set()


def generated_sources(
    root: Path,
    names: list[str],
    generated_only: bool = False,
    temp_dir: str | None = None,
) -> set[str]:
    if not names:
        return set()
    listed, generated = LISTED.get(root, (frozenset(), set()))
    if listed.issuperset(names) and not generated_only:
        return generated.intersection(names)
    keys = {"linguist-generated"} if generated_only else GENERATED_KEYS
    marked = marked_by_git(root, names, keys, temp_dir=temp_dir)
    if keys == GENERATED_KEYS and root.resolve() == repository_top(root):
        ASKED[root.resolve()] = (set(names), set(marked))
    return {
        name
        for name in marked
        if hidden_by_exact_marks(root, name, keys, temp_dir=temp_dir)
    }


type LocalizationOutput = tuple[PurePosixPath | None, str] | None


def written_by_generator(
    checkout: Path, name: str, mains: dict[Path, LocalizationOutput]
) -> bool:
    """A file that a tool of the project writes again; a link would let that tool write into the main checkout. `mains` holds each package's main gen-l10n file, read once."""
    path = PurePosixPath(name)
    if path.name.count(".") > 1 and not (
        path.name.startswith(".env") and not path.name.endswith(GENERATOR_SUFFIXES)
    ):
        return True
    return localization_output(checkout, name, mains) is not None


def localization_output(
    checkout: Path, name: str, mains: dict[Path, LocalizationOutput]
) -> Path | None:
    """The package folder whose gen-l10n writes `name`, else None."""
    path = PurePosixPath(name)
    for folder in path.parents:
        package = checkout / folder
        if (package / "l10n.yaml").is_file():
            if package not in mains:
                mains[package] = main_localization_file(package)
            main = mains[package]
            if main is None:
                return None
            output, file = main
            written = _gen_l10n_writes(output, file, path.relative_to(folder))
            return package if written else None
    return None


def _gen_l10n_writes(
    output: PurePosixPath | None, file: str, relative: PurePosixPath
) -> bool:
    stem, _, extension = file.partition(".")
    # gen-l10n writes `<stem>_<language>.<extension>` only for each bare language code.
    pat = rf"{re.escape(stem)}_[a-z]{{2,3}}\.{re.escape(extension)}"
    return output in (None, relative.parent) and (
        relative.name == file or re.fullmatch(pat, relative.name) is not None
    )


def default_localization_output(checkout: Path, name: str) -> bool:
    """A file that `flutter gen-l10n` writes with its defaults in a package that has no l10n.yaml and whose pubspec sets `flutter.generate` to true: Flutter 3.50.2 writes `lib/l10n/app_localizations.dart` and a file for each language there. A python3 without PyYAML cannot read the pubspec, so those names count as written (True), as in `main_localization_file`."""
    from dart_boundaries import localization_file

    main = localization_file({})
    path = PurePosixPath(name)
    if main is None or len(path.parents) < len(main.parts):
        return False
    package = path.parents[len(main.parts) - 1]
    if not _gen_l10n_writes(main.parent, main.name, path.relative_to(package)):
        return False
    nearest = next(
        (f for f in path.parents if (checkout / f / "pubspec.yaml").is_file()), None
    )
    if nearest != package or (checkout / package / "l10n.yaml").exists():
        return False
    try:
        import yaml
    except ImportError:
        return True
    try:
        manifest = yaml.safe_load((checkout / package / "pubspec.yaml").read_text())
    except yaml.YAMLError:
        return False
    flutter = manifest.get("flutter") if isinstance(manifest, dict) else None
    return isinstance(flutter, dict) and flutter.get("generate") is True


def main_localization_file(package: Path) -> LocalizationOutput:
    """The output folder and main file of gen-l10n; a python3 without PyYAML cannot read l10n.yaml, so the default name stands in any folder (None)."""
    from dart_boundaries import localization_file, localization_main

    try:
        main = localization_main(package)
    except ImportError:
        default = localization_file({})
        return None if default is None else (None, default.name)
    return None if main is None else (main.parent, main.name)


GENERATED_FILES_NOTE = (
    "Generated Dart files are missing in this checkout. Run the code generation of "
    "this package, then run the check again. Give the gate that runs it the role "
    "`generated` in hard-eng.gates.json: a new checkout then runs it one time before "
    "this gate.\n"
)


def generated_files_note(command: list[str], code: int, output: str) -> str:
    """The step to take when a failed Dart analysis reports generated files that do not exist."""
    analysis = command[:2] in (["dart", "analyze"], ["flutter", "analyze"])
    return (
        GENERATED_FILES_NOTE
        if code and analysis and "uri_has_not_been_generated" in output
        else ""
    )
