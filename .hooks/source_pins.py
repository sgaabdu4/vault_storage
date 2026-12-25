"""Hard Eng's own pinned sources: a skill submodule or an official skill copy fails freshness when it trails its repository's default branch past the cutoff."""

import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path, PurePosixPath

from project_files import SKILL_SUBMODULES

OFFICIAL = re.compile(
    r"\.agents/skills/([A-Za-z0-9_.-]+)/references/official/(?:[A-Za-z0-9_.-]+/)+SOURCE\.json"
)
LISTED = re.compile(r"(\d{6}) ([0-9a-f]{40}) 0\t(.+)")
COMMIT = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
GITHUB_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?"
)
SYNC_SCRIPT = re.compile(
    r"\.agents/skills/[A-Za-z0-9_.-]+/scripts/sync-official\.[A-Za-z0-9]+"
)
ROOT_SYNC = "official_skills.py"
ROOT_COPY = re.compile(
    r"\.agents/skills/[A-Za-z0-9_.-]+/references/official/[A-Za-z0-9_.-]+/SOURCE\.json"
)
SUBMODULE_PATH = re.compile(re.escape(SKILL_SUBMODULES) + r"[A-Za-z0-9_.-]+")
GITLINK = "160000"
OFF_BRANCH = "a commit not on its default branch"

Stale = tuple[str, str, str]


def submodule_repositories(directory: Path) -> dict[str, str]:
    """owner/name of each skill submodule's GitHub URL in .gitmodules, by path."""
    listed = subprocess.run(
        ["git", "config", "--file", ".gitmodules", "--get-regexp", r"\.(path|url)$"],
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.splitlines()
    fields: dict[str, dict[str, str]] = {}
    for line in listed:
        key, _, value = line.partition(" ")
        name, _, field = key.removeprefix("submodule.").rpartition(".")
        fields.setdefault(name, {})[field] = value
    found: dict[str, str] = {}
    for entry in fields.values():
        url = GITHUB_URL.fullmatch(entry.get("url", ""))
        if url and entry.get("path", "").startswith(SKILL_SUBMODULES):
            found[entry["path"]] = url[1]
    return found


def official_pin(directory: Path, path: str) -> tuple[str, str]:
    record = json.loads((directory / path).read_text())
    repository, pinned = record.get("repo"), record.get("commit")
    if not (
        isinstance(repository, str)
        and REPOSITORY.fullmatch(repository)
        and isinstance(pinned, str)
        and COMMIT.fullmatch(pinned)
    ):
        raise ValueError(f"{path} needs a repo `owner/name` and a 40-character commit")
    return repository, pinned


def pins(text: str, directory: Path) -> list[tuple[str, str, str]]:
    """(path, owner/name, pinned commit) of each listed skill submodule and official copy."""
    repositories = submodule_repositories(directory)
    found = []
    for line in text.splitlines():
        listed = LISTED.fullmatch(line)
        if listed is None:
            raise ValueError(f"unreadable line: {line!r}")
        mode, sha, path = listed.groups()
        if mode == GITLINK and path.startswith(SKILL_SUBMODULES):
            if path not in repositories:
                raise ValueError(f"{path} has no GitHub URL in .gitmodules")
            found.append((path, repositories[path], sha))
        elif OFFICIAL.fullmatch(path):
            found.append((path, *official_pin(directory, path)))
    return found


def source_stale(
    text: str, fetch: Callable[[str], object], cutoff: datetime, directory: Path
) -> list[Stale]:
    """Each pin that lacks a default-branch commit dated at or before the cutoff; one compare call per pin, and pins that share a commit share the call."""
    from freshness import load_cli_token, released_before

    load_cli_token()
    stale = []
    answers: dict[str, object] = {}
    for path, repository, pinned in pins(text, directory):
        url = f"https://api.github.com/repos/{repository}/compare/{pinned}...HEAD"
        if url not in answers:
            answers[url] = fetch(url)
        compared = answers[url]
        if not isinstance(compared, dict):
            raise TypeError(f"GitHub returned an unreadable record for {repository}")
        status = compared.get("status")
        due = [
            str(item["sha"])
            for item in compared.get("commits") or []
            if released_before(item["commit"]["committer"]["date"], cutoff)
        ]
        if status == "diverged":
            stale.append((path, pinned, OFF_BRANCH))
        elif status == "ahead" and due:
            stale.append((path, pinned, due[-1]))
    return stale


def sync_script(directory: Path, path: str) -> str | None:
    skill = PurePosixPath(path).parts[2]
    scripts = sorted(
        (directory / ".agents/skills" / skill / "scripts").glob("sync-official.*")
    )
    found = scripts[0].relative_to(directory).as_posix() if scripts else None
    if found and SYNC_SCRIPT.fullmatch(found):
        return found
    linked = (directory / ".agents/skills" / skill).is_symlink()
    if (directory / ROOT_SYNC).is_file() and ROOT_COPY.fullmatch(path) and not linked:
        return f"python3 {ROOT_SYNC}"
    return None


def source_failure(directory: Path, parts: list[tuple[list[Stale], bool]]) -> str:
    """Each stale pin with its target, then one repair sentence for each part, by whether the merge base holds its pins; it is automatic only when each part has a command and no pin is off its branch."""
    from dependency_bump import repair_step

    items: list[str] = []
    steps: list[str] = []
    manual = False
    for stale, on_base in parts:
        commands: list[str] = []
        scripts: list[str] = []
        for path, pinned, target in stale:
            item = f"{path} {pinned} → {target}"
            if not COMMIT.fullmatch(target):
                manual = True
            elif SUBMODULE_PATH.fullmatch(path):
                commands.append(
                    f"git submodule update --init -- {path} && git -C {path} checkout --quiet {target}"
                )
            elif (script := sync_script(directory, path)) is not None:
                commands.append(f"python3 .hooks/source_pins.py pin {path} {target}")
                scripts.append(script)
            else:
                manual = True
                skill = PurePosixPath(path).parts[2]
                item += f" (no sync script at .agents/skills/{skill}/scripts/sync-official.*)"
            items.append(item)
        ordered = dict.fromkeys([*commands, *scripts])
        quoted = ", then ".join(f"`{command}`" for command in ordered)
        steps += [repair_step(f"Run {quoted}", on_base)] * bool(commands)
        manual = manual or not commands
    step = " ".join(steps)
    if manual:
        step = "Move each pin to its target by hand, then rerun."
    return "; ".join(items) + f". {step}"


def pin(path: str, target: str) -> None:
    """Record the new commit in a SOURCE.json and keep the rest of its text."""
    if not OFFICIAL.fullmatch(path) or not COMMIT.fullmatch(target):
        raise ValueError(
            f"pin needs an official SOURCE.json and a commit: {path} {target}"
        )
    record = Path(path)
    text = record.read_text()
    old = json.loads(text)["commit"]
    record.write_text(text.replace(f'"{old}"', f'"{target}"', 1))


if __name__ == "__main__":
    if sys.argv[1:2] != ["pin"] or len(sys.argv) != 4:
        sys.exit("usage: source_pins.py pin SOURCE.json COMMIT")
    pin(sys.argv[2], sys.argv[3])
