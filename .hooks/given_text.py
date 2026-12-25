"""Which script a command line gives to a shell, an interpreter or `xargs` by a heredoc, a pipe or a substitution; loaded only when the words of a command together can land a change or skip a hook."""

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import override

from command_guard import _ShellWords
from merge_guard import (
    INTERPRETERS,
    LOOKUP,
    SHELLS,
    SUBSTITUTION_MARKS,
    TEXT_MARK,
    bash_view,
    effective_command,
    literal_dollars,
)

OPENER, CLOSER = SUBSTITUTION_MARKS
INPUT_MARK = "\x1e"
MARKS = re.compile(f"[{OPENER}{CLOSER}{INPUT_MARK}{TEXT_MARK}]")
BRACKETS = re.compile(r"[()]")
HELD = re.compile(rf"{OPENER}(\d+){CLOSER}")
DEPTH_ROOM = 2_000_000
UNREAD = (ValueError, LookupError, TypeError, AttributeError, RecursionError)
STDIN_NAMES = frozenset(("-", "/dev/stdin", "/dev/fd/0", "/proc/self/fd/0"))
SHELL_FLAGS = re.compile(r"[-+][a-z]+")
LEADING_VARIABLE = re.compile(r"(?:^|[;&|(\n])[^\S\n]*\$\{?([a-z_][a-z0-9_]*)")
LONG_VALUES = frozenset(("--rcfile", "--init-file", "--require", "--import"))
LONG_CODE = frozenset(("--eval", "--print"))
OPENS = {
    "{": "}",
    "if": "fi",
    "case": "esac",
    **dict.fromkeys(("while", "until", "for", "select"), "done"),
}
LEADS = frozenset(("!", "do", "then", "else", "elif", "time"))
NONE = frozenset[str]()


@dataclass(eq=False)
class Command:
    """One simple command: its words, the texts and the command lists of its own redirect, and the list inside each of its substitutions. `said` holds the landing words in all of it, and `own` those that its redirect gives."""

    words: list[str]
    feeds: tuple["Feed", "Feed"]
    texts: list[str] = field(default_factory=list)
    held: list["Group"] = field(default_factory=list)
    inputs: list[str] = field(default_factory=list)
    said: frozenset[str] = NONE
    own: frozenset[str] = NONE

    def redirected(self) -> bool:
        return bool(self.texts or self.inputs)

    def given(self) -> frozenset[str]:
        """The landing words in the input; its own redirect wins over a pipe."""
        return (
            self.own if self.redirected() else self.feeds[0].words | self.feeds[1].words
        )

    def inside(self, words: Iterable[str]) -> frozenset[str]:
        return NONE.union(
            *(
                self.held[int(number)].said
                for word in words
                for number in HELD.findall(word)
            )
        )


@dataclass(eq=False)
class Feed:
    """What a pipe or a redirect gives to a part of the command: earlier feeds and parts, shared and never copied. A `source` that has a redirect replaces them."""

    parents: tuple["Feed", ...] = ()
    parts: list["Command | Group"] = field(default_factory=list)
    source: Command | None = None
    words: frozenset[str] = NONE
    texts: list[str] = field(default_factory=list)


@dataclass(eq=False)
class Group:
    """A list of commands: the word that ends it, the input of all of it, and the parts of its pipeline before and after the last pipe."""

    end: str | None
    feed: Feed
    before: Feed
    now: Feed
    parts: list["Command | Group"] = field(default_factory=list)
    piped: bool = False
    said: frozenset[str] = NONE


class _Tokens(_ShellWords):
    """The words of each simple command, the break after them, and whether a redirect waits for its file there; a here-string and an input substitution get a mark."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.here = False
        self.breaks: list[tuple[list[str], str, bool]] = []

    @override
    def redirect(self) -> None:
        start = self.at - 1
        super().redirect()
        self.here = self.text[start : self.at] == "<<<"

    @override
    def end_word(self) -> None:
        if self.word is not None:
            if self.here:
                self.word.insert(0, TEXT_MARK)
            elif self.target and "".join(self.word) == OPENER + "$":
                self.word.insert(0, INPUT_MARK)
                self.target = False
            self.here = False
        super().end_word()

    @override
    def end_segment(self) -> None:
        self.breaks.append(
            (self.current, self.text[self.at - 1 : self.at], self.target)
        )
        super().end_segment()


class _Pipes:
    """The simple commands of a text, each with what gives its input. A part stands in `parts` before all parts inside it, and a feed in `feeds` before all feeds that it gives to."""

    def __init__(self, text: str) -> None:
        self.parts: list[Command | Group] = []
        self.feeds: list[Feed] = []
        self.groups = [self.group(None, self.feed())]
        self.holders: list[Command] = []
        self.closed: Group | None = None
        tokens = _Tokens(text)
        tokens.read()
        for words, mark, redirect in tokens.breaks:
            self.add(words)
            self.end(mark, redirect)
        self.commands = [part for part in self.parts if isinstance(part, Command)]
        for command in self.commands:
            _settle(command)
        for feed in self.feeds:
            source = feed.source
            if source and not source.words and source.redirected():
                feed.texts = source.texts
                continue
            feed.source = None
            if feed.parents:
                feed.texts = feed.parents[0].texts

    def feed(self, *parents: Feed) -> Feed:
        feed = Feed(parents)
        self.feeds.append(feed)
        return feed

    def group(self, end: str | None, feed: Feed) -> Group:
        group = Group(end, feed, self.feed(), self.feed())
        self.parts.append(group)
        return group

    def open(self, end: str, writes: bool = False) -> None:
        outer = self.groups[-1]
        outer.piped = False
        feed = self.feed(outer.feed, outer.before)
        feed.parts += outer.now.parts[-1:] if writes else []
        group = self.group(end, feed)
        outer.now.parts.append(group)
        outer.parts.append(group)
        self.groups.append(group)

    def add(self, words: list[str]) -> None:
        if words and self.holders and words[0].startswith(CLOSER):
            command = self.holders.pop()
            while self.groups.pop() is not command.held[-1]:
                pass
            command.words[-1] = (
                command.words[-1].removesuffix(OPENER + "$")
                + f"{OPENER}{len(command.held) - 1}{CLOSER}"
                + words[0][1:]
            )
            words = words[1:]
        else:
            words = self.keywords(words)
            if not words:
                return
            group = self.groups[-1]
            command = Command([], (group.feed, group.before))
            if self.closed:
                self.closed.feed.source, self.closed = command, None
            for commands in (self.parts, group.now.parts, group.parts):
                commands.append(command)
            group.piped = False
        command.words += words
        if command.words[-1].endswith(OPENER + "$"):
            self.holders.append(command)
            command.held.append(self.group(CLOSER, self.feed()))
            self.groups.append(command.held[-1])

    def keywords(self, words: list[str]) -> list[str]:
        while words:
            first, end = words[0], self.groups[-1].end
            if first in OPENS:
                self.open(OPENS[first])
            elif first == end:
                self.closed = self.groups.pop()
            elif first not in LEADS:
                break
            words = words[1:]
        return words

    def end(self, mark: str, redirect: bool) -> None:
        group = self.groups[-1]
        if mark == ")":
            if group.end == ")":
                self.closed = self.groups.pop()
            return
        if mark == "(":
            self.open(")", redirect)
        elif mark == "|" and not group.piped:
            group.now.parents = (group.before,)
            group.before, group.now, group.piped = group.now, self.feed(), True
        elif mark == "|" or not group.piped:
            group.before, group.now = self.feed(), self.feed()
            group.piped = False
        self.closed = None

    def judge(self, tool: str, landing: Callable[[list[str]], frozenset[str]]) -> None:
        """Find the landing words that each part says and that each feed gives. The name of a call of the tool is no part of its output, and the call is judged by itself."""
        for part in reversed(self.parts):
            if isinstance(part, Group):
                part.said = NONE.union(*(each.said for each in part.parts))
                continue
            name, rest = _program(part.words)
            words = part.words
            if name == tool:
                words = [*words[: len(words) - len(rest)], *rest[1:]]
            held = NONE.union(*(group.said for group in part.held))
            part.said = held | landing([*words, *part.texts])
            part.own = landing(part.texts) | part.inside([*part.texts, *part.inputs])
        for feed in self.feeds:
            if feed.source:
                feed.words = feed.source.own
            else:
                given = (each.words for each in feed.parents)
                feed.words = NONE.union(*given, *(each.said for each in feed.parts))


def _settle(command: Command) -> None:
    """Take the words that give input out of the words of the command."""
    words = command.words
    command.words = [word for word in words if word[0:1] not in (TEXT_MARK, INPUT_MARK)]
    command.texts = [word[1:] for word in words if word.startswith(TEXT_MARK)]
    command.inputs = [word for word in words if word.startswith(INPUT_MARK)]


def _program(words: list[str]) -> tuple[str, list[str]]:
    """The program that a command runs behind its wrappers, whatever its later words are."""
    return effective_command(words, OPENER)


def _depth(command: str) -> int:
    """How many opened brackets stand inside each other at most; a letter in a quote counts too."""
    depth = most = 0
    for bracket in BRACKETS.findall(command):
        depth = depth + 1 if bracket == "(" else max(depth - 1, 0)
        most = max(most, depth)
    return most


def pipes_of(command: str, scripts: bool = False) -> _Pipes:
    """The parts of a command. With `scripts`, a text keeps the `$` that stands in it as a letter, because the shell that reads the text expands it."""
    if MARKS.search(command):
        raise ValueError("a control letter that this reading uses")
    if _depth(command) * len(command) > DEPTH_ROOM:
        raise ValueError("a long command with too many lists inside each other")
    text = bash_view(LOOKUP.sub("gh", command), mark=True, placed=True)
    text = text if scripts else literal_dollars(text)
    return _Pipes(text.replace("\\\n", "").lower())


def flags_of(name: str, word: str) -> tuple[bool, bool, int]:
    """What an option word says: whether code follows, whether the script is the input, and how many of the next words are its values."""
    if word.startswith("--"):
        return word in LONG_CODE and name not in SHELLS, False, word in LONG_VALUES
    if name in SHELLS:
        letters = word if SHELL_FLAGS.fullmatch(word) else ""
        return "c" in letters, "s" in letters, letters.count("o")
    code = "cm" if name.startswith("python") else "r" if name == "php" else "ep"
    for at, letter in enumerate(word[1:], 2):
        if letter in code:
            return True, False, 0
        if letter in "wxri":
            return False, False, at == len(word)
    return False, False, 0


def script_source(name: str, words: list[str]) -> tuple[str, str]:
    """Where a shell or an interpreter takes its script from: `input`, or `code` or `file` with the word that is it."""
    if name == "eval":
        return "code", " ".join(words)
    code = reads = False
    index = 0
    while index < len(words):
        word = words[index]
        if word in STDIN_NAMES and not code:
            return "input", ""
        if not word.startswith(("-", "+")):
            return "code" if code else "input" if reads else "file", word
        holds, takes, values = flags_of(name, word)
        code, reads = code or holds, reads or takes
        index += 1 + values
    return "code" if code else "input", ""


def names_no_call(words: list[str], values: frozenset[str]) -> bool:
    """Whether the words after a tool name no whole call yet, so its input decides what it does."""
    found, index = list[str](), 0
    while index < len(words):
        if not words[index].startswith("-"):
            found.append(words[index])
        index += 2 if words[index] in values else 1
    return not found or (len(found) == 1 and found[0] in ("pr", "mr", "api"))


def read_names(commands: Iterable[Command]) -> frozenset[str]:
    """The variables that a `read` of the command line fills."""
    names = set[str]()
    for command in commands:
        name, rest = _program(command.words)
        if name in ("read", "mapfile", "readarray"):
            names.update(word for word in rest[1:] if word.isidentifier())
            names.update(("reply", "mapfile"))
    return frozenset(names)


def runs_input(text: str, names: frozenset[str]) -> bool:
    """Whether the text of an `eval` takes the name of a command from a variable that a `read` fills."""
    return any(found in names for found in LEADING_VARIABLE.findall(text))


def script_words(
    command: Command,
    names_read: frozenset[str],
    tool: str,
    values: frozenset[str],
    landing: Callable[[list[str]], frozenset[str]],
) -> frozenset[str]:
    """The landing words in the script that a command runs, as far as another part or its input gives it."""
    names = [word.rsplit("/", 1)[-1] for word in command.words]
    takes = "xargs" in names
    if takes and tool in names:
        after = command.words[names.index(tool) + 1 :]
        given = names_no_call(after, values)
        return landing(command.words) | command.given() if given else NONE
    name, rest = _program(command.words)
    if name not in SHELLS and name.rstrip("0123456789.") not in INTERPRETERS:
        return NONE
    source, word = script_source(name, rest[1:])
    inside = command.inside([word])
    if source == "input":
        return NONE if takes else command.given()
    if source == "file":
        return inside if HELD.fullmatch(word) else NONE
    fed = name == "eval" and runs_input(word, names_read)
    filled = HELD.search(word) or fed or word in ("", "{}"[: 2 * takes])
    return landing([word]) | inside | (command.given() if filled else NONE)


def given_script(
    command: str,
    tool: str,
    values: frozenset[str],
    read: Callable[[list[str]], set[str]],
    code: frozenset[str],
) -> bool:
    """Whether a part of the command runs a script that another part or its own input gives, and that script holds landing code. The caller asks only about a command whose words together hold it, so a command that cannot be read counts as one."""
    known = code | {tool}

    def landing(words: list[str]) -> frozenset[str]:
        return known & read(words)

    try:
        pipes = pipes_of(command)
        pipes.judge(tool, landing)
        names = read_names(pipes.commands)
        scripts = [
            script_words(each, names, tool, values, landing) for each in pipes.commands
        ]
    except UNREAD:
        return True
    return any(tool in script and not code.isdisjoint(script) for script in scripts)


def shell_inputs(command: str) -> Iterator[str]:
    """The texts that the shells of a command read as their script from their own redirect or that of their group."""
    for each in pipes_of(command, scripts=True).commands:
        name, rest = _program(each.words)
        if name in SHELLS and script_source(name, rest[1:])[0] == "input":
            texts = each.texts if each.redirected() else each.feeds[0].texts
            for text in texts:
                yield HELD.sub("$", text)
