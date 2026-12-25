"""Check out a worktree's pinned submodules, reusing a donor checkout's copies when it holds them."""

import re
import subprocess
from pathlib import Path

SUBMODULE_PIN_LINE = re.compile(r"-([0-9a-f]{40}|[0-9a-f]{64}) (.+)")
type MovedPin = tuple[str, str, str]


def query(
    environment: dict[str, str] | None,
    directory: Path,
    *arguments: str,
    guarded: bool = False,
) -> str | None:
    if guarded and environment is not None:
        from worktree_guard import guarded_run

        code, out, _ = guarded_run(["git", *arguments], directory, environment)
        return out if code == 0 else None
    found = subprocess.run(
        ["git", *arguments],
        cwd=directory,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    return found.stdout if found.returncode == 0 else None


def submodule_names(
    tree: Path,
    environment: dict[str, str] | None,
    *,
    ref: str | None = None,
    guarded: bool = False,
) -> dict[str, str]:
    source = ("-f", ".gitmodules") if ref is None else ("--blob", f"{ref}:.gitmodules")
    declared = query(
        environment,
        tree,
        "config",
        *source,
        "-z",
        "--get-regexp",
        r"^submodule\..*\.path$",
        guarded=guarded,
    )
    return {
        path: key.removeprefix("submodule.").removesuffix(".path")
        for key, _, path in (
            entry.partition("\n") for entry in (declared or "").split("\0") if entry
        )
    }


def donor_rewrites(
    tree: Path, donor: Path, environment: dict[str, str] | None
) -> tuple[list[str], list[str]]:
    """Paths of missing submodules that the donor holds at their pinned commit, and the URL rewrites to its copies."""
    query(environment, tree, "submodule", "init")
    names = submodule_names(tree, environment)
    copies: dict[str, Path] = {}
    paths: list[str] = []
    for line in (query(environment, tree, "submodule", "status") or "").splitlines():
        pinned = SUBMODULE_PIN_LINE.fullmatch(line)
        if (
            pinned is None
            or pinned[2] not in names
            or not (donor / pinned[2] / ".git").exists()
        ):
            continue
        url = (
            query(environment, tree, "config", f"submodule.{names[pinned[2]]}.url")
            or ""
        ).strip()
        held = (
            query(environment, donor / pinned[2], "rev-parse", "--absolute-git-dir")
            or ""
        ).strip()
        copy = copies.get(url) or (Path(held) if held else None)
        if (
            url
            and copy
            and query(environment, copy, "cat-file", "-e", f"{pinned[1]}^{{commit}}")
            is not None
        ):
            copies[url] = copy
            paths.append(pinned[2])
    return paths, [
        f"url.{copy.as_uri()}.insteadOf={url}" for url, copy in copies.items()
    ]


def reuse_submodules(
    tree: Path,
    donor: Path,
    environment: dict[str, str] | None,
    timeout: float | None,
) -> None:
    """Clone each submodule the donor holds from the donor's copy, level by level; the rest is left unchanged."""
    if not (tree / ".gitmodules").is_file():
        return
    paths, rewrites = donor_rewrites(tree, donor, environment)
    if paths:
        subprocess.run(
            [
                "git",
                "-c",
                "protocol.file.allow=always",
                *(argument for rewrite in rewrites for argument in ("-c", rewrite)),
                "submodule",
                "update",
                "--quiet",
                "--init",
                "--depth=1",
                "--",
                *paths,
            ],
            cwd=tree,
            env=environment,
            timeout=timeout,
            check=False,
        )
    for path in submodule_names(tree, environment):
        if (tree / path / ".git").exists() and (donor / path / ".git").exists():
            reuse_submodules(tree / path, donor / path, environment, timeout)


def update_submodules(
    tree: Path,
    donor: Path | None = None,
    environment: dict[str, str] | None = None,
    timeout: float | None = None,
) -> None:
    """Check out the pinned submodules, taking them from the donor's copies when it holds the pinned commits."""
    if not (tree / ".gitmodules").is_file():
        return
    if donor is not None:
        reuse_submodules(tree, donor, environment, timeout)
    subprocess.run(
        ["git", "submodule", "update", "--quiet", "--init", "--recursive", "--depth=1"],
        cwd=tree,
        env=environment,
        timeout=timeout,
        check=True,
    )


def moved_pointers(
    tree: Path, old: str, new: str, *, include_ignored: bool = False
) -> list[MovedPin]:
    """The path, the old commit and the new commit of each submodule whose recorded commit differs between two revisions."""
    options = ("--ignore-submodules=none",) if include_ignored else ()
    listing = (
        query(None, tree, "diff-tree", "-r", "-z", "--raw", *options, old, new) or ""
    )
    parts = listing.split("\0")
    moved = []
    for meta, path in zip(parts[0::2], parts[1::2], strict=False):
        before_mode, after_mode, before, after, _ = meta.lstrip(":").split(" ")
        if before_mode == after_mode == "160000":
            moved.append((path, before, after))
    return moved


def submodule_update_policy(tree: Path, name: str, ref: str) -> str:
    key = f"submodule.{name}.update"
    configured = query(None, tree, "config", "--get", key)
    if configured is None:
        configured = query(
            None, tree, "config", "--blob", f"{ref}:.gitmodules", "--get", key
        )
    return (configured or "").strip()


def sync_moved(
    tree: Path, new: str, pins: list[MovedPin], *, checkout_pin: bool = False
) -> list[str]:
    """Check out the newly recorded commit of each moved submodule whose checkout is clean and still at the commit the old revision recorded; one line for each submodule left alone."""
    notices = []
    names: dict[str, str] = submodule_names(tree, None) if checkout_pin else {}
    for path, before, revision in pins:
        checkout = tree / path
        if not (checkout / ".git").exists():
            continue
        head = query(None, checkout, "rev-parse", "HEAD")
        if checkout_pin and (head or "").strip() == revision:
            continue
        status_options = ["--ignore-submodules=all"] if checkout_pin else []
        status = query(None, checkout, "status", "--porcelain", *status_options)
        if head is None or head.strip() != before:
            reason = "its checkout is not at the commit that the old HEAD recorded"
        elif status is None or status.strip():
            reason = "its checkout has local changes"
        elif (
            checkout_pin
            and submodule_update_policy(tree, names.get(path, path), new) == "none"
        ):
            reason = "its update policy skips the changed pointer"
        elif failure := checkout_submodule(tree, path, checkout_pin):
            reason = failure
        else:
            continue
        notices.append(f"Hard Eng: submodule {path} was not synced: {reason}.")
    return notices


def checkout_submodule(tree: Path, path: str, checkout_pin: bool) -> str | None:
    args = ["submodule", "update", "--init"]
    if checkout_pin:
        return run_update_git(
            tree,
            [
                "-c",
                "submodule.recurse=false",
                *args,
                "--no-fetch",
                "--checkout",
                "--",
                path,
            ],
            "check out the new commit",
        )
    code = subprocess.run(
        ["git", *args, "--depth=1", "--", path],
        cwd=tree,
        capture_output=True,
        check=False,
    ).returncode
    return "git could not check out the new commit" if code else None


def run_update_git(
    tree: Path, args: list[str], action: str, *, env: dict[str, str] | None = None
) -> str | None:
    from process_group import run_in_group

    try:
        done = run_in_group(
            ["git", *args],
            cwd=tree,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return f"Git timed out while trying to {action}"
    if done.returncode == 0:
        return None
    detail = " ".join((done.stderr or done.stdout).split())
    return f"Git could not {action}: {detail}" if detail else f"Git could not {action}"


if __name__ == "__main__":
    import sys

    from process_group import drop_git_location

    drop_git_location()
    top = Path((query(None, Path.cwd(), "rev-parse", "--show-toplevel") or ".").strip())
    old, new = sys.argv[1:3]
    for notice in sync_moved(top, new, moved_pointers(top, old, new)):
        print(notice)
