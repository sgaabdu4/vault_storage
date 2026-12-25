"""The one correction of a look answer that code refuses for its form: the same reviewer gets its own answer and the refusal back, with no picture, and gives the answer again."""

import tempfile
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from challenge import common_dir, note_reviewer_failure
from look_answer import (
    FRAME,
    answer_lines,
    judge,
    judged_names,
    part_says,
    recheck_lines,
    settled_quotes,
    stated_lines,
)
from look_ends import Ends, without_old_fails, without_uncounted
from look_facts import item_keys
from look_records import shown_line, with_code_decisions, with_earlier_fails
from look_reviewer import folder_proof, run_reviewer
from plans import split_rule_line

type Judged = tuple[str, list[str], dict[str, str]]

ITEM_REFUSAL = "not done: `"
PROMPT = (
    "Your answer to a design review was refused by a code check, and no image is "
    "available now. Do not open any file. The refusal was:\n{refusal}\n\nYour answer was:\n"
    "{answer}\n\nGive the whole answer again, with the same rule lines, Image lines and "
    "VERDICT line. Change only what the refusal names; keep every other line as it is."
)


def repaired(
    reviewer: str,
    root: Path | None,
    answer: str,
    judged: Callable[[str], Judged],
) -> tuple[str, Judged]:
    """The answer and its judgement. After a refusal of the answer's form, not of unopened images, one corrected answer of the same reviewer, judged the same way; the refusal of that answer stands when it fails too."""
    first = judged(answer)
    if not first[0].startswith("not done") or "did not open" in first[0]:
        return answer, first
    with tempfile.TemporaryDirectory(prefix="hard-eng-look-fix-") as temporary:
        folder = Path(temporary).resolve()
        prompt = PROMPT.format(refusal=first[0], answer=answer)
        result, problem, failed = run_reviewer(reviewer, folder, prompt, root)
        if failed and root is not None:
            note_reviewer_failure(common_dir(root), root, reviewer, problem)
        text = (
            ""
            if failed or result is None
            else folder_proof(reviewer, result.stdout, folder)[2]
        )
    return (text, judged(text)) if text.strip() else (answer, first)


def kept_frames(
    refusal: str,
    answer: str,
    names: list[str],
    frames: dict[str, dict[str, object] | None],
    ends: Ends,
    earlier: list[tuple[str, str]],
) -> tuple[list[str], list[dict[str, str]]]:
    """The frames that a refused answer leaves unnamed: none unless the refusal is about one item. Then the answer's rule lines go through the stages that a judged answer goes through, and each frame is kept that neither the refused item nor a Fail line left by them names. A refusal of the whole answer, such as a skipped rule, keeps none."""
    if not refusal.startswith(ITEM_REFUSAL):
        return [], []
    lines = [
        line
        for line in answer_lines(answer.strip().splitlines())
        if split_rule_line(line)[1] in {"Pass", "Fail", "N/A"}
    ]
    _, lines = with_code_decisions("findings", lines, frames)
    _, lines, moved = without_uncounted("findings", lines, ends)
    kept, old = without_old_fails(earlier, ends)
    _, lines = with_earlier_fails("findings", lines, kept)
    refused = refusal.removeprefix(ITEM_REFUSAL).partition("`")[0]
    named = set(FRAME.findall(refused)) | {
        frame
        for line in lines
        if split_rule_line(line)[1] == "Fail"
        for frame in FRAME.findall(line)
    }
    kept_names = [name for name in names if name not in named]
    moved += [entry for entry in old if entry not in moved]
    return kept_names, [
        entry
        for entry in moved
        if entry["item"].partition(":")[0].strip() in kept_names
    ]


def finish(
    record: dict[str, object],
    reviewer: str,
    root: Path | None,
    answer: str,
    session: str,
    *,
    names: list[str],
    times: dict[str, str],
    frames: dict[str, dict[str, object] | None],
    items: list[tuple[str, str]],
    earlier_fails: list[tuple[str, str]],
    ends: Ends,
    design: str,
    unmeasured: bool,
) -> None:
    """Judge the reviewer's answer after the one correction and set the outcome, rules, details and session on the record; a not done run keeps the pictures that no problem names."""
    keys = {name: item_keys(frame) if frame else {} for name, frame in frames.items()}
    read = {name: name in times for name in names}
    rechecks = [rule for rule, _ in items]
    cited = {frame: delta.cites for frame, delta in (ends.delta | ends.added).items()}
    answer, (outcome, rule_lines, details) = repaired(
        reviewer,
        root,
        answer,
        lambda text: judge(
            text,
            names,
            read,
            design=design,
            unmeasured=unmeasured,
            rechecks=rechecks,
            keys=keys,
            cited=cited,
            shown=[(rule, shown_line(text)) for rule, text in items],
        ),
    )
    if outcome.startswith("not done"):
        record["answer"] = answer
        kept, moved = kept_frames(outcome, answer, names, frames, ends, earlier_fails)
        if kept:
            record["kept"] = kept
        if moved:
            record["not_counted"] = moved
    else:
        outcome, rule_lines = with_code_decisions(outcome, rule_lines, frames)
        wanted = judged_names(unmeasured)
        stated = stated_lines(answer, wanted)
        says = part_says(stated, wanted, cited)
        outcome, rule_lines, moved = without_uncounted(outcome, rule_lines, ends, says)
        earlier_fails, old = without_old_fails(earlier_fails, ends)
        outcome, rule_lines = with_earlier_fails(outcome, rule_lines, earlier_fails)
        rule_lines = settled_quotes(rule_lines, stated, cited, items)
        moved += [entry for entry in old if entry not in moved]
        if moved:
            record["not_counted"] = moved
    record.update(
        outcome=outcome,
        rules=rule_lines,
        details=details,
        session=sha256(session.encode()).hexdigest(),
    )
    if items:
        record["rechecks"] = recheck_lines(answer)
