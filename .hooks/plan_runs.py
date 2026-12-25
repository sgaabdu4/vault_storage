"""The E2E and Real service lines of a plan's Verification section; the form proves no truth."""

import re
import sys
from collections.abc import Callable
from pathlib import Path

import plans
from plan_parent import outside_code, read_plan
from project_files import git_stdout, keep

RUN_LINE = re.compile(r"(Required|Passed|Delivery|N/A) — (\S.*)")
NO_EVIDENCE = re.compile(r"(?i)^(pending|none|blocked|n/a)\b")
DEPLOY_TARGET = re.compile(r"(?im)^\s*(?:[-*+]\s+)?Delivery target:\s*Deploy\s*$")
SERVICE_FIRST = re.compile(r"[^:]*\S: \S")
USER_SKIP = re.compile(r"(?i)user, (?:[^:]|:(?=\S))*?\S: \S")
PERSON_QUOTE = re.compile(r"\"([^\"\n]{3,})\"|“([^”\n]{3,})”")
E2E_LINE = re.compile(r"(?:[\W_]|\[[ x]\])*e2e\b", re.IGNORECASE)
OWN_TEST_PROJECT = (
    "the project's own test or staging project: one that `environments/`, the "
    "project's rules or its documents on the base branch name for tests. A name "
    "that your own change adds is no approval."
)
SKIPS = {
    "Real service": (
        "the line",
        "Real service: N/A — user, this session: <reason>, ",
        (
            "Set the line to `Real service: Required — <service>: <the calls that "
            f"will run>`, and do the run in {OWN_TEST_PROJECT} Only when none of "
            "these names one, ask the person for a test account."
        ),
    ),
    "E2E": (
        "the line",
        "E2E: N/A — user, this session: <reason>, ",
        "Set the line to `E2E: Required — <the journey>`, and run the journey.",
    ),
    "source": (
        "the entry",
        "<the source>, <the part> not read, excluded by the user, ",
        (
            "Read the excluded part in full, and change the entry to "
            "`<the source>, read in full`."
        ),
    ),
}


def skip_kind(line: str) -> str:
    """Which skip a plan line holds: `source` for an excluded source, else the E2E or Real service line."""
    if "excluded by the user" in line.lower():
        return "source"
    return "E2E" if E2E_LINE.match(line) else "Real service"


def skip_cases(kind: str) -> str:
    """What to do with a skip that quotes none of the person's words; `kind` is `Real service`, `E2E` or `source`."""
    thing, start, work = SKIPS[kind]
    return (
        "\n  - The person decided the skip in this session: write "
        f'{thing} as `{start}"<the person\'s words>"`. For a short answer such as '
        f'`yes`, write `{start}asked "<your question>", the user said "yes"`. Copy '
        "the person's words and your question exactly as they were written."
        "\n  - The person decided it in another session on this machine, such as "
        "the coordinator's, and you have their exact words: write it as above and "
        "add `(session <that session's ID>)`."
        "\n  - The person decided it in another place, such as a chat you have no "
        "ID or exact words for, "
        f"or you cannot tell: do not change {thing} before the person answers. Ask "
        "the person to confirm the skip. Use one question for all the skips and "
        f"exclusions of the plan that need this. After a yes, write {thing} as "
        "above. After a no, do the work."
        f"\n  - The person did not decide it: do the work. {work}"
        "\n  Never give words as the person's that the person did not write."
    )


ONLY_PLACEHOLDER = re.compile(r"(?i)(?:pending|none|blocked|n/a)\W*")
NOT_REAL = re.compile(
    r"(?i)\b(?:fakes?|faked|mocks?|mocked|stubs?|stubbed|test doubles?|in-memory)\b"
)
TEST_ENVIRONMENTS = "environments"
NOT_TEST_PROJECTS = frozenset({"local", "production", "prod", "live", "schema"})
HOOK_COMMANDS = frozenset({"stop", "session", "pre-push"})
HOOK_FLAGS = frozenset({"--quick", "--commit-secrets"})
E2E = "E2E"
REAL = "Real service"
REAL_HELP = (
    "write one line under Verification: `Real service: Required — <service>: <the "
    "calls that will run>`, `Real service: Passed — <service>: <what ran and what "
    "the service returned>` (first run the calls through `python3 .hooks/hard-eng.py "
    "real-service --plan <plan> --target <test project> -- <command>`, which records "
    "the run), or `Real service: N/A — <reason that the change calls "
    f"no outside service>`. Do the run in {OWN_TEST_PROJECT} With no approved test account, keep Required, set the "
    "plan to Draft and ask the user for one. If the user decides to skip the run, write "
    "`Real service: N/A — user, this session: <reason>, \"<the person's "
    'own sentence from this session that decides the skip>"`, or with that sentence '
    "from the session where the person decided, and `(session <its ID>)`"
)
FORMS = {
    E2E: (
        ("Required", "Passed", "Delivery", "N/A"),
        "concrete journey/evidence or reason",
        "run the journey and record Passed evidence",
        "actual runtime evidence",
    ),
    REAL: (
        ("Required", "Passed", "N/A"),
        "see the forms below",
        "run the changed calls one time against the real service and record Passed evidence",
        "what ran against the real service and what it returned",
    ),
}


def run_line(verification: str, name: str, status: str) -> tuple[str, str]:
    kinds, needs, run, evidence = FORMS[name]
    match = RUN_LINE.fullmatch(plans.field(verification, name))
    if match is None or match[1] not in kinds:
        raise ValueError(
            f"plan {name} needs {', '.join(kinds[:-1])} or {kinds[-1]}: {needs}"
        )
    if status == "Complete" and match[1] == "Required":
        raise ValueError(f"complete plan {name} is still Required; {run}")
    if match[1] == "Passed" and NO_EVIDENCE.match(match[2]):
        raise ValueError(f"plan {name} Passed needs {evidence}")
    if match[1] == "Delivery" and not DEPLOY_TARGET.search(verification):
        raise ValueError(
            f"delivery {name} requires Delivery target: Deploy and configured delivery checks"
        )
    return match[1], match[2]


def staging_names(root: Path) -> dict[str, str]:
    """Each service key of a test or staging environment file, mapped to that file: a service key holds an object with a set value."""
    import json

    named: dict[str, str] = {}
    folder = root / TEST_ENVIRONMENTS
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
        if path.stem in NOT_TEST_PROJECTS or path.stem.endswith(".schema"):
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        file = f"{TEST_ENVIRONMENTS}/{path.name}"
        for key, value in data.items():
            if isinstance(value, dict) and any(
                v not in (None, "") for v in value.values()
            ):
                named.setdefault(key.lower(), file)
    return named


def _skipped_test_project(text: str, plan: Path) -> tuple[str, str] | None:
    from plan_controls import plan_root

    root = plan_root(plan)
    named: dict[str, str] = staging_names(root) if root is not None else {}
    words = "".join(c if c.isalnum() or c in "_-" else " " for c in text).split()
    for word in words:
        if (file := named.get(word.lower())) is not None:
            return word, file
    return None


def staging_skip_problem(plan: Path) -> str | None:
    """Why a user skip of the real-service run is refused: a file in environments/ names a test project for that service."""
    from plans import plan_sections

    try:
        verification = plan_sections(read_plan(plan)).get("Verification", "")
        kind, text = run_line(verification, REAL, "Complete")
    except (OSError, UnicodeError, ValueError):
        return None
    if kind != "N/A" or not USER_SKIP.match(text):
        return None
    if (hit := _skipped_test_project(text, plan)) is None:
        return None
    return (
        f"{REAL} N/A — user names {hit[0]}, and {hit[1]} names a test "
        "project for it; run the changed calls there and write Passed. If that file "
        "points at production, move it into production.json and update each "
        "reader of the old file name. While a test project "
        "for this service exists, a user skip of the service is refused "
        "(HE-REAL-SERVICE-RUN)"
    )


def staging_skip_check(root: Path, changed: set[str]) -> None:
    """The full check refuses each changed plan whose user skip names a service with a test project; the quick check behind the Stop hook leaves it out."""
    from plan_parent import changed_parents
    from plans import is_plan_path

    if parents := changed_parents(root, changed):
        from plan_progress import required_ticks_only

        changed = changed - required_ticks_only(root, None, parents)
    problems = [
        f"{name}: {problem}"
        for name in sorted(changed)
        if is_plan_path(Path(name)) and (root / name).is_file()
        if (problem := staging_skip_problem(root / name)) is not None
    ]
    if problems:
        raise ValueError("\n".join(problems))


def cited_captures(text: str) -> list[str]:
    """The words in backticks that hold a folder and end in a capture suffix; a web address, a served address that starts with `/` or a pattern is no citation."""
    return [
        part
        for part in text.split("`")[1::2]
        if Path(part).suffix.lower() in plans.CAPTURES
        and "/" in part
        and part.split() == [part]
        and "://" not in part
        and part[0] != "/"
        and not set("*?{}<>") & set(part)
    ]


def cites_look(text: str) -> bool:
    """`judged in|by|from the look run|record`, with at most one word before `look`; all other words are free text."""
    words = text.lower().split()
    for at, word in enumerate(words):
        said = words[at + 1 : at + 6]
        if len(said) == 5 and said[2] != "look":
            del said[2]
        if (
            word.lstrip("(`'\"") == "judged"
            and said[:1] in (["in"], ["by"], ["from"])
            and said[1:3] == ["the", "look"]
            and "".join(said[3:4]).rstrip(".,;:)`'\"") in {"run", "record"}
        ):
            return True
    return False


def _look_backs(root: Path, name: str, section: str, head: str) -> bool:
    """Whether a clean look record that counts at `head` names this plan or opened one of its routes."""
    from local_ui_proof import evidence_root
    from look_pictures import Pictures
    from look_records import record_files
    from ui_plan_owner import section_routes
    from ui_proof import off_surface

    evidence = evidence_root(root)
    routes = section_routes(section)[0]
    known = Pictures.read(evidence)
    for _, record in record_files(root, head, evidence):
        images = record.get("images")
        if record.get("outcome") != "clean" or not isinstance(images, list):
            continue
        if record.get("plan") == name:
            return True
        if not routes:
            continue
        for image in images:
            shown = known.route(str(image.get("file")), str(image.get("sha256")))
            if shown and image.get("read") is True and not off_surface(shown, routes):
                return True
    return False


def _added_lines(root: Path, name: str, lines: list[str]) -> list[str]:
    """The rule lines that the plan did not hold at the branch point; a plan that is new there is compared with each plan that the branch removed, because a folder can move."""
    from plan_texts import _blob_text

    if (point := plans.default_branch_point(root)) is None:
        return lines
    if (text := _blob_text(root, point, name)) is not None:
        held = [text]
    else:
        gone = changed_plan_names(root, "D", point)
        held = [_blob_text(root, point, old) or "" for old in gone]
    old_lines: set[str] = set()
    for text in held:
        sections, _ = plans._parse_sections(text, allow_placeholders=True)
        old_lines.update(plans.rule_lines(sections.get("ux_reference", "")))
    return [line for line in lines if line not in old_lines]


def _capture_was_there(root: Path, folder: Path, cited: str) -> bool:
    """Whether the cited file exists, or the branch point holds it: a line on a file that the branch replaces names no missing proof."""
    from os.path import normpath

    places = [root / cited, folder / cited]
    if any(place.is_file() for place in places):
        return True
    point = plans.default_branch_point(root)
    names = [normpath(place.relative_to(root)) for place in places]
    return point is not None and any(
        git_stdout(root, "cat-file", "-t", f"{point}:{name}") == "blob\n"
        for name in names
    )


def _citation_problems(root: Path, name: str) -> list[str]:
    path = root / name
    content = path.read_text()
    if "\nRules:" not in content or plans.plan_status(content) != "Complete":
        return []
    sections, _ = plans._parse_sections(content, allow_placeholders=True)
    section = sections.get("ux_reference", "")
    problems: list[str] = []
    looks: list[str] = []
    citing = [
        line
        for line in plans.rule_lines(section)
        if cited_captures(line) or cites_look(line)
    ]
    for line in _added_lines(root, name, citing) if citing else []:
        label, verdict, text, _ = plans.split_rule_line(line)
        if verdict != "Pass":
            continue
        problems += [
            f"{name}: UX Rules: {label} cites `{cited}`, and that file does not exist; "
            "make the capture, or cite the one that you judged"
            for cited in cited_captures(text)
            if label != "No clutter"
            and not _capture_was_there(root, path.parent, cited)
        ]
        if cites_look(text):
            looks.append(label)
    if not looks:
        return problems
    head = (git_stdout(root, "rev-parse", "--verify", "-q", "HEAD") or "").strip()
    if not head or not _look_backs(root, name, section, head):
        judged = head[:12] or "this repository, which has no commit yet"
        problems += [
            f"{name}: UX Rules: {label} cites a look record, and no clean look record "
            f"of this plan's screens backs {judged}; run `python3 "
            f".hooks/hard-eng.py look --plan {name} <After images>`"
            for label in looks
        ]
    return problems


def cited_proof_check(root: Path, changed: set[str]) -> None:
    """The full check outside CI and a push refuses each changed Complete plan to which the branch adds a Usability Pass line that cites a capture file or a look record that is not there; CI and the copy that a push checks hold no ignored capture."""
    import os

    if any(map(os.environ.get, ("CI", "GITHUB_ACTIONS", "HARD_ENG_PUSH_REF"))):
        return
    problems = [
        problem
        for name in sorted(changed)
        if plans.is_plan_path(Path(name)) and (root / name).is_file()
        for problem in _citation_problems(root, name)
    ]
    if problems:
        raise ValueError("\n".join(problems))


def real_service(verification: str, status: str) -> None:
    kind, text = run_line(verification, REAL, status)
    reason = kind == "N/A" and not USER_SKIP.match(text)
    if reason and (word := NOT_REAL.search(text)):
        raise ValueError(
            f"plan {REAL} gives '{word[0]}' as the reason, and a fake is not the real "
            "service; a change that calls an outside service needs the real run"
        )
    if kind != "N/A" and not SERVICE_FIRST.match(text):
        raise ValueError(f"plan {REAL} {kind} needs the name of the service first")
    if kind == "Passed" and ONLY_PLACEHOLDER.fullmatch(text.partition(": ")[2]):
        raise ValueError(f"plan {REAL} Passed needs {FORMS[REAL][3]}")


def unquoted_skip(verification: str, name: str) -> bool:
    """True when the line is a skip that the user decided and quotes none of the person's words."""
    try:
        match = RUN_LINE.fullmatch(plans.field(verification, name))
    except ValueError:
        return False
    return bool(
        match
        and match[1] == "N/A"
        and USER_SKIP.match(match[2])
        and not PERSON_QUOTE.search(match[2])
    )


def run_errors(
    verification: str, status: str, legacy: bool, age: Callable[[], bool] | None
) -> list[str]:
    """A Complete plan from before the Real service rule stays valid: an unchanged one, and one last edited before the installed update."""
    errors = []
    try:
        run_line(verification, E2E, status)
    except ValueError as error:
        errors.append(f"Verification: {error}")
    try:
        if not legacy:
            real_service(verification, status)
    except ValueError as error:
        if age is None or age():
            errors.append(f"Verification: {error}; {REAL_HELP} (HE-REAL-SERVICE-RUN)")
    skipped: list[str] = (
        [] if legacy else [n for n in (E2E, REAL) if unquoted_skip(verification, n)]
    )
    if skipped and (age is None or age()):
        errors.append(
            f"Verification: plan {skipped[0]} says that the user decided the skip, "
            "but it quotes none of the person's words:"
            f"{skip_cases(skipped[0])}"
            + (" (HE-REAL-SERVICE-RUN)" if skipped[0] == REAL else "")
        )
    return errors


UX_IMAGE = re.compile(r"!\[[^\]\n]*\]\((\S[^)\n]*)\)")


def _try_field(content: str, name: str, errors: list[str]) -> str | None:
    try:
        return plans.field(content, name)
    except ValueError as error:
        errors.append(str(error))
        return None


def ux_proof_errors(
    content: str,
    *,
    legacy: bool = False,
    age: Callable[[], bool] | None = None,
    plan: Path | None = None,
) -> list[str]:
    if plans.NOT_APPLICABLE_WITH_REASON.fullmatch(content.strip()):
        return []
    errors: list[str] = []
    plans._collect(errors, lambda: plans.proof(content, {"Passed"}))
    if not UX_IMAGE.search(content):
        errors.append(
            "UX evidence needs a Markdown image reference to the rendered proposal"
        )
    if legacy and not plans.SURFACE_FIELD.search(content):
        return errors
    surface = _try_field(content, "Surface", errors)
    if surface is not None and not plans.SURFACE_VALUE.fullmatch(surface):
        errors.append(
            "UX Surface needs Existing, New or Mock — actual screen or design-system owner"
        )
    before = _try_field(content, "Before", errors)
    baseline = UX_IMAGE.fullmatch(before) if before is not None else None
    if (
        before is not None
        and baseline is None
        and not (
            (surface or "").startswith(("New — ", "Mock — "))
            and plans.NOT_APPLICABLE_WITH_TEXT.fullmatch(before)
        )
    ):
        errors.append(
            "UX Before needs exactly one Markdown image, one picture of the actual baseline; only a new app or design-system mock may explain its absence"
        )
    proposed_raw = _try_field(content, "Proposed", errors)
    proposed = UX_IMAGE.fullmatch(proposed_raw) if proposed_raw is not None else None
    if proposed_raw is not None and proposed is None:
        errors.append("UX Proposed needs a Markdown image of the rendered proposal")
    if baseline and proposed and baseline[1] == proposed[1]:
        errors.append(
            "A visible UX change needs distinct before and proposed image references"
        )
    for name in ("Capture", "Review"):
        plans._collect(errors, lambda n=name: plans.evidence_field(content, n))
    if not legacy:
        plans._collect(errors, lambda: judged_plan_controls(content, plan, age))
        plans._collect(errors, lambda: judged_rules(content, age))
    return errors


def judged_plan_controls(
    content: str, plan: Path | None, age: Callable[[], bool] | None
) -> None:
    """A plain `Controls: None — reason` line needs no part checks, so the Stop path loads no new module for it."""
    lines = [x for _, x in outside_code(content) if x.startswith("Controls:")]
    if (
        len(lines) == 1
        and lines[0].startswith("Controls: None — ")
        and lines[0][17:18].strip()
    ):
        return
    from plan_controls import judged_controls, plan_root

    judged_controls(content, plan and plan_root(plan), age)


ALWAYS_USABILITY_RULES = {
    "Hierarchy",
    "Alignment",
    "Spacing",
    "Design system",
    "Craft",
    "Accessibility",
    "Widths",
}


def _ux_verdict_errors(
    given: dict[str, list[tuple[str, str]]],
    rules: dict[str, list[str]],
    age: Callable[[], bool] | None,
) -> list[str]:
    rule_errors: list[str] = []
    na_rules: list[str] = []
    for label, ((verdict, text),) in given.items():
        if verdict == "Fail":
            rule_errors.append(
                f"UX Rules: {label} is Fail; fix the design, inspect it again and judge it again before it is shown"
            )
        elif verdict == "Pass" and (absent := uncounted(text, rules[label])):
            example = ", ".join(f"3 {unit}" for unit in rules[label])
            if "removed" in rules[label]:
                example += " (a badge, a hint, a helper line)"
            rule_errors.append(
                f"UX Rules: {label} needs a number before the word {', '.join(absent)}; write the line like `- {label}: Pass — {example}`"
            )
        elif verdict == "N/A" and label in ALWAYS_USABILITY_RULES:
            na_rules.append(label)
    if na_rules and (age is None or age()):
        rule_errors += [
            f"UX Rules: {label} applies to every screen change; judge Pass or Fail, or set `Status: Draft` with `Handoff: Clarification` and a Blocker"
            for label in na_rules
        ]
    return rule_errors


def ux_rules(content: str, age: Callable[[], bool] | None) -> None:
    """Each Usability rule gets one Pass, Fail or N/A line; a Fail or an N/A on a rule that every screen change shows cannot pass."""
    if plans.NOT_APPLICABLE_WITH_REASON.fullmatch(content.strip()):
        return
    labels = f"\n{content}".count("\nRules:")
    if labels != 1:
        raise ValueError(
            f"UX Rules is missing; judge the inspected image against each Usability rule of {plans.UX_REFERENCE} and add one line per rule; the field is a line that starts with `Rules:`"
            if not labels
            else f"plan needs one 'Rules:' field, found {labels}"
        )
    rules = dict(plans.usability_rules())
    given: dict[str, list[tuple[str, str]]] = {}
    bad = []
    for line in plans.rule_lines(content):
        label, verdict, text, problem = plans.split_rule_line(line)
        if problem:
            bad.append(f"{label or line[:40]} {problem}")
        given.setdefault(label, []).append((verdict, text))
    wrong = [
        f"{reason}: {', '.join(names)}"
        for reason, names in (
            ("not a rule", [label for label in given if label not in rules]),
            ("no line", [label for label in rules if label not in given]),
            ("two lines", [label for label, lines in given.items() if len(lines) > 1]),
            ("bad line", bad),
        )
        if names
    ]
    if wrong:
        raise ValueError(
            "UX Rules needs one `- <rule>: Pass|Fail|N/A — text` line for each Usability rule; "
            + "; ".join(wrong)
            + f"; add a line for each rule of {plans.UX_REFERENCE}"
            + (
                "; the rule lines stand in one block below `Rules:` with no empty line between them"
                if any(w.startswith("no line") for w in wrong)
                else ""
            )
        )
    rule_errors = _ux_verdict_errors(given, rules, age)
    rule_errors += unnamed_removals(given.get("No clutter", []), content, age)
    if rule_errors:
        raise ValueError("; ".join(rule_errors))


BARE_REMOVED = (
    "UX Rules: No clutter names no removed element; name each one right after "
    "the removed count, such as `2 removed (a badge, a helper line)`"
)


def unnamed_removals(
    lines: list[tuple[str, str]], content: str, age: Callable[[], bool] | None
) -> list[str]:
    """On a plan whose Surface names a route, a No clutter Pass line with removed above 0 that names no removed element; bound only where `age` judges the plan."""
    text = " ".join(said for verdict, said in lines if verdict == "Pass")
    if "removed" not in text.lower():
        return []
    from no_clutter import names_no_removal

    if not names_no_removal(text):
        return []
    from ui_plan_owner import section_routes

    if section_routes(content)[0] and (age is None or age()):
        return [BARE_REMOVED]
    return []


def uncounted(text: str, units: list[str]) -> list[str]:
    """The unit words that have no number directly before them in the Pass text."""
    words = [word.strip(",.;:()") for word in text.lower().split()]
    return [
        unit
        for unit in units
        if not any(
            word in {unit, unit.removesuffix("s")} and words[n - 1].isdigit()
            for n, word in enumerate(words)
            if n
        )
    ]


def judged_rules(content: str, age: Callable[[], bool] | None) -> None:
    """A Complete plan untouched since the last Hard Eng update may predate the Rules field."""
    try:
        ux_rules(content, age)
    except ValueError:
        if "\nRules:" in f"\n{content}" or age is None or age():
            raise


ANSWER_STARTS = ("Review declined:", "Decision:")


def _has_answer_line(content: str) -> bool:
    return any(
        line.strip().lstrip("-*+ ").lstrip().startswith(ANSWER_STARTS)
        for line in content.split("\n")
    )


def _answer_errors(
    content: str, changed: bool, age: Callable[[], bool] | None
) -> list[str]:
    if (
        not changed
        or ("Review declined:" not in content and "Decision:" not in content)
        or not _has_answer_line(content)
    ):
        return []
    from plan_texts import answer_line_errors

    bad = answer_line_errors(content)
    return bad if bad and (age is None or age()) else []


def newer_fields(
    sections: dict[str, str],
    status: str,
    *,
    legacy: bool,
    changed: bool,
    age: Callable[[], bool] | None,
) -> list[str]:
    """Old Complete plans skip Same cause; Single source and Retro bind only edited plans."""
    errors: list[str] = []
    context = sections.get("Repository context", "")
    if not legacy:
        if context.strip():
            plans._collect(
                errors,
                lambda: plans.reasoned(
                    plans.field(context, "Same cause"), "Same cause"
                ),
            )
        if sections.get("Acceptance + steps", "").strip():
            plans._collect(errors, lambda: plans.acceptance_tests(sections))
    if not changed:
        return errors
    soft: list[str] = []
    if context.strip():
        plans._collect(soft, lambda: plans.field(context, "Single source"))
    if status == "Complete" and sections.get("Verification", "").strip():
        plans._collect(
            soft,
            lambda: plans.reasoned(
                plans.field(sections["Verification"], "Retro"), "Retro"
            ),
        )
    if soft and (age is None or age()):
        errors.extend(soft)
    return errors


def active_plan_errors(
    path: Path,
    content: str,
    sections: dict[str, str],
    status: str,
    *,
    changed: bool,
    age: Callable[[], bool] | None = None,
) -> list[str]:
    errors: list[str] = []
    if decisions := sections.get("Decisions + authorization", "").strip():
        try:
            if not plans.no_blockers(plans.field(decisions, "Blockers")):
                errors.append("ready/complete plan has unresolved Blockers")
        except ValueError as error:
            errors.append(str(error))
    legacy = status == "Complete" and not changed
    soft = (age or plans.lazy_age(path)) if status == "Complete" else None
    errors.extend(
        plans.readiness_errors(sections, status, legacy=legacy, age=soft, plan=path)
    )
    errors.extend(
        newer_fields(sections, status, legacy=legacy, changed=changed, age=soft)
    )
    errors.extend(_answer_errors(content, changed, soft))
    if changed and any("[" in line.lstrip()[3:] for line in content.split("\n")):
        from plan_tests import joined_row_errors

        errors.extend(joined_row_errors(content))
    errors.extend(_journey_errors(path, content, changed, soft))
    if changed and status == "Ready":
        errors.extend(_job_errors(content, sections))
    if status == "Complete":
        if any(
            marker.lower() != "x" for marker in plans.CHECKBOX_LABEL.findall(content)
        ):
            errors.append("complete plan has unchecked requirements")
        if verification := sections.get("Verification", "").strip():
            plans._collect(
                errors, lambda: plans.proof(verification, {"Passed"}), "Verification: "
            )
            if changed and "/actions/runs/" in verification:
                errors.extend(cited_run_errors(path, verification))
    return errors


def ready_gaps(path: Path, status: str, stage: str) -> str:
    if (status, stage) != ("Draft", "Ready"):
        return ""
    content = read_plan(path)
    sections, errors = plans._parse_sections(content)
    errors += active_plan_errors(path, content, sections, "Ready", changed=True)
    return f". As Ready it also needs: {'; '.join(errors)}" if errors else ""


def due_date(verification: str) -> str:
    """The date that ends an open `Real service: Required` line after `, due `, as YYYY-MM-DD; empty when the line has no such date."""
    from datetime import date

    try:
        kind, text = run_line(verification, REAL, "Ready")
        day = text.rpartition(", due ")[2]
        real = kind == "Required" and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return ""
    return day if real else ""


def changed_plan_names(root: Path, kinds: str, *span: str) -> list[str]:
    """The plans that a Git diff of these kinds lists; `-z` keeps a name as it is, because Git quotes a letter outside ASCII in a plain listing."""
    from shipping import git

    kind = f"--diff-filter={kinds}"
    listing = ("diff", "--name-only", "--no-renames", "-z", kind)
    names = git(root, *listing, *span, "--", ":(icase)*plan.md")
    return [n for n in names.split("\0") if n and plans.is_plan_path(Path(n))]


def open_run(content: str) -> bool:
    """Whether a Ready plan leaves its real-service run open with a due date, past or not."""
    if ", due " not in content or plans.plan_status(content) != "Ready":
        return False
    sections, _ = plans._parse_sections(content, allow_placeholders=True)
    return bool(due_date(sections.get("Verification", "")))


def open_runs(root: Path, paths: list[Path]) -> list[str]:
    """The names of these plans that leave a dated real-service run open; a parent that a Complete step carries does not count."""
    waiting = [path for path in paths if path.is_file() and open_run(path.read_text())]
    if not waiting:
        return []
    from plan_parent import may_ride_along

    judged = {
        path: status
        for path in paths
        if path.is_file()
        and (status := plans.plan_status(path.read_text())) in plans.STAGES
    }
    return [
        path.relative_to(root).as_posix()
        for path in waiting
        if not may_ride_along(root, path, "Ready", judged, "Complete")
    ]


def dated_run_may_wait(root: Path) -> bool:
    """Only at a push from this machine to a branch other than the shipping base, and in the CI run of a request into the shipping base that is no merge train. The settings at the remote tip of that branch, when they are known, must agree, so a commit that renames the base opens none."""
    import os

    from process_group import policy_at
    from project_files import is_ci_env
    from push_text import PUSH_REF, PUSH_REMOTE_REF
    from ship_record import ci_request_target
    from shipping import load_policy, remote_ref

    branch = "refs/heads/"
    if ci := is_ci_env():
        train = os.environ.get("CI_MERGE_REQUEST_EVENT_TYPE") == "merge_train"
        target = "" if train else ci_request_target()
    else:
        remote = os.environ.get(PUSH_REMOTE_REF, "")
        pushed = bool(os.environ.get(PUSH_REF)) and remote.startswith(branch)
        target = remote.removeprefix(branch) if pushed else ""
    if not target or (policy := load_policy(root, required=False)) is None:
        return False
    held = policy_at(root, remote_ref(target)) or policy
    return all((judged["base"] == target) is ci for judged in (policy, held))


OPEN_RUNS = ("open runs",)


def complete_line() -> str:
    """The last line of a full check that reached Complete; a dated run that this check let wait keeps the change from being ready for ship."""
    if waiting := sorted(set(keep("references", OPEN_RUNS, list[str]))):
        return (
            f"Hard Eng: build checks passed, and the Real service run of "
            f"{', '.join(waiting)} is still open. `ship` refuses the merge until that "
            "run is Passed."
        )
    return (
        "Hard Eng: build checks passed — ready for ship; remote delivery is not "
        "verified by this check."
    )


def _open_beside_run(root: Path, path: Path) -> tuple[bool, str]:
    """Whether a dated real-service run is the only open row of a Ready plan with no steps, judged as a Complete plan with that run Passed; else why the date does not help."""
    from plan_parent import steps

    if steps(root, path):
        return False, ""
    content = path.read_text()
    sections, errors = plans._parse_sections(content)
    verification = sections.get("Verification", "")
    required = f"{REAL}: Required — "
    if required not in verification:
        return False, ""
    if not (due := due_date(verification)):
        return False, "; its open Real service row needs `, due YYYY-MM-DD` at the end"
    from gate_cache import today

    if due < today():
        return False, f"; its Real service run was due {due}"
    sections["Verification"] = verification.replace(
        required, f"{REAL}: Passed — ", 1
    ).replace("Result: Pending\n", "Result: Passed\n", 1)

    def finished() -> bool:
        return True

    errors += active_plan_errors(
        path, content, sections, "Complete", changed=True, age=finished
    )
    if not errors:
        from plan_tests import named_test_problem

        plans._collect(errors, lambda: named_test_problem(root, sections))
        plans._collect(
            errors, lambda: plans._validate_complete_shipping(root, path, finished)
        )
    if errors:
        return False, f"; its Real service run may wait, but not: {'; '.join(errors)}"
    return True, ""


def refuse_stage(
    root: Path,
    path: Path,
    status: str,
    statuses: dict[Path, str],
    stage: str,
    *,
    reached: bool,
    typed: bool,
    explicit_stage: bool,
    asks_size: bool,
) -> None:
    from plan_parent import may_ride_along

    why = ""
    if stage == "Complete" and not asks_size and dated_run_may_wait(root):
        waits = {
            item: _open_beside_run(root, item)
            for item, held in statuses.items()
            if held == "Ready"
        }
        finished = [item for item, (alone, _) in waits.items() if alone]
        if path in finished:
            name = path.relative_to(root).as_posix()
            keep("references", OPEN_RUNS, list[str]).append(name)
            return
        statuses = {**statuses, **dict.fromkeys(finished, stage)}
        reached = reached or bool(finished)
        why = waits[path][1] if path in waits else ""
    # A Draft plan claims no implementation, and a Ready parent holds the open steps; both may ride along with finished work.
    if reached and may_ride_along(root, path, status, statuses, stage):
        return
    steps = {"Draft": plans.DRAFT_STEP, "Ready": f". {plans.BUILD_STEP}" * typed}
    step = steps[status] if stage == "Complete" and not explicit_stage else ""
    raise ValueError(
        f"{path.relative_to(root)}: plan is {status}; this check requires {stage}{ready_gaps(path, status, stage) or step}{why}{plans.OTHER_PLAN * asks_size}"
    )


def cited_run_errors(path: Path, verification: str) -> list[str]:
    """A Passed E2E line that cites a CI run needs that run to have passed on this commit."""
    try:
        kind, text = run_line(verification, E2E, "Complete")
    except ValueError:
        return []
    if kind != "Passed" or "/actions/runs/" not in text:
        return []
    from plan_ci_run import ci_run_errors
    from project_files import is_ci_env
    from shipping import ShippingError, git

    if is_ci_env():
        return []
    try:
        root = Path(git(path.parent, "rev-parse", "--show-toplevel").strip())
    except ShippingError as error:
        return [
            f"Verification: plan E2E cites a CI run, and the plan is in no checkout: {error}"
        ]
    return [f"Verification: {error}" for error in ci_run_errors(root, text)]


def _journey_errors(
    path: Path, content: str, changed: bool, soft: Callable[[], bool] | None
) -> list[str]:
    if not (changed and "\nJourneys:" in content and plan_rules_run()):
        return []
    from local_stack_layout import plan_stack_root

    if plan_stack_root(path) is None:
        return []
    from plan_e2e import journey_row_errors

    return journey_row_errors(path, content, soft)


def _job_errors(content: str, sections: dict[str, str]) -> list[str]:
    ux = sections.get("ux_reference", "").strip()
    if not ux or plans.NOT_APPLICABLE_WITH_REASON.fullmatch(ux):
        return []
    if not plan_rules_run():
        return []
    from plan_e2e import screen_job_errors

    return screen_job_errors(content, sections.get("Acceptance + steps", ""))


def plan_rules_run() -> bool:
    """The stack plan rules read files, so only a full check runs them, never a hook process (Stop, session, pre-push) or a `--quick` or `--commit-secrets` check; the hooks already load this module."""
    command = {Path(sys.argv[0]).name, *sys.argv[1:2]}
    return not (HOOK_COMMANDS & command or HOOK_FLAGS & set(sys.argv))
