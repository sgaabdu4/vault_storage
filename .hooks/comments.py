"""Code comments are none by default; a changed source file may hold one-line comments only.

Installed agent skills under .agents/ are vendored tooling and are not checked.
"""

import codecs
import os
import re
import subprocess
import tokenize
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from gate_config import ALL_ZERO_OBJECT_ID, changed_files, initial_point
from generated_marks import RECORD, generated_sources, record_skip
from plans import _is_test as is_test_path
from plans import default_branch_point
from project_files import GIT_LISTING, UNOWNED, instruction_lint, left_out
from source_scan import (
    HASH,
    JAVASCRIPT,
    SLASH,
    comment_spans,
    has_home_root,
    home_diff_headers,
    literal_free_lines,
    python_marks,
    shell_code,
    string_end,
)
from workflow_blocking import hard_eng_workflow, workflow_hits

DIRECTIVE_PAIR = re.compile(r"([\w-]+)=(\S*)")
DISABLED_CALL = re.compile(r"\.disabled\(")
QUOTE_OR_BACKSLASH = re.compile(r"[\\'\"]")
FLUTTER_PLATFORM_FILES = (
    "AndroidManifest.xml",
    "Info.plist",
    "runner/my_application.cc",
    "runner/main.cpp",
)
UI_SUFFIXES = (".css", ".scss", ".less", ".html", ".vue", ".svelte", ".astro") + (
    ".jsx",
    ".tsx",
    ".js",
    ".ts",
    ".dart",
    ".swift",
)
UI_MARKS = (
    "-[#",
    "-[rgb",
    "-[hsl",
    "-[oklch",
    "Color(0x",
    "Color.from",
    "Colors.",
    "Color(red",
    "Color(.sRGB",
    "Color(.displayP3",
    "colorLiteral",
)
FONT_MARKS = ("font-family", "font-[", "fontFamily", "GoogleFonts", "font/google")
DRAG_MARKS = (
    "pointermove",
    "PointerMove",
    "mousemove",
    "MouseMove",
    "touchmove",
    "TouchMove",
    "touch-action",
    "touchAction",
    "touch-none",
    "scroll-behavior",
    "scrollBehavior",
    "scroll-smooth",
    "DragUpdate",
    "onPanUpdate",
    "MoveUpdate",
    "DragTarget",
    "raggable",
    "NodeRef",
    "useSortable",
    "useSensors(",
    "cdkDrag",
    "dndzone",
    "Reorderable",
    "<input",
    "<textarea",
    "Input",
    "TextField",
    "TextArea",
    "Textarea",
    "TextFormField(",
    "ontenteditable",
    "ontentEditable",
)
UI_TOKEN_MARK = re.compile(
    r"text-|bg-|border-|ring-|fill-|stroke-|@theme|@font-face|--text-|font-weight|@import"
)
TEST_ATTRIBUTE = re.compile(r"@(?:Test|Suite)\s*\(")
DIFF_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,(\d+))?")
WALL_SUFFIXES = (".tsx", ".jsx", "hard-eng.gates.json")
STRING_LITERAL = re.compile(r'"(?:\\.|[^"\\\n])*"')

DIRECTIVE = (
    r"^(#!|#\s*-\*-|//\s*ignore(_for_file)?:|///\s*<reference|//go:|//\s*\+build"
    r"|//\s*#(region|endregion))|(eslint|prettier|biome|jscpd|istanbul|c8|coverage)[-:]"
    r"|@ts-|deno-(?:lint|fmt)-ignore|noqa|type:\s*ignore|pyright:|pylint:|mypy:|pragma|fmt:\s*(off|on|skip)"
    r"|isort:|shellcheck|nolint|NOSONAR|nosemgrep|nosec"
)
# Delimiters, blank comment lines, JSDoc type tags and rustdoc section headings carry no narration.
NEUTRAL = re.compile(
    DIRECTIVE
    + r"|^(/\*+|\*+/|/\*+\s*\*+/|\*|/{2,}!?|#+)$"
    + r"|^(/\*+|\*|/{2,})\s*@(param|arg|argument|returns?|type|typedef|template|property"
    + r"|prop|callback|satisfies|import|overload|this|enum|extends|augments|implements)\b"
    + r"|^/{3}!?\s*#\s*(Errors|Panics|Safety|Examples?)$"
)


def python_comment_lines(text: str, trailing: bool = False) -> dict[int, str] | None:
    """Full-line comments by tokenizer, so `#` inside strings is not a comment; trailing adds comments after code."""
    marks, whole = python_marks(text)
    if not whole:
        return None
    return {
        mark.line: mark.string
        for mark in marks
        if mark.kind == tokenize.COMMENT and (trailing or mark.alone)
    }


ARITHMETIC = re.compile(r"\$?\(\(.*?\)\)")
HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*((?:'[^']*'|\"[^\"]*\"|[^\s<>|&;()'\"])+)")


def slash_comment_lines(
    text: str, suffix: str, trailing: bool = False
) -> dict[int, str]:
    """Comment text of each line that opens with a comment or lies in a spanning block; trailing adds comments after code."""
    found: dict[int, str] = {}
    line, counted = 1, 0
    for start, close, blank in comment_spans(text, suffix):
        line, counted = line + text.count("\n", counted, start), start
        parts = text[start:close].split("\n")
        if blank or trailing or len(parts) > 1:
            for number, part in enumerate(parts, line):
                found[number] = f"{found[number]} {part}" if number in found else part
    return found


def hash_comment_lines(lines: list[str], trailing: bool = False) -> dict[int, str]:
    """Full-line `#` comments outside shell strings and heredocs; trailing adds comments after a command."""
    found: dict[int, str] = {}
    heredocs: list[tuple[str, bool]] = []
    quote: str | None = None
    subshells: list[str | None] = []
    for number, line in enumerate(lines, 1):
        if heredocs:
            delimiter, tabs = heredocs[0]
            if (line.lstrip("\t") if tabs else line) == delimiter:
                heredocs.pop(0)
            continue
        if quote is None and line.lstrip().startswith("#"):
            found[number] = line
            continue
        code, quoted, quote = shell_code(line, quote, subshells)
        if trailing and len(code) < len(line):
            found[number] = line[len(code) :]
        quoted |= {i for m in ARITHMETIC.finditer(code) for i in range(*m.span())}
        heredocs = [
            (QUOTE_OR_BACKSLASH.sub("", opened.group(2)), opened.group(1) == "-")
            for opened in HEREDOC.finditer(code)
            if opened.start() not in quoted
        ]
    return found


def comment_map(path: Path, text: str, trailing: bool = False) -> dict[int, str]:
    """Comment text by line number: full-line comments, and comments after code when trailing."""
    comments = (
        python_comment_lines(text, trailing) if path.suffix in {".py", ".pyi"} else None
    )
    if comments is None:
        comments = (
            slash_comment_lines(text, path.suffix, trailing)
            if path.suffix in SLASH
            else hash_comment_lines(text.splitlines(), trailing)
        )
    return comments


def comment_blocks(path: Path, text: str | None = None) -> list[tuple[int, int, int]]:
    """(first narration line, narration lines, last line) of each block with more than one."""
    text = path.read_text(errors="replace") if text is None else text
    comments = comment_map(path, text)
    blocks: list[tuple[int, int, int]] = []
    start, length, last = 0, 0, 0
    for number in sorted(comments):
        if not NEUTRAL.search(comments[number].strip()):
            start, length = (start, length + 1) if length else (number, 1)
        last = number if length else last
        if number + 1 not in comments:
            if length > 1 and number <= len(text.splitlines()):
                blocks.append((start, length, last))
            length = 0
    return blocks


def block_hits(name: str, path: Path, text: str) -> list[str]:
    return [
        f"{name}:{start} holds a {length}-line comment block"
        for start, length, _ in comment_blocks(path, text)
    ]


COMMENT_HEADER = (
    "HE-COMMENT-LINES: Code comments are none by default: fix each block below at its cause, "
    "so that naming, types, structure or a test carry the meaning, then delete the block; "
    "keep one terse line of why only where they cannot carry a needed non-obvious constraint. "
    "A file that a tool writes passes when .gitattributes marks it linguist-generated by its exact path or a .g.dart, .gr.dart or .freezed.dart suffix. "
    "Never suppress it."
)


def comment_refusal(found: list[str]) -> str:
    return f"{COMMENT_HEADER} " + "; ".join(found)


def validate_comments(root: Path, base: str | None) -> None:
    base = base or default_branch_point(root) or "HEAD"
    names = changed_files(root, base)
    if names is None:
        raise ValueError(
            "Cannot verify comment scope; fetch or supply a valid Git --base"
        )
    sources = sorted(
        name
        for name in names
        if Path(name).suffix in HASH | SLASH
        and not name.startswith(".agents/")
        and (root / name).is_file()
        and not (root / name).is_symlink()
    )
    skipped = generated_sources(root, sources)
    found = [
        hit
        for name in sources
        if name not in skipped
        for hit in block_hits(
            name, root / name, (root / name).read_text(errors="replace")
        )
    ]
    if found:
        raise ValueError(comment_refusal(found))


PYTHON_OFF = (
    r"#\s*((?:(?:ruff|flake8)\s*:\s*)?(?i:noqa)|type:\s*ignore|pyrefly:\s*ignore"
    r"|pyright:\s*ignore|pyre-(?:ignore|fixme)|pylint:\s*disable"
    r"|ruff:\s*(?:file-ignore|ignore|disable)\["
    r"|(?:ruff:\s*)?isort:\s*(?:skip_file|skip|off)\b|fmt:\s*(?:off|skip)\b|yapf:\s*disable\b)|\b(pytest\.)?mark\.(skip(if)?|xfail)\b|pytest\.(skip|xfail)\("
    r"|\bunittest\.([Ss]kip\w*|expectedFailure)\b|\bskipTest\(|\bimportorskip\("
    r"|^\s*@skip(If|Unless)?\(|^__test__\s*=\s*False\b|\braise\s+SkipTest\b"
    r"|^\s*from\s+pytest\s+import\s[^#]*?\b(skip|xfail|importorskip)\b"
)
SCRIPT_OFF = (
    r"eslint-disable|@ts-(ignore|expect-error|nocheck)|biome-ignore|deno-(?:lint|fmt|coverage)-ignore(?:-(?:file|start|stop))?"
    r"|(?:^\s*(?:\*(?=\s))?\s*|(?://|/\*+(?:\s+\*(?=\s))?)\s*)fallow-override-threshold-next-line\b[\s,]+max(?:Cyclomatic|Cognitive|Crap|UnitSize)\s*="
    r"|\b(it|test|describe|suite)(?:\.(?:concurrent|sequential|shuffle))*\.(skip|ignore|only|fixme|todo|fail|failing|fails|if|runIf)(If)?(?:[.(]|\b)"
    r"|\bDeno\.test\.(?:ignore|only)\b|\b(xit|xtest|xdescribe|fit|fdescribe)\("
)
DART_OFF = r"//\s*ignore(_for_file)?:|@Skip\("
SWIFT_OFF = (
    r"swift-format-ignore|\bXCTSkip|<(Skipped|Selected)Tests>"
    r'|"(skipped|selected)Tests"|\bskipped\s*=\s*"YES"|\.enabled\(if:\s*false\)'
)
RUST_OFF = (
    r"#\s*!?\s*\[\s*(?:allow|expect)\s*\(|#\s*!?\s*\[\s*ignore\b"
    r"|\brustfmt\s*::\s*skip\b"
)
SWITCH_OFF_FORMS = {
    **dict.fromkeys(JAVASCRIPT, SCRIPT_OFF),
    **dict.fromkeys((".swift", ".xcscheme", ".xctestplan"), SWIFT_OFF),
    ".py": PYTHON_OFF,
    ".dart": DART_OFF,
    ".rs": RUST_OFF,
}
TEST_OFF = {
    ".dart": r"\b(skip|solo):(?=\s*(?!false\b)\S)",
    **dict.fromkeys(JAVASCRIPT, r"\bskip:\s*(true\b|['\"`])|\bonly:\s*true\b"),
}
SWITCH_OFF_WORDS = {
    **dict.fromkeys(
        JAVASCRIPT,
        ("disable", "ignore", "@ts-", "fallow-override", "skip", "only", "fixme")
        + ("todo", ".fail", ".if", ".runif", "xit(", "xtest(", "xdescribe(")
        + ("fit(", "fdescribe("),
    ),
    ".py": ("noqa", "ignore", "fixme", "disable", "isort:", "fmt:", "skip", "xfail")
    + ("expectedfailure", "pragma:", "__test__"),
    ".dart": ("ignore", "skip", "solo:"),
}
SECURITY_OFF = re.compile(
    r"\bno(semgrep|sem)\b|gitleaks:allow|jscpd:ignore|fallow-ignore"
    r"|shellcheck\s+(?:[\w-]+=\S+\s+)*(?:(?:disable|shell)=|source=\S*)|zizmor:\s*ignore|coverage:ignore-",
    re.IGNORECASE,
)
SECURITY_WORDS = ("nosem", "gitleaks:allow", "ignore", "shellcheck")
RAW_OFF = {
    ".py": re.compile(
        r"#\s*(?:pragma:\s*no cover|(?:(?:ruff|flake8)\s*:\s*)?(?i:noqa)"
        r"|pyre-(?:ignore|fixme)|type:\s*ignore"
        r"|(?:ruff:\s*)?isort:\s*(?:skip_file|skip|off)\b)"
    ),
    ".dart": re.compile(r"//\s*dart-decimate-ignore-(?:next-line(?![\w-])|file\b)"),
    **dict.fromkeys(JAVASCRIPT, re.compile(r"(/\*|//)\s*(istanbul|c8|v8) ignore")),
}
RETRY_WORDS = ("retry", "Retry", "retries", "rerun", "flaky")
SCAN_IGNORES = {".gitleaksignore", ".semgrepignore", ".gitleaks.toml"}


def disabled_traits(text: str) -> set[int]:
    """Lines of `.disabled(` inside @Test(...) and @Suite(...), however the formatter wraps them."""
    lines = set()
    for attribute in TEST_ATTRIBUTE.finditer(text):
        depth, end = 1, attribute.end()
        while end < len(text) and depth:
            if text[end] == '"':
                end = string_end(text, end + 1, '"', False, True)
                continue
            depth += (text[end] == "(") - (text[end] == ")")
            end += 1
        span = STRING_LITERAL.sub(
            lambda string: " " * len(string[0]), text[attribute.start() : end]
        )
        lines |= {
            text.count("\n", 0, attribute.start() + hit.start()) + 1
            for hit in DISABLED_CALL.finditer(span)
        }
    return lines


def disabled_classes(root: Path, name: str, added: list[tuple[int, str]]) -> list[str]:
    """Indented `__test__ = False` marks whose class body holds a test function."""
    marks = [
        n
        for n, t in added
        if "__test__" in t
        and t[:1] in (" ", "\t")
        and "".join(t.split()) == "__test__=False"
    ]
    if not marks:
        return []
    lines = (root / name).read_text(errors="replace").splitlines()
    found = []
    for number in marks:
        indent = len(lines[number - 1]) - len(lines[number - 1].lstrip())
        head = number - 2
        while head >= 0 and (
            not lines[head].strip()
            or len(lines[head]) - len(lines[head].lstrip()) >= indent
        ):
            head -= 1
        if head < 0 or not lines[head].lstrip().startswith("class "):
            continue
        size = len(lines[head]) - len(lines[head].lstrip())
        body = []
        for line in lines[head + 1 :]:
            if line.strip() and len(line) - len(line.lstrip()) <= size:
                break
            body.append(line.strip())
        if any(line.startswith(("def test", "async def test")) for line in body):
            found.append(f"{name}:{number} adds '__test__ = False'")
    return found


def off_hit(pattern: re.Pattern[str], text: str, in_test: bool) -> re.Match[str] | None:
    """The first match, leaving out a skip name used as a bare value outside a test file."""
    for hit in pattern.finditer(text):
        bare = pattern.pattern == SCRIPT_OFF and hit[2] and hit[0][-1:] not in "(."
        if in_test or not bare:
            return hit
    return None


def marks_in_file(
    root: Path, name: str, added: list[tuple[int, str]], verb: str = "adds"
) -> list[str]:
    """Switch-offs that only the whole file shows: Swift traits, Python classes, and Deno test skips."""
    if name.endswith(".py") and (root / name).is_file():
        return (
            disabled_classes(root, name, added)
            if any("__test__" in t for _, t in added)
            else []
        )
    if name.endswith(".swift") and (root / name).is_file():
        traits = disabled_traits((root / name).read_text(errors="replace"))
        return [f"{name}:{n} {verb} '.disabled('" for n, _ in added if n in traits]
    if Path(name).suffix in JAVASCRIPT:
        from deno_setup import deno_test_switch_offs

        return deno_test_switch_offs(root, name, added, verb)
    return []


def switch_off_form(name: str) -> str | None:
    return SWITCH_OFF_FORMS.get(Path(name).suffix)


def pattern_switch_offs(
    root: Path, name: str, lines: list[tuple[int, str]], verb: str
) -> list[str]:
    """Suppressions, skips and focus marks in the lines of one source file."""
    if (form := switch_off_form(name)) is None:
        return []
    pattern = re.compile(form)
    in_test = is_test_path(PurePosixPath(name))
    tested = in_test and TEST_OFF.get(Path(name).suffix)

    def off(text: str) -> re.Match[str] | None:
        return off_hit(pattern, text, in_test) or (
            re.search(tested, text) if tested else None
        )

    raw = RAW_OFF.get(Path(name).suffix)
    code = literal_free_lines(root, name)
    wrapped: list[str] = []
    if name.endswith(".rs"):
        from rust_switch_offs import rust_cfg_attr_hits

        wrapped = rust_cfg_attr_hits(root, name, lines, verb)
    found = []

    def masked(number: int, text: str) -> re.Match[str] | None:
        first = off(text)
        return first and off(code(number, text, text[: first.start()]))

    for number, text in lines:
        if hit := (raw.search(text) if raw else None) or masked(number, text):
            found.append(f"{name}:{number} {verb} {hit[0].strip()!r}")
    from deno_test_guards import dedup_switch_offs as dedup

    return found + wrapped + dedup(found, marks_in_file(root, name, lines, verb))


SWITCH_OFF_HEADER = (
    "HE-NO-SWITCH-OFF: A change must not switch a check off: fix the cause instead of "
    "suppressing, skipping, retrying or deleting the check. A file that a tool writes "
    "passes when .gitattributes marks it linguist-generated by its exact path or a "
    ".g.dart, .gr.dart or .freezed.dart suffix."
)


def switch_off_refusal(found: list[str]) -> str:
    return f"{SWITCH_OFF_HEADER} " + "; ".join(found)


def diff_base(root: Path, base: str) -> tuple[str, bool]:
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "HEAD"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if (base == "HEAD" and head.returncode == 1) or ALL_ZERO_OBJECT_ID.fullmatch(base):
        return initial_point(root)
    return base, False


def header_path(text: str) -> str:
    """Git ends a name holding a space with a tab and C-quotes unusual names."""
    text = text.removesuffix("\t")
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = codecs.escape_decode(text[1:-1].encode())[0].decode(errors="replace")
    return text[2:]


DIFF = (
    "git",
    "-c",
    "core.quotepath=off",
    "diff",
    "-U0",
    "--no-color",
    "--no-ext-diff",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


QUOTED_DIFF = re.compile(r'^diff --git ("a/(?:\\.|[^"\\])*") ("b/(?:\\.|[^"\\])*")$')


def _unquote_path(token: str) -> str:
    if len(token) > 1 and token[0] == token[-1] == '"':
        return codecs.escape_decode(token[1:-1].encode())[0].decode(errors="replace")
    return token


type ChangedLines = tuple[
    dict[str, list[tuple[int, str]]], dict[str, list[tuple[int, str]]]
]


def _diff_header_paths(line: str) -> tuple[str, ...]:
    if line.startswith(("rename from ", "rename to ")):
        return (_unquote_path(line.split(" ", 2)[2]),)
    if quoted := QUOTED_DIFF.match(line):
        return (header_path(quoted[1]), header_path(quoted[2]))
    if not line.startswith("diff --git a/"):
        return ()
    rest = line.removeprefix("diff --git a/")
    half = (len(rest) - 3) // 2
    same = len(rest) >= 5 and len(rest) % 2 == 1 and rest[half : half + 3] == " b/"
    return (rest[:half],) if same and rest[:half] == rest[half + 3 :] else ()


def _note_gone(
    line: str, header: tuple[str, ...], gone: dict[str, str], born: set[str] | None
) -> None:
    if line.startswith("deleted file mode ") and header:
        gone[header[0]] = ""
    elif line.startswith("new file mode ") and header and born is not None:
        born.add(header[-1])
    elif line.startswith("rename from "):
        gone[_unquote_path(line[12:])] = ""
    elif line.startswith("rename to ") and gone:
        gone[next(reversed(gone))] = _unquote_path(line[10:])


def changed_lines(
    diff: str,
    joins: dict[str, list[int]] | None = None,
    files: set[str] | None = None,
    gone: dict[str, str] | None = None,
    born: set[str] | None = None,
) -> ChangedLines:
    """Added and removed (line number, text) pairs per file of a zero-context diff; `gone` maps each path the diff deletes to "" and each path it renames to its new path, and `born` gets each path the diff adds."""
    added: dict[str, list[tuple[int, str]]] = {}
    removed: dict[str, list[tuple[int, str]]] = {}
    name, old, new, in_hunk = "", 0, 0, False
    header: tuple[str, ...] = ()
    for line in diff.splitlines():
        hunk = DIFF_HUNK_HEADER.match(line)
        if line.startswith("diff --git "):
            in_hunk = False
            header = _diff_header_paths(line) if gone is not None else header
        elif hunk:
            old, new, in_hunk = int(hunk[1]), int(hunk[2]), True
            if joins is not None and hunk[3] == "0":
                joins.setdefault(name, []).extend([new, new + 1] if new else [1])
        elif in_hunk and line[:1] == "+":
            added.setdefault(name, []).append((new, line[1:]))
            new += 1
        elif in_hunk and line[:1] == "-":
            removed.setdefault(name, []).append((old, line[1:]))
            old += 1
        elif (
            not in_hunk
            and line.startswith(("+++ ", "--- "))
            and line[4:] != "/dev/null"
        ):
            name = header_path(line[4:])
        elif not in_hunk and gone is not None:
            _note_gone(line, header, gone, born)
        if files is not None and not in_hunk:
            files.update(_diff_header_paths(line))
    return added, removed


def diff_lines(
    root: Path,
    base: str,
    joins: dict[str, list[int]] | None = None,
    files: set[str] | None = None,
    gone: dict[str, str] | None = None,
    home_files: set[str] | None = None,
) -> ChangedLines:
    """Added and removed (line number, text) pairs per file; untracked files count as added."""
    diff = subprocess.check_output(
        [*DIFF, "-M", base, "--", *left_out()], cwd=root, text=True, errors="replace"
    )
    added, removed = changed_lines(diff, joins, files, gone)
    if home_files is not None:
        home_files.update(map(header_path, home_diff_headers(diff)))
    others = [*GIT_LISTING, "ls-files", "--others", "--exclude-standard", "-z"]
    untracked = subprocess.check_output([*others, *left_out()], cwd=root, text=True)
    for other in filter(None, untracked.split("\0")):
        if files is not None:
            files.add(other)
        if (root / other).is_symlink():
            text = os.readlink(root / other)
            added[other] = [(1, text)]
        elif (root / other).is_file():
            text = (root / other).read_text(errors="replace")
            added[other] = list(enumerate(text.splitlines(), 1))
        else:
            continue
        if home_files is not None and has_home_root(text):
            home_files.add(other)
    return added, removed


def entry_file(root: Path, name: str, names: set[str]) -> bool:
    """A file of ignore entries that every line refuses; a regular root .gitleaksignore is judged by the full check's scan instead."""
    return PurePosixPath(name).name in names and (
        name != ".gitleaksignore" or (root / name).is_symlink()
    )


SHELLCHECK_FIX = "read the file without a dynamic `source`"


def followed_source(root: Path, name: str, marker: str) -> bool:
    """A shellcheck directive that hides nothing: no `disable=` or `shell=` key, and every `source=` names a file in the project, which shellcheck then reads; /dev/null and a missing path hide the finding."""
    keys = DIRECTIVE_PAIR.findall(marker)
    if any(key in {"disable", "shell"} for key, _ in keys):
        return False
    sources = [value for key, value in keys if key == "source"]
    return bool(sources) and all(
        any(
            (base / value).is_file()
            for base in (root / PurePosixPath(name).parent, root)
        )
        for value in sources
    )


def security_hits(
    root: Path,
    name: str,
    lines: list[tuple[int, str]],
    verb: str,
    entries: bool,
) -> list[str]:
    """Inline markers, ignore entries and test retries in the lines of one file; entries marks a file of ignore entries."""
    found: list[str] = []
    for number, text in lines:
        entry = text.strip()
        if (hit := SECURITY_OFF.search(text)) and not followed_source(
            root, name, hit[0]
        ):
            fix = (
                f"; {SHELLCHECK_FIX}"
                if "shellcheck" in hit[0] and "disable=" not in hit[0]
                else ""
            )
            if PurePosixPath(name).name == "gradlew":
                fix += "; Gradle generates this wrapper: mark its exact path `<path> linguist-generated=true` in .gitattributes"
            found.append(f"{name}:{number} {verb} {hit[0]!r}{fix}")
        elif entries and entry and not entry.startswith("#"):
            found.append(f"{name}:{number} {verb} {entry!r}")
        elif any(word in text for word in RETRY_WORDS):
            from retry_forms import retry_form, table_retry

            if form := retry_form(name, text) or table_retry(root / name, number, text):
                found.append(f"{name}:{number} {verb} {form!r}")
    return found


def security_switch_offs(
    root: Path, added: dict[str, list[tuple[int, str]]]
) -> list[str]:
    names = sorted(name for name in added if not name.startswith(UNOWNED))
    skipped = generated_sources(root, names)
    skipped |= record_skip(root) if RECORD in names else set()
    found = [
        hit
        for name in names
        if name not in skipped
        for hit in security_hits(
            root, name, added[name], "adds", entry_file(root, name, SCAN_IGNORES)
        )
    ]
    for name in names:
        if hard_eng_workflow(name, root) and (root / name).is_file():
            found += workflow_hits(name, (root / name).read_text(), root)
    return found


def ui_candidate(name: str, text: str) -> bool:
    if PurePosixPath(name).name == "DESIGN.md":
        return any(m in text for m in ("Weight", "weight", "--text-"))
    web = name.endswith(UI_SUFFIXES[:-1])
    return (
        ("transition" in text and "all" in text)
        or any(mark in text for mark in UI_MARKS + (FONT_MARKS if web else ()))
        or (name.endswith((".tsx", ".jsx")) and "key" in text)
        or (web and bool(UI_TOKEN_MARK.search(text)))
    )


def ui_source_check(root: Path, added: dict[str, list[tuple[int, str]]]) -> None:
    marked = {
        name: [(n, t) for n, t in lines if ui_candidate(name, t)]
        for name, lines in added.items()
        if name.endswith(UI_SUFFIXES) or PurePosixPath(name).name == "DESIGN.md"
    }
    if candidates := {name: lines for name, lines in marked.items() if lines}:
        from ui_rules import ui_findings

        if found := ui_findings(root, candidates):
            raise ValueError(
                "HE-UI-SOURCE: Added UI lines must hold no transition on every property, "
                "no colour literal outside a theme or token file and no undefined Tailwind theme token. "
                + "; ".join(found)
            )
    dragged = {
        name: hits
        for name, lines in added.items()
        if name.endswith(UI_SUFFIXES)
        and (hits := [(n, t) for n, t in lines if any(m in t for m in DRAG_MARKS)])
    }
    if dragged:
        from ui_drag import drag_findings

        if found := drag_findings(root, dragged):
            raise ValueError(
                "HE-UI-SOURCE: Added drag code must use a maintained drag library, "
                "and no list or item may trap page scrolling. " + "; ".join(found)
            )
    if platform := [name for name in added if name.endswith(FLUTTER_PLATFORM_FILES)]:
        from flutter_renderer import impeller_check

        impeller_check(root, platform)


def scoped_names(
    added: dict[str, list[tuple[int, str]]], removed: dict[str, list[tuple[int, str]]]
) -> list[str]:
    return sorted(
        name
        for name in added.keys() | removed.keys()
        if not name.startswith(UNOWNED) and switch_off_form(name) is not None
    )


IMPORT = re.compile(r"^\s*(import|from|export|use)\b|\brequire\(")


def import_or_empty(text: str) -> bool:
    """A line with no text, or an import line that names no test (a Swift `@testable` prefix aside)."""
    if any(mark in text for mark in (".spec", ".test", "_test", " test_", "Test")):
        return not text.strip()
    return not text.strip() or bool(IMPORT.search(text.replace("@testable ", "", 1)))


def assertion_lines(name: str, lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    if name.endswith(".py"):
        return [
            (n, text)
            for n, text in lines
            if "assert" in text
            and ("#" not in text or not text.lstrip().startswith("#"))
        ]
    return [
        (n, text)
        for n, text in lines
        if (
            "assert" in text
            or "expect(" in text
            or "XCTAssert" in text
            or "#require(" in text
        )
        and ("//" not in text or not text.lstrip().startswith("//"))
    ]


def assertion_balance(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    removed: dict[str, list[tuple[int, str]]],
    skipped: set[str],
    base: str,
    gone: dict[str, str],
) -> tuple[dict[str, str | None], int]:
    tests = [
        name
        for name in scoped_names(added, removed)
        if name not in skipped and is_test_path(PurePosixPath(name))
    ]
    gained = dropped = 0
    for name in tests:
        gained += len(assertion_lines(name, added.get(name, [])))
        dropped += len(assertion_lines(name, removed.get(name, [])))
    if dropped <= gained:
        return {}, gained
    from removed_tests import (
        judged_tests,
        lost_assertions,
        package_removals,
        recorded_removals,
        removed_blocks,
        removed_files,
        retired_names,
    )

    covered = removed_files(root, added)
    blocks = [
        (name, b)
        for name in tests
        if name not in covered
        for b in removed_blocks(removed.get(name, []))
    ]
    judged = judged_tests(blocks, recorded_removals(added))
    retired: tuple[set[str], set[str]] = (set(), set())
    lost = lost_assertions(blocks, judged, retired)
    if len(lost) > gained and (retired := retired_names(root, removed))[0]:
        lost = lost_assertions(blocks, judged, retired)
    if len(lost) > gained and (excused := package_removals(root, removed, gone, base)):
        blocks = [(name, block) for name, block in blocks if name not in excused]
        judged = [test for test in judged if test[0] not in excused]
        lost = lost_assertions(blocks, judged, retired)
    return lost, gained


def flutter_changed(root: Path, names: list[str]) -> bool:
    if not any(name.endswith((".dart", ".arb")) for name in names):
        return False
    from flutter_screens import screen_files

    return bool(screen_files(root, names))


def text_walls_check(
    root: Path,
    point: str,
    joins: dict[str, list[int]],
    added: dict[str, list[tuple[int, str]]],
    removed: dict[str, list[tuple[int, str]]],
) -> None:
    names = [*joins, *added, *removed]
    if any(name.endswith(WALL_SUFFIXES) for name in names) or flutter_changed(
        root, names
    ):
        from text_walls import wall_check

        wall_check(root, added, removed, joins, point)


def added_switch_offs(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    names: list[str],
    skipped: set[str],
    removed: dict[str, list[tuple[int, str]]] | None = None,
    base: str | None = None,
) -> list[str]:
    from pbt_guards import pbt_added_hits

    found = security_switch_offs(root, added) + pbt_added_hits(
        root, added, removed, base, skipped
    )
    for name in names:
        if name not in skipped:
            found += pattern_switch_offs(root, name, added.get(name, []), "adds")
    return found


class RuleFindings(ValueError):
    """Rule findings of a change, with the changed paths that the check still needs."""

    def __init__(self, entries: list[str], changed: set[str]) -> None:
        super().__init__("\n".join(entries))
        self.entries = entries
        self.changed = changed


def validate_rules(
    root: Path,
    base: str | None,
    screens: bool = True,
    full: bool = False,
    stage: str | None = None,
    hold: bool = False,
) -> set[str]:
    """The full check leaves changed-line findings to the whole-project pass, which holds them all, so one run lists everything; `hold` lets a static run list each rule group too (#1893); the local Complete check adds a failed UI evidence step to those findings (#944)."""
    if not full and not hold:
        validate_comments(root, base)
    in_ci = os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI")
    if not (full and screens and stage == "Complete" and not in_ci):
        return validate_suppressions(root, base, screens, full, hold)
    from local_ui_proof import local_ui_proof_problem

    found: list[str] = []
    try:
        changed_names = validate_suppressions(root, base, screens, full)
    except RuleFindings as findings:
        changed_names, found = findings.changed, list(findings.entries)
    if problem := local_ui_proof_problem(root, base, changed_names):
        found.append(f"UI evidence: {problem}")
    if found:
        raise RuleFindings(found, changed_names)
    return changed_names


def validate_suppressions(
    root: Path,
    base: str | None,
    screens: bool = True,
    full: bool = False,
    hold: bool = False,
) -> set[str]:
    joins: dict[str, list[int]] = {}
    files: set[str] = set()
    gone: dict[str, str] = {}
    home_files: set[str] = set()
    try:
        point, empty = diff_base(root, base or default_branch_point(root) or "HEAD")
        diff_point = point
        added, removed = diff_lines(root, point, joins, files, gone, home_files)
    except subprocess.CalledProcessError as error:
        raise ValueError(
            "Cannot verify suppression scope; fetch or supply a valid Git --base"
        ) from error
    names = scoped_names(added, removed)
    skipped = generated_sources(root, names)
    skipped |= record_skip(root) if RECORD in {*added, *removed} else set()
    lost, gained = assertion_balance(root, added, removed, skipped, point, gone)
    found = (
        [] if full else added_switch_offs(root, added, names, skipped, removed, point)
    )
    if len(lost) > gained and base:
        from removed_tests import whole_branch_balance

        if whole := whole_branch_balance(root, point):
            point, lost, gained = whole
    if len(lost) > gained:
        tests = "; ".join(dict.fromkeys(filter(None, lost.values())))
        found.append(
            f"tests lose {len(lost) - gained} assertion lines net "
            f"({len(lost)} removed, {gained} added) since {point[:12]}; "
            f"removed at {', '.join(lost)}. "
            + (f"Lost tests (path :: name): {tests}. " if tests else "")
            + "To remove a whole test, add `Removed test: <path> :: <test name> :: "
            "<what still proves it or why it is unneeded>` to the plan; the test name "
            "is the function name for a Python test or for a helper with assertions, "
            "and the text between the quotes for it(), test() and testWidgets(). For a "
            "test file gone at the head, add `Removed test file: <path> :: <what still "
            "proves it or why it is unneeded>`; it covers every test and helper in "
            "that file, and a file that still exists gets no cover. An assertion in a "
            "test that stays must stay or get an equal check"
        )
    changed = files | added.keys() | removed.keys()
    refusals = [switch_off_refusal(found)] if found else []
    if "DESIGN.md" in changed and not empty:
        from design_change import edit_refusals

        refusals += edit_refusals(root, changed, diff_point)
    if any(added.values()):
        from secret_text import one_piece_keys, private_text

        refusals += one_piece_keys(added, UNOWNED)
        refusals += private_text(root, added, removed, home_files, point)
    if full:
        from whole_project import RuleTimes, whole_blocks

        renames, times = {new: old for old, new in gone.items() if new}, RuleTimes()
        refusals += whole_blocks(
            root, changed, added, diff_point, removed, renames, times=times
        )
        print(times.line(), flush=True)
    hold = hold or full
    if refusals and not hold:
        raise RuleFindings(refusals, changed)
    from changed_scans import quick_rules

    checks: list[Callable[[], object]] = (
        [] if full else quick_rules(root, added, removed, changed, point)
    )
    if not empty:
        checks += [
            lambda: ui_source_check(root, added),
            lambda: instruction_lint(root, added, changed),
            lambda: screens and text_walls_check(root, point, joins, added, removed),
        ]
    late_checks(changed, hold, checks, refusals)
    return changed


def late_checks(
    changed: set[str],
    hold: bool,
    checks: list[Callable[[], object]],
    found: list[str],
) -> None:
    """The quick check stops at the first refusal; the full and the static check (`hold`) run every check and raise their refusals, after the earlier ones in `found`, together as rule findings, which wait for the gates (#944)."""
    for run in checks:
        try:
            run()
        except ValueError as error:
            if not hold:
                raise
            found.append(str(error))
    if found:
        raise RuleFindings(found, changed)
