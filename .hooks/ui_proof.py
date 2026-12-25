"""The visible-change test and the shipping checks for screen evidence: measured captures, the look record and the plan's reference."""

import fnmatch
import hashlib
import re
import subprocess
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast

from flutter_screens import dart_import_visible, guideline_problem, resolve_dart_pending
from gate_config import JsonValue
from native_ui import (
    ASSETS,
    backing_record_is_web,
    change_is_visible,
    is_comment_only_patch,
    is_dart_visible,
    is_native,
    is_swift_visible,
    native_heads,
    retry_native_heads,
)
from plans import _is_test as is_test_path
from project_files import json_record, keep, keeping, parallel_map
from ui_rules import COMMENT_LINE, is_theme_path

if TYPE_CHECKING:
    from capture_fresh import Edits
    from dart_imports import DartPending

NewFindings = Callable[[Mapping[str, object]], str | None]
TextReader = Callable[[str], str | None]
MARKUP = frozenset(
    (".tsx", ".jsx", ".vue", ".svelte", ".astro", ".html", ".css", ".scss", ".less")
)
CATALOG_FOLDERS = frozenset(("l10n", "locales", "i18n", "messages"))
PAGE_WRITE = re.compile(
    r"innerHTML|textContent|createElement|\.style\b|className|classList"
)
ROUTE_PARAM = re.compile(r"(\[[^\]/]+\])")
TEMPLATE_MARKUP = re.compile(r"""(?:^|[\s`'">])</?[a-z][\w-]*(?:\s[^<>]*)?/?>""")
UX_SECTION = re.compile(r"(?ms)^## ux_reference\n(.*?)(?=^## |\Z)")
NOT_APPLICABLE = re.compile(r"N/A — \S")
UNCHANGED_LINE = re.compile(
    r"N/A — unchanged: !\[[^\]]*\]\(([^)\s]+)\) !\[[^\]]*\]\(([^)\s]+)\) — \S"
)
CAPTURE_NAME = re.compile(r"(.+)-(\d+)\.png")
Findings = list[dict[str, object]]
KEPT_CAPTURES: ContextVar[Path | None] = ContextVar("KEPT_CAPTURES", default=None)


@dataclass(frozen=True)
class Change:
    path: str
    patch: str | None
    text: str | None = None
    renamed: bool = False


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def changed_lines(patch: str) -> list[str]:
    return [
        line[1:]
        for line in patch.splitlines()
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]


def _stage(change: Change, defer: bool = False) -> "tuple[bool, bool] | DartPending":
    path = PurePosixPath(change.path)
    if is_test_path(path):
        return False, False
    if change.patch is None:
        return True, False
    suffix = path.suffix.lower()
    if suffix == ".dart":
        dart = dart_import_visible(
            change.patch, change.text, path, change.renamed, is_theme_path, defer
        )
        if dart is not None:
            return dart
    return _fallback_visible(change, path, suffix, change.patch), False


def _fallback_visible(
    change: Change, path: PurePosixPath, suffix: str, patch: str
) -> bool:
    comment_only = is_comment_only_patch(suffix, patch, change.text)
    if comment_only is True:
        return False
    lines = changed_lines(patch)
    if comment_only is None and not any(
        line.strip() and not COMMENT_LINE.match(line) for line in lines
    ):
        return False
    if suffix in MARKUP or suffix in ASSETS or is_theme_path(change.path):
        return True
    if suffix in {".arb", ".storyboard", ".xib"} or (
        suffix == ".json" and CATALOG_FOLDERS & {part.lower() for part in path.parts}
    ):
        return True
    text = change.text if change.text is not None else "\n".join(lines)
    if change.text is None and suffix in {".dart", ".swift"}:
        return suffix == ".swift" or "lib" in path.parts
    if suffix == ".dart":
        return "lib" in path.parts and change_is_visible(patch, text, is_dart_visible)
    if suffix == ".swift":
        return change_is_visible(patch, text, is_swift_visible)
    return suffix in {".js", ".ts"} and any(
        PAGE_WRITE.search(line) or TEMPLATE_MARKUP.search(line) for line in lines
    )


def is_visible(
    change: Change, root: Path | None = None, fetch: TextReader | None = None
) -> bool:
    """Whether the change alters what a user sees: a test file never does; a file with no patch always may."""
    if root is not None:
        return bool(visible_files([change], root, fetch))
    result = _stage(change)
    return result[0] if isinstance(result, tuple) else True


def matches(name: str, patterns: list[str]) -> bool:
    """Whether the path is a UI file: under `ui_paths` and not a file that a Hard Eng update installs."""
    if not any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns):
        return False
    from update import maybe_installed

    return not maybe_installed(name)


def ui_names(item: Mapping[str, object], patterns: list[str]) -> list[tuple[str, bool]]:
    """The names of a changed file under `ui_paths`: its new name, or the old name of a file moved out (a removal, so no patch)."""
    name = str(item["filename"])
    if matches(name, patterns):
        return [(name, True)]
    previous = item.get("previous_filename")
    if previous is not None and matches(str(previous), patterns):
        return [(str(previous), False)]
    return []


def visible_files(
    changes: Sequence[Change], root: Path, fetch: TextReader | None = None
) -> list[str]:
    staged = [_stage(c, True) for c in changes]
    flags = resolve_dart_pending(root, staged, is_theme_path, fetch)
    return [c.path for c, (shown, _) in zip(changes, flags, strict=True) if shown]


def reference_section(plan_text: str) -> str:
    found = UX_SECTION.search(plan_text)
    return found[1].strip() if found else ""


def reference_problem(
    plan_text: str,
    visible: list[str],
    body: str,
    unchanged_note: bool,
    judged: str = "",
) -> str | None:
    """A not-applicable ux_reference, or the PR note `UI appearance: unchanged`, on a visible change. `judged` names the plan and why it answers for these files."""
    if not visible:
        return None
    reference = reference_section(plan_text)
    named = ", ".join(visible[:3]) + (
        f" and {len(visible) - 3} more" if len(visible) > 3 else ""
    )
    if NOT_APPLICABLE.match(reference) and not UNCHANGED_LINE.match(reference):
        return (
            f"the branch changes what users see ({named}), but ux_reference says N/A{judged}; "
            "write the real reference, or `N/A — unchanged: ![Before](<file>) ![After](<file>) — <screen and state>` "
            "with equal captures of the base and the head"
        )
    if unchanged_note and not UNCHANGED_LINE.match(reference):
        return (
            f"`UI appearance: unchanged` on a visible change ({named}) stands only beside the plan line "
            f"`N/A — unchanged: ![Before](<file>) ![After](<file>) — <screen and state>`{judged}"
        )
    return None


@contextmanager
def captures_from(folder: Path | None) -> Generator[None]:
    """Read the capture records from `folder` (see ship_evidence.kept_captures) instead of a checkout's `.hard-eng/browser`, when it is set."""
    token = KEPT_CAPTURES.set(folder)
    try:
        yield
    finally:
        KEPT_CAPTURES.reset(token)


def browser_record_files(root: Path) -> list[tuple[Path, dict[str, object]]]:
    folder = KEPT_CAPTURES.get() or root / ".hard-eng/browser"
    return keep("records", ("captures", str(folder)), lambda: _capture_files(folder))


def _capture_files(folder: Path) -> list[tuple[Path, dict[str, object]]]:
    found: list[tuple[Path, dict[str, object]]] = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        record = json_record(path)
        if record is not None and "sha256" in record and "image" in record:
            found.append((path, record))
    return found


def merge_base(
    root: Path, base_ref: str, head: str = "HEAD", base_sha: str | None = None
) -> str:
    target = head or "HEAD"
    remote_ref = f"origin/{base_ref}"
    for ref in (base_sha, remote_ref) if base_sha else (remote_ref,):
        done = subprocess.run(
            ["git", "merge-base", target, ref],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode == 0:
            return done.stdout.strip()
    return ""


def finding_rules(record: Mapping[str, object]) -> str:
    found = cast(Findings, record["findings"])
    return ", ".join(sorted({str(item.get("rule")) for item in found}))


def unrecorded(record: Mapping[str, object], base: Mapping[str, object]) -> Findings:
    from ui_regress import compare_findings

    return compare_findings(record, base)[0]


def _capture_stems(
    root: Path,
    records: list[dict[str, object]],
    digest: str,
    head: str,
    *,
    allow_dirty: bool = False,
) -> list[str]:
    """The capture sets of the image with this digest that count at the head (see capture_fresh.capture_current), or every set when none does."""
    from capture_fresh import capture_current

    stems = list(
        dict.fromkeys(_stem(item) for item in records if item["sha256"] == digest)
    )
    current = [
        stem
        for stem in stems
        if any(
            capture_current(root, item, head, allow_dirty=allow_dirty)
            for item in records
            if _stem(item) == stem
        )
    ]
    return current or stems


def measure_found(
    root: Path, head: str, digests: list[str]
) -> list[tuple[Path, dict[str, object]]]:
    """The browser records of the head for the images with these digests."""
    items = browser_record_files(root)
    records = [record for _, record in items]
    sets = {digest: _capture_stems(root, records, digest, head) for digest in digests}
    return [
        (path, record)
        for path, record in items
        if _stem(record) in sets.get(str(record["sha256"]), [])
    ]


def on_route(captured: str, route: str) -> bool:
    """Whether a captured page is the route itself or a path, query or fragment below it; a `[name]` segment of the route matches any one path segment; the home route `/` is the home page only; a hash that starts with `/` is part of the route, not a fragment."""
    if "#/" in captured or "#/" in route:
        page, _, view = captured.partition("#")
        route, _, view_route = route.partition("#")
        return on_route(page, route) and on_route(
            view if view[:1] == "/" else "/", view_route or "/"
        )
    if route == "/":
        return captured == "/" or captured[:2] in ("/?", "/#")
    pattern = "".join(
        "[^/?#]+" if part.startswith("[") else re.escape(part)
        for part in ROUTE_PARAM.split(route)
    )
    found = re.match(pattern, captured)
    return found is not None and (
        found.end() == len(captured)
        or route.endswith("/")
        or captured[found.end()] in "/?#"
    )


def off_surface(captured: str, routes: Sequence[str]) -> bool:
    """Whether a plan names routes and the captured page is none of them."""
    return bool(routes) and not any(on_route(captured, route) for route in routes)


def _stem(record: Mapping[str, object]) -> str:
    name = CAPTURE_NAME.fullmatch(str(record["image"]))
    return name[1] if name else str(record["image"])


class Problem(NamedTuple):
    label: str
    sentence: str
    step: str = ""


Problems = list[Problem]


def _whole(problem: Problem) -> str:
    return f"{problem.sentence}; {problem.step}" if problem.step else problem.sentence


def problem_text(heading: str, problems: Sequence[Problem]) -> str | None:
    """The one text for problems: the old sentence alone for one problem, else a count line and a line for each, identical lines once; a step that two or more lines share is printed once, after them."""
    unique = list(dict.fromkeys(problems))
    if len(unique) < 2:
        return _whole(unique[0]) if unique else None
    labels: dict[str, list[str]] = {}
    for problem in unique:
        if problem.step:
            labels.setdefault(problem.step, []).append(problem.label)
    shared = {step: names for step, names in labels.items() if len(names) > 1}
    lines = []
    for problem in unique:
        text = problem.sentence if problem.step in shared else _whole(problem)
        lines.append(f"- {problem.label}: {text}" if problem.label else f"- {text}")
    for step, names in shared.items():
        target = (
            "the lines above that name none"
            if len(shared) == 1
            else f"findings at {', '.join(names)}"
        )
        lines.append(f"- step for {target}: {step}")
    return "\n".join([f"{len(unique)} problems with {heading}:", *lines])


def set_problems(stem: str, problems: Problems) -> Problems:
    return [problem._replace(label=f"`{stem}` {problem.label}") for problem in problems]


def _off_surface_sentence(peer: Mapping[str, object], routes: Sequence[str]) -> str:
    return f"the After capture {peer['image']} is of the page {peer.get('route') or 'unknown'}, but the plan's Surface names {', '.join(routes)}; capture the changed screen"


def off_surface_problem(
    by_image: Mapping[str, tuple[Path, dict[str, object]]],
    stem: str,
    routes: Sequence[str],
) -> Problem | None:
    """The first record of the set that shows a page other than `routes`, as a problem."""
    from browser import WIDTHS

    for width in WIDTHS:
        entry = by_image.get(f"{stem}-{width}.png")
        if entry is not None and off_surface(str(entry[1].get("route", "")), routes):
            return Problem(f"{width} px", _off_surface_sentence(entry[1], routes))
    return None


def _set_problems(
    root: Path,
    by_image: Mapping[str, tuple[Path, dict[str, object]]],
    stem: str,
    head: str,
    routes: Sequence[str],
    hashes: set[str],
    *,
    allow_dirty: bool,
    edits: "Edits | None",
    new_findings: NewFindings,
    own_only: bool,
) -> Iterator[Problem]:
    from browser import WIDTHS
    from capture_fresh import capture_current, predates_edit, recovery

    seen = False
    pending: Problems = []
    for width in WIDTHS:
        label = f"{width} px"
        entry = by_image.get(f"{stem}-{width}.png")
        if entry is None:
            missing = Problem(
                label,
                f"the After capture {stem} has no measured record at {width} px; capture it at every width",
            )
            if own_only and not seen:
                pending.append(missing)
            else:
                yield missing
            continue
        path, peer = entry
        off = off_surface(str(peer.get("route", "")), routes)
        if own_only and off and not seen:
            return
        seen = True
        yield from pending
        pending.clear()
        if off:
            yield Problem(label, _off_surface_sentence(peer, routes))
        if not capture_current(root, peer, head, allow_dirty=allow_dirty):
            yield Problem(
                label,
                f"the After capture {peer['image']} was not taken at the head ({head[:12]}) from a clean tree; "
                + recovery(root, peer, head),
            )
        if (
            allow_dirty
            and (since := predates_edit(root, peer, path, edits)) is not None
        ):
            yield Problem(
                label,
                f"the measured capture {peer['image']} predates the latest UI edit{since}; run `browser capture` again",
            )
        if peer.get("findings") and (step := new_findings(peer)):
            yield Problem(
                label,
                f"the measured capture {peer['image']} has findings ({finding_rules(peer)})",
                step,
            )
        hashes.add(str(peer["sha256"]))


def capture_set_problem(
    root: Path,
    by_image: Mapping[str, tuple[Path, dict[str, object]]],
    stem: str,
    head: str,
    routes: Sequence[str],
    *,
    allow_dirty: bool = False,
    edits: "Edits | None" = None,
    new_findings: NewFindings,
    own_only: bool = False,
    collect: bool = True,
) -> tuple[Problems, set[str]]:
    """The problems of one capture set at every width, each as (width, sentence), plus its image hashes when clean; with `collect` off, only the first problem, after the same calls that stop at it; findings for which `new_findings` gives no step, as the base capture of the screen records them, block nothing. With `own_only`, a set whose first record is not on `routes` gives neither a problem nor hashes."""
    hashes: set[str] = set()
    found = _set_problems(
        root,
        by_image,
        stem,
        head,
        routes,
        hashes,
        allow_dirty=allow_dirty,
        edits=edits,
        new_findings=new_findings,
        own_only=own_only,
    )
    problems = list(found if collect else islice(found, 1))
    return problems, set() if problems else hashes


def measured_digest_problem(
    root: Path,
    head: str,
    digests: Sequence[str],
    routes: Sequence[str] = (),
    *,
    allow_dirty: bool = False,
    edits: "Edits | None" = None,
    evidence: Path | None = None,
    new_findings: NewFindings,
) -> str | None:
    """Each After image, by its digest, is a measured capture that counts at the head (see capture_fresh.capture_current) with no finding, and its name has a record at every width; of several sets with the same image, all that count are judged. Every image that matches no capture is named in one message. `ship` and the local check both judge through this. `root` is the checkout that holds the head; the records are in `evidence` when it is another folder."""
    items = browser_record_files(evidence or root)
    records = [record for _, record in items]
    by_image = {str(record["image"]): (path, record) for path, record in items}
    found = {
        digest: _capture_stems(root, records, digest, head, allow_dirty=allow_dirty)
        for digest in sorted(set(digests))
    }
    problems: Problems = []
    if unmatched := [digest[:12] for digest, stems in found.items() if not stems]:
        names = (
            f"an After image (sha256 {unmatched[0]}) matches"
            if len(unmatched) == 1
            else f"{len(unmatched)} After images (sha256 {', '.join(unmatched)}) match"
        )
        problems.append(
            Problem(
                "",
                f"{names} no measured capture in .hard-eng/browser; "
                "take After images with `browser capture` or `browser measure`, and draw rings only with --ring",
            )
        )
    for stem in dict.fromkeys(stem for stems in found.values() for stem in stems):
        lines, _ = capture_set_problem(
            root,
            by_image,
            stem,
            head,
            routes,
            allow_dirty=allow_dirty,
            edits=edits,
            new_findings=new_findings,
        )
        if lines:
            problems += set_problems(stem, lines)
    return problem_text("the After images", problems) if problems else None


def measured_problem(
    root: Path,
    head: str,
    after: list[bytes],
    routes: Sequence[str] = (),
    point: str = "",
) -> str | None:
    from ui_regress import old_finder

    new_findings = old_finder(root, root, lambda: point, head)
    digests = [sha256(data) for data in after]
    return measured_digest_problem(
        root, head, digests, routes, new_findings=new_findings
    )


def _committed_plan_digest(root: Path, head: str, plan: Path | None) -> tuple[str, str]:
    from look import committed_plan_blob

    if plan is None or not plan.is_file():
        return "", ""
    try:
        rel = plan.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return "", ""
    committed = committed_plan_blob(root, head, rel)
    return (rel, sha256(committed)) if committed is not None else (rel, "")


def _plan_mismatch(
    record: dict[str, object], plan_rel: str, plan_digest: str
) -> str | None:
    recorded_plan = record.get("plan")
    if recorded_plan is None:
        return None
    valid = (
        isinstance(recorded_plan, str)
        and bool(recorded_plan)
        and bool(plan_digest)
        and recorded_plan == plan_rel
        and record.get("plan_sha256") == plan_digest
    )
    if valid:
        return None
    return (
        "Look review: the record used a different or uncommitted plan "
        f"({recorded_plan}); run `look` with this PR's committed plan"
    )


def _look_rules_problem(
    record: dict[str, object], wanted: list[str], *, require_design: bool = False
) -> str | None:
    from plans import split_rule_line

    lines = cast(list[str], record.get("rules", []))
    parsed = [split_rule_line(line) for line in lines]
    if [item[0] for item in parsed] != wanted or any(
        item[1] == "Fail" for item in parsed
    ):
        return "Look review: the record lacks a line for each Usability rule or holds a Fail; run `look` again"
    if require_design and any(
        item[0] == "Design system" and item[1] == "N/A" for item in parsed
    ):
        return "Look review: Design system cannot be N/A when DESIGN.md is present; run `look` again"
    return None


def look_base_problem(
    record: dict[str, object], head: str, design: tuple[str, bool], wanted: list[str]
) -> str | None:
    expected_design, judged = design
    if record.get("outcome") != "clean":
        return f"Look review: the record for {head[:12]} is {record.get('outcome')}; fix the screen and run `look` again"
    if expected_design and record.get("design_doc") != expected_design:
        return "Look review: the record did not judge against the current DESIGN.md; run `look` again"
    return _look_rules_problem(record, wanted, require_design=judged)


def look_record_problem(
    record: dict[str, object],
    head: str,
    body: str,
    after: list[bytes],
    root: Path | None = None,
    plan_rel: str = "",
    plan_digest: str = "",
) -> str | None:
    """Why one look record does not back the PR: not clean, stale design doc, mismatched plan, lacking an After image or a rule line, or not the block in the body."""
    import look
    from plans import usability_rules

    if problem := _plan_mismatch(record, plan_rel, plan_digest):
        return problem
    design = look.design_state(root, head) if root is not None else ("", False)
    if problem := look_base_problem(
        record, head, design, [name for name, _ in usability_rules()]
    ):
        return problem
    images = cast(list[dict[str, object]], record.get("images", []))
    hashes = {item["sha256"] for item in images}
    if missing := [d for d in map(sha256, after) if d not in hashes]:
        return f"Look review: the record does not cover the After image {missing[0][:12]}; run `look` on the After images"
    if problem := look.block_problem(body, len(after)):
        return f"Look review: {problem}"
    if look.block_text(record) not in body.replace("\r\n", "\n"):
        return "Look review: the PR block is not the block of this head's record; paste the block that `look` printed"
    return None


def look_problem(
    root: Path,
    head: str,
    body: str,
    after: list[bytes],
    plan_rel: str = "",
    plan_digest: str = "",
    read_point: str | None = None,
) -> str | None:
    """A clean look record for this head that covers each After image, and a PR block that matches it; with `read_point` (the commit where the branch left the base, or empty when unknown), also a clean look read of each of them on this branch."""
    from look_passes import clean_read_problem
    from look_records import records_for

    records = records_for(root, head)
    if not records:
        return f"Look review: no record for {head[:12]}; run `python3 .hooks/hard-eng.py look <After images>` and paste its block into the PR body"
    problems = [
        look_record_problem(r, head, body, after, root, plan_rel, plan_digest)
        for r in records
    ]
    if None not in problems:
        return problems[0]
    if read_point is None:
        return None
    backing = records[problems.index(None)]
    return clean_read_problem(
        root, head, backing, [sha256(data) for data in after], read_point
    )


def evidence_problem(
    root: Path,
    head: str,
    body: str,
    after: list[bytes],
    visible: list[str],
    routes: Sequence[str] | None = None,
    plan_rel: str = "",
    plan_digest: str = "",
    read_point: str | None = None,
    changed_ui: Sequence[str] = (),
    base_point: str = "",
) -> str | None:
    native_paths = list(dict.fromkeys((*visible, *changed_ui)))
    verify_native = not visible
    if not is_native(
        native_paths, root, native_heads(head), verify_native=verify_native
    ):
        from ui_drift import library_file, screens_problem

        library = None if routes is None else library_file(root, visible)
        measured = measured_problem(root, head, after, routes or (), base_point)
        screens = screens_problem(root, head, root, library, routes, lambda: base_point)
        if problems := [text for text in (measured, screens) if text]:
            return "\n".join(problems)
    if problem := look_problem(
        root, head, body, after, plan_rel, plan_digest, read_point
    ):
        return problem
    if backing_record_is_web(
        root,
        head,
        native_paths,
        {sha256(data) for data in after},
        lambda r: (
            look_record_problem(r, head, body, after, root, plan_rel, plan_digest)
            is None
        ),
        verify_native=verify_native,
    ):
        return measured_problem(root, head, after, routes or (), base_point)
    return None


def _classify_changes(
    root: Path, files: Sequence[Mapping[str, object]], patterns: list[str]
) -> tuple[list[Change], list[tuple[bool, bool]], list[str]]:
    from gate_config import generated_sources

    changes = [
        Change(
            name,
            p if isinstance(p := item.get("patch") if is_new else None, str) else None,
            f.read_text(errors="replace") if (f := root / name).is_file() else None,
            bool(item.get("previous_filename") or item.get("status") == "renamed"),
        )
        for item in files
        for name, is_new in ui_names(item, patterns)
    ]
    staged = [_stage(c, True) for c in changes]
    flags = resolve_dart_pending(root, staged, is_theme_path)
    visible = [c.path for c, (shown, _) in zip(changes, flags, strict=True) if shown]
    generated = generated_sources(root, visible)
    return changes, flags, [name for name in visible if name not in generated]


def visible_changes(
    root: Path, files: Sequence[Mapping[str, object]], patterns: list[str]
) -> tuple[list[Change], list[str]]:
    """The PR's changed UI files, and the names of those that can change what a screen shows, generated sources left out."""
    changes, _, visible = _classify_changes(root, files, patterns)
    return changes, visible


def ship_problem(
    root: Path,
    head: str,
    body: str,
    files: list[dict[str, object]],
    patterns: list[str],
    plan_text: str,
    after_urls: list[str],
    base_ref: str,
    videos: int = 0,
    base_sha: str | None = None,
    plan_rel: str = "",
    plan_digest: str = "",
    count_reads: bool = False,
    downloaded: dict[str, bytes] | None = None,
    classified: tuple[list[Change], list[tuple[bool, bool]], list[str]] | None = None,
) -> str | None:
    """What the PR lacks of screen evidence for its visible changes; None when the checks pass. `count_reads` also needs a clean look read of every After image on this branch, after it left the base."""
    from ship_evidence import UI_APPEARANCE_UNCHANGED, motion_problem

    changes, flags, visible = classified or _classify_changes(root, files, patterns)
    motion = [c for c, (_, uri) in zip(changes, flags, strict=True) if not uri]
    if problem := motion_problem(root, motion, videos):
        return problem
    note = bool(UI_APPEARANCE_UNCHANGED.search(body))
    if problem := reference_problem(plan_text, visible, body, note):
        return problem
    if visible and UNCHANGED_LINE.match(reference_section(plan_text)):
        from ui_unchanged import unchanged_problem

        if problem := unchanged_problem(
            root,
            reference_section(plan_text),
            head,
            merge_base(root, base_ref, head=head, base_sha=base_sha),
            visible=visible,
        ):
            return problem
    if problem := guideline_problem(
        root, [name for name in visible if (root / name).is_file()]
    ):
        return problem
    changed_ui = [change.path for change in changes]
    if (
        videos
        and not after_urls
        and visible
        and not is_native(
            list(dict.fromkeys((*visible, *changed_ui))), root, native_heads(head)
        )
    ):
        return "the After is a video only; a web change also needs a measured After image, which `browser capture` writes at every width"
    after = _download_all(root, after_urls, downloaded)
    if not after:
        return None
    pr_files = {str(item["filename"]) for item in files}
    reference = reference_section(plan_text)
    visual = reference and not NOT_APPLICABLE.match(reference)
    from ui_plan_owner import surface_routes_or_problem

    routes, surface_error = (
        surface_routes_or_problem(plan_text) if visual else (None, None)
    )
    if surface_error:
        return surface_error
    verified_digest = plan_digest if plan_rel and plan_rel in pr_files else ""
    point = merge_base(root, base_ref, head=head, base_sha=base_sha)
    return evidence_problem(
        root,
        head,
        body,
        after,
        visible,
        routes,
        plan_rel,
        verified_digest,
        point if count_reads else None,
        changed_ui,
        point,
    )


def changed_files(
    root: Path, owner: str, name: str, number: int
) -> list[dict[str, JsonValue]]:
    """The PR's files from the API, each with its name, its old name when renamed and its patch."""
    from shipping import ShippingError, _api_items

    endpoint = f"repos/{owner}/{name}/pulls/{number}/files?per_page=100"
    items = _api_items(root, endpoint, "files", "PR files query")
    for item in items:
        filename = item.get("filename")
        if not isinstance(filename, str) or not filename.strip():
            raise ShippingError("PR files query has an invalid filename")
        previous = item.get("previous_filename")
        if previous is not None and (
            not isinstance(previous, str) or not previous.strip()
        ):
            raise ShippingError("PR files query has an invalid previous filename")
    return items


def file_names(files: list[dict[str, JsonValue]], patterns: list[str]) -> list[str]:
    """The new name of each changed file, and the old name of each renamed one, that is a UI file."""
    names: set[str] = set()
    for item in files:
        names.add(cast(str, item["filename"]))
        if item.get("previous_filename") is not None:
            names.add(cast(str, item["previous_filename"]))
    return sorted(name for name in names if matches(name, patterns))


def download(root: Path, url: str) -> bytes:
    """The raw bytes of a GitHub PR attachment, fetched with the user's own sign-in."""
    from shipping import ShippingError

    try:
        result = subprocess.run(
            ["gh", "api", "--method", "GET", url],
            cwd=root,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ShippingError(
            f"UI evidence attachment cannot be downloaded: {url}"
        ) from error
    if result.returncode != 0 or not result.stdout:
        raise ShippingError(f"UI evidence attachment cannot be downloaded: {url}")
    return result.stdout


def _download_all(
    root: Path, urls: list[str], cache: dict[str, bytes] | None = None
) -> list[bytes]:
    store = cache if cache is not None else {}
    missing = [u for u in dict.fromkeys(urls) if u not in store]
    fetched = parallel_map(lambda u: download(root, u), missing)
    store.update(zip(missing, fetched, strict=True))
    return [store[u] for u in urls]


def attachment_kinds(
    root: Path,
    urls: list[str],
    check: Callable[[Path, str], str],
    fetch: Callable[[Path, str], tuple[str, bytes]] | None,
) -> tuple[dict[str, str], dict[str, bytes]]:
    """The type of each attachment, and the bytes of each After image that `fetch` read in full; the others get only `check`."""
    after = set(urls[len(urls) // 2 :])
    fetched: dict[str, bytes] = {}

    def kind_of(url: str) -> str:
        if fetch is None or url not in after:
            return check(root, url)
        kind, data = fetch(root, url)
        if kind.startswith("image/"):
            fetched[url] = data
        return kind

    unique = list(dict.fromkeys(urls))
    return dict(zip(unique, parallel_map(kind_of, unique), strict=True)), fetched


class Described(Protocol):
    @property
    def body(self) -> str: ...
    @property
    def head_sha(self) -> str: ...
    @property
    def base_ref(self) -> str: ...


@keeping("records", "run")
def ui_evidence(
    root: Path,
    pull: Described,
    files: list[dict[str, JsonValue]],
    patterns: list[str],
    plan: Path | None,
    check_attachment: Callable[[Path, str], str],
    merged: str | None = None,
    gitlab: tuple[str, str | None] | None = None,
    fetch: Callable[[Path, str], tuple[str, bytes]] | None = None,
) -> None:
    """Raise ValueError when a PR that changes a UI file lacks its screen evidence. `merged` is the merge commit of a PR that is already merged (the delivered stage); without it the stage is ready, which also needs one full look read. A merged PR whose head cannot be captured again is judged a second time at the merge commit."""
    from ship_evidence import (
        attachment_urls,
        has_pr_plan,
        keep_captures,
        kept_captures,
        merge_route,
        merged_problem,
    )

    try:
        urls = attachment_urls(
            pull.body, file_names(files, patterns), patterns, gitlab=gitlab
        )
        kinds, fetched = attachment_kinds(root, urls, check_attachment, fetch)
    except ValueError as error:
        if not merged:
            raise
        route = merge_route(merged, has_pr_plan(root, plan, files))
        raise ValueError(f"{error}. {route}") from error
    final = urls[len(urls) // 2 :]
    after = [url for url in final if kinds[url].startswith("image/")]
    videos = sum(kinds[url].startswith("video/") for url in final)
    plan_text = plan.read_text() if plan is not None and plan.is_file() else ""
    downloaded = {url: fetched[url] for url in after} if fetch is not None else {}
    kept = kept_captures(root, pull.head_sha) if merged else None
    classified = _classify_changes(root, files, patterns)

    def judged_at(commit: str, saved: Path | None = None) -> str | None:
        plan_rel, plan_digest = _committed_plan_digest(root, commit, plan)
        with (
            retry_native_heads(commit, pull.head_sha, merged),
            captures_from(saved),
        ):
            try:
                return ship_problem(
                    root,
                    commit,
                    pull.body,
                    cast(list[dict[str, object]], files),
                    patterns,
                    plan_text,
                    after,
                    pull.base_ref,
                    videos,
                    base_sha=getattr(pull, "base_sha", None),
                    plan_rel=plan_rel,
                    plan_digest=plan_digest,
                    count_reads=merged is None,
                    downloaded=downloaded,
                    classified=classified,
                )
            except ValueError as error:
                if merged is None:
                    raise
                return str(error)

    problem = judged_at(pull.head_sha, kept)
    if problem and merged:
        problem = merged_problem(
            root,
            pull,
            merged,
            problem,
            judged_at,
            after,
            plan,
            files,
            downloaded,
        )
    elif not problem and not merged:
        digests = {sha256(data) for data in downloaded.values()}
        keep_captures(root, pull, digests, classified[2], plan_text)
    if problem:
        raise ValueError(f"UI evidence: {problem}")
