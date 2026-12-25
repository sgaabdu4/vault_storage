"""The form of a pinned action and the files of Hard Eng that hold one; no hook loads this."""

import re
from pathlib import Path

ACTION_PIN_FILES = (
    ".github/hard-eng.yml",
    ".github/workflows/canary.yml",
    ".github/workflows/hard-eng.yml",
    ".github/workflows/pr-text.yml",
    ".github/workflows/tool-pins.yml",
    ".hooks/local_stack_setup.py",
    ".hooks/nightly_e2e_workflow.py",
    ".hooks/shards.py",
)
ACTION_PIN = re.compile(
    r'(?m)^(?:[ \t]*(?:- )?uses: |[A-Z_]+ = ")([\w.-]+/[\w.-]+)(?:/[\w./-]+)?'
    r'@[0-9a-f]{40} # v(\d+\.\d+\.\d+)"?$'
)
ARTIFACT_LINE = re.compile(
    r"(?: {8}| {6}- )uses: (actions/(upload|download)-artifact@[0-9a-f]{40} # v[0-9]+\.[0-9]+\.[0-9]+)"
)


def action_pins(root: Path) -> list[tuple[str, str]]:
    """Each action and version that a file of the closed list pins."""
    return pins_in([(root / name).read_text() for name in ACTION_PIN_FILES])


def pins_in(texts: list[str]) -> list[tuple[str, str]]:
    return sorted({pin for text in texts for pin in ACTION_PIN.findall(text)})


def project_action_pins(root: Path) -> list[tuple[str, str]]:
    """Each action and version that a workflow file of the project itself pins; a file that Hard Eng installs is not the project's own."""
    from update import INSTALLED_FILES

    files = [
        path
        for path in sorted((root / ".github/workflows").glob("*.y*ml"))
        if path.is_file() and path.relative_to(root).as_posix() not in INSTALLED_FILES
    ]
    return pins_in([path.read_text(errors="replace") for path in files])


def other_artifact_pins(written: str, found: str) -> dict[str, str]:
    """The last upload and download pin on a line of `found` that differs from the written line at its place."""
    lines = zip(written.split("\n"), found.split("\n"), strict=False)
    pins = (ARTIFACT_LINE.fullmatch(line) for own, line in lines if line != own)
    return {pin[2]: pin[1] for pin in pins if pin}


def without_step(content: str, step: str, upload: str) -> str:
    """The workflow without this generated step, whichever full upload pin it has; a step that is not the generated text from its first line to its end stays."""
    from shards import step_end

    name = step.partition("        uses:")[0]
    before, named, after = content.partition(name)
    end = step_end(after, 0)
    pin = other_artifact_pins(step, named + after[:end]).get("upload", upload)
    whole = named + after[:end] == step.replace(upload, pin)
    return before + after[end:] if whole else content
