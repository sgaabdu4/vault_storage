"""A pinned tool that went wrong: a copy with another version, a tool that is missing, and a scanner that left its cache."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import cast

from scan_findings import OTHER_VERSION, TOOL_MISSING
from tool_setup import NOT_INSTALLED, TOOL_VERSIONS, UV_LOST_SCANNER, quick_mode

FOUND_BY = (
    "env: ",
    "/usr/bin/env: ",
    "xargs: ",
    "timeout: failed to run command ",
    "nice: ",
)
EXACT = re.compile(r"[=v]?(\d+\.\d+\.\d+[\w.+-]*)")
# A shell says this about a path that it cannot start; a bare name gets "command not found".
SHELL_PATH = re.compile(r"(?:/\S*/)?(?:ba)?sh: (?:line \d+: )?(\S*/.*)")


def bun_entry(text: str, version: str) -> bool:
    from untrusted_input import jsonc_config

    lock = cast(dict[str, dict[str, list[str]]], jsonc_config("bun.lock", text))
    return lock["packages"]["fallow"][0] == f"fallow@{version}"


def npm_entry(text: str, version: str) -> bool:
    return json.loads(text)["packages"]["node_modules/fallow"]["version"] == version


def line_entry(text: str, version: str) -> bool:
    from lock_lines import holds_pin

    return holds_pin(text, "fallow", version)


LOCK_ENTRIES: tuple[tuple[str, Callable[[str, str], bool]], ...] = (
    ("bun.lock", bun_entry),
    ("package-lock.json", npm_entry),
    ("pnpm-lock.yaml", line_entry),
)


def lost_scanner_note(output: str) -> str:
    """The step for a failed quick gate whose pinned scanner left uv's cache."""
    before, lost, _ = output.partition(UV_LOST_SCANNER)
    if not (lost and before.split() and quick_mode()):
        return ""
    return NOT_INSTALLED.format(error=f"{before.split()[-1]} is not in uv's cache")


def missing_program(output: str) -> str | None:
    """The program that the last line of this kind names, in the words of dash, bash, zsh, Bun, env, xargs, timeout and nice."""
    for line in reversed(output.splitlines()):
        text = line.strip()
        before, zsh, name = text.partition("command not found: ")
        if zsh and before.endswith(": "):
            return name.strip() or None
        for ending in (": command not found", ": not found"):
            if text.endswith(ending) and ": " in (head := text.removesuffix(ending)):
                return head.rpartition(": ")[2]
        ending = ": No such file or directory"
        if not text.endswith(ending):
            continue
        said = text.removesuffix(ending)
        if found := SHELL_PATH.fullmatch(said):
            return found[1]
        for start in FOUND_BY:
            if said.startswith(start):
                return said.removeprefix(start).strip("'‘’")
    return None


def missing_tool_note(output: str) -> str:
    """The step for a gate that ended with exit 127 because a program is missing; empty when no line names one."""
    if (name := missing_program(output)) is None:
        return ""
    step = f"install `{name}`, or add it to the project's dependencies and install them"
    if pin := TOOL_VERSIONS.get(name):
        step = f"Hard Eng installs {name} {pin} only for a gate whose command it can read: write the gate as `{name} <arguments>`, or as `bun run <script>` where the script is exactly that command"
    return f"\n{TOOL_MISSING} `{name}` was not found. {step[0].upper()}{step[1:]}; then run the check again.\n"


def copy_with(tool: str, version: str, directory: Path) -> str:
    """The installed package of this version that a command in the folder finds first, as Bun and npm look for it."""
    for folder in [directory.resolve(), *directory.resolve().parents]:
        manifest = folder / "node_modules" / tool / "package.json"
        try:
            if json.loads(manifest.read_text()).get("version") == version:
                return str(manifest.parent)
        except (OSError, ValueError, AttributeError):
            continue
    return "a copy that Hard Eng cannot see from the gate's folder"


def project_pin(directory: Path) -> str | None:
    """The one version of Fallow that the nearest package.json which names it asks for, when it asks for one exact version."""
    for folder in [directory.resolve(), *directory.resolve().parents]:
        try:
            manifest = json.loads((folder / "package.json").read_text())
        except (OSError, ValueError):
            manifest: dict[str, dict[str, object]] = {}
        for section in ("dependencies", "devDependencies"):
            try:
                asked = manifest[section]["fallow"]
            except (KeyError, TypeError):
                continue
            exact = EXACT.fullmatch(str(asked))
            return exact[1] if exact else None
        if (folder / ".git").exists():
            break
    return None


def lock_holds(directory: Path, version: str) -> bool:
    """Whether the nearest lockfile installs Fallow at this version."""
    for folder in [directory.resolve(), *directory.resolve().parents]:
        for name, entry in LOCK_ENTRIES:
            try:
                text = (folder / name).read_text()
            except OSError:
                continue
            try:
                return entry(text, version)
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                return False
        if (folder / ".git").exists():
            break
    return False


def refuse_other_version(report: Path, directory: Path) -> None:
    """A gate that starts Fallow through a command that Hard Eng cannot read can run a stale copy; its own report says which version wrote it."""
    try:
        version = json.loads(report.read_text()).get("version")
    except (OSError, ValueError, AttributeError):
        return
    pin = TOOL_VERSIONS["fallow"]
    if not isinstance(version, str) or version == pin:
        return
    own = project_pin(directory)
    if version == own or lock_holds(directory, version):
        return
    theirs = f"this project pins fallow {own}" if own else "this project pins none"
    raise ValueError(
        f"fallow {version} ran from {copy_with('fallow', version, directory)}, but Hard Eng pins fallow {pin} and {theirs}, {OTHER_VERSION}: "
        "write the gate as `fallow <arguments>`, or as `bun run <script>` where the script is exactly that command, so Hard Eng starts its own copy, "
        f"or pin fallow {version} in package.json if the project wants that version"
    )
