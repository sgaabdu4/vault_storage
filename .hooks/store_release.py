"""The release check of a project's CI files, and of the store releases that its `codemagic.yaml` starts: only a push to the release branch may start one (#1204)."""

from pathlib import Path

from dependency_graph import is_workflow

OWNER_HEADER = (
    "CI staging owner: one run owns staging from its deploy to the end of its test; "
    "each line names its fix (.agents/skills/he/references/integrations.md, Release flow)"
)
CODEMAGIC = "codemagic.yaml"
STORES = ("app_store_connect", "google_play")
GUARD = 'env.CM_BRANCH == "{}"'


def move_steps(where: str, release: str) -> str:
    return (
        f"{where} deploys to production, and `shipping.base` is `{release}`, so each merge releases. "
        "Move to the release flow: "
        "merge a waiting Hard Eng update PR first, if one is open, and run this check again; "
        f"1. create the branch `develop` from `{release}` "
        "on the forge, on its web page or with its API, as a local push runs this check; "
        f"2. on a branch `hotfix/release-flow` from `{release}`, which may owe a cut of the recorded "
        "findings in hard-eng.debt.json (HE-DEBT-SHRINK-ONLY; after the change, "
        f"`python3 .hooks/hard-eng.py check --base origin/{release}` on that branch prints the exact number), "
        f"set `shipping.base` to `develop` in hard-eng.gates.json, gate each production job on `{release}`, "
        "make every check named in `shipping.checks` run on `develop` pushes "
        "(workflow push branches and job conditions), "
        f"add the PR check on `{release}` (.agents/skills/he/references/integrations.md, Release flow), "
        f"and merge it into `{release}`; 3. join `{release}` into `develop` with a PR, then merge work into `develop` "
        f"and release with a PR from `develop` into `{release}`, merged with `ship --stage merge`"
    )


def release_kinds(root: Path, texts: dict[str, str]) -> list[tuple[str, list[str]]]:
    """The production and staging findings, and the staging owner findings, under their headers; nothing loads for a project with no production job and no store publishing."""
    ci = {
        name: text.lower()
        for name, text in texts.items()
        if is_workflow(name) or name == ".gitlab-ci.yml"
    }
    gates = texts.get("hard-eng.gates.json", "")
    store = texts.get(CODEMAGIC, "")
    production = any("production" in text for text in ci.values())
    if not production and not any(word in store for word in STORES):
        return []
    from release_deploys import RELEASE_HEADER, release_findings

    hits: list[str] = []
    owners: list[str] = []
    why: list[str] = []
    if production:
        deploys = {
            name: texts[name]
            for name, text in ci.items()
            if "production" in text or "staging" in text or "preview" in text
        }
        hits, owners, why = release_findings(root, deploys, gates)
    moved = any("Move to the release flow" in hit for hit in hits)
    hits += codemagic_hits(root, store, gates, moved)
    # The reasons stand in the header, which no record holds: a recorded line stays the same when another job or file changes.
    header = "".join([OWNER_HEADER, *(f"\n  Why: {reason}" for reason in why)])
    found = [(RELEASE_HEADER, hits), (header, owners)]
    return [(header, lines) for header, lines in found if lines]


def releases(publishing: object) -> bool:
    """Whether the publishing sends the build to the App Store or to the Google Play production track, at once or by promotion; TestFlight, the other tracks and a draft are tests."""
    if not isinstance(publishing, dict):
        return False
    apple, play = (publishing.get(store) for store in STORES)
    if isinstance(apple, dict) and apple.get("submit_to_app_store") is True:
        return True
    if not isinstance(play, dict):
        return False
    promoted = play.get("release_promotion")
    return (
        play.get("track") == "production" and play.get("submit_as_draft") is not True
    ) or (
        isinstance(promoted, dict)
        and promoted.get("track") == "production"
        and promoted.get("promote_as_draft") is not True
    )


def pushed(patterns: object) -> tuple[list[str], set[str]]:
    """The branch patterns that a push can match, and those that a later pattern takes out: each pattern limits the ones before it, and the later one wins."""
    included: list[str] = []
    excluded: set[str] = set()
    for item in patterns if isinstance(patterns, list) else []:
        if not isinstance(item, dict):
            continue
        pattern = str(item.get("pattern"))
        if item.get("include") is not False:
            included.append(pattern)
            excluded.discard(pattern)
        else:
            excluded.add(pattern)
            included = [] if pattern == "*" else [p for p in included if p != pattern]
    return included, excluded


def started(triggering: object, release: str) -> tuple[list[str], bool]:
    """How the triggers start a workflow from another place than the release branch, and whether a push to that branch starts it."""
    if not isinstance(triggering, dict):
        return [], False
    events = triggering.get("events")
    events = events if isinstance(events, list) else []
    patterns = triggering.get("branch_patterns")
    included, excluded = pushed(patterns)
    ways: list[str] = []
    from_release = False
    if "push" in events:
        unlimited = not patterns or (not included and excluded and "*" not in excluded)
        if unlimited:
            ways = ["a push to any branch"]
        else:
            but = ", ".join(f"`{p}`" for p in sorted(excluded - {"*"}))
            ways = [
                f"a push to any branch but {but}"
                if branch == "*" and but
                else f"a push to `{branch}`"
                for branch in included
                if branch != release
            ]
        from_release = release not in excluded and (
            unlimited or release in included or "*" in included
        )
    ways += [
        way
        for event, way in (
            ("pull_request", "a pull request"),
            ("pull_request_labeled", "a labeled pull request"),
            ("tag", "a tag"),
        )
        if event in events
    ]
    return ways, from_release


def parts(condition: str, joint: str) -> list[str] | None:
    """The parts that `joint` joins at the top level; None when a quote or bracket does not close."""
    from release_expressions import cut_points, unwrapped

    text = unwrapped(condition.strip())
    cuts = cut_points(text, joint)
    if cuts is None:
        return None
    starts = [0, *(at + len(joint) for at in cuts)]
    ends = [*cuts, len(text)]
    return [unwrapped(text[a:b].strip()) for a, b in zip(starts, ends, strict=True)]


def guarded(body: dict[object, object], release: str) -> bool:
    """Whether one part of the workflow's `when` condition, joined by `&&` or `and` alone, skips every build but one of the release branch."""
    when = body.get("when")
    condition = when.get("condition") if isinstance(when, dict) else None
    exact = (GUARD.format(release), GUARD.format(release).replace('"', "'"))
    if not isinstance(condition, str):
        return False
    if any(len(parts(condition, joint) or []) != 1 for joint in ("||", " or ")):
        return False
    return any(
        arm in exact
        for part in parts(condition, "&&") or []
        for arm in parts(part, " and ") or []
    )


def codemagic_hits(root: Path, text: str, gates: str, moved: bool) -> list[str]:
    """Each store release that another branch than the release branch starts; and, with the release branch as `shipping.base`, the steps to move to `develop` when no line gives them yet. None without PyYAML, as the check run that has it judges the file, and none for a file that does not load, as Codemagic cannot run it."""
    from importlib.util import find_spec

    if not any(word in text for word in STORES) or find_spec("yaml") is None:
        return []
    import yaml

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    workflows = data.get("workflows") if isinstance(data, dict) else None
    if not isinstance(workflows, dict):
        return []
    from forge import release_branch
    from release_deploys import shipping_base

    default = release_branch(root)
    release = "main" if default in ("", "develop") else default
    hits: list[str] = []
    first = ""
    for key, body in workflows.items():
        if not isinstance(body, dict) or not releases(body.get("publishing")):
            continue
        ways, from_release = started(body.get("triggering"), release)
        if guarded(body, release):
            from_release = from_release or bool(ways)
            ways.clear()
        hits += [
            f"{CODEMAGIC}: workflow `{key}` releases to a store on {way}; only a push to `{release}` may start it"
            for way in ways
        ]
        if ways or from_release:
            first = first or f"{CODEMAGIC}: workflow `{key}`"
    if first and not moved and shipping_base(gates) == release:
        hits.append(move_steps(first, release))
    return hits
