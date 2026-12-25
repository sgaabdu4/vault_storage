"""The rule findings of one check: a static run holds each group until its gates have run, so it lists them all together (#1893); the quick check at the end of a turn stops at the first group."""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def holding(found: list[str], hold: bool) -> Generator[None]:
    """Keep a refusal in `found` until the gates have run when `hold` is set, else let it stop the check."""
    try:
        yield
    except ValueError as error:
        if not hold:
            raise
        found.append(str(error))


def static_rules(
    root: Path, base: str | None, screens: bool, stage: str | None
) -> tuple[set[str], list[str]]:
    """The changed files and every rule finding of a static run, from the same rules as the quick check."""
    from comments import RuleFindings, validate_comments, validate_rules
    from debt import debt_point, require_shrink

    found: list[str] = []
    with holding(found, hold=True):
        require_shrink(root, debt_point(root, base), full=False)
    with holding(found, hold=True):
        validate_comments(root, base)
    try:
        return validate_rules(root, base, screens, stage=stage, hold=True), found
    except RuleFindings as findings:
        return findings.changed, [*found, *findings.entries]


def change_rules(
    change: tuple[Path, str | None, bool, str | None],
    kind: tuple[bool, bool, bool],
    read_files: Callable[[set[str]], None],
) -> tuple[set[str], list[str]]:
    """The changed files and the rule findings that wait for the gates; `kind` says whether another part of the check reads the change, whether the check is quick and whether it is static, and `read_files` runs the rules that read the changed files alone."""
    import plans
    from debt import checked_rules

    root, base, screens, stage = change
    skip, quick, static = kind
    rules: tuple[set[str], list[str]] = (set(), [])
    if not skip:
        rules = (
            static_rules(root, base, screens, stage)
            if static
            else checked_rules(root, base, screens, quick, stage)
        )
        with holding(rules[1], static):
            read_files(rules[0])
    with holding(rules[1], static):
        plans.validate_records(root, base)
    return rules


def changed_rules(
    root: Path, changed: set[str], quick: bool, verify_plan: bool
) -> None:
    """The quick check scans the changed sources for backend query names and dropped replies, which the full check scans in the whole-project pass; only the full check reads the test projects of the changed plans."""
    if quick:
        from project_files import UNOWNED
        from source_scan import reply_candidates

        if own := reply_candidates(root, sorted(changed), UNOWNED):
            from changed_scans import scan_refusal

            scan_refusal(root, own)
    elif verify_plan:
        from plan_runs import cited_proof_check, staging_skip_check

        staging_skip_check(root, changed)
        cited_proof_check(root, changed)
