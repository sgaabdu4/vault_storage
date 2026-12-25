"""Split a pytest tests gate over CI shards; only a shard run or a full check loads this."""

import io
import json
import os
import re
import subprocess
import sys
import tokenize
import xml.etree.ElementTree as ET
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import cast

from ci_jobs import CHECKOUT, IMPACT_BASE, LINUX_HEADER
from coverage_sources import coverage_file
from gate_config import Gate, GateConfig, Group
from process_group import run_in_group
from reports import junit_root
from shard_discovery import (
    discover_files,
    discovered_files,
    override_given,
    pytest_addopts,
    reporting_bases,
    runner_arguments,
)

SHARD_TIMES_FILE = "hard-eng.shard-times.json"
SLOW_PERCENTILE = 90
DART_TEST_USAGE = re.compile(
    r"\b(?:from\s+dart_coverage\b|import\s+dart_coverage\b"
    r"|text_readers\.read\(\s*['\"]dart['\"]"
    r"|compile_dart\b"
    r"|flutter_project\b"
    r"|pytest\.mark\.dart\b)"
)
COLLECTED_FILE = re.compile(r"^(\S.*): [0-9]+$", re.MULTILINE)
KEPT = "coverage/shards"
ASSIGNED: dict[tuple[str, str, str], tuple[Path, dict[str, str]]] = {}
SECOND_RUNS: dict[tuple[str, str, str], list[str]] = {}
PROVEN = "proven.txt"
FALLOW_STEP = "      - name: Keep the Fallow report"
RAN = "ran.txt"
RELEASE = re.compile(r"(\d+)\.(\d+)\.(\d+)")
MINIMUM_DECIMALS_FROM = (7, 17, 1)
PYTEST_FILE = "Move those settings to a file that pytest reads with no option."
COVERAGE_FILE = "a file that coverage.py reads with no option."
MOVED_OPTIONS = {
    "-c": PYTEST_FILE,
    "--config-file": PYTEST_FILE,
    "--cov-config": f"Move those settings to {COVERAGE_FILE}",
    "--cov-precision": "Set precision in the settings file of coverage.py.",
}
OVERRIDE_STEP = "Put those options in the tests command."
MOVED_VARIABLES = {
    "PYTEST_ADDOPTS": "Remove the variable and put its options in the tests command.",
    "COVERAGE_RCFILE": f"Remove the variable and move its settings to {COVERAGE_FILE}",
}
SHORT_CONFIG = re.compile(r"-c(?!-)")
CHECK_LINE = re.compile(r'(\.hooks/hard-eng\.py check --base "\$BASE_SHA")')
IMPACT_LINE = re.compile(
    r'(\.hooks/hard-eng\.py[ \t]+impact[ \t]+--base[ \t]+"\$BASE_SHA"'
    r"(?:[ \t]+--(?:only|skip)-language[ \t]+\w+)?)"
    r"(?=[ \t]*(?:[>|&;\n]|$))"
)
SHARD_REST_FLAG = re.compile(r"--shard[ \t]+rest\b")
SHARD_VAR_FLAG = re.compile(r'--shard[ \t]+"\$SHARD"')
JOB_NAME = re.compile(r"(?m)^  ([\w-]+):\n")
SHARD_LIST = re.compile(r"(?m)^(        shard: \[)[^\]]*\]$")
UPLOAD = "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2"
RECORD_STEP = "      - name: Restore the record of passed gates\n"
SAVE_STEP = "      - name: Save the record of passed gates\n"
SHARE_STEP = "      - name: Share the record of passed gates with the base branch\n"
NATIVE_CACHE_STEP = "      - name: Cache native check tools\n"
SEED_STEP = "      - name: Seed mise tool installs on the base branch\n"
STEP_END = re.compile(r"^(?! {8})", re.MULTILINE)
DOWNLOAD = "actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333 # v8.0.2"
HEADER = "  hard-eng:\n    name: hard-eng\n"
CHECKS_HEADER = "  checks:\n    name: hard-eng-checks\n"
UPLOAD_STEP = f"""      - name: Keep the shard reports
        uses: {UPLOAD}
        with:
          name: hard-eng-shard-${{{{ matrix.shard }}}}
          path: {KEPT}
          retention-days: 1
          overwrite: true
          if-no-files-found: ignore
"""
GATE_JOB = (
    HEADER
    + "    needs: [checks, tests]\n    if: ${{ !cancelled() }}\n"
    + LINUX_HEADER
    + f"""    timeout-minutes: 5
    steps:
%s      - uses: {DOWNLOAD}
        with:
          pattern: hard-eng-shard-*
          merge-multiple: true
          path: {KEPT}
      - name: Merge the test shards
        env:
          CHECKS: ${{{{ needs.checks.result }}}}
          TESTS: ${{{{ needs.tests.result }}}}
"""
    + IMPACT_BASE
    + """          GH_TOKEN: ${{ github.token }}
        run: |
          if [ "$CHECKS" != success ] || [ "$TESTS" != success ]; then
            echo "checks: $CHECKS, tests: $TESTS"
            exit 1
          fi
          python3 .hooks/hard-eng.py check --base "$BASE_SHA" --shard merge
"""
)
SHARD_NOTE = (
    "CI shards not added: .github/workflows/hard-eng.yml is customised or split. "
    "Split its hard-eng job into the checks, tests and hard-eng jobs of Hard "
    "Eng's own workflow, or remove shards."
)
UNSPLIT_NOTE = (
    "CI shards not removed: .github/workflows/hard-eng.yml is customised. Join its "
    "checks, tests and hard-eng jobs into the one hard-eng job of Hard Eng's own "
    "workflow."
)


def split_runs(
    sizes: dict[str, int], count: int, again: frozenset[str] = frozenset()
) -> tuple[list[list[str]], list[list[str]]]:
    """The files of each shard, and the files that each shard runs a second time. The largest goes first, each to the lightest shard; a tie goes to the lowest. A second run never goes to the shard of its first run, so a file slower than its weight costs two shards one time each. A shard with no first run runs no tests: it takes the first run of one of its own second runs, else the smallest file of a shard with files to spare, and only when no shard has one it gives its second runs back."""
    parts: list[list[str]] = [[] for _ in range(count)]
    seconds: list[list[str]] = [[] for _ in range(count)]
    loads = [0] * count
    home: dict[str, int] = {}
    runs = [(-size, path, False) for path, size in sizes.items()]
    runs += [(-sizes[path], path, True) for path in again]
    for size, path, second in sorted(runs):
        others = [n for n in range(count) if not second or n != home[path]]
        lightest = min(others or [0], key=loads.__getitem__)
        if not second:
            home[path] = lightest
        (seconds if second else parts)[lightest].append(path)
        loads[lightest] -= size
    for number in range(count):
        if parts[number] or not seconds[number]:
            continue
        spare = [path for path in home if len(parts[home[path]]) > 1]
        if not spare:
            for path in seconds[number]:
                seconds[home[path]].append(path)
            seconds[number] = []
            continue
        given = min(spare, key=lambda path: (path not in seconds[number], sizes[path]))
        if given in seconds[number]:
            seconds[number].remove(given)
            seconds[home[given]].append(given)
        parts[home[given]].remove(given)
        parts[number].append(given)
        home[given] = number
    return [sorted(part) for part in parts], [sorted(part) for part in seconds]


def _load_shard_times(root: Path, group: Group, base: Path) -> dict[str, int]:
    candidates = [root / group["path"] / SHARD_TIMES_FILE]
    if base.resolve() != (root / group["path"]).resolve():
        candidates.append(base / SHARD_TIMES_FILE)
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if path is None:
        return {}
    raw: object = json.loads(path.read_text())
    if not isinstance(raw, dict):
        raise TypeError(
            f"{SHARD_TIMES_FILE} must map test paths to millisecond integers"
        )
    return {
        PurePosixPath(key).as_posix(): value
        for key, value in raw.items()
        if isinstance(key, str) and type(value) is int and value > 0
    }


def shard_weights(
    root: Path, group: Group, base: Path, sizes: dict[str, int]
) -> dict[str, int]:
    """Use committed deterministic millisecond weights when present; a file with no time weighs the 90th percentile of them."""
    return scaled_weights(_load_shard_times(root, group, base), sizes)


def second_run_files(
    root: Path,
    group: Group,
    gate: Gate,
    command: list[str],
    base: Path,
    sizes: dict[str, int],
) -> frozenset[str]:
    """The files of the split that CI runs again: the ones `rerun_behind_utc` picks, when it can narrow the command."""
    from project_files import keep
    from zone_rerun import changed_test_files, narrowed_command

    against = keep("references", ("freshness base",), lambda: (Path(), ""))[1]
    if not against:
        return frozenset()
    directory = root / group["path"]
    kind = gate.get("report", {}).get("type", "")
    again = changed_test_files(root, group, against, directory, kind)
    if (
        not again
        or narrowed_command(kind, command, again, directory, Path(os.devnull)) is None
    ):
        return frozenset()
    start, folder = base.resolve(), directory.resolve()
    return frozenset(
        name for name in sizes if os.path.relpath(start / name, folder) in again
    )


def scaled_weights(times: dict[str, int], sizes: dict[str, int]) -> dict[str, int]:
    if not times:
        return sizes
    known = {
        name: times[PurePosixPath(name).as_posix()]
        for name in sizes
        if PurePosixPath(name).as_posix() in times
    }
    if not known:
        return sizes
    ordered = sorted(known.values())
    slow = ordered[(SLOW_PERCENTILE * len(ordered) + 99) // 100 - 1]
    return {name: known.get(name, slow) for name in sizes}


def shard_times_command(root: Path, runs: list[Path]) -> int:
    """Rewrite the committed weights from the mean time of each file over the given runs; a file in no run keeps its weight, else it has none and is named."""
    from gate_config import parse_config
    from shard_times import measured_seconds

    config = parse_config(
        (root / "hard-eng.gates.json").read_text(), require_impact_review=False
    )
    found = [
        (group, gate)
        for group in config["packages"]
        for gate in group["checks"]
        if "shards" in gate
    ]
    if not found:
        raise ValueError(
            'No gate in hard-eng.gates.json holds "shards", so there are no weights to write.'
        )
    group, gate = found[0]
    base, sizes = discover_test_files(root, group, config["packages"])
    previous = _load_shard_times(root, group, base)
    taken = [measured_seconds(run, set(sizes), gate["report"]["tests"]) for run in runs]
    times: dict[str, int] = {}
    for name in sizes:
        seen = [run[name] for run in taken if name in run]
        if seen:
            times[name] = max(1, round(1000 * sum(seen) / len(seen)))
        elif name in previous:
            times[name] = previous[name]
    (root / group["path"] / SHARD_TIMES_FILE).write_text(
        json.dumps(dict(sorted(times.items())), indent=2) + "\n"
    )
    fresh = sum(any(name in run for run in taken) for name in times)
    print(
        f"Wrote {len(times)} weights to {SHARD_TIMES_FILE}: "
        f"{fresh} from the runs, {len(times) - fresh} kept, "
        f"{len(set(previous) - set(times))} removed.",
        flush=True,
    )
    if len(runs) == 1:
        print(
            "The times come from one run only, and runner speed differs a lot between "
            "runs; give shard-times the folders of three or more CI runs.",
            flush=True,
        )
    if missing := sorted(set(sizes) - set(times)):
        print(
            f"{len(missing)} test file(s) have no recorded time; "
            "give shard-times a CI run that ran them:",
            flush=True,
        )
        for name in missing:
            print(f"  {name}", flush=True)
    return 0


def discover_test_files(
    root: Path, group: Group, every: list[Group] | None = None
) -> tuple[Path, dict[str, int]]:
    """List pytest test files and byte sizes using only stdlib before pytest exists."""
    base, sizes, _ = discover_files(root, group, every)
    return base, sizes


def _code_uses_dart(path: Path) -> bool:
    text = path.read_text(errors="replace")
    if not DART_TEST_USAGE.search(text):
        return False
    lines = io.StringIO(text).readlines()
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    out: list[str] = []
    cursor = 0
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type in (tokenize.COMMENT, tokenize.FSTRING_MIDDLE) or (
                tok.type == tokenize.STRING and tok.string not in {"'dart'", '"dart"'}
            ):
                start = offsets[tok.start[0] - 1] + tok.start[1]
                end = offsets[tok.end[0] - 1] + tok.end[1]
                out.append(text[cursor:start])
                if tok.type == tokenize.STRING:
                    out.append('""')
                cursor = end
    except (tokenize.TokenError, IndentationError):
        return True
    out.append(text[cursor:])
    return bool(DART_TEST_USAGE.search("".join(out)))


def shard_needs_dart(
    root: Path,
    group: Group,
    gate: Gate,
    every: list[Group] | None = None,
    against: str = "",
) -> bool:
    """True when this shard's pytest files invoke Hard Eng's Dart helpers or mark `dart`; `against` is the base that the second run compares with."""
    if (
        gate.get("role") != "tests"
        or "pytest" not in gate["command"]
        or not (root / ".hooks/dart_declarations.pubspec.lock").is_file()
    ):
        return False
    base, sizes, ambiguous = discover_files(root, group, every)
    if not sizes:
        return False
    part = gate.get("part")
    count = gate.get("shards")
    if (
        not ambiguous
        and isinstance(part, str)
        and part.isdecimal()
        and isinstance(count, int)
    ):
        from project_files import KEPT, keeping

        with keeping("references"):
            if against:
                KEPT["references"][("freshness base",)] = (root, against)
            again = second_run_files(root, group, gate, gate["command"], base, sizes)
        weights = shard_weights(root, group, base, sizes)
        first, second = (
            lists[int(part) - 1] for lists in split_runs(weights, count, again)
        )
        names = [*first, *second]
    else:
        names = sorted(sizes)
    return any(_code_uses_dart(base / name) for name in names)


def require_pytest(groups: list[Group]) -> None:
    for group in groups:
        if sum("shards" in gate for gate in group["checks"]) > 1:
            raise ValueError(
                f'{group["path"]}: only one gate of a package can hold "shards". '
                'Remove "shards" from all but one tests gate in hard-eng.gates.json.'
            )
        for gate in group["checks"]:
            direct = (
                gate.get("report", {}).get("type") == "python-tests"
                and "pytest" in gate["command"]
            )
            if "shards" in gate and not direct:
                raise ValueError(
                    f"{group['path']}/{gate['name']}: shards split pytest suites only, "
                    "and the command must run pytest directly. "
                    'Remove "shards" from this gate in hard-eng.gates.json.'
                )


def pick(
    groups: list[Group], keep: Callable[[Group, Gate], Gate | None]
) -> list[Group]:
    """Groups holding only the gates `keep` returns; a group left with none is dropped."""
    chosen = [
        (group, [keep(group, gate) for gate in group["checks"]]) for group in groups
    ]
    return [
        {**group, "checks": [gate for gate in gates if gate is not None]}
        for group, gates in chosen
        if any(gate is not None for gate in gates)
    ]


def shard_groups(groups: list[Group], shard: str) -> list[Group]:
    """The groups of one `check --shard` run; a kept tests gate carries its part."""
    require_pytest(groups)
    if shard == "rest":
        return pick(groups, lambda _group, gate: None if "shards" in gate else gate)
    if shard == "merge":
        return pick(
            groups,
            lambda _group, gate: {**gate, "part": shard} if "shards" in gate else None,
        )
    number = int(shard)
    homes = [
        PurePosixPath(group["path"])
        for group in groups
        if any(gate.get("shards", 0) >= number for gate in group["checks"])
    ]

    def keep(group: Group, gate: Gate) -> Gate | None:
        if gate.get("shards", 0) >= number:
            return {**gate, "part": shard}
        above = any(PurePosixPath(group["path"]) in (p, *p.parents) for p in homes)
        return gate if above and gate.get("role") == "lockfiles" else None

    return pick(groups, keep)


def leave_mark(root: Path, part: str, name: str, text: str) -> None:
    """Write one file in the folder that the job of this part sends to the join."""
    folder = root / KEPT / part
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text)


def mark_shard(root: Path, part: str, proven: bool) -> None:
    """Leave one file in the folder of a numbered shard, so that its upload is never empty."""
    if part.isdecimal():
        leave_mark(root, part, PROVEN if proven else RAN, "ok\n")


def proven_shard(root: Path) -> bool:
    """A numbered shard whose own job proved this tree elsewhere covers the gate job."""
    found = sorted((root / KEPT).glob(f"*/{PROVEN}"))
    if found:
        print(
            f"Shard {found[0].parent.name} proved this tree in its own job; "
            "not merging the shard reports.",
            flush=True,
        )
    return bool(found)


def shard_folder(root: Path, part: str, group: Group) -> Path:
    return root / KEPT / part / group["path"]


def named_path(directory: Path, arguments: list[str]) -> str | None:
    """The first argument that names a test folder or a Python file."""
    for argument in arguments:
        named = directory / argument.split("::")[0]
        if not argument.startswith("-") and (
            named.is_dir() or (named.is_file() and named.suffix == ".py")
        ):
            return argument
    return None


def require_no_path(root: Path, group: Group, gate: Gate, command: list[str]) -> None:
    name, addopts = pytest_addopts(root / group["path"])
    for arguments, subject, place in (
        (runner_arguments(command), "the command", "the command"),
        (addopts, f"addopts in {name}", "addopts"),
    ):
        if argument := named_path(root / group["path"], arguments):
            raise ValueError(
                f"{group['path']}/{gate['name']}: {subject} names the path "
                f'"{argument}", so every shard would run it whole. Remove the path '
                f"from {place} and list it in testpaths in the pytest settings. "
                "If it is the value of an option, write it as --option=value "
                "(for example --cov=src)."
            )


def moved_option(arguments: list[str]) -> tuple[str, str] | None:
    """The first option that moves the pytest or coverage.py settings, as the refusal names it, with its step."""
    for index, argument in enumerate(arguments):
        name = "-c" if SHORT_CONFIG.match(argument) else argument.partition("=")[0]
        if name in MOVED_OPTIONS:
            return name, MOVED_OPTIONS[name]
        override = override_given(arguments, index)
        if override and override[1].partition("=")[0] == "addopts":
            return f"{override[0]} addopts", OVERRIDE_STEP
    return None


def require_default_settings(
    root: Path, group: Group, gate: Gate, command: list[str], variables: bool = True
) -> None:
    """Refuse each option, and each variable when asked, that moves a settings file the shard merge reads."""
    prefix = f"{group['path']}/{gate['name']}: "
    name, addopts = pytest_addopts(root / group["path"])
    gives = [
        (f"the environment sets {variable}", step)
        for variable, step in MOVED_VARIABLES.items()
        if variables and os.environ.get(variable)
    ]
    for arguments, place in (
        (runner_arguments(command), "the tests command"),
        (addopts, f"addopts in {name}"),
    ):
        if option := moved_option(arguments):
            gives.append((f"{place} gives {option[0]}", option[1]))
    if gives:
        what, step = gives[0]
        raise ValueError(
            f"{prefix}{what}, which moves the pytest or coverage.py settings. "
            "The shard merge reads the settings only from the tests command and "
            "from the files that pytest and coverage.py read with no option. "
            f'{step} Or remove "shards" from this gate in hard-eng.gates.json.'
        )


def collected(
    root: Path, group: Group, gate: Gate, command: list[str], timeout: float
) -> tuple[Path, dict[str, int]]:
    """The folder pytest reports from and the size of each file the gate command collects."""
    parallel = any(
        argument.startswith(("-n", "--numprocesses"))
        for argument in runner_arguments(command)
    )
    listing = [
        *command,
        "--collect-only",
        "--verbosity=-2",
        *(["-n", "0"] if parallel else []),
    ]
    directory = root / group["path"]
    from project_files import SANDBOX_UV_TOOLS

    environment = None
    if listing[:1] == ["uvx"] or SANDBOX_UV_TOOLS in os.environ:
        from tool_setup import command_uv_env

        environment = command_uv_env(listing, directory=directory)
    result = run_in_group(
        listing,
        cwd=directory,
        env=environment,
        timeout=timeout,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    names = COLLECTED_FILE.findall(result.stdout)
    bases = reporting_bases(root / group["path"], names)
    if (
        result.returncode not in (0, 5)
        or not bases
        or (not names and not result.returncode)
    ):
        note = ""
        if environment and "UV_TOOL_DIR" in environment:
            from sandbox_uv_cache import cache_failure_note

            note = cache_failure_note(listing, directory, environment, result.stdout)
        raise ValueError(
            f"{group['path']}/{gate['name']}: pytest could not list the tests of this "
            "shard, so the shard did not start. Run the tests command with "
            "--collect-only --verbosity=-2 to see the cause.\n" + result.stdout + note
        )
    return bases[0], {name: (bases[0] / name).stat().st_size for name in names}


def option_value(arguments: list[str], option: str) -> str | None:
    """The last value of an option that the arguments give as --option=value or as two items."""
    found = None
    for index, argument in enumerate(arguments):
        if argument.startswith(option + "="):
            found = argument.partition("=")[2]
        elif argument == option and index + 1 < len(arguments):
            found = arguments[index + 1]
    return found


def uses_coverage(directory: Path, command: list[str]) -> bool:
    """pytest-cov takes every --cov option, so one in the command or in pytest's addopts shows it runs."""
    arguments = [*pytest_addopts(directory)[1], *runner_arguments(command)]
    return any(argument.startswith("--cov") for argument in arguments)


def part_command(
    root: Path,
    group: Group,
    gate: Gate,
    command: list[str],
    coverage: Path | None,
    timeout: float,
) -> tuple[list[str], Path | None]:
    """The command of one shard: the gate command and the files of that shard."""
    require_default_settings(root, group, gate, command)
    if gate["part"] == "merge":
        merge_reports(root, group, gate, command)
        return [], coverage
    require_no_path(root, group, gate, command)
    base, sizes = discovered_files(root, group, command) or collected(
        root, group, gate, command, timeout
    )
    repeated = second_run_files(root, group, gate, command, base, sizes)
    weights = shard_weights(root, group, base, sizes)
    parts, seconds = split_runs(weights, gate["shards"], repeated)
    key = (str(root), group["path"], gate["name"])
    here, folder = base.resolve(), (root / group["path"]).resolve()
    SECOND_RUNS[key] = [
        os.path.relpath(here / name, folder) for name in seconds[int(gate["part"]) - 1]
    ]
    ASSIGNED[key] = (
        base,
        {name: str(number) for number, part in enumerate(parts, 1) for name in part},
    )
    names = parts[int(gate["part"]) - 1]
    folder = shard_folder(root, gate["part"], group)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "shard-files.txt").write_text("".join(f"{name}\n" for name in names))
    for name in (gate["report"]["tests"], gate["report"]["coverage"]):
        (root / group["path"] / name).unlink(missing_ok=True)
    held = (
        ["--cov-fail-under=0"] if uses_coverage(root / group["path"], command) else []
    )
    return (
        [*command, *held, *(str(base / name) for name in names)] if names else []
    ), None


def keep_reports(root: Path, group: Group, gate: Gate) -> None:
    """Move the reports of a numbered shard beside its file list, away from the normal paths."""
    if not gate["part"].isdecimal():
        return
    folder = shard_folder(root, gate["part"], group)
    for name in (gate["report"]["tests"], gate["report"]["coverage"]):
        source = root / group["path"] / name
        if source.is_file():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            source.replace(folder / name)


type Entry = dict[str, list[int] | list[list[int]]]


def lines(entries: list[Entry], key: str) -> set[int]:
    return {n for entry in entries for n in cast(list[int], entry.get(key, []))}


def pairs(entries: list[Entry], key: str) -> set[tuple[int, int]]:
    return {
        (start, end)
        for entry in entries
        for start, end in cast(list[list[int]], entry.get(key, []))
    }


def merge_file(entries: list[Entry]) -> dict[str, object]:
    """Lines and branches that ran in any shard count as run."""
    run = lines(entries, "executed_lines")
    missed = lines(entries, "missing_lines") - run
    excluded = lines(entries, "excluded_lines")
    taken = pairs(entries, "executed_branches")
    untaken = pairs(entries, "missing_branches") - taken
    return {
        "executed_lines": sorted(run),
        "missing_lines": sorted(missed),
        "excluded_lines": sorted(excluded),
        "executed_branches": [list(pair) for pair in sorted(taken)],
        "missing_branches": [list(pair) for pair in sorted(untaken)],
        "summary": {
            "covered_lines": len(run),
            "num_statements": len(run | missed),
            "missing_lines": len(missed),
            "excluded_lines": len(excluded),
            "num_branches": len(taken | untaken),
            "covered_branches": len(taken),
            "missing_branches": len(untaken),
        },
    }


def merge_coverage(reports: list[dict[str, object]]) -> dict[str, object]:
    """One coverage report from the shard reports; a file only some shards list comes from them."""
    seen: dict[str, list[Entry]] = {}
    for report in reports:
        for name, entry in cast(dict[str, Entry], report["files"]).items():
            seen.setdefault(name, []).append(entry)
    meta = reports[0].get("meta") if reports else None
    return {"meta": meta, "files": {n: merge_file(e) for n, e in seen.items()}}


def merge_junit(paths: list[Path], target: Path) -> None:
    merged = ET.Element("testsuites")
    for path in paths:
        part = junit_root(path)
        merged.extend([part] if part.tag == "testsuite" else list(part))
    ET.ElementTree(merged).write(target, encoding="utf-8", xml_declaration=True)


def coverage_settings(directory: Path) -> tuple[str, float, int] | None:
    """The file coverage.py reads, with its fail_under and precision."""
    found = coverage_file(directory)
    if found is None:
        return None
    report = found[1]("report") or {}
    return (
        found[0],
        float(str(report.get("fail_under", 0))),
        int(str(report.get("precision", 0))),
    )


def coverage_minimum(directory: Path, command: list[str]) -> tuple[float, str, int]:
    """The minimum, the place that sets it and the precision; the command beats pytest's addopts, then coverage's file."""
    settings = coverage_settings(directory)
    precision = settings[2] if settings else 0
    name, addopts = pytest_addopts(directory)
    for arguments, place in (
        (runner_arguments(command), "the tests command"),
        (addopts, name),
    ):
        given = option_value(arguments, "--cov-fail-under")
        if given is not None:
            return float(given), f"--cov-fail-under in {place}", precision
    if settings and settings[1]:
        return settings[1], f"fail_under in {settings[0]}", precision
    return 0.0, "", precision


def merged_total(report: dict[str, object]) -> float:
    """The total percent that coverage.py reports: lines and branches over statements and branches."""
    summaries = [
        cast(dict[str, int], entry["summary"])
        for entry in cast(dict[str, dict[str, object]], report["files"]).values()
    ]
    covered = sum(s["covered_lines"] + s.get("covered_branches", 0) for s in summaries)
    count = sum(s["num_statements"] + s.get("num_branches", 0) for s in summaries)
    return 100.0 * covered / count if count else 100.0


def reports_release(report: dict[str, object]) -> str | None:
    """The coverage.py release that wrote a report, when it says."""
    meta = report.get("meta")
    version = meta.get("version") if isinstance(meta, dict) else None
    return version if isinstance(version, str) else None


def effective_precision(minimum: float, precision: int, release: str | None) -> int:
    """The decimal places that coverage.py judges with: from 7.17.1 at least those of the minimum."""
    found = RELEASE.match(release or "")
    if not found or tuple(map(int, found.groups())) < MINIMUM_DECIMALS_FROM:
        return precision
    if minimum == int(minimum):
        return precision
    exponent = Decimal(str(minimum)).as_tuple().exponent
    return max(precision, -int(exponent))


def below_minimum(
    total: float, minimum: float, precision: int, release: str | None
) -> bool:
    """The rule of coverage.py's should_fail_under for the release: a minimum of 100 needs exactly 100."""
    if minimum == 100.0 and total != 100.0:
        return True
    return round(total, effective_precision(minimum, precision, release)) < minimum


def shown(total: float, precision: int) -> str:
    """The total as coverage.py prints it: never 0 or 100 unless the total is exactly that."""
    near = 1.0 / 10**precision
    if 0 < total < near:
        total = near
    elif 100.0 - near < total < 100:
        total = 100.0 - near
    return f"{round(total, precision):.{precision}f}"


def merge_reports(root: Path, group: Group, gate: Gate, command: list[str]) -> None:
    """Write the merged test and coverage reports of shards 1 to N at the gate's report paths."""
    report, count = gate["report"], gate["shards"]
    tests: list[Path] = []
    coverage: list[dict[str, object]] = []
    lists: list[list[str]] = []
    for number in range(1, count + 1):
        folder = shard_folder(root, str(number), group)
        listed = folder / "shard-files.txt"
        kept = [folder / report["tests"], folder / report["coverage"]]
        empty = listed.is_file() and not listed.read_text().strip()
        if not listed.is_file() or not (empty or all(path.is_file() for path in kept)):
            raise ValueError(
                f"Shard {number} of {count} for {group['path']}/{gate['name']} sent no "
                f"reports. List shards 1 to {count} in the tests job of "
                ".github/workflows/hard-eng.yml (setup writes it), then rerun all jobs of the workflow."
            )
        if not empty:
            lists.append(listed.read_text().splitlines())
            tests.append(kept[0])
            coverage.append(json.loads(kept[1].read_text()))
    directory = root / group["path"]
    merge_junit(tests, directory / report["tests"])
    names = [name for part in lists for name in part]
    base = next(iter(reporting_bases(directory, names)), root)
    if stored := _load_shard_times(root, group, base):
        from shard_times import name_slow_files

        name_slow_files(stored, lists, directory / report["tests"])
    merged = merge_coverage(coverage)
    (directory / report["coverage"]).write_text(json.dumps(merged))
    minimum, origin, precision = coverage_minimum(directory, command)
    total = merged_total(merged)
    release = reports_release(merged)
    if below_minimum(total, minimum, precision, release):
        digits = effective_precision(minimum, precision, release)
        raise ValueError(
            f"{group['path']}/{gate['name']}: the merged coverage total is "
            f"{shown(total, digits)}%, below the minimum of {minimum:g}% that "
            f"{origin} sets. Add tests, or lower that minimum."
        )


def without_record(text: str) -> str:
    """A shard job runs no cached gate, so it neither restores nor saves the record of passed gates."""
    for step in (RECORD_STEP, SAVE_STEP, SHARE_STEP):
        if (start := text.find(step)) >= 0:
            text = text[:start] + text[step_end(text, start + len(step)) :]
    return text


def step_end(text: str, start: int) -> int:
    """Where the step whose lines begin at `start` ends: the first line with less indent, or the end of the text."""
    found = STEP_END.search(text, start)
    return found.start() if found else len(text)


def proof_step(upload: str = UPLOAD) -> str:
    """The step of the checks job that sends the proof of the judged rules."""
    step = UPLOAD_STEP.replace("${{ matrix.shard }}", "rest")
    return step.replace(UPLOAD, upload)


def split_job(
    content: str,
    numbers: str,
    upload: str = UPLOAD,
    download: str = DOWNLOAD,
    *,
    proof: bool = True,
) -> str | None:
    """The one-job workflow as checks, one tests job per shard and the gate job, with these artifact pins in the steps written here; without `proof`, the form of an older release, whose checks job sends no proof; None when it is not the generated one-job form."""
    names = JOB_NAME.findall(content.partition("\njobs:\n")[2])
    start, checkout = content.find(HEADER), CHECKOUT.search(content)
    if (
        names != ["hard-eng"]
        or start < 0
        or checkout is None
        or len(CHECK_LINE.findall(content)) != 2
        or "\n    env:\n" not in content
    ):
        return None
    rest = content[start + len(HEADER) :].rstrip("\n") + "\n"
    checks = CHECK_LINE.sub(lambda match: match[1] + " --shard rest", rest)
    checks = IMPACT_LINE.sub(lambda match: match[1] + " --shard rest", checks)
    if proof:
        ran, report, after = checks.partition(FALLOW_STEP)
        checks = ran + proof_step(upload) + report + after
    from ci_mise_cache import strip_shard_seed

    tests = strip_shard_seed(
        without_record(
            CHECK_LINE.sub(lambda match: match[1] + ' --shard "$SHARD"', rest)
        )
    )
    tests = IMPACT_LINE.sub(lambda match: match[1] + ' --shard "$SHARD"', tests)
    tests = tests.replace(
        "    env:\n", "    env:\n      SHARD: ${{ matrix.shard }}\n", 1
    )
    return (
        content[:start]
        + CHECKS_HEADER
        + checks
        + "\n  tests:\n    name: hard-eng-tests ${{ matrix.shard }}\n"
        + f"    strategy:\n      fail-fast: false\n      matrix:\n        shard: [{numbers}]\n"
        + tests
        + UPLOAD_STEP.replace(UPLOAD, upload)
        + "\n"
        + GATE_JOB.replace(DOWNLOAD, download) % checkout[0]
    )


def add_fallow_report(template: str, content: str) -> str:
    """Add the failure-only Fallow report upload that the template ends with, to a generated one-job or split workflow that lacks it."""
    start = template.find(FALLOW_STEP)
    if start < 0 or "hard-eng-fallow-report" in content:
        return content
    step = template[start:]
    names = JOB_NAME.findall(content.partition("\njobs:\n")[2])
    last = content.rstrip("\n").rpartition("\n")[2]
    if names == ["hard-eng"] and last.endswith('check --base "$BASE_SHA"'):
        return content.rstrip("\n") + "\n" + step
    if names != ["checks", "tests", "hard-eng"]:
        return content
    checks, _, rest = content.partition("\n  tests:\n")
    ran = (checks.rstrip("\n") + "\n").removesuffix(proof_step())
    if not ran.rstrip("\n").endswith("--shard rest"):
        return content
    upload = "      - name: Keep the shard reports\n"
    return (
        checks.rstrip("\n")
        + "\n"
        + step
        + "\n  tests:\n"
        + rest.replace(upload, step + upload, 1)
    )


def _migrate_split_impact(content: str) -> str:
    head, found, rest = content.partition("\n  checks:\n")
    if not found or "\n  tests:\n" not in rest:
        return content
    checks, sep, tail = rest.partition("\n  tests:\n")
    tests, gate_sep, gate_job = tail.partition("\n  hard-eng:\n")
    if SHARD_REST_FLAG.search(checks):
        checks = IMPACT_LINE.sub(r"\1 --shard rest", checks)
    if SHARD_VAR_FLAG.search(tests):
        tests = IMPACT_LINE.sub(r'\1 --shard "$SHARD"', tests)
    return head + found + checks + sep + tests + gate_sep + gate_job


def one_job(content: str) -> str:
    """The one-job workflow back from the generated split form; any other workflow is unchanged."""
    from action_pins import other_artifact_pins, without_step

    normalized = without_step(_migrate_split_impact(content), proof_step(), UPLOAD)
    shards = SHARD_LIST.search(normalized)
    head, found, rest = normalized.partition(CHECKS_HEADER)
    if shards is None or not found:
        return content
    body = rest.partition("\n  tests:\n")[0].replace(" --shard rest", "")
    restored = head + HEADER + body
    numbers = normalized[shards.end(1) : shards.end() - 1]
    split = split_job(restored, numbers, proof=False)
    if split and split != normalized:
        pins = other_artifact_pins(split, normalized)
        split = split_job(restored, numbers, **pins, proof=False)
    return restored if split == normalized else content


def shard_count(config: GateConfig) -> int:
    """The most shards that any package gate asks for; 0 when none shards."""
    counts = [
        gate["shards"]
        for group in config.get("packages", [])
        for gate in group.get("checks", [])
        if isinstance(gate.get("shards"), int)
    ]
    return max(counts, default=0)


def split_test_shards(config: GateConfig, content: str) -> str:
    """The one-job workflow as checks, one tests job per shard and the required hard-eng job."""
    count = shard_count(config)
    if not count:
        restored = one_job(content)
        if restored == content and CHECKS_HEADER in content:
            print(UNSPLIT_NOTE, file=sys.stderr)
        return restored
    require_pytest(config["packages"])
    numbers = ", ".join(str(number) for number in range(1, count + 1))
    names = JOB_NAME.findall(content.partition("\njobs:\n")[2])
    if names == ["checks", "tests", "hard-eng"]:
        updated = _migrate_split_impact(content)
        return SHARD_LIST.sub(lambda match: match[1] + numbers + "]", updated)
    split = split_job(content, numbers)
    if split is None:
        print(SHARD_NOTE, file=sys.stderr)
        return content
    return split


def shard_command(
    root: Path,
    group: Group,
    gate: Gate,
    command: list[str],
    coverage: Path | None,
    timeout: float,
) -> tuple[list[str], Path | None]:
    """A shard gate runs its own files and skips the coverage minimum; an unsplit sharded gate checks its settings."""
    if gate.get("part"):
        return part_command(root, group, gate, command, coverage, timeout)
    require_default_settings(root, group, gate, command, variables=False)
    require_no_path(root, group, gate, command)
    return command, coverage
