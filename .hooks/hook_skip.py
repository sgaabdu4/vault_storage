"""Refuse an agent command that skips a Git hook: `--no-verify` or `commit -n` on a push or commit, a `core.hooksPath` override on one, or a saved `core.hooksPath` change, unless that change names a folder in the checkout whose pre-push runs Hard Eng's."""

import os
import shlex

from command_guard import (
    CONFIG_SECTION_REMOVALS,
    CONFIG_UNSETS,
    GIT_VALUE_OPTIONS,
    UNQUOTE,
    may_skip_hooks,
)
from merge_guard import (
    SHELLS,
    SUBSTITUTION_MARKS,
    _code_end,
    _substitution,
    bash_view,
    command_segments,
    effective_command,
)

HOOKS_PATH = "core.hookspath"
NO_VERIFY = "--no-verify"
LONG_VALUES = {
    "push": frozenset(("--repo", "--receive-pack", "--exec", "--push-option")),
    "commit": frozenset(
        ("--message", "--file", "--reuse-message", "--reedit-message", "--fixup")
        + ("--squash", "--author", "--date", "--template", "--cleanup", "--trailer")
        + ("--pathspec-from-file",)
    ),
}
SHORT_VALUES = {"push": "o", "commit": "mfct"}
SHORT_ATTACHED = {"push": "", "commit": "u"}
SHORT_NO_VERIFY = {"push": "", "commit": "n"}
SKIPPED = {
    "push": "the pre-push hook",
    "commit": "the pre-commit and commit-msg hooks",
}
STEP = (
    "Run the command without it and fix the finding the hook reports; "
    "urgency is not a waiver of a gate."
)
CONFIG_VALUES = frozenset(
    ("-f", "--file", "--blob", "-t", "--type", "--default", "--comment", "--value")
    + ("--url",)
)
CONFIG_ACTIONS = frozenset(
    ("set", "get", "unset", "list", "edit", "rename-section", "remove-section")
)
CONFIG_READS = frozenset(
    ("--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list")
)
CONFIG_STEP = (
    "A hooks path may name only a folder in this checkout whose pre-push runs Hard Eng's; "
    "leave any other core.hooksPath change to Hard Eng's setup and fix the finding the hook "
    "reports. Urgency is not a waiver of a gate."
)
SHELL_MARKS = frozenset("$~'\"`")
COMPOUND_MARKS = frozenset(";&|`()<>#\\\n")
CONFIG_SCOPES = (["--local"], ["--worktree"])
SCRIPT_DEPTH = 25
NO_MARKS = str.maketrans("", "", "".join(SUBSTITUTION_MARKS))
UNREAD_REASON = (
    "a script text in this command cannot be read, and its words can skip a Git hook. "
    f"{STEP}"
)


def _overrides(setting: str) -> bool:
    return setting.partition("=")[0] == HOOKS_PATH


def _subcommand(arguments: list[str]) -> tuple[str, list[str], bool]:
    """The git subcommand, its own words, and whether a global option sets core.hooksPath."""
    index, overridden = 0, False
    while index < len(arguments):
        word = arguments[index]
        if word in GIT_VALUE_OPTIONS and index + 1 < len(arguments):
            overridden = overridden or _overrides(arguments[index + 1])
            index += 2
        elif word.startswith("--config-env="):
            overridden = overridden or _overrides(word.partition("=")[2])
            index += 1
        elif word.startswith("-"):
            index += 1
        else:
            return word, arguments[index + 1 :], overridden
    return "", [], overridden


def _short_group(word: str, subcommand: str) -> tuple[bool, bool]:
    """Whether a group of short flags sets no-verify, and whether its last flag takes the next word as its value."""
    for at, letter in enumerate(word[1:], 2):
        if letter == SHORT_NO_VERIFY[subcommand]:
            return True, False
        if letter in SHORT_VALUES[subcommand]:
            return False, at == len(word)
        if letter in SHORT_ATTACHED[subcommand]:
            return False, False
    return False, False


def _skips(subcommand: str, arguments: list[str]) -> bool:
    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--":
            return False
        if word.startswith("--no-veri") and NO_VERIFY.startswith(word):
            return True
        if word in LONG_VALUES[subcommand]:
            index += 1
        elif word[:1] == "-" and word[1:2] != "-":
            skips, takes_next = _short_group(word, subcommand)
            if skips:
                return True
            index += takes_next
        index += 1
    return False


def _config_words(arguments: list[str]) -> tuple[set[str], list[int]]:
    """The flags of a `git config` call and where its other words sit. As in git, options end at `--` or at the first word that is not one, except after a subcommand such as `set`."""
    flags, positions, index, options = set[str](), list[int](), 0, True
    while index < len(arguments):
        word = arguments[index]
        if options and word == "--":
            options = False
        elif options and word[:1] == "-" and word != "-":
            flags.add(word)
            index += word in CONFIG_VALUES
        else:
            positions.append(index)
            options = len(positions) == 1 and word in CONFIG_ACTIONS
        index += 1
    return flags, positions


def _config_changes_hooks(flags: set[str], positionals: list[str]) -> bool:
    """Whether a `git config` call sets, adds, replaces or removes core.hooksPath, or removes or renames the core section; a read passes."""
    action, key = positionals[:1], positionals[1:2]
    if action == ["set"] or not CONFIG_UNSETS.isdisjoint(action):
        return key == [HOOKS_PATH]
    if not CONFIG_SECTION_REMOVALS.isdisjoint(action):
        return key == ["core"]
    if action in (["get"], ["list"]) or flags & CONFIG_READS:
        return False
    if flags & CONFIG_SECTION_REMOVALS:
        return action == ["core"]
    if flags & CONFIG_UNSETS:
        return action == [HOOKS_PATH]
    return action == [HOOKS_PATH] and len(positionals) > 1


def flattened(command: str) -> str:
    """The command with each command substitution as one `$` word, so the words after it stay with the command it sits in."""
    kept, at = list[str](), 0
    while at < len(command):
        if command.startswith(("$(", "<("), at):
            at = _code_end(command, at + 2) + 1
            kept.append("$")
        elif command[at] == "`":
            at = _substitution(command, at)[1]
            kept.append("$")
        else:
            step = 2 if command[at] == "\\" else 1
            kept.append(command[at : at + step])
            at += step
    return "".join(kept)


def _checkout_top(folder: str) -> str | None:
    """The work tree top Git finds from `folder`: the nearest folder that holds `.git`, a repository folder or a file whose `gitdir:` line names one."""
    while True:
        marker = os.path.join(folder, ".git")
        if os.path.isfile(marker):
            with open(marker, errors="replace") as text:
                line = text.readline().rstrip("\n")
            gitdir = os.path.join(folder, line.removeprefix("gitdir: "))
            found = line.startswith("gitdir: ") and os.path.isfile(
                os.path.join(gitdir, "HEAD")
            )
            return folder if found else None
        if os.path.isdir(marker):
            return folder if os.path.isfile(os.path.join(marker, "HEAD")) else None
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


def _plain_set(command: str) -> tuple[str | None, str] | None:
    """The `-C` folder and the value when the whole command is one `git [-C <dir>] config [--local|--worktree] [set] core.hooksPath <value>`; a `$` may stand only as a whole `-C` folder that names one variable."""
    if not COMPOUND_MARKS.isdisjoint(command):
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    folder = None
    if words[:2] == ["git", "-C"] and len(words) > 2:
        folder, words = words[2], words[:1] + words[3:]
    rest = words[2:]
    rest = rest[1:] if rest[:1] in CONFIG_SCOPES else rest
    rest = rest[1:] if rest[:1] == ["set"] else rest
    if words[:2] != ["git", "config"] or len(rest) != 2:
        return None
    variable = folder is not None and folder[:1] == "$" and folder[1:].isidentifier()
    if rest[0].lower() != HOOKS_PATH or "$" in (folder or "")[variable:]:
        return None
    return (None if variable else folder), rest[1]


def _keeps_hard_eng(folder: str | None, value: str, cwd: str) -> bool:
    """Whether a saved core.hooksPath names a folder in the command's checkout whose pre-push is one Hard Eng's setup chains; a `-C` variable is judged in the command's own folder."""
    if (
        not value
        or not SHELL_MARKS.isdisjoint(value)
        or os.path.isabs(value)
        or ".." in value.split("/")
        or not SHELL_MARKS.isdisjoint(folder or "")
    ):
        return False
    directory = cwd if folder is None else os.path.join(cwd, folder)
    from hook_launchers import is_own, project_hook

    try:
        if not os.path.isdir(directory):
            return False
        top = _checkout_top(os.path.realpath(directory, strict=True))
        hook = os.path.join(top or "", value, "pre-push")
        return (
            top is not None
            and os.access(hook, os.X_OK)
            and is_own(top, project_hook(top, top, hook))
        )
    except (OSError, ValueError):
        return False


def _config_problem(arguments: list[str], text: str, cwd: str | None) -> str | None:
    flags, positions = _config_words(arguments)
    if not _config_changes_hooks(flags, [arguments[at] for at in positions]):
        return None
    if cwd is not None and (plain := _plain_set(text)) and _keeps_hard_eng(*plain, cwd):
        return None
    return (
        "a saved core.hooksPath change moves where Git looks for hooks, "
        f"so it can skip the pre-push hook. {CONFIG_STEP}"
    )


def segment_problem(
    segments: list[list[str]], text: str, cwd: str | None, scripts: list[str]
) -> str | None:
    """The reason one of the commands skips a hook; the code that a shell runs is added to `scripts`."""
    from_environment = any(
        word.startswith("git_config_") and HOOKS_PATH in word
        for segment in segments
        for word in segment
    )
    for segment in segments:
        name, rest = effective_command(segment, "git")
        if name in SHELLS:
            scripts += [code for code in rest[1:] if not code.startswith("-")]
            continue
        if name != "git":
            continue
        subcommand, arguments, overridden = _subcommand(rest[1:])
        if subcommand == "config" and (
            problem := _config_problem(arguments, text, cwd)
        ):
            return problem
        if subcommand not in SKIPPED:
            continue
        if overridden or from_environment:
            return (
                f"a core.hooksPath override on `git {subcommand}` skips every Git hook, "
                f"including {SKIPPED[subcommand]}. {STEP}"
            )
        if _skips(subcommand, arguments):
            return f"`git {subcommand}` with --no-verify skips {SKIPPED[subcommand]}. {STEP}"
    return None


def _text_problem(command: str, cwd: str | None, scripts: list[str]) -> str | None:
    """The reason a command itself skips a Git hook, read as bash splits it, again with its command substitutions as single words, and with each backtick text as a command; the code that its shells run is added to `scripts`."""
    views = list[tuple[str, list[list[str]]]]()
    readings = [lambda: command, lambda: flattened(command)]
    if "`" in command:
        readings.append(lambda: bash_view(command, mark=True).translate(NO_MARKS))
    for view in readings:
        try:
            text = view()
            if all(text != seen for seen, _ in views):
                views.append((text, command_segments(text)))
        except ValueError:
            continue
    return next(
        (
            problem
            for text, segments in views
            if (
                problem := segment_problem(
                    segments, text, cwd if text == command else None, scripts
                )
            )
        ),
        None,
    )


def _reads_inputs(command: str, scripts: list[str]) -> bool:
    """Add the texts that the shells of a command read from a redirect to `scripts`; False when the command cannot be read."""
    if "<<" not in command:
        return True
    from given_text import UNREAD, shell_inputs

    try:
        scripts += shell_inputs(command)
    except UNREAD:
        return False
    return True


def hook_skip_problem(command: str, cwd: str | None) -> str | None:
    """The reason a command, or a script text that one of its shells runs, skips a Git hook, or None. Each text is read one time. With no folder, as for code a shell runs, no saved core.hooksPath change passes."""
    waiting, seen, unread = [(command, cwd)], set[str](), list[str]()
    for _ in range(SCRIPT_DEPTH):
        scripts = list[str]()
        for text, folder in waiting:
            if problem := _text_problem(text, folder, scripts):
                return problem
            if not _reads_inputs(text, scripts):
                unread.append(text)
        waiting = [(text, None) for text in dict.fromkeys(scripts) if text not in seen]
        seen.update(scripts)
    unread += [text for text, _ in waiting]
    for text in unread:
        if may_skip_hooks(text, text.replace("\\\n", "").translate(UNQUOTE).lower()):
            return UNREAD_REASON
    return None
