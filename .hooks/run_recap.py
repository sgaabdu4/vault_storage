"""The tests gate and the language of a test, the regression proofs that a check owes, and the recap of every failure of a failed check (#1634)."""

from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from gate_config import TEST_FOLDERS, Gate, Group
from gate_schedule import CI_LEAVES
from gate_times import gate_key

JS_SUFFIXES = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"})
NO_OWNER = "no tests gate of this check runs tests at its path in its language"
SWIFT_LOCK = (
    "its fix changes Podfile.lock or Package.resolved, and Hard Eng does not run "
    "a Swift test before such a fix"
)
PASSES = "a check in which it passes proves it"
NO_DART = "Hard Eng proves a Dart row in the full check, not at the fix"
NO_RUN = "(no run): Hard Eng cannot build a run of this one test"
LOCKFILE = f"a lockfile gate failed in this check; {PASSES}"
PASSED, FAILED, ERROR, SKIPPED, NOT_RUN = (
    "passed",
    "failed",
    "error",
    "skipped",
    "not run",
)
EXPECTED = "expected failure"
FIX_HEAD = "make it pass at the head first"
HEAD_ENDS = {
    FAILED: ("fails at the head", FIX_HEAD),
    ERROR: ("ends with an error at the head", FIX_HEAD),
    SKIPPED: (
        "is skipped at the head",
        "remove the skip, or run this check where the test runs",
    ),
    EXPECTED: (
        "is marked as an expected failure at the head",
        f"remove the mark and {FIX_HEAD}",
    ),
}
SKIPS = "the runner reports this test as skipped"
RUNNERS = {
    "python": "`pytest`",
    "javascript": "`bun test`",
    "swift": "`swift test` or `xcodebuild test`",
}
WHY = {
    ERROR: "the runner reports an error for this test or its file",
    SKIPPED: f"{SKIPS}; only a check in which it runs can prove it",
    NOT_RUN: "its result does not name this test",
    EXPECTED: "the runner reports an expected failure of this test",
}
MARKED = (
    f"{WHY[EXPECTED]}, not a failure; remove the expected-failure mark or call, so "
    "that the test fails before the fix"
)
Candidate = tuple[str, str, str, frozenset[str], str]
Others = tuple[list[str], list[str], list[str], list[str], bool]
BLOCK = "Hard Eng: every failure of this run"
GATE, FAULT, RULE, PROOF, SKIP, JUDGE = LABELS = (
    "gate failed: ",
    "plan fault: ",
    "rule refusal: ",
    "regression proof failed: ",
    "plan test skipped: ",
    "update judgement failed: ",
)
EDITS = "a gate changed pushed files"


def _test_language(test_path: str) -> str | None:
    suffix = PurePosixPath(test_path).suffix.lower()
    if suffix == ".py":
        return "python"
    if suffix in JS_SUFFIXES:
        return "javascript"
    if suffix == ".dart":
        return "dart"
    if suffix == ".swift":
        return "swift"
    return None


def _all_test_groups(groups: list[Group]) -> list[tuple[Group, Gate]]:
    return [
        (group, gate)
        for group in groups
        for gate in group["checks"]
        if gate.get("role") == "tests"
    ]


def _is_test_input(rel: str) -> bool:
    path = PurePosixPath(rel)
    if {"vendor", "node_modules"} & set(path.parts):
        return False
    return (
        any(p.lower() in TEST_FOLDERS or p.endswith("Tests") for p in path.parts[:-1])
        or path.name == "conftest.py"
        or path.name.startswith("test_")
        or path.name.endswith("Tests.swift")
        or path.stem.endswith(("_test", ".test", ".spec"))
    )


@dataclass
class Tally:
    owed: dict[str, dict[tuple[str, str, str], str]] = field(default_factory=dict)
    elsewhere: dict[int, set[tuple[str, str, str]]] = field(default_factory=dict)
    ran: int = 0
    kept: int = 0
    quick: bool = False
    building: bool = False
    unproved: dict[Candidate, tuple[str, str]] = field(default_factory=dict)

    def owe(self, reason: str, cand: Candidate, state: str = "") -> None:
        """Name a proof that this check does not give; `state` is the result of the test run that gave none."""
        path, _, node, _, fix = cand
        self.owed.setdefault(reason, {})[(path, node, fix)] = f"{path}::{node}"
        if state:
            self.unproved[cand] = (reason, state)

    def other_job(
        self, root: Path, owner: tuple[Group, Gate], cand: Candidate, shard: str | None
    ) -> bool:
        path, _, node, _, fix = cand
        if part := other_shard(root, *owner, path, shard):
            self.elsewhere.setdefault(int(part), set()).add((path, node, fix))
        return part is not None

    def missing(
        self,
        root: Path,
        owners: list[tuple[Group, Gate]],
        cand: Candidate,
        shard: str | None,
    ) -> None:
        if not self.other_job(root, owners[0], cand, shard):
            self.owe(no_head(owners), cand)

    def report(self, failed: int) -> None:
        for reason, names in self.owed.items():
            shown = ", ".join(f"`{name}`" for name in names.values())
            print(f"Hard Eng: regression proof owed: {reason}: {shown}.", flush=True)
        for part, keys in sorted(self.elsewhere.items()):
            tests = f"{len(keys)} tests run" if len(keys) > 1 else "1 test runs"
            them = "them" if len(keys) > 1 else "it"
            print(
                f"Hard Eng: regression proof owed: {tests} in shard {part}; that job "
                f"proves {them}.",
                flush=True,
            )
        owed = len(
            {key for names in self.owed.values() for key in names}
            | {key for keys in self.elsewhere.values() for key in keys}
        )
        if self.ran or owed:
            earlier = f" ({self.kept} from an earlier check)" if self.kept else ""
            print(
                f"Hard Eng: regression proofs: {self.ran - failed} proved{earlier}, "
                f"{failed} failed, {owed} owed.",
                flush=True,
            )


def head_refusal(test: str, end: tuple[str, str]) -> str:
    ends, step = end
    return f"{test} {ends}, so it cannot prove the fix; {step}"


def many_classes(path: str, names: list[str]) -> tuple[str, str]:
    """The end of a row whose name more than one class of the test file defines."""
    shown = ", ".join(f"`{name}`" for name in names)
    leaf = names[0].rpartition("::")[2]
    return (
        f"is defined by more than one class ({shown})",
        f"write the class in the row: `{path}::<Class>::{leaf}`",
    )


def no_form(group: Group, gate: Gate) -> tuple[str, str]:
    """The end of a row whose tests gate cannot run one test."""
    key, runner = gate_key(group, gate, None), RUNNERS[group.get("language", "")]
    return (
        f"has no run of its own, as its tests gate {key} has no form that runs this one test",
        f"make that gate run this file with {runner}",
    )


def no_stop(where: str) -> tuple[str, str]:
    """The end of a run that wrote its report and passed the time limit."""
    return (
        f"wrote its report {where}, but its run did not stop within the time limit",
        "make the run of this one test stop by itself first",
    )


def no_start(error: OSError) -> tuple[str, str]:
    return (
        f"has no run at the head ({error})",
        "repair that error and run this check again",
    )


def owed_why(state: str, clash: tuple[str, str] | None, *, expected: bool) -> str:
    """Why the result of a test proves nothing."""
    if clash:
        said, run = clash
        return f"the report says that this test {said}, but its run {run}"
    return WHY[EXPECTED if expected and state == NOT_RUN else state]


def clash_end(said: str, run: str) -> tuple[str, str]:
    """The end at the head of a test whose report says one thing and whose run says another."""
    clean = "make the run of this one test end with exit code 0 first"
    ends = f"{said} at the head by its report, but its run {run}"
    return ends, FIX_HEAD if said == FAILED else clean


def passes_before(path: str, name: str, pre_fix: str) -> str:
    return (
        f"`{path}::{name}` passes on the code before the fix at "
        f"`{pre_fix[:12]}`; it does not reproduce the bug."
    )


def not_red(path: str, name: str, pre_fix: str, code: int, output: str) -> str:
    tail = " ".join(output.strip().splitlines()[-3:])[:200]
    return (
        f"`{path}::{name}` did not run and fail on the pre-fix tree at "
        f"`{pre_fix[:12]}` (exit {code}): {tail}"
    )


def no_gate() -> str:
    if CI_LEAVES.is_set():
        return "this check left its tests gates to CI; the CI run proves it"
    return "no tests gate ran in this check"


def no_head(owners: list[tuple[Group, Gate]]) -> str:
    keys = ", ".join(gate_key(group, gate, None) for group, gate in owners)
    held = f"report of its tests gate {keys} holds"
    if len(owners) > 1:
        held = f"reports of its tests gates {keys} hold"
    return f"the {held} no passing result for it from this check"


def other_shard(
    root: Path, group: Group, gate: Gate, path: str, shard: str | None
) -> str | None:
    from shards import ASSIGNED

    base, parts = ASSIGNED.get((str(root), group["path"], gate["name"]), (root, {}))
    target, home = (root / path).resolve(), base.resolve()
    if not target.is_relative_to(home):
        return None
    part = parts.get(target.relative_to(home).as_posix())
    return part if part != shard else None


def no_parent(fix: str) -> str:
    return f"its fix commit {fix[:12]} has no parent commit"


def blocked(why: str, group: Group, gate: Gate) -> str:
    key = gate_key(group, gate, None)
    language = group.get("language")
    if why == "language" and language:
        return f"Hard Eng has no run before the fix for {language} tests of {key}"
    if why == "language":
        return f"the group of its tests gate {key} names no language"
    if why == "install":
        return (
            f"the install or code generation of {group['path']} failed in this check; "
            "a check after it passes proves it"
        )
    if why == "gate":
        return f"its tests gate {key} failed in this check; {PASSES}"
    return (
        f"its tests gate {key} starts no test runner that Hard Eng can run on the "
        "code before the fix"
    )


def _first(text: str) -> str:
    return (text.strip().splitlines() or [""])[0]


def _block(gates: list[str], others: Others, judged: list[str]) -> list[str]:
    late, rules, red, skipped, edits = others
    lines = [GATE + name for name in sorted(gates)]
    lines += [FAULT + _first(text) for text in late]
    lines += [RULE + _first(text) for text in rules]
    lines += [PROOF + _first(text) for text in red]
    lines += [SKIP + name for name in skipped]
    lines += [EDITS] if edits else []
    lines += [JUDGE + _first(text) for text in judged]
    if lines:
        print(f"{BLOCK} ({len(lines)}):")
        print("\n".join(f"  {line}" for line in lines), flush=True)
    return lines


class Failures(ValueError):
    def __init__(self, entries: list[str]) -> None:
        super().__init__("\n".join(entries))
        self.entries = entries


def raised(
    gates: list[str], late: list[str], rules: list[str], error: ValueError
) -> None:
    judged = error.entries if isinstance(error, Failures) else [str(error)]
    _block(gates, (late, rules, [], [], False), judged)


def recap(gates: list[str], others: Others | None) -> str:
    lines = _block(gates, others or ([], [], [], [], False), [])
    where = f" in {', '.join(sorted(gates))}" if gates else ""
    more = len(lines) - len(gates)
    if more == 1:
        return f"{where}; 1 failure that is not a gate is listed above"
    return (
        f"{where}; {more} failures that are not gates are listed above"
        if more
        else where
    )
