"""HE-TEST-RUNS: reads calls of package tools and task files, as text."""

import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase

from suite_select import ROOT
from suite_settings import folder_of, join, word_set

SETUP_WORDS = word_set(
    "install add i ci remove uninstall update upgrade outdated list show info view use sync tool pip cache config audit why link publish pack"
)


@dataclass
class Call:
    """A call of a package tool: its script or its other command, the folder and the workspace filters."""

    words: list[str]
    script: str | None = None
    folder: str = ""
    every: list[str] | None = None
    named: bool = False


FOLDER_FLAGS = frozenset({"-C", "--cwd", "--dir", "--prefix"})
FILTER_FLAGS = frozenset({"--filter", "-F", "-w", "--workspace", "--include", "--from"})
EVERY_FLAGS = frozenset({"-r", "--recursive", "--workspaces", "-ws"})
VALUE_FLAGS = word_set(
    "--workspace-concurrency --loglevel --reporter --userconfig --cache --registry --exclude --jobs -j --network-concurrency --store-dir --env-file"
)
NO_SCRIPT = SETUP_WORDS | {"create", "init", "pm", "login", "set", "dlx"}


def package_call(head: str, words: list[str]) -> Call:
    call = Call([])
    if head == "yarn" and words[:1] == ["workspace"] and len(words) > 2:
        call.every = [words[1]]
        words = words[2:]
    elif head == "yarn" and words[:1] == ["workspaces"]:
        call.every = []
        words = words[2 if words[1:2] == ["foreach"] else 1 :]
    while words and (words[0].startswith("-") or not call.words):
        if call.words and call.words != ["exec"] and head != "npm":
            break
        word, *words = words
        if word == "--":
            break
        if word.startswith("-"):
            words = with_option(call, head, word, words)
        elif word in {"run", "run-script"} and call.script is None:
            call.script, call.named = "", True
        else:
            call.words.append(word)
    call.words += words[1:] if words[:1] == ["--"] else words
    return with_script(head, call)


def with_option(call: Call, head: str, word: str, words: list[str]) -> list[str]:
    """Note the folder or the filter of an option; the result is the words after its value."""
    name, given, value = word.partition("=")
    if word == "-w" and head == "pnpm":
        call.folder = ROOT
    elif name in EVERY_FLAGS:
        call.every = call.every or []
    elif name in FOLDER_FLAGS | FILTER_FLAGS | VALUE_FLAGS:
        if not given and words:
            value, *words = words
        if name in FOLDER_FLAGS:
            call.folder = value
        elif name in FILTER_FLAGS:
            call.every = [*(call.every or []), value]
    return words


def with_script(head: str, call: Call) -> Call:
    if not call.words:
        return call
    first = call.words[0]
    if call.script == "":
        call.script = first
    elif first in {"exec", "dlx"} or (first == "x" and head in {"npm", "bun"}):
        call.words = [word for word in call.words[1:] if word != "--"]
    elif first in {"test", "t", "tst"} and (head != "bun" or call.every is not None):
        call.script = "test"
    elif first == "start" or (head != "npm" and first != "test"):
        call.script = first
    elif not (head == "bun" and first == "test"):
        call.words = []
    return call


MAKE_VALUE = re.compile(r"(?m)^(?:export[ \t]+)?(\w+)[ \t]*[:?+]*=[ \t]*(.*)$")
MAKE_CALL = re.compile(r"\$[({](\w+)[)}]")
INCLUDED = re.compile(r"(?m)^(-?include|import\??)[ \t]+(.+?)[ \t]*$")
WILDCARD = re.compile(r"\$\(wildcard\s+([^)]*)\)")


def task_text(texts: Mapping[str, str], name: str, above: tuple[str, ...] = ()) -> str:
    """A task file with the task files that it includes; the line of an unknown one stays."""

    def inner(found: re.Match[str]) -> str:
        words = WILDCARD.sub(r"\1", found[2]).replace("'", "").replace('"', "").split()
        paths = [join(folder_of(name), word) for word in words]
        known = [
            one
            for path in paths
            for one in sorted(fnmatch.filter(texts, path))
            if one not in (*above, name)
        ]
        lost = "$" in found[2] and found[1] == "include"
        parts = [task_text(texts, one, (*above, name)) for one in known]
        return found[0] if lost else "\n".join(parts)

    return INCLUDED.sub(inner, texts[name])


def make_values(text: str, given: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
    """Each value that a makefile, or the call of make, may give to a variable."""
    found: dict[str, tuple[str, ...]] = {"MAKE": ("make",)}
    for name, value in MAKE_VALUE.findall(text):
        found[name] = tuple(dict.fromkeys((*found.get(name, ()), value)))
    return found | {name: (value,) for name, value in given.items()}


def with_make_values(text: str, values: Mapping[str, tuple[str, ...]]) -> str:
    """A text with each make variable that has one value filled in; one with more is left for the shell reader."""

    def value(found: re.Match[str]) -> str:
        known = values.get(found[1], ("",))
        return known[0] if len(known) == 1 else f"${{{found[1]}}}"

    for _ in range(5):
        text = MAKE_CALL.sub(value, text)
    return text


def make_recipe(
    text: str, targets: list[str], values: Mapping[str, tuple[str, ...]] | None
) -> str | None:
    """The commands of the targets and of each target that they need; None when the text does not hold one. A justfile has no values."""
    from e2e_workflow_scope import MAKE_TARGET_HEADER, _extract_make_recipes

    needs: dict[str, list[str]] = {}
    for line in text.splitlines():
        found = MAKE_TARGET_HEADER.match(line)
        if found and not found[1].startswith((" ", ".")):
            names = found[1].split() if values is not None else found[1].split()[:1]
            after = with_make_values(found[2].partition(";")[0], values or {})
            for name in names:
                needs.setdefault(name.lstrip("@"), []).extend(after.split())
    queue = [*targets] or [*needs][:1]
    wanted: set[str] = set()
    parts: list[str] = []
    while queue:
        name = queue.pop()
        rules = [one for one in needs if fnmatchcase(name, one.replace("%", "*"))]
        if not rules and (name in targets or INCLUDED.search(text)):
            return None
        if not rules or name in wanted:
            continue
        wanted.add(name)
        rule = name if name in rules else rules[0]
        queue += needs[rule]
        head, _, end = rule.partition("%")
        stem = name[len(head) : len(name) - len(end)]
        recipe = _extract_make_recipes(text, {rule}, is_make=values is not None)
        parts.append(recipe.replace("$*", stem).replace("$@", name))
    recipe = "\n".join(reversed(parts))
    if values is None:
        return recipe
    return with_make_values(recipe, values).replace("$$", "$")


def turbo_needs(
    settings: object, name: str, folders: list[str], every: list[str]
) -> list[tuple[str, str]]:
    """Each folder and script that a turbo task starts, with the tasks that it depends on."""
    tasks = (
        settings.get("tasks", settings.get("pipeline"))
        if isinstance(settings, dict)
        else None
    )
    found: dict[tuple[str, str], None] = {}
    queue = [(name, tuple(folders))]
    seen = set(queue)
    while queue:
        name, below = queue.pop()
        found |= dict.fromkeys((folder, name) for folder in below)
        task = tasks.get(name) if isinstance(tasks, dict) else None
        needs = task.get("dependsOn") if isinstance(task, dict) else None
        for need in needs if isinstance(needs, list) else []:
            text = str(need)
            wide = text.startswith("^") or "#" in text
            after = (
                text.lstrip("^").rpartition("#")[2],
                tuple(every) if wide else below,
            )
            if after not in seen and not text.startswith("$"):
                seen.add(after)
                queue.append(after)
    return [*found]


JUST_HEADER = re.compile(
    r"(?m)^@?([\w-]+)((?:\s+[+*$]*\w+(?:=(?:\"[^\"]*\"|'[^']*'|[^\s:]+))?)*)\s*:(?!=)(.*)$"
)
JUST_DEFAULT = re.compile(r"(\w+)=(\"[^\"]*\"|'[^']*'|[^\s:]+)")
JUST_VALUE = re.compile(r"\{\{\s*(.*?)\s*\}\}(?!\})")
JUST_BRANCH = re.compile(r"\{\s*[\"']([^\"']+)[\"']")


def just_text(text: str, *, plain: bool) -> str:
    """A justfile as a plain makefile: each default value in its place when the call gives no words of its own."""
    defaults: dict[str, str] = {}

    def header(found: re.Match[str]) -> str:
        nonlocal defaults
        named = JUST_DEFAULT.findall(found[2]) if plain else []
        defaults = {name: value.strip("\"'") for name, value in named}
        return f"{found[1]}:{found[3].replace('(', '').replace(')', '')}"

    def value(found: re.Match[str]) -> str:
        branch = JUST_BRANCH.search(found[1])
        return defaults.get(found[1], branch[1] if branch else "$just")

    return "\n".join(
        JUST_VALUE.sub(value, JUST_HEADER.sub(header, line))
        for line in text.splitlines()
    )
