"""Kills that reach only the children of one process: a parent PID, not a name, selects them. Loaded only for a command that the kill rule refuses."""

import re

from plain_steps import ITEM, SHOWN, STRICT, WORD, WORD_END, plain_steps

READ_LIMIT = 20_000
SHELL_SET = (
    r"_|BASH\w*|ZSH\w*|COMP_\w*|HIST\w*|EPOCH\w*|TRY_BLOCK_\w*|PPID|E?UID|E?GID|GROUPS"
    r"|SHLVL|LINENO|S?RANDOM|SECONDS|OPTIND|OPTERR|OPTARG|REPLY|reply|MAPFILE|COLUMNS"
    r"|LINES|MAILCHECK|TMOUT|DIRSTACK|PIPESTATUS|ERRNO|status|pipestatus|argv|ARGC"
    r"|SAVEHIST|LISTMAX|KEYTIMEOUT|FUNCNEST|TTYIDLE|SHELL|IFS|ENV|PSVAR|psvar"
    r"|\w*PATH|\w*path|FIGNORE|fignore|WATCH|watch|PS\d|PROMPT\d?|prompt|histchars"
    r"|usergroups|signals|options|userdirs|jobstates|LOGCHECK|BAUD"
)
NAME = rf"(?!(?:{SHELL_SET})\b)[A-Za-z_]\w*"
NUMBER = r"(?:[2-9]|[1-9]\d{1,6})(?!\d)"
PID = rf"(?:\$\$|\$!|\${NAME}|\$\{{{NAME}\}}|{NUMBER})"
PROCESS = rf"(?:{PID}|\"{PID}\"){WORD_END}"
SIGNAL = (
    r"(?:\d{1,2}|(?:SIG)?(?:HUP|INT|QUIT|ABRT|KILL|USR1|USR2|ALRM|TERM|STOP|CONT|TSTP))"
    rf"{WORD_END}"
)
SENT = rf"(?:-|--signal[= ]){SIGNAL}"
PARENT = rf"(?:-P[ \t]*|--parent[= ]){PROCESS}"
QUIET = rf"(?:[ \t]*(?:[12&]?>[ \t]*/dev/null|[12]>&[12]){WORD_END})*"
CHILDREN = rf"pgrep[ \t]+{PARENT}{QUIET}"
IN_KILL = rf"\$\([ \t]*{CHILDREN}[ \t]*\)"
KILL = rf"kill(?:[ \t]+-{SIGNAL})?"
STEP = re.compile(
    r"(?:(?:if|then|do|else|while|until|!)[ \t\n]+)*(?:"
    rf"(?P<kill>(?:sudo[ \t]+)?(?:pkill[ \t]+(?:{SENT}[ \t]+{PARENT}|{PARENT}(?:[ \t]+{SENT})?)"
    rf"|{KILL}(?:[ \t]+(?:{PROCESS}|(?:{IN_KILL}|\"{IN_KILL}\"){WORD_END}))+"
    rf"|{CHILDREN}[ \t]*\|[ \t]*xargs[ \t]+(?:-r[ \t]+)?{KILL}|{CHILDREN}){QUIET})"
    rf"|for[ \t]+(?P<loop>{NAME})[ \t]+in(?:[ \t]+[\w.]+)+"
    rf"|\[[ \t]+-[nzfde][ \t]+{WORD}[ \t]+\]{QUIET}"
    rf"|(?:{SHOWN}|{STRICT}){WORD_END}{QUIET}|bash[ \t]+[\w./][\w./\-]*{WORD_END}{ITEM}*"
    rf"|(?:done|fi|break|true|false|wait(?:[ \t]+{PROCESS})*|sleep[ \t]+[\d.]+"
    rf"|exit(?:[ \t]+(?:\d+|\$\?|\${NAME}))?){WORD_END}{QUIET}"
    rf"|(?P<other>(?:(?!(?:{SHELL_SET})\b)[A-Z][A-Z0-9_]*="
    rf"(?:{WORD})?[ \t]+)*(?:nohup[ \t]+)?(?:timeout[ \t]+\d+[ \t]+)?(?:cd|wc|jq|pytest|echo|cat|tail|head|grep|ls|ps|lsof|rm|mkdir|curl|git|bunx?"
    r"|npm|npx|pnpm|yarn|node|deno|python[\d.]*|uv|make|cargo|go|dart|flutter|docker"
    rf"|(?:\.{{0,2}}/)?[\w.\-]+/[\w./\-]+|\./[\w.\-]+){WORD_END}{ITEM}*)"
    rf"|(?P<name>{NAME})=(?:(?P<pid>\$!|\$\$|{NUMBER})|\$\?|(?:(?!--|\+\+)[\w./:@%+,\-])*){WORD_END}"
    r")",
    re.ASCII,
)
USED = re.compile(rf"\$\{{?({NAME})", re.ASCII)
QUOTES = re.compile(r"['\"\\]")
OTHER_KILL = re.compile(
    r"(?<!s)kill|\bskill\b|pgrep|xargs|fuser|parallel|(?<![\w.])(?:env|(?:[zdk]|da)?sh)\b"
    r"|/bash\b|\bbash[ \t]+-|\b(?:exec|run|npx|bunx|--)[ \t]+\$|bin/(?:(?!bin/)[^\s*?])*[*?]|\balias\.",
    re.IGNORECASE,
)
FINDERS = ("pkill", "killall", "pgrep")
BARE_FLAG = re.compile(r"-(?:\d+|[A-Z]{3,}\d?|[fxilnova]+)")


def stops_only_children(command: str) -> bool:
    """Whether each step has a plain form: a kill of the children of one process or of a PID, a step that cannot change what a later word means, or a known program that no kill tool is given to."""
    if len(command) > READ_LIMIT:
        return False
    text = command if "#" in command else command.replace("\\\n", "")
    steps = plain_steps(text, STEP)
    if steps is None:
        return False
    used = {name for step in steps for name in USED.findall(step["kill"] or "")}
    return not any(
        step["loop"] in used
        or (step["name"] in used and not step["pid"])
        or (not step["kill"] and OTHER_KILL.search(QUOTES.sub("", step[0])))
        for step in steps
    )


def names_a_process(words: list[str], tool: str) -> bool:
    """Whether a `pkill`, `killall` or `pgrep` holds a pattern: a word that is no option and follows none that takes a value. One with a parent PID counts as a kill of children."""
    if tool not in FINDERS:
        return False
    at = next(i for i, word in enumerate(words) if word.rsplit("/", 1)[-1] == tool)
    rest = words[at + 1 :]
    if any(word.startswith(("-P", "--parent")) for word in rest):
        return False
    return any(
        word[:1] != "-" and (before[:1] != "-" or bool(BARE_FLAG.fullmatch(before)))
        for before, word in zip(["", *rest], rest, strict=False)
    )
