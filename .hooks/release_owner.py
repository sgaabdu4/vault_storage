"""One run owns staging from its deploy to the end of its test: the staging deploy jobs of a project's GitHub workflows and GitLab pipeline, judged by the group that holds each one, and by one group for them all (#1665)."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from release_deploys import environment_words
from release_expressions import cut_points
from release_staging import (
    Document,
    Unread,
    and_arms,
    environment,
    events_of,
    field,
    flat,
    github_needs,
    names,
    needed_jobs,
    refs,
    staged,
    templates,
)
from staging_runs import (
    OTHER,
    deploying_branches,
    environment_name,
    github_runs,
    github_value,
    gitlab_runs,
    limits,
)

PRODUCTION_WORDS = frozenset(("production", "prod"))

PER_RUN = ("github.run_id", "github.run_number", "github.run_attempt", "github.sha")
PER_RUN += ("github.event.after", "github.event.head_commit")
PER_PIPELINE = ("CI_COMMIT_SHA", "CI_COMMIT_SHORT_SHA", "CI_JOB_ID")
PER_PIPELINE += ("CI_PIPELINE_ID", "CI_PIPELINE_IID")
PULL_EVENTS = frozenset(("pull_request", "pull_request_target"))
# Each expression that is false on a push to `develop`, with the pull request events it cancels for.
NO_CANCEL_ON_DEVELOP = {
    "${{ github.event_name == 'pull_request' }}": frozenset(("pull_request",)),
    "${{ github.event_name != 'push' }}": PULL_EVENTS,
    "${{ github.ref != 'refs/heads/develop' }}": PULL_EVENTS,
    "${{ startsWith(github.ref, 'refs/pull/') }}": frozenset(("pull_request",)),
}
# A part of a group that differs between a push run and a pull request run. The ref of a `pull_request_target` run is a branch, so it can be the ref of a push.
APART = re.compile(
    r"github\.(?:head_ref|event_name|event\.number|event\.pull_request\.number)\b"
)
OWN_REF = re.compile(r"github\.(?:ref|ref_name)\b")
BY_BRANCH = re.compile(r"github\.(?:ref|ref_name|head_ref)\b")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")
OF_A_REQUEST = re.compile(
    r"github\.event_name\s*==\s*'pull_request(?:_target)?'"
    r"|github\.(?:base_ref|event\.pull_request\.base\.ref)\s*==\s*'[^']+'"
)
MERGE_REQUEST = re.compile(r"""\$CI_PIPELINE_SOURCE == (["'])merge_request_event\1""")
GITHUB_FIX = (
    "Give the workflow a `concurrency` group that every such run shares, with no "
    "`cancel-in-progress: true` and with `queue: max`, as else a new run cancels the one "
    "that waits; a deploy and its test in one job may hold it on the job"
)
OWN_CHECK = "In the test, first compare the served revision with its own commit"


@dataclass
class Deploy:
    """A staging deploy job: where its job line is, the groups that hold staging, the tests after it, the branches that deploy (None when unread) and its environment's name."""

    file: str
    line: int
    job: str
    tests: list[str]
    groups: list[str]
    fix: str
    branches: set[str] | None
    environment: str | None

    def finding(self) -> str:
        """The line that an update records: it holds only this job, so another job or file does not change it."""
        return (
            f"{self.file}:{self.line}: job `{self.job}` deploys to staging, and no one run "
            f"owns staging; {self.fix}. {OWN_CHECK}"
        )


def job_lines(text: str, github: bool) -> dict[str, int]:
    """The line of each job's key in the file."""
    import yaml

    try:
        document = list(yaml.compose_all(text, Loader=yaml.SafeLoader))[-1]
    except (yaml.YAMLError, IndexError):
        return {}
    pairs = document.value if isinstance(document, yaml.MappingNode) else []
    if github:
        jobs = next((v for k, v in pairs if k.value == "jobs"), None)
        pairs = jobs.value if isinstance(jobs, yaml.MappingNode) else []
    return {str(k.value): k.start_mark.line + 1 for k, _ in pairs}


def is_staging_deploy(job: dict[object, object]) -> bool:
    """A preview alone is a copy of its own request, so it is not the one staging environment; `deployment: false` only reads the environment's secrets."""
    named = job.get("environment")
    if isinstance(named, dict) and named.get("deployment") is False:
        return False
    return "staging" in environment_words(environment(job))


def after_it(needs: dict[str, list[str] | None], deploy: str) -> list[str]:
    """The jobs that run after the deploy job, directly or through other jobs."""
    readable: dict[str, list[str] | None] = {j: n or [] for j, n in needs.items()}
    return [job for job in staged(readable, [deploy]) if job != deploy]


def tests_of(
    jobs: dict[str, dict[object, object]],
    needs: dict[str, list[str] | None],
    deploy: str,
    requests: set[str],
    runs: Callable[[str], bool],
) -> list[str]:
    """The jobs after the deploy that can test it: no job of requests alone, no job of production alone and none after one, and each one that runs in the staging pipeline."""
    live = {
        j
        for j, b in jobs.items()
        if PRODUCTION_WORDS.intersection(environment_words(environment(b)))
        and not is_staging_deploy(b)
    }
    live |= {after for job in live for after in after_it(needs, job)}
    return [j for j in after_it(needs, deploy) if j not in live | requests and runs(j)]


def github_of_requests(job: dict[object, object]) -> bool:
    """Whether the job runs only for a pull request, or never."""
    if job.get("if") is False:
        return True
    try:
        condition = field(job, "if", str)
        arms: list[str] = [] if condition is None else and_arms(condition)
    except Unread:
        return False
    return any(OF_A_REQUEST.fullmatch(arm) for arm in arms)


def of_one_run(group: str) -> bool:
    """Whether a push run shares the group with no other run: a part of it names the run or the commit, and no ref comes in the same part."""
    return any(
        any(word in part for word in PER_RUN) and OWN_REF.search(part) is None
        for part in EXPRESSION.findall(group)
    )


def cancels(concurrency: object, events: set[str]) -> bool:
    """Whether the text shows that a newer run can stop a push to `develop` that holds this group."""
    if not isinstance(concurrency, dict):
        return False
    group = str(concurrency.get("group"))
    if of_one_run(group):
        return False
    cancel = concurrency.get("cancel-in-progress", False)
    if not isinstance(cancel, str) or cancel not in NO_CANCEL_ON_DEVELOP:
        return github_value(cancel or False, "develop", "push") is True
    by_ref = OWN_REF.search(group) is not None and "github.base_ref" not in group
    return any(
        not (APART.search(group) or (by_ref and event == "pull_request"))
        for event in NO_CANCEL_ON_DEVELOP[cancel] & events
    )


def group_of(concurrency: object, events: set[str]) -> str | None:
    """The group of a `concurrency` value that two runs share and that keeps the running one; None when it has none."""
    group = concurrency.get("group") if isinstance(concurrency, dict) else concurrency
    if not isinstance(group, str) or any(word in group for word in PER_RUN):
        return None
    return None if cancels(concurrency, events) else group


def github_deploys(
    name: str, loaded: Document, lines: dict[str, int], base: str, release: str
) -> list[Deploy]:
    """The staging deploy jobs of a workflow; none when its triggers cannot be read. GitHub frees a job's group when the job ends, so a later job needs the workflow's group."""
    document, jobs = loaded
    try:
        triggers = events_of(document)
        events = {str(event) for event in triggers}
    except Unread:
        return []
    if events and events <= PULL_EVENTS | {"workflow_call"}:
        return []
    top = document.get("concurrency")
    needs = github_needs(jobs)
    requests = {j for j, b in jobs.items() if github_of_requests(b)}
    event = "push" if "push" in events else None
    if event is None and len(events) == 1:
        event = next(iter(events))
    found: list[Deploy] = []
    for job, body in jobs.items():
        if job in requests or not is_staging_deploy(body):
            continue
        branches = deploying_branches(jobs, needs, job, triggers)
        known = (branches or set()) - {OTHER}
        staging_branches = known - {release} or known or {base}
        runs = partial(
            github_runs, jobs, needs, job, branches=staging_branches, event=event
        )
        tests = tests_of(jobs, needs, job, requests, runs)
        groups = [group_of(top, events)]
        if not tests and not cancels(top, events):
            groups.append(group_of(body.get("concurrency"), events))
        held = [group for group in groups if group is not None]
        line, named = lines.get(job, 1), environment_name(body)
        found.append(Deploy(name, line, job, tests, held, GITHUB_FIX, branches, named))
    return found


def merge_request_if(condition: object) -> bool:
    """Whether a rule's `if` holds only in a merge request pipeline."""
    if not isinstance(condition, str) or cut_points(condition, "||") != []:
        return False
    cuts = cut_points(condition, "&&")
    if cuts is None:
        return False
    ends = [0, *(c + 2 for c in cuts)], [*cuts, len(condition)]
    return any(
        MERGE_REQUEST.fullmatch(condition[a:b].strip())
        for a, b in zip(*ends, strict=True)
    )


def gitlab_of_requests(job: dict[object, object]) -> bool:
    """Whether only a merge request pipeline gets the job."""
    try:
        if "rules" in job:
            live = [
                rule
                for rule in flat(job["rules"])
                if not (isinstance(rule, dict) and rule.get("when") == "never")
            ]
            return bool(live) and all(
                isinstance(rule, dict) and merge_request_if(rule.get("if"))
                for rule in live
            )
        return "only" in job and set(refs(job["only"])) == {"merge_requests"}
    except Unread:
        return False


def stage_needs(
    data: dict[object, object], jobs: dict[str, dict[object, object]]
) -> dict[str, list[str] | None]:
    """The jobs that each job runs after: those it needs, or, with no `needs`, each job of an earlier stage."""
    try:
        listed = names(data.get("stages", ["build", "test", "deploy"]))
    except Unread:
        listed: list[str] = []
    order = [".pre", *(s for s in listed if s not in (".pre", ".post")), ".post"]
    at = {
        job: order.index(stage)
        for job, body in jobs.items()
        if isinstance(stage := body.get("stage", "test"), str) and stage in order
    }
    needs = needed_jobs(jobs)
    for job, body in jobs.items():
        if job in at and "needs" not in body and needs[job] == []:
            needs[job] = [other for other in at if at[other] < at[job]]
    return needs


def gitlab_tests(
    jobs: dict[str, dict[object, object]],
    data: dict[object, object],
    deploy: str,
    test: str,
    branch: str,
    default: str,
) -> bool:
    """Whether the text shows that the test runs in a pipeline that deployed: it has the deploy's own limits, or they hold on the staging branch."""
    body = jobs[test]
    if templates(data, data.get(test)) is None:
        return False
    if limits(body) == limits(jobs[deploy]):
        return True
    return gitlab_runs(body, branch, default) is True


def gitlab_deploys(
    name: str, loaded: Document, lines: dict[str, int], base: str, release: str
) -> list[Deploy]:
    """The staging deploy jobs of the pipeline; the group is the `resource_group` that the job shares with each job after it, none of them `interruptible`. A job that extends a template of another file is not read."""
    data, jobs = loaded
    default = data.get("default")
    stops = isinstance(default, dict) and default.get("interruptible") is True
    needs = stage_needs(data, jobs)
    requests = {j for j, b in jobs.items() if gitlab_of_requests(b)}
    found: list[Deploy] = []
    for job, body in jobs.items():
        if job in requests or not is_staging_deploy(body):
            continue
        if templates(data, data.get(job)) is None:
            continue
        runs = partial(gitlab_tests, jobs, data, job, branch=base, default=release)
        tests = tests_of(jobs, needs, job, requests, runs)
        group = body.get("resource_group")
        held = (
            isinstance(group, str)
            and not any(word in group for word in PER_PIPELINE)
            and all(
                jobs[j].get("resource_group") == group
                and jobs[j].get("interruptible", stops) is not True
                for j in [job, *tests]
            )
        )
        fix = (
            f"Give `{job}` and each job after it the same `resource_group` and no "
            "`interruptible: true`; set its process mode to `oldest_first` through the GitLab API"
        )
        owned = [group] if held and isinstance(group, str) else []
        line, named = lines.get(job, 1), environment_name(body)
        found.append(Deploy(name, line, job, tests, owned, fix, set(), named))
    return found


def shared_key(group: str, file: str) -> str:
    """The group as the host compares it: no case or spaces, and `github.workflow` differs for each file."""
    key = "".join(group.split()).casefold()
    return f"{key} {file}" if "github.workflow" in key else key


def held_by(deploy: Deploy) -> str:
    groups = " and ".join(f"`{group}`" for group in deploy.groups)
    return f"`{deploy.file}` job `{deploy.job}` holds {groups}"


def split_groups(owned: list[Deploy]) -> tuple[list[Deploy], str]:
    """The deploys of one environment that no shared group owns, and why."""
    keys = [{shared_key(g, d.file): g for g in d.groups} for d in owned]
    common = set(keys[0]).intersection(*keys[1:])
    if not common:
        held = ", ".join(held_by(deploy) for deploy in owned)
        return (
            owned,
            f"the deploy jobs hold different groups: {held}; give each the same group",
        )
    branches: set[str] = set().union(*(d.branches or set() for d in owned))
    many = OTHER in branches or len(branches) > 1
    if not many or any(not BY_BRANCH.search(keys[0][key]) for key in common):
        return [], ""
    group = keys[0][min(common)]
    why = f"`{group}` is another group for each branch and more than one branch deploys; use one group with no branch name"
    return owned, why


def judged(deploys: list[Deploy]) -> tuple[list[str], list[str]]:
    """The findings of one host's deploys, and why for each: each deploy that no run owns; else, for the deploys of one environment, each one when they hold different groups, or a group for each branch while more than one branch deploys."""
    hits: list[str] = []
    why: list[str] = []
    environments: dict[object, list[Deploy]] = {}
    for at, deploy in enumerate(deploys):
        if deploy.groups:
            environments.setdefault(deploy.environment or at, []).append(deploy)
            continue
        listed = ", ".join(f"`{test}`" for test in deploy.tests)
        end = f"{listed} ends" if listed else "its test ends"
        hits.append(deploy.finding())
        why.append(
            f"`{deploy.file}` job `{deploy.job}`: no run holds staging until {end}"
        )
    for owned in environments.values():
        refused, reason = split_groups(owned)
        hits += [deploy.finding() for deploy in refused]
        why += [reason] if reason else []
    return hits, why


def owner_hits(
    files: list[tuple[str, str, Document]], base: str, release: str
) -> tuple[list[str], list[str]]:
    """The staging owner findings of the CI files, each given with its text and its loaded document, and their reasons; the groups of one host are compared across its files. `base` is the branch that deploys staging when no file names one."""
    github: list[Deploy] = []
    gitlab: list[Deploy] = []
    for name, text, loaded in files:
        workflow = name != ".gitlab-ci.yml"
        if not any(is_staging_deploy(job) for job in loaded[1].values()):
            continue
        lines = job_lines(text, workflow)
        if workflow:
            github += github_deploys(name, loaded, lines, base, release)
        else:
            gitlab += gitlab_deploys(name, loaded, lines, base, release)
    (hub, hub_why), (lab, lab_why) = judged(github), judged(gitlab)
    return hub + lab, hub_why + lab_why
