"""How a stored review and repair advice are shown."""

FIX_RULES = (
    "Verify each finding against source first: a real one is a fault that the source "
    "shows and real use can reach, a project rule that the source breaks, or a part "
    "that the source shows the intended outcome does not need. `must fix` needs a fix or a "
    "decline; a `worth fixing` point does not block, so record it as a follow-up after "
    "the merge. In this round, fix or decline each listed `must fix` point. Name each "
    "mistake that you fix, then fix every place in the change that has it, also a place "
    "that the reviewer did not cite: each place, or once in the code they share. Remove "
    "dead code, and make no other repair. Add no new behaviour beyond the intended "
    "outcome, and do no rebase onto an unmerged branch. A finding can cite a line that "
    "this change did not change. If the base gives the same fault with no part of this "
    "change and no check reports it, decline the finding in a `Review declined` line with that evidence. Report "
    "that base fault to the user as its own task; it does not block this change. If this "
    "change made the fault reachable, fix the change. Fix a fault in a part that "
    "the intended outcome needs with the smallest correct change: a check in the "
    "faulty code and a test are fine, and a new mode, option, fallback or stored "
    "state is not. When the smallest correct fix would need one of those, or the "
    "intended outcome does not need the part that holds the fault, remove the part "
    "that holds the fault or ask the user. When you cannot tell whether the outcome "
    "needs a part, keep it and ask the user. After a fix, trace the failing case and "
    "the normal path through each changed function and its callers, and remove what "
    "the fix left unused. For a finding that is disproved, outside a heuristic's "
    "documented scope, or that the user chose not to repair, add `Review declined: "
    "<file:line> <finding> :: <reason>` to a plan this branch changes, with every "
    "file:line of the finding before the `::`. For an owner's product choice, add one "
    "`Decision: <choice> — <the owner's words and a date>` line to the plan's "
    "ux_reference section instead; a finding that cites that line (`<plan>:<line>`) "
    "is answered by it."
)
ORIGINS = (
    "Each count is of `must fix` lines that cite a file and a line. Each such line counts "
    "once, at its first cited place, sorted by where that cited line came from. The counts "
    "also hold lines that this round marks as not counted, and no `must fix` line without "
    "a place. Made by a repair: the branch changed the "
    "line after the last reviewed head. First change: the branch changed the line, but "
    "not after the last reviewed head. Made by a join: the branch did not change the "
    "line, and the base changed it after the last review. Base: the branch did not "
    "change the line, and the base did not change it after the last review. In a review "
    "with no earlier review record, each place is first change or base."
)
ROUNDS = "This change has had {count} review rounds with findings. "
GENERAL = (
    "Before one more fix round, ask of each real finding: does the intended outcome "
    "need the part that holds the fault? Yes: fix the fault as usual. No: remove "
    "the part or ask the user, and add no more code to it."
)
REPEATED = (
    "These files had a `must fix` in this review and in the review before it: {files}. "
    "Stop case repairs in these files: a case repair is one fix for one example. "
    "Find the cause that those findings share. Write one rule for it: which inputs "
    "change, and what each of them gives; every other input as on the base. List the "
    "counterexamples: the examples that beat the earlier fixes. Prove the rule with "
    "one generated table. Its rows are the counterexamples, the edges of the rule and "
    "inputs outside the rule. Expected values for an intended change come from the "
    "requirement. All other expected values come from a run of the same inputs on the "
    "base branch. For a part that the base lacks, each expected value comes from the "
    "requirement. A finding in these files that does not share the cause gets its own "
    "fix, as usual. If no rule fits, remove the added part, or ask the user if the "
    "outcome needs it."
)
STOP_AT = 3
STOP_WAYS = (
    "Take no new captures and start no new round yet. Show the person each open point and "
    "ask which way to go: ship the part that is clean and move the rest to a new branch, "
    "take out the part that keeps failing, or go on. When the person already chose one of "
    "these for this change, follow that. With nobody to answer, move the part that keeps "
    "failing to a new branch. An open `must fix` or counted Fail still blocks."
)
OLD_RECORD = object()
MOVE_LIMIT = (
    "The repeated-file check compares the file names of two reviews in a row. "
    "It cannot see the same fault after the fault moves to another file."
)


def stop_line(count: int, kind: str) -> str:
    """The line that ends a change that goes round and round, or an empty text before the third round."""
    if count < STOP_AT:
        return ""
    return (
        f"Stop: {count} {kind} rounds of this change ended with findings. {STOP_WAYS}"
    )


def repair_advice(count: int, repeated: set[str], origins: object) -> None:
    if isinstance(origins, dict):
        later = (
            f"{origins['repair']} made by a repair, {origins['join']} made by a join, "
            if "repair" in origins
            else ""
        )
        print(
            f"Placed must fix: {later}{origins['first_change']} first change, {origins['base']} base."
        )
        print(ORIGINS)
    elif origins is None:
        print("Placed must fix: Git could not determine origins.")
    print(FIX_RULES)
    if count >= 2:
        advice = (
            REPEATED.format(files=", ".join(sorted(repeated))) if repeated else GENERAL
        )
        print(ROUNDS.format(count=count) + advice + " " + MOVE_LIMIT)
    if stop := stop_line(count, "review"):
        print(stop)


def fresh_review(reviewer: str) -> str:
    return f"review by a fresh {reviewer} session"


COUNTS_FOR = (
    "This same-model result counts for this commit, and for a later commit when the only "
    "files that differ between the two are plan files or plain Markdown docs (no rule, "
    "design or requirements file). Any other difference, and a rebase onto a changed "
    "base, needs a new review."
)


def same_model_text(record: dict[str, object] | dict[str, str]) -> str:
    """The label of a result by a session of the same agent as the working one, with the model that ran it."""
    model = record.get("model")
    return f"same model: {model}" if model else "same model"


CARRIED_LABELS = {
    "hard-eng-update": "across a Hard Eng update",
    "plan-only": "across plan/docs-only commits",
    "disjoint-rebase": "across a disjoint rebase",
    "same-change-rebase": "across a rebase with nothing new to read",
}


def reviewed_by(record: dict[str, str]) -> str:
    """Who reviewed, for the line that shipping prints: a fresh session of the same agent and a session of the host harness are named as such."""
    reviewer, via = record["reviewer"], record.get("via")
    if source := record.get("carried_from"):
        label = CARRIED_LABELS.get(
            record.get("carried_reason", "hard-eng-update"),
            CARRIED_LABELS["hard-eng-update"],
        )
        carried = (
            f", carried across an equal tree from {source[:12]}"
            if record.get("carried_reason") == "equal-tree"
            else f", carried from {source[:12]} {label}"
        )
    elif settled := record.get("settled_from"):
        carried = f", settled in code from {settled[:12]}"
    else:
        carried = ""
    if not (fresh := record.get("fresh")):
        return (
            f"Independent review by {reviewer}"
            + (f" in a {via}" if via else "")
            + carried
        )
    why = fresh if via else f"other agents failed: {fresh}"
    return f"{fresh_review(reviewer).capitalize()} ({why}; {same_model_text(record)}){carried}"


def announce(revision: str, record: dict[str, object] | dict[str, str]) -> None:
    """Say who reviewed a revision, with what result and where the review is."""
    reviewer, outcome = str(record["reviewer"]), record["outcome"]
    fresh, via = record.get("fresh"), record.get("via")
    label = (
        fresh_review(reviewer).capitalize()
        if fresh
        else f"Independent review by {reviewer}" + (f" in a {via}" if via else "")
    )
    print(f"{label} at {revision}: {outcome}")
    if fresh:
        print(f"Fresh {reviewer} session reviewed, because: {fresh}")
        print(f"Result label: {same_model_text(record)}")
        if record.get("once") and outcome == "clean":
            from challenge_tree import review_tree

            # No review of a join carries over a later commit.
            if not review_tree(str(record.get("covers"))):
                print(COUNTS_FOR)
    print(f"Reviewer output: {record['output']}")


def must_fix_counts(said: str) -> bool:
    """Whether the lower-case text after the place of a finding, which holds both labels, blocks: `worth fixing` decides only when it stands right after the place, other text comes before `must fix`, and no further file:line follows, since that can be the place of a second fault."""
    before, _, after = said.partition("worth fixing")
    between = after.partition("must fix")[0]
    words = "".join(c if c.isalpha() else " " for c in between).split()
    # A place in brackets, quotes or a link counts too, so this reads letters, a colon and a digit in one word.
    placed = any(
        word[at - 1 : at] == ":" and any(map(str.isalpha, word[:at]))
        for word in after.split()
        for at, char in enumerate(word)
        if char.isdigit()
    )
    return any(map(str.isalpha, before)) or set(words) <= {"or", "and"} or placed
