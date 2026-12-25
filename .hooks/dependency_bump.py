"""The local bump command moves each direct dependency whose newest release passed the freshness cutoff, so a PR that the freshness check fails can be repaired in place."""

import re
import subprocess
import sys
import tempfile
from pathlib import Path

from gate_config import SOURCE_FILE, Group

OUTDATED = "Outdated direct dependencies: "
BASELINE = "in a separate PR first (baseline repair)"
HERE = "in this PR"
STEP = rf"Run `[^`]+`(?:, then `[^`]+`)* (?:{re.escape(BASELINE)}|{re.escape(HERE)})\."
AUTOMATIC = re.compile(rf"{STEP}(?: {STEP})*")
QUOTED = re.compile(r"`([^`]+)`")
MARIONETTE = re.compile(r"marionette_mcp@[0-9][0-9A-Za-z.+-]*")
GATE_SECONDS = 600
STEP_SECONDS = 1800


def repair_step(commands: str, on_base: bool) -> str:
    """The repair sentence of a freshness failure: a pin the merge base holds is a baseline repair; one the branch added or moved is fixed in this PR."""
    return f"{commands} {BASELINE if on_base else HERE}."


def repair_commands(message: str) -> list[str] | None:
    """The repair commands of a freshness failure, or None when one step needs a person; a step that only a Mac can run is left to `freshness_repairs`."""
    from freshness import BUMP_HINT, HOLD_HINT, MAC_STEP

    if not message.startswith(OUTDATED):
        return None
    message = message.removesuffix(BUMP_HINT).removesuffix(HOLD_HINT)
    steps = (message.split(". ", 1)[1] if ". " in message else "").strip()
    steps = steps.replace(MAC_STEP, "")
    return QUOTED.findall(steps) if AUTOMATIC.fullmatch(steps) else None


def freshness_repairs(directory: Path, message: str) -> list[tuple[Path, str]] | None:
    """(directory, command) of each repair of a freshness failure, then the steps-file line for iOS lock files that only a Mac can refresh; None when one step needs a person."""
    from freshness import IOS_UNREFRESHED, MAC_STEP

    commands = repair_commands(message)
    if commands is None:
        return None
    return [(directory, step) for step in commands] + [(directory, IOS_UNREFRESHED)] * (
        MAC_STEP in message
    )


def due_repairs(
    root: Path, groups: list[Group]
) -> tuple[list[tuple[Path, str]], list[str]]:
    """(directory, command) of each repair that a freshness gate asks for, and each failure the job cannot repair."""
    import gate_runner
    from freshness import freshness_waiting, validate_freshness
    from gitleaks_scan import run_gate_command
    from tool_setup import provision_tools

    provision_tools(
        root,
        [
            {
                **group,
                "checks": [g for g in group["checks"] if g.get("role") == "freshness"],
            }
            for group in groups
        ],
        GATE_SECONDS,
    )

    repairs: list[tuple[Path, str]] = []
    manual: list[str] = []
    for group in groups:
        for gate in group["checks"]:
            if gate.get("role") != "freshness":
                continue
            directory = root / group["path"]
            command = gate_runner.prepare_command(group, gate, GATE_SECONDS, groups)
            with tempfile.NamedTemporaryFile("w+", suffix=".txt") as report:
                with tempfile.TemporaryFile("w+") as log:
                    run_gate_command(
                        "freshness", command, directory, GATE_SECONDS, report, log
                    )
                report.flush()
                try:
                    validate_freshness(
                        Path(report.name),
                        gate,
                        waiting=freshness_waiting(gate, directory),
                        directory=directory,
                    )
                except ValueError as error:
                    found = freshness_repairs(directory, str(error))
                    if found is None:
                        manual.append(f"{group['path']}: {error}")
                    repairs += found or []
    return repairs, manual


def ios_failure(directory: Path) -> str:
    """How the iOS lock refresh failed: a nonzero exit, the time limit or no start; empty when it passed."""
    from freshness import IOS_COMMAND

    try:
        done = subprocess.run(
            ["bash", "-c", IOS_COMMAND],
            cwd=directory,
            check=False,
            timeout=STEP_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"ran past the {STEP_SECONDS} s limit"
    except OSError as error:
        return f"could not start: {error}"
    return f"failed with exit {done.returncode}" if done.returncode else ""


def apply_repairs(
    root: Path, repairs: list[tuple[Path, str]], manual: list[str], steps: Path
) -> int:
    """Run each repair and list it in the steps file, which the PR body names; a failed iOS refresh keeps the update before it and is left to a person."""
    from freshness import IOS_COMMAND, IOS_UNREFRESHED

    lines: list[str] = []
    manual = [*manual]
    for directory, command in repairs:
        place = directory.relative_to(root).as_posix()
        lines.append(f"{place}: {command}")
        print(lines[-1], flush=True)
        if command == IOS_UNREFRESHED:
            continue
        if command != IOS_COMMAND:
            subprocess.run(
                ["bash", "-c", command], cwd=directory, check=True, timeout=STEP_SECONDS
            )
        elif failure := ios_failure(directory):
            lines[-1] = f"{place}: {IOS_UNREFRESHED}"
            manual.append(f"{place}: `{IOS_COMMAND}` {failure}")
    steps.write_text("".join(f"{line}\n" for line in lines))
    if manual:
        print("A person must repair these:\n" + "\n".join(manual), file=sys.stderr)
        return 1
    if not repairs:
        print(
            "Nothing is due: each direct dependency is on its newest release past the cutoff."
        )
    return 0


def repin_mcp(root: Path) -> list[str]:
    """Move each existing Marionette MCP entry to the locked marionette_flutter version; add none."""
    from agy_plugins import plugin_mcp_files
    from mcp_setup import marionette_server
    from project_files import MCP_FILES

    server = marionette_server(root) or {}
    args = server.get("args")
    wanted = str(args[1]) if isinstance(args, list) and len(args) == 2 else ""
    if not MARIONETTE.fullmatch(wanted):
        return []
    moved = []
    for name in (*MCP_FILES, *plugin_mcp_files(root)):
        path = root / name
        if not path.is_file():
            continue
        text = path.read_text()
        if (pinned := MARIONETTE.sub(wanted, text)) != text:
            path.write_text(pinned)
            moved.append(f"{name}: {wanted}")
    return moved


def bump(root: Path, steps: Path) -> int:
    from gate_config import load_groups

    if code := apply_repairs(root, *due_repairs(root, load_groups(root)), steps):
        return code
    moved = repin_mcp(root)
    if not (root / SOURCE_FILE).exists():
        from tool_pins import bump_pins

        pins, failed = bump_pins(root)
        if failed:
            print("Tool pin lookups failed:\n" + "\n".join(failed), file=sys.stderr)
            return 1
        moved += pins
    with steps.open("a") as listed:
        listed.write("".join(f"{line}\n" for line in moved))
    for line in moved:
        print(line, flush=True)
    return 0


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    if argv[:1] == ["bump"] and len(argv) == 2 and not argv[1].startswith("-"):
        return bump(root, Path(argv[1]))
    print("usage: dependency_bump.py bump STEPS", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
