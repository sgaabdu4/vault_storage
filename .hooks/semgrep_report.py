"""The checks of a Semgrep report. A scan that ran out of time on named files runs again on those files; a file fails the gate only when no scan analysed it in full."""

import json
import re
from pathlib import Path
from typing import IO, TYPE_CHECKING, TextIO, TypedDict

from gate_config import nonproduction_source
from generated_marks import generated_sources
from source_scan import code_step, code_without_comments

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from gate_config import Gate, Group

    Run = Callable[
        [Group, Gate, list[str], Path, float, IO[str] | None, IO[str]],
        subprocess.CompletedProcess[bytes],
    ]

Place = TypedDict("Place", {"line": int, "col": int})
Span = TypedDict("Span", {"path": str, "start": Place, "end": Place})

SCANS = 3
BREAK = r"\s*"
NEEDED_BREAK = r"\s+"
FRAME = r"(?:setImmediate|requestAnimationFrame|requestIdleCallback|queueMicrotask)"
JS_SUFFIXES = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
JS_FORMS = re.compile(
    "|".join(
        [
            rf"(?<![\w$.]){FRAME}{BREAK}\(",
            rf"(?<![\w$])(?:window|globalThis|self|global){BREAK}\.{BREAK}{FRAME}{BREAK}\(",
            rf"(?<![\w$.])process{BREAK}\.{BREAK}nextTick(?![\w$])",
            rf"(?<![\w$.])Promise{BREAK}\.{BREAK}resolve{BREAK}\({BREAK}\){BREAK}\.{BREAK}then(?![\w$])",
            rf"(?<![\w$.])await{NEEDED_BREAK}Promise{BREAK}\.{BREAK}resolve{BREAK}\({BREAK}\)",
            rf"(?<![\w$.])await{NEEDED_BREAK}null(?![\w$])",
        ]
    ),
    re.DOTALL,
)
JS_TIMEOUT = re.compile(
    rf"(?<![\w$.])(?:(?:window|globalThis|self|global){BREAK}\.{BREAK})?setTimeout{BREAK}\(",
    re.DOTALL,
)
PROMISE_TIMER_ESM = re.compile(
    r"import\s*(?:[A-Za-z_$][\w$]*\s*,\s*)?\{([^}]*)\}\s*from\s*[\"'](?:node:)?timers/promises[\"']",
    re.DOTALL,
)
PROMISE_TIMER_CJS = re.compile(
    r"^(?:const|let|var)\s*\{([^}]*)\}\s*=\s*require\s*\(\s*[\"'](?:node:)?timers/promises[\"']\s*\)",
    re.DOTALL | re.MULTILINE,
)
PROMISE_TIMER_ESM_BINDING = re.compile(
    r"(?<![\w$])setTimeout(?:\s+as\s+([A-Za-z_$][\w$]*))?(?![\w$])"
)
PROMISE_TIMER_CJS_BINDING = re.compile(
    r"(?<![\w$])setTimeout(?:\s*:\s*([A-Za-z_$][\w$]*))?(?![\w$])"
)
SHORT_NUMBER = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)")
GENERIC = r"(?:<[^()]*>)?"
DART_FORMS = re.compile(
    "|".join(
        [
            rf"(?<![\w$.])scheduleMicrotask{BREAK}\(",
            rf"(?<![\w$.])Timer{BREAK}\.{BREAK}run(?![\w$])",
            rf"(?<![\w$.])Future{BREAK}{GENERIC}{BREAK}\(",
            rf"(?<![\w$.])Future{BREAK}{GENERIC}{BREAK}\.{BREAK}microtask(?![\w$])",
            rf"(?<![\w$.])await{NEEDED_BREAK}null(?![\w$])",
        ]
    ),
    re.DOTALL,
)
DART_DELAY = re.compile(
    rf"(?<![\w$.])(?:Future{BREAK}{GENERIC}{BREAK}\.{BREAK}delayed|Timer){BREAK}\(",
    re.DOTALL,
)
SHORT_DURATION = re.compile(
    r"(?:const\s+)?Duration\s*(?:\.\s*zero|\(\s*\)|\(\s*(?:milliseconds|microseconds)\s*:\s*(?:\d|1[0-6])\s*\))"
)
CLOSERS = {"(": ")", "[": "]", "{": "}"}
CONTEXT_LINES = 3


def call_arguments(text: str, start: int, suffix: str) -> list[str] | None:
    """The top-level arguments of the call whose text begins after its open bracket, or None when the text ends first."""
    arguments: list[str] = []
    depth, begin, index = 0, start, start
    templates: list[int] = []
    while index < len(text):
        char = text[index]
        if (end := code_step(text, index, suffix, templates)) is not None:
            index = end
            continue
        if char in CLOSERS:
            depth += 1
        elif char in CLOSERS.values():
            if depth == 0 and not templates:
                arguments.append(text[begin:index])
                return arguments
            depth -= 1
        elif char == "," and depth == 0 and not templates:
            arguments.append(text[begin:index])
            begin = index + 1
        index += 1
    return None


def promise_timer_names(source: str) -> set[str]:
    names: set[str] = set()
    for pattern, binding in (
        (PROMISE_TIMER_ESM, PROMISE_TIMER_ESM_BINDING),
        (PROMISE_TIMER_CJS, PROMISE_TIMER_CJS_BINDING),
    ):
        for block in pattern.findall(source):
            for match in binding.finditer(block):
                names.add(match[1] or "setTimeout")
    return names


def short_javascript_delay(arguments: list[str] | None) -> bool:
    if arguments is None or len(arguments) < 2:
        return True
    delay = arguments[1].strip()
    return bool(SHORT_NUMBER.fullmatch(delay)) and float(delay) < 17


def short_promise_delay(arguments: list[str] | None) -> bool:
    if arguments is None or not arguments:
        return True
    delay = arguments[0].strip()
    if delay in {"", "undefined"}:
        return True
    return bool(SHORT_NUMBER.fullmatch(delay)) and float(delay) < 17


def short_dart_delay(arguments: list[str] | None) -> bool:
    return arguments is None or bool(SHORT_DURATION.fullmatch(arguments[0].strip()))


def hidden_js_timeout(text: str, suffix: str, promise_names: set[str]) -> str | None:
    for call in JS_TIMEOUT.finditer(text):
        unqualified = "." not in call[0]
        checker = (
            short_promise_delay
            if unqualified and "setTimeout" in promise_names
            else short_javascript_delay
        )
        if checker(call_arguments(text, call.end(), suffix)):
            return " ".join(call[0].split())
    for name in sorted(promise_names - {"setTimeout"}):
        alias_calls = re.compile(rf"(?<![\w$.]){re.escape(name)}{BREAK}\(", re.DOTALL)
        for call in alias_calls.finditer(text):
            if short_promise_delay(call_arguments(text, call.end(), suffix)):
                return " ".join(call[0].split())
    return None


def hidden_deferral(text: str, suffix: str, file_text: str | None = None) -> str | None:
    """The first zero-delay or next-frame call that the text holds, as the text spells it."""
    dart = suffix == ".dart"
    forms = DART_FORMS if dart else JS_FORMS
    cleaned = code_without_comments(text, suffix)
    if found := forms.search(cleaned):
        return " ".join(found[0].split())
    if dart:
        for call in DART_DELAY.finditer(cleaned):
            if short_dart_delay(call_arguments(cleaned, call.end(), suffix)):
                return " ".join(call[0].split())
        return None
    full = cleaned if file_text is None else code_without_comments(file_text, suffix)
    return hidden_js_timeout(cleaned, suffix, promise_timer_names(full))


def span_text(lines: list[str], span: Span) -> str:
    """The unread lines with 3 lines around them: a call can start before the gap and end after it."""
    first = max(span["start"]["line"] - 1 - CONTEXT_LINES, 0)
    return "\n".join(lines[first : span["end"]["line"] + CONTEXT_LINES])


def refuse_hidden_deferrals(spans: list[Span], root: Path) -> None:
    """HE-HOT-PATH: a zero-delay or next-frame call in a part Semgrep could not read fails like one it read."""
    judged = [
        span
        for span in spans
        if Path(span["path"]).suffix in {*JS_SUFFIXES, ".dart"}
        and not span["path"].startswith(".agents/")
        and not nonproduction_source(Path(span["path"]))
    ]
    names = sorted({span["path"] for span in judged})
    generated = generated_sources(root, names) if names else set()
    found = []
    for span in judged:
        name = span["path"]
        if name in generated:
            continue
        lines = (root / name).read_text(errors="replace").splitlines()
        full = "\n".join(lines)
        if form := hidden_deferral(span_text(lines, span), Path(name).suffix, full):
            found.append(f"{name}:{span['start']['line']} ({form})")
    if found:
        raise ValueError(
            "HE-HOT-PATH: Semgrep could not read this code, and it holds a zero-delay or next-frame call: "
            + "; ".join(found)
            + ". Change that code until Semgrep reads it, then fix the call at its cause: run the work from the event, listener or animation that owns it."
        )


def require_parsed(errors: list[dict[str, object]], root: Path | None = None) -> None:
    """Fail on scan errors except files Semgrep parsed only in part; print those gaps, and fail on a timer call inside one."""
    spans = [
        kind[1]
        for kind in (error.get("type") for error in errors)
        if isinstance(kind, list) and kind[0] == "PartialParsing"
    ]
    if len(spans) != len(errors):
        raise ValueError(f"Semgrep reports scan errors: {str(errors)[:1000]}")
    for span in (span for gaps in spans for span in gaps):
        print(f"Semgrep partly scanned {span['path']}:{span['start']['line']}")
    if root is not None:
        refuse_hidden_deferrals([span for gaps in spans for span in gaps], root)


def named(entries: list[object]) -> list[str]:
    """The file that each timeout entry names; an empty name for an entry that names none."""
    return [
        path
        if isinstance(entry, dict)
        and isinstance(location := entry.get("location"), dict)
        and isinstance(path := location.get("path"), str)
        else ""
        for entry in entries
    ]


def semgrep_complete(
    path: Path, directory: Path | None = None
) -> tuple[set[str], list[object]]:
    """The files that this Semgrep report scanned and its entries for the files that it ran out of time on. Any other fault in the report raises ValueError."""
    try:
        report = json.loads(path.read_text())
        if results := report["results"]:
            raise ValueError(
                f"Semgrep reports {len(results)} findings; fix each as its message says: "
                + "; ".join(
                    f"{item['path']}:{item['start']['line']} {item['extra']['message']}"
                    for item in results[:30]
                )
            )
        require_parsed(report["errors"], directory)
        if report["skipped_rules"] != [] or report["paths"].get("skipped", []) != []:
            raise ValueError("Semgrep reports skipped analysis")
        scanned, timing = report["paths"]["scanned"], report["time"]
        for values in (scanned, timing["rules"]):
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(value, str) and value.strip() for value in values)
            ):
                raise ValueError(
                    "Semgrep requires scanned files and executed rules (--time)"
                )
        targets = timing["targets"]
        if not isinstance(targets, list) or {t["path"] for t in targets} != set(
            scanned
        ):
            raise ValueError("Semgrep timing scope does not match scanned files")
        sizes = [target["num_bytes"] for target in targets]
        if not all(type(size) is int and size >= 0 for size in sizes) or not sum(sizes):
            raise ValueError("Semgrep report contains no source content")
        if not isinstance(timeouts := timing.get("fixpoint_timeouts", []), list):
            raise TypeError
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError(
            "Semgrep report is incomplete or malformed; use --time"
        ) from error
    return set(scanned), timeouts


def scan_times(path: Path, *, strict: bool = False) -> dict[str, float]:
    """The seconds that Semgrep spent on each file, from the timing targets of its report: a retry keeps the first scan's targets."""
    files: dict[str, float] = {}
    # Semgrep lists a file one time for each pass over it.
    for target in json.loads(path.read_text())["time"]["targets"]:
        if isinstance(spent := target.get("run_time"), int | float):
            try:
                files[target["path"]] = files.get(target["path"], 0.0) + float(spent)
            except OverflowError:
                if strict:
                    raise
                files[target["path"]] = spent
    return files


def validate_semgrep(path: Path, directory: Path | None = None) -> None:
    if not (timeouts := semgrep_complete(path, directory)[1]):
        return
    if not (names := sorted({name for name in named(timeouts) if name})):
        raise ValueError(
            "Semgrep ran out of time and named no file. The usual cause is machine load, "
            "so run the same check again"
        )
    from gate_cache import failed_on_time_outs

    failed_on_time_outs()
    times = scan_times(path)
    listed = ", ".join(
        f"{name} ({times[name]:.1f} s in the first scan)" if name in times else name
        for name in names
    )
    raise ValueError(
        f"Semgrep ran out of time on {listed}. Semgrep stops the analysis of a function "
        "after a fixed time, so machine load is the usual cause: run the same check "
        "again when the machine is less busy. A file that also runs out of time on an "
        "idle machine may hold big tables of text constants; move them to a data module"
    )


def drop_timeouts(path: Path, names: set[str]) -> None:
    report = json.loads(path.read_text())
    entries = report["time"]["fixpoint_timeouts"]
    report["time"]["fixpoint_timeouts"] = [
        entry
        for entry, name in zip(entries, named(entries), strict=True)
        if name not in names
    ]
    path.write_text(json.dumps(report))


def timed_out(path: Path, directory: Path) -> set[str] | None:
    """The files that the scan behind this report ran out of time on, less each file with a stored clean result for its bytes under the same rules: that file leaves the report's timeouts, and a line names it. None when no file is left, or one more scan cannot settle it: the report has any other fault, or a timeout names no file."""
    from gate_cache import reused

    try:
        entries = semgrep_complete(path, directory)[1]
    except (OSError, ValueError):
        return None
    names = set(named(entries))
    if not names or "" in names:
        return None
    if kept := reused(names):
        drop_timeouts(path, kept)
        print(
            f"Semgrep ran out of time on {', '.join(sorted(kept))}; a complete scan of "
            "the same bytes with the same rules, tool and options found nothing there, "
            "so this check uses that result",
            flush=True,
        )
    return (names - kept) or None


def merge_retry(path: Path, first: str, left: set[str], clear: bool) -> None:
    """Write the first report to this path, changed only by the retry report that is here now: its timeouts and errors come in, and its results for left files; when `clear` is set, a left file that the retry report itself lists as scanned and as a timing target loses its timeout. A retry report that cannot be read puts the first report back as it was."""
    report = json.loads(first)
    try:
        retry = json.loads(path.read_text())
        covered = set(retry["paths"]["scanned"]) & {
            target["path"] for target in retry["time"]["targets"]
        }
        for key, items in (
            ("results", [i for i in retry["results"] if i.get("path") in left]),
            ("errors", retry["errors"]),
            ("skipped_rules", retry["skipped_rules"]),
        ):
            report[key] += [item for item in items if item not in report[key]]
        entries = report["time"]["fixpoint_timeouts"]
        more = retry["time"].get("fixpoint_timeouts", [])
        report["time"]["fixpoint_timeouts"] = [
            entry
            for entry, name in zip(entries, named(entries), strict=True)
            if not clear or name not in covered
        ] + [
            entry
            for entry, name in zip(more, named(more), strict=True)
            if name in left or not name
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        path.write_text(first)
        return
    path.write_text(json.dumps(report))


def complete_log(log: TextIO) -> bool:
    from process_group import judge_scanner_log

    try:
        judge_scanner_log("semgrep", log, 0)
    except ValueError:
        return False
    return True


def runs_semgrep(command: list[str]) -> bool:
    if command[:1] == ["uvx"]:
        from sandbox_uv_cache import uvx_request

        tool = uvx_request(command)[0] or ""
    else:
        from command_words import tool_name

        tool = tool_name(command[0])
    for program in ("semgrep", "pysemgrep"):
        after = tool.removeprefix(program)
        if after != tool and not (after[:1].isalnum() or after[:1] in ("_", "-")):
            return True
    return False


def slowest(seconds: dict[str, float]) -> str:
    ordered = sorted(seconds.items(), key=lambda item: item[1], reverse=True)
    return ", ".join(f"{name} ({spent:.1f} s)" for name, spent in ordered[:10])


def scan_costs(path: Path | None) -> tuple[dict[str, float], dict[str, float]]:
    if path is None:
        return {}, {}
    rules: dict[str, float] = {}
    try:
        timing = json.loads(path.read_text())["time"]
        for target in timing["targets"]:
            for rule, matched in zip(timing["rules"], target.get("match_times", [])):
                rules[rule] = rules.get(rule, 0.0) + matched
        return scan_times(path, strict=True), rules
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {}, {}


def name_the_slow(
    error: BaseException, command: list[str], report_path: Path | None, log: TextIO
) -> None:
    """A stopped Semgrep writes no report, so only a complete scan before it has times."""
    import subprocess

    cause: BaseException | None = error
    while cause is not None and not isinstance(cause, subprocess.TimeoutExpired):
        cause = cause.__context__
    if cause is None or (report_path is None and not runs_semgrep(command)):
        return
    from scan_findings import SEMGREP_STOPPED

    log.seek(0)
    output = log.read()
    files, rules = scan_costs(report_path)
    if files:
        lines = [f"slowest files of the complete scan before it: {slowest(files)}"]
        if rules:
            lines.append(f"slowest rules of that scan: {slowest(rules)}")
        lines = [f"{SEMGREP_STOPPED}; {line}" for line in lines]
    else:
        told = next(
            (
                f"; it was scanning {words[1]} {words[2]}"
                for words in map(str.split, output.splitlines())
                if words[:1] == ["Scanning"]
                and words[2:3] in (["file"], ["files"])
                and words[1].isdigit()
            ),
            " and no file count",
        )
        lines = [f"{SEMGREP_STOPPED} and gave no times{told}"]
    if output and not output.endswith("\n"):
        log.write("\n")
    log.write("".join(f"{line}\n" for line in lines))


def run_settled(
    owner: "tuple[Group, Gate]",
    command: list[str],
    directory: Path,
    timeout: float,
    streams: "tuple[IO[str] | None, TextIO]",
    report_path: Path | None,
    uncut: list[str],
    run: "Run",
) -> "subprocess.CompletedProcess[bytes]":
    """Run the gate. A Semgrep scan that is complete but for named files that it ran out of time on runs again, up to three scans, with Semgrep's own `--include` for each left file added to the command before the gate store cut it, and each retry report folds into the first; a file fails only when no scan analysed it in full."""
    from gate_times import time_left
    from hot_paths import pack_ids, semgrep_retry_command

    left_of_limit = time_left(command, timeout)
    try:
        result = run(*owner, command, directory, left_of_limit(), *streams)
    except BaseException as error:
        name_the_slow(error, command, report_path, streams[1])
        raise
    if owner[1].get("report", {}).get("type") == "fallow" and command[:1] != ["fallow"]:
        from tool_copies import refuse_other_version

        refuse_other_version(directory / owner[1]["report"]["path"], directory)
    scan = 1
    while (
        report_path is not None
        and not result.returncode
        and (left := timed_out(report_path, directory))
        and complete_log(streams[1])
    ):
        note = f"Semgrep ran out of time on {', '.join(sorted(left))}"
        if scan == SCANS:
            print(f"{note} in all {SCANS} scans", flush=True)
            break
        scan += 1
        print(f"{note}; scan {scan} of {SCANS}", flush=True)
        streams[1].seek(0)
        streams[1].truncate()
        first = report_path.read_text()
        report_path.unlink()
        retry = semgrep_retry_command(uncut, left, directory)
        try:
            result = run(*owner, retry, directory, left_of_limit(), *streams)
        except BaseException as error:
            report_path.write_text(first)
            name_the_slow(error, command, report_path, streams[1])
            raise
        clear = not result.returncode and complete_log(streams[1])
        merge_retry(report_path, first, left, clear)
    pack_ids(command, report_path)
    return result
