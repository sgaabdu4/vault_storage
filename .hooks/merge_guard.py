"""Refuse a merge that skips ship: a `gh` command that merges, or that the guard cannot read, passes only as one plain `gh pr merge` with a passed ship record, or as the exact typed merge of a ready PR in a repo with no Hard Eng."""

import json
import os
import re
import shlex
from itertools import chain, pairwise

from command_guard import SHELL_RUNNERS, shell_segments

METHOD_FLAGS = {
    "--rebase": "rebase",
    "-r": "rebase",
    "--squash": "squash",
    "-s": "squash",
    "--merge": "merge",
    "-m": "merge",
}
VALUE_FLAGS = frozenset(
    ("--match-head-commit", "-R", "--repo", "-b", "--body", "-F", "--body-file")
    + ("-t", "--subject", "-A", "--author-email")
)
SHELL_MARKS = re.compile(r"[;&|<>`$(){}\n]")
PULL_NUMBER = re.compile(r"(?:^|/pull/)(\d+)/?$")
REFUSED_FLAGS = frozenset(("--admin", "--auto", "--disable-auto"))
REBASE_STEP = (
    "A typed rebase merge cannot see that the base moved since `ship ready`, so two "
    "ready PRs can turn the base red. Run `python3 .hooks/hard-eng.py ship --stage "
    "merge --merge-method rebase --pr <PR URL> --plan <plan>`, which checks base "
    "currency right before it merges."
)
JOIN_STEP = (
    "A join into a branch that requires linear history needs a merge commit, so the "
    "merge lifts only that rule and puts it back. Run `python3 .hooks/hard-eng.py "
    "ship --stage merge --pr <PR URL> --plan <plan>`."
)
STEP = "Merge with `python3 .hooks/hard-eng.py ship --pr <PR URL> --stage merge`."


def record_for(cwd: str, number: int) -> dict[str, object] | None:
    import subprocess
    from pathlib import Path

    done = subprocess.run(
        ["git", "rev-parse", "--git-path", "hard-eng/ship"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode:
        return None
    try:
        record = json.loads(
            (Path(cwd) / done.stdout.strip() / f"{number}.json").read_text()
        )
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def pr_flags(arguments: list[str]) -> tuple[str | None, set[str], str | None]:
    selector, methods, head = None, set[str](), None
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--match-head-commit" and index + 1 < len(arguments):
            head = arguments[index + 1]
            index += 1
        elif word.startswith("--match-head-commit="):
            head = word.partition("=")[2]
        elif word in VALUE_FLAGS:
            index += 1
        elif word in METHOD_FLAGS:
            methods.add(METHOD_FLAGS[word])
        elif not word.startswith("-") and selector is None:
            selector = word
        index += 1
    return selector, methods, head


def pr_merge_problem(arguments: list[str], cwd: str) -> str | None:
    """The ship record rule; a refused merge of the exact form `<n> -R <owner/name> <method> --match-head-commit <sha>` also passes when that repo has no Hard Eng and the PR is ready."""
    problem = ship_record_problem(arguments, cwd)
    if (
        problem is None
        or "--match-head-commit" not in arguments
        or ("-R" not in arguments and "--repo" not in arguments)
    ):
        return problem
    from plain_repo_merge import plain_repo_problem

    return plain_repo_problem(arguments, cwd, problem)


def ship_record_problem(arguments: list[str], cwd: str) -> str | None:
    selector, methods, head = pr_flags(arguments)
    if "rebase" in methods:
        return REBASE_STEP
    found = PULL_NUMBER.search(selector or "")
    if found is None:
        return f"gh pr merge must name the pull request by number or URL. {STEP}"
    record = record_for(cwd, int(found[1]))
    if record is None or record.get("result") != "passed":
        return f"no passed `ship` record for PR {found[1]}. {STEP}"
    if record.get("method") == "join":
        return JOIN_STEP
    if head != record.get("head"):
        return f"gh pr merge needs `--match-head-commit {record.get('head')}`, the head that `ship` passed. {STEP}"
    if methods != {record.get("method")}:
        return f"the passed `ship` record names the method {record.get('method')}; use only that flag. {STEP}"
    return None


WORD = re.compile(r"[a-z0-9_]+")
UNSAFE = re.compile(r"[{}$`]")
ASSIGNMENT = re.compile(r"[a-z_][a-z0-9_]*=")
API_WORDS = frozenset(
    ("merge", "merges", "mergebranch", "enqueuepullrequest", "mergepullrequest")
    + ("enablepullrequestautomerge",)
)
SHELLS = SHELL_RUNNERS | frozenset(("source", "."))
INTERPRETERS = frozenset(("python", "python3", "node", "ruby", "perl", "php", "deno"))
WRAPPERS = frozenset(
    ("env", "command", "exec", "nice", "nohup", "time", "timeout", "sudo", "xargs")
    + ("caffeinate", "stdbuf", "builtin", "setsid", "ionice")
)
KEYWORDS = frozenset(("{", "}", "!", "if", "then", "do", "else", "elif", "while"))
VALUE_FLAGS_GH = frozenset(
    ("-r", "--repo", "-b", "--body", "--body-file", "-t", "--title", "-f", "--field")
    + ("--raw-field", "-x", "--method", "-h", "--header", "-q", "--jq", "--json")
    + ("--branch", "--base", "--head", "--label", "--search", "--state", "--limit")
)
LOOKUP = re.compile(
    r"\"?(?:\$\(|`)\s*(?:which|command\s+-v|type\s+-p|whence\s+-p)\s+gh\s*(?:\)|`)\"?",
    re.IGNORECASE,
)
GIT_ALIAS = re.compile(r"^(?:alias\.[^=]+=)?!")
PLACEHOLDER = re.compile(r"\{(?:owner|repo|branch)\}")
FIELD_FLAGS = ("-f", "--field", "--raw-field")
PLAIN_REASON = (
    "a `gh` command that merges, or that cannot be read, must be exactly one "
    "plain `gh pr merge`."
)


def literal_dollars(command: str) -> str:
    out, quote, escaped = list[str](), "", False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        out.append("" if char == "$" and quote == "'" else char)
    return "".join(out)


SUBSTITUTION_MARKS = ("\x1c", "\x1d")
TEXT_MARK = "\x1f"
UNMARKED = dict.fromkeys(range(0x1C, 0x20), " ")


def bash_view(command: str, mark: bool = False, placed: bool = False) -> str:
    """The command as bash reads its words, in a form that shlex reads the same: a line join and a comment dropped; a `#` inside a word kept as a letter that shlex does not read as a comment; an ANSI-C quote `$'...'` as a plain quote of its text; a command substitution inside double quotes as its own command; and each heredoc body as quoted words of its command, with its substitutions as commands when bash expands it. With `mark`, every command substitution is its own command, with the first of `SUBSTITUTION_MARKS` before its `$` and the second where it ends. With `placed`, each heredoc body stands right after its operator, behind `TEXT_MARK`."""
    substitutes = "$(" in command or "`" in command
    if (
        "#" not in command
        and "$'" not in command
        and "<<" not in command
        and ('"' not in command or not substitutes)
        and not (mark and (substitutes or "<(" in command))
    ):
        return command
    return _BashReader(command, mark, placed).read()


def _held(inner: str, mark: bool, quote: str = "", placed: bool = False) -> str:
    """The text that puts a substitution's command `inner` in its own command, inside the quote it is in."""
    opener, closer = SUBSTITUTION_MARKS if mark else ("", "")
    return f"{opener}${quote} ; ( {bash_view(inner, mark, placed)} ) ; {quote}{closer}"


class _BashReader:
    """One pass over a command that keeps what bash reads as words; `start` says whether the next letter starts a word."""

    def __init__(self, command: str, mark: bool = False, placed: bool = False) -> None:
        self.command, self.index, self.quote, self.start = command, 0, "", True
        self.mark, self.placed = mark, placed
        self.places: list[int] = []
        self.kept: list[str] = []
        self.bodies: list[tuple[str, bool, bool]] = []

    def read(self) -> str:
        command = self.command
        while self.index < len(command):
            letter, pair = command[self.index], command[self.index : self.index + 2]
            self.index += 1
            if pair == "\\\n" and self.quote != "'":
                self.index += 1
            elif self.quote == "'":
                self.quote = "" if letter == "'" else "'"
                self.kept.append(letter)
            elif letter == "\\":
                self.kept.append(pair)
                self.index, self.start = self.index + 1, False
            elif self.quote:
                self.in_double_quotes(letter, pair)
            else:
                self.bare(letter, pair)
        if self.quote:
            raise ValueError("an open quote")
        return "".join(self.kept)

    def in_double_quotes(self, letter: str, pair: str) -> None:
        if pair == "$(" or letter == "`":
            inner, self.index = _substitution(self.command, self.index - 1)
            self.kept.append(_held(inner, self.mark, '"', self.placed))
            return
        self.quote = "" if letter == '"' else '"'
        self.kept.append(letter)

    def bare(self, letter: str, pair: str) -> None:
        command, index = self.command, self.index
        if pair == "$'":
            text, self.index = _ansi_c(command, index + 1)
            if self.placed:
                text = text.translate(UNMARKED)
            self.kept.append("'" + text.replace("'", "'\\''") + "'")
            self.start = False
        elif letter == "#" and self.start:
            end = command.find("\n", index)
            self.index = len(command) if end < 0 else end
        elif (
            pair == "<<"
            and command[index + 1 : index + 2] != "<" != command[index - 2 : index - 1]
        ):
            word, self.index = _heredoc(command, index + 1, self.bodies)
            self.places.append(len(self.kept) + 1)
            self.kept += (word, "")
            self.start = False
        elif letter == "\n" and self.bodies:
            words, self.index = _heredoc_bodies(
                command, index, self.bodies, self.mark, self.placed
            )
            if self.placed:
                for place, body in zip(self.places, words, strict=True):
                    self.kept[place] = f" '{TEXT_MARK}'{body} "
                words = list[str]()
            self.places.clear()
            self.kept.append("".join(f" {body}" for body in words) + "\n")
            self.bodies.clear()
            self.start = True
        elif self.mark and (
            pair in ("$(", "<(")
            and command[index + 1 : index + 2] != "("
            or letter == "`"
        ):
            inner, self.index = _substitution(command, index - 1)
            self.kept.append(_held(inner, True, placed=self.placed))
            self.start = False
        else:
            self.quote = letter if letter in "'\"" else ""
            self.start = not self.quote and letter in " \t\n;&|()"
            self.kept.append("_" if letter == "#" else letter)


def _substitution(command: str, index: int) -> tuple[str, int]:
    """The command text of the substitution that starts at `index` (`$(`, or a backtick inside double quotes or a heredoc body) and the index after it."""
    if command[index] == "`":
        end = _backtick_end(command, index + 1)
        inner, at = list[str](), index + 1
        while at < end:
            pair = command[at : at + 2]
            escaped = pair in ("\\\\", "\\`", "\\$", '\\"')
            inner.append(pair[escaped])
            at += 1 + escaped
        return "".join(inner), end + 1
    end = _code_end(command, index + 2)
    return command[index + 2 : end], end + 1


def _backtick_end(command: str, at: int) -> int:
    while at < len(command):
        if command[at] == "`":
            return at
        at += 1 + (command[at] == "\\")
    raise ValueError("an open backtick")


def _quoted_end(command: str, at: int, closer: str) -> int:
    """The index of the `closer` (`"` or `}`) that ends the double quote or `${` whose text starts at `at`."""
    depth = 0
    while at < len(command):
        letter, pair = command[at], command[at : at + 2]
        if letter == "\\":
            at += 1
        elif letter == closer and not depth:
            return at
        elif pair in ("$(", "${") or letter == "`":
            at = _nested_end(command, at)
        elif closer == "}" and letter in "'\"":
            at = _plain_quote_end(command, at)
        elif closer == "}" and letter in "{}":
            depth += 1 if letter == "{" else -1
        at += 1
    raise ValueError("an open quote")


def _plain_quote_end(command: str, at: int) -> int:
    if command[at] == '"':
        return _quoted_end(command, at + 1, '"')
    end = command.find("'", at + 1)
    if end < 0:
        raise ValueError("an open quote")
    return end


def _nested_end(command: str, at: int) -> int:
    """The index of the last letter of the `$(`, `${` or backtick that starts at `at`."""
    if command[at] == "`":
        return _backtick_end(command, at + 1)
    if command[at + 1] == "{":
        return _quoted_end(command, at + 2, "}")
    return _code_end(command, at + 2)


def _code_end(command: str, at: int) -> int:
    """The index of the `)` that ends the command substitution whose text starts at `at`, as bash finds it; a bare `case` word raises, since a `case` pattern ends in a `)` that does not end it."""
    depth, word, plain = 0, list[str](), True
    bodies: list[tuple[str, bool, bool]] = []
    while at < len(command):
        letter = command[at]
        if command.startswith("\\\n", at):
            at += 2
            continue
        if letter in " \t\n;&|()<>":
            if plain and "".join(word) == "case":
                raise ValueError("a case pattern inside a command substitution")
            word, plain = list[str](), True
        else:
            plain = plain and letter not in "\\'\"$`"
            word.append(letter)
        if letter == ")" and not depth:
            return at
        depth += (letter == "(") - (letter == ")")
        at = _code_skip(command, at, len(word) == 1, bodies) + 1
    raise ValueError("an open command substitution")


def _code_skip(
    command: str, at: int, word_start: bool, bodies: list[tuple[str, bool, bool]]
) -> int:
    """The index of the last letter of the escape, quote, nested expansion, comment, heredoc operator or heredoc bodies that starts at `at`; `at` itself for any other letter."""
    letter, pair = command[at], command[at : at + 2]
    if letter == "\\":
        return at + 1
    if pair == "$'":
        return _ansi_c(command, at + 2)[1] - 1
    if letter in "'\"":
        return _plain_quote_end(command, at)
    if pair in ("$(", "${") or letter == "`":
        return _nested_end(command, at)
    if letter == "#" and word_start:
        end = command.find("\n", at)
        return len(command) - 1 if end < 0 else end - 1
    if pair == "<<":
        if command[at + 2 : at + 3] == "<":
            return at + 2
        return _heredoc(command, at + 2, bodies)[1] - 1
    if letter == "\n" and bodies:
        for delimiter, strip, expands in bodies:
            at = _heredoc_body(command, at + 1, delimiter, strip, expands)[1] - 1
        bodies.clear()
    return at


ANSI_C = dict(zip("abeEfnrtv\\'\"?", "\a\b\x1b\x1b\f\n\r\t\v\\'\"?", strict=True))
ANSI_C_CODES = {"x": (16, 2), "u": (16, 4), "U": (16, 8)}
OCTAL, HEX = "01234567", "0123456789abcdefABCDEF"


def _ansi_c(command: str, index: int) -> tuple[str, int]:
    """The text of the ANSI-C quote whose text starts at `index`, decoded as bash decodes it, and the index after its closing quote."""
    text: list[str] = []
    while index < len(command):
        letter = command[index]
        index += 1
        if letter == "'":
            return "".join(text), index
        if letter == "\\" and index < len(command):
            letter, index = _ansi_c_escape(command, index)
        text.append(letter)
    raise ValueError("an open ANSI-C quote")


def _ansi_c_escape(command: str, index: int) -> tuple[str, int]:
    """The letter that the escape after a backslash at `index` stands for, and the index after it; bash keeps the backslash of an escape it does not know."""
    letter = command[index]
    if letter in ANSI_C:
        return ANSI_C[letter], index + 1
    if letter == "c" and index + 1 < len(command):
        return chr(ord(command[index + 1]) & 0x1F), index + 2
    base, most = ANSI_C_CODES.get(letter, (8, 3))
    start = index + (letter in ANSI_C_CODES)
    digits = OCTAL if base == 8 else HEX
    end = start
    while end < len(command) and end - start < most and command[end] in digits:
        end += 1
    if end == start:
        return "\\" + letter, index + 1
    return chr(int(command[start:end], base)), end


def _heredoc(
    command: str, index: int, bodies: list[tuple[str, bool, bool]]
) -> tuple[str, int]:
    """The `<<` word that starts the heredoc whose operator ends before `index`, and the index after its delimiter; adds the delimiter, whether `<<-` strips tabs, and whether bash expands the body, to `bodies`."""
    strip = command[index : index + 1] == "-"
    at = index + strip
    while command[at : at + 1] in (" ", "\t"):
        at += 1
    end = at
    while end < len(command) and command[end] not in " \t\n;&|()<>":
        end += 1
    raw = command[at:end]
    delimiter = raw.replace("'", "").replace('"', "").replace("\\", "")
    if not delimiter:
        raise ValueError("a heredoc with no delimiter")
    bodies.append((delimiter, strip, raw == delimiter))
    return command[index - 2 : end], end


def _heredoc_bodies(
    command: str,
    index: int,
    bodies: list[tuple[str, bool, bool]],
    mark: bool,
    placed: bool,
) -> tuple[list[str], int]:
    """The heredoc bodies that start at `index`, each as quoted words with the substitutions bash runs in an expanding body as commands, and the index after the last delimiter line."""
    words: list[str] = []
    for delimiter, strip, expands in bodies:
        body, index = _heredoc_body(command, index, delimiter, strip, expands)
        words.append(_expanded(body, mark, placed) if expands else _single_quoted(body))
    return words, index


def _single_quoted(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def _heredoc_body(
    command: str, index: int, delimiter: str, strip: bool, expands: bool
) -> tuple[str, int]:
    """The body of the heredoc that starts at `index` and the index after its delimiter line; an expanding body joins a line that ends in an odd run of backslashes to the next one, as bash does before it looks for the delimiter."""
    lines: list[str] = []
    while index < len(command):
        end = len(command) if (found := command.find("\n", index)) < 0 else found
        line, index = command[index:end], end + 1
        while (
            expands
            and index < len(command)
            and (len(line) - len(line.rstrip("\\"))) % 2
        ):
            end = len(command) if (found := command.find("\n", index)) < 0 else found
            line, index = line[:-1] + command[index:end], end + 1
        line = line.lstrip("\t") if strip else line
        if line == delimiter:
            break
        lines.append(line)
    return "\n".join(lines), min(index, len(command))


def _expanded(body: str, mark: bool, placed: bool) -> str:
    """An expanding heredoc body as single-quoted text, with each `$(` or backtick substitution as its own command; `\\$`, `` \\` `` and `\\\\` are plain letters."""
    words, text, at = list[str](), list[str](), 0
    while at < len(body):
        letter, pair = body[at], body[at : at + 2]
        if pair in ("\\$", "\\`", "\\\\"):
            text.append(pair[1])
            at += 2
        elif pair == "$(" or letter == "`":
            inner, at = _substitution(body, at)
            words.append(
                _single_quoted("".join(text)) + _held(inner, mark, placed=placed)
            )
            text = list[str]()
        else:
            text.append(letter)
            at += 1
    return "".join(words) + _single_quoted("".join(text))


def command_segments(
    command: str, fold: bool = True, mark: bool = False
) -> list[list[str]]:
    text = literal_dollars(
        bash_view(LOOKUP.sub("gh", command), mark).replace("\\\n", "")
    )
    text = text.replace("`", "$ ; ").replace("$(", "$ ; ( ").replace("<(", "$ ; ( ")
    return shell_segments(text.lower() if fold else text)


def words_of(tokens: list[str]) -> set[str]:
    return set(WORD.findall(" ".join(tokens)))


def holds_code(tokens: list[str]) -> bool:
    words = words_of(tokens)
    return "gh" in words and bool(words & API_WORDS)


def reads_only(arguments: list[str], positionals: list[str]) -> bool:
    """A `gh api` call with no method flag, no field and no `--input` only reads."""
    return positionals[:1] == ["api"] and not any(
        word in ("-x", "--method", "--input", *FIELD_FLAGS)
        or word.startswith(("--method=", "-x", "--field=", "--raw-field=", "--input="))
        for word in arguments
    )


def field_values(arguments: list[str]) -> list[str]:
    values = [value for flag, value in pairwise(arguments) if flag in FIELD_FLAGS]
    for word in arguments:
        if word.startswith(("--field=", "--raw-field=")):
            values.append(word.partition("=")[2])
        elif word.startswith("-f") and not word.startswith("--") and len(word) > 2:
            values.append(word[2:])
    return values


def sent_paths(arguments: list[str]) -> list[str]:
    paths = [value for flag, value in pairwise(arguments) if flag == "--input"]
    paths += [
        word.partition("=")[2] for word in arguments if word.startswith("--input=")
    ]
    return paths + [word.partition("=@")[2] for word in arguments if "=@" in word]


def named_words(arguments: list[str]) -> list[str]:
    """The arguments without the paths of the files they send, whose text the guard reads instead."""
    return [
        "" if flag == "--input" else word.partition("=@")[0]
        for flag, word in pairwise(["", *arguments])
        if not word.startswith("--input=")
    ]


def sent_words(source: tuple[str, str] | None, arguments: list[str]) -> set[str] | None:
    """The words of the local regular files an API call sends, read under the names in the unfolded command; None for stdin, a device, a file that cannot be read, or no lone command to read them for."""
    if not sent_paths(arguments):
        return set()
    if source is None:
        return None
    cwd, command = source
    words: set[str] = set()
    for path in sent_paths(command_segments(command, fold=False)[0]):
        full = path if path.startswith("/") else f"{cwd}/{path}"
        if path in ("", "-") or not os.path.isfile(full):
            return None
        try:
            with open(full) as sent:
                text = sent.read()
            if "\\u" in text:
                text = json.dumps(json.loads(text), ensure_ascii=False)
            words.update(WORD.findall(text.lower()))
        except (OSError, ValueError):
            return None
    return words


def read_source(
    cwd: str, command: str, index: int, segment: list[str]
) -> tuple[str, str] | None:
    """Where the first command reads the files it sends, when it is the tool itself with no wrapper and nothing in the command line runs before it."""
    if (
        index
        or segment[:1] not in (["gh"], ["glab"])
        or any(word.endswith("$") for word in segment)
    ):
        return None
    return cwd, command


def gh_problem(
    arguments: list[str], later: list[str], source: tuple[str, str] | None
) -> str | None:
    positionals, index = list[str](), 0
    while index < len(arguments):
        word = arguments[index]
        if not word.startswith("-"):
            positionals.append(word)
        elif word in VALUE_FLAGS_GH:
            index += 1
        index += 1
    read = reads_only(arguments + later, positionals)
    width = 1 if read else len(positionals) if positionals[:1] == ["api"] else 2
    checked = positionals[:width]
    if any(UNSAFE.search(PLACEHOLDER.sub("", word)) for word in checked):
        return "a `gh` command word that a shell expands cannot be read."
    if positionals[:1] == ["pr"] and "merge" in positionals[1:]:
        return PLAIN_REASON
    if positionals[:1] == ["api"]:
        opaque = any("graphql" in word.lower() for word in positionals[1:]) and (
            any("$" in value for value in field_values(arguments))
            or (sent := sent_words(source, arguments)) is None
            or bool(sent & API_WORDS)
        )
        if opaque or words_of(named_words(arguments)) & API_WORDS:
            return "a `gh api` call that merges, or that sends a file or query the guard cannot read, must go through ship."
    if positionals[:1] == ["alias"] and positionals[1:2] not in (["list"], ["delete"]):
        return "a `gh alias` change can hide a merge."
    return None


def effective_command(segment: list[str], tool: str = "gh") -> tuple[str, list[str]]:
    rest = list(segment)
    while rest and (rest[0] in KEYWORDS or ASSIGNMENT.match(rest[0])):
        rest.pop(0)
    if not rest:
        return "", []
    name = rest[0].rsplit("/", 1)[-1]
    for index, word in enumerate(rest[1:] if name != tool else [], 1):
        base = word.rsplit("/", 1)[-1]
        if base == tool or (
            name in WRAPPERS
            and (base in SHELLS or base.rstrip("0123456789.") in INTERPRETERS)
        ):
            return base, rest[index:]
    return name, rest


def segment_problem(
    segment: list[str], later: list[str], source: tuple[str, str] | None
) -> tuple[str | None, bool]:
    name, rest = effective_command(segment)
    if name == "gh":
        return gh_problem(
            rest[1:], later if rest[-1:] and rest[-1].endswith("$") else [], source
        ), False
    if name.startswith("$") and holds_code(["gh", *rest]):
        return PLAIN_REASON, False
    if name == "alias" and "gh" in words_of(rest[1:]):
        return PLAIN_REASON, False
    if name == "git" and any(GIT_ALIAS.match(w) and holds_code([w]) for w in rest):
        return PLAIN_REASON, False
    code = [word for word in rest[1:] if not word.startswith("-")]
    if name in SHELLS or name.rstrip("0123456789.") in INTERPRETERS:
        return (PLAIN_REASON if holds_code(code) else None), name in SHELLS and not code
    return None, False


def merge_problem(command: str, cwd: str) -> str | None:
    """The reason a command with a `gh` word is refused, or None when it is not a merge and holds nothing the guard cannot read, or is one plain `gh pr merge` that `pr_merge_problem` passes."""
    try:
        segments = command_segments(command)
    except ValueError:
        return f"{PLAIN_REASON} {STEP}"
    plain = len(segments) == 1 and segments[0][:3] == ["gh", "pr", "merge"]
    if plain and not SHELL_MARKS.search(command):
        pull, off = "".join(segments[0][3:4]), segments[0][4:]
        literal = PULL_NUMBER.search(pull) and not {"*", "?", "["} & set(pull)
        if off == ["--disable-auto"] and literal:
            return None
        if REFUSED_FLAGS & set(segments[0]):
            return f"`gh pr merge` with --admin or --auto skips ship. {STEP}"
        return pr_merge_problem(shlex.split(bash_view(command))[3:], cwd)
    reads_stdin = False
    for index, segment in enumerate(segments):
        problem, stdin = segment_problem(
            segment,
            list(chain.from_iterable(segments[index + 1 :])),
            read_source(cwd, command, index, segment),
        )
        if problem:
            return f"{problem} {STEP}"
        reads_stdin = reads_stdin or stdin
    if reads_stdin and any(holds_code(segment) for segment in segments):
        return f"{PLAIN_REASON} {STEP}"
    if holds_code(list(chain.from_iterable(segments))):
        from given_text import given_script

        if given_script(command, "gh", VALUE_FLAGS_GH, words_of, API_WORDS):
            return f"{PLAIN_REASON} {STEP}"
    return None
