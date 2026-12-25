"""The Hard Eng workflow must block: each step that calls the hooks is a generated one, and nothing in its job turns a failure into a pass."""

import re
from collections.abc import Container, Iterable, Mapping
from pathlib import Path, PurePosixPath

TOOLS = r'(?:bun x --package="\$MISE_PACKAGE" mise|"\$\{mise_command\[@\]\}")'
CHECK_COMMAND = (
    r"(?:MISE_FETCH_REMOTE_VERSIONS_CACHE=\w+ )?"
    rf"(?:{TOOLS} --no-config exec (?:[\w@.-]+ |\"\$\{{tools\[@\]\}}\" )+-- uv run --no-project --with pyyaml python"
    r"|python3(?: -B)?)"
    r' \.hooks/hard-eng\.py (?:check|impact) --base "\$BASE_SHA"'
    r"(?: --(?:only|skip)-language \w+)?"
    r'(?: --shard (?:rest|merge|"\$SHARD"))?'
    r'(?: >> "\$GITHUB_OUTPUT" \|\| (?:echo docs_only=false|printf \'runner=[\w.-]+\\napple=(?:true|false)\\n\') >> "\$GITHUB_OUTPUT")?'
)
LAUNCHER = re.compile(
    r'if \[\[ -n "\$(?P<name>[A-Z_]+)" \]\]; then mise_command=\("\$(?P=name)"\); fi'
)
LANGUAGE_FLAG = re.compile(r"--(only|skip)-language (\w+)")
GENERATED_LINES = [
    re.compile(pattern)
    for pattern in (
        CHECK_COMMAND,
        r"\{",
        r'\} >> "\$GITHUB_ENV"',
        r'echo "(?:MISE_DATA_DIR|MISE_CACHE_DIR|MISE_STATE_DIR|BUN_INSTALL_CACHE_DIR)=\$\{\w+:-\$RUNNER_TEMP/hard-eng-tools/[\w/]+\}"',
        r'echo "MISE_PACKAGE=@jdxcode/mise-\$\(uname -s \| tr \'\[:upper:\]\' \'\[:lower:\]\'\)-\$\(echo "\$RUNNER_ARCH" \| tr \'\[:upper:\]\' \'\[:lower:\]\'\)@[\w.+-]+"',
        r'read -r -a tools <<< "\$SDK_TOOLS \$\{EXTRA_SDK_TOOLS:-\}"',
        r'SDK_TOOLS="\$\{SDK_TOOLS//[\w@.-]+/\}"',
        r'if \[ "\$CHECKS" != success \] \|\| \[ "\$TESTS" != success \]; then',
        r'echo "checks: \$CHECKS, tests: \$TESTS"',
        r"exit 1",
        r"fi",
        r'mise_command=\(bun x --package="\$MISE_PACKAGE" mise\)',
        LAUNCHER.pattern,
        rf"{TOOLS} --no-config install (?:[\w@.-]+ |\"\$\{{tools\[@\]\}}\" )+&&",
        r'python3 \.hooks/hard-eng\.py local-stack changed --base "\$BASE_SHA" >> "\$GITHUB_OUTPUT"',
    )
]
STEP_IF = re.compile(
    r"(?:steps\.impact\.outputs\.proven != 'true' && )?"
    r"steps\.impact\.outputs\.docs_only (?:==|!=) 'true'"
    r"(?: && needs\.[\w-]+\.result == '(?:skipped|success)')?"
)
JOB_IF = re.compile(r"\$\{\{ !cancelled\(\) \}\}")
APPLE_IF = re.compile(r"\$\{\{ needs\.impact\.outputs\.apple != 'false' \}\}")
STEP_ENV = {
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "MISE_GITHUB_TOKEN",
    "BASE_SHA",
    "SDK_TOOLS",
    "PNPM_CONFIG_STORE_DIR",
    "PNPM_CONFIG_CACHE_DIR",
    "CHECKS",
    "TESTS",
    "EXTRA_SDK_TOOLS",
    "HARD_ENG_NATIVE_DATA_DIR",
}
BASE_VALUES = {
    "${{ inputs.base_sha || github.event.pull_request.base.sha || github.event.before }}",
    "${{ github.event.pull_request.base.sha || github.event.before }}",
}
SPACES = re.compile(r"\s+")
SAFE_FALSE = {False, "false", "${{ false }}"}
CACHE_HIT_GUARD = '{ [ "$MISE_CACHE_HIT" = true ] || '
CACHE_HIT_VALUE = "${{ steps.mise-cache.outputs.cache-hit }}"
TRIGGERS = {"pull_request", "workflow_call"}
JOIN_CONDITION = "if: ${{ !cancelled() }}"
GREEN = "can end green without a successful `check --shard rest` of the same pipeline"
UNPROVEN = "does not prove that it ends green only after a successful `check --shard rest` of the same run"
NOT_GREEN = {
    f"contains(needs.*.result,'{result}')"
    for result in ("failure", "cancelled", "skipped")
}
SHELL_TESTS = (("test ", ""), ("[ ", " ]"), ("[[ ", " ]]"))
SHELL_VALUES = (("${{ needs.", ".result }}"), ("${", "}"), ("$", ""))
SHELL_SIGNS = "&|<>()`#\\"
STATUS_CHECKS = ("success(", "always(", "cancelled(", "failure(")
GUARD_BLOCK = [
    'if [ "$CHECKS" != success ] || [ "$TESTS" != success ]; then',
    'echo "checks: $CHECKS, tests: $TESTS"',
    "exit 1",
    "fi",
]
APPLE_BLOCK = [
    'echo "impact: $IMPACT, linux: $LINUX, apple: $APPLE"',
    '[ "$IMPACT" = success ] && [ "$LINUX" = success ] && { [ "$APPLE" = success ] || [ "$APPLE" = skipped ]; }',
]
YAML_WORDS = {"true", "false", "yes", "no", "on", "off", "null", "y", "n"}
FIX = "the Hard Eng job and its check steps must be blocking and must be the steps that setup generates; restore the generated step or run setup again"


def hard_eng_workflow(name: str, root: Path | None = None) -> bool:
    if not name.endswith(("hard-eng.yml", ".gitlab-ci.yml")):
        return False
    path = PurePosixPath(name)
    if path.name == "hard-eng.yml" and ".github" in path.parts:
        return True
    if name != ".gitlab-ci.yml":
        return False
    if root is None:
        return True
    from forge import detect_forge

    return detect_forge(root) == "gitlab"


def _valid_mise_cache_producer(job: dict[str, object]) -> bool:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return False
    producers = [
        step
        for step in steps
        if isinstance(step, dict) and step.get("id") == "mise-cache"
    ]
    if len(producers) != 1:
        return False
    step = producers[0]
    params = step.get("with")
    if not (
        str(step.get("uses", "")).startswith(
            ("actions/cache@", "actions/cache/restore@")
        )
        and isinstance(params, dict)
        and not step.get("env")
        and not step.get("working-directory")
        and str(params.get("path", "")).strip() == "${{ env.MISE_DATA_DIR }}/installs"
        and "restore-keys" not in params
        and not params.get("lookup-only")
    ):
        return False
    key = str(params.get("key", ""))
    return all(
        token in key
        for token in (
            "runner.os",
            "runner.arch",
            "env.MISE_PACKAGE",
            "steps.impact.outputs.tools",
        )
    )


def step_hits(step: dict[str, object], *, valid_cache: bool = True) -> list[str]:
    hits = []
    for key in ("shell", "working-directory"):
        if key in step:
            hits.append(f"the check step sets {key}")
    if step.get("continue-on-error", False) not in SAFE_FALSE:
        hits.append("the check step sets continue-on-error")
    if "if" in step and not STEP_IF.fullmatch(str(step["if"]).strip()):
        hits.append(f"the check step runs only when {step['if']!r}")
    hits += env_hits(step)
    env = step.get("env")
    has_cache_hit = (
        valid_cache
        and isinstance(env, dict)
        and str(env.get("MISE_CACHE_HIT", "")).strip() == CACHE_HIT_VALUE
        and (
            "SDK_TOOLS" not in env
            or "steps.impact.outputs.tools" in str(env["SDK_TOOLS"])
        )
    )
    for line in str(step.get("run", "")).splitlines():
        text = SPACES.sub(" ", line.strip())
        if (
            has_cache_hit
            and text.startswith(CACHE_HIT_GUARD)
            and text.endswith("; } &&")
            and " --no-config install " in text
        ):
            text = text.removeprefix(CACHE_HIT_GUARD).removesuffix("; } &&") + " &&"
        if text and not any(form.fullmatch(text) for form in GENERATED_LINES):
            hits.append(f"the check step holds {text!r}")
    return hits


def env_hits(step: dict[str, object]) -> list[str]:
    hits = []
    env = step.get("env")
    for key, value in (env if isinstance(env, dict) else {}).items():
        if key not in STEP_ENV and not key.startswith("MISE_"):
            hits.append(f"the check step sets the variable {key}")
        elif key == "BASE_SHA" and str(value).strip() not in BASE_VALUES:
            hits.append(f"the check step sets BASE_SHA to {value!r}")
        elif key == "MISE_CACHE_HIT" and str(value).strip() != CACHE_HIT_VALUE:
            hits.append(f"the check step sets MISE_CACHE_HIT to {value!r}")
    for name in sorted(launcher_names(step)):
        if name == "CI" or name.startswith(("GITHUB_", "RUNNER_")):
            hits.append(
                f"the check step runs ${name}, which the runner sets, as the Mise launcher"
            )
        if isinstance(env, dict) and name in env:
            hits.append(f"the check step sets the launcher variable {name}")
    return hits


def launcher_names(step: dict[str, object]) -> set[str]:
    return {
        match["name"]
        for line in str(step.get("run", "")).splitlines()
        if (match := LAUNCHER.fullmatch(SPACES.sub(" ", line.strip())))
    }


def job_hits(
    job: dict[str, object],
    workflow: dict[str, object],
    names: set[str],
    job_id: object,
) -> list[str]:
    hits = []
    if job.get("continue-on-error", False) not in SAFE_FALSE:
        hits.append("the job sets continue-on-error")
    allowed = APPLE_IF if job_id == "apple" else JOB_IF
    if "if" in job and not allowed.fullmatch(str(job["if"]).strip()):
        hits.append(f"the job runs only when {job['if']!r}, so it can be skipped")
    for scope, holder in (("job", job), ("workflow", workflow)):
        defaults = holder.get("defaults")
        run = defaults.get("run") if isinstance(defaults, dict) else None
        for key in ("shell", "working-directory"):
            if isinstance(run, dict) and key in run:
                hits.append(f"the {scope} defaults set {key}")
        env = holder.get("env")
        for key in ("BASE_SHA", "PATH", "MISE_CACHE_HIT", *sorted(names)):
            if isinstance(env, dict) and key in env:
                hits.append(f"the {scope} sets the variable {key}")
    return hits


def trigger_hits(name: str, data: dict[object, object]) -> list[str]:
    triggers = data.get("on", data.get(True))
    events = (
        {triggers}
        if isinstance(triggers, str)
        else set(triggers)
        if isinstance(triggers, (list, dict))
        else set()
    )
    if not events & TRIGGERS:
        return [f"{name}:1 runs on {sorted(map(str, events))} only: {FIX}"]
    return [
        f"{name}:1 filters pull_request by {key}, so some pull requests get no check: {FIX}"
        for key in sorted(narrowing_filters(triggers))
    ]


def narrowing_filters(triggers: object) -> set[str]:
    event = triggers.get("pull_request") if isinstance(triggers, dict) else None
    if not isinstance(event, dict):
        return set()
    return {
        str(key)
        for key, value in event.items()
        if key != "branches" or not covers_every_branch(value)
    }


def covers_every_branch(patterns: object) -> bool:
    """A branches list with `**` and no `!` entry matches every pull request."""
    names = [patterns] if isinstance(patterns, str) else patterns
    return (
        isinstance(names, list)
        and "**" in names
        and not any(str(name).startswith("!") for name in names)
    )


type Place = tuple[object, int, str]


def line_of(
    text: str, place: Place, spans: "dict[tuple[str, int], tuple[int, int, int]]"
) -> int:
    """The step's line; the scan's first finding reads the step spans into `spans` for the rest."""
    from ci_cache import step_line, step_spans

    if not spans:
        spans.update(step_spans(text))
    job_id, index, first = place
    return step_line(text, job_id, index, (first,), spans)


def skip_hits(
    name: str,
    text: str,
    words: list[tuple[str, str, Place]],
    spans: "dict[tuple[str, int], tuple[int, int, int]]",
) -> list[str]:
    only = {language for kind, language, _ in words if kind == "only"}
    return [
        f"{name}:{line_of(text, place, spans)} skips {language} with no job that checks only {language}: {FIX}"
        for kind, language, place in words
        if kind == "skip" and language not in only
    ]


def skippable_jobs(jobs: dict[object, object]) -> set[object]:
    """The jobs a condition can skip: each job with a condition other than the run-after-any-result one, and every job that needs a skipped job and does not run after any result."""
    skipped = {
        name
        for name, job in jobs.items()
        if isinstance(job, dict)
        and "if" in job
        and not JOB_IF.fullmatch(str(job["if"]).strip())
    }
    while True:
        more = {
            name
            for name, job in jobs.items()
            if isinstance(job, dict)
            and name not in skipped
            and not JOB_IF.fullmatch(str(job.get("if", "")).strip())
            and skipped.intersection(waited(job))
        }
        if not more:
            return skipped
        skipped |= more


def waited(job: dict[object, object]) -> list[object]:
    needs = job.get("needs")
    return (
        [needs] if isinstance(needs, str) else needs if isinstance(needs, list) else []
    )


def join_edits(
    rest: list[object],
    named: Container[object],
    needs: list[str],
    condition: list[str],
    guards: Iterable[str] = (),
) -> list[str]:
    """What a person must write so that a join cannot end green when a job of `rest`, the jobs that together run every rest gate, did not succeed. The forge file gives the jobs that the join names, and the edits for the `needs`, the condition and the guards that it lacks."""
    unnamed = any(job not in named for job in rest)
    return [*(needs if unnamed else []), *condition, *guards]


type Choice = tuple[str, list[str]]


def join_lines(name: str, joins: dict[object, list[Choice]]) -> list[str]:
    """One line for each join that no complete set of rest jobs makes safe. Each choice for a join is a reason and the edits that make the join safe with one such set."""
    lines = []
    for job, choices in joins.items():
        reason, edits = min(choices, key=lambda choice: len(choice[1]))
        if len(edits) > 1:
            edits = [f"({place}) {edit}" for place, edit in enumerate(edits, 1)]
        if edits:
            lines.append(f"{name}:1 job `{job}` {reason}: {', '.join(edits)}")
    return lines


def yaml_name(job: object) -> str:
    """The job name as one YAML value, in quotes when YAML reads the bare name as something else."""
    import json

    name = str(job)
    plain = (
        name[:1].isalpha()
        and name == " ".join(name.split())
        and all(sign.isalnum() or sign in "_-./ " for sign in name)
        and name.lower() not in YAML_WORDS
    )
    return name if plain else json.dumps(name, ensure_ascii=False)


def needs_edit(join: object, *jobs: list[object]) -> str:
    others = (yaml_name(job) for part in jobs for job in part if job != join)
    names = ", ".join(dict.fromkeys(others))
    return f"set `needs: [{names}]` in job `{join}`"


def circle_edits(join: object, waits: Mapping[object, list[object]]) -> list[str]:
    """What must go when a job that the join waits for, itself or through others, waits for the join; `waits` holds the new list of the join."""
    seen = [job for job in waits[join] if job != join]
    for job in seen:
        more = waits.get(str(job), [])
        seen += [other for other in more if other not in seen and other != join]
    return [
        f"remove `{join}` from `needs` of job `{job}`, because jobs that wait for each other in a circle never start"
        for job in seen
        if join in waits.get(str(job), [])
    ]


def either(jobs: list[object]) -> str:
    return " or ".join(f"job `{job}`" for job in jobs)


def has_shards(config: str | Path | None) -> bool:
    """A gate of the project's config is sharded; with the folder of the project, the file is read only here, after an unsafe join is found."""
    import json

    from ci_jobs import is_sharded

    if isinstance(config, Path):
        path = config / "hard-eng.gates.json"
        config = path.read_text() if path.is_file() else None
    try:
        data = json.loads(config or "{}")
    except ValueError:
        return False
    return isinstance(data, dict) and is_sharded(data)


def _runs_for_swift(job: object) -> bool:
    """The generated condition: the job runs in each run where the impact job does not prove that no Swift check is needed."""
    return (
        isinstance(job, dict)
        and waited(job) == ["impact"]
        and APPLE_IF.fullmatch(str(job.get("if", "")).strip()) is not None
    )


def _failed(name: object, job: object) -> str:
    """The condition of a step that must stop the join; a Swift job that the impact job leaves out is no failure."""
    result = f"needs.{name}.result"
    if _runs_for_swift(job):
        return f"needs.impact.result != 'success' || {result} != 'success' && {result} != 'skipped'"
    return f"{result} != 'success'"


def _inside(text: str, pairs: Iterable[tuple[str, str]]) -> str:
    """The text between the first pair that it starts and ends with, or nothing."""
    for start, end in pairs:
        if text.startswith(start) and text.endswith(end):
            return text[len(start) : len(text) - len(end)]
    return ""


def _tested(text: str, chain: str, signs: tuple[str, ...]) -> list[str]:
    """The values that the text compares with `success`, when it is nothing but such shell tests joined by `chain`; else none."""
    values: list[str] = []
    for part in text.split(chain):
        before, _, compared = _inside(part.strip(), SHELL_TESTS).partition('"')
        value, _, tail = compared.partition('"')
        name = _inside(value, SHELL_VALUES).replace("-", "_")
        words = [f" {sign} {q}success{q}" for sign in signs for q in ("", "'", '"')]
        if before or not name.isidentifier() or tail not in words:
            return []
        values.append(value)
    return values


def _only_fails(lines: list[str], result: str) -> bool:
    """The lines print plain text and then end the step with `exit 1`."""
    from ci_jobs import without_comment

    return lines[-1:] == ["exit 1"] and all(
        without_comment(line).startswith("echo ")
        and not any(sign in line for sign in SHELL_SIGNS)
        and "${{" not in line.replace(result, "")
        for line in lines[:-1]
    )


def _shell_guards(run: str, result: str, env: Mapping[object, object]) -> bool:
    """The step is one line of shell tests, or starts with an `if` block, that fails when `result` is not `success`."""
    names = [key for key, value in env.items() if value == result]
    own = {result, *(f"${key}" for key in names), *(f"${{{key}}}" for key in names)}
    if own.intersection(_tested(run, "&&", ("=", "=="))):
        return True
    first, *rest = _shell_lines(run.replace("; then ", "; then\n")) or [""]
    if rest[:1] != ["then"] or "fi" not in rest:
        return False
    tested = _tested(first.removeprefix("if "), "||", ("!=",))
    return (
        first.startswith("if ")
        and not own.isdisjoint(tested)
        and _only_fails(rest[1 : rest.index("fi")], result)
    )


def _shell_lines(run: str) -> list[str]:
    lines = run.replace(";", "\n").splitlines()
    return [line.strip() for line in lines if line.strip()]


def _stops(condition: str, name: object, job: object) -> bool:
    """The condition of a step is true when job `name` did not succeed: the printed one, or one that joins it to others with `||`."""
    if condition.startswith("${{") and condition.endswith("}}"):
        condition = condition[3:-2].strip()
    terms = {term.strip() for term in condition.replace(", '", ",'").split("||")}
    others = "".join(terms - NOT_GREEN)
    return condition == _failed(name, job) or (
        (_failed(name, None) in terms or terms >= NOT_GREEN)
        and not set("([").intersection(others)
    )


def _guards(step: object, name: object, job: object) -> bool:
    """One of the closed forms of a step that fails when job `name` did not succeed."""
    if not isinstance(step, dict):
        return False
    result, run = f"${{{{ needs.{name}.result }}}}", str(step.get("run")).strip()
    keys = set(step) - {"name", "id", "timeout-minutes", "env"}
    env = step.get("env", {})
    if not isinstance(env, dict) or keys - {"if"} != {"run"}:
        return False
    if "if" in keys:
        return _stops(str(step["if"]).strip(), name, job) and _only_fails(
            _shell_lines(run), result
        )
    lines = [" ".join(line.split()) for line in run.splitlines()]
    if lines == APPLE_BLOCK and env.get("IMPACT") == "${{ needs.impact.result }}":
        after_impact = isinstance(job, dict) and waited(job) in ([], ["impact"])
        return env.get("LINUX") == result or (
            env.get("APPLE") == result and after_impact
        )
    if lines[:4] == GUARD_BLOCK:
        return result in (env.get("CHECKS"), env.get("TESTS"))
    return _shell_guards(run, result, env)


def read_run(step: Mapping[object, object]) -> tuple[str, str]:
    """The `run` text of a step with its `\\` lines joined, and the same text with no comments and quotes; that text is empty when the step does not name Hard Eng."""
    from ci_jobs import without_comment

    raw = str(step.get("run")).replace("\\\n", " ")
    if "hard-eng" not in raw:
        return raw, ""
    return raw, "\n".join(without_comment(line) for line in raw.splitlines())


def _steps(job: object) -> list[dict[object, object]]:
    steps = job.get("steps") if isinstance(job, dict) else None
    return [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


def _scopes(*steps: dict[object, object]) -> set[str]:
    """What the check commands of the steps cover; a command that a line only prints is none."""
    from ci_jobs import CHAIN_OPERATORS, HARD_ENG_CHECK_COMMAND, check_scope

    found = set()
    for step in steps:
        _, text = read_run(step)
        for command in HARD_ENG_CHECK_COMMAND.finditer(text):
            line = text[: command.start()].rpartition("\n")[2]
            before = CHAIN_OPERATORS.split(line)[-1].lstrip()
            if not before.startswith(("echo ", "printf ")):
                found.add(check_scope(command[0].replace("--shard=", "--shard ")))
    return found


def _all_languages(job: dict[object, object]) -> dict[object, object]:
    """The job with no language flag in its check commands, to ask what its steps cover."""
    steps = [{**s, "run": LANGUAGE_FLAG.sub("", read_run(s)[0])} for s in _steps(job)]
    return {**job, "steps": steps}


def _by_itself(name: object, job: dict[object, object]) -> dict[object, object]:
    """The job as the only one, with no wait: a rest job that GitHub skips has no `success`, so the guard of the join fails."""
    return {name: {key: value for key, value in job.items() if key != "needs"}}


def _rest_sets(
    jobs: dict[object, object], scopes: dict[object, set[str]]
) -> list[list[object]]:
    """Each set of jobs that runs every rest gate in each run: one job, or the jobs that split the check by language."""
    from ci_jobs import job_covers

    def covers(name: object, job: dict[object, object]) -> bool:
        whole = scopes[name] & {"rest", ""}
        if _runs_for_swift(job):
            job = {key: value for key, value in job.items() if key != "if"}
        judged = _by_itself(name, job)
        return any(job_covers(name, job, judged, scope) for scope in whole)

    alone: list[list[object]] = []
    split: list[object] = []
    flags: set[tuple[str, str]] = set()
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        if not _runs_for_swift(job) and covers(name, job):
            alone.append([name])
            continue
        languages = {
            flag
            for step in _steps(job)
            for flag in LANGUAGE_FLAG.findall(read_run(step)[1])
        }
        if _runs_for_swift(job) and languages != {("only", "swift")}:
            continue
        if languages and covers(name, _all_languages(job)):
            split.append(name)
            flags |= languages
    skipped = {language for kind, language in flags if kind == "skip"}
    complete = skipped and skipped <= {lang for kind, lang in flags if kind == "only"}
    return [*alone, split] if complete else alone


def _missing_rest(jobs: dict[object, object]) -> tuple[object, str]:
    """The job that runs the rest check only under a condition, or a new one, and the edit that completes it."""
    from ci_jobs import job_always_runs, skips_a_run, step_runs_check

    for name, job in jobs.items():
        if not isinstance(job, dict) or not job_always_runs(
            name, _by_itself(name, job)
        ):
            continue
        for step in _steps(job):
            if skips_a_run(step) and step_runs_check(job, step, "rest"):
                return (
                    name,
                    f"remove the condition `if: {step['if']}` from the `check --shard rest` step of job `{name}`",
                )
    new = "rest"
    while new in jobs:
        new += "-checks"
    return (
        new,
        f'add a job `{new}` with the runner, the tools and the `BASE_SHA` of your other check jobs, and with this step: `- run: python3 .hooks/hard-eng.py check --base "$BASE_SHA" --shard rest`',
    )


def _own_rest_edits(
    name: object, job: dict[object, object], check: str, *, in_each_run: bool
) -> list[str]:
    """What the join lacks when it runs the rest gates itself: they must run in a step before the merge, and no step from there to the merge may run after a failed one. `in_each_run` is False while another edit still removes the condition of the rest step."""
    from ci_jobs import job_covers, step_runs_check

    steps = _steps(job)
    merges = [at for at, step in enumerate(steps) if "merge" in _scopes(step)]
    before = _all_languages({**job, "steps": steps[: merges[0]]})
    rests = [
        at
        for at, step in enumerate(_steps(before))
        if any(step_runs_check(before, step, scope) for scope in ("rest", ""))
    ]
    first = rests[0] + 1 if rests else merges[0]
    covered = not in_each_run or any(
        job_covers(name, before, _by_itself(name, before), scope)
        for scope in ("rest", "")
    )
    order = (
        f"move {check} to a step before the `check --shard merge` step of job `{name}`"
    )
    return [
        *([] if rests and covered else [order]),
        *(
            f"remove the condition `if: {steps[at]['if']}` from step {at + 1} of job `{name}`, because Hard Eng cannot prove that this step is skipped after a failed step"
            for at in range(first, merges[-1] + 1)
            if any(
                word in "".join(str(steps[at].get("if")).lower().split())
                for word in STATUS_CHECKS
            )
        ),
    ]


def _join_choice(
    name: object,
    rest: list[object],
    missing: list[str],
    jobs: dict[object, object],
    scopes: dict[object, set[str]],
) -> Choice:
    """The reason and the edits that make a GitHub join safe with one set of jobs that runs every rest gate."""
    job = jobs[name]
    assert isinstance(job, dict)
    parts = [other for other, found in scopes.items() if "part" in found]
    others = [other for other in rest if other != name]
    swift = any(_runs_for_swift(jobs.get(other)) for other in others)
    waits = [*(["impact"] if swift else []), *others]
    known = {k: waited(j) for k, j in jobs.items() if isinstance(j, dict)}
    check = _own_check(scopes[name])
    own = (
        _own_rest_edits(name, job, check, in_each_run=not missing)
        if name in rest
        else []
    )
    skips = others or waited(job)
    runs = JOB_IF.fullmatch(str(job.get("if", "")).strip()) or not skips
    edits = [
        *missing,
        *own,
        *join_edits(
            waits,
            waited(job),
            [
                needs_edit(name, waited(job), parts, waits),
                *circle_edits(name, {**known, name: [*waited(job), *parts, *waits]}),
            ],
            []
            if runs
            else [
                f"set `{JOIN_CONDITION}` on job `{name}`, because a join that GitHub skips after a failed {either(skips)} counts as passed"
            ],
            [
                f"add this as the first step of job `{name}`: `- {{if: {_failed(other, jobs.get(other))}, run: exit 1}}`"
                for other in others
                if not any(
                    _guards(step, other, jobs.get(other)) for step in _steps(job)
                )
            ],
        ),
    ]
    if own and len(edits) == len(own):
        return own_reason(check), edits
    return UNPROVEN, edits


def _own_check(found: set[str]) -> str:
    return "`check --shard rest`" if "rest" in found else "the whole `check`"


def own_reason(check: str) -> str:
    return f"runs {check} itself, but not in the form that Hard Eng can prove"


def github_joins(jobs: dict[object, object]) -> dict[object, list[Choice]]:
    """For each join, a choice for each set of jobs that runs every rest gate."""
    scopes = {name: _scopes(*_steps(job)) for name, job in jobs.items()}
    joins = [name for name, found in scopes.items() if "merge" in found]
    if not joins:
        return {}
    if sets := _rest_sets(jobs, scopes):
        return {
            name: [_join_choice(name, rest, [], jobs, scopes) for rest in sets]
            for name in joins
        }
    new, edit = _missing_rest(jobs)
    return {
        name: [
            _join_choice(name, [name], [], jobs, scopes)
            if new not in jobs and scopes[name] & {"", "rest"}
            else _join_choice(name, [new], [edit], jobs, scopes)
        ]
        for name in joins
    }


type Needs = tuple[object, list[object]]
type PipelineJob = tuple[list[set[str]], Needs, list[str], tuple[int, str]]


def pipeline_job(job: dict[object, object], stages: object) -> PipelineJob:
    """What each script line of a GitLab job checks, its `needs` and the one of each merge request rule, each place that also runs it after a failed job, and its stage with the number of that stage. GitLab takes the first rule that matches, so no rule after one for each merge request counts."""
    from gitlab_ci import (
        _disjoint_from_mr,
        _flatten_rules,
        _flatten_script,
        _matches_every_mr,
        _script_check_scopes,
    )

    rules = job.get("rules")
    reached: list[dict[object, object]] = []
    for rule in _flatten_rules(rules if isinstance(rules, list) else []):
        condition = str(rule.get("if") or "") if isinstance(rule, dict) else ""
        if not isinstance(rule, dict) or _disjoint_from_mr(condition):
            continue
        reached.append(rule)
        if _matches_every_mr(condition):
            break
    by_job = not reached or any("when" not in rule for rule in reached)
    late = [""] if by_job and job.get("when") == "always" else []
    if any(rule.get("when") == "always" for rule in reached):
        late.append("each merge request rule of ")
    listed = stages if isinstance(stages, list) else ["build", "test", "deploy"]
    order = [".pre", *map(str, listed), ".post"]
    stage = str(job.get("stage", "test"))
    needs = job.get("needs")
    return (
        [
            _script_check_scopes([line])[0]
            for line in _flatten_script(job.get("script"))
        ],
        (needs, [rule.get("needs", needs) for rule in reached]),
        late,
        (order.index(stage) if stage in order else 0, stage),
    )


def _named(needs: object) -> list[object]:
    """The jobs of the same pipeline that a `needs` value names."""
    return [
        entry.get("job") if isinstance(entry, dict) else entry
        for entry in (needs if isinstance(needs, list) else [])
        if not isinstance(entry, dict)
        or not ("pipeline" in entry or "project" in entry)
    ]


def _pipeline_needs(
    job: str, rest: str, parts: list[object], facts: Mapping[str, PipelineJob]
) -> list[str]:
    """The edits that let the join wait for the rest job in each merge request pipeline."""
    _, (needs, by_rule), _, stage = facts[job]
    named = _named(needs)
    edits = []
    if rest not in named:
        mapped = isinstance(needs, list) and any(isinstance(e, dict) for e in needs)
        edits.append(
            f"add `- {yaml_name(rest)}` to `needs` of job `{job}`"
            if mapped
            else needs_edit(job, named, parts, [rest])
        )
    if any(v is not needs and rest not in _named(v) for v in by_rule):
        edits.append(
            f"remove `needs` from each merge request rule of job `{job}`, because it replaces the `needs` of the job and does not name job `{rest}`"
        )
    last = max(facts[str(other)][3] for other in [rest, *parts])
    if last > stage:
        edits.append(
            f"set `stage: {yaml_name(last[1])}` in job `{job}`, because a job cannot name a job of a later stage in `needs`"
        )
    waits: dict[object, list[object]] = {k: _named(f[1][0]) for k, f in facts.items()}
    return edits + circle_edits(job, {**waits, job: [*named, *parts, rest]})


def _pipeline_choice(job: str, rest: str, facts: Mapping[str, PipelineJob]) -> Choice:
    """The reason and the edits that make a GitLab join safe with one job that runs every rest gate."""
    lines, (needs, by_rule), late, _ = facts[job]
    found = set().union(*facts[rest][0])
    if rest == job:
        check = _own_check(found)
        merge = next(at for at, line in enumerate(lines) if "merge" in line)
        own = []
        if not any(line & {"", "rest"} for line in lines[:merge]):
            own.append(
                f"move {check} to a `script` line before the `check --shard merge` line of job `{job}`"
            )
        own += [
            f"set `when: on_success` in {place}job `{job}`, so that it does not run when a job that it waits for failed"
            for place in late
        ]
        return own_reason(check), own
    parts: list[object] = [
        name for name, fact in facts.items() if "part" in set().union(*fact[0])
    ]
    used = [_named(value) for value in by_rule or [needs]]
    edits = join_edits(
        [rest],
        [rest] if all(rest in named for named in used) else [],
        _pipeline_needs(job, rest, parts, facts),
        [
            f"set `when: on_success` in {place}job `{job}`, so that it does not run when job `{rest}` fails"
            for place in late
        ],
    )
    if late:
        more = ", so make each of these changes" if len(edits) > 1 else ""
        return f"{GREEN}{more}", edits
    check = "check --shard rest" if "rest" in found else "check"
    return (
        f"does not name job `{rest}` of the same pipeline in `needs`, so Hard Eng cannot prove that job `{job}` ends green only after a successful `{check}` in job `{rest}`",
        edits,
    )


def pipeline_lines(
    name: str, facts: Mapping[str, PipelineJob], config: str | Path | None
) -> list[str]:
    """The lines for the joins of a GitLab pipeline, from the facts of its jobs. A `config` of None means that the caller knows the project is sharded."""
    scopes = {job: set().union(*fact[0]) for job, fact in facts.items()}
    rests = [job for job, found in scopes.items() if found & {"", "rest"}]
    joins: dict[object, list[Choice]] = {
        job: [_pipeline_choice(job, rest, facts) for rest in rests]
        for job, found in scopes.items()
        if "merge" in found
    }
    lines = join_lines(name, joins)
    return lines if lines and (config is None or has_shards(config)) else []


def _only_calls(workflow: object) -> dict[object, object]:
    """The workflow with no steps: it runs no check, and it still calls other workflows."""
    from ci_jobs import workflow_jobs

    jobs = {
        name: {key: value for key, value in job.items() if key != "steps"}
        for name, job in workflow_jobs(workflow).items()
        if isinstance(job, dict)
    }
    return {**(workflow if isinstance(workflow, dict) else {}), "jobs": jobs}


def policy_gap(texts: Mapping[str, str], sharded: bool) -> str | None:
    """Why no workflow of a GitHub project runs the check on every pull request with a join that is safe, or None when one does."""
    from ci_jobs import parse_workflows, workflow_gap, workflow_jobs

    loaded = parse_workflows(dict(texts))
    gap = workflow_gap(loaded, sharded)
    if gap is not None or not sharded:
        return gap
    unsafe = {
        name: lines[0]
        for name, workflow in loaded.items()
        if (lines := join_lines(name, github_joins(workflow_jobs(workflow))))
    }
    safe = {
        name: _only_calls(data) if name in unsafe else data
        for name, data in loaded.items()
    }
    if workflow_gap(safe, sharded) is None:
        return None
    return next(
        line
        for name, line in unsafe.items()
        if workflow_gap({**safe, name: loaded[name]}, sharded) is None
    )


def check_steps(job: dict[str, object]) -> list[tuple[int, dict[str, object]]]:
    steps = job.get("steps")
    return [
        (index, step)
        for index, step in enumerate(steps if isinstance(steps, list) else [], 1)
        if isinstance(step, dict) and ".hooks/hard-eng.py" in str(step.get("run", ""))
    ]


def step_findings(
    name: str,
    text: str,
    job_id: object,
    job: dict[str, object],
    spans: "dict[tuple[str, int], tuple[int, int, int]]",
) -> tuple[list[str], list[tuple[str, str, Place]]]:
    found: list[str] = []
    words: list[tuple[str, str, Place]] = []
    valid_cache = _valid_mise_cache_producer(job)
    for index, step in check_steps(job):
        first = next(iter(str(step["run"]).strip().splitlines()), "").strip()
        place = (job_id, index, first)
        words += [
            (match[1], match[2], place)
            for match in LANGUAGE_FLAG.finditer(str(step["run"]))
        ]
        if hits := step_hits(step, valid_cache=valid_cache):
            line = line_of(text, place, spans)
            found += [f"{name}:{line} {hit}: {FIX}" for hit in hits]
    return found, words


def workflow_hits(name: str, text: str, config: str | Path | None = None) -> list[str]:
    """Findings for a Hard Eng workflow, read as YAML: only the steps that call the hooks and their job are judged. `config` is the text of the project's gates file, or the folder of the project; with a sharded gate the join is judged too."""
    if name == ".gitlab-ci.yml":
        from gitlab_ci import gitlab_workflow_hits

        return gitlab_workflow_hits(name, text, config=config)
    return _github_workflow_hits(name, text, config)


def _github_workflow_hits(name: str, text: str, config: str | Path | None) -> list[str]:
    try:
        import yaml
    except ImportError:
        return []
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return [f"{name}:1 cannot be read as YAML: {FIX}"]
    if not isinstance(data, dict):
        return [f"{name}:1 is not a workflow: {FIX}"]
    found: list[str] = trigger_hits(name, data)
    jobs = data.get("jobs")
    checks = 0
    words: list[tuple[str, str, Place]] = []
    spans: dict[tuple[str, int], tuple[int, int, int]] = {}
    skipped = skippable_jobs(jobs) if isinstance(jobs, dict) else set()
    for job_id, job in (jobs if isinstance(jobs, dict) else {}).items():
        if not isinstance(job, dict):
            continue
        steps = [step for _, step in check_steps(job)]
        if not steps:
            continue
        if job_id not in skipped:
            checks += sum(" check " in str(step["run"]) for step in steps)
        launchers = set().union(*map(launcher_names, steps))
        found += [
            f"{name}:1 {hit}: {FIX}" for hit in job_hits(job, data, launchers, job_id)
        ]
        step_found, step_words = step_findings(name, text, job_id, job, spans)
        found += step_found
        words += step_words
    found += skip_hits(name, text, words, spans)
    if not checks:
        found.append(f"{name}:1 holds no generated check step: {FIX}")
    if found or config is None or "--shard" not in text or not isinstance(jobs, dict):
        return found
    lines = join_lines(name, github_joins(jobs))
    return lines if lines and has_shards(config) else []
