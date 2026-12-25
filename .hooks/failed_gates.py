"""The Stop hook's summary of a failed check: the failed gate names, the first failing gate's output and the first lines of each other failing gate; only a failing Stop loads it."""

import re
from itertools import islice

FAILED_COMMAND_LINE = re.compile(
    r"FAIL (\S+?)(?: \(exit \d+;|: (?:[^\n]|\n(?!(?:PASS|FAIL|OUTPUT|CHECK) ))*?; elapsed)"
    r"(?:[^\n]*? @ (\S+))?"
)
DEBT_FAILED = re.compile(r"(?m)^FAIL (\S+) @ (\S+): ")


FIRST_LINES = 5
LINE_LIMIT = 200
OTHERS = "First lines of the other failing gates; run the check again for all:\n"


def gate_output(log: str, name: str, package: str) -> tuple[str, str] | None:
    """What a gate printed, from its OUTPUT line to its result line, and the log after it."""
    owner = re.escape(f"{package}/" if package else "") or r"(?:\S*/)?"
    start = re.search(rf"OUTPUT {owner}{re.escape(name)}(?=[ \n])[^\n]*\n", log)
    if start is None:
        return None
    body = log[start.end() :]
    finished = re.escape(name) + r"(?: \(exit|:)[^\n]*" + place(package) + r"(?!\S)"
    end = re.search(rf"(?m)^(?:CHECK|OUTPUT) \S*/\S+|(?:PASS|FAIL) {finished}", body)
    cut = end.start() if end else len(body)
    return body[:cut], body[cut:]


def place(package: str) -> str:
    return f" @ {re.escape(package)}" if package else r"(?: @ \S+)?"


def failure_summary(log: str) -> str:
    """Failed gate names, then the first failing gate's output from its start, then the first lines of each other failing gate, then each failed regression proof."""
    from debt import bounded, keep_debt_lines
    from run_recap import PROOF

    found = [*FAILED_COMMAND_LINE.finditer(log), *DEBT_FAILED.finditer(log)]
    results: dict[tuple[str, str], str] = {}
    for result in sorted(found, key=lambda m: m.start()):
        key = (result[1], result[2] or "")
        results[key] = results.get(key) or reason(log, result)
    failures = [f for f in results if f"\nDEBT {f[0]} @ {f[1]}:" not in log]
    if not failures:
        return bounded(log, tail=True)
    named = {p for _, p in failures} - {".", ""}
    labels = [f"{n} @ {p}" if named else n for n, p in failures]
    heading = "Failed gates: " + ", ".join(dict.fromkeys(labels)) + "\n"
    shown = gate_output(log, *failures[0])
    if shown is None:
        return heading + bounded(log, tail=True)
    name, where = re.escape(failures[0][0]), place(failures[0][1])
    beyond = rf"(?m)^(?:FAIL {name}{where}: (?:findings beyond|\d+ recorded lines are fixed).*\n(?:  .*\n)*|Hard Eng: {name} stopped at its limit;.*\n)"
    others = [
        f"{label}:\n" + "".join(f"  {line}\n" for line in lines)
        for (gate, package), label in dict(zip(failures, labels, strict=True)).items()
        if (gate, package) != failures[0]
        and (lines := first_lines(log, gate, package, results[gate, package]))
    ]
    proofs = [f"{line}\n" for line in log.split("\n") if line.startswith(f"  {PROOF}")]
    return (
        heading
        + bounded(keep_debt_lines(shown[0], log))
        + "".join(re.findall(beyond, shown[1])[:1])
        + (OTHERS + "".join(others) if others else "")
        + bounded("".join(proofs))
    )


def reason(log: str, result: re.Match[str]) -> str:
    """A result that gives its reason in words, to the end of its line; an exit code gives none."""
    if result[0].startswith(f"FAIL {result[1]} (exit"):
        return ""
    end = log.find("\n", result.end())
    return log[result.start() : end if end >= 0 else len(log)]


def first_lines(log: str, name: str, package: str, why: str) -> list[str]:
    """The gate's reason, then its first output lines, without terminal codes and each cut short."""
    from debt import ANSI

    shown = gate_output(log, name, package)
    lines = ANSI.sub("", f"{why}\n{shown[0] if shown else ''}").splitlines()
    kept = islice((line for line in lines if line.strip()), FIRST_LINES)
    return [line[:LINE_LIMIT] for line in kept]
