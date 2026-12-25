"""A step plan names its parent plan; the parent closes only after every step."""

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import override

from project_files import LEFT_OUT, keep

GATES_FILE = "hard-eng.gates.json"
PARENT_LINE = re.compile(r"(?m)^Parent:[ \t]*(.*?)[ \t]*$")


def _list_marker(line: str) -> int:
    """How long the list marker at the start of `line` is with the spaces round it; 0 with none."""
    head, space, rest = line.lstrip(" ").partition(" ")
    numbered = head[-1:] in {".", ")"} and head[:-1].isdigit() and len(head) <= 10
    if space and (head in {"-", "*", "+"} or numbered):
        return len(line) - len(rest.lstrip(" "))
    return 0


def _fence_mark(body: str) -> str:
    """The mark that opens a code block at the start of `body`; empty when none does."""
    if body[:1] not in {"`", "~"}:
        return ""
    tail = body.lstrip(body[0])
    mark = body[: len(body) - len(tail)]
    if len(mark) < 3 or (mark[0] == "`" and "`" in tail):
        return ""
    return mark


def outside_code(text: str) -> Iterator[tuple[int, str]]:
    """Each line of `text` that is not part of a fenced code block, with its number. As Markdown viewers read it: a mark of three or more backticks or tildes, at most three spaces after the margin or the list item that holds it, closed by the same mark at least as long with nothing after it; a block with no end runs to the end of the text or of its list item."""
    lines = enumerate(text.split("\n"), 1)
    if "```" not in text and "~~~" not in text:
        yield from lines
        return
    fence = ""
    column = item = 0
    for number, line in lines:
        wide = line.rstrip("\r").expandtabs(4)
        indent = len(wide) - len(wide.lstrip(" "))
        if fence and wide.strip() and indent < column:
            fence = ""
        if fence:
            end = wide.strip()
            if end.startswith(fence) and not end.strip(fence[0]):
                fence = "" if indent <= column + 3 else fence
            continue
        if marker := _list_marker(wide):
            item = marker
        elif wide.strip() and indent < item:
            item = 0
        mark = _fence_mark(wide[marker or indent :])
        if mark and (marker or indent - item <= 3):
            fence, column = mark, item
            continue
        yield number, line


def without_code(text: str) -> str:
    """`text` with each code block line written over with dots, so a search finds nothing there and each offset stays. A block with no end keeps the text as it is, so it never takes a section out of a plan."""
    kept = {number for number, _ in outside_code(f"{text}\n.")}
    if text.count("\n") + 2 not in kept:
        return text
    return "\n".join(
        line if number in kept else "." * len(line)
        for number, line in enumerate(text.split("\n"), 1)
    )


def split_outside_code(pattern: re.Pattern[str], text: str) -> list[str]:
    """`pattern.split(text)` for a pattern with one group, with no match inside a code block."""
    parts: list[str] = []
    end = 0
    for found in pattern.finditer(without_code(text)):
        parts += [text[end : found.start()], text[found.start(1) : found.end(1)]]
        end = found.end()
    return [*parts, text[end:]]


class UnreadablePlan(ValueError):
    """A plan whose bytes are not UTF-8; the message names the plan itself."""


def read_plan(path: Path) -> str:
    """The text of a plan file, the one read that every plan rule uses."""
    try:
        return path.read_text()
    except UnicodeDecodeError as error:
        folders = (folder for folder in path.parents if (folder / ".git").exists())
        name = path.relative_to(next(folders, path.parent)).as_posix()
        raise UnreadablePlan(
            f"{name}: is not valid UTF-8 (byte {error.start}); save the plan as UTF-8"
        ) from error


def plan_text(path: Path) -> str:
    return keep("listings", ("plan_text", str(path)), lambda: read_plan(path))


def header(path: Path) -> str:
    return plan_text(path).split("\n## ", 1)[0]


def parent_name(path: Path, text: str | None = None) -> str | None:
    """The plan's `Parent:` path, read from `text` when a caller judges another commit's plan."""
    above = header(path) if text is None else text.split("\n## ", 1)[0]
    found = PARENT_LINE.findall(above)
    if len(found) > 1:
        raise ValueError("plan needs one 'Parent:' line at most")
    if found and not found[0]:
        raise ValueError("'Parent:' needs the parent plan's path")
    return found[0] if found else None


def names_seen(listed: Iterable[str]) -> list[str]:
    """The names of a listing that takes no exclude path, such as `git ls-tree`, without the hidden ones."""
    return [name for name in listed if name not in LEFT_OUT]


def judged_plans(root: Path, head: str = "HEAD") -> list[Path]:
    """The plans that a check judges: the checkout's, or those that `head` holds when a caller names it."""
    if head == "HEAD":
        from plans import plan_files

        return plan_files(root)
    from plan_texts import held_plans

    return held_plans(root, head)


def judged_changed(root: Path, point: str, head: str = "HEAD") -> set[str] | None:
    """The files a check judges as changed since `point`: against the checkout, or `head` when a caller names it."""
    if head == "HEAD":
        from gate_config import changed_files

        return changed_files(root, point)
    from plan_texts import held_changed

    return held_changed(root, point, head)


def find_plan(root: Path, name: str, head: str = "HEAD") -> Path | None:

    wanted = PurePosixPath(name).as_posix().lower()
    return next(
        (
            path
            for path in judged_plans(root, head)
            if path.relative_to(root).as_posix().lower() == wanted
        ),
        None,
    )


def parent_problem(root: Path, path: Path, changed: set[str], base: str) -> None:
    """Raise when the plan's Parent line is wrong, or when a parent closes before its steps. `changed` holds the files that differ from `base`."""
    from plans import header_status

    name = parent_name(path)
    if name is None:
        return close_problem(root, path)
    parent = find_plan(root, name)
    if parent is None or parent == path:
        raise ValueError(f"Parent {name} is not a plan; name an existing plan")
    if not path.parent.is_relative_to(parent.parent) or path.parent == parent.parent:
        raise ValueError(f"Parent {name} must sit above this plan's folder")
    if parent_name(parent) is not None:
        raise ValueError(f"Parent {name} has its own Parent; steps have one level")
    if not no_screen_step(root, name, (parent, path), (changed, base)):
        status_problem(
            name, header_status(read_plan(parent)), header_status(read_plan(path))
        )


class MissingJourneys(ValueError):
    """A changed plan with no `Journeys:` line; one plan check names every such plan."""


class PlanFaults(ValueError):
    def __init__(
        self,
        entries: list[str],
        *,
        separator: str = "\n",
        invalid: frozenset[Path] = frozenset(),
    ) -> None:
        self.entries = list(dict.fromkeys(entries))
        self.separator = separator
        self.invalid = invalid
        super().__init__(*self.entries)

    @override
    def __str__(self) -> str:
        return self.separator.join(self.entries)


def fault_entries(error: ValueError) -> list[str]:
    return error.entries if isinstance(error, PlanFaults) else [str(error)]


def stage_faults(root: Path, path: Path, error: ValueError) -> ValueError:
    from plan_runs import plan_rules_run
    from plans import _collect

    name = path.relative_to(root)
    if isinstance(error, UnreadablePlan):
        return error
    if not plan_rules_run():
        return ValueError(f"{name}: {error}")
    entries = list(fault_entries(error))
    if isinstance(error, PlanFaults):
        _collect(entries, lambda: parent_name(path))
    return PlanFaults([f"{name}: {entry}" for entry in entries])


def history_jobs(
    root: Path, point: str | None, head: str = "HEAD"
) -> list[Callable[[], object]]:
    from plan_hotfix import hotfix_problem
    from plan_order import order_problem

    return [
        lambda: order_problem(root, point, head),
        lambda: hotfix_problem(root, point, head),
    ]


def judge_plans(
    jobs: list[Callable[[], object]],
    root: Path,
    point: str | None,
) -> str:
    from typing import cast

    from plans import ScopeError
    from project_files import parallel_map

    def judge(job: Callable[[], object]) -> object:
        try:
            return job()
        except ScopeError:
            raise
        except ValueError as error:
            return error

    results = parallel_map(judge, jobs)
    validation = results[0]
    if validation == "Draft":
        print_draft_notice(root, point)
    if len(jobs) > 1 and isinstance(validation, (str, PlanFaults)):
        from plan_progress import progress_check

        invalid = (
            validation.invalid if isinstance(validation, PlanFaults) else frozenset()
        )
        results.append(judge(lambda: progress_check(root, point, invalid)))
    faults: list[str] = []
    for result in results:
        if isinstance(result, ValueError):
            faults.extend(fault_entries(result))
    if faults:
        raise PlanFaults(faults)
    return cast(str, results[0])


def print_draft_notice(root: Path, point: str | None) -> None:
    """A full check that stops at Draft says what each changed Draft plan still lacks; it passes."""
    from gate_config import changed_files
    from plan_runs import plan_rules_run
    from plans import planning_feedback

    if not plan_rules_run():
        return
    changed = changed_files(root, point or "HEAD") or set()
    if notice := planning_feedback(root, changed)[0]:
        print(notice)


def each_stage(
    paths: list[Path],
    stage: Callable[[Path], str],
    note: str,
) -> dict[Path, str]:
    """Report each faulty plan in a full check. Hooks stop at the first fault."""
    from plan_runs import plan_rules_run

    stages: dict[Path, str] = {}
    faults: list[str] = []
    for path in paths:
        try:
            stages[path] = stage(path)
        except ValueError as error:
            if not plan_rules_run():
                raise ValueError(f"{error}{note}") from error
            faults.extend(f"{entry}{note}" for entry in fault_entries(error))
    if faults:
        raise PlanFaults(faults, invalid=frozenset(paths).difference(stages))
    return stages


def scope_problem(root: Path, path: Path, changed: set[str], base: str) -> None:
    """The checks that read the files the change touches: the Parent line, and with a local stack the `Journeys:` line."""
    from plan_runs import plan_rules_run

    parent_problem(root, path, changed, base)
    if plan_rules_run():
        from local_stack_layout import plan_stack_root

        if plan_stack_root(path):
            from plan_e2e import journey_line_problem

            journey_line_problem(root, path, changed)


def waits_on_design_only(root: Path, parent: Path) -> bool:
    """A Draft plan that would be Ready but for its design proof: judged as a Ready plan, its every fault is a `ux_reference` fault."""
    from plan_runs import active_plan_errors
    from plans import _parse_sections, _validate_ready_shipping, header_status

    content = read_plan(parent)
    try:
        if header_status(content) != "Draft":
            return False
        sections, errors = _parse_sections(content)
        errors += active_plan_errors(parent, content, sections, "Ready", changed=True)
        _validate_ready_shipping(root, parent)
    except (ValueError, KeyError):
        return False
    return bool(errors) and all(error.startswith("ux_reference:") for error in errors)


def screen_patterns(root: Path, scope: tuple[set[str], str], waits: str) -> list[str]:
    """The patterns that name the screen files, now and at the base when the change edits them: a change cannot take a screen file out of the list that judges it."""
    from capture_fresh import ui_patterns
    from shipping import ShippingError, git

    patterns = ui_patterns(root)
    if not patterns:
        raise ValueError(
            f"{waits}; a step may go ahead of that proof only when shipping.ui_paths "
            "in hard-eng.gates.json names the screen files, so the check can see "
            "that the step shows no screen"
        )
    changed, base = scope
    if GATES_FILE not in changed:
        return patterns
    try:
        earlier = git(root, "show", f"{base}:{GATES_FILE}")
    except ShippingError:
        return patterns
    try:
        shipping = json.loads(earlier).get("shipping", {})
        return patterns + [str(item) for item in shipping.get("ui_paths", [])]
    except (ValueError, AttributeError, TypeError):
        raise ValueError(
            f"{waits}; the list of screen files at the base cannot be read, "
            "so the check cannot see that the step shows no screen"
        ) from None


def no_screen_step(
    root: Path, name: str, plans: tuple[Path, Path], scope: tuple[set[str], str]
) -> bool:
    """Whether the step may go ahead of its parent's design proof: the step claims no screen and the change touches no screen file. A change that touches one, and a project that names no screen files, are refused here."""
    from plans import NOT_APPLICABLE_WITH_REASON, plan_sections
    from ui_proof import matches

    parent, step = plans
    try:
        claim = plan_sections(read_plan(step), allow_placeholders=True)["ux_reference"]
    except (ValueError, KeyError):
        return False
    if not NOT_APPLICABLE_WITH_REASON.fullmatch(
        claim.strip()
    ) or not waits_on_design_only(root, parent):
        return False
    waits = f"Parent {name} is Draft and waits on its design proof"
    patterns = screen_patterns(root, scope, waits)
    shown = sorted(
        item
        for item in scope[0]
        if matches(item, patterns)
        or PurePosixPath(item).name.startswith("tailwind.config.")
    )
    if shown:
        raise ValueError(
            f"{waits}; this change changes what users see ({shown[0]}), so it "
            "waits for that proof too"
        )
    return True


def rides_on_steps(root: Path, path: Path) -> bool:
    """A Draft plan that waits only on its design proof while one of its steps is Ready or Complete: the steps carry the work, so the plan holds no turn and no build."""
    from plans import header_status

    try:
        return waits_on_design_only(root, path) and any(
            header_status(read_plan(step)) in {"Ready", "Complete"}
            for step in steps(root, path)
        )
    except ValueError:
        return False


def carried_by_steps(
    root: Path, paths: list[Path], building: Callable[[str], bool]
) -> list[str]:
    """The plan texts that stand for the work in hand: a Draft parent that rides on its steps gives way to those of them that are in the middle of their build."""
    carried: dict[Path, str] = {}
    for path in paths:
        if not rides_on_steps(root, path):
            carried[path] = read_plan(path)
            continue
        for step in steps(root, path):
            if building(text := read_plan(step)):
                carried[step] = text
    return list(carried.values())


def draft_errors(content: str) -> tuple[list[str], bool]:
    """What stops a Draft plan, and whether that leaves it unfinished."""
    from plans import (
        draft_handoff,
        no_blockers,
        plan_sections,
        readiness_errors,
    )

    try:
        sections = plan_sections(content, allow_placeholders=True)
        handoff, blockers, errors = draft_handoff(sections)
        if handoff == "Approval":
            try:
                plan_sections(content)
            except ValueError as error:
                errors.extend(fault_entries(error))
            errors.extend(readiness_errors(sections))
        if not errors and handoff == "Clarification":
            shown = whole_blockers(sections["Decisions + authorization"], blockers)
            return [f"waiting for: {shown}"], False
        if errors:
            return errors, True
        errors = ["approval handoff prepared; authorization remains outside this plan"]
        if blockers and not no_blockers(blockers):
            shown = whole_blockers(sections["Decisions + authorization"], blockers)
            errors.append(f"decisions to resolve: {shown}")
        return errors, False
    except ValueError as error:
        return fault_entries(error), True


def whole_blockers(decisions: str, first: str | None) -> str | None:
    """The `Blockers:` line with the list items and indented lines below it."""
    if first is None:
        return None
    below = f"\n{decisions}".partition("\nBlockers:")[2].split("\n")[1:]
    held = [first]
    for line in below:
        if line.strip() and not (line[0].isspace() or _list_marker(line)):
            break
        held += [line.strip()] if line.strip() else []
    return " ".join(held)


def design_notice(
    root: Path, path: Path, errors: list[str], stuck: bool
) -> tuple[str, bool]:
    """The notice of a Draft plan, and whether it holds the turn. A plan whose only fault is its design proof says what need not wait."""
    notice = "; ".join(errors)
    only_design = all(error.startswith("ux_reference:") for error in errors)
    if not stuck or not only_design or not waits_on_design_only(root, path):
        return notice, stuck
    if rides_on_steps(root, path):
        return f"{notice} (its steps that show no screen go on)", False
    hint = (
        "steps that show no screen need not wait: give each a step plan "
        "with a `Parent:` line and `ux_reference: N/A — <reason>`"
    )
    return f"{notice} ({hint})", True


def status_problem(name: str, parent: str, step: str) -> None:
    if parent not in {"Ready", "Complete"}:
        raise ValueError(f"Parent {name} is {parent}; it must be Ready or Complete")
    if parent == "Complete" and step != "Complete":
        raise ValueError(
            f"Parent {name} is Complete; this step is {step} and must not be open"
        )


def plans_below(root: Path) -> dict[Path, list[Path]]:
    """The plans in the folders under each folder, in plan order."""
    from plans import plan_files

    below: dict[Path, list[Path]] = {}
    for path in plan_files(root):
        for folder in path.parent.parents:
            below.setdefault(folder, []).append(path)
    return below


def step_parent(root: Path, step: Path) -> Path | None:
    def find() -> Path | None:
        name = parent_name(step)
        return find_plan(root, name) if name else None

    return keep("listings", ("step_parent", str(root), str(step)), find)


def steps(
    root: Path, parent: Path, invalid: frozenset[Path] = frozenset()
) -> list[Path]:
    """The plans below the parent's folder whose Parent line names it."""
    below = keep("listings", ("plans_below", str(root)), lambda: plans_below(root))
    return [
        step
        for step in below.get(parent.parent, [])
        if step not in invalid and step_parent(root, step) == parent
    ]


def may_ride_along(
    root: Path, path: Path, status: str, judged: Mapping[Path, str], stage: str
) -> bool:
    """A Draft claims no implementation; a Ready parent holds the open steps."""
    from plans import STAGES

    return status == "Draft" or (
        status == "Ready"
        and any(
            STAGES.index(judged[step]) >= STAGES.index(stage)
            for step in steps(root, path)
            if step in judged
        )
    )


def named_parents(texts: Mapping[str, str]) -> set[str]:
    """The plans among the texts that another plan below their folder names as its parent."""
    from plans import is_plan_path

    held = {PurePosixPath(name).as_posix().lower(): name for name in texts}
    found: set[str] = set()
    for name, text in texts.items():
        if not is_plan_path(Path(name)):
            continue
        for line in PARENT_LINE.findall(text.split("\n## ", 1)[0]):
            parent = held.get(PurePosixPath(line).as_posix().lower())
            if (
                parent
                and parent != name
                and PurePosixPath(name).parent.is_relative_to(
                    PurePosixPath(parent).parent
                )
            ):
                found.add(parent)
    return found


def changed_parents(root: Path, changed: set[str]) -> set[str]:
    """The changed plans that another changed plan names as its parent: only a changed step makes the tick rule ask its parent for ticks. A step sits below its parent's folder, so a change with no changed plan below another's folder reads no plan text."""
    from plans import is_plan_path

    names = [
        name
        for name in changed
        if name[-7:].lower() == "plan.md" and is_plan_path(Path(name))
    ]
    folders = {name.rpartition("/")[0] for name in names}
    for folder in folders:
        while folder:
            folder = folder.rpartition("/")[0]
            if folder in folders:
                return named_parents(
                    {
                        name: read_plan(root / name)
                        for name in names
                        if (root / name).is_file()
                    }
                )
    return set()


def above_a_changed_plan(changed: set[str]) -> set[str]:
    """The changed plans with another changed plan below their folder: a step that was deleted, moved or cut loose names no parent now, and its old parent may hold only the tick."""
    folders = {
        name: name.rpartition("/")[0]
        for name in changed
        if name.rpartition("/")[2].lower() == "plan.md"
    }
    return {
        name
        for name, folder in folders.items()
        if any(below.startswith(f"{folder}/") for below in folders.values())
    }


def close_problem(root: Path, path: Path) -> None:
    from plans import header_status

    if header_status(plan_text(path)) != "Complete":
        return
    for step in steps(root, path):
        status = header_status(plan_text(step))
        if status != "Complete":
            raise ValueError(
                f"step {step.relative_to(root)} is {status}; "
                "a parent closes after every step is Complete"
            )
