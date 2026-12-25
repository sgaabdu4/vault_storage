"""Which test files a test command selects, read from its arguments and its settings file. Nothing is started."""

import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from suite_settings import (
    EMPTY,
    UNKNOWN,
    Settings,
    Unknown,
    folder_of,
    get,
    glob_regex,
    join,
    word_set,
)

# The place of the repository in an absolute path, as a settings file or a shell variable gives it.
ROOT = "/repo"
JS, PY, DART = "JavaScript", "Python", "Dart"
KINDS = {
    JS: re.compile(
        r"[._](?:spec|test)\.[cm]?[jt]sx?$|(?:^|/)__tests__/.*(?<!\.d)\.[cm]?[jt]sx?$"
    ),
    PY: re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$"),
    DART: re.compile(r"_test\.dart$"),
}
PLAYWRIGHT_MATCH = "**/*.@(spec|test).?(c|m)[jt]s?(x)"
VITEST_MATCH = "**/*.{test,spec}.?(c|m)[jt]s?(x)"
JEST_MATCH = [
    "**/__tests__/**/*.?([mc])[jt]s?(x)",
    "**/?(*.)+(spec|test).?([mc])[jt]s?(x)",
]
NODE_MATCH = [
    f"**/{name}.?(c|m)[jt]s" for name in ("{*.,*-,*_,}test", "test-*", "test/**/*")
]
SLASHED = re.compile(r"/.*/[a-z]*")
USED_VARIABLE = re.compile(r"\$[({]?(\w+)")
SCRIPT_FILE = re.compile(
    r"(?:^|/)(?:package\.json|[^/]*\.(?:sh|bash|mk|toml|ya?ml)|[^/.]+)$"
)
BUN_NAME = re.compile(r"[._](?:test|spec)\.[^./]+$")
DENO_MATCH = ["**/{*_,*.,}test.?(m)[jt]s?(x)", "**/__tests__/**/*.?(m)[jt]s?(x)"]
PYTEST_SKIPPED = (
    "*.egg",
    ".*",
    "_darcs",
    "build",
    "CVS",
    "dist",
    "node_modules",
    "venv",
)
CONFTEST_HOOK = re.compile(r"\b(?:collect_ignore|pytest_ignore_collect)")
PLACE = re.compile(r"(?::\d+){1,2}$")

PLAYWRIGHT_VALUES = word_set(
    "-c --config --add-reporter --browser -g --grep -G -gv --grep-invert --global-timeout -j --workers --last-failed-file --max-failures --output --repeat-each --reporter --retries --run-agents --shard --test-list --test-list-invert --timeout --trace --tsconfig --ui-host --ui-port --update-source-method --name"
)
VITEST_VALUES = word_set(
    "-c --config -r --root --dir -t --testNamePattern --reporter --outputFile --mode --pool --environment --exclude --project --shard --maxWorkers --minWorkers --testTimeout --hookTimeout --teardownTimeout --bail --retry --slowTestThreshold --maxConcurrency --sequence.seed --tagsFilter --configLoader --workspace --browser.name"
)
JEST_VALUES = word_set(
    "-c --config --rootDir -t --testNamePattern -w --maxWorkers --shard --changedSince --filter --globals --testTimeout --outputFile --preset --testRunner --testEnvironment --coverageDirectory --coverageProvider --maxConcurrency --workerIdleMemoryLimit --seed --cacheDirectory --transform --resolver --testResultsProcessor --testSequencer --env --globalSetup --globalTeardown"
)
JEST_LISTS = word_set(
    "--projects --selectProjects --ignoreProjects --roots --testMatch --testRegex --testPathPatterns --testPathPattern --testPathIgnorePatterns --reporters --coverageReporters --collectCoverageFrom --setupFiles --setupFilesAfterEnv --moduleDirectories --modulePathIgnorePatterns --coveragePathIgnorePatterns --watchPathIgnorePatterns"
)
BUN_VALUES = word_set(
    "--timeout --rerun-each --retry --seed --coverage-reporter --coverage-dir --bail -t --test-name-pattern --reporter --reporter-outfile --max-concurrency --path-ignore-patterns --shard --timings --parallel-delay --preload -r --config -c --env-file --cwd --define -d --loader -l --conditions --tsconfig-override"
)
NODE_VALUES = word_set(
    "--import --require -r --loader --experimental-loader --test-reporter --test-reporter-destination --test-name-pattern --test-skip-pattern --test-concurrency --test-timeout --test-shard --env-file --conditions -C --test-isolation --test-global-setup"
)
DENO_VALUES = word_set(
    "-c --config --filter --reporter --junit-path --lock --import-map --location --v8-flags --seed --ignore"
)
PYTEST_VALUES = word_set(
    "-k -m -c -o -n -p -r -W --cov --cov-report --cov-config --cov-fail-under --cov-context --rootdir --confcutdir --junitxml --junit-xml --basetemp --maxfail --dist --tx --durations --durations-min --tb --ignore --ignore-glob --deselect --timeout --override-ini --config-file --browser --html --reruns --color --capture --import-mode --base-url --device --output --tracing --video --screenshot --numprocesses --maxprocesses --splits --group --ds --log-level --log-file --log-cli-level --alluredir"
)
UNITTEST_VALUES = word_set(
    "-s --start-directory -p --pattern -t --top-level-directory -k"
)
FLUTTER_VALUES = word_set(
    "-n --name -N --plain-name -t --tags -x --exclude-tags -j --concurrency -r --reporter --file-reporter --coverage-path --coverage-package --timeout --total-shards --shard-index --test-randomize-ordering-seed -d --device-id --flavor --dart-define --dart-define-from-file --driver --target --browser-name --platform -p --preset -P --compiler -c --config-path"
)


def unclear(word: str) -> bool:
    return "$" in word or "`" in word


@dataclass
class Picked:
    """The test files that a command runs, and those that it may run."""

    sure: set[str] = field(default_factory=set)
    maybe: set[str] = field(default_factory=set)

    def doubted(self) -> "Picked":
        return Picked(set(), self.sure | self.maybe)

    def __or__(self, other: "Picked") -> "Picked":
        return Picked(self.sure | other.sure, self.maybe | other.maybe)


@dataclass
class Project:
    """The listed files of the repository and its test files of each kind."""

    root: Path
    texts: Mapping[str, str]
    tests: dict[str, list[str]]
    settings: Settings
    named: dict[str, list[str]] = field(default_factory=dict)
    places: list[str] = field(init=False)
    variables: set[str] = field(init=False)

    def __post_init__(self) -> None:
        """List each file and folder, and each variable that a script or a task file names."""
        folders = {folder_of(name) for name in self.texts}
        parents = {str(one) for name in folders for one in PurePosixPath(name).parents}
        self.places = sorted({*self.texts, *folders, *parents} - {".", ""})
        self.variables = {
            found[1]
            for name, text in self.texts.items()
            if SCRIPT_FILE.search(name)
            for found in USED_VARIABLE.finditer(text)
        }

    def below(self, kind: str, folder: str | None) -> set[str]:
        """The test files of a kind below a folder; None is a folder that the text does not show."""
        names = self.tests.get(kind, [])
        return {name for name in names if folder is None or inside(name, folder)}


@dataclass
class Run:
    """One test command: its arguments, its folder and the project."""

    words: list[str]
    cwd: str
    project: Project

    def parsed(
        self, values: frozenset[str], lists: frozenset[str] = frozenset()
    ) -> tuple[list[str], dict[str, list[str]]]:
        """The free arguments and the options; a value that follows an option in `values` is no free argument."""
        free: list[str] = []
        options: dict[str, list[str]] = {}
        at = 0
        while at < len(self.words):
            word = self.words[at]
            at += 1
            if word == "--":
                return [*free, *self.words[at:]], options
            if not word.startswith("-") or word == "-":
                free.append(word)
                continue
            name, given, value = word.partition("=")
            found = options.setdefault(name, [])
            if given:
                found.append(value)
            elif name in lists:
                while at < len(self.words) and not self.words[at].startswith("-"):
                    found.append(self.words[at])
                    at += 1
            elif name in values and at < len(self.words):
                found.append(self.words[at])
                at += 1
        return free, options


def inside(name: str, folder: str) -> bool:
    return not folder or name == folder or name.startswith(f"{folder}/")


def placed(folder: str, path: str) -> str:
    """The repository path of an argument; an absolute path starts at ROOT."""
    if path == ROOT or path.startswith(f"{ROOT}/"):
        return join("", path.removeprefix(ROOT).lstrip("/") or ".")
    return join(folder, path)


def listed(value: object) -> list[object]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def matcher(
    pattern: object, base: str, *, any_case: bool = False
) -> Callable[[str], bool] | None:
    """A test of a repository path against a pattern below `base`, or None when the pattern is not known."""
    if isinstance(pattern, re.Pattern):
        return lambda name: pattern.search(f"{ROOT}/{name}") is not None
    if not isinstance(pattern, str) or unclear(pattern):
        return None
    pattern = pattern.removeprefix(f"{ROOT}/").removeprefix("./")
    while pattern.startswith("../"):
        pattern, base = pattern[3:], str(PurePosixPath(base).parent)
    if (text := glob_regex(pattern)) is None:
        return None
    base = "" if base == "." else base
    prefix = re.escape(f"{base}/") if base else ""
    try:
        compiled = re.compile(prefix + text, re.IGNORECASE if any_case else 0)
    except re.error:
        return None
    return lambda name: compiled.fullmatch(name) is not None


def matching(
    names: Iterable[str],
    patterns: list[object],
    base: str,
    *,
    any_case: bool = False,
) -> Picked:
    """The names that a pattern takes; a pattern that is not known may take every other name."""
    names = set(names)
    negated = [
        one[1:]
        for one in patterns
        if isinstance(one, str) and one[:1] == "!" and one[1:2] != "("
    ]
    tests = [
        matcher(one, base, any_case=any_case)
        for one in patterns
        if not negated or not isinstance(one, str) or one[1:] not in negated
    ]
    sure = {name for name in names if any(test and test(name) for test in tests)}
    picked = Picked(sure, names - sure if None in tests else set())
    return without(picked, [*negated], base) if negated else picked


def without(picked: Picked, patterns: list[object], base: str) -> Picked:
    """The picked files less those that an ignore pattern takes; an unknown pattern may take each of them."""
    dropped = matching(picked.sure | picked.maybe, patterns, base, any_case=False)
    kept = Picked(picked.sure - dropped.sure, picked.maybe - dropped.sure)
    return kept.doubted() if dropped.maybe else kept


def filtered(
    picked: Picked, words: list[str], test: Callable[[str, str], bool]
) -> Picked:
    """The picked files that a free argument names; an unclear argument may name each of them."""
    if not words:
        return picked
    clear = [word for word in words if not unclear(word)]
    whole = {word.removeprefix(f"{ROOT}/") for word in clear if word.startswith(ROOT)}
    whole &= picked.sure | picked.maybe
    rest = [word for word in clear if word.removeprefix(f"{ROOT}/") not in whole]

    def named_by(name: str) -> bool:
        return name in whole or any(test(word, name) for word in rest)

    named = Picked(
        {name for name in picked.sure if named_by(name)},
        {name for name in picked.maybe if named_by(name)},
    )
    return named if len(clear) == len(words) else named | picked.doubted()


def word_pattern(body: str) -> re.Pattern[str]:
    try:
        return re.compile(body, re.IGNORECASE)
    except re.error:
        return re.compile(re.escape(body))


def regex_names(word: str, name: str) -> bool:
    body = word[1:].rpartition("/")[0] if SLASHED.fullmatch(word) else word
    return word_pattern(body).search(f"{ROOT}/{name}") is not None


def path_names(cwd: str) -> Callable[[str, str], bool]:
    return lambda word, name: inside(name, placed(cwd, word))


def any_of(options: Mapping[str, list[str]], *names: str) -> list[str]:
    return [value for name in names for value in options.get(name, [])]


def settings_of(
    run: Run, given: list[str], folder: str, stems: tuple[str, ...]
) -> tuple[object, str]:
    """The settings of a command and the folder of its file: the named file, else the first default one; an empty object when there is none."""
    if given and unclear(given[-1]):
        return UNKNOWN, folder
    name = placed(folder, given[-1]) if given else None
    if name is not None and name not in run.project.texts:
        folder, name = name, None
    name = name or run.project.settings.first(folder, stems)
    if name is None:
        return (EMPTY if not given or folder else UNKNOWN), folder
    return run.project.settings.read(name), folder_of(name)


def playwright(run: Run) -> Picked:
    free, options = run.parsed(PLAYWRIGHT_VALUES, frozenset({"--project"}))
    if free[:1] != ["test"] or "--list" in options:
        return Picked()
    given = any_of(options, "-c", "--config")
    config, base = settings_of(run, given, run.cwd, ("playwright.config",))
    every = run.project.below(JS, base)
    projects = get(config, "projects")
    if isinstance(config, Unknown) or isinstance(projects, Unknown):
        picked, first = Picked(set(), every), Picked()
    else:
        wanted = options.get("--project", [])
        items = listed(projects) or [{}]
        chosen, needed = playwright_projects(items, wanted)
        picked, first = (
            union(playwright_files(run, config, base, item) for item in group)
            for group in (chosen, needed)
        )
        picked = picked.doubted() if any(map(unclear, wanted)) else picked
    words = [PLACE.sub("", word) for word in free[1:]]
    picked = filtered(picked, words, regex_names)
    if options.keys() & {
        "-g",
        "--grep",
        "--only-changed",
        "--last-failed",
        "--test-list",
    }:
        picked = picked.doubted()
    return picked | first


def union(parts: Iterable[Picked]) -> Picked:
    found = Picked()
    for part in parts:
        found |= part
    return found


def playwright_projects(
    items: list[object], wanted: list[str]
) -> tuple[list[object], list[object]]:
    """The projects that `--project` names, and the projects that those depend on."""
    names = {id(item): get(item, "name") for item in items}
    chosen = [
        item
        for item in items
        if not wanted
        or any(
            unclear(want)
            or not isinstance(names[id(item)], str)
            or fnmatchcase(str(names[id(item)]).lower(), want.lower())
            for want in wanted
        )
    ]
    needed: list[object] = []
    queue = list(chosen)
    while queue:
        item = queue.pop()
        links = [*listed(get(item, "dependencies")), get(item, "teardown")]
        for other in items:
            if names[id(other)] in links and other not in [*chosen, *needed]:
                needed.append(other)
                queue.append(other)
    return chosen, needed


def playwright_files(run: Run, config: object, base: str, item: object) -> Picked:
    def setting(key: str) -> object:
        own = get(item, key)
        return get(config, key) if own is None else own

    folder = setting("testDir")
    known = folder is None or (isinstance(folder, str) and not unclear(folder))
    below = placed(base, folder) if known and isinstance(folder, str) else base
    names = run.project.below(JS, below)
    match, ignore = listed(setting("testMatch")), listed(setting("testIgnore"))
    picked = matching(names, anywhere(match or [PLAYWRIGHT_MATCH]), "", any_case=True)
    picked = without(picked, anywhere(ignore), "")
    return picked if known else picked.doubted()


def anywhere(patterns: list[object]) -> list[object]:
    """Playwright reads a text pattern at any depth."""
    return [
        f"**/{pattern.removeprefix('**/')}" if isinstance(pattern, str) else pattern
        for pattern in patterns
    ]


VITEST_COMMANDS = frozenset({"run", "watch", "dev", "related"})


def vitest(run: Run) -> Picked:
    free, options = run.parsed(VITEST_VALUES)
    if free[:1] and free[0] in {"list", "bench", "init"}:
        return Picked()
    root = placed(run.cwd, (any_of(options, "-r", "--root") or ["."])[-1])
    given = any_of(options, "-c", "--config")
    config, _ = settings_of(run, given, root, ("vitest.config", "vite.config"))
    space = run.project.settings.first(root, ("vitest.workspace", "vitest.projects"))
    projects = get(config, "test", "projects")
    if projects is None and space:
        projects = run.project.settings.read(space)
    if projects is None:
        projects = get(config, "test", "workspace")
    folder = placed(run.cwd, options["--dir"][-1]) if options.get("--dir") else None
    extra: list[object] = [*options.get("--exclude", [])]
    if isinstance(projects, Unknown) or unclear(root):
        picked = Picked(set(), run.project.below(JS, None if unclear(root) else root))
    elif projects is None:
        picked = vitest_files(run, config, root, folder, extra)
    else:
        parts = (vitest_project(run, config, item, root) for item in listed(projects))
        picked = union(parts)
        picked = picked.doubted() if "--project" in options else picked
    words = free[1:] if free[:1] and free[0] in VITEST_COMMANDS else free
    picked = filtered(
        picked, words, lambda word, name: vitest_names(run.cwd, word, name)
    )
    doubt = free[:1] == ["related"] or options.keys() & {
        "-t",
        "--testNamePattern",
        "--changed",
    }
    return picked.doubted() if doubt else picked


def vitest_names(cwd: str, word: str, name: str) -> bool:
    word = PLACE.sub("", word)
    return word in name or placed(cwd, word) in name


def vitest_files(
    run: Run, config: object, root: str, folder: str | None, extra: list[object]
) -> Picked:
    own = get(config, "test", "root") or get(config, "root")
    root = placed(root, own) if isinstance(own, str) and own != "." else root
    given = get(config, "test", "dir")
    if folder is None and isinstance(given, str):
        folder = placed(root, given)
    folder = root if folder is None else folder
    include = listed(get(config, "test", "include")) or [VITEST_MATCH]
    exclude = [*listed(get(config, "test", "exclude")), *extra]
    names = run.project.below(JS, "" if climbs(include) else folder)
    picked = without(matching(names, include, folder), exclude, folder)
    return (
        picked.doubted()
        if isinstance(own, Unknown) or isinstance(given, Unknown)
        else picked
    )


def climbs(patterns: list[object]) -> bool:
    return any(isinstance(one, str) and one.startswith("../") for one in patterns)


def vitest_project(run: Run, config: object, item: object, root: str) -> Picked:
    """The files of one entry of `projects`: a folder or settings file by pattern, or settings in place."""
    if isinstance(item, str) and not item.startswith("!"):
        test = matcher(item.rstrip("/"), root)
        if test is None:
            return Picked(set(), run.project.below(JS, root))
        return union(
            vitest_files(
                run,
                run.project.settings.read(name) if name else EMPTY,
                folder,
                None,
                [],
            )
            for folder, name in vitest_folders(run.project, test)
        )
    if isinstance(item, str):
        return Picked()
    if isinstance(item, dict):
        above = get(item, "extends")
        base = config if above is True else EMPTY
        if isinstance(above, str):
            base = run.project.settings.read(join(root, above))
        own, common = get(item, "test"), get(base, "test")
        shared = (
            {key: value for key, value in common.items() if key != "projects"}
            if isinstance(common, dict)
            else {}
        )
        if isinstance(base, Unknown) and get(own, "include") is None:
            return Picked(set(), run.project.below(JS, root))
        joined = {**item, "test": {**shared, **own}} if isinstance(own, dict) else item
        return vitest_files(run, joined, root, None, [])
    return Picked(set(), run.project.below(JS, root))


def vitest_folders(
    project: Project, test: Callable[[str], bool]
) -> Iterable[tuple[str, str | None]]:
    folders = {
        str(parent)
        for name in project.tests.get(JS, [])
        for parent in PurePosixPath(name).parents
        if test(str(parent))
    }
    for folder in folders:
        yield folder, project.settings.first(folder, ("vitest.config", "vite.config"))
    for name in project.texts:
        if PurePosixPath(name).name.startswith(("vitest.", "vite.")) and test(name):
            yield folder_of(name), name


def jest(run: Run) -> Picked:
    free, options = run.parsed(JEST_VALUES, JEST_LISTS)
    if "--listTests" in options or "--showConfig" in options:
        return Picked()
    given = any_of(options, "-c", "--config")
    config, base = (
        settings_of(run, given, run.cwd, ("jest.config",))
        if given
        else jest_settings(run)
    )
    projects = listed(options.get("--projects") or get(config, "projects"))
    parts = (
        [jest_files(run, config, base, options)]
        if not projects
        else [jest_project(run, item, base, options) for item in projects]
    )
    picked = union(parts)
    if "--runTestsByPath" in options:
        return filtered(picked, free, path_names(run.cwd))
    words = [*free, *any_of(options, "--testPathPatterns", "--testPathPattern")]
    picked = filtered(picked, words, regex_names)
    doubt = {"-t", "--testNamePattern", "-o", "--onlyChanged", "--changedSince"}
    doubt |= {"--findRelatedTests", "--selectProjects", "--ignoreProjects", "--filter"}
    return picked.doubted() if options.keys() & doubt else picked


def jest_settings(run: Run, start: str | None = None) -> tuple[object, str]:
    """Jest looks for its settings from the folder upwards."""
    folder = run.cwd if start is None else start
    while True:
        name = run.project.settings.first(folder, ("jest.config",))
        if name:
            return run.project.settings.read(name), folder
        package = join(folder, "package.json")
        if package in run.project.texts:
            return get(run.project.settings.read(package), "jest") or EMPTY, folder
        if not folder:
            return EMPTY, run.cwd
        folder = folder_of(folder)


def jest_project(
    run: Run, item: object, base: str, options: Mapping[str, list[str]]
) -> Picked:
    if isinstance(item, dict):
        return jest_files(run, item, base, options)
    test = matcher(rooted(item, base), "")
    if test is None:
        return Picked(set(), run.project.below(JS, base))
    names = {
        str(parent)
        for name in run.project.tests.get(JS, [])
        for parent in PurePosixPath(name).parents
    }
    folders = [join("", name) for name in names if test(join("", name))]
    files = [
        name
        for name in run.project.texts
        if name.endswith((".js", ".ts", ".json", ".mjs", ".cjs")) and test(name)
    ]
    found = [jest_settings(run, folder) for folder in folders]
    found += [(run.project.settings.read(name), folder_of(name)) for name in files]
    return union(jest_files(run, config, folder, options) for config, folder in found)


def rooted(pattern: object, base: str) -> object:
    """A Jest pattern with its `<rootDir>` as a repository path."""
    if not isinstance(pattern, str):
        return pattern
    return join(base, pattern.replace("<rootDir>/", "").replace("<rootDir>", "."))


def jest_files(
    run: Run, config: object, base: str, options: Mapping[str, list[str]]
) -> Picked:
    def setting(key: str) -> list[object]:
        return [*options.get(f"--{key}", [])] or listed(get(config, key))

    folder = (setting("rootDir") or ["."])[-1]
    base = placed(base, folder) if isinstance(folder, str) else base
    roots = [rooted(root, base) for root in setting("roots")] or [base]
    names = {
        name
        for root in roots
        for name in run.project.below(JS, root if isinstance(root, str) else base)
    }
    expressions = setting("testRegex")
    patterns: list[object] = [jest_regex(one, base) for one in expressions] or [
        rooted(one, base) if isinstance(one, str) and "<rootDir>" in one else one
        for one in setting("testMatch") or JEST_MATCH
    ]
    ignored = [jest_regex(one, base) for one in setting("testPathIgnorePatterns")]
    picked = without(matching(names, patterns, ""), ignored, "")
    doubt = isinstance(config, Unknown) or any(
        isinstance(root, Unknown) for root in roots
    )
    return picked.doubted() if doubt or isinstance(folder, Unknown) else picked


def jest_regex(value: object, base: str) -> object:
    if not isinstance(value, str):
        return value if isinstance(value, re.Pattern) else UNKNOWN
    try:
        return re.compile(value.replace("<rootDir>", re.escape(join(ROOT, base))))
    except re.error:
        return UNKNOWN


def toml_table(project: Project, name: str, key: str) -> dict[str, object]:
    try:
        found = tomllib.loads(project.texts.get(name, "")).get(key)
    except tomllib.TOMLDecodeError:
        return {}
    return found if isinstance(found, dict) else {}


def shown(names: Iterable[str], folder: str) -> set[str]:
    """The names that a runner finds when it walks a folder and leaves hidden folders out."""
    return {
        name
        for name in names
        if "/." not in f"/{name.removeprefix(f'{folder}/' if folder else '')}"
    }


def bun(run: Run) -> Picked:
    free, options = run.parsed(BUN_VALUES)
    table = toml_table(run.project, join(run.cwd, "bunfig.toml"), "test")
    root = table.get("root")
    folder = placed(run.cwd, root) if isinstance(root, str) else run.cwd
    exact = {placed(run.cwd, word) for word in free if word.startswith((".", "/"))}
    ignored = [
        *listed(table.get("pathIgnorePatterns")),
        *options.get("--path-ignore-patterns", []),
    ]
    picked = without(
        Picked(
            {
                name
                for name in shown(run.project.below(JS, folder), folder)
                if BUN_NAME.search(name) or name in exact
            }
        ),
        ignored,
        run.cwd,
    )

    def names(word: str, name: str) -> bool:
        if word.startswith(("./", "../", "/")):
            return inside(name, placed(run.cwd, word))
        return word in name.removeprefix(f"{run.cwd}/" if run.cwd else "")

    picked = filtered(picked, free, names)
    doubt = options.keys() & {"-t", "--test-name-pattern", "--changed"}
    return picked.doubted() if doubt else picked


def by_pattern(
    run: Run, free: list[str], patterns: list[str], ignored: list[object]
) -> Picked:
    """A runner whose free arguments are files, folders or patterns, with its own patterns for a folder."""
    names = run.project.below(JS, "")
    found = Picked()
    for word in free or ["."]:
        if unclear(word):
            found |= Picked(set(), run.project.below(JS, run.cwd))
            continue
        place = placed(run.cwd, word)
        inner = {name for name in names if name != place and inside(name, place)}
        found |= Picked({place} & names) | matching(inner, [*patterns], place)
        if any(char in word for char in "*?{["):
            found |= matching(names, [word], run.cwd)
    return without(found, ignored, run.cwd)


def node(run: Run) -> Picked:
    free, options = run.parsed(NODE_VALUES)
    if "--test" not in options:
        return Picked()
    picked = by_pattern(run, free, NODE_MATCH, [])
    if not free:
        picked = Picked(shown(picked.sure, run.cwd))
    return picked.doubted() if "--test-name-pattern" in options else picked


def deno(run: Run) -> Picked:
    free, options = run.parsed(DENO_VALUES)
    if free[:1] != ["test"]:
        return Picked()
    name = run.project.settings.first(run.cwd, ("deno",)) or join(run.cwd, "deno.jsonc")
    config = run.project.settings.read(name) if name in run.project.texts else EMPTY
    own = [str(one) for one in listed(get(config, "test", "include"))]
    ignored = [
        f"{str(one).rstrip('/')}{end}"
        for one in [
            *listed(get(config, "test", "exclude")),
            *listed(get(config, "exclude")),
            *",".join(options.get("--ignore", [])).split(","),
        ]
        if one
        for end in ("", "/**")
    ]
    picked = by_pattern(run, free[1:] or own, DENO_MATCH, [*ignored])
    return picked.doubted() if "--filter" in options else picked


def pytest(run: Run) -> Picked:
    from shard_discovery import _addopts_from_table, _string_list, pytest_config

    root = run.project.root.resolve()
    try:
        base, _, table = pytest_config(root / run.cwd)
        added = _addopts_from_table(table)
    except ValueError:
        return Picked(set(), run.project.below(PY, run.cwd))
    home = base.relative_to(root).as_posix() if base.is_relative_to(root) else run.cwd
    home = join("", home)
    both = Run([*added, *run.words], run.cwd, run.project)
    free, options = both.parsed(PYTEST_VALUES)
    if "--collect-only" in options or "--co" in options:
        return Picked()
    given = [word.partition("::")[0] for word in free]
    paths = [
        word
        for word in given
        if unclear(word) or pytest_path(run.project, placed(run.cwd, word))
    ]
    starts = [placed(run.cwd, word) for word in paths if not unclear(word)]
    if not paths:
        tops = _string_list(table.get("testpaths"), []) if home == run.cwd else []
        starts = [name for top in tops for name in spread(run.project, home, top)] or [
            run.cwd
        ]
    patterns = _string_list(table.get("python_files"), ["test_*.py", "*_test.py"])
    skipped = _string_list(table.get("norecursedirs"), [*PYTEST_SKIPPED])
    names = {
        name
        for name in run.project.tests.get(PY, [])
        if any(pytest_takes(name, start, patterns, skipped) for start in starts)
    }
    ignored = [placed(run.cwd, one) for one in options.get("--ignore", [])]
    names = {name for name in names if not any(inside(name, one) for one in ignored)}
    globs = options.get("--ignore-glob", [])
    picked = without(
        Picked(names), [f"{one}{end}" for one in globs for end in ("", "/**")], run.cwd
    )
    if len(starts) < len(paths):
        picked |= Picked(set(), run.project.below(PY, run.cwd))
    return pytest_doubts(run.project, picked, options)


def pytest_doubts(
    project: Project, picked: Picked, options: Mapping[str, list[str]]
) -> Picked:
    """A name filter, a plug-in package or a conftest hook decides what runs, which the text does not show."""
    chosen = [
        word
        for word in any_of(options, "-k", "-m")
        if not word.strip().startswith("not ")
    ]
    if chosen or options.keys() & {
        "--pyargs",
        "--lf",
        "--last-failed",
        "--sw",
        "--stepwise",
    }:
        return picked.doubted()
    hooks = [
        folder_of(name)
        for name, text in project.texts.items()
        if name.rpartition("/")[2] == "conftest.py" and CONFTEST_HOOK.search(text)
    ]
    held = {name for name in picked.sure if any(inside(name, one) for one in hooks)}
    return Picked(picked.sure - held, picked.maybe | held)


def pytest_path(project: Project, path: str) -> bool:
    return not path or path in project.texts or (project.root / path).is_dir()


def pytest_takes(
    name: str, start: str, patterns: list[str], skipped: list[str]
) -> bool:
    if name == start:
        return True
    if not inside(name, start):
        return False
    *folders, base = name.removeprefix(f"{start}/" if start else "").split("/")
    return any(fnmatchcase(base, one) for one in patterns) and not any(
        fnmatchcase(folder, one) for folder in folders for one in skipped
    )


def spread(project: Project, folder: str, word: str) -> list[str]:
    """The listed files and folders that a shell pattern names, or the word itself when it names none."""
    path = placed(folder, word)
    if not any(char in word for char in "*?["):
        return [path]
    if path not in project.named:
        test = matcher(path.rstrip("/"), "")
        found = [place for place in project.places if test and test(place)]
        project.named[path] = found or [path]
    return project.named[path]


def unittest(run: Run) -> Picked:
    free, options = run.parsed(UNITTEST_VALUES)
    if free and free[0] != "discover":
        paths = {word.replace(".", "/") for word in free} | {*free}
        modules = {f"{path}.py" for path in paths} | paths
        named = (
            {
                name
                for name in run.project.below(PY, run.cwd)
                if any(
                    inside(
                        name.removesuffix(".py"),
                        placed(run.cwd, one.removesuffix(".py")),
                    )
                    for one in modules
                )
            }
            if not any(map(unclear, free))
            else set()
        )
        return Picked(named) if named else Picked(set(), run.project.below(PY, run.cwd))
    start = (any_of(options, "-s", "--start-directory") or free[1:2] or ["."])[-1]
    pattern = (any_of(options, "-p", "--pattern") or free[2:3] or ["test*.py"])[-1]
    if unclear(start) or unclear(pattern):
        return Picked(set(), run.project.below(PY, run.cwd))
    folder = placed(run.cwd, start)
    names = {
        name
        for name in run.project.below(PY, folder)
        if fnmatchcase(PurePosixPath(name).name, pattern)
        and all(
            join(str(parent), "__init__.py") in run.project.texts
            for parent in PurePosixPath(name).parents
            if inside(str(parent), folder) and str(parent) not in {folder, "."}
        )
    }
    return Picked(names).doubted() if "-k" in options else Picked(names)


def flutter(run: Run) -> Picked:
    free, options = run.parsed(FLUTTER_VALUES)
    if free[:1] == ["drive"]:
        free = ["test", *any_of(options, "-t", "--target")]
        options.clear()
    if free[:1] != ["test"] or "-h" in options:
        return Picked()
    folders = [str(one) for one in listed(dart_paths(run))] or ["test"]
    found = Picked()
    for word in free[1:] or folders:
        if unclear(word):
            found |= Picked(set(), run.project.below(DART, run.cwd))
            continue
        for place in spread(run.project, run.cwd, word.partition("?")[0]):
            found |= Picked(run.project.below(DART, place))
    named = {"-n", "--name", "-N", "--plain-name", "-t", "--tags"}
    return found.doubted() if options.keys() & named else found


def dart_paths(run: Run) -> object:
    text = run.project.texts.get(join(run.cwd, "dart_test.yaml"), "")
    if "paths" not in text:
        return None
    import yaml

    try:
        return get(yaml.safe_load(text), "paths")
    except yaml.YAMLError:
        return None


def anything(kind: str, word: str = "") -> Callable[[Run], Picked]:
    """A runner whose selection this reader does not know: every test file of its kind below its folder may run."""

    def runner(run: Run) -> Picked:
        named = not word or any(re.search(word, one) for one in run.words)
        return Picked(set(), run.project.below(kind, run.cwd) if named else set())

    return runner


TESTS_WORD = r"(?<![a-z])(?:tests?|e2e|specs?|unit|integration)(?![a-z])|^(?:check|verify|validate|ci)(?::(?:all|ci|full))?$|\$"
RUNNERS: dict[str, tuple[str, Callable[[Run], Picked]]] = {
    "playwright": (JS, playwright),
    "vitest": (JS, vitest),
    "jest": (JS, jest),
    "bun test": (JS, bun),
    "node": (JS, node),
    "deno": (JS, deno),
    "pytest": (PY, pytest),
    "py.test": (PY, pytest),
    "unittest": (PY, unittest),
    "flutter": (DART, flutter),
    "dart": (DART, flutter),
    **{
        name: (JS, anything(JS))
        for name in (
            "uvu",
            "qunit",
            "testem",
            "stryker",
            "jasmine-ts",
            "electron-mocha",
            "codeceptjs",
            "mocha",
            "ava",
            "tap",
            "wdio",
            "testcafe",
            "karma",
            "jasmine",
        )
    },
    **{
        name: (JS, anything(JS, TESTS_WORD))
        for name in (
            "ng",
            "react-scripts",
            "craco",
            "nx",
            "detox",
            "vue-cli-service",
            "lage",
            "moon",
        )
    },
    "cypress": (JS, anything(JS, r"^(?:run|open)$")),
    **{name: (PY, anything(PY)) for name in ("tox", "nox", "nose2", "ward")},
    **{
        name: (PY, anything(PY, TESTS_WORD))
        for name in ("hatch", "django-admin", "manage.py")
    },
    **{name: (DART, anything(DART, TESTS_WORD)) for name in ("very_good", "patrol")},
}
