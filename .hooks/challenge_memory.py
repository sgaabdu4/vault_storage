"""What a review round knows of the earlier ones (#1923): a session of the working agent also gets the earlier reviews by that agent, another agent only those that count as evidence, and a round that reads the whole change again says why."""

from __future__ import annotations

from pathlib import Path

from challenge import (
    ANY_AGENT,
    branch_reflog,
    earlier_reviews,
    git_text,
    store,
    unplaced_must_fix,
)

WHOLE = "This round reads the whole change: {reason}."
SWITCHED = (
    "only an agent that checked its own work reviewed this branch before, and another "
    "agent starts with a full read"
)
DETACHED = "HEAD is on no branch, so no earlier review is found; check out the branch to go on from its last review"
OTHER_NAME = "the earlier review at {commit} belongs to another branch name, or to this one before it was made again; only work that goes on under one name gets a smaller round"
NO_PLACE = "the last review holds a `must fix` or ended with findings, and names no file and line for it"
NO_LINES = "Git cannot give the lines changed since the last review, or a changed file has a name that no finding line can cite"
JOINED = "a branch was joined, and the last review does not cover each file that changed since"


MIXED = (
    "A new session of your own agent checks the earlier points and the changed lines. "
    "Another agent reads the whole change, since only your own agent reviewed it so far."
)


def fix_history(
    root: Path, revision: str, covers: str | None
) -> list[tuple[str, str, str]]:
    """Each earlier review of the change, whoever gave it: the count of rounds and the origin of a fault carry no result over."""
    from challenge_tree import review_tree

    join = (covers or "") if review_tree(covers) else ""
    return earlier_reviews(root, revision, join=join, own=ANY_AGENT)


def _reviewed_elsewhere(root: Path, folder: Path, revision: str, point: str) -> str:
    """The newest commit since the branch point, before `revision`, that holds a review record."""
    found = git_text(root, "rev-list", f"{point}..{revision}").split()
    return next(
        (one for one in found[1:] if (folder / f"{one}.json").is_file()),
        "",
    )


def whole_reason(
    root: Path,
    reviews: list[tuple[str, str, str]],
    change: tuple[str, str, str],
    common: Path | None = None,
) -> str:
    """Why this round is an open one although the change was reviewed before; empty for a first review, which starts no Git command here. `change` is the commit, its branch point and the join that is reviewed."""
    from challenge_bundle import closing_points

    revision, point, join = change
    folder = store(root, revision, common=common).parent
    if reviews:
        newest = reviews[0][2]
        if unplaced_must_fix(newest) or (
            newest.rstrip().endswith("VERDICT: findings")
            and not closing_points(reviews)
        ):
            return NO_PLACE
        return JOINED if join else NO_LINES
    if not any(folder.glob("*.json")):
        return ""
    if earlier_reviews(root, revision, common, join=join, own=ANY_AGENT):
        return SWITCHED
    if commit := _reviewed_elsewhere(root, folder, revision, point):
        named = OTHER_NAME.format(commit=commit[:12])
        return named if branch_reflog(root) else DETACHED
    return ""


def say_passed(
    passed: tuple[int, int, int, int], focus: str, whole: bool, reason: str
) -> None:
    """Print how many earlier reviews and plan decisions went to the reviewer, of how many, where its focus starts, and why it reads the whole change again."""
    kept, reviews, decided, declined = passed
    if reason:
        print(WHOLE.format(reason=reason))
    print(
        f"Earlier reviews passed: {kept}; plan decisions passed: {decided}; "
        f"focus starts at {focus[:12]}"
    )
    if kept < reviews or decided < declined or not whole:
        newest = (
            ""
            if whole
            else "; the newest review was cut, so the focus is the whole change"
        )
        print(
            f"Cut for size: {reviews - kept} older reviews, "
            f"{declined - decided} older decisions{newest}"
        )


def round_note(
    root: Path, revision: str, point: str, covers: str | None, host: str
) -> str:
    """What the working session is told about the size of the next round when a separate session reviews: why it reads the whole change again, or that this depends on the agent; empty when there is nothing to say."""
    from challenge_bundle import closing_scope
    from challenge_tree import review_tree

    join = (covers or "") if review_tree(covers) else ""
    reviews = earlier_reviews(root, revision, join=join, own=host)
    if reviews and closing_scope(root, reviews, revision, covers)[0]:
        return "" if earlier_reviews(root, revision, join=join) else MIXED
    reason = whole_reason(root, reviews, (revision, point, join))
    return WHOLE.format(reason=reason) if reason else ""
