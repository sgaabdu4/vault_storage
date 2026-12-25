"""Only a push to the release branch may start a production deploy job: each CI file is read from its YAML document, or line by line when that is not possible."""

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from release_staging import Document

from release_expressions import (
    cut_points,
    outside_negations,
    push_value,
    split_top,
    unwrapped,
)

RELEASE_HEADER = (
    "CI production deploy: only the release merge deploys to production, and a request into "
    "the release branch starts no staging deploy. Gate each production job on "
    "the release branch, or move it to a workflow that only a push to that branch starts; "
    "work merges to `develop`; each staging line names its fix "
    "(.agents/skills/he/references/integrations.md, Release flow)"
)
GITLAB_KEYS = {
    "stages",
    "variables",
    "workflow",
    "default",
    "include",
    "image",
    "services",
}
GITLAB_REFS = {
    "tags",
    "merge_requests",
    "schedules",
    "web",
    "api",
    "triggers",
    "pipelines",
    "external",
    "chat",
}
NOT_DEPLOYS = {"verify", "prepare", "access", "stop"}
BRANCH_SIDES = {"github.ref", "$CI_COMMIT_BRANCH", "$CI_COMMIT_REF_NAME"}
RELEASE_SIDES = {"github.event.repository.default_branch", "$CI_DEFAULT_BRANCH"}
NARROWING = ("ref", "needs.", "inputs.", "vars.", "env.", "steps.", "$CI_", "$")
STATUS_CALLS = ("always()", "cancelled()", "failure()", "!success()")
UNREADABLE = ["a limit the reader cannot follow"]
ANY = "a push to any branch"
PULL = "a pull request"
PUSH_SOURCE = ('$CI_PIPELINE_SOURCE=="push"', "$CI_PIPELINE_SOURCE=='push'")
PUSH_ONLY_PAYLOAD = frozenset(("commits", "compare", "head_commit", "pusher"))
PUSH_PAYLOAD = PUSH_ONLY_PAYLOAD.union(
    ("after", "base_ref", "before", "created", "deleted", "enterprise", "forced"),
    ("installation", "organization", "ref", "repository", "sender"),
)
OTHER_PAYLOAD = frozenset(
    ("client_payload", "comment", "discussion", "issue", "release", "schedule")
    + ("workflow_run",)
)
TURNED = ("ref", "event_name", "success()", "always()")
EVENT_CALLS = ("contains", "startsWith", "endsWith")
BLIND_SIDES = ("$CI_COMMIT_BRANCH", "$CI_COMMIT_REF_NAME")
PAYLOAD_EVENTS = ("push", "pull_request", "pull_request_target")
REQUEST_VALUES = frozenset(
    ("github.head_ref", "github.base_ref", "github.event.pull_request")
    + ("github.event.number",)
)
NOT_BY_REQUEST = {
    "push",
    "workflow_dispatch",
    "schedule",
    "release",
    "repository_dispatch",
}
REF_NEVER_RELEASE = (
    "push",
    "pull_request",
    "pull_request_review",
    "pull_request_review_comment",
    "merge_group",
)
CALLER_EVENTS = {
    "pull_request",
    "pull_request_target",
    "pull_request_review",
    "pull_request_review_comment",
    "issue_comment",
    "merge_group",
    "workflow_run",
    "any other event",
}
PRODUCTION_NAMES = {"production", "prod", "prd", "live"}
ITEMS = "-"
NODES = "-:"
VALUE = ""
UNNAMED = "-?"
BLOCK_MARKS = {"|", "|-", "|+", ">", ">-", ">+"}

Node = dict[str, object]


class Unwritten(Exception):
    """A number or another scalar that the YAML load does not give back as the file writes it."""


def outline(text: str, joined: bool = False) -> Node:
    """Each key's inline value under '', its list items under '-' and the mappings among them under '-:', nested by indent; enough of YAML for triggers, jobs and conditions. `joined`, for a file that loads, adds the deeper lines of an `if` to its value."""
    root: Node = {}
    stack: list[tuple[int, Node]] = [(-1, root)]
    block: tuple[int, Node] | None = None
    owner: tuple[int, Node] | None = None
    for depth, stripped in content_lines(text):
        if block and depth > block[0]:
            block[1][VALUE] = f"{block[1][VALUE]} {stripped}".strip()
            continue
        item = stripped.startswith("- ")
        owner = None if owner and not item and depth <= owner[0] else owner
        unwind(stack, depth, owner if item else None)
        if item:
            block = None
            add_item(stack, stack[-1][1], depth, stripped[2:].strip())
            if joined and stripped[2:].lstrip().startswith("if:"):
                block = continued_if(stack[-1][1], depth + 2)
        else:
            block, opened = add_key(stack, depth, stripped)
            owner = opened or owner
            if joined and split_key(stripped)[0] == "if":
                block = depth, stack[-1][1]
    return root


def continued_if(entry: Node, depth: int) -> tuple[int, Node] | None:
    """The block that the deeper lines of an item's `if` belong to."""
    node = child(entry, "if")
    if node is not None and node[VALUE] in BLOCK_MARKS:
        node[VALUE] = ""
    return None if node is None else (depth, node)


def content_lines(text: str) -> list[tuple[int, str]]:
    """The indent and text of each line that holds more than a comment."""
    found: list[tuple[int, str]] = []
    for raw in text.split("\n"):
        line = raw.split(" #")[0].rstrip()
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#"):
            found.append((len(line) - len(stripped), stripped))
    return found


def add_key(
    stack: list[tuple[int, Node]], depth: int, text: str
) -> tuple[tuple[int, Node] | None, tuple[int, Node] | None]:
    """Add a `key: value` line under the open node; return the block it starts and, for a key with no value, the owner of the `- ` items at its indent."""
    key, value = split_key(text)
    value = value.strip()
    node: Node = {VALUE: "" if value in BLOCK_MARKS else value}
    stack[-1][1][unquoted(key)] = node
    opened = (depth, node)
    stack.append(opened)
    return (opened if value in BLOCK_MARKS else None), (None if value else opened)


def unwind(
    stack: list[tuple[int, Node]], depth: int, owner: tuple[int, Node] | None
) -> None:
    """Close the nodes this line leaves; a `- ` item at its key's own indent stays under that key."""
    if owner and owner[0] == depth:
        while stack[-1][1] is not owner[1]:
            stack.pop()
        return
    while len(stack) > 1 and stack[-1][0] >= depth:
        stack.pop()


def add_item(
    stack: list[tuple[int, Node]], parent: Node, depth: int, text: str
) -> None:
    """Keep a `- ` item as text, and a `- key: value` item also as a mapping that later lines extend."""
    items = parent.setdefault(ITEMS, [])
    if isinstance(items, list):
        items.append(text)
    key, value = split_key(text)
    if key != text and not text.startswith(("'", '"')):
        entry: Node = {unquoted(key): {VALUE: value.strip()}}
        nodes = parent.setdefault(NODES, [])
        if isinstance(nodes, list):
            nodes.append(entry)
        stack.append((depth, entry))


def split_key(text: str) -> tuple[str, str]:
    """A YAML key and its value: the key ends at the first `: ` or a final `:` after any quoted name, so jobs named `deploy:production` and `"deploy: production"` keep their names."""
    start = text.find(text[0], 1) + 1 if text[:1] in ("'", '"') else 0
    if ": " in text[start:]:
        cut = text.index(": ", start)
        return text[:cut], text[cut + 2 :]
    return (text[:-1], "") if text.endswith(":") else (text, "")


def unquoted(text: str) -> str:
    return text.strip().strip("'\"")


def child(node: object, key: str) -> Node | None:
    found = node.get(key) if isinstance(node, dict) else None
    return found if isinstance(found, dict) else None


def inline(node: Node | None) -> str:
    value = node.get(VALUE) if node else None
    if value is not None and not isinstance(value, str):
        raise Unwritten
    return value or ""


def listed(node: Node | None) -> list[str]:
    """A list written inline (`[a, b]`), as one word, or as `- ` items."""
    value = inline(node)
    if value:
        return [unquoted(v) for v in value.strip("[]").split(",") if unquoted(v)]
    items = node.get(ITEMS) if node else None
    if not isinstance(items, list):
        return []
    if not all(isinstance(item, str) for item in items):
        raise Unwritten
    return [unquoted(str(item)) for item in items]


def mappings(node: Node | None) -> list[Node]:
    found = node.get(NODES) if node else None
    return [n for n in found if isinstance(n, dict)] if isinstance(found, list) else []


def keys(node: Node | None) -> list[str]:
    if node and UNNAMED in node:
        raise Unwritten
    return [k for k in node or {} if k not in (VALUE, ITEMS, NODES)]


def environment_words(node: Node | None) -> list[str]:
    """The words of an environment's name; none for an environment action that deploys nothing."""
    if unquoted(inline(child(node, "action"))) in NOT_DEPLOYS:
        return []
    target = inline(node)
    if target.startswith("{"):
        action = target.partition("action:")[2].split(",")[0].strip(" }'\"")
        if action in NOT_DEPLOYS:
            return []
        target = target.partition("name:")[2].split(",")[0].rstrip("}")
    target = target or inline(child(node, "name"))
    return "".join(c if c.isalpha() else " " for c in target.lower()).split()


def production(node: Node | None) -> bool:
    return "production" in environment_words(node)


def staging(node: Node | None) -> bool:
    return bool({"staging", "preview"}.intersection(environment_words(node)))


def truth(condition: str, event: str) -> bool | None:
    """True or False when the condition is that in each run that `event` starts, as its event tests, literals and payload tests decide it; None when the reader cannot tell."""
    for joint, decides in (("||", True), ("&&", False)):
        parts = split_top(condition, joint)
        if len(parts) > 1:
            found = [truth(part, event) for part in parts]
            if decides in found:
                return decides
            return None if None in found else not decides
    test = unwrapped(condition.strip())
    inner = negated(test)
    if inner:
        found = truth(inner, event)
        return None if found is None else not found
    test = test.replace(" ", "").replace('"', "'")
    named = event_test(test, event)
    if named is not None:
        return named
    if test == "false" or lacks_payload(test, event):
        return False
    if (
        test == "true"
        or len(test) > 2
        and test.find("'", 1) == len(test) - 1
        and test[0] == "'"
    ):
        return True
    if test in REQUEST_VALUES and event in PAYLOAD_EVENTS:
        return event != "push"
    if test == "github.event.head_commit" and event == "push":
        return True
    return None


def negated(test: str) -> str:
    """What a leading `!` turns around when that is one name, call or bracket group; else empty."""
    inner = test[1:].strip() if test.startswith("!") else ""
    if inner.startswith("("):
        return inner if unwrapped(inner) != inner else ""
    head, opened, _ = inner.partition("(")
    if opened:
        return inner if head.isidentifier() and called(inner) else ""
    return inner if inner and not set(inner) & set("=<>! ") else ""


def called(test: str) -> str:
    """The arguments of a test that is one function call as a whole; else empty."""
    group = test[test.find("(") :] if "(" in test else ""
    inner = unwrapped(group)
    return inner if inner != group else ""


def event_test(test: str, event: str) -> bool | None:
    """What a test of the event name alone gives for `event`; None for another test."""
    for op in ("==", "!="):
        left, found, right = test.partition(op)
        sides = [left.removeprefix("github."), right.removeprefix("github.")]
        if found and "event_name" in sides:
            named = sides[1 - sides.index("event_name")]
            if named[:1] != "'" or named[-1:] != "'":
                return None
            return (named[1:-1].casefold() == event) is (op == "==")
    call, arguments = test.partition("(")[0], called(test)
    if call not in EVENT_CALLS or not arguments:
        return None
    first, _, second = arguments.rpartition(",")
    if call == "contains" and second == "github.event_name":
        listed_names = first.removeprefix("fromJSON('[").removesuffix("]')")
        if listed_names != first:
            return f"'{event}'" in listed_names.replace('"', "'").replace(
                " ", ""
            ).casefold().split(",")
        return (
            event in first[1:-1].casefold() if first[:1] == first[-1:] == "'" else None
        )
    if first != "github.event_name" or second[:1] != "'" or second[-1:] != "'":
        return None
    part = second[1:-1].casefold()
    if call == "contains":
        return part in event
    return event.startswith(part) if call == "startsWith" else event.endswith(part)


def lacks_payload(test: str, event: str) -> bool:
    """Whether the test, or the first argument of its `contains`, `startsWith` or `endsWith`, asks for a value of the event payload that a run started by `event` does not have."""
    if test.partition("(")[0] in EVENT_CALLS and called(test):
        test = called(test).partition(",")[0]
    name, found, value = (
        test.removesuffix("!=null").removesuffix("!=''").partition("==")
    )
    positive = not found or value == "true" or value[:1] == "'" != value[1:2]
    if (
        event not in PAYLOAD_EVENTS
        or not positive
        or not name.startswith("github.event.")
        or "!" in name
    ):
        return False
    key = name.split(".")[2].partition("[")[0]
    if event == "push":
        return key not in PUSH_PAYLOAD
    return key in PUSH_ONLY_PAYLOAD or key in OTHER_PAYLOAD


def either(results: list[list[str] | None]) -> list[str] | None:
    """Alternatives, of which one is enough: no limit when one sets none; else each way that one admits; else a limit to the release branch; else a limit the reader cannot follow."""
    if None in results:
        return None
    ways = [w for r in results if r is not None and r is not UNREADABLE for w in r]
    if ways:
        return list(dict.fromkeys(ways))
    return [] if [] in results else UNREADABLE


def turns_event(part: str) -> bool:
    """Whether a negated part tests the event and no branch or status, so it sets no branch limit on a run that it lets start."""
    return (
        negates(part)
        and "event_name" in part
        and "ref" not in part
        and "()" not in part
    )


def negates(condition: str) -> bool:
    """Whether a `!` may turn a branch, event or status test of the condition around; `!=`, `!cancelled()` and `!failure()` do not."""
    text = "".join(condition.split("'")[::2]).replace(" ", "")
    for plain in ("!=", "!cancelled()", "!failure()"):
        text = text.replace(plain, "")
    return "!" in text and any(word in text for word in TURNED)


def clause_results(text: str, release: str, arm: bool) -> tuple[list[str], bool, bool]:
    """The ways that the clauses of one condition admit, whether one limits it, and whether one cannot be read."""
    clauses = "".join(
        "\n" if c == ")" or c == "(" and not text[i - 1 : i].isidentifier() else c
        for i, c in enumerate(text)
    )
    for joint in ("&&", "||"):
        clauses = clauses.replace(joint, "\n")
    ways: list[str] = []
    limited = unknown = False
    for clause in clauses.split("\n"):
        result = clause_ways(clause, release, arm)
        if result is UNREADABLE:
            unknown = True
        elif result == []:
            limited = True
        elif result:
            ways.extend(result)
    return ways, limited, unknown


def judged(
    condition: str,
    release: str,
    event: str = "",
    arm: bool = False,
    split: bool = True,
) -> list[str] | None:
    """Each other way the condition admits in a run that `event` starts; [] when it limits the job to the release branch or the event; UNREADABLE when it may limit the branch in a way the reader cannot follow; None when it sets no branch limit."""
    text = condition.replace("${{", " ").replace("}}", " ").strip()
    if text[:1] in ("'", '"') and text.find(text[0], 1) == len(text) - 1:
        text = text[1:-1]
    arms = split_top(text, "||") if split else [text]
    if len(arms) > 1:
        return either([judged(one, release, event, True) for one in arms])
    if event:
        if truth(text, event) is False:
            return []
        parts = split_top(text, "&&") if len(split_top(text, "||")) == 1 else [text]
        open_parts = [
            part
            for part in parts
            if truth(part, event) is not True and not (arm and turns_event(part))
        ]
        if not open_parts:
            return None
        if len(open_parts) < len(parts):
            text = " && ".join(f"({part})" for part in open_parts)
    if arm and any(negates(part) for part in split_top(text, "&&")):
        return beside_negations(text, release)
    ways, limited, unknown = clause_results(text, release, arm)
    if ways:
        return list(dict.fromkeys(ways))
    return [] if limited else UNREADABLE if unknown else None


def beside_negations(arm: str, release: str) -> list[str]:
    """The ways of an arm with a negation: those that its other `&&` parts name and no negated part names."""
    parts = split_top(arm, "&&")
    turned = [part for part in parts if negates(part)]
    plain = " && ".join(f"({part})" for part in parts if part not in turned)
    ways, limited, _ = clause_results(plain, release, True)
    kept = [
        way
        for way in dict.fromkeys(ways)
        if way == ANY or not any(way.split("`")[1] in part for part in turned)
    ]
    if kept:
        return kept
    limited = limited or clause_results(arm, release, True)[1]
    return [] if limited and not ways else UNREADABLE


def clause_ways(clause: str, release: str, arm: bool) -> list[str] | None:
    test = clause.replace(" ", "")
    if test in PUSH_SOURCE or arm and test == "$CI_COMMIT_BRANCH":
        return None
    op = "!=" if "!=" in clause else "==" if "==" in clause else ""
    left, _, right = clause.partition(op) if op else (clause, "", "")
    sides = {unquoted(left).removeprefix("!"), unquoted(right)}
    branch = bool(sides & BRANCH_SIDES) or any(s.endswith("ref_name") for s in sides)
    names = [
        s.removeprefix("refs/heads/")
        for s in sides - BRANCH_SIDES - RELEASE_SIDES
        if not s.endswith("ref_name")
    ]
    release_side = bool(sides & RELEASE_SIDES) or (branch and release in names)
    quoted = {unquoted(s) for s in (left.strip(), right.strip()) if s[:1] in ("'", '"')}
    if branch and any(
        f"refs/heads/{n}" not in quoted and n not in quoted for n in names
    ):
        return UNREADABLE
    if op == "==" and release_side and not set(names) - {release}:
        return []
    if op == "==" and branch:
        return [f"a push to `{n}`" for n in names if n != release] or None
    if op == "!=" and release_side:
        return [ANY]
    if op == "!=" and branch or any(word in clause for word in NARROWING):
        return UNREADABLE
    return None


def pushed_branches(triggers: Node | None, release: str) -> tuple[list[str], set[str]]:
    """How a workflow's triggers run it on another branch than the release branch, and the workflow's pull request event names."""
    events = listed(triggers) or keys(triggers)
    found: list[str] = []
    if "push" in events:
        push = child(triggers, "push")
        branches = child(push, "branches")
        if branches is not None:
            found += [
                f"a push to `{b}`"
                for b in listed(branches)
                if b != release and not b.startswith("!")
            ]
        elif child(push, "tags") is None or child(push, "branches-ignore") is not None:
            found.append(ANY)
    pr_events = {"pull_request", "pull_request_target"} & set(events)
    if pr_events:
        found.append(PULL)
    return found, pr_events


def request_starts(triggers: Node | None) -> set[str]:
    """Each event of the workflow that a pull request can start, such as a review or a merge queue; a called workflow has the event name of its caller, so each of those counts."""
    events = set(listed(triggers) or keys(triggers)) - NOT_BY_REQUEST
    if "workflow_call" in events:
        return events - {"workflow_call"} | CALLER_EVENTS
    return events


def findings(name: str, job_id: str, ways: list[str], release: str) -> list[str]:
    return [
        f"{name}: job `{job_id}` deploys to production on {way}; only a push to `{release}` may start it"
        for way in ways
    ]


def within(ways: list[str], reach: list[str]) -> list[str]:
    """The ways that the workflow or pipeline also lets run; a job open to any push runs wherever the pipeline does."""
    if ANY in ways:
        return reach
    return [w for w in ways if w in reach or (ANY in reach and w.startswith("a push"))]


def admitted(
    environment: Node | None,
    conditions: list[str],
    release: str,
    event: str,
    reach: list[str],
    near: int,
) -> list[str]:
    """The ways of `reach` that start the job: each condition, and the environment expression, must admit them. A condition past the first `near` is of a job further back, and one of those that the reader cannot follow limits nothing."""
    picks, skips = chosen(environment, release, event)
    results = [judged(c, release, event) for c in conditions]
    far = [r for r in results[near:] if r is not UNREADABLE]
    ways = all_of([results[0], picks, *results[1:near], *far])
    ways = reach if ways is None else within(ways, reach)
    return [] if ANY in skips else [w for w in ways if w not in skips]


def needed_jobs(jobs: Node | None, job_id: str) -> list[str]:
    """Each job that the job needs, directly or through other jobs; a skip of any of them skips it."""
    found: list[str] = []
    waiting = [job_id]
    while waiting:
        for name in listed(child(child(jobs, waiting.pop(0)), "needs")):
            if name not in found:
                found.append(name)
                waiting.append(name)
    return found


def github_hits(name: str, doc: Node, release: str) -> tuple[list[str], str]:
    """The findings, and the first production job, of one workflow."""
    triggers = child(doc, "on")
    reached, events = pushed_branches(triggers, release)
    started = sorted(request_starts(triggers))
    hits: list[str] = []
    jobs = child(doc, "jobs")
    deploying = [
        j for j in keys(jobs) if production(child(child(jobs, j), "environment"))
    ]
    for job_id in deploying:
        job = child(jobs, job_id)
        own = inline(child(job, "if"))
        needed: list[str] = [] if runs_after_a_skip(own) else needed_jobs(jobs, job_id)
        needs = [inline(child(child(jobs, n), "if")) for n in needed]
        near = 1 + len(set(listed(child(job, "needs")))) if needed else 1
        environment, gates = child(job, "environment"), [own, *needs]
        branches = [w for w in reached if w != PULL]
        ways = admitted(environment, gates, release, "push", branches, near)
        if (
            PULL in reached
            and any(admitted(None, gates, release, e, [PULL], near) for e in events)
            and any(
                admitted(environment, gates, release, e, [PULL], near) for e in started
            )
        ):
            ways.append(PULL)
        hits += findings(name, job_id, ways, release)
    return hits, next(iter(deploying), "")


def runs_after_a_skip(condition: str) -> bool:
    """Whether a job condition can run the job after a needed job was skipped: a status call other than a plain `success()`, or `success()` only inside a negation."""
    compact = condition.replace(" ", "")
    return any(s in compact for s in STATUS_CALLS) or (
        "success()" in compact and "success()" not in outside_negations(compact)
    )


def alternatives(text: str) -> list[tuple[str, str]]:
    """Each `||` alternative of an expression, as the tests that pick it and the name it gives; brackets around a whole alternative come off before the cut."""
    arms = split_top(text, "||")
    if len(arms) > 1:
        return [found for arm in arms for found in alternatives(arm)]
    *tests, name = split_top(arms[0], "&&")
    if tests and len(split_top(name, "||")) > 1:
        held = " && ".join(bracketed(test) for test in tests)
        return [
            (f"{held} && {bracketed(test)}" if test else held, given)
            for test, given in alternatives(name)
        ]
    joined = " && ".join(f"({test})" for test in tests) if len(tests) > 1 else ""
    return [(joined or "".join(tests), name)]


def names_production(name: str) -> bool | None:
    """Whether a quoted or `format()` name is a production name; None for a name that only the run knows."""
    quoted = (
        len(name) > 1 and name[0] in "'\"" and name.find(name[0], 1) == len(name) - 1
    )
    if not quoted and not name.startswith("format("):
        return None
    words = environment_words({VALUE: name.removeprefix("format(").strip("'\"")})
    return not PRODUCTION_NAMES.isdisjoint(words)


def picked(test: str, release: str, event: str) -> list[str] | None:
    """The limit that the tests of a production alternative set. With a known event, each `||` alternative is judged for that event. Else the words after the last `||` decide when they set none or a part is negated; else a bracket group is read clause by clause."""
    if event and len(split_top(test, "||")) > 1:
        return judged(test, release, event)
    last = judged(test.rpartition("||")[2], release)
    if last is None or negates(test):
        return last
    return judged(test, release, split=False)


def chosen(
    environment: Node | None, release: str, event: str
) -> tuple[list[str] | None, list[str]]:
    """Where an expression such as `${{ cond && 'production' || 'staging' }}` picks a production name, and the ways where an earlier alternative picks another name. Only one whole expression rules out an event that a pull request starts; a name that only the run knows may be production there."""
    named = environment if inline(environment) else child(environment, "name")
    value = unquoted(inline(named))
    if "${{" not in value:
        return None, []
    whole = value.startswith("${{") and value.endswith("}}") and value.count("${{") == 1
    body = value[3:-2] if whole else value.partition("${{")[2].partition("}}")[0]
    exact = whole and len(named or {}) == 1
    ref_known = event in REF_NEVER_RELEASE
    if exact and event == "push" and not_production(push_value(body)):
        return [], []
    if not exact and event != "push":
        event = ""
    limits: list[list[str] | None] = []
    earlier: list[tuple[str, str]] = []
    skips: list[str] = []
    reachable = event in ("", "push")
    for test, name in alternatives(body.strip()):
        production_name = names_production(name)
        whole_arm = f"{bracketed(test)} && {name}" if test else name
        if production_name:
            if not limits:
                skips = picked_before(earlier, not test, release, event)
            limits.append(picked(test, release, event) if test else None)
            reachable = reachable or truth(test or "true", event) is not False
        elif production_name is None and event not in ("", "push"):
            if truth(whole_arm, event) is True:
                break
            if not compared(name) and truth(whole_arm, event) is not False:
                reachable = True
        earlier.append((test, name))
    picks = either(limits) if limits else UNREADABLE
    return picks if reachable else [], skips if event or ref_known else []


def not_production(value: str | bool | None) -> bool:
    """Whether the value of the whole expression is known and is a name, not a production one."""
    return (
        isinstance(value, str)
        and names_production(f"'{value}'") is False
        and bool(value)
    )


def compared(name: str) -> bool:
    """Whether an alternative is a comparison, so it gives `true` or `false` and no environment name of production."""
    return bool(cut_points(name, "==") or cut_points(name, "!="))


def picked_away(condition: str, release: str, event: str) -> list[str]:
    """The ways that pick the other name; every way when one `||` arm is only a test for another branch than the release branch."""
    text = condition.replace("${{", " ")
    if event not in ("", "push") and truth(text, event) is True:
        return [ANY]
    if event not in ("", *REF_NEVER_RELEASE):
        return []
    for one in split_top(text, "||"):
        parts = split_top(one, "&&")
        if event:
            parts = [part for part in parts if truth(part, event) is not True]
        sole = len(parts) == 1 and not negates(parts[0])
        if sole and judged(parts[0], release, event) == [ANY]:
            return [ANY]
    other = judged(text, release, "" if event == "push" else event, split=False)
    if other is None or other is UNREADABLE:
        return []
    return [w for w in other if w != ANY]


def picked_before(
    earlier: list[tuple[str, str]], default: bool, release: str, event: str
) -> list[str]:
    """The ways that an earlier alternative gives another name, so the production alternative is not reached. Before a production name with no test, all that stands before the last `&&` decides; an alternative that gives `''` never does."""
    kept = [
        (test, name)
        for test, name in earlier
        if name.strip("'\"") and (not test or names_production(name) is not None)
    ]
    skips: list[str] = []
    if default:
        text = " || ".join(
            " && ".join(filter(None, (bracketed(test), name))) for test, name in kept
        )
        skips = picked_away(text.rpartition("&&")[0], release, event)
    for test, name in kept:
        given = test and names_production(name) is False
        if given and (not negates(test) or truth(test, event) is True):
            skips += picked_away(test, release, event)
    return skips


def bracketed(test: str) -> str:
    return f"({test})" if len(split_top(test, "||")) > 1 else test


def all_of(results: list[list[str] | None]) -> list[str] | None:
    """Conditions that must all hold: a limit to the release branch wins; else the ways every readable limit admits; else a limit the reader cannot follow passes."""
    limits = [r for r in results if r is not None and r is not UNREADABLE]
    if any(not r for r in limits):
        return []
    if limits:
        return [w for w in limits[0] if all(w in other for other in limits[1:])]
    return [] if any(r is UNREADABLE for r in results) else None


def unread_branches(condition: str) -> bool:
    """Whether the condition names a branch, or holds for each branch push, so that a `when: never` rule with it may close them all."""
    text = condition.replace(" ", "")
    tags_left = text == "$CI_COMMIT_TAG==null" or text.startswith("$CI_COMMIT_TAG!~")
    return tags_left or any(side in condition for side in BLIND_SIDES)


def rule_ways(rules: Node | None, release: str, open_ways: list[str]) -> list[str]:
    """The ways a GitLab `rules` list admits, read in order as GitLab does: the first rule that matches decides, so a `when: never` rule closes what it names to the rules after it, and a rule with no `if` decides the rest."""
    ways: list[str] = []
    closed: list[str] = []
    blind = False
    for rule in mappings(rules):
        condition = inline(child(rule, "if"))
        found = judged(condition, release) if condition else None
        never = unquoted(inline(child(rule, "when"))) == "never"
        partial = child(rule, "changes") or child(rule, "exists")
        if found is UNREADABLE or never and partial is not None:
            blind = blind or never and unread_branches(condition)
            continue
        if blind and not never and "$CI_PIPELINE_SOURCE" in condition:
            continue
        if found is None or never and ANY in found:
            ways += [] if never else [w for w in open_ways if w not in closed]
            break
        if never:
            closed += found
        else:
            ways += [w for w in found if w not in closed]
    return list(dict.fromkeys(ways))


def gitlab_reach(doc: Node, release: str) -> list[str]:
    """The pushes that the pipeline's `workflow` rules let run, as a job with no rules of its own runs."""
    rules = child(child(doc, "workflow"), "rules")
    return [ANY] if rules is None else rule_ways(rules, release, [ANY])


def gitlab_ways(job: Node | None, release: str, reach: list[str]) -> list[str]:
    only = child(job, "only")
    if only is not None:
        refs = refs_of(only)
        ways = (
            reach
            if "branches" in refs
            else [
                f"a push to `{r}`"
                for r in refs
                if r not in GITLAB_REFS and r != release and not r.startswith("/")
            ]
        )
    elif child(job, "rules") is not None:
        ways = rule_ways(child(job, "rules"), release, reach)
    else:
        ways = reach
    excepted = refs_of(child(job, "except"))
    if "branches" in excepted:
        return []
    return [
        w
        for w in within(ways, reach)
        if w not in (f"a push to `{r}`" for r in excepted)
    ]


def refs_of(node: Node | None) -> list[str]:
    return listed(child(node, "refs")) if child(node, "refs") else listed(node)


def inherited(
    doc: Node, job: Node | None, seen: frozenset[str] = frozenset()
) -> tuple[Node, bool]:
    """The job with the keys its local `extends` templates give it; False when a template is not in this file."""
    merged: Node = {}
    complete = True
    for name in listed(child(job, "extends")):
        template = child(doc, name)
        if template is None or name in seen:
            complete = False
            continue
        inner, whole = inherited(doc, template, seen | {name})
        merged.update(inner)
        complete = complete and whole
    merged.update(job or {})
    return merged, complete


def gitlab_hits(name: str, doc: Node, release: str) -> tuple[list[str], str]:
    """The findings, and the first production job, of the pipeline."""
    reach = gitlab_reach(doc, release)
    hits: list[str] = []
    first = ""
    for job_id in keys(doc):
        if job_id in GITLAB_KEYS or job_id.startswith("."):
            continue
        job, complete = inherited(doc, child(doc, job_id))
        if not production(child(job, "environment")):
            continue
        first = first or job_id
        if not complete and not {"rules", "only", "except"} & job.keys():
            continue
        hits += findings(name, job_id, gitlab_ways(job, release, reach), release)
    return hits, first


def shipping_base(gates: str) -> str:
    """The `shipping.base` that the gates file text names; empty when it names none, as the policy check reports a bad file."""
    import json

    try:
        shipping = json.loads(gates).get("shipping")
        base = shipping.get("base") if isinstance(shipping, dict) else None
    except (ValueError, AttributeError):
        return ""
    return base if isinstance(base, str) else ""


def with_default(text: str, default: str) -> str:
    if default == "develop":
        return text.replace("$CI_DEFAULT_BRANCH", '"develop"').replace(
            "github.event.repository.default_branch", "'develop'"
        )
    return text


def written(value: object, default: str) -> object:
    """A loaded scalar as the block-style file writes it; a number stays a number, as its text is lost."""
    if isinstance(value, str):
        return with_default(value.replace("\n", " ").strip(), default)
    if isinstance(value, bool):
        return "true" if value else "false"
    return "" if value is None else value


def flattened(
    items: list[object], opened: frozenset[int] = frozenset()
) -> list[object]:
    """A list with the lists inside it opened, as GitLab reads an alias in `rules`."""
    opened |= {id(items)}
    return [
        found
        for item in items
        for found in (
            flattened(item, opened)
            if isinstance(item, list) and id(item) not in opened
            else [item]
        )
    ]


def tree(value: object, default: str, built: dict[int, Node]) -> Node:
    """A loaded value as the node that `outline` gives its block-style text; an alias gets the node of its anchor, so a loop of aliases ends."""
    if (done := built.get(id(value))) is not None:
        return done
    node: Node = {VALUE: ""}
    if isinstance(value, dict):
        built[id(value)] = node
        for key, item in value.items():
            if isinstance(key, str):
                node[key] = tree(item, default, built)
            else:
                node[UNNAMED] = ""
    elif isinstance(value, list):
        built[id(value)] = node
        items = flattened(value)
        node[ITEMS] = [
            written(item, default) for item in items if not isinstance(item, dict)
        ]
        node[NODES] = [
            tree(item, default, built)
            for item in items
            if isinstance(item, dict) and "!reference" not in item
        ]
    else:
        node[VALUE] = written(value, default)
    return node


def file_hits(
    name: str,
    source: str,
    data: dict[object, object] | None,
    release: str,
    default: str,
) -> tuple[list[str], str]:
    """The findings and the first production job of one CI file, from its loaded document alone; from its lines alone when it did not load, or when the rule meets a number there."""
    read = gitlab_hits if name == ".gitlab-ci.yml" else github_hits
    if data is not None:
        if read is github_hits:
            data = {"on" if key is True else key: item for key, item in data.items()}
        try:
            return read(name, tree(data, default, {}), release)
        except Unwritten:
            pass
    text = with_default(source, default)
    return read(name, outline(text, data is not None), release)


def release_hits(root: Path, ci: dict[str, str], gates: str = "") -> list[str]:
    """The release findings alone, without the staging owner findings."""
    return release_findings(root, ci, gates)[0]


def release_findings(
    root: Path, ci: dict[str, str], gates: str = ""
) -> tuple[list[str], list[str], list[str]]:
    """Each production deploy job that another branch than the release branch starts, in the GitHub workflows and GitLab pipeline among `ci`; and, for a project whose shipping base in the `gates` text is the release branch, the steps to move to `develop`. A default branch named `develop` is the work branch, so the release branch is then `main`. Second, in the release flow, the staging deploys that no one run owns, and third, why."""
    from importlib.util import find_spec

    from forge import release_branch
    from release_staging import ci_document, staging_hits

    has_yaml = find_spec("yaml") is not None

    default = release_branch(root)
    release = "main" if default in ("", "develop") else default
    hits: list[str] = []
    staged_hits: list[str] = []
    first = ""
    documents: list[tuple[str, str, Document]] = []
    base = shipping_base(gates)
    done = f"that commit already deployed to staging and ran its journeys on the `{base}` push. "
    for name, source in sorted(ci.items()):
        loaded = ci_document(name, source) if has_yaml else None
        data = None if loaded is None else loaded[0]
        found, job = file_hits(name, source, data, release, default)
        hits += found
        first = first or (f"{name}: job `{job}`" if job else "")
        if has_yaml and base and base != release:
            staged_hits += staging_hits(name, source, loaded, release, default, done)
            documents += [] if loaded is None else [(name, source, loaded)]
    if first and base == release:
        from store_release import move_steps

        hits.append(move_steps(first, release))
    owners: list[str] = []
    why: list[str] = []
    if documents:
        from release_owner import owner_hits

        owners, why = owner_hits(documents, base, release)
    return hits + staged_hits, owners, why
