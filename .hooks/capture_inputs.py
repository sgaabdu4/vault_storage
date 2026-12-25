"""What a capture read and ran, kept in its record, so that a later commit that changes none of it keeps the capture."""

import ast
import fnmatch
import hashlib
import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath

DESIGN_DOC = "DESIGN.md"
DESIGN_DOCS = frozenset((DESIGN_DOC, "UI-LIBRARY.md"))
YAML_BLOCK = re.compile(
    r"^[ \t]*(`{3,}|~{3,})[ \t]*ya?ml\b[^\n]*\n(.*?)(?:^[ \t]*\1[`~]*[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL | re.IGNORECASE,
)
YAML_FENCE_LINE = re.compile(
    r"^(?=[^\n]*(?:```|~~~))(?=[^\n]*ya?ml)", re.MULTILINE | re.IGNORECASE
)
DESIGN_READ = r"DESIGN\.md|UI-LIBRARY\.md|\.md[\"'`]|\\\.md|UI-\*|\.\./\*\."
SETTING_FOLDERS = (".agents/", ".claude/", ".codex/")
DEPENDENCY_FOLDERS = frozenset(("node_modules", "bower_components", ".venv", "venv"))


def code_digest(texts: Mapping[str, str | None]) -> str:
    """One hash of what these Python files do: their syntax trees without comments, layout and docstrings, written the same by each Python version; the empty text when one is missing or does not parse."""

    def facts(node: object) -> object:
        if isinstance(node, list):
            return [facts(item) for item in node]
        if not isinstance(node, ast.AST):
            return ascii(node)
        return [
            type(node).__name__,
            *(
                (name, facts(value))
                for name, value in ast.iter_fields(node)
                if value is not None and value != []
            ),
        ]

    found: dict[str, object] = {}
    for name, text in sorted(texts.items()):
        if text is None:
            return ""
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            return ""
        for node in ast.walk(tree):
            if isinstance(
                node,
                ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
            ) and (ast.get_docstring(node, clean=False) is not None):
                del node.body[0]
        found[name] = facts(tree)
    return hashlib.sha256(json.dumps(found).encode()).hexdigest()


def text_digest(texts: Mapping[str, str | None]) -> str:
    """One hash of the texts of these files; the empty text when one is missing."""
    if None in texts.values():
        return ""
    return hashlib.sha256(json.dumps(sorted(texts.items())).encode()).hexdigest()


def running_code() -> str:
    """The `text_digest` of the capture tool files that run; no file is parsed here, so a capture pays no time for it."""
    from capture_fresh import TAKING_FILES

    folder = Path(__file__).parent
    texts: dict[str, str | None] = {}
    for name in TAKING_FILES:
        path = folder / PurePosixPath(name).name
        texts[name] = path.read_text(encoding="utf-8") if path.is_file() else None
    return text_digest(texts)


def committed_code(root: Path, commit: str) -> dict[str, str | None]:
    """The text of each capture tool file that the commit holds, None where it holds none; one git process reads them all, once while a check keeps `records` open."""
    from capture_fresh import TAKING_FILES
    from plan_texts import batch_git_texts
    from project_files import keep

    def read() -> dict[str, str | None]:
        specs = {f"{commit}:{name}": name for name in sorted(TAKING_FILES)}
        texts = batch_git_texts(root, list(specs))
        return {
            name: texts[spec].replace("\r\n", "\n") if spec in texts else None
            for spec, name in specs.items()
        }

    return keep("records", ("committed_code", str(root), commit), read)


def same_code(root: Path, ran: object, commit: str, head: str) -> bool:
    """Whether the commit holds the capture tool files that ran, and the head holds the same code but for comments, docstrings and layout."""
    from project_files import keep

    if not ran or ran != text_digest(then := committed_code(root, commit)):
        return False

    def read() -> bool:
        code = code_digest(then)
        return bool(code) and code == code_digest(committed_code(root, head))

    return keep("records", ("same_code", str(root), str(ran), head), read)


def design_digest(text: str) -> str:
    """One hash of the values of this DESIGN.md text: its front matter, which holds each value that the page script gets, and its fenced yaml blocks, in which the design.md format also lets tokens stand, so a build can make a theme file from them; the whole text when it has no front matter, or a fence line that names yaml and starts no such block."""
    from ui_scale import FRONT_MATTER

    front = FRONT_MATTER.match(text)
    blocks = list(YAML_BLOCK.finditer(text))
    taken = {found.start() for found in blocks}
    known = front and all(
        line.start() in taken for line in YAML_FENCE_LINE.finditer(text)
    )
    read = (
        json.dumps([front[1], [found[2] for found in blocks]])
        if known
        else f"text {text}"
    )
    return hashlib.sha256(read.encode()).hexdigest()


def running_design(root: Path) -> str:
    """The `design_digest` of the DESIGN.md in the checkout, of the empty text when there is none; the empty text itself for a link, whose target can change alone."""
    path = root / DESIGN_DOC
    if path.is_symlink():
        return ""
    return design_digest(path.read_text() if path.is_file() else "")


def committed_design(root: Path, head: str) -> str:
    """`running_design` for the DESIGN.md that the head commit holds."""
    from capture_fresh import commit_hashes
    from project_files import git_file

    held = commit_hashes(root, head, [DESIGN_DOC])[DESIGN_DOC]
    if held == "?":
        return ""
    try:
        text = git_file(root, head, DESIGN_DOC) if held else ""
    except UnicodeDecodeError:
        return ""
    return "" if text is None else design_digest(text)


def own_settings(name: str) -> bool:
    """Whether a file holds the settings of a tool: it can name itself or its tool, and no build takes a file from it."""
    from capture_fresh import TOOL_FILE_NAMES, TOOL_FILES, unbuilt

    return (
        unbuilt(name)
        or name in TOOL_FILES
        or PurePosixPath(name).name in TOOL_FILE_NAMES
        or name.startswith(SETTING_FOLDERS)
    )


def design_read(root: Path, head: str) -> bool:
    """Whether a file that the head holds, outside documents, Hard Eng's own files and dependency folders, names a design document or holds a pattern that can load it; True when git cannot search."""
    from capture_fresh import MARKDOWN_GLOB
    from project_files import keep
    from update import maybe_installed

    pattern = f"{DESIGN_READ}|{MARKDOWN_GLOB}"

    def read() -> bool:
        done = subprocess.run(
            ["git", "grep", "-lzIiE", "-e", pattern, head, "--"],
            cwd=root,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            check=False,
        )
        if done.returncode != 0:
            return done.returncode != 1
        hits = (hit.removeprefix(f"{head}:") for hit in done.stdout.split("\0") if hit)
        return any(
            not (
                hit.lower().endswith(".md")
                or hit == "hard-eng.gates.json"
                or maybe_installed(hit)
                or DEPENDENCY_FOLDERS.intersection(PurePosixPath(hit).parts[:-1])
            )
            for hit in hits
        )

    return keep("records", ("design_read", str(root), head), read)


def link_texts(root: Path, rev: str, names: Sequence[str]) -> dict[str, str] | None:
    """The target of each link that `rev` holds, or of each tracked or changed link of the checkout when it is empty; None when git cannot say."""
    from capture_fresh import tree_entries

    if rev:
        from plan_texts import batch_git_texts

        if (tree := tree_entries(root, rev)) is None:
            return None
        links = {
            name: digest
            for name, (mode, digest) in tree.items()
            if mode.startswith("120000")
        }
        texts = batch_git_texts(root, sorted(set(links.values())))
        return {name: texts.get(digest, "") for name, digest in links.items()}
    done = subprocess.run(
        ["git", "ls-files", "-s", "-z"],
        cwd=root,
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=False,
    )
    if done.returncode:
        return None
    tracked = [
        entry.partition("\t")[2]
        for entry in done.stdout.split("\0")
        if entry.startswith("120000")
    ]
    return {
        name: os.readlink(root / name)
        for name in {*tracked, *names}
        if (root / name).is_symlink()
    }


def link_target(root: Path, link: str, texts: Mapping[str, str]) -> str:
    """The path in the repository that this link reaches, through each further link; an absolute path when it leaves through one, and the empty text for the top folder or a loop, which can reach every file."""
    top = f"{root.resolve()}/"
    todo = [*PurePosixPath(link).parent.parts, texts[link]]
    done: list[str] = []
    followed = 0
    while todo:
        part = todo.pop(0)
        if part.startswith("/"):
            if not (part + "/").startswith(top):
                return "/".join([part, *todo])
            done.clear()
            todo = [*PurePosixPath(part[len(top) :]).parts, *todo]
        elif part == "..":
            del done[-1:]
        elif "/" in part:
            todo = [*PurePosixPath(part).parts, *todo]
        elif part not in ("", "."):
            done.append(part)
            if (path := "/".join(done)) in texts:
                followed += 1
                if followed > len(texts) + 40:
                    return ""
                done.pop()
                todo.insert(0, texts[path])
    return "/".join(done)


def link_reached(root: Path, rev: str, names: Sequence[str]) -> set[str]:
    """Which of these files a link reaches, as its target or as a file of its target folder, since the app can read it under the name of the link; all of them when git cannot say. A link that a Hard Eng update writes counts for none."""
    from update import maybe_installed

    if (texts := link_texts(root, rev, names)) is None:
        return set(names)
    reached: set[str] = set()
    for link in texts:
        if maybe_installed(link):
            continue
        target = link_target(root, link, texts)
        reached.update(
            name
            for name in names
            if not target
            or name == target
            or name.startswith(f"{target}/")
            or (target.startswith("/") and target.endswith(f"/{name}"))
        )
    return reached


def recorded_inputs(root: Path) -> dict[str, object]:
    """What a capture record keeps of the tool that took it and of the design values that it read, for a later check at another commit."""
    from capture_fresh import engine_pins

    return {
        "engine": engine_pins(),
        "capture_code": running_code(),
        "design": running_design(root),
    }


def unread_inputs(
    root: Path,
    record: Mapping[str, object],
    head: str,
    names: Sequence[str],
    patterns: Sequence[str],
) -> frozenset[str]:
    """The changed files that give this record's capture nothing new at the head: each capture tool file, when the head holds the code that ran but for comments, docstrings and layout; DESIGN.md, when the head holds the front matter and fenced yaml blocks of the capture's commit; and UI-LIBRARY.md, which no capture reads. A record without the hash of a kind keeps that kind, and a file under `ui_paths` is never one. A design document is one only when no tracked file can read it (see `design_read`)."""
    from capture_fresh import TAKING_FILES

    changed = {
        name
        for name in names
        if not any(fnmatch.fnmatchcase(name, item) for item in patterns)
    }
    unread: set[str] = set()
    tools = changed & TAKING_FILES
    ran = record.get("capture_code")
    if tools and same_code(root, ran, str(record.get("commit")), head):
        unread |= tools
    design = record.get("design")
    if design and (documents := changed & DESIGN_DOCS):
        if DESIGN_DOC in documents and design != committed_design(root, head):
            documents.discard(DESIGN_DOC)
        if documents and not design_read(root, head):
            unread |= documents
    return frozenset(unread)
