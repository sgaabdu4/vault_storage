"""The end of a turn: a last message that asks the person to click, merge or reply, asks more than one question, offers a step it can do or offers a skip the person did not name hands work back to the person; so does a plan line that this session adds with a user skip that quotes none of the person's words. The rules load only when a word that they need is there."""

import json
import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from gate_config import JsonObject

if TYPE_CHECKING:
    from taken_plans import Again

REVIEWER = "HARD_ENG_REVIEWER"
NOT_YOURS = "Hard Eng: these plans belong to another task:"
HANDS = ("click", "tap", "merge", "reply", "respond")
SKIP_WORDS = ("waiv", "n/a", "excluded by", "skip", "overrid", "no-verify")
WORDS = (*HANDS, "let me know", *SKIP_WORDS)
OFFERS = (
    "want me",
    "want us",
    "like me",
    "should i",
    "should we",
    "shall i",
    "shall we",
    "ok if",
    "ok to",
    "okay if",
    "okay to",
    "can i go",
)


def judged(lowered: str) -> bool:
    """True when the message holds a word that a rule needs: more than one question mark, a click, merge or reply word, a skip word, or a question with an offer."""
    return (
        lowered.count("?") > 1
        or any(word in lowered for word in WORDS)
        or ("?" in lowered and any(word in lowered for word in OFFERS))
    )


REVIEW_MARK = "{}/.hard-eng/sessions/{}.review"


def hand_in_step(root: Path, payload: JsonObject) -> str:
    """The hand-in step of a host-session reviewer that took a review task and has not handed in; with no task taken, one file check."""
    identifier = payload.get(
        "session_id", payload.get("sessionId", payload.get("conversationId"))
    )
    if not isinstance(identifier, str) or not os.access(
        REVIEW_MARK.format(root, identifier), os.F_OK
    ):
        return ""
    from challenge_host import unanswered

    return unanswered(root, identifier)


def last_message(payload: JsonObject) -> str:
    for key in ("last_assistant_message", "lastAssistantMessage", "finalModelOutput"):
        if isinstance(value := payload.get(key), str):
            return value
    return ""


def pushed_files(root: Path, session: tuple[str, list[str], str]) -> list[str]:
    """The files of the session's own pushed commits: none, with nothing asked, while the session base is still the commit where the session started."""
    if session[0] == session[2]:
        return []
    from turn_rules import own_since

    return own_since(root, session[0], session[2])


def with_turn_problems(
    payload: JsonObject,
    output: JsonObject,
    root: Path | None = None,
    session: tuple[str, list[str], str] | None = None,
) -> JsonObject:
    """The Stop response with the problems of the turn added: a block keeps its reason and gets these after it; a pass becomes a block. A reviewer that Hard Eng starts reports to Hard Eng, not to the person. `session` is the session base, the files the session changed and the commit where the session started; when a push moved the base past that commit, the plans of the branch's own commits since then count too, for the Decision lines only; the skip lines keep the session scope."""
    if os.environ.get(REVIEWER):
        return output
    if root is not None and (step := hand_in_step(root, payload)):
        output = with_problem(output, step)
    message = last_message(payload)
    lowered = message.lower()
    plans = [n for n in session[1] if n.lower().endswith("plan.md")] if session else []
    widened: tuple[str, list[str]] | None = None
    if session and root is not None:
        moved = pushed_files(root, session)
        if found := [n for n in moved if n.lower().endswith("plan.md")]:
            widened = (session[2], list(dict.fromkeys([*plans, *found])))
    asked = judged(lowered)
    read = widened[1] if widened else plans
    if not read and not asked:
        return output
    from person_words import cited_log, person_in, read_once, refused_in
    from turn_rules import FIX, plan_problems, turn_problems

    log = read_once(payload)
    problems = (
        turn_problems(message, partial(person_in, log), partial(refused_in, log))
        if asked
        else []
    )
    if root is not None and session is not None and read:
        problems += plan_problems(
            root,
            session[0],
            plans,
            partial(cited_log, payload),
            log,
            widened,
        )
    if not problems:
        return output
    return with_problem(
        output, FIX + "\n" + "\n".join(f"- {problem}" for problem in problems)
    )


def with_problem(output: JsonObject, text: str) -> JsonObject:
    """The Stop response held with `text`: a block keeps its reason and gets `text` after it."""
    if output.get("decision") == "block":
        return {**output, "reason": f"{output.get('reason', '')}\n\n{text}"}
    return {**output, "decision": "block", "reason": text}


def small_pass(output: str) -> str:
    """The words after a passed check of a small change: with no gate that ran, nothing passed."""
    from plans import NO_GATES, QUICK_PASS

    if NO_GATES in output:
        return "Hard Eng: no quick check applies to this change; the full check runs the tests and the other gates."
    return QUICK_PASS


def held_elsewhere(building: bool) -> JsonObject:
    step = "check --plan-stage Ready" if building else "check"
    return {
        "decision": "block",
        "reason": f"Hard Eng: another Hard Eng check holds this checkout's lock, so this turn's changes are not checked; that check may predate your last edits. You started it after your last edit → read its exit notice + fix its findings. Else → start `python3 .hooks/hard-eng.py {step}` in the background (it waits its turn) + read its exit notice. Don't claim done.",
    }


def failed_block(output: str, notes: str, learning: str) -> JsonObject:
    """The Stop response for a refused check. When the refusal names plans of another task, it asks only for the findings below that line."""
    asked = "Fix every finding (unrelated too)"
    if NOT_YOURS in output:
        asked = "Fix every finding below the line about the plans of another task (unrelated too)"
    return {
        "decision": "block",
        "reason": output.rstrip("\n")
        + notes
        + f"\n\nVerification failed; don't claim done. {asked} as its own commit, then reverify. Edits/commits not allowed → report + stop. "
        + learning,
    }


type Seen = list[tuple[str, list[str], str]]
type Turn = tuple[dict[str, str], JsonObject, Seen, Callable[["Again"], JsonObject]]


def gates_said(again: "Again | None") -> str:
    """What is true of the gates in a look that starts none; after `passed` the first look ran them."""
    ran = again is not None and again.word == "passed"
    return "the code checks passed" if ran else "no code checks run"


def run_looks(
    root: Path,
    run: Callable[..., tuple[int, str]],
    turn: Turn,
    again: "Again | None",
) -> tuple[int, str] | JsonObject:
    """The exit code and the words of the check, or the whole answer when a second look decides. The first look starts the second one only after a refusal with no failed gate."""
    if again:
        code, output = again.check(run)
        return again.refused(output) if code else (code, output)
    code, output = run()
    if code < 3:
        return code, output
    from taken_plans import REFUSED, second_look

    current, saved, seen, look = turn
    answer = second_look(root, (code, output, current), saved, seen, look)
    if answer is None:
        return code, output
    return (code, str(answer[REFUSED])) if REFUSED in answer else answer


def completion_notice(agent: str | None, output: str) -> JsonObject:
    """Surface only the runner's explicit plan-stage handoff where supported."""
    if agent not in {"claude", "codex"}:
        return {}
    lines = output.splitlines()
    if lines and lines[-1].startswith("Hard Eng: ") and " checks passed" in lines[-1]:
        return {"systemMessage": lines[-1]}
    return {}


def passed_notice(
    building: bool, notice: str, agent: str | None, output: str
) -> JsonObject:
    from plans import SMALL_SIZE

    if SMALL_SIZE in output:
        return {"systemMessage": small_pass(output)}
    if building:
        return {
            "systemMessage": "Hard Eng: build in progress; checks pass at Ready. "
            "Finish needs Complete + `check --plan-stage Complete`."
        }
    return {"systemMessage": notice} if notice else completion_notice(agent, output)


def matched_decisions(root: Path, names: list[str]) -> dict[str, str]:
    """ADR path to its title and Decision text, for each Accepted ADR whose prefix a name starts with."""
    from plans import DECISION_SECTION, accepted_decisions

    matched = {}
    for name, content, prefixes in accepted_decisions(root):
        if any(file.startswith(prefix) for file in names for prefix in prefixes):
            title = content.splitlines()[0].lstrip("# ")
            decision = DECISION_SECTION.search(content)
            matched[name] = (
                f"{title} ({name})\n{decision[1].strip() if decision else ''}"
            )
    return matched


def show_decisions(root: Path, names: list[str], state: Path | None) -> str:
    """Accepted ADRs matching these files and not yet shown this session; records them as shown."""
    if state is None or not state.exists():
        return ""
    saved = json.loads(state.read_text())
    shown = saved.get("decisions", [])
    pending = {
        name: text
        for name, text in matched_decisions(root, names).items()
        if name not in shown
    }
    if not pending:
        return ""
    state.write_text(json.dumps({**saved, "decisions": [*shown, *pending]}))
    return (
        "\nAccepted decisions below apply to changed files; confirm each, fix if not.\n\n"
        + "\n\n".join(pending.values())
    )
