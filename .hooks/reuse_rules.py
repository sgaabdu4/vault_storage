import re
from collections.abc import Iterator

from ci_jobs import workflow_events, workflow_jobs
from workflow_blocking import TOOLS

REUSE_HEADER = "CI reuse: Keep the steps that did the work visible in the job record."
JOB_KEYS = {
    "name",
    "runs-on",
    "needs",
    "permissions",
    "timeout-minutes",
    "env",
    "defaults",
    "concurrency",
    "outputs",
    "container",
    "services",
    "steps",
}
STEP_KEYS = {
    "name",
    "id",
    "uses",
    "with",
    "run",
    "shell",
    "working-directory",
    "env",
    "timeout-minutes",
    "if",
}
MISE = (
    r"(?:MISE_FETCH_REMOTE_VERSIONS_CACHE=1h )?"
    rf"{TOOLS} --no-config exec "
    r'(?:uv@\d+\.\d+\.\d+|"\$\{tools\[@\]\}") -- '
)
LAUNCH = re.compile(
    rf"(?:python3(?: -B)?|(?:{MISE})?uv run --no-project --with pyyaml python)"
    r" \.hooks/hard-eng\.py reuse(?: (.*))?"
)
HARD_ENG = re.compile(r"(?<![\w.-])hard-eng\.py(?![\w.-])")
REUSE = re.compile(r"(?<![\w.-])reuse(?![\w.-])")
PLAIN = (
    "write the reuse command in a step's `run`, "
    "exactly as in ci-reuse.md, with only `--job <job key>`."
)
EXTRA = re.compile(r"--job [\w-]+(?:[;|&>]|\s+(?!--job\b))")
GATE = re.compile(r"steps\.([A-Za-z_][\w-]*)\.outputs\.reused\s*!=\s*'true'")
SECRET = "use no secret except `secrets.GITHUB_TOKEN`, or run this job without reuse."
OUTSIDE = re.compile(r"(?!secrets\.GITHUB_TOKEN(?![\w.-]))(?i:\bsecrets\b)")
Node = dict[object, object]


def _strings(*values: object) -> Iterator[str]:
    pending = list(values)
    seen: set[int] = set()
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, (dict, list)) and id(item) not in seen:
            seen.add(id(item))
            pending.extend(item.values() if isinstance(item, dict) else item)


def _outside_secret(*values: object) -> bool:
    return any(OUTSIDE.search(text) for text in _strings(*values))


def _asks(value: object) -> bool:
    if not isinstance(value, str) or not (script := HARD_ENG.search(value)):
        return False
    return REUSE.search(value, script.end()) is not None


def _launch_error(run: str, job: str) -> str | None:
    match = LAUNCH.fullmatch(run.removesuffix("\n"))
    if not match:
        if any("hard-eng.py" in line.partition("#")[2] for line in run.splitlines()):
            return "remove the commented reuse command."
        return PLAIN
    args = match[1] or ""
    expected = f"--job {job}"
    if args == expected:
        return None
    if EXTRA.match(args):
        return PLAIN
    return f"pass --job {job} exactly once as a literal."


def _gated(value: object, step_id: str) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2].strip()
    match = GATE.fullmatch(text)
    return match is not None and match[1] == step_id


def _keys(where: str, node: Node, allowed: set[str]) -> list[str]:
    return [
        f"{where}: remove the `{key}` key or run this job without reuse."
        for key in node
        if key not in allowed
    ]


def _step_hits(where: str, step: Node, offset: int, step_id: str) -> list[str]:
    hits = _keys(where, step, STEP_KEYS)
    if _outside_secret(step):
        hits.append(f"{where}: {SECRET}")
    if any(HARD_ENG.search(text) and not _asks(text) for text in _strings(step)):
        hits.append(
            f"{where}: move the step that names hard-eng.py to a job without reuse."
        )
    if offset <= 0 and "if" in step:
        reason = (
            "steps before the reuse step always run"
            if offset < 0
            else "the reuse step always runs"
        )
        hits.append(f"{where}: remove the `if` key: {reason}.")
    if offset > 0 and step_id and not _gated(step.get("if"), step_id):
        gate = f"steps.{step_id}.outputs.reused != 'true'"
        hits.append(f"{where}: set this step's `if` to exactly `{gate}`.")
    return hits


def _job_hits(
    where: str, key: str, job: Node, workflow: Node, steps: list[Node], asks: list[int]
) -> list[str]:
    first = asks[0]
    at = f"{where} step {first + 1}"
    if len(asks) > 1:
        return [
            f"{where} step {i + 1}: {error or 'keep only one reuse step.'}"
            for i in asks
            if (error := _launch_error(str(steps[i]["run"]), key)) or i != first
        ]
    hits = _keys(where, job, JOB_KEYS)
    if job.get("name", key) != key:
        hits.append(f"{where}: omit name or set it to {key} as plain text.")
    if "workflow_call" in workflow_events(workflow):
        hits.append(f"{at}: move reuse to a workflow without workflow_call.")
    if _outside_secret(
        workflow.get("env"), *(v for k, v in job.items() if k != "steps")
    ):
        hits.append(f"{where}: {SECRET}")
    step = steps[first]
    if error := _launch_error(str(step["run"]), key):
        hits.append(f"{at}: {error}")
    step_id = step.get("id")
    if not isinstance(step_id, str) or not step_id.strip():
        hits.append(f"{at}: give the reuse step an id.")
        step_id = ""
    if first == len(steps) - 1:
        hits.append(
            f"{at}: add a work step after the reuse step. Set its `if` to exactly "
            "`steps.<id>.outputs.reused != 'true'`, with the `id` of the reuse step."
        )
    for index, item in enumerate(steps):
        hits.extend(
            _step_hits(f"{where} step {index + 1}", item, index - first, step_id)
        )
    return hits


def _misplaced(node: Node, exclude: str) -> bool:
    values = (v for k, v in node.items() if k not in ("name", exclude))
    return any(_asks(text) for text in _strings(*values))


def _inspect_job(name: str, key: object, job: Node, workflow: Node) -> list[str] | None:
    where = f"{name} job {key}"
    raw = job.get("steps")
    steps: list[Node] = (
        [s if isinstance(s, dict) else {} for s in raw] if isinstance(raw, list) else []
    )
    misplaced = [f"{where}: {PLAIN}"] if _misplaced(job, "steps") else []
    misplaced.extend(
        f"{where} step {i}: {PLAIN}"
        for i, step in enumerate(steps, 1)
        if _misplaced(step, "run")
    )
    asks = [i for i, step in enumerate(steps) if _asks(step.get("run"))]
    if not asks:
        return misplaced or None
    if isinstance(key, str):
        misplaced.extend(_job_hits(where, key, job, workflow, steps, asks))
    return misplaced


def _github_hits(name: str, workflow: Node) -> list[str]:
    jobs = workflow_jobs(workflow)
    hits: list[str] = []
    found = False
    for key, job in jobs.items():
        if not isinstance(job, dict):
            continue
        if (issues := _inspect_job(name, key, job, workflow)) is not None:
            found = True
            hits.extend(issues)
    if found:
        hits.extend(
            f"{name} job {key}: quote the job key so YAML reads it as text."
            for key in jobs
            if not isinstance(key, str)
        )
    return hits


def reuse_hits(name: str, text: str) -> list[str]:
    if name == ".gitlab-ci.yml":
        source = "\n".join(
            row for row in text.splitlines() if not row.lstrip().startswith("#")
        )
        if not _asks(source):
            return []
        line = text.count("\n", 0, text.index("hard-eng.py")) + 1
        return [f"{name}:{line}: remove reuse. It works only on GitHub Actions."]
    if "jobs" not in text or "reuse" not in text or "hard-eng.py" not in text:
        return []
    try:
        import yaml
    except ImportError:
        return []
    try:
        workflow = yaml.safe_load(text)
    except yaml.YAMLError:
        return [f"{name}: fix the YAML before using reuse."]
    if not isinstance(workflow, dict):
        return []
    return _github_hits(name, workflow)
