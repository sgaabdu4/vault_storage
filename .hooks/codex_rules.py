"""Owns .codex/rules/hard-eng.rules: the command prefixes Codex refuses before any hook runs."""

import json
from collections.abc import Sequence
from pathlib import Path

from agent_hooks import CODEX_RULES_FILE
from command_guard import BLANKET_ADDS, KILL_WHY, STAGE_WHY

WRAPPERS = ("env", "command", "xargs", "exec")
HOMES = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin")
MERGE_STEP = "Merge through python3 .hooks/hard-eng.py ship --pr <{}> --stage merge"
HOOK_SKIPS = (
    ["push", "--no-verify"],
    ["commit", "--no-verify"],
    ["commit", "-n"],
    ["-c", "core.hooksPath=/dev/null"],
    ["-c", "core.hooksPath="],
)
HOOK_SKIP_NOTE = (
    "# Codex matches only a command that starts with these exact words. A later\n"
    "# --no-verify, a -nm group, another core.hooksPath value, GIT_CONFIG_*,\n"
    "# git config core.hooksPath and other wrappers are not caught here.\n"
)
HOOK_SKIP_STEP = "This skips a Git hook. Run the command without it and fix the finding the hook reports."
SHARED_NOTE = (
    "# Killing by name and blanket staging reach other agents' work. Only these\n"
    "# leading words are caught;\n"
    "# kill $(pgrep ...), a later blanket flag and inline comment bodies are not caught here.\n"
)
KILL_STEP = KILL_WHY[0].upper() + KILL_WHY[1:]
STAGE_STEP = STAGE_WHY[0].upper() + STAGE_WHY[1:]


def leads(tool: str) -> list[list[str]]:
    return [
        [tool],
        *([word, tool] for word in WRAPPERS),
        *([f"{home}/{tool}"] for home in HOMES),
    ]


def forbidden(patterns: Sequence[Sequence[str | list[str]]], justification: str) -> str:
    return "".join(
        f"prefix_rule(\n    pattern = {json.dumps(pattern)},\n"
        '    decision = "forbidden",\n'
        f"    justification = {json.dumps(justification)},\n)\n"
        for pattern in patterns
    )


def rules(root: Path) -> str:
    from forge import detect_forge

    text = forbidden(
        [[*lead, "pr", "merge"] for lead in leads("gh")], MERGE_STEP.format("PR URL")
    )
    gits = ["git", *(f"{home}/git" for home in HOMES)]
    skips: list[list[str | list[str]]] = [
        pattern
        for skip in HOOK_SKIPS
        for pattern in ([gits, *skip], [list(WRAPPERS), gits, *skip])
    ]
    text += HOOK_SKIP_NOTE + forbidden(skips, HOOK_SKIP_STEP)
    text += SHARED_NOTE + forbidden(
        [lead for tool in ("pkill", "killall") for lead in leads(tool)], KILL_STEP
    )
    stages: list[list[str | list[str]]] = [
        [*lead, *tail]
        for tail in (["add", list(BLANKET_ADDS)], ["commit", ["-a", "-am", "--all"]])
        for lead in ([gits], [list(WRAPPERS), gits])
    ]
    text += forbidden(stages, STAGE_STEP)
    if detect_forge(root) == "gitlab":
        text += forbidden(
            [
                [*lead, "mr", action]
                for lead in leads("glab")
                for action in ("merge", "accept")
            ],
            MERGE_STEP.format("MR URL"),
        )
    return text


def rule_change(root: Path) -> dict[str, str]:
    path = root / CODEX_RULES_FILE
    expected = rules(root)
    if (
        not path.is_symlink()
        and path.is_file()
        and path.resolve() == root.resolve() / CODEX_RULES_FILE
        and path.read_text() == expected
    ):
        return {}
    return {CODEX_RULES_FILE: expected}
