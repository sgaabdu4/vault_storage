"""No request into the release branch starts a staging deploy job, or a job that needs one, in a GitHub workflow or a GitLab pipeline: read from the document that PyYAML loads, with only exact pass forms, and a value of another shape refused as unread."""

import re
from collections.abc import Callable

from release_deploys import VALUE, Node, staging
from release_expressions import cut_points, unwrapped

GLOB_MARKS = set("*?[+!")
COMPARISON = re.compile(r"\s*([A-Za-z_][\w.-]*)\s*(==|!=)\s*'((?:[^']|'')*)'\s*")
BRANCH_RULE = re.compile(r'\$CI_COMMIT_BRANCH == "[^"$\s]+"')
SHARED = "If another job shares the job's lines through an alias, `!reference`, `extends` or a template, change them so that only the jobs that must not run on the release request get the guard"


class Unread(Exception):
    """A value the staging reader cannot judge, at the place where it reaches it."""


type Document = tuple[dict[object, object], dict[str, dict[object, object]]]


def ci_document(name: str, text: str) -> Document | None:
    """The parsed workflow or pipeline and its jobs, GitLab jobs with their `extends` merged and `!reference` values resolved; None when the file does not load as one."""
    if name == ".gitlab-ci.yml":
        from gitlab_ci import gitlab_pipeline

        return gitlab_pipeline(text)
    import yaml

    try:
        document = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if not isinstance(document, dict):
        return None
    jobs = document.get("jobs")
    return document, {
        str(k): v
        for k, v in (jobs.items() if isinstance(jobs, dict) else [])
        if isinstance(v, dict)
    }


def field[T](mapping: dict[object, object], key: object, *kinds: type[T]) -> T | None:
    """The value at the key; None when the key is absent; Unread when the key holds a value of another type, null included."""
    if key not in mapping:
        return None
    value = mapping[key]
    if not isinstance(value, kinds):
        raise Unread
    return value


def environment(job: dict[object, object]) -> Node | None:
    """The job's environment as the environment reader of the production rule takes it; None when the reader cannot read it."""
    try:
        value = field(job, "environment", str, dict)
        parts = (
            {k: field(value, k, str) for k in ("name", "action")}
            if isinstance(value, dict)
            else {}
        )
    except Unread:
        return None
    return {
        VALUE: value if isinstance(value, str) else "",
        **{k: {VALUE: v} for k, v in parts.items() if v is not None},
    }


def is_staging(job: dict[object, object]) -> bool | None:
    """Whether the job's environment names staging or preview; None when the reader cannot read it."""
    node = environment(job)
    return None if node is None else staging(node)


def names(value: object) -> list[str]:
    """A list of names written as one name or as a list; Unread for any other shape."""
    found = [value] if isinstance(value, str) else value
    if not isinstance(found, list) or not all(isinstance(n, str) for n in found):
        raise Unread
    return found


def admits(event: object, release: str) -> bool | None:
    """Whether a pull request event's branch filters let a request into the release branch start the workflow; None for a filter of another shape or with a pattern."""
    if event is None:
        return True
    if not isinstance(event, dict) or {"branches", "branches-ignore"} <= event.keys():
        return None
    listing = "branches" in event
    try:
        patterns = field(event, "branches" if listing else "branches-ignore", list)
        literal = None if patterns is None else names(patterns)
    except Unread:
        return None
    if literal is None:
        return True
    if not literal:
        return None
    if not listing and release in literal:
        return False
    if any(set(p) & GLOB_MARKS for p in literal):
        return None
    return not listing or release.casefold() in {p.casefold() for p in literal}


def events_of(document: dict[object, object]) -> dict[object, object]:
    """Each event of the workflow with its filters; Unread for another shape."""
    on = field(document, True if True in document else "on", str, list, dict)
    return on if isinstance(on, dict) else dict.fromkeys(names(on))


def request_events(
    document: dict[object, object], release: str
) -> dict[str, bool | None]:
    """Each pull request event of the workflow, with whether it can start on a request into the release branch."""
    try:
        triggers = events_of(document)
    except Unread:
        return {"pull_request": None}
    return {
        event: admits(triggers[event], release)
        for event in ("pull_request", "pull_request_target")
        if event in triggers
    }


def and_arms(condition: str) -> list[str]:
    """The top-level `&&` parts of a GitHub condition without its `${{ }}`, each without the brackets around the whole of it; the whole condition when a top-level `||` joins it; Unread when its quotes, brackets or `${{ }}` do not close."""
    text = condition.strip()
    if text.startswith("${{") and text.endswith("}}"):
        text = text[3:-2]
    if "${{" in text or "}}" in text:
        raise Unread
    cuts, either = cut_points(text, "&&", "'"), cut_points(text, "||", "'")
    if cuts is None or either is None:
        raise Unread
    bounds: list[int] = [] if either else cuts
    parts = [
        text[a:b]
        for a, b in zip(
            [0, *(c + 2 for c in bounds)], [*bounds, len(text)], strict=True
        )
    ]
    return [unwrapped(part.strip()) for part in parts]


def github_needs(
    jobs: dict[str, dict[object, object]],
) -> dict[str, list[str] | None]:
    """The jobs that each job of a workflow needs; None where the reader cannot read its `needs`."""
    needs: dict[str, list[str] | None] = {}
    for job, body in jobs.items():
        try:
            needs[job] = names(field(body, "needs", str, list) or [])
        except Unread:
            needs[job] = None
    return needs


def github_guard(arm: str, release: str, target: bool) -> bool:
    """Whether a condition arm is exactly one that a request into the release branch makes false; the event tests count only in a workflow with no `pull_request_target` event."""
    found = COMPARISON.fullmatch(arm)
    if found is None:
        return False
    side, op, value = found[1], found[2], found[3].replace("''", "'").casefold()
    if op == "!=" and side in ("github.base_ref", "github.event.pull_request.base.ref"):
        return value == release.casefold()
    return not target and (side, op, value) in (
        ("github.event_name", "!=", "pull_request"),
        ("github.event_name", "==", "push"),
    )


def github_stopped(
    jobs: dict[str, dict[object, object]],
    job: str,
    release: str,
    target: bool,
    seen: frozenset[str],
) -> bool | None:
    """Whether no request into the release branch starts the job: its own condition has a guard arm, or it has no condition and needs a stopped job; None when the reader cannot tell."""
    body = jobs.get(job)
    if body is None:
        return None
    if body.get("if") is False:
        return True
    try:
        if (condition := field(body, "if", str)) is not None:
            return any(
                github_guard(arm, release, target) for arm in and_arms(condition)
            )
        needed = names(field(body, "needs", str, list) or [])
    except Unread:
        return None
    after = [
        github_stopped(jobs, n, release, target, seen | {job})
        for n in needed
        if n not in seen
    ]
    return True if True in after else None if None in after else False


def github_staging(
    name: str,
    loaded: tuple[dict[object, object], dict[str, dict[object, object]]],
    release: str,
    done: str,
) -> list[str]:
    """The staging deploy jobs, and the jobs that need them, that a pull request into the release branch starts in one workflow."""
    document, jobs = loaded
    events = request_events(document, release)
    if all(way is False for way in events.values()):
        return []
    target = "pull_request_target" in events
    needs = github_needs(jobs)
    kinds = {job: is_staging(body) for job, body in jobs.items()}
    hits: list[str] = []
    for job, deploy in staged(
        needs, [j for j, k in kinds.items() if k is not False]
    ).items():
        stop = github_stopped(jobs, job, release, target, frozenset())
        if stop:
            continue
        unread = stop is None and not unsure(job, deploy, needs)
        unread = unread or None in events.values()
        way = f"a pull request into `{release}`{blind(unread, job, deploy, needs)}"
        what = role(job, deploy, needs, kinds)
        hits.append(staging_finding(name, job, what, way, done + github_fix(release)))
    return hits


def flat(rules: object) -> list[object]:
    """A rules list with the lists that a resolved `!reference` leaves inside it opened; Unread when it is not a list."""
    from gitlab_ci import _flatten_rules

    if not isinstance(rules, list):
        raise Unread
    return _flatten_rules(rules)


def branch_rule(rule: object) -> bool:
    """A rule whose `if` is exactly one that a merge request pipeline never meets: a branch by name or a push."""
    condition = rule.get("if") if isinstance(rule, dict) else None
    return isinstance(condition, str) and (
        BRANCH_RULE.fullmatch(condition) is not None
        or condition == '$CI_PIPELINE_SOURCE == "push"'
    )


def gitlab_rules(rules: object, release: str, default: str) -> bool | None:
    """How a rules list meets a merge request into the release branch: False when its first rule is the exact release exclusion or every rule is a branch or push rule, True when a rule may match, None when an item is not one the reader can read."""
    items = flat(rules)
    never = {f'$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "{release}"'}
    never |= (
        {"$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == $CI_DEFAULT_BRANCH"}
        if default == release
        else set()
    )
    first = items[0] if items else None
    if (
        isinstance(first, dict)
        and rule_read(first)
        and first.keys() == {"if", "when"}
        and first["when"] == "never"
        and first["if"] in never
    ):
        return False
    if items and all(branch_rule(item) for item in items):
        return False
    return True if all(rule_read(item) for item in items) else None


def rule_read(item: object) -> bool:
    """Whether a rule item is one the reader reads: a mapping with no `!reference`, whose `if` and `when` are absent or strings."""
    if not isinstance(item, dict) or "!reference" in item:
        return False
    try:
        field(item, "if", str)
        field(item, "when", str)
    except Unread:
        return False
    return True


def refs(value: object) -> list[str]:
    """The refs that an `only` or `except` value lists; Unread for a mapping with no `refs`, as the reader does not judge its other keys."""
    found = value.get("refs") if isinstance(value, dict) else value
    return names(found)


def gitlab_met(
    job: dict[object, object], release: str, default: str, made: bool | None
) -> bool | None:
    """Whether a merge request into the release branch starts the job by its own rules, `only` or `except`; `made` for a job with none, as GitLab adds such a job only to the merge request pipelines that the `workflow` rules make."""
    field(job, "when", str)
    limits = {"rules", "only", "except"} & job.keys()
    if "rules" in limits:
        return None if len(limits) > 1 else gitlab_rules(job["rules"], release, default)
    if "except" in limits and "merge_requests" in refs(job["except"]):
        return False
    if "only" in limits:
        return "merge_requests" in refs(job["only"])
    return made


def gitlab_needs(job: dict[object, object]) -> list[tuple[str, bool]]:
    """Each job of this pipeline that this one needs, and whether that need is optional, from its `needs` and from each readable rule that can match a merge request; a need of another pipeline or project names none; Unread for a `needs` that is not a list of names and `job:` mappings."""
    lists = [
        field(job, "needs", list),
        *(
            field(r, "needs", list)
            for r in readable_rules(job.get("rules"))
            if isinstance(r, dict) and not branch_rule(r)
        ),
    ]
    found: list[tuple[str, bool]] = []
    for value in (v for v in lists if v is not None):
        for need in value:
            if isinstance(need, dict) and {"project", "pipeline"} & need.keys():
                continue
            if isinstance(need, dict) and isinstance(need.get("job"), str):
                found.append((need["job"], need.get("optional") is True))
            elif isinstance(need, str):
                found.append((need, False))
            else:
                raise Unread
    return found


def needed_jobs(
    jobs: dict[str, dict[object, object]],
) -> dict[str, list[str] | None]:
    """The jobs that each job needs; None where the reader cannot read its `needs`."""
    needs: dict[str, list[str] | None] = {}
    for job, body in jobs.items():
        try:
            needs[job] = [n for n, _ in gitlab_needs(body)]
        except Unread:
            needs[job] = None
    return needs


def readable_rules(rules: object) -> list[object]:
    """The rule items of a rules value; none when there is none or it is not a list, as the job's own judge reads that."""
    try:
        return flat(rules) if rules is not None else []
    except Unread:
        return []


def templates(
    data: dict[object, object], job: object, seen: frozenset[str] = frozenset()
) -> list[dict[object, object]] | None:
    """The templates that the job extends, directly or through other templates; None when one is not in the file."""
    if not isinstance(job, dict):
        return []
    try:
        parents = names(field(job, "extends", str, list) or [])
    except Unread:
        return None
    found: list[dict[object, object]] = []
    for name in parents:
        parent = data.get(name)
        above = (
            templates(data, parent, seen | {name})
            if isinstance(parent, dict) and name not in seen
            else []
        )
        if not isinstance(parent, dict) or above is None:
            return None
        found += [parent, *above]
    return found


def gitlab_stopped(
    jobs: dict[str, dict[object, object]],
    job: str,
    judge: Callable[[str], bool | None],
    seen: frozenset[str],
) -> bool | None:
    """Whether no merge request into the release branch starts the job: by its own limits, or, with none, through a job it needs without `optional`; None when the reader cannot tell."""
    met = judge(job)
    if met is False:
        return True
    if {"rules", "only", "except"} & jobs[job].keys():
        return False if met else None
    try:
        needed = gitlab_needs(jobs[job])
    except Unread:
        return None
    after = [
        gitlab_stopped(jobs, n, judge, seen | {job})
        for n, optional in needed
        if not optional and n in jobs and n not in seen
    ]
    return True if True in after else None if met is None or None in after else False


def workflow_made(
    data: dict[object, object], release: str, default: str
) -> tuple[bool | None, bool]:
    """Whether the `workflow` rules make a merge request pipeline into the release branch, for the jobs with no limits of their own, and whether they close it to every job; an `include` may hold those rules."""
    workflow = data.get("workflow")
    try:
        rules = field(workflow, "rules", list) if isinstance(workflow, dict) else None
    except Unread:
        return None, False
    if rules is None:
        return (
            None
            if "include" in data
            or workflow is not None
            and not isinstance(workflow, dict)
            else False
        ), False
    try:
        made = gitlab_rules(rules, release, default)
    except Unread:
        return None, False
    return made, made is False


def gitlab_staging(
    name: str,
    loaded: tuple[dict[object, object], dict[str, dict[object, object]]],
    release: str,
    default: str,
    done: str,
) -> list[str]:
    """The staging deploy jobs, and the jobs that need them, that a merge request into the release branch starts in the pipeline."""
    data, jobs = loaded
    made, closed = workflow_made(data, release, default)
    if closed:
        return []

    def judge(job: str) -> bool | None:
        try:
            met = gitlab_met(jobs[job], release, default, made)
        except Unread:
            return None
        return None if met and templates(data, data.get(job)) is None else met

    needs = needed_jobs(jobs)
    kinds = {job: is_staging(body) for job, body in jobs.items()}
    found: dict[str, str] = {}
    for job, deploy in staged(
        needs, [j for j, k in kinds.items() if k is not False]
    ).items():
        stop = gitlab_stopped(jobs, job, judge, frozenset())
        if not stop:
            unread = stop is None and not unsure(job, deploy, needs)
            way = f"a merge request into `{release}`{blind(unread, job, deploy, needs)}"
            what = role(job, deploy, needs, kinds)
            fix = done + gitlab_fix(release)
            found[job] = staging_finding(name, job, what, way, fix)
    joined = chains(found, needs)
    return [hit + together(joined[job]) for job, hit in found.items()]


def chains(
    found: dict[str, str], needs: dict[str, list[str] | None]
) -> dict[str, list[str]]:
    """Each refused job with the refused jobs that one `needs` chain joins it to, in the order of the refusals."""
    groups = {job: {job} for job in found}
    for job in found:
        for need in needs[job] or []:
            if need in groups and groups[need] is not groups[job]:
                joined = groups[job] | groups[need]
                groups.update(dict.fromkeys(joined, joined))
    return {job: [j for j in found if j in groups[job]] for job in found}


def together(jobs: list[str]) -> str:
    if len(jobs) < 2:
        return ""
    listed = ", ".join(f"`{job}`" for job in jobs[:-1])
    return f". Change {listed} and `{jobs[-1]}` together, as a job whose needed job is absent from the pipeline is an error"


def staged(needs: dict[str, list[str] | None], deploys: list[str]) -> dict[str, str]:
    """Each staging deploy job, and each job that needs one directly or through other jobs, with the deploy job it runs after; a job whose `needs` the reader cannot read may run after the first one."""
    found = {job: job for job in deploys}
    found |= {
        job: deploys[0]
        for job, wanted in needs.items()
        if wanted is None and deploys and job not in found
    }
    grew = True
    while grew:
        grew = False
        for job, wanted in needs.items():
            reached = next((found[n] for n in wanted or [] if n in found), "")
            if reached and job not in found:
                found[job] = reached
                grew = True
    return found


def unsure(job: str, deploy: str, needs: dict[str, list[str] | None]) -> bool:
    """Whether the job is refused only because the reader cannot read its `needs`, so it may run after a staging deploy."""
    return job != deploy and needs[job] is None


def role(
    job: str,
    deploy: str,
    needs: dict[str, list[str] | None],
    kinds: dict[str, bool | None],
) -> str:
    """What the job does with staging."""
    if job == deploy:
        return (
            "deploys to staging"
            if kinds[job]
            else "may deploy to staging, as the reader cannot read its `environment`,"
        )
    if unsure(job, deploy, needs):
        return f"may run after the staging deploy job `{deploy}`, as the reader cannot read its `needs`,"
    if kinds[deploy] is None:
        return f"runs after the job `{deploy}`, whose `environment` the reader cannot read,"
    return f"runs after the staging deploy job `{deploy}`"


def blind(
    unread: bool, job: str, deploy: str, needs: dict[str, list[str] | None]
) -> str:
    """The clauses for a trigger, a condition or a deploy job's own `needs` that the reader cannot read."""
    trigger = (
        ", and the reader cannot read its trigger or condition as one that stops such a request"
        if unread
        else ""
    )
    own = job == deploy and needs[job] is None
    return trigger + (", and the reader cannot read its `needs`" if own else "")


def staging_finding(name: str, job: str, what: str, way: str, fix: str) -> str:
    return f"{name}: job `{job}` {what} on {way}; {fix}"


def github_fix(release: str) -> str:
    return (
        f"Make `github.base_ref != '{release}'` one top-level `&&` part of the job's whole condition, "
        f"in a form that YAML loads. {SHARED}. If the job also runs checks that the release request "
        "needs, move the deploy steps to a job of their own first"
    )


def gitlab_fix(release: str) -> str:
    return (
        f'Give it `rules:` whose first item is `if: $CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "{release}"` '
        "with `when: never`, then rules that keep the pipelines it runs in and the `when` it runs with now, "
        f"and remove its `only` and `except`, also those it takes from a template. {SHARED}"
    )


def staging_hits(
    name: str, text: str, loaded: Document | None, release: str, default: str, done: str
) -> list[str]:
    """The staging lines of one CI file; one line for a file that names a staging or preview environment and does not load; none without PyYAML, as the check run that has it judges the file."""
    if loaded is None:
        lower = text.lower()
        return (
            [
                f"{name}: the reader cannot load this file, so it cannot tell which jobs a request into `{release}` starts; make the file load as YAML"
            ]
            if "staging" in lower or "preview" in lower
            else []
        )
    if name == ".gitlab-ci.yml":
        return gitlab_staging(name, loaded, release, default, done)
    return github_staging(name, loaded, release, done)
