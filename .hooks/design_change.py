"""HE-UI-SOURCE: what a branch adds to the design system needs a person's yes."""

import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

from change_size import judged_plans
from decision_lines import AGREED, has_real_day, owner_quotes, scan_decisions
from gate_config import changed_files
from generated_marks import generated_sources
from plan_controls import control_entries, new_part
from plan_parent import status_problem, step_parent
from plan_tests import plan_text_unchanged
from plan_texts import batch_git_texts
from plans import (
    NOT_APPLICABLE_WITH_REASON,
    _parse_sections,
    default_branch_point,
    plan_status,
)
from plans import _is_test as is_test_path
from project_files import UNOWNED
from ui_library import component_files, library_entry, parts_by_language

SETTINGS = "hard-eng.gates.json"
DESIGN_HEADER = (
    "HE-UI-SOURCE: A person says yes to each new library part and library folder. "
    "Autonomous work can use each part that UI-LIBRARY.md lists. "
    "It cannot approve a new part or folder. "
    "The rules are in .agents/skills/he/references/ui-source.md."
)


def part_question(names: list[str]) -> str:
    """The one question that asks for these new parts."""
    *rest, last = names
    if rest:
        return f"Add the new parts {', '.join(rest)} and {last}?"
    return f"Add the new part {last}?"


def folder_question(names: list[str]) -> str:
    """The one question that asks for a new folder; no question asks for several."""
    return f"Add the folder {names[0]} to the library?" if len(names) == 1 else ""


def design_question(names: list[str]) -> str:
    """The one question that asks for a change to the design source."""
    return f"Change {names[0]}?" if len(names) == 1 else ""


def yes_line(names: list[str], question: str, verb: str = "add") -> str:
    quoted = ", ".join(f'"{name}"' for name in names)
    return f'`Decision: {verb} {quoted} — asked "{question}", the owner said "yes" <YYYY-MM-DD>`'


TWO, THREE = ["<part A>", "<part B>"], ["<part A>", "<part B>", "<part C>"]
SECTION_STEP = (
    "A ux_reference section that is `N/A` must first become the full section: "
    "see Record in .agents/skills/he-plan/references/ux.md. "
    "If the branch changes a Ready or Complete plan, write in that plan and not in a Draft plan. "
)
ANSWER_STEP = (
    f"{SECTION_STEP}Then write their answer in the ux_reference section of the plan: "
)
YES_STEP = (
    "In a web library, move each name that draws nothing on the screen to a `.ts` file. "
    "With no person to answer, remove the new part and use the other parts in UI-LIBRARY.md. "
    "Write in the plan which part you want. "
    "When a person can answer, show them a picture of the part. "
    "Ask the question in the form below, word for word. "
    f"{ANSWER_STEP}"
    f"{yes_line(['<part>'], part_question(['<part>']))} "
    f"One question can ask for several parts: {yes_line(TWO, part_question(TWO))} "
    f"Three or more parts go in one line in the same way: {yes_line(THREE, part_question(THREE))}"
)
ENTRY_STEP = (
    f"{SECTION_STEP}"
    "Add one entry for each file to the `Controls:` line of the plan, with `; ` between two entries. "
    "If the line is `Controls: None — <reason>`, the first entry replaces `None — <reason>`. "
    "Commit each image in a folder that Git does not ignore. "
    "Open each image: `python3 .hooks/hard-eng.py look <image in the repository>`. "
    "Write each path from the repository root. "
    "No path holds a space, and no image path holds a `)`. "
    "The form of an entry: <control> — new `<file>` — mockup ![<name>](<image in the repository>)"
)
FOLDER_STEP = (
    "Remove the entry, or show the person the folder and the parts in it. "
    "Ask the question in the form below, word for word. "
    f"{ANSWER_STEP}"
    f"{yes_line(['<entry>'], folder_question(['<entry>']))}"
)
YES_FORM = re.compile(
    r'Decision: (?P<verb>add|change) (?P<names>"[^"]+"(?:, "[^"]+")*) — asked "(?P<question>[^"]+)", '
    r'the owner said "[^"]+" (?P<day>\d{4}-\d{2}-\d{2})(?: \(session [^()\s]+\))?'
)


def library_parts_of(texts: dict[str, str]) -> dict[tuple[str, str], list[str]]:
    return component_files(parts_by_language(texts))


def base_library(root: Path, point: str) -> list[str]:
    """The `ui_library` entries of the commit where the branch started; none when its settings hold none."""
    text = batch_git_texts(root, [spec := f"{point}:{SETTINGS}"]).get(spec, "")
    try:
        found = json.loads(text)["shipping"]["ui_library"]
    except (ValueError, KeyError, TypeError):
        return []
    return (
        [entry for entry in found if isinstance(entry, str)]
        if isinstance(found, list)
        else []
    )


def added_parts(
    root: Path, point: str, names: set[str], library: list[str], before: list[str]
) -> list[tuple[str, str]]:
    """The file and the name of each part that the library files of the branch hold and those files did not hold at `point`, by language and name."""
    held = sorted(
        name
        for name in names
        if library_entry(name, [*library, *before]) is not None
        and not name.startswith(UNOWNED)
        and not is_test_path(PurePosixPath(name))
    )
    texts = {
        name: (root / name).read_text(errors="replace")
        for name in held
        if library_entry(name, library) and (root / name).is_file()
    }
    if not (found := library_parts_of(texts)):
        return []
    old = batch_git_texts(root, [f"{point}:{name}" for name in held])
    known = library_parts_of({spec.partition(":")[2]: t for spec, t in old.items()})
    added = [
        (name, key[1])
        for key, files in found.items()
        if key not in known
        for name in files
    ]
    skipped = generated_sources(root, [name for name, _ in added]) if added else ()
    return [(name, part) for name, part in added if name not in skipped]


def changed_plans(root: Path, point: str | None, names: set[str]) -> dict[str, str]:
    """The text, by name, of each plan that a person edited on the branch and whose `ux_reference` section the plan check judges before the branch can ship. A Draft beside another plan is not judged; with only Drafts the branch cannot ship, so they count."""
    texts = {
        name: path.read_text()
        for path in judged_plans(root, point, names)[2]
        if (name := path.relative_to(root).as_posix()) in names
    }
    drafts = {name for name, text in texts.items() if plan_status(text) == "Draft"}
    riding = drafts if len(drafts) < len(texts) else set()
    specs = [f"{point}:{name}" for name in texts] if point else []
    before = batch_git_texts(root, specs)
    return {
        name: text
        for name, text in texts.items()
        if name not in riding
        and not plan_text_unchanged(before.get(f"{point}:{name}"), text)
    }


def landed_parents(root: Path, point: str, steps: Iterable[str]) -> list[str]:
    """The text at `point` of the parent plan of each of these plans: a yes that landed there was judged and proved, so it stays when the branch edits the parent. A parent that was no Ready or Complete plan, or whose section was `N/A`, gives none."""
    parents = {
        parent.relative_to(root).as_posix()
        for step in steps
        if (parent := step_parent(root, root / step))
    }
    found: list[str] = []
    specs = [f"{point}:{name}" for name in sorted(parents)]
    for spec, text in batch_git_texts(root, specs).items():
        try:
            status_problem(spec, plan_status(text) or "", "Complete")
        except ValueError:
            continue
        sections, _ = _parse_sections(text, allow_placeholders=True)
        section = sections.get("ux_reference", "").strip()
        if not NOT_APPLICABLE_WITH_REASON.match(section):
            found.append(text)
    return found


def asked_names(
    texts: list[str], question: Callable[[list[str]], str], verb: str = "add"
) -> set[str]:
    """The names, exact, that a person agreed to `verb` in the one form of a yes (see `yes_line`), in answer to the question that `question` builds from the names of the line."""
    agreed: set[str] = set()
    for text in texts:
        for _, line, decision in scan_decisions(text):
            form = YES_FORM.fullmatch(line)
            if (
                form is None
                or decision is None
                or form["verb"] != verb
                or not has_real_day(form["day"])
            ):
                continue
            names = form["names"][1:-1].split('", "')
            answers, questions = owner_quotes(decision.approval)
            if (
                len(answers) == len(questions) == 1
                and AGREED.fullmatch(answers[0])
                and form["question"] == question(names)
            ):
                agreed.update(names)
    return agreed


def new_entry_files(texts: list[str]) -> set[str]:
    """The file of each `new` entry, with its mockup, on the `Controls:` line that the plan check judges."""
    return {
        entry.partition(" — new `")[2].partition("`")[0]
        for text in texts
        for entry in control_entries(
            _parse_sections(text, allow_placeholders=True)[0].get("ux_reference", "")
        )
        or []
        if new_part(entry)[1]
    }


def with_step(found: list[str], step: str) -> list[str]:
    return [*found, step] if found else []


def part_problems(
    agreed: set[str], entered: set[str], added: list[tuple[str, str]]
) -> list[str]:
    unasked: list[str] = []
    unlisted: list[str] = []
    for name, part in added:
        if part not in agreed:
            unasked.append(f"{name}: the new part {part} has no yes from a person.")
        elif name not in entered:
            unlisted.append(f"{name}: the new part {part} has no `new` entry.")
    return [*with_step(unasked, YES_STEP), *with_step(unlisted, ENTRY_STEP)]


def folder_problems(agreed: set[str], added: list[str]) -> list[str]:
    found = [
        f"{SETTINGS}: ui_library adds {entry} with no yes."
        for entry in added
        if entry not in agreed
    ]
    return with_step(found, FOLDER_STEP)


def agreed_and_entered(
    root: Path, point: str, names: set[str], folders: set[str], parts: set[str]
) -> tuple[set[str], set[str], set[str]] | None:
    """The folders and the parts with a yes and the files with a `new` entry; None when a plan cannot be read, which the plan check reports."""
    try:
        plans = changed_plans(root, point, names)
        texts = list(plans.values())
        folders_agreed = asked_names(texts, folder_question)
        parts_agreed = asked_names(texts, part_question)
        if folders - folders_agreed or parts - parts_agreed:
            landed = landed_parents(root, point, plans)
            folders_agreed |= asked_names(landed, folder_question)
            parts_agreed |= asked_names(landed, part_question)
    except ValueError:
        return None
    return folders_agreed, parts_agreed, new_entry_files(texts)


def design_problems(
    root: Path, changed: set[str], base: str | None, library: list[str]
) -> list[str]:
    """The problems of the whole branch, from the commit where it left its base; a base with no library is a first setup and is not judged."""
    point = default_branch_point(root) or base
    if point is None:
        return []
    names = changed_files(root, point) or changed
    before = base_library(root, point) if SETTINGS in names else library
    if not before:
        return []
    parts = added_parts(root, point, names, library, before)
    folders = [entry for entry in library if entry not in before]
    if not parts and not folders:
        return []
    wanted = {part for _, part in parts}
    held = agreed_and_entered(root, point, names, set(folders), wanted)
    if held is None:
        return []
    folders_agreed, parts_agreed, entered = held
    return [
        *folder_problems(folders_agreed, folders),
        *part_problems(parts_agreed, entered, parts),
    ]


EDIT_REFUSAL = (
    "HE-UI-SOURCE: this change edits DESIGN.md, the source of the fonts, colours and sizes of the screens. "
    "Drop the edit when it changes no token, value or rule: labels and screen text live in the code. "
    "Or use a value that DESIGN.md already holds. "
    "Or ask the person, then record their yes. With no person to answer, drop the edit. "
    "Show the person the change to DESIGN.md. "
    "Ask the question in the form below, word for word. "
    f"{ANSWER_STEP}"
    f"{yes_line(['DESIGN.md'], design_question(['DESIGN.md']), 'change')}"
)


def design_yes(root: Path, point: str | None, names: set[str]) -> bool:
    """Whether a judged plan that changed since `point` records a person's yes to the DESIGN.md change (see `changed_plans`)."""
    from plan_coverage import records_yes

    texts = list(changed_plans(root, point, names).values())
    return "DESIGN.md" in asked_names(texts, design_question, "change") or any(
        records_yes(_parse_sections(text, allow_placeholders=True)[0], "DESIGN.md")
        for text in texts
    )


def edit_refusals(root: Path, changed: set[str], base: str) -> list[str]:
    """The refusal of a change to DESIGN.md since `base` in a project whose token rules read it (one that lists `ui_paths`), unless a plan of the branch records the person's yes; a push judges the range since the last push, so the plans are read over the whole branch. A branch that leaves DESIGN.md as the shipping base holds it, such as a release, brings a landed change, so a yes in the plans since `base` counts too (#1891)."""
    from shipping import ShippingError, load_policy

    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return []
    if policy is None or not policy["ui_paths"]:
        return []
    point = default_branch_point(root)
    own = changed_files(root, point) if point else None
    landed = own is not None and "DESIGN.md" not in own
    try:
        agreed = design_yes(root, point, changed | (own or set())) or (
            landed and design_yes(root, base, changed)
        )
    except ValueError:
        agreed = False
    return [] if agreed else [EDIT_REFUSAL]
