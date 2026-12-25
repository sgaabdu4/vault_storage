"""HE-LIVING-DOCS: a core doc links only files that exist and names no file that the branch removed; a project's own skill links, loads and fits."""

import json
import os
import posixpath
import re
import subprocess
from bisect import bisect_left
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from project_files import GIT_LISTING, SOURCE_FILE
from rule_files import (
    ELSEWHERE,
    dead_links,
    destination_path,
    is_rule_file,
    link_targets,
    prose_lines,
)

DOC_HEADER = (
    "HE-LIVING-DOCS: A core doc links only files that exist, names no file, symbol, flag "
    "or config key that this branch removed, names only package scripts, make targets and "
    "Hard Eng commands that exist and keeps no starter README text: fix the doc at the "
    "cause, so repair the link, name, command or text, or delete the line; never suppress it."
)
CORE_NAMES = frozenset(
    {
        "readme.md",
        "agents.md",
        "claude.md",
        "product.md",
        "design.md",
        "ui-library.md",
        "contributing.md",
        "architecture.md",
    }
)
COPILOT_RULES = ".github/copilot-instructions.md"
STARTERS = Path(__file__).with_name("doc_starters.txt")
MANIFESTS = frozenset(
    {"package.json", "pubspec.yaml", "Cargo.toml", "pyproject.toml", "go.mod"}
)
PLAN_FOLDERS = ("features/", "docs/plans/", "docs/planning/")
HISTORY_FOLDERS = frozenset(
    {"adr", "adrs", "handover", "handovers", "changelog", "changelogs"}
)
PATH_TOKEN = re.compile(r"(?:[\w./-]|\([\w.-]+\)|\[{1,2}[\w.-]+\]{1,2})+")
BACKTICKED = re.compile(r"`([^`\s]+)`")
HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
MODULE_PATH = re.compile(r"^\s*path\s*=(.*)$", re.MULTILINE)
# `yarn run` and `bun run` also start a package program, whose name no tracked file holds.
RUNNERS = frozenset({"npm", "pnpm"})
DIRECT_HARD_ENG_COMMANDS = frozenset(
    {"check", "fold", "impact", "look", "mistakes", "problem", "session", "stop"}
)
UV_VALUE_FLAGS = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--python",
        "-p",
        "--directory",
        "--project",
        "--package",
        "--group",
        "--extra",
        "--env-file",
        "--cache-dir",
        "--index-url",
        "--upgrade-package",
        "--refresh-package",
    }
)
PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "--check-hash-based-pycs"})
MAKEFILES = frozenset({"Makefile", "makefile", "GNUmakefile"})
INCLUDES = (["include"], ["-include"], ["sinclude"])
BUILT_IN = frozenset({("npm run", "env")})
# GNU Make's built-in rules make `x` and `x.o` from these sources.
MAKE_SOURCES = (
    ".c",
    ".cc",
    ".cpp",
    ".C",
    ".f",
    ".F",
    ".p",
    ".r",
    ".s",
    ".S",
    ".y",
    ".l",
    ".sh",
)
NAME_LETTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:_.-@"
)
SKILL_HEADER = (
    "HE-LIVING-DOCS: A project's own skill links only files and sections that exist, "
    "and has frontmatter that hosts load: fix the skill; "
    "never suppress it."
)
SKILL_ROOTS = (".agents/skills/", ".claude/skills/", ".codex/skills/")
SKILL_PATTERNS = (
    r"^\s*(?:`{3,}|~{3,})\s*([\w-]*)",
    r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)",
    r"`[^`]*`",
    r"^#{1,6}\s+(.*?)\s*#*\s*$",
    r'^\s*click\s+\S+\s+(?:href\s+)?"([^"]+)"',
    r"[\[({]([^\s\[\](){}\"]*(?:/|\.md)[^\s\[\](){}\"]*)[\])}]",
    r"^[a-z][a-z0-9+.-]*:",
    r"\[([^\]]*)\]\([^)]*\)",
    r"[^\w\- ]",
)


def living_path(name: str) -> bool:
    """Whether the path lies outside the plan folders at the repository root and outside dot-folders."""
    folders = name.split("/")[:-1]
    return not (
        any(folder.startswith(".") for folder in folders)
        or name.startswith(PLAN_FOLDERS)
    )


def is_core(name: str) -> bool:
    """A core doc: a named doc outside plan folders, history folders and dot-folders, and the Copilot rule file."""
    if name == COPILOT_RULES:
        return True
    folders = name.split("/")[:-1]
    return (
        name.rsplit("/", 1)[-1].lower() in CORE_NAMES
        and living_path(name)
        and HISTORY_FOLDERS.isdisjoint(folders)
    )


def local_path(doc: str, target: str) -> str | None:
    """The project path a link of the doc leads to, None for a link to a page, a mail address or the same file."""
    if ELSEWHERE.match(target) or target.lower().startswith(("file:", "//")):
        return None
    raw = unquote(destination_path(target))
    if not raw:
        return None
    folder = "" if raw.startswith("/") else posixpath.dirname(doc)
    joined = posixpath.normpath(posixpath.join(folder, raw.lstrip("/")))
    return f"{joined}/" if raw.endswith("/") and joined != "." else joined


def listed_below(root: Path, names: list[str], path: str) -> bool:
    """Whether a listed file that still exists lies below the folder `path`, at any depth; `names` is sorted."""
    if path == ".":
        return True
    prefix = f"{path}/"
    for index in range(bisect_left(names, prefix), len(names)):
        if not names[index].startswith(prefix):
            return False
        if os.path.lexists(root / names[index]):
            return True
    return False


def opens_inside(root: Path, path: str) -> bool:
    """Whether the path leads to something that exists inside the repository once symbolic links are followed; a target outside it is absent from a fresh checkout."""
    target = (root / path).resolve()
    return target.exists() and target.is_relative_to(root.resolve())


def submodule_paths(root: Path) -> frozenset[str]:
    """The submodule paths that `.gitmodules` names, read without Git."""
    try:
        text = (root / ".gitmodules").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return frozenset()
    return frozenset(value.strip().strip('"') for value in MODULE_PATH.findall(text))


def behind_a_link(
    root: Path, known: set[str], modules: frozenset[str], path: str
) -> bool:
    """Whether a folder on the path is a submodule, which holds files that this listing does not, or a tracked symbolic link whose target opens the path."""
    parts = path.split("/")
    for end in range(1, len(parts) + 1):
        name = "/".join(parts[:end])
        if name in known:
            if (root / name).is_symlink():
                return opens_inside(root, path)
            if name in modules and (root / name).is_dir():
                return True
    return False


def opens(
    root: Path,
    names: list[str],
    known: set[str],
    modules: frozenset[str],
    path: str,
) -> bool:
    """Whether the path leads to a listed file that still exists, a listed symbolic link whose target exists, a folder with a listed file that still exists, a submodule, or a file behind a symbolic link."""
    if path in known:
        if (root / path).is_symlink():
            return opens_inside(root, path)
        return (root / path).exists()
    return listed_below(root, names, path) or behind_a_link(root, known, modules, path)


def leaves_project(path: str) -> bool:
    return path == ".." or path.startswith("../")


def ignored_paths(root: Path, paths: list[str], folders: bool = True) -> set[str]:
    """The paths that Git ignores, from one call; an ignored folder is absent from a fresh checkout. With `folders`, a path that may name a folder is asked about with and without its slash. Paths outside the repository are not asked about. A match by a blank or a negated rule is no ignore: Git matches a whitespace-only line against any path written as a folder."""
    inside = [path for path in paths if not leaves_project(path)]
    if not inside:
        return set()
    asked = dict.fromkeys(
        asking
        for path in inside
        for asking in (
            (path.rstrip("/"), f"{path.rstrip('/')}/") if folders else (path,)
        )
    )
    listing = "".join(f"{path}\0" for path in asked)
    found = subprocess.run(
        [*GIT_LISTING, "check-ignore", "--no-index", "-v", "-z", "--stdin"],
        cwd=root,
        input=listing,
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode > 1:
        raise subprocess.SubprocessError(
            f"Git cannot read the ignore rules: {found.stderr.strip()}"
        )
    fields = found.stdout.split("\0")
    return {
        fields[end].rstrip("/")
        for end in range(3, len(fields), 4)
        if fields[end - 1].strip() and not fields[end - 1].startswith("!")
    }


def beyond_a_symlink(root: Path, path: str) -> bool:
    """Whether a folder on the path is a symbolic link; Git refuses to look up a path beyond one."""
    parts = path.rstrip("/").split("/")
    return any(
        (root / "/".join(parts[:end])).is_symlink() for end in range(1, len(parts) + 1)
    )


def shown_text(text: str) -> str:
    """The text that a reader sees: each HTML comment becomes its line breaks, so line numbers hold."""
    return HTML_COMMENT.sub(lambda hidden: "\n" * hidden.group().count("\n"), text)


def doc_lines(text: str) -> Iterator[tuple[int, str]]:
    """Every visible line of a core doc, including fenced examples, with HTML comments hidden and line numbers kept."""
    yield from enumerate(shown_text(text).splitlines(), 1)


def dead_link_hits(
    root: Path, names: list[str], texts: dict[str, str], docs: list[str]
) -> list[str]:
    """The links of core docs that lead to no listed file, folder of listed files, submodule, symbolic link or ignored path; a path beyond a symbolic link passes when it opens; rule files have their own link check, which the Copilot rule file gets too."""
    known = set(names)
    modules = submodule_paths(root)
    missing: list[tuple[str, int, str]] = []
    refused: list[str] = []
    for doc in docs:
        if is_rule_file(doc):
            continue
        if doc == COPILOT_RULES:
            refused += dead_links(root, doc, texts[doc], known)
            continue
        for number, line in prose_lines(shown_text(texts[doc])):
            for target in link_targets(line):
                if target.lower().startswith("file:"):
                    refused.append(
                        f"{doc}:{number} links {target}, a path that opens on one machine only"
                    )
                path = local_path(doc, target)
                if path and not opens(
                    root, names, known, modules, path.rstrip("/") or "."
                ):
                    missing.append((doc, number, path))
    if not missing:
        return refused
    linked = {path for _, _, path in missing if beyond_a_symlink(root, path)}
    try:
        ignored = ignored_paths(
            root, [path for _, _, path in missing if path not in linked]
        )
    except subprocess.SubprocessError as error:
        return [f"dead-link check cannot run: {' '.join(str(error).split())}"]
    ignored |= {path.rstrip("/") for path in linked if opens_inside(root, path)}
    return refused + [
        f"{doc}:{number} links {path}, which is no file of the project"
        for doc, number, path in missing
        if path.rstrip("/") not in ignored
    ]


def removed_paths(root: Path, changed: set[str]) -> set[str]:
    """The changed paths that are gone from the project: not a markdown file and not in a plan or dot-folder."""
    return {
        path
        for path in changed
        if not os.path.lexists(root / path)
        and not path.endswith(".md")
        and living_path(path)
    }


def removed_reading(
    doc: str, name: str, gone: set[str], listed: set[str]
) -> str | None:
    """The removed path that a name in the doc means: the one beside the doc, or the one from the repository root when no tracked file sits beside the doc."""
    near = posixpath.normpath(posixpath.join(posixpath.dirname(doc), name))
    if near in gone:
        return near
    return name if name in gone and near not in listed else None


def removed_name_hits(
    root: Path,
    texts: dict[str, str],
    docs: list[str],
    gone: set[str],
    listed: set[str],
) -> list[str]:
    """The lines of core docs that name a removed path: a path with a folder, or any name in backticks, read from the doc's folder and then from the root; a link names the path its destination leads to from the doc. A bare name in backticks is no hit for a root file that another folder still holds under that name; a written path such as `./name` is. A path that Git ignores is no hit, since it is absent from a fresh checkout on purpose; that one Git call happens only when a doc names a removed path."""
    hits: list[tuple[str, int, str]] = []
    bare = {path for path in gone if "/" not in path}
    shared = bare & {name.rsplit("/", 1)[-1] for name in listed} if bare else set[str]()
    for doc in docs:
        for number, line in enumerate(texts[doc].splitlines(), 1):
            targets = link_targets(line)
            linked = {
                path.rstrip("/")
                for target in targets
                if (path := local_path(doc, target))
            }
            written = {target.partition("#")[0].partition("?")[0] for target in targets}
            tokens = {token.rstrip(".") for token in PATH_TOKEN.findall(line)}
            candidates = {token for token in tokens - written if "/" in token}
            candidates |= {*BACKTICKED.findall(line)}
            named = {
                path
                for name in candidates
                if (path := removed_reading(doc, name, gone, listed))
                and not ("/" not in name and path in shared)
            }
            named |= linked & gone
            hits += [(doc, number, path) for path in sorted(named)]
    if not hits:
        return []
    try:
        ignored = ignored_paths(
            root,
            sorted({path for _, _, path in hits if not beyond_a_symlink(root, path)}),
            folders=False,
        )
    except subprocess.SubprocessError as error:
        return [f"removed-name check cannot run: {' '.join(str(error).split())}"]
    return [
        f"{doc}:{number} names {path}, which this branch removed"
        for doc, number, path in hits
        if path not in ignored
    ]


def starter_data() -> tuple[dict[str, str], frozenset[str]]:
    """Each line of the starter READMEs in `doc_starters.txt` with the starter that holds it first, and the generic lines: those after a `generic:` line, which any project may write."""
    lines: dict[str, str] = {}
    generic: set[str] = set()
    for block in STARTERS.read_text(encoding="utf-8").split("\n\n"):
        header, *kept = block.strip().splitlines()
        name = header.partition(" | ")[0]
        plain = True
        for line in kept:
            if line == "generic:":
                plain = False
                continue
            lines.setdefault(line, name)
            if not plain:
                generic.add(line)
    return lines, frozenset(generic)


def starter_match(
    data: tuple[dict[str, str], frozenset[str]], text: str
) -> tuple[int, list[str]]:
    """How many different lines of the text belong to starter READMEs (`data`, from `starter_data`) that hold two or more of them, and which starters those are. A starter counts only its own lines, and its generic lines only beside a line of it that is no generic one."""
    known, generic = data
    counts: dict[str, list[int]] = {}
    for line in {raw.strip() for raw in text.splitlines()} & known.keys():
        counts.setdefault(known[line], [0, 0])[line in generic] += 1
    total = {name: plain + extra for name, (plain, extra) in counts.items() if plain}
    starters = sorted(name for name, count in total.items() if count >= 2)
    return sum(total[name] for name in starters), starters


def starter_hits(names: list[str], texts: dict[str, str], docs: list[str]) -> list[str]:
    """The READMEs at the root or beside a package manifest that still hold starter text."""
    listed = set(names)
    data = starter_data()
    hits = []
    for doc in docs:
        folder, _, base = doc.rpartition("/")
        if base.lower() != "readme.md":
            continue
        if folder and not any(f"{folder}/{name}" in listed for name in MANIFESTS):
            continue
        count, starters = starter_match(data, texts[doc])
        if count:
            hits.append(
                f"{doc}:1 keeps {count} lines of a starter README ({', '.join(starters)}); "
                "write the project's own"
            )
    return hits


def doc_hits(
    root: Path,
    names: list[str],
    texts: dict[str, str],
    changed: set[str] | None,
    removed: dict[str, list[tuple[int, str]]] | None = None,
    renames: dict[str, str] | None = None,
    base: str | None = None,
) -> list[str]:
    docs = sorted(name for name in texts if is_core(name))
    gone = removed_paths(root, changed) if changed else set()
    has_hard_eng = ".hooks/hard-eng.py" in names
    symbol_hits: list[str] = []
    if removed and docs:
        from doc_symbols import removed_symbol_hits

        symbol_hits = removed_symbol_hits(
            root, names, texts, docs, removed, renames, base
        )
    return [
        *dead_link_hits(root, names, texts, docs),
        *(removed_name_hits(root, texts, docs, gone, set(names)) if gone else []),
        *symbol_hits,
        *starter_hits(names, texts, docs),
        *script_hits(texts, docs, has_hard_eng),
    ]


def _commands(span: str) -> list[list[str]]:
    """The words of each command in a span as bash splits them, after a `$` prompt and variable settings and before a `#` comment; a span with an open quote gives none."""
    from command_guard import shell_segments

    try:
        segments = shell_segments(_before_comment(span))
    except ValueError:
        return []
    commands: list[list[str]] = []
    for words in segments:
        while words and (words[0] == "$" or "=" in words[0]):
            words = words[1:]
        commands.append(words)
    return commands


def _before_comment(span: str) -> str:
    """A span up to the `#` that starts a word outside quotes, where bash starts a comment."""
    from command_guard import BREAKS

    quote = ""
    for at, letter in enumerate(span):
        if quote:
            quote = "" if letter == quote else quote
        elif letter in "'\"":
            quote = letter
        elif letter == "#" and (at == 0 or span[at - 1] in BREAKS):
            return span[:at]
    return span


def hard_eng_commands() -> frozenset[str]:
    """Every valid subcommand of `.hooks/hard-eng.py`, derived from the parser builders plus early-dispatch entries."""
    import argparse

    from browser import add_browser_command
    from ci_jobs import add_text_commands
    from deliver import DELIVER_COMMANDS, add_deliver_commands

    subparsers = argparse.ArgumentParser().add_subparsers(dest="command")
    add_deliver_commands(subparsers.add_parser)
    add_text_commands(subparsers.add_parser)
    add_browser_command(subparsers.add_parser)
    return DIRECT_HARD_ENG_COMMANDS | DELIVER_COMMANDS | frozenset(subparsers.choices)


def _skip_flags(words: list[str], index: int, value_flags: frozenset[str]) -> int:
    while index < len(words) and words[index].startswith("-"):
        flag = words[index]
        index += 1
        if flag == "--":
            break
        if flag in value_flags and "=" not in flag and index < len(words):
            index += 1
    return index


def _hard_eng_arg(words: list[str]) -> list[str]:
    if not words:
        return []
    index = _skip_flags(words, 2, UV_VALUE_FLAGS) if words[:2] == ["uv", "run"] else 0
    if index < len(words) and PurePosixPath(words[index]).name.startswith("python"):
        index = _skip_flags(words, index + 1, PYTHON_VALUE_FLAGS)
    if index < len(words) and (
        words[index] == "hard-eng.py" or words[index].endswith("/hard-eng.py")
    ):
        return words[index + 1 : index + 2]
    return []


def named_commands(span: str) -> list[tuple[str, str]]:
    """The package scripts, make targets and Hard Eng commands that one code span runs; a flag, a variable, a placeholder or a file path is left out."""
    found: list[tuple[str, str]] = []
    for words in _commands(span):
        if words[:1] and words[0] in RUNNERS and words[1:2] == ["run"]:
            name, command = words[2:3], f"{words[0]} run"
        elif words[:1] == ["make"]:
            name, command = words[1:2], "make"
        elif arg := _hard_eng_arg(words):
            name, command = arg, "hard-eng.py"
        else:
            continue
        plain = name and set(name[0]) <= NAME_LETTERS and name[0][0] not in "-."
        if plain and (command, name[0]) not in BUILT_IN:
            found.append((command, name[0]))
    return found


def _package_scripts(text: str) -> set[str] | None:
    try:
        manifest = json.loads(text)
    except ValueError:
        return None
    scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
    return set(scripts) if isinstance(scripts, dict) else set()


def _make_targets(text: str) -> set[str] | None:
    """The targets of a Makefile; None when an `include`, a variable or a pattern rule can make more."""
    targets: set[str] = set()
    for line in text.splitlines():
        if not line.startswith("\t") and line.split()[:1] in INCLUDES:
            return None
        head, colon, rest = line.lstrip(" ").partition(":")
        if not colon or head[:1] in "\t#" or "=" in head or rest.startswith("="):
            continue
        if "$" in head or "%" in head:
            return None
        targets.update(head.split())
        if head.strip() == ".PHONY":
            targets.update(rest.split())
    return targets


def _hard_eng_hit(
    doc: str, number: int, name: str, commands: frozenset[str]
) -> str | None:
    if name in commands:
        return None
    return (
        f"{doc}:{number} names `hard-eng.py {name}`; "
        f".hooks/hard-eng.py has no `{name}` command"
    )


def script_hits(
    texts: dict[str, str], docs: list[str], has_hard_eng: bool
) -> list[str]:
    """The package scripts, make targets and Hard Eng commands that a core doc names in backticks and no manifest at, above or below its folder holds; with no such manifest, a stated limit, there is no finding."""
    named = [
        (doc, number, command, name)
        for doc in docs
        for number, line in prose_lines(shown_text(texts[doc]))
        if "`" in line
        for span in line.split("`")[1::2]
        for command, name in named_commands(span)
    ]
    if not named:
        return []
    manifests = [
        name
        for name in texts
        if posixpath.basename(name) in MAKEFILES or name.endswith("package.json")
    ]
    he_commands = (
        hard_eng_commands()
        if has_hard_eng and any(command == "hard-eng.py" for _, _, command, _ in named)
        else None
    )
    hits = []
    for doc, number, command, name in named:
        if command == "hard-eng.py":
            if he_commands is not None and (
                hit := _hard_eng_hit(doc, number, name, he_commands)
            ):
                hits.append(hit)
            continue
        folder = posixpath.dirname(doc)
        files = MAKEFILES if command == "make" else frozenset({"package.json"})
        near = _reached(manifests, files, folder)
        known = [
            _make_targets(texts[m]) if command == "make" else _package_scripts(texts[m])
            for m in near
        ]
        if not near or any(found is None or name in found for found in known):
            continue
        if command == "make" and _source_of(texts, near, name):
            continue
        kind = "target" if command == "make" else "script"
        hits.append(
            f"{doc}:{number} names `{command} {name}`; {near[0]} has no `{name}` {kind}"
        )
    return hits


def _source_of(texts: dict[str, str], makefiles: list[str], name: str) -> bool:
    """Make's built-in rules build `name` from a file of that stem beside the Makefile, such as `tool.c`; a shell script builds only its stem, not `<stem>.o`."""
    folders = {posixpath.dirname(makefile) for makefile in makefiles}
    return any(
        posixpath.dirname(path) in folders
        and (stem == name or (f"{stem}.o" == name and suffix != ".sh"))
        and suffix in MAKE_SOURCES
        for path in texts
        for stem, suffix in [posixpath.splitext(posixpath.basename(path))]
    )


def _within(inner: str, outer: str) -> bool:
    return not outer or inner == outer or inner.startswith(f"{outer}/")


def _reached(manifests: list[str], files: frozenset[str], folder: str) -> list[str]:
    """The manifest that a command run in the folder reads, the nearest at or above it, then each one below it, as a workspace."""
    kept = [name for name in manifests if posixpath.basename(name) in files]
    above = [name for name in kept if _within(folder, posixpath.dirname(name))]
    below = [
        name
        for name in kept
        if posixpath.dirname(name) != folder
        and _within(posixpath.dirname(name), folder)
    ]
    nearest = max(above, key=lambda name: len(posixpath.dirname(name)), default=None)
    return ([nearest] if nearest else []) + below


def skill_patterns() -> tuple[re.Pattern[str], ...]:
    """Compiled on the first skill read, so a project with no skill of its own compiles none; `re` keeps each compiled pattern for later calls."""
    flags = [0, 0, 0, 0, 0, 0, re.IGNORECASE, 0, 0]
    return tuple(re.compile(text, flag) for text, flag in zip(SKILL_PATTERNS, flags))


def skill_lines(text: str) -> Iterator[tuple[int, str, str | None]]:
    """Each line with its fence language, or None outside a fence."""
    fence_open = skill_patterns()[0]
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), 1):
        match = fence_open.match(line)
        if match:
            fence = (match.group(1) or "text") if fence is None else None
        else:
            yield number, line, fence


def skill_targets(text: str, house: bool = True) -> Iterator[tuple[int, str]]:
    """Real routes: prose links and Mermaid routes; other fences are examples. A path label routes only in Hard Eng's own skills."""
    _, link, code, _, click, label, external, _, _ = skill_patterns()
    for number, line, fence in skill_lines(text):
        found: list[str] = []
        if fence == "mermaid":
            clicked = click.match(line)
            # A node label that is only a path, such as P[../he-plan/SKILL.md], routes like a click.
            labels = label.findall(line) if house else []
            found = [clicked.group(1)] if clicked else labels
        elif fence is None:
            found = link.findall(code.sub("", line))
        for target in found:
            if not external.match(target):
                yield number, target


def skill_anchors(text: str) -> set[str]:
    """GitHub heading slugs, including the -N suffix of repeated headings; a line underlined with `=` or `-` is a heading too."""
    heading_line, words_link, not_slug = (skill_patterns()[i] for i in (3, 7, 8))
    slugs: set[str] = set()
    seen: dict[str, int] = {}
    before = ""
    for _, line, fence in skill_lines(text):
        heading = heading_line.match(line) if fence is None else None
        rule = line.strip()
        under = fence is None and before and rule and set(rule) in ({"="}, {"-"})
        title = heading.group(1) if heading else before.strip() if under else None
        before = "" if fence is not None or heading or under else line
        if title is not None:
            words = words_link.sub(r"\1", title.lower())
            slug = not_slug.sub("", words).replace(" ", "-")
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            slugs.add(f"{slug}-{count}" if count else slug)
    return slugs


def link_failures(
    root: Path, documents: list[str], exists: Callable[[str], bool], house: bool = True
) -> list[str]:
    """Each link of the skill documents to a path that `exists` refuses, or to a heading that its page lacks."""
    failures: list[str] = []
    for source in documents:
        text = shown_text((root / source).read_text())
        for number, target in skill_targets(text, house):
            location, _, fragment = target.partition("#")
            # Resolve lexically so ../ from a symlinked skill stays under its skills folder.
            resolved = (local_path(source, location) or "").rstrip("/")
            where = f"{source}:{number} {target}"
            if location and not exists(resolved):
                failures.append(f"{where}: missing file")
            elif fragment and (not location or resolved.endswith(".md")):
                if location and not (root / resolved).is_file():
                    continue
                page = (
                    text if not location else shown_text((root / resolved).read_text())
                )
                if fragment not in skill_anchors(page):
                    failures.append(f"{where}: missing section")
    return failures


def frontmatter_failures(
    root: Path, skills: list[Path], house: bool = True
) -> list[str]:
    """Hosts silently drop metadata they cannot read, so the skill stops triggering."""
    import yaml

    failures: list[str] = []
    for skill in skills:
        path = skill / "SKILL.md"
        if not path.is_file():
            continue
        name = skill.relative_to(root).as_posix()
        text = path.read_text()
        head, marker, _ = text.removeprefix("---\n").partition("\n---\n")
        if not text.startswith("---\n") or not marker:
            failures.append(f"{name}: frontmatter must open on line 1 and close")
            continue
        try:
            loaded = yaml.safe_load(head)
        except yaml.YAMLError as error:
            failures.append(f"{name}: invalid YAML: {str(error).splitlines()[0]}")
            continue
        fields: dict[object, object] = loaded if isinstance(loaded, dict) else {}
        failures += _field_failures(skill, name, head, fields, house)
    return failures


def _field_failures(
    skill: Path, name: str, head: str, fields: dict[object, object], house: bool
) -> list[str]:
    """What a host needs, then Hard Eng's own house rules for its skills."""
    import yaml

    failures: list[str] = []
    if fields.get("name") != skill.name:
        failures.append(f"{name}: name must match its directory")
    description = fields.get("description")
    if not isinstance(description, str) or not 0 < len(description.strip()) <= 1024:
        failures.append(f"{name}: description must be 1-1024 characters")
    if not house:
        return failures
    raw = next(
        (
            line[12:].strip()
            for line in head.splitlines()
            if line.startswith("description:")
        ),
        "",
    )
    if raw[:1] not in "\"'|>" and " #" in raw:
        failures.append(
            f"{name}: description must be quoted: ' #' starts a YAML comment"
        )
    codex = skill / "agents/openai.yaml"
    policy = (
        (yaml.safe_load(codex.read_text()) or {}).get("policy", {})
        if codex.is_file()
        else {}
    )
    if "allow_implicit_invocation" in policy and policy[
        "allow_implicit_invocation"
    ] is bool(fields.get("disable-model-invocation")):
        failures.append(
            f"{name}: disable-model-invocation and Codex allow_implicit_invocation disagree"
        )
    return failures


def skill_hits(
    root: Path,
    names: list[str],
    texts: dict[str, str],
) -> list[str]:
    """The dead links and unreadable frontmatter of the project's own skills: listed folders below the three skill roots that the source record does not name. With no record, the checkout is Hard Eng itself, whose tests check its skills."""
    if SOURCE_FILE not in names:
        return []
    own = sorted(
        name.removesuffix("/SKILL.md")
        for name in texts
        if name.startswith(SKILL_ROOTS)
        and name.endswith("/SKILL.md")
        and name.count("/") == 3
    )
    if not own:
        return []
    known = set(names)
    modules = submodule_paths(root)
    documents = [
        name
        for name in texts
        if name.endswith(".md") and any(name.startswith(f"{skill}/") for skill in own)
    ]
    skills = [root / name for name in own]
    return [
        *link_failures(
            root,
            documents,
            lambda path: opens(root, names, known, modules, path or "."),
            house=False,
        ),
        *frontmatter_failures(root, skills, house=False),
    ]
