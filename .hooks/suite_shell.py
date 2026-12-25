"""HE-TEST-RUNS: reads shell text and CI expressions as words, variables and folders, without running them."""

import posixpath
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import product
from pathlib import PurePosixPath

from e2e_workflow_scope import shell_lines
from suite_select import ROOT, placed, unclear
from workflow_shell import SHELL_KEYWORDS, ShellSegment, split_shell_segments

EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")
SHELL_MARKS = " \t&|;<>(){}[]'\"`$\\*?#"
ONE_WORD = str.maketrans(
    {mark: chr(0xE000 + at) for at, mark in enumerate(SHELL_MARKS)}
)
AS_WRITTEN = {0xE000 + at: mark for at, mark in enumerate(SHELL_MARKS)}
SHOWN_EXPRESSION = re.compile(r"\$\{ci:([^}]*)\}")
VARIABLE = re.compile(
    r"\$(?:\{(?P<long>ci:[^}]*|\w+|[@*#])(?:\[[@*]\])?(?::?-(?P<other>[^}]*))?\}|(?P<short>\w+|[@*#]))"
)
BRACES = re.compile(r"(?<!\$)\{([^{}]*,[^{}]*)\}")
ARRAY = re.compile(r"(\w+\+?)=")
HERE = r'"?\$\{?(?:0|BASH_SOURCE(?:\[0\])?)\}?"?'
SCRIPT_FOLDER = re.compile(rf"\$\(\s*dirname\s+(?:--\s+)?{HERE}\s*\)|\$\{{0%/\*\}}")
FOLDER_CALL = re.compile(
    r'\$\(\s*cd\s+(?:--\s+)?"?([^"$()]+)"?\s*(?:&&|;)\s*pwd(?:\s+-P)?\s*\)'
)
TOP_CALL = re.compile(r"\$\(\s*git\s+rev-parse\s+--show-toplevel\s*\)")
ROOT_VARIABLES = ("GITHUB_WORKSPACE", "CI_PROJECT_DIR", "ci:github.workspace")
MOST_READINGS = 256
Values = dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class Place:
    """Where a command stands: its folder (None is not known), its variables, its text, its file and the CI command that led to it."""

    cwd: str | None
    values: Mapping[str, tuple[str, ...]]
    source: str
    outer: str = ""
    text: str = ""
    functions: Mapping[str, tuple[ShellSegment, ...]] = field(default_factory=dict)
    last: str | None = None
    pushed: tuple[str | None, ...] = ()


def words_of(value: object) -> tuple[str, ...]:
    items = value if isinstance(value, list) else [value]
    return tuple(
        str(item).lower() if isinstance(item, bool) else str(item)
        for item in items
        if isinstance(item, (str, int, float))
    )


def expressions(text: str) -> str:
    """The CI expressions of a text as shell variables, so that one reader fills in both."""
    return EXPRESSION.sub(lambda found: f"${{ci:{found[1].translate(ONE_WORD)}}}", text)


def readings(text: str, values: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Each text that the known variables give; a variable with no known value stays as it is."""
    names = {
        name
        for found in VARIABLE.finditer(text)
        if values.get(name := found["long"] or found["short"])
    }
    return [filled_in(text, chosen) for chosen in choices(names, values)]


def filled_in(text: str, chosen: Mapping[str, str]) -> str:
    return VARIABLE.sub(
        lambda found: chosen.get(found["long"] or found["short"], found[0]), text
    )


def choices(
    names: set[str], values: Mapping[str, tuple[str, ...]]
) -> list[dict[str, str]]:
    ordered = sorted(names)
    count = 1
    for name in ordered:
        count *= len(values[name])
    if count > MOST_READINGS:
        return [{}]
    return [
        dict(zip(ordered, chosen, strict=True))
        for chosen in product(*(values[name] for name in ordered))
    ]


def filled(value: str, values: Mapping[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(readings(expressions(value), values))


def with_values(
    values: Mapping[str, tuple[str, ...]], given: object, prefix: str = ""
) -> Values:
    """The variables after an `env`, `variables` or `with` mapping of a CI file."""
    found = dict(values)
    for name, value in given.items() if isinstance(given, dict) else ():
        raw = value.get("value") if isinstance(value, dict) else value
        parts = [part for one in words_of(raw) for part in filled(one, found)]
        found[f"{prefix}{name}"] = tuple(part for part in parts if part)
        if not prefix:
            found[f"ci:env.{name}"] = found[name]
    return found


def braces(word: str) -> list[str]:
    """A word with its shell brace lists written out."""
    found = BRACES.search(word)
    if not found:
        return [word]
    return [
        whole
        for part in found[1].split(",")
        for whole in braces(word[: found.start()] + part + word[found.end() :])
    ]


HEREDOC = re.compile(
    r"(?m)^((?:[^\n#]*[\s/;&|(])?(?:ba|z|da)?sh(?:\s[^\n<|]*)?)<<-?\s*(['\"]?)(\w+)\2[^\n]*\n(.*?)^[ \t]*\3[ \t]*$",
    re.DOTALL,
)


def shell_segments(text: str) -> list[ShellSegment]:
    text = HEREDOC.sub(r"(\n\4)", TOP_CALL.sub(ROOT, text))
    return [part for line in shell_lines(text) for part in split_shell_segments(line)]


@dataclass(frozen=True)
class Block:
    """An open `(`, `if` or `case`: where it began, where each finished branch ended, and whether one branch always runs."""

    kind: str
    start: Place
    ends: tuple[Place, ...] = ()
    whole: bool = False
    pattern: bool = False

    def branch(self, place: Place, *, whole: bool = False) -> "Block":
        return replace(self, ends=(*self.ends, place), whole=whole, pattern=True)

    def joined(self, place: Place) -> list[Place]:
        """The place after the block for each folder that a branch leads to; a variable holds the value of each branch."""
        ends = [*self.ends, place, *([] if self.whole else [self.start])]
        names = {name for end in ends for name in end.values}
        values = {
            name: either(*(end.values.get(name) for end in ends)) for name in names
        }
        folders = dict.fromkeys(end.cwd for end in ends)
        return [replace(place, cwd=folder, values=values) for folder in folders]


def either(*items: tuple[str, ...] | None) -> tuple[str, ...]:
    """The values that a variable may have; none when one of its sources is not known."""
    return tuple(dict.fromkeys(one for item in items if item for one in item)) * all(
        items
    )


LOOPS = frozenset({"for", "while", "until", "select"})


def in_pattern(blocks: tuple[Block, ...]) -> bool:
    return bool(blocks) and blocks[-1].pattern and blocks[-1].kind == "case"


def body_end(segments: list[ShellSegment], at: int) -> int:
    """The place after a subshell or a loop that starts here, or 0 when none does."""
    open_kinds: list[str] = []
    for end in range(at, len(segments)):
        segment = segments[end]
        words = [word for word in segment.tokens if word not in SHELL_KEYWORDS - LOOPS]
        head = (words or [""])[0]
        kind = open_kinds[-1] if open_kinds else ""
        if kind == "pattern" and head != "esac":
            open_kinds[-1] = "case" if segment.op == ")" else kind
        elif segment.op == "(" and not segment.tokens:
            open_kinds.append("(")
        elif head in LOOPS or head == "case":
            open_kinds.append("pattern" if head == "case" else "loop")
        elif kind == "case" and segment.op.startswith(";;") and not head:
            open_kinds[-1] = "pattern"
        elif (kind == "(" and segment.op == ")") or (kind, head) in CLOSED:
            open_kinds.pop()
        if not open_kinds or open_kinds[0] in {"case", "pattern"}:
            return end + 1 if end > at else 0
    return 0


CLOSED = {("loop", "done"), ("case", "esac"), ("pattern", "esac")}


def function_body(segments: list[ShellSegment], at: int) -> tuple[str, int, int] | None:
    """The name of a shell function that starts here, and the place of its first and last command."""
    words = segments[at].tokens
    ops = [segment.op for segment in segments[at + 1 : at + 3]]
    if words[:1] == ["function"] and len(words) > 1:
        name, start = words[1], at + 1 if "{" in words else at + 3
    elif len(words) == 1 and ops == ["(", ")"] and not segments[at + 1].tokens:
        name, start = words[0], at + 3
    else:
        return None
    depth = int("{" in words)
    for end in range(start, len(segments)):
        head = segments[end].tokens[:1]
        depth += (head == ["{"]) - (head == ["}"])
        if depth <= 0:
            return name, start, end + 1
    return None


def array_items(
    segments: list[ShellSegment], at: int
) -> tuple[str, list[str], int] | None:
    """The name and the words of a shell list that starts here, and the place after it."""
    opened = ARRAY.fullmatch((segments[at].tokens or [""])[-1])
    if not opened or at + 1 >= len(segments) or segments[at + 1].op != "(":
        return None
    words: list[str] = []
    for end in range(at + 1, len(segments)):
        if segments[end].op == ")":
            return opened[1], words, end + 1
        words += segments[end].tokens
    return None


def given_words(words: list[str]) -> Values:
    """The variables that hold the arguments of a script or a function."""
    whole = " ".join(words)
    return {
        "@": (whole,),
        "*": (whole,),
        **{str(at): (word,) for at, word in enumerate(words, 1)},
    }


def tool_name(word: str) -> str:
    base = PurePosixPath(word).name
    return base.partition("@")[0] or base


def quoted(word: str) -> str:
    return word if unclear(word) else shlex.quote(word)


def plain_words(segment: ShellSegment) -> list[str]:
    """The words of a command without its redirections."""
    words: list[str] = []
    skip = False
    for at, word in enumerate(segment.tokens):
        if skip:
            skip = False
        elif at in segment.redir_tokens or word.startswith("<"):
            skip = word.endswith((">", "<", "|"))
        else:
            words.append(word)
    return words


def assigned(values: Mapping[str, tuple[str, ...]], words: list[str]) -> Values:
    found = dict(values)
    for word in words:
        name, _, value = word.partition("=")
        parts = readings(value, found)
        found[name] = () if not value or any(map(unclear, parts)) else tuple(parts)
    return found


def moved(place: Place, words: list[str]) -> list[Place]:
    """The place after `cd` for each folder that the text shows; its folder is None when the text does not show it."""
    target = next(
        (word for word in words if not word.startswith("-") or word == "-"), "$"
    )
    if target == "-":
        return [replace(place, cwd=place.last, last=place.cwd)]
    found = []
    names = {
        name
        for each in VARIABLE.finditer(target)
        if place.values.get(name := each["long"] or each["short"])
    }
    for chosen in choices(names, place.values):
        path = filled_in(target, chosen)
        folder = None if unclear(path) else placed(place.cwd or "", path)
        lost = folder is None or folder.startswith(("..", "/"))
        if lost or (place.cwd is None and not path.startswith(ROOT)):
            folder = None
        values = {**place.values, **{name: (one,) for name, one in chosen.items()}}
        found.append(replace(place, cwd=folder, last=place.cwd, values=values))
    return found


def script_folders(text: str, folder: str) -> str:
    """A shell script with the calls that find its own folder or the repository as plain paths."""
    here = posixpath.join(ROOT, folder)
    text = SCRIPT_FOLDER.sub(here, text)
    return FOLDER_CALL.sub(lambda found: posixpath.normpath(found[1].strip()), text)
