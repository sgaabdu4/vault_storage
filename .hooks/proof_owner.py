"""Select regression proofs for a check and collect their results."""

import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import NamedTuple

import run_recap
from branch_cache import branch_blobs
from change_size import judged_point
from check_scope import _transitive_deps
from dependency_graph import failed_locks, inside, service_grants
from gate_cache import (
    UNNAMED as UNREADABLE,
)
from gate_cache import (
    digest,
    file_entry,
    listed_files,
    read_entry,
    verdict_code,
    write_entry,
)
from gate_config import Gate, Group
from gate_schedule import CI_LEAVES, Check
from gate_times import gate_budget, gate_key, known_store
from generated_marks import held_listing, listing_pairs
from plan_order import (
    Branch,
    RegressionCandidate,
    order_problem,
    read_history,
    same_cause,
)
from plan_order_full import (
    OrderedRow,
    _added,
    full_ordered_rows,
    open_row_fault,
    row_first_change,
)
from plan_parent import fault_entries
from plans import _parse_sections, default_branch_point, is_plan_path
from process_group import INSTALL_ROLES, INSTALLS, STOPPED, install_key
from project_files import KEPT, keeping
from proof_packages import (
    DERIVED,
    FixedRow,
    Noted,
    PackageReader,
    ProvedRow,
    TestName,
    Unnamed,
    _checked_out,
    _held_packages,
    _need,
    _packages,
    _program,
    blob_id,
    changed_now,
    head_moved,
    held_rows,
    in_tests,
    keep_rows,
    narrow_run,
    noted_plans,
    place,
    proof_inputs,
    row_inputs,
    row_key,
    row_owners,
    rows_file,
    tests_gates,
)
from regression_commands import (
    PY_JUNIT_FILE,
    build_run,
    supported_runner,
)
from regression_js_dart import BUN_JUNIT_FILE
from regression_red import (
    SUPPORTED_LANGUAGES,
    NoResult,
    Target,
    _git,
    _parent_commit,
    ended_run,
    overlay_paths,
    regression_candidates,
    regression_red_problems,
    run_proof,
    run_targets,
    swift_lock,
)
from regression_reports import (
    Ended,
    UnnamedTest,
    py_source_names,
    report_names_file,
)
from regression_swift import XCODE_RESULT_BUNDLE

START_SCRIPT = re.compile(
    r"(?:#!(?:/bin/|/usr/bin/env )(?:ba)?sh\n)?\n*"
    r"""exec (?:"(/[^"$`\\\n]+)"|(/[A-Za-z0-9_./+@%:,=-]+)) "\$@"\n*"""
)


def _load_full_cache(key: tuple[Path, str]) -> list[RegressionCandidate] | None:
    try:
        raw = json.loads(key[0].with_name(key[1] + ".full").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, list):
        return None
    return [
        RegressionCandidate(
            str(p), str(leaf), str(node), frozenset(str(f) for f in files), str(sha)
        )
        for p, leaf, node, files, sha in raw
    ]


def _save_full_cache(
    key: tuple[Path, str], candidates: Sequence[RegressionCandidate]
) -> None:
    path = key[0].with_name(key[1] + ".full")
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [[c.path, c.leaf, c.node, sorted(c.files), c.fix_sha] for c in candidates]
    path.write_text(json.dumps(rows) + "\n")


def _full_order_candidates(
    root: Path, point: str | None
) -> tuple[list[RegressionCandidate], list[str] | None]:
    if point is None or point == "HEAD":
        return [], None
    held = KEPT.get("references", {}).get(("regression_targets", str(root), point))
    if isinstance(held, list):
        return [c for c in held if isinstance(c, RegressionCandidate)], None
    from branch_cache import kept, passed, scoped, state_key
    from plans import plan_files

    plain = state_key(root, point, plan_files(root))
    key = plain if passed(plain) else scoped(root, plain)
    if key is not None and passed(key):
        if (cached := _load_full_cache(key)) is not None:
            return cached, None
        with keeping("references"):
            try:
                order_problem(root, point)
            except ValueError as error:
                return regression_candidates(root, point), fault_entries(error)
            cands = regression_candidates(root, point)
            held = kept(root, plain)
        if held is not None:
            _save_full_cache(held, cands)
        return cands, None
    return [], None


type BranchBlobs = list[tuple[str, dict[str, list[str]]]]


def _entry(path: Path) -> list[object] | None:
    found = file_entry(path)
    return [*found, path.lstat().st_mode] if found else None


def _dart_program(root: Path, check: Check, test: TestName, sdk: str) -> list[object]:
    """The program that the test run starts, from the one builder of its command; for a project with SDK packages it is proved to be the SDK of the record."""
    built = build_run(root, root, *check, *test)
    if built is None:
        raise Unnamed
    (program, *_), env, _ = built
    folders, here = os.get_exec_path(env), str(root.resolve())
    _need(all(map(os.path.isabs, [program, *folders])))
    # The run in the pre-fix tree gets that tree's path in place of this one.
    moved = folders != os.get_exec_path() and any(here in f for f in folders)
    _need(not moved)
    _need(not sdk or _starts_sdk(Path(program), Path(sdk).resolve()))
    return _program(program)


def _starts_sdk(program: Path, root: Path) -> bool:
    """The program is the SDK's own file, or a script whose only command starts that file."""
    if program.resolve() == root / "bin" / program.name:
        return True
    text = "" if program.is_symlink() else program.read_bytes().decode()
    start = START_SCRIPT.fullmatch(text)
    if start is None:
        return False
    named = Path(start[1] or start[2])
    in_bin = named.parts[-2:] == ("bin", program.name)
    return in_bin and named.parent.parent.resolve() == root


def _proof_key(
    root: Path,
    pre_fix: str,
    items: list[Target],
    packages: PackageReader = _held_packages,
) -> str | None:
    """A digest of everything that can change the result of these proofs, made with no process start of its own; None when an input has no name."""
    try:
        checks = [((i.group, i.gate), (i.path, i.name, i.node)) for i in items]
        inputs = proof_inputs(root, checks, packages, _dart_program)
        return digest(
            "proof",
            inputs,
            pre_fix,
            [
                (status, rel, None if status == "D" else _entry(root / rel))
                for status, rel in overlay_paths(root, pre_fix, items)
            ],
            [
                (i.path, i.name, i.node, sorted(i.files), i.on_missing is None)
                for i in items
            ],
            [(_entry(root / i.path), i.fix_sha) for i in items if i.path in i.files],
        )
    except UNREADABLE:
        return None


def _kept_proof(
    root: Path,
    tally: run_recap.Tally,
    pre_fix: str,
    items: list[Target],
    run: Callable[[], list[str]],
) -> list[str]:
    """Run the proofs of one tree, or take their result from an earlier check with the same inputs; only proofs that all passed are kept."""
    folder = known_store(root)
    if folder is None or (key := _proof_key(root, pre_fix, items)) is None:
        return run()
    path = folder / f"proof-{key}.json"
    if read_entry(path, key) is not None:
        tally.kept += len(items)
        return []
    ran = tally.ran
    problems = run()
    proved = not problems and tally.ran == ran and not STOPPED.is_set()
    if proved and _proof_key(root, pre_fix, items, _packages) == key:
        write_entry(path, {"key": key})
    return problems


def _checkout(root: Path) -> str | None:
    """Every file that Git lists but the plans, with the commit of each submodule, from the listing that this check already holds; None when it holds none."""
    from plans import is_plan_path

    held = held_listing(root)
    if held is None:
        return None
    listed = [(facts, name) for facts, name in listing_pairs(held) if name]
    names = {name for _, name in listed if not is_plan_path(Path(name))}
    files, _ = listed_files(root, sorted(names))
    links = sorted({pair for pair in listed if " 160000 " in pair[0]})
    return digest(sorted(files.items()), links)


@dataclass
class Heads:
    """The tests that passed at the head, kept while the whole checkout is the same."""

    root: Path
    folder: Path | None
    checkout: str | None = None
    fresh: dict[str, str] = field(default_factory=dict)

    def key(self, owner: Check, cand: RegressionCandidate) -> str | None:
        try:
            test = (cand.path, cand.leaf, cand.node)
            inputs = proof_inputs(
                self.root, [(owner, test)], _held_packages, _dart_program
            )
            self.checkout = self.checkout or _checkout(self.root)
            if self.checkout is None:
                return None
            return digest(
                "head", inputs, self.checkout, cand.path, cand.leaf, cand.node
            )
        except UNREADABLE:
            return None

    def node(
        self, owner: Check, cand: RegressionCandidate, run: Callable[[], str | None]
    ) -> str | None:
        if self.folder is None or (key := self.key(owner, cand)) is None:
            return run()
        entry = read_entry(self.folder / f"head-{key}.json", key) or {}
        if isinstance(node := entry.get("node"), str):
            return node
        if node := run():
            self.fresh[key] = node
        return node

    def save(self) -> None:
        if self.folder and self.fresh and _checkout(self.root) == self.checkout:
            for key, node in self.fresh.items():
                entry: dict[str, object] = {"key": key, "node": node}
                write_entry(self.folder / f"head-{key}.json", entry)


class NeedsXcode(Exception):
    """Only macOS can run an Xcode test."""


def _head_node(
    root: Path,
    group: Group,
    gate: Gate,
    cand: RegressionCandidate,
    scratch: Path,
    timeout: float,
    quick: bool = False,
) -> str | None:
    """The full name of the test when it passed at the head, and None when it failed; each other result raises."""
    lang = group.get("language")
    node = cand.node
    if lang == "python":
        node, *more = names = py_source_names(root / cand.path, node)
        if more:
            end = run_recap.many_classes(cand.path, names)
            raise NoResult(run_recap.NO_RUN, started=False, end=end)
    built = build_run(
        root, root, group, gate, cand.path, cand.leaf, node, scratch=scratch
    )
    if built is None:
        end = run_recap.no_form(group, gate)
        raise NoResult(run_recap.NO_RUN, started=False, end=end)
    cmd, env, cwd = built
    report = scratch / (BUN_JUNIT_FILE if lang == "javascript" else PY_JUNIT_FILE)
    xcode = lang == "swift" and "xcodebuild" in " ".join(cmd)
    if xcode and sys.platform != "darwin":
        raise NeedsXcode
    if lang == "swift" and not xcode:
        cmd.extend(["--xunit-output", str(report)])
    report = scratch / XCODE_RESULT_BUNDLE if xcode else report
    ended, _ = ended_run(
        (root, group, {**gate, "command": cmd}, node),
        report,
        cand.path,
        cwd,
        partial(run_proof, cmd, cwd, env, timeout, report, lang),
        quick=quick,
    )
    if ended.state == run_recap.PASSED:
        return ended.node
    if ended.state == run_recap.FAILED:
        return None
    raise UnnamedTest(ended)


def _head_end(ended: Ended, *, quick: bool) -> tuple[str, str] | None:
    """The end at the head that proves a wrong row, or nothing; the full check also refuses an error or a skip of the test itself, and only owes a result with no full name."""
    if ended.expected and (quick or ended.node is not None):
        return run_recap.HEAD_ENDS[run_recap.EXPECTED]
    if ended.node is None or quick:
        return None
    if ended.clash:
        return run_recap.clash_end(*ended.clash)
    return run_recap.HEAD_ENDS.get(ended.state)


def _no_verdict(
    error: OSError | NoResult | UnnamedTest, *, quick: bool
) -> tuple[str, str] | None:
    """The end of a run at the head that gave no verdict, as the full check refuses it, or nothing for a row that is owed."""
    if isinstance(error, UnnamedTest):
        return _head_end(error.ended, quick=quick)
    if quick:
        return None
    if isinstance(error, NoResult):
        return run_recap.no_stop("at the head") if error.late else error.end
    return run_recap.no_start(error)


def _head_target(
    root: Path,
    owner: Check,
    cand: RegressionCandidate,
    timeout: float,
    tally: run_recap.Tally,
    heads: Heads,
) -> Target | str | None:
    group, gate = owner
    name = f"`{cand.path}::{cand.node}`"
    if swift_lock(group, cand.files):
        return _refused(tally, cand, run_recap.SWIFT_LOCK)
    end = run_recap.HEAD_ENDS[run_recap.FAILED]
    try:
        with tempfile.TemporaryDirectory(prefix="hard-eng-head-") as directory:
            scratch = Path(directory)
            run = partial(
                _head_node, root, group, gate, cand, scratch, timeout, tally.quick
            )
            node = heads.node(owner, cand, run)
    except (OSError, NoResult, UnnamedTest) as error:
        refused = _no_verdict(error, quick=tally.quick)
        if refused is None and isinstance(error, OSError):
            raise NoResult(f"(no exit code): {error}", started=False) from error
        if refused is None:
            raise
        end, node = refused, None
    if node is None and tally.building:
        tally.owe(run_recap.head_refusal("the test", end), cand)
        return None
    if node is None:
        return f"{run_recap.head_refusal(name, end)}."
    parent = _parent_commit(root, cand.fix_sha) if cand.fix_sha else _checked_out(root)
    if parent is None:
        return _refused(tally, cand, run_recap.no_parent(cand.fix_sha))

    def missing(detail: str) -> None:
        reason = f"its tests gate {gate_key(group, gate, None)} {detail}"
        tally.owe(reason, cand, run_recap.NOT_RUN)
        tally.ran -= 1

    return Target(
        cand.path,
        cand.leaf,
        node,
        cand.files,
        parent,
        group,
        gate,
        cand.fix_sha,
        missing,
        tally.quick,
    )


def _refused(
    tally: run_recap.Tally, cand: RegressionCandidate, reason: str
) -> str | None:
    """The failure of a row that this check cannot prove; a quick run owes it to the full check."""
    if tally.quick:
        tally.owe(reason, cand)
        return None
    return f"`{cand.path}::{cand.node}`: {reason}."


def _ci_owners(
    root: Path, gates: list[Check], path: str, since: float | None
) -> list[Check]:
    nearest = row_owners(gates, path)
    if len(nearest) > 1 and since is not None:
        found: list[Check] = []
        for group, gate in nearest:
            match = report_names_file(root, group, gate, path, since)
            if match is None:
                return nearest
            if match:
                found.append((group, gate))
        if len(found) == 1:
            return found
    return nearest


def _ci_target(
    root: Path,
    gates: list[Check],
    cand: RegressionCandidate,
    timeout: float,
    tally: run_recap.Tally,
    since: float | None,
    heads: Heads,
) -> Target | str | None:
    owners = _ci_owners(root, gates, cand.path, since)
    if not owners:
        return _refused(tally, cand, run_recap.NO_OWNER)
    if len(owners) > 1:
        keys = ", ".join(gate_key(g, t, None) for g, t in owners)
        tally.owe(
            f"no single report from this check identifies its tests gate among {keys}",
            cand,
        )
        return None
    group, gate = owners[0]
    if group.get("language") not in SUPPORTED_LANGUAGES:
        tally.owe(run_recap.blocked("language", group, gate), cand)
        return None
    if INSTALLS.get(install_key(group)) is False:
        return _refused(tally, cand, run_recap.blocked("install", group, gate))
    if tally.quick and not supported_runner(root / group["path"], group, gate):
        tally.owe(run_recap.blocked("runner", group, gate), cand)
        return None
    key = gate_key(group, gate, None)
    try:
        return _head_target(root, owners[0], cand, timeout, tally, heads)
    except NeedsXcode:
        tally.owe(f"its tests gate {key} needs Xcode on macOS", cand)
    except UnnamedTest as error:
        state, why = error.ended.state, str(error)
        if state == run_recap.ERROR and not tally.quick:
            state = run_recap.NOT_RUN
            why = run_recap.WHY[state]
        tally.owe(f"its tests gate {key} at the head: {why}", cand, state)
    except NoResult as error:
        state = run_recap.NOT_RUN if error.started else ""
        reason = f"its tests gate {key} gave no result at the head {error}"
        tally.owe(reason, cand, state)
    return None


def _ci_proofs(
    root: Path,
    candidates: list[RegressionCandidate],
    tally: run_recap.Tally,
    since: float | None,
    proved: list[RegressionCandidate] | None = None,
    head_only: Collection[RegressionCandidate] = (),
) -> list[str]:
    """`proved` gets each candidate whose proof passed; `head_only` holds those whose proof before the fix is kept."""
    gates = tests_gates(root)
    timeout = gate_budget(root)
    targets: list[Target] = []
    judged: list[RegressionCandidate] = []
    problems: list[str] = []
    again: list[RegressionCandidate] = []
    heads = Heads(root, known_store(root))
    for cand in dict.fromkeys(candidates):
        result = _ci_target(root, gates, cand, timeout, tally, since, heads)
        if isinstance(result, str):
            print(f"FAIL {result}", flush=True)
            problems.append(result)
        elif result is not None and cand in head_only:
            again.append(cand)
        elif result is not None:
            targets.append(result)
            judged.append(cand)
    heads.save()
    tally.ran += len(targets) + len(problems) + len(again)
    tally.kept += len(again)
    failed = run_targets(root, targets, partial(_kept_proof, root, tally))
    if proved is not None:
        proved += again
        starts = tuple(f"`{cand.path}::{cand.leaf}`" for cand in judged)
        if all(problem.startswith(starts) for problem in failed):
            text = "\n".join(failed)
            proved += [
                c
                for c in judged
                if f"`{c.path}::{c.leaf}`" not in text and c not in tally.unproved
            ]
    return problems + failed


def _lockfile_failed(groups: list[Group], failed: set[str]) -> bool:
    return any(
        gate_key(g, gt, None) in failed
        for g in groups
        for gt in g["checks"]
        if gt.get("role") == "lockfiles"
    )


def _fixed_rows(plans: list[Path], changed: set[str]) -> list[OrderedRow]:
    """The `Regression:` rows of these plans that name a changed file."""
    found: list[OrderedRow] = []
    for path in plans:
        sections, _ = _parse_sections(path.read_text(), allow_placeholders=True)
        if not same_cause(sections).startswith("N/A"):
            rows, _ = full_ordered_rows(sections, "Regression:")
            found += [row for row in rows if not changed.isdisjoint(row[3])]
    return list(dict.fromkeys(found))


type Search = tuple[list[str], list[FixedRow]]


def _code_before(row: OrderedRow, commits: BranchBlobs, stop: int) -> dict[str, str]:
    """The blob id of each code file that these commits had changed before `stop`, and of each changed file of the row."""
    first: dict[str, str] = {}
    state: dict[str, str] = {}
    for at, (_, blobs) in enumerate(commits):
        for name, (old, new) in blobs.items():
            first.setdefault(name, old)
            if at < stop:
                state[name] = new
    return {
        name: state.get(name, old)
        for name, old in sorted(first.items())
        if name in row[3]
        or (
            state.get(name, old) != old
            and not is_plan_path(Path(name))
            and not in_tests(row[0], row[3], name)
        )
    }


def _open_rows(
    root: Path, point: str, rows: list[OrderedRow], commits: BranchBlobs
) -> list[FixedRow]:
    """The rows whose test a commit of the branch adds and whose files no commit changes yet."""
    if not rows:
        return []
    paths = {name for path, _, _, files in rows for name in (path, *files)}
    branch = Branch(root, point, read_history(root, point, paths))
    tests = _added(branch, rows)
    waiting = [
        row
        for row in rows
        if tests[(row[0], row[2])] is not None
        and row_first_change(branch, row[0], row[3], tests) is None
    ]
    return [
        FixedRow(*row, "", _code_before(row, commits, len(commits)), {})
        for row in waiting
    ]


def _with_heads(root: Path, found: list[FixedRow]) -> list[FixedRow]:
    """The rows with the blob id of each of their files at the last commit."""
    names = sorted({name for row in found for name in row.files})
    if not names:
        return found
    listed = _git(root, "ls-tree", "-r", "-z", "HEAD", "--", *names).stdout
    pairs = (entry.partition("\t") for entry in listed.split("\0") if entry)
    held = {name: facts.split()[2] for facts, _, name in pairs}
    return [
        row._replace(heads={name: held.get(name, "") for name in row.files})
        for row in found
    ]


def _searched(root: Path, point: str, rows: list[OrderedRow]) -> Search:
    """The order faults of the branch and each row with its fix, from the history. A row whose test no commit of the branch adds is still open, so only the full check judges it."""
    faults: list[str] = []
    try:
        order_problem(root, point)
    except ValueError as error:
        faults = [text for text in fault_entries(error) if not open_row_fault(text)]
    commits = branch_blobs(root, point)
    places = {sha: at for at, (sha, _) in enumerate(commits)}
    fixed = [
        FixedRow(*cand, _code_before(cand[:4], commits, places[cand.fix_sha]), {})
        for cand in dict.fromkeys(regression_candidates(root, point))
        if cand[:4] in rows and cand.fix_sha in places
    ]
    known = {row[:4] for row in fixed}
    left = [row for row in rows if row not in known]
    waiting = _open_rows(root, point, left, commits)
    # The commit of an open fix ends this fault of a ticked row; its proof judges it until then.
    early = [
        f"the ticked Regression row of `{row.path}::{row.node}` names no file"
        for row in waiting
    ]
    kept = [fault for fault in faults if not any(text in fault for text in early)]
    return kept, _with_heads(root, fixed + waiting)


def _kept_search(root: Path, folder: Path | None, rows: list[OrderedRow]) -> Search:
    """The search of this commit, from an earlier quick run that found no fault."""
    point = default_branch_point(root)
    try:
        head = _checked_out(root)
        asked = [(*row[:3], sorted(row[3])) for row in rows]
        key = digest("search", verdict_code(), head, point, asked)
    except UNREADABLE:
        folder, key = None, ""
    path = folder / f"search-{key}.json" if folder else None
    if path and (entry := read_entry(path, key)):
        return [], held_rows(entry)
    if (judged := judged_point(root)) is None:
        return [], []
    with keeping("listings"):
        faults, found = _searched(root, judged, rows)
    if path and not faults:
        keep_rows(path, key, found)
    return faults, found


class Judged(NamedTuple):
    """A row with its key, its inputs and the blob ids of its files before its proof runs."""

    row: FixedRow
    key: str
    made: ProvedRow | None
    present: dict[str, str]


def _record(root: Path, made: ProvedRow, heads: object) -> dict[str, object]:
    inputs, held = made
    return {"inputs": inputs, "heads": heads, "place": place(root), DERIVED: held}


def _converted(root: Path, present: dict[str, str], heads: dict[str, str]) -> bool:
    """Git stores one of these files with other bytes than the checkout holds, such as other line ends, so no record can tell its commit from an open edit."""
    held = [name for name, blob in present.items() if blob and blob != heads.get(name)]
    if not held:
        return False
    done = _git(root, "hash-object", "--", *held)
    return done.stdout.split() != [present[name] for name in held]


def _keep_rows(
    root: Path,
    folder: Path,
    gates: list[Check],
    noted: Noted,
    ended: list[tuple[Judged, dict[str, object]]],
) -> None:
    """Record each proved row, and each owed row whose test gave no result, when its content and inputs are still those of the run."""
    for (row, key, made, present), owed in ended:
        same = (
            row_key(root, row, noted.changed) == key
            and all(
                blob_id(root / name, noted.point) == blob
                for name, blob in present.items()
            )
            and not _converted(root, present, row.heads)
        )
        now = row_inputs(root, gates, row, _packages)
        if same and made and now and now[0] == made[0]:
            record = {"key": key, **_record(root, now, present), **owed}
            write_entry(folder / f"row-{key}.json", record)


def _unproved(
    root: Path,
    folder: Path | None,
    gates: list[Check],
    noted: Noted,
    row: FixedRow,
    tally: run_recap.Tally,
) -> tuple[Judged | None, bool]:
    """The row when no record proves or owes it, and whether only the run at its head is missing; a Dart row is owed and starts nothing."""
    if run_recap._test_language(row.path) == "dart":
        tally.owe(run_recap.NO_DART, RegressionCandidate(*row[:5]))
        return None, False
    key = row_key(root, row, noted.changed)
    made = row_inputs(root, gates, row, _held_packages)
    present = {name: blob_id(root / name, noted.point) for name in row.files}
    judged = Judged(row, key, made, present)
    path = folder / f"row-{key}.json" if folder else None
    entry = read_entry(path, key) if path else None
    if not (path and entry and made) or entry["inputs"] != made[0]:
        return judged, False
    if _converted(root, present, row.heads):
        path.unlink(missing_ok=True)
        return judged, False
    reason = entry.get("owed")
    held = entry.get("checkout")
    if reason and (present != entry["heads"] or held and held != _checkout(root)):
        return judged, False
    if head_moved(row, present, entry["heads"]):
        return judged, True
    if reason:
        tally.owe(str(reason), RegressionCandidate(*row[:5]))
    else:
        tally.ran += 1
        tally.kept += 1
    fresh = {**entry, **_record(root, made, entry["heads"])}
    if any(entry.get(name) != fresh[name] for name in ("place", DERIVED)):
        write_entry(path, fresh)
    return None, False


def _checkout_since(root: Path, start: int) -> str | None:
    """The digest of the checkout, or None when a listed file changed after `start`."""
    made, held = _checkout(root), held_listing(root)
    for _, name in listing_pairs(held or ""):
        path = root / name
        if name and os.path.lexists(path) and path.lstat().st_ctime_ns >= start:
            return None
    return made


def _owed_rows(
    root: Path,
    facts: dict[RegressionCandidate, Judged],
    tally: run_recap.Tally,
    start: int,
) -> list[tuple[Judged, dict[str, object]]]:
    """Each row whose test gave no result, with its reason; a skip stays for the inputs of the row, each other result only for the same checkout."""
    found: list[tuple[Judged, dict[str, object]]] = []
    states = {state for _, state in tally.unproved.values()} - {run_recap.SKIPPED}
    same = _checkout_since(root, start) if states else None
    for cand, judged in facts.items():
        reason, state = tally.unproved.get(cand, ("", ""))
        if state == run_recap.SKIPPED:
            found.append((judged, {"owed": reason, "checkout": None}))
        elif state and same:
            found.append((judged, {"owed": reason, "checkout": same}))
    return found


def _quick_proofs(root: Path, stage: str, since: float | None) -> list[str]:
    """Prove each fixed `Regression:` row that the plan checks of this quick run noted, once for its content and inputs."""
    if (noted := noted_plans(root)) is None:
        return []
    folder, record = known_store(root), rows_file(root, noted)
    rows = _fixed_rows(noted.plans, noted.changed)
    faults, found = _kept_search(root, folder, rows) if rows else ([], [])
    for fault in faults:
        print(f"FAIL {fault}", flush=True)
    if record and not faults:
        keep_rows(*record, found)
    tally = run_recap.Tally(quick=True, building=stage == "Ready")
    gates = tests_gates(root)
    facts: dict[RegressionCandidate, Judged] = {}
    moved: set[RegressionCandidate] = set()
    changed = [row for row in found if changed_now(root, row, noted.changed)]
    for row in changed:
        judged, head_only = _unproved(root, folder, gates, noted, row, tally)
        if judged:
            facts[cand := RegressionCandidate(*row[:5])] = judged
            moved |= {cand} if head_only else set()
    proved: list[RegressionCandidate] = []
    problems: list[str] = []
    if facts:
        start = time.time_ns()
        problems = _ci_proofs(root, list(facts), tally, since, proved, moved)
        if folder is not None and not STOPPED.is_set():
            owed = _owed_rows(root, facts, tally, start)
            ended = [(facts[cand], {}) for cand in proved]
            _keep_rows(root, folder, gates, noted, [*ended, *owed])
    tally.report(len(problems))
    return [*faults, *problems]


def _above(group: Group, other: Group) -> bool:
    """Whether Node, which looks for packages in each folder above, can read the other group's install from this one."""
    return (
        group.get("language") == "javascript"
        and other.get("language") in {"javascript", "deno", None}
        and inside(group, other)
        and any(gate.get("role") in INSTALL_ROLES for gate in other["checks"])
    )


def _installed(root: Path, groups: list[Group], group: Group, broken: set[str]) -> bool:
    """Each lockfile gate that the group, the groups it depends on and the Node packages above it use passed in this run, and no install or code generation of them failed or did not run."""
    needed = _transitive_deps(groups, group)
    if not needed <= {each["path"] for each in groups}:
        return False
    owned = {id(gate): install_key(own) for own in groups for gate in own["checks"]}
    others = [g for g in groups if g["path"] in needed or _above(group, g)]
    for each in [group, *others]:
        key = install_key(each)
        grants = service_grants(root, each).get("lockfiles", [])
        uses = [owned.get(id(gate), "") for gate in grants]
        if any(gate.get("role") in INSTALL_ROLES for gate in each["checks"]):
            uses.append(key)
        if (
            key in broken
            or INSTALLS.get(key) is False
            or not grants
            or not all(INSTALLS.get(use) is True for use in uses)
        ):
            return False
    return True


def _sound_proofs(
    root: Path,
    groups: list[Group],
    failed: set[str],
    candidates: list[RegressionCandidate],
    tally: run_recap.Tally,
    since: float | None,
) -> list[RegressionCandidate]:
    """With a failed lockfile gate, the proofs whose own install passed in this run; each other one is owed with the lockfile reason (#1675)."""
    gates = tests_gates(root)
    ran = {install_key(group): group for group in groups}
    broken = failed_locks(root, groups, failed)
    sound: list[RegressionCandidate] = []
    for cand in candidates:
        owners = _ci_owners(root, gates, cand.path, since)
        owner = owners[0][0] if len(owners) == 1 else None
        group = (
            ran.get(install_key(owner))
            if owner is not None and owner.get("language") in SUPPORTED_LANGUAGES
            else None
        )
        if group is not None and _installed(root, groups, group, broken):
            sound.append(cand)
        else:
            tally.owe(run_recap.LOCKFILE, cand)
    return sound


def check_regressions(
    root: Path,
    base: str | None,
    groups: list[Group],
    failed_gates: Sequence[str],
    shard: str | None,
    since: float | None = None,
    quick: str | None = None,
) -> list[str]:
    """The entry point called from `process_group.finish_check` after scope gating; `quick` is the plan stage of a quick run."""
    if narrow_run(shard) or STOPPED.is_set():
        return []
    if quick is not None:
        return _quick_proofs(root, quick, since)
    point = base or judged_point(root)
    cands, faults = _full_order_candidates(root, point)
    if faults and CI_LEAVES.is_set():
        order_err = "; ".join(faults)
        print(f"FAIL {order_err}", flush=True)
        return [order_err]
    for fault in faults or ():
        print(f"FAIL {fault}", flush=True)
    tally = run_recap.Tally()
    if cands and CI_LEAVES.is_set():
        if _lockfile_failed(groups, set(failed_gates)):
            cands = _sound_proofs(root, groups, set(failed_gates), cands, tally, since)
            if not cands:
                tally.report(0)
                return []
        problems = _ci_proofs(root, cands, tally, since)
    else:
        problems = regression_red_problems(
            root,
            point,
            groups,
            failed_gates,
            shard=shard,
            installs=INSTALLS,
            candidates=cands,
            since=since,
            tally=tally,
            kept=partial(_kept_proof, root, tally),
        )
    tally.report(len(problems))
    return [*faults, *problems] if faults else problems
