"""HE-TEST-RUNS: follows the commands of the CI files and the gates, as text, to the test files that they run."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from itertools import pairwise
from pathlib import PurePosixPath

from e2e_workflow_scope import strip_uv_run_with_dir
from project_files import UNOWNED
from suite_select import (
    DART,
    JS,
    KINDS,
    PY,
    ROOT,
    RUNNERS,
    TESTS_WORD,
    Picked,
    Project,
    Run,
    placed,
    spread,
    unclear,
)
from suite_settings import EMPTY, folder_of, get, join, word_set
from suite_shell import (
    AS_WRITTEN,
    MOST_READINGS,
    SHOWN_EXPRESSION,
    VARIABLE,
    Block,
    Place,
    array_items,
    assigned,
    body_end,
    braces,
    choices,
    either,
    filled_in,
    function_body,
    given_words,
    in_pattern,
    moved,
    plain_words,
    quoted,
    script_folders,
    shell_segments,
    tool_name,
    words_of,
)
from suite_tasks import (
    FILTER_FLAGS,
    NO_SCRIPT,
    SETUP_WORDS,
    just_text,
    make_recipe,
    make_values,
    package_call,
    task_text,
    turbo_needs,
)
from workflow_shell import (
    ENV_ASSIGN,
    SHELL_KEYWORDS,
    ShellSegment,
    skip_launcher_prefix,
)

SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
PACKAGE_TOOLS = frozenset({"npm", "pnpm", "yarn", "bun"})
SCRIPT_RUNNERS = frozenset(
    {"run-s", "run-p", "npm-run-all", "npm-run-all2", "concurrently", "conc"}
    | {"start-server-and-test", "start-test", "server-test"}
)
TASK_TOOLS = frozenset({"turbo", "lerna"})
PROGRAMS = frozenset({"node", "tsx", "ts-node", "python", "python3", "python3.12"})
LAUNCHERS = frozenset({"npx", "bunx", "uvx", "pnpx", "env", "melos", "mise", "uv"})
STARTERS = frozenset(
    {name for name in RUNNERS if " " not in name}
    | {"make", "just", *SHELLS, *PACKAGE_TOOLS, *SCRIPT_RUNNERS, *TASK_TOOLS}
    | {*PROGRAMS, *LAUNCHERS}
)
QUIET = word_set(
    "echo printf grep rg git cat rm cp mv mkdir which type test [ [[ command hash pip pip3 apt apt-get apk brew curl wget gem tar ls sed awk chmod chown touch true false exit return tee kill sleep wait gh glab jq biome eslint prettier ruff tsc zizmor actionlint shellcheck jscpd gitleaks vulture pyrefly mypy pyright deptry fallow semgrep"
) | word_set(
    "next nuxt astro remix vite webpack rollup esbuild tsup tsdown tsc-alias vue-tsc babel swc postcss tailwindcss sass storybook prisma drizzle-kit graphql-codegen supabase wrangler vercel netlify serve http-server aws gcloud az terraform helm sentry-cli husky lint-staged changeset semantic-release standard snazzy stylelint oxlint dprint knip madge size-limit bundlesize lhci publint attw tstyche tsd typedoc commitlint markdownlint cspell codecov rimraf cpx mkdirp sort-package-json syncpack patch-package expo eas pod xcodebuild fastlane black isort flake8 pylint bandit twine check-wheel-contents mkdocs sphinx-build buf hadolint yamllint cargo go exit set export cd trap shift read local unset done esac } psql createdb dropdb zip unzip ln svelte-kit svelte-check react-router tsgo openapi-typescript stty pg_isready unbuild openssl ping nc nslookup redis-cli mysql sqlite3 systemctl service ps pkill killall lsof id whoami date uname basename dirname realpath readlink head tail sort uniq cut tr wc diff cmp mktemp seq yq base64 md5sum sha256sum rsync scp ssh-keygen ssh-keyscan gpg locale ulimit umask getopts let printenv rmdir allure swift forge ultracite"
)
TASKERS = word_set(
    "task go-task poe pdm bazel bazelisk gradle gradlew mvn mvnw earthly dagger act cibuildwheel grunt gulp pixi invoke inv doit rake cargo-make lage moon"
)
NO_TESTS_WORD = re.compile(
    r"(?<![a-z])(?:build|compile|install|lint|fmt|format|docs?|clean|publish|deploy|assemble|type-?check|version|help|migrate|dev|serve|start|generate|setup|query|package|list|bundle|release|codegen)(?![a-z])|(?:^|\s)-l\b"
)
INSTALLS = ("preinstall", "install", "postinstall", "prepare")
PUBLISHES = (
    "prepublishOnly",
    "prepack",
    "prepare",
    "postpack",
    "publish",
    "postpublish",
)
LIFECYCLE = {
    **dict.fromkeys(("install", "ci", "i"), INSTALLS),
    "publish": PUBLISHES,
    "pack": PUBLISHES[1:4],
    "version": ("preversion", "version", "postversion"),
}
WRITTEN = re.compile(r"(?:>|\btee\s+(?:-a\s+)?)\s*[\"']?([\w./-]+)")
LIST_GROWS = re.compile(r"\w+\+=")
TEST_TOOL = re.compile("test|e2e")
SHELL_LINE = re.compile(r"#!.*\b(?:ba|z|da)?sh\b")
ONLY_TELLS = word_set("--version --help -h --clearCache --init --markers --fixtures")
PATH_RUNNERS = word_set(
    "playwright vitest jest node deno flutter dart pytest py.test"
) | {"bun test"}
PROGRAM_FLAGS = frozenset({"-W", "-X", "-r", "--require", "--import", "--loader", "-C"})
CONTAINERS = frozenset({"docker", "podman", "docker-compose", "kubectl", "ssh"})
PROGRAM_RUNS = {
    JS: re.compile(
        r"\bstartVitest\b|\brunCLI\b|\bjest\.run\b|(?:playwright|bun|deno|npm|pnpm|yarn|node)\W{1,8}(?:run\W{1,6}|--)?(?:test|e2e)\b"
        r"|[\"'`\s](?:npx\W{1,6}|bunx\W{1,6})?(?:vitest|jest|mocha|cypress|ava)[\"'`]?,?\s*(?:\[|run\b|[\"'`]run\b|--)"
    ),
    PY: re.compile(r"[\"'\s](?:pytest|unittest)[\"'\s]\s*[,\]]|\bpytest\.main\b"),
    DART: re.compile(r"(?:flutter|dart)\W{1,8}(?:test|drive)\b"),
}
IMAGE_FILE = re.compile(
    r"(?:^|/)(?:[\w.-]*Dockerfile[\w.-]*|(?:docker-)?compose[\w.-]*\.ya?ml)$"
)
TASK_WORD = re.compile(r"(?:tests?|e2e|specs?)(?::[\w:.-]*)?$")


@dataclass
class Walk:
    """The files that the followed commands run, by the command that runs them, and those that may run."""

    project: Project
    packages: dict[str, dict[str, str]]
    reached: dict[str, tuple[str, str]] = field(default_factory=dict)
    doubts: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    started: set[tuple[str, str]] = field(default_factory=set)
    active: list[tuple[str, ...]] = field(default_factory=list)
    picks: dict[tuple[str, ...], Picked] = field(default_factory=dict)
    doubtful: bool = False
    selections: int = 0
    done: set[tuple[object, ...]] = field(default_factory=set)
    forks: int = 1
    written: set[str] = field(default_factory=set)
    playwright_runs: dict[str, list[Run]] = field(default_factory=dict)
    playwright_doubts: dict[str, list[Run]] = field(default_factory=dict)

    def take(self, picked: Picked, place: Place) -> None:
        picked = picked.doubted() if self.doubtful or place.cwd is None else picked
        self.selections += bool(picked.sure or picked.maybe)
        for name in picked.sure:
            self.reached.setdefault(name, (place.outer, place.source))
        if picked.maybe:
            self.doubts.setdefault((place.text, place.source), set()).update(
                picked.maybe
            )

    def doubt(
        self, place: Place, kinds: Iterable[str] = KINDS, folder: str | None = None
    ) -> None:
        """Every test file of these kinds may run."""
        names = (self.project.below(kind, folder) for kind in kinds)
        self.take(Picked(set(), set().union(*names)), place)

    def entered(self, place: Place, *key: str) -> bool:
        """Open a script once for each folder and each set of variables, so that a script graph costs its size."""
        used = self.project.variables if key[0] == "script" else place.values.keys()
        values = {name: one for name, one in place.values.items() if name in used}
        whole = (key, self.doubtful, place.cwd, frozenset(values.items()))
        if key in self.active or whole in self.done:
            return False
        self.done.add(whole)
        self.active.append(key)
        return True

    def script_text(self, text: str, place: Place, *, named: bool = True) -> Place:
        """Follow each command of a shell text, with its folder and its variables; the result is the place after it."""
        self.written |= {one.rpartition("/")[2] for one in WRITTEN.findall(text)}
        return self.segments(shell_segments(text), place, (), named=named)

    def segments(
        self,
        segments: list[ShellSegment],
        place: Place,
        blocks: tuple[Block, ...],
        *,
        named: bool,
    ) -> Place:
        at = 0
        while at < len(segments):
            segment = segments[at]
            at += 1
            for inner in segment.substs:
                self.script_text(inner, place, named=named)
            if end := 0 if in_pattern(blocks) else body_end(segments, at - 1):
                body = segments[at : end - 1]
                place, at = self.body(segment, body, place, named=named), end
                continue
            if body := function_body(segments, at - 1):
                name, start, at = body
                calls = {**place.functions, name: tuple(segments[start:at])}
                places = [replace(place, functions=calls)]
            elif array := array_items(segments, at - 1):
                name, words, at = array
                places = [self.list_value(place, name, words)]
            else:
                blocks, places, runs = self.block(segment, place, blocks)
                if runs:
                    places = self.segment(segment, places[0], named=named)
            place = places[0]
            if len(places) > 1:
                return self.each_place(segments[at:], places, blocks, named=named)
        return place

    def body(
        self,
        opened: ShellSegment,
        inner: list[ShellSegment],
        place: Place,
        *,
        named: bool,
    ) -> Place:
        """Follow a subshell or the body of a loop on its own, so that its folders do not multiply what follows."""
        if opened.op == "(" and not opened.tokens:
            self.segments(inner, place, (), named=named)
            return place
        [first, *_] = self.segment(opened, place, named=named)
        return self.segments(inner, first, (), named=named)

    def each_place(
        self,
        rest: list[ShellSegment],
        places: list[Place],
        blocks: tuple[Block, ...],
        *,
        named: bool,
    ) -> Place:
        """Follow the rest of a text once for each folder that it may stand in."""
        before = self.forks
        if before * len(places) > MOST_READINGS:
            return self.segments(
                rest, replace(places[0], cwd=None), blocks, named=named
            )
        self.forks = before * len(places)
        ends = [self.segments(rest, one, blocks, named=named) for one in places]
        self.forks = before
        folders = {end.cwd for end in ends}
        return ends[0] if len(folders) == 1 else replace(ends[0], cwd=None)

    @staticmethod
    def list_value(place: Place, name: str, words: list[str]) -> Place:
        before = place.values.get(name.rstrip("+"), ()) if name.endswith("+") else ("",)
        text = " ".join(words)
        known = () if unclear(text) else tuple(f"{one} {text}" for one in before)
        return replace(place, values={**place.values, name.rstrip("+"): known})

    @staticmethod
    def block(
        segment: ShellSegment, place: Place, blocks: tuple[Block, ...]
    ) -> tuple[tuple[Block, ...], list[Place], bool]:
        """Open, change or close a block; the last value says whether the segment holds a command."""
        head = (segment.tokens or [""])[0]
        top = blocks[-1] if blocks else None
        kind = top.kind if top else ""
        if top and kind == "case" and top.pattern and head != "esac":
            opened = replace(top, pattern=segment.op != ")")
            return (*blocks[:-1], opened), [place], False
        if head == "case":
            return (*blocks, Block("case", place, pattern=True)), [place], False
        if top and segment.op.startswith(";;") and not head:
            return (*blocks[:-1], top.branch(place)), [top.start], False
        if head == "if":
            return (*blocks, Block("if", place)), [place], True
        if top and kind == "if" and head in {"else", "elif"}:
            changed = top.branch(place, whole=head == "else")
            return (*blocks[:-1], changed), [top.start], True
        if top and (kind, head) in {("if", "fi"), ("case", "esac")}:
            return blocks[:-1], top.joined(place), False
        return blocks, [place], True

    def segment(
        self, segment: ShellSegment, place: Place, *, named: bool
    ) -> list[Place]:
        """Follow one command; the result is the place after it, one for each folder that it may lead to."""
        words = plain_words(segment)
        shown = SHOWN_EXPRESSION.sub(r"${{ \1 }}", " ".join(words))
        shown = shown.translate(AS_WRITTEN)
        if named:
            place = replace(place, text=shown, outer=place.outer or shown)
        while words and words[0] in SHELL_KEYWORDS:
            words = words[1:]
        if words[:1] == ["for"] and words[2:3] == ["in"]:
            return [self.loop(words, place)]
        if words[:1] and words[0] in {"export", "declare", "local", "readonly"}:
            words = [word for word in words[1:] if not word.startswith("-")]
        at = next(
            (n for n, word in enumerate(words) if not ENV_ASSIGN.match(word)),
            len(words),
        )
        inner = replace(place, values=assigned(place.values, words[:at]))
        if at == len(words):
            return [self.kept(place, inner) if segment.op in {"&&", "||"} else inner]
        words = words[at:]
        if LIST_GROWS.match(words[0]):
            changed = {**place.values, words[0].partition("+")[0]: ()}
            return [replace(place, values=changed)]
        if words[0] in {"cd", "pushd", "popd"}:
            return self.moves(words, place)
        ends = {}
        for reading in self.read(words, inner):
            end = place
            if reading and reading[0] in place.functions:
                end = self.function(reading, inner)
            else:
                self.command(reading, inner)
            ends[end.cwd] = end
        return [*ends.values()] or [place]

    @staticmethod
    def kept(before: Place, after: Place) -> Place:
        """An assignment behind `&&` or `||` may not run, so the old value stays possible."""
        values = {
            name: value
            if before.values.get(name) == value
            else either(before.values.get(name), value)
            for name, value in after.values.items()
        }
        return replace(after, values=values)

    @staticmethod
    def moves(words: list[str], place: Place) -> list[Place]:
        if words[0] == "popd":
            *rest, folder = place.pushed or (None,)
            return [replace(place, cwd=folder, pushed=tuple(rest))]
        places = moved(place, words[1:])
        if words[0] == "pushd":
            pushed = (*place.pushed, place.cwd)
            places = [replace(one, pushed=pushed) for one in places]
        return places

    def loop(self, words: list[str], place: Place) -> Place:
        items = [item for reading in self.read(words[3:], place) for item in reading]
        spread_items = [
            one
            for item in items
            for one in (
                spread(self.project, place.cwd or "", item) if "*" in item else [item]
            )
        ]
        known = () if any(map(unclear, items)) else tuple(spread_items)
        return replace(place, values={**place.values, words[1]: known})

    def read(self, words: list[str], place: Place) -> list[list[str]]:
        """Each form of a command that the known variables, brace lists and shell patterns give."""
        names = {
            name
            for word in words
            for found in VARIABLE.finditer(word)
            if place.values.get(name := found["long"] or found["short"])
        }
        return [
            self._filled(words, chosen, place)
            for chosen in choices(names, place.values)
        ]

    def _filled(
        self, words: list[str], chosen: dict[str, str], place: Place
    ) -> list[str]:
        found: list[str] = []
        for before, word in zip(["", *words], words, strict=False):
            text = filled_in(word, chosen)
            if before in FILTER_FLAGS or word == "*":
                found.append(text)
                continue
            parts = [text] if text == word else text.split()
            found += [
                one
                for part in parts
                for whole in braces(part)
                for one in self._spread(whole, place)
            ]
        return found

    def _spread(self, word: str, place: Place) -> list[str]:
        if not any(char in word for char in "*?") or place.cwd is None or " " in word:
            return [word]
        paths = spread(self.project, place.cwd, word)
        if paths == [placed(place.cwd, word)]:
            return [word]
        end = "/" if word.endswith("/") else ""
        return [f"{ROOT}/{path}{end}" for path in paths]

    def command(self, words: list[str], place: Place) -> None:
        """Follow one command, whose words hold no known variable any more."""
        words = skip_launcher_prefix(words)
        if not words:
            return
        head = tool_name(words[0])
        if self.is_script(words[0], place):
            self.file(words[0], words[1:], place)
            return
        if head in QUIET:
            return
        if unclear(head):
            if len(words) == 1 or any(
                re.search(TESTS_WORD, word) for word in words[1:]
            ):
                self.doubt(place, folder=place.cwd)
            return
        steps = (
            ({"eval"}, self.evaluated),
            ({"source", "."}, self.shell),
            (SHELLS, self.shell),
            (PACKAGE_TOOLS, self.package_tool),
            (SCRIPT_RUNNERS, self.scripts_named),
            ({"make", "just"}, self.make),
            (PROGRAMS, self.program_call),
            (RUNNERS, self.runner),
        )
        step = next((step for heads, step in steps if head in heads), None)
        if step:
            step(head, words[1:], place)
        elif not self.file(words[0], words[1:], place):
            self.other(head, words, place)

    def function(self, words: list[str], place: Place) -> Place:
        """Follow the body of a shell function; the caller stands in the folder where it ends."""
        name, *given = words
        values = {**place.values, **given_words(given)}
        if ("function", *words) in self.active:
            return place
        self.active.append(("function", *words))
        body = [*place.functions[name]]
        after = self.segments(body, replace(place, values=values), (), named=True)
        self.active.pop()
        changed = {
            key: one
            for key, one in after.values.items()
            if key not in given_words(given)
        }
        return replace(place, cwd=after.cwd, values={**place.values, **changed})

    def evaluated(self, _: str, words: list[str], place: Place) -> None:
        self.script_text(" ".join(words), place, named=False)

    def note_playwright(self, head: str, picked: Picked, run: Run) -> None:
        """Keep the Playwright commands that run or may run each file, for the config that they name."""
        if head != "playwright":
            return
        for runs, names in (
            (self.playwright_runs, picked.sure),
            (self.playwright_doubts, picked.maybe),
        ):
            for name in names:
                runs.setdefault(name, []).append(run)

    def runner(self, head: str, words: list[str], place: Place) -> None:
        kind, select = RUNNERS[head]
        if place.cwd is None:
            self.doubt(place, [kind])
            return
        if head == "deno" and words[:1] == ["task"]:
            self.deno_task(words[1:], place)
            return
        if head == "deno" and words[:1] == ["run"]:
            self.program_call(
                head, [word for word in words[1:] if word[:2] != "-A"], place
            )
        if ONLY_TELLS & {*words}:
            return
        key = (head, place.cwd, *words)
        run = Run(words, place.cwd, self.project)
        if key not in self.picks:
            self.picks[key] = select(run)
        picked = self.picks[key]
        self.take(picked, place)
        self.note_playwright(head, picked, run)
        named = [word for word in words if word[:1] != "-"]
        needs_test = head in {"playwright", "deno", "flutter", "dart"}
        if head in {"flutter", "dart"} and named[:1] == ["run"]:
            if "test" in "".join(named[1:2]):
                self.doubt(place, [kind], place.cwd)
        elif picked.sure or picked.maybe or (needs_test and named[:1] != ["test"]):
            return
        elif head in PATH_RUNNERS and {*named} - {"test", "run"}:
            self.doubt(place, [kind], place.cwd)

    def other(self, head: str, words: list[str], place: Place) -> None:
        """A tool that starts another command, a task tool, or a script of the project."""
        if head == "uv":
            rest, folder = strip_uv_run_with_dir(words, place.cwd or "")
            if rest != words:
                inner = place if place.cwd is None else replace(place, cwd=folder)
                self.command(rest, inner)
                return
        elif head in {"poetry", "pipenv", "rye"} and words[1:2] == ["run"]:
            self.command(words[2:], place)
            return
        elif head == "mise":
            self.mise_task(words[1:], place)
        elif head == "melos":
            self.melos(words[1:], place)
            return
        elif head in TASK_TOOLS:
            self.tasks(head, words[1:], place)
        inner = replace(place, cwd=None) if head in CONTAINERS else place
        if head in CONTAINERS:
            self.images(words, place)
        if not self.started_by(words, inner) and head not in STARTERS | CONTAINERS:
            self.unknown_tool(words, place)

    def images(self, words: list[str], place: Place) -> None:
        """An image that is built or started may run what its own file names."""
        if not {"build", "bake", "up", "run"} & {*words}:
            return
        for name, text in self.project.texts.items():
            if IMAGE_FILE.search(name):
                kinds = [
                    kind for kind, runs in PROGRAM_RUNS.items() if runs.search(text)
                ]
                self.doubt(replace(place, text=name), kinds)

    def unknown_tool(self, words: list[str], place: Place) -> None:
        """A tool that the reader does not know may run tests when its name, a word for a task, a test folder or the name of its script speaks of tests."""
        head = tool_name(words[0])
        if head == "find" or placed(place.cwd or "", words[0]) in self.project.texts:
            return
        names = [name.rpartition("/")[2] for name in (self.active or [()])[-1]]
        script = place.source.endswith("package.json")
        kinds = [JS] if script else [*KINDS]
        if head in TASKERS:
            sure = not NO_TESTS_WORD.search(" ".join(words[1:]))
        else:
            sure = (
                TEST_TOOL.search(head)
                or any(TASK_WORD.match(word) for word in words[1:])
                or any(
                    re.search(TESTS_WORD, name) and not NO_TESTS_WORD.search(name)
                    for name in names
                )
                or self.names_tests(words[1:], place)
            )
        if sure:
            self.doubt(place, kinds, place.cwd)

    def names_tests(self, words: list[str], place: Place) -> bool:
        paths = {placed(place.cwd or "", word) for word in words if "/" in word}
        return any(
            name == path or name.startswith(f"{path}/")
            for names in self.project.tests.values()
            for name in names
            for path in paths - {""}
        )

    def started_by(self, words: list[str], place: Place) -> bool:
        """Follow each test command that stands behind a tool, less the names that the tool installs."""
        if (SETUP_WORDS - {"ci"}) & {*words[1:3]} and not {"run", "exec", "--"} & {
            *words
        }:
            return True
        found = False
        for at in range(1, len(words)):
            first = (words[at].split() or [""])[0]
            if first != words[at] and tool_name(first) in STARTERS:
                self.script_text(words[at], place, named=False)
            elif tool_name(first) in STARTERS or self.is_script(first, place):
                self.command(words[at:], place)
            else:
                continue
            found = True
        return found

    def is_script(self, word: str, place: Place) -> bool:
        return "/" in word and placed(place.cwd or "", word) in self.project.texts

    def shell(self, _: str, words: list[str], place: Place) -> None:
        at = 0
        while at < len(words) and words[at].startswith(("-", "+")):
            word = words[at]
            after = at + 1 + ("o" in word and not word.startswith("--"))
            if "c" in word and not word.startswith("--"):
                self.script_text(" ".join(words[after : after + 1]), place, named=False)
                return
            at = after
        if at < len(words):
            if unclear(words[at]):
                self.doubt(place, folder=place.cwd)
            self.file(words[at], words[at + 1 :], place)

    def program_call(self, head: str, words: list[str], place: Place) -> None:
        """Follow the module, the file or the own test mode that an interpreter starts."""
        python = head.startswith("python")
        if "--test" in words and not python:
            self.runner("node", words, place)
            return
        at = 0
        while at < len(words) and words[at].startswith("-"):
            if python and words[at] == "-m":
                self.command(words[at + 1 :], place)
                return
            if python and words[at] == "-c":
                return
            at += 2 if words[at] in PROGRAM_FLAGS else 1
        if at == len(words):
            return
        name, rest = words[at], words[at + 1 :]
        parts = [part.removeprefix("@") for part in PurePosixPath(name).parts]
        package = next((one for one in parts if one in RUNNERS), None)
        if name.endswith(("manage.py", "setup.py")) and "test" in rest:
            self.doubt(place, [PY], place.cwd)
        elif package and "node_modules" in parts:
            self.command([package, *rest], place)
        elif unclear(name):
            self.doubt(place, [PY if python else JS], place.cwd)
        elif not self.file(name, rest, place):
            self.unknown_tool([name], place)

    def file(self, word: str, words: list[str], place: Place) -> bool:
        """Follow a file of the project: a test file, a shell script or a program that names a test runner."""
        name = placed(place.cwd or "", word)
        text = self.project.texts.get(name)
        if text is None:
            if made := word.rpartition("/")[2] in self.written:
                self.doubt(place, folder=place.cwd)
            return made
        if any(name in names for names in self.project.tests.values()):
            self.take(Picked({name}), place)
            return True
        if name.startswith(UNOWNED) or ("/" not in word and "." not in word):
            return name.startswith(UNOWNED)
        if not self.entered(place, "file", name, *words):
            return True
        inner = replace(place, source=name)
        if name.endswith((".sh", ".bash")) or SHELL_LINE.match(text):
            values = {**place.values, **given_words(words)}
            self.script_text(
                script_folders(text, folder_of(name)), replace(inner, values=values)
            )
        elif kinds := [
            kind for kind, runs in PROGRAM_RUNS.items() if runs.search(text)
        ]:
            self.doubt(replace(inner, text=name), kinds)
        self.active.pop()
        return True

    def package_tool(self, head: str, words: list[str], place: Place) -> None:
        call = package_call(head, words)
        if place.cwd is not None and call.folder:
            place = replace(place, cwd=placed(place.cwd, call.folder))
        if not call.words:
            self.lifecycle(words, place)
            return
        rest = call.words[1:]
        name = call.script or call.words[0]

        def start(inner: Place) -> None:
            if call.script is None:
                if name == "test" and head == "bun":
                    self.runner("bun test", rest, inner)
                else:
                    self.command(call.words, inner)
            elif call.every is None or unclear(name):
                self.package_script(name, rest, inner)
            elif name in self.packages.get(inner.cwd or "", {}):
                self.script(inner.cwd or "", name, rest, inner)
            elif head in {"pnpm", "yarn"} and not call.named:
                self.command(call.words, inner)

        if call.every is None:
            start(place)
        else:
            self.in_packages(call.every, place, start)

    def lifecycle(self, words: list[str], place: Place) -> None:
        """The scripts that a package tool starts itself around an install, a publish or a version."""
        word = next((one for one in words if not one.startswith("-")), "install")
        for name in LIFECYCLE.get(word, ()):
            self.script(place.cwd or "", name, [], place)

    def in_packages(
        self, filters: list[str], place: Place, start: Callable[[Place], None]
    ) -> None:
        """Start a command in each package that the filters name; with a filter that names none, it may run in any."""
        folders = self.selected(filters)
        before = self.doubtful
        self.doubtful = before or not folders
        for folder in folders or self.packages:
            start(replace(place, cwd=folder))
        self.doubtful = before

    def package_script(self, name: str, words: list[str], place: Place) -> None:
        if place.cwd is None:
            self.doubt(place)
            return
        folder = place.cwd
        while folder and folder not in self.packages:
            folder = folder_of(folder)
        scripts = self.packages.get(folder, {})
        if unclear(name):
            before, self.doubtful = self.doubtful, True
            for each in scripts:
                self.script(folder, each, [], place, shown=place)
            self.doubtful = before
        elif name in scripts:
            self.script(folder, name, words, place)
        elif name not in NO_SCRIPT and not self.file(name, words, place):
            self.command([name, *words], place)

    def script(
        self,
        folder: str,
        name: str,
        words: list[str],
        place: Place,
        shown: Place | None = None,
    ) -> None:
        """Follow a package script with its `pre` and `post` scripts; `shown` keeps the text of a command that may start it."""
        scripts = self.packages.get(folder, {})
        if name not in scripts or not self.entered(
            place, "script", folder, name, *words
        ):
            return
        inner = replace(place, cwd=folder, source=join(folder, "package.json"))
        for each in (f"pre{name}", name, f"post{name}"):
            if text := scripts.get(each):
                self.started.add((folder, each))
                text = " ".join([text, *map(quoted, words if each == name else [])])
                self.script_text(
                    text,
                    replace(shown, cwd=folder) if shown else inner,
                    named=shown is None,
                )
        self.active.pop()

    def selected(self, filters: list[str]) -> list[str]:
        """The package folders that the workspace filters name, with the packages that `...` adds; every one when a filter is not understood."""
        names = [one.strip(".^") if "..." in one else one for one in filters]
        if not names or any(
            one.startswith(("!", "[", "{")) or unclear(one) for one in names
        ):
            return [folder for folder in self.packages if folder] or [""]
        found: dict[str, None] = {}
        for one, name in zip(filters, names, strict=True):
            near = {
                folder
                for folder in self.packages
                if fnmatchcase(self.package_name(folder), name)
                or fnmatchcase(folder, name.removeprefix("./").rstrip("/"))
                or folder.rpartition("/")[2] == name
            }
            if one.endswith("..."):
                near |= self.linked(near, self.needs())
            if one.startswith("..."):
                near |= self.linked(near, self.needs(back=True))
            found |= dict.fromkeys(sorted(near))
        return [*found]

    def needs(self, *, back: bool = False) -> dict[str, set[str]]:
        """The packages of the project that each one depends on, or with `back` those that depend on it."""
        folders = {self.package_name(folder): folder for folder in self.packages}
        found: dict[str, set[str]] = {folder: set() for folder in self.packages}
        for folder in self.packages:
            manifest = self.project.settings.read(join(folder, "package.json"))
            for kind in ("dependencies", "devDependencies", "peerDependencies"):
                listed = get(manifest, kind)
                for name in listed if isinstance(listed, dict) else ():
                    if other := folders.get(str(name)):
                        first, second = (other, folder) if back else (folder, other)
                        found[first].add(second)
        return found

    @staticmethod
    def linked(start: set[str], needs: dict[str, set[str]]) -> set[str]:
        found, queue = set(start), [*start]
        while queue:
            new = needs[queue.pop()] - found
            found |= new
            queue += new
        return found

    def package_name(self, folder: str) -> str:
        manifest = self.project.settings.read(join(folder, "package.json"))
        return str(manifest.get("name", "")) if isinstance(manifest, dict) else ""

    def scripts_named(self, _: str, words: list[str], place: Place) -> None:
        """Script names, name patterns and whole commands, as the script runners take them."""
        scripts = self.packages.get(place.cwd or "", {})
        for word in words:
            name = word.removeprefix("npm:").split(" ")[0]
            pattern = name.replace("**", "*")
            found = [one for one in scripts if fnmatchcase(one, pattern)]
            for each in found:
                self.script(place.cwd or "", each, [], place)
            if not found and " " in word:
                self.script_text(word, place, named=False)
            elif not found and unclear(word):
                self.package_script(word, [], place)

    def tasks(self, head: str, words: list[str], place: Place) -> None:
        """A task tool starts the script of a task in each package, less the packages that a filter leaves out."""
        flags = {"--filter", "-F", "--scope"}
        filters = [
            word.partition("=")[2] for word in words if word.partition("=")[0] in flags
        ]
        filters = [one for one in filters if one]
        filters += [after for word, after in pairwise(words) if word in flags]
        free = [
            part
            for before, word in zip(["", *words], words, strict=False)
            if not word.startswith("-") and before not in flags
            for part in word.split(",")
        ]
        if head == "lerna" and free[:1] == ["exec"]:
            rest = words[words.index("--") + 1 :] if "--" in words else free[1:]
            self.in_packages(filters, place, lambda inner: self.command(rest, inner))
            return
        if any(map(unclear, free)) and not NO_TESTS_WORD.search(" ".join(free)):
            self.doubt(place, [JS])
        settings = self.project.settings.read("turbo.json") if head == "turbo" else None
        for each in free:
            package, _, name = each.rpartition("#")

            def start(inner: Place, name: str = name) -> None:
                folders = [inner.cwd or ""]
                for folder, script in turbo_needs(
                    settings, name, folders, [*self.packages]
                ):
                    self.script(folder, script, [], replace(inner, cwd=folder))

            self.in_packages([package] if package else filters, place, start)

    def make(self, head: str, words: list[str], place: Place) -> None:
        from e2e_workflow_scope import _MAKE_OPTS, _parse_make_call

        folder, file, targets = _parse_make_call(head, words, place.cwd or "")
        names = (file,) if file else _MAKE_OPTS[head][4]
        found = (placed(folder, one) for one in names)
        name = next((path for path in found if path in self.project.texts), None)
        if name is None:
            return
        inner = replace(place, cwd=folder, source=name)
        asked = [word for word in words if word in targets]
        text = task_text(self.project.texts, name)
        values = None
        if head == "just":
            text = just_text(text, plain=len(asked) < 2)
            asked = asked[:1] if "/" in "".join(asked[1:2]) else asked
        else:
            given = [word for word in words if ENV_ASSIGN.match(word)]
            values = make_values(text, dict(word.split("=", 1) for word in given))
            outer = {name: one for name, one in place.values.items() if name in values}
            both = {name: (*values[name], *one) for name, one in outer.items() if one}
            values |= {name: tuple(dict.fromkeys(one)) for name, one in both.items()}
            inner = replace(inner, values={**place.values, **values})
        recipe = make_recipe(text, asked, values)
        if recipe is None or any(map(unclear, asked)):
            if not NO_TESTS_WORD.search(" ".join(asked)):
                self.doubt(place, folder=folder)
        elif self.entered(inner, head, name, *asked):
            self.script_text(recipe, inner)
            self.active.pop()

    def deno_task(self, words: list[str], place: Place) -> None:
        folder = place.cwd or ""
        name = self.project.settings.first(folder, ("deno",)) or join(
            folder, "deno.jsonc"
        )
        found = (
            self.project.settings.read(name) if name in self.project.texts else EMPTY
        )
        self.listed_task(found, words[:1], words[1:], replace(place, source=name))

    def mise_task(self, words: list[str], place: Place) -> None:
        import tomllib

        if words[:1] in (["run"], ["r"]):
            words = words[1:]
        elif words[:1] and words[0] in {"exec", "x", *SETUP_WORDS}:
            return
        for name in (
            "mise.toml",
            ".mise.toml",
            "mise/config.toml",
            ".config/mise.toml",
        ):
            try:
                found = tomllib.loads(self.project.texts.get(name, ""))
            except tomllib.TOMLDecodeError:
                continue
            if words and words[0] in (found.get("tasks") or {}):
                inner = replace(place, source=name)
                self.listed_task(found, words[:1], words[1:], inner)
                return
        for folder in ("mise-tasks", ".mise/tasks", ".mise-tasks", "mise/tasks"):
            path = join(folder, "/".join(words[:1]).replace(":", "/"))
            if words and any(name.startswith(path) for name in self.project.texts):
                self.doubt(place)

    def listed_task(
        self, settings: object, names: list[str], words: list[str], place: Place
    ) -> None:
        """Follow a task of a settings file: its text, its list of texts and the tasks that it needs."""
        tasks = settings.get("tasks") if isinstance(settings, dict) else None
        task = tasks.get(names[0]) if isinstance(tasks, dict) and names else None
        if task is None or not self.entered(
            place, "task", place.source, *names, *words
        ):
            return
        parts = task if isinstance(task, dict) else {"run": task}
        for text in words_of(
            parts.get("command") or parts.get("run") or parts.get("exec")
        ):
            self.script_text(" ".join([text, *map(quoted, words)]), place)
        for need in words_of(parts.get("depends") or parts.get("dependencies")):
            self.listed_task(settings, [need], [], place)
        self.active.pop()

    def melos(self, words: list[str], place: Place) -> None:
        """Melos runs a script of its settings, or a command in each Dart package."""
        folders = [
            folder_of(name)
            for name in self.project.texts
            if PurePosixPath(name).name == "pubspec.yaml"
        ]
        if words[:1] == ["exec"]:
            inner = words[words.index("--") + 1 :] if "--" in words else words[1:]
            text = " ".join(map(quoted, inner)) if len(inner) > 1 else "".join(inner)
            for folder in folders:
                self.script_text(
                    text,
                    replace(place, cwd=folder),
                    named=False,
                )
            return
        import yaml

        try:
            found = yaml.safe_load(self.project.texts.get("melos.yaml", "")) or {}
            package = yaml.safe_load(self.project.texts.get("pubspec.yaml", "")) or {}
            found = {**(package.get("melos") or {}), **found}
        except (yaml.YAMLError, AttributeError, TypeError):
            return
        name = next(
            (word for word in words if word != "run" and not word.startswith("-")), ""
        )
        script = (found.get("scripts") or {}).get(name)
        texts = script if isinstance(script, dict) else {"run": script}
        inner = replace(place, source="melos.yaml")
        self.script_text(" ".join(words_of(texts.get("run"))), inner)
        for text in words_of(texts.get("exec")):
            for folder in folders:
                self.script_text(text, replace(inner, cwd=folder))
