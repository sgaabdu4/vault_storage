"""HE-ENV-CONFIG local stack: a hosted app with a backend starts it in Docker with one command, and CI runs its E2E suite on local.json."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from local_stack_layout import LOCAL_FILE, SCRIPT
from project_files import name_path

START = f"sh {SCRIPT}"
CI_RUN = f"{START} e2e"
CI_STOP = f"{START} stop"
JOB = "local-stack"
E2E_STEP = "Start the local stack and run the E2E suite on environments/local.json"
SMOKE_RUN = ".hooks/hard-eng.py local-stack smoke"
APPWRITE_CONFIGS = frozenset({"appwrite.json", "appwrite.config.json"})
SUPABASE_CONFIGS = frozenset({"config.toml", "config.jsonc"})
TOOL_FOLDERS = frozenset({".agents", ".claude", ".hooks"})
EXACT = r"\d+\.\d+\.\d+"
EXACT_VERSION = re.compile(EXACT)
QUOTE = "[\"']"
SUPABASE_STEPS = {
    "supabase start": "starts the Supabase stack in Docker and applies migrations and seed data to a new database",
    "supabase migration up": "applies new migrations to a database that already exists",
}
CLI_PINS = {
    "Supabase": (
        re.compile(rf"aqua:supabase/cli@{EXACT}\b|(?<![\w/:-])supabase@{EXACT}\b"),
        re.compile(
            rf"(?m)^\s*{QUOTE}?(?:aqua:supabase/cli|supabase){QUOTE}?\s*=\s*(?:{QUOTE}({EXACT}){QUOTE}|{{[^}}\n]*version\s*=\s*{QUOTE}({EXACT}){QUOTE})"
        ),
        "supabase",
    ),
    "Appwrite": (
        re.compile(rf"appwrite-cli@{EXACT}\b"),
        re.compile(
            rf"(?m)^\s*{QUOTE}?npm:appwrite-cli{QUOTE}?\s*=\s*(?:{QUOTE}({EXACT}){QUOTE}|{{[^}}\n]*version\s*=\s*{QUOTE}({EXACT}){QUOTE})"
        ),
        "appwrite-cli",
    ),
}
COMPOSE_FILE = re.compile(
    r"\bdocker[ -]compose\b[^\n]*?\s(?:-f|--file)[ =]?[\"']?([^\s\"']+)"
)
IMAGE = re.compile(r"(?m)^\s*image:\s*[\"']?([^\s\"'#]+)")
PINNED_IMAGE = re.compile(r"@sha256:[0-9a-f]{64}$|:[^/:@]*\d[^/:@]*$")
FIXED_NAME = re.compile(
    r"(?m)^(?:  [^\s#][^\n]*:\n(?:    [^\n]*\n)*?    name:[ \t]*\S|\s+container_name:[ \t]*\S)"
)
TRAEFIK_NETWORK = "traefik.docker.network"
STOP_MODE = "= stop"
CI_FILE = re.compile(r"^(?:\.github/workflows/[^/]+|\.gitlab/.+)\.ya?ml$")
E2E_SCRIPTS = ("test:e2e", "e2e")
OUTPUT = "test-results"
WRITE_RUN = "python3 .hooks/hard-eng.py local-stack write"
KEEP_TITLE = "Keep the E2E recording of a failed run"
NO_RECORDING = f"runs `{CI_RUN}` but keeps no recording when it fails"
GITLAB_FIX = "give the job `artifacts:` with `when: on_failure` and `paths: [{folder}]` (the suite's output folder)"
SHELL_CHARACTERS = frozenset(";&|<>()`$\\")
BEFORE_COMMAND = frozenset({"", "\\n", *" \t\n;&|([,/\"'`"})
AFTER_COMMAND = frozenset({"", *" \t\n;&|)]},<>/\\\"'`"})
TRACE_FLAGS = f" --trace=retain-on-failure --output={OUTPUT}"
FLUTTER_REPORT = f"--file-reporter=json:{OUTPUT}/e2e.json"
FAILURE_CONDITIONS = ("failure()", "always()", "!cancelled()")
COVERING = "`if: failure()`, `if: always()` or `if: ${{ !cancelled() }}`"
WORKSPACE_PATHS = frozenset({"", "."})
SECRET_FIX = (
    "a job that reads a secret may not upload browser output (CI secret upload rule), so move "
    "the steps that read it to a job that uploads nothing, then keep the recording of this job"
)
TOKEN_CONFLICT = (
    "`GITHUB_TOKEN` is the GitHub token that setup asks the owner to store as a GitLab variable, "
    "and the CI secret upload rule refuses browser output in a job that reads it, so this job "
    "keeps no recording; the owner of the job decides how a failed run keeps one with no stored "
    "token in the job (#1536)"
)


def project_backends(names: list[str]) -> list[str]:
    """The backend services whose config the project tracks, outside tests and tool folders."""
    from gate_config import nonproduction_source

    found: set[str] = set()
    for name in names:
        path = name_path(name)
        if path.name not in APPWRITE_CONFIGS | SUPABASE_CONFIGS:
            continue
        if TOOL_FOLDERS & set(path.parts) or nonproduction_source(Path(name)):
            continue
        if path.name in APPWRITE_CONFIGS:
            found.add("Appwrite")
        elif len(path.parts) >= 2 and path.parts[-2] == "supabase":
            found.add("Supabase")
    return sorted(found)


def code_lines(text: str) -> str:
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def runs_command(text: str, command: str) -> bool:
    """An uncommented line of the CI text holds the command as a whole command, so `test:e2e:smoke` is not `test:e2e`; `bash` counts as `sh`."""
    code = code_lines(text)
    at = code.find(command)
    while at >= 0:
        start, end = at, at + len(command)
        if command.startswith("sh ") and code[:at].endswith("ba"):
            start -= 2
        before = {code[max(start - size, 0) : start] for size in (1, 2)}
        if before & BEFORE_COMMAND and code[end : end + 1] in AFTER_COMMAND:
            return True
        at = code.find(command, at + 1)
    return False


def _package_pin(texts: dict[str, str], package: str) -> bool:
    for name, text in texts.items():
        if PurePosixPath(name).name != "package.json":
            continue
        try:
            manifest = json.loads(text)
        except ValueError:
            continue
        for section in ("dependencies", "devDependencies"):
            pins = manifest.get(section) if isinstance(manifest, dict) else None
            if isinstance(pins, dict) and EXACT_VERSION.fullmatch(
                str(pins.get(package))
            ):
                return True
    return False


def _pinned(backend: str, script: str, texts: dict[str, str]) -> bool:
    inline, mise, package = CLI_PINS[backend]
    return bool(
        inline.search(script)
        or mise.search(texts.get("mise.toml", ""))
        or _package_pin(texts, package)
    )


def _named_networks(code: str) -> set[str]:
    """The Docker names of the networks that keep one name for each checkout: `external: true`, or a `name:` of their own."""
    networks: list[dict[str, str]] = []
    inside, depth = False, 0
    for line in code.splitlines():
        text = line.strip()
        indent = len(line) - len(line.lstrip())
        if not text:
            continue
        if not indent:
            inside, depth = text.split()[0] == "networks:", 0
            continue
        if not inside:
            continue
        depth = depth or indent
        pairs = [text]
        if indent == depth:
            key, _, flow = text.partition(":")
            networks.append({"key": key.strip("\"'")})
            pairs = flow.strip(" {}").split(",")
        for pair in pairs:
            key, _, value = pair.partition(":")
            networks[-1][key.strip()] = value.split(" #")[0].strip(" }\"'")
    return {
        network.get("name", network["key"])
        for network in networks
        if "name" in network or network.get("external", "").lower() == "true"
    }


def _fixed_label_networks(code: str) -> list[str]:
    """The fixed values of the `traefik.docker.network` labels, in list or map form, but not of a network that is external or has a `name:`."""
    if TRAEFIK_NETWORK not in code:
        return []
    values: list[str] = []
    for line in code.splitlines():
        label = line.strip().removeprefix("- ").lstrip(" \"'")
        if not label.startswith(TRAEFIK_NETWORK):
            continue
        rest = label.removeprefix(TRAEFIK_NETWORK).lstrip("\"' ")
        value = (rest[1:].split() or [""])[0].strip("\"',")
        if rest[:1] in {"=", ":"} and value[:1] not in {"", "#"} and "$" not in value:
            values.append(value)
    named = _named_networks(code)
    return [value for value in dict.fromkeys(values) if value not in named]


def _compose_findings(script: str, texts: dict[str, str]) -> list[str]:
    files = list(dict.fromkeys(COMPOSE_FILE.findall(script)))
    if not files:
        return [
            f"{SCRIPT}:1 does not start a pinned self-hosted compose file (`docker compose -f <file> up`) for Appwrite"
        ]
    findings: list[str] = []
    for name in files:
        compose = texts.get(name.removeprefix("./"))
        if compose is None:
            findings.append(
                f"{SCRIPT}:1 starts {name}, which the project does not track"
            )
            continue
        code = code_lines(compose)
        findings.extend(
            f"{SCRIPT}:1 starts {name}, whose image {image} has no pinned version"
            for image in IMAGE.findall(code)
            if not PINNED_IMAGE.search(image) or image.endswith(":latest")
        )
        if FIXED_NAME.search(code):
            findings.append(
                f"{name}:1 fixes a container, network or volume name; remove `container_name:` and fixed `name:` lines so each checkout's stack gets its own names"
            )
        findings.extend(
            f"{name}:1 sets the label `{TRAEFIK_NETWORK}` to the fixed name `{value}`, but each checkout's stack names its own networks; write `${{COMPOSE_PROJECT_NAME}}_<network>`, where `<network>` is the network's key under `networks:`"
            for value in _fixed_label_networks(code)
        )
    return findings


def _script_findings(
    script: str, backends: list[str], names: list[str], texts: dict[str, str]
) -> list[str]:
    code = code_lines(script)
    findings: list[str] = []
    if "Supabase" in backends:
        findings.extend(
            f"{SCRIPT}:1 does not run `{step}`, which {why}"
            for step, why in SUPABASE_STEPS.items()
            if step not in code
        )
    if "Appwrite" in backends:
        findings.extend(_compose_findings(code, texts))
    findings.extend(
        f"{SCRIPT}:1 runs the {backend} CLI without a pinned version; name an exact version in the script, mise.toml or package.json"
        for backend in backends
        if not _pinned(backend, code, texts)
    )
    if LOCAL_FILE not in code:
        findings.append(f"{SCRIPT}:1 does not serve the app with {LOCAL_FILE}")
    if STOP_MODE not in code:
        findings.append(
            f"{SCRIPT}:1 does not stop the stack when called as `{CI_STOP}`"
        )
    if SMOKE_RUN not in code:
        findings.append(
            f"{SCRIPT}:1 does not run `python3 {SMOKE_RUN}` when called as `{CI_RUN}`"
        )
    suite, _ = e2e_suite(names, texts)
    if suite is not None and suite.command not in code:
        findings.append(
            f"{SCRIPT}:1 does not run the E2E suite (`{suite.command}`) when called as `{CI_RUN}`"
        )
    return findings


class Suite(NamedTuple):
    """One runnable E2E suite: its command, the package folder it runs in ("" for the root) and its kind (bun, flutter or drive)."""

    command: str
    package: str
    kind: str


def _scripts(text: str) -> dict[str, object]:
    try:
        manifest = json.loads(text)
    except ValueError:
        return {}
    scripts = manifest.get("scripts") if isinstance(manifest, dict) else None
    return scripts if isinstance(scripts, dict) else {}


def _folder(path: PurePosixPath) -> str:
    return "" if str(path) == "." else str(path)


def _packages(names: list[str], texts: dict[str, str]) -> dict[str, dict[str, object]]:
    return {
        _folder(PurePosixPath(name).parent): _scripts(texts.get(name, ""))
        for name in sorted(names)
        if PurePosixPath(name).name == "package.json"
        and not TOOL_FOLDERS & set(PurePosixPath(name).parts)
        and "node_modules" not in PurePosixPath(name).parts
    }


def _bun_suite(packages: dict[str, dict[str, object]]) -> tuple[Suite | None, str]:
    named = [
        (folder, next(script for script in E2E_SCRIPTS if script in scripts))
        for folder, scripts in packages.items()
        if any(script in scripts for script in E2E_SCRIPTS)
    ]
    root = [script for folder, script in named if folder == ""]
    if root:
        return Suite(f"bun run {root[0]}", "", "bun"), ""
    if len(named) == 1:
        folder, script = named[0]
        return Suite(f"bun run {script}", folder, "bun"), ""
    if named:
        places = ", ".join(f"{folder}/package.json" for folder, _ in named)
        return None, (
            f"several packages have an E2E script ({places}); add a root `test:e2e` "
            f"script that runs the ones that work against {LOCAL_FILE}"
        )
    for folder, scripts in packages.items():
        variants = sorted(
            name
            for name in scripts
            if any(name.startswith(f"{script}:") for script in E2E_SCRIPTS)
        )
        if variants:
            where = f"{folder}/package.json" if folder else "package.json"
            return None, (
                f"{where} has E2E scripts ({', '.join(variants)}) but none named "
                f"`test:e2e`; add `test:e2e` that runs the ones that work against {LOCAL_FILE}"
            )
    return None, ""


def _flutter_suite(names: list[str]) -> tuple[Suite | None, str]:
    pubspecs = {
        _folder(PurePosixPath(name).parent)
        for name in names
        if PurePosixPath(name).name == "pubspec.yaml"
    }

    def package(path: PurePosixPath) -> str | None:
        return next(
            (_folder(parent) for parent in path.parents if _folder(parent) in pubspecs),
            None,
        )

    folders: dict[str, set[str]] = {}
    drivers: dict[str, set[str]] = {}
    for name in names:
        path = PurePosixPath(name)
        if path.suffix != ".dart" or (owner := package(path)) is None:
            continue
        inside = path.relative_to(owner) if owner else path
        if "integration_test" in inside.parts[:-1] and path.name.endswith("_test.dart"):
            folder = inside.parts[: inside.parts.index("integration_test") + 1]
            folders.setdefault(owner, set()).add(str(PurePosixPath(*folder)))
        elif inside.parts[0] == "test_driver":
            drivers.setdefault(owner, set()).add(str(inside))
    for found, kind in ((folders, "flutter"), (drivers, "drive")):
        if len(found) > 1:
            return None, (
                f"several Flutter packages have E2E tests ({', '.join(sorted(found))}); "
                f"the local stack runs one suite against {LOCAL_FILE}"
            )
        if found:
            owner, paths = next(iter(found.items()))
            command = (
                "flutter test " + " ".join(sorted(paths))
                if kind == "flutter"
                else "flutter drive"
            )
            return Suite(command, owner, kind), ""
    return None, ""


def e2e_suite(names: list[str], texts: dict[str, str]) -> tuple[Suite | None, str]:
    """The project's E2E suite, or None and a finding that names what the project has instead."""
    packages = _packages(names, texts)
    suite, finding = _bun_suite(packages)
    if suite is not None or finding:
        return suite, finding
    suite, finding = _flutter_suite(names)
    if suite is not None or finding:
        return suite, finding
    folders = sorted(
        {
            str(PurePosixPath(name).parent)
            for name in names
            if "e2e" in PurePosixPath(name).parts[:-1]
            and not TOOL_FOLDERS & set(PurePosixPath(name).parts)
        }
    )
    if folders:
        return None, (
            f"{folders[0]} holds E2E tests, but no package script named `test:e2e` runs "
            f"them; add one that runs them against {LOCAL_FILE}"
        )
    return None, (
        f"no E2E suite found: add a `test:e2e` script to package.json or Flutter tests in "
        f"integration_test/; the local stack runs it against {LOCAL_FILE}"
    )


def ci_file(name: str) -> bool:
    """A GitHub workflow or a GitLab pipeline file."""
    return name == ".gitlab-ci.yml" or bool(CI_FILE.match(name))


def runs_local_e2e(names: list[str], texts: dict[str, str], line: str = CI_RUN) -> bool:
    """A CI file of either forge holds an uncommented line that runs the local stack's E2E mode (or `line`)."""
    return any(
        (name == ".gitlab-ci.yml" or CI_FILE.match(name))
        and runs_command(texts.get(name, ""), line)
        for name in names
    )


def output_folder(suite: Suite | None) -> str:
    """The folder that the generated E2E command writes its recording to, from the repository root."""
    return f"{suite.package}/{OUTPUT}" if suite and suite.package else OUTPUT


def upload_step(folder: str) -> str:
    """The GitHub step that keeps the suite's output folder when the job fails, as one line of YAML for the owner to add."""
    from shards import UPLOAD

    action = UPLOAD.split(" #")[0]
    return f"`- {{name: {KEEP_TITLE}, if: failure(), uses: {action}, with: {{path: {folder}}}}}`"


def _plain(path: str) -> str:
    path = path.strip().strip("'\"").removeprefix("./")
    for end in ("/**", "/*", "/"):
        path = path.removesuffix(end)
    return path


def _path_problem(path: str, folder: str) -> str | None:
    lines = [
        line.strip() for line in path.splitlines() if line.strip() not in {"", "|"}
    ]
    kept = [_plain(line) for line in lines if not line.startswith("!")]
    dropped = [line[1:].strip() for line in lines if line.startswith("!")]
    shown = " ".join(path.split())
    if any("$" in line for line in [*kept, *dropped]):
        return (
            f"uploads `{shown}` when it fails, which the check cannot read as literal folders; "
            f"write the folder `{folder}` in place of `{shown}`"
        )
    if not any(
        line in WORKSPACE_PATHS or line == folder or folder.startswith(f"{line}/")
        for line in kept
    ):
        return (
            f"uploads `{shown}` when it fails, which does not hold the suite's output folder "
            f"`{folder}`; add `{folder}` to that upload's paths"
        )
    for line in dropped:
        plain = _plain(line)
        if (
            plain == folder
            or folder.startswith(f"{plain}/")
            or plain.startswith(f"{folder}/")
        ):
            return (
                f"excludes `{line}`, which removes the recording in `{folder}`; "
                f"remove the exclude `{line}` from the upload path"
            )
    return None


def _upload_problem(paths: list[str], folder: str) -> str | None:
    """The first path problem with its edit, or None when one upload holds the folder."""
    problems = [_path_problem(path, folder) for path in paths]
    return None if None in problems else problems[0]


def _step_path(step: dict[object, object]) -> str:
    given = step.get("with")
    return str(given.get("path", "")) if isinstance(given, dict) else ""


def _covers_failure(condition: object) -> bool:
    text = str(condition or "").strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    return text in FAILURE_CONDITIONS


def _github_recording(name: str, text: str, folder: str) -> list[str]:
    from ci_cache import step_line, workflow_parts
    from ci_secret_upload import github_secret_names

    data, jobs = workflow_parts(text)
    if not jobs:
        return [
            f"{name}:1 holds `{CI_RUN}` but the check cannot read it as a workflow, so it cannot tell whether the job keeps a recording when it fails; correct the YAML and the job mapping, then run the check again"
        ]
    hits: list[str] = []
    for job_name, job in jobs.items():
        steps = job.get("steps") if isinstance(job, dict) else None
        if not isinstance(steps, list):
            continue
        runs = [
            index
            for index, step in enumerate(steps, 1)
            if isinstance(step, dict) and runs_command(str(step.get("run", "")), CI_RUN)
        ]
        if not runs:
            continue
        where = f"{name}:{step_line(text, job_name, runs[0], (CI_RUN,))} job {job_name}"
        if secrets := github_secret_names(data.get("env"), job):
            hits.append(
                f"{where} runs `{CI_RUN}` and reads {', '.join(secrets)}; {SECRET_FIX}"
            )
            continue
        uploads = [
            step
            for step in steps[runs[0] :]
            if isinstance(step, dict) and "upload-artifact" in str(step.get("uses", ""))
        ]
        kept = [step for step in uploads if _covers_failure(step.get("if"))]
        held = [s for s in uploads if _path_problem(_step_path(s), folder) is None]
        if held and not kept:
            shown = str(held[0].get("if") or "success()")
            hits.append(
                f"{where} keeps no recording when it fails: its upload step runs only under "
                f"`{shown}`; give that step one of the whole conditions {COVERING}"
            )
            continue
        paths = [_step_path(step) for step in kept]
        if not paths:
            fix = (
                f"run `{WRITE_RUN}` for the job that Hard Eng writes, or add "
                f"{upload_step(folder)} after the E2E step"
            )
            hits.append(f"{where} {NO_RECORDING}; {fix}")
        elif problem := _upload_problem(paths, folder):
            hits.append(f"{where} {problem}")
    return hits


def _gitlab_recording(name: str, text: str, folder: str) -> list[str]:
    from ci_secret_upload import effective, gitlab_default, gitlab_job_reads, key_line
    from gitlab_ci import GITLAB_MANAGED_MARKER, gitlab_pipeline, gitlab_script

    pipeline = gitlab_pipeline(text)
    if pipeline is None:
        return [
            f"{name}:1 holds `{CI_RUN}` but the check cannot read it as a pipeline, so it cannot tell whether the job keeps a recording when it fails; correct the YAML and the job mapping, then run the check again"
        ]
    data, jobs = pipeline
    default = gitlab_default(data)
    hits: list[str] = []
    for job_name, job in jobs.items():
        script = gitlab_script(
            effective(job, default, "before_script"), job.get("script")
        )
        if not runs_command(script, CI_RUN):
            continue
        where = f"{name}:{key_line(text, job_name)} job {job_name}"
        if reads := gitlab_job_reads(data, job, default):
            shown = ", ".join(f"${read}" for read in reads)
            if text.startswith(GITLAB_MANAGED_MARKER):
                hits.append(
                    f"{where} is the GitLab job that Hard Eng writes and reads {shown}; {TOKEN_CONFLICT}"
                )
            else:
                hits.append(f"{where} runs `{CI_RUN}` and reads {shown}; {SECRET_FIX}")
            continue
        paths = _gitlab_paths(effective(job, default, "artifacts"))
        if not paths:
            hits.append(f"{where} {NO_RECORDING}; {GITLAB_FIX.format(folder=folder)}")
        elif problem := _upload_problem(paths, folder):
            hits.append(f"{where} {problem}")
    return hits


def _gitlab_paths(artifacts: object) -> list[str]:
    from gitlab_ci import gitlab_script

    if not isinstance(artifacts, dict) or str(artifacts.get("when")) not in {
        "on_failure",
        "always",
    }:
        return []
    dropped = gitlab_script(artifacts.get("exclude")).splitlines()
    return [
        "\n".join(
            [gitlab_script(artifacts.get("paths")), *(f"!{line}" for line in dropped)]
        )
    ]


def one_playwright_run(script: str) -> bool:
    """`script` is one `playwright test` command (`bunx`, `npx` or `bun x` before it is fine) whose arguments hold no shell character, no newline and no `--`, so flags added after it reach Playwright."""
    if script != script.lstrip() or any(end in script for end in "\n\r\f\v"):
        return False
    words = script.split()
    for prefix in (["bunx"], ["npx"], ["bun", "x"]):
        if words[: len(prefix)] == prefix:
            words = words[len(prefix) :]
            break
    return words[:2] == ["playwright", "test"] and all(
        word != "--" and SHELL_CHARACTERS.isdisjoint(word) for word in words[2:]
    )


def _suite_runs(script: str, command: str) -> list[str]:
    """The text after each place where the start script names the suite command as whole words, up to the next such place or the line end, with each run of whitespace made one space; no shell grammar is read."""
    target = " ".join(command.split())
    runs: list[str] = []
    for line in script.replace("\\\n", " ").splitlines():
        text = " ".join(line.split())
        ends: list[tuple[int, int]] = []
        at = text.find(target)
        while at >= 0:
            end = at + len(target)
            before, after = text[at - 1 : at], text[end : end + 1]
            if not _name_character(before) and not (
                _name_character(after) or after in {":", "-", "."}
            ):
                ends.append((at, end))
            at = text.find(target, at + 1)
        for (_, end), (start, _) in zip(ends, [*ends[1:], (len(text), 0)]):
            runs.append(text[end:start])
    return runs


def _name_character(character: str) -> bool:
    return character.isalnum() or character == "_"


def _has_flag(run: str, flag: str) -> bool:
    """The run holds the flag name, then `=` or a space, at most one quote, the exact value, at most one quote, and then the run end or one of space, `;`, `&`, `|`, `)`, `>`, `<` or a backtick."""
    name, _, value = flag.partition("=")
    at = run.find(name)
    while at >= 0:
        before = run[at - 1 : at]
        if not (_name_character(before) or before == "-") and _value_follows(
            run[at + len(name) :], value
        ):
            return True
        at = run.find(name, at + 1)
    return False


def _value_follows(rest: str, value: str) -> bool:
    if rest[:1] not in {"=", " "}:
        return False
    rest = rest[1:]
    rest = rest[1:] if rest[:1] in {'"', "'"} else rest
    if not rest.startswith(value):
        return False
    after = rest[len(value) :]
    after = after[1:] if after[:1] in {'"', "'"} else after
    return after[:1] in {"", " ", ";", "&", "|", ")", ">", "<", "`"}


def _flag_gap(script: str, command: str, flags: tuple[str, ...]) -> str:
    """Empty when every place that names the suite command carries each flag; else how the start script runs it."""
    runs = _suite_runs(script, command)
    if runs and all(_has_flag(run, flag) for run in runs for flag in flags):
        return ""
    return f"runs `{command}` without" if runs else f"does not run `{command}` with"


def _trace_findings(texts: dict[str, str], suite: Suite) -> list[str]:
    where = f"{suite.package}/package.json" if suite.package else "package.json"
    try:
        manifest = json.loads(texts.get(where, ""))
    except ValueError:
        return []
    groups = [manifest.get(group) for group in ("dependencies", "devDependencies")]
    if not any(
        isinstance(group, dict) and "@playwright/test" in group for group in groups
    ):
        return []
    name = suite.command.split()[-1]
    if not one_playwright_run(str(manifest.get("scripts", {}).get(name, ""))):
        why = (
            f"{where}:1 script `{name}` is not one `playwright test` command, so `{CI_RUN}` "
            f"cannot add `{TRACE_FLAGS.strip()}` and a failed run keeps no trace; make `{name}` "
            "run `playwright test` with no other command"
        )
        return [why]
    gap = _flag_gap(texts.get(SCRIPT, ""), suite.command, tuple(TRACE_FLAGS.split()))
    if not gap:
        return []
    why = (
        f"{SCRIPT}:1 {gap} `{TRACE_FLAGS.strip()}`, so a failed run "
        f"keeps no trace; run `{suite.command}{TRACE_FLAGS}` in its `e2e` mode "
        "as a direct command or inside `$( )`"
    )
    return [why]


def _report_findings(texts: dict[str, str], suite: Suite) -> list[str]:
    gap = _flag_gap(texts.get(SCRIPT, ""), suite.command, (FLUTTER_REPORT,))
    if not gap:
        return []
    why = (
        f"{SCRIPT}:1 {gap} `{FLUTTER_REPORT}`, so a failed run "
        f"keeps no JSON report; add `{FLUTTER_REPORT}` right after `{suite.command}` in its `e2e` "
        "mode and keep its other arguments, as a direct command or inside `$( )`"
    )
    return [why]


def recording_findings(names: list[str], texts: dict[str, str]) -> list[str]:
    """#1536: each CI job that runs the local stack's E2E mode keeps a readable recording of the suite's output folder when it fails, reads no secret, a Playwright suite runs with the trace flags and a `flutter test` suite writes its JSON report."""
    suite, _ = e2e_suite(names, texts)
    folder = output_folder(suite)
    kind = suite.kind if suite else ""
    findings = (
        _trace_findings(texts, suite)
        if suite and kind == "bun"
        else _report_findings(texts, suite)
        if suite and kind == "flutter"
        else []
    )
    for name in names:
        text = texts.get(name, "")
        if not ci_file(name) or not runs_command(text, CI_RUN):
            continue
        gitlab = name == ".gitlab-ci.yml" or name.startswith(".gitlab/")
        findings.extend(
            (_gitlab_recording if gitlab else _github_recording)(name, text, folder)
        )
    return findings


def local_stack_findings(
    backends: list[str], names: list[str], texts: dict[str, str]
) -> list[str]:
    """Findings for a project whose environments are active; empty when it tracks no backend config (`project_backends`)."""
    if not backends:
        return []
    script = texts.get(SCRIPT)
    if script is None:
        services = " and ".join(backends)
        missing = (
            f"{SCRIPT}:1 is missing; add the local start command `{START}`: it starts the {services} "
            f"backend in Docker with a pinned CLI, applies migrations and seed data, and serves "
            f"the app with {LOCAL_FILE}; with `e2e` it runs the E2E suite instead"
        )
        findings = [missing]
    else:
        findings = _script_findings(script, backends, names, texts)
    readme = next((name for name in names if name.lower() == "readme.md"), "README.md")
    if SCRIPT not in texts.get(readme, ""):
        findings.append(
            f"{readme}:1 does not name `{START}`; name the local start command in its run section"
        )
    suite, missing_suite = e2e_suite(names, texts)
    if suite is None:
        findings.append(missing_suite)
    if not runs_local_e2e(names, texts):
        findings.append(
            f"no CI job runs `{CI_RUN}`; it starts the local stack and runs the E2E suite against {LOCAL_FILE}"
        )
    elif not runs_local_e2e(names, texts, CI_STOP):
        findings.append(
            f"no CI step runs `{CI_STOP}` after the E2E run; run it in an `if: always()` step so the job removes its stack"
        )
    return findings


def recording_hits(names: list[str], texts: dict[str, str]) -> list[str]:
    """The recording findings of a project with a backend, when its CI runs the local stack's E2E mode."""
    if not runs_local_e2e(names, texts):
        return []
    return recording_findings(names, texts)
