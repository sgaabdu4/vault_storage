"""`real-service`: run the changed calls one time against a test project and record a run that exits 0; the Complete check and `ship ready` refuse a new `Real service: Passed` line whose plan has no record (HE-REAL-SERVICE-RUN)."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from argparse import Namespace
from datetime import UTC, datetime
from pathlib import Path

RECORDS = "hard-eng/real-service.jsonl"
RUN_SECONDS = 600
TARGET = "a test project file in environments/, or with none, the approved test account"
HOW = "python3 .hooks/hard-eng.py real-service --plan {plan} --target <target> -- <command>"
MCP = "mcp__"


def _git(root: Path, *arguments: str) -> str | None:
    done = subprocess.run(
        ["git", *arguments], cwd=root, capture_output=True, text=True, check=False
    )
    return done.stdout if done.returncode == 0 else None


def _records(root: Path, records: str = RECORDS) -> Path | None:
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return None if common is None else Path(common.strip()) / records


def _target(root: Path, name: str) -> str | None:
    """The test project file that the run gets; a project with none names its approved test account instead."""
    from plan_runs import NOT_TEST_PROJECTS, TEST_ENVIRONMENTS

    folder = root / TEST_ENVIRONMENTS
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    tests = {path.stem for path in files} - NOT_TEST_PROJECTS
    tests = {stem for stem in tests if not stem.endswith(".schema")}
    if (
        Path(name).name != name
        or name.endswith(".schema")
        or (name in NOT_TEST_PROJECTS or (tests and name not in tests))
        or folder.is_symlink()
        or (folder / f"{name}.json").is_symlink()
    ):
        raise ValueError(f"--target {name} is not {TARGET}; never local or production")
    return f"{TEST_ENVIRONMENTS}/{name}.json" if tests else None


def checkout_head() -> tuple[Path, str]:
    """The top folder and the head commit of the checkout that holds the current folder."""
    top = _git(Path.cwd(), "rev-parse", "--show-toplevel")
    head = _git(Path.cwd(), "rev-parse", "HEAD")
    if top is None or head is None:
        raise ValueError("run it inside a Git repository with a commit")
    return Path(top.strip()), head.strip()


def command(args: Namespace) -> int:
    words = args.words[1:] if args.words[:1] == ["--"] else args.words
    try:
        root, head = checkout_head()
        plan = Path(args.plan).resolve().relative_to(root.resolve()).as_posix()
        if not (root / plan).is_file():
            raise ValueError(f"--plan {args.plan} is not a file of this repository")
        target = _target(root, args.target)
        if not words:
            raise ValueError("name the command after --")
    except ValueError as error:
        print(f"real-service: {error}", file=sys.stderr)
        return 2
    return _run(root, plan, (args.target, target), words, head)


def _session_call(root: Path, tool: str) -> str:
    """When the logs of this session and its subagents show that the MCP tool's last call started, for a call after the head commit, with no code change left open, whose result is the reply of the tool and has no error mark; ValueError says why none counts."""
    from capture_fresh import status_entries
    from person_words import newest_call, seconds, session_logs

    try:
        logs = session_logs(os.environ.get("CLAUDE_CODE_SESSION_ID", "")) or (
            session_logs(os.environ.get("CODEX_THREAD_ID", ""))
        )
    except OSError as error:
        why = f"a log of this session cannot be read ({error.strerror})"
        raise ValueError(why) from None
    if not logs:
        raise ValueError("no Claude Code or Codex log of this session was found")
    if (call := newest_call(logs, tool)) is None:
        raise ValueError(f"this session's logs hold no returned call of {tool}")
    at, fault = call
    if fault:
        raise ValueError(f"the last call of {tool} {fault}")
    raw = _git(root, "status", "--porcelain=v1", "-z", "-uall") or ""
    for _, edit in status_entries(raw):
        if not edit.endswith(".md"):
            raise ValueError(
                f"{edit} is not committed; commit it if it belongs to the change, else move it out of the repository, then call {tool} again"
            )
    committed = _git(root, "log", "-1", "--format=%ct")
    if committed is None or seconds(at) < int(committed):
        raise ValueError(
            f"the last call of {tool} ran before the head commit; call it again"
        )
    return at


def _add_records(
    kind: tuple[str, str],
    root: Path,
    head: str,
    proved: list[tuple[str, str]],
    proof: dict[str, object],
) -> int:
    """Add a record with this proof for each `(plan, target)` to the records file of this `(label, records)` kind."""
    label, records = kind
    if (path := _records(root, records)) is None:
        print(f"{label}: the Git folder was not found; no record was written")
        return 1
    branch = (_git(root, "branch", "--show-current") or "").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as file:
        for plan, target in proved:
            entry = {
                "commit": head,
                "branch": branch,
                "plan": plan,
                "target": target,
                **proof,
                "time": datetime.now(UTC).isoformat(timespec="seconds"),
            }
            file.write(json.dumps(entry) + "\n")
    return 0


def _run(
    root: Path, plan: str, target: tuple[str, str | None], words: list[str], head: str
) -> int:
    name, file = target
    kind, proved = ("real-service", RECORDS), [(plan, name)]
    if len(words) == 1 and words[0].startswith(MCP):
        try:
            called = _session_call(root, words[0])
        except ValueError as error:
            print(f"real-service: {error}, so no record was written", file=sys.stderr)
            return 1
        proof: dict[str, object] = {"mcp": words[0], "called": called}
        code = _add_records(kind, root, head, proved, proof)
    else:
        named = {"HARD_ENG_TARGET": file} if file else {}
        code = recorded_run(kind, root, (root, words, named), head, proved)
    if not code:
        print(f"real-service: recorded the run of {plan} on {name} at {head[:12]}")
    return code


def recorded_run(
    kind: tuple[str, str],
    root: Path,
    run: tuple[Path, list[str], dict[str, str]],
    head: str,
    proved: list[tuple[str, str]],
) -> int:
    """Run one command and, when it exits 0, add a record for each `(plan, target)` to the records file of this `(label, records)` kind."""
    label = kind[0]
    cwd, words, named = run
    try:
        done = subprocess.run(
            words,
            cwd=cwd,
            env=os.environ | named,
            capture_output=True,
            timeout=RUN_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        print(
            f"{label}: `{shlex.join(words)}` did not finish, so no record was written: {error}",
            file=sys.stderr,
        )
        return 1
    sys.stdout.buffer.write(done.stdout)
    sys.stdout.flush()
    sys.stderr.buffer.write(done.stderr)
    sys.stderr.flush()
    if done.returncode:
        print(
            f"{label}: the run exited {done.returncode}, so no record was written",
            file=sys.stderr,
        )
        return done.returncode
    digest = hashlib.sha256(done.stdout + done.stderr).hexdigest()
    return _add_records(kind, root, head, proved, {"command": words, "digest": digest})


def _passed_line(text: str) -> str | None:
    """The `Real service: Passed` line of the Verification section, as the plan check reads it."""
    from plan_runs import REAL, RUN_LINE
    from plans import field

    lines = text.splitlines()
    heads = [at for at, line in enumerate(lines) if line.rstrip() == "## Verification"]
    after = lines[heads[0] + 1 :] if heads else []
    ends = [at for at, line in enumerate(after) if line.startswith("## ")]
    verification = "\n".join(after[: ends[0]] if ends else after)
    try:
        match = RUN_LINE.fullmatch(field(verification, REAL))
    except ValueError:
        return None
    return match[0] if match and match[1] == "Passed" else None


def _in_ci() -> bool:
    return bool(os.environ.get("GITHUB_ACTIONS") or os.environ.get("CI"))


def _old_line(root: Path, base: str, plan: str, line: str) -> bool:
    """True when the plan at `base`, or a plan that the branch removed, as a move does, holds the same line."""
    from plans import is_plan_path

    gone = _git(root, "diff", "--name-only", "--no-renames", "--diff-filter=D", base)
    return any(
        _passed_line(_git(root, "show", f"{base}:{name}") or "") == line
        for name in [plan, *(gone or "").splitlines()]
        if is_plan_path(Path(name))
    )


def _recorded(root: Path, plan: str) -> bool:
    """A record of the plan at the head or an ancestor, or made on this branch, whose commits a rebase rewrites."""
    path = _records(root)
    branch = (_git(root, "branch", "--show-current") or "").strip()
    try:
        lines = path.read_text().splitlines() if path else []
    except OSError:
        return False
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("plan") != plan:
            continue
        if branch and entry.get("branch") == branch:
            return True
        at = entry.get("commit")
        if (
            isinstance(at, str)
            and at
            and _git(root, "merge-base", "--is-ancestor", at, "HEAD") is not None
        ):
            return True
    return False


def record_problem(root: Path, plan: str, base: str | None) -> str | None:
    """Why the plan's `Real service: Passed` line is refused: neither the plan at `base` nor a plan that the branch moved away holds it, and no record of the plan is at the head, an ancestor or this branch. CI keeps no record, so it skips this."""
    if _in_ci():
        return None
    line = _passed_line((root / plan).read_text(errors="replace"))
    if line is None or _recorded(root, plan):
        return None
    if base and _old_line(root, base, plan, line):
        return None
    return (
        f"{plan}: no record of this run; run it with `{HOW.format(plan=plan)}`, "
        f"where the target is {TARGET}; it records a run that exits 0, and a line equal to the one at the base needs no record. "
        "For a service reached only through an MCP tool, call it after the last commit and put "
        "`-- mcp__<server>__<tool>` in place of the command (HE-REAL-SERVICE-RUN)"
    )


def record_problems(root: Path, base: str | None) -> list[str]:
    """The refusal of each plan changed since `base`, or the branch point, whose `Real service: Passed` line is new and has no record; none for a release head."""
    from gate_config import changed_files
    from plans import default_branch_point, is_plan_path

    if _in_ci() or (point := base or default_branch_point(root)) is None:
        return []
    problems = [
        problem
        for name in sorted(changed_files(root, point) or ())
        if is_plan_path(Path(name)) and (root / name).is_file()
        if (problem := record_problem(root, name, point)) is not None
    ]
    if problems:
        from ship_record import skips_local_proof

        if skips_local_proof(root, base):
            return []
    return problems
