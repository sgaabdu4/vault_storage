"""A changed test that passed at UTC+14 runs again at UTC-12, so a test that reads the local date fails at every hour of the day, not only after 10:00 UTC."""

import fnmatch
import os
import re
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gate_config import Gate, Group
    from gate_times import TimeLeft

ROLE = "tests-behind-utc"
ZONE = "Etc/GMT+12"
NO_TESTS_COLLECTED = 5
TEST_NAMES = {
    "python-tests": re.compile(r"\.py$"),
    "lcov-tests": re.compile(
        r"(\.(test|spec)|_test)\.[cm]?[jt]sx?$|(^|/)__tests__/.+\.[cm]?[jt]sx?$"
    ),
    "dart-tests": re.compile(r"^test/.*_test\.dart$"),
}
BUN_COVERAGE_ON = re.compile(r"(?m)^\s*coverage\s*=\s*true")
PACKAGE_MANIFESTS = ("pyproject.toml", "package.json", "pubspec.yaml", "deno.json")
DART_COVERAGE = ["dart", "run", "coverage:test_with_coverage"]
DART_OPTIONS = {
    "--coverage": False,
    "--coverage-path": True,
    "--coverage-package": True,
    "--branch-coverage": False,
    "--reporter": True,
    "-r": True,
    "--file-reporter": True,
    "--machine": False,
}
BUN_OPTIONS = {
    "--coverage": False,
    "--coverage-reporter": True,
    "--coverage-dir": True,
    "--reporter": True,
    "--reporter-outfile": True,
}
VITEST_OPTIONS = {"--coverage": False, "--reporter": True, "--outputFile": True}
JEST_OPTIONS = {
    "--coverage": False,
    "--coverageReporters": True,
    "--coverageDirectory": True,
    "--reporters": True,
    "--json": False,
    "--outputFile": True,
    "--testResultsProcessor": True,
}
PYTEST_CONFIG_OPTIONS = frozenset({"-c", "--config-file", "--rootdir", "--confcutdir"})
PYTEST_COLLECTION_OVERRIDES = frozenset(
    {"addopts", "testpaths", "python_files", "norecursedirs"}
)
PYTEST_VALUE_OPTIONS = frozenset(
    {
        "--cov",
        "--cov-report",
        "--cov-config",
        "--cov-fail-under",
        "--cov-context",
        "--basetemp",
        "--rsyncdir",
        "--junitxml",
        "--junit-xml",
        "-o",
        "--override-ini",
        "-n",
        "--numprocesses",
        "--dist",
        "-p",
        "-r",
        "--tb",
        "--capture",
        "--show-capture",
        "--maxfail",
        "--durations",
        "--durations-min",
        "--import-mode",
        "--junit-prefix",
        "--log-file",
        "-W",
        "--pythonwarnings",
    }
)
Narrowed = tuple[list[str], Path]


def changed_test_files(
    root: Path, group: "Group", base: str, directory: Path, kind: str
) -> list[str]:
    """The changed and added test files that the report type names, still on disk, relative to the group folder."""
    from gate_config import changed_files
    from plans import _is_test
    from project_files import keep

    prefix = "" if group["path"] in {".", ""} else f"{PurePosixPath(group['path'])}/"
    pattern = TEST_NAMES.get(kind)
    return sorted(
        name[len(prefix) :]
        for name in keep(
            "references",
            ("changed files", str(root), base),
            lambda: changed_files(root, base),
        )
        or ()
        if pattern
        and name.startswith(prefix)
        and pattern.search(name[len(prefix) :])
        and _is_test(PurePosixPath(name))
        and (directory / name[len(prefix) :]).is_file()
        and not nested_package(directory, name[len(prefix) :])
    )


def nested_package(directory: Path, name: str) -> bool:
    """Whether a folder between the group and the file holds its own package manifest, so another group owns the file."""
    parts = PurePosixPath(name).parts[:-1]
    return any(
        (directory.joinpath(*parts[: depth + 1]) / manifest).is_file()
        for depth in range(len(parts))
        for manifest in PACKAGE_MANIFESTS
    )


def under_named(named: list[str], paths: list[str], folder: Path) -> list[str] | None:
    """The paths that a command's own path words select, as a folder, a file or a glob; None when a word is none of those."""
    kept: set[str] = set()
    for word in named:
        clean = os.path.normpath(word)
        if any(mark in word for mark in "*?["):
            kept.update(path for path in paths if fnmatch.fnmatch(path, clean))
        elif (folder / clean).is_dir():
            kept.update(
                path
                for path in paths
                if clean == "." or path == clean or path.startswith(f"{clean}/")
            )
        elif (folder / clean).is_file():
            kept.update(path for path in paths if path == clean)
        else:
            return None
    return [path for path in paths if path in kept] if named else paths


def without(words: list[str], options: dict[str, bool], dotted: str = "") -> list[str]:
    """The words minus the listed options, each with its separate value when it takes one; `dotted` also drops every option under that prefix."""
    kept: list[str] = []
    skip = False
    for word in words:
        name = word.split("=", 1)[0]
        if skip:
            skip = False
        elif name in options or (dotted and name.startswith(dotted)):
            skip = options.get(name, False) and "=" not in word
        else:
            kept.append(word)
    return kept


def _moves_pytest_config(args: list[str]) -> bool:
    """Whether pytest arguments move its config or override its test discovery."""
    from shards import override_given

    for index, word in enumerate(args):
        if word == "--":
            break
        if word.split("=", 1)[0] in PYTEST_CONFIG_OPTIONS or (
            word.startswith("-c") and not word.startswith("--")
        ):
            return True
        override = override_given(args, index)
        if (
            override is not None
            and override[1].partition("=")[0].strip() in PYTEST_COLLECTION_OVERRIDES
        ):
            return True
    return False


def pytest_positional_indexes(args: list[str], directory: Path) -> set[int]:
    """Indexes in pytest arguments that are positional test paths, not values of a preceding option."""
    return pytest_word_indexes(args, directory)[0]


def pytest_word_indexes(args: list[str], directory: Path) -> tuple[set[int], set[int]]:
    """Indexes of the positional words in pytest arguments: those that name a test path, and those that do not."""
    from shards import named_path

    found: set[int] = set()
    rejected: set[int] = set()
    skip = False
    after_end = False
    for index, word in enumerate(args):
        if skip:
            skip = False
            continue
        if not after_end and word == "--":
            after_end = True
            continue
        if not after_end and word.startswith("-"):
            skip = (
                "=" not in word
                and word in PYTEST_VALUE_OPTIONS
                and index + 1 < len(args)
                and not args[index + 1].startswith("-")
            )
            continue
        (found if named_path(directory, [word]) else rejected).add(index)
    return found, rejected


def pytest_selection(
    args: list[str], positional: set[int], files: list[str], directory: Path
) -> list[str]:
    """The changed files that the first run collected: under the paths the command names, else among the files its testpaths hold, and outside Hard Eng's `--ignore=` splits; a file named on the command line runs even under `--ignore`."""
    from shards import discover_test_files

    starts = [
        (directory / args[index].split("::")[0]).resolve()
        for index in sorted(positional)
    ]
    if not starts:
        base, sizes = discover_test_files(directory, {"path": ".", "checks": []})
        starts = [(base / name).resolve() for name in sizes]
    options = args[: args.index("--")] if "--" in args else args
    ignored = [
        (directory / word.removeprefix("--ignore=")).resolve()
        for word in options
        if word.startswith("--ignore=")
    ]
    chosen: list[str] = []
    for name in files:
        path = (directory / name).resolve()
        if any(path.is_relative_to(start) for start in starts) and not any(
            path.is_relative_to(skipped) for skipped in ignored
        ):
            chosen.append(name)
    return chosen


def pytest_rerun(
    ran: list[str], files: list[str], directory: Path, report: Path
) -> Narrowed | None:
    """The gate command with its own test paths replaced by the changed files and its JUnit file sent away, with coverage off; None when pytest cannot take the files safely."""
    import shlex

    from shards import pytest_addopts, runner_arguments, uses_coverage

    try:
        args = runner_arguments(ran)
        env_opts = shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
    except ValueError:
        return None
    addopts = pytest_addopts(directory)[1]
    positional = pytest_positional_indexes(args, directory)
    if any(_moves_pytest_config(group) for group in (args, addopts, env_opts)) or any(
        pytest_positional_indexes(group, directory) for group in (addopts, env_opts)
    ):
        return None
    prefix = ran[: len(ran) - len(args)]
    kept = [
        *prefix,
        *without(
            [word for index, word in enumerate(args) if index not in positional],
            {"--junitxml": True, "--junit-xml": True, "--basetemp": True},
        ),
    ]
    chosen = pytest_selection(args, positional, files, directory)
    if not chosen:
        return [], directory
    return [
        *kept,
        f"--junitxml={report}",
        *(["--no-cov"] if uses_coverage(directory, [*ran, *env_opts]) else []),
        *chosen,
    ], directory


def dart_rerun(ran: list[str], files: list[str], directory: Path) -> Narrowed | None:
    """`dart test`, setup's coverage wrapper around it, and `flutter test`, with their coverage and report options dropped and the changed files under the paths the command names; a separate option value is too unclear to narrow."""
    if ran[:3] == DART_COVERAGE:
        ran = ["dart", "test", *(ran[ran.index("--") + 1 :] if "--" in ran else [])]
    if ran[:2] not in (["dart", "test"], ["flutter", "test"]):
        return None
    rest = without(ran[2:], DART_OPTIONS)
    options = [word for word in rest if word.startswith("-")]
    chosen = under_named([w for w in rest if not w.startswith("-")], files, directory)
    if chosen is None:
        return None
    return (
        [*ran[:2], *options, "--reporter=expanded", *chosen] if chosen else []
    ), directory


def javascript_rerun(
    ran: list[str], files: list[str], directory: Path
) -> Narrowed | None:
    """Bun, Vitest and Jest, also behind a package script, with coverage and report options dropped and the changed files named."""
    from project_setup import package_script_invocation
    from reports import SHELL_OPERATOR

    try:
        words, folder = package_script_invocation(ran, directory)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not words or any(SHELL_OPERATOR.search(word) for word in words):
        return None
    paths = [os.path.relpath(directory / name, folder) for name in files]
    runner = Path(words[0]).name
    if words[:2] == ["bun", "test"]:
        bunfig = folder / "bunfig.toml"
        if bunfig.is_file() and BUN_COVERAGE_ON.search(bunfig.read_text()):
            return None
        rest = without(words[2:], BUN_OPTIONS)
        chosen = under_named([w for w in rest if not w.startswith("-")], paths, folder)
        if chosen is None:
            return None
        rest = [word for word in rest if word.startswith("-")]
        command: list[str] = (
            [*words[:2], *rest, *[f"./{name}" for name in chosen]] if chosen else []
        )
    elif runner in {"vitest", "jest"}:
        binary = next(
            (
                found
                for base in (folder, *folder.parents)
                if (found := base / "node_modules/.bin" / runner).is_file()
            ),
            None,
        )
        options = VITEST_OPTIONS if runner == "vitest" else JEST_OPTIONS
        rest = without(words[1:], options, "--coverage." if runner == "vitest" else "")
        if binary is None:
            return None
        extra = (
            ["--coverage.enabled=false", "--reporter=default", "--passWithNoTests"]
            if runner == "vitest"
            else [
                "--coverage=false",
                "--reporters=default",
                "--passWithNoTests",
                "--runTestsByPath",
            ]
        )
        named = [str(folder / name) for name in paths] if runner == "vitest" else paths
        command = [str(binary), *rest, *extra, *named]
        rest = [word for word in rest if word != "run"]
    else:
        return None
    if any(not word.startswith("-") for word in rest):
        return None
    return command, folder


def narrowed_command(
    kind: str, ran: list[str], files: list[str], directory: Path, report: Path
) -> Narrowed | None:
    """The second-run command and its folder for a runner that takes the changed files safely, with the first run's reports and coverage left alone; None for any other command."""
    if kind == "python-tests":
        return pytest_rerun(ran, files, directory, report)
    if kind == "dart-tests":
        return dart_rerun(ran, files, directory)
    if kind == "lcov-tests":
        return javascript_rerun(ran, files, directory)
    return None


def shard_files(
    root: Path, group: "Group", gate: "Gate", files: list[str], ran: list[str]
) -> list[str]:
    """On a CI shard, only the changed files whose second run the split gave to this shard; when no job can run them again, the ones that this shard ran, so that one job says it."""
    from shards import SECOND_RUNS

    mine = SECOND_RUNS.get((str(root), group["path"], gate["name"]), [])
    if given := [name for name in files if name in mine]:
        return given
    directory = root / group["path"]
    words = {os.path.realpath(directory / word) for word in ran}
    here = [name for name in files if os.path.realpath(directory / name) in words]
    kind = gate.get("report", {}).get("type", "")
    command = narrowed_command(kind, ran, here, directory, Path(os.devnull))
    return here if here and command is None else []


def failed_rerun(
    root: Path, group: "Group", gate: "Gate", files: list[str], elapsed: float
) -> str:
    """Why the second run failed: a read of the local date, or on a CI shard also the first run in another job."""
    from run_recap import other_shard

    part = gate.get("part")
    found = {
        name: part and other_shard(root, group, gate, f"{group['path']}/{name}", part)
        for name in files
    }
    first = "; ".join(
        f"{name} first ran in {f'job {job}' if job else 'this job'}"
        for name, job in found.items()
    )
    step = (
        "Pin the clock and the zone in the test, or use UTC "
        f"(zone rerun elapsed {elapsed:.3f}s)"
    )
    if not any(found.values()):
        return (
            f"changed tests passed at UTC+14 and fail at TZ={ZONE} (UTC-12), so they "
            f"read the local date or time: {', '.join(files)}. {step}"
        )
    return (
        f"changed tests fail at TZ={ZONE} (UTC-12): {first}. A test that also fails "
        f"there has another fault. A test that passes there reads the local date or time. {step}"
    )


def rerun_behind_utc(
    root: Path,
    group: "Group",
    gate: "Gate",
    ran: list[str],
    limit: "tuple[TimeLeft, str]",
) -> None:
    """After a tests gate passes in `check` or CI, run its changed test files against the base again at UTC-12; a result that changes fails with the zone and the files named."""
    left, base = limit
    directory = root / group["path"]
    kind = gate.get("report", {}).get("type", "")
    files = changed_test_files(root, group, base, directory, kind)
    if gate.get("part"):
        files = shard_files(root, group, gate, files, ran)
        ran = [*ran, *(str(directory / name) for name in files)]
    if not files:
        return
    name = f"{group['path']}/{gate['name']}"
    with tempfile.TemporaryDirectory(prefix="hard-eng-zone-") as folder:
        narrowed = narrowed_command(kind, ran, files, directory, Path(folder) / "z.xml")
        if narrowed is None:
            print(
                f"ZONE-RERUN skipped for {name}: the runner of this gate cannot take the changed test files safely",
                flush=True,
            )
            return
        if not narrowed[0]:
            return
        named = {(narrowed[1] / word).resolve() for word in narrowed[0]}
        files = [name for name in files if (directory / name).resolve() in named]
        from gitleaks_scan import run_gate_command
        from temp_budget import budget_bytes

        started = time.monotonic()
        with tempfile.TemporaryFile(
            mode="w+", encoding="utf-8", errors="replace"
        ) as log:
            result = run_gate_command(
                ROLE, narrowed[0], narrowed[1], left(), log, log, budget_bytes(gate)
            )
            log.seek(0)
            text = log.read()
    elapsed = time.monotonic() - started
    if result.returncode == NO_TESTS_COLLECTED and kind == "python-tests":
        print(
            f"ZONE-RERUN {name} collected no test in {len(files)} changed file(s) at TZ={ZONE}; elapsed {elapsed:.3f}s",
            flush=True,
        )
        return
    if result.returncode == 0:
        print(
            f"ZONE-RERUN {name} passed at TZ={ZONE} (UTC-12) for {len(files)} changed test file(s); elapsed {elapsed:.3f}s",
            flush=True,
        )
        return
    sys.stdout.write(f"OUTPUT {name} at TZ={ZONE}\n{text}\n")
    if result.returncode < 0:
        from process_group import TRACKING, stopped_note

        note = stopped_note(result.returncode, vars(TRACKING).pop("cap", None))
        raise ValueError(
            f"the rerun of {name} at TZ={ZONE} (UTC-12) did not finish. {note.strip()}"
        )
    raise ValueError(failed_rerun(root, group, gate, files, elapsed))
