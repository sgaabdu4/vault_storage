"""Reads the settings file of a JavaScript test runner as text: literal values, constants, imports of its own files and file patterns."""

import json
import posixpath
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from source_scan import code_without_comments


class Unknown:
    """A value that the text does not show."""


UNKNOWN = Unknown()
# A settings object whose spread or base is not known: a missing key may still be set.
HOLE = "..."
EMPTY: Mapping[object, object] = {}
NAME = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
NUMBER = re.compile(r"-?\d[\d_.]*")
CAST = re.compile(r"\s*\b(?:as|satisfies)\b\s*[\w$.]+(?:<[^;{}]*?>)?(?:\[\])*")
GOES_ON = re.compile(r"[.?+\-*/|&=<>%([]")
FLAGS = re.compile(r"[a-z]*")
ARROW = re.compile(r"\s*(?::[^={]*)?=>\s*")
RETURN = re.compile(r"\breturn\b")
EXPORT = re.compile(r"\bexport\s+default\s+|\bmodule\.exports\s*=\s*")
IMPORT = re.compile(
    r"""\bimport\s+(?:([\w$]+)\s*,?\s*)?(?:\{([^}]*)\}\s*)?from\s*["'](\.[^"']*)["']"""
)
CHANGED = r"(?:\s*=(?![=>])|\.(?:push|unshift|splice)\()"
HOLES = re.compile(r"\$\{([^}]*)\}")
ESCAPE = re.compile(r"\\(.)", re.DOTALL)
PAIRS = {"(": ")", "[": "]", "{": "}"}
MERGERS = frozenset(
    {"defineConfig", "mergeConfig", "defineProject", "defineWorkspace"}
    | {"createJestConfig", "Object.assign"}
)
JOINERS = frozenset(
    {"path.join", "path.resolve", "join", "resolve", "path.posix.join"}
    | {"fileURLToPath", "url.fileURLToPath"}
)
HERE = frozenset({"__dirname", "import.meta.dirname", "import.meta.url"})
CONSTANTS: dict[str, object] = {
    "true": True,
    "false": False,
    "null": None,
    "undefined": None,
    "configDefaults.include": ["**/*.{test,spec}.?(c|m)[jt]s?(x)"],
    "configDefaults.exclude": ["**/node_modules/**", "**/.git/**"],
}
SUFFIXES = ("", ".ts", ".js", ".mts", ".mjs", ".cts", ".cjs", ".json")


def join(folder: str, path: str) -> str:
    """A repository path from a folder and a path; a path that leaves the repository starts with `..` or `/`."""
    joined = posixpath.normpath(posixpath.join(folder, path))
    return "" if joined == "." else joined


def word_set(text: str) -> frozenset[str]:
    return frozenset(text.split())


def folder_of(name: str) -> str:
    return name.rpartition("/")[0]


def get(value: object, *keys: str) -> object:
    """The value below these keys: None when it is not set, UNKNOWN when the text cannot show it."""
    for key in keys:
        if isinstance(value, Unknown):
            return UNKNOWN
        if not isinstance(value, dict):
            return None
        value = value.get(key, UNKNOWN if HOLE in value else None)
    return value


def merged(first: object, second: object) -> object:
    if isinstance(first, dict) and isinstance(second, dict):
        keys = {**first, **second}
        return {
            key: merged(first[key], second[key])
            if key in first and key in second
            else holed(value, first if key not in first else second)
            for key, value in keys.items()
        }
    if isinstance(first, Unknown) or isinstance(second, Unknown):
        known = second if isinstance(first, Unknown) else first
        return (
            holed(known, {HOLE: True})
            if isinstance(known, (dict, list))
            else (UNKNOWN if isinstance(second, Unknown) else second)
        )
    if isinstance(first, list) and isinstance(second, list):
        return [*first, *second]
    return second


def holed(value: object, other: Mapping[object, object]) -> object:
    """The value, open to unknown entries when the object beside it is open."""
    if HOLE not in other:
        return value
    if isinstance(value, list):
        return [*value, UNKNOWN]
    if isinstance(value, dict):
        return {HOLE: True, **{key: holed(item, other) for key, item in value.items()}}
    return value


@dataclass
class Settings:
    """The files of the project, with the default export of each settings file that was read."""

    texts: Mapping[str, str]
    known: dict[tuple[str, str], object] = field(default_factory=dict)

    def first(self, folder: str, stems: tuple[str, ...]) -> str | None:
        return next(
            (
                name
                for stem in stems
                for suffix in SUFFIXES[1:]
                if (name := join(folder, stem + suffix)) in self.texts
            ),
            None,
        )

    def read(self, name: str, export: str = "default") -> object:
        if (key := (name, export)) not in self.known:
            self.known[key] = UNKNOWN
            self.known[key] = self._value(name, export)
        return self.known[key]

    def _value(self, name: str, export: str) -> object:
        text = self.texts.get(name, "")
        if name.endswith((".json", ".jsonc")):
            try:
                return json.loads(code_without_comments(text, ".ts"))
            except ValueError:
                return UNKNOWN
        code = code_without_comments(text, ".ts")
        if export != "default":
            return self._constant(name, code, export)
        found = EXPORT.search(code)
        return self._at(name, code, found.end()) if found else UNKNOWN

    def _at(self, name: str, code: str, at: int) -> object:
        try:
            return Reader(
                code, at, lambda word: self._constant(name, code, word)
            ).value()
        except (IndexError, RecursionError):
            return UNKNOWN

    def _constant(self, name: str, code: str, word: str) -> object:
        found = re.search(
            rf"\b(?:const|let|var)\s+{re.escape(word)}\s*(?::[^=;]*)?=\s*", code
        )
        if found:
            key = (name, f"const {word}")
            if key not in self.known:
                self.known[key] = UNKNOWN
                later = rf"\b{re.escape(word)}(?:\.[\w$]+|\[[^\]]*\])*{CHANGED}"
                if not re.search(later, code[found.end() :]):
                    self.known[key] = self._at(name, code, found.end())
            return self.known[key]
        for default, names, source in IMPORT.findall(code):
            pairs = [part.split(" as ") for part in names.split(",") if part.strip()]
            exports = {pair[-1].strip(): pair[0].strip() for pair in pairs}
            exports |= {default: "default"} if default else {}
            if word in exports:
                return self._imported(name, source, exports[word])
        return UNKNOWN

    def _imported(self, name: str, source: str, export: str) -> object:
        path = join(posixpath.dirname(name), source)
        found = next((path + end for end in SUFFIXES if path + end in self.texts), None)
        if found is None or posixpath.dirname(found) != posixpath.dirname(name):
            return UNKNOWN
        return self.read(found, export)


@dataclass
class Reader:
    """Reads one JavaScript expression without running it."""

    code: str
    at: int
    lookup: Callable[[str], object]

    def _next(self) -> str:
        while self.code[self.at : self.at + 1].isspace():
            self.at += 1
        return self.code[self.at : self.at + 1]

    def value(self) -> object:
        found = self._term()
        while cast := CAST.match(self.code, self.at):
            self.at = cast.end()
        if GOES_ON.match(self._next()):
            self._skip()
            return UNKNOWN
        return found

    def _skip(self) -> None:
        """Move to the end of the expression: the next separator outside brackets and strings."""
        depth = 0
        while self.at < len(self.code):
            char = self.code[self.at]
            if char in "\"'`":
                self._string(char)
                continue
            if not depth and char in ",;)]}":
                return
            depth += (char in "([{") - (char in ")]}")
            self.at += 1

    def _string(self, quote: str) -> object:
        start = self.at = self.at + 1
        while self.code[self.at] != quote:
            self.at += 2 if self.code[self.at] == "\\" else 1
        text = self.code[start : self.at]
        self.at += 1
        if quote == "`" and "${" in text:
            parts = {hole: self.lookup(hole.strip()) for hole in HOLES.findall(text)}
            if not all(isinstance(part, str) for part in parts.values()):
                return UNKNOWN
            text = HOLES.sub(lambda hole: str(parts[hole[1]]), text)
        return ESCAPE.sub(r"\1", text)

    def _regex(self) -> object:
        start = self.at = self.at + 1
        inside = False
        while inside or self.code[self.at] != "/":
            char = self.code[self.at]
            inside = (inside or char == "[") and char != "]"
            self.at += 2 if char == "\\" else 1
        body = self.code[start : self.at]
        flags = FLAGS.match(self.code, self.at + 1)
        assert flags is not None
        self.at = flags.end()
        return script_regex(body, "i" in flags[0])

    def _term(self) -> object:
        char = self._next()
        if char and char in "\"'`":
            return self._string(char)
        if char == "/":
            return self._regex()
        if char == "{":
            return self._object()
        if char == "[":
            return self._items("]")
        if char == "(":
            return self._group()
        if number := NUMBER.match(self.code, self.at):
            self.at = number.end()
            return number[0]
        if name := NAME.match(self.code, self.at):
            self.at = name.end()
            return self._named(name[0])
        self._skip()
        return UNKNOWN

    def _items(self, close: str) -> list[object]:
        """The items of a list or of a call, with a known spread opened."""
        items: list[object] = []
        self.at += 1
        while (char := self._next()) != close:
            if char == ",":
                self.at += 1
                continue
            spread = self.code.startswith("...", self.at)
            self.at += 3 if spread else 0
            before = self.at
            item = self.value()
            items += item if spread and isinstance(item, list) else [item]
            if self.at == before:
                raise IndexError
        self.at += 1
        return items

    def _group(self) -> object:
        start = self.at
        self.at += 1
        self._close(")")
        if arrow := ARROW.match(self.code, self.at):
            self.at = arrow.end()
            return self._body()
        end, self.at = self.at, start + 1
        found = self.value()
        self.at = end
        return found

    def _close(self, close: str) -> None:
        while self._next() != close:
            self._skip()
            if self.code[self.at] in ",;":
                self.at += 1
            elif self.code[self.at] != close:
                raise IndexError
        self.at += 1

    def _body(self) -> object:
        """What an arrow function returns, when it returns in one place."""
        if self._next() != "{":
            return self.value()
        start = self.at
        self._skip_block()
        returns = list(RETURN.finditer(self.code, start, self.at))
        if len(returns) != 1:
            return UNKNOWN
        end, self.at = self.at, returns[0].end()
        found = self.value()
        self.at = end
        return found

    def _skip_block(self) -> None:
        depth = 0
        while True:
            char = self.code[self.at]
            if char in "\"'`":
                self._string(char)
                continue
            depth += (char in PAIRS) - (char in PAIRS.values())
            self.at += 1
            if not depth:
                return

    def _named(self, name: str) -> object:
        if name in {"async", "await"}:
            return self._term()
        if name == "new":
            return self._term()
        after = self.code[self.at : self.at + 1]
        if after == "(":
            return self._call(name)
        if after == "[" and name == "devices":
            self._items_at("[")
            return EMPTY
        if arrow := ARROW.match(self.code, self.at):
            self.at = arrow.end()
            return self._body()
        if name in HERE:
            return "."
        if name in CONSTANTS:
            return CONSTANTS[name]
        first, *keys = name.split(".")
        return get(self.lookup(first), *keys)

    def _items_at(self, opened: str) -> list[object]:
        return self._items(PAIRS[opened])

    def _call(self, name: str) -> object:
        items = self._items_at("(")
        if name in MERGERS and items:
            found = items[0]
            for item in items[1:]:
                found = merged(found, item)
            return found
        if name in JOINERS and all(isinstance(item, str) for item in items):
            return posixpath.normpath(posixpath.join(*map(str, items)))
        if name == "URL" and items:
            return items[0]
        return UNKNOWN

    def _object(self) -> dict[object, object]:
        found: dict[object, object] = {}
        self.at += 1
        while (char := self._next()) != "}":
            if char == ",":
                self.at += 1
                continue
            before = self.at
            if self.code.startswith("...", self.at):
                self.at += 3
                spread = self.value()
                found |= spread if isinstance(spread, dict) else {HOLE: True}
            else:
                self._entry(found, char)
            if self.at == before:
                raise IndexError
        self.at += 1
        return found

    def _entry(self, found: dict[object, object], char: str) -> None:
        if char in "\"'`":
            key = self._string(char)
        elif char == "[":
            self._items_at("[")
            key = HOLE
        elif name := NAME.match(self.code, self.at) or NUMBER.match(self.code, self.at):
            self.at = name.end()
            key = name[0]
        else:
            raise IndexError
        after = self._next()
        if after == ":":
            self.at += 1
            found[key] = self.value()
        elif after in {",", "}"}:
            found[key] = self.lookup(str(key))
        else:
            found[key] = UNKNOWN
            self._skip()


def script_regex(body: str, any_case: bool) -> object:
    try:
        return re.compile(
            body.replace("(?<", "(?P<")
            .replace("(?P<=", "(?<=")
            .replace("(?P<!", "(?<!"),
            re.IGNORECASE if any_case else 0,
        )
    except re.error:
        return UNKNOWN


GLOB_OPENERS = {"@(": ")", "(": ")\\)?", "?(": ")?", "+(": ")+", "*(": ")*"}
GLOB_PARTS = {"**/": "(?:[^/]+/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}
GLOB_TOKEN = re.compile(
    r"[@?+*]\(|\*\*/|\*\*|[*?]|\{(?=[^{}]*[,{])|\[!?[^\]/]+\]|\\.|.", re.DOTALL
)


def glob_regex(pattern: str) -> str | None:
    """The regular expression text of a file pattern with `**`, braces and groups; None for `!(...)`."""
    if "!(" in pattern:
        return None
    out, ends = "", [""]
    for token in GLOB_TOKEN.findall(pattern):
        if token in GLOB_OPENERS or token == "{":
            out += r"\(?(?:" if token == "(" else "(?:"
            ends.append(GLOB_OPENERS.get(token, ")"))
        elif token in GLOB_PARTS:
            out += GLOB_PARTS[token]
        elif len(ends) > 1 and token in ",|":
            out += "|"
        elif len(ends) > 1 and token in ")}":
            end = ends.pop()
            out += ")" if out.endswith("(?:[^/]*") else end
        elif len(token) > 1 and token[0] == "[":
            out += "[^" + token[2:] if token[1] == "!" else token
        else:
            out += re.escape(token[-1])
    return out if len(ends) == 1 else re.escape(pattern)
