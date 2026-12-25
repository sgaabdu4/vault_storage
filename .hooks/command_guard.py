"""The checks of the PreToolUse command hook (Claude Code and Antigravity): refuse a merge that skips ship, a command that skips a Git hook, a PR body that breaks the PR text rules, a kill by name, blanket staging, an inline comment body, and foreground polling (HE-NO-FOREGROUND-POLL)."""

import json
import sys
import time
from collections.abc import Callable
from types import TracebackType

REASON = (
    "HE-NO-FOREGROUND-POLL: this command waits in the foreground with sleep. "
    "Start the long job once with run_in_background: true; "
    "the harness tells you when it exits. Read its output file after that notice."
)
AGY_REASON = (
    "HE-NO-FOREGROUND-POLL: this command waits in the foreground with sleep. "
    "Do not poll with sleep; start the long job directly with a short WaitMsBeforeAsync "
    "(or use the schedule tool for a timer), and wait for the harness exit notice."
)


UNQUOTE = str.maketrans("", "", "'\"\\")
NONWORD = str.maketrans({c: " " for c in "!\"#$%&'()*+,-.:;<=>?@[\\]^`{|}~"})


WATCHED_MARKS = ("$", "`", "{", "<(")
WATCHED_WORDS = frozenset(
    ("merge", "merges", "mergebranch", "mergepullrequest", "enqueuepullrequest")
    + ("enablepullrequestautomerge", "alias")
)
SPLIT = str.maketrans({c: " " for c in "!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~"})
API_WRITES = ("--method", "--input", "--field", "--raw-field")
PR_TOOLS = ("pull_request_create", "pull_request_update")
BREAKS = frozenset(" \t\r;&|()\n")
SHELL_RUNNERS = frozenset(("bash", "sh", "zsh", "dash", "ksh", "eval"))
GIT_VALUE_OPTIONS = frozenset(
    ("-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix")
    + ("--config-env", "--attr-source", "--list-cmds")
)
HOOK_SUBCOMMANDS = frozenset(("push", "commit", "$"))
HIDDEN = frozenset("$'\"\\")
CONFIG_UNSETS = frozenset(("--unset", "--unset-all", "unset"))
CONFIG_SECTION_REMOVALS = frozenset(
    ("--remove-section", "remove-section", "--rename-section", "rename-section")
)
PRODUCTION_HINTS = ("prod", "npm", "yarn", "bun")
OWN_FILE = "/.hooks/command_guard.py"
TIME_LIMIT = 3.5
LONG_COMMAND = 2000
CLOCK = {"runs": False, "set": False}
ELSEWHERE: "list[tuple[dict[str, object], str, str, bool] | None]" = [None]
STARTED: "float | None" = None


class OutOfTimeError(BaseException):
    """The guards read one command for too long. No handler of an error on the way may keep it."""


def limit_time() -> None:
    """Start the clock of the hook process, once: the host stops a hook after 5 seconds, and the command then runs unread."""
    if CLOCK["set"] or not CLOCK["runs"]:
        return
    CLOCK["set"] = True
    import signal

    if hasattr(signal, "setitimer"):

        def stop(_signal: int, _frame: object) -> None:
            if CLOCK["runs"]:
                raise OutOfTimeError

        signal.signal(signal.SIGALRM, stop)
        signal.setitimer(signal.ITIMER_REAL, TIME_LIMIT)


def stop_clock() -> None:
    """Stop the clock before an answer is written, so it cannot end the answer."""
    CLOCK["runs"] = False
    if CLOCK["set"]:
        import signal

        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)


def _after_flags(words: list[str], start: int, wanted: Callable[[str], bool]) -> int:
    """The index after the first wanted word from `start`, with only flags and one value after each flag before it; 0 when another word comes first."""
    value_allowed = False
    for index in range(start, len(words)):
        if wanted(words[index]):
            return index + 1
        if words[index].startswith("-"):
            value_allowed = True
        elif value_allowed:
            value_allowed = False
        else:
            return 0
    return 0


def _word_edge(letter: str) -> bool:
    return not (letter.isalnum() or letter == "_")


def _ends_in(word: str, tool: str) -> bool:
    return word.endswith(tool) and _word_edge(word[-len(tool) - 1 : -len(tool)])


def _starts_a_write(verbs: tuple[str, ...]) -> Callable[[str], bool]:
    return lambda word: any(
        word.startswith(name) and _word_edge(word[len(name) : len(name) + 1])
        for name in verbs
    )


def pr_write_words(bare: str) -> bool:
    """Whether the command has a word ending in `gh`, then `pr`, then a word starting with `create` or `edit`, or a word ending in `glab`, then `mr`, then `create`, `new` or `update`, with only flags between."""
    words = bare.split()
    for index, word in enumerate(words):
        if not word.endswith(("gh", "glab")):
            continue
        for tool, noun, verbs in (
            ("gh", "pr", ("create", "edit")),
            ("glab", "mr", ("create", "new", "update")),
        ):
            if _ends_in(word, tool):
                after = _after_flags(words, index + 1, noun.__eq__)
                if after and _after_flags(words, after, _starts_a_write(verbs)):
                    return True
    return False


def writes_api(words: list[str]) -> bool:
    """Whether a `gh api` call has a method flag, a field or `--input`: anything but a plain read."""
    return "api" in words and any(
        word.startswith(API_WRITES)
        or (word.startswith(("-f", "-x")) and not word.startswith("--"))
        for word in words
    )


def watched_gh(command: str) -> bool:
    """Whether the command, with its quotes removed, has a word that is `gh` or a path to it, in any letter case, and a word, mark or api write the merge guard must read; or an ANSI-C quote, which can spell any word."""
    bare = command.replace("\\\n", "").translate(UNQUOTE).lower()
    return "$'" in command or (
        "gh" in bare
        and (
            any(mark in bare for mark in WATCHED_MARKS)
            or not WATCHED_WORDS.isdisjoint(bare.translate(SPLIT).split())
            or writes_api(bare.split())
        )
        and any(
            word.rsplit("/", 1)[-1] == "gh" for word in bare.translate(NONWORD).split()
        )
    )


def deny(reason: str, agy: bool = False) -> dict[str, object]:
    if agy:
        return {"decision": "deny", "reason": reason}
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def _parse_command(payload: dict[str, object]) -> "tuple[str, bool, bool, str] | None":
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        args = tool_call.get("args")
        if (
            tool_call.get("name") != "run_command"
            or not isinstance(args, dict)
            or not isinstance(command := args.get("CommandLine"), str)
        ):
            return None
        skip_poll = bool(payload.get("parentConversationId")) or (
            args.get("IsDaemon") is True
        )
        agy, cwd = True, str(payload.get("cwd") or args.get("Cwd") or ".")
    else:
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if payload.get("tool_name") != "Bash" or not isinstance(command, str):
            return None
        skip_poll = bool(payload.get("agent_id")) or (
            isinstance(tool_input, dict) and tool_input.get("run_in_background") is True
        )
        agy, cwd = False, str(payload.get("cwd") or ".")
    if len(command) > LONG_COMMAND:
        limit_time()
    if command[:3] == "cd ":
        ELSEWHERE[0] = (payload, command, cwd, agy)
    return command, agy, skip_poll, cwd


def pr_text_refusal(payload: dict[object, object]) -> "dict[str, object] | None":
    """A host tool call that opens or updates a PR with a body that breaks the PR text rules."""
    tool, tool_input = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(tool_input, dict):
        return None
    from pathlib import Path

    from pr_create_check import pr_tool_problem

    cwd = payload.get("cwd")
    root = Path(__file__).resolve().parents[1]
    problem = pr_tool_problem(
        tool, tool_input, root, cwd if isinstance(cwd, str) else None
    )
    return deny(f"PR text refused: {problem}") if problem else None


def pr_write_refusal(
    command: str, bare: str, cwd: str, agy: bool, root: "str | None"
) -> "dict[str, object] | None":
    """A Bash call that opens a PR or sets its body, in another form or with a body that breaks the PR text rules. An ANSI-C quote can spell any word, so a command with one is always read."""
    if "$'" not in command and (
        not (
            ("gh" in bare and ("create" in bare or "edit" in bare))
            or (
                "glab" in bare
                and ("create" in bare or "update" in bare or "new" in bare)
            )
        )
        or not pr_write_words(bare)
    ):
        return None
    limit_time()
    from pathlib import Path

    from pr_create_check import pr_write_problem

    if root is None:
        root = sibling_context(cwd)
    session = Path(__file__).resolve().parents[1]
    project = Path(root) if root is not None else session
    try:
        problem = pr_write_problem(command, cwd, project, session=session)
    except (OSError, TypeError, ValueError) as error:
        if root is None:
            raise
        problem = str(error) or type(error).__name__
    return deny(f"PR text refused: {problem}", agy) if problem else None


def sibling_context(cwd: str) -> "str | None":
    if cwd + OWN_FILE == __file__:
        return None
    import os

    session = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    root = os.path.realpath(cwd)
    while not os.path.lexists(os.path.join(root, ".git")):
        parent = os.path.dirname(root)
        if parent == root:
            return None
        root = parent
    if root == session:
        return None
    from worktree_guard import registered_sibling

    return root if registered_sibling(root, session) else None


def hides(word: str) -> bool:
    return not HIDDEN.isdisjoint(word)


class _ShellWords:
    """One pass over a command that keeps each simple command's words as bash reads them; `quoted` says whether the word in progress holds a quote, and `target` that the next word is a redirect's file."""

    def __init__(self, text: str) -> None:
        self.text, self.at = text, 0
        self.segments: list[list[str]] = []
        self.current: list[str] = []
        self.word: list[str] | None = None
        self.quoted = self.target = self.ansi_next = False

    def read(self) -> list[list[str]]:
        text = self.text
        while self.at < len(text):
            letter = text[self.at]
            self.at += 1
            if letter == "\\":
                self.add(text[self.at : self.at + 1])
                self.at += 1
                self.ansi_next = False
            elif letter in "'\"":
                self.quote(letter)
            elif letter in "<>" or text[self.at - 1 : self.at + 1] == "&>":
                self.redirect()
                self.ansi_next = False
            elif letter in BREAKS:
                self.end_word()
                if letter not in " \t\r":
                    self.end_segment()
                self.ansi_next = False
            elif letter == "#" and self.word is None:
                end = text.find("\n", self.at)
                self.at = len(text) if end < 0 else end
                self.ansi_next = False
            else:
                self.add(letter)
                self.ansi_next = letter == "$"
        self.end_word()
        self.end_segment()
        return self.segments

    def add(self, letters: str) -> None:
        if self.word is None:
            self.word = []
        self.word.append(letters)

    def quote(self, mark: str) -> None:
        ansi, self.ansi_next = mark == "'" and self.ansi_next, False
        self.add("")
        self.quoted = True
        while self.at < len(self.text):
            letter = self.text[self.at]
            self.at += 1
            if letter == mark:
                return
            if (
                mark == '"'
                and letter == "\\"
                and self.at < len(self.text)
                and self.text[self.at] in '$`"\\\n'
            ) or (ansi and letter == "\\" and self.at < len(self.text)):
                letter = self.text[self.at]
                self.at += 1
            self.add(letter)
        raise ValueError("an open quote")

    def redirect(self) -> None:
        start = self.at - 1
        if self.word is not None and not self.quoted and "".join(self.word).isdigit():
            self.word = None
        self.end_word()
        while self.at < len(self.text) and self.text[self.at] in "<>&":
            self.at += 1
        self.target = self.text[start : self.at] != "<<<"

    def end_word(self) -> None:
        if self.word is None:
            return
        if self.target:
            self.target = False
        else:
            self.current.append("".join(self.word))
        self.word, self.quoted = None, False

    def end_segment(self) -> None:
        if self.current:
            self.segments.append(self.current)
        self.current, self.target = list[str](), False


def shell_segments(text: str) -> list[list[str]]:
    """The words of each simple command as bash splits them: quotes and escapes removed, a redirect dropped with its file and with a file number written against it, a here-string kept as a word; raises ValueError on an open quote."""
    return _ShellWords(text).read()


def git_subcommands(words: list[str]) -> set[str]:
    """The first word after each `git` word and its global options; `$` when a shell expansion hides it."""
    found = set[str]()
    for index, word in enumerate(words):
        if word != "git" and not word.endswith("/git"):
            continue
        at = index + 1
        while at < len(words) and words[at][:1] == "-" and not hides(words[at]):
            at = min(at + (2 if words[at] in GIT_VALUE_OPTIONS else 1), len(words))
            if hides(words[at - 1]):
                at -= 1
                break
        if at < len(words):
            found.add("$" if hides(words[at]) else words[at])
    return found


def may_skip_hooks(command: str, bare: str, words_only: bool = False) -> bool:
    """Whether a command may push, commit or change core.hooksPath with a Git hook skipped, so the hook skip guard must read it, as it must each command with a substitution, which can hide its `git` in a quote or behind a backtick; with `words_only`, whether it holds a word that says so."""
    if "git" not in bare:
        return False
    hooks_path, section = "hookspath" in bare, "section" in bare
    no_verify, quoted = "no-veri" in bare, "$'" in command
    short_n = "commit" in bare and any(
        w[:1] == "-" and w[1:2] != "-" and "n" in w for w in bare.split()
    )
    if not (hooks_path or section or no_verify or quoted or short_n):
        return False
    if words_only or "`" in command or "$(" in command:
        return True
    limit_time()
    try:
        segments = shell_segments(command.replace("\\\n", "").lower())
    except ValueError:
        return True
    if any(
        word.rsplit("/", 1)[-1] in SHELL_RUNNERS for words in segments for word in words
    ):
        return True
    subcommands = set[str]().union(*map(git_subcommands, segments))
    if subcommands & HOOK_SUBCOMMANDS and (
        hooks_path or no_verify or quoted or short_n
    ):
        return True
    return (hooks_path or section) and (
        "$" in subcommands
        or any(
            "config" in git_subcommands(words) and config_changes(words)
            for words in segments
        )
    )


def may_do_harm(command: str) -> bool:
    """Whether a command holds a word without which no guard would refuse it as a landing, a skipped hook or a kill by name; read with no parse, for a hook whose guards failed."""
    bare = command.replace("\\\n", "").translate(UNQUOTE).lower()
    return (
        "glab" in bare
        or "merge_request" in bare
        or "pkill" in bare
        or "killall" in bare
        or ("pgrep" in bare and "kill" in bare.replace("pgrep", ""))
        or watched_gh(command)
        or may_skip_hooks(command, bare, words_only=True)
    )


def config_changes(words: list[str]) -> bool:
    """Whether a `git config` segment may write or remove core.hooksPath: a word after the key, an unset of the key, or a removal of the core section; a read ends with the key."""
    keys = [index for index, word in enumerate(words) if word.endswith("hookspath")]
    return (
        any(index + 1 < len(words) for index in keys)
        or (bool(keys) and not CONFIG_UNSETS.isdisjoint(words))
        or ("core" in words and not CONFIG_SECTION_REMOVALS.isdisjoint(words))
    )


def gate_skip_refusal(
    command: str, bare_lower: str, cwd: str, agy: bool
) -> "dict[str, object] | None":
    """A push or commit that skips a Git hook, or a merge that skips ship."""
    if may_skip_hooks(command, bare_lower):
        from hook_skip import hook_skip_problem

        if problem := hook_skip_problem(command, cwd):
            return deny(f"Hook skip refused: {problem}", agy)
    if ("gh" in bare_lower or "$'" in command) and watched_gh(command):
        limit_time()
        from merge_guard import merge_problem

        if problem := merge_problem(command, cwd):
            return deny(f"Merge refused: {problem}", agy)
    if "glab" in bare_lower or ("push" in bare_lower and "merge_request" in bare_lower):
        limit_time()
        from pathlib import Path

        from forge import detect_forge, repo_root_for
        from gitlab_merge import glab_merge_problem, watched_glab

        if (
            detect_forge(repo_root_for(Path(cwd))) == "gitlab"
            and watched_glab(command)
            and (problem := glab_merge_problem(command, cwd))
        ):
            return deny(f"Merge refused: {problem}", agy)
    return None


KILL_WHY = "killing by name can stop other agents' processes: stop only the PID or session you got when you started the process, never a PID that pgrep or ps found by name."
STAGE_WHY = "stage named paths: `git add <paths>`."
KILL_STEP = f"Kill refused: {KILL_WHY}"
CHILD_STEP = (
    "Kill refused, and no part of this command ran: the guard cannot tell that this "
    "kill reaches only processes that you started. Send the kill as a command of its own, with "
    "the PID that you got when you started the process, as a number above 1: `kill <PID>`, "
    "or `pkill -P <PID>` for only its children, with at most one signal option, no other "
    "argument and output only to `/dev/null`. To get the PID, end the start with "
    "`& echo $!`. Beside other steps, the guard passes `pkill -P` only when each step is "
    "plain; there the PID may also be `$$`, `$!` or one variable set only with `NAME=$!`, "
    "never `$1` or `$PPID`. A PID that you found by a search is no proof. If you noted no "
    "PID, or did not start the process, leave it running and tell the user."
)
STAGE_STEP = f"Staging refused: {STAGE_WHY}"
COMMENT_STEP = "Comment refused: write the comment from a file: `--input <file>` or `-F body=@<file>`."
LEADS = frozenset(
    ("sudo", "env", "xargs", "nohup", "exec", "command", "time", "!", "{", "(")
    + ("if", "then", "else", "elif", "do", "while", "until")
)
KILLERS = frozenset(("pkill", "killall"))
BLANKET_ADDS = ("-A", "--all", ".", "./")
VALUE_FLAGS = frozenset(("-m", "-F", "-c", "-C", "-t", "--message", "--file"))
FIELD_FLAGS = frozenset(("-f", "-F", "--field", "--raw-field"))


def lead_word(words: list[str]) -> str:
    """The program a simple command runs, past `sudo`, `xargs`, shell control words and other leads, their flags and variable settings; none for a `command -v` lookup."""
    for at, word in enumerate(words):
        if word == "command" and words[at + 1 : at + 2] in (["-v"], ["-V"]):
            return ""
        if word not in LEADS and word[:1] != "-" and "=" not in word:
            return word.rsplit("/", 1)[-1]
    return ""


def blanket(words: list[str]) -> bool:
    """Whether a `git add` stages everything, with `.` or with `-A` or `-u` and no path, or a `git commit` stages every tracked change with `-a` or `--all`."""
    if "add" in words:
        tail = words[words.index("add") + 1 :]
        paths = [w for w in tail if w[:1] != "-"]
        flags = [w for w in tail if w in BLANKET_ADDS or w == "--update"]
        return any(w in (".", "./") for w in paths) or (
            not paths and bool(flags or [w for w in tail if short_flag(w, "Au")])
        )
    if "commit" not in words:
        return False
    tail = words[words.index("commit") + 1 :]
    return any(
        (w == "--all" or short_flag(w, "a"))
        and (at == 0 or tail[at - 1] not in VALUE_FLAGS)
        for at, w in enumerate(tail)
    )


def short_flag(word: str, letters: str) -> bool:
    """Whether a cluster of short flags holds one of `letters` before a flag whose value is attached."""
    if word[:1] != "-" or word[1:2] == "-":
        return False
    for letter in word[1:]:
        if letter in letters:
            return True
        if letter in "mFCct":
            return False
    return False


def flag_values(words: list[str]) -> list[str]:
    """The words with each field or body value that is attached to its flag split off."""
    split: list[str] = []
    for word in words:
        head, sep, tail = word.partition("=")
        if sep and head in ("--field", "--raw-field", "--body"):
            split += [head, tail]
        elif word[:2] in ("-f", "-F", "-b") and len(word) > 2:
            split += [word[:2], word[2:].removeprefix("=")]
        else:
            split.append(word)
    return split


def inline_body(words: list[str]) -> bool:
    """Whether a `gh` comment write sets its body in shell text, not from a file; the subcommand words right after `gh`, past a repository flag, choose the form."""
    at = next((i for i, w in enumerate(words) if w.rsplit("/", 1)[-1] == "gh"), 0)
    rest = words[at + 1 :]
    if rest[1:2] in (["-R"], ["--repo"]):
        del rest[1:3]
    elif rest[1:2] and rest[1].startswith("--repo="):
        del rest[1]
    sub, words = rest[:2], flag_values(rest)
    if sub[:1] == ["api"]:
        from itertools import pairwise

        return "comments" in "/".join(words).split("/") and any(
            flag in FIELD_FLAGS
            and value.startswith("body=")
            and not (flag in ("-F", "--field") and value.startswith("body=@"))
            for flag, value in pairwise(words)
        )
    return "comment" in sub and any(w in ("--body", "-b") for w in words)


def fed_kill(segments: list[list[str]]) -> bool:
    """Whether `kill` takes its PIDs from `pgrep`: a substitution, which the shell reader puts right after the `kill`, or a pipe into `xargs kill`."""
    from itertools import pairwise

    return any(
        lead_word(first) == "pgrep"
        and lead_word(second) == "kill"
        and second[0] == "xargs"
        or lead_word(first) == "kill"
        and "$" in first
        and lead_word(second) == "pgrep"
        for first, second in pairwise(segments)
    )


def named_kill(segments: list[list[str]]) -> bool:
    return bool({lead_word(w) for w in segments} & KILLERS) or fed_kill(segments)


def kill_refusal(command: str, segments: list[list[str]]) -> "str | None":
    """The refusal of a command that the kill rule stops, or None when it reaches only the children of one process. A fault in this reading keeps the refusal."""
    try:
        from child_kills import names_a_process, stops_only_children

        if stops_only_children(command):
            return None
        named = any(names_a_process(words, lead_word(words)) for words in segments)
    except (ImportError, LookupError, RuntimeError, ValueError):
        return CHILD_STEP
    return KILL_STEP if named else CHILD_STEP


def shared_refusal(
    command: str, agy: bool, kills: bool, stages: bool, comments: bool
) -> "dict[str, object] | None":
    """A kill by name, blanket staging or a comment body built in shell text, which reach other agents' work or carry PR text into the shell; the caller names which ones the command may hold."""
    try:
        if any(mark in command for mark in ("<<", "$(", "`", "$'")):
            from merge_guard import command_segments

            segments = command_segments(command, fold=False)
        else:
            segments = shell_segments(command.replace("\\\n", ""))
    except ValueError:
        return None
    if kills and named_kill(segments) and (step := kill_refusal(command, segments)):
        return deny(step, agy)
    if stages and any(lead_word(w) == "git" and blanket(w) for w in segments):
        return deny(STAGE_STEP, agy)
    if comments and any(lead_word(w) == "gh" and inline_body(w) for w in segments):
        return deny(COMMENT_STEP, agy)
    return None


QUESTION_TOOL = "AskUserQuestion"
SUBAGENT_QUESTION = "Question refused: a subagent does not ask the person; decide the reversible choice and report it to your coordinator."


def question_refusal(payload: dict[object, object]) -> "dict[str, object] | None":
    """A question card from a subagent, or one whose question or options offer a skip that the person did not name first."""
    if payload.get("agent_id"):
        return deny(SUBAGENT_QUESTION)
    tool_input = payload.get("tool_input")
    asked = tool_input.get("questions") if isinstance(tool_input, dict) else None
    parts: list[object] = []
    for item in asked if isinstance(asked, list) else []:
        if isinstance(item, dict):
            options = item.get("options")
            parts += [item.get("question"), item.get("header")]
            parts += [
                option.get(key)
                for option in (options if isinstance(options, list) else [])
                if isinstance(option, dict)
                for key in ("label", "description")
            ]
    lowered = "\n\n".join(part for part in parts if isinstance(part, str)).lower()
    from turn_text import SKIP_WORDS

    if not any(word in lowered for word in SKIP_WORDS):
        return None
    from functools import partial

    from gate_config import JsonObject
    from person_words import person_in, transcript
    from turn_rules import skip_problem

    path = payload.get("transcript_path")
    named: JsonObject = {"transcript_path": path if isinstance(path, str) else ""}
    person = partial(person_in, partial(transcript, named))
    found = skip_problem(lowered, person, "The question card")
    return deny(f"Question refused: {found}") if found else None


def production_refusal(
    command: str, bare_lower: str, cwd: str, agy: bool
) -> "dict[str, object] | None":
    from production_scan import production_problem

    try:
        problem = production_problem(command, bare_lower, cwd)
    except ValueError as error:
        from worktree_guard import GuardedGitError

        if isinstance(error, UnicodeDecodeError):
            problem = "Git named a file or a text that is not UTF-8, so the plans were not read; rename that file, then run the command again"
        elif isinstance(error, GuardedGitError):
            problem = str(error)
        else:
            raise
    return deny(f"Production data change refused: {problem}", agy) if problem else None


def decision(payload: object, root: "str | None" = None) -> "dict[str, object] | None":
    if not isinstance(payload, dict):
        return None
    tool = payload.get("tool_name")
    if tool == QUESTION_TOOL:
        return question_refusal(payload)
    if tool != "Bash" and isinstance(tool, str) and tool.endswith(PR_TOOLS):
        return pr_text_refusal(payload)
    if (parsed := _parse_command(payload)) is None:
        return None
    command, agy, skip_poll, cwd = parsed
    bare_lower = command.replace("\\\n", "").translate(UNQUOTE).lower()
    if refusal := pr_write_refusal(command, bare_lower, cwd, agy, root):
        return refusal
    if refusal := gate_skip_refusal(command, bare_lower, cwd, agy):
        return refusal
    kills = "pkill" in bare_lower or "killall" in bare_lower or "pgrep" in bare_lower
    stages = "git" in bare_lower and ("add" in bare_lower or "commit" in bare_lower)
    comments = (
        "gh" in bare_lower
        and "comment" in bare_lower
        and ("body" in bare_lower or " -b" in bare_lower)
    )
    if (kills or stages or comments) and (
        refusal := shared_refusal(command, agy, kills, stages, comments)
    ):
        return refusal
    prod, npm, yarn, bun = PRODUCTION_HINTS
    if (
        prod in bare_lower
        or npm in bare_lower
        or yarn in bare_lower
        or bun in bare_lower
    ) and (refusal := production_refusal(command, bare_lower, cwd, agy)):
        return refusal
    if skip_poll or ("sleep" not in command and "select(" not in command):
        return None
    from wait_text import polls

    return deny(AGY_REASON if agy else REASON, agy) if polls(command) else None


def judge_elsewhere(
    payload: dict[str, object], command: str, cwd: str, agy: bool
) -> "dict[str, object] | None":
    """The decision about the rest of a command that starts with a `cd`; an error on the way refuses it."""
    from worktree_guard import judge

    previous = sys.excepthook

    def refuse(
        kind: type[BaseException], error: BaseException, trace: "TracebackType | None"
    ) -> None:
        if isinstance(error, OutOfTimeError):
            previous(kind, error, trace)
            return
        stop_clock()
        said = f"Worktree guard failed: {type(error).__name__}: {error}"
        print(json.dumps(deny(said, agy)))

    sys.excepthook = refuse
    output = judge(payload, command, cwd, decision)
    sys.excepthook = previous
    return output


def respond(decide: "Callable[[object], dict[str, object] | None]") -> int:
    global STARTED
    STARTED = time.monotonic()
    payload = json.load(sys.stdin)
    CLOCK["runs"] = True
    output = decide(payload)
    if output is None and (elsewhere := ELSEWHERE[0]) is not None:
        output = judge_elsewhere(*elsewhere)
    stop_clock()
    if output is not None:
        print(json.dumps(output))
    return 0
