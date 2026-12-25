"""The `Decision:` lines of a plan's ux_reference section: one parser for look and challenge."""

import re
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path
from typing import NamedTuple

from plan_parent import outside_code
from plans import SECTION_HEADING

DECISION = re.compile(r"Decision:\s*(\S.*?)\s+—\s+(\S.*)")
NOT_GIVEN = re.compile(
    r"\b(?:pending|awaiting|tbd|tbc|unconfirmed|not yet|still (?:required|needed)|to be (?:confirmed|decided|approved))\b",
    re.IGNORECASE,
)
SEGMENT = r"[\w\-\[\]%]+(?:\.[\w\-\[\]%]+)*"
ROUTE_PATH = rf"/(?:{SEGMENT}(?:/{SEGMENT})*)?"
DECISION_ROUTE = re.compile(rf"(?<![\w/.:\])-])({ROUTE_PATH}(?:/?#{ROUTE_PATH})?)")


HOME = "/"
HOME_SAID = re.compile(
    r"`/`|\b(?:on|at|page|route)\s+/(?=\s*(?:[?.,;:!)]|$|(?:and|for|as|with|when)\b))",
    re.IGNORECASE,
)
QUOTED = re.compile(r"`([^`]+)`|\"([^\"]+)\"|“([^”]+)”")
SPOKEN = re.compile(r"\"([^\"]+)\"|“([^”]+)”")
AGREEMENT = r"(?:yes|yep|yup|yeah|okay|ok|sure|approved?|agreed|go ahead|go|do it|please do|correct|confirmed)"
AGREED = re.compile(rf"{AGREEMENT}(?: {AGREEMENT})*(?: (?:please|thanks|thank you))?")
DAY = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
REFUSING = frozenset({"no", "not", "never", "nope", "nah", "cannot", "dont"})


def folded(text: str) -> str:
    return " ".join(text.split()).lower()


def quoted_names(choice: str) -> frozenset[str]:
    """The names that the choice of a Decision line holds in backticks or quotes, as the exact names of controls and measured pairs."""
    return frozenset(
        folded(next(part for part in found if part)) for found in QUOTED.findall(choice)
    )


def normal(text: str) -> str:
    """The text folded, with no punctuation and no `(Recommended)`, so one answer reads the same wherever it is quoted."""
    text = text.lower().replace("(recommended)", " ")
    return " ".join("".join(c if c.isalnum() else " " for c in text).split())


def spoken_quotes(approval: str) -> tuple[list[str], list[str]]:
    """The owner answers and the questions (a quote right after the word `asked`) in double quotes of an approval part, as written; text in backticks is a reference, not speech, also when it holds double quotes, and is read first, from left to right."""
    answers: list[str] = []
    questions: list[str] = []
    for found in QUOTED.finditer(approval):
        if not (spoken := found[2] or found[3]):
            continue
        asked = approval[: found.start()].rstrip().lower().endswith("asked")
        (questions if asked else answers).append(spoken)
    return answers, questions


def owner_quotes(approval: str) -> tuple[list[str], list[str]]:
    """The owner answers and the questions of an approval part (see `spoken_quotes`), in normal form."""
    answers, questions = spoken_quotes(approval)
    return [normal(text) for text in answers], [normal(text) for text in questions]


def names_said(names: Iterable[str], said: list[str]) -> bool:
    """True when one of the quotes holds each name as a whole phrase in normal form; the start page `/`, which has no normal form, needs a quote that names it as a route (see `HOME_SAID`): a slash between two words is no page."""
    texts = [f" {normal(text)} " for text in said]
    home = any(HOME_SAID.search(text) for text in said)
    return all(
        home if name == HOME else any(f" {normal(name)} " in text for text in texts)
        for name in names
    )


def refuses(said: str, names: Iterable[str]) -> bool:
    """True when the words in normal form, outside the names, hold a word of refusal or an `n't`."""
    rest = f" {said} "
    # longest first: a short name must not break a longer name that holds it
    for name in sorted(map(normal, names), key=lambda one: (-len(one), one)):
        rest = rest.replace(f" {name} ", " | ")
    words = rest.split()
    return any(
        word in REFUSING or (word == "t" and before.endswith("n"))
        for before, word in zip(["", *words], words)
    )


def answered_names(decision: "Decision") -> frozenset[str]:
    """The quoted names of the choice, in normal form, when the line can answer: it has a real date and quoted owner words, no answer says the approval is still to come, each answer to an asked question is a whole phrase of agreement (see `AGREED`), with at most `please` or `thanks` after it, an answer with no asked question holds no word of refusal outside the names (see `refuses`), and the words or the quoted question hold each name. Text that the builder wrote outside the quotes never names the choice."""
    answers, questions = owner_quotes(decision.approval)
    said, asked = spoken_quotes(decision.approval)
    names = quoted_names(decision.choice)
    declined = any(
        NOT_GIVEN.match(answer)
        or (not AGREED.fullmatch(answer) if questions else refuses(answer, names))
        for answer in answers
    )
    if declined or not (
        decision.dated and answers and names_said(names, [*said, *asked])
    ):
        return frozenset()
    return frozenset(normal(name) or name for name in names)


def reused(decisions: list[tuple[str, "Decision"]]) -> set[str]:
    """The places of lines whose owner answer another line of the same plans also quotes, unless the line quotes its own question that names each name of its choice."""
    seen: dict[str, set[str]] = {}
    for place, decision in decisions:
        for answer in owner_quotes(decision.approval)[0]:
            seen.setdefault(answer, set()).add(place)
    shared = {place for places in seen.values() if len(places) > 1 for place in places}
    return {
        place
        for place, decision in decisions
        if place in shared
        and not names_said(
            quoted_names(decision.choice), spoken_quotes(decision.approval)[1]
        )
    }


def exact_route(captured: str, route: str) -> bool:
    """Whether a captured page is the route itself and no page below it, its query and fragment aside; a `[name]` segment of the route matches one path segment. A hash that starts with `/` is part of the route, as `ui_proof.on_route` reads it, so its view must match too."""
    from ui_proof import ROUTE_PARAM

    if "#/" in captured or "#/" in route:
        page, _, view = captured.partition("#")
        route, _, view_route = route.partition("#")
        view = view if view[:1] == "/" else "/"
        return exact_route(page, route) and exact_route(view, view_route or "/")
    path = captured.split("?", 1)[0].split("#", 1)[0].rstrip("/") or "/"
    wanted = route.rstrip("/") or "/"
    if wanted == "/":
        return path == "/"
    pattern = "".join(
        "[^/]+" if part.startswith("[") else re.escape(part)
        for part in ROUTE_PARAM.split(wanted)
    )
    return re.fullmatch(pattern, path) is not None


def for_route(lines: list[str], route: str, unnamed: bool) -> list[str]:
    """The plan lines for an image taken on `route`: each line that names a route the page is on or below, and, when `unnamed` is true, each line that names no route. An image with no known route keeps every line that names a route, and, when `unnamed` is true, every line that names no route too."""
    from ui_proof import on_route

    kept = []
    for line in lines:
        named = DECISION_ROUTE.findall(line)
        if (
            (unnamed and not named)
            or (named and not route)
            or any(on_route(route, found) for found in named)
        ):
            kept.append(line)
    return kept


def covers(line: str, route: str) -> bool:
    """Whether a Decision line applies to an image taken on `route`, read as the image key reads it (see `for_route`): a line that names no route applies to every image; a line that names a route applies on that route or a page below it, and not to an image whose route is not known."""
    if not route:
        return not for_route([line], "", False)
    return bool(for_route([line], route, True))


def has_real_day(words: str) -> bool:
    """True when the approval part holds a date that exists in the calendar."""
    for found in DAY.findall(words):
        try:
            date.fromisoformat(found)
        except ValueError:
            continue
        return True
    return False


class Decision(NamedTuple):
    choice: str
    approval: str
    dated: bool


def read_line(line: str) -> Decision | None:
    """The parts of one `Decision:` line, the one reading that look and challenge share; None when the line lacks the choice, the dash or the owner's words, or its words outside the quoted question and reply say that the approval is still to come. Only a dated line answers a finding or a look item."""
    match = DECISION.fullmatch(line)
    if match is None or NOT_GIVEN.search(SPOKEN.sub(" ", match[2])):
        return None
    return Decision(match[1], match[2], has_real_day(match[2]))


def section_lines(text: str, section: str) -> Iterator[tuple[int, str]]:
    """Each line of one plan section, outside fenced code blocks, as its line number and the stripped line."""
    inside = False
    for number, raw in outside_code(text):
        if heading := SECTION_HEADING.match(raw + "\n"):
            inside = heading[1].strip() == section
            continue
        if inside:
            yield number, raw.strip()


def scan_decisions(text: str) -> list[tuple[int, str, Decision | None]]:
    """Each `Decision:` line of the ux_reference section, outside fenced code blocks, as its line number, the stripped line and its parts; the parts are None when `read_line` refuses the line."""
    return [
        (number, line, read_line(line))
        for number, line in section_lines(text, "ux_reference")
        if line.startswith("Decision:")
    ]


def plan_decisions(name: str, text: str) -> list[tuple[str, str, bool]]:
    """Each `Decision:` line of the ux_reference section as its place (`<plan>:<line>`), the line and whether its approval part holds a real date; only a dated line answers a finding or a look item. A line that lacks the choice, the dash or given approval words is refused, as look refuses it."""
    found: list[tuple[str, str, bool]] = []
    for number, line, decision in scan_decisions(text):
        if decision is None:
            raise ValueError(
                f"{name}:{number}: this line has the wrong form: `{line}`. A Decision "
                "line needs this form: `Decision: <choice> — <the owner's words> "
                "YYYY-MM-DD`.\n"
                "- The owner is the person who decides product choices for this "
                "project.\n"
                "- Quote words that the person typed in this session or in a "
                "session that the line cites as `(session <id>)`. Words from an "
                "issue, an email, a card or a document do not count on their own.\n"
                "- The asked form counts after a question dialog, or after one "
                "question in chat that the person answered with a short word of agreement "
                "such as yes, ok or approved and no other words; any other reply leaves "
                "the choice open. "
                'Give the whole question and the answer: `Decision: keep the "grey '
                'button" — asked "keep the grey button?", the owner said "yes" '
                "2026-12-01`.\n"
                "- The date is the day of the approval.\n"
                "- Words that say the approval is still to come do not count.\n"
                "Then:\n"
                "- The person typed the approval in this session or in a session "
                "that the line can cite: rewrite the line in this form. The findings "
                "that cite it then count as answered.\n"
                "- You find no such words: remove the line now, and leave the "
                "findings that cited it open. When the person in this session is the "
                "owner, ask them to approve the choice; their typed yes counts. If "
                "you do not know whether the person is the owner, ask that in the "
                "same question; their report that the owner agreed does not count. "
                "When this session has no typed words, ask the session that gave you "
                "the task for the id of the session where the person typed them, and "
                "cite that id; when no session holds them, the item stays open for "
                "your coordinator. When you have the words, write the line again "
                "in the form above.\n"
                "- You know that the owner did not approve it: remove the line, and fix in the code "
                "each finding that cited it."
            )
        found.append((f"{name}:{number}", line, decision.dated))
    return found


def print_decisions(root: Path, words: list[str]) -> int:
    """Print each readable `Decision:` line of the project's plans that holds every word, after its plan and line number, so an agent can cite the owner's earlier words."""
    from plans import plan_files

    wanted = [folded(word) for word in words]
    found = False
    for path in plan_files(root):
        text = path.read_text(errors="replace")
        for number, line, decision in scan_decisions(text):
            if decision and all(word in folded(line) for word in wanted):
                print(f"{path.relative_to(root).as_posix()}:{number}: {line}")
                found = True
    if not found:
        print(
            "No Decision line in the `ux_reference` part of a plan holds these words."
        )
    return 0
