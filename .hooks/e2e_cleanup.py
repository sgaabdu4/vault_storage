"""E2E cleanup: run-id tagging helper, leftovers command check, and hosted E2E full-check dispatch."""

import json
import os
import re
import secrets
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

E2E_CLEANUP_HEADER = "E2E-CLEANUP: Hosted E2E runs must tag created rows, restore mutated accounts in always-run blocks, and verify no leftovers remain:"
DEFAULT_PREFIX = "he-e2e"
TABLE_COUNT_LINE = re.compile(r"^\s*([A-Za-z_][\w.-]*)\s*[:=]\s*(\d+)\s*$")


def run_tag(run_id: str | None = None, *, prefix: str = DEFAULT_PREFIX) -> str:
    """Return a run-scoped tag for E2E-created rows."""
    resolved = (
        run_id
        or os.environ.get("HARD_ENG_E2E_RUN_ID")
        or os.environ.get("GITHUB_RUN_ID")
        or os.environ.get("CI_PIPELINE_ID")
        or f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
    )
    return f"{prefix}-{resolved}"


def is_older_tag(
    tag: str, current_run_id: str, *, prefix: str = DEFAULT_PREFIX
) -> bool:
    """True when `tag` is a run tag created by an earlier E2E run."""
    lead = f"{prefix}-"
    if not tag.startswith(lead):
        return False
    other = tag[len(lead) :]
    if not other or other == current_run_id:
        return False
    if other.isdigit() and current_run_id.isdigit():
        return int(other) < int(current_run_id)
    return other != current_run_id


def _leftovers_command(root: Path) -> list[str] | None:
    path = root / "hard-eng.gates.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    e2e = data.get("e2e") if isinstance(data, dict) else None
    cmd = e2e.get("leftovers") if isinstance(e2e, dict) else None
    if (
        isinstance(cmd, list)
        and cmd
        and all(isinstance(part, str) and part for part in cmd)
    ):
        return list(cmd)
    return None


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_json_leftovers(parsed: object) -> list[tuple[str, int]] | int | None:
    if _is_int(parsed):
        return int(parsed)  # type: ignore[arg-type]
    if isinstance(parsed, dict) and all(_is_int(v) for v in parsed.values()):
        return [(str(k), int(v)) for k, v in parsed.items()]
    if isinstance(parsed, list) and all(
        isinstance(e, dict)
        and isinstance(e.get("table"), str)
        and _is_int(e.get("count"))
        for e in parsed
    ):
        return [(e["table"], int(e["count"])) for e in parsed]
    return None


def _parse_leftovers_output(text: str) -> list[tuple[str, int]] | int | None:
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.isdigit():
        return int(stripped)
    try:
        return _parse_json_leftovers(json.loads(stripped))
    except json.JSONDecodeError:
        pass
    rows: list[tuple[str, int]] = []
    for line in stripped.splitlines():
        if not line.strip():
            continue
        match = TABLE_COUNT_LINE.match(line)
        if not match:
            return None
        rows.append((match[1], int(match[2])))
    return rows or None


def check_leftovers(root: Path, run_id: str | None = None) -> list[str]:
    """Run the project's `e2e.leftovers` command and fail if any tagged rows or changed accounts remain."""
    command = _leftovers_command(root)
    if not command:
        return [
            "hard-eng.gates.json: e2e.leftovers is missing; declare the command that prints 0 when no tagged E2E rows or changed accounts remain"
        ]
    env = dict(os.environ)
    if run_id:
        env["HARD_ENG_E2E_RUN_ID"] = run_id
    done = subprocess.run(
        command,
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f"exit {done.returncode}"
        return [f"e2e.leftovers command failed: {detail}"]
    parsed = _parse_leftovers_output(done.stdout)
    if parsed is None:
        return [
            f"e2e.leftovers must print 0 or table counts, got: {done.stdout.strip()!r}"
        ]
    if isinstance(parsed, int):
        if parsed == 0:
            return []
        return [f"e2e leftovers remain: {parsed} tagged rows or changed accounts"]
    nonzero = [(table, count) for table, count in parsed if count > 0]
    if not nonzero:
        return []
    detail = ", ".join(f"{table}: {count}" for table, count in nonzero)
    return [f"e2e leftovers remain: {detail}"]


def e2e_cleanup_hits(root: Path, texts: dict[str, str]) -> list[str]:
    """Fail when a hosted E2E workflow lacks `if: always()` cleanup or `e2e.leftovers`, or a hosted spec mutates account state without an always-run restore."""
    from e2e_accounts import hosted_spec_hits
    from e2e_workflows import workflow_cleanup_hits

    found, has_hosted, hosted_all, hosted_dirs = workflow_cleanup_hits(texts)
    if has_hosted and _leftovers_command(root) is None:
        found.append(
            "hard-eng.gates.json: hosted E2E job found without `e2e.leftovers`; "
            'add `"e2e": {"leftovers": [<command>]}` that prints 0 when no tagged rows or changed accounts remain'
        )
    found += hosted_spec_hits(texts, hosted_all=hosted_all, hosted_dirs=hosted_dirs)
    return found


def run_cli(root: Path, *, tag_only: bool, run_id: str | None) -> int:
    if tag_only:
        print(run_tag(run_id))
        return 0
    findings = check_leftovers(root, run_id=run_id)
    if findings:
        print("\n".join(findings), file=sys.stderr)
        return 1
    return 0
