"""HE-SOURCE-COVERAGE: the form of a plan's Sources + coverage section; it proves no truth."""

import re
from collections.abc import Callable
from pathlib import Path

import plans
from plan_runs import PERSON_QUOTE, skip_cases
from source_scan import split_outside

SECTION = "Sources + coverage"
STATUSES = ("In scope", "Later", "Proposal", "Open")
DECIDERS = ("user", "client")
OWNER_FORMS = (
    "For a choice by the task owner or coordinator, write a `Proposal` row that "
    "ends `; yes — user|client, <place of the standing authority>`, or `Later — "
    'coordinator — Authority: "<quote>" (<place>)` when AGENTS.md, '
    "AGENTS.override.md or docs/adr/*.md holds the quote"
)
FORMS = (
    "`- <item>: In scope — <exact words from the Acceptance + steps line that "
    "names and proves it>`, `- <item>: Later — user|client, <place of the "
    "decision>`, `- <item>: Proposal — <your own rule, limit or exclusion>; yes — "
    'user|client, <place of the answer>, "<their words>"` or `- <item>: Open — <question for the '
    f"client or the user>`. {OWNER_FORMS}"
)
ROWS = (
    "one row for each person or role, team, screen, rule and requested outcome "
    f"that the sources name: {FORMS}"
)
ASK = "The plan is not Ready before the answer"
PAUSE = "in Blockers, and set the plan to Draft with `Handoff: Clarification`"
NO_READER = ("pending", "n/a", "none")
AUTHORITY = ' — Authority: "([^"\n]{3,})" \\(([^()\n]+)\\)'
BY_COORDINATOR, LATER = "excluded by the coordinator", ": Later — coordinator"
COORDINATOR_FORMS = {
    marker: re.compile(re.escape(marker) + AUTHORITY)
    for marker in (BY_COORDINATOR, LATER)
}
STANDING_RECORDS = ("AGENTS.md", "AGENTS.override.md", "docs/adr/*.md")
LINES = {
    "Sources": (
        "each source the user gave, separated by `;`, each with the words `read "
        "in full`, or `N/A — reason` when the request is the only source"
    ),
    "Reviewer": (
        "what a second reader found after it read only the sources and the plan, "
        "or `N/A — reason` for one small source"
    ),
    "Deliverables": (
        "each thing that you make for the client outside the repository, or `None`"
    ),
}


def decided(text: str) -> bool:
    who, _, place = text.partition(",")
    name, _, note = who.strip().lower().partition(" ")
    named = not note or (note.startswith("(") and note.endswith(")"))
    return name in DECIDERS and named and bool(place.strip())


def asked(blockers: str, text: str) -> bool:
    words = text.lower().strip("`?. ")
    return bool(words) and words in blockers


def row_status(row: str) -> tuple[int, str]:
    marks = [(row.find(f": {status} — "), status) for status in STATUSES]
    return min((mark for mark in marks if mark[0] > 0), default=(0, ""))


def row_error(row: str, acceptance: list[str], blockers: str) -> str | None:
    at, status = row_status(row)
    rest = row[at + len(status) + 5 :].strip()
    name = f"row '{row[:60]}'"
    if not status:
        return f"{name} has no status; give this row one of these forms: {FORMS}"
    if status == "In scope":
        words = rest.strip("`")
        if not words or not any(words in line for line in acceptance):
            return (
                f"{name} points to no acceptance line; after `In scope — ` copy "
                "exact words from the Acceptance + steps line that names this item "
                "and proves it"
            )
    elif status == "Later" and not (decided(rest) or LATER in row):
        return (
            f"{name} names no decider; after `Later — ` write `client`, or `user` "
            "when the work is for the user, then a comma and the place of the "
            "decision. A name can follow the word in brackets: `client (head "
            "teacher), call minute 18`. Your own exclusion is a "
            f"`Proposal` row, never a decision of the client. {OWNER_FORMS}"
        )
    elif status == "Open" and not asked(blockers, rest):
        return (
            f"{name} is an open question. Set `Status: Draft` and `Handoff: "
            "Clarification`, copy the question of this row into Blockers and "
            f"ask the user. {ASK}"
        )
    elif status == "Proposal":
        proposal, mark, answer = rest.rpartition("; yes — ")
        answered = mark and proposal.strip() and decided(answer)
        if not answered and not asked(blockers, proposal or rest):
            return (
                f"{name} is a proposal with no answer. Set `Status: Draft` and "
                "`Handoff: Approval` (`Clarification` while an `Open` row "
                "waits), copy the proposal of this row into Blockers as a "
                f"question and ask the user. {ASK}. After a yes, add `; yes — "
                'user|client, <place of the answer>, "<their words>"`'
            )
    return None


ANGLED_LINK = re.compile(r"<(https?://[^\s<>]+)>")


def real_place(answer: str) -> bool:
    """False when the place of the answer is a placeholder or says that the answer is still to come."""
    from decision_lines import NOT_GIVEN, normal

    place = ANGLED_LINK.sub(r"\1", answer.partition(",")[2])
    return not (
        "<" in place or "todo" in normal(place).split() or NOT_GIVEN.search(place)
    )


def records_yes(sections: dict[str, str], name: str) -> bool:
    """A `Proposal` row that names `name` and holds a person's yes."""
    for line in sections.get(SECTION, "").splitlines():
        row = line.strip()
        at, status = row_status(row)
        if row.startswith(("- ", "* ", "+ ")) and status == "Proposal":
            proposal, mark, answer = row[at + len(status) + 5 :].rpartition("; yes — ")
            if (
                mark
                and proposal.strip()
                and decided(answer)
                and real_place(answer)
                and name in row[:at] + proposal
            ):
                return True
    return False


def standing_words(plan: Path) -> str:
    """The person's standing words that the project records: its agent rules and its decision records."""
    root = next(
        (folder for folder in plan.resolve().parents if (folder / ".git").exists()),
        plan.parent,
    )
    files = [path for form in STANDING_RECORDS for path in sorted(root.glob(form))]
    return " ".join(
        " ".join(path.read_text(errors="replace").split()) for path in files
    )


def coordinator_errors(
    entries: list[str], rows: list[str], plan: Path | None
) -> list[str]:
    """A part that the coordinator excluded or put off cites the person's standing words that allow it, as the project records them."""
    if plan is None:
        return []
    cited = [(text, BY_COORDINATOR) for text in entries if BY_COORDINATOR in text]
    cited += [(text, LATER) for text in rows if LATER in text]
    for text, marker in cited:
        found = COORDINATOR_FORMS[marker].search(text)
        if found is None:
            problem = (
                f"names the coordinator; write `{marker.strip(': ')} — Authority: "
                '"<the person\'s standing words, quoted>" (<place>)`'
            )
        elif " ".join(found[1].split()) not in standing_words(plan):
            problem = (
                "quotes words that no record of the person's standing words holds; "
                "copy the words exactly from AGENTS.md, AGENTS.override.md or a "
                "decision record in docs/adr/"
            )
        else:
            continue
        return [f"`{text[:80]}` {problem}"]
    return []


ISSUE_REFERENCE = re.compile(r"(?<![^\s\[(*_])#([0-9]+)(?![^\s.,;:!?\])*_])")
ISSUE_PATH = re.compile(r"/(?:issues|pull)/([0-9]+)(?![a-zA-Z0-9-])")
URL_START = re.compile(r"https?://")
SENTENCE_END = ".,;:!?"
TRAILING_MARKS = SENTENCE_END + "]>*_\"'"


def bare_url_target(text: str) -> str:
    target = text.rstrip(TRAILING_MARKS)
    if not target.endswith(")"):
        return target
    depth = end = 0
    for index, char in enumerate(target, 1):
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif char in TRAILING_MARKS or char == ")":
            continue
        end = index
    return target[:end]


def issue_number(match: re.Match[str], *, bare: bool) -> int | None:
    after = match.string[match.end() :]
    if after.startswith(",") and ISSUE_PATH.match(after, 1):
        after = ""
    if bare:
        after = after.rstrip(SENTENCE_END)
    elif after.startswith("/") and len(after) > 1:
        after = ""
    return None if after else int(match[1])


def cite_target(target: str, found: list[int | None]) -> None:
    from rule_files import destination_path

    paths = ISSUE_PATH.finditer(destination_path(target))
    found.extend([issue_number(match, bare=False) for match in paths] or [None])


def mask_links(line: str, found: list[int | None]) -> str:
    from rule_files import link_spans

    rest = []
    pos = 0
    for start, end, target in link_spans(line):
        if start >= pos:
            rest.append(line[pos:start])
            cite_target(target, found)
            pos = end
    return " ".join([*rest, line[pos:]])


def citations(text: str, place: str, problems: list[str]) -> list[int | None]:
    """One number per issue citation and None per document citation."""
    if "#" not in text and "/" not in text and "[" not in text and "]" not in text:
        return []
    found: list[int | None] = []

    def mask_path(match: re.Match[str]) -> str:
        found.append(issue_number(match, bare=True))
        return "/"

    text = text.replace("`", "")
    if "[" in text:
        text = "\n".join(mask_links(line, found) for line in text.splitlines())
    if "](" in text:
        problems.append(
            f"{place}: write each link on one line as `[label](target)`, with no title"
        )
    for word in text.split():
        plain, *urls = URL_START.split(word)
        for url in urls:
            cite_target(bare_url_target(url), found)
        plain = plain.lstrip("<\"'").rstrip(TRAILING_MARKS + ")")
        plain = ISSUE_PATH.sub(mask_path, plain)
        found.extend(map(int, ISSUE_REFERENCE.findall(plain)))
    return found


def request_only_errors(acceptance: str, lines: list[str]) -> list[str]:
    problems: list[str] = []
    rows: list[str] = []
    for line in lines:
        if line.startswith(("- ", "* ", "+ ")):
            rows.append(line[2:])
        elif rows and "](" in line.replace("`", ""):
            rows[-1] += "\n" + line
    cited: set[int | None] = set()
    for name, texts in (
        ("Acceptance + steps line", acceptance.splitlines()),
        ("coverage row", rows),
    ):
        for number, line in enumerate(texts, 1):
            cited.update(citations(line, f"{name} {number}", problems))
    if len(cited - {None}) > 1:
        problems.append("the request is not the only source")
    if None in cited:
        problems.append("a linked document is a source; name it on the `Sources:` line")
    if rows:
        problems.append(
            "`Sources: N/A` holds no rows; delete the rows, or name each "
            "source on the `Sources:` line"
        )
    return problems


def entry_errors(lines: list[str], entries: list[str]) -> list[str]:
    problems: list[str] = []
    texts = entries.copy()
    start = next(i for i, line in enumerate(lines) if line.startswith("Sources:"))
    for line in lines[start + 1 :]:
        if line.startswith(("Reviewer:", "Deliverables:", "- ", "* ", "+ ")):
            break
        if texts and "](" in line.replace("`", ""):
            texts[-1] += "\n" + line
    counts = [
        len(citations(entry, f"Sources: entry {index}", problems))
        for index, entry in enumerate(texts, 1)
    ]
    if any(count > 1 for count in counts):
        problems.append(
            "an entry names one source one time; give each source its own entry"
        )
    return problems


def form_errors(sections: dict[str, str], plan: Path | None = None) -> list[str]:
    part = sections.get(SECTION, "")
    lines = [line.strip() for line in part.splitlines()]
    found = {
        name: [
            line[len(name) + 1 :].strip()
            for line in lines
            if line.startswith(f"{name}:")
        ]
        for name in LINES
    }
    sources = found["Sources"]
    if not part.strip():
        return [
            (
                f"plan needs one '## {SECTION}' section. The request is the only "
                "source: write `Sources: N/A — reason`, with no `Reviewer:` line "
                "and no rows. Else write a "
                "`Sources:` line with each source the user gave and the words "
                "`read in full`, a `Reviewer:` line, a `Deliverables:` line, then "
                f"{ROWS}"
            )
        ]
    if len(sources) == 1 and sources[0].startswith("N/A — "):
        return request_only_errors(sections.get("Acceptance + steps", ""), lines)
    rows = [line[2:].strip() for line in lines if line.startswith(("- ", "* ", "+ "))]
    missing_lines = [
        f"needs one '{name}:' line: {wanted}"
        for name, wanted in LINES.items()
        if len(found[name]) != 1 or not found[name][0]
    ]
    if missing_lines:
        return missing_lines
    entries = [entry.strip() for entry in split_outside(sources[0]) if entry.strip()]
    unread = [entry for entry in entries if not read_state(entry)]
    problems = entry_errors(lines, entries)
    if unread:
        problems.append(
            f"source '{unread[0][:60]}' is not read in full; read the parts that you have not read, and change "
            "the entry to `<the source>, read in full`. If you cannot read a part, name that part in "
            f"this entry and {PAUSE}. After the user excludes it in this session, add "
            "`excluded by the user, \"<the person's own sentence that excludes "
            'it>"` to this entry'
        )
    unquoted = [
        entry
        for entry in entries
        if "excluded by the user" in entry and not PERSON_QUOTE.search(entry)
    ]
    if unquoted:
        problems.append(
            f"the source entry `{unquoted[0]}` says that the user excluded a "
            f"part, but it quotes none of the person's words:{skip_cases('source')}"
        )
    problems += coordinator_errors(entries, rows, plan)
    reviewer = found["Reviewer"][0].lower()
    if reviewer.startswith(NO_READER if len(entries) > 1 else "pending"):
        problems.append(
            "the second reader has not run; a second reader is required for "
            "more than one source and for one large source. Start a "
            "reader, give it only the sources and the plan, repair what it "
            "finds and write its result on the 'Reviewer:' line. No reader "
            f"can start: set `Reviewer: Pending` and write that {PAUSE}"
        )
    if not rows:
        return [*problems, f"needs {ROWS}"]
    decisions = "\n" + sections.get("Decisions + authorization", "")
    block = decisions.partition("\nBlockers:")[2].partition("\nHandoff:")[0]
    label = block.partition("\n")[0].strip()
    blockers = "" if not label or plans.no_blockers(label) else block.lower()
    acceptance = sections.get("Acceptance + steps", "").splitlines()
    return problems + [
        error for row in rows if (error := row_error(row, acceptance, blockers))
    ]


def read_state(entry: str) -> bool:
    full = "read in full" in entry and "not read in full" not in entry
    return full or "excluded by the user" in entry or BY_COORDINATOR in entry


def coverage_errors(
    sections: dict[str, str],
    legacy: bool,
    age: Callable[[], bool] | None,
    plan: Path | None = None,
) -> list[str]:
    """A Complete plan from before the rule stays valid: an unchanged one, and one last edited before the installed update."""
    errors: list[str] = [] if legacy else form_errors(sections, plan)
    if errors and age is not None and not age():
        return []
    return [f"{SECTION}: {error} (HE-SOURCE-COVERAGE)" for error in errors]
