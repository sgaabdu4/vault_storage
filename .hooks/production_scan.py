"""The production run scan of the command hook: production settings files named in a command or in the package scripts it runs. The guard loads it only for a command that holds one of its hint words."""

import json
import os
from itertools import pairwise

PRODUCTION_MARK = "prod"
PRODUCTION_BYTES = PRODUCTION_MARK.encode()
MANAGERS = frozenset(("npm", "pnpm", "yarn", "bun"))
SHELLS = frozenset(("bash", "sh", "zsh"))
TOKEN_EDGES = str.maketrans("()`;|&<>=,${}", " " * 13)
NAME_EDGES = str.maketrans("()`;|&<>=,${}:@", " " * 15)


def lowered(command: str) -> str:
    """The command as the guard reads it: line joins and quotes removed, in lower case."""
    from command_guard import UNQUOTE

    return command.replace("\\\n", "").translate(UNQUOTE).lower()


def production_tokens(text: str) -> list[str]:
    return text.translate(TOKEN_EDGES).split()


def production_reference(text: str) -> str | None:
    """The first production settings file in lower-case command text, whatever program, shell form, volume or heredoc carries it."""
    if PRODUCTION_MARK not in text:
        return None
    from env_config_names import PRODUCTION_JSON, PRODUCTION_SETTINGS

    return next(
        (
            token
            for token in text.translate(NAME_EDGES).split()
            if token.rpartition("/")[2] in PRODUCTION_SETTINGS
            or token == PRODUCTION_JSON
            or token.endswith(f"/{PRODUCTION_JSON}")
        ),
        None,
    )


def shell_bodies(words: list[str]) -> list[str]:
    """The text that a `bash -c`, `sh -c` or `zsh -c`, or an `eval`, in the words runs."""
    bodies: list[str] = []
    for index, word in enumerate(words):
        tool, rest = word.rpartition("/")[2], words[index + 1 :]
        if tool == "eval" and not index:
            return [" ".join(rest)]
        if tool in SHELLS:
            bodies += [
                body
                for flag, body in pairwise(rest)
                if flag[:1] == "-" and flag[1:2] != "-" and flag.endswith("c")
            ]
    return bodies


def run_names(text: str) -> list[str]:
    """The script names that each run form in shell text may run, also inside a `bash -c` or `eval` body: `npm run X`, `npm start`, `npm test`, `pnpm X`, `pnpm run X`, `yarn X`, `yarn run X` and `bun run X`, with options anywhere before X."""
    from command_guard import shell_segments

    try:
        segments = shell_segments(text)
    except ValueError:
        return []
    names: list[str] = []
    for words in segments:
        names += [name for body in shell_bodies(words) for name in run_names(body)]
        for index, word in enumerate(words):
            if (tool := word.rpartition("/")[2]) in MANAGERS:
                names += _run_names(tool, words[index + 1 :])
    return names


def _run_names(tool: str, rest: list[str]) -> list[str]:
    words = rest[: rest.index("--")] if "--" in rest else rest
    if tool in ("pnpm", "yarn"):
        return _script_words(words)
    plain = [w for w in words if w[:1] != "-"]
    if "run" in plain:
        return _script_words(words[words.index("run") + 1 :])
    return plain[:1] if tool == "npm" and plain[:1] in (["start"], ["test"]) else []


def _script_words(words: list[str]) -> list[str]:
    """Each word that may be the script name: the first word that does not follow an option, and each before it that may be an option's value."""
    names: list[str] = []
    value = False
    rest = iter(words)
    for word in rest:
        if word[:1] == "-":
            value = True
            continue
        if word in ("exec", "dlx"):
            return names
        if word == "workspace":
            next(rest, None)
        elif word != "run":
            names.append(word)
            if not value:
                return names
        value = False
    return names


def run_scripts(command: str, cwd: str, every: bool) -> dict[str, str]:
    """The name and text of each package script, with its `pre` and `post` scripts, that a run form in the command runs, and of each script that those run in turn; unless `every` (the command already runs with production settings), only when a script holds `prod`."""
    try:
        with open(os.path.join(cwd, "package.json"), "rb") as handle:
            data = handle.read()
        if not every and PRODUCTION_BYTES not in data.lower():
            return {}
        scripts = json.loads(data).get("scripts")
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(scripts, dict) or not (
        every
        or any(
            PRODUCTION_MARK in value.lower()
            for value in scripts.values()
            if isinstance(value, str)
        )
    ):
        return {}
    found: dict[str, str] = {}
    todo, seen = [command], set[str]()
    while todo:
        for name in run_names(todo.pop()):
            if name in seen:
                continue
            seen.add(name)
            for key in (f"pre{name}", name, f"post{name}"):
                if isinstance(text := scripts.get(key), str):
                    found[key] = text
                    todo.append(text)
    return found


def production_problem(
    command: str, bare_lower: str, cwd: str, inherited: str | None = None
) -> str | None:
    """Why a command that names production settings, or runs with the `inherited` ones, is refused; None when it is not a production run or passes."""
    direct = production_reference(bare_lower) or inherited
    scripts: dict[str, str] = (
        {}
        if MANAGERS.isdisjoint(production_tokens(bare_lower))
        else run_scripts(command, cwd, direct is not None)
    )
    text = bare_lower
    if scripts:
        text = " ".join([bare_lower, *map(lowered, scripts.values())])
    if (
        reference := direct or (production_reference(text) if scripts else None)
    ) is None:
        return None
    from live_change import production_run_problem

    return production_run_problem(command, text, reference, cwd, scripts)
