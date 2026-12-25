"""The new user-facing routes, screens and message flows of a branch, each of which needs a plan row that names it."""

import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from plans import _is_test, plan_sections

if TYPE_CHECKING:
    from plan_order import Branch

PAGE_FILES = frozenset(
    ("page.tsx", "page.jsx", "page.ts", "page.js", "page.mdx", "+page.svelte")
)
PAGE_SUFFIXES = frozenset((".tsx", ".jsx", ".js", ".mdx", ".md", ".astro", ".vue"))
ROUTER_CONFIGS = tuple(
    f"{tool}.config.{kind}"
    for tool in ("next", "astro", "nuxt")
    for kind in ("js", "mjs", "cjs", "ts", "mts")
)
SCREEN_SUFFIXES = frozenset(
    (".dart", ".tsx", ".jsx", ".vue", ".svelte", ".swift", ".kt")
)
SCREEN_FOLDERS = frozenset(("screens", "views", "pages"))
SCREEN_NAME = re.compile(r"(?i)^(.+?)[_-]?(?:screen|page)$")
MESSAGE_FOLDERS = frozenset(("emails", "email-templates", "mail-templates"))
MESSAGE_SUFFIXES = frozenset(
    (".tsx", ".jsx", ".html", ".mjml", ".hbs", ".handlebars", ".njk", ".liquid")
    + (".ejs", ".pug", ".mdx", ".md", ".txt")
)
CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
WORD = re.compile(r"[a-z0-9]+")


def words(text: str) -> str:
    """Lowercase words, so `OrderHistory`, `order_history` and `Order history` read the same."""
    return " ".join(WORD.findall(CAMEL.sub(" ", text).lower()))


def _route(parts: list[str]) -> str:
    kept = [
        p for p in parts if not (p.startswith("(") and p.endswith(")")) and p[:1] != "@"
    ]
    return "/" + "/".join(kept)


def file_routed(root: Path, folders: list[str]) -> bool:
    """Whether a framework that makes each file of a `pages` folder a route (Next, Astro, Nuxt) has its config in or above that folder."""
    return any(
        (root.joinpath(*folders[:depth]) / config).is_file()
        for depth in range(len(folders), -1, -1)
        for config in ROUTER_CONFIGS
    )


def _last(segments: list[str]) -> list[str]:
    """The last route folder that is not a `[param]`, `(group)` or `@slot`, as words."""
    return [words(s) for s in segments if s[:1] not in "([@"][-1:]


def screen_key(name: str) -> str | None:
    """The import text of a file in a screens, views or pages folder: its path from that folder, without the suffix."""
    path = PurePosixPath(name)
    folders = list(path.parts[:-1])
    found = max((n for n, p in enumerate(folders) if p in SCREEN_FOLDERS), default=-1)
    if found < 0 or path.suffix not in SCREEN_SUFFIXES or _is_test(path):
        return None
    return PurePosixPath(*folders[found:], path.stem).as_posix()


def routed_screens(root: Path, names: set[str], patterns: list[str]) -> frozenset[str]:
    """The files of a screens, views or pages folder under `ui_paths` that a file outside that folder imports, as a router does; a part that only other screens import is not one."""
    keys = {
        name: key
        for name in names
        if any(fnmatchcase(name, p) for p in patterns) and (key := screen_key(name))
    }
    if not keys:
        return frozenset()
    search = ["git", "grep", "-n", "-F"]
    for key in sorted(set(keys.values())):
        search += ["-e", key]
    globs = [f":(glob){p}" for p in patterns]
    done = subprocess.run(
        [*search, "--", *globs],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    found: set[str] = set()
    for line in done.stdout.splitlines():
        importer, _, text = line.partition(":")
        text = text.partition(":")[2]
        for name, key in keys.items():
            home = name[: name.index(key)] + key.split("/", 1)[0] + "/"
            at = text.find(key)
            if (
                at >= 0
                and not importer.startswith(home)
                and not _is_test(PurePosixPath(importer))
            ):
                after = text[at + len(key) : at + len(key) + 1]
                if not after or not (after.isalnum() or after in "_-"):
                    found.add(name)
    return frozenset(found)


def feature(
    name: str, root: Path, routed: frozenset[str] = frozenset()
) -> tuple[str, str, list[str]] | None:
    """The kind, the shown name and the names a plan row may use for a new route, screen or message flow; None for any other file."""
    path = PurePosixPath(name)
    folders = list(path.parts[:-1])
    if _is_test(path):
        return None
    if path.name in PAGE_FILES:
        top = max(
            (n for n, p in enumerate(folders) if p in {"app", "routes"}), default=-1
        )
        segments = folders[top + 1 :] if top >= 0 else []
        if top < 0 or segments[:1] == ["api"]:
            return None
        return "route", _route(segments), [name, _route(segments), *_last(segments)]
    pages = folders.index("pages") if "pages" in folders else -1
    if (
        pages >= 0
        and path.suffix in PAGE_SUFFIXES
        and file_routed(root, folders[:pages])
    ):
        segments = folders[pages + 1 :] + ([] if path.stem == "index" else [path.stem])
        if path.stem[:1] == "_" or segments[:1] == ["api"]:
            return None
        return "route", _route(segments), [name, _route(segments), *_last(segments)]
    found = SCREEN_NAME.match(path.stem)
    if name in routed:
        stem = folders[-1] if path.stem == "index" and folders else path.stem
        return "screen", name, [name, words(found[1] if found else stem)]
    if found and path.suffix in SCREEN_SUFFIXES:
        return "screen", path.name, [name, words(found[1])]
    if MESSAGE_FOLDERS.intersection(folders) and path.suffix in MESSAGE_SUFFIXES:
        return "message", name, [name, words(path.stem)]
    return None


def named(names: list[str], text: str) -> bool:
    """Whether the plan text names the feature: its path or route as written, or its words."""
    lowered, folded = f" {words(text)} ", text.lower()
    return any(
        _route_in(item.lower(), folded)
        if item.startswith("/")
        else item.lower() in folded
        if "." in item
        else f" {item} " in lowered
        for item in names
        if item
    )


def _route_in(route: str, text: str) -> bool:
    """A route counts only on its own, so `/` inside `N/A` or a path is no route."""
    at = text.find(route)
    while at >= 0:
        before, after = text[at - 1 : at], text[at + len(route) : at + len(route) + 1]
        if not (before.isalnum() or before in "/._-" and before) and not (
            after.isalnum() or after in "/_-" and after
        ):
            return True
        at = text.find(route, at + 1)
    return False


def unplanned(
    added: list[str], text: str, root: Path, routed: frozenset[str] = frozenset()
) -> list[str]:
    """One problem for each new route, screen or message flow that the plan text does not name."""
    problems = []
    for name in added:
        found = feature(name, root, routed)
        if found and not named(found[2], text):
            kind, shown, _ = found
            problems.append(
                f"no plan row names the new {kind} {shown} ({name}); add a row for it "
                "that traces to the parent plan or a recorded user decision, or remove it"
            )
    return problems


def rows_text(text: str) -> str:
    """The parts of a plan that hold its rows: scope and journeys, source rows, acceptance rows and the design record with its decisions."""
    try:
        sections = plan_sections(text, allow_placeholders=True)
    except (ValueError, KeyError):
        return text
    return "\n".join(
        sections.get(name, "")
        for name in (
            "Outcome + scope",
            "Sources + coverage",
            "Acceptance + steps",
            "ux_reference",
        )
    )


def unplanned_features(
    branch: "Branch",
    plans: list[str],
    features: set[str],
    patterns: list[str],
    texts: dict[str, str],
) -> list[str]:
    """The new routes, screens and message flows that the branch's commits add and no row of its plans or their parents names; one that the default branch landed is not new."""
    from plan_order import _moved, judged_text

    root = branch.root

    added = {
        name: index
        for index, commit in reversed(list(enumerate(branch.commits)))
        for name, touch in commit.files.items()
        if name in features and touch.status == "A"
    }
    if not added:
        return []
    routed = routed_screens(root, set(added), patterns)
    text = "\n".join(rows_text(judged_text(root, plan, branch.head)) for plan in plans)
    if not unplanned(sorted(added), text, root, routed):
        return []
    moved = _moved(root, branch.point, branch.head)
    kept = [
        name
        for name in sorted(added)
        if name not in moved and not branch.before_update(added[name])
    ]
    problems = unplanned(kept, text, root, routed)
    if not problems:
        return []
    from plan_hotfix import landed_work

    unlanded = landed_work(branch, texts)[1]
    if unlanded is None:
        return problems
    own = [name for name in kept if branch.commits[added[name]].sha in unlanded]
    return unplanned(own, text, root, routed)
