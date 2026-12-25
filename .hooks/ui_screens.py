"""Which pair of a plan's unchanged line answers for each changed screen file: by the route of a page file, by the pages that import a part, or by the file that the pair names; and which changed pages a plan with real captures misses."""

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple
from urllib.parse import unquote

from plan_features import feature, routed_screens
from project_files import git_stdout
from ui_exempt import IMPORTER_SUFFIXES, TAG, code_of, exemption, importers
from ui_plan_owner import owner_lines
from ui_proof import (
    NOT_APPLICABLE,
    Problem,
    Problems,
    _stem,
    browser_record_files,
    reference_section,
)
from ui_unchanged import Pair, pair_stems, unchanged_pairs

FRAMES = frozenset(
    ("layout", "template", "loading", "error", "not-found", "_app", "_document")
)
LANGUAGE_PARTS = ("[locale]", "[lang]", "[language]", "[lng]")
WORD_ENDS = "`.,;:()\"'"
QUIET_SUFFIXES = (".css", ".scss", ".sass", ".less", ".json", ".arb")
DART_WIDGET = re.compile(r"\bWidget\b|\bextends\s+\w*Widget")
MOUNT = re.compile(r"\b(?:createRoot|hydrateRoot|createApp|ReactDOM\.render)\(")
MODULE_SCRIPT = re.compile(r"<script\b[^>]*\btype=[\"']module[\"']", re.IGNORECASE)
SHOWN_HTML = re.compile(
    r"<(?:h[1-6]|p|main|img|a|button|section|ul|table)\b", re.IGNORECASE
)
PLAIN_SCRIPTS = (".ts", ".mts", ".cts", ".js", ".mjs", ".cjs")
READ_SCREENS = (".tsx", ".jsx", ".vue", ".svelte")
DEFAULT = re.compile(r"\bdefault\b")
MORE_PAIRS = (
    "the unchanged line can hold more pairs, each with its own text: "
    "`N/A — unchanged: ![Before](<file>) ![After](<file>) — /a; ![Before](<file>) ![After](<file>) — /b`; "
    "when no route can be read, or the page does not open at its route, end the text of a pair with the path of the file that it shows, "
    "as in `— /a, shows src/a.tsx` (one pair shows one screen file, and its text can also name the parts of that screen; a folder with several screens shows none of them); "
    "a screen that does change needs a real ux_reference"
)


def _fits(parts: list[str], route: list[str]) -> bool:
    """Whether the parts of a page address are this route: `[a]` is one part, `[...a]` one or more, `[[...a]]` any number and `[[a]]` at most one."""
    if not route:
        return not parts
    head, rest = route[0], route[1:]
    if "[" not in head:
        return parts[:1] == [head] and _fits(parts[1:], rest)
    least = 0 if head.startswith("[[") else 1
    most = len(parts) if "[..." in head else 1
    return any(
        _fits(parts[count:], rest) for count in range(least, min(most, len(parts)) + 1)
    )


def _weight(route: list[str]) -> list[int]:
    return [2 if "[" not in part else 0 if "[..." in part else 1 for part in route]


def _parts(address: str) -> list[str]:
    path = address.partition("?")[0].partition("#")[0]
    return [unquote(part) for part in path.split("/") if part]


def _named_words(text: str, changed: Sequence[str]) -> list[str]:
    """The words of a pair's text without their punctuation, then the changed files with a space in their path that it holds."""
    words = [
        word.lstrip(WORD_ENDS.replace(".", "")).rstrip(WORD_ENDS).removeprefix("./")
        for word in text.split()
    ]
    return words + [name for name in changed if " " in name and name in text]


class Shown(NamedTuple):
    """What the pairs show: the page files that their addresses open, the screen files that they name, and the other files and folders in their texts."""

    pages: set[str]
    screens: set[str]
    words: set[str]


class Judged(NamedTuple):
    """What the two checks of changed screens read: the checkout, the folder of its captures, the unchanged plans, the texts of all plans, the changed screen files and the routes of the other plans."""

    root: Path
    evidence: Path
    unchanged: Sequence[tuple[str, str, list[str]]]
    plans: Mapping[str, str]
    visible: list[str]
    routes: Sequence[str]


class ProjectScreens(NamedTuple):
    """What a checkout says about its changed screen files: all its files, the route of each page file, the changed files that are a screen by name or that a router imports, and the files that import each part."""

    changed: list[str]
    files: frozenset[str]
    pages: dict[str, list[str]]
    screens: set[str]
    importers: dict[str, set[str]]


def _route(root: Path, name: str) -> list[str] | None:
    """The parts of the route of a page file, `[""]` for the home page; None when the file is no page or the route is shown inside another one, as `(.)photo` is."""
    found = feature(name, root)
    if found is None or found[0] != "route":
        return None
    parts = [part for part in found[1].split("/") if part]
    return None if any(part.startswith("(.") for part in parts) else parts or [""]


def _draws_no_screen(root: Path, name: str, text: str) -> bool:
    """A story, a route handler, or code that `ui_exempt` reads as e-mail, server, PDF or image code: no picture of a page shows it. A page file is always a screen."""
    if _route(root, name):
        return False
    path = PurePosixPath(name)
    return (
        ".stories." in path.name
        or (path.stem == "route" and "app" in path.parts and not DEFAULT.search(text))
        or exemption(name, text) not in (None, "standalone")
    )


def _project_files(root: Path) -> list[str]:
    listed = git_stdout(
        root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    )
    return sorted({name for name in (listed or "").split("\0") if name})


def _page_routes(root: Path, names: Iterable[str]) -> dict[str, list[str]]:
    return {name: route for name in names if (route := _route(root, name))}


def _script_text(root: Path, name: str) -> str:
    return (
        (root / name).read_text(errors="replace")
        if name.endswith(IMPORTER_SUFFIXES)
        else ""
    )


def _read_project(root: Path, held: dict[str, str]) -> ProjectScreens:
    """`held` are the changed files with their texts. The imports are read only when one of them is no page."""
    changed = list(held)
    names = _project_files(root)
    pages = _page_routes(root, names)
    if all(name in pages for name in changed):
        return ProjectScreens(changed, frozenset(names), pages, set(), {})
    from bloat_alias import AtAliases
    from capture_fresh import ui_patterns

    routed = routed_screens(root, set(changed), ui_patterns(root))
    screens = {
        name
        for name in changed
        if (found := feature(name, root, routed)) and found[0] == "screen"
    }
    texts = held | {
        name: _script_text(root, name)
        for name in names
        if name not in held
        and name.endswith(IMPORTER_SUFFIXES)
        and (root / name).is_file()
    }
    found = importers(texts, texts, AtAliases(root, names).paths)
    return ProjectScreens(changed, frozenset(names), pages, screens, found)


def _opens(parts: list[str], route: list[str]) -> bool:
    route = [part for part in route if part]
    return _fits(parts, route) or (
        bool(route) and route[0] in LANGUAGE_PARTS and _fits(parts, route[1:])
    )


def _pages_at(project: ProjectScreens, address: str) -> set[str]:
    """The page files that an address opens, by the route that fits it best; without one, those of the address after a base path or a language part."""
    parts = _parts(address)
    for start in range(max(1, len(parts))):
        fitting = {
            name: _weight(route)
            for name, route in project.pages.items()
            if _opens(parts[start:], route)
            and (not start or any("[" not in part for part in route))
        }
        if fitting:
            best = max(fitting.values())
            return {name for name, weight in fitting.items() if weight == best}
    return set()


def _above(project: ProjectScreens, name: str) -> set[str]:
    """Each file that imports this one, also through other files, up to the pages; a frame such as a layout is above the pages of its folder."""
    found: set[str] = set()
    left = [name]
    while left:
        part = left.pop()
        over = set(project.importers.get(part, ()))
        path = PurePosixPath(part)
        if path.stem.removeprefix("+") in FRAMES:
            folder = f"{path.parent.as_posix()}/".removeprefix("./")
            over |= {page for page in project.pages if page.startswith(folder)}
        new = over - found
        found |= new
        left += [item for item in new if item not in project.pages]
    return found


def _addresses(evidence: Path, pair: Pair) -> list[str]:
    """The pages of the After records of the pair, else the route that its text names."""
    stem = Path(pair.after).name.rpartition("-")[0]
    recorded = [
        str(record.get("route") or "")
        for _, record in browser_record_files(evidence)
        if _stem(record) == stem
    ]
    return list(dict.fromkeys(filter(None, recorded))) or [
        address for address in [pair.route] if address
    ]


def _loose(
    project: ProjectScreens, above: Mapping[str, set[str]], alone: set[str]
) -> set[str]:
    """The changed script files that draw something and that no page and no other changed file imports: each can be a screen of its own."""
    return {
        name
        for name, over in above.items()
        if name.endswith(READ_SCREENS)
        and name not in alone
        and not over & project.pages.keys()
        and not any(name not in above[file] for file in over & above.keys())
    }


def _other_page(project: ProjectScreens, name: str, addresses: Iterable[str]) -> bool:
    """Whether a capture is surely of another changed page than the named one: its address is that page's own route, and no end of the named page's route."""
    route = [part for part in project.pages.get(name, []) if part]
    own = [
        [part for part in project.pages[page] if part]
        for page in project.changed
        if page in project.pages and page != name
    ]
    return name in project.pages and any(
        parts in own and (not parts or route[len(route) - len(parts) :] != parts)
        for parts in map(_parts, addresses)
    )


def _shown(
    project: ProjectScreens,
    evidence: Path,
    pairs: Iterable[Pair],
    routes: Iterable[str],
    alone: set[str],
    loose: set[str],
) -> Shown:
    """What the pairs and the routes of the other plans show. A pair shows one page or screen file: the one that its text names, else the page that its address opens. `alone` are the changed files that are surely a screen; `loose` are those that can be one, so a pair that shows no screen shows only one of them."""
    shown = Shown(set(), set(), set())
    for route in routes:
        shown.pages.update(_pages_at(project, route))
    captures = {
        stems[1] if (stems := pair_stems(evidence, pair)[0]) else pair.after: pair
        for pair in pairs
    }
    changed = set(project.changed)
    for pair in captures.values():
        addresses = _addresses(evidence, pair)
        words = _named_words(pair.text, project.changed)
        named = [word for word in words if word in alone] or [
            word for word in words if word in project.pages
        ]
        if named and not _other_page(project, named[0], addresses):
            screens = {named[0]}
        else:
            screens = {
                page for address in addresses for page in _pages_at(project, address)
            }
        parts = {
            word for word in words if word not in alone and word not in project.pages
        }
        first = [word for word in words if word in loose]
        within = {name for name in loose if _named(name, parts)}
        beside = {word for word in parts if word.endswith(IMPORTER_SUFFIXES)}
        if screens or beside & project.files - changed:
            screens |= within
        elif first or len(within) == 1:
            screens = {first[0]} if first else within
        shown.screens.update(screens)
        shown.words.update(parts - loose)
    return shown


def _named(name: str, words: set[str]) -> bool:
    return name in words or any(
        word.endswith("/") and name.startswith(word) for word in words
    )


def _route_text(route: list[str]) -> str:
    return f"/{'/'.join(route)}"


def _lack(
    project: ProjectScreens,
    name: str,
    above: set[str],
    shown: Shown,
    alone: set[str],
    loose: set[str],
) -> str | None:
    """What no pair shows of a changed file; None when one does."""
    if name in shown.screens or name in shown.pages:
        return None
    if name in project.pages:
        return f"no pair shows {_route_text(project.pages[name])}"
    if name not in alone and (
        above & (shown.pages | shown.screens | shown.words)
        or (name not in loose and _named(name, shown.words))
    ):
        return None
    routes = sorted(
        {_route_text(project.pages[page]) for page in above if page in project.pages}
    )
    if not routes:
        return "its route cannot be read, and no pair names the file"
    more = f" and {len(routes) - 3} more" if len(routes) > 3 else ""
    few = "one of " if len(routes) > 1 else ""
    return f"no pair shows {few}{', '.join(routes[:3])}{more}"


def _sends_on(text: str) -> bool:
    code = code_of(text)
    return "edirect(" in code and TAG.search(code) is None


def _draws_nothing_itself(root: Path, name: str, text: str) -> bool:
    """A stylesheet or a file of texts, a script or Dart file with no markup, a file that only starts the app, or a file of a mail folder: with no page that can be read for it, nothing says which picture would show it."""
    kind = feature(name, root)
    if name.endswith(QUIET_SUFFIXES) or (kind is not None and kind[0] == "message"):
        return True
    if name.endswith((".dart", ".html")):
        text = (root / name).read_text(errors="replace")
        return not DART_WIDGET.search(text) if name.endswith(".dart") else _shell(text)
    code = code_of(text)
    return bool(MOUNT.search(code)) or (
        name.endswith(PLAIN_SCRIPTS) and TAG.search(code) is None
    )


def _shell(text: str) -> bool:
    """An HTML page that only loads the module of an app."""
    return bool(MODULE_SCRIPT.search(text)) and not SHOWN_HTML.search(text)


def _judged_files(
    unchanged: set[str], plans: Mapping[str, str], visible: list[str]
) -> list[str]:
    """The files that the unchanged plans answer for: all, or beside another visual plan those that only their scope lines name."""
    others = [
        text
        for name, text in plans.items()
        if name not in unchanged and not NOT_APPLICABLE.match(reference_section(text))
    ]
    if not others:
        return visible
    own = {
        name for plan in unchanged for name in owner_lines(plans.get(plan, ""), visible)
    }
    return [
        name
        for name in visible
        if name in own and not any(owner_lines(text, [name]) for text in others)
    ]


def screens_problem(
    root: Path,
    evidence: Path,
    unchanged: Sequence[tuple[str, str, list[str]]],
    plans: Mapping[str, str],
    visible: list[str],
    routes: Sequence[str],
) -> Problems:
    """One problem for each changed screen file that no pair of the unchanged plans shows: a page needs its own pair, a part that pages share a pair of one of them, and a file with no readable route a pair that names it, unless it draws nothing itself. The only changed file is proved by any pair, unless it is a page. The pictures of the pairs are no screens. `routes` are those of the other visual plans, whose captures show those pages."""
    names = {name for name, _, _ in unchanged}
    pairs = [pair for _, ref, _ in unchanged for pair in unchanged_pairs(ref)]
    pictures = {PurePosixPath(link).as_posix() for pair in pairs for link in pair[:2]}
    held = {
        name: text
        for name in _judged_files(names, plans, visible)
        if name not in pictures
        and (root / name).is_file()
        and not _draws_no_screen(root, name, text := _script_text(root, name))
    }
    files = list(held)
    if not files or (len(files) == 1 and _route(root, files[0]) is None):
        return []
    project = _read_project(root, held)
    above = {name: _above(project, name) for name in files if name not in project.pages}
    alone = {
        name
        for name in files
        if name not in above
        or (name in project.screens and not above[name] & project.pages.keys())
    }
    loose = _loose(project, above, alone)
    shown = _shown(project, evidence, pairs, routes, alone, loose)
    owner = ", ".join(sorted(names))
    return [
        Problem("", f"{owner}: {name}: {lack}", MORE_PAIRS)
        for name in files
        if (
            name in alone
            or above[name] & project.pages.keys()
            or not _draws_nothing_itself(root, name, held[name])
        )
        and (lack := _lack(project, name, above.get(name, set()), shown, alone, loose))
    ]


def pages_problem(judged: Judged) -> Problems:
    """One problem for each changed page file at a fixed address that no Surface route and no capture shows. Nothing is refused when an address is in doubt: a route with a `[name]` part, a page that only sends the visitor on, or as many pages as the plan has Surface routes with no page file, since each can open one of them. The files of the project are listed only before a refusal."""
    root, evidence, unchanged, plans, visible, routes = judged
    names = {name for name, _, _ in unchanged}
    others = set(_judged_files(names, plans, visible)) if names else set()
    pages = {
        name: route
        for name, route in _page_routes(root, visible).items()
        if name not in others
        and (root / name).is_file()
        and not any("[" in part for part in route)
        and not _sends_on(_script_text(root, name))
    }
    if not pages or not routes:
        return []
    captured = [
        str(record.get("route") or "") for _, record in browser_record_files(evidence)
    ]
    changed = ProjectScreens(list(pages), frozenset(), pages, set(), {})
    seen = {
        page
        for address in (*routes, *filter(None, captured))
        for page in _pages_at(changed, address)
    }
    if not (missing := [name for name in pages if name not in seen]):
        return []
    every = changed._replace(pages=_page_routes(root, _project_files(root)))
    unknown = [route for route in dict.fromkeys(routes) if not _pages_at(every, route)]
    if len(missing) <= len(unknown):
        return []
    return [
        Problem(
            "",
            f"{name}: this page changed, but no Surface route and no capture shows {_route_text(pages[name])}",
            "add the route to the Surface line of the plan and take its capture",
        )
        for name in missing
    ]
