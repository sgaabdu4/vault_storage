"""Which changed plan answers for the screen files of a change, and which routes its `Surface:` line names."""

import fnmatch
import math
import re
from collections.abc import Mapping

from plans import CHECKBOX_LABEL
from ui_proof import Problem, problem_text, reference_problem, reference_section

PLAN_PATH_TOKEN = re.compile(
    r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.*-]+)+/?|[A-Za-z0-9_.-]+/"
)
BRACE_WORD = re.compile(r"(?:\{[^{}`]*\}|[^\s`])+")
BRACE = re.compile(r"[{}]")
BRACE_GROUP = re.compile(r"\{([^{}]*)\}")
FOLDER = re.compile(r"(?<![A-Za-z0-9_./-])(?:[A-Za-z0-9_.-]+/)+")
MAX_BRACE_PATHS = 100
SCOPE_FIELDS = ("Owners:", "Surface:", "Controls:")
SURFACE_LINE = re.compile(r"(?m)^Surface: *\w+ — (.*)")
SURFACE_FORM = "put each route right after the surface kind, as in `Surface: Existing — /a, /b and /c, rendered by ...`"
DESTINATION_VERBS = (
    "redirect",
    "redirects",
    "redirected",
    "redirecting",
    "link",
    "links",
    "linked",
    "linking",
    "lead",
    "leads",
    "leading",
    "navigate",
    "navigates",
    "go",
    "goes",
)


def _written_out(line: str) -> tuple[str, list[tuple[str, list[str]]]]:
    """`line` with each brace form written out as its paths, and each form with its paths; a form that cannot be read is left out, so its folder is never named."""
    if "{" not in line and "}" not in line:
        return line, []
    forms: list[tuple[str, list[str]]] = []
    left = MAX_BRACE_PATHS

    def write(found: re.Match[str]) -> str:
        nonlocal left
        word = found[0]
        if "{" not in word and "}" not in word:
            return word
        paths = _brace_paths(word, left)
        left -= len(paths)
        forms.append((word, paths))
        return " ".join(paths)

    return BRACE_WORD.sub(write, line), forms


def _brace_paths(word: str, most: int) -> list[str]:
    """The paths of a word, with each brace group written out; none when a group is nested, open, empty or without a comma, or when they are more than `most`."""
    texts = BRACE_GROUP.split(word)
    groups = [[part.strip() for part in body.split(",")] for body in texts[1::2]]
    if (
        any("{" in text or "}" in text for text in texts[::2])
        or any(len(parts) < 2 for parts in groups)
        or any(len(part.split()) != 1 for parts in groups for part in parts)
        or math.prod(len(parts) for parts in groups) > most
    ):
        return []
    paths = [texts[0]]
    for parts, tail in zip(groups, texts[2::2], strict=True):
        paths = [path + part + tail for path in paths for part in parts]
    return paths


def _scope_lines(text: str) -> list[str]:
    from rule_files import prose_lines

    lines: list[str] = []
    in_acceptance = False
    for _, line in prose_lines(text):
        if line.startswith("## "):
            in_acceptance = line[3:].strip() == "Acceptance + steps"
        elif line.startswith(SCOPE_FIELDS) or (
            in_acceptance and CHECKBOX_LABEL.match(line)
        ):
            lines.append(line)
    return lines


def owner_lines(text: str, visible: list[str]) -> dict[str, str]:
    """Each visible file that the plan names on a scope line (`Owners:`, `Surface:`, `Controls:` or a checkbox row in `## Acceptance + steps`), by path, by folder or by glob, with that line; prose such as a non-goal names no file."""
    owned: dict[str, str] = {}
    for line in _scope_lines(text):
        written, _ = _written_out(line)
        tokens = PLAN_PATH_TOKEN.findall(written)
        for name in visible:
            if name not in owned and (
                name in line
                or name in written
                or any(
                    (token.endswith("/") and name.startswith(token))
                    or fnmatch.fnmatchcase(name, token)
                    for token in tokens
                )
            ):
                owned[name] = line
    return {name: owned[name] for name in visible if name in owned}


def _unread_brace(text: str, unnamed: list[str]) -> tuple[str, list[str]]:
    """The first brace form of a scope line that has a folder before it and may mean a file of `unnamed`, with those files: a form that cannot be read may mean each file of that folder, and one that can be read a file without its ending or a folder without its `/`."""
    for line in _scope_lines(text):
        for word, paths in _written_out(line)[1]:
            folders = FOLDER.findall(BRACE.split(word, maxsplit=1)[0])
            if not folders and not paths:  # The word starts with a group.
                folders = FOLDER.findall(BRACE_GROUP.sub(" ", word))
            if folders and paths:
                bare = [path.strip("()[]\"'.,:;") for path in paths]
                folders = [path + end for path in bare for end in "/."]
            if meant := [name for name in unnamed if name.startswith(tuple(folders))]:
                return word, meant
    return "", []


ONE_PLAN = "the one plan that this change judges, so it answers for every changed file of the branch"
OWNER_PLAN = "which is judged on these files because it names them on {lines}"
NO_OWNER = (
    "(no plan of this change names these files, and each other plan fails on them too)"
)


def plans_reference_problem(
    plans: Mapping[str, str],
    visible: list[str],
    body: str = "",
    unchanged_note: bool = False,
) -> str | None:
    """The reference problem of the changed plans (path to text) on a visible change: with several plans, each plan that names a visible file is judged on those files, and otherwise one plan that fits all of them is enough. The problem names the plan that it judged and says why that plan answers for the files. A brace form that names no changed file is refused when the plan does not fit a file that it may mean. Every plan that must change is named; when no plan names the files, one that fits is enough, so only the first is."""
    found: list[Problem] = []
    for plan, text in plans.items():
        if len(plans) == 1:
            owned, why = visible, f" in {plan}, {ONE_PLAN}"
        else:
            lines = owner_lines(text, visible)
            owned = list(lines)
            unnamed = [name for name in visible if name not in lines]
            word, meant = _unread_brace(text, unnamed)
            if word and reference_problem(text, meant, body, unchanged_note):
                partly = [
                    path
                    for path in _written_out(word)[1][0][1]
                    if path.lstrip("([\"'").rstrip(")]\"'.,:;") in visible
                ]
                missed = f"does not name the changed file `{meant[0]}`"
                found.append(
                    Problem(
                        "",
                        f"the brace form `{word}` on a scope line in {plan} "
                        f"{missed if partly else 'names no changed file'}; "
                        "write each path in full, a file with its ending and a folder with `/` at its end",
                    )
                )
            named = " and ".join(f"`{line}`" for line in dict.fromkeys(lines.values()))
            why = f" in {plan}, {OWNER_PLAN.format(lines=named)}"
        if (len(plans) == 1 or owned) and (
            problem := reference_problem(
                text, owned or visible, body, unchanged_note, why
            )
        ):
            found.append(Problem("", problem))
    if found:
        return problem_text("the plans", found)
    problems = [
        reference_problem(text, visible, body, unchanged_note, f" in {plan} {NO_OWNER}")
        for plan, text in plans.items()
    ]
    return None if None in problems or not problems else problems[0]


def surface_line(plan_text: str) -> str | None:
    return next(
        (
            line
            for line in reference_section(plan_text).splitlines()
            if line.startswith("Surface:")
        ),
        None,
    )


def _surface_items(tail: str, parts: bool = False) -> list[str] | None:
    """The comma and "and" items of `tail`, or with `parts` its `;` parts: a `;` that a space, a `/`, a backtick or the end follows; never inside backticks."""
    items: list[str] = []
    start = i = 0
    while i < len(tail):
        if tail[i] == "`":
            if (end := tail.find("`", i + 1)) < 0:
                return None
            i = end + 1
            continue
        if parts:
            after = tail[i + 1 : i + 2]
            if tail[i] == ";" and (after in ("", "/", "`") or after.isspace()):
                items.append(tail[start:i])
                start = i = i + 1
                continue
        elif tail[i] == "," or tail[i].isspace():
            rest = tail[i + 1 :].lstrip()
            has_and = rest.startswith("and") and rest[3:4].isspace()
            if tail[i] == "," or has_and:
                items.append(tail[start:i])
                start = i = len(tail) - len(rest[3:].lstrip()) if has_and else i + 1
                continue
        i += 1
    return [*items, tail[start:]]


def full_routes(plan_text: str) -> list[str]:
    """The routes after `full:` on the plan's `Capture:` line, the pages whose full data state needs its own capture; the word without `:` and a route is prose."""
    line = next(
        (
            line
            for line in reference_section(plan_text).splitlines()
            if line.startswith("Capture:")
        ),
        "",
    )
    _, _, tail = line.replace("`full`", "full").partition(" full: ")
    routes: list[str] = []
    for item in _surface_items((_surface_items(tail, parts=True) or [""])[0]) or []:
        if not (text := item.strip()) or not (route := _route_token(text)).startswith(
            "/"
        ):
            break
        routes.append(route)
    return list(dict.fromkeys(routes))


def surface_routes_or_problem(plan_text: str) -> tuple[list[str], str | None]:
    """The routes named on the plan's `Surface:` line, or a syntax refusal when a backtick is unclosed or a route item follows a `rendered by` part."""
    return section_routes(reference_section(plan_text))


def section_routes(section: str) -> tuple[list[str], str | None]:
    """The routes of the `Surface:` line of a ux_reference section, as `surface_routes_or_problem` reads them."""
    found = SURFACE_LINE.search(section)
    if not found:
        return [], None
    if (parts := _surface_items(found[1], parts=True)) is None:
        return (
            [],
            f"the plan's Surface line has an unclosed backtick: `{found[0]}`; close every backtick pair",
        )
    routes: list[str] = []
    described_texts: list[tuple[str, bool]] = []
    first_texts: list[str] = []
    read_before = seen = False
    for number, part in enumerate(parts):
        described = False
        for index, item in enumerate(_surface_items(part) or []):
            if not (text := item.strip()):
                continue
            own = described and not text.startswith("rendered by")
            described = described or text.startswith("rendered by")
            if not described:
                token = _route_token(text)
                newly = number > 0 and (index == 0 or read_before)
                if token.startswith("/") and not (newly and token in routes):
                    routes.append(token)
                lead, _, text = text.partition(" rendered by ")
                if seen:
                    described_texts.append((" ".join(lead.split()[1:]), False))
                else:
                    first_texts.append(lead.partition("rendered by")[0])
            described_texts.append((text, own))
            seen = seen or "rendered by" in item
        read_before = read_before or described
    if problem := _first_problem(first_texts, routes, found[0]) or _unread_problem(
        described_texts, routes, found[0]
    ):
        return [], problem
    return routes, None


def _unread_problem(texts: list[tuple[str, bool]], routes: list[str], line: str) -> str:
    for text, own in texts:
        if unread := _unread_route(text, routes, own):
            return (
                f"the plan's Surface line names {unread} after a `rendered by` part, where it is not read: `{line}`; "
                f"{SURFACE_FORM}, "
                "or start its own part with `; `, as in `/a, rendered by A; /b, rendered by B`"
                f"{_example_hint(unread, routes)}"
            )
    return ""


def _first_problem(items: list[str], routes: list[str], line: str) -> str:
    """The refusal for a route that an item before the first `rendered by` holds and the line does not read; a destination after `redirects to` and a `/` between two words are prose."""
    for item in items:
        words = item.split()
        for index, word in enumerate(words):
            destination = _is_destination(words[max(0, index - 6) : index])
            separator = word == "/" and 0 < index < len(words) - 1
            if destination or separator or _is_read(_route_token(word), routes):
                continue
            if unread := _unread_route(word, routes, False):
                return (
                    f"the plan's Surface line names {unread} where it is not read: `{line}`; {SURFACE_FORM}; "
                    "a page that is only a destination follows one of "
                    f"{', '.join(DESTINATION_VERBS)} and then `to`, as in `redirects to /login`"
                    f"{_example_hint(unread, routes)}"
                )
    return ""


def _is_destination(before: list[str]) -> bool:
    """Whether the words before a route hold a destination verb and then `to`, with at most two words after each, none of them a route."""
    plain = [word.strip("`(:").lower() for word in before]
    if "to" not in plain[-3:]:
        return False
    to = len(plain) - 1 - plain[::-1].index("to")
    return not any(word.startswith("/") for word in plain[to:]) and any(
        word in DESTINATION_VERBS for word in plain[max(0, to - 3) : to]
    )


def _page(route: str) -> str:
    """The page of a route: without a query, a fragment or a `/` at the end; a `#/` route keeps all of it."""
    if "#/" not in route:
        route = route.split("?", 1)[0].split("#", 1)[0]
    return route.rstrip("/") or "/"


def _is_read(word: str, routes: list[str]) -> bool:
    """Whether `word` is a page of `routes`."""
    return any(_page(word) == _page(route) for route in routes)


def _example_hint(word: str, routes: list[str]) -> str:
    """What to write when an unread route fits a read route with a `[name]` segment."""
    from decision_lines import exact_route

    for route in routes:
        if "[" in route and exact_route(word, route):
            return (
                f"; `{word}` fits the read route `{route}`: when it is one example of "
                "that route, write it without the first `/`, as "
                f"`{word[1:]}`; when it is a page of its own, list it as a route"
            )
    return ""


def _unread_route(text: str, routes: list[str], own: bool) -> str:
    """The first word of a `rendered by` text that starts with `/`, has no dot in its last segment, as a file path has, and is not a route that the line reads; inside prose a parent of a read route is kept, but `/` is no parent, and the first word of an item of its own is a route."""
    for index, word in enumerate(text.split()):
        word = word.strip("`.,:;()")
        if (
            not word.startswith("/")
            or "." in word.rpartition("/")[2]
            or _is_read(word, routes)
        ):
            continue
        parent = word != "/" and any(
            route.startswith(word.rstrip("/") + "/") for route in routes
        )
        if not parent or (own and not index):
            return word
    return ""


def _route_token(text: str) -> str:
    if text[0] == "`":
        return (text[1:].partition("`")[0].strip().split(maxsplit=1) or [""])[0]
    token = text.split(maxsplit=1)[0].rstrip(".,:;")
    while token.endswith(")") and token.count(")") > token.count("("):
        token = token[:-1].rstrip(".,:;")
    return token
