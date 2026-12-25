"""How the assertion balance splits, names and excuses the tests that a change removes."""

import os
import re
import subprocess
from collections.abc import Collection, Iterator
from pathlib import Path, PurePosixPath

from comments import (
    IMPORT,
    assertion_balance,
    assertion_lines,
    diff_lines,
    scoped_names,
)
from gate_config import regular_file
from generated_marks import generated_sources, listing_names
from plans import _is_test as is_test_path
from plans import default_branch_point
from project_files import GIT_LISTING, PACKAGE_MANIFESTS
from source_scan import HASH, QUOTE_MARKS, SLASH, string_end

WORD = re.compile(r"[A-Za-z_]\w*")
WORD_RUN = re.compile(r"\w*")
KEYWORD_NAME = re.compile(
    r"\b(?:def|class|function|fn|struct|enum|trait|interface|mixin|extension)\s+(\w+)"
)
BINDING_WORDS = ("const", "let", "var", "final", "type")
DEFINED_LETTERS = frozenset("@acdfiops")
CALL_WORDS = {
    "D": ("Deno.test",),
    "d": ("describe",),
    "g": ("group",),
    "i": ("it",),
    "t": ("test", "testWidgets"),
}
START_LETTERS = DEFINED_LETTERS | set(CALL_WORDS) | {"G"}
TYPE_MODIFIERS = frozenset(
    {
        "final",
        "public",
        "private",
        "internal",
        "fileprivate",
        "open",
        "abstract",
        "sealed",
    }
)
SWIFT_MODIFIERS = frozenset({"private", "fileprivate", "internal", "public", "static"})
TYPE_WORDS = frozenset({"void", "int", "bool", "double", "num", "dynamic"})
HELPER_WORDS = (
    "export",
    "default",
    "async",
    "function",
    "func",
    "const",
    "let",
    "var",
    *SWIFT_MODIFIERS,
    *TYPE_WORDS,
)


SYNTAX = {"import", "from", "as", "export", "use", "require", "const", "let", "var"}
SCANNED_NAMES = 2
CODE_SUFFIXES = HASH | SLASH
CODE_ENDINGS = tuple(CODE_SUFFIXES)


def is_code(name: str) -> bool:
    if not name.endswith(CODE_ENDINGS):
        return False
    path = PurePosixPath(name)
    return path.suffix in CODE_SUFFIXES and not is_test_path(path)


def moved_code(name: str) -> bool:
    from basic_mode import SUFFIX_LABELS

    path = PurePosixPath(name)
    return (
        path.name not in PACKAGE_MANIFESTS
        and (path.suffix in CODE_SUFFIXES or path.suffix in SUFFIX_LABELS)
        and not is_test_path(path)
        and not name.endswith("_test.go")
    )


def removed_blocks(lines: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    blocks: list[list[tuple[int, str]]] = []
    for number, text in lines:
        if blocks and blocks[-1][-1][0] == number - 1:
            blocks[-1].append((number, text))
        else:
            blocks.append([(number, text)])
    return blocks


def retired_names(
    root: Path, removed: dict[str, list[tuple[int, str]]]
) -> tuple[set[str], set[str]]:
    code = [name for name in removed if is_code(name)]
    if not code:
        return set(), set()
    names = {
        word
        for name in code
        for _, text in removed[name]
        for word in defined_names(text)
    }
    modules = {
        word
        for name in code
        if not (root / name).exists()
        for word in WORD.findall(PurePosixPath(name).stem)
    }
    names |= modules
    if not names:
        return set(), set()
    scan = len(names) <= SCANNED_NAMES
    for name in listing_names(root):
        if not names:
            break
        if is_code(name) and regular_file(path := root / name):
            text = path.read_text(errors="replace")
            if scan:
                for word in names:
                    if word in text:
                        break
                else:
                    continue
            names.difference_update(WORD.findall(text))
            scan = len(names) <= SCANNED_NAMES
    return names, modules & names


def literal_end(text: str, at: int, quote: str) -> int | None:
    while at < len(text) and text[at] != "\n":
        if text[at] == quote:
            return at + 1
        if text[at] == "\\":
            if text[at + 1 : at + 2] in ("", "\n"):
                return None
            at += 1
        at += 1
    return None


def blank_literals(text: str) -> str:
    kept: list[str] = []
    copied = searched = 0
    while starts := [
        at for at in map(text.find, QUOTE_MARKS, [searched] * 3) if at != -1
    ]:
        start = min(starts)
        end = literal_end(text, start + 1, text[start])
        if end is None:
            searched = start + 1
            continue
        kept += [text[copied:start], " "]
        copied = searched = end
    return "".join([*kept, text[copied:]])


def run_end(text: str, at: int) -> int:
    run = WORD_RUN.match(text, at)
    return run.end() if run else at


def marked_name(text: str, at: int) -> tuple[str, int] | None:
    end = run_end(text, at)
    mark = space_end(text, end)
    if end > at and text[mark : mark + 1] in ("=", ":", ";", "<"):
        return text[at:end], mark
    return None


def type_run(text: str, start: int) -> tuple[int, list[int]]:
    at, size = start, len(text)
    commas: list[int] = []
    while at < size:
        if text[at].isalnum() or text[at] in "_<>?[]":
            at += 1
        elif text[at] == ",":
            end = space_end(text, at + 1)
            if end > at + 1:
                commas.append(end)
            at = end
        else:
            break
    return at, commas


def binding_name(text: str) -> tuple[str, int] | None:
    at = space_end(text, 6) if text.startswith("export") and text[6:7].isspace() else 0
    word = next((word for word in BINDING_WORDS if text.startswith(word, at)), "")
    at += len(word)
    if not word or not text[at : at + 1].isspace():
        return None
    start = space_end(text, at)
    end, commas = type_run(text, start)
    spaced = end > start and text[end : end + 1].isspace()
    starts = [space_end(text, end)] if spaced else []
    for name_at in [*starts, *reversed(commas), start]:
        if (found := marked_name(text, name_at)) is not None:
            return found
    return None


def assigned_name(text: str, end: int) -> tuple[str, int] | None:
    at = space_end(text, end)
    if text[at : at + 1] == ":":
        at = text.find("=", at)
    if at != -1 and text[at : at + 1] == "=" and text[at + 1 : at + 2] != "=":
        return text[:end], at + 1
    return None


def braced_name(text: str, end: int) -> tuple[str, int] | None:
    at = space_end(text, end)
    if not text.startswith("()", at):
        return None
    at = space_end(text, at + 2)
    return (text[:end], at + 1) if text[at : at + 1] == "{" else None


def declared_name(text: str) -> tuple[str, int] | None:
    if not ("a" <= text[0] <= "z" or "A" <= text[0] <= "Z" or text[0] == "_"):
        return None
    at, size = 1, len(text)
    while at < size and (text[at].isalnum() or text[at] in "_<>?,[] "):
        at += 1
    space = at if text[at : at + 1].isspace() else text.rfind(" ", 1, at)
    while space != -1:
        end = run_end(text, space + 1)
        mark = space_end(text, end)
        if end > space + 1 and text[mark : mark + 1] == "(":
            return text[space + 1 : end], mark + 1
        space = text.rfind(" ", 1, space)
    return None


def leading_name(text: str) -> tuple[str, int] | None:
    if text[0] in "eclvft" and (found := binding_name(text)) is not None:
        return found
    end = run_end(text, 0)
    if end and (found := assigned_name(text, end) or braced_name(text, end)):
        return found
    return declared_name(text)


def defined_names(text: str) -> list[str]:
    if "'" in text or '"' in text or "`" in text:
        text = blank_literals(text)
    first = text[:1]
    if (
        (first.isalnum() or first == "_")
        and not KEYWORD_NAME.match(text)
        and (found := leading_name(text)) is not None
    ):
        return [found[0], *KEYWORD_NAME.findall(text, found[1])]
    return KEYWORD_NAME.findall(text)


def space_end(text: str, start: int) -> int:
    return len(text) - len(text[start:].lstrip())


def word_end(text: str, start: int) -> int:
    end = start
    while end < len(text) and (text[end].isalnum() or text[end] == "_"):
        end += 1
    return end


def after_word(text: str, start: int, words: Collection[str]) -> int | None:
    end = word_end(text, start)
    if text[start:end] in words and text[end : end + 1].isspace():
        return space_end(text, end)
    return None


def call_name(text: str, start: int) -> str | None:
    end = word_end(text, start)
    at = space_end(text, end)
    if text[at : at + 1] == "<":
        opened, closed = text.find("(", at), text.find(")", at)
        if opened == -1 or -1 < closed < opened or text[opened - 1] != ">":
            return None
        at = opened
    return text[start:end] if end > start and text[at : at + 1] == "(" else None


def function_start(text: str, start: int) -> int | None:
    at = start
    for word in ("export", "default", "async"):
        if (end := after_word(text, at, (word,))) is not None:
            at = end
    end = word_end(text, at)
    if text[at:end] != "function":
        return None
    if text[end : end + 1] == "*":
        end += 1
    return space_end(text, end) if text[end : end + 1].isspace() else None


def swift_start(text: str, start: int) -> int | None:
    at = start
    while text[at : at + 1] == "@" and (end := word_end(text, at + 1)) > at + 1:
        if text[end : end + 1] == "(" and (close := text.find(")", end)) != -1:
            end = close + 1
        if not text[end : end + 1].isspace():
            break
        at = space_end(text, end)
    while (end := after_word(text, at, SWIFT_MODIFIERS)) is not None:
        at = end
    return after_word(text, at, ("func",))


def type_ends(text: str, start: int) -> list[int]:
    end = word_end(text, start)
    if text[start:end] in TYPE_WORDS:
        return [end]
    if not "A" <= text[start : start + 1] <= "Z":
        return []
    ends: list[int] = []
    if text[end : end + 1] == "<":
        parens = [at for at in (text.find("(", end), text.find(")", end)) if at != -1]
        close = text.rfind(">", end + 1, min(parens, default=len(text)))
        while close != -1:
            ends.append(close + 1)
            close = text.rfind(">", end + 1, close)
    ends.append(end)
    return [at + 1 if text[at : at + 1] == "?" else at for at in ends]


def typed_name(text: str, start: int) -> str | None:
    for end in type_ends(text, start):
        if text[end : end + 1].isspace() and (
            name := call_name(text, space_end(text, end))
        ):
            return name
    return None


def bound_name(text: str, start: int) -> str | None:
    exported = after_word(text, start, ("export",))
    at = after_word(
        text, start if exported is None else exported, ("const", "let", "var")
    )
    if at is None or (end := word_end(text, at)) == at:
        return None
    sign = space_end(text, end)
    if text[sign : sign + 1] == ":":
        sign = text.find("=", sign)
    if sign == -1 or text[sign : sign + 1] != "=":
        return None
    value = space_end(text, sign + 1)
    if (awaited := after_word(text, value, ("async",))) is not None:
        value = awaited
    word = word_end(text, value)
    if (
        text[value : value + 1] in ("(", "<")
        or text[value:word] == "function"
        or (word > value and text.startswith("=>", space_end(text, word)))
    ):
        return text[at:end]
    return None


def helper_name(text: str) -> str | None:
    if "(" not in text and "function" not in text and "=>" not in text:
        return None
    start = space_end(text, 0)
    first = text[start : start + 1]
    if not (
        "A" <= first <= "Z"
        or (first == "@" and "func" in text)
        or text.startswith(HELPER_WORDS, start)
    ):
        return None
    at = function_start(text, start)
    if at is None:
        at = swift_start(text, start)
    name = typed_name(text, start) if at is None else call_name(text, at)
    name = name or bound_name(text, start)
    return None if name == "main" else name


def pub_end(text: str) -> int:
    if (
        text[3:4] == "("
        and (close := text.find(")", 4)) != -1
        and text[close + 1 : close + 2].isspace()
    ):
        return space_end(text, close + 1)
    return space_end(text, 3) if text[3:4].isspace() else 0


def type_start(text: str) -> int | None:
    at = 0
    while text[at : at + 1] == "@":
        end = word_end(text, at + 1)
        if end > at + 1 and text[end : end + 1] == "(":
            end = text.find(")", end) + 1 or at
        if end == at + 1 or not text[end : end + 1].isspace():
            return None
        at = space_end(text, end)
    while (after := after_word(text, at, TYPE_MODIFIERS)) is not None:
        at = after
    return after_word(text, at, ("class", "struct"))


def defined_start(text: str) -> tuple[str, int] | None:
    if (at := type_start(text)) is not None:
        return "class", at
    if text[0] in "@cios":
        return None
    public = text.startswith("pub")
    at = pub_end(text) if public else 0
    if text.startswith("async", at) and text[at + 5 : at + 6].isspace():
        at = space_end(text, at + 5)
    if text.startswith("fn", at) and text[at + 2 : at + 3].isspace():
        return "fn", at + 3
    if not public and text.startswith("def", at) and text[at + 3 : at + 4].isspace():
        return "def", at + 4
    return None


def called_start(
    text: str, words: tuple[str, ...]
) -> tuple[str, None, str | None] | None:
    for word in words:
        if not text.startswith(word):
            continue
        at = len(word)
        while (
            text[at : at + 1] == "."
            and (run := WORD_RUN.match(text, at + 1))
            and run.end() > at + 1
        ):
            at = run.end()
        if text[at : at + 1] == "(":
            at += 1
            if text[at : at + 1].isspace():
                at = space_end(text, at)
            quote = text[at : at + 1]
            return "call", None, quote if quote in QUOTE_MARKS else None
    return None


def test_start(stripped: str) -> tuple[str, str | None, str | None] | None:
    first = stripped[:1]
    if first not in START_LETTERS:
        return None
    if first in DEFINED_LETTERS and (defined := defined_start(stripped)):
        kind, at = defined
        if stripped[at : at + 1].isspace():
            at = space_end(stripped, at)
        run = WORD_RUN.match(stripped, at)
        name = run.group() if run else ""
        return kind, name or None, None
    if first in CALL_WORDS:
        return called_start(stripped, CALL_WORDS[first])
    if first == "G" and stripped.startswith("Glados"):
        end = glados_end(stripped, 6)
        if end is not None and stripped[end : end + 1] == "(":
            return "call", None, None
    return None


def split_tests(name: str, block: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    tests: list[list[tuple[int, str]]] = [[]]
    helpers: list[int] = []
    function: int | None = None
    starts = (len(t) - len(lead) for _, t in block if test_start(lead := t.lstrip()))
    limit = next(starts, None)
    if limit is None:
        limit = min(
            (len(t) - len(t.lstrip()) for _, t in block if t.strip()), default=0
        )
    for number, text in block:
        stripped = text.lstrip()
        level = len(text) - len(stripped)
        code = stripped and not stripped.startswith(("#", ")", "]", "}"))
        if code and function is not None and level <= function:
            function = None
        started = test_start(stripped)
        if started and started[0] == "class" and level > limit:
            started = None
        nested = (
            started
            and function is not None
            and level > function
            and started[0] in ("def", "class")
        )
        limit = level if started else limit
        if (started and not nested) or (level <= limit and helper_name(text)):
            if tests[-1]:
                if not started:
                    helpers.append(len(tests))
                tests.append([])
            function = level if started and started[0] == "def" else None
        tests[-1].append((number, text))
    kept: list[list[tuple[int, str]]] = []
    for index, test in enumerate(tests):
        if index in helpers and not assertion_lines(name, test):
            kept[-1] += test
        else:
            kept.append(test)
    return kept


def defined_test(text: str, start: int) -> str | None:
    at = start
    if text[at : word_end(text, at)] == "pub":
        end = at + 3
        if text[end : end + 1] == "(" and (close := text.find(")", end)) != -1:
            end = close + 1
        if text[end : end + 1].isspace():
            at = space_end(text, end)
    if (awaited := after_word(text, at, ("async",))) is not None:
        at = awaited
    if (end := after_word(text, at, ("def", "class", "fn"))) is None:
        return None
    return text[end : word_end(text, end)] or None


def opened_quote(text: str, at: int) -> int | None:
    if text[at : at + 1] != "(":
        return None
    at = space_end(text, at + 1)
    return at + 1 if text[at : at + 1] in QUOTE_MARKS else None


def call_quote(text: str, end: int) -> int | None:
    if text[end : end + 1] == "." and text[end + 1 : word_end(text, end + 1)] in (
        "each",
        "prop",
    ):
        close = text.find(")", end + 5)
        while close != -1:
            if (opened := opened_quote(text, space_end(text, close + 1))) is not None:
                return opened
            close = text.find(")", close + 1)
    return opened_quote(text, end)


def glados_end(text: str, at: int) -> int | None:
    while text[at : at + 1].isdecimal():
        at += 1
    if text[at : at + 1] == "<" and (close := text.find(">", at)) != -1:
        at = close + 1 if text[close + 1 : close + 2] == "(" else at
    if text[at : at + 1] != "(":
        return None
    at += 1
    while (closed := text.find(")", at)) != -1:
        opened = text.find("(", at)
        if opened == -1 or closed < opened:
            return closed + 6 if text[closed + 1 : closed + 6] == ".test" else None
        inner_open, inner_close = text.find("(", opened + 1), text.find(")", opened + 1)
        if inner_close == -1 or -1 < inner_open < inner_close:
            return None
        at = inner_close + 1
    return None


def name_quote(text: str, start: int) -> int | None:
    run = start
    while run < len(text) and (text[run].isalnum() or text[run] in "._"):
        run += 1
    for end in range(run, start, -1):
        if (opened := call_quote(text, end)) is not None:
            return opened
    if text[start : start + 6] == "Glados" and (end := glados_end(text, start + 6)):
        return call_quote(text, end)
    return None


def test_name(test: list[tuple[int, str]]) -> str | None:
    if not test:
        return None
    first = test[0][1]
    if not (started := test_start(first.lstrip())):
        return helper_name(first)
    if started[1]:
        return started[1]
    if started[2]:
        match first.split(started[2], 2):
            case [_, name, _] if "\\" not in name and "${" not in name:
                return name
    text = "\n".join([line for _, line in test])
    start = space_end(text, 0)
    if (name := defined_test(text, start)) is not None:
        return name
    if (opened := name_quote(text, start)) is None:
        return None
    quote = text[opened - 1]
    end = string_end(text, opened, quote, False, False, [])
    return text[opened : end - 1] if text[end - 1 : end] == quote else None


def unwrapped(name: str) -> str:
    if name[4:] and name[:2] == name[-2:] == "``":
        return name[2:-2].strip()
    if name[1:] and name[0] == name[-1] == "`":
        return name[1:-1]
    return name


def listed(lead: str) -> bool:
    if lead in ("", "- ", "* "):
        return True
    bullet = lead.strip()
    return not bullet or (bullet in ("-", "*") and lead[-1] != bullet)


def part_ends(text: str, start: int) -> Iterator[int]:
    found = start
    while (mark := text.find("::", found)) != -1:
        yield from range(max(start, found, len(text[:mark].rstrip())), mark + 1)
        found = mark + 1


def recorded_parts(text: str) -> tuple[str, str] | None:
    lead, found, rest = text.partition("Removed test:")
    if not found or not listed(lead):
        return None
    if "\n" not in rest and ":::" not in rest:
        match rest.split("::"):
            case [path, name, reason] if (
                (path := path.strip()) and (name := name.strip()) and reason.strip()
            ):
                return path, name
    return backtracked_parts(rest)


def backtracked_parts(rest: str) -> tuple[str, str] | None:
    for path_start in range(space_end(rest, 0), -1, -1):
        for path_end in part_ends(rest, path_start + 1):
            name_from = space_end(rest, path_end) + 2
            for name_start in range(space_end(rest, name_from), name_from - 1, -1):
                for name_end in part_ends(rest, name_start + 1):
                    if rest[space_end(rest, name_end) + 2 :].strip():
                        return rest[path_start:path_end], rest[name_start:name_end]
    return None


def recorded_removals(added: dict[str, list[tuple[int, str]]]) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for name, lines in added.items():
        if PurePosixPath(name).name != "PLAN.md":
            continue
        for _, text in lines:
            if "Removed test:" in text and (parts := recorded_parts(text)):
                path = parts[0].strip("`")
                found |= {(path, parts[1]), (path, unwrapped(parts[1]))}
    return found


def removed_files(root: Path, added: dict[str, list[tuple[int, str]]]) -> set[str]:
    found: set[str] = set()
    for name, lines in added.items():
        if PurePosixPath(name).name != "PLAN.md":
            continue
        for _, text in lines:
            if "Removed test file:" not in text:
                continue
            lead, _, rest = text.partition("Removed test file:")
            path, cut, reason = rest.partition("::")
            path = path.strip().strip("`")
            if listed(lead) and cut and reason.strip() and path:
                found |= set() if os.path.lexists(root / path) else {path}
    return found


def judged_tests(
    blocks: list[tuple[str, list[tuple[int, str]]]], recorded: set[tuple[str, str]]
) -> list[tuple[str, list[str], list[str], str | None]]:
    judged: list[tuple[str, list[str], list[str], str | None]] = []
    for name, block in blocks:
        for test in split_tests(name, block):
            if lines := assertion_lines(name, test):
                called = test_name(test)
                if (name, called) in recorded:
                    continue
                words = WORD.findall("\n".join([t for _, t in test]))
                label = called and f"{name} :: {called}"
                judged.append((name, words, [f"{name}:{n}" for n, _ in lines], label))
    return judged


def lost_assertions(
    blocks: list[tuple[str, list[tuple[int, str]]]],
    judged: list[tuple[str, list[str], list[str], str | None]],
    retired: tuple[set[str], set[str]],
) -> dict[str, str | None]:
    names, modules = retired
    if not names and not modules:
        return {line: label for _, _, lines, label in judged for line in lines}
    imported: dict[str, set[str]] = {}
    if modules:
        for name, block in blocks:
            imported.setdefault(name, set()).update(
                word
                for _, text in block
                if IMPORT.search(text) and modules.intersection(WORD.findall(text))
                for word in WORD.findall(text)
            )
    gone = {name: names | words - SYNTAX for name, words in imported.items()}
    return {
        line: label
        for name, words, lines, label in judged
        if gone.get(name, names).isdisjoint(words)
        for line in lines
    }


def package_removals(
    root: Path,
    removed: dict[str, list[tuple[int, str]]],
    gone: dict[str, str],
    base: str,
) -> set[str]:
    for name in gone:
        if name.rpartition("/")[2] in PACKAGE_MANIFESTS:
            break
    else:
        return set()
    point = default_branch_point(root)
    if point and point != base:
        deleted, moves = name_changes(root, base, point)
    else:
        deleted = [old for old, new in gone.items() if not new]
        moves = {old: new for old, new in gone.items() if new}
    folders = {
        f"{path.parent}/"
        for path in map(
            PurePosixPath,
            [*deleted, *(old for old in moves if not (root / old).exists())],
        )
        if path.name in PACKAGE_MANIFESTS and path.parent.name
    }
    if standing := sorted(folder for folder in folders if (root / folder).is_dir()):
        listed = subprocess.check_output(
            [*GIT_LISTING, "--literal-pathspecs", "ls-files", "-z", "--cached", "--"]
            + standing,
            cwd=root,
            text=True,
        )
        folders -= {
            folder
            for name in filter(None, listed.split("\0"))
            if os.path.lexists(root / name)
            for folder in folders
            if name.startswith(folder)
        }
    folders -= {
        folder
        for folder in folders
        for old in moves
        if old.startswith(folder) and moved_code(old)
    }
    if not folders:
        return set()
    roots = tuple(folders)
    origins = {new: old for old, new in moves.items()}
    return {
        name
        for name in removed
        if name.startswith(roots) or origins.get(name, "").startswith(roots)
    }


def name_changes(root: Path, base: str, point: str) -> tuple[list[str], dict[str, str]]:
    common = subprocess.run(
        ["git", "merge-base", base, point],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    fields = subprocess.check_output(
        [
            "git",
            "diff",
            "-M",
            "--name-status",
            "-z",
            "--no-ext-diff",
            common or base,
            "--",
        ],
        cwd=root,
        text=True,
    ).split("\0")
    deleted: list[str] = []
    moves: dict[str, str] = {}
    index = 0
    while index < len(fields) - 1:
        if fields[index][:1] == "R":
            moves[fields[index + 1]] = fields[index + 2]
            index += 3
        else:
            deleted += [fields[index + 1]] if fields[index] == "D" else []
            index += 2
    return deleted, moves


def is_ancestor(root: Path, older: str, newer: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", older, newer],
            cwd=root,
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


def whole_branch_balance(
    root: Path, point: str
) -> tuple[str, dict[str, str | None], int] | None:
    """The assertion balance from the branch point, when it lies before the judged range."""
    whole = default_branch_point(root)
    if not whole or whole == point or not is_ancestor(root, whole, point):
        return None
    gone: dict[str, str] = {}
    added, removed = diff_lines(root, whole, gone=gone)
    skipped = generated_sources(root, scoped_names(added, removed))
    return whole, *assertion_balance(root, added, removed, skipped, whole, gone)
