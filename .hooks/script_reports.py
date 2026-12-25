"""Setup and update bring each scanner gate up to date, also a gate that reaches Fallow through a package script, so its findings come from Fallow's report (#1826)."""

from pathlib import Path

from command_words import PACKAGE_COMMANDS, direct
from fallow_report import (
    add_fallow_report,
    narrowing,
    native_fallow_command,
    option,
)
from gate_config import Gate, GateConfig, Group, config_groups
from project_setup import (
    drop_unanchored_excludes,
    package_script_invocation,
    strict_scanner_flags,
)


def bun_run(command: list[str]) -> list[str] | None:
    """`bun <script>` and `bun run <script>` as `bun run <script>`, the one form that `--static` reads; None for any other command, also with a flag before the script name or a command of Bun itself, such as `bun test`."""
    ran = command[1:2] == ["run"]
    words = command[2 if ran else 1 :]
    if command[:1] != ["bun"] or not words or words[0].startswith("-"):
        return None
    return ["bun", "run", *words] if ran or words[0] not in PACKAGE_COMMANDS else None


def script_fallow(command: list[str], directory: Path) -> list[str] | None:
    """The words of the one whole-project Fallow command that a gate of this folder runs through a `bun run <script>`; None for a form that the check refuses or that Hard Eng does not start as its own Fallow."""
    try:
        found = direct(command, directory)
        if found is None:
            return None
        words, folder = package_script_invocation(command, directory)
    except ValueError:
        return None
    ours = folder.resolve() == directory.resolve()
    if not ours or native_fallow_command(words) != found or narrowing(found):
        return None
    return found


def report_of(gate: Gate, words: list[str]) -> Gate | None:
    """The gate with the flags and the report that a direct gate of these words gets; its command keeps the script and gains only the added flags."""
    if {option(words, "--format"), option(words, "-f")} - {None, "json"}:
        return None
    native: Gate = {**gate, "command": list(words)}
    try:
        add_fallow_report(native, words)
    except ValueError:
        return None
    if "report" not in native:
        return None
    added = native["command"][len(words) :]
    return {**native, "command": [*gate["command"], *added]}


def report_script_gates(root: Path, groups: list[Group]) -> None:
    taken = {
        (root / group["path"] / gate["report"]["path"]).resolve()
        for group in groups
        for gate in group["checks"]
        if "path" in gate.get("report", {})
    }
    for group in groups:
        directory = root / group["path"]
        for gate in group["checks"]:
            if "report" in gate or not (command := bun_run(gate["command"])):
                continue
            words = script_fallow(command, directory)
            if not words or not (
                reported := report_of({**gate, "command": command}, words)
            ):
                continue
            path = (directory / reported["report"]["path"]).resolve()
            if path not in taken:
                taken.add(path)
                gate.update(reported)


def refresh_scanner_gates(root: Path, config: GateConfig) -> None:
    drop_unanchored_excludes(config)
    groups = config_groups(config)
    for group in groups:
        strict_scanner_flags(group)
    report_script_gates(root, groups)
