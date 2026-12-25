"""Read the findings of a failed scanner gate from its report, one line each, and judge what a Semgrep log must show."""

import json
from contextlib import suppress
from pathlib import Path
from typing import TextIO

from dart_test_report import failure_summary
from fallow_report import located

READ_ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError)
TOOL_MISSING = "This gate did not run: exit 127 means that"
OTHER_VERSION = (
    "so this result is not from a version that Hard Eng or this project pins"
)
# Semgrep prints this when its own engine rejects a rule file and a weaker check takes over.
SEMGREP_FELL_BACK = "semgrep-core rule validation failed"
# Semgrep prints each of these titles on a line of its own, in a box, in every scan that is not quiet; quiet mode hides the line above.
SEMGREP_TITLES = ("Scan Status", "Scan Summary")
SEMGREP_NO_SUMMARY = "Semgrep printed no scan summary"
# Hard Eng starts each line about a stopped scan with this; such a line is no finding.
SEMGREP_STOPPED = "Hard Eng: Semgrep was stopped at its limit"


def one_line(text: object) -> str:
    return " ".join(str(text).split())


def tool_error(path: Path, directory: Path) -> str:
    """The error that the tool wrote to its report, else the report path: a report can hold secret values."""
    with suppress(*READ_ERRORS):
        report = json.loads(path.read_text())
        if report["error"] is True and isinstance(report["message"], str):
            return one_line(report["message"])
    return f"the tool wrote its output to {report_name(path, directory)}"


def report_name(path: Path, directory: Path) -> str:
    return (
        path.relative_to(directory) if path.is_relative_to(directory) else path
    ).as_posix()


def read_error(path: Path, directory: Path) -> str:
    """Why a failed scan's report gives no finding line: it cannot be read, or its JSON is cut short; empty when it reads."""
    try:
        text = path.read_text()
        if text.lstrip()[:1] in ("{", "["):
            json.loads(text)
    except (OSError, ValueError) as error:
        return f"its report {report_name(path, directory)} could not be read: {one_line(error)}"
    return ""


def no_finding_reason(path: Path, directory: Path, stdout: bool) -> str:
    """Why a failed scan printed no finding: where its stdout report went, or why its report could not be read."""
    return tool_error(path, directory) if stdout else read_error(path, directory)


def semgrep_findings(path: Path) -> list[str]:
    try:
        return [
            f"{located(item['path'], item['start']['line'])} {item['check_id']} "
            f"{one_line(item['extra']['message'])}"
            for item in json.loads(path.read_text())["results"]
        ]
    except READ_ERRORS:
        return []


def trivy_findings(path: Path) -> list[str]:
    try:
        return [
            f"{located(result['Target'], (item.get('CauseMetadata') or {}).get('StartLine'))} "
            f"{item['ID']} {one_line(item['Title'])}"
            for result in json.loads(path.read_text())["Results"]
            for item in result.get("Misconfigurations", [])
            if item["Status"] != "PASS"
        ]
    except READ_ERRORS:
        return []


def decimate_findings(path: Path) -> list[str]:
    try:
        return [
            f"{located(item['path'], item.get('line'))} {item['rule_id']} "
            f"{one_line(item['message'])}"
            for item in json.loads(path.read_text())["findings"]
        ]
    except READ_ERRORS:
        return []


def repository_root(path: Path) -> Path | None:
    return next(
        (
            parent
            for parent in path.resolve().parents
            if (parent / "hard-eng.gates.json").is_file()
        ),
        None,
    )


def jscpd_targets(command: list[str]) -> list[str]:
    """The paths a jscpd command scans: its words that are neither an option nor an option's value."""
    from deno_jscpd import split_jscpd_flag

    targets: list[str] = []
    index = 1
    while index < len(command):
        if command[index][:1] == "-":
            index = split_jscpd_flag(command, index)[2]
        else:
            targets.append(command[index])
            index += 1
    return targets


def scanned_by(path: Path, root: Path) -> tuple[Path, list[str]] | None:
    """The folder and the scanned paths of the jscpd gate that wrote the report."""
    config = json.loads((root / "hard-eng.gates.json").read_text())
    for group in config["packages"]:
        folder = root / group["path"]
        for gate in group["checks"]:
            command = gate["command"]
            report = gate.get("report")
            if (
                command[:1] == ["jscpd"]
                and report
                and (folder / report["path"]).resolve() == path.resolve()
            ):
                return folder, jscpd_targets(command)
    return None


def named_from_root(name: str, root: Path, folder: Path, scanned: list[str]) -> str:
    found = [
        (folder / entry / name) if (folder / entry / name).is_file() else folder / entry
        for entry in scanned
        if (folder / entry / name).is_file()
        or ((folder / entry).is_file() and Path(entry).name == name)
    ]
    names = [str(item.relative_to(root)) for item in found]
    return f"({' or '.join(names)})" if len(names) > 1 else "".join(names) or name


def jscpd_findings(path: Path) -> list[str]:
    root = repository_root(path)
    try:
        place = scanned_by(path, root) if root else None
    except READ_ERRORS:
        place = None

    def shown(name: str) -> str:
        return named_from_root(name, root, *place) if root and place else name

    try:
        return [
            "copied code "
            + " ".join(
                f"{shown(copy['name'])}:{copy['start']}-{copy['end']}"
                for copy in (clone["firstFile"], clone["secondFile"])
            )
            for clone in json.loads(path.read_text())["duplicates"]
        ]
    except READ_ERRORS:
        return []


def import_linter_findings(path: Path) -> list[str]:
    try:
        text = path.read_text()
    except (OSError, ValueError):
        return []
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    rules = [set(line.strip()) == {"-"} for line in lines]
    if "Broken contracts" in lines:
        start = lines.index("Broken contracts") + 1
        return [
            f"broken contract: {line}"
            if rules[index + 1 : index + 2] == [True]
            else line
            for index, line in enumerate(lines)
            if index >= start and not rules[index]
        ]
    kept = [line for line, rule in zip(lines, rules, strict=True) if not rule]
    return [] if any(line.startswith("Contracts:") for line in kept) else kept[:1]


def dart_performance_findings(path: Path) -> list[str]:
    summary = failure_summary(path)
    return [summary] if summary else []


def deno_audit_findings(path: Path) -> list[str]:
    try:
        lines = [line.strip() for line in path.read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return []
    if any("no known vulnerabilities found" in line.lower() for line in lines):
        return []
    return lines[:20]


def performance_budget_findings(path: Path) -> list[str]:
    from performance_reports import performance_budget_findings as read

    return read(path)


def performance_xcode_findings(path: Path) -> list[str]:
    from performance_reports import performance_xcode_findings as read

    return read(path)


def validate_semgrep_log(log: TextIO) -> None:
    log.seek(0)
    text = log.read()
    if not any(line.strip(" \t│|") in SEMGREP_TITLES for line in text.splitlines()):
        raise ValueError(
            f"{SEMGREP_NO_SUMMARY}: it stopped before the scan, or it ran in quiet "
            "mode (--quiet or -q), which hides what the security gate must read"
        )
    if SEMGREP_FELL_BACK in text:
        raise ValueError(
            "Semgrep could not check a rule file with its own engine and used a weaker "
            "check instead. Run the same scan with --debug to see which rule and why, "
            "then fix that rule file"
        )


def scan_unjudged(output: str) -> bool:
    """The output says that the tool did not scan in full, that it was missing or that another version of it ran."""
    marks = (SEMGREP_FELL_BACK, SEMGREP_NO_SUMMARY, TOOL_MISSING, OTHER_VERSION)
    stopped = f"\n{SEMGREP_STOPPED}" in f"\n{output}"
    return stopped or any(mark in output for mark in marks)
