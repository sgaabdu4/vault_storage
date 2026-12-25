"""Run native gate commands and handle the three agreed hook events; `problem add <kind> <text>` records an environment problem that the Stop hook and check show, and `problem close <number>` closes it; `fold [--base <ref>] [--max <n>]` joins the branch's commits under the commit limit with the same tree."""

import os
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from pathlib import Path
from typing import IO, TYPE_CHECKING

import ci_jobs
import gate_config
import gate_times
import swift_setup
import untrusted_input
from browser import add_browser_command
from ci_jobs import NO_LANGUAGES, LanguageFilter
from dart_boundaries import (
    leave_out_copies,
    validate_dart_boundaries,
    validate_dart_typing,
)
from debt import AFTER_RUN, OUTPUTS, conflicted, judge_later, remember, without_fixes
from debt import rules_judged as judged_by_rest
from dependency_graph import SOURCE_SUFFIXES, biome_children
from gate_config import Gate, GateConfig, Group, nonproduction_source
from generated_marks import generated_sources
from project_files import KEPT, is_ci_env, keep, keeping, problem_note, stop_keeping
from python_setup import (
    leave_out_tests,
    require_import_contract,
    types_command,
    validate_pyrefly,
)
from tool_setup import gate_scanner, managed_command, provision_tools

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Mapping

    from build_output_note import BuildNote

ROOT = Path(__file__).resolve().parents[1]
FAILED_GATES: list[str] = []
CONFIGURED: list[Group] = []
CHANGED_DART: dict[str, list[str]] = {}
RECORDING = threading.Event()


def validate_typing(
    directory: Path,
    language: str | None,
    sources: list[str] | tuple[str, ...] = (),
    children: frozenset[str] = frozenset(),
    copies: frozenset[str] = frozenset(),
) -> "Mapping[str, object] | None":
    """Judge the settings of a types gate; the Pyrefly settings of a Python package are the result."""
    if language == "python":
        return validate_pyrefly(directory, ROOT)
    if language == "dart":
        validate_dart_typing(directory, sources, None, children, copies)
    elif language == "deno":
        from deno_setup import validate_deno_config

        validate_deno_config(directory, ROOT, children)
    return None


def production_files(
    directory: Path,
    group: Group,
    *,
    include_tests: bool = False,
    groups: list[Group] | None = None,
) -> set[Path]:
    language, sources = group.get("language"), group.get("sources")
    if language not in SOURCE_SUFFIXES or not isinstance(sources, list) or not sources:
        raise ValueError(
            "Test packages must declare their language and production sources"
        )
    files = set()
    for source in sources:
        if not isinstance(source, str) or not source:
            raise ValueError("Production sources must be nonempty paths")
        root = (directory / source).resolve()
        if not root.is_relative_to(directory) or not root.exists():
            raise ValueError(
                f"Production source must exist inside its package: {source}"
            )
        for file in [root] if root.is_file() else root.rglob("*"):
            if file.is_file() and file.suffix in SOURCE_SUFFIXES[language]:
                if file.name.endswith((".d.ts", ".d.mts", ".d.cts")) or (
                    not include_tests
                    and nonproduction_source(file.relative_to(directory))
                ):
                    continue
                resolved = file.resolve()
                if not resolved.is_relative_to(directory):
                    raise ValueError(
                        f"Production source points outside its package: {file}"
                    )
                files.add(resolved)
    from deno_setup import without_child_packages

    files = without_child_packages(
        ROOT, directory, group, every_group(groups), files, include_tests=include_tests
    )
    excluded = generated_sources(
        directory,
        [] if include_tests else [str(file.relative_to(directory)) for file in files],
    )
    files -= {directory / name for name in excluded} | swift_setup.unchanged_starters(
        files
    )
    if not files:
        raise ValueError("Production sources contain no supported source files")
    return files


def every_group(groups: list[Group] | None) -> list[Group]:
    """A run with a base holds only the changed groups, yet a parent needs its child groups to know what they cover."""
    return CONFIGURED or groups or []


def prepare_command(
    group: Group, gate: Gate, timeout: float, groups: list[Group] | None = None
) -> list[str]:
    from deno_setup import prepare_deno_command
    from hot_paths import pinned_scan, semgrep_options
    from reports import osv_lockfiles
    from shellcheck_rc import ignoring_settings

    directory = ROOT / group["path"]
    command = osv_lockfiles(managed_command(gate["command"], directory), directory)
    if not command:
        return []
    command = prepare_deno_command(
        directory, command, gate.get("role"), group, every_group(groups)
    )
    command = semgrep_options(ROOT, group, gate, command, every_group(groups), groups)
    command = pinned_scan(command)
    if not command:
        return []
    command = ignoring_settings(without_fixes(command))
    bun = (
        "role" in gate
        and gate["role"] == "freshness"
        and Path(command[0]).name == "bun"
    )
    if bun and "--no-cache" not in command:
        command = [*command, "--no-cache"]
    if command[0] == "biome" and "." in command:
        from debt_update import biome_scope
        from project_setup import javascript_files

        configured = every_group(groups)
        selected = biome_scope(ROOT, group, gate, groups, configured)
        excluded = biome_children(ROOT, group, gate, selected, configured)
        files = javascript_files(directory, excluded)
        if not files:
            return []
        if gate.get("role") == "typing-style":
            untrusted_input.reject_jsdoc_casts(ROOT / group["path"], files)
        command = [
            value
            for argument in command
            for value in (files if argument == "." else [argument])
        ]
    if gate.get("role") == "types":
        directory = ROOT / group["path"]
        language = group.get("language")
        from dart_boundaries import typing_scope

        children, copies = typing_scope(ROOT, group, every_group(groups), timeout)
        options = validate_typing(
            directory, language, group.get("sources", []), children, copies
        )
        if language == "python":
            scope: Group = {
                **group,
                "sources": [
                    *group.get("sources", []),
                    *(
                        name
                        for name in ("test", "tests")
                        if (directory / name).is_dir()
                    ),
                ],
            }
            files = production_files(directory, scope, include_tests=True)
            owner = (ROOT, group, every_group(groups))
            command = types_command(command, owner, files, options, timeout)
        elif language == "javascript":
            untrusted_input.next_route_types(directory, timeout)
            expected = production_files(directory, group, groups=groups)
            untrusted_input.validate_typescript(
                ROOT, command, directory, expected, timeout
            )
    validate_dart_boundaries(command, ROOT / group["path"], timeout)
    require_import_contract(ROOT / group["path"], group, gate)
    return command


def run_gate(
    group: Group,
    gate: Gate,
    timeout: float,
    output_lock: AbstractContextManager[object],
    groups: list[Group] | None = None,
    related_base: str | None = None,
    all_groups: list[Group] | None = None,
) -> bool:
    """Run a gate under its own limit and record how long a pass took."""
    import gate_memory
    from gate_schedule import STATIC_RUN, gate_memory_bytes
    from process_group import emit_rerun, install_key, note_install

    if STATIC_RUN.previewing():
        failed = run_limited_gate(
            group, gate, timeout, output_lock, groups, related_base
        )
        if failed:
            target: Gate = {**gate, "name": gate["name"].removesuffix("-preview")}
            emit_rerun(output_lock, group, target, all_groups or groups, static=True)
        return failed
    key = gate_times.gate_key(group, gate, related_base)
    limit = gate_times.gate_limit(ROOT, key, timeout)
    name = f"{group['path']}/{gate['name']}"
    OUTPUTS.pop(name, None)
    gate_times.start_gate(key)
    files = CHANGED_DART.get(name)
    if files is not None:
        from dart_changed import changed_pass

        if changed_pass(
            gate,
            files,
            group["path"],
            partial(passes_alone, group, key=key, timeout=limit, groups=groups),
            limit,
        ):
            return False
    role = gate.get("role")
    build_note = role == "build" and build_note_maker(group, gate)
    started = time.monotonic()
    spent = gate_times.used(key)
    with gate_memory.tracking(key) if gate_memory_bytes(gate) else nullcontext():
        failed = run_limited_gate(
            group, gate, limit, output_lock, groups, related_base, spent
        )
    build_note = failed and build_note
    if gate_config.cached_role(gate):
        from gate_cache import skipped

        if skipped() and key not in gate_times.STOPPED_AT_LIMIT:
            gate_times.MEASURED.pop(key, None)
            return False
    if not RECORDING.is_set():
        from debt import judge

        failed = judge(ROOT, group, gate, failed, OUTPUTS.get(name, ""))
    failed = gate_times.settle_gate_time(ROOT, key, failed, time.monotonic() - started)
    if gate_config.cached_role(gate):
        from gate_cache import settle

        settle(failed)
    note_install(install_key(group), role, failed)
    if failed:
        FAILED_GATES.append(key)
        rerun_groups = all_groups or groups
        from tool_copies import lost_scanner_note

        note = lost_scanner_note(OUTPUTS.get(name, ""))
        note += build_note(key, rerun_groups) if build_note else ""
        emit_rerun(output_lock, group, gate, rerun_groups, note)
    return failed


def build_note_maker(group: Group, gate: Gate) -> "BuildNote":
    from build_output_note import note_maker

    return note_maker(ROOT / group["path"], group, gate)


def passes_alone(
    group: Group, gate: Gate, key: str, timeout: float, groups: list[Group] | None
) -> bool:
    command = prepare_command(group, gate, timeout, groups)
    gate_times.begin_run(key)
    with tempfile.TemporaryFile(mode="w+") as log:
        ran = run_projects(
            group, gate, command, ROOT / group["path"], timeout, log, log
        )
    return not ran.returncode


def run_projects(
    group: Group,
    gate: Gate,
    command: list[str],
    directory: Path,
    timeout: float,
    stdout: IO[str] | None,
    stderr: IO[str],
) -> subprocess.CompletedProcess[bytes]:
    """Run the gate once, or a TypeScript types gate once per referenced config."""
    if not command:
        return subprocess.CompletedProcess(command, 0)
    from gitleaks_scan import run_gate_command

    projects: list[list[str]] = [[]]
    if gate.get("role") == "types" and group.get("language") == "javascript":
        projects = untrusted_input.typescript_projects(ROOT, command, directory)
    space = None
    if gate.get("role") == "tests":
        from temp_budget import budget_bytes

        space = budget_bytes(gate)
    left = gate_times.time_left(command, timeout)
    results = [
        run_gate_command(
            gate.get("role"),
            untrusted_input.project_command(command, project),
            directory,
            left(),
            stdout,
            stderr,
            space,
        )
        for project in projects
    ]
    return next((result for result in results if result.returncode), results[-1])


def after_run(
    group: Group, gate: Gate, command: list[str], left: gate_times.TimeLeft, rerun: bool
) -> None:
    """Keep a shard part's reports, and run the changed test files of a passing full tests run again behind UTC."""
    if gate.get("part"):
        from shards import keep_reports

        keep_reports(ROOT, group, gate)
    if rerun and (
        base := keep("references", ("freshness base",), lambda: (Path(), ""))[1]
    ):
        from zone_rerun import rerun_behind_utc

        rerun_behind_utc(ROOT, group, gate, command, (left, base))


def prepared_command(
    group: Group, gate: Gate, timeout: float, groups: list[Group] | None
) -> list[str]:
    """The command to run, after the settings its tool will read are judged."""
    command = prepare_command(group, gate, timeout, groups)
    if command:
        from resolved_settings import judge_before_run

        judge_before_run(ROOT, group, gate, every_group(groups), timeout)
    return command


def run_limited_gate(
    group: Group,
    gate: Gate,
    timeout: float,
    output_lock: AbstractContextManager[object],
    groups: list[Group] | None = None,
    related_base: str | None = None,
    spent: float = 0.0,
) -> bool:
    started = time.monotonic() - spent
    result = report_path = coverage_path = None
    print(f"CHECK {group['path']}/{gate['name']}", flush=True)
    try:
        directory, expected_sources = ROOT / group["path"], set[Path]()
        command = prepared_command(group, gate, timeout, groups)
        if not command:
            gate_times.print_covered(gate, started)
            return False
        left = gate_times.time_left(
            command, timeout, spent, gate_times.gate_key(group, gate, related_base)
        )
        from process_group import (
            gate_status_line,
            judge_scanner_log,
            prepare_reports,
            remembered_output,
        )
        from reports import (
            SCANNERS,
            dart_test_failure,
            related_command,
            scanner_result,
        )
        from semgrep_report import run_settled

        report = gate.get("report", {})
        kind = report.get("type", "")
        tests = gate.get("role") == "tests"
        scanner = gate_scanner(group, gate, kind if kind in SCANNERS else None)
        if tests or scanner:
            report_path, coverage_path, directory, expected_sources, command = (
                prepare_reports(
                    ROOT,
                    group,
                    report,
                    kind,
                    tests,
                    scanner,
                    command,
                    partial(production_files, groups=groups),
                )
            )
        command = leave_out_copies(
            ROOT,
            leave_out_tests(ROOT, command, group, gate, related_base is not None),
            group,
            every_group(groups),
            left(),
        )
        command, coverage_path = related_command(
            command, coverage_path, gate, groups or [group], directory, related_base
        )
        if gate.get("part") or gate.get("shards"):
            from shards import shard_command

            command, coverage_path = shard_command(
                ROOT, group, gate, command, coverage_path, left()
            )
        uncut = command
        if gate_config.cached_role(gate):
            from gate_cache import cached_command

            if (
                command := cached_command(
                    ROOT,
                    (group, gate),
                    command,
                    (directory, report_path),
                    bool(related_base) or (RECORDING.is_set() and conflicted(ROOT)),
                    started,
                )
            ) is None:
                return False
        capture = (tests and kind == "dart-tests" and report.get("stdout", True)) or (
            scanner and report.get("stdout") is True
        )
        with tempfile.TemporaryFile(
            mode="w+", encoding="utf-8", errors="replace"
        ) as log:
            try:
                with (
                    report_path.open("w")
                    if capture and report_path is not None
                    else nullcontext()
                ) as output:
                    result = run_settled(
                        (group, gate),
                        command,
                        directory,
                        left(),
                        (output if capture else log, log),
                        report_path if scanner == "semgrep" and not capture else None,
                        uncut,
                        run_projects,
                    )
            finally:
                summary = dart_test_failure(result, tests, kind, report_path)
                with output_lock:
                    sys.stdout.write(
                        f"OUTPUT {group['path']}/{gate['name']}\n"
                        + remembered_output(group, gate, command, result, log, remember)
                        + (f"{summary}\n" if summary else "")
                    )
                    sys.stdout.flush()
            judge_scanner_log(scanner, log, result.returncode)
        unfixed = bool(
            scanner
            and report_path is not None
            and scanner_result(
                result.returncode,
                scanner,
                gate,
                report_path,
                command,
                directory,
                timeout if result.returncode else left(),
            )
        )
        if coverage_path is not None and report_path is not None:
            from perf_split import judge_tests

            result = judge_tests(
                result,
                (ROOT, group, gate),
                (report_path, coverage_path),
                expected_sources,
                left,
            )
        after_run(
            group,
            gate,
            command,
            left,
            tests and not (result.returncode or related_base),
        )
        print(
            gate_status_line(
                (group, gate),
                (result.returncode, unfixed),
                (time.monotonic() - started, timeout),
                (tests, command, report_path),
            ),
            flush=True,
        )
        return result.returncode != 0 and not unfixed
    except (
        ImportError,
        OSError,
        TypeError,
        ValueError,
        ET.ParseError,
        subprocess.TimeoutExpired,
        subprocess.CalledProcessError,
    ) as error:
        from process_group import gate_error_line

        shown, note = gate_times.stopped_at_limit(
            ROOT, group, gate, related_base, error
        )
        text = (
            str(shown)
            if gate_times.run_not_finished(shown, group, gate, related_base)
            else remember(group, gate, str(shown))
        )
        print(
            gate_error_line(
                group,
                gate,
                text,
                time.monotonic() - started,
                timeout,
                note,
                result.returncode if result else None,
            )
        )
        return True


def proven_elsewhere(
    base: str | None,
    quick: bool = False,
    judge: LanguageFilter | None = NO_LANGUAGES,
    full: bool = False,
) -> bool:
    """A merged PR or verified upstream release already proved this change; with `judge` None, CI's impact step leaves an update's debt record to a later judge; else the judge takes the gates of those languages."""
    from release_history import update_candidate
    from update import check_scaffold_update

    if base is None:
        return False
    if not full and is_ci_env():
        from ci_usage import reused_check

        if reused_check(ROOT, base):
            return True
    proven = check_scaffold_update(ROOT, base, sources=not quick, rules_proven=False)
    if quick or (not proven and judge is None):
        return proven
    if (candidate := update_candidate(ROOT, base)) is None:
        return False if full else proven
    from debt_change import judged_update

    judged = judged_update(ROOT, base, candidate)
    if judge is None or not judged:
        return False if full and not judged else proven
    return not adopt(judged=base, chosen=judge) if proven else judge_later(ROOT, base)


@keeping("freshness")
def run_gates(groups: list[Group], timeout: float, related: str | None) -> bool | None:
    """Gate chains of separate packages overlap; None when dependency setup failed."""
    import gate_memory
    from compiler_twin import same_compiler
    from gate_schedule import run_checks
    from process_group import emit_rerun

    swift_setup.require_first_launch(groups, ROOT)
    gate_times.name_scope(groups)
    lock = threading.Lock()
    FAILED_GATES.clear()
    config = gate_config.parse_config((ROOT / "hard-eng.gates.json").read_text())
    all_groups = gate_config.config_groups(config)

    def note_reused_failure(group: Group, gate: Gate) -> None:
        FAILED_GATES.append(gate_times.gate_key(group, gate, related))
        emit_rerun(lock, group, gate, all_groups)

    CONFIGURED[:] = config["packages"]
    try:
        result = run_checks(
            [(group, gate) for group in groups for gate in group["checks"]],
            lambda g, k: run_gate(g, k, timeout, lock, groups, related, all_groups),
            config["packages"],
            *gate_memory.scheduling(ROOT, related),
            None if (recording := RECORDING.is_set()) else partial(same_compiler, ROOT),
            note_reused_failure,
            None if recording else ROOT,
        )
    finally:
        CONFIGURED.clear()
    gate_memory.report_peaks(ROOT, related)
    return gate_times.note_run(groups, result)


def mark_part(
    shard: str | None,
    proven: bool,
    base: str | None = None,
    judged: set[str] | None = None,
) -> None:
    if shard:
        from debt import mark_rules
        from shards import mark_shard

        mark_shard(ROOT, shard, proven)
        if judged is not None and shard == "rest":
            mark_rules(ROOT, base, judged)


def _finish_proven(base: str | None, shard: str | None, timeout: float | None) -> int:
    from debt import judging_job

    if ("release", str(ROOT)) in KEPT["references"] and judging_job(shard):
        from commit_attribution import validate_attribution
        from gitleaks_scan import commit_secret_scan

        validate_attribution(ROOT, base)
        return commit_secret_scan(ROOT, base, timeout or gate_times.gate_budget(ROOT))
    mark_part(shard, True)
    return 0


@keeping("references", "listings", "records")
def check(
    timeout: float | None = None,
    base: str | None = None,
    plan_stage: str | None = None,
    *,
    verify_plan: bool = True,
    dependents: bool = True,
    related_tests: bool = False,
    quick: bool = False,
    languages: LanguageFilter = NO_LANGUAGES,
    shard: str | None = None,
    static: bool = False,
    combined: bool = False,
    full: bool = False,
    gate: str | None = None,
) -> int:
    import change_size
    import plans
    import process_group
    from ci_setup import push_base, require_ci_base
    from debt import judged_late, judging_job, refused_at_end, show_held
    from reports import quick_groups
    from static_rules import change_rules

    if gate is not None:
        from check_scope import refuse_reader

        refuse_reader(ROOT, gate, languages, (quick, static, combined))
    try:
        require_ci_base(base, ROOT, ci_gates=not quick)
        base = push_base(ROOT, base)
        config = gate_config.parse_config(
            gate_config.kept_text(ROOT / "hard-eng.gates.json")
        )
        if shard == "merge":
            from shards import proven_shard

            if proven_shard(ROOT):
                return 0
        elif not gate and proven_elsewhere(
            base, quick, languages if judging_job(shard) else None, full
        ):
            return _finish_proven(base, shard, timeout)
        with gate_times.check_lock(ROOT) as lock:
            installed = process_group.read_installed(lock, ROOT)
            narrowed = (
                (
                    ci_owned := process_group.leaves_full_check_to_ci(
                        ROOT, quick, full, shard, gate
                    )
                )
                or quick
                or languages != NO_LANGUAGES
                or not dependents
                or related_tests
                or shard is not None
                or gate is not None
            )
            start = process_group.clean_start(lock, ROOT, base, plan_stage, narrowed)
            every = gate_times.groups_in_look(
                ROOT,
                plans.plan_base(ROOT, base, plan_stage, full),
                dependents=dependents,
                workflow_checked=(joining := ci_jobs.merging_in_workflow(shard)),
                all_groups=gate is not None,
            )
            groups = gate_times.owed(
                ROOT,
                base,
                process_group.select_gate(
                    quick_groups(
                        ROOT,
                        ci_jobs.language_groups(every, languages, config["packages"]),
                        quick,
                        installed,
                        static,
                        ci_owned,
                        combined,
                    ),
                    gate,
                    shard,
                    config["packages"],
                ),
            )
            timeout = timeout or gate_times.gate_budget(ROOT)
            stage, late = change_size.deferred_stage(
                ROOT, base, plan_stage, quick, verify_plan
            )
            part = ci_jobs.shard_scope(shard) == "part"
            skip = part or (joining and judged_by_rest(ROOT, base))
            rules = change_rules(
                (ROOT, base, shard != "merge", stage),
                (skip, quick, static),
                lambda names: changed_file_rules(names, quick, verify_plan),
            )
            before_gates(groups, quick, base)
            stop_keeping("listings", "records")
            if shard != "merge":
                provision_tools(ROOT, groups, timeout)
                if not quick and not part:
                    judge_settings(groups, timeout, config, (plan_stage, shard, gate))
            related = base if related_tests else None
            started = time.time()
            judge = partial(adopt, chosen=languages)
            failed = (
                (run_gates(groups, timeout, related) is not False)
                | refused_at_end([*late, *rules[1]])
                | judged_late(judge, FAILED_GATES, shard, ROOT, base, (late, rules[1]))
            )
            failed = process_group.finish_check(
                lock,
                ROOT,
                base,
                (start, installed, started, verify_plan),
                (failed, stage, FAILED_GATES, late, rules[1]),
                (quick, static, shard, gate, groups),
            )
            if not failed and ("limit lines",) in KEPT["references"]:
                print(*keep("references", ("limit lines",), list), sep="\n")
            full_pass = not (failed or quick) and verify_plan
            mark_part(shard, False, base, rules[0] if full_pass else None)
            return int(failed)
    except Exception as error:
        process_group.ci_repro_note(ROOT, base, shard, FAILED_GATES, [str(error)])
        show_held(error)
        raise


def changed_file_rules(changed: set[str], quick: bool, verify_plan: bool) -> None:
    from static_rules import changed_rules

    changed_rules(ROOT, changed, quick, verify_plan)


def judge_settings(
    groups: list[Group], timeout: float, config: GateConfig, asked: tuple[object, ...]
) -> None:
    """The full check judges what the tools print and what the ignore file hides, once they are installed; each group is judged against every group of the project, not only the changed ones."""
    from gitleaks_entries import validate_entries
    from resolved_settings import validate_resolved

    every = gate_config.config_groups(config)
    validate_entries(ROOT, timeout)
    validate_resolved(ROOT, groups, timeout, every, defer_gate_judges=True, asked=asked)


def before_gates(groups: list[Group], quick: bool, base: str | None) -> None:
    """A full check prints the commit note; a quick check with a base names the changed Dart files of its first runs; every check names its root and base to the freshness verdicts."""
    KEPT["references"][("freshness base",)] = (ROOT, base or "")
    CHANGED_DART.clear()
    if not quick:
        import change_size

        if note := change_size.count_note(change_size.branch_commits(ROOT)):
            print(note)
    elif base:
        from dart_changed import changed_dart
        from gate_config import changed_files

        CHANGED_DART.update(changed_dart(ROOT, groups, changed_files(ROOT, base)))


def impact(
    base: str, languages: LanguageFilter = NO_LANGUAGES, shard: str | None = None
) -> int:
    """Tell CI the runner, the tools and whether Swift is affected, before tools."""
    from ci_jobs import impact_outputs

    return impact_outputs(ROOT, base, proven_elsewhere, languages, shard)


def pre_push() -> int:
    from process_group import drop_git_location
    from ship_actions import pre_push as verify_push

    drop_git_location()
    return verify_push(ROOT)


def deliver(args: "Namespace") -> int:
    from deliver import deliver as run_command

    return run_command(ROOT, args, adopt)


@keeping("references")
def adopt(
    update: bool = False,
    judged: str | None = None,
    chosen: LanguageFilter = NO_LANGUAGES,
) -> int:
    """Record old findings at an install or update; in a later PR, drop the fixed ones and count the PR. `judged`: CI derives an update PR's record again from that base."""
    from debt import record, settled_run
    from debt_change import resolved_update_base
    from debt_update import judge_update, unrun, update_run
    from tool_setup import ensure_python_runtime

    ensure_python_runtime()
    with nullcontext() if AFTER_RUN else gate_times.check_lock(ROOT, update):
        judged = resolved_update_base(ROOT, judged) if judged else None
        groups = gate_times.adopt_groups(ROOT, judged)
        update = update or judged is not None
        run = update_run(ROOT, groups, judged, chosen) if update else groups
        timeout = gate_times.gate_budget(ROOT)
        provision_tools(ROOT, run, timeout)
        RECORDING.set()
        try:
            settled_run(
                ROOT, lambda: run_gates(unrun(run), timeout, None), update, judged
            )
        finally:
            RECORDING.clear()
        found = set(FAILED_GATES), OUTPUTS
        if judged:
            return judge_update(ROOT, judged, (groups, run), found, chosen)
        return record(ROOT, groups, *found, run, update)


def check_command(args: "Namespace") -> int:
    from process_group import drop_git_location, exit_when_stopped
    from tool_setup import ensure_python_runtime

    if not ci_jobs.merging_in_workflow(args.shard):
        if os.environ.get("CODEX_SANDBOX_NETWORK_DISABLED") == "1":
            from sandbox_uv_cache import start_check

            start_check(ROOT, bootstrap_only=args.commit_secrets)
        else:
            ensure_python_runtime()
    exit_when_stopped()
    if args.commit_secrets:
        from push_text import commit_secrets_check

        return commit_secrets_check(ROOT, args.base)
    drop_git_location()
    gate_times.begin_look(ROOT, args)
    return check(
        base=args.base,
        plan_stage=args.plan_stage,
        dependents=not args.without_dependents,
        related_tests=args.related_tests,
        quick=args.quick or args.static,
        languages=ci_jobs.language_filter(args),
        shard=args.shard,
        static=args.static,
        combined=args.static and args.quick,
        full=args.full,
        gate=getattr(args, "gate", None),
    )


def _direct(name: str, argv: list[str]) -> int:
    if name == "fold":
        from fold import fold_command as command
    elif name == "mistakes":
        from mistakes import mistakes_command as command
    else:
        from failures import problem_command as command
    return command(ROOT, argv)


def main() -> int:
    import argparse

    if sys.argv[1:2] in (["problem"], ["fold"], ["mistakes"]):
        return _direct(sys.argv[1], sys.argv[2:])
    if "pre-push" in (Path(sys.argv[0]).name, *sys.argv[1:2]) and not {
        "-h",
        "--help",
    } & set(sys.argv[1:]):
        return pre_push()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(apply=False, merge=True)
    commands = parser.add_subparsers(dest="command", required=True)
    checks = commands.add_parser("check", help="Run applicable native checks")
    ci_jobs.add_shard_option(ci_jobs.add_language_filters(checks))
    checks.add_argument("--base", help="Git base; unknown impact runs all checks")
    checks.add_argument("--plan-stage", choices=("Draft", "Ready", "Complete"))
    ci_jobs.add_scope_options(checks)
    gate_times.add_stop_look(checks)
    if sys.argv[1:2] != ["check"]:
        impacts = commands.add_parser(
            "impact",
            help="Print docs_only, tools, runner and apple for the change, for CI jobs",
        )
        ci_jobs.add_shard_option(ci_jobs.add_language_filters(impacts))
        impacts.add_argument("--base", required=True)
        from deliver import add_deliver_commands

        add_deliver_commands(commands.add_parser)
        ci_jobs.add_text_commands(commands.add_parser)
        add_browser_command(commands.add_parser)
        for event in ("session", "stop"):
            hook = commands.add_parser(event, help=f"Handle a native {event} hook")
            hook.add_argument("agent", choices=("claude", "codex", "agy"))
    args = parser.parse_args()
    if args.command == "check":
        return check_command(args)
    if args.command == "impact":
        return impact(args.base, ci_jobs.language_filter(args), args.shard)
    if args.command == "mutation":
        from ship_actions import mutate

        return mutate(ROOT, args.base, args.seconds, args.in_place, production_files)
    if args.command in {"update", "update-pr"}:
        from update_runner import update_main

        return update_main(ROOT, args)
    from deliver import DELIVER_COMMANDS

    if args.command in DELIVER_COMMANDS:
        return deliver(args)
    from agent_hooks import handle_event

    return handle_event(ROOT, args.command, args.agent)


def run() -> None:
    try:
        # ssh under `git push` shares this pipe and leaves it non-blocking.
        for stream in (sys.stdout, sys.stderr):
            os.set_blocking(stream.fileno(), True)
        raise SystemExit(gate_times.exit_code(main()))
    except (
        ImportError,
        OSError,
        TypeError,
        ValueError,
        KeyError,
        subprocess.SubprocessError,
    ) as error:
        print(f"Hard Eng: {error}", file=sys.stderr)
        raise SystemExit(gate_times.exit_code(1, error)) from error
    finally:
        if (
            sys.argv[1:2] == ["check"]
            and "--commit-secrets" not in sys.argv
            and (note := problem_note(ROOT))
        ):
            print(note, end="", flush=True)
