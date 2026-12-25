"""Install a CI-verified upstream revision with an isolated local Git commit."""

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from datetime import datetime
from operator import itemgetter
from pathlib import Path

import agent_hooks
import hook_chain
import source_trees
from gate_config import DEBT_FILE, SOURCE_FILE, load_groups, repository_files
from hook_chain import install_planned_hook, pre_push_missing
from local_edits import (
    collect_replaced,
    exclude_block,
    old_generation_files,
    refusal_reason,
    with_replaced_note,
)
from mcp_setup import retired_settings
from project_files import keep, left_out, tell_once
from project_files import replace_file as atomic_replace_file
from release_history import (
    COMMIT_ID,
    StaleRelease,
    ordered,
    reached_main,
    recorded_revisions,
)
from source_trees import release_scaffold
from submodules import update_submodules
from update_gates import BYTE_PLAN, formatter_pin_changed, validate_gates
from update_runner import (
    NO_NEWER,
    REPAIR_SUBJECT,
    UP_TO_DATE,
    commit_update,
    current_head,
    known_failure,
    rebase_sessions,
    remember_failure,
    tree_entries,
    undo_hooked_commit,
    update_attempt,
    update_blocker,
    uv_run,
)

UPSTREAM = "sgaabdu4/hard-eng"
REPOSITORY = f"https://github.com/{UPSTREAM}.git"
PLAN_TIMEOUT = "setup refused the update: its plan step ran past {:g} seconds"


def github_token() -> str | None:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token and shutil.which("gh"):
        auth = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if auth.returncode == 0:
            token = auth.stdout.strip()
    return token or None


def github_response(endpoint: str, headers: dict[str, str]) -> bytes:
    import http.client
    import urllib.error
    import urllib.request

    import https_open

    auth = {"Authorization": f"Bearer {token}"} if (token := github_token()) else {}
    url = f"https://api.github.com/{endpoint}"
    request = urllib.request.Request(url, headers={**headers, **auth})
    try:
        with https_open.open_https(request, timeout=30) as response:
            return response.read()
    except http.client.HTTPException as error:
        raise OSError(f"GitHub response for {endpoint} was cut short") from error
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as error:
        raise OSError(
            f"Could not reach api.github.com ({error.reason}); "
            "check the network and run the same command again"
        ) from error


def github_json(endpoint: str) -> object:
    return json.loads(
        github_response(endpoint, {"Accept": "application/vnd.github+json"})
    )


def upstream_moved(previous: str) -> bool:
    """One 40-byte request instead of a 100-commit page; an authenticated 304 is free."""
    import urllib.error

    headers = {"Accept": "application/vnd.github.sha", "If-None-Match": f'"{previous}"'}
    try:
        head = github_response(f"repos/{UPSTREAM}/commits/main", headers)
    except urllib.error.HTTPError as error:
        if error.code == 304:
            return False
        raise
    return head.decode().strip() != previous


def verified_revision(revision: str) -> bool:
    report = github_json(f"repos/{UPSTREAM}/commits/{revision}/check-runs?per_page=100")
    if not isinstance(report, dict):
        raise TypeError("GitHub check response must be an object")
    checks: list[dict[str, object]] = [
        check
        for check in report.get("check_runs", [])
        if isinstance(check, dict)
        and check.get("name") == "hard-eng"
        and isinstance(check.get("app"), dict)
        and check.get("app", {}).get("slug") == "github-actions"
    ]
    if not checks:
        return False
    latest = max(checks, key=itemgetter("id"))
    return (
        latest.get("status") == "completed"
        and latest.get("conclusion") == "success"
        and latest.get("head_sha") == revision
    )


def newer_commits(previous: str) -> Iterator[tuple[str, str]]:
    """Each commit of upstream main after `previous`, newest first, as its id and the time it reached main."""
    return reached_main(
        previous,
        lambda page: github_json(
            f"repos/{UPSTREAM}/commits?sha=main&per_page=100&page={page}"
        ),
    )


def latest_verified(previous: str) -> str | None:
    if not upstream_moved(previous):
        return None
    for revision, _ in newer_commits(previous):
        if source_trees.verified(revision, verified_revision):
            return revision
    return None


def moment(text: str | None, what: str) -> datetime:
    if not text:
        raise ValueError(f"the time {what} is unknown")
    return datetime.fromisoformat(text)


def newer_revisions(previous: str, opened: str | None) -> tuple[str | None, str | None]:
    """The newest verified revision after `previous`, and the newest verified one published before the pull request opened at `opened`."""
    if not upstream_moved(previous):
        return None, None
    cutoff = moment(opened, "the pull request was opened")
    newest = None
    for revision, published in newer_commits(previous):
        before = moment(published, "a newer commit was made") < cutoff
        if (newest is not None and not before) or not verified_revision(revision):
            continue
        newest = newest or revision
        if before:
            return newest, revision
    return newest, None


def freshness_notice(
    root: Path, opened: str | None, task: str | None = None
) -> str | None:
    """The notice for a newer verified revision that came after the pull request at `task` opened at `opened`, or None. Raises when a newer verified revision came before it, unless `carried_note` says why that PR may ship first, or when the installed revision is not a published, verified commit."""
    if not (marker := root / SOURCE_FILE).exists():
        return None
    try:
        metadata = json.loads(marker.read_text())
        previous = metadata.get("revision") if isinstance(metadata, dict) else None
        if not isinstance(previous, str) or not COMMIT_ID.fullmatch(previous):
            raise ValueError("installed revision is not a published commit")
        if not verified_revision(previous):
            raise ValueError("installed revision has no passing Hard Eng check")
        newest, before = newer_revisions(previous, opened)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as err:
        raise ValueError(f"Hard Eng freshness could not be verified: {err}") from err
    if before is not None:
        from update_carriers import carried_note
        from update_notices import stale_error

        if task and (note := carried_note(root, before, newest, task)):
            return note
        raise stale_error(root, before)
    if newest is None:
        return None
    from update_notices import newer_notice

    return newer_notice(root, newest)


def fetch_sources(temporary: Path, revision: str, previous: str) -> tuple[Path, Path]:
    source, old = temporary / "source", temporary / "previous"
    subprocess.run(
        [
            "git",
            "clone",
            "--quiet",
            "--filter=blob:none",
            REPOSITORY,
            str(source),
        ],
        check=True,
        timeout=120,
    )
    subprocess.run(
        ["git", "checkout", "--quiet", "--detach", revision],
        cwd=source,
        check=True,
        timeout=60,
    )
    ordered(source, revision, previous)
    subprocess.run(
        ["git", "worktree", "add", "--quiet", "--detach", str(old), previous],
        cwd=source,
        check=True,
        timeout=60,
    )
    update_submodules(source, timeout=120)
    update_submodules(old, source, timeout=120)
    return source, old


def shared_sources(revision: str, previous: str) -> tuple[Path, Path]:
    """The source and previous trees, fetched once per run and cleaned up when it exits."""
    return source_trees.shared(REPOSITORY, revision, previous, fetch_sources)


def scaffold_files(source: Path) -> set[str]:
    skills = list((source / ".agents/skills").iterdir())
    if any(skill.is_symlink() and not skill.is_dir() for skill in skills):
        raise ValueError(
            "Unresolved skill link; run git submodule update --init --recursive"
        )
    return (
        {
            str(path.relative_to(source))
            for pattern in (
                "*.py",
                "ruff.toml",
                "dart_declarations.pubspec.*",
                "doc_starters.txt",
                "text_walls.*",
                "untrusted-input.d.ts",
            )
            for path in (source / ".hooks").glob(pattern)
        }
        | {
            str(path.relative_to(source))
            for skill in [
                source / ".agents/skills",
                *(skill for skill in skills if skill.is_symlink()),
            ]
            for path in repository_files(skill)
        }
        | {
            str(path.relative_to(source))
            for pattern in (
                ".agents/biome.json",
                ".agents/models.json",
                ".claude/rules/*.md",
                ".claude/output-styles/*.md",
                ".claude/output-styles/biome.json",
            )
            for path in source.glob(pattern)
        }
    )


def without_skills(files: set[str], skills: set[str]) -> set[str]:
    return {
        name
        for name in files
        if not any(name.startswith(f".agents/skills/{skill}/") for skill in skills)
    }


def install_paths(names: list[str]) -> str:
    """Name installed paths by scaffold directory rather than every file."""
    paths = set()
    for name in names:
        parts = Path(name).parts
        if parts[0] == ".hooks":
            paths.add(".hooks/")
        elif parts[:2] == (".agents", "skills") and len(parts) > 3:
            paths.add("/".join(parts[:3]) + "/")
        else:
            paths.add(name)
    return " ".join(sorted(paths))


def update_plan(
    root: Path,
    source: Path,
    previous: Path,
    env: dict[str, str] | None = None,
    replace: bool = False,
    chained: bool = False,
    *,
    take_update: bool = False,
    replaced: dict[str, str] | None = None,
    formatted: set[str] | None = None,
    timeout: float | None = None,
) -> tuple[dict[str, str | None], dict[str, str | None], tuple[str, str], list[str]]:
    from plan_limits import plan_limit
    from update_drops import dropped

    environment = {**(hook_chain.plan_env(env, chained) or os.environ), BYTE_PLAN: "1"}
    limit = plan_limit(timeout, environment)
    try:
        planned = subprocess.run(
            [
                *uv_run(source),
                str(source / "setup.py"),
                str(root),
                "--plan",
                "--previous-source",
                str(previous),
                *(["--replace-scaffold"] if replace else []),
                *(["--take-update"] if take_update else []),
            ],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=limit,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(PLAN_TIMEOUT.format(limit)) from error
    before, _, pending = planned.stderr.partition("CI setup pending:")
    tell_once(before + pending.partition("\n")[2])
    if planned.returncode != 0:
        reason = refusal_reason(planned.stderr)
        raise ValueError(f"setup refused the update: {reason or 'no reason printed'}")
    plan = json.loads(planned.stdout)
    formatter_paths = set(plan.get("formatted", ()))
    if formatted is not None:
        formatted.update(formatter_paths)
    collect_replaced(plan, replaced)
    hook = hook_chain.planned_hook(root, plan)
    changes: dict[str, str | None] = {
        name: content
        for name, content in plan["files"].items()
        if not (root / name).is_file()
        or (
            (root / name).read_bytes().decode("utf-8")
            if name in formatter_paths
            else (root / name).read_text()
        )
        != content
        or retired_parent(root, name)
    }
    skills = {path.name for path in (source / ".agents/skills").iterdir()}
    unused = skills - {Path(name).name for name in plan["links"]}
    links: dict[str, str | None] = {
        name: target
        for name, target in plan["links"].items()
        if not (root / name).is_symlink() or retired_link(root, root / name)
    }
    for name in plan["files"]:
        parent = retired_parent(root, name)
        if parent is not None:
            links[parent.relative_to(root).as_posix()] = None
    gone = scaffold_files(previous) - without_skills(scaffold_files(source), unused)
    retiring = {name for name, target in links.items() if target is None}
    changes.update(dropped(root, previous, gone, replace, retiring))
    removed_skills = {path.name for path in (previous / ".agents/skills").iterdir()} - (
        skills - unused
    )
    for skill in removed_skills:
        name = ".claude/skills/" + skill
        link = root / name
        own = root.resolve() / ".agents/skills" / skill
        if link.is_symlink() and link.resolve() == own:
            links[name] = None
        elif link.exists() or link.is_symlink():
            raise ValueError(f"Local skill link differs: {name}")
    retired = [name for name, content in plan["files"].items() if content is None]
    return changes, links, hook, retired


def old_generation(root: Path, changes: dict[str, str]) -> list[str]:
    """Name tracked old-generation files and an import-only CLAUDE.md for removal."""
    from agent_hooks import CLAUDE_IMPORT

    found = old_generation_files(root)
    tracked = (
        found
        and subprocess.check_output(
            ["git", "ls-files", "--", *found], cwd=root, text=True
        ).splitlines()
    )
    retired = [name for name in found if name in tracked]
    claude = root / "CLAUDE.md"
    if (
        "CLAUDE.md" not in changes
        and not claude.is_symlink()
        and claude.is_file()
        and claude.read_text() == CLAUDE_IMPORT
    ):
        retired.append("CLAUDE.md")
    for name in {*found, *retired}:
        changes.pop(name, None)
    return retired


LEGACY_FOLDERS = (
    ".agents/skills",
    ".claude/skills",
    ".claude/agents",
    ".claude/output-styles",
    ".codex/agents",
    ".github/agents",
)


def legacy_link(path: Path) -> bool:
    return (
        path.is_symlink()
        and ".agents/hard-eng/" in os.path.normpath(path.parent / path.readlink()) + "/"
    )


def retired_link(root: Path, path: Path) -> bool:
    """An old per-checkout link directly inside a skills or agents folder of this checkout."""
    return (
        path.parent.relative_to(root).as_posix() in LEGACY_FOLDERS
        and contained(root, path)
        and legacy_link(path)
    )


def retired_parent(root: Path, name: str) -> Path | None:
    return next(
        (
            parent
            for parent in (root / name).parents
            if parent != root
            and parent.is_relative_to(root)
            and retired_link(root, parent)
        ),
        None,
    )


def contained(root: Path, path: Path) -> bool:
    """Refuse paths reached through a linked directory, which may hold shared files."""
    return not any(
        parent.is_symlink()
        for parent in path.parents
        if parent.is_relative_to(root) and parent != root
    )


def retire_local_generation(root: Path) -> None:
    settings = root / ".claude/settings.local.json"
    kept_settings = local_settings(root)
    write_changes(root, dict.fromkeys(old_generation_files(root)))
    for folder in LEGACY_FOLDERS:
        for link in (root / folder).glob("*"):
            if retired_link(root, link):
                link.unlink()
    for name in (".agents/hard-eng", ".context-mode", ".codebase-memory"):
        cache = root / name
        if contained(root, cache):
            if cache.is_symlink():
                cache.unlink()
            elif cache.is_dir():
                shutil.rmtree(cache)
    retire_local_import(root / "CLAUDE.local.md")
    if kept_settings is not None:
        settings.write_text(kept_settings)
    if block := exclude_block(root):
        block[0].write_text(block[1])


def local_settings(root: Path) -> str | None:
    settings = root / ".claude/settings.local.json"
    for local in (settings, root / "CLAUDE.local.md"):
        if (
            (local.is_symlink() or not contained(root, local))
            and local.is_file()
            and any(
                name in local.read_text(errors="replace")
                for name in (".agents/hard-eng/", "context-mode", "codebase-memory")
            )
        ):
            raise ValueError(
                f"{local.relative_to(root)} is linked and still loads retired integrations or the old Hard Eng "
                "copy; remove those entries from its target, then rerun setup"
            )
    return retired_settings(settings)


def local_generation(root: Path) -> bool:
    return (
        any(
            contained(root, root / name)
            and ((root / name).is_symlink() or (root / name).is_dir())
            for name in (".agents/hard-eng", ".context-mode", ".codebase-memory")
        )
        or any(
            retired_link(root, link)
            for folder in LEGACY_FOLDERS
            for link in (root / folder).glob("*")
        )
        or retired_settings(root / ".claude/settings.local.json") is not None
        or bool(old_generation_files(root))
        or LOCAL_IMPORT in read_lines(root / "CLAUDE.local.md")
        or exclude_block(root) is not None
    )


def read_lines(path: Path) -> list[str]:
    if not path.is_file() or path.is_symlink():
        return []
    return [line.strip() for line in path.read_text().splitlines()]


LOCAL_IMPORT = "@.agents/hard-eng/current/AGENTS.md"


def retire_local_import(local: Path) -> None:
    if not local.is_file() or local.is_symlink():
        return
    lines = local.read_text().splitlines(keepends=True)
    kept = [line for line in lines if line.strip() != LOCAL_IMPORT]
    if not "".join(kept).strip():
        local.unlink()
    elif kept != lines:
        local.write_text("".join(kept))


def local_state(root: Path, names: list[str]) -> list[str]:
    """Each `XY path` entry, with the path as stored: NUL-ended output has no quoting, and with no rename pairs each entry holds one path."""
    return subprocess.check_output(
        [
            "git",
            "--literal-pathspecs",
            "status",
            "--porcelain",
            "-z",
            "--no-renames",
            "--untracked-files=all",
            "--ignored",
            "--",
            *names,
        ],
        cwd=root,
        text=True,
        errors="surrogateescape",
    ).split("\0")[:-1]


def write_changes(root: Path, changes: dict[str, str | None]) -> None:
    for name, content in changes.items():
        target = root / name
        if content is None:
            target.unlink(missing_ok=True)
            for parent in target.parents:
                if parent == root or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()
        else:
            replace_file(target, content.encode())


def replace_file(target: Path, content: bytes) -> None:
    """Swap in the whole file atomically via mkstemp while preserving symlinks."""
    atomic_replace_file(target, content, follow_symlink=True)


def write_links(root: Path, links: dict[str, str | None]) -> None:
    for name, target in links.items():
        link = root / name
        if target is None:
            link.unlink(missing_ok=True)
        else:
            link.parent.mkdir(parents=True, exist_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(target, target_is_directory=True)


def repair_current_hook(root: Path, previous: str) -> str:
    worktree = hook_chain.install_worktree_hook(root)
    if not pre_push_missing(root) and not hook_chain.foreign_hook(
        root, hook_chain.locate(root)[1]
    ):
        return f"{NO_NEWER}{worktree}."
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        source, old = fetch_sources(Path(temporary), previous, previous)
        _, _, hook, _ = update_plan(root, source, old)
        install_planned_hook(root, hook)
    return f"{NO_NEWER}; installed the missing pre-push hook."


def repair_installation(root: Path, previous: str) -> str:
    """Restore missing installed files and retire old-generation ones at the installed revision."""
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        source, old = fetch_sources(Path(temporary), previous, previous)
        changes, links, hook, retired = update_plan(root, source, old)
    from agent_hooks import OLD_GENERATION_SCRIPT

    missing: dict[str, str | None] = {
        name: content
        for name, content in changes.items()
        if content is not None
        and (
            not (root / name).exists()
            or retired_parent(root, name)
            or name in REPAIR_FILES
            or name == SOURCE_FILE
            and '"skills"' in (root / name).read_text(errors="replace")
            or any(old in (root / name).read_text(errors="replace") for old in retired)
            or OLD_GENERATION_SCRIPT.search((root / name).read_text(errors="replace"))
        )
    }
    missing.update(dict.fromkeys(retired))
    added: dict[str, str | None] = {
        name: link for name, link in links.items() if link is not None
    }
    status = NO_NEWER
    created = not (root / hook[0]).exists()
    if install_planned_hook(root, hook):
        status += "; installed the missing pre-push hook"
    status += hook_chain.install_worktree_hook(root)
    names = sorted({*missing, *added})
    own = {f"?? {hook[0]}", f"!! {hook[0]}"} if created else set()
    dirty = [e for e in local_state(root, names) if e not in own] if names else []
    retire_local_generation(root)
    if not names:
        return status + "."
    write_changes(root, missing)
    write_links(root, added)
    return f"{status}; repaired {install_paths(names)}. " + commit_install(
        root, names, dirty, {**missing, **added}
    )


def commit_install(
    root: Path,
    names: list[str],
    dirty: list[str],
    expected: dict[str, str | None] | None = None,
) -> str:
    reason = "these paths already had local changes: " + install_paths(
        [line[3:] for line in dirty]
    )
    if not dirty:
        subprocess.run(["git", "add", "--force", "--", *names], cwd=root, check=True)
        if not subprocess.run(
            ["git", "diff", "--cached", "--quiet", "--", *names], cwd=root, check=False
        ).returncode:
            return "Installed files already match the current commit."
        staged = tree_entries(root, ["git", "ls-files", "-s"], 1, names)
        head = current_head(root)
        result = subprocess.run(
            ["git", "commit", "--only", "-m", REPAIR_SUBJECT, "--", *names],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        changed: list[str] = []
        if result.returncode == 0 and expected:
            changed = undo_hooked_commit(root, head, staged, expected, names)
        if result.returncode == 0 and not changed:
            rebase_sessions(root, head)
            return "Committed the installed files locally without pushing."
        if changed:
            reason = (
                f"a project commit hook changed {', '.join(changed)}; "
                "leave Hard Eng's files out of that hook"
            )
        else:
            subprocess.run(
                ["git", "reset", "--quiet", "--", *names], cwd=root, check=False
            )
            reason = " | ".join(result.stdout.strip().splitlines()[-3:])
    return (
        f"Installed files are not committed ({reason}). Commit all installed files so "
        "updates and worktrees include them: " + install_paths(names)
    )


def update(
    root: Path,
    repair: bool = False,
    *,
    remember: Path | None = None,
    take_update: bool = False,
) -> str:
    """The background run remembers a refusal under the given root; setup always retries."""
    if (blocker := update_blocker(root)) is not None:
        return blocker
    previous = json.loads((root / SOURCE_FILE).read_text())["revision"]
    revision = latest_verified(previous)
    if revision is None:
        if repair or local_generation(root):
            return repair_installation(root, previous)
        return repair_current_hook(root, previous)
    source_trees.VERIFIED.add(revision)
    attempt = update_attempt(current_head(root), revision) if remember else None
    if attempt is not None and remember and (known := known_failure(remember, attempt)):
        return known
    with tempfile.TemporaryDirectory(prefix="hard-eng-update-") as temporary:
        source, old = fetch_sources(Path(temporary), revision, previous)
        try:
            return install_revision(
                root, source, old, revision, take_update=take_update
            )
        except (ValueError, TypeError, subprocess.CalledProcessError) as error:
            if attempt is not None and remember:
                remember_failure(remember, attempt, error)
            raise


def install_revision(
    root: Path,
    source: Path,
    old: Path,
    revision: str,
    *,
    take_update: bool = False,
) -> str:
    replaced: dict[str, str] = {}
    changes, links, hook, _ = update_plan(
        root, source, old, chained=True, take_update=take_update, replaced=replaced
    )
    if not changes and not links:
        install_planned_hook(root, hook)
        return UP_TO_DATE
    from bun_reach import bun_move_note
    from update_drops import naming_note

    note = bun_move_note(root, changes)
    local_settings(root)
    commit_update(root, changes, links, revision)
    if None in (*changes.values(), *links.values()):
        note += naming_note(root, "HEAD~1", "HEAD")
    retire_local_generation(root)
    if hook[0] not in changes:
        install_planned_hook(root, hook)
    return with_replaced_note(
        f"Updated Hard Eng to {revision}; created an isolated local commit without pushing.{note}",
        replaced,
    )


OWN_FOLDERS = (".hooks/", ".agents/skills/", ".claude/skills/") + (
    ".claude/rules/",
    ".claude/output-styles/",
)
RULE_FILES = {"AGENTS.md", "CLAUDE.md", "AGENTS.override.md"}
REPAIR_FILES = RULE_FILES | {
    "hard-eng.gates.json",
    ".github/workflows/hard-eng.yml",
    ".gitlab-ci.yml",
    agent_hooks.CODEX_RULES_FILE,
}
INSTALLED_FILES = {
    SOURCE_FILE,
    *RULE_FILES,
    ".husky/pre-push",
    ".github/workflows/hard-eng.yml",
    ".github/workflows/pr-text.yml",
    ".github/workflows/hard-eng-bump.yml",
    ".gitlab-ci.yml",
    *agent_hooks.HOOK_FILES.values(),
    agent_hooks.CODEX_RULES_FILE,
}

UNVERIFIED = "Scaffold update does not identify a successful upstream hard-eng check"
UNPROVEN = (OSError, subprocess.SubprocessError, StaleRelease)


def maybe_installed(name: str) -> bool:
    """A path a Hard Eng update can write, checked before any network proof."""
    return name in INSTALLED_FILES | {
        ".agents/biome.json",
        ".agents/models.json",
    } or name.startswith(OWN_FOLDERS)


def commit_subjects(root: Path, base: str) -> list[str]:
    return subprocess.check_output(
        ["git", "log", "--format=%s", f"{base}..HEAD"], cwd=root, text=True
    ).splitlines()


def update_in_diff(root: Path, base: str) -> tuple[str, str, set[str]] | None:
    """The installed and previous revisions and changed paths of a committed update."""
    # Only a clean, committed installation update may narrow the application checks.
    if not (root / SOURCE_FILE).is_file() or subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=root, text=True
    ):
        return None
    if (found := recorded_revisions(root, base)) is None:
        return None
    revision, previous = found
    listing = ["git", "diff", "--name-only", "--no-renames", "-z", base, "--"]
    try:
        names = set(
            subprocess.check_output([*listing, *left_out()], cwd=root, text=True).split(
                "\0"
            )
        ) - {""}
        subjects = commit_subjects(root, base)
    except subprocess.CalledProcessError:
        return None
    repair = revision == previous and set(subjects) == {REPAIR_SUBJECT}
    if (SOURCE_FILE not in names or revision == previous) and not repair:
        return None
    return revision, previous, names


def update_since(root: Path, base: str) -> tuple[str, str] | None:
    """The revisions of a real update or a repair in this branch, with fixes beside it allowed."""
    if (found := recorded_revisions(root, base)) is None or found[0] != found[1]:
        return found
    try:
        repair = REPAIR_SUBJECT in commit_subjects(root, base)
    except subprocess.CalledProcessError:
        return None
    return found if repair else None


def release_installed(
    root: Path, base: str, names: set[str], revision: str, previous: str
) -> bool:
    """Whether these paths hold exactly what the verified release installs."""
    from agent_hooks import preserved_instructions
    from ci_setup import setup_installed

    allowed, source, old = release_scaffold(revision, previous)
    env = hook_chain.own_hooks_env(root)
    key = ("tree_plan", str(root), str(source))
    made = keep("listings", key, lambda: update_plan(root, source, source, env))
    changes, links = made[:2]
    if (
        not names <= allowed
        or (env is not None and ".husky/pre-push" in names)
        or changes
        or links
        or any(
            (root / name).exists()
            for name in scaffold_files(old) - scaffold_files(source)
        )
        or not preserved_instructions(root, base, names)
        or not setup_installed(root, base, names, (source, old))
    ):
        return False
    validate_gates(root, source, {})
    return True


def check_scaffold_update(
    root: Path, base: str, *, sources: bool = True, rules_proven: bool = True
) -> bool:
    found = update_in_diff(root, base)
    if found is None or (not rules_proven and found[2] & RULE_FILES):
        return False
    from update_pr import project_setup_edit

    names = found[2] - {DEBT_FILE}
    if project_setup_edit(root, base, names):
        return False
    if update_wrote(root, base, names, found[:2], whole=True) != names:
        return False
    if sources:
        load_groups(root)
    print(
        "Scaffold-only update: source CI verified and the gate configuration accepted.",
        flush=True,
    )
    return True


def installed_update_paths(root: Path, base: str) -> set[str]:
    """Changed paths a verified update installed exactly; they add no package scope."""
    if (found := update_in_diff(root, base)) is None:
        return set()
    return proven_installed(root, base, found[2], *found[:2])


def is_sibling_workflow(name: str) -> bool:
    return (
        name.startswith(".github/workflows/")
        and "/" not in name[18:]
        and name.endswith((".yml", ".yaml"))
        and not maybe_installed(name)
    )


def proven_installed(
    root: Path, base: str, names: set[str], revision: str, previous: str
) -> set[str]:
    """The installed paths and exact migrated caller workflows among these names."""
    chosen = {n for n in names if maybe_installed(n)}
    if siblings := [n for n in names - chosen if is_sibling_workflow(n)]:
        from ci_mise_cache import migrated_callers

        chosen |= migrated_callers(root, base, siblings)
    return update_wrote(root, base, chosen, (revision, previous))


def update_wrote(
    root: Path,
    base: str,
    names: set[str],
    found: tuple[str, str],
    *,
    whole: bool = False,
    known: bool = False,
) -> set[str]:
    """The names the verified update wrote, release files and setup edits; whole: all or none, and a refusal raises; known: a proof that could not finish raises too."""
    from ci_setup import setup_written
    from local_edits import setup_may_write

    installed = {name for name in names if maybe_installed(name)}
    rest = names - installed
    moved = installed and whole and formatter_pin_changed(root, base, names)
    if not installed or (whole and not moved and not all(map(setup_may_write, rest))):
        return set()

    def setup_wrote() -> set[str] | None:
        try:
            sources = shared_sources(*found)
            return (
                setup_written(root, base, rest, sources, formatter=True)
                if moved
                else setup_written(root, base, rest, sources)
            )
        except (ValueError, TypeError) as error:
            source_trees.tell_unproven(error)
            return None

    try:
        if not source_trees.verified(found[0], verified_revision):
            raise ValueError(UNVERIFIED)
        if whole and (rest or moved) and setup_wrote() != rest:
            return set()
        if not release_installed(root, base, installed, *found):
            return set()
        return names if whole or not rest else installed | (setup_wrote() or set())
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        if known or (whole and not isinstance(error, UNPROVEN)):
            raise
        source_trees.tell_unproven(error)
        return set()
