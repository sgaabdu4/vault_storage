"""The counts of a No clutter rule line."""

import re

NUMBER = re.compile(r"\d+")
COUNT_LIST = r"\d+(?:\s*/\s*\d+)*"
REMOVED_AFTER = re.compile(rf"(?i)\bremoved\s*:?\s*({COUNT_LIST})")
REMOVED_BEFORE = re.compile(rf"(?i)\b({COUNT_LIST})\s+removed\b")


def count_matches(line: str) -> list[re.Match[str]]:
    """Each removed count of the line in reading order. Where one word `removed` has a count on each side, the count after it wins, so `kept 34 removed 0` reads 0."""
    found = {match.end() - 7: match for match in REMOVED_BEFORE.finditer(line)}
    found |= {match.start(): match for match in REMOVED_AFTER.finditer(line)}
    return [found[start] for start in sorted(found)]


def removed_counts(line: str) -> list[int]:
    """The removed counts of the line, one for each screen (see `count_matches`)."""
    found = count_matches(line)
    return [int(number) for match in found for number in NUMBER.findall(match[1])]


def nothing_removed(line: str) -> bool:
    """True when the line gives removed counts, one for each screen, and every one is 0."""
    counts = removed_counts(line)
    return bool(counts) and not any(counts)


BOUND_END = re.compile(
    rf"(?i){COUNT_LIST}\s+(?:kept|added|removed)\b"
    r"|\b(?:kept|added|removed)\s*:?\s*\d|\bkept\s*:"
)
BRACKETS = re.compile(r"\s*\(([^)]*)\)")
REMOVED_LABEL = re.compile(r"(?i)\bremoved\s*(?:\([^)]*\)\s*)?:(?!\s*\d)")
COUNT_WORDS = frozenset(("kept", "removed", "added"))


def plain_words(text: str) -> str:
    """The lowercase letter words of the text, one space apart."""
    return " ".join("".join(c if c.isalpha() else " " for c in text.lower()).split())


def bound_texts(line: str) -> list[str]:
    """The text that names removed elements, in the two taught forms only: the round brackets right after each removed count above 0, and the text after a `Removed:` or `Removed (<words>):` label up to the next kept, added or removed count, a `Kept:` label or the line end. Other text after a count names nothing."""
    counts = [m for m in count_matches(line) if any(map(int, NUMBER.findall(m[1])))]
    named = [found[1] for m in counts if (found := BRACKETS.match(line, m.end()))]
    for label in REMOVED_LABEL.finditer(line):
        end = BOUND_END.search(line, label.end())
        named.append(line[label.end() : end.start() if end else len(line)])
    return named


def names_no_removal(line: str) -> bool:
    """True when the line removes something but no text that names removed elements (see `bound_texts`) holds a word of three letters or more."""
    words = plain_words(" ".join(bound_texts(line))).split()
    return any(removed_counts(line)) and not [
        word for word in words if len(word) > 2 and word not in COUNT_WORDS
    ]
