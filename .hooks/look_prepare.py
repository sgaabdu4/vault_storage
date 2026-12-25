"""`look prepare`: take every capture that the UI evidence check still needs at HEAD, then run `look` once on the set."""

import argparse
import subprocess
from pathlib import Path

from project_files import keeping
from ui_needs import (
    RouteGroup,
    UiEvidence,
    full_command,
    group_page,
    head_evidence,
    missing_text,
)

SESSION = "look-prepare"
CAPTURE_ERRORS = (ValueError, TypeError, OSError, subprocess.SubprocessError)


def _parse(argv: list[str]) -> tuple[argparse.Namespace, dict[str, str]]:
    from ui_proof import ROUTE_PARAM, on_route

    parser = argparse.ArgumentParser(prog="hard-eng.py look prepare")
    parser.add_argument("--url", required=True, help="Base URL of the running app")
    parser.add_argument(
        "--route",
        action="append",
        default=[],
        metavar="ROUTE=PAGE",
        help="A real page for a plan route with a [name] part, such as '/c/[id]=/c/abc'",
    )
    parser.add_argument(
        "--state", help="A saved sign-in from `browser signin`, passed to every capture"
    )
    parser.add_argument("--host", choices=("claude", "codex", "agy"))
    args = parser.parse_args(argv)
    given: dict[str, str] = {}
    for item in args.route:
        route, mark, page = item.partition("=/")
        page = mark[1:] + page
        if not (ROUTE_PARAM.search(route) and page.startswith("/")):
            raise ValueError(
                f"look prepare: --route takes ROUTE=PAGE for a route with a [name] part, not {item}"
            )
        if not on_route(page, route):
            raise ValueError(
                f"look prepare: the page {page} is not on the route {route}"
            )
        given[route] = page
    return args, given


@keeping("records")
def _evidence(root: Path) -> UiEvidence:
    found = head_evidence(root)
    if isinstance(found, UiEvidence):
        if found.groups:
            return found
        reason = "this change is native; take native screenshots, then run `look`"
    else:
        reason = (
            f"fix this first: {found}"
            if found
            else "no visible UI change needs a capture"
        )
    raise ValueError(f"look prepare: {reason}")


def _images(root: Path, groups: tuple[RouteGroup, ...]) -> list[str]:
    """One clean capture set of each group, the prepared one when it is clean."""
    from browser import WIDTHS

    folder = root / ".hard-eng/browser"
    names = [
        group.name if group.name in group.clean else next(iter(group.clean))
        for group in groups
    ]
    return [
        str(folder / f"{name}-{width}.png")
        for name in dict.fromkeys(names)
        for width in WIDTHS
    ]


def _raise_failed(root: Path, failed: dict[str, Exception]) -> None:
    """Raise the capture errors in one text, with what the captures of the other groups still lack; one error alone is raised as it is."""
    from ui_proof import Problem, problem_text

    if not failed:
        return
    with keeping("records"):
        found = head_evidence(root)
    parts = [
        problem_text(
            "the captures",
            [Problem(f"`{name}`", str(error)) for name, error in failed.items()],
        )
    ]
    if isinstance(found, UiEvidence):
        others = [g for g in found.groups if g.problem and g.name not in failed]
        parts.append(
            missing_text(found.head, others, found.saved_sign_ins, found.drift)
            if others
            else found.drift
        )
    texts = [part for part in parts if part]
    if len(texts) == len(failed) == 1:
        raise next(iter(failed.values()))
    raise ValueError("\n".join(texts))


def prepare(root: Path, argv: list[str]) -> int:
    import browser
    from look import look_command

    args, given = _parse(argv)
    missing = [group for group in _evidence(root).groups if group.problem]
    if full := [group for group in missing if group.full]:
        raise ValueError(
            "look prepare: the plan names a full data state, which only you can load; first "
            + "; ".join(
                full_command(
                    group,
                    f" --state {args.state}" if args.state else "",
                    lambda page: page_url(args.url, page),
                )
                for group in full
            )
        )
    pages = [(group, group_page(group.routes, given)) for group in missing]
    if unset := [group.routes[0] for group, page in pages if page is None]:
        raise ValueError(
            "look prepare: give a real page for "
            + ", ".join(f"--route '{route}=<page>'" for route in unset)
        )
    if pages and (reason := browser.sandbox_refusal([])):
        raise ValueError(reason)
    failed: dict[str, Exception] = {}
    for group, page in pages:
        url = page_url(args.url, page) if page else args.url
        argv = [
            "capture",
            url,
            "--session",
            SESSION,
            "--name",
            group.name,
            *(["--state", args.state] if args.state else []),
        ]
        try:
            browser.dispatch(root, argv)
        except CAPTURE_ERRORS as error:
            failed[group.name] = error
    _raise_failed(root, failed)
    with keeping("records"):
        found = _evidence(root)
        if missing := [group for group in found.groups if group.problem]:
            raise ValueError(
                f"look prepare: {missing_text(found.head, missing, found.saved_sign_ins, found.drift)}"
            )
        if found.drift:
            raise ValueError(f"look prepare: {found.drift}")
        plans = sorted({plan for group in found.groups for plan in group.plans})
        if len(plans) > 1:
            print(
                f"Hard Eng: look prepare: the route groups name {len(plans)} plans "
                f"({', '.join(plans)}), so look runs with no plan and reads no "
                "Decision or scope line of a plan; to judge with one plan, run "
                "`python3 .hooks/hard-eng.py look --plan <plan> <images>` on the "
                "images of that plan's routes.",
                flush=True,
            )
        scope = ["--plan", plans[0]] if len(plans) == 1 else []
        host = ["--host", args.host] if args.host else []
        return look_command(root, [*scope, *host, *_images(root, found.groups)])


def page_url(base: str, page: str) -> str:
    """The base URL with the page after its path; a query of the base stays at the end."""
    path, mark, query = base.partition("?")
    joined = f"{path.rstrip('/')}{page}"
    return f"{joined}{'&' if '?' in page else '?'}{query}" if mark else joined
