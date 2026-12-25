"""HE-NO-TEXT-WALLS: the Dart files and the message catalog that hold the screen text of a Flutter package."""

import json
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from dart_imports import DartPending

GUIDELINES = (
    "textContrastGuideline",
    "labeledTapTargetGuideline",
    "iOSTapTargetGuideline",
    "androidTapTargetGuideline",
)
ARB_DIRECTORY = re.compile(r"(?m)^arb-dir:\s*(\S+)")
ARB_TEMPLATE = re.compile(r"(?m)^template-arb-file:\s*(\S+)")
FLUTTER_SDK = re.compile(r"sdk:\s*flutter")
_DART_STARTS = ("import ", "import'", 'import"', "export ", "export'", 'export"')
_DART_QUOTES = ("'", '"', "r'", 'r"', "/*")


def load_manifest_names(
    root: Path,
    paths: Iterable[str],
    fetch: Callable[[str], str | None] | None = None,
) -> dict[str, str | None]:
    """Read and parse each distinct pubspec path once for a revision."""
    raws = [
        (
            rel,
            (
                (root / rel).read_text(errors="replace")
                if (root / rel).is_file()
                else None
            )
            if fetch is None
            else fetch(rel),
        )
        for rel in dict.fromkeys(paths)
    ]
    if not any(raw is not None for _, raw in raws):
        return {rel: None for rel, _ in raws}
    from dart_pubspec import parse_pubspec_name

    return {
        rel: (None if raw is None else parse_pubspec_name(root, raw))
        for rel, raw in raws
    }


def _resolve_pending_wave(
    root: Path,
    unresolved: list[tuple[int, "DartPending"]],
    names: dict[str, str | None],
    depth: int,
    out: list["tuple[bool, bool] | DartPending"],
    is_theme: Callable[[str], bool],
    fetch: Callable[[str], str | None] | None,
) -> list[tuple[int, "DartPending"]]:
    from dart_imports import finish_dart_pending

    wave = [
        item.pubspecs[depth]
        for _, item in unresolved
        if depth < len(item.pubspecs) and item.pubspecs[depth] not in names
    ]
    if wave:
        names.update(load_manifest_names(root, wave, fetch))
    still: list[tuple[int, DartPending]] = []
    for idx, item in unresolved:
        settled = depth + 1 >= len(item.pubspecs) or (
            depth < len(item.pubspecs) and names.get(item.pubspecs[depth]) is not None
        )
        if settled:
            out[idx] = finish_dart_pending(item, names, is_theme)
        else:
            still.append((idx, item))
    return still


def resolve_dart_pending(
    root: Path,
    staged: Sequence["tuple[bool, bool] | DartPending"],
    is_theme: Callable[[str], bool],
    fetch: Callable[[str], str | None] | None = None,
) -> list[tuple[bool, bool]]:
    """Finish deferred Dart checks by gathering required manifests innermost-first."""
    out: list[tuple[bool, bool] | DartPending] = list(staged)
    unresolved = [
        (idx, item) for idx, item in enumerate(out) if not isinstance(item, tuple)
    ]
    names: dict[str, str | None] = {}
    depth = 0
    while unresolved:
        unresolved = _resolve_pending_wave(
            root, unresolved, names, depth, out, is_theme, fetch
        )
        depth += 1
    return [item for item in out if isinstance(item, tuple)]


def _hunk_new_start(raw: str) -> int | None:
    after_plus = raw.partition("+")[2]
    num = after_plus.split(",", 1)[0].split(" ", 1)[0]
    return int(num) - 1 if num.isdigit() and int(num) > 0 else None


def _is_dart_cont_uri(body: str) -> bool:
    if (".dart'" not in body and '.dart"' not in body) or (
        ".dart'," in body or '.dart",' in body
    ):
        return False
    if body.startswith(("if ", "if(")) or (
        ")" in body and "(" not in body.partition(")")[0]
    ):
        tail = body.partition(")")[2].lstrip()
    else:
        tail = body
    return tail.startswith(_DART_QUOTES)


def _step_directive_line(code: str, cond_parens: int) -> tuple[bool | None, int]:
    if cond_parens > 0:
        cond_parens += code.count(")") - code.count("(")
        if cond_parens > 0:
            return None, cond_parens
        if cond_parens < 0 or not code.startswith(("if ", "if(")):
            return False, 0
        return None, 0
    if code.endswith(";"):
        return False, 0
    if code in {"import", "export"} or code.startswith(_DART_STARTS):
        return True, 0
    if code.startswith(("if ", "if(")):
        tail = code.partition(")")[2].lstrip()
        ok = ")" in code and (not tail or tail.startswith(_DART_QUOTES))
        return (None if ok else False), 0
    head, sep, tail = code.rpartition(")")
    if sep and (not tail.strip() or tail.lstrip().startswith(_DART_QUOTES)):
        depth = head.count(")") + 1 - head.count("(")
        return (None if depth > 0 else False), max(0, depth)
    return (None if code.startswith(_DART_QUOTES) else False), 0


def _in_directive_context(new_lines: list[str], idx: int) -> bool:
    cur = new_lines[idx].strip().split("//", 1)[0].rstrip()
    cond_parens = (
        1
        if not cur.startswith(("if ", "if("))
        and ")" in cur
        and "(" not in cur.partition(")")[0]
        else 0
    )
    for pos in range(idx - 1, -1, -1):
        line = new_lines[pos].strip()
        if not line or line.startswith(("//", "/*", "*")):
            continue
        code = line.split("//", 1)[0].rstrip()
        verdict, cond_parens = _step_directive_line(code, cond_parens)
        if verdict is not None:
            return verdict
    return False


def _skip_quoted(text: str, pos: int, length: int) -> int:
    quote, raw_str = text[pos], pos > 0 and text[pos - 1] == "r"
    pos += 1
    while pos < length and text[pos] != quote and text[pos] != "\n":
        if (
            not raw_str
            and text[pos] == "\\"
            and pos + 1 < length
            and text[pos + 1] != "\n"
        ):
            pos += 2
        else:
            pos += 1
    return pos + 1 if pos < length and text[pos] == quote else pos


def _skip_triple(
    text: str, pos: int, length: int, line: int, target_line: int
) -> tuple[int, int]:
    triple = text[pos : pos + 3]
    raw_str = pos > 0 and text[pos - 1] == "r"
    pos += 3
    while pos < length:
        ch = text[pos]
        if not raw_str and ch == "\\" and pos + 1 < length and text[pos + 1] != "\n":
            pos += 2
        elif text.startswith(triple, pos):
            return pos + 3, line
        else:
            pos += 1
            if ch == "\n":
                line += 1
                if line >= target_line:
                    return -1, line
    return -1, line


def _skip_header_span(
    text: str, pos: int, length: int, line: int, target_line: int
) -> tuple[int, int] | None:
    if text.startswith("//", pos):
        nl = text.find("\n", pos)
        return (-1, line) if nl < 0 else (nl + 1, line + 1)
    if text.startswith("/*", pos):
        from source_scan import comment_end

        end = comment_end(text, pos, ".dart")
        nxt = line + text.count("\n", pos, end)
        return (-1, line) if nxt >= target_line else (end, nxt)
    if text.startswith(("'''", '"""'), pos):
        return _skip_triple(text, pos, length, line, target_line)
    if text[pos] in {"'", '"'}:
        return _skip_quoted(text, pos, length), line
    return None


def _in_dart_header(text: str, target_line: int) -> bool:
    pos, line, parens, length = 0, 0, 0, len(text)
    while pos < length and line < target_line:
        if (
            span := _skip_header_span(text, pos, length, line, target_line)
        ) is not None:
            pos, line = span
            if pos < 0:
                return False
            continue
        ch = text[pos]
        if ch == "\n":
            line += 1
        elif ch == "{" and parens == 0:
            return False
        else:
            parens += (ch == "(") - (ch == ")" and parens > 0)
        pos += 1
    return line == target_line


def _plus_is_directive(
    body: str, text: str, lines_box: list[list[str] | None], new_idx: int | None
) -> bool:
    is_start = body.startswith(_DART_STARTS)
    if new_idx is None or (not is_start and not _is_dart_cont_uri(body)):
        return False
    if not _in_dart_header(text, new_idx):
        return False
    if is_start:
        return True
    if lines_box[0] is None:
        lines_box[0] = text.splitlines()
    new_lines = lines_box[0]
    return new_idx < len(new_lines) and _in_directive_context(new_lines, new_idx)


def _has_import_pair(patch: str, text: str) -> bool:
    lines_box: list[list[str] | None] = [None]
    new_idx: int | None = None
    has_minus = has_plus = False
    for raw in patch.splitlines():
        if raw.startswith("@@ "):
            new_idx = _hunk_new_start(raw)
        elif raw.startswith(("+++", "---", "\\")):
            continue
        elif raw[:1] == " ":
            if new_idx is not None:
                new_idx += 1
        elif raw[:1] == "-":
            body = raw[1:].lstrip()
            has_minus = (
                has_minus or body.startswith(_DART_STARTS) or _is_dart_cont_uri(body)
            )
        elif raw[:1] == "+":
            has_plus = has_plus or _plus_is_directive(
                raw[1:].lstrip(), text, lines_box, new_idx
            )
            if new_idx is not None:
                new_idx += 1
        if has_minus and has_plus:
            return True
    return False


def dart_import_visible(
    patch: str,
    text: str | None,
    path: PurePosixPath,
    renamed: bool,
    is_theme: Callable[[str], bool],
    defer_manifests: bool = False,
) -> "tuple[bool, bool] | DartPending | None":
    """Classify `(visible, dart_uri_only)` once when `patch` edits Dart import/export URI lines on both sides."""
    if text is None or renamed or "lib" not in path.parts:
        return None
    if not _has_import_pair(patch, text):
        return None
    from dart_imports import dart_patch_check

    return dart_patch_check(
        patch,
        text,
        path.as_posix(),
        is_theme,
        defer_manifests=defer_manifests,
    )


def flutter_packages(root: Path) -> list[str]:
    """The folder of each gates package with language dart and a Flutter pubspec, with a trailing slash."""
    try:
        packages = json.loads((root / "hard-eng.gates.json").read_text())["packages"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    found = []
    for package in packages if isinstance(packages, list) else []:
        if not isinstance(package, dict) or package.get("language") != "dart":
            continue
        folder = str(package.get("path", ".")).strip("/.")
        base = f"{folder}/" if folder else ""
        try:
            pubspec = (root / base / "pubspec.yaml").read_text()
        except OSError:
            continue
        if FLUTTER_SDK.search(pubspec):
            found.append(base)
    return found


def template_arb(root: Path, base: str) -> str:
    try:
        settings = (root / base / "l10n.yaml").read_text()
    except OSError:
        settings = ""
    folder = ARB_DIRECTORY.search(settings)
    template = ARB_TEMPLATE.search(settings)
    return f"{base}{(folder[1] if folder else 'lib/l10n').strip('/')}/{template[1] if template else 'app_en.arb'}"


def screen_files(root: Path, names: list[str]) -> list[str]:
    """The names that are Dart files under lib/ of a Flutter package, or its template ARB file."""
    if not any(name.endswith((".dart", ".arb")) for name in names):
        return []
    packages = flutter_packages(root)
    arbs = {template_arb(root, base) for base in packages}
    return [
        name
        for name in names
        if name in arbs
        or (
            name.endswith(".dart")
            and any(name.startswith(f"{b}lib/") for b in packages)
        )
    ]


def guideline_problem(root: Path, visible: list[str]) -> str | None:
    """Each changed Flutter screen file with widget code has a widget test that imports it by its package path and checks the four accessibility guidelines; every screen and guideline that lacks it is named."""
    from generated_marks import package_name
    from native_ui import is_dart_visible
    from ui_atomic import DART_IMPORT

    packages = flutter_packages(root)
    problems: list[str] = []
    for screen in screen_files(root, visible):
        if not screen.endswith(".dart") or not is_dart_visible(
            (root / screen).read_text(errors="replace")
        ):
            continue
        base = next(item for item in packages if screen.startswith(f"{item}lib/"))
        pubspec = (root / base / "pubspec.yaml").read_text(errors="replace")
        package = (
            f"package:{package_name(pubspec)}/{screen.removeprefix(f'{base}lib/')}"
        )
        covering = [
            text
            for path in sorted((root / base / "test").rglob("*_test.dart"))
            if "meetsGuideline" in (text := path.read_text(errors="replace"))
            and package in {uri for _, uri in DART_IMPORT.findall(text)}
        ]
        if not covering:
            problems.append(
                f"the Flutter screen {screen} changed, but no widget test imports it and calls meetsGuideline; add one"
            )
            continue
        problems += [
            f"the widget test for {screen} does not check {guideline}; add it with meetsGuideline"
            for guideline in GUIDELINES
            if not any(guideline in text for text in covering)
        ]
    if not problems:
        return None
    from ui_proof import Problem, problem_text

    return problem_text("the Flutter screens", [Problem("", p) for p in problems])
