"""Refuse test selection flags in a full-suite gate command."""

import os
import shlex
from pathlib import Path

import swift_setup
from project_setup import package_script_arguments as test_arguments
from python_setup import pytest_options

SUITE_FILTERS = {
    "python": "--lf --last-failed --deselect --stepwise --sw --ignore --ignore-glob",
    "javascript": "--test-only --test-name-pattern --test-skip-pattern --testNamePattern "
    "--testPathPattern --testPathPatterns --testPathIgnorePatterns --grep --fgrep "
    "--changed --onlyChanged --findRelatedTests --related --onlyFailures "
    "--shard --project --selectProjects",
    "dart": "--name --plain-name --tags --exclude-tags --total-shards --shard-index",
    "deno": "--filter --ignore --changed --related --shard --retry "
    "--permit-no-files --no-check --no-lock --no-config --no-run --fail-fast "
    "-c --config --lock --lock-write --import-map --doc-only",
}


def reject_test_filters(
    command: list[str], directory: Path, language: str | None
) -> None:
    if language == "swift":
        return swift_setup.reject_test_filters(command)
    arguments = test_arguments(command, directory)
    short_flags: tuple[str, ...] = ("-n", "-N", "-t", "-x")
    if language == "python":
        short_flags = ()
        for index, argument in enumerate(arguments):
            if Path(argument).name in {"pytest", "py.test"}:
                arguments = arguments[index + 1 :]
                arguments += shlex.split(os.environ.get("PYTEST_ADDOPTS", ""))
                arguments += pytest_options(directory)
                short_flags = ("-k", "-m")
                break
    elif language == "javascript":
        short_flags = ("-t", "-g", "-f")
    elif language == "deno":
        short_flags = ()
    long_flags = SUITE_FILTERS.get(language or "", SUITE_FILTERS["dart"]).split()
    for argument in arguments:
        if (
            argument.split("=", 1)[0] in long_flags
            or argument.startswith(short_flags)
            or (language == "python" and "::" in argument)
        ):
            raise ValueError(
                f"Focused test selection is not allowed in the full-suite gate: {argument}"
            )
    if language == "deno":
        from deno_setup import reject_deno_test_targets

        reject_deno_test_targets(command, arguments)
