"""Fast local Complete-stage UI proof checks: pure file-record checks before ship, skipped in CI and --quick."""

import json
import os
import re
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, nullcontext
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Concatenate, cast

from gate_config import ALL_ZERO_OBJECT_ID, JsonValue
from plans import _is_test as is_test_path
from project_files import git_stdout as _git_stdout

if TYPE_CHECKING:
    from capture_fresh import Edits

PLAN_ROUTE_TOKEN = re.compile(
    r"(?:^|[\s`(])(/(?:[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*/?))(?=$|[\s`),.;:?#])"
    r"|^(/)(?=$|[\s`),.;:?#])"
    r"|`(/)(?=`)"
    r"|\b(?:route|page|path|url)\s+(/)(?=$|[\s`),.;:?#])",
    re.IGNORECASE,
)
from ui_proof import (
    UNCHANGED_LINE,
    Change,
    Described,
    NewFindings,
    Problem,
    Problems,
    _stem,
    browser_record_files,
    capture_set_problem,
    file_names,
    look_base_problem,
    matches,
    measured_digest_problem,
    merge_base,
    off_surface_problem,
    problem_text,
    set_problems,
    ui_evidence,
    visible_files,
)


def in_ci() -> bool:
    return bool(os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"))


def _shipping_ui(root: Path) -> tuple[list[str], str] | None:
    try:
        data = json.loads((root / "hard-eng.gates.json").read_text())
        shipping = data.get("shipping")
        if not isinstance(shipping, dict):
            return None
        patterns = shipping.get("ui_paths")
        base = shipping.get("base")
        if (
            isinstance(patterns, list)
            and patterns
            and all(isinstance(item, str) for item in patterns)
            and isinstance(base, str)
            and base
        ):
            return list(patterns), base
    except (OSError, ValueError, TypeError):
        return None
    return None


def evidence_root(root: Path) -> Path:
    """The checkout holding local browser and look records; inside a pre-push snapshot, that is its owner."""
    from tool_setup import TOOL_OWNER

    snapshot, _, owner = os.environ.get(TOOL_OWNER, "").partition(os.pathsep)
    if snapshot and owner and Path(snapshot).resolve() == root.resolve():
        candidate = Path(owner)
        if candidate.is_dir():
            return candidate
    return root


def _parse_patches(raw: str) -> dict[str, str | None]:
    from comments import header_path

    patches: dict[str, str | None] = {}
    current = ""
    lines: list[str] = []
    binary_file = False
    for line in raw.splitlines():
        if line.startswith("diff --git "):
            if current:
                patches[current] = None if binary_file else "\n".join(lines)
            current = ""
            lines = []
            binary_file = False
        elif (
            line.startswith("+++ ") or (line.startswith("--- ") and not current)
        ) and line[4:] != "/dev/null":
            current = header_path(line[4:])
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            binary_file = True
        elif current:
            lines.append(line)
    if current:
        patches[current] = None if binary_file else "\n".join(lines)
    return patches


def _local_changes(root: Path, point: str, names: list[str]) -> list[Change]:
    from comments import DIFF

    raw = (
        _git_stdout(
            root,
            *DIFF[1:],
            "--no-renames",
            point,
            "--",
            *(f":(literal){name}" for name in names),
        )
        or ""
    )
    patches = _parse_patches(raw)
    changes: list[Change] = []
    for name in names:
        local = root / name
        text: str | None = None
        if local.is_file() and not local.is_symlink():
            data = local.read_bytes()
            if b"\0" not in data[:8000]:
                text = data.decode(errors="replace")
        if name in patches:
            patch = patches[name]
        else:
            patch = (
                "\n".join(f"+{line}" for line in text.splitlines())
                if text is not None
                else None
            )
        changes.append(Change(name, patch, text))
    return changes


def _path_mtime_ns(root: Path, name: str) -> int:
    target = root / name
    if target.exists():
        return target.stat().st_mtime_ns
    for parent in target.parents:
        if parent.exists():
            return parent.stat().st_mtime_ns
        if parent == root:
            break
    return 0


def _git_index_mtime_ns(root: Path) -> int:
    index = (_git_stdout(root, "rev-parse", "--git-path", "index") or "").strip()
    if not index:
        return 0
    path = root / index
    return path.stat().st_mtime_ns if path.is_file() else 0


def _dirty_ui_paths(root: Path, patterns: list[str], visible: list[str]) -> list[str]:
    raw = _git_stdout(
        root, "-c", "core.quotepath=off", "status", "--porcelain", "-uall", "-z"
    )
    if not raw:
        return []
    from capture_fresh import status_entries

    candidates = [
        item
        for _, item in status_entries(raw)
        if matches(item, patterns) and not is_test_path(PurePosixPath(item))
    ]
    visible_set = set(visible)
    extra = [item for item in candidates if item not in visible_set]
    extra_visible = (
        set(visible_files(_local_changes(root, "HEAD", extra), root))
        if extra
        else set()
    )
    return [item for item in candidates if item in visible_set or item in extra_visible]


def _dirty_ui_edits(
    root: Path, patterns: list[str], visible: list[str]
) -> "Edits | None":
    """The visible UI files with uncommitted changes and the newest change time of the visible ones; None when there is no such change."""
    dirty_ui = _dirty_ui_paths(root, patterns, visible)
    if not dirty_ui:
        return None
    from capture_fresh import Edits

    existing_visible = [name for name in visible if (root / name).exists()]
    mtimes = [_path_mtime_ns(root, name) for name in {*dirty_ui, *existing_visible}]
    if any(not (root / name).exists() for name in dirty_ui):
        mtimes.append(_git_index_mtime_ns(root))
    return Edits(tuple(dirty_ui), max(mtimes, default=0))


def _local_browser_proof(
    root: Path,
    evidence: Path,
    head: str,
    routes: list[str],
    edits: "Edits | None",
    name: str,
    new_findings: NewFindings,
) -> tuple[dict[str, set[str]], str | None]:
    from ui_drift import current_records

    items = browser_record_files(evidence)
    by_image = {str(rec["image"]): (path, rec) for path, rec in items}
    current = current_records(root, head, evidence, allow_dirty=True)
    stems = list(dict.fromkeys(_stem(rec) for rec in current))
    if not stems:
        return (
            {},
            (
                f"no measured capture at {head[:12]} in .hard-eng/browser; run "
                f"`python3 .hooks/hard-eng.py browser capture <url> --session <name> --name {name}` "
                "(or `browser measure`), never a scratch screenshot script"
            ),
        )

    judge = partial(
        capture_set_problem,
        root,
        by_image,
        head=head,
        routes=routes,
        allow_dirty=edits is not None,
        edits=edits,
        new_findings=new_findings,
    )
    clean: dict[str, set[str]] = {}
    for stem in stems:
        first, hashes = judge(stem, collect=False)
        if not first:
            clean[stem] = hashes
    if clean:
        return clean, None
    problems: Problems = []
    foreign: list[str] = []
    for stem in stems:
        lines, _ = judge(stem, own_only=bool(routes))
        if lines:
            problems += set_problems(stem, lines)
        else:
            foreign.append(stem)
    if not problems:
        for stem in foreign:
            line = off_surface_problem(by_image, stem, routes)
            if line is None:
                lines, _ = judge(stem)
            else:
                lines = [line]
            problems += set_problems(stem, lines)
    return {}, problem_text("the capture sets of this route group", problems)


def _opened_sets_problem(
    root: Path,
    evidence: Path,
    head: str,
    routes: list[str],
    edits: "Edits | None",
    opened: set[str],
    new_findings: NewFindings,
) -> str | None:
    return measured_digest_problem(
        root,
        head,
        sorted(opened),
        routes,
        allow_dirty=edits is not None,
        edits=edits,
        evidence=evidence,
        new_findings=new_findings,
    )


def _single_local_look_problem(
    record: dict[str, object],
    path: Path,
    head: str,
    design: tuple[str, bool],
    wanted: list[str],
    route_hashes: list[set[str]],
    native: bool,
    min_mtime_ns: int,
    hashed: set[str],
) -> tuple[str | None, set[str]]:
    if problem := look_base_problem(record, head, design, wanted):
        return problem, set()
    images = cast(list[dict[str, object]], record.get("images", []))
    opened = {str(item["sha256"]) for item in images if item.get("read") is True}
    if not opened:
        return (
            "Look review: the record opened no After image; run `look` on the After images",
            set(),
        )
    if min_mtime_ns and path.stat().st_mtime_ns < min_mtime_ns and not opened <= hashed:
        return (
            "Look review: the record predates the latest UI edit; run `look` again",
            set(),
        )
    if not native and not any(opened & hashes for hashes in route_hashes):
        return (
            "Look review: the record does not cover any clean measured capture at this head; run `look` on the After images",
            opened,
        )
    return None, opened


UNCOVERED = "Look review: clean look records do not cover every changed route's capture; run `look` on each route's After images"
type Refused = tuple[Path, dict[str, object], str]


def _read_images(record: dict[str, object]) -> dict[str, str]:
    """The digest and the name of each image that a look record opened."""
    images = cast(list[dict[str, object]], record.get("images", []))
    return {
        str(item["sha256"]): str(item.get("name") or item["sha256"])
        for item in images
        if item.get("read") is True
    }


def _counting_records(
    files: Sequence[tuple[Path, dict[str, object]]], refused: Sequence[Refused]
) -> list[tuple[set[str], Problem]]:
    """The images and the problem of each refused look record that counts: no newer record opened all the images that it opened."""
    read = [
        (path.stat().st_mtime_ns, _read_images(record).keys()) for path, record in files
    ]
    counted: list[tuple[set[str], Problem]] = []
    for path, record, problem in refused:
        taken, images = path.stat().st_mtime_ns, _read_images(record)
        if not any(at > taken and images.keys() <= other for at, other in read):
            names = list(images.values())
            more = f" and {len(names) - 2} more" if len(names) > 2 else ""
            label = ", ".join(names[:2]) + more
            counted.append((set(images), Problem(label, problem)))
    return counted


def _unclean_look_problem(
    counted: list[tuple[set[str], Problem]], route_hashes: list[set[str]]
) -> str | None:
    """The look problem when no record is clean: the records that opened a clean capture of a route group and the routes that none of them covers, else every record that counts."""
    covering = [
        item for item in counted if any(item[0] & hashes for hashes in route_hashes)
    ]
    problems = [problem for _, problem in covering or counted]
    if covering and not all(
        any(images & hashes for images, _ in covering) for hashes in route_hashes
    ):
        problems.append(Problem("", UNCOVERED))
    return problem_text("the look records", problems)


def _look_records_problem(
    clean: list[tuple[int, set[str]]],
    stray: list[tuple[int, set[str]]],
    route_hashes: list[set[str]],
    counting: Callable[[], list[tuple[set[str], Problem]]],
    opened_problem: Callable[[set[str]], str | None],
) -> str | None:
    """Each route is judged by the newest clean look record that covers it, so a later `look` on the clean captures replaces an earlier one that held strays. A refused record of this head counts only when it is newer than those, or when it covers a route that no clean record covers."""
    chosen: list[tuple[int, set[str]]] = []
    bare: list[set[str]] = []
    for hashes in route_hashes:
        covering = [item for item in clean if item[1] & hashes]
        if covering:
            chosen.append(max(covering, key=lambda item: item[0]))
        else:
            bare.append(hashes)
    texts: list[str | None] = []
    if bare:
        failed = [
            problem
            for images, problem in counting()
            if any(images & hashes for hashes in bare)
        ]
        problems = [Problem("", UNCOVERED), *failed]
        texts.append(problem_text("the look records", problems))
    if chosen:
        cutoff = max(item[0] for item in chosen)
        chosen += [item for item in stray if item[0] > cutoff]
        texts.append(opened_problem(set[str]().union(*(item[1] for item in chosen))))
    return "\n".join(filter(None, texts)) or None


def _local_look_problem(
    root: Path,
    evidence: Path,
    head: str,
    route_hashes: list[set[str]],
    native: bool,
    min_mtime_ns: int,
    opened_problem: Callable[[set[str]], str | None],
) -> str | None:
    import look
    from look_records import record_files
    from plans import usability_rules

    files = record_files(root, head, evidence)
    if not files:
        return f"Look review: no record for {head[:12]}; run `python3 .hooks/hard-eng.py look <After images>`"
    design = look.design_state(root)
    wanted = [name for name, _ in usability_rules()]
    # The capture check judges these images by their bytes, so their look needs no file time.
    hashed = {
        str(record["sha256"])
        for _, record in (
            browser_record_files(evidence) if min_mtime_ns and not native else []
        )
        if "dirty_files" in record
    }
    clean: list[tuple[int, set[str]]] = []
    stray: list[tuple[int, set[str]]] = []
    refused: list[Refused] = []
    for path, record in files:
        problem, opened = _single_local_look_problem(
            record,
            path,
            head,
            design,
            wanted,
            route_hashes,
            native,
            min_mtime_ns,
            hashed,
        )
        if problem is not None:
            refused.append((path, record, problem))
            if path.stem.rpartition("-")[0] == head and opened:
                stray.append((path.stat().st_mtime_ns, opened))
            continue
        if native:
            return None
        clean.append((path.stat().st_mtime_ns, opened))
    if clean:
        return _look_records_problem(
            clean,
            stray,
            route_hashes,
            partial(_counting_records, files, refused),
            opened_problem,
        )
    return _unclean_look_problem(_counting_records(files, refused), route_hashes)


def _active_plan_texts(
    root: Path,
    base: str | None,
    changed: set[str],
    stages: frozenset[str] = frozenset(),
) -> dict[str, str]:
    """The text of each plan of the change that is no parent and has one of these stages; with none named, each one that the Complete check judges."""
    from change_size import judged_plans, unedited_plans
    from plan_parent import named_parents
    from plan_runs import open_run
    from plans import plan_status

    _, _, applicable = judged_plans(root, base, changed)
    names = {str(path.relative_to(root)) for path in applicable if path.is_file()}
    texts = {
        name: (root / name).read_text()
        for name in sorted(names - unedited_plans(root, base, names))
    }
    parents = named_parents(texts)
    return {
        name: text
        for name, text in texts.items()
        if name not in parents
        and (
            plan_status(text) in (stages or {"Complete"})
            or (not stages and open_run(text))
        )
    }


def _unchanged_routes(plan_text: str, reference: str) -> tuple[list[str], str | None]:
    from ui_plan_owner import surface_routes_or_problem

    routes, problem = surface_routes_or_problem(plan_text)
    if routes or problem:
        return routes, problem
    from ui_unchanged import unchanged_pairs

    if len(pairs := unchanged_pairs(reference)) > 1:
        named = [pair.route for pair in pairs]
        return list(dict.fromkeys(named)) if all(named) else [], None
    route = named_route(reference.rpartition(" — ")[2].strip())
    return [route] if route else [], None


def named_route(text: str) -> str:
    """The first route in the text of an unchanged pair, or empty."""
    match = PLAN_ROUTE_TOKEN.search(text)
    return (match[1] or match[2] or match[3] or match[4]) if match else ""


type VisibleContext = tuple[str, str, list[str], set[str], list[str], list[str]]
FORMATTED: dict[tuple[str, bool, str, tuple[str, ...]], frozenset[str]] = {}


def diff_point(root: Path, base: str | None) -> str:
    if base and not ALL_ZERO_OBJECT_ID.fullmatch(base):
        return base
    from plans import default_branch_point

    return default_branch_point(root) or "HEAD"


def local_visible_context(
    root: Path, base: str | None, changed_names: set[str] | None = None
) -> VisibleContext | None:
    """Outside CI, the head, the base branch, the screen patterns, the changed files, the visible screen files and the candidates of a branch that changes screens; None when it changes none."""
    if in_ci():
        return None
    policy = _shipping_ui(root)
    if policy is None:
        return None
    patterns, base_branch = policy
    point = None
    if changed_names is not None:
        changed = changed_names
    else:
        from gate_config import changed_files

        point = diff_point(root, base)
        changed = changed_files(root, point) or set()
    candidates = sorted(
        name
        for name in changed
        if matches(name, patterns) and not is_test_path(PurePosixPath(name))
    )
    if not candidates:
        return None
    head = (_git_stdout(root, "rev-parse", "--verify", "--quiet", "HEAD") or "").strip()
    if not head:
        return None
    point = point or diff_point(root, base)
    from gate_config import generated_sources

    visible = visible_files(_local_changes(root, point, candidates), root)
    visible = [name for name in visible if name not in generated_sources(root, visible)]
    return (
        (head, base_branch, patterns, changed, visible, candidates) if visible else None
    )


def _unchanged_plans_problem(
    root: Path,
    evidence: Path,
    items: list[tuple[str, str, list[str]]],
    head: str,
    base_branch: str,
    edits: "Edits | None",
    visible: Sequence[str] = (),
) -> Problems:
    from ui_unchanged import unchanged_problem

    base_sha = merge_base(root, base_branch, head=head)
    return [
        Problem(
            Path(found[2]).name if (found := UNCHANGED_LINE.match(ref)) else "",
            f"{name}: {problem}",
        )
        for name, ref, routes in items
        if (
            problem := unchanged_problem(
                root,
                ref,
                head,
                base_sha,
                routes=routes,
                allow_dirty_after=edits is not None,
                edits=edits,
                evidence=evidence,
                visible=visible,
            )
        )
    ]


def local_ui_proof_problem(
    root: Path, base: str | None, changed_names: set[str] | None = None
) -> str | None:
    """Fast local check (zero extra git calls on the non-UI fast path) for visible UI changes at Complete; what the change still needs is read only past that path. Only a found problem runs the formatter, and files that it alone changed are judged again as not visible."""
    context = local_visible_context(root, base, changed_names)
    if context is None:
        return None
    from ui_needs import needs_problem

    problem = needs_problem(root, base, context)
    if problem is None:
        return None
    from ship_record import skips_local_proof

    if skips_local_proof(root, base):
        return None
    shown = shown_context(root, base, context)
    if shown is None:
        return None
    return problem if shown == context else needs_problem(root, base, shown)


def shown_context(
    root: Path, base: str | None, context: VisibleContext
) -> VisibleContext | None:
    """The context without the files that only the project's Biome format gate changed; None when no file is left. Call it only when a visible file would make the caller act: it runs the formatter once per head, base commit and file list in a process."""
    head, branch, patterns, changed, visible, candidates = context
    formatted = format_only_names(root, diff_point(root, base), visible)
    if not formatted:
        return context
    shown = [name for name in visible if name not in formatted]
    return (head, branch, patterns, changed, shown, candidates) if shown else None


def format_only_names(
    root: Path,
    point: str,
    names: list[str],
    head: str | None = None,
    env: dict[str, str] | None = None,
) -> frozenset[str]:
    """The one owner of which changed files only the project's Biome format gate changed, from `point` to `head` (the checkout without it); run once per head, base commit and file list in a process, and only where a visible file would make the caller act. A guarded check passes its Git environment, which every Git command here then carries."""
    if env is not None:
        from worktree_guard import RETRY_FLOOR, time_left

        if time_left() < RETRY_FLOOR:
            return frozenset()
    submodules = ("--ignore-submodules=dirty",) if env is not None else ()
    if head is None and not _git_stdout(
        root, "status", "--porcelain", *submodules, "--", *names, env=env
    ):
        head = "HEAD"
    commits = point and _git_stdout(
        root,
        "rev-parse",
        f"{head or 'HEAD'}^{{commit}}",
        f"{point}^{{commit}}",
        env=env,
    )
    resolved = (commits or "").split()
    if len(resolved) != 2 or (head is not None and resolved[0] == resolved[1]):
        return frozenset()
    key = (str(root), head is None, " ".join(resolved), tuple(names))
    if key not in FORMATTED:
        FORMATTED[key] = frozenset(format_only(root, point, names, head, env))
    return FORMATTED[key]


def pinned_tool(name: str) -> Path | None:
    """The pinned version's launcher in the tool store, found with no lock, no process and no install."""
    from tool_setup import (
        native_data_dir,
        package_spec,
        pinned_folder,
        shared_tool_folder,
    )

    installs = native_data_dir(shared_tool_folder()) / "installs"
    folder = pinned_folder(installs, package_spec(name))
    tool = folder / "bin" / name if folder else None
    return tool if tool and tool.is_file() else None


def format_only(
    root: Path,
    point: str,
    names: list[str],
    head: str | None = None,
    env: dict[str, str] | None = None,
) -> set[str]:
    """The names whose text at `head` (the checkout's file without it) equals their text at `point` after the project's Biome format gates, run in a worktree of `head`, or for a guarded check in a folder of its objects with the pinned Biome found at once; none when Biome cannot run, so every file stays visible."""
    import subprocess
    import sys
    from contextlib import redirect_stdout
    from tempfile import TemporaryDirectory

    from gate_config import parse_config
    from tool_setup import package_spec, provision_batch
    from update_gates import BIOME_CONFIGS, biome_scopes, format_biome_scopes
    from update_runner import candidate_worktree

    try:
        biome, limit = "biome", None
        if env is not None:
            from worktree_guard import RETRY_FLOOR, time_left

            tool = pinned_tool("biome")
            if tool is None or time_left() < RETRY_FLOOR:
                return set()
            biome, limit = str(tool), time_left
        bases = blob_texts(root, point, names, env)
        if not bases:
            return set()
        heads = (
            blob_texts(root, head, names, env)
            if head
            else {
                name: (root / name).read_bytes()
                for name in bases
                if (root / name).is_file()
            }
        )
        config = parse_config(
            (root / "hard-eng.gates.json").read_text(),
            require_impact_review=False,
            root=root,
        )
        if env is None:
            with redirect_stdout(sys.stderr):
                provision_batch([package_spec("biome")], 30, offline=True)
            folder = candidate_worktree(root, head or "HEAD", hooks=False)
        else:
            folder = TemporaryDirectory(prefix="hard-eng-format-")
        with folder as made:
            tree = Path(made)
            configs = (
                comparison_files(root, head or "HEAD", tree, env)
                if env is not None
                else subprocess.check_output(
                    ["git", "ls-files", "-z", "--"]
                    + [f":(glob)**/{name}" for name in BIOME_CONFIGS],
                    cwd=tree,
                    text=True,
                    timeout=30,
                ).split("\0")
            )
            for name, data in bases.items():
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                (tree / name).write_bytes(data)
            files = {*bases, *filter(None, configs)}
            with known_marks(tree, files) if env is not None else nullcontext():
                scopes, _ = biome_scopes(tree, config, files)
            format_biome_scopes(tree, scopes, biome, limit)
            return {
                name
                for name in bases
                if name in heads
                and bases[name] != heads[name]
                and (tree / name).read_bytes() == heads[name]
            }
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as error:
        if env is not None:
            from worktree_guard import pass_refusal

            pass_refusal(error)
        return set()


@contextmanager
def known_marks(tree: Path, names: set[str]) -> Generator[None]:
    """While it runs, the files of the comparison folder that `.gitattributes` marks as generated are known, so no reader starts Git there; a folder mark counts with no proof, so its files stay visible."""
    from generated_marks import GENERATED_KEYS, LISTED, hidden_by_exact_marks

    marked = {
        name
        for name in names
        if hidden_by_exact_marks(tree, name, GENERATED_KEYS, prove=False)
    }
    added: list[Path] = []
    for home in {folder for name in names for folder in Path(name).parents}:
        inside = {name for name in names if Path(name).is_relative_to(home)}
        LISTED[place := (tree / home).resolve()] = (
            frozenset(str(Path(name).relative_to(home)) for name in inside),
            {str(Path(name).relative_to(home)) for name in inside & marked},
        )
        added.append(place)
    try:
        yield
    finally:
        for place in added:
            del LISTED[place]


def comparison_files(
    root: Path, revision: str, folder: Path, env: dict[str, str]
) -> list[str]:
    """Write the revision's plain Biome configs, JSON files, ignore files, Git attributes and editor settings into `folder` from Git objects, with no checkout; the Biome config names."""
    from update_gates import BIOME_CONFIGS
    from worktree_guard import guarded_run

    listing = ["git", "ls-tree", "-r", "-z", "--full-tree", revision]
    wanted: list[str] = []
    for entry in guarded_run(listing, root, env, answers=(0,))[1].split("\0"):
        info, _, name = entry.partition("\t")
        base = name.rpartition("/")[2]
        kept = base in {
            *BIOME_CONFIGS,
            ".gitattributes",
            ".gitignore",
            ".ignore",
            ".editorconfig",
        }
        plain = info.startswith(("100644 ", "100755 "))
        if kept and not plain:
            raise ValueError(f"{name} is no plain file, so the comparison lacks it")
        if plain and (kept or base.endswith((".json", ".jsonc"))):
            wanted.append(name)
    for name, data in blob_texts(root, revision, wanted, env).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(data)
    return [name for name in wanted if name.rpartition("/")[2] in BIOME_CONFIGS]


def blob_texts(
    root: Path, point: str, names: list[str], env: dict[str, str] | None = None
) -> dict[str, bytes]:
    import subprocess

    request = "".join(f"{point}:{name}\n" for name in names).encode()
    if env is not None:
        from worktree_guard import guarded_bytes

        batch = ["git", "cat-file", "--batch"]
        _, output, _ = guarded_bytes(batch, root, env, data=request, answers=(0,))
    else:
        output = subprocess.run(
            ["git", "cat-file", "--batch"],
            cwd=root,
            input=request,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    texts: dict[str, bytes] = {}
    at = 0
    for name in names:
        end = output.index(b"\n", at)
        header = output[at:end].split()
        at = end + 1
        if len(header) == 3 and header[1] == b"blob":
            size = int(header[2])
            texts[name] = output[at : at + size]
            at += size + 1
    return texts


def without_format_only(
    root: Path,
    point: str,
    head: str | None,
    files: list[dict[str, JsonValue]],
    patterns: list[str],
    env: dict[str, str] | None = None,
) -> list[dict[str, JsonValue]]:
    """A PR's changed files without the UI files that only the project's Biome format gate changed."""
    formatted = format_only_names(root, point, file_names(files, patterns), head, env)
    return [item for item in files if item["filename"] not in formatted]


def format_only_retry[**P](
    judge: Callable[
        Concatenate[Path, Described, list[dict[str, JsonValue]], list[str], P], None
    ],
) -> Callable[
    Concatenate[Path, Described, list[dict[str, JsonValue]], list[str], P], None
]:
    """`judge` of the PR head; when it fails, judged once more without the UI files that only the project's Biome format gate changed from the merge base to the PR head."""

    def judged(
        root: Path,
        pull: Described,
        files: list[dict[str, JsonValue]],
        patterns: list[str],
        /,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> None:
        try:
            judge(root, pull, files, patterns, *args, **kwargs)
        except ValueError:
            point = merge_base(
                root, pull.base_ref, pull.head_sha, getattr(pull, "base_sha", None)
            )
            if not point:
                raise
            kept = without_format_only(root, point, pull.head_sha, files, patterns)
            if len(kept) == len(files):
                raise
            judge(root, pull, kept, patterns, *args, **kwargs)

    return judged


shown_ui_evidence = format_only_retry(ui_evidence)


def validate_local_ui_proof(
    root: Path, base: str | None, changed_names: set[str] | None = None
) -> None:
    if problem := local_ui_proof_problem(root, base, changed_names):
        raise ValueError(f"UI evidence: {problem}")
