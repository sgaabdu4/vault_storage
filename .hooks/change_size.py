"""Decide whether a branch change is small enough to need no plan."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from dependency_graph import owner_language
from gate_config import DEBT_FILE, SOURCE_FILE, Group, changed_files, parse_config
from plan_parent import (
    UnreadablePlan,
    above_a_changed_plan,
    changed_parents,
    history_jobs,
    judge_plans,
    read_plan,
)
from plan_tests import (
    plan_text_unchanged,
    plan_words,
    verified_test_ref_repair,
)
from plans import (
    SMALL_SIZE,
    _git_output,
    _is_test,
    _parse_sections,
    _validate_complete_shipping,
    acceptance_tests,
    default_branch_point,
    held_text,
    is_documentation,
    is_plan_path,
    lazy_age,
    plan_files,
    plan_sections,
    plan_status,
    release_references,
    validate_plan,
)
from project_files import (
    GIT_LISTING,
    KEPT,
    PROTECTED_DIRECTORIES,
    VERSION_READ_FILES,
    _bump_candidate,
    _is_dependency_file,
    git_folder,
    keep,
    keeping,
)

NO_CHANGE = "no change"
MAX_SMALL_LINES = 20
MAX_SMALL_FILES = 3
# A name with none of these has no line that the size verdict leaves out.
QUIET_MARKS = ("test", ".spec.", "bun.lock")
PROTECTED_NAMES = VERSION_READ_FILES | {
    "go.mod",
    "hard-eng.gates.json",
    "AGENTS.md",
    "AGENTS.override.md",
    "schema.prisma",
    "appwrite.json",
    "appwrite.config.json",
    "deno.json",
    "deno.jsonc",
    "deno.lock",
    ".gitlab-ci.yml",
}


def _is_protected(path: PurePosixPath) -> bool:
    from supabase_setup import is_supabase_config

    return (
        path.name in PROTECTED_NAMES
        or path.name == "environments"
        or is_supabase_config(path)
        or (path.name.startswith("requirements") and path.suffix == ".txt")
        or path.name.startswith("bun.lock")
        or path.suffix == ".sql"
        or bool(PROTECTED_DIRECTORIES.intersection(path.parts[:-1]))
    )


def _file_reason(name: str, added: str, removed: str) -> str | None:
    if added == "-":
        return f"it changes the binary file {name}"
    if _is_protected(path := PurePosixPath(name)):
        read = _is_dependency_file(path) and path.name in VERSION_READ_FILES
        return f"it changes {name}, which {'needs a plan unless only dependency versions change' if read else 'always needs a plan'}"


def _branch_change(root: Path, point: str) -> tuple[list[str], list[str], list[str]]:
    status = _git_output(
        root, "diff", "--name-status", "--no-renames", "-z", point, "--"
    ).split("\0")
    counts = _git_output(
        root, "diff", "--numstat", "--no-renames", "-z", point, "--"
    ).split("\0")
    # The Linux sandbox binds /dev/null over missing protected paths; Git lists them but cannot add them.
    untracked = [
        name
        for name in _git_output(
            root, *GIT_LISTING[1:], "ls-files", "--others", "--exclude-standard", "-z"
        ).split("\0")
        if (root / name).is_file() or (root / name).is_symlink()
    ]
    return status, counts, untracked


def _committed_change(
    root: Path, point: str, revision: str
) -> tuple[list[str], list[str]]:
    parts = _git_output(
        root, "diff", "--raw", "--numstat", "--no-renames", "-z", point, revision, "--"
    ).split("\0")
    status: list[str] = []
    index = 0
    while index + 1 < len(parts) and parts[index].startswith(":"):
        status.extend((parts[index].rsplit(" ", 1)[-1], parts[index + 1]))
        index += 2
    return status, [entry for entry in parts[index:] if entry]


def _resolve_change(
    root: Path,
    point: str,
    revision: str | None,
    diff: tuple[list[str], list[str]] | None,
) -> tuple[list[str], list[str], list[str]]:
    if diff is not None:
        return diff[0], diff[1], []
    if revision is not None:
        return *_committed_change(root, point, revision), []
    return _branch_change(root, point)


def _counted_lines(
    counts: list[str], names: set[str], tests: set[str], locks: set[str]
) -> tuple[int, list[str]] | str:
    """Changed lines, the test files that lose lines, or the first reason a file needs a plan; a line added to one of `tests` and a line of `locks` do not count."""
    total = 0
    losing: list[str] = []
    for entry in filter(None, counts):
        added, removed, name = entry.split("\t", 2)
        if name not in names or name in locks:
            continue
        if reason := _file_reason(name, added, removed):
            return reason
        total += int(removed) + (0 if name in tests else int(added))
        if int(removed) and (name in tests or _is_test(PurePosixPath(name))):
            losing.append(name)
    return total, sorted(losing)


def _not_counted(
    root: Path,
    point: str,
    revision: str | None,
    names: set[str],
    kinds: dict[str, str],
    counts: list[str],
) -> tuple[set[str], set[str]]:
    if not any(mark in name for name in names for mark in QUIET_MARKS):
        return set(), set()
    from small_change import not_counted

    return not_counted(root, point, revision, counts, names, kinds)


def _removed_check(
    root: Path,
    point: str,
    losing: list[str],
    names: set[str],
    revision: str | None,
) -> str | None:
    """The reason a test file among `losing` loses more than the change explains, or None."""
    from small_change import removed_reason

    return removed_reason(root, point, losing, names, revision)


def configured_packages(root: Path, *, revision: str | None = None) -> dict[str, Group]:
    try:
        text = (
            (root / "hard-eng.gates.json").read_text()
            if revision is None
            else _git_output(
                root, "cat-file", "blob", f"{revision}:hard-eng.gates.json"
            )
        )
        config = parse_config(text, require_impact_review=False)
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError):
        return {}
    return {group["path"]: group for group in config["packages"]}


def _revision_source_id(root: Path, ref: str) -> str | None:
    from update import COMMIT_ID

    text = held_text(root, ref, SOURCE_FILE)
    if text is None:
        return None
    try:
        value = json.loads(text).get("revision")
    except (ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and COMMIT_ID.fullmatch(value) else None


def _revision_update_since(
    root: Path, point: str, revision: str
) -> tuple[str, str] | None:
    from update import REPAIR_SUBJECT

    installed = _revision_source_id(root, revision)
    previous = _revision_source_id(root, point)
    if installed is None or previous is None:
        return None
    if installed != previous:
        return installed, previous
    try:
        subjects = _git_output(
            root, "log", "--format=%s", f"{point}..{revision}"
        ).splitlines()
    except (subprocess.CalledProcessError, OSError):
        return None
    return (installed, previous) if REPAIR_SUBJECT in subjects else None


def _revision_update_written(
    root: Path,
    point: str,
    names: set[str],
    found: tuple[str, str],
    revision: str,
) -> set[str]:
    import tempfile

    from update import update_wrote

    with tempfile.TemporaryDirectory(prefix="hard-eng-rev-update-") as temporary:
        tree = Path(temporary) / "rev"
        worktree = ["git", "-c", "core.hooksPath=/dev/null", "worktree"]
        try:
            subprocess.run(
                [*worktree, "add", "--quiet", "--detach", str(tree), revision],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
        except (subprocess.CalledProcessError, OSError):
            return set()
        try:
            return update_wrote(tree, point, names, found)
        finally:
            subprocess.run(
                [*worktree, "remove", "--force", str(tree)],
                cwd=root,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def update_written(
    root: Path,
    point: str,
    names: set[str],
    found: tuple[str, str] | None = None,
    *,
    revision: str | None = None,
) -> set[str]:
    """Paths a verified Hard Eng update in this branch wrote, scaffold and setup edits alike; CI's judge, not a setup plan, proves its debt record."""
    from update import maybe_installed, update_since, update_wrote

    debt = names & {DEBT_FILE}
    names = names - debt
    if not any(maybe_installed(name) for name in names):
        return set()
    if revision is not None:
        found = found or _revision_update_since(root, point, revision)
        if found is None:
            return set()
        written = _revision_update_written(root, point, names, found, revision)
    elif (found := found or update_since(root, point)) is None:
        return set()
    else:
        written = update_wrote(root, point, names, found)
    return written | debt if written else written


def update_only(root: Path, base: str, changed: set[str]) -> bool:
    """Whether a clean tree holds only files a verified Hard Eng update wrote."""
    from source_trees import tell_unproven
    from update import maybe_installed, update_since, update_wrote

    if not any(map(maybe_installed, changed)):
        return False
    if (found := update_since(root, base)) is None:
        return False
    if _git_output(root, "status", "--porcelain"):
        return False
    try:
        names = changed - {DEBT_FILE}
        return update_wrote(root, base, names, found, whole=True) == names
    except (ValueError, TypeError) as error:
        tell_unproven(error)
        return False


def update_needs_no_plan(
    root: Path, base: str | None, changed: set[str], explicit_stage: bool
) -> bool:
    """Say so and return True when only files that a verified Hard Eng update wrote changed and no stage was asked for."""
    if (
        base is None
        or explicit_stage
        or not changed
        or not update_only(root, base, changed)
    ):
        return False
    print("Plan: only files the verified Hard Eng update wrote; no plan needed.")
    return True


def _bump_note(name: str) -> bool:
    """Root Markdown that the size rule counts as documentation, such as a README; a plan or a rule file keeps its own check."""
    path = Path(name)
    return (
        path.parent == Path(".")
        and is_documentation(path)
        and not is_plan_path(path)
        and path.name not in PROTECTED_NAMES
    )


def bump_with_notes(
    root: Path, base: str, changed: set[str], *, planned: bool = False
) -> bool:
    """The change moves only dependency versions or pins, beside root notes and the debt file: judged by path first, stopping at the first other path, then by content. `planned` also takes the plans of the change, for the debt rule."""
    bumped, plans = set(), set()
    for name in changed:
        if _bump_candidate(name):
            bumped.add(name)
        elif planned and is_plan_path(Path(name)):
            plans.add(name)
        elif name != DEBT_FILE and not _bump_note(name):
            return False
    if not bumped:
        return False
    from dependency_versions import update_versions_only, versions_only

    if planned:
        return update_versions_only(root, base, bumped, plans, changed)
    return versions_only(root, base, bumped)


def dependency_bump_needs_no_plan(
    root: Path, base: str | None, changed: set[str]
) -> bool:
    """A change of only dependency versions or pins, alone or beside root documentation, needs no plan, whoever made it and at any stage; every CI gate still runs on it."""
    if base is None or not bump_with_notes(root, base, changed):
        return False
    print("Plan: only dependency versions or pins changed; no plan needed.")
    return True


def _renames_left_out(
    root: Path,
    point: str,
    revision: str | None,
    names: set[str],
    added: list[str],
    counts: list[str],
) -> tuple[set[str], list[str], int] | None:
    if not added:
        return names, counts, 0
    from small_change import without_renames

    return without_renames(root, point, revision, names, added, counts)


def _verdict(
    root: Path,
    point: str,
    status: list[str],
    counts: list[str],
    untracked: list[str],
    names: set[str],
    packages: dict[str, Group],
    *,
    revision: str | None = None,
) -> tuple[bool, str]:
    def documentation(name: str) -> bool:
        return is_documentation(Path(name), owner_language(packages, name))

    if all(documentation(name) for name in names):
        return True, "documentation only"

    names = {
        name
        for name in names
        if name != DEBT_FILE
        and (not documentation(name) or _is_protected(PurePosixPath(name)))
    }
    kinds = {
        name: kind[:1]
        for kind, name in zip(status[0::2], status[1::2], strict=False)
        if kind[:1] in {"A", "D", "T"} and name in names
    }
    kinds.update(dict.fromkeys(names.intersection(untracked), "A"))
    if SOURCE_FILE in kinds:
        return False, "this branch installs Hard Eng"
    tests, locks = _not_counted(root, point, revision, names, kinds, counts)
    added = sorted(set(kinds) - tests)
    found = _renames_left_out(root, point, revision, names, added, counts)
    if found is None:
        return False, f"it adds, deletes or renames the file {added[0]}"
    names, counts, renames = found
    counted = _counted_lines(counts, names, tests, locks)
    if isinstance(counted, str):
        whole = {*status[1::2], *untracked}
        if (
            revision is None
            and counted.endswith("versions change")
            and bump_with_notes(root, point, whole, planned=True)
        ):
            from dependency_versions import planned_update_note

            counted += planned_update_note(set(filter(_bump_candidate, whole)))
        return False, counted
    total, losing = counted
    if len(names) > MAX_SMALL_FILES:
        return False, f"it changes {len(names)} files, more than {MAX_SMALL_FILES}"
    if total > MAX_SMALL_LINES:
        return False, f"it changes {total} lines, more than {MAX_SMALL_LINES}"
    if losing and (reason := _removed_check(root, point, losing, names, revision)):
        return False, reason
    plural = "file" if len(names) == 1 else "files"
    moved, other = (f"{renames} renamed, ", "other ") if renames else ("", "")
    return True, f"{moved}{len(names)} {other}{plural}, {total} changed lines"


def merge_point(root: Path) -> str | None:
    """While a merge is in progress: the merge base of the release reference with both merge parents."""
    try:
        merging = (git_folder(root) / "MERGE_HEAD").is_file()
    except (OSError, IndexError):
        return None
    for reference in release_references(root) if merging else ():
        try:
            return _git_output(
                root, "merge-base", reference, "HEAD", "MERGE_HEAD"
            ).strip()
        except (subprocess.CalledProcessError, OSError):
            continue
    return None


def _big_subset(
    root: Path,
    point: str,
    status: list[str],
    counts: list[str],
    untracked: list[str],
    subset: set[str],
    packages: dict[str, Group],
    revision: str,
) -> tuple[bool, str] | None:
    if not subset:
        return None
    verdict = _verdict(
        root, point, status, counts, untracked, subset, packages, revision=revision
    )
    return None if verdict[0] else verdict


def _big_without_update(
    root: Path,
    point: str,
    status: list[str],
    counts: list[str],
    untracked: list[str],
    names: set[str],
    packages: dict[str, Group],
    revision: str,
) -> tuple[bool, str] | None:
    from local_edits import (
        is_ambiguous_setup_yaml,
        matched_setup_yaml,
        maybe_setup_written,
    )

    kinds = dict(zip(status[1::2], status[0::2], strict=False))
    has_dart = any(g.get("language") == "dart" for g in packages.values()) or any(
        PurePosixPath(name).name == "pubspec.yaml" for name in names
    )
    definite = {
        name
        for name in names
        if not maybe_setup_written(name, kinds.get(name, ""), has_dart=has_dart)
    }
    if big := _big_subset(
        root, point, status, counts, untracked, definite, packages, revision
    ):
        return big
    ambiguous = sorted(
        name
        for name in names - definite
        if is_ambiguous_setup_yaml(name, kinds.get(name, ""), has_dart=has_dart)
    )
    extra = set(ambiguous) - matched_setup_yaml(root, point, revision, ambiguous)
    return (
        _big_subset(
            root, point, status, counts, untracked, definite | extra, packages, revision
        )
        if extra
        else None
    )


def size_verdict(
    root: Path,
    *,
    revision: str | None = None,
    point: str | None = None,
    packages: dict[str, Group] | None = None,
    diff: tuple[list[str], list[str]] | None = None,
    tree: str | None = None,
) -> tuple[bool, str]:
    """Whether the change from the branch point or the join's automatic merge tree is small."""
    base_point = tree or point or (merge_point(root) if revision is None else None)
    base_point = base_point or default_branch_point(root)
    if base_point is None:
        return False, "the branch point with the default branch cannot be found"
    try:
        status, counts, untracked = _resolve_change(root, base_point, revision, diff)
    except (subprocess.CalledProcessError, OSError):
        return False, "the change cannot be measured"
    names = {name for name in status[1::2] + untracked if name}
    if not names:
        return True, NO_CHANGE
    resolved_packages = (
        configured_packages(root, revision=revision) if packages is None else packages
    )
    if tree is None:
        if revision is not None and (
            big := _big_without_update(
                root,
                base_point,
                status,
                counts,
                untracked,
                names,
                resolved_packages,
                revision,
            )
        ):
            return big
        names -= update_written(root, base_point, names, revision=revision)
    if not names:
        return True, "only files the verified Hard Eng update wrote"
    if revision is None and (drifted := drifted_submodules(root, base_point, names)):
        names -= drifted
        if not names:
            paths = " ".join(sorted(drifted))
            return True, (
                "only a submodule checkout differs from the commit that HEAD records, "
                f"and nothing inside it changed; run `git submodule update --init -- {paths}`"
            )
    return _verdict(
        root,
        base_point,
        status,
        counts,
        untracked,
        names,
        resolved_packages,
        revision=revision,
    )


def drifted_submodules(root: Path, point: str, names: set[str]) -> set[str]:
    """The submodule paths among `names` whose checkout is at another commit than HEAD records, with no change inside the checkout and none made by this branch."""
    try:
        declared = (root / ".gitmodules").read_text()
    except OSError:
        return set()
    candidates = {name for name in names if f"path = {name}\n" in declared + "\n"}
    if not candidates:
        return set()
    try:
        listing = _git_output(root, "submodule", "status", "--", *sorted(candidates))
        moved = {
            line[1:].split(" ", 2)[1]
            for line in listing.splitlines()
            if line.startswith("+")
        }
        return {
            name
            for name in candidates & moved
            if not _git_output(root, "-C", name, "status", "--porcelain")
            and not _git_output(root, "diff", "--name-only", point, "HEAD", "--", name)
        }
    except (subprocess.CalledProcessError, OSError):
        return set()


def judged_point(root: Path) -> str | None:
    """The branch point that a check with no base judges from, once Hard Eng is on it; a first install keeps its own check."""
    return keep("references", ("judged_point", str(root)), lambda: _judged_point(root))


def _judged_point(root: Path) -> str | None:
    point = default_branch_point(root)
    if point is None:
        return None
    try:
        _git_output(root, "cat-file", "-e", f"{point}:.hooks/hard-eng.py")
    except (subprocess.CalledProcessError, OSError):
        return None
    return point


def _revision(root: Path, reference: str) -> str | None:
    return keep(
        "references", ("revision", str(root), reference), lambda: _tip(root, reference)
    )


def _tip(root: Path, reference: str) -> str | None:
    try:
        return _git_output(
            root, "rev-parse", "--verify", "-q", f"{reference}^{{commit}}"
        )
    except (subprocess.CalledProcessError, OSError):
        return None


def released_plans(root: Path, base: str | None) -> set[str]:
    """Plans changed since the release base, so a feature check sees what the release checks."""
    references = release_references(root)
    revisions = {name: _revision(root, name) for name in references}
    tips = set(revisions.values())
    remote = {tip for name, tip in revisions.items() if name.startswith("origin/")}
    if base is None and remote - {None}:
        # A caller's base names what is released; without one, origin does.
        tips = remote
    point = default_branch_point(root)
    if point is None:
        # No branch point: a base that resolves to another commit scopes the diff, else each plan is the branch's own, as in held_by_base.
        if base and _revision(root, base) not in {None, _revision(root, "HEAD")}:
            return set()
        return {str(path.relative_to(root)) for path in plan_files(root)}
    if _revision(root, base or "HEAD") in tips:
        return set()
    return {
        name for name in changed_files(root, point) or () if is_plan_path(Path(name))
    }


def held_by_base(root: Path, path: Path) -> bool:
    """A remote base holds the plan and the branch did not change it; with no remote base each plan is the branch's own."""
    with keeping("references"):
        remote = any(
            _revision(root, name)
            for name in release_references(root)
            if name.startswith("origin/")
        )
        return remote and str(path.relative_to(root)) not in released_plans(root, None)


def moved_plans(root: Path, base: str | None, changed: set[str]) -> set[str]:
    """Changed plan paths that only moved a plan the base holds."""
    gone = [
        name
        for name in changed
        if is_plan_path(Path(name)) and not (root / name).exists()
    ]
    if not gone:
        return set()
    references = [
        reference for reference in (base, default_branch_point(root)) if reference
    ]
    held: dict[str, str] = {}
    for name in gone:
        for reference in references:
            try:
                held[_git_output(root, "show", f"{reference}:{name}")] = name
                break
            except (subprocess.CalledProcessError, OSError):
                continue
    moved = {
        name
        for name in changed
        if held
        and is_plan_path(Path(name))
        and (root / name).is_file()
        and read_plan(root / name) in held
    }
    return moved


def fails_todays_rules(root: Path, path: Path) -> bool:
    if plan_status(read_plan(path)) != "Complete":
        return False
    age = lazy_age(path)
    try:
        validate_plan(path, age=age)
        _validate_complete_shipping(root, path, age)
    except ValueError:
        return True
    return False


def held_words(root: Path, reference: str, name: str) -> list[str] | None:
    text = held_text(root, reference, name)
    return None if text is None else plan_words(text)


def reformatted_plans(root: Path, base: str | None, changed: set[str]) -> set[str]:
    """Changed Complete plans that fail today's rules but keep every word (or only repair acceptance test refs) from base and branch point."""
    failing = [
        name
        for name in changed
        if is_plan_path(Path(name))
        and (root / name).is_file()
        and fails_todays_rules(root, root / name)
    ]
    if not failing or default_branch_point(root) is None:
        return set()
    references = {
        reference
        for reference in (base or "HEAD", default_branch_point(root))
        if reference
    }
    return {
        name
        for name in failing
        if all(
            held_words(root, reference, name) == plan_words(read_plan(root / name))
            for reference in references
        )
        or verified_test_ref_repair(root, references, name, changed)
    }


def unedited_plans(root: Path, base: str | None, changed: set[str]) -> set[str]:
    """Changed plan paths whose words equal those that the base and the branch point hold, or that only repoint test names: a formatter or a rename wrote them, not a person."""
    names = [
        name for name in changed if is_plan_path(Path(name)) and (root / name).is_file()
    ]
    references = {
        reference
        for reference in (base or "HEAD", default_branch_point(root))
        if reference
    }
    return {
        name
        for name in names
        if all(
            plan_text_unchanged(
                held_text(root, reference, name), read_plan(root / name)
            )
            for reference in references
        )
    }


def plan_not_needed(root: Path) -> bool:
    small, reason = size_verdict(root)
    if reason == NO_CHANGE:
        return True
    if small:
        print(f"{SMALL_SIZE}{reason}); no plan needed.")
    else:
        print(f"Size: big, because {reason}; a plan is needed.")
    return small


def judged_plans(
    root: Path, base: str | None, changed: set[str]
) -> tuple[set[str], list[Path], list[Path]]:
    """The changed files with released plans added and moved plans out, every plan file, and the plans that judge the change."""
    changed = changed | released_plans(root, base)
    changed -= moved_plans(root, base, changed)
    skipped: set[str] = keep("references", ("reformatted", str(root)), set)
    changed -= skipped
    with keeping("listings"):
        parents = changed_parents(root, changed) | {
            name for name in above_a_changed_plan(changed) if (root / name).is_file()
        }
        if parents:
            from plan_progress import required_ticks_only

            changed -= required_ticks_only(root, base, parents)
        paths = plan_files(root)
    applicable = [path for path in paths if str(path.relative_to(root)) in changed]
    return (
        changed,
        paths,
        applicable
        or [
            path
            for path in paths
            if changed and plan_status(read_plan(path)) not in {None, "Complete"}
        ],
    )


def judged_stage(
    root: Path, base: str | None, stage: str | None, *, quick: bool = True
) -> str:
    """The stage that validate_plans reaches; a full check also runs the branch history and hotfix checks beside it, then parent progress, which the hooks that run often skip; a pass is kept per state, so a repeat at that state reads no history. A failing run is judged again without its reformatted old plans."""
    if quick:
        with keeping("references"):
            return _validated(root, base, stage)
    from branch_cache import kept, passed, remember, scoped, state_key

    with keeping("references", "listings"):
        point = base or judged_point(root)
        key = None
        if point is not None:
            changed_files(root, point)
            key = state_key(root, point, plan_files(root))
        jobs: list[Callable[[], object]] = [lambda: _validated(root, base, stage)]
        if not (passed(key) or passed(scoped(root, key))):
            jobs += history_jobs(root, point)
        reached = judge_plans(jobs, root, point)
        if len(jobs) > 1:
            remember(kept(root, key))
        return reached


def deferred_stage(
    root: Path, base: str | None, stage: str | None, quick: bool, verify: bool
) -> tuple[str | None, list[str]]:
    """#1028: the stage that the plans reach; a plan refusal waits until the gates have run, so their faults show in the same run, and the run still fails. A full check reads the spec run records, and one asked for Complete the real-service run records."""
    if not verify:
        return stage, []
    from plans import ScopeError, note_targets

    note_targets(root, base, stage, quick)
    records: list[str] = []
    if not quick:
        point = base or default_branch_point(root)
        changed = (changed_files(root, point) if point else None) or set()
        if any(not name.endswith(".md") for name in changed):
            from unrun_tests import spec_run_problems

            records = spec_run_problems(root, changed)
        if stage == "Complete":
            from real_service import record_problems

            records += record_problems(root, base)
    from gate_schedule import STATIC_RUN

    if stage != "Complete" and (not quick or STATIC_RUN.is_set()):
        from ahead_notes import say_ahead

        point = base or default_branch_point(root) or "HEAD"
        say_ahead(root, base, changed_files(root, point) or set())
    try:
        return judged_stage(root, base, stage, quick=quick), records
    except ScopeError:
        raise
    except ValueError as error:
        from plan_parent import fault_entries

        return stage, [*fault_entries(error), *records]


def _validated(root: Path, base: str | None, stage: str | None) -> str:
    from plans import validate_plans

    try:
        return validate_plans(root, base, stage)
    except ValueError:
        point = base or judged_point(root)
        changed = changed_files(root, point or "HEAD") or set()
        changed |= released_plans(root, base)
        found = reformatted_plans(root, point, changed)
        if not found:
            raise
        KEPT["references"][("reformatted", str(root))] = found
        return validate_plans(root, base, stage)


def plan_references(
    root: Path, base: str | None, late: bool = False
) -> set[tuple[str, str]]:
    """The test file and name of each test that the active plans depend on."""
    _, _, applicable = judged_plans(
        root, base, changed_files(root, base or "HEAD") or set()
    )
    from requirement_registry import requirement_tests

    found = set[tuple[str, str]]()
    for path in applicable:
        try:
            content = read_plan(path)
        except UnreadablePlan:
            if late:  # The deferred plan faults already name it.
                continue
            raise
        if plan_status(content) in {"Ready", "Complete"}:
            if late:
                sections, _ = _parse_sections(content, allow_placeholders=True)
                sections.setdefault("Acceptance + steps", "")
            else:
                sections = plan_sections(content, allow_placeholders=True)
            references, requirements = acceptance_tests(sections, late=late)
            found.update(references)
            if requirements:
                tests = requirement_tests(root)
                for requirement in requirements:
                    found.update(
                        (test, name) for test, _, name in tests.get(requirement, [])
                    )
    return found


def plan_skips(
    root: Path, base: str | None, groups: list[Group], since: float, late: bool = False
) -> list[str]:
    from reports import skipped_tests

    references = plan_references(root, base, late)
    reported = skipped_tests(root, groups, since)
    found = {name for _, name in references} & reported
    if reported and references:
        from skipped_names import skipped_by_form

        found |= skipped_by_form(root, groups, since, references)
    skipped = sorted(found)
    if skipped:
        print("FAIL plan acceptance tests were skipped: " + ", ".join(skipped))
    return skipped


MAX_PR_COMMITS = 100
WARN_PR_COMMITS = 80
JOIN_COMMITS = (
    "Or run `python3 .hooks/hard-eng.py fold`, which joins commits and keeps the tree; "
    "push with `--force-with-lease` and never pull the old "
    "commits back in."
)


def commits_problem(count: int) -> str | None:
    """The refusal when a PR holds more commits than HE-PR-COMMITS allows."""
    if count <= MAX_PR_COMMITS:
        return None
    return (
        f"PR has {count} commits; HE-PR-COMMITS allows at most {MAX_PR_COMMITS}. "
        "Move the oldest finished commits to a PR of their own, merge it, then rebase "
        f"the rest. {JOIN_COMMITS}"
    )


def branch_commits(root: Path, base: str | None = None) -> int | None:
    """The commits of the branch over its base, as a PR counts them; a clone with no local base refs counts from the base that the caller resolved."""
    if (point := default_branch_point(root) or base) is None:
        return None
    from ship_record import branch_history

    lines = branch_history(root, point)
    return None if lines is None else len(lines)


def count_note(count: int | None) -> str:
    if count is None or count < WARN_PR_COMMITS:
        return ""
    way = (
        "Move the oldest finished commits to a PR of their own and merge it first. "
        + JOIN_COMMITS
        if count > MAX_PR_COMMITS
        else "Ship this work soon, or run `python3 .hooks/hard-eng.py fold`, then continue on a new branch."
    )
    return (
        f"Hard Eng warning: this branch has {count} commits; ship refuses a PR "
        f"with more than {MAX_PR_COMMITS} (HE-PR-COMMITS). {way}"
    )
