"""A closing word before an issue reference acts only in a pull request into the default branch."""

import re
from collections.abc import Callable
from pathlib import Path

from gate_config import JsonObject

type Closing = tuple[str, Callable[[], str]]

CLOSING = re.compile(
    r"\b(close[sd]?|fix(?:e[sd])?|resolve[sd]?):?[ \t]+((?:[\w.-]+/[\w.-]+)?#\d+)\b",
    re.IGNORECASE,
)


def closing_problems(body: str, base: str, default: Callable[[], str]) -> list[str]:
    """Each closing word before an issue reference in a pull request into `base`, read in the raw body, code and comments too; `default` gives the default branch and runs only after a match; empty when either branch is unknown."""
    found = list(CLOSING.finditer(body))
    for prefix in ("refs/", "heads/", "remotes/", "origin/"):
        base = base.removeprefix(prefix)
    if not found or base in ("", "HEAD"):
        return []
    branch = default()
    if branch in ("", base):
        return []
    return [
        f"PR body says `{match[0]}`, but GitHub acts on a closing word only in a "
        f"PR into the default branch ({branch}), and this PR goes into {base}. "
        f"Write `Refs {match[2]}` instead, and close the issue after the release"
        for match in found
    ]


def pull_closing(pull: JsonObject, root: Path) -> Closing:
    """The base and default branch of a pull request as GitHub gives it; its own record names the default branch, else this clone does."""
    from forge import release_branch
    from pr_text import _at

    return (
        str(_at(pull, "base", "ref") or ""),
        lambda: (
            str(_at(pull, "base", "repo", "default_branch") or "")
            or release_branch(root)
        ),
    )


def unsent_closing(
    root: Path, base: str | None, env: dict[str, str] | None = None
) -> Closing:
    """The base and default branch of a body that is not sent yet: no named base is the default branch, as the GitHub CLI reads it; off GitHub there is no default branch, so the rule passes. A guarded check passes its Git environment."""

    def default() -> str:
        from forge import detect_forge, release_branch

        gitlab = detect_forge(root, env) == "gitlab"
        return "" if gitlab else release_branch(root, env)

    return base or "", default
