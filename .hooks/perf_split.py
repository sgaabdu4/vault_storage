"""A package with a performance gate runs each performance test once: its tests gate leaves those files out."""

import os
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from gate_config import Gate, Group

if TYPE_CHECKING:
    from gate_times import TimeLeft

type Owner = tuple[Path, Group, Gate]
type Split = tuple[list[str], list[str]]

BUN_IGNORE = "--path-ignore-patterns"
# For the tests gate of this thread: its command with nothing left out, and the paths that its run leaves out.
SPLIT = threading.local()
DENO_TEST = re.compile(r"(^|/|[._])test\.(ts|tsx|mts|js|mjs|jsx)$")


def performance_paths(directory: Path, group: Group) -> list[str]:
    """Package-relative files and folders that the performance gates run, read from their commands and package scripts."""
    found: list[str] = []
    for gate in group.get("checks", []):
        if gate.get("role") != "performance":
            continue
        for argument in resolved_arguments(gate["command"], directory, group)[1:]:
            name = os.path.normpath(argument) if not argument.startswith("-") else ""
            path = directory / name
            if (
                name
                and name != "."
                and not name.startswith("..")
                and path.exists()
                and ("/" in argument or path.is_file())
                and PurePosixPath(name).as_posix() not in found
            ):
                found.append(PurePosixPath(name).as_posix())
    return found


def resolved_arguments(command: list[str], directory: Path, group: Group) -> list[str]:
    if group.get("language") != "javascript":
        return command
    from project_setup import package_script_invocation

    try:
        return package_script_invocation(command, directory, bun_only=True)[0]
    except (OSError, TypeError, ValueError):
        return command


def held(name: str, paths: list[str]) -> bool:
    return any(PurePosixPath(name).is_relative_to(path) for path in paths)


def test_files(directory: Path, paths: list[str]) -> tuple[list[str], list[str]]:
    """The Dart test files below `test`, split into those the performance paths hold and the rest."""
    chosen: list[str] = []
    rest: list[str] = []
    for file in sorted((directory / "test").rglob("*_test.dart")):
        name = file.relative_to(directory).as_posix()
        if held(name, paths):
            chosen.append(name)
        else:
            rest.append(name)
    return chosen, rest


def left_out(
    directory: Path, command: list[str], group: Group, paths: list[str]
) -> list[str] | None:
    """The tests command without the performance files, or None when this runner has no safe way to do it."""
    language = group.get("language")
    if language == "python" and "pytest" in command:
        runner = len(command) - 1 - command[::-1].index("pytest")
        ignores = [f"--ignore={path}" for path in paths]
        return [*command[: runner + 1], *ignores, *command[runner + 1 :]]
    if language == "deno" and command[:2] == ["deno", "test"]:
        return [*command[:2], f"--ignore={','.join(paths)}", *command[2:]]
    if language == "javascript":
        return left_out_of_bun(directory, command, group, paths)
    if language == "dart":
        return left_out_of_dart(directory, command, paths)
    return None


def left_out_of_bun(
    directory: Path, command: list[str], group: Group, paths: list[str]
) -> list[str] | None:
    arguments = resolved_arguments(command, directory, group)
    if arguments[:2] != ["bun", "test"] or "&&" in arguments:
        return None
    if not any(argument.startswith(BUN_IGNORE) for argument in arguments):
        paths = [*bunfig_ignores(directory), *paths]
    return [*command, *(f"{BUN_IGNORE}={path}" for path in paths)]


def bunfig_ignores(directory: Path) -> list[str]:
    """The `[test] pathIgnorePatterns` of the bunfig.toml in the folder Bun runs in; Bun drops that list when the command line has one of these flags."""
    import tomllib

    try:
        found = tomllib.loads((directory / "bunfig.toml").read_text())["test"][
            "pathIgnorePatterns"
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    patterns = [found] if isinstance(found, str) else found
    if not isinstance(patterns, list):
        return []
    return [pattern for pattern in patterns if isinstance(pattern, str)]


def left_out_of_dart(
    directory: Path, command: list[str], paths: list[str]
) -> list[str] | None:
    from project_setup import DART_TESTS, FLUTTER_TESTS

    if command not in (FLUTTER_TESTS, DART_TESTS):
        return None
    chosen, rest = test_files(directory, paths)
    if not chosen:
        return command
    return [*command, *rest] if rest else None


def leave_out_performance(
    root: Path, command: list[str], group: Group, gate: Gate, related: bool = False
) -> list[str]:
    """Leave the files that the package's performance gate runs out of its tests gate, and say which; a related-tests run keeps its own selection."""
    SPLIT.left = None
    if gate.get("role") != "tests" or related or not command:
        return command
    directory = root / group["path"]
    paths = performance_paths(directory, group)
    if not paths:
        return command
    name = f"{group['path']}/{gate['name']}"
    changed = left_out(directory, command, group, paths)
    if changed == command:
        return command
    if changed is None:
        print(
            f"Hard Eng: {name} also runs {', '.join(paths)}, which the performance gate runs; "
            "this command has no safe way to leave them out, so they run twice.",
            flush=True,
        )
        return command
    print(
        f"Hard Eng: {name} leaves out {', '.join(paths)}; the performance gate runs them.",
        flush=True,
    )
    SPLIT.left = (command, paths)
    if group.get("language") == "python" and pytest_minimum(directory, command, gate):
        return [*changed, "--cov-fail-under=0"]
    return changed


def pytest_minimum(directory: Path, command: list[str], gate: Gate) -> bool:
    """Whether the split run of pytest leaves its coverage minimum to `misses_minimum`, so an exit code that is not 0 has another cause; a shard's minimum is judged at the join."""
    from shards import coverage_minimum, uses_coverage

    return (
        not gate.get("part")
        and uses_coverage(directory, command)
        and coverage_minimum(directory, command)[0] > 0
    )


def bun_threshold(directory: Path) -> bool:
    """Whether the bunfig.toml in the folder Bun runs in sets Bun's own coverage minimum."""
    path = directory / "bunfig.toml"
    return path.is_file() and "coverageThreshold" in path.read_text()


def pytest_coverage_run(
    root: Path, group: Group, gate: Gate, command: list[str], paths: list[str]
) -> tuple[list[str], bool] | None:
    """pytest adds the coverage of the files to that of the run before, so it judges its own minimum on both."""
    from shards import (
        coverage_minimum,
        discovered_files,
        require_default_settings,
        require_no_path,
        uses_coverage,
    )

    directory = root / group["path"]
    try:
        require_default_settings(root, group, gate, command)
        require_no_path(root, group, gate, command)
    except ValueError:
        return None
    found = discovered_files(root, group, command)
    if found is None or not uses_coverage(directory, command):
        return None
    files = [name for name in found[1] if held(name, paths)]
    minimum = coverage_minimum(directory, command)[0] > 0
    return ([*command, "--cov-append", *files] if files else []), minimum


def coverage_run(
    root: Path, group: Group, gate: Gate, command: list[str], paths: list[str]
) -> tuple[list[str], bool]:
    """The command that runs only the left-out files that the whole command collects, and whether its exit code decides; the whole command when that is not safe, and no command when it collects none of them."""
    directory = root / group["path"]
    language = group.get("language")
    whole = (command, True)
    if language == "dart":
        return [*command, *test_files(directory, paths)[0]], False
    if language == "python":
        return pytest_coverage_run(root, group, gate, command, paths) or whole
    if any(
        not argument.startswith("-")
        for argument in resolved_arguments(command, directory, group)[2:]
    ):
        return whole
    if language == "javascript":
        # Bun takes a path as a filter on the test files that it finds.
        return whole if bun_threshold(directory) else ([*command, *paths], False)
    files = [
        path for path in paths if (directory / path).is_dir() or DENO_TEST.search(path)
    ]
    return ([*command, *files] if files else []), False


def tests_passed(report: Path | None, kind: str) -> bool | None:
    """Whether no test in the report failed; None when no test ran."""
    from xml.etree.ElementTree import ParseError

    from reports import completed_tests

    if report is None or not report.is_file():
        return None
    try:
        return completed_tests(report, kind) > 0 or None
    except (OSError, ValueError, ParseError):
        return False


def misses_minimum(owner: Owner, left: Split, coverage: Path) -> bool:
    """Whether the coverage of the split run is under pytest's own minimum."""
    import json

    from shards import below_minimum, coverage_minimum, reports_release

    root, group, gate = owner
    directory = root / group["path"]
    if group.get("language") != "python" or not pytest_minimum(
        directory, left[0], gate
    ):
        return False
    minimum, _, precision = coverage_minimum(directory, left[0])
    report = json.loads(coverage.read_text())
    total = float(report["totals"]["percent_covered"])
    return below_minimum(total, minimum, precision, reports_release(report))


def next_run(
    owner: Owner,
    left: Split,
    returncode: int,
    reports: tuple[Path, Path],
) -> tuple[list[str], bool]:
    """The second run of a tests gate that did not pass without the left-out files, and whether its exit code decides; no command when those files cannot repair it."""
    passed = tests_passed(reports[0], owner[2].get("report", {}).get("type", ""))
    if returncode < 0 or passed is False:
        return [], False
    if passed is None:
        return (left[0], True) if returncode else ([], False)
    command, decides = coverage_run(*owner, *left)
    if returncode and "--cov-append" in command:
        return [], False
    return (command if decides or not returncode else []), decides


def run_again(
    owner: Owner,
    left: Split,
    command: list[str],
    reports: tuple[Path, Path],
    timeout: float,
) -> subprocess.CompletedProcess[bytes]:
    """Run the command and print its output. A run of only the left-out files adds its coverage to the first run's and leaves that run's test report."""
    from gitleaks_scan import run_gate_command
    from temp_budget import budget_bytes

    root, group, gate = owner
    whole, paths = left
    name, listed = f"{group['path']}/{gate['name']}", ", ".join(paths)
    alone = command != whole
    print(
        f"Hard Eng: {name} did not pass without {listed}; "
        + (
            "it now runs only their tests, to add that coverage."
            if alone
            else "it runs again with nothing left out, and that run gives the result."
        ),
        flush=True,
    )
    first = [path.read_bytes() if path.is_file() else None for path in reports]
    for path in reports:
        path.unlink(missing_ok=True)
    report = gate.get("report", {})
    events = report.get("type") == "dart-tests" and report.get("stdout", True)
    with (
        tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace") as log,
        open(os.devnull, "w") as nowhere,
    ):
        again = run_gate_command(
            "tests",
            command,
            root / group["path"],
            timeout,
            nowhere if events else log,
            log,
            budget_bytes(gate),
        )
        log.seek(0)
        text = log.read()
    sys.stdout.write(f"OUTPUT {name} with {listed}\n{text}\n")
    if alone:
        keep_first(reports, first, group.get("language") == "python")
    return again


def keep_first(
    reports: tuple[Path, Path], first: list[bytes | None], added: bool
) -> None:
    """Put the first run's test report back and join the LCOV of both runs; `added`: the runner already added the first run's coverage to its report."""
    tests, coverage = reports
    before, covered = first
    if before is not None:
        tests.write_bytes(before)
    second = coverage.read_bytes() if coverage.is_file() else None
    if covered is not None and not (added and second is not None):
        coverage.write_bytes(covered + b"\n" + (second or b""))


def judge_tests(
    result: subprocess.CompletedProcess[bytes],
    owner: Owner,
    reports: tuple[Path, Path],
    expected: set[Path],
    limit: "TimeLeft",
) -> subprocess.CompletedProcess[bytes]:
    """Judge the reports of a tests run and give the result that counts, after a second run when only the left-out files can give what the first one lacks."""
    from reports import judge_test_reports

    root, group, gate = owner
    kind = gate.get("report", {}).get("type", "")
    directory = (root / group["path"]).resolve()
    left: Split | None = getattr(SPLIT, "left", None)
    shortage = None
    if not result.returncode:
        try:
            judge_test_reports(reports, kind, True, directory, expected)
            if not left or not misses_minimum(owner, left, reports[1]):
                return result
            shortage = ValueError("the coverage is under the minimum of pytest")
        except ValueError as error:
            if left and gate.get("part"):
                raise ValueError(
                    f"{error}. This sharded gate leaves out {', '.join(left[1])} and does "
                    "not count their coverage, so cover the sources in a test that it runs"
                ) from error
            shortage = error
    command, decides = (
        next_run(owner, left, result.returncode, reports)
        if left and not gate.get("part")
        else ([], False)
    )
    if left and command:
        again = run_again(owner, left, command, reports, limit())
        if decides:
            result = again
        elif again.returncode:
            print(
                f"Hard Eng: that run ended with exit {again.returncode}. The tests gate "
                "takes only its coverage; the performance gate gives the result of its tests.",
                flush=True,
            )
        if not result.returncode:
            judge_test_reports(reports, kind, True, directory, expected)
    elif shortage:
        raise shortage
    return result
