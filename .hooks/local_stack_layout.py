"""Where a project keeps its local stack: the start script, the local values file and the E2E test folders; plan checks read these without loading the stack rules."""

from __future__ import annotations

from pathlib import Path

from project_files import name_path

SCRIPT = "scripts/local-stack.sh"
LOCAL_FILE = "environments/local.json"
E2E_FOLDERS = frozenset({"e2e", "integration_test", "test_driver"})


def is_e2e_test(path: str) -> bool:
    """A test in the E2E suite that the local stack runs: under an `e2e`, `integration_test` or `test_driver` folder."""
    return bool(E2E_FOLDERS & set(name_path(path).parts[:-1]))


def plan_stack_root(plan: Path) -> Path | None:
    """The nearest folder at or above the plan's folder that holds the start script, up to the Git top folder, so a plan under a package folder finds the root script."""
    for folder in plan.parents:
        if (folder / SCRIPT).is_file():
            return folder
        if (folder / ".git").exists():
            return None
    return None
