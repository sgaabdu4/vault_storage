"""The words and sentences of a text, counted one way for screen text and for the text of a pull request."""

import re

SLOT = ""
WORD = re.compile(r"\S+")
HAS_LETTER_OR_DIGIT = re.compile(r"[^\W_]")
CLOSERS = "\"')]}”’»"
OPENERS = "\"'“‘("
SENTENCE_ENDS = (".", "!", "?", "…")
CJK_ENDS = ("。", "！", "？")
ABBREVIATIONS = frozenset(
    ("e.g.", "i.e.", "etc.", "vs.", "mr.", "mrs.", "ms.", "dr.", "st.", "no.")
    + ("approx.", "incl.", "min.", "max.", "a.m.", "p.m.")
)
DOTTED = re.compile(r"^(?:[^\W\d_]\.)+$")
# More short forms that stand before a lower case word or a name in the prose of a pull request.
PROSE_ABBREVIATIONS = ABBREVIATIONS | frozenset(
    ("al.", "ca.", "cf.", "co.", "ed.", "eq.", "fig.", "inc.", "jr.", "ltd.", "p.")
    + ("pp.", "prof.", "resp.", "sec.", "sr.", "v.", "vol.")
)
# Short forms that are also a unit after a number.
UNITS = frozenset(("ms.", "min.", "max.", "st.", "sec.", "no.", "co.", "p.", "v."))
NUMBER = re.compile(r"\d[\d.,]*%?$")
# Words that start a sentence and name no person after an initial.
STARTERS = frozenset(
    ("A", "After", "All", "An", "And", "Before", "Both", "But", "Each", "For")
    + ("He", "Here", "I", "If", "In", "It", "No", "Now", "On", "Only", "She")
    + ("So", "That", "The", "Then", "There", "These", "They", "This", "Those")
    + ("We", "When", "You")
)
# Lower case words that stand before a person's initial.
BEFORE_A_NAME = frozenset(
    (
        "and",
        "as",
        "ask",
        "asked",
        "by",
        "from",
        "of",
        "per",
        "see",
        "than",
        "to",
        "with",
    )
)
CJK = re.compile(r"[぀-ヿ㐀-䶿一-鿿]+")


def word_weight(token: str) -> int:
    if SLOT in token:
        return 1
    if not HAS_LETTER_OR_DIGIT.search(token):
        return 0
    runs = CJK.findall(token)
    if not runs:
        return 1
    rest = HAS_LETTER_OR_DIGIT.search(CJK.sub("", token))
    return sum((len(run) + 1) // 2 for run in runs) + bool(rest)


def initial(token: str, before: str | None, following: str) -> bool:
    """Whether a capital letter with a stop is the initial of a person's name."""
    name = following.lstrip(OPENERS).rstrip(CLOSERS + ".,;:!?")
    if len(token) != 2 or not token[0].isupper() or name in STARTERS:
        return False
    return before is None or before[:1].isupper() or before.lower() in BEFORE_A_NAME


def ends_in_prose(core: str, before: str | None, following: str) -> bool:
    """Whether a full stop ends a sentence of a pull request's prose: a unit or a lone letter does before a capital, and each other word does unless it is an abbreviation."""
    word = core.lstrip(OPENERS).lower()
    head = following.lstrip(CLOSERS + OPENERS)[:1]
    if word in UNITS and before is not None and NUMBER.search(before):
        return head.isupper() or head == SLOT
    if word in PROSE_ABBREVIATIONS:
        return False
    if DOTTED.match(word):
        single = len(word) == 2 and (head.isupper() or head == SLOT)
        return single and not initial(core.lstrip(OPENERS), before, following)
    return not core.endswith("..") or not head.islower()


def ends_sentence(
    token: str, following: str | None, before: str | None = None, prose: bool = False
) -> bool:
    """Whether the sentence ends at this token; `prose` for the text of a pull request, which also reads the token before."""
    core = token.rstrip(CLOSERS)
    if core.endswith(CJK_ENDS):
        return True
    if not core.endswith(SENTENCE_ENDS):
        return False
    if following is None:
        return True
    if prose and core.endswith("."):
        return ends_in_prose(core, before, following)
    if core.lower() in ABBREVIATIONS or DOTTED.match(core):
        return False
    head = following.lstrip(CLOSERS + OPENERS)[:1]
    return head == SLOT or head.isupper() or head.isdigit() or not head.isalpha()


def sentences_of(text: str, prose: bool = False) -> list[tuple[int, str]]:
    """The word count and the text of each sentence of one line."""
    tokens = WORD.findall(text)
    found: list[tuple[int, str]] = []
    start = current = 0
    for index, token in enumerate(tokens):
        current += word_weight(token)
        following = tokens[index + 1] if index + 1 < len(tokens) else None
        before = tokens[index - 1] if index else None
        if current and ends_sentence(token, following, before, prose):
            found.append((current, " ".join(tokens[start : index + 1])))
            start, current = index + 1, 0
    if current:
        found.append((current, " ".join(tokens[start:])))
    return found


def measure_line(text: str) -> tuple[int, int, int]:
    counts = [words for words, _ in sentences_of(text)]
    return sum(counts), len(counts), max(counts, default=0)
