"""Read a `${{ … }}` expression: where a joint stands outside quotes and brackets, and what GitHub gives for an expression in a push run."""


def cut_points(text: str, joint: str, marks: str = "'\"") -> list[int] | None:
    """Where `joint` stands outside quotes and brackets; None when a quote or bracket does not close."""
    depth, quote = 0, ""
    found: list[int] = []
    for at, c in enumerate(text):
        if quote:
            quote = "" if c == quote else quote
        elif c in marks:
            quote = c
        elif c in "()[]":
            depth += 1 if c in "([" else -1
            if depth < 0:
                return None
        elif (
            depth == 0
            and text.startswith(joint, at)
            and (not found or at >= found[-1] + len(joint))
        ):
            found.append(at)
    return None if depth or quote else found


def unwrapped(arm: str) -> str:
    """An arm without the brackets that open at its start and close at its end."""
    while arm.startswith("("):
        depth = 0
        for at, c in enumerate(arm):
            depth += 1 if c == "(" else -1 if c == ")" else 0
            if depth == 0:
                break
        if depth or at != len(arm) - 1:
            return arm
        arm = arm[1:-1].strip()
    return arm


def split_top(text: str, joint: str) -> list[str]:
    """The parts that `joint` joins at the top level, each without the brackets around the whole of it; the whole text when a quote or bracket does not close."""
    text = unwrapped(text.strip())
    cuts = cut_points(text, joint) or []
    starts = [0, *(at + len(joint) for at in cuts)]
    return [
        unwrapped(text[a:b].strip())
        for a, b in zip(starts, [*cuts, len(text)], strict=True)
    ]


def outside_negations(text: str) -> str:
    """The text without its `!( ... )` groups, as an event test inside one no longer rules a pull request out."""
    text = " ".join(text.split()).replace("! (", "!(")
    start = text.find("!(")
    while start >= 0:
        depth, quoted, end = 0, False, start + 1
        for end in range(start + 1, len(text)):
            quoted ^= text[end] == "'"
            depth += 0 if quoted else {"(": 1, ")": -1}.get(text[end], 0)
            if depth == 0:
                break
        text = text[:start] + text[end + 1 :]
        start = text.find("!(", start)
    return text


def literal(text: str) -> bool:
    """Whether the text is one quoted string with no quote inside."""
    return len(text) > 1 and text[0] == "'" and text.find("'", 1) == len(text) - 1


def balanced(text: str) -> bool:
    return cut_points(text, "||", "'") is not None


def exact(text: str, event: str) -> str | bool | None:
    """What GitHub gives for an expression in a run that `event` starts, from `||`, `&&`, `!(…)`, quoted strings, `true`, `false` and tests of the event name; None when a part that GitHub evaluates is another thing."""
    text = text.strip()
    while text[:1] == "(" and text[-1:] == ")" and balanced(text[1:-1]):
        text = text[1:-1].strip()
    for joint, stops in (("||", True), ("&&", False)):
        cuts = cut_points(text, joint, "'")
        if cuts is None:
            return None
        if cuts:
            starts = [0, *(at + len(joint) for at in cuts)]
            parts = [text[a:b] for a, b in zip(starts, [*cuts, len(text)], strict=True)]
            return joined(parts, stops, event)
    if text.startswith("!(") and text.endswith(")") and balanced(text[2:-1]):
        value = exact(text[1:], event)
        return None if value is None else not value
    if literal(text):
        return text[1:-1]
    if text in ("true", "false"):
        return text == "true"
    return name_test(text, event)


def joined(parts: list[str], stops: bool, event: str) -> str | bool | None:
    """The value of the part at which GitHub stops: the first one that is `stops` as a condition, else the last one."""
    value: str | bool | None = None
    for part in parts:
        value = exact(part, event)
        if value is None or bool(value) is stops:
            break
    return value


def name_test(text: str, event: str) -> bool | None:
    """What `==` or `!=` between `github.event_name` and a quoted string gives, with no regard to case."""
    for op in ("==", "!="):
        left, found, right = text.partition(op)
        sides = [left.strip(), right.strip()]
        if found and "github.event_name" in sides:
            named = sides[1 - sides.index("github.event_name")]
            if literal(named) and named.isascii():
                return (named[1:-1].upper() == event.upper()) is (op == "==")
    return None


def push_value(body: str) -> str | bool | None:
    """What the body of one whole `${{ … }}` gives in each push run; None when it is not known, or when the body ends the expression before its end."""
    if '"' in body or cut_points(body, "}}", "'") != []:
        return None
    return exact(body, "push")
