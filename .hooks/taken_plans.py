"""The plans that a branch took unchanged from another branch. A Stop loads this module only after a check refused the turn and no gate failed."""

import hashlib
import subprocess
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import NamedTuple, NoReturn

from dependency_graph import impact_inputs
from gate_config import (
    Group,
    JsonObject,
    JsonValue,
    affected_groups,
    changed_files,
    config_groups,
    parse_config,
)
from project_files import KEPT, LEFT_OUT, git_folder, kept_text

MADE_FROM = "branch: Created from "
REFUSED_AFTER_GATES, REFUSED_BEFORE_GATES = 3, 4
SECOND_LOOKS = {REFUSED_AFTER_GATES: "passed", REFUSED_BEFORE_GATES: "owed"}
REFUSED = "refused"
FAULTS = (
    ArithmeticError,
    AssertionError,
    AttributeError,
    ImportError,
    LookupError,
    OSError,
    RuntimeError,
    SyntaxError,
    TypeError,
    ValueError,
    subprocess.SubprocessError,
)
WRITES = ("commit", "revert", "am")
TAKES_OVER = (
    "checkout: moving from ",
    "reset: moving to ",
    "clone: from ",
    "cherry-pick: ",
    "merge ",
    "pull",
    "rebase",
    "Branch: renamed ",
    "initial pull",
    "push",
)
REBASE_STOPS = ("continue)", "reword)", "squash)", "fixup)", "edit)")
# The first parent is the commit before. A merge with more parents than these is compared with these alone.
MERGED_PARENTS = range(2, 9)
NO_POLICY = ("origin/main", "main", "origin/HEAD", "master")


class Move(NamedTuple):
    old: str
    new: str
    at: int
    reason: str


class Written(NamedTuple):
    """A commit that this checkout wrote itself, and the commits whose text it could have taken over: it wrote a plan only when the text differs from all of them."""

    commit: str
    others: tuple[str, ...]


def read_moves(text: bytes) -> list[Move]:
    """Each move of the text of a reference log, the oldest first; a line that is not whole raises an error, because the log then does not tell what happened. Only a line feed ends a line: a commit subject can hold each other line separator."""
    found = []
    for line in text.decode(errors="replace").split("\n"):
        if line:
            row, _, reason = line.partition("\t")
            words = row.split()
            found.append(Move(words[0], words[1], int(words[-2]), reason))
    return found


def moves(log: Path) -> list[Move]:
    return read_moves(log.read_bytes()) if log.is_file() else []


def moves_before(root: Path, saved: JsonObject) -> int:
    """How many moves of this checkout came before the session of this state; 0 when the state does not tell its start, so that each commit of this checkout counts as the session's own. The state holds the size that the log had at the start. A log that no longer holds that place raises an error, because commits of the session can be gone from it."""
    started, base = saved.get("started"), saved.get("base")
    if not isinstance(started, int | float):
        return 0
    log = git_folder(root) / "logs/HEAD"
    size = saved.get("log_size")
    if not isinstance(size, int):
        return moves_before_time(moves(log), started, base)
    text = log.read_bytes() if log.is_file() else b""
    early = text[:size]
    made = read_moves(early) if early.endswith(b"\n") else []
    whole = made and made[-1].new == base and all(move.at <= started for move in made)
    if len(early) < size or (size and not whole):
        raise ValueError(
            "the log of this checkout lost lines after the session started"
        )
    return len(made)


def moves_before_time(made: list[Move], started: float, base: JsonValue) -> int:
    """The same count for a state that an older Hard Eng wrote with no size. The log has whole seconds, so in the second of the start the place of the start commit decides."""
    later = [move.at >= int(started) for move in made[1:]] + [True]
    places = [
        number
        for number, (move, ends) in enumerate(zip(made, later, strict=True), 1)
        if ends and move.new == base and move.at <= started
    ]
    return places[-1] if places else sum(move.at < int(started) for move in made)


def own_commits(log: list[Move], since: int, start: str) -> list[Written]:
    """Each commit after the first `since` moves that this checkout wrote itself. Each one is compared with its parent, and with the commit before its row of commits, so that a text which the row changed and put back stays the text of the other branch; a row also ends at the start commit of the branch. During a rebase a commit is compared with the old tip and with the new base too, and a merge that stopped with each of its parents. A switch, a clean merge, a clean pick and a reset only take over what another commit made. An unknown reason counts as a commit."""
    found: list[Written] = []
    sides: tuple[str, ...] = ()
    row = ""
    for number, move in enumerate(log):
        action, _, step = move.reason.partition(": ")[0].partition(" (")
        rebases = action.startswith(("rebase", "pull")) and step
        if rebases:
            sides = (move.old, move.new) if step == "start)" else sides
            sides = () if step in ("finish)", "abort)") else sides
        if number < since:
            continue
        if move.reason.startswith("commit (merge)"):
            parents = tuple(f"{move.new}^{place}" for place in MERGED_PARENTS)
            found.append(Written(move.new, (move.old, *sides, *parents)))
        elif rebases and step in REBASE_STOPS:
            found.append(Written(move.new, (move.old, *sides)))
        elif move.reason.startswith(WRITES) or (
            move.old.strip("0") and not move.reason.startswith(TAKES_OVER)
        ):
            row = row or move.old
            found.append(Written(move.new, (row, move.old, *sides)))
            if move.new != start:
                continue
        row = ""
    return found


def branch_start(root: Path) -> tuple[str, str] | None:
    """The branch and the commit that it was made from; None when the logs do not tell it, and for a branch that was made again from its own pushed copy. It starts no process."""
    own = git_folder(root)
    shared = own / "commondir"
    logs = (own / shared.read_text().strip() if shared.is_file() else own) / "logs/refs"
    kind, _, branch = (own / "HEAD").read_text().strip().partition("ref: refs/heads/")
    made = [
        move
        for move in moves(logs / "heads" / branch)
        if move.reason.startswith(MADE_FROM)
    ]
    if kind or not branch or not made:
        return None
    _, start, created, reason = made[-1]
    source = reason.removeprefix(MADE_FROM).partition("~")[0].partition("^")[0]
    source = source.partition("@{")[0]
    for prefix in ("refs/heads/", "refs/remotes/", "remotes/"):
        source = source.removeprefix(prefix)
    remotes = logs / "remotes"
    names = [each.name for each in remotes.iterdir()] if remotes.is_dir() else []
    pushed = [moves(remotes / name / branch)[:1] for name in names]
    again = any(first and first[0].at <= created for first in pushed)
    if again or source in {branch, *(f"{name}/{branch}" for name in names)}:
        return None
    return branch, start


def held_ids(
    root: Path, commits: list[str], names: list[str]
) -> list[list[str | None] | None]:
    """For each commit the object ID of each named file, or None for a commit that does not exist; one Git process answers for them all, and it sends no file text, because a long session asks for each plan at each commit."""
    asked = [
        each
        for commit in commits
        for each in (f"{commit}^{{commit}}", *(f"{commit}:{name}" for name in names))
    ]
    shown = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname)"],
        cwd=root,
        input="\n".join([*asked, ""]).encode(),
        capture_output=True,
        check=True,
    ).stdout.split(b"\n")
    found = [line.decode() if line.isalnum() else None for line in shown[:-1]]
    step = len(names) + 1
    if len(found) != len(asked):
        raise ValueError("Git did not answer for each file")
    held = [found[row : row + step] for row in range(0, len(found), step)]
    return [None if commit is None else ids for commit, *ids in held]


def text_ids(text: str) -> set[str]:
    """The object IDs that Git gives a file with this text, with either line ending and in either kind of repository."""
    forms = [text.encode(), text.replace("\n", "\r\n").encode()]
    return {
        hashlib.new(
            kind, b"blob %d\0" % len(form) + form, usedforsecurity=False
        ).hexdigest()
        for form in forms
        for kind in ("sha1", "sha256")
    }


def base_names(root: Path) -> tuple[str, ...]:
    from shipping import load_policy

    policy = load_policy(root, required=False, nightly=False)
    return (f"origin/{policy['base']}", policy["base"]) if policy else NO_POLICY


def holders(
    root: Path, start: str, branch: str, bases: tuple[str, ...]
) -> tuple[bool, bool]:
    """Whether a branch other than this one and its own copies holds the start commit, and whether the base branch holds it."""
    listing = ["git", "for-each-ref", "--format=%(refname)", "--contains", start]
    listed = subprocess.run(
        [*listing, "refs/heads", "refs/remotes"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    heads = {name for name in listed if name.startswith("refs/heads/")}
    copies = {name for name in listed if name not in heads}
    others = heads - {f"refs/heads/{branch}"}
    # A name with one part, such as `refs/remotes/pr-12`, does not tell its branch.
    named = {name: name.split("/", 3)[3:] for name in copies}
    others |= {name for name, rest in named.items() if rest and rest != [branch]}
    known = {f"refs/{kind}/{base}" for kind in ("heads", "remotes") for base in bases}
    return bool(others), bool(known.intersection(listed))


class Unchanged(NamedTuple):
    taken: set[str]
    """The Ready plans that this branch took, and the Complete ones that the tip of the base branch does not hold in the same words."""
    same: set[str]
    """Every Ready or Complete plan with the words of the commit where this branch started."""


def unchanged_plans(root: Path, texts: dict[str, str], since: int) -> Unchanged:
    from plans import plan_status

    status = {name: plan_status(text) for name, text in texts.items()}
    names = [name for name in texts if status[name] in ("Ready", "Complete")]
    names = [name for name in names if "\n" not in name]
    nothing = Unchanged(set(), set())
    if not names or (made := branch_start(root)) is None:
        return nothing
    branch, start = made
    bases = base_names(root)
    log = moves(git_folder(root) / "logs/HEAD")
    if not log:
        return nothing
    written = own_commits(log, since, start)
    asked = dict.fromkeys(each for one in written for each in (one.commit, *one.others))
    then, *found = held_ids(root, [start, *bases, *asked], names)
    tips, later = found[: len(bases)], found[len(bases) :]
    if then is None or not any(tip is not None for tip in tips):
        return nothing
    present = {name: text_ids(texts[name]) for name in names}

    def unchanged_in(held: list[str | None] | None) -> set[str]:
        rows = zip(names, held or [None] * len(names), strict=True)
        return {name for name, each in rows if each in present[name]}

    at = {commit: unchanged_in(held) for commit, held in zip(asked, later, strict=True)}
    own = {
        name
        for one in written
        for name in at[one.commit].difference(*(at[other] for other in one.others))
    }
    same = unchanged_in(then)
    at_tip = {name for tip in tips for name in unchanged_in(tip)}
    ready = {name for name in same - own if status[name] == "Ready"}
    done = same - own - ready - at_tip
    if not ready | done:
        return nothing
    others, from_base = holders(root, start, branch, bases)
    if not others:
        return nothing
    return Unchanged(ready if from_base else ready | done, same)


def taken_plans(root: Path, since: int = 0) -> set[str]:
    """The names of the plans that this branch took unchanged from another branch, without each one that this checkout committed after its first `since` moves, and without each one that an own step or a Draft step names as its parent; none when Git, a log or a plan cannot be read."""
    from plan_parent import parent_name
    from plans import plan_files

    try:
        texts = {
            path.relative_to(root).as_posix(): path.read_text()
            for path in plan_files(root)
        }
        taken, same = unchanged_plans(root, texts, since)
        own = [
            parent_name(root / name, text)
            for name, text in texts.items()
            if taken and name not in same
        ]
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        return set()
    parents = {Path(name).as_posix().lower() for name in own if name}
    return {name for name in taken if name.lower() not in parents}


def hide(root: Path, since: int) -> bool:
    """Hide the taken plans from each later listing of this process; whether there is one."""
    LEFT_OUT.update(taken_plans(root, since))
    return bool(LEFT_OUT)


class Again(NamedTuple):
    """The second look of a Stop, with the taken plans hidden: the word for its check, the moves of this checkout before the session, and the files that the first look saw."""

    word: str
    since: int
    files: dict[str, str]

    def require_same(self, files: dict[str, str]) -> None:
        shown = {name: self.files[name] for name in self.files.keys() - LEFT_OUT}
        if files != shown:
            raise ValueError("a file changed after the first look")

    def stop(self) -> NoReturn:
        raise BlockingIOError("another check holds the lock of this checkout")

    def refused(self, output: str) -> JsonObject:
        return {REFUSED: output}

    def check(self, run: Callable[[str, int], tuple[int, str]]) -> tuple[int, str]:
        """The second check. After `passed` the first look ran the gates, so the closing words of the plan stage are true for the turn; the check itself cannot print them, and it names the stage."""
        from plans import PLANNING_PASS, QUICK_PASS

        returncode, output = run(self.word, self.since)
        if returncode == 0 and self.word == "passed":
            for stage, words in ("Ready", PLANNING_PASS), ("Complete", QUICK_PASS):
                if f"; plan stage: {stage}." in output:
                    return returncode, f"{output}\n{words}"
        return returncode, output


def unread_pictures(root: Path, base: str, groups: list[Group]) -> set[str]:
    """The changed pictures beside a hidden plan that no package reads: the first check left them out as part of a plan."""
    from plans import is_plan_capture

    folders = {Path(name).parent for name in LEFT_OUT} - {Path(".")}
    inputs = [prefix for group in groups for prefix in impact_inputs(group)]
    return {
        name
        for name in changed_files(root, base) or ()
        if is_plan_capture(name, folders)
        and not any(Path(name).is_relative_to(prefix) for prefix in inputs)
    }


def owed_gates(root: Path, base: str | None, groups: list[Group]) -> list[Group]:
    """The gates of `groups` that the first check of this Stop did not select. Only a picture beside a hidden plan selects more than it did, so one more selection without such pictures gives the gates that ran."""
    if base is None:
        return []
    every = config_groups(parse_config(kept_text(root / "hard-eng.gates.json")))
    pictures = unread_pictures(root, base, every)
    if not pictures:
        return []
    names = (changed_files(root, base) or set()) - pictures
    with redirect_stdout(StringIO()):
        first = affected_groups(root, every, base, prove_update=True, names=names)
    ran = {(group["path"], gate["name"]) for group in first for gate in group["checks"]}
    return [
        {
            **group,
            "checks": [
                gate
                for gate in group["checks"]
                if (group["path"], gate["name"]) not in ran
            ],
        }
        for group in groups
    ]


def both_refusals(output: str, below: str) -> str:
    """The first refusal, and below it what the second look found. The words between them say whose plans the first one can name, so that no one completes the plan of another task. Without such a plan in it, a refusal that both looks give is shown once."""
    from turn_text import NOT_YOURS

    if below in output and not any(name in output for name in LEFT_OUT):
        return output
    names = ", ".join(sorted(LEFT_OUT))
    return f"{output.rstrip()}\n\n{NOT_YOURS} {names}. Do not edit these plans, and leave each finding above that names one of them. Fix the findings below; the turn then passes.\nHard Eng: the turn is also refused without the plans that this branch took unchanged ({names}):\n{below}"


def second_look(
    root: Path,
    found: tuple[int, str, dict[str, str]],
    saved: JsonObject,
    seen: list[tuple[str, list[str], str]],
    look: Callable[[Again], JsonObject],
) -> JsonObject | None:
    """The answer of the same Stop with the taken plans hidden. None, so that the first answer stays, when no plan is taken, and when the second look meets a changed file or any error. When it refuses too, the first refusal, with what the second look found below it when that is something else, under `REFUSED`."""
    returncode, output, files = found
    if returncode not in SECOND_LOOKS:
        return None
    kept = KEPT.get("listings", {})
    answer: JsonObject | None = None
    try:
        since = moves_before(root, saved)
        if hide(root, since):
            kept.clear()
            answer = look(Again(SECOND_LOOKS[returncode], since, files))
            if REFUSED in answer:
                answer = {REFUSED: both_refusals(output, str(answer[REFUSED]))}
    except FAULTS:
        answer = None
    if answer is None or REFUSED in answer:
        del seen[1:]
        kept.clear()
        LEFT_OUT.clear()
    return answer
