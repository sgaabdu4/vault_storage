"""Whether a test that a plan names as `path::name` exists: one definition form per file kind."""

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import cast

from plan_parent import PlanFaults, read_plan, without_code
from plans import (
    CHECKBOX_REST,
    TEST_REFERENCE,
    _is_test,
    acceptance_tests,
    held_text,
    is_plan_path,
    line_references,
    plan_status,
)
from source_scan import JAVASCRIPT, code_without_comments

ACCEPTANCE_HEADING = re.compile(r"(?m)^## Acceptance \+ steps\s*$")
NEXT_HEADING = re.compile(r"(?m)^## ")


def acceptance_span(content: str) -> tuple[int, int] | None:
    """Where `## Acceptance + steps` holds its lines; None when the plan has no such heading."""
    content = without_code(content)
    heading = ACCEPTANCE_HEADING.search(content)
    if heading is None:
        return None
    end = NEXT_HEADING.search(content, heading.end())
    return heading.end(), end.start() if end else len(content)


def acceptance_rows(content: str) -> list[tuple[int, list[tuple[str, str]]]]:
    """Each acceptance checkbox of a plan as its line number and its `path::test` names, read without the section and N/A rules that `plan_sections` holds, so an old plan of any form has its rows."""
    span = acceptance_span(content)
    if span is None:
        return []
    first = content.count("\n", 0, span[0]) + 1
    return [
        (first + offset, line_references(found[1]))
        for offset, line in enumerate(content[span[0] : span[1]].splitlines())
        if (found := CHECKBOX_REST.match(line))
    ]


SECOND_MARK = re.compile(
    r"(?:[-*+]|(?<![\w.])\d{1,9}[.)])[ \t\xa0]+\[[ \t\xa0]*[xX~]?[ \t\xa0]*\]"
)
BLOCK_START = re.compile(r"\s*(?:[-*+]\s|\d{1,9}[.)]\s|#|\|)")


def _outside_spans(text: str) -> str:
    """`text` without its code spans: each run of backticks up to the next run of that length."""
    kept: list[str] = []
    done = 0
    while (start := text.find("`", done)) >= 0:
        run = len(text) - start - len(text[start:].lstrip("`"))
        end = text.find("`" * run, start + run)
        if end < 0:
            break
        kept.append(text[done:start])
        done = end + run
    return "".join([*kept, text[done:]])


def joined_row_errors(content: str) -> list[str]:
    """A checkbox row, or a line that wraps from it, that holds a second row mark: the readers see one row there, so the second is never judged. Lines in code blocks count, as the row readers read them."""
    errors = []
    in_row = False
    for number, line in enumerate(content.split("\n"), 1):
        row = CHECKBOX_REST.match(line)
        in_row = bool(row or (in_row and line.strip() and not BLOCK_START.match(line)))
        if in_row and SECOND_MARK.search(_outside_spans(row[1] if row else line)):
            errors.append(
                f"line {number} holds a second row mark inside a row, so that row is "
                "not judged; put each row on its own line (a mark that is only text "
                f"goes in backticks): {line.strip()[:80]}"
            )
    return errors


def repo_paths(root: Path, text: str) -> set[str]:
    """The names a plan's path can match in a list of changed files: its normal form, each parent folder, and the real path beneath the root."""
    rel = PurePosixPath(text)
    paths = {
        rel.as_posix(),
        *(parent.as_posix() for parent in rel.parents if parent != PurePosixPath(".")),
    }
    try:
        paths.add((root / text).resolve().relative_to(root.resolve()).as_posix())
    except ValueError:
        pass
    return paths


HASH_COMMENT_SUFFIXES = {".py", ".rb", ".sh", ".bash", ".zsh", ".pl", ".ex", ".exs"}


def uncommented(file: Path) -> str:
    """The file's text without comments, which cannot define a test; Rust strings hold no interpolation, so every Rust comment is found."""
    text = file.read_text()
    if file.suffix == ".rs":
        return code_without_comments(text, ".rs")
    marker = "#" if file.suffix in HASH_COMMENT_SUFFIXES else "//"
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith(marker)
    )


RUST_TEST_ATTRIBUTES = (
    "test",
    "rstest",
    "test_case",
    "test_matrix",
    "wasm_bindgen_test",
    "quickcheck",
    "proptest",
    "gtest",
)
RUST_CHAR = r"'(?:\\.|[^'\\])'"
RUST_ATOM = rf'"(?:\\.|[^"\\])*"|{RUST_CHAR}|\'(?!(?:\\.|[^\'\\])\')|[^\]\["\']'
RUST_NESTED = rf"(?:{RUST_ATOM}|\[(?:{RUST_ATOM})*\])*"
RUST_ATTRIBUTE_BODY = rf"(?:{RUST_ATOM}|\[{RUST_NESTED}\])*"
RUST_TEST_NAME = rf"\s*(?:\w+::)*(?:{'|'.join(RUST_TEST_ATTRIBUTES)})\s*"
# The match starts only where an item can start and takes the first test attribute, so a stack is read once.
RUST_TEST = (
    rf"(?:\A|[;{{}}])\s*(?:#!\[{RUST_ATTRIBUTE_BODY}\]\s*)*"
    rf"(?:#\[(?!{RUST_TEST_NAME}[\](]){RUST_ATTRIBUTE_BODY}\]\s*)*"
    rf"#\[{RUST_TEST_NAME}(?:\({RUST_ATTRIBUTE_BODY}\))?\s*\]\s*"
    rf"(?:#\[{RUST_ATTRIBUTE_BODY}\]\s*)*"
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+"
)


RUNNER_GROUP_MARKS = (" > ", " › ")
LABEL_FILLER = str.maketrans("", "", "_+/ ")


def names_tests(path: PurePosixPath) -> bool:
    """Whether a plan's `path::name` can name a test there; Rust unit tests live in src/."""
    return _is_test(path) or path.suffix == ".rs"


def claimed_tests(sections: dict[str, str]) -> dict[str, list[tuple[str, str]]]:
    """The `path::test` names of test files in each Same cause and Retro value, by field."""
    found: dict[str, list[tuple[str, str]]] = {}
    for text in (sections["Repository context"], sections["Verification"]):
        name = ""
        for line in text.split("\n"):
            label = line.partition(":")[0]
            titled = "A" <= label[:1] <= "Z" and label.translate(LABEL_FILLER).isalnum()
            if line[:1] == "#" or (titled and label != line):
                name = label if label in {"Same cause", "Retro"} else ""
            if name:
                found.setdefault(name, []).extend(
                    (path, test.split("[", 1)[0])
                    for path, test in TEST_REFERENCE.findall(line)
                    if (names_tests if name == "Retro" else _is_test)(
                        PurePosixPath(path)
                    )
                )
    return found


def _quoted(name: str) -> str:
    return rf"[\"'`]{re.escape(name)}[\"'`]"


TITLE_CALLS = ("testWidgets", "test", "it", "specify")


def _title_start(text: str, found: int, call: str) -> int | None:
    """Where the first argument of the test call at `found` starts; None for a longer name, a method or a modifier other than concurrent."""
    before = text[found - 1 : found] if found else ""
    if before and (before.isalnum() or before in "_.$"):
        return None
    after = found + len(call)
    after += len(".concurrent") if text.startswith(".concurrent", after) else 0
    if not text.startswith("(", after):
        return None
    start = after + 1
    while start < len(text) and text[start].isspace():
        start += 1
    return start


def _template_literal(
    text: str, start: int, quotes: str
) -> tuple[str, list[str]] | None:
    """The body and the decoded fixed parts of the title at `start`, quoted by one of `quotes`, that holds a `${...}`; None for any other argument."""
    quote = text[start : start + 1]
    if not quote or quote not in quotes:
        return None
    parts: list[str] = []
    part, index = "", start + 1
    while index < len(text) and text[index] != quote:
        if text[index] == "\n":
            return None
        if text.startswith("${", index):
            close = text.find("}", index)
            if close < 0 or "\n" in text[index:close]:
                return None
            parts.append(part)
            part, index = "", close + 1
            continue
        escaped = text[index] == "\\"
        part += text[index + escaped : index + escaped + 1]
        index += 1 + escaped
    if index >= len(text) or not parts:
        return None
    return text[start + 1 : index], [*parts, part]


def _template_fits(text: str, name: str, at: int, file: Path) -> bool:
    """Whether exactly one template title of a test call fits `name`, each `${...}` taking any text: backtick titles in JavaScript and TypeScript, quoted ones in Dart; a pattern with no fixed text and a group path fit none."""
    if "${" not in text or any(mark in name for mark in RUNNER_GROUP_MARKS):
        return False
    quotes = (
        "`" if file.suffix in JAVASCRIPT else "'\"" if file.suffix == ".dart" else ""
    )
    fits: set[str] = set()
    for call in TITLE_CALLS:
        found = text.find(call, at)
        while found >= 0:
            start = _title_start(text, found, call)
            literal = None if start is None else _template_literal(text, start, quotes)
            if (
                literal
                and "".join(literal[1]).strip()
                and re.fullmatch(".*".join(map(re.escape, literal[1])), name)
            ):
                fits.add(literal[0])
            found = text.find(call, found + 1)
    return len(fits) == 1


def _group_path_found(text: str, name: str, file: Path) -> bool:
    """A runner's `group > test` name: each part quoted in the file, in that order; the last part may be the one template that fits it."""
    if not any(mark in name for mark in RUNNER_GROUP_MARKS):
        return False
    at = 0
    parts = name.replace(RUNNER_GROUP_MARKS[1], RUNNER_GROUP_MARKS[0]).split(
        RUNNER_GROUP_MARKS[0]
    )
    for part in parts[:-1]:
        if not (found := re.compile(_quoted(part)).search(text, at)):
            return False
        at = found.end()
    leaf = parts[-1]
    if re.compile(_quoted(leaf)).search(text, at):
        return True
    return _template_fits(text, leaf, at, file)


def untested_requirements(root: Path, requirements: set[str]) -> list[str]:
    from requirement_registry import registry_entries, requirement_tests

    entries, _ = registry_entries(root)
    tests = requirement_tests(root)
    return sorted(
        requirement
        for requirement in requirements
        if entries.get(requirement, ("retired",))[0] == "retired"
        or requirement not in tests
    )


def missing_tests(root: Path, references: list[tuple[str, str]]) -> list[str]:
    missing = []
    texts: dict[Path, str] = {}
    for path, name in references:
        file = (root / path).resolve()
        quoted = _quoted(name)
        definition = {
            ".py": rf"\bdef\s+{re.escape(name)}\s*\(",
            ".swift": rf"\bfunc\s+{re.escape(name)}\s*\(|{quoted}",
            ".rs": rf"{RUST_TEST}{re.escape(name)}\s*[<(]",
        }.get(file.suffix, quoted)
        if not (
            file.is_relative_to(root.resolve())
            and names_tests(PurePosixPath(path))
            and file.is_file()
        ):
            missing.append(f"{path}::{name}")
            continue
        text = (
            texts[file] if file in texts else texts.setdefault(file, uncommented(file))
        )
        if not re.search(definition, text) and not (
            definition is quoted
            and (
                _group_path_found(text, name, file)
                or _template_fits(text, name, 0, file)
            )
        ):
            missing.append(f"{path}::{name}")
    return missing


def note_regression_rows(root: Path, judged: list[Path]) -> None:
    """Leave the changed plans that hold a `Regression:` row, and the branch's changed files when this check already asked for them, to the end of a quick run."""
    from plan_parent import plan_text
    from project_files import KEPT

    plans = [path for path in judged if "] Regression:" in plan_text(path)]
    if plans and (held := KEPT.get("references")) is not None:
        branch = held.get(("branch_point", str(root)), (None, ""))
        point = cast(tuple[str | None, str], branch)[0]
        asked = ("changed", str(root), str(point))
        names = KEPT.get("listings", {}).get(asked)
        held[("regression rows", str(root))] = (plans, names)


def named_test_problem(root: Path, sections: dict[str, str]) -> None:
    """Refuse a finished plan that names a test or a requirement that is not there."""
    references, requirements = acceptance_tests(sections)
    named = {"acceptance": references, **claimed_tests(sections)}
    for line, found in named.items():
        if missing := missing_tests(root, found):
            raise ValueError(
                f"{line} names tests that do not exist: " + ", ".join(missing)
            )
    if untested := untested_requirements(root, requirements):
        raise ValueError(
            "acceptance names unknown, retired or untested requirements: "
            + ", ".join(untested)
        )


def unchanged_plan_test_problem(
    root: Path, paths: list[Path], judged: list[Path], changed: set[str]
) -> None:
    """A change to a test file also judges every other Complete plan that names a test in it."""
    note_regression_rows(root, judged)
    tests = [name for name in changed if names_tests(PurePosixPath(name))]
    faults: list[str] = []
    stale: set[Path] = set()
    for path in paths:
        if path in judged:
            continue
        content = read_plan(path)
        if not tests or not any(name in content for name in tests):
            continue
        if plan_status(content) != "Complete":
            continue
        named = [
            (number, reference)
            for number, references in acceptance_rows(content)
            for reference in references
            if repo_paths(root, reference[0]) & changed
        ]
        if missing := missing_tests(root, [reference for _, reference in named]):
            lines = {
                f"{path}::{name}": number for number, (path, name) in reversed(named)
            }
            stale.add(path)
            faults.append(
                f"{path.relative_to(root)}: acceptance names tests that do not exist: "
                + ", ".join(f"{found} (line {lines[found]})" for found in missing)
                + ". Update that plan to the replacement test"
            )
            from plan_runs import plan_rules_run

            if not plan_rules_run():  # Hooks stop at the first fault.
                break
    if faults:
        raise PlanFaults(faults, invalid=frozenset(stale))


ACCEPTANCE_ARROW = re.compile(r"(?:→|->)")
REF_CONNECTORS = re.compile(
    r"^[\s,.;:()+/&-]*(?:(?:and|or)[\s,.;:()+/&-]*)*$", re.IGNORECASE
)
LEADING_PROOF_PREFIX = re.compile(r"\s*(?:new\s+)?", re.IGNORECASE)
COLON_PROOF_PREFIX = re.compile(r":\s*(?:new\s+)?$", re.IGNORECASE)
LEADING_BULLET = re.compile(r"^\s*[-*+]\s+")
LEADING_NUMBER = re.compile(r"^\s*(\d+)[.)]\s+")
THEMATIC_BREAK = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
TABLE_RULE = re.compile(r"^:?-+:?$")
ESCAPED = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|])")


def _words(text: str) -> list[str]:
    """The words of one run of text without the backslashes, and without the `*` and `_` that a formatter moves round a word."""
    found = []
    for word in text.split():
        word = ESCAPED.sub(r"\1", word)
        if "`" not in word:
            word = word.strip("*_") or word.strip()
        if word:
            found.append(word)
    return found


def _line_words(line: str) -> list[str]:
    if THEMATIC_BREAK.match(line):
        return ["---"]
    if line.lstrip().startswith("|"):
        found = ["|"]
        for cell in line.strip().strip("|").split("|"):
            found += ["---"] if TABLE_RULE.match(cell.strip()) else _words(cell)
            found.append("|")
        return found
    if LEADING_BULLET.match(line):
        return ["-", *_words(LEADING_BULLET.sub("", line, 1))]
    if numbered := LEADING_NUMBER.match(line):
        return [f"{numbered[1]}.", *_words(LEADING_NUMBER.sub("", line, 1))]
    return _words(line)


def plan_words(text: str) -> list[str]:
    """The words of a plan, the same after a formatter rewraps lines, moves list markers, emphasis marks and escapes, pads a table or redraws its rules."""
    return [word for line in text.splitlines() for word in _line_words(line)]


def _leading_proof_span(text: str) -> tuple[int, int] | None:
    start = end = -1
    for match in TEST_REFERENCE.finditer(text):
        if start < 0:
            if not LEADING_PROOF_PREFIX.fullmatch(text[: match.start()]):
                return None
            start, end = match.start(), match.end()
        else:
            gap = text[end : match.start()]
            if ";" not in gap and REF_CONNECTORS.fullmatch(gap):
                end = match.end()
            else:
                break
    return (start, end) if start >= 0 else None


def _normalize_final_tail(tail: str) -> str:
    if not TEST_REFERENCE.search(tail):
        return tail
    if REF_CONNECTORS.fullmatch(TEST_REFERENCE.sub("", tail)):
        return " <TEST_REFS>"
    return TEST_REFERENCE.sub("<TEST_REF>", tail)


def _normalize_colon_row(line: str) -> str:
    for match in TEST_REFERENCE.finditer(line):
        head, rest = line[: match.start()], line[match.start() :]
        if COLON_PROOF_PREFIX.search(head) and (span := _leading_proof_span(rest)):
            return f"{head}<TEST_REFS>{rest[span[1] :]}"
    return line


def normalize_acceptance_line(line: str) -> str:
    """Normalize every test reference on a checkbox row, the names the missing-test check reads: the proof forms first (after `→`, a names-only final tail whole; with no `→`, the first run a colon introduces), then each name still left, one marker per name, so the words between names stay strict."""
    if "::" not in line or not CHECKBOX_REST.match(line):
        return line
    arrows = list(ACCEPTANCE_ARROW.finditer(line))
    if not arrows:
        return TEST_REFERENCE.sub("<TEST_REF>", _normalize_colon_row(line))
    parts = [line[: arrows[0].end()]]
    for index, arrow in enumerate(arrows):
        if index + 1 < len(arrows):
            between = line[arrow.end() : arrows[index + 1].start()]
            if span := _leading_proof_span(between):
                between = f"{between[: span[0]]}<TEST_REFS>{between[span[1] :]}"
            parts.append(between + arrows[index + 1].group())
        else:
            parts.append(_normalize_final_tail(line[arrow.end() :]))
    return TEST_REFERENCE.sub("<TEST_REF>", "".join(parts))


def words_without_acceptance_refs(text: str) -> list[str] | None:
    """Words of a Complete plan with acceptance test references normalized so test-ref-only repairs match."""
    if plan_status(text) != "Complete":
        return None
    span = acceptance_span(text)
    if span is None:
        return None
    start, end = span
    body = "\n".join(
        normalize_acceptance_line(line) for line in text[start:end].splitlines()
    )
    return plan_words(f"{text[:start]}\n{body}\n{text[end:]}")


def plan_text_unchanged(before: str | None, after: str) -> bool:
    """The same words, or a Complete plan whose only change is the proof targets on its checkboxes."""
    if before is None:
        return False
    if plan_words(before) == plan_words(after):
        return True
    kept = words_without_acceptance_refs(after)
    return kept is not None and kept == words_without_acceptance_refs(before)


def plan_item_unchanged(
    item: Mapping[str, object],
    after: str,
    read_before: Callable[[str], Sequence[str | None] | str | None] | None,
    *,
    complete_only: bool = False,
) -> bool:
    """Whether a PR or diff plan item is an existing plan whose text is unchanged (same words, or Complete with only acceptance test refs repointed)."""
    if read_before is None or item.get("status") in {"added", "copied", "removed"}:
        return False
    if complete_only and plan_status(after) != "Complete":
        return False
    if item.get("status") == "renamed":
        previous = item.get("previous_filename")
        if not isinstance(previous, str) or not previous:
            return False
        old_name = previous
    else:
        old_name = str(item["filename"])
    if not is_plan_path(Path(old_name)):
        return False
    before = read_before(old_name)
    texts = (before,) if before is None or isinstance(before, str) else tuple(before)
    if not texts:
        return False
    return all(
        plan_text_unchanged(text, after)
        and (
            not complete_only or (text is not None and plan_status(text) == "Complete")
        )
        for text in texts
    )


def verified_test_ref_repair(
    root: Path, references: set[str], name: str, changed: set[str]
) -> bool:
    """True when an old Complete plan changed only the proof targets on its checkboxes, whatever the form of the plan, and every new or affected target exists."""
    current = read_plan(root / name)
    normalized = words_without_acceptance_refs(current)
    if normalized is None:
        return False
    base_texts = [held_text(root, reference, name) for reference in references]
    if not base_texts or any(
        text is None or words_without_acceptance_refs(text) != normalized
        for text in base_texts
    ):
        return False
    new_rows = [references for _, references in acceptance_rows(current)]
    base_rows = [
        [references for _, references in acceptance_rows(text)]
        for text in base_texts
        if text is not None
    ]
    checked: list[tuple[str, str]] = []
    for index, row in enumerate(new_rows):
        common = (
            set.intersection(*(set(rows[index]) for rows in base_rows))
            if base_rows and all(index < len(rows) for rows in base_rows)
            else set()
        )
        checked.extend(
            ref
            for ref in row
            if ref not in common or (repo_paths(root, ref[0]) & changed)
        )
    if missing := missing_tests(root, checked):
        raise ValueError(
            f"{name}: acceptance names tests that do not exist: "
            + ", ".join(missing)
            + ". Update that plan to the replacement test"
        )
    return True
