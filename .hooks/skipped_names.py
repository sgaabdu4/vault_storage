"""The plan names whose test a report of this run skips, by the matchers of the regression proof (#1779)."""

from pathlib import Path, PurePosixPath

from dart_test_report import dart_events
from gate_config import Group
from regression_js_dart import _resolve_grouped_title
from regression_reports import _generic_cases, _path_matches_attr
from reports import junit_root
from test_boundaries import DART_GROUPS


def _dart_skipped(
    root: Path, report: Path, rel: str, test_path: str, node: str
) -> bool:
    exact = _resolve_grouped_title(root / test_path, node, DART_GROUPS)
    suites: dict[object, str] = {}
    tests: dict[object, tuple[str, str]] = {}
    for event in dart_events(report):
        etype = event.get("type")
        if etype == "start":
            suites.clear()
            tests.clear()
        elif etype == "suite" and isinstance(s := event.get("suite"), dict):
            suites[s.get("id")] = str(s.get("path") or "")
        elif etype == "testStart" and isinstance(t := event.get("test"), dict):
            tests[t.get("id")] = (
                suites.get(t.get("suiteID"), ""),
                str(t.get("name") or ""),
            )
        elif etype == "testDone" and event.get("skipped") is True:
            suite, name = tests.get(event.get("testID"), ("", ""))
            if name == exact and _path_matches_attr(suite, rel, test_path):
                return True
    return False


def skipped_by_form(
    root: Path, groups: list[Group], since: float, references: set[tuple[str, str]]
) -> set[str]:
    """The plan names whose test a report of this run skips, under the names that the proof accepts for it: a JavaScript or Dart full title or group path, and a Swift name with `()`. An Xcode summary names no test."""
    found: set[str] = set()
    for group in groups:
        language = group.get("language")
        if language not in {"javascript", "dart", "swift"}:
            continue
        folder = PurePosixPath(group["path"])
        inside = [
            (path, str(PurePosixPath(path).relative_to(folder)), name)
            for path, name in references
            if PurePosixPath(path).is_relative_to(folder)
        ]
        for gate in group["checks"]:
            kind = gate.get("report", {}).get("type")
            report = root / group["path"] / gate.get("report", {}).get("tests", "")
            if (
                gate.get("role") != "tests"
                or kind == "xcode-tests"
                or not report.is_file()
                or report.stat().st_mtime < since
            ):
                continue
            if kind == "dart-tests":
                found |= {
                    name
                    for path, rel, name in inside
                    if _dart_skipped(root, report, rel, path, name)
                }
                continue
            tree = junit_root(report)
            found |= {
                name
                for path, rel, name in inside
                if any(
                    case.find("skipped") is not None
                    for case in _generic_cases(root, group, tree, rel, path, name)
                )
            }
    return found
