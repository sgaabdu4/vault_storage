"""HE-UI-SOURCE: each page of a web app reaches a template of its library, itself or through its layout. Only the full check loads this module."""

import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from plan_features import ROUTER_CONFIGS, feature
from ui_atomic import TEMPLATE_ROLES, part_layer
from ui_exempt import TAG, USED_NAME, code_of, module_files, module_stem
from ui_exports import EXPORT_LIST, listed_exports, named_items
from ui_library import (
    FILE_PARTS,
    LAYOUT_ROLES,
    _layout_role_of,
    component_files,
    library_entry,
    parts_by_language,
    row_value,
)
from ui_loading import without_strings
from ui_whole import IMPORT_CLAUSE, inside

NEXT_SUFFIXES = (".tsx", ".jsx", ".js", ".ts")
NEXT_CONFIGS = tuple(name for name in ROUTER_CONFIGS if name.startswith("next."))
NO_NEXT_PAGE = frozenset(("404", "500"))
NO_ASTRO_PAGE = ("pages/404.astro", "pages/500.astro")
OTHER_IMPORT = re.compile(
    r"""^[ \t]*import(\s+type\b[^'";]+?\bfrom)?\s*['"]([^'"]+)['"]""", re.MULTILINE
)
RE_EXPORT = re.compile(
    r"""^[ \t]*export\s+(type\s+)?(?:\{([^}]*)\}|\*(?:\s*as\s+([\w$]+))?)\s*from\s*['"]([^'"]+)['"]""",
    re.MULTILINE,
)
UNREAD_IMPORT = re.compile(
    r"""\b(?:import|export)\b[^;'"()]{0,2000}?\bfrom\s*['"]|\bimport\.meta\.glob|\brequire\.context\b"""
)
LOADED = re.compile(r"\b(?:import|require)\s*\(\s*([^()]*)")
PLAIN_PATH = re.compile(r"""(['"`])([^'"`$]+)\1\s*,?\s*""")
WORD = re.compile(r"[A-Za-z_$][\w$]*")
DECLARED = re.compile(
    r"\b(?:function\s*\*?|class|const|let|var|type|interface|enum)\s+([A-Za-z_$][\w$]*)"
)
PLAIN_NAME = re.compile(r"(?<![</\w$.])[A-Z][\w$]*")
DEFAULT = re.compile(r"\bdefault\b")
QUIET_TAGS = frozenset(
    ("html", "head", "body", "meta", "link", "title", "base", "script", "style")
    + ("template", "slot")
)
ASSETS = frozenset(
    (".css", ".scss", ".less", ".sass", ".svg", ".png", ".jpg", ".jpeg", ".webp")
    + (".gif", ".ico", ".avif", ".json", ".woff", ".woff2")
)
ALWAYS_OUTSIDE = frozenset(
    ("react", "react-dom", "next", "server-only", "client-only", "$app", "$env")
    + ("assert", "async_hooks", "buffer")
    + ("child_process", "crypto", "events", "fs", "http", "https", "net", "os", "path")
    + ("perf_hooks", "querystring", "stream", "tls", "url", "util", "zlib")
)
OUTSIDE_SCHEMES = ("node:", "astro:")
LOCAL_VERSIONS = ("workspace:", "file:", "link:", "portal:")
SVELTE_LAYOUT = re.compile(r"\+layout(?:@.*)?\.svelte")
NAME_BREAK = re.compile(r"[-_.]")
TEXT_PAGES = (".mdx", ".md")
FRAME_WORDS = tuple(word for word in LAYOUT_ROLES["page frame"] if word != "Page")
LAYOUT_WORDS = ("Layout", "Shell", "Template")
DEPENDENCIES = ("dependencies", "devDependencies", "peerDependencies")


@dataclass
class Module:
    """What one source file imports, hands on, uses and draws."""

    bound: dict[str, tuple[str, str]] = field(default_factory=dict)
    handed: list[tuple[str, str, str]] = field(default_factory=list)
    stars: list[str] = field(default_factory=list)
    listed: dict[str, str] = field(default_factory=dict)
    loaded: list[str] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)
    unread: bool = False
    code: str = ""
    used: set[str] = field(default_factory=set)
    foreign: set[str] = field(default_factory=set)
    provided: set[str] = field(default_factory=set)
    unbound: set[str] = field(default_factory=set)
    draws: bool = False


@dataclass
class Package:
    folder: str
    name: str
    versions: dict[str, str]


def read_imports(module: Module, code: str) -> str:
    """The code without its import and re-export lines, which join the module."""

    def imported(hit: re.Match[str]) -> str:
        lead, _, after = hit[1].partition("{")
        names = named_items(after.partition("}")[0])
        for item in lead.split(","):
            if words := item.split():
                names.append(("*" if words[0] == "*" else "default", words[-1]))
        module.bound.update({local: (name, hit[3]) for name, local in names})
        return ""

    def handed(hit: re.Match[str]) -> str:
        if hit[1]:
            return ""
        if hit[2] is not None:
            module.handed += [(own, name, hit[4]) for name, own in named_items(hit[2])]
        elif hit[3]:
            module.handed.append((hit[3], "*", hit[4]))
        else:
            module.stars.append(hit[4])
        return ""

    code = IMPORT_CLAUSE.sub(imported, code)
    module.effects = [spec for kind, spec in OTHER_IMPORT.findall(code) if not kind]
    code = OTHER_IMPORT.sub("", code)
    code = RE_EXPORT.sub(handed, code)
    module.listed = {own: local for local, own in listed_exports(code)}
    return EXPORT_LIST.sub("", code)


def without_markup_comments(text: str) -> str:
    """The text without its `<!-- -->` comments; one that never closes stays."""
    kept: list[str] = []
    at = 0
    while (start := text.find("<!--", at)) >= 0:
        if (end := text.find("-->", start)) < 0:
            break
        kept.append(text[at:start])
        at = end + 3
    return "".join((*kept, text[at:]))


def read_module(text: str) -> Module:
    module = Module()
    code = read_imports(module, code_of(text))
    module.unread = bool(UNREAD_IMPORT.search(code))
    for hit in LOADED.finditer(code):
        if plain := PLAIN_PATH.fullmatch(hit[1]):
            module.loaded.append(plain[2])
        else:
            module.unread = True
    module.code = code
    module.used = set(USED_NAME.findall(code)) | set(module.listed.values())
    declared = set(DECLARED.findall(code))
    module.foreign = set(WORD.findall(code)) - declared
    module.provided = declared | module.listed.keys()
    module.provided |= {own for own, _, _ in module.handed}
    tags = TAG.findall(without_strings(code))
    module.draws = any(
        tag[0].islower() and tag not in QUIET_TAGS and ":" not in tag for tag in tags
    )
    components = {
        tag.partition(".")[0] for tag in TAG.findall(code) if tag[0].isupper()
    }
    known = module.bound.keys() | set(PLAIN_NAME.findall(code)) | {"Fragment"}
    module.unbound = components - known
    return module


class Project:
    """The held files of a project, with its packages, its library parts and its templates."""

    def __init__(
        self,
        texts: dict[str, str],
        library: list[str],
        layers: dict[str, dict[str, str]],
        exempt_files: set[str],
    ) -> None:
        self.texts = texts
        self.packages = read_packages(texts)
        self.by_last: dict[str, list[tuple[str, str]]] = {}
        self.modules: dict[str, Module] = {}
        self.provided: dict[str, dict[str, list[str]]] = {}
        self.parts: dict[str, list[str]] = {}
        self.targets: dict[tuple[str, str, str], list[str] | None] = {}
        self.templates: dict[str, set[str]] = {}
        self.frames: dict[str, set[str]] = {}
        held = {
            name: text
            for name, text in texts.items()
            if inside(name, library) and name not in exempt_files
        }
        self.template_files = {name for name in held if template_file(name)}
        for (language, part), files in component_files(parts_by_language(held)).items():
            for name in files if language == "web" else ():
                self.parts.setdefault(part, []).append(name)
                rows = layers.get(library_entry(name, library) or "", {})
                derived = part_layer(name, part, texts[name])
                template = (row_value(rows, part, name) or derived) == "template"
                if template or part.endswith(LAYOUT_WORDS):
                    self.templates.setdefault(name, set()).add(part)
                if template and (derived != "template" or frame_part(name, part)):
                    self.frames.setdefault(name, set()).add(part)
        self.template_names = {
            part for held in self.templates.values() for part in held
        }

    def module(self, name: str) -> Module:
        if name not in self.modules:
            text = self.texts[name]
            if name.endswith(FILE_PARTS):
                text = without_markup_comments(text)
            self.modules[name] = read_module(text)
        return self.modules[name]

    def packages_of(self, name: str) -> list[Package]:
        """The packages that hold this file, the nearest first."""
        return [
            self.packages[folder]
            for folder in folders_of(name)
            if folder in self.packages
        ]

    def home(self, name: str) -> str:
        held = self.packages_of(name)
        return held[0].folder if held else ""

    def by_tail(self, home: str, tail: str) -> list[str]:
        """The files of one package whose path ends with this import path."""
        if not self.by_last:
            for name in self.texts:
                stem = module_stem(name.replace(".d.ts", ".ts"))
                self.by_last.setdefault(stem.rpartition("/")[2], []).append(
                    (stem, name)
                )
        wanted = module_stem(tail)
        return [
            name
            for stem, name in self.by_last.get(wanted.rpartition("/")[2], [])
            if f"/{stem}".endswith(f"/{wanted}") and self.home(name) == home
        ]

    def providers(self, folder: str) -> dict[str, list[str]]:
        """The files of one package by each name that they declare or hand on."""
        if folder not in self.provided:
            found: dict[str, list[str]] = {}
            for name in self.texts:
                if name.startswith(folder) and name.endswith(NEXT_SUFFIXES):
                    for part in self.module(name).provided:
                        found.setdefault(part, []).append(name)
            self.provided[folder] = found
        return self.provided[folder]

    def files_of(self, name: str, spec: str, part: str) -> list[str] | None:
        key = (name, spec, part)
        if key not in self.targets:
            self.targets[key] = self.found_files(name, spec, part)
        return self.targets[key]

    def found_files(self, name: str, spec: str, part: str) -> list[str] | None:
        """The held files that an import names; none for an outside package or an asset, and None when this reader cannot tell."""
        spec = spec.partition("?")[0]
        if spec.endswith(TEXT_PAGES):
            return None
        if PurePosixPath(spec).suffix in ASSETS or spec.startswith(OUTSIDE_SCHEMES):
            return []
        if spec.startswith("."):
            path = posixpath.normpath(posixpath.join(posixpath.dirname(name), spec))
            typed = {f"{path}.d.ts", f"{path}/index.d.ts"}
            return sorted(self.texts.keys() & (module_files(path) | typed)) or None
        package = "/".join(spec.split("/")[: 2 if spec[:1] == "@" else 1])
        for own in self.packages.values():
            if own.name and own.name == package:
                return self.package_files(own.folder, spec, part)
        versions = [
            own.versions[package]
            for own in self.packages_of(name)
            if package in own.versions
        ]
        if package in ALWAYS_OUTSIDE or versions:
            local = any(v.startswith(LOCAL_VERSIONS) for v in versions)
            return None if local or self.hidden_by_file(name, spec) else []
        tail = spec[2:] if spec.startswith(("@/", "~/")) else spec.lstrip("$#/")
        return self.by_tail(self.home(name), tail) or None

    def package_files(self, folder: str, spec: str, part: str) -> list[str] | None:
        """The files of a package of this project that can hold the name; a default export has no name of its own, so only the path of its import shows the file."""
        tail = spec.partition("/")[2]
        if spec[:1] == "@":
            tail = tail.partition("/")[2]
        found = set(self.by_tail(folder, tail)) if tail else set()
        if part != "default":
            found |= set(self.providers(folder).get(part, []))
        return sorted(found) or None

    def hidden_by_file(self, name: str, spec: str) -> bool:
        """Whether a file of this package can stand behind the name of an outside package, as a `baseUrl` allows."""
        home = self.home(name)
        own = (f"{home}{spec}", f"{home}src/{spec}")
        return spec[0] != "$" and any(
            "/" in spec or module_stem(file) in own for file in self.by_tail(home, spec)
        )

    def usable(self, page: str) -> list[str]:
        """The page templates that this page can import: those of its own package, of one above it and of a package that it names."""
        packages = self.packages_of(page)
        folders = {own.folder for own in packages} | {""}
        named = {word for own in packages[:1] for word in own.versions}
        folders |= {own.folder for own in self.packages.values() if own.name in named}
        found = {
            part
            for name, parts in self.frames.items()
            if self.home(name) in folders
            and not (page.endswith(NEXT_SUFFIXES) and name.endswith(FILE_PARTS))
            for part in parts
        }
        return sorted(
            found, key=lambda part: (_layout_role_of(part) != "page frame", part)
        )


def in_template_folder(name: str) -> bool:
    return any(p.lower() in ("template", "templates") for p in name.split("/")[:-1])


def template_file(name: str) -> bool:
    """Whether the path alone shows a template, so that a part in a form that the list of parts does not read still counts as one."""
    stem = module_stem(name).rpartition("/")[2]
    pascal = "".join(word[:1].upper() + word[1:] for word in NAME_BREAK.split(stem))
    layout = pascal.endswith(LAYOUT_WORDS) or "layouts" in name.split("/")[:-1]
    return (
        layout or in_template_folder(name) or _layout_role_of(pascal) in TEMPLATE_ROLES
    )


def frame_part(name: str, part: str) -> bool:
    """Whether a derived template is a frame for any page: `LoginPage` and `SidePanel` have the role of one only by the end of their name."""
    return in_template_folder(name) or part == "Page" or part.endswith(FRAME_WORDS)


def folders_of(name: str) -> list[str]:
    """Each folder above a file as a path prefix, the nearest first and the root, as an empty text, last."""
    parts = name.split("/")[:-1]
    return ["".join(f"{p}/" for p in parts[:n]) for n in range(len(parts), -1, -1)]


def read_packages(texts: dict[str, str]) -> dict[str, Package]:
    found: dict[str, Package] = {}
    for path, text in texts.items():
        if path.rpartition("/")[2] != "package.json":
            continue
        try:
            read = json.loads(text)
        except ValueError:
            read = None
        held: dict[str, object] = read if isinstance(read, dict) else {}
        versions = {
            key: str(version)
            for table in DEPENDENCIES
            if isinstance(rows := held.get(table), dict)
            for key, version in rows.items()
        }
        folder = path.removesuffix("package.json")
        found[folder] = Package(folder, str(held.get("name") or ""), versions)
    return found


def members_of(local: str, code: str) -> list[str]:
    """The names read from a namespace import; `*` when the code also hands on the namespace itself."""
    uses = re.findall(rf"(?<![\w$.]){re.escape(local)}\b(?:\s*\??\.\s*(\w+))?", code)
    spread = re.search(rf"\.\.\.{re.escape(local)}\b", code)
    return ["*"] if spread or "" in uses or not uses else uses


class Walk:
    """What one page reaches. `open` turns true at a template and at a step that cannot be read: both end the walk with no finding."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.open = False
        self.draws = False
        self.seen: set[tuple[str, str, bool]] = set()
        self.next: list[tuple[str, str, bool]] = []

    def start(self, name: str, part: str, shown: bool) -> None:
        """Read a file and each file that it leads to, from a list and not by recursion: a chain of imports can be longer than Python's limit."""
        self.next.append((name, part, shown))
        while self.next and not self.open:
            self.visit(*self.next.pop())

    def follow(self, name: str, spec: str, part: str, shown: bool) -> None:
        files = self.project.files_of(name, spec, part)
        if files is None or part in self.project.template_names:
            self.open = True
        self.next += [(file, part, shown) for file in files or ()]

    def visit(self, name: str, part: str, shown: bool) -> None:
        """Read the holder of one exported name (`default` too), or with `*` the whole file."""
        if (name, part, shown) in self.seen:
            return
        self.seen.add((name, part, shown))
        held = self.project.templates.get(name)
        if name in self.project.template_files or (
            held and (part in held or part in ("*", "default"))
        ):
            self.open = True
            return
        module = self.project.module(name)
        if part != "*" and (steps := self.steps_of(name, module, part)) is not None:
            for spec, inner in steps:
                self.follow(name, spec, inner, shown)
            return
        self.read_whole(name, module, shown)
        if part == "*":
            for _, inner, spec in module.handed:
                self.follow(name, spec, inner, shown)
            for spec in module.stars:
                self.follow(name, spec, "*", shown)

    def steps_of(
        self, name: str, module: Module, part: str
    ) -> list[tuple[str, str]] | None:
        """The imports that this file only hands on under this name; None when the file holds the name itself."""
        steps = [(spec, inner) for own, inner, spec in module.handed if own == part]
        if (local := module.listed.get(part)) in module.bound and local is not None:
            inner, spec = module.bound[local]
            steps.append((spec, inner))
        if steps or part == "default" or part in module.provided or not module.stars:
            return steps or None
        found = [
            (spec, part)
            for spec in module.stars
            if any(
                self.provides(file, part, {name})
                for file in self.star_files(name, spec)
            )
        ]
        self.open |= not found
        return found

    def star_files(self, name: str, spec: str) -> list[str]:
        files = self.project.files_of(name, spec, "*")
        self.open |= files is None
        return files or []

    def provides(self, name: str, part: str, seen: set[str]) -> bool:
        """Whether this file exports the name, itself or through its `export *` lines."""
        if name in seen:
            return False
        seen.add(name)
        module = self.project.module(name)
        return part in module.provided or any(
            self.provides(file, part, seen)
            for spec in module.stars
            for file in self.star_files(name, spec)
        )

    def read_whole(self, name: str, module: Module, shown: bool) -> None:
        if module.unread or module.foreign & self.project.template_names:
            self.open = True
        self.draws |= shown and module.draws
        for local, (part, spec) in module.bound.items():
            if local in module.used:
                visible = shown and local[0].isupper()
                members = [part]
                if part == "*":
                    members = members_of(local, module.code)
                for member in dict.fromkeys(members):
                    self.follow(name, spec, member, visible)
        for spec in module.loaded:
            self.follow(name, spec, "*", shown)
        for spec in module.effects:
            self.follow(name, spec, "*", False)
        for part in sorted(module.unbound):
            holders = self.project.parts.get(part, [])
            self.open |= not holders
            self.next += [(file, part, shown) for file in holders]


def next_base(project: Project, name: str) -> str | None:
    """The folder of the Next app that holds this file; the root when no `package.json` stands above it."""
    held = {own.folder: own for own in project.packages_of(name)}
    for folder in folders_of(name):
        if (folder in held and "next" in held[folder].versions) or any(
            f"{folder}{config}" in project.texts for config in NEXT_CONFIGS
        ):
            return folder
    return None if held else ""


def layout_files(
    project: Project, folders: list[str], stems: tuple[str, ...]
) -> list[str]:
    return [
        name
        for folder in folders
        for stem in stems
        for suffix in NEXT_SUFFIXES
        if (name := f"{folder}{stem}{suffix}") in project.texts
    ]


def next_layouts(project: Project, name: str) -> list[str] | None:
    base = next_base(project, name)
    if base is None or not DEFAULT.search(code_of(project.texts[name])):
        return None
    top, rest = base, name.removeprefix(base)
    if rest.startswith("src/"):
        beside = (f"{base}app/", f"{base}pages/")
        if any(other.startswith(beside) for other in project.texts):
            return None
        top, rest = f"{base}src/", rest.removeprefix("src/")
    router, *folders, file = rest.split("/")
    stem = file.partition(".")[0]
    if router == "app":
        if stem != "page" or any(f.startswith(("_", "@", "(.")) for f in folders):
            return None
        above = [f for f in folders_of(name) if f.startswith(f"{top}app/")]
        return layout_files(project, above, ("layout", "template"))
    settings = [project.texts.get(f"{base}{config}", "") for config in NEXT_CONFIGS]
    if (
        router != "pages"
        or stem in NO_NEXT_PAGE
        or any("pageExtensions" in text for text in settings)
    ):
        return None
    return layout_files(project, [f"{top}pages/"], ("_app",))


def page_layouts(project: Project, root: Path, name: str) -> list[str] | None:
    """The layout files above a page; None for a file that is no judged page."""
    found = feature(name, root)
    if found is None or found[0] != "route":
        return None
    if name.endswith("/+page.svelte"):
        above = folders_of(name)
        return [
            layout
            for layout in project.texts
            if layout.endswith(".svelte")
            and SVELTE_LAYOUT.fullmatch(layout.rpartition("/")[2])
            and layout.rpartition("+")[0] in above
        ]
    if name.endswith(".astro"):
        hidden = any(part.startswith("_") for part in name.split("/"))
        return None if hidden or name.endswith(NO_ASTRO_PAGE) else []
    return next_layouts(project, name) if name.endswith(NEXT_SUFFIXES) else None


def page_template_findings(
    root: Path,
    texts: dict[str, str],
    names: list[str],
    library: list[str],
    layers: dict[str, dict[str, str]],
    exempt_files: set[str],
) -> list[str]:
    """The judged pages that reach no template. The tables of `ui-source.md` hold which files are pages and what is not read."""
    project = Project(texts, library, layers, exempt_files)
    if not project.templates:
        return []
    found: list[str] = []
    for name in sorted(names):
        if inside(name, library) or name in exempt_files:
            continue
        if (layouts := page_layouts(project, root, name)) is None:
            continue
        if not (usable := project.usable(name)):
            continue
        walk = Walk(project)
        walk.start(name, "default" if name.endswith(NEXT_SUFFIXES) else "*", True)
        for layout in layouts:
            walk.start(layout, "*", False)
        if walk.draws and not walk.open:
            found.append(
                f"{name}: the page uses no template. Use {usable[0]}, or add a template that fits this page."
            )
    return found
