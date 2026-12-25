"""A `Hotfix:` plan quotes the person and stays inside the files its steps name and a size cap; its open `Follow-up:` plan holds those files until it lands."""

import re
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from plan_parent import judged_changed, judged_plans
from plans import (
    BACKTICKED_TEXT,
    is_plan_capture,
    is_plan_path,
    judged_text,
    plan_folders,
    plan_status,
)
from project_files import keep

if TYPE_CHECKING:
    from plan_order import Branch

HOTFIX_FILES = 6
HOTFIX_LINES = 200
HEAD_BYTES = 2048
QUOTED = re.compile(r'"[^"\n]*\w[^"\n]*"|“[^”\n]*\w[^”\n]*”')
STEPS = "\n## Acceptance + steps\n"
UNQUOTED = ("git", "-c", "core.quotePath=false")


def header(text: str) -> str:
    return text.split("\n## ", 1)[0]


def fields(text: str, name: str) -> list[str]:
    return re.findall(rf"(?m)^{name}:[ \t]*(.*?)[ \t]*$", header(text))


def named_files(text: str) -> set[str]:
    """The file and folder paths in backticks on the plan's step lines; a `path::test` name gives its path."""
    steps = text.split(STEPS, 1)[1].split("\n## ", 1)[0] if STEPS in text else ""
    found = {token.split("::", 1)[0] for token in BACKTICKED_TEXT.findall(steps)}
    return {path for path in found if " " not in path and ("/" in path or "." in path)}


def covered(name: str, named: set[str]) -> bool:
    return name in named or any(
        item.endswith("/") and name.startswith(item) for item in named
    )


def follow_up(
    root: Path, plan: str, text: str, head: str = "HEAD"
) -> tuple[Path | None, str | None]:
    """The follow-up plan, or the problem with the `Follow-up:` line."""
    from plan_parent import find_plan

    values = fields(text, "Follow-up")
    if len(values) != 1 or not values[0]:
        return None, (
            f"{plan}: a Hotfix plan needs one 'Follow-up:' line: the path of the plan "
            "that holds the prevention and same-cause work, or `None — <reason>`"
        )
    if values[0].startswith("None — ") and values[0][7:].strip():
        return None, None
    found = find_plan(root, values[0], head)
    if found is None:
        return None, f"{plan}: Follow-up {values[0]} is not a plan; add it"
    return found, None


def _size(root: Path, span: list[str], names: list[str], head: str) -> tuple[int, int]:
    if not names:
        return 0, 0
    done = subprocess.run(
        [*UNQUOTED, "diff", "--numstat", "--no-renames", *span, "--", *names],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    lines, counted = 0, set()
    for entry in done.stdout.splitlines():
        added, removed, name = entry.split("\t", 2)
        lines += int(added) + int(removed) if added != "-" else 0
        counted.add(name)
    for name in set(names) - counted if head == "HEAD" else ():
        path = root / name
        lines += (
            len(path.read_text(errors="replace").splitlines()) if path.is_file() else 0
        )
    return len(names), lines


def stacked_start(
    root: Path, point: str, own: set[str], head: str = "HEAD"
) -> str | None:
    """#1135: after the hotfix plan's first commit, a commit that adds a plan other than the hotfix's and its follow-up starts work stacked on the hotfix."""
    commits = f"{point}..{head}"
    log = subprocess.run(
        [*UNQUOTED, "log", "--reverse", "--no-renames", "--format=%x00%H"]
        + ["--name-status", commits],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    started = False
    for block in log.split("\0")[1:]:
        commit, *entries = [line for line in block.splitlines() if line]
        names = [entry.split("\t", 1) for entry in entries]
        if started and any(
            state == "A" and name not in own and is_plan_path(Path(name))
            for state, name in names
        ):
            return commit
        started = started or any(name in own for _, name in names)
    return None


def own_span(
    root: Path, point: str, own: set[str], changed: set[str], head: str = "HEAD"
) -> tuple[list[str], set[str]]:
    """The diff range of the hotfix's own commits, and the files they change."""
    start = stacked_start(root, point, own, head)
    if start is None:
        return [point] if head == "HEAD" else [point, head], changed
    span = [point, f"{start}^"]
    listed = subprocess.run(
        [*UNQUOTED, "diff", "--name-only", "--no-renames", *span],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return span, set(listed.splitlines())


def own_problems(
    root: Path,
    point: str,
    plan: str,
    text: str,
    changed: set[str],
    head: str = "HEAD",
) -> tuple[list[str], bool]:
    """The problems of a hotfix plan, and whether other work is stacked on the hotfix."""
    problems = []
    quoted = fields(text, "Hotfix")
    if len(quoted) != 1 or not QUOTED.search(quoted[0]):
        problems.append(
            f"{plan}: Hotfix: needs the person's words in quotes, as "
            '`Hotfix: "<their words>" — <place>`'
        )
    found, problem = follow_up(root, plan, text, head)
    if problem:
        problems.append(problem)
    own = {plan} | ({found.relative_to(root).as_posix()} if found else set())
    span, changed = own_span(root, point, own, changed, head)
    folders = plan_folders(root, head)
    diff = sorted(
        name
        for name in changed
        if not is_plan_path(Path(name)) and not is_plan_capture(name, folders)
    )
    named = named_files(text)
    if outside := [name for name in diff if not covered(name, named)]:
        more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
        problems.append(
            f"{plan}: Hotfix — the change touches {outside[0]}{more}, which no step "
            "names; name it in a step, or move that work to the follow-up plan"
        )
    files, lines = _size(root, span, diff, head)
    if files > HOTFIX_FILES or lines > HOTFIX_LINES:
        problems.append(
            f"{plan}: Hotfix — the change has {lines} changed lines in {files} files, "
            f"more than {HOTFIX_LINES} lines or {HOTFIX_FILES} files; move the rest "
            "to the follow-up plan"
        )
    return problems, head == "HEAD" and len(span) > 1


def held_problem(
    root: Path, plan: str, text: str, changed: set[str], head: str = "HEAD"
) -> str | None:
    """An open follow-up holds the hotfix's files: only the hotfix and the follow-up's own change may touch them."""
    found, _ = follow_up(root, plan, text, head)
    if found is None:
        return None
    name = found.relative_to(root).as_posix()
    if name in changed or plan_status(judged_text(root, name, head)) == "Complete":
        return None
    named = named_files(text)
    touched = sorted(
        item
        for item in changed
        if covered(item, named) and not is_plan_path(Path(item))
    )
    if not touched:
        return None
    return (
        f"the follow-up plan {name} of hotfix {plan} is open, and this change touches "
        f"{touched[0]}, which the hotfix changed; land {name} first, or do this work "
        "under it"
    )


def is_hotfix_text(text: str) -> bool:
    return "\nHotfix:" in f"\n{header(text)}"


def _holds(root: Path, commit: str, plan: str) -> bool:
    """Whether `commit` holds the plan with its `Hotfix:` line: at the branch point it has landed, so a later edit is the follow-up's work."""
    from plans import held_text

    text = held_text(root, commit, plan)
    return text is not None and is_hotfix_text(text)


def _carried(root: Path, plan: str) -> bool:
    """A join carries a hotfix that the default branch's tip holds; its own PR into the default branch judged it, and a hand edit in the join keeps the join's review."""
    from forge import release_branch

    return _holds(root, f"refs/remotes/origin/{release_branch(root)}", plan)


def unlanded_commits(
    root: Path, point: str, head: str = "HEAD"
) -> tuple[str, set[str]] | None:
    """The default-branch commit HEAD contains and the commits in `point..HEAD` that the default branch lacks."""
    from forge import release_branch

    ref = f"refs/remotes/origin/{release_branch(root)}"
    base = subprocess.run(
        ["git", "merge-base", head, ref],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    merged = base.stdout.strip() if base.returncode == 0 else ""
    if not merged or merged == point:
        return None
    span = f"{point}..{head}"
    done = subprocess.run(
        ["git", "rev-list", span, "--not", ref],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return (merged, set(done.stdout.splitlines())) if done.returncode == 0 else None


def carried(root: Path, merged: str, plan: str, text: str) -> bool:
    """The branch brings, unchanged, a plan that the merged default-branch commit holds; the branch point may hold an older version from an earlier join."""
    from plans import held_text

    return held_text(root, merged, plan) == text


def landed_work(
    branch: "Branch",
    texts: dict[str, str],
) -> tuple[set[str], set[str] | None, str]:
    """The plans that the branch brings unchanged from the default branch, the commits that the default branch lacks, and the default-branch commit that the branch holds; None for the commits when the whole range is judged, as for a branch with no merge and no Hotfix plan."""
    if not any(map(is_hotfix_text, texts.values())) and all(
        c.files for c in branch.commits
    ):
        return set(), None, ""
    found_base = unlanded_commits(branch.root, branch.point, branch.head)
    if found_base is None:
        return set(), None, ""
    merged, unlanded = found_base
    if all(c.sha in unlanded for c in branch.commits):
        return set(), None, ""
    found = {
        name
        for name, text in texts.items()
        if carried(branch.root, merged, name, text)
        and not any(c.sha in unlanded and name in c.files for c in branch.commits)
    }
    return found, unlanded, merged


def _is_hotfix(path: Path) -> bool:
    """Every hook run asks this of every plan, so it reads only the bytes before the first section."""
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
        while b"\n## " not in head and (more := handle.read(HEAD_BYTES)):
            head += more
    return b"\nHotfix:" in b"\n" + head.split(b"\n## ", 1)[0]


def _hotfix_plans(root: Path, head: str) -> list[tuple[str, str]]:
    """The name and judged text of each Hotfix plan."""
    names = [path.relative_to(root).as_posix() for path in judged_plans(root, head)]
    if head == "HEAD":
        return [
            (name, judged_text(root, name)) for name in names if _is_hotfix(root / name)
        ]
    from plan_texts import batch_git_texts

    held = batch_git_texts(root, [f"{head}:{name}" for name in names])
    return [
        (name, judged_text(root, name, head))
        for name in names
        if is_hotfix_text(held.get(f"{head}:{name}", ""))
    ]


def _own_verdict(
    root: Path, point: str, plan: str, text: str, changed: set[str], head: str
) -> tuple[list[str], bool]:
    """The verdict on a plan the branch adds; read one time while a check keeps `references` open."""
    return keep(
        "references",
        ("own_hotfix", str(root), point, head, plan),
        lambda: own_problems(root, point, plan, text, changed, head),
    )


def _landed(root: Path) -> bool:
    """The default branch holds HEAD and is the shipping base or the branch of this push run, so its plans are the change itself."""
    from debt_change import ancestor, committed_base
    from forge import release_branch
    from ship_record import ci_target_branch

    default = release_branch(root)
    tip = f"refs/remotes/origin/{default}"
    return ancestor(root, "HEAD", tip) and (
        committed_base(root, tip) in {"", default} or ci_target_branch() == default
    )


def adds_hotfix(root: Path, point: str) -> bool:
    """The branch adds a Hotfix plan whose `Hotfix:` line no plan of its branch point has, each one it adds is valid, and it holds no work stacked on them and removes no landed Hotfix plan."""
    changed = judged_changed(root, point) or set()
    added = [
        (plan, text)
        for plan, text in _hotfix_plans(root, "HEAD")
        if plan in changed
        and not _holds(root, point, plan)
        and (not _carried(root, plan) or _landed(root))
    ]
    if not added:
        return False
    old = _hotfix_plans(root, point)
    if any(not (root / plan).is_file() for plan, _ in old):
        return False
    lines = {line for _, text in old for line in fields(text, "Hotfix")}
    verdicts = [
        _own_verdict(root, point, plan, text, changed, "HEAD")
        for plan, text in added
        if lines.isdisjoint(fields(text, "Hotfix"))
    ]
    return bool(verdicts) and not any(
        problems or stacked for problems, stacked in verdicts
    )


def hotfix_problem(root: Path, point: str | None, head: str = "HEAD") -> None:
    """Raise for a changed Hotfix plan that breaks its form, files or cap, and for a change that touches the files of an open follow-up."""
    if point is None:
        return
    changed = judged_changed(root, point, head) or set()
    if not changed:
        return
    problems: list[str] = []
    for plan, text in _hotfix_plans(root, head):
        if plan in changed and not _holds(root, point, plan):
            if not _carried(root, plan):
                problems += _own_verdict(root, point, plan, text, changed, head)[0]
        elif problem := held_problem(root, plan, text, changed, head):
            problems.append(problem)
    if problems:
        from plan_parent import PlanFaults

        raise PlanFaults(problems, separator="; ")
