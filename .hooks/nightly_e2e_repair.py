"""Repair-first plan checks for projects with nightly E2E."""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from nightly_e2e import NightlyConfig, _first_err_line, list_open_nightly_issues

ISSUE_REF_RE = re.compile(r"#([1-9][0-9]*)\b")
DEFERRED_IDS_RE = re.compile(r"\((#[1-9][0-9]*(?:\s*,\s*#[1-9][0-9]*)*)\)\s*[,:]?\s*$")
NIGHTLY_DEFER_RE = re.compile(
    r"(?im)^Nightly E2E:\s*N/A — user, this session:\s*(\S.*)$"
)
CLOSES_ISSUE_RE = re.compile(
    r"(?i)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#([1-9][0-9]*)\b"
)
PLAN_CLOSES_RE = re.compile(
    r"(?im)^(?:\s*[-*]\s+)?(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#([1-9][0-9]*)\b"
)
NEGATED_CLOSE_RE = re.compile(
    r"(?i)(?:\b(?:not|never|no|without|don['’]t|doesn['’]t|didn['’]t|won['’]t|cannot|can['’]t)\b[^.;:!?\n,(—–]*$|\b(?:partially|partly|partial|incomplete(?:ly)?|towards?)\s+$|^\s*wip\b\s*[:–—-]?\s*$)"
)
TRAILING_PARTIAL_RE = re.compile(
    r"(?i)^\s*(?:[([\-—–,:]+\s*)?(?:partially|partly|partial|incomplete(?:ly)?|unfinished|wip|not\s+(?:yet\s+)?(?:complete|done|fixed|finished|resolved))\b"
)
REVERT_COMMIT_RE = re.compile(r"(?im)^This reverts commit ([0-9a-f]{7,40})\b\.?$")
REVERT_SUBJ_PREFIX_RE = re.compile(r'^Revert\s+"(.+)"(?:\s|$)')
type IssueDeltas = list[tuple[int, set[int]]]
type CommitDeltas = Mapping[str, tuple[str, IssueDeltas]]


def strip_code_fences(text: str) -> str:
    """Remove Markdown fenced code blocks and blockquote lines before scanning declarations."""
    out: list[str] = []
    fence = ""
    for line in text.splitlines():
        s = line.lstrip()
        if fence:
            if s.startswith(fence):
                fence = ""
            continue
        if s.startswith(("```", "~~~")):
            fence = s[:3]
            continue
        if not s.startswith(">"):
            out.append(line)
    return "\n".join(out)


def _operative_closes(text: str, *, line_start: bool = False) -> set[int]:
    pat = PLAN_CLOSES_RE if line_start else CLOSES_ISSUE_RE
    return {
        int(m.group(1))
        for line in strip_code_fences(text).splitlines()
        for m in pat.finditer(line)
        if not NEGATED_CLOSE_RE.search(line[: m.start()])
        and not TRAILING_PARTIAL_RE.search(line[m.end() :])
    }


def _reverted_deltas(
    targets: Sequence[str], subject: str | None, commit_deltas: CommitDeltas
) -> IssueDeltas:
    matched = [
        ds
        for sha, (_, ds) in commit_deltas.items()
        if any(sha.startswith(target) for target in targets)
    ]
    if not matched and subject is not None:
        titled = [ds for title, ds in commit_deltas.values() if title == subject]
        if len(titled) == 1:
            matched = titled
    return [(-sign, nums) for changes in matched for sign, nums in changes]


def _commit_deltas_for(msg: str, commit_deltas: CommitDeltas) -> IssueDeltas:
    if targets := REVERT_COMMIT_RE.findall(msg):
        lines = msg.splitlines()
        quoted = REVERT_SUBJ_PREFIX_RE.match(lines[0])
        deltas = _reverted_deltas(targets, quoted[1] if quoted else None, commit_deltas)
        subj = lines[0][quoted.end() :] if quoted else lines[0]
        body = "\n".join(
            [subj, *(ln for ln in lines[1:] if not REVERT_COMMIT_RE.match(ln))]
        )
        if own := _operative_closes(body):
            deltas.append((1, own))
        return deltas
    return [(1, _operative_closes(msg))]


def branch_closing_issues(root: Path, base: str, texts: Sequence[str]) -> set[int]:
    """Collect operative non-reverted closing issue numbers from branch commits and plans."""
    counts: dict[int, int] = {}
    commit_deltas: dict[str, tuple[str, IssueDeltas]] = {}
    if base and base != "HEAD":
        cmd = ["git", "log", "--reverse", "--format=%x1e%H%n%B", f"{base}..HEAD"]
        done = subprocess.run(
            cmd, cwd=root, capture_output=True, text=True, errors="replace", check=False
        )
        if done.returncode == 0:
            for chunk in done.stdout.split("\x1e"):
                if "\n" not in chunk:
                    continue
                sha, msg = chunk.split("\n", 1)
                if not (sha := sha.strip()) or not (msg := msg.strip()):
                    continue
                deltas = _commit_deltas_for(msg, commit_deltas)
                commit_deltas[sha] = (msg.partition("\n")[0], deltas)
                for sign, nums in deltas:
                    for n in nums:
                        counts[n] = max(0, counts.get(n, 0) + sign)
    closed = {n for n, c in counts.items() if c > 0}
    for text in texts:
        closed.update(_operative_closes(text, line_start=True))
    return closed


def _trailing_user_quote(defer: str) -> re.Match[str] | None:
    from plan_runs import PERSON_QUOTE

    if not (ms := list(PERSON_QUOTE.finditer(defer))):
        return None
    last = ms[-1]
    before, after = defer[: last.start()].rstrip(), defer[last.end() :].strip()
    return last if before.endswith((",", ":")) and after in ("", ".") else None


def repair_first_problem(
    root: Path,
    config: NightlyConfig,
    plan_paths: Sequence[Path],
    base: str,
    stage: str = "Ready",
) -> str | None:
    """Refuse starting new feature work while open nightly-E2E issues remain unaddressed."""
    if stage == "Draft":
        return None
    texts = [
        strip_code_fences(p.read_text(encoding="utf-8", errors="replace"))
        for p in plan_paths
        if p.is_file()
    ]
    defers = [m.group(1) for t in texts for m in NIGHTLY_DEFER_RE.finditer(t)]
    quoted = [(d, m) for d in defers if (m := _trailing_user_quote(d))]
    deferred_ids = {
        int(n)
        for d, m in quoted
        if (dm := DEFERRED_IDS_RE.search(d[: m.start()]))
        for n in ISSUE_REF_RE.findall(dm.group(1))
    }
    label = config["label"]
    try:
        open_issues = list_open_nightly_issues(root, label)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError) as err:
        return f"Nightly E2E repair-first gate: could not check open `{label}` issues ({_first_err_line(err)}); restore forge connectivity to verify open issues and deferrals"
    if not open_issues:
        return None
    open_ids = {i.number for i in open_issues}
    if open_ids & branch_closing_issues(root, base, texts):
        return None
    uncovered = sorted(open_ids - deferred_ids)
    if quoted and not uncovered:
        return None
    listed = ", ".join(f"#{n}" for n in (uncovered if quoted else sorted(open_ids))[:5])
    hint = 'write `Nightly E2E: N/A — user, this session: <reason> (#<n>), "<user sentence>"` or fix an open issue (`Closes #<n>`)'
    if quoted:
        return f"Nightly E2E repair-first gate: open `{label}` issue(s) ({listed}) are not covered by the plan deferral; {hint}"
    if defers:
        return f"Nightly E2E repair-first gate: open `{label}` issues ({listed}) exist and the plan deferral does not quote the user's words; {hint}"
    return f"Nightly E2E repair-first gate: {len(open_issues)} open `{label}` issue(s) ({listed}) must be fixed before new feature work; {hint}"


def _docs_only_change(root: Path, changed: Sequence[str] | set[str]) -> bool:
    from change_size import configured_packages
    from dependency_graph import owner_language
    from plans import is_documentation, is_plan_capture, plan_folders

    packages = configured_packages(root)
    folders = plan_folders(root)
    return all(
        is_documentation(Path(name), owner_language(packages, name))
        or is_plan_capture(name, folders)
        for name in changed
    )


def check_nightly_repair(
    root: Path,
    cfg: NightlyConfig,
    applicable: Sequence[Path],
    base: str,
    stage: str,
    changed: Sequence[str] | set[str] = (),
) -> None:
    if not applicable and (not changed or _docs_only_change(root, changed)):
        return
    if problem := repair_first_problem(root, cfg, applicable, base, stage):
        raise ValueError(problem)
