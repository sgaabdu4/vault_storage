"""A typed `gh pr merge` that the ship record rule refused passes in one case: the exact form `<n> -R <owner/name> <method> --match-head-commit <sha>` names a repo whose base has no Hard Eng, and its PR is ready. Only a refused plain merge loads this module."""

import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from urllib.parse import quote

import shipping
from merge_guard import HEX, METHOD_FLAGS
from review_bypass import head_checks_problem
from ship_record import METHODS, SETTING_NAMES

PARTS = {"-R": "repo", "--repo": "repo", "--match-head-commit": "head"}
SECONDS = 3.0
NAME_LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-"
SETTING = {"rebase": SETTING_NAMES[0], **{kind: key for key, kind in METHODS}}


def plain_repo_problem(arguments: list[str], cwd: str, today: str) -> str | None:
    """None when the merge is the exact form, the repo's base has no `.hooks/hard-eng.py` and the PR is ready; `today` for any other form, a repo with Hard Eng, or when the guard cannot tell; else the reason. Every read ends by SECONDS, inside the hook's time limit."""
    merge = exact_form(arguments)
    if merge is None:
        return today
    repository, number, head, method = merge
    owner, name = repository.split("/")
    root, deadline = Path(cwd), time.monotonic() + SECONDS
    pulls: list[shipping._PullRequest] = []
    read = _within(
        deadline, lambda: pulls.append(shipping._pull(root, owner, name, number))
    )
    if read[0] is not None:
        return today
    pull = pulls[0]
    found = _within(
        deadline,
        partial(_installed, root, repository, pull.base_ref),
        partial(_method_problem, root, repository, method),
        partial(_behind_problem, root, repository, pull.base_ref, head),
        partial(head_checks_problem, root, owner, name, number, head),
    )
    if found[0] is not None:
        return today
    if pull.state != "open" or pull.draft:
        found.insert(0, "it is not open and ready for review")
    if pull.head_sha != head:
        found.insert(0, f"its head is {pull.head_sha}, not the typed {head}")
    if problem := next((item for item in found if item), None):
        return f"{repository} has no Hard Eng, but PR {number} is not ready to merge: {problem}."
    return None


def exact_form(arguments: list[str]) -> tuple[str, int, str, str] | None:
    """The repository, number, head and method of the exact form, its parts in any order; None for any other form."""
    found: dict[str, str] = {}
    words = iter(arguments)
    for word in words:
        key = PARTS.get(word) or ("method" if word in METHOD_FLAGS else "number")
        if key in found:
            return None
        found[key] = next(words, "") if word in PARTS else word
    number, head = found.get("number", ""), found.get("head", "")
    owner, _, name = found.get("repo", "").partition("/")
    if (
        set(found) != {"repo", "head", "method", "number"}
        or not (number.isascii() and number.isdecimal() and number[0] != "0")
        or len(head) != 40
        or head.strip(HEX)
        or not (owner and name)
        or (owner + name).strip(NAME_LETTERS)
    ):
        return None
    return (
        found["repo"].lower(),
        int(number),
        head.lower(),
        METHOD_FLAGS[found["method"]],
    )


def _installed(root: Path, repository: str, base: str) -> str | None:
    """None when the base has no `.hooks/hard-eng.py`; a note when it has; a GitHub error other than not found is raised."""
    marker = (
        f"repos/{repository}/contents/.hooks/hard-eng.py?ref={quote(base, safe='')}"
    )
    try:
        shipping.gh(root, "api", "--jq", ".sha", marker)
    except shipping.ShippingError as error:
        if str(error).endswith("(HTTP 404)"):
            return None
        raise
    return "the base has Hard Eng"


def _method_problem(root: Path, repository: str, method: str) -> str | None:
    settings = shipping.merge_settings(root, repository, SETTING_NAMES)
    if settings.get(SETTING[method]) is True:
        return None
    return f"{repository} does not allow {method} merges"


def _behind_problem(root: Path, repository: str, base: str, head: str) -> str | None:
    count = shipping._compare(root, repository, base, head).get("behind_by")
    if type(count) is not int:
        return "its comparison with the base is invalid"
    return f"it is {count} commit(s) behind {base}" if count else None


def _within(deadline: float, *calls: Callable[[], object]) -> list[str | None]:
    """Each call's refusal or None, run at once; a call that fails or has not ended at the deadline gives a refusal, and the guard does not wait for it."""
    results: list[str | None] = ["a GitHub read did not end in time"] * len(calls)

    def run(index: int, call: Callable[[], object]) -> None:
        try:
            outcome = call()
        except shipping.ShippingError as error:
            results[index] = f"a GitHub read failed: {error}"
            return
        results[index] = outcome if isinstance(outcome, str) else None

    threads = [
        threading.Thread(target=run, args=(index, call), daemon=True)
        for index, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return list(results)
