"""HEAD test-report proof and pre-fix red-run verdict parsing across Python, Bun, Dart, and Swift (#1106)."""

import ast
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import NamedTuple, cast

from dart_test_report import (
    _dart_no_start,
    _dart_passes,
    dart_events,
    dart_json_verdict,
    dart_test_state,
)
from gate_config import Gate, Group
from py_test_splice import _py_test_nodes
from regression_commands import (
    PYTEST_CONFIG_FLAGS,
    _python_shell_contexts,
    _rel_to,
    _uv_exec_dir,
    pytest_report_contexts,
    pytest_split_args,
)
from regression_js_dart import _resolve_grouped_title, bun_parts
from regression_shell import (
    expand_shell_value,
    shell_segments,
)
from regression_shell import (
    flag_values as _flag_values,
)
from regression_swift import (
    _swift_declaring_class,
    _xcode_target_for,
    resolve_xcode_bundle,
)
from reports import junit_root
from run_recap import (
    ERROR,
    FAILED,
    MARKED,
    NOT_RUN,
    PASSED,
    SKIPPED,
    SKIPS,
    not_red,
    owed_why,
    passes_before,
)
from shard_discovery import pytest_config_for_paths
from shards import shard_folder
from test_boundaries import DART_GROUPS, JS_GROUPS

Selection = tuple[Path, Group, Gate, str]
PYTEST_EXPECTED = "skipped[@type='pytest.xfail']"
XCODE_EXPECTED = "Expected Failure"
BUN_LOAD_ERROR = "# Unhandled error between tests"


class Ended(NamedTuple):
    """The result of one named test by the report and the exit code of its run; the default check only owes a row whose `node` is None, and `clash` holds what the report and the run say when they disagree."""

    state: str
    node: str | None = None
    expected: bool = False
    clash: tuple[str, str] | None = None


class UnnamedTest(Exception):
    """The run of one test ended with a result that proves nothing."""

    def __init__(self, ended: Ended) -> None:
        super().__init__(owed_why(ended.state, ended.clash, expected=ended.expected))
        self.ended = ended


def _shard_has_file(root: Path, group: Group, part: str, test_path: str) -> bool:
    shard_file = shard_folder(root, part, group) / "shard-files.txt"
    if not shard_file.is_file():
        return False
    assigned = [
        ln.strip()
        for ln in shard_file.read_text(errors="replace").splitlines()
        if ln.strip()
    ]
    if not assigned:
        return False
    pkg_dir, root_res = (root / group["path"]).resolve(), root.resolve()
    base_dir = next(
        (
            cand
            for cand in (pkg_dir, *pkg_dir.parents)
            if cand.is_relative_to(root_res)
            and all((cand / name).is_file() for name in assigned)
        ),
        pkg_dir,
    )
    target = (root / test_path).resolve()
    return any((base_dir / name).resolve() == target for name in assigned)


PYTEST_ROOTDIR_FLAGS = frozenset({"--rootdir"})


def _pytest_explicit_rootdirs(
    eff_cwd: Path, setup_args: list[str], shell_env: Mapping[str, str], root: Path
) -> list[Path]:
    dirs: list[Path] = []
    for raw in _flag_values(setup_args, PYTEST_ROOTDIR_FLAGS):
        exp = expand_shell_value(raw, eff_cwd, shell_env, root)
        dirs.append((Path(exp) if Path(exp).is_absolute() else eff_cwd / exp).resolve())
    for raw in _flag_values(setup_args, PYTEST_CONFIG_FLAGS):
        exp = expand_shell_value(raw, eff_cwd, shell_env, root)
        cfg = (Path(exp) if Path(exp).is_absolute() else eff_cwd / exp).resolve()
        dirs.append(cfg.parent)
    return dirs


def _context_pos_scope(
    raw_pos: list[str],
    eff_cwd: Path,
    lookup: Mapping[str, str],
    root: Path,
    root_res: Path,
    test_posix: PurePosixPath,
) -> tuple[bool, list[Path]]:
    if not raw_pos:
        base, name, _ = pytest_config_for_paths(eff_cwd.resolve(), [])
        return True, ([base] if name and base.is_relative_to(root_res) else [])
    pos_ok = False
    cands: list[Path] = []
    for raw in raw_pos:
        exp = expand_shell_value(raw.split("::", 1)[0], eff_cwd, lookup, root)
        cand = (Path(exp) if Path(exp).is_absolute() else eff_cwd / exp).resolve()
        cands.append(cand)
        if cand.is_relative_to(root_res):
            c_posix = PurePosixPath(cand.relative_to(root_res).as_posix())
            if test_posix == c_posix or test_posix.is_relative_to(c_posix):
                pos_ok = True
    base, name, _ = pytest_config_for_paths(eff_cwd.resolve(), cands)
    return pos_ok, ([base] if name and base.is_relative_to(root_res) else [])


def _py_gate_scope(
    root: Path, group: Group, gate: Gate, test_path: str, cwd: Path | None = None
) -> tuple[bool, set[str]]:
    pkg_dir = cwd or root / group["path"]
    root_res = root.resolve()
    test_res = (root / test_path).resolve()
    test_posix = PurePosixPath(test_path)
    extra_mods: set[str] = set()
    contexts = pytest_report_contexts(
        _python_shell_contexts(gate["command"], pkg_dir, os.environ, repo_root=root),
        pkg_dir,
        gate,
        os.environ,
        repo_root=root,
    )
    if not contexts:
        return True, extra_mods
    matched_any = False
    for shell_env, _, exec_cwd, tokens, idx, _, _ in contexts:
        lookup = {**os.environ, **shell_env}
        eff_cwd = _uv_exec_dir(tokens[: idx + 1], exec_cwd, lookup, root)
        setup_args, raw_pos = pytest_split_args(tokens[idx + 1 :], eff_cwd)
        pos_ok, found_roots = _context_pos_scope(
            raw_pos, eff_cwd, lookup, root, root_res, test_posix
        )
        if not pos_ok:
            continue
        matched_any = True
        rdirs = [
            *_pytest_explicit_rootdirs(eff_cwd, setup_args, lookup, root),
            *found_roots,
            eff_cwd.resolve(),
        ]
        for rdir in rdirs:
            if test_res.is_relative_to(rdir):
                sub = test_res.relative_to(rdir).with_suffix("").as_posix()
                extra_mods.add(sub.replace("/", "."))
    return matched_any, extra_mods


def _py_mod_match(cn: str, mods: set[str], cls_part: str | None) -> bool:
    if cls_part is not None:
        cls_dot = cls_part.replace("::", ".")
        if not cn.endswith(f".{cls_dot}"):
            return False
        mod = cn.removesuffix(f".{cls_dot}")
        return mod in mods
    if not cn:
        return True
    return any(cn == m or cn.startswith(f"{m}.") for m in mods)


def _extract_py_class(cn: str, mods: set[str]) -> str | None:
    if not cn:
        return None
    for m in sorted(mods, key=len, reverse=True):
        if cn == m:
            return None
        if cn.startswith(f"{m}."):
            return cn.removeprefix(f"{m}.")
    return None


def _py_case_matches(
    elem: ET.Element,
    rel: str,
    test_path: str,
    mods: set[str],
    cls_part: str | None,
    case_name: str,
) -> bool:
    nm = elem.get("name") or ""
    if "[" in case_name:
        if nm != case_name:
            return False
    elif nm != case_name and not nm.startswith(f"{case_name}["):
        return False
    f_attr = (elem.get("file") or "").replace("\\", "/")
    if (
        f_attr
        and f_attr not in {rel, test_path}
        and not test_path.endswith(f"/{f_attr}")
    ):
        return False
    cn = (elem.get("classname") or "").replace("/", ".")
    return _py_mod_match(cn, mods, cls_part)


def _py_names(node: str, classes: set[str | None]) -> list[str]:
    """The full names of a test; more than one when only classes define it."""
    named = sorted(cls for cls in classes if cls is not None)
    if not named or len(named) != len(classes):
        return [node]
    return [f"{cls.replace('.', '::')}::{node}" for cls in named]


def py_source_names(path: Path, node: str) -> list[str]:
    name = node.partition("[")[0]
    if "::" in name:
        return [node]
    try:
        tree = ast.parse(path.read_bytes())
    except (OSError, SyntaxError, ValueError):
        return [node]
    return _py_names(node, {cls for cls, _ in _py_test_nodes(tree, {name})})


def _py_cases(
    root: Path,
    group: Group,
    gate: Gate,
    xml_root: ET.Element,
    rel: str,
    test_path: str,
    node: str,
    cwd: Path | None = None,
) -> tuple[list[ET.Element], set[str], str | None]:
    in_scope, extra_mods = _py_gate_scope(root, group, gate, test_path, cwd)
    if not in_scope:
        return [], set(), None
    cls_part, case_name = node.rsplit("::", 1) if "::" in node else (None, node)
    mods = {
        PurePosixPath(p).with_suffix("").as_posix().replace("/", ".")
        for p in (rel, test_path)
    } | extra_mods
    matched = [
        elem
        for elem in xml_root.findall(".//testcase")
        if _py_case_matches(elem, rel, test_path, mods, cls_part, case_name)
    ]
    return matched, mods, cls_part


def _py_junit_resolve(
    root: Path,
    group: Group,
    gate: Gate,
    xml_root: ET.Element,
    rel: str,
    test_path: str,
    node: str,
) -> str | None:
    matched, mods, cls_part = _py_cases(
        root, group, gate, xml_root, rel, test_path, node
    )
    if not matched or not all(
        c.find("failure") is None
        and c.find("error") is None
        and c.find("skipped") is None
        for c in matched
    ):
        return None
    return _py_node(node, matched, mods, cls_part)


def _py_node(
    node: str, cases: list[ET.Element], mods: set[str], cls_part: str | None
) -> str | None:
    if cls_part is not None:
        return node
    names = _py_names(
        node,
        {
            _extract_py_class((c.get("classname") or "").replace("/", "."), mods)
            for c in cases
        },
    )
    return names[0] if len(names) == 1 else None


def _path_matches_attr(attr: str, rel: str, test_path: str) -> bool:
    norm = attr.replace("\\", "/").lstrip("./")
    if not norm:
        return True
    return (
        norm in {rel, test_path}
        or test_path.endswith(f"/{norm}")
        or norm.endswith((f"/{rel}", f"/{test_path}"))
    )


def _junit_case_matches(
    lang: str | None,
    nm: str,
    cn: str,
    exact: str,
    leaf: str,
    swift_cls: str | None,
) -> bool:
    if lang == "javascript":
        if not cn:
            return nm == exact
        parts = [p.strip() for p in cn.split(">") if p.strip()]
        cands = {
            " ".join([*parts, nm]),
            " > ".join([*parts, nm]),
            " ".join([*reversed(parts), nm]),
            " > ".join([*reversed(parts), nm]),
        }
        return exact in cands or (">" in leaf and leaf in cands)
    if lang == "swift":
        if nm not in {leaf, f"{leaf}()"}:
            return False
        if swift_cls and cn:
            return cn == swift_cls or cn.endswith(f".{swift_cls}")
        return True
    return nm == exact


def _generic_cases(
    root: Path, group: Group, xml_root: ET.Element, rel: str, test_path: str, node: str
) -> list[ET.Element]:
    lang = group.get("language")
    leaf = node.rsplit("::", 1)[-1]
    exact = (
        _resolve_grouped_title(root / test_path, leaf, JS_GROUPS)
        if lang == "javascript"
        else leaf
    )
    swift_cls = (
        _swift_declaring_class(root / test_path, leaf) if lang == "swift" else None
    )
    pairs: list[tuple[ET.Element, str]] = []
    suites = xml_root.findall(".//testsuite")
    if xml_root.tag == "testsuite":
        suites = [xml_root, *suites]
    for suite in suites:
        sfile = suite.get("file") or ""
        for elem in suite.findall("testcase"):
            pairs.append((elem, elem.get("file") or sfile))
    if not pairs:
        pairs = [(c, c.get("file") or "") for c in xml_root.findall(".//testcase")]
    matched: list[ET.Element] = []
    for elem, f_attr in pairs:
        if not _path_matches_attr(f_attr, rel, test_path):
            continue
        nm = (elem.get("name") or "").strip()
        cn = (elem.get("classname") or "").strip()
        if _junit_case_matches(lang, nm, cn, exact, leaf, swift_cls):
            matched.append(elem)
    return matched


def _dart_done_matches(
    event: Mapping[str, object],
    tests: dict[object, tuple[str, str]],
    rel: str,
    test_path: str,
    exact: str,
) -> bool:
    if (
        event.get("hidden") is not False
        or event.get("skipped") is not False
        or event.get("result") != "success"
    ):
        return False
    sp, name = tests.get(event.get("testID"), ("", ""))
    return _path_matches_attr(sp, rel, test_path) and name == exact


def _dart_head_proven(
    root: Path, rep_path: Path, rel: str, test_path: str, node: str
) -> bool:
    try:
        events = dart_events(rep_path)
    except (OSError, ValueError):
        return False
    return _dart_passed(root, events, rel, test_path, node)


def _dart_passed(
    root: Path,
    events: Sequence[Mapping[str, object]],
    rel: str,
    test_path: str,
    node: str,
) -> bool:
    leaf = node.rsplit("::", 1)[-1]
    exact = _resolve_grouped_title(root / test_path, leaf, DART_GROUPS)
    suites: dict[object, str] = {}
    tests: dict[object, tuple[str, str]] = {}
    matched = found = in_run = False
    for event in events:
        etype = event.get("type")
        if etype == "start":
            if in_run:
                return False
            suites.clear()
            tests.clear()
            matched, in_run = False, True
        elif etype == "suite" and isinstance(s := event.get("suite"), dict):
            in_run = True
            suites[s.get("id")] = str(s.get("path") or "")
        elif etype == "testStart" and isinstance(t := event.get("test"), dict):
            in_run = True
            tests[t.get("id")] = (
                suites.get(t.get("suiteID"), ""),
                str(t.get("name") or ""),
            )
        elif etype == "testDone" and _dart_done_matches(
            event, tests, rel, test_path, exact
        ):
            matched = True
        elif etype == "done":
            if event.get("success") is not True:
                return False
            found = found or matched
            suites.clear()
            tests.clear()
            matched, in_run = False, False
    return found and not in_run


def _xcode_target_matches(target: str, nid: str, ancestors: tuple[str, ...]) -> bool:
    if any(a.removesuffix(".xctest") == target for a in ancestors):
        return True
    parts = nid.split("/")
    return len(parts) >= 3 and parts[-3].removesuffix(".xctest") == target


def _xcode_node_matches(
    nodes: list[object],
    target: str,
    cls: str,
    leaf: str,
    result: str,
    ancestors: tuple[str, ...] = (),
) -> bool:
    for item in nodes:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        nid = str(item.get("nodeIdentifier") or "")
        if item.get("nodeType") == "Test Case" and item.get("result") == result:
            targets = {f"{cls}/{leaf}", f"{cls}/{leaf}()"}
            class_ok = (
                nid in targets
                or any(nid.endswith(f"/{t}") for t in targets)
                or (cls in ancestors and name in {leaf, f"{leaf}()"})
            )
            if class_ok and _xcode_target_matches(target, nid, ancestors):
                return True
        children = item.get("children")
        if isinstance(children, list) and _xcode_node_matches(
            children, target, cls, leaf, result, (*ancestors, name)
        ):
            return True
    return False


def _xcode_test_nodes(
    root: Path,
    group: Group,
    gate: Gate,
    since: float | None,
) -> tuple[list[object], Path] | None:
    pkg_dir = root / group["path"]
    resolved = resolve_xcode_bundle(gate["command"], shell_segments, pkg_dir, root)
    if resolved is None:
        return None
    bundle, exec_cwd = resolved
    if not bundle.exists():
        return None
    if since is not None and bundle.stat().st_mtime < since - 1.0:
        return None
    try:
        done = subprocess.run(
            [
                "xcrun",
                "xcresulttool",
                "get",
                "test-results",
                "tests",
                "--path",
                str(bundle),
            ],
            cwd=root / group["path"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        data = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    nodes = data.get("testNodes") if isinstance(data, dict) else None
    return (nodes, exec_cwd) if isinstance(nodes, list) else None


def _xcode_head_proven(
    root: Path,
    group: Group,
    gate: Gate,
    rep_path: Path,
    rel: str,
    test_path: str,
    node: str,
    since: float | None,
) -> bool:
    try:
        summary = json.loads(rep_path.read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(summary, dict):
        return False
    passed, failed = summary.get("passedTests"), summary.get("failedTests")
    if not (
        summary.get("result") == "Passed"
        and type(failed) is int
        and failed == 0
        and type(passed) is int
        and passed > 0
    ):
        return False
    selected = (root, group, gate, node)
    return "Passed" in _xcode_results(selected, rel, test_path, since)[0]


def _xcode_fails(nodes: list[object]) -> bool:
    """A test or a suite of the bundle failed; an earlier try of a test that a retry passed does not count."""
    return any(
        item.get("result") == "Failed"
        or item.get("nodeType") != "Test Case"
        and _xcode_fails(cast(list[object], item.get("children") or []))
        for item in nodes
        if isinstance(item, dict)
    )


def _xcode_results(
    selected: Selection, rel: str, test_path: str, since: float | None
) -> tuple[list[str], bool]:
    """Each result that the bundle gives to this test, a failure first, and whether the bundle holds a failure."""
    root, group, gate, node = selected
    found = _xcode_test_nodes(root, group, gate, since)
    if not found or not found[0]:
        return [], False
    nodes, exec_cwd = found
    leaf = node.rsplit("::", 1)[-1]
    pkg_dir = root / group["path"]
    target = _xcode_target_for(pkg_dir, pkg_dir, rel, live_cwd=exec_cwd)
    cls = (
        _swift_declaring_class(root / test_path, leaf) or PurePosixPath(test_path).stem
    )
    kinds = ("Failed", "Passed", "Skipped", XCODE_EXPECTED)
    results = [k for k in kinds if _xcode_node_matches(nodes, target, cls, leaf, k)]
    return results, _xcode_fails(nodes)


def _report_directory(root: Path, group: Group, gate: Gate) -> Path | None:
    pkg = root / group["path"]
    command = gate["command"]
    if group.get("language") == "javascript":
        _, args, cwd, _ = bun_parts(command, pkg, repo_root=root)
        return cwd if args else None
    if group.get("language") == "python":
        contexts = _python_shell_contexts(command, pkg, os.environ, repo_root=root)
        dirs = {
            _uv_exec_dir(tokens[: i + 1], cwd, {**os.environ, **env}, root)
            for env, _, cwd, tokens, i, _, _ in contexts
        }
        return dirs.pop() if len(dirs) == 1 else None
    return (
        None if any(seg[0] == "cd" for seg in shell_segments(command) if seg) else pkg
    )


def _report_files(report: Path, group: Group) -> set[str]:
    if group.get("language") == "dart":
        return {
            str(suite["path"])
            for event in dart_events(report)
            if isinstance(suite := event.get("suite"), dict) and suite.get("path")
        }
    return {file for elem in junit_root(report).iter() if (file := elem.get("file"))}


def report_names_file(
    root: Path, group: Group, gate: Gate, path: str, since: float
) -> bool | None:
    """An uncertain path leaves the gates tied, even if another report matches."""
    tests = gate.get("report", {}).get("tests")
    if not tests:
        return False
    report = root / group["path"] / tests
    try:
        if report.stat().st_mtime < since:
            return False
        files = _report_files(report, group)
        cwd = _report_directory(root, group, gate)
        target = (root / path).resolve()
        matched = False
        for file in files:
            name = Path(file.replace("\\", "/"))
            if not name.is_absolute() and cwd is None:
                return None
            if ((cwd or root) / name).resolve() == target:
                matched = True
            elif path.endswith(f"/{name.as_posix()}"):
                return None
        return matched
    except (OSError, ValueError, ET.ParseError):
        return False


def resolve_head_node(
    root: Path,
    group: Group,
    gate: Gate,
    test_path: str,
    node: str,
    *,
    since: float | None = None,
) -> str | None:
    """Return the verified nodeid when `gate`'s HEAD report proves `test_path::node` ran and passed, else None."""
    part = gate.get("part")
    rel = _rel_to(test_path, group["path"])
    if (
        isinstance(part, str)
        and part.isdecimal()
        and not _shard_has_file(root, group, part, test_path)
    ):
        return None
    report = gate.get("report")
    tests_rel = report.get("tests") if isinstance(report, dict) else None
    if not isinstance(tests_rel, str) or not tests_rel:
        return None
    rep_path = (
        shard_folder(root, part, group) / tests_rel
        if isinstance(part, str) and part.isdecimal()
        else root / group["path"] / tests_rel
    )
    if not rep_path.is_file():
        return None
    if since is not None and rep_path.stat().st_mtime < since - 1.0:
        return None
    kind = report.get("type", "") if isinstance(report, dict) else ""
    if kind == "dart-tests":
        return node if _dart_head_proven(root, rep_path, rel, test_path, node) else None
    if kind == "xcode-tests":
        return (
            node
            if _xcode_head_proven(
                root, group, gate, rep_path, rel, test_path, node, since
            )
            else None
        )
    return _junit_head((root, group, gate, node), rep_path, rel, test_path)


def _junit_head(
    selected: Selection, rep_path: Path, rel: str, test_path: str
) -> str | None:
    root, group, gate, node = selected
    kind = gate.get("report", {}).get("type")
    try:
        xml_root = junit_root(rep_path)
    except (OSError, ValueError, ET.ParseError):
        return None
    if kind == "python-tests" or group.get("language") == "python":
        return _py_junit_resolve(root, group, gate, xml_root, rel, test_path, node)
    matched = _generic_cases(root, group, xml_root, rel, test_path, node)
    return (
        node
        if matched
        and all(
            c.find("failure") is None
            and c.find("error") is None
            and c.find("skipped") is None
            for c in matched
        )
        else None
    )


def _is_xcode(group: Group, gate: Gate) -> bool:
    command = " ".join(gate["command"])
    return group.get("language") == "swift" and "xcodebuild" in command


def named_result(
    selected: Selection, report: Path, path: str, cwd: Path, output: str
) -> Ended:
    """The result of one named test by the report of a run that started only this test."""
    root, group, gate, node = selected
    lang, rel = group.get("language"), _rel_to(path, group["path"])
    if lang == "dart":
        leaf = node.rsplit("::", 1)[-1]
        exact = _resolve_grouped_title(root / path, leaf, DART_GROUPS)
        state, proven = dart_test_state(
            output, exact, lambda place: _path_matches_attr(place, rel, path)
        )
        return Ended(state, node if proven else None)
    if _is_xcode(group, gate):
        found, fails = _xcode_results(selected, rel, path, None)
        if XCODE_EXPECTED in found and "Failed" not in found:
            return Ended(NOT_RUN, expected=True)
        if not found:
            return Ended(ERROR if fails else NOT_RUN)
        state = found[0].lower()
        owed = state == SKIPPED or fails and state == PASSED
        return Ended(state, None if owed else node)
    try:
        xml_root = junit_root(report)
    except (OSError, ValueError, ET.ParseError):
        broken = lang == "javascript" and BUN_LOAD_ERROR in output
        return Ended(ERROR if broken else NOT_RUN)
    return _junit_result(selected, xml_root, rel, path, cwd)


def _junit_result(
    selected: Selection, xml_root: ET.Element, rel: str, path: str, cwd: Path
) -> Ended:
    root, group, gate, node = selected
    named: str | None = node
    if group.get("language") == "python":
        cases, mods, cls_part = _py_cases(
            root, group, gate, xml_root, rel, path, node, cwd
        )
        named = _py_node(node, cases, mods, cls_part)
    else:
        cases = _generic_cases(root, group, xml_root, rel, path, node)
    if not cases:
        broken = any(mark.tag in {"failure", "error"} for mark in xml_root.iter())
        return Ended(ERROR if broken else NOT_RUN)
    if named is None:
        return Ended(NOT_RUN)
    marks = {mark.tag for case in cases for mark in case}
    for tag, state in (("failure", FAILED), ("error", ERROR), ("skipped", SKIPPED)):
        if tag in marks:
            marked = any(case.find(PYTEST_EXPECTED) is not None for case in cases)
            return Ended(state, named, state == SKIPPED and marked)
    return Ended(PASSED, named)


class NoResult(Exception):
    """The proof run gave no verdict on this machine; `ran` is None when no test tool ended, `late` says that a report stood at the time limit, and `end` is the refusal of a row that has no run."""

    def __init__(
        self,
        why: str,
        ran: subprocess.CompletedProcess[str] | None = None,
        *,
        started: bool = True,
        late: bool = False,
        end: tuple[str, str] | None = None,
    ) -> None:
        super().__init__(why)
        self.ran, self.started, self.late, self.end = ran, started, late, end


def clash_of(
    said: tuple[str, bool], ends: tuple[int, int | None], *, coded: bool, head: bool
) -> tuple[str, str] | None:
    """What the report and the run say when they disagree: `said` is the result and whether the whole report proves it, `ends` the exit code and the one code that a failure must have. A report with its own last word (Dart, Xcode; not `coded`) needs the exit code only for a pass at the head."""
    (state, whole), (code, red) = said, ends
    fits = {
        PASSED: whole and (code == 0 or not coded and not head),
        FAILED: not coded or (code != 0 if red is None else code == red),
    }
    if fits.get(state, True):
        return None
    if whole:
        return state, f"ended with exit code {code}"
    return state, f"failed (exit code {code})"


def ended_run(
    selected: Selection,
    report: Path,
    path: str,
    cwd: Path,
    start: Callable[[], subprocess.CompletedProcess[str]],
    *,
    quick: bool,
    head: bool = True,
) -> tuple[Ended, subprocess.CompletedProcess[str]]:
    """Run one test and read its result from the report and the exit code; Bun prints a load error and writes no report."""
    try:
        ran = start()
    except NoResult as error:
        ran = error.ran
        if ran is None or not quick:
            raise
        ended = named_result(selected, report, path, cwd, ran.stdout or "")
        if ended.state != ERROR:
            raise
        return ended, ran
    ended = named_result(selected, report, path, cwd, ran.stdout or "")
    _, group, gate, _ = selected
    lang = group.get("language")
    clash = clash_of(
        (ended.state, ended.node is not None),
        (ran.returncode, 1 if lang == "python" else None),
        coded=lang != "dart" and not _is_xcode(group, gate),
        head=head,
    )
    return ended._replace(state=ERROR, clash=clash) if clash else ended, ran


def judge_named(
    ended: Ended,
    ran: tuple[int, str],
    test: tuple[str, str, str],
    copies: Sequence[str],
    *,
    quick: bool,
) -> str | None:
    """Return None when the named test ran and failed before the fix, else the refusal; a result that proves nothing raises."""
    if ended.state == FAILED:
        return None
    if ended.state == PASSED:
        return _dart_passes(*test, copies)
    # A quick run got a pass at the head from this machine, so a load error is the fault of the tree.
    refused = ended.node is not None or quick
    if ended.state == SKIPPED and ended.node is not None and not quick:
        return not_red(*test, ran[0], MARKED if ended.expected else SKIPS)
    if ended.state == ERROR and refused:
        return not_red(*test, *ran)
    raise UnnamedTest(ended)


def judge_xcode_summary(
    summary_text: str,
    path: str,
    name: str,
    pre_fix: str,
) -> str | None:
    try:
        summary = json.loads(summary_text)
    except json.JSONDecodeError:
        summary = None
    if isinstance(summary, dict):
        passed, failed = summary.get("passedTests"), summary.get("failedTests")
        if type(failed) is int and failed > 0:
            return None
        if type(passed) is int and passed > 0 and failed == 0:
            return passes_before(path, name, pre_fix)
    return (
        f"`{path}::{name}` did not run and fail on the pre-fix tree at "
        f"`{pre_fix[:12]}`: no completed test verdict in Xcode result bundle"
    )


def _passed_output(lang: str | None, output: str) -> bool:
    low = output.lower()
    if lang == "swift":
        return "✔ test " in low or ("test case " in low and " passed" in low)
    return False


def _failed_output(lang: str | None, output: str) -> bool:
    low = output.lower()
    if lang == "swift":
        return "✘ test " in low or ("test case " in low and " failed" in low)
    return False


def copied_files(copies: Sequence[str]) -> str:
    """The sentence that names every generated file that a pre-fix tree whose test command could not launch got as a copy."""
    if not copies:
        return ""
    return " That tree holds generated files copied from the checkout: " + ", ".join(
        f"`{copy}`" for copy in copies
    )


def judge_outcome(
    lang: str | None,
    returncode: int,
    output: str,
    path: str,
    name: str,
    pre_fix: str,
    copies: Sequence[str] = (),
) -> str | None:
    """Return None when the test ran and failed; else the refusal explaining pass or incomplete run."""
    if lang == "dart":
        verdict = dart_json_verdict(output)
        if verdict == "fail":
            return None
        if verdict == "pass":
            return _dart_passes(path, name, pre_fix, copies)
        return _dart_no_start(path, name, pre_fix, returncode, output, copies)
    if returncode == 0 and _passed_output(lang, output):
        return passes_before(path, name, pre_fix)
    elif returncode != 0 and _failed_output(lang, output):
        return None
    return not_red(path, name, pre_fix, returncode, output)


def judge_junit(
    junit_path: Path,
    returncode: int,
    output: str,
    path: str,
    name: str,
    pre_fix: str,
    *,
    lang: str = "python",
    exact: str | None = None,
) -> str | None:
    try:
        xml_root = junit_root(junit_path)
    except (OSError, ValueError, ET.ParseError):
        xml_root = None
    if xml_root is not None:
        cases = xml_root.findall(".//testcase")
        if lang == "javascript" and exact is not None:
            cases = [
                c
                for c in cases
                if _junit_case_matches(
                    "javascript",
                    (c.get("name") or "").strip(),
                    (c.get("classname") or "").strip(),
                    exact,
                    name,
                    None,
                )
            ]
        failed = sum(1 for case in cases if case.find("failure") is not None)
        errored = sum(1 for case in cases if case.find("error") is not None)
        skipped = sum(1 for case in cases if case.find("skipped") is not None)
        if failed > 0 and returncode != 0 and (lang != "python" or returncode == 1):
            return None
        if (
            len(cases) > 0
            and failed == 0
            and errored == 0
            and skipped == 0
            and returncode == 0
        ):
            return passes_before(path, name, pre_fix)
    return not_red(path, name, pre_fix, returncode, output)
