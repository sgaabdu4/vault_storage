"""Reads a shell command whose every step has one of a closed list of plain forms. Loaded only for a command that a rule refuses."""

import re

# In zsh a bracket after a variable can hold arithmetic that sets another variable.
NO_BRACKET = r"(?![^\s\"'\\$`\[]*\[)"
VARIABLE = rf"\$(?:[A-Za-z_]\w*(?!\w)|\d|[!$?]|\{{\w+\}}){NO_BRACKET}"
WORD = (
    rf"(?:[\w./~=:@%+,\-^*?]|{VARIABLE}|'[^'\n]*'|\"(?:[^\"\\$`\n]|{VARIABLE}"
    rf"|\$(?=[^\w!$?{{(\[#'\"]){NO_BRACKET})*\")+"
)
REDIRECT = rf"[ \t]*(?:&?>>?|<)[ \t]*(?:&\d|{WORD})"
ITEM = rf"(?:[ \t]+{WORD}|{REDIRECT})"
FILES = r"(?:[ \t]+[\w./~][\w./~\-]*)*"
SHOWN = rf"sed[ \t]+-n[ \t]+(?:'\d+(?:,\d+)?p'|\d+(?:,\d+)?p){FILES}"
STRICT = r"set(?:[ \t]+(?:-[eux]+|-[eux]*o[ \t]+pipefail))+"
WORD_END = r"(?![^\s;&|<>)])"
BLANK = r"[ \t\n]*(?:#[^\n]*(?:\n|\Z)[ \t\n]*)*"
START = re.compile(BLANK)
JOINT = re.compile(
    rf"(?:[ \t]*(?:&&|\|\||\|&?|;|&|\n|\Z)|[ \t]+#[^\n]*(?:\n|\Z)){BLANK}"
)


def plain_steps(text: str, step: re.Pattern[str]) -> list[re.Match[str]] | None:
    """Each step of the text, or None when one does not have a form that `step` names."""
    found: list[re.Match[str]] = []
    joint = START.match(text)
    while joint and joint.end() < len(text):
        part = step.match(text, joint.end())
        if part is None:
            return None
        found.append(part)
        joint = JOINT.match(text, part.end())
    return found if joint else None
