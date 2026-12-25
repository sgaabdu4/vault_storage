"""The plans a branch changes, read at a revision, and the answers they hold: `Review declined:` and `Decision:` lines."""

import subprocess
from collections.abc import Sequence
from pathlib import Path

from plan_parent import outside_code
from plans import is_plan_path
from project_files import keep


def held_plans(root: Path, head: str) -> list[Path]:
    """The plans that the commit `head` holds."""
    return list(
        keep(
            "listings",
            ("held_plans", str(root), head),
            lambda: _listed_plans(root, head),
        )
    )


def _listed_plans(root: Path, head: str) -> list[Path]:
    listed = subprocess.check_output(
        ["git", "ls-tree", "-r", "-z", "--full-tree", head], cwd=root, text=True
    )
    entries = (entry.split("\t", 1) for entry in listed.split("\0") if entry)
    return sorted(
        root / name
        for meta, name in entries
        if meta.startswith("100") and is_plan_path(Path(name))
    )


def held_changed(root: Path, point: str, head: str) -> set[str]:
    """The files that differ between `point` and the commit `head`."""
    listed = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", point, head, "--"],
        cwd=root,
        text=True,
    )
    return set(listed.split("\0")) - {""}


def batch_git_texts(root: Path, specs: Sequence[str]) -> dict[str, str]:
    return {
        spec: blob.decode(errors="replace")
        for spec, blob in batch_git_blobs(root, specs).items()
    }


def batch_git_blobs(root: Path, specs: Sequence[str]) -> dict[str, bytes]:
    if not specs:
        return {}
    out = subprocess.run(
        ["git", "cat-file", "--batch"],
        cwd=root,
        input=("\n".join(specs) + "\n").encode(),
        capture_output=True,
        check=True,
    ).stdout
    blobs = {}
    pos = 0
    for spec in specs:
        end = out.find(b"\n", pos)
        if end < 0:
            break
        parts = out[pos:end].split()
        pos = end + 1
        if len(parts) != 3 or not parts[2].isdigit():
            continue
        size = int(parts[2])
        if parts[1] == b"blob":
            blobs[spec] = out[pos : pos + size]
        pos += size + 1
    return blobs


def _blob_text(root: Path, revision: str, name: str) -> str | None:
    return _read_text(root, f"{revision}:{name}")


def _read_text(root: Path, spec: str) -> str | None:
    result = subprocess.run(
        ["git", "cat-file", "blob", spec],
        cwd=root,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    return result.stdout if result.returncode == 0 else None


def _plan_diff_entries(
    status: Sequence[str],
) -> tuple[list[tuple[str, str]], list[str]]:
    kept: list[tuple[str, str]] = []
    deleted: list[str] = []
    for kind, name in zip(status[0::2], status[1::2], strict=False):
        if not name or not is_plan_path(Path(name)):
            continue
        if kind[:1] == "D":
            deleted.append(name)
        else:
            kept.append((kind, name))
    return kept, deleted


def _deleted_plan_blobs(
    root: Path,
    point: str,
    changed: Sequence[tuple[str, str]],
    deleted: Sequence[str],
) -> list[str]:
    if not deleted or not any(kind[:1] == "A" for kind, _ in changed):
        return []
    return [
        blob for old in deleted if (blob := _blob_text(root, point, old)) is not None
    ]


def _is_unedited_plan(
    root: Path,
    point: str,
    kind: str,
    name: str,
    after: str,
    deleted_blobs: Sequence[str],
) -> bool:
    from plan_tests import plan_text_unchanged

    if kind[:1] == "A":
        return any(plan_text_unchanged(old, after) for old in deleted_blobs)
    return plan_text_unchanged(_blob_text(root, point, name), after)


def changed_plan_texts(root: Path, point: str, revision: str) -> list[tuple[str, str]]:
    """The name and text at `revision` of each plan that this branch edits."""
    raw = (
        subprocess.run(
            ["git", "diff", "--name-status", "--no-renames", "-z", point, revision],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        )
        .stdout.strip()
        .split("\0")
    )
    changed, deleted = _plan_diff_entries(raw)
    deleted_blobs = _deleted_plan_blobs(root, point, changed, deleted)
    return [
        (name, text)
        for kind, name in changed
        if (text := _blob_text(root, revision, name)) is not None
        and not _is_unedited_plan(root, point, kind, name, text, deleted_blobs)
    ]


def _decline_lines(text: str) -> list[tuple[int, str]]:
    """Each `Review declined:` line outside fenced code blocks, as `(line_number, body)`."""
    prefix = "Review declined:"
    found: list[tuple[int, str]] = []
    for number, raw in outside_code(text):
        stripped = raw.lstrip()
        line = stripped.lstrip("-*+ ").strip()
        if line.startswith(prefix):
            found.append((number, line.removeprefix(prefix).strip()))
    return found


def _valid_decline(body: str) -> bool:
    before, sep, after = body.partition(" :: ")
    return bool(sep and before.strip() and after.strip())


def declined_in(texts: list[tuple[str, str]]) -> list[str]:
    """The `finding :: reason` part of each valid `Review declined:` line in these plan texts."""
    return [
        body
        for _, text in texts
        for _, body in _decline_lines(text)
        if _valid_decline(body)
    ]


def answer_line_errors(content: str) -> list[str]:
    """Format errors on `Review declined:` lines (outside code fences) and `Decision:` lines in ux_reference."""
    errors = [
        f"line {number}: Review declined needs `<finding> :: <reason>` with both finding and reason"
        for number, body in _decline_lines(content)
        if not _valid_decline(body)
    ]
    if "Decision:" in content and any(
        line.strip().startswith("Decision:") for line in content.split("\n")
    ):
        from decision_lines import scan_decisions

        errors.extend(
            f"ux_reference line {number}: Decision needs `<choice> — <owner's words>` "
            "with a given approval, not a pending one"
            for number, _, match in scan_decisions(content)
            if match is None
        )
    return errors


def decided_in(texts: list[tuple[str, str]]) -> list[str]:
    """Each `Decision:` line in these plan texts as `<plan>:<line> owner decision :: <line>`, the form that the reviewer reads beside the declined findings; raises on a line that look would refuse."""
    from decision_lines import plan_decisions

    return [
        f"{place} owner decision :: {line}"
        for name, text in texts
        for place, line, _ in plan_decisions(name, text)
    ]


def decided_places(texts: list[tuple[str, str]]) -> list[str]:
    """The `file:line` of each dated `Decision:` line in these plan texts: a finding answers only by citing the line itself, and any dated line answers it. Look reads the same lines but answers a look item only with a line whose quoted owner words name the item. A line that the parser refuses answers nothing here, and a new review refuses it."""
    if not texts:
        return []
    from decision_lines import scan_decisions

    return [
        f"{name}:{number}"
        for name, text in texts
        for number, _, decision in scan_decisions(text)
        if decision and decision.dated
    ]
