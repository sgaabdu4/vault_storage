"""The trial join of ready branches onto the remote base tip, in landing order, with no checkout: each member joins, or is named as not joining the base or the members before it (#1401)."""

import os
import shlex
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from ship_actions import OBJECT_ID, remote_base

LIMIT = "Not checked: this joins text only; no check or test ran on the joined tree."
STAMP = {
    "GIT_AUTHOR_NAME": "Hard Eng candidate",
    "GIT_AUTHOR_EMAIL": "candidate@example.invalid",
    "GIT_COMMITTER_NAME": "Hard Eng candidate",
    "GIT_COMMITTER_EMAIL": "candidate@example.invalid",
}
BREAKS = frozenset("\x7f\x85\u2028\u2029")


class GitFailed(Exception):
    """A Git command ended with a result that is neither a join nor a conflict."""


def _run(
    root: Path, args: Sequence[str], text: str | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        input=text,
        env=os.environ | STAMP,
        capture_output=True,
        text=True,
        check=False,
    )


def _failed(done: subprocess.CompletedProcess[str]) -> GitFailed:
    command = shlex.join(done.args)
    return GitFailed(f"`{command}` exited {done.returncode}")


def _checked(root: Path, args: Sequence[str], text: str | None = None) -> str:
    done = _run(root, args, text)
    if done.returncode:
        raise _failed(done)
    return done.stdout


def _resolved(root: Path, names: Sequence[str]) -> list[str]:
    rows = _checked(
        root,
        ["cat-file", "--batch-check=%(objectname)"],
        "".join(f"{name}^{{commit}}\n" for name in names),
    ).split("\n")
    return [row if OBJECT_ID.fullmatch(row) else "" for row in rows[: len(names)]]


def _refusals(
    root: Path, base: str, members: Sequence[str]
) -> tuple[list[str], list[str]]:
    """The lines that refuse the input, and the commit of each member once its names are safe."""
    lines = (
        []
        if base.removeprefix("origin/")
        else [f"Hard Eng: the base {base!a} names no branch; nothing was joined."]
    )
    lines += [
        f"Hard Eng: {name!a} holds a control or line-break character; nothing was joined."
        for name in (base, *members)
        if any(char < " " or char in BREAKS for char in name)
    ]
    if lines:
        return lines, []
    shas = _resolved(root, members)
    seen: dict[str, str] = {}
    for name, sha in zip(members, shas, strict=True):
        if not sha:
            lines.append(f"Hard Eng: Git cannot resolve {name}; nothing was joined.")
        elif sha in seen:
            lines.append(
                f"Hard Eng: {seen[sha]} and {name} name the same commit {sha}; nothing was joined."
            )
        else:
            seen[sha] = name
    return lines, shas


def _join(root: Path, ours: str, member: str) -> tuple[str, str, list[str]]:
    """The result of one join by exit code alone: joined, conflict or none for no shared history, with the tree and the files that Git names."""
    done = _run(
        root,
        [
            "merge-tree",
            "--write-tree",
            "-z",
            "--name-only",
            "--no-messages",
            ours,
            member,
        ],
    )
    tree, *files = done.stdout.split("\0")
    if done.returncode in (0, 1) and OBJECT_ID.fullmatch(tree):
        kind = "conflict" if done.returncode else "joined"
        return kind, tree, [name for name in files if name]
    if done.returncode == 128:
        shared = _run(root, ["merge-base", "--all", ours, member])
        if shared.returncode == 1 and not shared.stdout:
            return "none", "", []
    raise _failed(done)


def _files(names: list[str]) -> str:
    return f"Files: {', '.join(names)}." if names else "Git names no file."


def _member_line(
    root: Path,
    branch: str,
    tip: str,
    head: str,
    member: tuple[str, str],
    before: list[str],
) -> tuple[str, str]:
    """The line of one member, and the tree so far when it joins."""
    name, sha = member
    first, tree, files = _join(root, head, sha)
    if first == "joined":
        return f"{name}: joins.", tree
    second, _, base_files = (
        _join(root, tip, sha) if first == "conflict" else (first, tree, files)
    )
    if second == "none":
        return (
            f"{name}: does not join; Git finds no history here that it shares with the base {branch}.",
            "",
        )
    if second == "conflict":
        return (
            f"{name}: does not join the base {branch} at {tip[:12]}; rebase it onto the base. {_files(base_files)}",
            "",
        )
    return f"{name}: does not join after {', '.join(before)}. {_files(files)}", ""


def _candidate(root: Path, base: str, members: Sequence[str]) -> tuple[list[str], int]:
    refused, shas = _refusals(root, base, members)
    for line in refused:
        print(line, file=sys.stderr)
    if refused:
        return [], 2
    branch = base.removeprefix("origin/")
    try:
        tip = remote_base(root, branch) or ""
        reason = "the remote has no branches"
    except ValueError as error:
        tip, reason = "", str(error)
    if not tip:
        print(
            f"Hard Eng: cannot reach the base {branch} on origin: {reason}.",
            file=sys.stderr,
        )
        return [], 2
    head, tree = tip, ""
    lines: list[str] = []
    joined: list[str] = []
    for index, member in enumerate(zip(members, shas, strict=True)):
        line, joined_tree = _member_line(root, branch, tip, head, member, joined)
        lines.append(line)
        if joined_tree:
            tree = joined_tree
            joined.append(member[0])
            if index < len(members) - 1:
                parents = ["-p", head, "-p", member[1]]
                head = _checked(
                    root, ["commit-tree", tree, *parents, "-m", "candidate"]
                ).strip()
    tree = tree or _checked(root, ["rev-parse", "--verify", tip + "^{tree}"]).strip()
    names = ", ".join(joined) or "none"
    lines += [f"Candidate: base {tip}, tree {tree}, members {names}.", LIMIT]
    return lines, 0 if len(joined) == len(members) else 1


def candidate_command(root: Path, base: str, members: Sequence[str]) -> int:
    try:
        lines, code = _candidate(root, base, members)
    except GitFailed as failed:
        print(
            f"Hard Eng: Git gave no usable result: {failed}; nothing is claimed.",
            file=sys.stderr,
        )
        return 2
    for line in lines:
        print(line)
    return code
