import os
import shlex
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

from project_files import UPDATE_BRANCH

MERGED_SKILL = ".agents/skills/trello-coordinator/"
SHOWN_LINES = 40
CONFLICT_HEADING = "has local edits on the same lines as this update."
SETUP_STOPPED = "Setup stopped: "
WHOSE_EDITS = "A person or an agent made these edits, or a Git hook of the project or a stopped update left them."


RERUN = f"then rerun `python3 .hooks/hard-eng.py update`, which leaves that checkout alone. {WHOSE_EDITS}"


def _unhooked(holder: Path) -> str:
    return f"git -C {shlex.quote(str(holder))} -c core.hooksPath={os.devnull}"


def leave_step(holder: Path) -> str:
    """The command that takes the update checkout off its branch with every edit in place. It makes no branch: a new name on that commit would hide a person's commit from the next update."""
    return f"{_unhooked(holder)} switch --detach"


def edits_stay(checkout: Path, holder: Path) -> str:
    """The refusal for edits in `checkout`, which is the update checkout `holder` or a submodule in it."""
    return f"The checkout {checkout} has edits that are not committed. Leave {UPDATE_BRANCH} with `{leave_step(holder)}`; the edits stay in {checkout} with no branch checked out, {RERUN}"


def edits_back(holder: Path) -> str:
    """The step after a stash at the commit of a stopped update: a new branch there takes the edits with no conflict, and with the hooks off no hook writes them again."""
    return f"put the edits back on a new branch of their own with `{_unhooked(holder)} stash branch <branch>`, {RERUN}"


def differs(root: Path, name: str) -> ValueError:
    """The refusal of an update over an installed file the project changed: the base it was built from, the last project commit that changed the file and the step that restores it."""
    from debt_change import marked_branch
    from gate_config import SOURCE_FILE
    from update_pr import generated_commits
    from update_runner import REPAIR_SUBJECT

    try:
        base = marked_branch(root)
    except (OSError, ValueError, subprocess.SubprocessError):
        base = "the base branch"
    text = f"{name} already differs; ask before replacing it. The update is built from {base}"
    listing = ["log", "--full-diff", "--no-renames", "--name-only"]
    done = subprocess.run(
        ["git", *listing, "--format=%x01%h%x1f%s", "HEAD", "--", name],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    commits = generated_commits(done.stdout.splitlines())
    hard_eng = [
        short
        for short, subject, files in commits
        if SOURCE_FILE in files or subject == REPAIR_SUBJECT
    ]
    if commits and commits[0][0] not in hard_eng:
        step = f"git checkout {hard_eng[0]} -- {name}" if hard_eng else f"git rm {name}"
        text += f"; its commit {commits[0][0]} changed it last. Restore the file through a PR on {base}: `{step}`"
    return ValueError(
        f"{text}. To change a Hard Eng file, report the fault to Hard Eng instead of editing the installed file."
    )


def conflict_blocks(merged: str, limit: int | None = SHOWN_LINES) -> str:
    """The conflict blocks of a merge, local lines first, cut after `limit` lines when set."""
    shown: list[str] = []
    inside = False
    for line in merged.splitlines():
        inside = inside or line.startswith("<<<<<<< ")
        if inside:
            shown.append(line)
        inside = inside and not line.startswith(">>>>>>> ")
    if limit is not None and len(shown) > limit:
        shown = [*shown[:limit], "..."]
    return "\n".join(shown)


def refusal_reason(stderr: str) -> str:
    """The error after setup's stop mark, so an earlier notice is no part of it, else the last lines; a conflict message keeps its blocks, one per line."""
    _, marked, error = stderr.rpartition(SETUP_STOPPED)
    lines = (error if marked else stderr).strip().splitlines()
    heading = next(
        (n for n, line in enumerate(lines) if CONFLICT_HEADING in line), None
    )
    if heading is None:
        return " | ".join(lines if marked else lines[-5:])
    return "\n".join(lines[heading:])


def _run_merge_file(
    target: Path, old: Path, new: Path, *, theirs: bool = False
) -> "subprocess.CompletedProcess[str]":
    head = ["git"] if theirs else ["git", "-c", "merge.conflictStyle=merge"]
    flags = (
        ["--theirs"]
        if theirs
        else ["-L", "local lines", "-L", "installed lines", "-L", "update lines"]
    )
    return subprocess.run(
        [*head, "merge-file", "-p", *flags, str(target), str(old), str(new)],
        capture_output=True,
        text=True,
        check=False,
    )


def _conflict_error(name: str, merged: str) -> ValueError:
    from hook_chain import SETUP_COMMAND

    return ValueError(
        f"{name} {CONFLICT_HEADING}\n"
        "Each block below shows the local lines, then the update's lines:\n"
        f"{conflict_blocks(merged)}\n"
        f"In {name}, put the update's lines in place of those local lines. "
        "To keep your own change, add it again after this update is in, on "
        "lines that it does not change. If checks on the base branch block "
        f"fixing this first, rerun with `{SETUP_COMMAND} -s -- --take-update` "
        "(or, once this release is installed, "
        "`python3 .hooks/hard-eng.py update --take-update`) to take the "
        "update's lines on overlapping hunks only"
    )


def merge_local_edits(
    name: str,
    target: Path,
    old: Path,
    content: str,
    *,
    take_update: bool = False,
    replaced: dict[str, str] | None = None,
) -> str:
    with tempfile.TemporaryDirectory(prefix="hard-eng-merge-") as folder:
        local = Path(folder) / "local"
        base = Path(folder) / "old"
        new = Path(folder) / "new"
        local.write_text(target.read_text(), newline="\n")
        base.write_text(old.read_text(), newline="\n")
        new.write_text(content.replace("\r\n", "\n"), newline="\n")
        merged = _run_merge_file(local, base, new)
        if merged.returncode == 0:
            resolved = merged.stdout
        elif not (
            1 <= merged.returncode <= 127
            and (blocks := conflict_blocks(merged.stdout, limit=None))
        ):
            detail = merged.stderr.strip() or f"exit {merged.returncode}"
            raise ValueError(f"{name} could not merge local edits: {detail}")
        elif not take_update:
            raise _conflict_error(name, merged.stdout)
        else:
            taken = _run_merge_file(local, base, new, theirs=True)
            if taken.returncode != 0:
                detail = taken.stderr.strip() or f"exit {taken.returncode}"
                raise ValueError(
                    f"{name} could not resolve conflicts with --take-update: {detail}"
                )
            resolved = taken.stdout
            if replaced is not None:
                replaced[name] = blocks
    if name.endswith(".py"):
        try:
            compile(resolved, name, "exec")
        except SyntaxError as error:
            raise ValueError(
                f"{name} does not compile after adding the update to local edits: "
                f"{error.msg}"
            ) from error
    return resolved


def collect_replaced(plan: object, replaced: dict[str, str] | None) -> None:
    """Copy replaced conflict blocks from a `--plan` payload when requested."""
    if replaced is None or not isinstance(plan, dict) or "replaced" not in plan:
        return
    notes = plan["replaced"]
    if not isinstance(notes, dict) or not all(
        isinstance(name, str) and isinstance(blocks, str)
        for name, blocks in notes.items()
    ):
        raise TypeError("Setup plan replaced field must map file names to text")
    replaced.update(notes)


def with_replaced_note(summary: str, replaced: dict[str, str]) -> str:
    """Append overlapping merged-skill hunks resolved with `--take-update`."""
    if not replaced:
        return summary
    header = (
        "Resolved overlapping local edits with --take-update "
        "(non-conflicting local lines were kept; re-add any needed "
        "local lines after the update PR merges):"
    )
    parts = [
        summary,
        header,
        *(f"{name}:\n{blocks}" for name, blocks in sorted(replaced.items())),
    ]
    return "\n".join(parts)


def resolve_scaffold_edit(
    root: Path,
    name: str,
    target: Path,
    previous: Path | None,
    content: str,
    *,
    take_update: bool = False,
    replaced: dict[str, str] | None = None,
) -> str:
    """Keep upstream content when unchanged, merge local edits for MERGED_SKILL, else refuse."""
    if target.read_text() == content:
        return content
    old = previous / name if previous is not None else None
    if old is None or not old.is_file():
        raise differs(root, name)
    if target.read_bytes() == old.read_bytes():
        return content
    if not name.startswith(MERGED_SKILL):
        raise differs(root, name)
    return merge_local_edits(
        name, target, old, content, take_update=take_update, replaced=replaced
    )


def refuse_untracked_overlap(
    root: Path,
    tip: str,
    landed: str,
    revision: str,
    repair: bool,
    *,
    ignored_only: bool,
    written: frozenset[str] | None = None,
) -> None:
    """The candidate never held this checkout's ignored or untracked files, so a pull could replace them. In a setup rerun, `written` names the files that the run wrote: a file that already holds the bytes the update writes there loses nothing, nor do the written files, so they alone pass; beside another file they are named too, since the next run writes them again from the checkout that the person fixed."""
    from update import local_state

    changed = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", tip, landed],
        cwd=root,
        text=True,
    )
    names = list(filter(None, changed.split("\0")))
    if not names:
        return
    parents = {
        str(parent)
        for name in names
        for parent in Path(name).parents
        if parent != Path(".")
        and ((root / parent).is_symlink() or (root / parent).is_file())
    }
    states = ("!! ",) if ignored_only else ("?? ", "!! ")
    found = [
        line[3:]
        for line in local_state(root, [*names, *sorted(parents)])
        if line.startswith(states)
    ]
    if found and written is not None:
        same = landed_bytes(root, landed, found)
        found = [name for name in found if name not in same]
    if not set(found) <= (written or frozenset()):
        from hook_chain import SETUP_COMMAND
        from update_runner import remember_failure, update_attempt

        error = ValueError(
            "The update would replace local files that Git does not track: "
            + ", ".join(found)
            + f"; move or rename them, then rerun setup to retry: {SETUP_COMMAND}"
        )
        if not repair:
            remember_failure(root, update_attempt(tip, revision), error)
        raise error


def landed_bytes(root: Path, landed: str, names: list[str]) -> set[str]:
    """The names whose plain file holds the same bytes as the file that `landed` puts there."""
    from plan_texts import batch_git_blobs

    files = [
        name
        for name in names
        if (root / name).is_file() and not (root / name).is_symlink()
    ]
    blobs = batch_git_blobs(root, [f"{landed}:{name}" for name in files])
    return {
        name
        for name in files
        if blobs.get(f"{landed}:{name}") == (root / name).read_bytes()
    }


SETUP_WRITABLE_NAMES = frozenset(
    {
        "hard-eng.gates.json",
        "biome.json",
        "biome.jsonc",
        "pyproject.toml",
        "package.json",
        "analysis_options.yaml",
        "pubspec.yaml",
        "deno.json",
        "deno.jsonc",
        "setup.cfg",
        "fallow.json",
        "fallow.jsonc",
        ".fallowrc.json",
        ".fallowrc.jsonc",
        "fallow.toml",
        ".fallow.toml",
        "knip.json",
        "knip.jsonc",
        "tsconfig.json",
        ".semgrepignore",
        "pre-push",
        ".dart-decimaterc.json",
    }
)
OLD_GENERATION = (
    ".hard-eng/bootstrap.sh",
    ".hard-eng/hook.sh",
    "AGENTS.override.md",
    ".github/instructions/hard-eng.instructions.md",
)
SETUP_ROOT_FILES = frozenset(
    {
        ".gitignore",
        ".gitattributes",
        ".gitleaks.toml",
        ".mcp.json",
        ".importlinter",
        ".pre-commit-config.yaml",
        ".github/hard-eng.yml",
        ".github/mcp.json",
        ".agents/mcp_config.json",
        ".codex/config.toml",
        "scripts/local-stack.sh",
        "hard-eng.debt.json",
    }
)


DART_PLUGIN_KEY_RE = (
    r"(^[[:space:]]+|plugins:[[:space:]]*\{[^}]*)"
    r"(flutter_skill_lints|riverpod_lint)[[:space:]]*:"
)
WORKFLOW_MIGRATION_RE = r"hard-eng-tools/|\./\.github/workflows/hard-eng\.yml"


def _grep_revision(
    root: Path, revision: str, pattern: str, paths: list[str]
) -> set[str]:
    if not paths:
        return set()
    specs = [f":(literal){name}" for name in paths]
    command = ["git", "grep", "-l", "-z", "-E", pattern, revision, "--", *specs]
    try:
        listed = subprocess.run(
            command, cwd=root, capture_output=True, text=True, check=False
        )
    except OSError:
        return set(paths)
    if listed.returncode == 1:
        return set()
    if listed.returncode != 0:
        return set(paths)
    prefix = f"{revision}:"
    return {entry.removeprefix(prefix) for entry in listed.stdout.split("\0") if entry}


def matched_setup_yaml(
    root: Path, point: str, revision: str, paths: list[str]
) -> set[str]:
    """Subset of modified YAML `paths` carrying setup-migrated markers (base `point` for workflows, `revision` for Dart)."""
    workflows = [
        name
        for name in paths
        if PurePosixPath(name).parent == PurePosixPath(".github/workflows")
    ]
    dart_yaml = [name for name in paths if name not in set(workflows)]
    return _grep_revision(
        root, point, WORKFLOW_MIGRATION_RE, workflows
    ) | _grep_revision(root, revision, DART_PLUGIN_KEY_RE, dart_yaml)


def _exact_setup_written(name: str) -> bool:
    from agent_hooks import CLAUDE_WRAPPERS
    from hook_chain import WORKTREE_HOOKS
    from mcp_setup import COPILOT_HOOKS
    from update import maybe_installed

    path = PurePosixPath(name)
    return (
        maybe_installed(name)
        or name in SETUP_ROOT_FILES
        or name in OLD_GENERATION
        or path.name in CLAUDE_WRAPPERS
        or path.name.removesuffix(".project") in WORKTREE_HOOKS
        or (path.parent.as_posix() == COPILOT_HOOKS and path.suffix == ".json")
        or (name.startswith(".agents/plugins/") and name.endswith("/mcp_config.json"))
        or name.startswith(
            (".codex/", ".cursor/", ".husky/", ".context-mode/", ".codebase-memory/")
        )
        or path.name in SETUP_WRITABLE_NAMES
        or path.name.endswith(".hard-eng-project")
        or (path.name.startswith("tsconfig.") and path.suffix in {".json", ".jsonc"})
    )


def is_ambiguous_setup_yaml(name: str, kind: str, *, has_dart: bool = False) -> bool:
    """Modified YAML/workflow path that setup only edits when it carries migration markers."""
    if kind[:1] != "M" or _exact_setup_written(name):
        return False
    path = PurePosixPath(name)
    if path.suffix not in {".yml", ".yaml"}:
        return False
    if path.parent == PurePosixPath(".github/workflows"):
        return True
    return has_dart and path.parts[0] not in {".github", ".gitlab"}


def maybe_setup_written(name: str, kind: str = "", *, has_dart: bool = False) -> bool:
    """Whether `name` is a path Hard Eng's update or setup can write."""
    return _exact_setup_written(name) or is_ambiguous_setup_yaml(
        name, kind, has_dart=has_dart
    )


def setup_may_write(name: str) -> bool:
    """Whether an update or setup pass can write `name` in any project, before any fetch or tree plan."""
    return maybe_setup_written(name, "M", has_dart=True)


def old_generation_files(root: Path) -> list[str]:
    return [
        name
        for name in OLD_GENERATION
        if (root / name).is_file()
        and (root / name).resolve() == root.resolve() / name
        and "Generated by Hard Eng"
        in (root / name).read_text(errors="replace").split("<!-- hard-eng:end -->")[-1]
    ]


def exclude_block(root: Path) -> tuple[Path, str] | None:
    """The shared exclude file without the old markers; worktrees may still need its patterns."""
    command = ["git", "rev-parse", "--path-format=absolute", "--git-path"]
    path = subprocess.check_output([*command, "info/exclude"], cwd=root, text=True)
    exclude = Path(path.strip())
    text = exclude.read_text() if exclude.is_file() else ""
    start, end = (
        "# >>> hard-eng repository fallback >>>",
        "# <<< hard-eng repository fallback <<<",
    )
    if start not in text or end not in text:
        return None
    lines = text.splitlines(keepends=True)
    return exclude, "".join(line for line in lines if line.strip() not in {start, end})


def verify_target_repo(root: Path, source: Path) -> None:
    if root == source:
        raise ValueError(
            "Run setup against the target project, not the scaffold source"
        )
    git_root = subprocess.check_output(
        ["git", "rev-parse", "--show-toplevel"], cwd=root, text=True
    ).strip()
    if Path(git_root).resolve() != root:
        raise ValueError("Run setup from the target Git repository root")


def validate_destinations(root: Path, changes: dict[str, str], hook: Path) -> None:
    import os

    from update import retired_link

    for name in (*changes, os.path.relpath(hook, root)):
        target = root / name
        for path in (target, *target.parents):
            if path == root:
                break
            if (path == hook and path.is_symlink()) or retired_link(root, path):
                continue
            if path.is_symlink():
                raise ValueError(
                    f"{path.relative_to(root)} is a symlink; preserve it and ask before changing it"
                )
            if path.exists() and (
                not path.is_file() if path == target else not path.is_dir()
            ):
                raise ValueError(f"Conflicting destination {path.relative_to(root)}")


def install_record(
    source: Path,
    root: Path,
    unused: set[str],
    changes: dict[str, str],
    scaffold: tuple[str, ...],
) -> None:
    from debt_update import updated_debt
    from gate_config import SOURCE_FILE, json_file

    revision = None
    if not subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=source, text=True
    ):
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=source, text=True
        ).strip()
    skills = (source / ".agents/skills").iterdir()
    names = sorted(s.name for s in skills if s.is_dir() and s.name not in unused)
    changes[SOURCE_FILE] = json_file(
        root, {"revision": revision, "skills": names, "files": sorted(scaffold)}
    )
    updated_debt(root, changes)
