"""Check plan declarations; evidence truth and authorization still need review."""

import re
import subprocess
from collections.abc import Callable, Collection
from pathlib import Path, PurePosixPath

from gate_config import SOURCE_FILE, TEST_FOLDERS, changed_files, regular_files
from generated_marks import listed_with_blobs
from plan_parent import (
    PlanFaults,
    carried_by_steps,
    design_notice,
    draft_errors,
    each_stage,
    fault_entries,
    judged_plans,
    names_seen,
    read_plan,
    scope_problem,
    split_outside_code,
)
from project_files import GIT_LISTING, KEPT, NIGHTLY_UNCONFIGURED, keep, left_out

BACKTICKED_TEXT = re.compile(r"`([^`]+)`")
SMALL_SIZE = "Size: small ("
PLANNING_PASS = (
    "Hard Eng: planning checks passed — ready for build within the authorized scope."
)
QUICK_PASS = (
    "Hard Eng: quick checks passed; the full check runs the tests and the other gates."
)
NO_GATES = "Hard Eng: 0 gates ran"
STATIC_PASS = (
    "Hard Eng: static checks passed; the quick check runs format, lint and types, "
    "and the full check runs the tests."
)
NOT_APPLICABLE_PROOF = re.compile(r"\bN/A — \S")
NOT_APPLICABLE_WORD = re.compile(r"(?i)\bN/A\b")
TITLE_LINE = re.compile(r"(?m)^# \S.+$")
DOCUMENT_TITLE = re.compile(r"(?m)^# \S[^\n]*$")
SURFACE_FIELD = re.compile(r"(?m)^Surface:")
UX_REFERENCE = ".agents/skills/he-plan/references/ux.md"
NOT_APPLICABLE_WITH_TEXT = re.compile(r"N/A — \S.+")
TEST_FILE_SUFFIX = re.compile(r"\.(?:test|spec)\.|_test\.(?:py|dart|[mc]?[jt]sx?)$")
NOT_APPLICABLE_REASON_SEPARATOR = re.compile(r"\s+—\s+\S")
SECTION_HEADING = re.compile(r"(?m)^## +([^\n]+)\n")
DOCUMENT_SECTION = re.compile(r"(?m)^##[ \t]+([^\n]+)\n")
NOT_APPLICABLE_WITH_REASON = re.compile(r"N/A — [^\n]+")
SURFACE_VALUE = re.compile(r"(Existing|New|Mock) — \S.+")
TEST_REFERENCE = re.compile(r"`([^`\s]+?)::(?:[^`\n]*::)?([^`\n]+)`")
DECISION_SECTION = re.compile(r"(?ms)^## Decision\n(.*?)(?=^## |\Z)")
NONE_VALUE = re.compile(r"(?i:none)(?:[.;:](?:\s.*)?|\s+[—–-]\s.*)?")
DELIVERY_TARGET_FIELD = re.compile(r"(?im)^\s*(?:[-*+]\s+)?Delivery target\b")
CHECKBOX_LABEL = re.compile(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+\[([^]\n]*)\](?:\s|$)")
CHECKBOX_REST = re.compile(r"(?m)^\s*(?:[-*+]|\d+[.)])\s+\[[^]\n]*\](.*)$")
PLACEHOLDER_STATUS = re.compile(
    r"(?i)^(?:pending|none|blocked|n/a|unavailable|not (?:run|inspected|captured))\b"
)

SECTIONS = (
    "Outcome + scope",
    "Repository context",
    "Decisions + authorization",
    "Acceptance + steps",
    "Baseline + execution",
    "Risks + recovery",
    "ux_reference",
    "Verification",
)
STAGES = ("Draft", "Ready", "Complete")
BUILD_STEP = "During the build, run this check with --plan-stage Ready"
DRAFT_STEP = f"; files other than plans changed, so get approval for the plan and set its Status to Ready before you build. {BUILD_STEP}"
OTHER_PLAN = ". If that plan is for another task, add a plan for this change."
HANDOFFS = ("Clarification", "Approval")
PLACEHOLDERS = re.compile(
    r"(?im)\[TODO:|^\s*(?:#\s+|[\w +]+:\s*)?(?:TODO(?::[^\n]*)?|TBD|<(?!https?://)[^>\n]+>)\s*$"
)


def is_plan_path(path: Path) -> bool:
    return path.name.lower() == "plan.md" and (
        path.parent == Path(".") or path.parts[0] == "features"
    )


CAPTURES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".mp4", ".mov", ".webm"}


def plan_files(root: Path, env: dict[str, str] | None = None) -> list[Path]:
    key = ("plan_files", str(root))
    return list(keep("listings", key, lambda: _plan_files(root, env)))


def _plan_files(root: Path, env: dict[str, str] | None) -> list[Path]:
    listing = ("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--")
    places = (":(icase)plan.md", ":(icase,glob)features/**/plan.md", *left_out())
    if env is None:
        command = [*GIT_LISTING, *listing, *places]
        names = subprocess.check_output(command, cwd=root, text=True)
    else:
        names = _git_output(root, *GIT_LISTING[1:], *listing, *places, env=env)
    return [
        root / name
        for name in sorted(set(names.split("\0")) - {""})
        if is_plan_path(Path(name))
        and (root / name).is_file()
        and not (root / name).is_symlink()
    ]


def plan_folders(root: Path, head: str = "HEAD") -> set[Path]:
    plans = judged_plans(root, head)
    return {path.parent.relative_to(root) for path in plans} - {Path(".")}


def is_plan_capture(name: str, folders: set[Path]) -> bool:
    return Path(name).suffix.lower() in CAPTURES and bool(
        folders.intersection(Path(name).parents)
    )


def planning_only(root: Path, names: set[str]) -> bool:
    """Markdown and captures, such as screenshots, kept in a feature plan's folder."""
    folders = plan_folders(root)
    return all(
        Path(name).suffix.lower() == ".md" or is_plan_capture(name, folders)
        for name in names
    )


def is_documentation(path: Path, owner_language: str | None = None) -> bool:
    """Plans and Markdown, except nested Markdown a JavaScript site may build from."""
    markdown = path.suffix.lower() == ".md" and path.name != "AGENTS.md"
    site = owner_language == "javascript" and path.parent != Path(".")
    return is_plan_path(path) or (markdown and not site)


def report_stage(
    failed: bool,
    stage: str | None,
    gates: list[str],
    quick: bool = False,
    static: bool = False,
    ran: int = 1,
    others: tuple[list[str], list[str], list[str], list[str], bool] | None = None,
) -> None:
    from gate_schedule import CI_LEAVES
    from gate_times import STOP_LOOK

    owed = CI_LEAVES.owed if CI_LEAVES.is_set() else ()
    if failed:
        from run_recap import recap

        where = recap(gates, others)
        print(f"Hard Eng: verification failed{where}; the next stage is blocked.")
        return
    if STOP_LOOK == ["passed"]:
        print(f"Hard Eng: gates run in this look: {ran}; plan stage: {stage}.")
    elif ran == 0:
        print(f"{NO_GATES}; no gate verified this change.")
    elif stage == "Ready":
        print(PLANNING_PASS)
    elif stage == "Complete" and not owed:
        from plan_runs import complete_line

        print(STATIC_PASS if static else QUICK_PASS if quick else complete_line())
    if owed:
        print(f"Hard Eng: no gate failed here; owed to CI: {', '.join(owed)}.")


def field(content: str, name: str) -> str:
    values = re.findall(rf"(?m)^{re.escape(name)}: *(.*)$", content)
    if len(values) != 1:
        raise ValueError(f"plan needs one '{name}:' field, found {len(values)}")
    if not values[0].strip():
        raise ValueError(
            f"'{name}:' needs text on the label's line; a list may follow it"
        )
    return values[0].strip()


def header_status(content: str) -> str:
    """The plan's own Status sits above its first section; slices may carry theirs."""
    return field(content.split("\n## ", 1)[0], "Status")


def plan_status(content: str) -> str | None:
    """Plans written before the Status field are historical, not active."""
    try:
        return header_status(content)
    except ValueError:
        return None


def _collect(errors: list[str], check: Callable[[], object], prefix: str = "") -> None:
    try:
        check()
    except ValueError as error:
        errors.extend(prefix + entry for entry in fault_entries(error))


def proof(content: str, allowed: set[str]) -> None:
    errors: list[str] = []
    try:
        result = field(content, "Result")
        if result not in allowed:
            errors.append(f"plan Result {result!r} must be one of {sorted(allowed)}")
    except ValueError as error:
        errors.extend(fault_entries(error))
    _collect(errors, lambda: evidence_field(content, "Evidence"))
    if errors:
        raise PlanFaults(errors, separator="; ")


def evidence_field(content: str, name: str) -> str:
    value = field(content, name)
    if PLACEHOLDER_STATUS.match(value):
        raise ValueError(
            f"plan {name} must describe actual proof, not a pending result"
        )
    return value


def _answers(line: str, marker: re.Match[str]) -> bool:
    after = line[marker.end() :].lstrip("`*_")
    if NOT_APPLICABLE_REASON_SEPARATOR.match(after):
        return False
    head = line[: marker.start()].rstrip(" `*_")
    if not (bare := head.lstrip(" -*+")) or head.endswith((":", ";", "|", "→", "->")):
        return True
    return bare[0] + bare[-1] == "[]" or after.strip(" `*_") in {"", ".", "!", "?"}


def _parse_sections(
    content: str, *, allow_placeholders: bool = False
) -> tuple[dict[str, str], list[str]]:
    errors: list[str] = []
    if not allow_placeholders and PLACEHOLDERS.search(content):
        errors.append("plan contains unfilled template placeholders")
    if not TITLE_LINE.search(content):
        errors.append("plan needs a title")
    parts = split_outside_code(SECTION_HEADING, content + "\n")
    headings = [heading.strip() for heading in parts[1::2]]
    sections = dict(zip(headings, parts[2::2]))
    for heading in SECTIONS:
        if headings.count(heading) != 1 or not sections[heading].strip():
            errors.append(f"plan needs one filled '## {heading}' section")
    bare = [
        f"line {number}: {line.strip()[:60]}"
        for number, line in enumerate(content.splitlines(), 1)
        if any(
            not NOT_APPLICABLE_REASON_SEPARATOR.match(line[marker.end() :])
            and _answers(line, marker)
            for marker in NOT_APPLICABLE_WORD.finditer(line)
        )
    ]
    if bare:
        errors.append(
            f"plan N/A needs an inline reason: N/A — reason; {'; '.join(bare)}; add the reason after each N/A"
        )
    return sections, errors


def plan_sections(content: str, *, allow_placeholders: bool = False) -> dict[str, str]:
    sections, errors = _parse_sections(content, allow_placeholders=allow_placeholders)
    if errors:
        raise PlanFaults(errors, separator="; ")
    return sections


def usability_lines() -> list[str]:
    """The rule lines of the Usability list in the UX reference, each without its `  - ` marker."""
    reference = Path(__file__).resolve().parents[1] / UX_REFERENCE
    try:
        lines = reference.read_text().splitlines()
    except OSError as error:
        raise ValueError(
            f"UX Rules cannot read {UX_REFERENCE}: {error}; restore it with `git checkout HEAD -- {UX_REFERENCE}`"
        ) from error
    start = [n for n, line in enumerate(lines) if line.startswith("- Usability =")]
    found: list[str] = []
    for line in lines[start[0] + 1 :] if start else []:
        if not line.startswith("  - "):
            break
        found.append(line[4:])
    return found


def usability_rules() -> list[tuple[str, list[str]]]:
    """The Usability rule names of the UX reference, each with the unit words its Pass line counts."""
    rules = []
    for line in usability_lines():
        name, marker, rest = line.partition(" (count: ")
        if marker:
            units = rest.partition("):")[0].split(", ")
        else:
            name, units = name.partition(":")[0], list[str]()
        rules.append((name, units))
    if not rules:
        raise ValueError(f"{UX_REFERENCE} has no '- Usability =' list")
    return rules


def rule_lines(content: str) -> list[str]:
    """The rule lines below the `Rules:` label: `-` or `*` bullets, a wrapped line joins the one above, a blank line or a field label ends them."""
    found: list[str] = []
    below = False
    for raw in content.split("\n"):
        line = raw.strip()
        if below and not line and found:
            break
        if below and line[:2] in {"- ", "* "}:
            found.append(line[2:].strip())
        elif below and line:
            head = raw.partition(":")[0]
            if not found or (raw[:1].isupper() and head.replace(" ", "").isalnum()):
                break
            found[-1] += " " + line
        below = below or raw.startswith("Rules:")
    return found


def split_rule_line(line: str) -> tuple[str, str, str, str]:
    """The rule name without its marker, then the verdict, the text and the problem, if any."""
    head, marked, tail = line.partition("): ")
    before = head.partition(" (count")[0]
    if marked and "(count" in head and ": " not in before:
        label, rest = before, tail
    else:
        label, _, rest = line.partition(": ")
    verdict, _, after = rest.partition(" ")
    dash = after.strip()[:1] in {"—", "–", "-"}
    text = after.strip()[1:].strip() if dash else ""
    if verdict not in {"Pass", "Fail", "N/A"}:
        return label, verdict, text, "needs Pass, Fail or N/A"
    problem = "" if text else "needs text after the dash"
    return label, verdict, text, problem if dash else "needs a dash after the verdict"


def ux_proof(
    content: str,
    *,
    legacy: bool = False,
    age: Callable[[], bool] | None = None,
    plan: Path | None = None,
) -> None:
    from plan_runs import ux_proof_errors

    if errors := ux_proof_errors(content, legacy=legacy, age=age, plan=plan):
        raise PlanFaults(errors, separator="; ")


def readiness_errors(
    sections: dict[str, str],
    status: str = "Ready",
    *,
    legacy: bool = False,
    age: Callable[[], bool] | None = None,
    plan: Path | None = None,
) -> list[str]:
    errors = []
    for name in ("Baseline + execution", "ux_reference"):
        if not sections.get(name, "").strip():
            continue
        try:
            if name == "Baseline + execution":
                proof(sections[name], {"Passed"})
            else:
                ux_proof(sections[name], legacy=legacy, age=age, plan=plan)
        except ValueError as error:
            errors.extend(f"{name}: {entry}" for entry in fault_entries(error))
    from plan_coverage import coverage_errors
    from plan_runs import run_errors

    if sections.get("Verification", "").strip():
        errors += run_errors(sections["Verification"], status, legacy, age)
    return errors + coverage_errors(sections, legacy, age, plan)


def no_blockers(text: str) -> bool:
    """'None', optionally followed by a note such as 'None. Scope was settled in chat.'"""
    return NONE_VALUE.fullmatch(text) is not None


def draft_handoff(sections: dict[str, str]) -> tuple[str | None, str | None, list[str]]:
    """Validate the declared Draft pause without treating it as authorization."""
    decisions = sections["Decisions + authorization"]
    found: dict[str, str] = {}
    errors: list[str] = []
    for name in ("Handoff", "Blockers"):
        _collect(errors, lambda n=name: found.__setitem__(n, field(decisions, n)))
    handoff, blockers = found.get("Handoff"), found.get("Blockers")
    if handoff is not None and handoff not in HANDOFFS:
        errors.append("Handoff must be Clarification or Approval")
    elif handoff is not None and blockers is not None:
        question = not no_blockers(blockers) and PLACEHOLDERS.search(blockers) is None
        if handoff == "Clarification" and not question:
            errors.append("Clarification needs concrete Blockers")
        elif handoff == "Approval" and not no_blockers(blockers) and not question:
            errors.append("Approval Blockers must be None or a concrete decision")
    return handoff, blockers, errors


def planning_feedback(
    root: Path, changed: set[str], pushed: Collection[str] = ()
) -> tuple[str, bool]:
    """The notice of the Draft plans, and whether one holds the turn; a waiting plan that is not in `changed` or in the session's own `pushed` files is only counted."""
    paths = {str(path.relative_to(root)): path for path in plan_files(root)}
    selected = changed.intersection(paths)
    messages: list[str] = []
    waiting: list[str] = []
    unfinished = False
    for name, path in paths.items():
        own = name in changed or name in pushed
        if selected and not own:
            continue
        content = read_plan(path)
        if plan_status(content) != "Draft":
            continue
        errors, stuck = draft_errors(content)
        if stuck and name not in changed:
            from change_size import held_by_base

            if selected or held_by_base(root, path):
                continue
        noted, holds = design_notice(root, path, errors, stuck)
        if holds or own:
            unfinished |= holds
            messages.append(f"{name}: {noted}")
        else:
            waiting.append(name)
    if messages:
        return "Hard Eng: Planning incomplete — " + " | ".join(messages), unfinished
    shown = ", ".join(waiting[:3]) + (", …" if len(waiting) > 3 else "")
    text = f"Hard Eng: plans that wait for an answer, outside this session's open changes: {len(waiting)} ({shown})"
    return text if waiting else "", False


def build_in_progress(root: Path, changed: set[str]) -> bool:
    """Ready plans with pending verification are mid-build, not finished."""
    paths = plan_files(root)
    selected = [path for path in paths if str(path.relative_to(root)) in changed]

    def building(text: str) -> bool:
        sections = plan_sections(text, allow_placeholders=True)
        return (
            header_status(text) == "Ready"
            and field(sections["Verification"], "Result") == "Pending"
        )

    try:
        contents = carried_by_steps(root, selected or paths, building)
        # Complete plans are validated as usual; the unfinished ones decide.
        active = [
            text for text in contents if plan_status(text) not in {None, "Complete"}
        ]
        return bool(active) and all(building(text) for text in active)
    except (OSError, ValueError, KeyError):
        return False


def touched_since_update(path: Path) -> bool:
    """A long-lived branch differs from its base in every plan; only a commit after the last Hard Eng update that touches the plan counts, and an update with no parent in this history counts every plan."""
    log = (path.parent, "log", "-1", "--format=%H %P")
    try:
        if _git_output(path.parent, "status", "--porcelain", "--", path.name).strip():
            return True
        updated, *parents = _git_output(*log, "--", f":/{SOURCE_FILE}").split() or [""]
        after = ("--no-merges", "--ancestry-path", f"{updated}..HEAD", "--", path.name)
        return not parents or bool(_git_output(*log, *after).strip())
    except (subprocess.CalledProcessError, OSError):
        return True


def lazy_age(path: Path) -> Callable[[], bool]:
    asked: list[bool] = []

    def age() -> bool:
        asked[:] = asked or [touched_since_update(path)]
        return asked[0]

    return age


def reasoned(value: str, name: str) -> None:
    lowered = value.lower()
    if lowered.startswith("none") and not lowered[4:].strip(" \t—–-.:,;"):
        raise ValueError(f"'{name}:' needs a reason; write `None — <reason>`")


def validate_plan(
    path: Path,
    *,
    changed: bool = True,
    age: Callable[[], bool] | None = None,
) -> str:
    """Unchanged Complete plans predate later rules such as the E2E field."""
    from plan_runs import active_plan_errors

    content = read_plan(path)
    sections, errors = _parse_sections(content)
    try:
        status = header_status(content)
    except ValueError as error:
        errors.extend(fault_entries(error))
        raise PlanFaults(errors, separator="; ") from error
    if status not in STAGES:
        errors.append("plan Status must be Draft, Ready or Complete")
        raise PlanFaults(errors, separator="; ")
    if status == "Draft":
        if sections.get("Decisions + authorization", "").strip():
            errors.extend(draft_handoff(sections)[2])
    else:
        errors.extend(
            active_plan_errors(
                path, content, sections, status, changed=changed, age=age
            )
        )
    if errors:
        raise PlanFaults(errors, separator="; ")
    return status


def plain_path(raw: str) -> bool:
    """Whether a row word is a path that Git takes: not empty, no leading `/` and no `..` part; any other word is prose."""
    return (
        bool(raw) and not raw.startswith("/") and ".." not in PurePosixPath(raw).parts
    )


def line_references(line: str) -> list[tuple[str, str]]:
    """The `path::test` names in the text of one checkbox line, without a `[case]` suffix."""
    return [
        (path, name.split("[", 1)[0]) for path, name in TEST_REFERENCE.findall(line)
    ]


def acceptance_references(sections: dict[str, str]) -> list[tuple[str, str]]:
    """The `path::test` names of every acceptance line, whatever the form of the other lines."""
    return [
        reference
        for line in CHECKBOX_REST.findall(sections["Acceptance + steps"])
        for reference in line_references(line)
    ]


def acceptance_tests(
    sections: dict[str, str],
    *,
    late: bool = False,
) -> tuple[list[tuple[str, str]], set[str]]:
    """Each acceptance checkbox names its `path::test` or requirement ID, or N/A — reason."""
    from requirement_registry import REQUIREMENT_ID

    requirements: set[str] = set()
    missing_lines: list[str] = []
    for line in CHECKBOX_REST.findall(sections["Acceptance + steps"]):
        found = TEST_REFERENCE.findall(line)
        named = set(REQUIREMENT_ID.findall(line))
        if found:
            named = {name for name in named if not name.startswith("HE-")}
        if not found and not named and not NOT_APPLICABLE_PROOF.search(line):
            missing_lines.append(
                "Acceptance + steps line needs a `path::test name` reference, "
                f"a requirement ID or N/A — reason:{line[:80]}"
            )
        requirements |= named
    if missing_lines and not late:
        raise PlanFaults(missing_lines, separator="; ")
    return acceptance_references(sections), requirements


def _validate_target(root: Path, content: str) -> None:
    from ship_scope import plan_target_problem

    verification = plan_sections(content)["Verification"]
    if problem := plan_target_problem(root, verification):
        raise ValueError(problem)


def _validate_ready_shipping(root: Path, path: Path) -> None:
    if DELIVERY_TARGET_FIELD.search(content := read_plan(path)):
        _validate_target(root, content)


def _validate_complete_shipping(
    root: Path, path: Path, age: Callable[[], bool], *, edited: bool = True
) -> None:
    content = read_plan(path)
    if DELIVERY_TARGET_FIELD.search(content):
        _validate_target(root, content)
        return
    if not edited:
        return
    records = KEPT.get("records")
    key = ("policy", str(root))
    if (records is not None and key in records and records[key] is None) or not (
        root / "hard-eng.gates.json"
    ).is_file():
        return
    if not age():
        return
    from ship_scope import missing_target_problem

    if problem := missing_target_problem(root):
        raise ValueError(problem)


def plan_stage(root: Path, path: Path, changed: set[str], base: str) -> str:
    from plan_tests import named_test_problem

    try:
        edited = str(path.relative_to(root)) in changed
        age = lazy_age(path)
        status = validate_plan(path, changed=edited, age=age)
        scope_problem(root, path, changed, base)
        if status == "Complete" and edited:
            named_test_problem(root, plan_sections(read_plan(path)))
        if status == "Complete":
            _validate_complete_shipping(root, path, age, edited=edited)
        elif status == "Ready":
            _validate_ready_shipping(root, path)
    except ValueError as error:
        from plan_parent import stage_faults

        raise stage_faults(root, path, error) from error
    return status


def is_test_name(path: PurePosixPath) -> bool:
    name = path.name
    return (
        name.startswith("test_")
        or name.endswith(("_test.py", "_test.dart", "Tests.swift"))
        or bool(TEST_FILE_SUFFIX.search(name))
    )


def _is_test(path: PurePosixPath) -> bool:
    return bool(TEST_FOLDERS.intersection(path.parts[:-1])) or is_test_name(path)


def _git_output(
    root: Path,
    *args: str,
    env: dict[str, str] | None = None,
    answers: tuple[int, ...] = (0,),
) -> str:
    """Git's output in `root`; through the guarded runner when `env` is given, where an exit in `answers` other than 0 raises `CalledProcessError`."""
    if args[0] == "diff" and args[-1] == "--":
        args = (*args, *left_out())
    if env is not None:
        from worktree_guard import guarded_output

        return guarded_output(["git", *args], root, env, answers)
    return subprocess.check_output(
        ["git", *args], cwd=root, text=True, stderr=subprocess.DEVNULL
    )


def held_text(
    root: Path, reference: str, name: str, *, env: dict[str, str] | None = None
) -> str | None:
    try:
        if env is None:
            return _git_output(root, "show", f"{reference}:{name}")
        from worktree_guard import guarded_text

        return guarded_text(root, reference, name, env)
    except (subprocess.CalledProcessError, OSError):
        return None


def judged_text(root: Path, name: str, head: str = "HEAD") -> str:
    """The work-tree text of a plan, or its text at `head` when a caller names that commit."""
    if head != "HEAD":
        return _git_output(root, "show", f"{head}:{name}")
    return read_plan(root / name)


def origin_default(root: Path, env: dict[str, str] | None = None) -> str:
    """The remote's default branch as this clone last saw it, with no network call; empty when it saw none."""
    name = ("symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD")
    try:
        seen = _git_output(root, *name, env=env, answers=(0, 1)).strip()
    except (subprocess.CalledProcessError, OSError):
        seen = ""
    return seen.removeprefix("origin/")


def release_references(
    root: Path, *, shipping_base: str | None = None, env: dict[str, str] | None = None
) -> tuple[str, ...]:
    if shipping_base is not None:
        return f"origin/{shipping_base}", shipping_base
    given = [] if env is None else [env]  # A released judge takes no `env` here.
    key = ("release_references", str(root))
    return keep("references", key, lambda: _references(root, *given))


def _references(root: Path, env: dict[str, str] | None = None) -> tuple[str, ...]:
    from shipping import ShippingError, load_policy

    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        policy = None
    if policy:
        return f"origin/{policy['base']}", policy["base"]
    try:
        local = _git_output(
            root, "config", "--get", "init.defaultBranch", env=env, answers=(0, 1)
        ).strip()
    except (subprocess.CalledProcessError, OSError):
        local = "master"  # Git's own default when init.defaultBranch is unset.
    return "origin/main", "main", "origin/HEAD", local


def default_branch_point(
    root: Path, *, protected: tuple[str, dict[str, str]] | None = None
) -> str | None:
    if protected is not None:
        shipping_base, env = protected
        return _point(root, env, shipping_base)[0]
    return point_and_reference(root)[0]


def point_and_reference(root: Path) -> tuple[str | None, str]:
    return keep("references", ("branch_point", str(root)), lambda: _point(root))


def _point(
    root: Path, env: dict[str, str] | None = None, shipping_base: str | None = None
) -> tuple[str | None, str]:
    for reference in release_references(root, shipping_base=shipping_base, env=env):
        try:
            point = _git_output(
                root, "merge-base", "HEAD", reference, env=env, answers=(0, 1, 128)
            )
            return point.strip(), reference
        except (subprocess.CalledProcessError, OSError):
            continue
    return None, ""


def note_targets(root: Path, base: str | None, stage: str | None, quick: bool) -> None:
    """The full Ready check names each changed plan whose target stops at the PR."""
    if stage == "Ready" and not quick:
        from ship_scope import target_notes

        for note in target_notes(root, base):
            print(note, flush=True)


class ScopeError(ValueError):
    """The base names no commit, so no plan can be judged; the check stops at once."""


def validate_plans(
    root: Path, base: str | None = None, stage: str | None = None
) -> str:
    from change_size import (
        dependency_bump_needs_no_plan,
        judged_plans,
        judged_point,
        plan_not_needed,
        update_needs_no_plan,
    )
    from plan_tests import unchanged_plan_test_problem

    explicit_stage = stage is not None
    typed = base is None
    base = base or judged_point(root)
    changed = changed_files(root, base or "HEAD")
    if changed is None:
        raise ScopeError("Cannot verify plan scope; fetch or supply a valid Git --base")
    if stage is None:
        stage = "Draft" if planning_only(root, changed) else "Complete"
    # Unrelated open plans must not block a verified Hard Eng update branch or a dependency version bump.
    if update_needs_no_plan(
        root, base, changed, explicit_stage
    ) or dependency_bump_needs_no_plan(root, base, changed):
        return stage
    changed, paths, applicable = judged_plans(root, base, changed)
    unchanged_plan_test_problem(
        root, paths, [p for p in paths if str(p.relative_to(root)) in changed], changed
    )
    asks_size = bool(changed) and not any(
        str(path.relative_to(root)) in changed for path in paths
    )
    if asks_size and plan_not_needed(root):
        final_stage = stage
        del applicable[:]
    else:
        if not applicable and explicit_stage and not changed:
            applicable = paths
        if (
            (changed != set() or explicit_stage)
            and not applicable
            and (asks_size or not plan_not_needed(root))
        ):
            raise ValueError(
                "repository changes need an applicable PLAN.md; use the HE Plan template"
            )
        statuses = each_stage(
            applicable,
            lambda path: plan_stage(root, path, changed, base or "HEAD"),
            OTHER_PLAN * asks_size,
        )
        reached = any(
            STAGES.index(status) >= STAGES.index(stage) for status in statuses.values()
        )
        effective_stage = "Complete"
        for path, status in statuses.items():
            if STAGES.index(status) < STAGES.index(stage):
                from plan_runs import refuse_stage

                refuse_stage(
                    root,
                    path,
                    status,
                    statuses,
                    stage,
                    reached=reached,
                    typed=typed,
                    explicit_stage=explicit_stage,
                    asks_size=asks_size,
                )
                continue
            effective_stage = min(effective_stage, status, key=STAGES.index)
        final_stage = stage if explicit_stage or not applicable else effective_stage
    if NIGHTLY_UNCONFIGURED[0] is not root and (applicable or changed):
        from project_files import check_nightly_plan

        check_nightly_plan(root, applicable, base or "HEAD", final_stage, changed)
    return final_stage


ADR_NAME = re.compile(r"docs/adr/\d{4}-[^/]+\.md")
ADR_PREFIXES = re.compile(r"`(?!/)[^`\s]+`(?:, *`(?!/)[^`\s]+`)*")


def decision_field(content: str, name: str) -> str | None:
    found = re.search(rf"(?m)^{name}: *(.*?) *$", content.split("\n## ", 1)[0])
    return found[1] if found else None


def decision_prefixes(content: str) -> list[str]:
    line = decision_field(content, "Applies to") or ""
    return BACKTICKED_TEXT.findall(line) if ADR_PREFIXES.fullmatch(line) else []


def accepted_decisions(root: Path) -> list[tuple[str, str, list[str]]]:
    if not (root / "docs/adr").is_dir():
        return []
    args = (*GIT_LISTING[1:], "ls-files", "--cached", "--others", "--exclude-standard")
    names = _git_output(root, *args, "-z", "--", "docs/adr").split("\0")
    found = []
    for name in sorted(set(names) - {""}):
        path = root / name
        if ADR_NAME.fullmatch(name) and path.is_file() and not path.is_symlink():
            content = path.read_text(errors="replace")
            prefixes = decision_prefixes(content)
            if prefixes and decision_field(content, "Status") == "Accepted":
                found.append((name, content, prefixes))
    return found


def validate_decisions(root: Path, base: str | None = None) -> None:
    point = base or default_branch_point(root) or "HEAD"
    changed = changed_files(root, point)
    if changed is None:
        raise ValueError(
            "Cannot verify decision scope; fetch or supply a valid Git --base"
        )
    found = []
    for name in sorted(changed):
        path = root / name
        if ADR_NAME.fullmatch(name) and path.is_file():
            content = path.read_text(errors="replace")
            superseded = (decision_field(content, "Status") or "").startswith(
                "Superseded"
            )
            if not superseded and not decision_prefixes(content):
                found.append(
                    f"{name} needs an 'Applies to:' line under Status listing path "
                    "prefixes in backticks, such as Applies to: `src/payments/`"
                )
    if accepted := accepted_decisions(root):
        before: list[str] = []
        try:
            listed = _git_output(root, "ls-tree", "-r", "--name-only", "-z", point)
            before = names_seen(listed.split("\0"))
        except (subprocess.CalledProcessError, OSError):
            pass
        now = regular_files(root, listed_with_blobs(root))[1]
        for name, _, prefixes in accepted:
            found += [
                f"{name}: this change removes the last file under {prefix}; update the "
                "decision's 'Applies to:' line or mark it Superseded"
                for prefix in prefixes
                if any(file.startswith(prefix) for file in before)
                and not any(file.startswith(prefix) for file in now)
            ]
    if found:
        raise ValueError(
            "HE-ADR-SCOPE: Decision records are out of date: " + "; ".join(found)
        )


def validate_records(root: Path, base: str | None) -> None:
    from commit_attribution import validate_attribution
    from requirement_registry import validate_requirements

    problems: list[str] = []
    _collect(problems, lambda: validate_decisions(root, base))
    _collect(problems, lambda: validate_attribution(root, base))
    _collect(problems, lambda: validate_requirements(root))
    if problems:
        raise ValueError("\n".join(problems))


def validate_documents(root: Path) -> None:
    for name, required in (
        ("PRODUCT.md", ("Users", "Problem", "Product Purpose", "Boundaries")),
        ("DESIGN.md", ("Overview", "Components", "Do's and Don'ts")),
    ):
        path = root / name
        if not path.is_file():
            raise ValueError(f"{name} is required; fill it from the actual project")
        content = path.read_text().strip()
        if not content:
            raise ValueError(f"{name} is empty; fill it from the actual project")
        if "[todo:" in content.lower():
            raise ValueError(f"{name} contains unfilled template prompts")
        if not DOCUMENT_TITLE.search(content):
            raise ValueError(f"{name} needs a document title using '# Title'")
        parts = DOCUMENT_SECTION.split(content + "\n")
        sections = dict(zip((heading.strip() for heading in parts[1::2]), parts[2::2]))
        for heading in required:
            if not sections.get(heading, "").strip():
                raise ValueError(f"{name} needs a filled '## {heading}' section")
        order = [
            heading.strip() for heading in parts[1::2] if heading.strip() in required
        ]
        if order != list(required):
            raise ValueError(
                f"{name} sections must follow the template order without duplicates"
            )


def plan_base(
    root: Path, base: str | None, plan_stage: str | None, full: bool = False
) -> str | None:
    from shipping import passed_branch_point

    if full or base is not None or plan_stage is None:
        return base
    if point := passed_branch_point(root):
        msg = f"Base-branch commit {point} passed the required CI checks; checking only changes since it."
        print(msg, flush=True)
    return point
