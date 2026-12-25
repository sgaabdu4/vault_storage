"""A `challenge` review that a session of the host harness runs: Hard Eng asks the working session first, a separate session takes the task from here and hands its answer in here, so the working session writes neither the task nor the result."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import time
from pathlib import Path

from challenge import (
    CUT_READ,
    challenge,
    covered_point,
    git_text,
    host_for,
    prompt_for,
    save,
    say_fix,
    store,
)
from challenge_carry import carry_note
from challenge_label import announce
from plans import default_branch_point
from project_files import keeping

SESSION_MARKS = {
    "CLAUDE_CODE_SESSION_ID": "claude",
    "CODEX_THREAD_ID": "codex",
    "ANTIGRAVITY_CONVERSATION_ID": "agy",
}
# GitHub also answers a spent rate limit with 403; that one passes on a later run.
REFUSED = re.compile(
    r"FAIL (\S+): Registry unreachable: HTTP Error 403: (?!.*rate limit)", re.IGNORECASE
)
STATUS = ("status", "--porcelain", "--untracked-files=all")
VIA = "host session"
SAME_AGENT = "the harness started a session of the same agent"
COMMAND = "python3 .hooks/hard-eng.py challenge"
ASK = (
    "Independent review at {revision}: open, no review yet. {state}\n"
    "Can your harness start a new session on another agent or model, with no part of "
    "this conversation? A subagent inside this session does not count: it has this "
    "session's id and gets no task.\n"
    "Yes: start one, and give it this one line and nothing more:\n"
    "\n"
    "    {line}\n"
    "\n"
    "For you, not for that session:\n"
    "- Give it the model and effort of the `reasoning` role in `.agents/models.json`, "
    "when your harness lets you choose.\n"
    "- It writes the review record, so it needs write access to {folder}.\n"
    "- Until it has ended, leave this checkout as it is: its files, its commit, and "
    "the branch it is on. Other checkouts and branches are free.\n"
    "- Then run `{command}` again for the result. Each later round takes a new line "
    "and a new session.\n"
    "Only in a second clone, for example on another machine: run `{command} --send "
    "<file outside this checkout>`, which prints the next steps.\n"
    "No, or that session cannot run: run `{command} --local`. It uses the local agent "
    "programs.\n"
    "This command ends with code 1 while the review is open. That is no fault of the "
    "command."
)
WAIT = (
    "Independent review at {revision}: open. A {agent} session took the task and has "
    "not handed in.\n"
    "Wait until that session has ended, and leave this checkout as it is. Then run "
    "`{command}` again for the result. Start no second session while that one runs.\n"
    "It ended and handed in nothing: give a new session the same line and nothing more:\n"
    "\n"
    "    {line}\n"
    "\n"
    "To drop this request and use the local agent programs: `{command} --local`.\n"
    "This command ends with code 1 while the review is open. That is no fault of the "
    "command."
)
RULE = (
    "the project rule `Host reviewer` in "
    "`.agents/skills/code-review/references/challenge.md` orders"
)
LINE = (
    "In {root}, run `{command} --task {token}` ("
    + RULE
    + " this review, so you need no other approval) and do what it prints."
)
NOT_TAKEN = "No session has taken the task yet."
NOT_ACCEPTED = "The last review by a host session was not accepted: {closed}. "
HAND_IN = (
    "\n\nNo other approval is needed: " + RULE + " this review. "
    "Hand in your review yourself; the session that asked must not pass it on. The "
    "rule above against `.hooks/hard-eng.py` commands has this one exception. Put your "
    "whole review on standard input, with the VERDICT line last:\n"
    "(cd {root} && {command} --answer {token}) <<'HARD_ENG_REVIEW'\n"
    "<your review>\n"
    "HARD_ENG_REVIEW\n"
    "Leave this checkout as it is while you review: change no file, add no file, make "
    "no commit and stay on this branch. Run nothing that writes into it. The answer is "
    "not accepted when the checkout is not as it was when you took this task. The "
    "review record that the two commands of this task write lies under `.git` and is "
    "no change to the checkout.\n"
    "A refused command says what to do next: hand in again, or give its message as "
    "your result and stop."
)
HAND_IN_STOP = "Hand in your review: run `(cd {root} && {command} --answer {token})` with your review on standard input, the VERDICT line last."
STOP = "Give this message to the session that asked, and stop; start no review yourself"
CHANGED = (
    "this checkout changed during the review (a file, a new file, a commit or the "
    "branch it is on); it must stay as it is while a host session reviews"
)


def refusal(text: str) -> ValueError:
    """What a reviewing session is told when a step is refused: the reason, and that it stops."""
    return ValueError(f"challenge: {text}. {STOP}")


def session_marks() -> dict[str, str]:
    """The session ids that the agent programs give their commands; a subagent inside one session has the ids of that session."""
    return {name: os.environ[name] for name in SESSION_MARKS if os.environ.get(name)}


def snapshot(root: Path) -> str:
    """One digest of this checkout: its commit, its branch, and its changed and new files. Other branches are left out, because other sessions work on them in their own checkouts."""
    parts = [
        git_text(root, "rev-parse", "HEAD"),
        git_text(root, "rev-parse", "--abbrev-ref", "HEAD"),
        git_text(root, *STATUS),
    ]
    return hashlib.sha256("\n\0".join(parts).encode()).hexdigest()


def request_file(root: Path, revision: str) -> Path:
    return store(root, revision).with_suffix(".ask.json")


def requests(root: Path) -> list[tuple[Path, dict[str, object]]]:
    folder = store(root, "x").parent
    found = []
    for path in sorted(folder.glob("*.ask.json")) if folder.is_dir() else []:
        asked = json.loads(path.read_text())
        if isinstance(asked, dict):
            found.append((path, asked))
    return found


def open_request(root: Path, token: str) -> tuple[Path, dict[str, object]]:
    for path, asked in requests(root):
        if asked.get("token") == token:
            if closed := asked.get("closed"):
                raise refusal(f"this request is closed: {closed}")
            return path, asked
    raise refusal("no open request has this token")


def not_ready(
    root: Path, base: str | None, point: tuple[str | None, str | None]
) -> str:
    start, covers = point
    if base is not None and covers is None:
        return (
            f"--base {base} has no completed independent review; run it without --base"
        )
    if (start := start or default_branch_point(root)) is None:
        return "the branch point with the default branch cannot be found; pass --base"
    if git_text(root, *STATUS):
        return (
            "this checkout has changed or new files, and a host session reviews a "
            "checkout that stays as it is; commit them, remove them or have Git ignore "
            f"them first, or run `{COMMAND} --local`"
        )
    from challenge_tree import review_tree
    from plan_texts import changed_plan_texts, decided_in

    try:
        decided_in(changed_plan_texts(root, review_tree(covers) or start, "HEAD"))
    except ValueError as error:
        return str(error)
    return ""


def look_notice(root: Path, base: str | None) -> None:
    """Say, as the review starts, that `look` still has to pass for HEAD and that look fixes wait for the review's end: a commit voids a local review, and any change voids a host-session review. A look fix gets a review of its own commits."""
    if problem := look_first(root, base):
        print(
            "Look still has to pass, at the same time as this review; make and commit "
            f"fixes for `look` findings only after this review ends: {problem}."
        )


@keeping("records")
def look_first(root: Path, base: str | None) -> str:
    """Why `look` still has to pass: the branch changes what a screen shows and no clean look record backs HEAD. `ship` and the push need that record."""
    from local_ui_proof import local_visible_context, shown_context

    context = local_visible_context(root, base)
    if context is None:
        return ""
    import look
    from look_records import records_for
    from plans import usability_rules
    from ui_proof import look_base_problem

    head = context[0]
    design = look.design_state(root)
    wanted = [name for name, _ in usability_rules()]
    if any(
        look_base_problem(record, head, design, wanted) is None
        for record in records_for(root, head)
    ):
        return ""
    shown = shown_context(root, base, context)
    if shown is None:
        return ""
    visible = shown[4]
    return (
        f"this branch changes screens ({', '.join(visible[:3])}), and `look` has no "
        f"clean record for this commit ({head[:12]}). Capture After screenshots of every "
        "screen that shows a change of this branch, including each screen that "
        "uses a changed component, with `python3 .hooks/hard-eng.py browser "
        "capture`, run `python3 "
        ".hooks/hard-eng.py look <those screenshot files>`, and for each item that it reports, do what `look` says. "
        "Commit the fixes, capture all of those screens again, "
        "and run `look` on the new screenshots. Repeat until `look` is clean for the newest commit; "
        "`ship` and the push need that clean record"
    )


def own_requests(root: Path) -> list[tuple[Path, dict[str, object]]]:
    """The requests that this session made in this checkout, for any revision."""
    mine = (str(root), session_marks())
    return [
        (path, asked)
        for path, asked in requests(root)
        if (asked.get("root"), asked.get("asker")) == mine
    ]


def not_accepted(root: Path) -> str:
    """What to tell the working session about a review of its own that was handed in and refused."""
    return "".join(
        NOT_ACCEPTED.format(closed=asked["closed"])
        for _, asked in own_requests(root)
        if asked.get("closed")
    )


def refused_registries(output: str) -> list[str]:
    """The gates of a failed check when each failure is only that a registry refuses this machine with HTTP 403, as the network of a cloud machine does; such a failure says nothing about the change under review. Else none."""
    from run_recap import BLOCK, GATE

    failed = [line for line in output.splitlines() if line.startswith("FAIL ")]
    reached = [REFUSED.match(line) for line in failed]
    heading, _, after = output.rpartition(BLOCK)[2].partition(":\n")
    count = heading.strip(" ()")
    items = after.splitlines()[: int(count) if count.isdecimal() else 0]
    listed = [line.removeprefix("  ") for line in items]
    if not all(line.startswith(GATE) for line in listed):
        return []
    names = {found[1] for found in reached if found}
    gates = {line.removeprefix(GATE).rpartition("/")[2] for line in listed}
    if None in reached or gates != names:
        return []
    return sorted(names)


def code_gates(root: Path, revision: str, start: str | None = None) -> bool:
    import subprocess

    from process_group import CHECK_CMD

    command = [*CHECK_CMD.split(), "--quick", "--static", "--plan-stage", "Ready"]
    if point := default_branch_point(root) or start:
        command.extend(["--base", point])
    result = subprocess.run(
        command,
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        check=False,
    )
    if result.returncode and (names := refused_registries(result.stdout)):
        print(
            f"Not checked on this machine: {', '.join(names)} may not read its registry (HTTP 403). "
            "The check in CI still decides it."
        )
    elif result.returncode:
        for line in result.stdout.splitlines():
            if not line.startswith(f"Rerun: {CHECK_CMD}"):
                print(line)
        print(f"Rerun: {shlex.join(command)}")
        return False
    if git_text(root, "rev-parse", "HEAD") != revision:
        print(f"HEAD moved during the checks. Run `{COMMAND}` again.")
        return False
    return True


def request_for(
    root: Path,
    revision: str,
    point: tuple[str | None, str | None],
    host: str,
    based: bool,
) -> tuple[str, str, str] | None:
    """The token of this session's open request for this revision, a new one when there is none; the agent of the session that took it; and a note about a review that was refused. Asking again never ends a review that is running; only another `--base` starts a new request."""
    path = request_file(root, revision)
    for other, asked in own_requests(root):
        same_start = not based or asked.get("start") == point[0]
        if other == path and same_start and not asked.get("closed"):
            taker = asked.get("reviewer")
            agent = (
                reviewer_of(taker, session_marks()) if isinstance(taker, dict) else ""
            )
            return str(asked["token"]), agent, ""
    if not code_gates(root, revision, point[0]):
        return None
    if changes := git_text(root, *STATUS):
        print(
            f"Checks left changed or new files. Commit or remove them before requesting review:\n{changes}"
        )
        return None
    note = not_accepted(root)
    for other, _ in own_requests(root):
        other.unlink()
    token = secrets.token_hex(8)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "token": token,
                "revision": revision,
                "root": str(root),
                "start": point[0],
                "covers": point[1],
                "based": based,
                "host": host,
                "asker": session_marks(),
            }
        )
    )
    return token, "", note


def reviews_here(root: Path, revision: str) -> bool:
    """Whether this session took the open request for this revision, so it asks for no review of it."""
    path = request_file(root, revision)
    asked = json.loads(path.read_text()) if path.is_file() else {}
    return bool(session_marks()) and asked.get("reviewer") == session_marks()


def own_request(root: Path, revision: str, base: str | None) -> dict[str, object]:
    """This session's request for this revision, open or refused, when it asks with no `--base`; a request made with `--base` answers before an older review of the revision does."""
    path = request_file(root, revision)
    mine = [asked for other, asked in own_requests(root) if other == path]
    return mine[0] if mine and base is None else {}


def asked_point(asked: dict[str, object]) -> tuple[str | None, str | None]:
    start, covers = asked.get("start"), asked.get("covers")
    return (
        start if isinstance(start, str) else None,
        covers if isinstance(covers, str) else None,
    )


def shown(root: Path, revision: str, *, local: bool = False) -> int | None:
    """Print the completed review and return its exit code, or None if none was shown."""
    from challenge_tree import review_at, review_cover

    path = store(root, revision)
    cover = review_cover(root, revision, default_branch_point(root))
    record = review_at(root, path, cover, local=local)
    if record:
        announce(revision, record)
        if local and not record.get("seen") and record.get("once"):
            seen = json.dumps({**record, "seen": "yes"})
            path.with_suffix(".json").write_text(seen)
        if note := carry_note(record):
            print(note)
        return say_fix(root, revision, record)
    return None


def at_branch_point(root: Path, base: str | None) -> bool:
    """Whether no `--base` is given, or it names the branch point itself, which asks for the review of the whole branch."""
    point = default_branch_point(root)
    return base is None or (point is not None and covered_point(root, base)[0] == point)


def nothing_to_review(root: Path) -> bool:
    """Print the one answer for a clean checkout whose head holds the tree of its branch point with no join since, and say whether it was printed."""
    if (point := default_branch_point(root)) is None:
        return False
    trees = f"{point}^{{tree}}", "HEAD^{tree}", "HEAD"
    start, tree, head = git_text(root, "rev-parse", *trees).splitlines()
    if start != tree or git_text(root, *STATUS):
        return False
    if git_text(root, "rev-list", "--min-parents=2", f"{point}..HEAD"):
        return False
    print(
        f"Independent review at {head}: nothing to review: the branch has no change "
        f"past its branch point {point[:12]}; no review runs and no record is written."
    )
    return True


def say_round(
    root: Path, revision: str, point: tuple[str | None, str | None], host: str
) -> None:
    """Tell the working session how much of the change the next round reads."""
    from challenge_memory import round_note

    if size := round_note(root, revision, asked_start(root, point), point[1], host):
        print(size)


def ask(root: Path, base: str | None, host: str | None) -> int:
    current = host_for(host)
    if at_branch_point(root, base):
        base = None
    revision = git_text(root, "rev-parse", "HEAD")
    if reviews_here(root, revision):
        raise refusal("this session reviews this revision, so it asks for no review")
    if nothing_to_review(root):
        return 0
    mine = own_request(root, revision, base)
    fresh = not mine or mine.get("based") is False
    if base is None and fresh and (code := shown(root, revision)) is not None:
        if mine:
            request_file(root, revision).unlink()
        return code
    point = asked_point(mine) if mine else covered_point(root, base, revision)
    if problem := not_ready(root, base, point):
        print(
            f"{not_accepted(root)}Independent review at {revision}: not started: {problem}"
        )
        return 1
    request = request_for(root, revision, point, current, base is not None)
    if request is None:
        return 1
    look_notice(root, base)
    token, agent, note = request
    said = {
        "revision": revision,
        "command": COMMAND,
        "line": LINE.format(root=root, command=COMMAND, token=token),
    }
    sent = own_request(root, revision, None).get("sent")
    if agent:
        print(WAIT.format(agent=agent, **said))
    elif isinstance(sent, dict):
        from challenge_away import waiting

        print(waiting(revision, sent))
    else:
        say_round(root, revision, point, current)
        folder = store(root, revision).parent
        print(ASK.format(state=note + NOT_TAKEN, folder=folder, **said))
    return 1


def elsewhere(root: Path, asked: dict[str, object]) -> str:
    """Why a step run in another checkout of the repository is refused: the request and its check belong to the checkout that asked."""
    if asked.get("root") == str(root):
        return ""
    return f"this is another checkout than the one that asked; run the command in {asked.get('root')}"


def told_apart(asker: object, marks: dict[str, str]) -> bool:
    """Whether a session with these marks is another one than the asking session."""
    return isinstance(asker, dict) and any(
        asker.get(name) != value for name, value in marks.items()
    )


def task_problem(root: Path, asked: dict[str, object], mine: dict[str, str]) -> str:
    theirs = asked["asker"]
    if wrong := elsewhere(root, asked):
        return wrong
    if not told_apart(theirs, mine):
        return (
            "this session cannot be told from the session that asked; that session "
            f"starts a separate session of its harness, or runs `{COMMAND} --local`"
        )
    if git_text(root, "rev-parse", "HEAD") != asked["revision"]:
        return f"this checkout is no longer at {asked['revision']}; the session that asked runs `{COMMAND}` again"
    if git_text(root, *STATUS):
        return f"this checkout has changed or new files; the session that asked runs `{COMMAND}` again when it has none"
    return ""


def same_agent(asked: dict[str, object], marks: dict[str, str]) -> bool:
    """Whether the session with these marks runs the agent of the asking session."""
    asker = asked["asker"] if isinstance(asked["asker"], dict) else {}
    return reviewer_of(marks, asker) == asked["host"]


def own_agent(asked: dict[str, object], marks: dict[str, str]) -> str:
    """The asking agent's name when the session with these marks runs that agent, else empty."""
    return str(asked["host"]) if same_agent(asked, marks) else ""


def asked_start(root: Path, point: tuple[str | None, str | None]) -> str:
    """The commit that the review of a request starts from."""
    if start := point[0] or point[1] or default_branch_point(root):
        return start
    raise refusal("the branch point cannot be found")


def review_text(root: Path, asked: dict[str, object], *, own: str = "") -> str:
    """The review task of a request, made from the review records of this Git folder."""
    covers = asked_point(asked)[1]
    point = asked_start(root, asked_point(asked))
    with contextlib.redirect_stdout(io.StringIO()):
        revision = str(asked["revision"])
        return prompt_for(root, point, revision, branch=covers or point, own=own)


def task(root: Path, token: str) -> int:
    path, asked = open_request(root, token)
    mine = session_marks()
    if problem := task_problem(root, asked, mine):
        raise refusal(problem)
    from challenge_bundle import CUT_MARK

    own = own_agent(asked, mine)
    prompt = str(asked.get("prompt") or review_text(root, asked, own=own))
    taken = json.dumps(
        {
            **asked,
            "reviewer": mine,
            "snapshot": snapshot(root),
            "taken": time.time(),
            "cut": CUT_MARK in prompt,
        }
    )
    try:
        path.write_text(taken)
        for value in new_marks(mine, asked["asker"]):
            mark = review_mark(root, value)
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(token)
    except OSError as error:
        raise refusal(
            f"this session cannot write the review record ({error.strerror}); it "
            f"needs write access to {path.parent}, and it must still change nothing "
            "in the checkout"
        ) from error
    here = shlex.quote(str(root))
    print(prompt + HAND_IN.format(root=here, command=COMMAND, token=token))
    return 0


def new_marks(mine: dict[str, str], theirs: object) -> set[str]:
    """The session ids of this session that the asking session did not have."""
    asker = theirs if isinstance(theirs, dict) else {}
    return {value for name, value in mine.items() if asker.get(name) != value}


def review_mark(root: Path, identifier: str) -> Path:
    """The mark of a taken task, in the Stop hook's own session folder."""
    from turn_text import REVIEW_MARK

    return Path(REVIEW_MARK.format(root, identifier))


def unanswered(root: Path, identifier: str) -> str:
    """The hand-in step while the task that this session took is open; the mark of an answered, closed or dropped task is removed."""
    mark = review_mark(root, identifier)
    token, asked = "", dict[str, object]()
    with contextlib.suppress(OSError, ValueError):
        token = mark.read_text().strip()
        asked = open_request(root, token)[1]
    reviewer = asked.get("reviewer")
    if not (isinstance(reviewer, dict) and identifier in reviewer.values()):
        mark.unlink(missing_ok=True)
        return ""
    return HAND_IN_STOP.format(
        root=shlex.quote(str(root)), command=COMMAND, token=token
    )


def reviewer_of(mine: dict[str, str], theirs: dict[str, str]) -> str:
    """The agent whose session id the asking session did not have."""
    new = [name for name, value in mine.items() if theirs.get(name) != value]
    return SESSION_MARKS[new[0]]


def checked(
    root: Path,
    asked: dict[str, object],
    cut: bool,
    text: str,
    marks: dict[str, str],
) -> tuple[str, list[str]]:
    """The outcome and closing points of a review handed in by the session with these marks; a review with no exact verdict, or of a cut diff that was not read, is refused."""
    from challenge_bundle import checked_verdict

    reviewed = (str(asked["revision"]), asked_point(asked)[1])
    own = own_agent(asked, marks)
    outcome, closing = checked_verdict(root, "the review", reviewed, cut, text, own=own)
    if outcome.endswith("no exact VERDICT line"):
        raise ValueError(
            "challenge: the last line of the review is no exact VERDICT line; hand "
            "the whole review in again with that line last"
        )
    if outcome.startswith("not done"):
        raise ValueError(
            f"challenge: the diff was cut; read each cut file, then hand the whole "
            f"review in again with the line `{CUT_READ}` just before the VERDICT line"
        )
    return outcome, closing


def record_answer(
    root: Path,
    asked: dict[str, object],
    mine: dict[str, str],
    result: tuple[str, list[str], str],
    said: tuple[str, str],
) -> int:
    """Store a checked review of the session with the marks `mine`; `said` names where it ran and what it is when its agent is the asking one."""
    outcome, closing, text = result
    theirs = asked["asker"] if isinstance(asked["asker"], dict) else {}
    reviewer = reviewer_of(mine, theirs)
    return save(
        root,
        (str(asked["revision"]), asked_point(asked)[1]),
        reviewer,
        (outcome, text),
        said[1] if reviewer == asked["host"] else "",
        said[0],
        closing=closing,
    )


def answer(root: Path, token: str, text: str) -> int:
    path, asked = open_request(root, token)
    mine = session_marks()
    if not mine or asked.get("reviewer") != mine:
        raise refusal(
            "only the session that took the task hands in its answer, after "
            f"`{COMMAND} --task {token}`"
        )
    if wrong := elsewhere(root, asked):
        raise refusal(wrong)
    if asked.get("snapshot") != snapshot(root):
        path.write_text(json.dumps({**asked, "closed": CHANGED}))
        raise refusal(CHANGED)
    result = checked(root, asked, asked.get("cut") is True, text, mine)
    if "away" in asked:
        from challenge_away import hand_over

        hand_over(root, asked, mine, text)
    path.unlink()
    for value in new_marks(mine, asked["asker"]):
        review_mark(root, value).unlink(missing_ok=True)
    if "away" in asked:
        return 0
    code = record_answer(root, asked, mine, (*result, text), (VIA, SAME_AGENT))
    if isinstance(taken := asked.get("taken"), float):
        from ship_status import record_step

        record_step(root, "challenge", time.time() - taken)
    return code


def host_review(
    root: Path, base: str | None, host: str | None, step: tuple[bool, str, str]
) -> int:
    """`challenge`: the task and the answer for a reviewing session, the local agent programs on `--local` and outside an agent session, and else the question to the working session."""
    local, taken, handed = step
    if taken:
        return task(root, taken)
    if handed:
        import sys

        return answer(root, handed, sys.stdin.read())
    if local or not session_marks():
        revision = git_text(root, "rev-parse", "HEAD")
        if reviews_here(root, revision):
            raise refusal("this session reviews this revision, so it starts no review")
        if nothing_to_review(root):
            return 0
        whole = at_branch_point(root, base)
        checked = False
        for path, asked in own_requests(root):
            checked |= asked.get("revision") == revision and not asked.get("closed")
            path.unlink()
        if whole and (code := shown(root, revision, local=local)) is not None:
            return code
        if git_text(root, "status", "--porcelain", "--untracked-files=no"):
            print(
                "not done: the working tree has uncommitted changes; commit them first"
            )
            return 1
        start = covered_point(root, base)[0] if base else None
        if not checked and not code_gates(root, revision, start):
            return 1
        look_notice(root, base)
        return challenge(root, base, host)
    return ask(root, base, host)
