"""Old findings recorded at install or update, which each later PR shrinks by a tenth of the total."""

import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import cast

from gate_config import DEBT_FILE, WAITING_ASK, Gate, Group
from project_files import GIT_LISTING, git_file, read_project_file
from scan_findings import SEMGREP_STOPPED, scan_unjudged

JUDGED = "judged.txt"
WORD_CHARACTER = re.compile(r"\w")
DIGIT_RUN = re.compile(r"\d+")
COUNTED_WORDS = re.compile(r"(?<!\w)N((?: \w+){1,2})")
WORD = re.compile(r"\w+")
SPACE_RUN = re.compile(r"[ \t]+")
TIME = re.compile(r"(?<!\w)N(?:\.N)?(?:ns|[µu]s|ms|s)(?!\w)")
RULE_FOLDER = re.compile(r"[\w.-]*hard-eng-rules\.")
CODE_FRAME = re.compile(r"[> ]*(?:N[ ]*)*[│|]")

SUMMARY = re.compile(r"\W*Some (?:errors|warnings) were emitted while running checks")
# Ruff's fix advice for a finding, and its count of fixes: they change with the code near an old finding.
RUFF_HINT = re.compile(
    r"help: |note: |- |N \+ |N (?:\w+ )?fix |\[\*\] N fixabl|No fixes available"
)
GATE_OUTPUT_LIMIT = 8000
DEBT_LINE = re.compile(r"(?m)^DEBT (\S+) @ (\S+):.*$")
# Failing tests, broken installs and leaked secrets are never old findings to keep.
NEVER = {"tests", "lockfiles", "secrets-files", "secrets-history"}
NEVER_FINDINGS = re.compile(
    r"next-frame-call-(?:javascript|dart)(?![\w-])|(?<![\w-])avoid_frame_deferral(?![\w-])"
)
# Rule headers about secrets and switched-off checks; the empty header is a setup step.
NEVER_RULES = frozenset(
    {"HE-NO-SWITCH-OFF", "CI secret upload", "CI production deploy", "CI reuse", ""}
)
PRS = 10
ADOPT = "`python3 .hooks/hard-eng.py adopt`"
DIGITS = "0123456789"
CONFLICT_MARKS = ("<<<<<<<", "=======", ">>>>>>>")
MISSING_SUITE = "HE-PERFORMANCE-SUITE"
SKIPPED_PERFORMANCE = "Performance tests must not be skipped"
PERFORMANCE_REPORTS = frozenset(
    {
        "performance-junit",
        "performance-dart",
        "performance-xcode",
        "performance-budget",
    }
)
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
RUNNER_LINES = re.compile(
    r"^(warning: (The `UV_|`VIRTUAL_ENV=)|mise |(Downloading|Downloaded|Installed|Uninstalled"
    r"|Resolved|Prepared|Audited|Building|Built) )"
)


def osv_findings(path: Path) -> list[str]:
    report = json.loads(path.read_text())
    return [
        f"{item['package']['name']} {item['package']['version']} "
        + ",".join(
            sorted(vulnerability["id"] for vulnerability in item["vulnerabilities"])
        )
        for result in report["results"]
        for item in result["packages"]
        if item.get("vulnerabilities")
    ]


def semgrep_findings(path: Path) -> list[str]:
    report = json.loads(path.read_text())
    return [
        f"{result['check_id']} {result['path']} {result['extra'].get('lines', '')}"
        for result in report["results"]
    ]


def jscpd_findings(path: Path) -> list[str]:
    report = json.loads(path.read_text())
    return [
        f"{clone['firstFile']['name']} {clone['secondFile']['name']} {clone.get('fragment', '')}"
        for clone in report["duplicates"]
    ]


def deptry_findings(path: Path) -> list[str]:
    report = json.loads(path.read_text())
    return [
        f"{issue['error']['code']} {issue['module']} {issue['location']['file']}"
        for issue in report
    ]


# Report types whose findings live in the report file; findings of the others are in the output.
REPORT_FINDINGS: dict[str, Callable[[Path], list[str]]] = {
    "osv": osv_findings,
    "semgrep": semgrep_findings,
    "jscpd": jscpd_findings,
    "deptry": deptry_findings,
}
OUTPUT_REPORTS = {None, "import-linter", "performance-junit"}
# Dead-code reports name each finding's place; the record keeps those lines alone.
PLACED_REPORTS = frozenset({"fallow", "dart-decimate"})
OUTPUTS: dict[str, str] = {}
RAN: dict[str, bool] = {}
# Each blocked coverage reader: the tests gate that failed, and what its preview found when one ran.
BLOCKED: dict[str, tuple[str, Counter[str] | None]] = {}
LATE: list[tuple[Path, str]] = []
AFTER_RUN: list[bool] = []
HELD: list[tuple[list[str], list[str], list[str], ValueError]] = []
UNREADABLE = "unreadable report"


def remember(group: Group, gate: Gate, text: str) -> str:
    """Keep a gate's output for the debt comparison and pass it on."""
    key = f"{group['path']}/{gate['name']}"
    OUTPUTS[key] = f"{OUTPUTS.get(key, '')}\n{text}"
    return text


def unrecordable_performance(root: Path, group: Group, gate: Gate, output: str) -> bool:
    report = gate.get("report", {})
    report_type = report.get("type")
    if gate.get("role") != "performance" and report_type not in PERFORMANCE_REPORTS:
        return False
    if MISSING_SUITE in output or SKIPPED_PERFORMANCE in output:
        return True
    if not isinstance(report_type, str) or not (relative := report.get("path", "")):
        return False
    from performance_reports import has_skipped_performance_tests

    return has_skipped_performance_tests(root / group["path"] / relative, report_type)


def unjudged(root: Path, group: Group, gate: Gate, output: str) -> bool:
    """A failure that says the check itself was not made in full; it is never an old finding to keep."""
    return scan_unjudged(output) or unrecordable_performance(root, group, gate, output)


def never_recorded(found: Counter[str]) -> int:
    """HE-HOT-PATH: the lines of zero-delay and next-frame findings, which are never old findings to keep."""
    return sum(count for line, count in found.items() if NEVER_FINDINGS.search(line))


def debtable(found: Counter[str], ruff: bool) -> Counter[str]:
    """The lines that may become debt: those the judge compares, but not the zero-delay and next-frame findings, which the check keeps refusing."""
    return Counter(
        {
            l: n
            for l, n in found.items()
            if not NEVER_FINDINGS.search(l) and not advice(neutral(l), ruff)
        }
    )


def recordable(gate: Gate) -> bool:
    kind = gate.get("report", {}).get("type")
    return gate.get("role") not in NEVER and (
        kind in REPORT_FINDINGS or kind in OUTPUT_REPORTS or kind in PLACED_REPORTS
    )


def placed_findings(kind: str, path: Path, directory: Path) -> Counter[str]:
    """A dead-code report's findings with their places in the neutral form; a failure the report does not explain, or a scan with an analysis note the gate refuses, is unreadable."""
    from fallow_report import REFUSED_NOTE, finding_lines
    from scan_findings import decimate_findings

    found = (
        finding_lines(path, directory) if kind == "fallow" else decimate_findings(path)
    )
    counted = Counter(DIGIT_RUN.sub("N", line) for line in found)
    noted = any(line.split(" ")[1:2] == [REFUSED_NOTE] for line in found)
    return counted + Counter({UNREADABLE: 1}) if noted or not counted else counted


def real_lines(root: Path, group: Group, gate: Gate, output: str) -> list[str]:
    report = gate.get("report", {})
    path = root / group["path"] / report.get("path", "")
    lines = output.splitlines()
    if report.get("stdout") is True and path.is_file():
        lines += path.read_text().splitlines()
    cleaned = [ANSI.sub("", line).replace(str(root), ".").strip() for line in lines]
    if may_run_biome(gate["command"]):
        from debt_update import biome_lines

        cleaned = biome_lines(root, group, gate, cleaned)
    return [
        line
        for line in cleaned
        if line
        and not line.startswith(SEMGREP_STOPPED)
        and not RUNNER_LINES.match(line)
    ]


def may_run_biome(command: list[str]) -> bool:
    return command[0] in {"bun", "bunx", "env"} or any(
        "biome" in word for word in command
    )


def stable_rules(line: str) -> str:
    """Semgrep names a rule from the folder of its rules file; the temp folder is no part of the rule."""
    return RULE_FOLDER.sub("agents.skills.he.semgrep.", line)


def fingerprints(root: Path, group: Group, gate: Gate, output: str) -> Counter[str]:
    """Output lines with line numbers, counts and the checkout path made neutral."""
    report = gate.get("report", {})
    path = root / group["path"] / report.get("path", "")
    if (kind := report.get("type")) in PLACED_REPORTS:
        return placed_findings(kind, path, root / group["path"])
    found: Counter[str] = Counter(
        DIGIT_RUN.sub("N", stable_rules(line))
        for line in real_lines(root, group, gate, output)
    )
    extract = REPORT_FINDINGS.get(report.get("type"))
    if extract is not None and path.is_file():
        try:
            found.update(map(stable_rules, extract(path)))
        except (ValueError, KeyError, TypeError, AttributeError):
            found[UNREADABLE] += 1
    return found


def neutral(line: str) -> str:
    """The line with the words after a count in one form, so 1 error and 2 errors match."""

    def singular(word: re.Match[str]) -> str:
        return word.group().removesuffix("s").removesuffix("e")

    return COUNTED_WORDS.sub(
        lambda counted: "N" + WORD.sub(singular, counted.group(1)),
        TIME.sub("Ntime", ANSI.sub("", stable_rules(SPACE_RUN.sub(" ", line)))),
    )


def real_forms(lines: list[str]) -> dict[str, list[str]]:
    forms: dict[str, list[str]] = {}
    for line in lines:
        forms.setdefault(neutral(DIGIT_RUN.sub("N", line)), []).append(line)
    return forms


def ruff_check(command: list[str]) -> int:
    """The place of the tool word in a `ruff check` command, or -1; only that command prints fix advice."""
    tool = next(
        (i for i, part in enumerate(command) if part.split("@")[0] == "ruff"), -1
    )
    return tool if tool >= 0 and command[tool + 1 : tool + 2] == ["check"] else -1


def without_fixes(command: list[str]) -> list[str]:
    """`fix = true` in ruff's settings makes `ruff check` rewrite files and exit 0."""
    tool = ruff_check(command)
    if tool < 0:
        return command
    return [*command[: tool + 2], "--no-fix", *command[tool + 2 :]]


def advice(form: str, ruff: bool) -> bool:
    """A code frame, summary or fix advice: output that shows a finding but is none."""
    found = CODE_FRAME.match(form) or SUMMARY.match(form)
    return bool(found or (ruff and RUFF_HINT.match(form)))


def by_form(lines: Counter[str], ruff: bool = False) -> Counter[str]:
    forms: Counter[str] = Counter()
    for line, count in lines.items():
        if not advice(form := neutral(line), ruff):
            forms[form] += count
    return forms


def still_found(old: Counter[str], current: Counter[str]) -> Counter[str]:
    """Recorded lines whose form the current run still has, in their recorded spelling."""
    available = by_form(current)
    kept: Counter[str] = Counter()
    for line, count in old.items():
        taken = min(count, available[neutral(line)])
        if taken:
            kept[line] = taken
            available[neutral(line)] -= taken
    return kept


class Record:
    """Recorded lines per gate and per rule, and one schedule per install or update: the lines it added and the PRs counted since."""

    def __init__(
        self,
        gates: dict[str, Counter[str]],
        rules: dict[str, Counter[str]],
        schedules: list[tuple[int, int]] | None = None,
        pending: str = "",
    ) -> None:
        self.gates, self.rules, self.pending = gates, rules, pending
        self.schedules = [(self.lines(), 0)] if schedules is None else schedules

    def lines(self) -> int:
        return sum(
            found.total() for found in (*self.gates.values(), *self.rules.values())
        )

    def allowed(self) -> int:
        return sum(-(-total * (PRS - prs) // PRS) for total, prs in self.schedules)

    def counted(self) -> list[tuple[int, int]]:
        return [(total, min(PRS, prs + 1)) for total, prs in self.schedules]

    def text(self) -> str:
        tables = {
            name: {
                key: dict(sorted(found.items())) for key, found in sorted(table.items())
            }
            for name, table in (("gates", self.gates), ("rules", self.rules))
        }
        schedules = [{"total": total, "prs": prs} for total, prs in self.schedules]
        pending = {"pending": self.pending} if self.pending else {}
        recorded = {"version": 1, **pending, "schedules": schedules, **tables}
        return json.dumps(recorded, indent=2) + "\n"


def counts(table: object) -> dict[str, Counter[str]] | None:
    if not isinstance(table, dict) or not all(
        isinstance(lines, dict)
        and all(type(count) is int and count > 0 for count in lines.values())
        for lines in table.values()
    ):
        return None
    return {key: Counter(lines) for key, lines in table.items()}


def schedule_list(value: object) -> list[tuple[int, int]] | None:
    if not isinstance(value, list):
        return None
    pairs = [
        (item.get("total"), item.get("prs")) for item in value if isinstance(item, dict)
    ]
    schedules = [
        (total, prs)
        for total, prs in pairs
        if type(total) is int and type(prs) is int and total >= 0 and 0 <= prs <= PRS
    ]
    return schedules if len(schedules) == len(value) else None


def parse(debt: object) -> Record:
    if isinstance(debt, dict) and debt.get("version") == 1:
        gates, rules = counts(debt.get("gates")), counts(debt.get("rules", {}))
        given, pending = debt.get("schedules"), debt.get("pending")
        schedules = None if given is None else schedule_list(given)
        if (
            gates is not None
            and rules is not None
            and (given is None or schedules or (pending and schedules == []))
            and (pending is None or (type(pending) is str and pending))
        ):
            return Record(gates, rules, schedules, pending or "")
    raise ValueError(
        f"{DEBT_FILE} must hold version 1, positive counts per gate and rule, "
        f"and schedules of a whole total and prs from 0 to {PRS}"
    )


def holds_record_only(path: Path) -> bool:
    """The file is the debt record and nothing else: each field is one of the record's own with the value it keeps, and no key comes twice."""

    def once(pairs: list[tuple[str, object]]) -> dict[str, object]:
        if len(found := dict(pairs)) != len(pairs):
            raise ValueError("a key comes twice")
        return found

    try:
        data = json.loads(path.read_text(), object_pairs_hook=once)
        kept: dict[str, object] = json.loads(parse(data).text())
    except (OSError, ValueError, RecursionError):
        return False
    return cast("dict[str, object]", data).items() <= kept.items()


def conflicted(root: Path) -> bool:
    path = root / DEBT_FILE
    return path.is_file() and any(
        line[:7] in CONFLICT_MARKS and line[7:8] in {"", " "}
        for line in path.read_text().splitlines()
    )


def load_record(root: Path) -> Record | None:
    if not os.path.isfile(f"{root}/{DEBT_FILE}"):
        return None
    path = root / DEBT_FILE
    try:
        return parse(read_project_file(path, root))
    except ValueError:
        if conflicted(root):
            raise ValueError(
                f"{DEBT_FILE} holds merge conflict marks; run {ADOPT} to rebuild it from the base, then `git add {DEBT_FILE}`"
            ) from None
        raise


def base_record(root: Path, base: str) -> Record | None:
    text = git_file(root, base, DEBT_FILE)
    return None if text is None else parse(json.loads(text))


def repair_counts(root: Path, tip: str) -> bool:
    """The record of the base counts a fix there; a record that cannot be read counts as one."""
    from debt_change import own_record

    try:
        return own_record(root, tip) is not None
    except ValueError:
        return True


def changed_gate_paths(root: Path, base: str) -> set[str] | None:
    """The packages whose recorded gate lines differ from the base; rule lines belong to no package."""
    try:
        before, current = base_record(root, base), load_record(root)
    except ValueError:
        return None
    empty: dict[str, Counter[str]] = {}
    old, new = (empty if r is None else r.gates for r in (before, current))
    return {
        key.rpartition("/")[0]
        for key in old.keys() | new.keys()
        if old.get(key) != new.get(key)
    }


def shared_names(root: Path, base: str, names: set[str]) -> set[str]:
    """The names that choose the shared checks: the debt record adds no gate unless a shared gate's lines changed."""
    paths = changed_gate_paths(root, base) if DEBT_FILE in names else None
    return names if paths is None or "." in paths else names - {DEBT_FILE}


def load(root: Path) -> dict[str, Counter[str]]:
    record = load_record(root)
    return {} if record is None else record.gates


def growth(new: Record, old: Record) -> dict[str, int]:
    """The lines per gate or rule that `new` holds beyond `old`."""
    grown: dict[str, int] = {}
    for name, table, before in (
        ("", new.gates, old.gates),
        ("rule ", new.rules, old.rules),
    ):
        for key, found in table.items():
            if more := (found - before.get(key, Counter())).total():
                grown[f"{name}{key}"] = more
    return grown


def no_change(root: Path, base: str) -> bool:
    """HEAD is the base itself and no tracked file other than the debt file changed, so there is no PR to count yet."""
    from plans import _git_output

    heads = _git_output(root, "rev-parse", "HEAD", f"{base}^{{commit}}").split()
    if len(set(heads)) > 1:
        return False
    names = _git_output(root, "diff", "--name-only", "--no-renames", "HEAD", "--")
    return all(name == DEBT_FILE for name in names.splitlines())


def update_change(root: Path, base: str) -> bool:
    """The change moves the installed Hard Eng revision, so it may record what the new release finds."""
    from release_history import recorded_revisions

    found = recorded_revisions(root, base)
    return found is not None and found[0] != found[1]


def judge_keeps_gate(root: Path, key: str) -> bool:
    """The update judge of this change keeps the base's lines of the gate `key`, as its update does not run it."""
    from debt_change import judged_update
    from debt_update import update_run
    from gate_config import load_groups
    from plans import default_branch_point
    from project_files import KEPT

    named = cast(
        "tuple[Path, str] | None", KEPT.get("references", {}).get(("freshness base",))
    )
    base = named[1] if named and named[0] == root and named[1] else None
    if not (base := base or default_branch_point(root)):
        return False
    try:
        if not judged_update(root, base):
            return False
        return key not in gate_keys(update_run(root, load_groups(root), base))
    except ValueError:
        return False


def print_new(
    new: Counter[str], recorded: Counter[str], spelling: dict[str, list[str]]
) -> None:
    """Lines of forms with no recorded line first, then the doubtful ones; 20 lines in all."""

    def ordered(forms: list[str]) -> list[str]:
        return sorted(
            (line for form in forms for line in spelling[form]),
            key=lambda line: not WORD_CHARACTER.search(line),
        )

    surely = ordered([form for form in new if not recorded[form]])
    doubtful = [form for form in new if recorded[form]]
    candidates = ordered(doubtful)
    lines = [f"  {line}" for line in surely[:20]]
    if candidates and len(lines) < 20:
        sure_new = sum(new[form] for form in doubtful)
        lines.append(
            f"  {sure_new} of these {len(candidates)} lines are new; the others are recorded:"
        )
        lines.append(
            "  The debt file has no line numbers. Run the tool of this check on the files of this change to find the new ones."
        )
        lines += [f"  {line}" for line in candidates[: 20 - len(surely)]]
    cut = len(surely) + len(candidates) - 20
    print("\n".join(lines + ([f"  {cut} more lines not shown"] if cut > 0 else [])))


def judge_later(root: Path, base: str) -> bool:
    """With no scaffold proof the check runs its gates first; the judge then takes the findings of the changed gates that run held."""
    for held in (RAN, BLOCKED):
        held.clear()
    LATE[:] = [(root, base)]
    return False


def judging_job(shard: str | None) -> bool:
    """The one CI job of each layout that judges an update PR: the check with no --shard, else `rest`, which runs every gate but the sharded tests gates."""
    if shard is None:
        return True
    from ci_jobs import shard_scope

    return shard_scope(shard) == "rest"


def rules_proof(root: Path, base: str | None) -> str | None:
    """The commit and the base that a proof of judged rules names; None when the base is no full commit name, which can move between two jobs, or Git sees a change that the commit does not hold."""
    from project_files import clean_tree

    if not base or len(base) not in (40, 64) or base.strip("0123456789abcdef"):
        return None
    state = clean_tree(root)
    return f"{state[0]} {base}\n" if state and state[1] else None


def mark_rules(root: Path, base: str | None, changed: set[str]) -> None:
    """Leave the proof that the rest job judged the rules of this commit and passed; a run whose scans left the unchanged files out leaves none."""
    from shards import leave_mark
    from whole_project import whole_scan

    if whole_scan(changed) and (proof := rules_proof(root, base)):
        leave_mark(root, "rest", JUDGED, proof)


def rules_judged(root: Path, base: str | None) -> bool:
    """Whether the downloaded files hold the proof of the rest job for this commit and base."""
    from shards import KEPT

    try:
        kept = (root / KEPT / "rest" / JUDGED).read_text()
    except (OSError, UnicodeDecodeError):
        return False
    return kept == rules_proof(root, base)


def judged_late(
    adopt: Callable[..., int],
    failed: list[str],
    shard: str | None,
    root: Path,
    base: str | None,
    refused: tuple[list[str], list[str]] = ([], []),
) -> bool:
    """The deferred judge of this check's update PR, after its own run; the check reports its own failed gates."""
    asked = LATE[:]
    if asked != [(root, base)]:
        LATE.clear()
        return False
    kept = list(failed)
    AFTER_RUN.append(shard == "rest")
    try:
        return bool(adopt(judged=base))
    except ValueError as error:
        HELD[:] = [(kept, *refused, error)]
        raise
    finally:
        LATE.clear()
        AFTER_RUN.clear()
        failed[:] = kept


def show_held(error: Exception) -> None:
    if HELD and (held := HELD.pop())[3] is error:
        from run_recap import raised

        raised(*held)


def judge(root: Path, group: Group, gate: Gate, failed: bool, output: str) -> bool:
    """A gate with debt fails only on findings beyond it, or when listed ones are fixed."""
    RAN[key := f"{group['path']}/{gate['name']}"] = failed
    debt = load(root).get(key)
    if debt is None or gate.get("role") in NEVER or unjudged(root, group, gate, output):
        return failed
    current = fingerprints(root, group, gate, output) if failed else Counter()
    if failed and not current:
        return True
    if timers := never_recorded(current):
        print(
            f"FAIL {gate['name']} @ {group['path']}: {timers} zero-delay or next-frame calls are never recorded as old findings; fix each as its message says"
        )
        return True
    ruff = ruff_check(gate["command"]) >= 0
    if may_run_biome(gate["command"]):
        from debt_update import biome_lines

        debt = Counter(biome_lines(root, group, gate, list(debt.elements())))
    old = by_form(debt, ruff)
    if new := by_form(current, ruff) - old:
        print(f"FAIL {gate['name']} @ {group['path']}: findings beyond {DEBT_FILE}:")
        spelling = {neutral(line): [line] for line in current}
        spelling.update(real_forms(real_lines(root, group, gate, output)))
        print_new(new, old, spelling)
        return True
    if fixed := old - by_form(current, ruff):
        from debt_update import fixed_gate_problem

        if fixed_gate_problem(root, group, gate, key, fixed):
            return True
    print(
        f"DEBT {gate['name']} @ {group['path']}: the failure above holds only the "
        f"{debt.total()} lines recorded in {DEBT_FILE}; no new finding"
    )
    return False


def worktree(root: Path) -> bytes:
    """Tracked changes plus untracked, unignored file contents."""
    untracked = subprocess.check_output(
        [*GIT_LISTING, "ls-files", "--others", "--exclude-standard", "-z"], cwd=root
    ).split(b"\0")
    files = [root / name.decode() for name in untracked if name]
    return subprocess.check_output(["git", "diff"], cwd=root) + b"".join(
        bytes(path) + path.read_bytes() for path in files if path.is_file()
    )


def settled_run(
    root: Path,
    run: Callable[[], object],
    update: bool = False,
    judged: str | None = None,
) -> None:
    """Run the gates; when they fixed files, record what the fixed code still fails with. A counted PR whose record holds no gate line runs none, since it can add none. `judged`: the base CI judges an update against."""
    from debt_blocked import start_recording
    from debt_change import Waiting, recording_base, refuse_new_debt

    base = refuse_new_debt(root, judged)
    try:
        before, updating, merged = recording_base(root, base, update)
    except Waiting:
        return
    start_recording(root, updating)
    current = before if merged or conflicted(root) else load_record(root)
    if current is not None and not current.gates and before and not updating:
        return
    if judged is None:
        from debt_update import enable_send_limits

        enable_send_limits(root)
    from gate_times import second_run

    before = worktree(root)
    run()
    if worktree(root) != before:
        for held in (OUTPUTS, BLOCKED):
            held.clear()
        with second_run():
            run()


def recorded_gates(
    root: Path,
    groups: list[Group],
    failed: set[str],
    outputs: dict[str, str],
    old: dict[str, Counter[str]] | None,
) -> tuple[dict[str, Counter[str]], list[str], Counter[str]]:
    """The gate lines to record, the gates that cannot be recorded, and the new lines left out per gate."""
    from debt_unmatched import held, says_nothing

    gates: dict[str, Counter[str]] = {}
    refused = []
    left_out: Counter[str] = Counter()
    for group in groups:
        for gate in group["checks"]:
            key = f"{group['path']}/{gate['name']}"
            if key not in failed:
                continue
            output = outputs.get(key, "")
            found = fingerprints(root, group, gate, output)
            ruff = ruff_check(gate["command"]) >= 0
            current = debtable(found, ruff)
            unread = says_nothing(root, group, gate, found, output)
            if unread or not recordable(gate) or not current:
                refused.append(key)
                gates.update(held(old, key, unread))
                continue
            left_out[key] = never_recorded(found)
            if old is not None:
                kept = still_found(old.get(key, Counter()), current)
                left_out[key] += (by_form(current, ruff) - by_form(kept, ruff)).total()
                current = kept
            if not left_out[key]:
                del left_out[key]
            if current:
                gates[key] = current
    return gates, refused, left_out


def record(
    root: Path,
    groups: list[Group],
    failed: set[str],
    outputs: dict[str, str],
    ran: list[Group] | None = None,
    update: bool = False,
) -> int:
    """An install, an update or the first PR after an update records what it finds; another PR only drops lines that are gone and counts itself."""
    from debt_blocked import report_blocked
    from debt_change import (
        UPDATE_ALONE,
        Waiting,
        beside_other_work,
        recording_base,
        subject_step,
    )
    from plans import default_branch_point

    base = default_branch_point(root)
    try:
        before, updating, merged = recording_base(root, base, update)
    except ValueError as refused:
        print(refused)
        return int(not isinstance(refused, Waiting))
    head = before if merged or conflicted(root) else load_record(root)
    limit = None if head is None or updating else head
    new, refused, left_out, _, _ = derived(
        root,
        base,
        (groups, groups if ran is None else ran),
        (failed, outputs),
        head,
        limit,
    )
    from gate_times import STOPPED_AT_LIMIT

    report_blocked(groups if ran is None else ran, updating and head is not None)
    first: list[str] = refused if head is None else []
    if blocked := first + sorted((STOPPED_AT_LIMIT & failed) - set(first)):
        print(
            f"These checks must pass before adoption; fix them first: {', '.join(blocked)}"
        )
        return 1
    if beside_other_work(root, base, before, updating, new):
        print(UPDATE_ALONE + (subject_step(root, base) if base else ""))
        return 1
    if updating and before and base is not None:
        from debt_change import release_lines_only

        release_lines_only(root, base, new, before, left_out)
    from debt_schedule import base_note, recorded_schedules
    from debt_unmatched import show_unrecorded

    new.schedules = recorded_schedules(root, base, new, before, head, updating)
    if base is None and head is not None:
        print(f"No base branch was found, so this PR is not counted in {DEBT_FILE}.")
    show_unrecorded(root, (groups, outputs), head, new, left_out, refused)
    return written(root, new, +left_out, base_note(root, base))


def derived(
    root: Path,
    base: str | None,
    run: tuple[list[Group], list[Group]],
    found: tuple[set[str], dict[str, str]],
    head: Record | None,
    limit: Record | None,
    scan_rules: bool = True,
) -> tuple[Record, list[str], Counter[str], Counter[str], list[str]]:
    """The lines `adopt` records on this tree plus unrecordable rule counts and setup notes; an update keeps the head's lines of each gate it did not run or cannot record."""
    from debt_blocked import update_lines
    from debt_rules import known_rule_lines

    gates, refused, left_out = recorded_gates(
        root, run[0], *found, None if limit is None else limit.gates
    )
    if refused and head is None:
        return Record(gates, {}), refused, left_out, Counter(), []
    if head is not None and limit is None:
        update_lines(root, run, found[0], gates, refused, head)
    rules, rule_counts, notes = (
        known_rule_lines(root, base, limit, left_out)
        if scan_rules
        else ({}, Counter(), [])
    )
    return Record(gates, rules), refused, left_out, rule_counts, notes


def gate_keys(groups: list[Group]) -> set[str]:
    return {
        f"{group['path']}/{gate['name']}"
        for group in groups
        for gate in group["checks"]
    }


def added_schedule(new: Record, before: Record) -> list[tuple[int, int]]:
    """An update keeps the running schedules and starts one for the lines it adds."""
    added = sum(growth(new, before).values())
    return before.schedules + ([(added, 0)] if added else [])


def written(root: Path, new: Record, left_out: Counter[str], note: str) -> int:
    path = root / DEBT_FILE
    if not new.lines():
        path.unlink(missing_ok=True)
        print(f"No old findings are left; {DEBT_FILE} is removed.")
    else:
        path.write_text(new.text())
        allowed = new.allowed()
        print(
            f"Recorded {new.lines()} old findings in {DEBT_FILE}; at most {allowed} may stay after this PR.{note}"
        )
        if new.lines() > allowed:
            print(f"Fix {new.lines() - allowed} more of them in this PR.")
    if left_out:
        print(
            f"Did not record {left_out.total()} new findings in {', '.join(left_out)}; "
            "`check` fails until they are fixed."
        )
    return 0


def checked_rules(
    root: Path, base: str | None, screens: bool, quick: bool, stage: str | None
) -> tuple[set[str], list[str]]:
    """#1074: in the full check, rule findings and debt problems wait until the gates have run; only an unreadable gate or debt file, a bad base and a waiting mark stop first. The quick check stops at once. The debt rule judges a follow-up update push from its branch point; the changed-line rules keep `base`."""
    from comments import RuleFindings, validate_rules

    if quick:
        require_shrink(root, debt_point(root, base), full=False)
        return validate_rules(root, base, screens, full=False, stage=stage), []
    current = load_record(root)
    pending = current is not None and current.pending
    refused = _debt_refusals(root, base, current) if pending else []
    if WAITING_ASK in refused:
        raise ValueError("\n".join(refused))
    rule_errors: list[str] = []
    try:
        changed = validate_rules(root, base, screens, full=True, stage=stage)
    except RuleFindings as found:
        changed, rule_errors = found.changed, found.entries
    if not pending:
        refused = _debt_refusals(root, base, current)
    return changed, [*refused, *rule_errors]


def _debt_refusals(root: Path, base: str | None, current: Record | None) -> list[str]:
    try:
        point = debt_point(root, base)
    except ValueError as error:
        return [str(error)]
    return shrink_problems(root, point, True, current=current, loaded=True)


def debt_point(root: Path, base: str | None) -> str | None:
    """The base the debt rule judges from: a follow-up push on a sole or companion-env update branch counts from its branch point."""
    if not (base and os.path.isfile(f"{root}/{DEBT_FILE}")):
        return base
    from debt_change import update_base_point

    return update_base_point(root, base)


def refused_at_end(refused: list[str]) -> bool:
    for message in refused:
        print(f"Hard Eng: {message}", file=sys.stderr, flush=True)
    return bool(refused)


def require_shrink(root: Path, base: str | None, full: bool = True) -> None:
    if problems := shrink_problems(root, base, full):
        raise ValueError("\n".join(problems))


def waiting_problems(
    root: Path, base: str, current: Record, before: Record | None
) -> list[str] | None:
    """An ordinary change that holds or records a waiting mark: it asks for `adopt`, then owes nothing; None when no mark is involved."""
    if current.pending:
        if before is None or not before.pending:
            return [
                f"HE-DEBT-SHRINK-ONLY: only a Hard Eng update marks {DEBT_FILE} as waiting; run {ADOPT}"
            ]
        if no_change(root, base):
            return []
        return [WAITING_ASK]
    if before is None or not before.pending:
        return None
    grown_gates = [key for key in growth(current, before) if key[:5] != "rule "]
    if not grown_gates and current.schedules == added_schedule(current, before):
        return []
    return [
        f"HE-DEBT-SHRINK-ONLY: the PR that records a waiting {DEBT_FILE} keeps each schedule and starts one for the lines it adds; run {ADOPT}"
    ]


def _shrink_at_base(
    root: Path, base: str | None, current: Record, full: bool
) -> list[str]:
    from debt_change import received_base, record_problems, subject_step

    before, updating = received_base(root, base)
    if base is not None and not updating:
        found = waiting_problems(root, base, current, before)
        if found is not None:
            return found
    problems = record_problems(root, base, current, before, updating, full)
    if problems and updating and base and (step := subject_step(root, base)):
        problems[-1] = f"{problems[-1].rstrip('.')}.{step}"
    return problems


def shrink_problems(
    root: Path,
    base: str | None,
    full: bool,
    *,
    current: Record | None = None,
    loaded: bool = False,
) -> list[str]:
    """HE-DEBT-SHRINK-ONLY: only an install or update adds lines; the full check also holds each PR to the schedules."""
    from debt_change import dropped_foreign_mark, kept_mark, refuse_new_debt

    if not loaded:
        current = load_record(root)
    if current is None:
        return dropped_foreign_mark(root, base, None, full)
    try:
        base = refuse_new_debt(root, base)
    except ValueError as error:
        return [str(error)]
    if base is not None and (kept := kept_mark(root, base, current)) is not None:
        return kept
    if dropped := dropped_foreign_mark(root, base, current, full):
        return dropped
    return _shrink_at_base(root, base, current, full)


def bounded(text: str, *, tail: bool = False) -> str:
    if len(text := ANSI.sub("", text)) <= GATE_OUTPUT_LIMIT:
        return text
    note = "\n[gate output cut; rerun check for the full log]\n"
    return note + text[-GATE_OUTPUT_LIMIT:] if tail else text[:GATE_OUTPUT_LIMIT] + note


def keep_debt_lines(shown: str, log: str) -> str:
    """Put each DEBT line of the log right after the FAIL line of its gate, where shown has it."""
    for note in DEBT_LINE.finditer(log):
        failed = re.search(
            rf"(?m)^FAIL {re.escape(note[1])} \(exit \d+;[^\n]* @ {re.escape(note[2])}(?!\S)[^\n]*\n",
            shown,
        )
        if failed:
            shown = shown[: failed.end()] + note[0] + "\n" + shown[failed.end() :]
    return shown
