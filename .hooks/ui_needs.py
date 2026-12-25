"""What a visible web change still needs before the push: each route group's clean capture, then the drift and look checks; read only past the local UI proof's fast path."""

import hashlib
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from local_ui_proof import (
    VisibleContext,
    _active_plan_texts,
    _dirty_ui_edits,
    _local_browser_proof,
    _local_look_problem,
    _opened_sets_problem,
    _unchanged_plans_problem,
    _unchanged_routes,
    evidence_root,
    local_visible_context,
    shown_context,
)
from ui_plan_owner import (
    full_routes,
    plans_reference_problem,
    surface_line,
    surface_routes_or_problem,
)
from ui_proof import (
    ROUTE_PARAM,
    UNCHANGED_LINE,
    NewFindings,
    Problem,
    Problems,
    browser_record_files,
    capture_set_problem,
    guideline_problem,
    is_native,
    problem_text,
    reference_problem,
    reference_section,
)

if TYPE_CHECKING:
    from capture_fresh import Edits

NOT_SLUG = re.compile(r"[^A-Za-z0-9]+")


@dataclass(frozen=True)
class RouteGroup:
    """One route group that the active plans need a capture of: the clean capture sets of the head with their image hashes, or why there is none. `full` marks the full data state that a plan names for one route."""

    routes: tuple[str, ...]
    name: str
    plans: tuple[str, ...]
    clean: dict[str, set[str]]
    problem: str | None
    full: bool = False


@dataclass(frozen=True)
class UiEvidence:
    """The route groups of a web change and the drift problems of the current captures, then the look problem, judged only once every group has a clean capture."""

    head: str
    groups: tuple[RouteGroup, ...]
    drift: str | None = None
    look: str | None = None
    saved_sign_ins: tuple[str, ...] = ()


def saved_sign_ins(evidence: Path) -> tuple[str, ...]:
    """The sign-in states that `browser signin` saved, as paths in the checkout."""
    folder = evidence / ".hard-eng/browser/state"
    return tuple(
        f".hard-eng/browser/state/{path.name}"
        for path in sorted(folder.glob("*"))
        if path.name.endswith((".json", ".json.enc")) and path.is_file()
    )


def _slug(routes: tuple[str, ...]) -> str:
    if not routes:
        return "after"
    return NOT_SLUG.sub("-", group_page(routes, {}) or routes[0]).strip("-") or "home"


def capture_names(keys: list[tuple[str, ...]]) -> list[str]:
    """The capture name that `look prepare` gives each route group: the page it opens as a slug, with a hash of the group's routes when two groups share that slug."""
    slugs = [_slug(routes) for routes in keys]
    shared = Counter(slugs)
    return [
        slug
        if shared[slug] == 1
        else f"{slug}-{hashlib.sha256(chr(10).join(routes).encode()).hexdigest()[:8]}"
        for slug, routes in zip(slugs, keys, strict=True)
    ]


def group_page(routes: tuple[str, ...], given: dict[str, str]) -> str | None:
    """The page that `look prepare` opens for a group: its first route with no `[name]` part, else the real page given for one of its routes."""
    if not routes:
        return ""
    if plain := [route for route in routes if not ROUTE_PARAM.search(route)]:
        return plain[0]
    return next((given[route] for route in routes if route in given), None)


def full_command(
    group: RouteGroup, state: str, url: Callable[[str], str] = "<base url>{}".format
) -> str:
    """The step for a full data state: `look prepare` cannot load the data, so it never takes this capture."""
    page = ROUTE_PARAM.sub("<value>", group.routes[0])
    return (
        f"load the largest realistic data for {group.routes[0]}, then run `python3 .hooks/hard-eng.py browser capture "
        f"{url(page)} --session <name> --name {group.name}{state}`, and load the normal data again"
    )


def _state_option(saved: tuple[str, ...]) -> str:
    return (
        f" --state {saved[0]}" if len(saved) == 1 else " --state <file>" * bool(saved)
    )


def prepare_command(groups: list[RouteGroup], saved: tuple[str, ...] = ()) -> str:
    routes = [
        group.routes[0]
        for group in groups
        if group.routes and not group.full and group_page(group.routes, {}) is None
    ]
    real = "".join(
        f" --route '{route}={ROUTE_PARAM.sub('<value>', route)}'" for route in routes
    )
    state = _state_option(saved)
    note = (
        "; a route with a `[name]` part needs a real page, so replace each `<value>`"
        if routes
        else ""
    )
    if len(saved) > 1:
        note += f"; `<file>` is the saved sign-in of the role that sees these pages: {', '.join(saved)}"
    return (
        f"Run `python3 .hooks/hard-eng.py look prepare --url <base url>{state}{real}`: it takes each capture at HEAD, "
        f"then runs `look` once on the set{note}"
    )


def missing_text(
    head: str,
    missing: list[RouteGroup],
    saved: tuple[str, ...] = (),
    other: str | None = None,
) -> str:
    """Every route group with no clean capture and the look record they need, in one refusal with the command that makes them; `other` is what the current captures show besides, as one more item."""
    from browser import WIDTHS

    widths = f"{', '.join(map(str, WIDTHS[:-1]))} and {WIDTHS[-1]} px"
    lines = [
        f"{number}. {'The full data state of' if group.full else 'Route group'} {', '.join(group.routes) or 'any page'} ({', '.join(group.plans) or 'no plan names a route'}): "
        f"a clean measured capture at {widths} under one name, `{group.name}`. Now: {group.problem}"
        for number, group in enumerate(missing, start=1)
    ]
    if other:
        lines.append(
            f"{len(lines) + 1}. The captures at {head[:12]} also show: {other}"
        )
    lines.append(
        f"{len(lines) + 1}. A `look` record at {head[:12]} of the new captures."
    )
    return "\n".join(
        [
            f"{len(lines)} items {'need work' if other else 'are missing'} at {head[:12]}:",
            *lines,
            *(
                f"First {full_command(group, _state_option(saved))}."
                for group in missing
                if group.full
            ),
            prepare_command(missing, saved),
        ]
    )


def group_keys(
    plan_routes: dict[str, tuple[str, ...]], split: bool
) -> list[tuple[str, ...]]:
    """The routes of each group: one group for each plan, or with `split` one for each listed route."""
    if split:
        listed = dict.fromkeys(
            route for found in plan_routes.values() for route in found
        )
        return [(route,) for route in listed]
    return [group for group in dict.fromkeys(plan_routes.values()) if group] or [()]


def _route_groups(
    root: Path,
    evidence: Path,
    head: str,
    plan_routes: dict[str, tuple[str, ...]],
    edits: "Edits | None",
    split: bool,
    new_findings: NewFindings,
) -> tuple[RouteGroup, ...]:
    """Each route group with the plans that name it, judged on its own, so one refusal can name every group that lacks a clean capture; a shared library change makes each listed route its own group, as the library rule needs a capture of each."""
    keys = group_keys(plan_routes, split)
    groups: list[RouteGroup] = []
    for routes, name in zip(keys, capture_names(keys), strict=True):
        clean, problem = _local_browser_proof(
            root,
            evidence,
            head,
            list(routes),
            edits,
            name,
            new_findings,
        )
        plans = tuple(
            plan
            for plan, found in plan_routes.items()
            if found == routes or (split and routes[0] in found)
        )
        groups.append(RouteGroup(routes, name, plans, clean, problem))
    return tuple(groups)


def _with_full_states(
    root: Path,
    evidence: Path,
    head: str,
    active: dict[str, str],
    groups: tuple[RouteGroup, ...],
    edits: "Edits | None",
    new_findings: NewFindings,
) -> tuple[RouteGroup, ...]:
    """The route groups, then one group for each route whose full data state a plan names: its own set counts for no other group, and a set with the pictures of the normal data is none."""
    plans: dict[str, list[str]] = {}
    for name in dict.fromkeys(name for group in groups for name in group.plans):
        for route in full_routes(active[name]):
            plans.setdefault(route, []).append(name)
    if not plans:
        return groups
    names = capture_names([(route,) for route in plans])
    full: list[RouteGroup] = []
    for (route, owners), slug in zip(plans.items(), names, strict=True):
        name = f"{slug}-full"
        clean, problem = _capture_set(
            root, evidence, head, [route], edits, name, new_findings
        )
        normal = next(
            (
                stem
                for group in groups
                for stem, hashes in group.clean.items()
                if stem != name and clean and hashes == clean
            ),
            None,
        )
        if normal:
            problem = f"its pictures show the same pictures as `{normal}`, so they do not show the full data; take `full: {route}` out of the Capture line when the normal data already fills the page"
        full.append(
            RouteGroup(
                (route,),
                name,
                tuple(owners),
                {} if problem else {name: clean},
                problem,
                full=True,
            )
        )
    own = {group.name for group in full}
    kept = []
    for group in groups:
        clean_sets = {k: v for k, v in group.clean.items() if k not in own}
        problem = group.problem
        if group.clean and not clean_sets:
            problem = "only the full data state has a clean capture; take one with the normal data"
        kept.append(replace(group, clean=clean_sets, problem=problem))
    return (*kept, *full)


def _capture_set(
    root: Path,
    evidence: Path,
    head: str,
    routes: list[str],
    edits: "Edits | None",
    name: str,
    new_findings: NewFindings,
) -> tuple[set[str], str | None]:
    """The image hashes of one capture set by its name, or why it is not clean at the head."""
    lines, hashes = capture_set_problem(
        root,
        {
            str(record["image"]): (path, record)
            for path, record in browser_record_files(evidence)
        },
        name,
        head,
        routes,
        allow_dirty=edits is not None,
        edits=edits,
        new_findings=new_findings,
    )
    return hashes, problem_text(f"the capture set `{name}`", lines)


def _unread_surface_problem(
    root: Path,
    active: dict[str, str],
    plan_routes: dict[str, tuple[str, ...]],
    visible: list[str],
) -> str | None:
    if not plan_routes or any(plan_routes.values()):
        return None
    unread = [
        f"{name}: `{line}`"
        for name in plan_routes
        if (line := surface_line(active[name])) is not None
    ]
    if not unread:
        return None
    problem = (
        "these Surface lines name no route: "
        + "; ".join(unread)
        + "; put each route right after the surface kind, starting with `/`, "
        "as in `Surface: Existing — /settings, rendered by ...`"
    )
    from ui_drift import library_file

    if (library := library_file(root, visible)) is not None:
        problem += f"; {library} is in the shared UI library, so the plan's Surface must name 2 or more routes"
    return problem


def _plan_routes(
    active: dict[str, str], visible: list[str]
) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    plan_routes: dict[str, tuple[str, ...]] = {}
    problems: list[str] = []
    for name, text in active.items():
        if (
            reference_section(text)
            and not UNCHANGED_LINE.match(reference_section(text))
            and reference_problem(text, visible, "", False) is None
        ):
            routes, problem = surface_routes_or_problem(text)
            unnamed = [
                route for route in full_routes(text) if route not in (routes or [route])
            ]
            if problem:
                problems.append(f"{name}: {problem}")
            elif unnamed:
                problems.append(
                    f"{name}: the Capture line names the full data state of {', '.join(unnamed)}, but the Surface line does not name that route; "
                    "write the route as the Surface line has it"
                )
            else:
                plan_routes[name] = tuple(routes)
    return plan_routes, problems


def _unchanged_plans(
    active: dict[str, str],
) -> tuple[list[tuple[str, str, list[str]]], list[str]]:
    unchanged: list[tuple[str, str, list[str]]] = []
    problems: list[str] = []
    for name, text in active.items():
        if UNCHANGED_LINE.match(ref := reference_section(text)):
            routes, problem = _unchanged_routes(text, ref)
            if problem:
                problems.append(f"{name}: {problem}")
            else:
                unchanged.append((name, ref, routes))
    return unchanged, problems


def _web_evidence(
    root: Path,
    evidence: Path,
    head: str,
    active: dict[str, str],
    plan_routes: dict[str, tuple[str, ...]],
    visible: list[str],
    edits: "Edits | None",
    new_findings: NewFindings,
    point: partial[str],
) -> tuple[UiEvidence | str | None, tuple[RouteGroup, ...]]:
    if problem := _unread_surface_problem(root, active, plan_routes, visible):
        return problem, ()
    from ui_drift import library_file, screens_problem
    from ui_regress import regress_problem

    library = library_file(root, visible) if plan_routes else None
    groups = _route_groups(
        root,
        evidence,
        head,
        plan_routes,
        edits,
        library is not None,
        new_findings,
    )
    groups = _with_full_states(
        root, evidence, head, active, groups, edits, new_findings
    )
    routes = sorted({route for group in plan_routes.values() for route in group})
    screens = [(list(group.clean), group.plans) for group in groups if group.clean]
    drift = "\n".join(
        filter(
            None,
            (
                screens_problem(
                    root,
                    head,
                    evidence,
                    library,
                    routes if plan_routes else None,
                    point,
                    allow_dirty=edits is not None,
                    named={
                        route
                        for group in groups
                        if group.problem
                        for route in group.routes
                    },
                ),
                regress_problem(root, evidence, screens, active, point, head)
                if screens
                else None,
            ),
        )
    )
    if any(group.problem for group in groups):
        return UiEvidence(
            head,
            groups,
            drift=drift or None,
            saved_sign_ins=saved_sign_ins(evidence),
        ), groups
    if drift:
        return UiEvidence(head, groups, drift=drift), groups
    return None, groups


def _plans_text(plan_problems: Problems, web: UiEvidence | str | None) -> str:
    """The plan problems in one text, then what the other valid plans' captures still lack; the look record waits, as it needs captures that these plans may still change."""
    shown: str | None = web if isinstance(web, str) else None
    if isinstance(web, UiEvidence):
        missing = [group for group in web.groups if group.problem]
        shown = (
            missing_text(web.head, missing, web.saved_sign_ins, web.drift)
            if missing
            else web.drift
        )
    text = problem_text("the plans", plan_problems)
    return "\n".join(part for part in (text, shown) if part)


def _plan_state(
    root: Path,
    evidence: Path,
    active: dict[str, str],
    visible: list[str],
    when: "tuple[str, str, Edits | None]",
) -> tuple[list[tuple[str, str, list[str]]], dict[str, tuple[str, ...]], Problems]:
    """The unchanged plans, the routes of the other plans and the problems of all of them that no capture fixes: a Surface line that cannot be read, and an unchanged pair that does not hold."""
    head, base_branch, edits = when
    unchanged, unread_problems = _unchanged_plans(active)
    plan_routes, syntax_problems = _plan_routes(active, visible)
    problems = [Problem("", text) for text in (*unread_problems, *syntax_problems)]
    if unchanged:
        problems += _unchanged_plans_problem(
            root, evidence, unchanged, head, base_branch, edits, visible
        )
    others = [route for found in plan_routes.values() for route in found]
    if unchanged or others:
        from ui_screens import Judged, pages_problem, screens_problem

        judged = Judged(root, evidence, unchanged, active, visible, others)
        problems += [
            *(screens_problem(*judged) if unchanged else []),
            *pages_problem(judged),
        ]
    return unchanged, plan_routes, problems


def ui_evidence(
    root: Path, base: str | None, context: VisibleContext | None
) -> UiEvidence | str | None:
    """What the visible UI change still needs: None when nothing, a text for a problem that no capture fixes (the plan problems, with what the other plans' captures lack), else the route groups and the drift and look problems."""
    if context is None:
        return None
    head, base_branch, patterns, changed, visible, candidates = context
    active = _active_plan_texts(root, base, changed)
    present = [name for name in visible if (root / name).is_file()]
    if problems := [
        problem
        for problem in (
            plans_reference_problem(active, visible),
            guideline_problem(root, present),
        )
        if problem
    ]:
        return "\n".join(problems)
    evidence = evidence_root(root)
    edits = _dirty_ui_edits(root, patterns, visible)
    unchanged, plan_routes, plan_problems = _plan_state(
        root, evidence, active, visible, (head, base_branch, edits)
    )
    if not plan_routes:
        if plan_problems:
            return _plans_text(plan_problems, None)
        if unchanged:
            return None
    from ui_regress import branch_base, old_finder

    point = partial(branch_base, root, base_branch, head)
    new_findings = old_finder(root, evidence, point, head)
    groups: tuple[RouteGroup, ...] = ()
    early: UiEvidence | str | None = None
    if not is_native(list(dict.fromkeys((*visible, *candidates))), root):
        early, groups = _web_evidence(
            root,
            evidence,
            head,
            active,
            plan_routes,
            visible,
            edits,
            new_findings,
            point,
        )
    if plan_problems:
        return _plans_text(plan_problems, early)
    if early is not None:
        return early
    unchanged_scopes = [routes for _, _, routes in unchanged]
    listed = (
        [
            route
            for scope in (*plan_routes.values(), *unchanged_scopes)
            for route in scope
        ]
        if all(unchanged_scopes)
        else []
    )
    look = _local_look_problem(
        root,
        evidence,
        head,
        [set[str]().union(*group.clean.values()) for group in groups],
        not groups,
        edits.mtime_ns if edits else 0,
        lambda opened: _opened_sets_problem(
            root,
            evidence,
            head,
            listed,
            edits,
            opened,
            new_findings,
        ),
    )
    return UiEvidence(head, groups, look=look)


def needs_problem(root: Path, base: str | None, context: VisibleContext) -> str | None:
    """The one refusal for what the change still needs: every route group with no clean capture and the look record, then drift, then the look problem."""
    found = ui_evidence(root, base, context)
    if not isinstance(found, UiEvidence):
        return found
    if missing := [group for group in found.groups if group.problem]:
        return missing_text(found.head, missing, found.saved_sign_ins, found.drift)
    if found.look and found.groups:
        return f"{found.look}\n{prepare_command([])}"
    return found.drift or found.look


def head_evidence(root: Path) -> UiEvidence | str | None:
    """What the change still needs at HEAD against the base branch, for `look prepare`."""
    context = local_visible_context(root, None)
    return ui_evidence(root, None, context and shown_context(root, None, context))
