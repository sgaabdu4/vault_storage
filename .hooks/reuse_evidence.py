"""Whether a project job already did its work on this tree, from the host's own Actions records (#1617)."""

import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from gate_config import JsonValue

EVENTS = ("pull_request", "push")
MAX_AGE_DAYS = 7
MAX_STEPS_BACK = 2
MAX_CALL_DEPTH = 2
LOCAL_WORKFLOWS = "./.github/workflows/"
BREAKS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
NOT_COVERED = (
    "no covering commit: this run is not a branch push or a release pull request "
    "of a project with a shipping policy."
)

Record = dict[str, JsonValue]
Local = tuple[str, int, str]


@dataclass
class _Step:
    """A covering commit of the walk: its head, and whether it is a release request's head rather than a base push's merged request head."""

    head: str
    release: bool


def reuse_command(root: Path, job: str) -> int:
    reused, reason = _answer(root, job)
    value = "true" if reused else "false"
    print(f"reused={value}\nReason: {BREAKS.sub(' ', reason)}", flush=True)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with Path(output).open("a", encoding="utf-8") as file:
            file.write(f"reused={value}\n")
    return 0


def _answer(root: Path, job: str) -> tuple[bool, str]:
    local = _local(root, job)
    if isinstance(local, str):
        return False, local
    try:
        covered = _covering(root)
    except (ValueError, OSError) as error:
        return False, f"no covering commit: {error}."
    if covered is None:
        return False, NOT_COVERED
    try:
        return _evidence(root, job, local, covered)
    except (ValueError, OSError) as error:
        return False, f"the lookup failed: {error}."


def _local(root: Path, job: str) -> Local | str:
    """The repository, the run now and the workflow file, each read from the environment or the checkout before any host call; else why one refuses."""
    from ci_usage import _workflow_path
    from shipping import _repo

    own = os.environ.get("GITHUB_JOB", "")
    if job != own:
        return f"--job {job} names another job; GITHUB_JOB is {own or 'not set'}."
    path = _workflow_path()
    if not path:
        return "GITHUB_WORKFLOW_REF names no workflow file."
    read: list[str] = []
    try:
        if refusal := _workflow_refusal(root, path, job, read) or _ran_refusal(
            root, read
        ):
            return refusal
    except (ValueError, OSError, ImportError) as error:
        return f"the workflow file cannot be read: {error}."
    current = os.environ.get("GITHUB_RUN_ID", "")
    if not (current.isascii() and current.isdigit() and int(current) > 0):
        return "GITHUB_RUN_ID is not a run id."
    try:
        repository = _repo(os.environ.get("GITHUB_REPOSITORY"), "workflow")
    except ValueError:
        return "GITHUB_REPOSITORY is not an owner/name repository."
    return repository, int(current), path


def _workflow_refusal(root: Path, path: str, job: str, read: list[str]) -> str | None:
    """Why the checkout's workflow file lets another job's record carry the name `job`; None when only this job can."""
    import yaml

    from shipping import ShippingError

    read.append(path)
    try:
        jobs = _read_jobs(root / path)
    except yaml.YAMLError as error:
        raise ShippingError(f"{path} is not valid YAML") from error
    if isinstance(jobs, str):
        return f"{path} {jobs}."
    spec = jobs.get(job)
    if not isinstance(spec, dict):
        return f"{path} has no job {job}."
    if "uses" in spec:
        return f"job {job} calls a reusable workflow."
    if refusal := _name_refusal(jobs, job):
        return refusal
    strategy = spec.get("strategy")
    if isinstance(strategy, dict) and "matrix" in strategy:
        return f"job {job} is expanded by a matrix."
    for key, other in jobs.items():
        if (
            isinstance(other, dict)
            and "uses" in other
            and (refusal := _called_refusal(root, other["uses"], job, 1, read))
        ):
            return f"job {key} calls {refusal}"
    return None


def _ran_refusal(root: Path, read: list[str]) -> str | None:
    """Why the files that the rule read may not be those the run used: each must be byte-equal in the checkout and in the commit of `GITHUB_WORKFLOW_SHA`."""
    import hashlib

    from shipping import ShippingError, git

    sha = os.environ.get("GITHUB_WORKFLOW_SHA", "")
    if len(sha) not in (40, 64) or not all(char in "0123456789abcdef" for char in sha):
        return f"GITHUB_WORKFLOW_SHA is not a commit id, so {read[0]} cannot be compared with the run's workflow commit; set it to the commit id of the run's workflow file."
    try:
        listing = git(
            root,
            "--no-lazy-fetch",
            "--literal-pathspecs",
            "ls-tree",
            "-z",
            sha,
            "--",
            *read,
        )
    except ShippingError:
        return f"the run's workflow commit {sha} or its tree is not in this clone, so {read[0]} cannot be compared with it; fetch that commit, then run reuse again."
    blobs = {}
    for entry in listing.split("\0"):
        meta, _, name = entry.partition("\t")
        blobs[name] = meta.rpartition(" ")[2]
    digest = hashlib.sha1 if len(sha) == 40 else hashlib.sha256
    for path in read:
        if path not in blobs:
            return f"{path} is not in the run's workflow commit {sha}; check out that commit, or fetch it."
        data = (root / path).read_bytes()
        if (
            digest(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
            != blobs[path]
        ):
            return f"{path} differs from the run's workflow commit {sha}; check out that commit with no local changes, or fetch it."
    return None


def _called_refusal(
    root: Path, uses: object, job: str, depth: int, read: list[str]
) -> str | None:
    """Why a called workflow can run an inner job whose key is `job`, as such a job asks with the caller's file; None when no called file can."""
    import yaml

    if depth > MAX_CALL_DEPTH:
        return f"workflows more than {MAX_CALL_DEPTH} levels deep."
    if not isinstance(uses, str) or not _local_file(uses):
        return f"{uses}, which is not a local file of this checkout."
    if not (root / uses).is_file():
        return f"{uses}, which is missing."
    read.append(uses.removeprefix("./"))
    try:
        jobs = _read_jobs(root / uses)
    except yaml.YAMLError:
        return f"{uses}, which is not valid YAML."
    if isinstance(jobs, str):
        return f"{uses}, which {jobs}."
    if job in jobs:
        return f"{uses}, which has a job {job}."
    for inner in jobs.values():
        if (
            isinstance(inner, dict)
            and "uses" in inner
            and (refusal := _called_refusal(root, inner["uses"], job, depth + 1, read))
        ):
            return refusal
    return None


def _read_jobs(path: Path) -> dict[object, object] | str:
    """The `jobs` mapping of a workflow file whose keys the host reads as written; else why not: a key that two mapping keys fold into, or a job key that is no string."""
    import yaml

    from ci_jobs import workflow_jobs

    text = path.read_text(encoding="utf-8")
    builder = yaml.SafeLoader("")
    nodes, seen = [yaml.compose(text, Loader=yaml.SafeLoader)], set()
    while nodes:
        node = nodes.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            keys = [builder.construct_object(key, deep=True) for key, _ in node.value]
            if any(key in keys[:index] for index, key in enumerate(keys)):
                return "has a repeated or folded key"
            nodes.extend(child for pair in node.value for child in pair)
        elif isinstance(node, yaml.SequenceNode):
            nodes.extend(node.value)
    jobs = workflow_jobs(yaml.safe_load(text))
    if not all(isinstance(key, str) for key in jobs):
        return "has a job key that is not a plain string"
    return jobs


def _local_file(uses: str) -> bool:
    """Whether `uses` names one file of the checkout's workflow folder, decided by the shape of the path and not by the letters of the name."""
    if not uses.startswith(LOCAL_WORKFLOWS):
        return False
    name = uses.removeprefix(LOCAL_WORKFLOWS)
    return (
        not any(part in name for part in ("/", "@", "${{"))
        and name not in (".", "..")
        and name.endswith((".yml", ".yaml"))
    )


def _name_refusal(jobs: dict[object, object], job: str) -> str | None:
    """Why a job's display name could be `job` without being the asking job; each name must be a plain string."""
    for key, other in jobs.items():
        name = other.get("name", key) if isinstance(other, dict) else key
        if not isinstance(name, str):
            return f"job {key} has a name that is not a plain string."
        if key == job and "${{" in name:
            return f"job {key} has a name with an expression."
        if key == job and name != job:
            return f"job {job} has the display name {name}."
        if key != job and _can_give(parts := _display_parts(name, other), job):
            if len(parts) > 1:
                return f"job {key} has a name with an expression."
            return f"job {key} also has the display name {job}."
    return None


def _display_parts(name: str, spec: object) -> list[str]:
    """The literal parts of the display names that `name` can give, with any text between each two; a `'` or a missing `}}` leaves the rest unknown, and a caller with an expression gains an unknown tail."""
    parts: list[str] = []
    start = 0
    while (opening := name.find("${{", start)) >= 0:
        parts.append(name[start:opening])
        closing = name.find("}}", opening + 3)
        if closing < 0 or "'" in name[opening:closing]:
            return [*parts, ""]
        start = closing + 2
    parts.append(name[start:])
    if len(parts) > 1 and isinstance(spec, dict) and "uses" in spec:
        parts.append("")
    return parts


def _can_give(parts: list[str], job: str) -> bool:
    """Whether the parts, with any text in each gap and spaces trimmed from the ends, can give `job`, which holds no space."""
    filled = [index for index, part in enumerate(parts) if part.strip()]
    if not filled:
        return len(parts) > 1
    first, last = filled[0], filled[-1]
    core = parts[first : last + 1]
    head = ".*" if first > 0 and not core[0][0].isspace() else ""
    tail = ".*" if last < len(parts) - 1 and not core[-1][-1].isspace() else ""
    core[0] = core[0].lstrip()
    core[-1] = core[-1].rstrip()
    if any(char.isspace() for char in "".join(core)):
        return False
    return re.fullmatch(head + ".*".join(map(re.escape, core)) + tail, job) is not None


def _covering(root: Path) -> _Step | None:
    from ci_usage import covering_revision, reuse_case
    from shipping import load_policy

    policy = load_policy(root, required=False)
    case = None if policy is None else reuse_case(root, policy["base"])
    if case is None or case[2] is not None:
        return None
    return _Step(covering_revision(root, None, case[0], case[1]), bool(case[1]))


def _evidence(root: Path, job: str, local: Local, step: _Step) -> tuple[bool, str]:
    """The newest allowed run on `head` decides; a record that skipped a step leads back at most two steps to the run that did the work."""
    from shipping import newest_run

    repository, current, _workflow = local
    left_out = {current: "is this run"}
    runs, back = _runs(root, repository, step.head), 0
    while True:
        refused: list[str] = []
        kept = [
            run for run in runs if not _left_out(refused, run, local, step, left_out)
        ]
        if not kept:
            return False, (
                f"no earlier run on {step.head} counts: "
                f"{'; '.join(refused) or 'none found'}."
            )
        run = newest_run(kept)
        done, reason, skipped = _judged(root, repository, run, job, step.head)
        if done and back:
            reason = f"{reason[:-1]}, {back} step{'s' if back > 1 else ''} back."
        if done or not skipped or back == MAX_STEPS_BACK:
            return done, reason
        back += 1
        try:
            step = _pushed_step(root, run, step.head)
        except ValueError as error:
            return False, f"step {back} back has no covering commit: {error}."
        runs = _runs(root, repository, step.head)


def _runs(root: Path, repository: str, head: str) -> list[Record]:
    from shipping import _api_items

    return _api_items(
        root,
        f"repos/{repository}/actions/runs?head_sha={head}&per_page=100",
        "workflow_runs",
        "workflow runs",
    )


def _left_out(
    refused: list[str], run: Record, local: Local, step: _Step, left_out: dict[int, str]
) -> bool:
    why = _refused_run(run, local, step, left_out)
    if why:
        refused.append(why)
    return why is not None


def _pushed_step(root: Path, run: Record, revision: str) -> _Step:
    """The merged request head of the push that `run` tested."""
    from ci_usage import covering_revision
    from shipping import _text

    branch = _text(run, "head_branch", "workflow run")
    head = covering_revision(root, None, f"refs/heads/{branch}", "", revision)
    return _Step(head, False)


def _refused_run(
    run: Record, local: Local, step: _Step, left_out: dict[int, str]
) -> str | None:
    """Why a run on the step's head is not evidence before its record is read; a request run tested a merge, never the head's own tree."""
    from shipping import _object, _repo, _run_identity, _sha, _text

    repository, _current, workflow = local
    run_id = _run_identity(run, "id")
    if run_id in left_out:
        return f"run {run_id} {left_out[run_id]}"
    if run.get("head_repository") is None:
        return f"run {run_id} has no head repository"
    sides = [
        _repo(_object(run.get(side), f"workflow run {side}").get("full_name"), "run")
        for side in ("repository", "head_repository")
    ]
    event = _text(run, "event", "workflow run")
    path = _text(run, "path", "workflow run")
    sha = _sha(run.get("head_sha"), "workflow run")
    merged = (
        f"with a base that {step.head} is not shown to contain"
        if step.release
        else "and does not count on a base push"
    )
    for failed, why in (
        (sides[0] != repository, f"is in {sides[0]}"),
        (sides[1] != repository, f"has its head in {sides[1]}"),
        (sha != step.head, f"is on {sha}"),
        (event not in EVENTS, f"was started by {event}"),
        (path != workflow, f"is from {path}"),
        (event == "pull_request", f"is a request run, which tested a merge {merged}"),
    ):
        if failed:
            return f"run {run_id} {why}"
    return None


def _judged(
    root: Path, repository: str, run: Record, job: str, head: str
) -> tuple[bool, str, bool]:
    """The newest attempt of the newest allowed run decides, before any test of success."""
    from shipping import ShippingError, _api_items, _run_identity, _text

    run_id, attempt = _run_identity(run, "id"), run.get("run_attempt")
    if type(attempt) is not int or attempt < 1:
        raise ShippingError("workflow run has no valid run_attempt")
    where = f"run {run_id} attempt {attempt}"
    if (status := _text(run, "status", "workflow run")) != "completed":
        return False, f"{where} is {status}.", False
    if (conclusion := _text(run, "conclusion", "workflow run")) != "success":
        return False, f"{where} ended {conclusion}.", False
    jobs = _api_items(
        root,
        f"repos/{repository}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100",
        "jobs",
        "workflow jobs",
    )
    named = [record for record in jobs if _text(record, "name", "workflow job") == job]
    if len(named) != 1:
        return False, f"{where} has {len(named) or 'no'} jobs named {job}.", False
    return _did_the_work(named[0], f"job {job} in {where}", attempt, head)


def _did_the_work(
    record: Record, where: str, attempt: int, head: str
) -> tuple[bool, str, bool]:
    """Whether the record did the work, why, and whether only a skipped step refused it."""
    from shipping import ShippingError, _object, _text, _timestamp

    if record.get("run_attempt") != attempt:
        return (
            False,
            f"{where} is a record of attempt {record.get('run_attempt')}.",
            False,
        )
    if (status := _text(record, "status", "workflow job")) != "completed":
        return False, f"{where} is {status}.", False
    if (conclusion := _text(record, "conclusion", "workflow job")) != "success":
        return False, f"{where} ended {conclusion}.", False
    steps = record.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ShippingError("workflow job has no steps")
    faults: list[str] = []
    skipped: list[str] = []
    for item in steps:
        step = _object(item, "workflow job step")
        name = _text(step, "name", "workflow job step")
        if (ended := _text(step, "conclusion", "workflow job step")) == "skipped":
            skipped.append(
                f"{where} skipped the step {name}, so it did not do the work."
            )
        elif ended != "success":
            faults.append(f"{where} has the step {name} that ended {ended}.")
    completed = _text(record, "completed_at", "workflow job")
    if time.time() - _timestamp(completed, "workflow job") > MAX_AGE_DAYS * 86400:
        faults.append(
            f"{where} ended at {completed}, more than {MAX_AGE_DAYS} days ago."
        )
    if faults or skipped:
        return False, (faults or skipped)[0], not faults
    return True, f"{where} did its work on {head}, which has this tree.", False
