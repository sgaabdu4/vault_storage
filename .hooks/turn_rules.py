"""The rules of the end of a turn, loaded only when the last message or a changed plan holds a word that a rule needs; see `turn_text`."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from project_files import keep, left_out
from turn_text import HANDS, OFFERS

MODIFIER = r"(?:(?:also|just|then|instead|now|simply|temporarily)\s+)?"
SUBJECT = (
    r"(?:\b(?:i|we)(?:'ll|'d|\s+(?:can|could|will|would|should|might|may))\s+"
    r"|\b(?:me|us)\s+to\s+|\b(?:shall|should|can|could)\s+(?:i|we)\s+|\blet's\s+)"
)
OFFER_WORDS = rf"{SUBJECT}(?:[^\n.?!]{{0,80}}?\bor\s+)?{MODIFIER}"
LINE_START = rf"^[ \t]*(?:[-*]\s+)?{MODIFIER}"
OFFER = rf"(?:{OFFER_WORDS}|{LINE_START})"
SKIPS = (
    ("waive", re.compile(r"\bwaiv(?:e|ing)\b"), re.compile(r"\bwaiv"), '"waive"'),
    (
        "N/A — user",
        re.compile(
            r"\bn/a\s*[—–-]+\s*user\b(?!\s+(?:request|story|stories|flow|data|input)\b)"
        ),
        re.compile(r"\bn/a\b|\bnot applicable\b"),
        '"N/A" or "not applicable"',
    ),
    (
        "excluded by the user",
        re.compile(r"\bexcluded by the user"),
        re.compile(r"\bexclud"),
        '"exclude"',
    ),
    (
        "skip",
        re.compile(
            OFFER + r"skip\s+(?:(?:the|this|that|a|an|one|its|local)\s+)*"
            r"(?:[\w-]+\s+){0,2}?(?:checks?|gates?|hooks?|tests?|reviews?|scans?|steps?)\b",
            re.MULTILINE,
        ),
        re.compile(r"\bskip"),
        '"skip"',
    ),
    (
        "override",
        re.compile(
            OFFER + r"override\s+(?:(?:the|this|that|a|an|its)\s+)*"
            r"(?:[\w-]+\s+){0,2}?(?:checks?|gates?|hooks?|guards?|rules?|refusals?|blocks?)\b",
            re.MULTILINE,
        ),
        re.compile(r"\boverrid"),
        '"override"',
    ),
    (
        "--no-verify",
        re.compile(
            rf"{SUBJECT}(?:(?!without\b)[^\n.?!]|\.(?=\S)){{0,160}}?--no-verify"
            rf"|{LINE_START}`?(?:git\s+)?(?:push|commit)\b[^\n]*?--no-verify",
            re.MULTILINE,
        ),
        re.compile(r"no-verify"),
        '"--no-verify"',
    ),
)
PARAGRAPH = re.compile(r"\n\s*\n")
DECISION_START = re.compile(r"(?m)^[ \t]*Decision:")
QUOTED = re.compile(
    r"^[ \t]*(```|~~~)[\s\S]*?^[ \t]*\1[^\n]*$|\"[^\"\n]*\"|“[^”\n]*”"
    r"|`(?![^`\n]*--no-verify)[^`\n]*`|^[ \t]*>[^\n]*$",
    re.MULTILINE,
)
FIX = (
    "Hard Eng: the last message of this turn hands work back to the person. Do "
    "the work that it hands back, then end the turn again with a report. Ask the person "
    "only for a secret, a sign-in, a payment, the approval of a step that is hard "
    "to undo, a product choice that is the person's to make, or a fact that "
    "changes the work and that you cannot find yourself. "
    "Ask at most one question that needs a decision or a fact from the person, "
    "even when several points below each need one: ask the one that matters most, "
    "and the next one after the person answers."
)
DRAFT_INTRO = re.compile(
    r"^[^\n]*\b(?:reply|respond)\b[^\n]*:[ \t]*\n(?:[ \t]*\n)*",
    re.IGNORECASE | re.MULTILINE,
)
OTHER_HANDS = re.compile(r"\b(?:click|tap|merge)", re.IGNORECASE)
FENCE_CLOSE = {
    "```": re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE),
    "~~~": re.compile(r"^[ \t]*~~~[^\n]*$", re.MULTILINE),
}
BLOCK_QUOTE = re.compile(r"(?:^[ \t]*>[^\n]*(?:\n|\Z))+", re.MULTILINE)
SENTENCE_END = re.compile(r"[.!?](?:[\s\"”]|\Z)")
CHECK_IN = re.compile(
    r"(?:how\s+)?(?:are|were)\s+you\b|how\s+(?:do|did|have)\s+you\b"
    r"|(?:how\s+)?is\s+everything\b",
    re.IGNORECASE,
)
THING = re.compile(
    r"\b(?:the|a|an|this|that|these|those|it|its|your|my|our|their|his|her|or|to)\b"
    r"|\d",
    re.IGNORECASE,
)

LEAD = r"(?:^|(?<!\d)[.!?:;]\s+|\n)\s*"
THEN = r"(?:(?:then|now|just|first|next)\s+)?"
STARTED = re.compile(LEAD + THEN + r"\Z")
LISTED = re.compile(LEAD + r"(?:[-*+]|\d+[.)])\s+" + THEN + r"\Z")
POLITE = re.compile(
    r"(?:\b(?:please|kindly|can you|could you)|(?:^|[.!?:;,]\s+|\n\s*|\b(?:and|so|then"
    r"|now)\s+)you(?:'ll| will| can| could| should| must| need to| have to)(?: (?:need "
    r"to|have to|just|now|then|also|first))?)\s+\Z",
    re.IGNORECASE,
)
WAITED = re.compile(r"\b(?:once|after|when|if) you(?:'ve| have)?\s+\Z", re.IGNORECASE)
VERB = re.compile(
    r"\b(?:click|tap|reply|respond|merge|clicked|tapped|replied|responded|merged)\b",
    re.IGNORECASE,
)
MERGED = re.compile(
    r"\s+(?:it|this|that|(?:the|this|that|your)\s+(?:pr|pull request|branch|change)|pr\b|pull request|#\d)",
    re.IGNORECASE,
)
NOUNS = {
    "click": {
        "handler",
        "handlers",
        "event",
        "events",
        "target",
        "targets",
        "area",
        "areas",
        "through",
        "tracking",
        "listener",
        "listeners",
    },
    "tap": {
        "target",
        "targets",
        "area",
        "areas",
        "event",
        "events",
        "handler",
        "handlers",
        "bounds",
    },
    "reply": {"all", "text", "length", "for", "from", "draft"},
    "respond": set(),
}
WORD = re.compile(r"[a-z0-9'-]+")
KEPT_WORDS = frozenset(
    [
        "password",
        "passwords",
        "passcode",
        "passcodes",
        "passkey",
        "passkeys",
        "secret",
        "secrets",
        "keys",
        "token",
        "credential",
        "credentials",
        "2fa",
        "mfa",
        "otp",
        "pin",
        "login",
        "oauth",
        "captcha",
        "payment",
        "payments",
        "pay",
        "billing",
        "invoice",
        "purchase",
        "subscription",
        "delete",
        "deletes",
        "deleted",
        "deleting",
        "deletion",
        "wipe",
        "destroy",
        "irreversible",
        "permanent",
        "permanently",
        "revoke",
    ]
)
KEPT_PHRASES = (
    "api key",
    "api-key",
    "secret key",
    "private key",
    "access key",
    "signing key",
    "ssh key",
    "license key",
    "access token",
    "auth token",
    "api token",
    "bearer token",
    "one-time code",
    "one-time password",
    "verification code",
    "pairing code",
    "sign in",
    "sign-in",
    "signed in",
    "signing in",
    "log in",
    "log-in",
    "logged in",
    "logging in",
    "credit card",
    "card details",
    "be undone",
    "force push",
    "force-push",
    "transfer ownership",
    "drop the table",
    "drop table",
    "drop the database",
    "drop database",
)
PATTERNS = {
    "prose": re.compile(
        r"^[ \t]*(```|~~~)[^\n]*\n.*?^[ \t]*\1[^\n]*$|^[ \t]*(?:>|#{1,6}\s)[^\n]*$"
        r"|\*\*[^*\n]*\?\*\*(?=[ \t]*[^\s])|`[^`\n]*`|\"[^\"\n]*\"|“[^”\n]*”"
        r"|\bhttps?://\S+",
        re.MULTILINE | re.DOTALL,
    ),
    "sentence": re.compile(r"[^.!?\n]+[.!?]*"),
    "user_skip": re.compile(
        r"\bN/A\s*[—–-]+\s*user\s*,|\bexcluded by the user\b", re.IGNORECASE
    ),
    "offer": re.compile(
        r"\b(?:(?:do you )?want me to|would you like me to|should (?:i|we)|"
        r"shall (?:i|we)|do you want (?:me|us) to|ok(?:ay)? (?:if i|to)|"
        r"can i go ahead)\b",
        re.IGNORECASE,
    ),
    "offer_said": re.compile(
        r"\blet me know if you(?:'d| would)? (?:want|like) me to\b", re.IGNORECASE
    ),
}


def draft_end(message: str, at: int) -> int | None:
    """The end of the quoted, fenced or block-quoted text that starts at `at`, or None when no such text starts there."""
    lead = message[at:].lstrip(" \t")
    start = len(message) - len(lead)
    if lead[:3] in FENCE_CLOSE:
        closing = FENCE_CLOSE[lead[:3]].search(message, message.find("\n", start) + 1)
        return closing.end() if closing and message.find("\n", start) != -1 else None
    if lead[:1] in ('"', "“"):
        close = message.find('"' if lead[0] == '"' else "”", start + 1)
        return close + 1 if close != -1 else None
    if block := BLOCK_QUOTE.match(message, start):
        return block.end()
    return None


def without_drafts(message: str) -> str:
    """The message without each reply draft for someone else: a line that names a reply and ends with a colon, then a quoted, fenced or block-quoted text of at least eight words with a sentence end. A short fixed word, and a line that also asks for a click or a merge, stay."""
    parts: list[str] = []
    at = 0
    for intro in DRAFT_INTRO.finditer(message):
        if intro.start() < at or OTHER_HANDS.search(intro[0]):
            continue
        end = draft_end(message, intro.end())
        if end is None:
            continue
        draft = message[intro.end() : end]
        if len(WORD.findall(draft.lower())) < 8 or not SENTENCE_END.search(draft):
            continue
        parts += [message[at : intro.start()], "\n\n"]
        at = end
    return "".join([*parts, message[at:]])


def check_in(sentence: str) -> bool:
    """A short question about how the person is (`How are you holding up?`), which asks for no decision: it starts with `are you`, `how do you` or `is everything`, has at most eight words, and names no thing, choice or step."""
    lowered = sentence.strip(" \t*_-#>").lower()
    return (
        CHECK_IN.match(lowered) is not None
        and len(WORD.findall(lowered)) <= 8
        and THING.search(lowered) is None
    )


def prose(message: str) -> str:
    """The message without code, quotes, block quotes and links: words the turn says itself."""
    return PATTERNS["prose"].sub(" ", message)


def kept(paragraph: str) -> bool:
    """A paragraph that names a secret, a sign-in, a payment or a step that is hard to undo may ask the person."""
    lowered = paragraph.lower()
    return not KEPT_WORDS.isdisjoint(WORD.findall(lowered)) or any(
        phrase in lowered for phrase in KEPT_PHRASES
    )


def hands_back(part: str) -> bool:
    """True when the paragraph asks the person to click, tap, reply or merge: the verb starts a sentence or a list item, follows `please` or `you can`, or follows `once you`; a past form counts only after `once you`."""
    for found in VERB.finditer(part):
        verb, at, end = found[0].lower(), found.start(), found.end()
        reach = max(0, at - 80)
        if WAITED.search(part, reach, at):
            return True
        if verb.endswith("ed"):
            continue
        if verb == "merge":
            if MERGED.match(part, end) and (
                STARTED.search(part, reach, at) or POLITE.search(part, reach, at)
            ):
                return True
            continue
        following = part[end : end + 30].split()
        if following and following[0].lower().strip(".,;:") in NOUNS[verb]:
            continue
        if any(lead.search(part, reach, at) for lead in (STARTED, LISTED, POLITE)):
            return True
    return False


def turn_problems(
    message: str,
    person: Callable[[], str | None] = lambda: None,
    refused: Callable[[], bool] = lambda: False,
) -> list[str]:
    """The problems of the last message; `person` gives the person's words, read only when the message offers a skip; `refused` says whether Hard Eng refused a merge of the agent in this session, read only when a paragraph asks the person to merge."""
    message = without_drafts(message)
    lowered = message.lower()
    found = PATTERNS
    text = prose(message)
    paragraphs = PARAGRAPH.split(text)
    problems: list[str] = []
    handing = [
        part
        for part in paragraphs
        if any(word in part.lower() for word in HANDS)
        and hands_back(part)
        and not kept(part)
    ]
    if handing and (
        not all("merge" in part.lower() for part in handing) or not refused()
    ):
        problems.append(
            "The last message asks the person to click a control, to merge, or to "
            "reply with a fixed word such as `go`. First find the step that the "
            "click, the merge or the reply starts.\n"
            "  - A step that is hard to undo, such as a merge or a deploy: take it "
            "yourself only when a message from the person in this session names "
            "that step and approves it (`merge it when checks pass`), or when a "
            "project rule lets you take that kind of step without asking. When "
            "neither is true, end your report with one question that names the "
            "step, such as `Do you approve the merge of PR 12?`. Do not ask for a "
            "fixed reply word.\n"
            "  - Any other step: take it yourself now, with a command, or with the "
            "browser or device tools for a click.\n"
            "  - A step that you are allowed to take, but no tool you have can click its "
            "control: say in your report which control it is and what stops you. Do not ask the person to "
            "click it, unless it is a sign-in, a secret or a payment."
        )
    questions = [
        sentence
        for sentence in found["sentence"].findall(text)
        if sentence.rstrip(" \t*_)]").endswith("?")
        and not sentence.lstrip(" \t-*").lower().startswith("or ")
        and not check_in(sentence)
    ]
    if (count := len(questions)) > 1:
        problems.append(
            f"The last message asks {count} questions that need a decision or a "
            "fact from the person. Find each answer that you can find yourself. "
            "Of the questions left, ask only the one that matters most. Ask the "
            "next one after the person answers. A short question about how the "
            "person is, such as `How are you holding up?`, is not counted."
        )
    offers = [
        sentence
        for part in paragraphs
        if any(word in part.lower() for word in (*OFFERS, "let me know"))
        and not kept(part)
        for sentence in found["sentence"].findall(part)
        if (found["offer"].search(sentence) and sentence.rstrip().endswith("?"))
        or found["offer_said"].search(sentence)
    ]
    if offers:
        problems.append(
            "The last message offers a step instead of doing it: "
            f'"{" ".join(offers[0].split())}" When the step is part of what the '
            "person asked for and is not hard to undo, do it now; it needs no new "
            "approval. When it is part of the request and hard to undo, do it only "
            "when the person approved it in this session or a project rule allows "
            "it. Else end your report with one question that asks for approval. "
            "When it is not part of the request, name it in your report as a "
            "suggestion, without a question."
        )
    if problem := skip_problem(lowered, person, "The last message"):
        problems.append(problem)
    return problems


def skip_problem(
    lowered: str, person: Callable[[], str | None], where: str
) -> str | None:
    """The problem of a text that offers a skip the person did not name first; `person` is read only when the text offers one."""
    plain = QUOTED.sub(" ", lowered)
    offered = [name for name, said, _, _ in SKIPS if said.search(plain)]
    words = person() if offered else None
    if words is None or not (
        unsaid := [
            f'uses the word "{name}", and no message from the person in this '
            f"session holds {own}"
            for name, _, first, own in SKIPS
            if name in offered and not first.search(words)
        ]
    ):
        return None
    return (
        f"{where} offers a skip that the person did not ask for: it "
        + "; ".join(unsaid)
        + ". Do not offer the skip in other words either. Do the work, or "
        "report what blocks it."
    )


def own_since(root: Path, base: str, start: str) -> list[str]:
    """The files that the branch's own commits changed after the session start and up to `base`; a commit that the default branch holds is another person's work that a rebase brought in."""
    from plans import default_branch_point

    point = default_branch_point(root)
    listing = ["log", "--format=", "--name-only", "--full-history", base]
    known = ["--not", start, *([point] if point else [])]
    asked = [*listing, *known, *left_out()]
    return keep(
        "listings",
        ("own_since", str(root), *asked),
        lambda: subprocess.check_output(
            ["git", *asked], cwd=root, text=True
        ).splitlines(),
    )


def plan_problems(
    root: Path,
    base: str,
    names: list[str],
    cited: Callable[[str], bytes | None],
    log: Callable[[], bytes | None],
    widened: tuple[str, list[str]] | None = None,
) -> list[str]:
    """Each plan line that this session adds with `N/A — user` or `excluded by the user` and quotes none of the person's words (a line that only names the mark in a code span or in quotes records no skip, see `plan_marks`), and each Decision line that it adds whose quoted owner words the person did not give (see `decision_problems`). Skip lines are read against `base` in `names`; Decision lines against the base and in the plans of `widened` when a push widened the scope, else as the skip lines. Each plan text at a base is read once."""
    from plan_runs import PERSON_QUOTE, skip_cases, skip_kind
    from plans import is_plan_path

    skips = PATTERNS["user_skip"]
    since, decides_in = widened or (base, names)
    added: list[tuple[str, str]] = []
    decided: list[tuple[str, str, str]] = []
    texts: dict[str, str] = {}
    for name in dict.fromkeys([*names, *decides_in]):
        path = root / name
        if not is_plan_path(Path(name)) or not path.is_file():
            continue
        text = path.read_text(errors="replace")
        if name in decides_in and DECISION_START.search(text):
            decided.append((name, text, text_at(root, texts, f"{since}:{name}")))
        if name not in names or not skips.search(text):
            continue
        from plan_marks import new_skip_lines

        added += new_skip_lines(
            name, text, text_at(root, texts, f"{base}:{name}"), skips
        )
    if not (added or decided) or (data := log()) is None:
        return []
    from person_words import folded, person_messages, person_words

    messages = person_messages(data)
    words = folded(" ".join(messages))
    problems = decision_problems(decided, messages, data, cited) if decided else []

    for name, line in added:
        quotes = [
            " ".join((a or b).split()).lower() for a, b in PERSON_QUOTE.findall(line)
        ]
        if any(quote in words for quote in quotes):
            continue
        session = cited_session(line)
        data = cited(session) if session else None
        other = None if data is None else person_words(data)
        if other is not None and any(quote in other for quote in quotes):
            continue
        problems.append(
            f"{name}: the line `{line[:80]}` "
            + (
                f"cites session {session}, but no transcript of that session was "
                "found on this machine."
                if session and other is None
                else "says that the person decided a skip, but no words in double "
                "quotes in it come from the person's messages in this session or in "
                "a session that it cites."
            )
            + skip_cases(skip_kind(line))
        )
    return problems


def text_at(root: Path, texts: dict[str, str], blob: str) -> str:
    """The text of `<revision>:<path>`, empty when Git has none, read once for each blob into `texts`."""
    if blob not in texts:
        shown = subprocess.run(
            ["git", "show", blob],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        texts[blob] = shown.stdout if shown.returncode == 0 else ""
    return texts[blob]


def cited_session(line: str) -> str:
    """The session id that a plan line cites as `(session <id>)`, or an empty text."""
    return line.partition("(session ")[2].partition(")")[0].strip()


def given(
    answers: list[str],
    questions: list[str],
    spoken: list[str],
    pairs: list[tuple[str, str]],
) -> bool:
    """True when each quoted answer stands inside one spoken message, or, with quoted questions, when one question and answer pair matches them whole."""
    from decision_lines import normal

    if not questions:
        return all(any(f" {a} " in text for text in spoken) for a in answers)
    return any(
        all(q == normal(question) for q in questions)
        and all(a == normal(answer) for a in answers)
        for question, answer in pairs
    )


def decision_problems(
    plans: list[tuple[str, str, str]],
    messages: list[str],
    data: bytes,
    cited: Callable[[str], bytes | None],
) -> list[str]:
    """Each Decision line of these plans (each as its name, its text and its text at the session base), not among the Decision lines of the base text, that quotes owner words the person did not give: a quote of the person's typed words, or, with `asked "<question>"`, the whole question and the whole answer of a question dialog, or of one question in an agent message and the person's next typed message. A line that cites `(session <id>)` is proven from that session's log instead. A line with no quoted owner words is left as it is."""
    from decision_lines import normal, owner_quotes, scan_decisions

    spoken = [f" {normal(text)} " for text in messages]
    pairs: list[tuple[str, str]] | None = None
    logs: dict[str, bytes | None] = {}
    problems: list[str] = []
    for name, text, old in plans:
        before = {line for _, line, _ in scan_decisions(old)}
        for number, line, decision in scan_decisions(text):
            if decision is None or line in before:
                continue
            answers, questions = owner_quotes(decision.approval)
            if not answers:
                continue
            if session := cited_session(line):
                if session not in logs:
                    logs[session] = cited(session)
                other = logs[session]
                if other is None:
                    problems.append(
                        f"{name}:{number}: the Decision line `{line[:80]}` cites "
                        f"session {session}, but no transcript of that session was "
                        "found on this machine. Cite a session whose log is on this "
                        "machine, or remove the quote; the item stays open for your "
                        "coordinator."
                    )
                    continue
                found = given(answers, questions, *cited_words(other, questions))
            elif questions:
                pairs = cited_words(data, questions)[1] if pairs is None else pairs
                found = given(answers, questions, spoken, pairs)
            else:
                found = given(answers, questions, spoken, [])
            if not found:
                problems.append(
                    f"{name}:{number}: the Decision line `{line[:80]}` quotes words "
                    "that the person did not give in this session or in a session "
                    "that it cites, so the owner's words are not found. Quote words "
                    "that the person typed in this session or in a session that the "
                    "line cites as `(session <id>)`; the asked form "
                    '(`asked "<question>"`) needs the whole question and answer of a '
                    "question dialog, or of one question in chat and the person's "
                    "next typed message. "
                    + (
                        "Ask the owner and quote the answer. When the session log "
                        "holds no dialog answer (Codex), ask the person to type the "
                        "choice and quote it."
                        if any(text.strip() for text in messages)
                        else "If the person typed these words in another session, get "
                        "its id from the session that gave you the task and cite it. "
                        "When no session holds the words, remove the quote; the item "
                        "stays open for your coordinator."
                    )
                )
    return problems


def cited_words(
    data: bytes, questions: list[str]
) -> tuple[list[str], list[tuple[str, str]]]:
    """The spoken messages and the question and answer pairs of a cited session's log, each read only when the line needs it."""
    if questions:
        from question_answers import answer_pairs

        return [], answer_pairs(data)
    from decision_lines import normal
    from person_words import person_messages

    return [f" {normal(text)} " for text in person_messages(data)], []
