"""HE-TEST-RUNS: refuses a test file that no CI file and no gate runs, and names the nearest suite that can take it."""

import json
import posixpath
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath

from ci_cache import workflow_parts
from e2e_ports import manifest_scripts
from e2e_workflow_scope import (
    defaults_working_dir,
    job_steps,
    step_working_dir,
)
from local_stack import ci_file
from project_files import UNOWNED
from suite_reach import PROGRAM_RUNS, Walk
from suite_select import (
    DART,
    JS,
    KINDS,
    PLAYWRIGHT_VALUES,
    PY,
    ROOT,
    Project,
    Run,
    any_of,
    placed,
    spread,
    unclear,
)
from suite_settings import Settings, folder_of, join
from suite_shell import (
    ROOT_VARIABLES,
    Place,
    Values,
    either,
    expressions,
    filled,
    with_values,
    words_of,
)
from workflow_shell import ShellSegment

GATES = "hard-eng.gates.json"
HEADER = "HE-TEST-RUNS: A test file that nothing runs proves nothing"
HIT = "is run by no workflow and no gate"
PLAN_HEADER = f"{HEADER}: run each file that this plan cites in a workflow or a gate, or cite a test that runs."
CITED = re.compile(r"([\w./@()\[\]-]+)::")
NO_TESTS = frozenset(
    {"fixtures", "__fixtures__", "testdata", "node_modules", "vendor", "third_party"}
)
HOLDS_TEST = {
    JS: re.compile(
        r"(?i)\b\w*(?:test|describe|suite|scenario)\w*(?:\.\w+)*\s*(?:<[^()]*>\s*)?[(`]|\bit(?:\.\w+)*\s*[(`]"
    ),
    PY: re.compile(r"(?m)^\s*(?:async\s+)?def\s+test|^class\s+Test"),
}
HOLDS_TEST[DART] = HOLDS_TEST[JS]
COMMAND_INPUT = re.compile(r"(?i)(?:command|cmd|run|script)s?$|^publish$")
OTHER_WORK = re.compile(
    r"(?i)release|publish|deploy|lock|stale|label|slsa|codeql|scorecard|sponsor|depend|docs|pages|notify|triage|changelog|provenance|security|audit|lint|format|sast|scan"
)
TEST_WORK = re.compile(r"(?i)test|e2e|check|verify|quality|(?<![a-z])ci(?![a-z])")
JOB_ENV = re.compile(
    r"""\becho\s+["']?(\w+)=([^"'\n]*?)["']?\s*>>\s*["']?\$\{?GITHUB_ENV\b"""
)
PART_LINE = re.compile(r"(?m)^---.*$")
EXPORT_LINE = re.compile(r"(?m)^export\b")
PLAIN_NAME = re.compile(r"\.(?:spec|test)\.")
TEST_CALL = re.compile(
    r"""(?m)^(?:(?:test|it|describe|suite)(?:\.\w+)*|Deno\.test)\s*\(\s*["'`]"""
)
LOCKS = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "package-lock.json": "npm"}
Loose = dict[object, object]


def mapping(value: object) -> Loose:
    return value if isinstance(value, dict) else {}


def test_files(texts: Mapping[str, str]) -> dict[str, list[str]]:
    """The test files of the project by kind: the name of one, outside a fixture folder, and a test inside."""
    found: dict[str, list[str]] = {kind: [] for kind in KINDS}
    for name, text in texts.items():
        kind = next((kind for kind, named in KINDS.items() if named.search(name)), None)
        if kind is None or name.startswith(UNOWNED):
            continue
        held = HOLDS_TEST[kind]
        if kind == JS and not PLAIN_NAME.search(name):
            if EXPORT_LINE.search(text):
                continue
            held = TEST_CALL
        if not NO_TESTS.intersection(name.split("/")) and held.search(text):
            found[kind].append(name)
    return found


def github(walk: Walk, texts: Mapping[str, str], names: list[str]) -> None:
    """Follow each step of each workflow; the trigger does not matter."""
    parsed = {name: workflow_parts(texts[name]) for name in names}
    passed: dict[str, list[Values]] = {}
    for _, jobs in parsed.values():
        for job in map(mapping, jobs.values()):
            if str(job.get("uses", "")).startswith("./"):
                matrix = matrix_values(mapping(job.get("strategy")).get("matrix"))
                given = with_values(matrix, job.get("with"), "ci:inputs.")
                passed.setdefault(str(job["uses"])[2:], []).append(given)
    for name, (data, jobs) in parsed.items():
        start = {one: (ROOT,) for one in ROOT_VARIABLES}
        values = with_values(start, data.get("env"))
        values |= trigger_inputs(data, passed.get(name, []))
        if not jobs:
            walk.doubt(
                Place(None, {}, name, text="a file that does not read as a workflow")
            )
        for job in map(mapping, jobs.values()):
            github_job(walk, job, defaults_working_dir(data), Place("", values, name))


def trigger_inputs(data: Loose, passed: list[Values]) -> Values:
    """The inputs of a workflow: each default and choice, and what the other workflows give."""
    found: dict[str, list[str]] = {}
    triggers = mapping(data.get("on", data.get(True)))
    for trigger in ("workflow_call", "workflow_dispatch"):
        for key, one in mapping(mapping(triggers.get(trigger)).get("inputs")).items():
            given = mapping(one)
            for listed in (given.get("default"), given.get("options")):
                found.setdefault(f"ci:inputs.{key}", []).extend(words_of(listed))
    for given in passed:
        for key, values in given.items():
            if key.startswith("ci:inputs."):
                found.setdefault(key, []).extend(values)
    return {
        key: ()
        if any(map(unclear, items))
        else tuple(dict.fromkeys(filter(None, items)))
        for key, items in found.items()
    }


def matrix_values(matrix: object) -> Values:
    """The values of each matrix key, with the keys of an object value below it."""
    found: dict[str, list[str]] = {}

    def add(name: str, value: object) -> None:
        for one in value if isinstance(value, list) else [value]:
            if isinstance(one, dict):
                for key, inner in one.items():
                    add(f"{name}.{key}", inner)
            else:
                found.setdefault(name, []).extend(words_of(one))

    for key, value in mapping(matrix).items():
        if key == "include":
            for extra in map(mapping, value if isinstance(value, list) else []):
                for name, one in extra.items():
                    add(f"ci:matrix.{name}", one)
        elif key != "exclude":
            add(f"ci:matrix.{key}", value)
    return {
        name: () if any(map(unclear, items)) else tuple(dict.fromkeys(items))
        for name, items in found.items()
    }


def off(part: Loose) -> bool:
    return str(part.get("if", "")).strip().lower() in {"false", "${{ false }}"}


def github_job(walk: Walk, job: Loose, folder: str, place: Place) -> None:
    if off(job):
        return
    if uses := str(job.get("uses", "")):
        if not uses.startswith("./") and may_test(uses.partition("@")[0]):
            walk.doubt(place_for(place, f"uses: {uses}"))
        return
    values = {
        **place.values,
        **matrix_values(mapping(job.get("strategy")).get("matrix")),
    }
    values = with_values(values, job.get("env"))
    for step in job_steps(job):
        for name, text in JOB_ENV.findall(str(step.get("run", ""))):
            old = values.get(name, (text,))
            values[name] = () if unclear(text) else either(old, (text,))
    place = Place("", values, place.source)
    folder = defaults_working_dir(job) or folder
    for step in job_steps(job):
        if not off(step):
            github_step(walk, step, folder, place, ())


def may_test(address: str) -> bool:
    """A file outside the project may run tests, unless its name speaks only of other work."""
    name = address.rstrip("/").rpartition("/")[2]
    return not OTHER_WORK.search(name) or bool(TEST_WORK.search(name))


def place_for(place: Place, text: str) -> Place:
    return Place(None, place.values, place.source, text, text)


def github_step(
    walk: Walk, step: Loose, folder: str, place: Place, above: tuple[str, ...]
) -> None:
    """Follow a `run` step, the command that an action takes as an input, or an action of the project."""
    values = with_values(place.values, step.get("env"))
    given = mapping(step.get("with"))
    uses = str(step.get("uses", ""))
    texts = [step.get("run")] if not uses else []
    if uses and "github-script" not in uses:
        texts = [one for key, one in given.items() if COMMAND_INPUT.search(str(key))]
    where = given.get("working-directory") or step_working_dir(step, folder) or "."
    for cwd in filled(str(where), values):
        at = None if unclear(cwd) else placed("", cwd)
        for text in texts:
            if isinstance(text, str):
                walk.script_text(expressions(text), Place(at, values, place.source))
    if uses.startswith("./") and uses not in above:
        for end in ("action.yml", "action.yaml"):
            if text := walk.project.texts.get(join(uses, end)):
                action(
                    walk, text, Place("", values, place.source), given, (*above, uses)
                )
    outside_action(walk, uses, given, place_for(place, f"uses: {uses}"))


def outside_action(walk: Walk, uses: str, given: Loose, place: Place) -> None:
    """The actions of others that build an image, run a program of the step, or run tests themselves."""
    if uses.startswith("docker/"):
        walk.images(["build"], place)
    if "github-script" in uses:
        kinds = [kind for kind, runs in PROGRAM_RUNS.items() if runs.search(str(given))]
        walk.doubt(place, kinds)
    for name, kind in {"cypress-io/github-action": JS, "pypa/cibuildwheel": PY}.items():
        if uses.startswith(name):
            walk.doubt(place, [kind])


def action(
    walk: Walk, text: str, place: Place, given: Loose, above: tuple[str, ...]
) -> None:
    import yaml

    try:
        data = mapping(yaml.safe_load(text))
    except yaml.YAMLError:
        return
    inputs = {
        str(key): mapping(one).get("default")
        for key, one in mapping(data.get("inputs")).items()
    }
    values = with_values(place.values, {**inputs, **given}, "ci:inputs.")
    for step in job_steps(mapping(data.get("runs"))):
        if not off(step):
            github_step(walk, step, "", Place("", values, place.source), above)


def included(value: object) -> list[object]:
    """The local paths of an `include`, and the entry of each file that stands outside the project."""
    found: list[object] = []
    for one in value if isinstance(value, list) else [value]:
        local = mapping(one).get("local", one)
        for path in words_of(local):
            outside = path.startswith("http")
            found.append({"remote": path} if outside else path.lstrip("/"))
        if {"project", "remote", "component"} & mapping(one).keys():
            found.append(one)
    return found


def local_files(walk: Walk, entries: list[object]) -> list[str]:
    paths = [one for one in entries if isinstance(one, str)]
    for path in paths:
        if unclear(path):
            walk.doubt(Place(None, {}, "", text=f"include: {path}"))
    return [
        name
        for path in paths
        for name in spread(walk.project, "", path)
        if name in walk.project.texts
    ]


def pipeline_texts(walk: Walk, name: str, above: tuple[str, ...] = ()) -> list[str]:
    """A pipeline file behind the local files that it includes, so that its own keys win."""
    from gitlab_ci import gitlab_pipeline

    text = PART_LINE.sub("", walk.project.texts[name])
    pipeline = gitlab_pipeline(text)
    entries = included(pipeline[0].get("include")) if pipeline else []
    return [
        *(
            each
            for path in local_files(walk, entries)
            if path not in (*above, name)
            for each in pipeline_texts(walk, path, (*above, name))
        ),
        text,
    ]


def gitlab(walk: Walk, name: str, above: tuple[str, ...] = ()) -> None:
    """Follow each job of a pipeline file and of the pipelines that it starts."""
    from ci_secret_upload import effective, gitlab_default
    from gitlab_ci import gitlab_pipeline, gitlab_script

    pipeline = gitlab_pipeline(*pipeline_texts(walk, name))
    start: Values = {one: (ROOT,) for one in ROOT_VARIABLES}
    if pipeline is None:
        walk.doubt(
            Place(None, {}, name, text="a file that does not read as a pipeline")
        )
        return
    data, jobs = pipeline
    default = gitlab_default(data)
    for one in included(data.get("include")):
        if isinstance(one, Mapping) and may_test("/".join(map(str, one.values()))):
            walk.doubt(place_for(Place("", {}, name), f"include: {json.dumps(one)}"))
    values = with_values(start, data.get("variables"))
    for job in jobs.values():
        own = with_values(values, job.get("variables"))
        rules = job.get("rules")
        for rule in map(mapping, rules if isinstance(rules, list) else []):
            for key, value in with_values({}, rule.get("variables")).items():
                own[key] = either(own.get(key, value), value)
        child = included(mapping(job.get("trigger")).get("include"))
        for path in local_files(walk, child):
            if path not in (*above, name):
                gitlab(walk, path, (*above, name))
        for row in gitlab_rows(job):
            own |= {f"{key}": words_of(value) for key, value in row.items()}
        scripts = [
            effective(job, default, key)
            for key in ("before_script", "script", "after_script")
        ]
        walk.script_text(gitlab_script(*scripts), Place("", own, name))


def gitlab_rows(job: Loose) -> Iterable[Loose]:
    """One row that holds each value of each `parallel: matrix` row of a GitLab job."""
    rows = mapping(job.get("parallel")).get("matrix")
    joined: dict[object, list[object]] = {}
    for row in map(mapping, rows if isinstance(rows, list) else []):
        for key, value in row.items():
            joined.setdefault(key, []).extend(
                value if isinstance(value, list) else [value]
            )
    return [{**joined}] if joined else []


def gates(walk: Walk, text: str) -> None:
    try:
        config = mapping(json.loads(text))
    except ValueError:
        return
    packages = config.get("packages")
    groups = [("", config.get("shared"))]
    groups += [
        (join("", str(group.get("path", "."))), group.get("checks"))
        for group in map(mapping, packages if isinstance(packages, list) else [])
    ]
    for folder, checks in groups:
        for check in map(mapping, checks if isinstance(checks, list) else []):
            words = [*words_of(check.get("command"))]
            place, before = Place(folder, {}, GATES), walk.selections
            walk.segment(ShellSegment("", words), place, named=True)
            if check.get("role") == "tests" and walk.selections == before:
                walk.doubt(replace(place, text=" ".join(words)), folder=folder)


def follow(root: Path, texts: Mapping[str, str]) -> Walk:
    """Follow every CI file and every gate."""
    packages = {
        folder_of(name): manifest_scripts(text)
        for name, text in texts.items()
        if PurePosixPath(name).name == "package.json" and "node_modules" not in name
    }
    walk = Walk(Project(root, texts, test_files(texts), Settings(texts)), packages)
    names = sorted(name for name in texts if ci_file(name))
    github(walk, texts, [name for name in names if name.startswith(".github/")])
    for name in names:
        if not name.startswith(".github/"):
            gitlab(walk, name)
    gates(walk, texts.get(GATES, ""))
    return walk


def scripts_that_run(walk: Walk, missing: set[str]) -> dict[str, str]:
    """For each file that nothing runs, a package script that would run it and that nothing starts."""
    tool = next(
        (one for lock, one in LOCKS.items() if lock in walk.project.texts), "bun"
    )
    found: dict[str, str] = {}
    for folder, scripts in walk.packages.items():
        for name in scripts:
            if (folder, name) in walk.started or missing <= found.keys():
                continue
            trial = Walk(walk.project, walk.packages, picks=walk.picks)
            trial.script(folder, name, [], Place(folder, {}, ""))
            where = join(folder, "package.json")
            for each in missing & trial.reached.keys():
                found.setdefault(each, f"`{tool} run {name}` ({where})")
    return found


def name_end(name: str) -> str:
    return name.rpartition("/")[2].partition(".")[2]


def above(name: str) -> list[str]:
    return [str(one) for one in PurePosixPath(name).parents]


def suites(walk: Walk, kind: str) -> dict[tuple[str, str], tuple[str, str]]:
    """The command that runs files of this kind below each folder, for each name end and for any."""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for name in walk.project.tests[kind]:
        if name in walk.reached:
            for folder in above(name):
                for end in ("", name_end(name)):
                    found.setdefault((folder, end), walk.reached[name])
    return found


def advice(walk: Walk, missing: set[str]) -> dict[str, list[str]]:
    """The files that nothing runs, by the advice that fits them."""
    scripts = scripts_that_run(walk, missing)
    groups: dict[str, list[str]] = {}
    kinds = {name: kind for kind, names in walk.project.tests.items() for name in names}
    nearest = {kind: suites(walk, kind) for kind in walk.project.tests}
    for name in sorted(missing):
        near = nearest[kinds[name]]
        keys = [(one, end) for one in above(name) for end in (name_end(name), "")]
        if name in scripts:
            text = f"start {scripts[name]}, which runs each file below, in a workflow or a gate"
        elif suite := next((near[key] for key in keys if key in near), None):
            text = f"add each file below to the nearest suite, `{short(suite[0])}` ({suite[1]})"
        else:
            text = (
                "no suite of its kind runs; run each file below in a workflow or a gate"
            )
        groups.setdefault(f"{HEADER}: {text}, or delete it.", []).append(name)
    return groups


def short(text: str) -> str:
    return f"{text[:97]}..." if len(text) > 100 else text


def unclear_line(walk: Walk) -> str:
    """One line with the commands that alone may run a file, or nothing."""
    held = {
        place: names - walk.reached.keys()
        for place, names in walk.doubts.items()
        if names - walk.reached.keys()
    }
    if not held:
        return ""
    commands = "; ".join(f"`{short(text)}` ({source})" for text, source in held)
    count = len(set().union(*held.values()))
    noun = "test file is" if count == 1 else "test files are"
    return (
        f"HE-TEST-RUNS: not known whether {count} {noun} run, because the text of these commands does not show it: "
        f"{commands}. Write the files, folders and settings there as plain words."
    )


def cited_files(
    texts: Mapping[str, str], changed: set[str] | None, missing: set[str]
) -> list[str]:
    """Each line of a changed plan that names a test of a file that nothing runs."""
    return [
        f"{name}:{number} cites {cited} as proof, and no workflow and no gate runs it"
        for name in sorted(changed or ())
        if PurePosixPath(name).name.upper() == "PLAN.MD" and name in texts
        for number, line in enumerate(texts[name].splitlines(), 1)
        for cited in dict.fromkeys(CITED.findall(line))
        if cited in missing
    ]


def unrun_kinds(
    root: Path, texts: Mapping[str, str], changed: set[str] | None
) -> list[tuple[str, list[str]]]:
    """The findings of the rule, one group for each suite; the hit does not name the suite, so a debt record outlives a change of it."""
    if GATES not in texts:
        return []
    walk = follow(root, texts)
    known = walk.reached.keys() | set().union(*walk.doubts.values())
    missing = {
        name
        for names in walk.project.tests.values()
        for name in names
        if name not in known
    }
    if line := unclear_line(walk):
        print(line, flush=True)
    if not missing:
        return []
    kinds = [
        (header, [f"{name}:1 {HIT}" for name in names])
        for header, names in advice(walk, missing).items()
    ]
    if cited := cited_files(texts, changed, missing):
        kinds.append((PLAN_HEADER, cited))
    return kinds


SPEC_RECORDS = "hard-eng/spec-runs.jsonl"
BY_HAND = frozenset(
    {"schedule", "workflow_dispatch", "repository_dispatch", "workflow_call"}
)
BROWSER_MARKS = (
    "'@playwright/test'",
    '"@playwright/test"',
    "'playwright'",
    '"playwright"',
    "from playwright",
    "import playwright",
    "age.goto(",
    "cy.visit(",
)
MODULE_ENDS = ("", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def browser_specs(root: Path) -> dict[str, str]:
    """The text of each JavaScript, TypeScript and Python test file that drives a browser."""
    from whole_project import listed_names, text_files

    named = (KINDS[JS], KINDS[PY])
    names = [one for one in listed_names(root) if any(k.search(one) for k in named)]
    texts = text_files(root, names)
    found = test_files(texts)
    return {
        name: texts[name]
        for name in (*found[JS], *found[PY])
        if any(mark in texts[name] for mark in BROWSER_MARKS)
    }


def quoted_after(text: str, word: str, bracket: bool = True) -> list[str]:
    """The quoted text that follows each `word`, with one opening bracket before it when `bracket`."""
    found: list[str] = []
    for part in text.split(word)[1:]:
        rest = part.lstrip()
        if bracket:
            rest = rest.removeprefix("(").lstrip()
        if rest[:1] in {"'", '"', "`"}:
            value, closed, _ = rest[1:].partition(rest[0])
            if closed and value.split() == [value]:
                found.append(value)
    return found


def page_path(address: str) -> str:
    return address.partition("?")[0].partition("#")[0].rstrip("/") or "/"


def changed_routes(root: Path, changed: set[str]) -> set[str]:
    """The routes of the changed plans, when a changed file can change a screen."""
    from plans import is_plan_path

    if not (plans := [one for one in changed if is_plan_path(Path(one))]):
        return set()
    from capture_fresh import screen_neutral, ui_patterns
    from ui_plan_owner import surface_routes_or_problem

    patterns = ui_patterns(root)
    if all(screen_neutral(one, patterns, set()) for one in changed):
        return set()
    return {
        page_path(route)
        for name in plans
        if (root / name).is_file()
        for route in surface_routes_or_problem(
            (root / name).read_text(errors="replace")
        )[0]
    }


def spec_link(name: str, text: str, routes: set[str], changed: set[str]) -> str:
    """How a spec reaches the change: a literal page that it opens, or a relative import; else empty."""
    for address in (
        *quoted_after(text, "age.goto(", False),
        *quoted_after(text, "cy.visit(", False),
    ):
        if address[0] == "/" and "$" not in address and page_path(address) in routes:
            return f"opens {page_path(address)}"
    for module in (
        *quoted_after(text, "from", False),
        *quoted_after(text, "import"),
        *quoted_after(text, "require"),
    ):
        if not module.startswith(("./", "../")):
            continue
        target = posixpath.normpath(join(folder_of(name), module))
        for end in MODULE_ENDS:
            for each in (f"{target}{end}", f"{target}/index{end}"):
                if each in changed:
                    return f"imports {each}"
    return ""


def by_hand_workflows(texts: Mapping[str, str]) -> set[str]:
    """The GitHub workflows that no change starts: only a schedule or a person does, directly or through a call."""
    parsed = {
        name: workflow_parts(text)
        for name, text in texts.items()
        if name.startswith(".github/workflows/") and ci_file(name)
    }
    started: list[str] = []
    for name, (data, _) in parsed.items():
        on = data.get("on", data.get(True))
        triggers = set(words_of(list(on) if isinstance(on, dict) else on))
        if not triggers or triggers - BY_HAND:
            started.append(name)
    for name in started:
        for job in map(mapping, parsed[name][1].values()):
            called = str(job.get("uses", "")).removeprefix("./")
            if called in parsed and called not in started:
                started.append(called)
    return parsed.keys() - set(started)


def recorded_specs(root: Path) -> set[str]:
    """The specs with a passing run of this code: no file but a plan differs from the recorded commit."""
    from plans import is_plan_path
    from real_service import _git, _records

    path = _records(root, SPEC_RECORDS)
    try:
        lines = path.read_text().splitlines() if path else []
    except OSError:
        return set()
    current: dict[str, bool] = {}
    found: set[str] = set()
    for line in lines:
        try:
            entry = mapping(json.loads(line))
        except ValueError:
            continue
        commit = str(entry.get("commit", ""))
        if commit and commit not in current:
            later = _git(
                root, "diff", "--name-only", "-z", "--no-renames", commit, "--"
            )
            current[commit] = later is not None and all(
                is_plan_path(Path(one)) for one in later.split("\0") if one
            )
        if current.get(commit):
            found.add(str(entry.get("target", "")))
    return found


def spec_run_problems(root: Path, changed: set[str]) -> list[str]:
    """The refusal of the browser specs that no gate runs, that the change reaches and that have no run at the head. CI keeps no record, so it skips this."""
    if not (root / GATES).is_file():
        return []
    routes = changed_routes(root, changed)
    linked = {
        name: link
        for name, text in browser_specs(root).items()
        if (link := spec_link(name, text, routes, changed))
    }
    if not linked:
        return []
    from real_service import _in_ci

    if _in_ci():
        return []
    missing = linked.keys() - recorded_specs(root)
    if not missing:
        return []
    from whole_project import listed_names, project_names, text_files

    names = project_names(root, listed_names(root), legacy_hooks=False)
    texts = text_files(root, names)
    skipped = by_hand_workflows(texts)
    walk = follow(
        root, {name: one for name, one in texts.items() if name not in skipped}
    )
    missing -= walk.reached.keys() | set().union(*walk.doubts.values())
    if not missing:
        return []
    listed = ", ".join(f"{name} ({linked[name]})" for name in sorted(missing))
    today = follow(root, texts)
    unsure = {
        one: why
        for one in sorted(missing)
        if (why := unsure_config(today, one, texts[one]))
    }
    clear = sorted(missing - unsure.keys())
    steps = [f"`{spec_command(clear)}`"] if clear else []
    steps += [own_command(one, why) for one, why in unsure.items()]
    problem = (
        "HE-TEST-RUNS: no gate runs these browser specs, and the change reaches them: "
        f"{listed}. Each needs a passing run at this head. Commit your changes, then run "
        f"{', then '.join(steps)}."
    )
    if left := [one for one in clear if not spec_runner(root, texts, today, one)[2]]:
        problem += (
            f" No test config selects {', '.join(left)}: add each to one, or delete it, "
            "before you run the command."
        )
    return [problem]


def spec_command(specs: list[str]) -> str:
    return f"python3 .hooks/hard-eng.py spec-run {shlex.join(specs)}"


def own_command(name: str, why: str) -> str:
    """The step for a spec whose command cannot be derived: the person names it."""
    return f"`{spec_command([name])} -- <the command that runs it>` ({why})"


def config_of(run: Run) -> tuple[str | None, list[str]]:
    """The config of a Playwright command, empty for none and None when the text does not show it, and the flag that names it from the folder of the command."""
    options = run.parsed(PLAYWRIGHT_VALUES, frozenset({"--project"}))[1]
    if not (given := any_of(options, "-c", "--config")):
        return run.project.settings.first(run.cwd, ("playwright.config",)) or "", []
    if unclear(given[-1]):
        return None, []
    found = placed(run.cwd, given[-1])
    return found, [f"--config={posixpath.relpath(found or '.', run.cwd or '.')}"]


def todays_runs(walk: Walk, name: str, text: str) -> list[Run]:
    """The Playwright commands that run the spec today; those that only may run it count when none surely does."""
    if name.endswith(".py") or "cy.visit(" in text:
        return []
    return walk.playwright_runs.get(name) or walk.playwright_doubts.get(name, [])


def unsure_config(walk: Walk, name: str, text: str) -> str:
    """Why the config of the spec cannot be chosen from the commands that only may run it, or empty."""
    if name in walk.playwright_runs:
        return ""
    configs = {config_of(run)[0] for run in todays_runs(walk, name, text)}
    if None in configs:
        return "the config of a job that may run it cannot be read"
    if len(configs) > 1:
        return "the jobs that may run it use different configs"
    return ""


def file_pattern(root: Path, names: Iterable[str], name: str, path: str) -> str:
    """The argument of Playwright for one spec. It takes each file whose full path matches the argument, in any case of letters, so a path that matches another file too is written in full, as a regular expression in slashes."""
    marks = set(path) & set("[](){}+$^|?*\\")
    pattern = re.escape(path) if marks else path
    others = (str(root / one) for one in names if one != name)
    if any(re.search(pattern, one, re.IGNORECASE) for one in others):
        return f"/{re.escape(str(root / name))}$/"
    return pattern


def job_place(root: Path, run: Run, folder: str) -> tuple[str, list[str]]:
    """The folder of the job and the flag that names its config; the package folder when only CI makes the folder of the job."""
    config, flags = config_of(run)
    if (root / run.cwd).is_dir():
        return run.cwd, flags
    away = posixpath.relpath(config or ".", folder or ".")
    return folder, [f"--config={away}"] if flags else []


def spec_runner(
    root: Path, texts: Mapping[str, str], walk: Walk, name: str
) -> tuple[str, list[str], bool]:
    """The folder and the command that run a spec, and whether a config selects it: those of the job that runs it today, else those of its package."""
    python = name.endswith(".py")
    markers = ("pyproject.toml",) if python else ("package.json",)
    folders = [folder_of(name)]
    while folders[-1]:
        folders.append(folder_of(folders[-1]))
    folder = next(
        (one for one in folders if any(join(one, end) in texts for end in markers)), ""
    )
    runs = todays_runs(walk, name, texts[name])
    run = next((one for one in runs if config_of(one)[0]), runs[0] if runs else None)
    flags: list[str] = []
    if run:
        folder, flags = job_place(root, run, folder)
        folders = [folder]
        while folders[-1]:
            folders.append(folder_of(folders[-1]))
    path = posixpath.relpath(name, folder or ".")
    while path.startswith("../"):
        path = path.removeprefix("../")
    if python:
        locked = any(join(one, "uv.lock") in texts for one in folders)
        head = ["uv", "run", "pytest"] if locked else ["python3", "-m", "pytest"]
        return folder, [*head, path], True
    locks = {**LOCKS, "bun.lock": "bun", "bun.lockb": "bun"}
    tool = next(
        (
            locks[lock]
            for one in folders
            for lock in locks
            if (root / one / lock).is_file()
        ),
        "npm",
    )
    start = {"pnpm": ["pnpm", "exec"], "yarn": ["yarn"], "bun": ["bun", "x"]}.get(
        tool, ["npx", "--no-install"]
    )
    if "cy.visit(" in texts[name]:
        return folder, [*start, "cypress", "run", "--spec", path], True
    pattern = file_pattern(root, texts, name, path)
    if run:
        return folder, [*start, "playwright", "test", pattern, *flags], True
    configs = [
        each.rpartition("/")[2]
        for each, text in texts.items()
        if folder_of(each) == folder
        and ".config." in each
        and ("testDir" in text or "@playwright/test" in text)
    ]
    project = Project(root, texts, test_files(texts), Settings(texts))
    default = [each for each in configs if each.startswith("playwright.config.")]
    others = [[f"--config={each}"] for each in sorted({*configs} - {*default})]
    tried = [[], *others] if default else [*others, []]
    for flags in tried:
        trial = Walk(project, {})
        trial.command(["playwright", "test", *flags], Place(folder, {}, ""))
        if name in trial.reached:
            return folder, [*start, "playwright", "test", pattern, *flags], True
    return folder, [*start, "playwright", "test", pattern], False


def derived_runs(
    root: Path, names: list[str]
) -> list[tuple[Path, list[str], list[str]]] | None:
    """The run of each spec, or None, said in words, when the command of a spec cannot be chosen."""
    from whole_project import text_files

    listed = subprocess.check_output(
        ["git", "ls-files", "-z"], cwd=root, text=True
    ).split("\0")
    texts = text_files(root, [one for one in listed if one])
    walk = follow(root, texts)
    if unsure := [
        own_command(name, why)
        for name in names
        if (why := unsure_config(walk, name, texts[name]))
    ]:
        print(f"spec-run: run {', then '.join(unsure)}", file=sys.stderr)
        return None
    runs = []
    for name in names:
        folder, command, _ = spec_runner(root, texts, walk, name)
        runs.append((root / folder, command, [name]))
    return runs


def spec_run_command(words: list[str]) -> int:
    """`spec-run`: run each spec as its job does, or the given command once, and record each run that exits 0."""
    from plans import is_plan_path
    from real_service import _git, checkout_head, recorded_run

    at = words.index("--") if "--" in words else len(words)
    specs, command = words[:at], words[at + 1 :]
    try:
        root, head = checkout_head()
        names = [
            Path(one).resolve().relative_to(root.resolve()).as_posix() for one in specs
        ]
        if not names or not all((root / name).is_file() for name in names):
            raise ValueError("name one or more spec files of this repository")
        status = ("status", "--porcelain=v1", "-z", "-uall", "--no-renames")
        later = [one[3:] for one in (_git(root, *status) or "").split("\0") if one]
        if dirty := [one for one in later if not is_plan_path(Path(one))]:
            raise ValueError(
                f"commit these files first, so that the record stands for them: {', '.join(dirty[:3])}"
            )
        if unknown := sorted(set(names) - browser_specs(root).keys()):
            raise ValueError(
                f"{', '.join(unknown)} is no browser spec of this repository: name a "
                "test file that drives a browser and that Git does not ignore"
            )
    except ValueError as error:
        print(f"spec-run: {error}", file=sys.stderr)
        return 2
    kind = ("spec-run", SPEC_RECORDS)
    if command:
        runs = [(root, command, names)]
    elif (runs := derived_runs(root, names)) is None:
        return 2
    failed = 0
    for cwd, run, proved in runs:
        code = recorded_run(
            kind, root, (cwd, run, {}), head, [("", one) for one in proved]
        )
        if code:
            print(
                f"spec-run: when `{shlex.join(run)}` does not select the spec, run "
                f"`python3 .hooks/hard-eng.py spec-run {shlex.join(proved)} -- <the command that runs it>`",
                file=sys.stderr,
            )
        else:
            print(f"spec-run: recorded {', '.join(proved)} at {head[:12]}")
        failed = failed or code
    return failed
