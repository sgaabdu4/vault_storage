"""Whether a capture record still counts at the head: one owner for every reader of a capture's commit."""

import fnmatch
import json
import re
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from plans import (
    CAPTURES,
    TEST_FOLDERS,
    is_plan_capture,
    is_plan_path,
    is_test_name,
)
from project_files import git_stdout, keep

TAKING_FILES = frozenset(
    (
        ".hooks/browser.py",
        ".hooks/browser_engine.py",
        ".hooks/browser_indexed_db.py",
        ".hooks/browser_notes.py",
        ".hooks/browser_states.py",
        ".hooks/ui_measure.py",
        ".hooks/ui_axe.py",
        ".hooks/ui_flash.py",
        ".hooks/ui_requests.py",
        ".hooks/ui_load_frames.py",
        ".hooks/ui_held_view.py",
        ".hooks/ui_shell.py",
        ".hooks/ui_rows.py",
        ".hooks/ui_fold.py",
        ".hooks/ui_shape.py",
        ".hooks/ui_spacing.py",
        ".hooks/ui_alignment.py",
        ".hooks/ui_motion.py",
        ".hooks/ui_sprawl.py",
        ".hooks/ui_scale.py",
        ".hooks/ui_tells.py",
        ".hooks/secret_text.py",
        ".hooks/route_privacy.py",
        ".hooks/ui_view.py",
        ".hooks/ui_view_behind.py",
        ".hooks/ui_view_svg.py",
        ".hooks/ui_faults.py",
        *(".hooks/ui_flush.py", ".hooks/ui_reach.py"),
        ".hooks/ui_late.py",
        ".hooks/ui_one_state.py",
    )
)
REPORT_FOLDER = "docs/client-report/"
UNBUILT_FILES = frozenset(
    (
        *("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"),
        ".editorconfig",
        ".mailmap",
        ".prettierrc",
        ".prettierrc.json",
        ".prettierignore",
        ".eslintignore",
        "renovate.json",
        ".github/renovate.json",
        ".gitlab/renovate.json",
        ".github/dependabot.yml",
    )
)
UNBUILT_FOLDERS = (".vscode/", ".idea/")
STYLE_SUFFIXES = frozenset((".css", ".scss", ".sass", ".less", ".styl"))
NAMING_SUFFIXES = (
    *("js", "jsx", "ts", "tsx", "mjs", "cjs", "mts", "cts", "vue", "svelte", "astro"),
    *("css", "scss", "sass", "less", "styl", "html", "htm", "mdx"),
    *("erb", "hbs", "njk", "liquid", "ejs", "pug"),
    *("dart", "py", "swift", "kt", "java", "go", "rb", "php"),
)
BUILD_FILES = (
    *("*.sh", "package.json", "pubspec.yaml", "Makefile", "Dockerfile*"),
    *("*.json", "*.yml", "*.yaml", "*.toml"),
)
MARKDOWN_GLOB = r"\*\.([@+?*]?[{(]([^})]*[,|])? *)?[mM][dD]($|[^[:alnum:]_-])"
ENGINE_MOVED = "the browser engine pins"
TOOL_SETUP = ".hooks/tool_setup.py"
TOOL_FILES = frozenset(
    (
        "hard-eng.gates.json",
        ".gitignore",
        ".mcp.json",
        ".codex/config.toml",
        "biome.json",
        "biome.jsonc",
    )
)
TOOL_FILE_NAMES = frozenset((".semgrepignore", "analysis_options.yaml"))
CHANGES: dict[tuple[str, str, str], tuple[str, ...]] = {}
ROUTES: dict[tuple[str, str, str, str], bool] = {}
UPDATES: dict[tuple[str, str, str], tuple[str, str]] = {}
SCREEN_CHANGES: dict[
    tuple[str, str, str, tuple[str, ...], frozenset[str]], tuple[str, ...]
] = {}
PLAN_FOLDERS: dict[tuple[str, str], set[Path]] = {}


def ui_patterns(root: Path, key: str = "ui_paths") -> list[str]:
    try:
        shipping = json.loads((root / "hard-eng.gates.json").read_text())["shipping"]
        patterns = shipping[key]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [item for item in patterns if isinstance(item, str)]


def unbuilt(name: str) -> bool:
    """Whether no build or server reads a file at this place by custom: the settings of an editor, a formatter or the repository, where its tool reads it. A framework loads other files with no name, so no search alone proves one unread."""
    return name in UNBUILT_FILES or name.startswith(UNBUILT_FOLDERS)


def screen_neutral(name: str, patterns: Sequence[str], folders: set[Path]) -> bool:
    """Whether the name of a changed file says that it cannot change what a capture shows (`screen_changes` also asks whether app code loads it): a test-named file that is no stylesheet, a client report of the client-report skill, a plan file or capture, a file that a Hard Eng update writes, the tools' own settings, an `unbuilt` file, and a Markdown file outside every `ui_paths` root folder other than the design documents, since the capture measures read DESIGN.md; a file under `ui_paths` or that takes the capture never is, except such a test-named one."""
    from update import maybe_installed

    path = PurePosixPath(name)
    if name.startswith(REPORT_FOLDER) or (
        is_test_name(path) and path.suffix.lower() not in STYLE_SUFFIXES
    ):
        return True
    if name in TAKING_FILES or any(
        fnmatch.fnmatchcase(name, item) for item in patterns
    ):
        return False
    return (
        is_plan_path(Path(name))
        or is_plan_capture(name, folders)
        or maybe_installed(name)
        or name in TOOL_FILES
        or path.name in TOOL_FILE_NAMES
        or name.startswith((".github/workflows/", ".gitlab/"))
        or name == ".gitlab-ci.yml"
        or unbuilt(name)
        or (
            path.suffix.lower() == ".md"
            and path.name not in {"DESIGN.md", "UI-LIBRARY.md"}
            and not any(name.startswith(ui_root(item)) for item in patterns)
        )
    )


def load_word(name: str) -> str:
    """The word that code writes to load a file that only its name can make screen-neutral: the file name of a Markdown or `unbuilt` file, but the folder name for one in a folder of those, since a pattern loads it with no file name; the name without its last ending of a test-named file; else the empty text."""
    from update import maybe_installed

    path = PurePosixPath(name)
    if (
        name.startswith(REPORT_FOLDER)
        or is_plan_path(Path(name))
        or maybe_installed(name)
    ):
        return ""
    if unbuilt(name) and name.startswith(UNBUILT_FOLDERS):
        return path.parts[0]
    if path.suffix.lower() == ".md" or unbuilt(name):
        return path.name
    return path.stem if is_test_name(path) else ""


def matching_lines(
    root: Path, rev: str, pattern: str, *, fixed: bool = False
) -> dict[str, list[str]] | None:
    """The lines that match this extended pattern, or with `fixed` hold one of its lines as plain text, in each code, page and build file outside each test folder, without Hard Eng's own and the tools' own settings, which load nothing, at `rev` (in the checkout when it is empty); None when git cannot search. The pattern goes through standard input. A long word list goes as plain text, since the macOS regex library refuses a pattern over 64 KiB."""
    from capture_inputs import own_settings
    from update import maybe_installed

    done = subprocess.run(
        ["git", "grep", "-a", "-z", "-F" if fixed else "-E"]
        + ([] if rev else ["--untracked"])
        + ["-f", "-", *([rev] if rev else [])]
        + ["--", *(f":(glob,icase)**/*.{suffix}" for suffix in NAMING_SUFFIXES)]
        + [f":(glob,icase)**/{name}" for name in BUILD_FILES],
        cwd=root,
        input=f"{pattern}\n",
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=False,
    )
    if done.returncode not in (0, 1):
        return None
    found: dict[str, list[str]] = {}
    for row in done.stdout.split("\n"):
        hit, _, line = row.partition("\0")
        found.setdefault(hit.removeprefix(f"{rev}:") if rev else hit, []).append(line)
    return {
        hit: lines
        for hit, lines in found.items()
        if hit
        and not TEST_FOLDERS.intersection(PurePosixPath(hit).parts[:-1])
        and not maybe_installed(hit)
        and not own_settings(hit)
    }


def named_in(
    root: Path, rev: str, words: Mapping[str, str]
) -> dict[str, set[str]] | None:
    """For each of these files that a code, page or build file names, the files that hold its word as a whole file name; None when git cannot search. One search serves all words. A build file, such as package.json, names test files to run them, so it counts for no test-named file."""
    lines = matching_lines(
        root, rev, "\n".join(sorted(set(words.values()))), fixed=True
    )
    if lines is None:
        return None
    found: dict[str, set[str]] = {}
    for hit, texts in lines.items():
        text = "\n".join(texts)
        build = any(
            fnmatch.fnmatch(PurePosixPath(hit).name.lower(), item.lower())
            for item in BUILD_FILES
        )
        for name, word in words.items():
            if build and is_test_name(PurePosixPath(name)):
                continue
            if word in text and re.search(
                rf"(?<![A-Za-z0-9_-]){re.escape(word)}(?![A-Za-z0-9_-])", text
            ):
                found.setdefault(name, set()).add(hit)
    return found


def app_loaded(root: Path, rev: str, words: Mapping[str, str]) -> set[str]:
    """Which of these files, each with its load word, app code or a build file names, also through test-named files that it names in turn; all of them when git cannot search. It searches once for each level of such files."""
    named_by: dict[str, set[str]] = {}
    seen, level = set(words), dict(words)
    while level:
        if any("\n" in word for word in level.values()):
            return set(words)
        if (found := named_in(root, rev, level)) is None:
            return set(words)
        named_by.update(found)
        hits = set[str]().union(*found.values()) - seen
        seen |= hits
        level = {hit: word for hit in hits if (word := load_word(hit))}
    names: dict[str, set[str]] = {}
    for name, hits in named_by.items():
        for hit in hits:
            names.setdefault(hit, set()).add(name)
    loaded: set[str] = set()
    todo = [hit for hit in names if not is_test_name(PurePosixPath(hit))]
    while todo:
        new = names.get(todo.pop(), set()) - loaded
        loaded |= new
        todo += new
    return loaded & set(words)


def screen_changes(
    root: Path,
    names: Sequence[str],
    patterns: Sequence[str],
    folders: set[Path],
    rev: str = "",
    unread: frozenset[str] = frozenset(),
) -> list[str]:
    """The changed files that can change what a capture shows: each one whose name does not make it neutral and is not in `unread` (see `unread_inputs`), each one that a link of the repository reaches, and each test-named or Markdown file that app code loads at `rev`, or through a pattern for Markdown files, such as `*.md`, under `ui_paths`."""
    screen = {
        n for n in names if n not in unread and not screen_neutral(n, patterns, folders)
    }
    if rest := [n for n in names if n not in screen and load_word(n)]:
        from capture_inputs import link_reached

        screen |= link_reached(root, rev, rest)
    words = {n: word for n in names if n not in screen and (word := load_word(n))}
    screen |= app_loaded(root, rev, words)
    if pages := [n for n in words if n.lower().endswith(".md")]:
        globs = matching_lines(root, rev, MARKDOWN_GLOB)
        if globs is None or any(
            fnmatch.fnmatchcase(hit, item) for hit in globs for item in patterns
        ):
            screen.update(pages)
    return [n for n in names if n in screen]


def ui_root(pattern: str) -> str:
    """The folder of a `ui_paths` pattern before its first wildcard, with a closing slash; an empty text for the top folder of the repository."""
    folders = pattern.split("/")[:-1]
    fixed = next(
        (index for index, part in enumerate(folders) if set(part) & set("*?[")),
        len(folders),
    )
    return "".join(f"{part}/" for part in folders[:fixed])


def tree_changes(root: Path, commit: str, head: str) -> tuple[str, ...] | None:
    """The files that differ between two commits, or None when git does not know one of them; the pair is asked once, and a pair git does not know once while a check keeps `records` open, since a fetch can make it known."""
    key = (str(root), commit, head)
    if key not in CHANGES:
        done = keep(
            "records",
            ("diff", *key),
            lambda: subprocess.run(
                ["git", "diff", "--name-only", "--no-renames"]
                + ["--ignore-submodules=none", "-z", commit, head, "--"],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            ),
        )
        if done.returncode:
            return None
        CHANGES[key] = tuple(sorted(name for name in done.stdout.split("\0") if name))
    return CHANGES[key]


def ask_changes(root: Path, commits: set[str], head: str) -> None:
    """Ask git once for the files that differ between each of these commits and the head, and keep each answer for `tree_changes`; a pair with no answer, as for a commit that git does not know or one with no change, is left to `tree_changes`."""
    from update import COMMIT_ID

    wanted = {
        commit
        for commit in commits
        if commit != head
        and COMMIT_ID.fullmatch(commit)
        and (str(root), commit, head) not in CHANGES
    }
    if len(wanted) < 2 or not COMMIT_ID.fullmatch(head):
        return
    pairs = "".join(f"{commit} {head}\n" for commit in sorted(wanted))
    done = subprocess.run(
        ["git", "diff-tree", "--stdin", "-r", "--name-status", "-z", "--no-renames"]
        + ["--ignore-submodules=none"],
        cwd=root,
        input=pairs,
        capture_output=True,
        text=True,
        check=False,
    )
    found: dict[str, list[str]] = {}
    names: list[str] = []
    tokens = iter(done.stdout.split("\0") if done.returncode == 0 else [])
    for token in tokens:
        if token in wanted:
            names = found.setdefault(token, [])
        elif token and found:
            names.append(next(tokens, ""))
    for commit, names in found.items():
        CHANGES[(str(root), commit, head)] = tuple(
            sorted(name for name in names if name)
        )


def committed_plan_folders(root: Path, head: str) -> set[Path]:
    """The folders of the regular plan files that the head commit holds (no symlink), so a local check and a pre-push snapshot of the same head agree; asked once for each head."""
    key = (str(root), head)
    if key not in PLAN_FOLDERS:
        done = subprocess.run(
            ["git", "ls-tree", "-r", "-z", head],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        entries: list[str] = done.stdout.split("\0") if done.returncode == 0 else []
        PLAN_FOLDERS[key] = {
            Path(name).parent
            for mode_and_sha, _, name in (entry.partition("\t") for entry in entries)
            if mode_and_sha and not mode_and_sha.startswith("120000")
            if is_plan_path(Path(name))
        } - {Path(".")}
    return PLAN_FOLDERS[key]


def status_entries(raw: str) -> list[tuple[str, str]]:
    """Each path in `git status --porcelain -z` output with its status code, with both names of a rename or copy."""
    found: list[tuple[str, str]] = []
    entries = iter(raw.split("\0"))
    for entry in entries:
        if len(entry) < 4:
            continue
        found.append((entry[:2], entry[3:]))
        if entry[0] in ("R", "C"):
            found.append((entry[:2], next(entries, "")))
    return [(code, path) for code, path in found if path]


def screen_state(root: Path, head: str) -> dict[str, object]:
    """The `dirty` flag of a capture record and the hash that Git gives the bytes of each changed file, the empty text for a deleted one: `dirty_files` for the files that can change the screen (see `screen_changes`), `dirty_others` for the test-named and Markdown files that no app code names, since a page can load one with no name. The record is dirty when a screen file is changed, or untracked under `ui_paths` or loaded by app code; other committed code cannot import an untracked file by its name without failing the build, but a changed file can, so a dirty record holds those too. A failed git status counts as dirty. With no hashes, as for a symlink or a submodule, a record has neither field."""
    done = subprocess.run(
        ["git", "status", "--porcelain", "-z", "--untracked-files=all"]
        + ["--ignore-submodules=none"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return {"dirty": True}
    if not (entries := status_entries(done.stdout)):
        return {"dirty": False, "dirty_files": {}}
    patterns = ui_patterns(root)
    names = sorted({name for _, name in entries})
    folders = (
        committed_plan_folders(root, head)
        if head and any(Path(name).suffix.lower() in CAPTURES for name in names)
        else set()
    )
    changed = screen_changes(root, names, patterns, folders)
    if not any(
        name in changed
        and (
            code != "??"
            or any(fnmatch.fnmatchcase(name, item) for item in patterns)
            or screen_neutral(name, patterns, folders)
        )
        for code, name in entries
    ):
        return {"dirty": False, "dirty_files": {}}
    others = [
        name
        for name in names
        if name not in changed and load_word(name) and not unbuilt(name)
    ]
    if (shown := disk_hashes(root, [*changed, *others])) is None:
        return {"dirty": True}
    return {
        "dirty": True,
        "dirty_files": {name: shown[name] for name in changed},
        "dirty_others": {name: shown[name] for name in others},
    }


def disk_hashes(root: Path, names: Sequence[str]) -> dict[str, str] | None:
    """For each name, the hash that Git would store for the file in the checkout, the empty text when there is none; None when one is no plain file or git cannot say."""
    found = dict.fromkeys(names, "")
    files: list[str] = []
    for name in found:
        path = root / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            return None
        if path.is_file():
            if "\n" in name or name.startswith('"'):
                return None
            files.append(name)
    if files:
        done = subprocess.run(
            ["git", "hash-object", "--stdin-paths"],
            cwd=root,
            input="\n".join([*files, ""]),
            capture_output=True,
            text=True,
            check=False,
        )
        hashes = done.stdout.split()
        if done.returncode or len(hashes) != len(files):
            return None
        found.update(zip(files, hashes, strict=True))
    return found


def commit_hashes(root: Path, commit: str, names: Sequence[str]) -> dict[str, str]:
    """For each name, the hash of the file that the commit holds, the empty text when it holds none; a symlink or a submodule, or a git failure, gives a text that no record holds. It reads the whole tree, so no file name reaches git as a pattern or fills its command line."""

    if not names:
        return {}
    if (tree := tree_entries(root, commit)) is None:
        return dict.fromkeys(names, "?")
    found: dict[str, str] = {}
    for name in names:
        mode, digest = tree.get(name, ("", ""))
        found[name] = digest if not mode or mode.startswith("100") else "?"
    return found


def tree_entries(root: Path, commit: str) -> dict[str, tuple[str, str]] | None:
    """The mode and hash of each file that the commit holds, or None when git cannot say; asked once while a check keeps `records` open."""

    def read() -> dict[str, tuple[str, str]] | None:
        done = subprocess.run(
            ["git", "ls-tree", "-r", "-z", "--full-tree", commit],
            cwd=root,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            check=False,
        )
        if done.returncode:
            return None
        found: dict[str, tuple[str, str]] = {}
        for entry in filter(None, done.stdout.split("\0")):
            facts, _, name = entry.partition("\t")
            mode, _, digest = facts.split()
            found[name] = (mode, digest)
        return found

    return keep("records", ("tree_entries", str(root), commit), read)


class Edits(NamedTuple):
    """The uncommitted screen edits of a checkout: the visible UI files, and the newest change time, which judges a record with no hashes."""

    names: tuple[str, ...]
    mtime_ns: int


def predates_edit(
    root: Path, record: Mapping[str, object], path: Path, edits: Edits | None
) -> str | None:
    """None when the record, kept at `path`, shows the edited checkout or the checkout has no screen edit; else the words that name the files that it does not show. A record with hashes is judged by the bytes of each edited file and each `ui_paths` file of its `dirty_files`, since a screen file can be put back, else by the file time of the record."""
    from update import COMMIT_ID

    if edits is None:
        return None
    shown = record.get("dirty_files")
    commit = record.get("commit")
    if (
        isinstance(shown, dict)
        and isinstance(commit, str)
        and COMMIT_ID.fullmatch(commit)
    ):
        patterns = ui_patterns(root)
        screens = {
            name
            for name in map(str, shown)
            if any(fnmatch.fnmatchcase(name, item) for item in patterns)
        }
        names = sorted({*edits.names, *screens})
        now = keep(
            "records",
            ("disk_hashes", str(root), *names),
            lambda: disk_hashes(root, names),
        )
        if now is not None:
            clean = commit_hashes(root, commit, [n for n in names if n not in shown])
            then = {**clean, **shown}
            differ = [name for name in names if now[name] != then[name]]
            return f" of {named(differ)}" if differ else None
    return "" if path.stat().st_mtime_ns < edits.mtime_ns else None


def named(names: Sequence[str]) -> str:
    return ", ".join(names[:3]) + (
        f" and {len(names) - 3} more" if len(names) > 3 else ""
    )


def engine_pins() -> dict[str, str]:
    """The pins of the engine that takes a capture: the headless shell with its hashes and the agent-browser package; no other pin of the tool setup changes a picture."""
    import tool_setup

    return {
        "shell": tool_setup.SHELL_VERSION,
        "shell_sha256": ",".join(sorted(tool_setup.SHELL_SHA256.values())),
        "tool": tool_setup.package_spec("agent-browser"),
    }


def carry_changes(
    root: Path, record: Mapping[str, object], head: str
) -> list[str] | None:
    """The files that can change the screen and changed between the record's commit and the head, judged once for each pair of commits and `ui_paths`; for a dirty record, those of them and of its hashed files whose bytes at the head are not the bytes that it showed. None when the record cannot carry: a dirty tree with no hashes, a commit that is not a full id or that git does not know."""
    from update import COMMIT_ID

    taken = record.get("commit")
    shown = record.get("dirty_files") if record.get("dirty") else dict[str, str]()
    others = record.get("dirty_others") if shown else dict[str, str]()
    if (
        not isinstance(shown, dict)
        or not isinstance(others, dict)
        or (record.get("dirty") and not shown)
        or not isinstance(taken, str)
        or not COMMIT_ID.fullmatch(taken)
        or not COMMIT_ID.fullmatch(head)
    ):
        return None
    names = tree_changes(root, taken, head)
    if names is None:
        return None
    if TOOL_SETUP in names:
        pins = record.get("engine")
        if pins is None or pins != engine_pins():
            return [ENGINE_MOVED]
    patterns = ui_patterns(root)
    unread = frozenset[str]()
    if record.get("capture_code") or record.get("design"):
        from capture_inputs import unread_inputs

        unread = unread_inputs(root, record, head, names, patterns)
    key = (str(root), taken, head, tuple(patterns), unread)
    if key not in SCREEN_CHANGES:
        folders = (
            committed_plan_folders(root, head)
            if any(Path(name).suffix.lower() in CAPTURES for name in names)
            else set()
        )
        SCREEN_CHANGES[key] = tuple(
            screen_changes(root, names, patterns, folders, head, unread)
        )
    if not shown:
        return list(SCREEN_CHANGES[key])
    shown = {**shown, **others}
    checked = sorted({*SCREEN_CHANGES[key], *map(str, shown)})
    held = commit_hashes(root, head, checked)
    return [name for name in checked if shown.get(name) != held[name]]


def capture_current(
    root: Path, record: Mapping[str, object], head: str, *, allow_dirty: bool = False
) -> bool:
    """Whether a capture record counts at the head: it was taken at the head (from a clean tree, or from any tree when allow_dirty), or at an earlier commit from which only files that cannot change the screen changed since, a dirty one when the head also holds the bytes that it showed (see `carry_changes`). Every reader of a capture's commit asks this."""
    if record.get("commit") == head:
        return allow_dirty or not record.get("dirty")
    return carry_changes(root, record, head) == []


def capture_distance(root: Path, commit: str, head: str) -> float:
    if commit == head:
        return 0
    count = keep(
        "records",
        ("capture_distance", str(root), commit, head),
        lambda: git_stdout(root, "rev-list", "--count", f"{commit}..{head}"),
    )
    return int(count) if count else float("inf")


def newest_captures[T: Mapping[str, object]](
    root: Path,
    base: str,
    head: str,
    records: Iterable[T],
    *,
    require_ancestor: bool,
    allow_dirty: bool = False,
) -> list[T]:
    from update import COMMIT_ID

    ordinary: list[T] = []
    commits: dict[str, list[T]] = {}
    for record in records:
        commit = record.get("commit")
        if not isinstance(commit, str) or (
            commit != base and not COMMIT_ID.fullmatch(commit)
        ):
            continue
        if (
            require_ancestor
            and commit != base
            and branch_without_tool(root, base, head, commit)
        ):
            continue
        if (
            (commit == base or not record.get("dirty"))
            and capture_current(root, record, base, allow_dirty=allow_dirty)
            and (not require_ancestor or commit == base or ancestor(root, commit, base))
        ):
            ordinary.append(record)
        elif record.get("dirty") is False:
            commits.setdefault(commit, []).append(record)

    changed = CHANGES.get((str(root), head, base))
    if changed is not None and not any(map(tool_file, changed)):
        return ordinary
    cutoff = (
        capture_distance(root, str(ordinary[0]["commit"]), head)
        if ordinary and commits
        else None
    )
    ordered = sorted(
        (
            capture_distance(root, commit, head) if ordinary or len(commits) > 1 else 0,
            commit,
        )
        for commit in commits
    )
    for distance, commit in ordered:
        if cutoff is not None and distance >= cutoff:
            break
        eligible = [
            record
            for record in commits[commit]
            if _update_route_counts(root, record, base, head)
        ]
        if eligible:
            return eligible
    return ordinary


Chain = dict[str, tuple[list[str], list[str]]]


def update_chain(root: Path, base: str, head: str) -> Chain:
    def read() -> Chain:
        log = git_stdout(
            root,
            "log",
            "--ancestry-path",
            "--topo-order",
            "--format=%x00%H %P",
            "--name-only",
            "--no-renames",
            "-z",
            f"{base}..{head}",
            "--",
        )
        rows: Chain = {}
        for block in (log or "").strip("\0").split("\0\0"):
            header, _, names = block.partition("\0")
            if not header:
                continue
            commit, *parents = header.split()
            rows[commit] = (
                parents,
                names.removeprefix("\n").split("\0") if names else [],
            )
        if not rows or base not in rows[next(reversed(rows))][0]:
            return {}
        return dict(reversed(rows.items()))

    return keep("records", ("update_chain", str(root), base, head), read)


NO_BASE_REVISION = "The base records no Hard Eng revision, so no update route exists."
FIRST_COMMIT = "Make the Hard Eng update the first commit of the branch, alone, then take the base capture at that commit"


def uninstalled(name: str) -> str:
    return f"{name} is neither installed by the update nor format-only. It is not a file of this release. {FIRST_COMMIT}"


def local_block(chain: Chain, through: str) -> str:
    from gate_config import SOURCE_FILE
    from local_edits import setup_may_write
    from update import maybe_installed

    for commit, (_, names) in chain.items():
        if SOURCE_FILE not in names:
            for name in names:
                if not maybe_installed(name) and not setup_may_write(name):
                    return name
        if commit == through:
            break
    return ""


def update_path_problem(root: Path, base: str, commit: str) -> str:
    from gate_config import DEBT_FILE, SOURCE_FILE

    names = tree_changes(root, base, commit)
    if names is None:
        return "git could not read the changed files"
    left = [
        name
        for name in names
        if name not in TAKING_FILES and name not in (TOOL_SETUP, DEBT_FILE)
    ]
    if not left:
        return ""
    from source_trees import release_scaffold
    from update import UNPROVEN, recorded_revisions

    if not (revisions := recorded_revisions(root, base, commit)):
        if git_stdout(root, "ls-tree", base, "--", SOURCE_FILE) == "":
            return NO_BASE_REVISION
        return f"The installed revisions are missing or invalid. Check the recorded revisions in {SOURCE_FILE} at the base and the update commit, then run the check again"
    try:
        installed, source, old = keep(
            "references",
            ("installed_paths", *revisions),
            lambda: release_scaffold(*revisions),
        )
    except (*UNPROVEN, ValueError):
        return "The installed source trees could not be read. Check the network connection and the recorded revisions, then run the check again"
    import source_trees
    from ci_setup import setup_written
    from local_edits import setup_may_write
    from local_ui_proof import format_only_names
    from update import maybe_installed, verified_revision

    required = installed.intersection(left)
    setup = {n for n in left if not maybe_installed(n) and setup_may_write(n)}
    written: set[str] = set()
    if required or setup:
        try:
            if not source_trees.verified(revisions[0], verified_revision):
                return "The release has no verified check. Check the recorded revision and run the check again"
            written = setup_written(
                root, base, required | setup, (source, old), commit=commit
            )
        except (*UNPROVEN, ValueError, TypeError):
            return "The release setup could not be verified. Check the network and recorded source, then run the check again"
    if changed := required - written:
        return f"{min(changed)} differs from the file installed by this release. {FIRST_COMMIT}"
    pending = [name for name in left if name not in written]
    formatted = format_only_names(root, base, pending, commit) if pending else ()
    return next(
        (uninstalled(name) for name in pending if name not in formatted),
        "",
    )


def tool_file(name: str) -> bool:
    return name in TAKING_FILES or name == TOOL_SETUP


def _update_route(root: Path, base: str, commit: str, head: str) -> bool:
    key = (str(root), base, commit, head)
    if key not in ROUTES:
        names = tree_changes(root, commit, base) or ()
        chain = (
            update_chain(root, base, commit)
            if any(tool_file(name) for name in names)
            else {}
        )
        ROUTES[key] = bool(
            chain
            and all(len(parents) == 1 for parents, _ in chain.values())
            and not local_block(chain, commit)
            and (
                commit == head
                or (
                    (after := tree_changes(root, commit, head)) is not None
                    and TAKING_FILES.isdisjoint(after)
                    and ancestor(root, commit, head)
                )
            )
            and not update_path_problem(root, base, commit)
        )
    return ROUTES[key]


def branch_without_tool(root: Path, base: str, head: str, commit: str) -> bool:
    chain = update_chain(root, base, head)
    if commit not in chain or any(
        len(parents) != 1 or any(map(tool_file, names))
        for parents, names in chain.values()
    ):
        return False
    UPDATES[(str(root), base, head)] = ("", "")
    return True


def ancestor(root: Path, commit: str, head: str) -> bool:
    return keep(
        "records",
        ("ancestor", str(root), commit, head),
        lambda: (
            git_stdout(root, "merge-base", "--is-ancestor", commit, head) is not None
        ),
    )


def _update_route_counts(
    root: Path, record: Mapping[str, object], base: str, head: str
) -> bool:
    """Whether a clean branch capture follows the update route and uses the head's browser engine."""
    from update import COMMIT_ID

    commit = record.get("commit")
    if (
        record.get("dirty") is not False
        or not isinstance(commit, str)
        or commit == base
        or not all(COMMIT_ID.fullmatch(each) for each in (commit, base, head))
    ):
        return False
    return (
        commit == head
        or TOOL_SETUP not in (tree_changes(root, commit, head) or ())
        or (
            record.get("engine") is not None
            and record["engine"] == committed_engine(root, head)
        )
    ) and _update_route(root, base, commit, head)


def base_capture_counts(
    root: Path,
    record: Mapping[str, object],
    base: str,
    head: str,
    *,
    allow_dirty: bool = False,
    require_ancestor: bool = True,
) -> bool:
    """Whether a record counts as the capture of the base app: by the rule of `capture_current` at the base, else by the update route."""
    if require_ancestor and record.get("dirty") is not False:
        return False
    if not require_ancestor and not record.get("dirty"):
        ask_changes(root, {str(record.get("commit")), head}, base)
    return bool(
        newest_captures(
            root,
            base,
            head,
            (record,),
            require_ancestor=require_ancestor,
            allow_dirty=allow_dirty,
        )
    )


def update_commit(root: Path, base: str, head: str) -> tuple[str, str]:
    """The newest commit between the base and the head at which a capture shows the base app and the head's capture tool, and the empty text; else no commit and the reason when this branch changes the capture tool, else both empty."""
    key = (str(root), base, head)
    if key not in UPDATES:
        UPDATES[key] = _find_update_commit(root, base, head)
    return UPDATES[key]


def _find_update_commit(root: Path, base: str, head: str) -> tuple[str, str]:
    if base == head:
        return "", ""
    changed = CHANGES.get((str(root), head, base))
    if changed is None:
        changed = tree_changes(root, base, head) or ()
    tool = next((name for name in changed if tool_file(name)), "")
    if not tool:
        return "", ""
    chain = update_chain(root, base, head)
    for commit in reversed(chain):
        names = tree_changes(root, base, commit) or ()
        if not any(tool_file(name) for name in names):
            continue
        record: dict[str, object] = {"commit": commit, "dirty": False}
        if TOOL_SETUP in (tree_changes(root, commit, head) or ()):
            record["engine"] = committed_engine(root, commit)
        if base_capture_counts(root, record, base, head):
            return commit, ""
    return "", _blocked_update(root, base, chain, tool)


def _blocked_update(root: Path, base: str, chain: Chain, tool: str) -> str:
    for commit, (_, names) in reversed(chain.items()):
        if file := next((name for name in names if tool_file(name)), ""):
            if blocked := local_block(chain, commit):
                return f"{file} changes in commit {commit[:12]}. {uninstalled(blocked)}"
            if problem := update_path_problem(root, base, commit):
                if problem == NO_BASE_REVISION:
                    return problem
                return f"{file} changes in commit {commit[:12]}. {problem}"
            return f"The change to {file} in commit {commit[:12]} has no matching capture tool on a straight line from the base. {FIRST_COMMIT}"
    return (
        f"No straight line from the base includes the changes to {tool}. {FIRST_COMMIT}"
    )


def committed_engine(root: Path, commit: str) -> dict[str, str] | None:
    import ast

    from project_files import git_file

    text = git_file(root, commit, TOOL_SETUP)
    if text is None:
        return None
    values = {}
    names = {"PACKAGES", "TOOL_VERSIONS", "SHELL_VERSION", "SHELL_SHA256"}
    try:
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            value = node.value
            if value is None:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id in names:
                    values[target.id] = ast.literal_eval(value)
        return {
            "shell": values["SHELL_VERSION"],
            "shell_sha256": ",".join(sorted(values["SHELL_SHA256"].values())),
            "tool": f"{values['PACKAGES']['agent-browser']}@{values['TOOL_VERSIONS']['agent-browser']}",
        }
    except (AttributeError, KeyError, SyntaxError, TypeError, ValueError):
        return None


def recovery(root: Path, record: Mapping[str, object], head: str) -> str:
    """What makes a refused capture count, with the files behind the refusal: a commit is enough for a dirty capture of the head that holds the hashes of what it showed."""
    if record.get("commit") == head and record.get("dirty_files"):
        return "commit exactly what it showed, and it counts"
    return f"commit, then capture again{not_current_reason(root, record, head)}"


def not_current_reason(root: Path, record: Mapping[str, object], head: str) -> str:
    """The files behind a refusal of a capture of an earlier commit, or an empty text when the capture was not of a commit that could carry."""
    changed = carry_changes(root, record, head)
    if not changed:
        return ""
    commit = str(record["commit"])[:12]
    if record.get("dirty"):
        return (
            f"; it was taken with uncommitted changes on commit {commit}, and the head does not hold what it showed ({named(changed)}). "
            "A dirty capture carries to a commit that holds the bytes that it showed"
        )
    return (
        f"; it was taken at an earlier commit ({commit}), and files that can change the screen changed since ({named(changed)}). "
        "A capture carries across a commit only when no changed file can change what it shows, such as test files, plans and comments of Hard Eng files"
    )
