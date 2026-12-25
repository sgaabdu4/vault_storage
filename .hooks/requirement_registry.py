"""Check the requirement registry and the tests that prove each requirement."""

import re
import subprocess
from bisect import bisect_left
from pathlib import Path, PurePosixPath

from gate_config import SOURCE_FILE, regular_file
from plans import _git_output, _is_test
from project_files import GIT_LISTING, left_out, scan_exclusions
from source_scan import (
    NOT_LINE_BREAK,
    blank_spans,
    comment_spans,
    newline_offsets,
    outside,
    scanned_spans,
)

RETIRED_STATUS = re.compile(r"(?m)^Status: Retired\b")
PROOF_KIND = re.compile(r"(?m)^Proof: (check|guidance) *$")
LOWERCASE_TOKEN = re.compile(r"[a-z0-9%]+")
SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+")
REQUIREMENT_FILES = (
    ".agents/skills/he/references/requirements.md",
    "docs/requirements.md",
)
REQUIREMENT_ID = re.compile(
    r"\b(?:HE-[A-Z0-9]+(?:-[A-Z0-9]+)*|REQ-[A-Z0-9]+(?:-[A-Z0-9]+)+)\b"
)
TEST_CALL = re.compile(r"""\b(?:test|it|testWidgets)\s*\(\s*(['"`])([^\n]+?)\1""")
TEST_CALL_HEAD = re.compile(r"\b(?:test|it|testWidgets)\s*\(")
PROP_CALL_HEAD = re.compile(r"\b(?:test|it)(?:\.\w+)*\.prop\s*\(")
QUOTED_TITLE = re.compile(r"""\s*(['"`])([^\n]+?)\1""")
CURRIED_OPEN = re.compile(r"\s*\(")
PYTHON_TEST = re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)")
RUST_TEST_FN = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+(\w+)")
RUST_TEST_ATTR = re.compile(
    r"^\s*#\s*\[\s*(?:"
    r"(?:[\w:]+::)?(?:test|rstest|test_case|test_matrix|wasm_bindgen_test|quickcheck|proptest|gtest)\b"
    r"|kani::proof\b"
    r"|cfg_attr\([^)]*,\s*(?:[\w:]+::)?test\b"
    r")"
)
CALL_TEST_SUFFIXES = frozenset(
    {".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".dart"}
)
NO_CHECK = "No check because:"
EXAMPLE = "Example:"
RULE_PROOFS = {
    "HE-SEND-LIMIT": (
        ".hooks/scan_findings.py::semgrep_findings",
        "tests/test_rule_proofs.py::uncapped_send",
    ),
    "HE-REQUIREMENT-REGISTRY": (
        ".hooks/requirement_registry.py::validate_requirements",
        "tests/test_rule_proofs.py::registry_without_test",
    ),
    "HE-COVERAGE-MIN": (
        ".hooks/reports.py::check_coverage",
        "tests/test_rule_proofs.py::low_coverage",
    ),
    "HE-FILE-LENGTH": (
        ".hooks/gate_config.py::validate_file_sizes",
        "tests/test_rule_proofs.py::long_file",
    ),
    "HE-PERFORMANCE-SUITE": (
        ".hooks/gate_config.py::validate_performance",
        "tests/test_rule_proofs.py::no_performance_suite",
    ),
    "HE-DEBT-SHRINK-ONLY": (
        ".hooks/debt_change.py::refuse_new_debt",
        "tests/test_rule_proofs.py::new_debt_file",
    ),
    "HE-COMMENT-LINES": (
        ".hooks/comments.py::validate_comments",
        "tests/test_rule_proofs.py::comment_block",
    ),
    "HE-NO-SWITCH-OFF": (
        ".hooks/rust_settings.py::validate_rust_command",
        "tests/test_rule_proofs.py::rust_lint_allowed",
    ),
    "HE-NAMED-MARKDOWN": (
        ".hooks/whole_project.py::validate_whole_project",
        "tests/test_rule_proofs.py::unnamed_markdown",
    ),
    "HE-LIVING-DOCS": (
        ".hooks/whole_project.py::validate_whole_project",
        "tests/test_rule_proofs.py::missing_script",
    ),
    "HE-UI-SOURCE": (
        ".hooks/comments.py::ui_source_check",
        "tests/test_rule_proofs.py::transition_all",
    ),
    "HE-NO-TEXT-WALLS": (
        ".hooks/text_walls.py::judged",
        "tests/test_rule_proofs.py::text_wall",
    ),
    "HE-UNTRUSTED-JSON": (
        ".hooks/untrusted_input.py::validate_typescript",
        "tests/test_rule_proofs.py::untyped_json",
    ),
    "HE-ADR-SCOPE": (
        ".hooks/plans.py::validate_decisions",
        "tests/test_rule_proofs.py::decision_without_scope",
    ),
    "HE-NO-FOREGROUND-POLL": (
        ".hooks/command_guard.py::decision",
        "tests/test_rule_proofs.py::foreground_sleep",
    ),
    "HE-REAL-APP-PREVIEW": (
        ".hooks/previews.py::decision",
        "tests/test_rule_proofs.py::artifact_page",
    ),
    "HE-HOT-PATH": (
        ".hooks/semgrep_report.py::refuse_hidden_deferrals",
        "tests/test_rule_proofs.py::hidden_timer",
    ),
    "HE-PR-COMMITS": (
        ".hooks/change_size.py::commits_problem",
        "tests/test_rule_proofs.py::too_many_commits",
    ),
    "HE-SOURCE-COVERAGE": (
        ".hooks/plan_coverage.py::form_errors",
        "tests/test_rule_proofs.py::unread_source",
    ),
    "HE-REAL-SERVICE-RUN": (
        ".hooks/plan_runs.py::run_errors",
        "tests/test_rule_proofs.py::no_real_service_line",
    ),
    "HE-TEST-SETUP-ONCE": (
        ".hooks/temp_budget.py::space_problem",
        "tests/test_rule_proofs.py::full_temp_folder",
    ),
    "HE-TEST-RUNS": (
        ".hooks/whole_project.py::validate_whole_project",
        "tests/test_rule_proofs.py::unrun_test",
    ),
    "HE-ENV-CONFIG": (
        ".hooks/env_config.py::env_config_findings",
        "tests/test_rule_proofs.py::undeclared_environment",
    ),
    "HE-LEAN-RULE-FILES": (
        ".hooks/whole_project.py::validate_whole_project",
        "tests/test_rule_proofs.py::dead_rule_link",
    ),
}
DELIM_DELTA = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
Reference = tuple[str, int, str]


def registry_entries(
    root: Path, bodies: dict[str, str] | None = None
) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Requirement ID to its proof kind ('retired' when retired) and definition; `bodies`, when given, receives each entry's raw text."""
    entries: dict[str, tuple[str, str]] = {}
    errors = []
    for name in REQUIREMENT_FILES:
        path = root / name
        chunks = f"\n{path.read_text()}".split("\n## ") if path.is_file() else []
        for chunk in chunks[1:]:
            heading, _, body = chunk.partition("\n")
            requirement = heading.split(" — ", 1)[0].strip()
            if not REQUIREMENT_ID.fullmatch(requirement):
                if requirement.startswith(("HE-", "REQ-")):
                    errors.append(
                        f"{name}: heading {requirement} is not a valid requirement ID; "
                        "see the ID format at the top of the Hard Eng requirements"
                    )
                continue
            if requirement in entries:
                errors.append(f"{requirement} is defined more than once")
                continue
            if RETIRED_STATUS.search(body):
                entries[requirement] = ("retired", "")
                continue
            proof = PROOF_KIND.search(body)
            definition = " ".join(
                line.strip()
                for line in body.splitlines()
                if line.strip() and not line.startswith(("Proof:", "Status:"))
            )
            if not proof or not definition:
                errors.append(
                    f"{requirement} needs a definition and a 'Proof: check' or "
                    "'Proof: guidance' line"
                )
            entries[requirement] = (proof[1] if proof else "", definition)
            if bodies is not None:
                bodies[requirement] = body
    return entries, errors


def project_pathspec(root: Path) -> tuple[str, ...]:
    files, folders = scan_exclusions(root)
    return tuple(f":(exclude,top,literal){name}" for name in (*sorted(files), *folders))


def requirement_references(root: Path) -> list[tuple[str, int, str]]:
    """Each tracked or new file line that names a requirement ID: path, line, text."""
    try:
        output = _git_output(
            root,
            "grep",
            "--untracked",
            "-I",
            "-n",
            "-z",
            "-E",
            r"(HE|REQ)-[A-Z0-9]",
            "--",
            *project_pathspec(root),
            *left_out(),
        )
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return []
        raise
    found = []
    for row in output.splitlines():
        path, line, text = row.split("\0", 2)
        heading = path in REQUIREMENT_FILES and text.startswith("## ")
        if not heading:
            found.append((path, int(line), text))
    return found


def _curried_title(exec_code: str, code: str, pos: int) -> tuple[int, str] | None:
    opened = CURRIED_OPEN.match(exec_code, pos)
    if not opened:
        return None
    found = QUOTED_TITLE.match(code, opened.end())
    return (found.start(2), found[2]) if found else None


def _scan_prop_title(exec_code: str, code: str, pos: int) -> tuple[int, str] | None:
    depth = 1
    end = len(exec_code)
    while pos < end:
        char = exec_code[pos]
        depth += DELIM_DELTA.get(char, 0)
        if depth == 0:
            return _curried_title(exec_code, code, pos + 1)
        if depth == 1 and char == "," and (found := QUOTED_TITLE.match(code, pos + 1)):
            return found.start(2), found[2]
        pos += 1
    return None


def _index_call_tests(raw: str, suffix: str) -> dict[int, str]:
    scanned = scanned_spans(raw, suffix)
    comments = [(start, close) for is_comment, start, close, _ in scanned if is_comment]
    code = blank_spans(raw, comments)
    lit_inside = (
        (piece_start + 1, piece_end - 1)
        for is_comment, start, close, _ in scanned
        if not is_comment
        for piece_start, piece_end in outside(start, close, comments)
        if piece_end - piece_start > 2
    )
    exec_code = blank_spans(code, lit_inside, NOT_LINE_BREAK)
    offsets = newline_offsets(code)
    titles: dict[int, str] = {}
    for match in PROP_CALL_HEAD.finditer(exec_code):
        if found := _scan_prop_title(exec_code, code, match.end()):
            titles[bisect_left(offsets, found[0]) + 1] = found[1]
    for match in TEST_CALL_HEAD.finditer(exec_code):
        if found := QUOTED_TITLE.match(code, match.end()):
            titles.setdefault(bisect_left(offsets, found.start(2)) + 1, found[2])
    return titles


def _rust_unblocked_lines(root: Path, path: str) -> list[str]:
    raw = (root / path).read_text(errors="replace").replace("\r\n", "\n")
    blocks = (
        (start, close)
        for start, close, _ in comment_spans(raw, ".rs")
        if raw.startswith("/*", start)
    )
    return blank_spans(raw, blocks).splitlines()


def _has_preceding_rust_test_attr(lines: list[str], line: int) -> bool:
    for previous in reversed(lines[max(0, line - 9) : line - 1]):
        prev = previous.strip()
        if not prev or prev.endswith((";", "{", "}")) or RUST_TEST_FN.match(previous):
            break
        if RUST_TEST_ATTR.match(previous):
            return True
    return False


def _rust_covering_test(lines: list[str], line: int) -> str | None:
    has_test_attr = _has_preceding_rust_test_attr(lines, line)
    attr_depth = 0
    for following in lines[line : line + 10]:
        stripped = following.strip()
        if defined := RUST_TEST_FN.match(following):
            return defined[1] if has_test_attr else None
        if RUST_TEST_ATTR.match(following):
            has_test_attr = True
        if stripped.startswith("#[") or attr_depth > 0:
            attr_depth = max(0, attr_depth + stripped.count("[") - stripped.count("]"))
            continue
        if stripped.startswith("///"):
            continue
        return None
    return None


def _python_covering_test(lines: list[str], line: int) -> str | None:
    for previous in reversed(lines[max(0, line - 6) : line - 1]):
        if defined := PYTHON_TEST.match(previous):
            return defined[1]
    return None


def _covering_test_cached(
    root: Path,
    path: str,
    line: int,
    text: str,
    call_cache: dict[str, dict[int, str]],
    line_cache: dict[str, list[str]],
) -> str | None:
    pure = PurePosixPath(path)
    if not _is_test(pure):
        return None
    suffix = pure.suffix.lower()
    if suffix in CALL_TEST_SUFFIXES:
        if path not in call_cache:
            raw = (root / path).read_text(errors="replace").replace("\r\n", "\n")
            call_cache[path] = _index_call_tests(raw, suffix)
        return call_cache[path].get(line)
    if suffix == ".rs":
        if path not in line_cache:
            line_cache[path] = _rust_unblocked_lines(root, path)
        lines = line_cache[path]
        if 1 <= line <= len(lines) and lines[line - 1].strip().startswith("///"):
            return _rust_covering_test(lines, line)
        return None
    if called := TEST_CALL.search(text):
        return called[2]
    if not text.strip().startswith(('"""', 'r"""')):
        return None
    if path not in line_cache:
        line_cache[path] = (root / path).read_text(errors="replace").splitlines()
    return _python_covering_test(line_cache[path], line)


def covering_test(root: Path, path: str, line: int, text: str) -> str | None:
    """The test whose name, Python docstring first line, or Rust doc comment holds the reference."""
    return _covering_test_cached(root, path, line, text, {}, {})


def requirement_tests(
    root: Path, references: list[Reference] | None = None
) -> dict[str, list[Reference]]:
    """Requirement ID to each covering test: path, line, test name as reported."""
    tests: dict[str, list[Reference]] = {}
    call_cache: dict[str, dict[int, str]] = {}
    line_cache: dict[str, list[str]] = {}
    for path, line, text in (
        requirement_references(root) if references is None else references
    ):
        name = _covering_test_cached(root, path, line, text, call_cache, line_cache)
        if name is None:
            continue
        for requirement in REQUIREMENT_ID.findall(text):
            tests.setdefault(requirement, []).append((path, line, name))
    return tests


def unproven_requirements(
    root: Path,
    entries: dict[str, tuple[str, str]],
    references: list[Reference],
    bodies: dict[str, str],
) -> list[str]:
    installed = (root / SOURCE_FILE).is_file() or not (root / "setup.py").is_file()
    if installed:
        entries = {
            requirement: entry
            for requirement, entry in entries.items()
            if requirement.startswith("REQ-")
        }
        if not entries:
            return []
        references = [reference for reference in references if "REQ-" in reference[2]]
    tests = requirement_tests(root, references)
    enforced: set[str] = set()
    linked: set[str] = set()
    for path, _, text in references:
        named = set(REQUIREMENT_ID.findall(text))
        if path.endswith(".md"):
            skill = path.startswith(".agents/skills/") or path.endswith("AGENTS.md")
            linked |= named if skill else set()
        elif path not in REQUIREMENT_FILES and not _is_test(PurePosixPath(path)):
            enforced |= named
    errors = []
    for requirement, (proof, _) in entries.items():
        if proof == "check" and requirement not in tests:
            errors.append(
                f"{requirement} has no test naming it; add a test whose name or docstring cites it"
            )
        if proof == "check" and requirement not in enforced:
            errors.append(
                f"{requirement} has no enforcing source that names it; cite it in its check"
            )
        if proof == "guidance" and requirement not in linked:
            errors.append(
                f"{requirement} has no skill or AGENTS.md link; link it from a skill or AGENTS.md"
            )
    return errors + ([] if installed else proof_rows(entries, bodies))


def _has_labeled_line(body: str, label: str) -> bool:
    return any(
        line.strip().startswith(label) and bool(line.strip()[len(label) :].strip())
        for line in body.splitlines()
    )


def proof_rows(
    entries: dict[str, tuple[str, str]], bodies: dict[str, str]
) -> list[str]:
    """Hard Eng's own rules: each checked rule has a `RULE_PROOFS` row, whose fixture its check fails in `tests/test_rule_proofs.py`, and each guidance rule says why no check holds it and gives an example."""
    errors = []
    for requirement, (proof, _) in entries.items():
        if not requirement.startswith("HE-"):
            continue
        if proof == "check" and requirement not in RULE_PROOFS:
            errors.append(
                f"{requirement} names no check and no fixture; add a row "
                f'"{requirement}": (".hooks/<file>.py::<function>", '
                '"tests/test_rule_proofs.py::<fixture>") to RULE_PROOFS in '
                ".hooks/requirement_registry.py, with a fixture that the check fails"
            )
        elif proof in ("guidance", "retired") and requirement in RULE_PROOFS:
            errors.append(
                f"{requirement} is not a checked rule; remove its RULE_PROOFS row"
            )
        if proof == "guidance":
            body = bodies.get(requirement, "")
            if not _has_labeled_line(body, NO_CHECK):
                errors.append(
                    f"{requirement} needs a `{NO_CHECK} <what a check cannot see>` line"
                )
            if not _has_labeled_line(body, EXAMPLE):
                errors.append(f"{requirement} needs an `{EXAMPLE} <failure>` line")
    return errors


def normalized_words(text: str) -> str:
    return " ".join(LOWERCASE_TOKEN.findall(text.lower()))


def copied_requirements(root: Path, entries: dict[str, tuple[str, str]]) -> list[str]:
    sentences = [
        (requirement, words, frozenset(words.split()))
        for requirement, (_, definition) in entries.items()
        for sentence in SENTENCE_BOUNDARY.split(definition)
        if len(sentence.split()) >= 8
        for words in (normalized_words(sentence),)
    ]
    if not sentences:
        return []
    listed = _git_output(
        root,
        *GIT_LISTING[1:],
        "ls-files",
        "-z",
        "--cached",
        "--others",
        "--exclude-standard",
        "--",
        ":(icase)*.md",
        *project_pathspec(root),
        *left_out(),
    ).split("\0")
    errors: list[str] = []
    for name in sorted(set(listed) - {""}):
        path = root / name
        if name in REQUIREMENT_FILES or not regular_file(path):
            continue
        words = normalized_words(path.read_text(errors="replace"))
        held, content = set(words.split()), f" {words} "
        errors += [
            f"{name} copies {requirement}; link the ID instead"
            for requirement in sorted(
                {
                    found
                    for found, sentence, need in sentences
                    if need <= held and f" {sentence} " in content
                }
            )
        ]
    return errors


def validate_requirements(root: Path) -> None:
    bodies: dict[str, str] = {}
    entries, errors = registry_entries(root, bodies)
    if not entries and not errors:
        return
    references = requirement_references(root)
    for path, line, text in references:
        for requirement in REQUIREMENT_ID.findall(text):
            proof = entries.get(requirement, ("unknown", ""))[0]
            # A one-part token such as a codec name is an ID only when the registry holds it.
            if proof == "retired" or proof == "unknown" and requirement.count("-") > 1:
                errors.append(f"{path}:{line} names {proof} {requirement}")
    newer = any(" names unknown HE-" in error for error in errors)
    errors += unproven_requirements(root, entries, references, bodies)
    errors += copied_requirements(root, entries)
    if errors:
        raise ValueError(
            "HE-REQUIREMENT-REGISTRY: Requirement registry is out of date: "
            + "; ".join(errors)
            + (
                ". If an unknown ID is a rule of a newer Hard Eng release that is not "
                "installed yet, describe the rule in words until the update lands"
            )
            * newer
        )
