"""The plan's `N/A — unchanged:` pair: equal captures of the base and the head at every width."""

import fnmatch
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

from ui_proof import (
    CAPTURE_NAME,
    UNCHANGED_LINE,
    Problem,
    browser_record_files,
    finding_rules,
    off_surface,
    problem_text,
)

if TYPE_CHECKING:
    from capture_fresh import Edits


PAIR = re.compile(
    r"!\[[^\]]*\]\(([^)\s]+)\) !\[[^\]]*\]\(([^)\s]+)\) — (\S.*?)(?=[;,. ]*!\[[^\]]*\]\([^)\s]+\) !\[|$)"
)
PAIR_LINE = re.compile(r"\s*(?:[-*] )?(?:N/A — unchanged: )?!\[")
UNREAD_PAIR = "the unchanged line names pictures, but no pair can be read; write `N/A — unchanged: ![Before](<picture>) ![After](<picture>) — <route or part>` on one line"


class Pair(NamedTuple):
    before: str
    after: str
    text: str
    route: str


def _pair_lines(reference: str) -> list[str]:
    """The lines that start a pair, each joined with the lines after it while a picture link of a pair is still open there, as when an editor wraps the line."""
    found = []
    lines = iter(reference.splitlines())
    for line in lines:
        if not PAIR_LINE.match(line):
            continue
        whole = line
        while whole.count("![") > 2 * len(PAIR.findall(whole)):
            if not (more := next(lines, "")).strip():
                break
            whole = f"{whole.rstrip()} {more.strip()}"
        found.append(whole)
    return found


def unchanged_pairs(reference: str) -> list[Pair]:
    """Each Before and After pair of the plan's unchanged lines, with the text after its dash and the route that this text names; a later line may start with the pair itself."""
    from local_ui_proof import named_route

    return [
        Pair(found[1], found[2], found[3], named_route(found[3]))
        for line in _pair_lines(reference)
        for found in PAIR.finditer(line)
    ]


def _before_recovery(
    commits: tuple[Path, str, str],
    stem: str,
    after: Mapping[str, object],
    width: int,
    taken: object = None,
) -> Problem | None:
    from ui_regress import base_capture_recovery

    advice = base_capture_recovery(*commits, stem, after, before=True, taken=taken)
    if not advice:
        return None
    return Problem(
        f"{width} px", "the unchanged pair needs a matching Before capture", advice
    )


def _one_line(width: int, found: Sequence[str | Problem]) -> str | Problem | None:
    """The problems of one width as one: their sentences joined, with the step of the last one, which other widths can share."""
    if len(found) < 2:
        return found[0] if found else None
    *first, last = [
        item if isinstance(item, Problem) else Problem("", item) for item in found
    ]
    sentences = [f"{p.sentence}; {p.step}" if p.step else p.sentence for p in first]
    return Problem(
        f"{width} px", "; also, ".join([*sentences, last.sentence]), last.step
    )


def _unchanged_width_problem(
    root: Path,
    by_image: Mapping[str, tuple[Path, dict[str, object]]],
    stems: list[str],
    width: int,
    head: str,
    base: str,
    *,
    routes: Sequence[str],
    allow_dirty_after: bool,
    edits: "Edits | None",
) -> str | Problem | None:
    """Every problem of the pair at this width in one line; a missing record, a page off the surface, a needed Before capture or different bytes stands alone, as its step takes the captures again or ends the claim."""
    from capture_fresh import (
        base_capture_counts,
        capture_current,
        predates_edit,
        recovery,
    )

    before_entry = by_image.get(f"{stems[0]}-{width}.png")
    after_entry = by_image.get(f"{stems[1]}-{width}.png")
    missing = f"the unchanged pair has no measured record at {width} px; capture it at every width"
    if after_entry is None:
        return missing
    after_path, after = after_entry
    commits = root, base, head
    after_counts = capture_current(root, after, head, allow_dirty=True)
    if before_entry is None:
        return (
            _before_recovery(commits, stems[0], after, width) or missing
            if after_counts and not off_surface(str(after.get("route", "")), routes)
            else missing
        )
    _, before = before_entry
    if wrong := [
        f"the unchanged {side} capture {record['image']} is of the page "
        f"{record.get('route') or 'unknown'}, but the plan names {', '.join(routes)}; capture the changed screen"
        for side, record in (("Before", before), ("After", after))
        if off_surface(str(record.get("route", "")), routes)
    ]:
        return _one_line(width, wrong)
    same_bytes = before["sha256"] == after["sha256"]
    before_counts = same_bytes and base_capture_counts(
        root, before, base, head, allow_dirty=True, require_ancestor=False
    )
    taken = None if same_bytes else before.get("commit")
    if (
        after_counts
        and not before_counts
        and (problem := _before_recovery(commits, stems[0], after, width, taken))
    ):
        return problem
    if not same_bytes:
        return f"the unchanged pair differs at {width} px; the screen changed, so write a real ux_reference"
    problems: list[str | Problem] = []
    if not (before_counts and after_counts):
        problems.append(
            f"the unchanged pair must be a Before taken at the base ({base[:12]}) and an After taken at the head ({head[:12]}) at {width} px, "
            "or taken at an earlier clean commit from which only test files, plans and Hard Eng files changed since"
        )
    uncommitted = after.get("dirty") and after.get("commit") == head
    if before.get("dirty") or (not allow_dirty_after and uncommitted):
        step = (
            "commit and capture again"
            if before.get("dirty")
            else recovery(root, after, head)
        )
        problems.append(
            f"the unchanged pair was taken with uncommitted changes at {width} px; {step}"
        )
    if (since := predates_edit(root, after, after_path, edits)) is not None:
        problems.append(
            f"the unchanged pair predates the latest UI edit{since} at {width} px; capture again"
        )
    if before_counts and (
        found := _unchanged_findings_problem(before, after, width, commits)
    ):
        problems.append(found)
    return _one_line(width, problems)


def _unchanged_findings_problem(
    before: Mapping[str, object],
    after: Mapping[str, object],
    width: int,
    commits: tuple[Path, str, str],
) -> str | Problem | None:
    from ui_position import position_replay_recovery
    from ui_proof import _stem
    from ui_regress import (
        COVER_RULE_UPGRADE,
        base_capture_recovery,
        compare_findings,
        cover_rule_recovery,
    )

    if cover_rule_recovery(before, after):
        advice = base_capture_recovery(*commits, _stem(before), after, before=True)
        reason = f"the unchanged pair uses different cover rules at {width} px"
        return (
            Problem(f"{width} px", reason, advice)
            if advice
            else f"{reason}. {COVER_RULE_UPGRADE}"
        )
    new, same_screen = compare_findings(after, before)
    if recovery := position_replay_recovery(after, new, base=before):
        advice = base_capture_recovery(
            *commits, _stem(before), after, positional=True, before=True
        )
        return (
            Problem(
                f"{width} px",
                "the unchanged pair needs comparable positions",
                f"{advice}. {recovery}",
            )
            if advice
            else recovery
        )
    if not same_screen:
        return f"the unchanged pair must show the same screen at {width} px before it can compare positional findings"
    if new:
        if advice := base_capture_recovery(
            *commits, _stem(before), after, before=True, taken=before.get("commit")
        ):
            return Problem(
                f"{width} px",
                "the Before capture lacks the findings of the After capture",
                advice,
            )
        return f"the unchanged After capture {after['image']} has findings that the Before capture did not record ({finding_rules({'findings': new})}); fix the screen and capture again"
    return None


def pair_stems(source: Path, pair: Pair) -> tuple[list[str], str]:
    """The capture names of an unchanged pair of the plan, or none and the links that name no capture in `.hard-eng/browser`."""
    folder = (source / ".hard-eng/browser").resolve()
    stems: list[str] = []
    wrong: list[str] = []
    for link in (pair.before, pair.after):
        path = (source / link).resolve()
        name = CAPTURE_NAME.fullmatch(path.name)
        if path.parent != folder or name is None:
            wrong.append(link)
        else:
            stems.append(name[1])
    return ([], " and ".join(wrong)) if wrong else (stems, "")


PICTURES = (".png", ".jpg", ".jpeg", ".webp")


def _git(root: Path, *arguments: str) -> str:
    done = subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=False
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def _picture_blob(root: Path, commit: str, link: str) -> str:
    """The blob of the picture file that the commit holds at the link, or empty."""
    if not link.lower().endswith(PICTURES):
        return ""
    entry = _git(root, "ls-tree", commit, "--", link).split()
    return entry[2] if entry[:1] and entry[0].startswith("100") else ""


# The Gradle block that makes a module an Android one, and the Kotlin source sets of a browser target.
ANDROID_BLOCK = re.compile(r"^\s*(?:android|androidLibrary)\s*\{", re.MULTILINE)
WEB_SOURCE_SET = re.compile(r"(?:^|/)src/(?:js|wasmJs|web)Main/")


def _in_android_module(
    root: Path, commit: str, name: str, manifests: tuple[str, ...]
) -> bool:
    """Whether the file is under `src/` of a module that holds an Android manifest or whose own Gradle file has the Android block."""
    from native_ui import _read_at

    if name.startswith(manifests):
        return True
    parts = PurePosixPath(name).parts
    return any(
        ANDROID_BLOCK.search(_read_at(root, f"{module}{build}", commit) or "")
        for module in (
            "".join(f"{folder}/" for folder in parts[:at])
            for at, part in enumerate(parts)
            if part == "src"
        )
        for build in ("build.gradle.kts", "build.gradle")
    )


def android_only(visible: Sequence[str], root: Path, commit: str) -> bool:
    """True when the commit holds an Android manifest and no web code, and each changed screen file is Kotlin, Java, XML or an image of an Android module; each HTML file and each source set of a browser target counts as web code."""
    from native_ui import (
        ASSETS,
        _gate_ui_context,
        _repo_is_native_only,
        _repo_paths,
    )

    paths = _repo_paths(root, commit)
    manifests = tuple(
        "/".join((*path.parts[:-3], "src", ""))
        for path in paths
        if path.name == "AndroidManifest.xml" and path.parts[-3:-2] == ("src",)
    )
    sources = (".kt", ".java", ".xml", *ASSETS)
    if (
        not manifests
        or any(WEB_SOURCE_SET.search(path.as_posix()) for path in paths)
        or not all(
            name.lower().endswith(sources)
            and _in_android_module(root, commit, name, manifests)
            for name in visible
        )
    ):
        return False
    packages, ui_paths = _gate_ui_context(root, commit)
    return _repo_is_native_only(
        root, packages, ui_paths, commit, exempt_swift_resources=False, native=True
    )


def _native_project(
    root: Path, visible: Sequence[str], commits: tuple[str, ...]
) -> bool:
    """Whether the changed screens are native, of Dart, Swift or an Android module, and no named commit holds web code."""
    from native_ui import _origin_is_native

    return bool(visible) and all(
        _origin_is_native(list(visible), root, commit, verify_native=True)
        or android_only(visible, root, commit)
        for commit in commits
    )


def _tree(root: Path, commit: str) -> dict[str, tuple[str, str]]:
    """The mode and blob of each path that the commit holds."""
    rows = _git(root, "ls-tree", "-r", "-z", commit).split("\0")
    found = (row.split("\t", 1) for row in rows if row)
    return {path: (meta.split()[0], meta.split()[2]) for meta, path in found}


def _unshown_pictures(
    root: Path, names: Sequence[str], base: str, head: str
) -> set[str]:
    """The named pictures that no screen shows: those that neither commit holds, such as a removed older After, and new ones with the bytes of a file at the base, such as the After of another pair. A file under `ui_paths` can be an asset that the app picks by its path, so it counts only in a test folder, where golden pictures are."""
    import plans
    from capture_fresh import ui_patterns

    patterns = ui_patterns(root)
    pictures = [
        name
        for name in names
        if name.lower().endswith(PICTURES)
        and (
            plans._is_test(PurePosixPath(name))
            or not any(fnmatch.fnmatchcase(name, item) for item in patterns)
        )
    ]
    if not pictures:
        return set()
    old, new = _tree(root, base), _tree(root, head)
    blobs = {blob for _, blob in old.values()}
    return {
        name
        for name in pictures
        if name not in old
        and (
            name not in new
            or (new[name][0].startswith("100") and new[name][1] in blobs)
        )
    }


def _after_write(
    root: Path, after: str, blob: str, base: str, head: str
) -> tuple[str, int, bool]:
    """The newest commit of the branch that wrote the content of the After picture, and its author time; with no such commit, whether one changed its file mode. Git lists a merge commit here only when its picture differs from each parent, and prints no row for it. The `--no-` options keep the person's log settings out."""
    log = _git(
        root,
        "log",
        "--no-follow",
        "--no-show-signature",
        "--format=%x00%H %at",
        "--raw",
        "--no-abbrev",
        f"{base}..{head}",
        "--",
        f":(literal){after}",
    )
    mode_only = False
    for entry in log.split("\0")[1:]:
        # a --raw row holds the old mode, the new mode, the old blob and the new blob
        commit, at, *row = entry.split()
        if row and row[2] == row[3]:
            mode_only = True
        elif row:
            # another picture under this name, as on a merged branch, is not the After
            if row[3] == blob:
                return commit, int(at), False
        else:
            parents = _git(root, "rev-parse", f"{commit}^@").split()
            if all(_picture_blob(root, one, after) != blob for one in parents):
                return commit, int(at), False
    return "", 0, mode_only


def _after_history_problem(
    root: Path, after: str, blob: str, head: str, base: str
) -> str | None:
    """Why the branch history does not show that the After picture was made from the head's screen."""
    from capture_fresh import carry_changes

    again = "render it from the head into a new file, commit it alone after the last code change and link it"
    commit, at, mode_only = _after_write(root, after, blob, base, head)
    if not commit:
        why = ", where only its file mode changed" if mode_only else ""
        return f"the After picture {after} was not written on this branch{why}; {again}"
    # the first parent, which for a merge commit is the branch that took the merge
    if not (start := _git(root, "rev-parse", "--verify", "-q", f"{commit}^")):
        written = f"the commit that wrote the After picture {after} has no parent"
        if _git(root, "rev-parse", "--is-shallow-repository") == "true":
            return f"{written} here, as in a shallow clone; run `git fetch --unshallow`, then check again"
        return f"{written}, so no earlier screen can be compared with it; {again}"
    if at < int(_git(root, "log", "-1", "--no-show-signature", "--format=%ct", start)):
        return f"the After picture {after} is older than the commit before it, so the history was rewritten after the picture was made; {again}"
    changed = carry_changes(root, {"commit": start}, head)
    others = [name for name in changed or [] if name != after]
    unshown = _unshown_pictures(root, others, base, head)
    others = [name for name in others if name not in unshown]
    if changed is None or others:
        named = ", ".join(others[:3])
        return f"the After picture {after} was committed with or before a change of files that can change the screen ({named}); {again}"
    return None


def _tracked_pair_problem(
    root: Path, before: str, after: str, head: str, base: str, *, dirty: bool
) -> str | None:
    """A native project's pair: Git blobs of the Before at the base and the After at the head. A golden that nobody rendered again is equal too, so a commit of this branch must have written the After after the last screen change, and that commit changes no screen file itself. A commit whose author time is before its parent's committer time was moved onto that parent after the picture was made; a rebase or reset that only drops the commits just before the After is not seen."""
    # git names a path without a leading ./
    after = PurePosixPath(after).as_posix()
    blobs: list[str] = []
    missing: list[str] = []
    for side, link, commit in (("Before", before, base), ("After", after, head)):
        if not (blob := _picture_blob(root, commit, link)):
            where = "base" if commit == base else "head"
            missing.append(
                f"the unchanged {side} picture {link} must be a tracked picture that the {where} commit ({commit[:12]}) holds"
            )
        blobs.append(blob)
    if missing:
        return "; also, ".join(missing)
    if blobs[0] != blobs[1]:
        return "the unchanged pair differs; the screen changed, so write a real ux_reference"
    if dirty:
        return "the unchanged pair cannot show uncommitted screen edits; commit them, then render the After picture again"
    return _after_history_problem(root, after, blobs[1], head, base)


def unchanged_problem(
    root: Path,
    reference: str,
    head: str,
    base: str,
    *,
    routes: Sequence[str] = (),
    allow_dirty_after: bool = False,
    edits: "Edits | None" = None,
    evidence: Path | None = None,
    visible: Sequence[str] = (),
) -> str | None:
    """The problems of each pair of the plan's `N/A — unchanged:` line: in a native project, two tracked pictures (see _tracked_pair_problem); else equal captures at every width, the Before at the base and the After at the head (or at an earlier commit that counts, see capture_fresh.capture_current), each from a clean checkout. `root` is the checkout that holds the head; the records are in `evidence` when it is another folder."""
    if UNCHANGED_LINE.match(reference) is None:
        return None
    if not (pairs := unchanged_pairs(reference)):
        return UNREAD_PAIR
    problems = []
    for number, pair in enumerate(pairs, start=1):
        own = routes if len(pairs) == 1 else [pair.route] if pair.route else []
        problem = _pair_problem(
            root,
            pair,
            head,
            base,
            routes=own,
            allow_dirty_after=allow_dirty_after,
            edits=edits,
            source=evidence or root,
            visible=visible,
        )
        if problem and len(pairs) > 1:
            problem = f"pair {number} ({pair.after}): {problem}"
        problems.append(problem)
    return "\n".join(filter(None, problems)) or None


def _pair_problem(
    root: Path,
    pair: Pair,
    head: str,
    base: str,
    *,
    routes: Sequence[str],
    allow_dirty_after: bool,
    edits: "Edits | None",
    source: Path,
    visible: Sequence[str],
) -> str | None:
    from browser import WIDTHS

    stems, wrong = pair_stems(source, pair)
    if not wrong and stems[0] == stems[1]:
        return "the unchanged pair needs separate Before and After captures"
    if wrong and not base and _native_project(root, visible, (head,)):
        return "the unchanged pair cannot be compared: the merge base of this branch is missing here, as in a shallow clone; run `git fetch --unshallow`, then check again"
    if wrong and _native_project(root, visible, (base, head)):
        return _tracked_pair_problem(
            root, pair.before, pair.after, head, base, dirty=allow_dirty_after
        )
    if wrong:
        return (
            f"the unchanged pair must name captures in .hard-eng/browser, not {wrong}"
        )
    by_image = {
        str(record["image"]): (path, record)
        for path, record in browser_record_files(source)
    }
    problems = [
        problem if isinstance(problem, Problem) else Problem(f"{width} px", problem)
        for width in WIDTHS
        if (
            problem := _unchanged_width_problem(
                root,
                by_image,
                stems,
                width,
                head,
                base,
                routes=routes,
                allow_dirty_after=allow_dirty_after,
                edits=edits,
            )
        )
    ]
    return problem_text("the unchanged pair", problems)
