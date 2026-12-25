"""The branches that deploy staging, and whether a job after the deploy runs in the staging pipeline, read from exact condition forms; None where a condition cannot be read (#1665)."""

import re
from collections.abc import Callable, Collection

from release_expressions import cut_points, unwrapped
from release_staging import COMPARISON, Unread, flat, names, refs, rule_read

type Truth = bool | None
type Jobs = dict[str, dict[object, object]]

# Stands for each branch that no condition names, and for "a push to any branch".
OTHER = "*"
TRUE_WORDS = ("true", "success()", "always()")
FALSE_WORDS = ("false", "failure()", "cancelled()")
# Words that let a job run although a job it needs did not.
STATUS = ("always()", "failure()", "cancelled()")
STARTS = re.compile(r"startsWith\(\s*github\.ref\s*,\s*'(refs/[^']*)'\s*\)")
QUOTED = re.compile(r"'([^']*)'")
NAMED_BRANCH = re.compile(r"'(?:refs/heads/)?([^']*)'")
ARM = re.compile(r"(.+?)\s*&&\s*'([^']*)'", re.DOTALL)
GITLAB_TEST = re.compile(
    r"""\$(\w+)\s*(==|!=|=~|!~)\s*(?:"([^"]*)"|'([^']*)'|\$(\w+)|(null)|(/.*/i?))"""
)


def joined(
    condition: str, atom: Callable[[str], Truth], ways: tuple[str, str], marks: str
) -> Truth:
    """The value of a condition of `||`, `&&`, `!(...)` and brackets, from the value of each atom; None when the atoms do not decide it."""
    text = unwrapped(condition.strip())
    for joint, decides in zip(ways, (True, False), strict=True):
        cuts = cut_points(text, joint, marks)
        if cuts is None:
            return None
        if cuts:
            starts = [0, *(at + len(joint) for at in cuts)]
            values = [
                joined(text[a:b], atom, ways, marks)
                for a, b in zip(starts, [*cuts, len(text)], strict=True)
            ]
            if decides in values:
                return decides
            return None if None in values else not decides
    if text.startswith("!") and not text.startswith("!="):
        value = joined(text[1:], atom, ways, marks)
        return None if value is None else not value
    return atom(text)


def bare(condition: str) -> str:
    """A GitHub condition without the `${{ }}` around the whole of it."""
    text = condition.strip()
    if text.startswith("${{") and text.endswith("}}"):
        return text[3:-2].strip()
    return text


def github_atom(text: str, branch: str | None, event: str | None) -> Truth:
    """One GitHub test in a run of `branch`; `branch` None for a pull request's own ref."""
    if text in TRUE_WORDS or text in FALSE_WORDS:
        return text in TRUE_WORDS
    if starts := STARTS.fullmatch(text):
        prefix = starts[1]
        if prefix.startswith("refs/heads/"):
            head = prefix.removeprefix("refs/heads/")
            return None if branch == OTHER else (branch or "\0").startswith(head)
        return prefix.startswith("refs/pull/") and branch is None
    found = COMPARISON.fullmatch(text)
    if found is None:
        return None
    side, value = found[1], found[3].replace("''", "'")
    if side in ("github.repository", "github.repository_owner", "github.actor"):
        return True
    equal = side_equals(side, value, branch, event)
    return None if equal is None else equal == (found[2] == "==")


def side_equals(side: str, value: str, branch: str | None, event: str | None) -> Truth:
    """Whether the named side of a comparison is `value` in this run; None when the run does not say."""
    if side == "github.ref_name":
        return value == branch
    if side == "github.ref" and value.startswith("refs/"):
        return value == f"refs/heads/{branch}"
    if side == "github.ref_type" and branch is not None:
        return value == "branch"
    if side == "github.event_name" and event is not None:
        return value == event
    if side.startswith("needs.") and side.endswith(".result") and value == "success":
        return True
    return None


def github_value(condition: object, branch: str | None, event: str | None) -> Truth:
    if condition is None or isinstance(condition, bool):
        return condition is not False
    if not isinstance(condition, str):
        return None
    return joined(
        bare(condition),
        lambda text: github_atom(text, branch, event),
        ("||", "&&"),
        "'",
    )


def named_environment(job: dict[object, object]) -> str:
    value = job.get("environment")
    value = value.get("name") if isinstance(value, dict) else value
    return value.strip() if isinstance(value, str) else ""


def picked_name(named: str, branch: str) -> str | None:
    """The environment name that an expression of branch tests picks on `branch`; the name itself for plain text; None when it cannot be read."""
    if "${{" not in named:
        return named
    text = bare(named)
    cuts = cut_points(text, "||", "'")
    if cuts is None or "${{" in text:
        return None
    starts = [0, *(at + 2 for at in cuts)]
    for a, b in zip(starts, [*cuts, len(text)], strict=True):
        part = text[a:b].strip()
        if len(part) > 1 and part[0] == part[-1] == "'":
            return part[1:-1]
        arm = ARM.fullmatch(part)
        value = None if arm is None else github_value(arm[1], branch, "push")
        if value is None or arm is None:
            return None
        if value:
            return arm[2]
    return None


def environment_name(job: dict[object, object]) -> str | None:
    """The staging environment's name as the host compares it; None when the text does not give one name."""
    named = named_environment(job)
    if "${{" in named:
        picked = {n for n in QUOTED.findall(named) if "staging" in n.lower()}
        named = picked.pop() if len(picked) == 1 else ""
    return None if not named or "$" in named else named.casefold()


def pushed_branches(triggers: dict[object, object]) -> set[str] | None:
    """The branches whose pushes start the workflow; `OTHER` alone for every branch."""
    if "push" not in triggers:
        return set()
    push = triggers["push"]
    if push is None or (
        isinstance(push, dict)
        and not {"branches", "branches-ignore", "tags", "tags-ignore"} & push.keys()
    ):
        return {OTHER}
    if not isinstance(push, dict) or "branches" not in push:
        return None
    try:
        listed = names(push["branches"])
    except Unread:
        return None
    return None if any(set("*?[+!") & set(b) for b in listed) else set(listed)


def with_needs(needs: dict[str, list[str] | None], job: str) -> list[str]:
    """The job and each job it needs, directly or through other jobs."""
    found = [job]
    for name in found:
        found += [n for n in needs.get(name) or [] if n in needs and n not in found]
    return found


def status_free(job: dict[object, object]) -> bool:
    return not any(word in str(job.get("if")) for word in STATUS)


def deploying_branches(
    jobs: Jobs,
    needs: dict[str, list[str] | None],
    deploy: str,
    triggers: dict[object, object],
) -> set[str] | None:
    """The branches whose pushes deploy from this job, by the triggers, its condition, those of the jobs it needs and its environment expression; `OTHER` for branches that nothing names; None when this cannot be read."""
    listed = pushed_branches(triggers)
    if not listed:
        return listed
    gates = with_needs(needs, deploy) if status_free(jobs[deploy]) else [deploy]
    conditions = [jobs[job].get("if") for job in gates]
    named = named_environment(jobs[deploy])
    candidates = set(listed)
    if OTHER in listed:
        text = " ".join([*(str(c) for c in conditions), named])
        candidates |= set(NAMED_BRANCH.findall(text))
    deploys: set[str] = set()
    unread = False
    for branch in candidates:
        values = [github_value(c, branch, "push") for c in conditions]
        picked = picked_name(named, branch)
        values.append(None if picked is None else "staging" in picked.lower())
        if False in values:
            continue
        if None in values:
            unread = True
        else:
            deploys.add(branch)
    many = OTHER in deploys or len(deploys) > 1
    return None if unread and not many else deploys


def github_runs(
    jobs: Jobs,
    needs: dict[str, list[str] | None],
    deploy: str,
    job: str,
    branches: Collection[str],
    event: str | None,
) -> bool:
    """Whether the text shows that the job runs in a run that deployed: it has the deploy's own condition, or its condition holds on a staging branch, as do those of the jobs it needs."""
    ran = set(with_needs(needs, deploy))

    def runs(name: str, branch: str, seen: frozenset[str]) -> bool:
        if name in ran or name in seen:
            return True
        body = jobs[name]
        condition = body.get("if")
        same = condition is not None and condition == jobs[deploy].get("if")
        if not same and github_value(condition, branch, event) is not True:
            return False
        return not status_free(body) or all(
            runs(n, branch, seen | {name}) for n in needs.get(name) or [] if n in jobs
        )

    return any(runs(job, branch, frozenset()) for branch in branches)


def gitlab_atom(text: str, branch: str, default: str) -> Truth:
    """One GitLab test in a push pipeline of `branch`."""
    if text == "$CI_COMMIT_BRANCH":
        return True
    if text == "$CI_COMMIT_TAG":
        return False
    found = GITLAB_TEST.fullmatch(text)
    if found is None:
        return None
    name, op = found[1], found[2]
    literal = found[3] if found[3] is not None else found[4]
    if found[5] == "CI_DEFAULT_BRANCH":
        literal = default
    value: str | None
    if name in ("CI_COMMIT_BRANCH", "CI_COMMIT_REF_NAME"):
        value = branch
    elif name == "CI_PIPELINE_SOURCE":
        value = "push"
    elif name == "CI_COMMIT_TAG" or name.startswith("CI_MERGE_REQUEST_"):
        value = None
    else:
        return None
    if op in ("=~", "!~"):
        return None if value is not None else op == "!~"
    if literal is None and found[6] is None:
        return None
    return (value == literal) == (op == "==")


def gitlab_when(rule: dict[object, object], job: dict[object, object]) -> bool:
    return rule.get("when", job.get("when", "on_success")) not in (
        "never",
        "on_failure",
    )


def gitlab_rules_run(job: dict[object, object], branch: str, default: str) -> Truth:
    """Whether the job's rules add it to a push pipeline of `branch`."""
    possible: set[bool] = set()
    for rule in flat(job["rules"]):
        if not isinstance(rule, dict) or not rule_read(rule):
            return None
        condition = rule.get("if")
        value: Truth = True
        if isinstance(condition, str):
            value = joined(
                condition,
                lambda text: gitlab_atom(text, branch, default),
                ("||", "&&"),
                "'\"",
            )
        if value is not False and {"changes", "exists"} & rule.keys():
            value = None
        if value is False:
            continue
        possible.add(gitlab_when(rule, job))
        if value:
            break
    else:
        possible.add(False)
    return None if len(possible) > 1 else True in possible


def ref_listed(value: object, branch: str) -> Truth:
    """Whether an `only` or `except` value names a push of `branch`."""
    unread = False
    for ref in refs(value):
        if ref in ("branches", "pushes", branch):
            return True
        unread = unread or "/" in ref[:1] or "@" in ref
    return None if unread else False


def gitlab_runs(job: dict[object, object], branch: str, default: str) -> Truth:
    """Whether a push pipeline of `branch` gets the job; None when its limits cannot be read."""
    try:
        if "rules" in job:
            return gitlab_rules_run(job, branch, default)
        if not gitlab_when({}, job):
            return False
        only = ref_listed(job["only"], branch) if "only" in job else True
        skipped = ref_listed(job["except"], branch) if "except" in job else False
    except Unread:
        return None
    if only is False or skipped is True:
        return False
    return None if only is None or skipped is None else True


def limits(job: dict[object, object]) -> dict[str, object]:
    return {key: job.get(key) for key in ("rules", "only", "except", "when")}
