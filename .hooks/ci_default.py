"""Setup writes `"pre_push_checks": "ci"` when the project has what the key needs; no hook judges an absent key."""

from collections.abc import Mapping
from pathlib import Path, PurePosixPath

WORKFLOWS = ".github/workflows/"


def push_checks_gap(payload: Mapping[str, object], texts: dict[str, str]) -> str | None:
    """Why setup leaves the key out, or None when the gates and the workflows hold what `"ci"` needs."""
    from ci_jobs import is_sharded, lacks_history_scan, needs_workflow
    from workflow_blocking import policy_gap

    block = payload.get("shipping")
    if isinstance(block, dict) and block.get("forge") == "gitlab":
        return "the project uses GitLab, whose pipeline this does not read"
    if lacks_history_scan(payload):
        return "it needs the secrets-history gate and scan_git_history on"
    gap = policy_gap(texts, is_sharded(payload))
    return None if gap is None else f"it needs {needs_workflow(gap)}"


def write_push_checks(
    root: Path, config: Mapping[str, object], changes: Mapping[str, str | None]
) -> None:
    """Write `"ci"` into a shipping block that lacks the key when the planned workflows and the gates meet its requirements."""
    from ci_jobs import is_project_workflow, project_workflows

    block = config.get("shipping")
    if not isinstance(block, dict) or "pre_push_checks" in block:
        return
    planned = {path.name: path.read_text() for path in project_workflows(root)}
    for name, text in changes.items():
        if (
            name.startswith(WORKFLOWS)
            and "/" not in name[len(WORKFLOWS) :]
            and is_project_workflow(name)
        ):
            planned.pop(PurePosixPath(name).name, None)
            if text is not None:
                planned[PurePosixPath(name).name] = text
    if planned and push_checks_gap(config, planned) is None:
        block["pre_push_checks"] = "ci"
