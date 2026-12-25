"""Claude Code PreToolUse hook: note real-app previews on Artifact pages, and check the person's words on a redesign mockup (HE-REAL-APP-PREVIEW)."""

import json
import re
from pathlib import Path

from gate_config import JsonObject

PAGE_ACTIONS = {"publish", "quickstart"}
QUOTE = re.compile(r'<!--\s*redesign:\s*"(.*?)"\s*-->', re.DOTALL)
YES = re.compile(
    r"(?:yes|yeah|yep|sure|ok(?:ay)?|please do|go ahead)"
    r"(?:[\s,.!]+(?:yes|please|sure|do|go ahead|why not|no problem|no rush|thanks|thank you|\(recommended\)))*"
    r"[\s.!]*"
)
COMMAND = re.compile(r"\s*<command-.*?<command-args>(.*)</command-args>", re.DOTALL)
MIN_WORDS = 3
SPACELESS = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]"
)
MIN_SIGNS = 6
SIGNS = str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014", "''\"\"--")
QUESTION = "Do you want a free redesign mockup?"
NOTE = (
    "HE-REAL-APP-PREVIEW: if this page shows a proposed change to this project's app screens, "
    "do not publish a hand-made mock. Build the change in the real app in an isolated checkout, "
    "capture before and after images with the project's browser or device tools, send them in the "
    "conversation and record them in the plan's ux_reference. One exception: the person asked, in "
    "their own words, for a redesign, a new look or design ideas to choose from. Then a free mockup "
    "may use other components, colours and layout. Put this line in the page, with the person's "
    'exact words: `<!-- redesign: "their words" -->`. Code checks that the person typed them. Your '
    "own view that a change is a redesign does not count. For anything else, carry on."
)
FREE = (
    "HE-REAL-APP-PREVIEW: the person typed these words, so this redesign mockup may use other "
    "components, colours and layout. Put the word Mockup in its title and keep its file out of the "
    "app's source. It settles the direction only. Build the direction that the person picks with the "
    "app's real components and tokens, and show before and after captures of the real app."
)
REFUSED = (
    "HE-REAL-APP-PREVIEW: this page says that the person asked for a redesign, but the person did "
    f"not type the quoted words in this session. Quote {MIN_WORDS} or more of the person's exact "
    f'words that ask for it. If there are none, ask "{QUESTION}" and quote the answer "yes", '
    "or make the change in the real app and show before and after captures."
)


def quoted_words(tool_input: JsonObject) -> str | None:
    """The words on the redesign line of the page file, or None when the page has no such line or cannot be read."""
    path = tool_input.get("file_path")
    if not isinstance(path, str) or not path:
        return None
    try:
        found = QUOTE.search(Path(path).read_text(errors="replace"))
    except OSError:
        return None
    return found[1] if found else None


def plain(text: str) -> str:
    """The words with no difference in case, spaces, HTML escapes, curly signs or the form of an accent."""
    from html import unescape
    from unicodedata import normalize

    from person_words import folded

    return folded(normalize("NFC", unescape(text)).translate(SIGNS))


def command_words(data: bytes) -> list[str]:
    """What the person typed after each slash command, which the session log keeps in `<command-args>`."""
    from person_words import person_messages

    said: list[bytes] = []
    for line in data.splitlines():
        if b"<command-args>" not in line:
            continue
        try:
            entry = json.loads(line)
            content = entry["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(content, str) and (found := COMMAND.match(content)):
            entry["message"]["content"] = found[1]
            said.append(json.dumps(entry).encode())
    return list(person_messages(b"\n".join(said)))


def person_typed(quote: str, data: bytes) -> bool:
    """True when one message or dialog answer of the person holds the quote, or when the quote is the yes to QUESTION."""
    from person_words import person_messages
    from question_answers import answer_pairs, asked_answers

    words = plain(quote)
    if words.rstrip(".!") == "yes":
        return any(
            QUESTION.lower() in asked and YES.fullmatch(plain(answer))
            for asked, answer in answer_pairs(data)
        )
    if len(words.split()) < MIN_WORDS and len(SPACELESS.findall(words)) < MIN_SIGNS:
        return False
    said = [plain(message) for message in person_messages(data)]
    said += [plain(message) for message in command_words(data)]
    said += [plain(answer) for _, answer in asked_answers(data)]
    return any(words in text for text in said)


def decision(payload: object) -> dict[str, object] | None:
    if not isinstance(payload, dict) or payload.get("tool_name") != "Artifact":
        return None
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return None
    if tool_input.get("action", "publish") not in PAGE_ACTIONS:
        return None
    note = NOTE
    if (quote := quoted_words(tool_input)) is not None:
        from person_words import transcript

        if (data := transcript(payload)) is not None:
            if not person_typed(quote, data):
                from command_guard import deny

                return deny(REFUSED)
            note = FREE
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": note,
        }
    }


if __name__ == "__main__":
    from command_guard import respond

    raise SystemExit(respond(decision))
