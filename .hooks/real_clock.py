"""A test that depends on wall time fails: a real clock read that no fake clock covers (see clock_scope), or a fixed-time wait in a UI or E2E test; a fixed time passed in, a fake clock advance or a wait for a condition passes."""

import re
import tokenize
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from local_stack_layout import is_e2e_test
from plans import _is_test as is_test_path
from project_files import UNOWNED, name_path
from source_scan import (
    JAVASCRIPT,
    newline_offsets,
    python_marks,
    scanned_spans,
)

if TYPE_CHECKING:
    from clock_scope import Fixture

REAL_CLOCK_HEADER = (
    "Clock in tests: A test sets the clock it needs inside the test "
    "(testing.md, Clock + zone). A test that reads the real clock fails at midnight, "
    "in another time zone or near a time limit. Use a fake clock or pass a fixed time; "
    "never suppress it."
)
PYTHON = frozenset({".py", ".pyi"})
CLOCK_SUFFIXES = PYTHON | {".dart"} | JAVASCRIPT
TRIGGERS = {
    "python": re.compile(
        r"\.\s*(now|utcnow|today|time_ns|time|localtime|gmtime|ctime|asctime|strftime)\b"
    ),
    "dart": re.compile(r"DateTime\s*\.\s*(now|timestamp)\b"),
    "javascript": re.compile(r"(Date|Temporal)\b"),
}
PYTHON_OWNER = re.compile(r"\b(datetime|date|time|timezone|pendulum|arrow)\s*$")
PYTHON_ANY_CALL = {
    "datetime": {"now", "utcnow", "today"},
    "date": {"today"},
    "time": {"time", "time_ns"},
    "timezone": {"now"},
    "pendulum": {"now"},
    "arrow": {"now", "utcnow"},
}
PYTHON_EMPTY_CALL = {"time": {"localtime", "gmtime", "ctime", "asctime"}}
PYTHON_ONE_ARGUMENT = {"time": {"strftime"}}
QUOTES = frozenset("'\"")
OPENERS, CLOSERS = frozenset("([{"), frozenset(")]}")
EMPTY_CALL = re.compile(r"\s*\(\s*\)")
ASSIGNED = re.compile(r"\s*=[^=]")
DATE_NOW = re.compile(r"\s*\.\s*now\b")
TEMPORAL_NOW = re.compile(r"\s*\.\s*Now\b")
CALL_OPEN = re.compile(r"\s*\(")
NEW_BEFORE = re.compile(r"\bnew\s+$")
NAME_CHARACTERS = frozenset("_$")
LOOK_BACK = 16
MAX_OFFSET = 1 << 62
FAKES = {
    "python": re.compile(
        r"\b(?:freezegun|freeze_time|time_machine|freezer)\b"
        r"|\b(?:setattr|patch|object)\s*\([^\n]*\b(?:time|datetime|date|now|today|utcnow|clock)\b"
    ),
    "javascript": re.compile(
        r"\b(?:useFakeTimers|setSystemTime|MockDate|mockdate|timekeeper|FakeTime|FakeTimers)\b"
        r"|fake-timers|\bspyOn\s*\(\s*(?:(?:global|globalThis|window)\s*\.\s*)?Date\b"
        r"|\bstubGlobal\s*\(\s*['\"]Date['\"]"
    ),
}
DART_HINT = "`withClock` and `fakeAsync` never change it, so read `clock.now()`"
FIXED_WAIT_HEADER = (
    "Fixed waits in tests: A UI or E2E test waits for the element, the network call "
    "or the state it needs (testing.md, Waits + timeouts). A fixed-time wait fails on a "
    "busy machine. A set length runs on a fake clock, a fake answers at once or on the "
    "fake clock, and an outside service's retry window belongs in its fake. Replace "
    "it; never suppress it."
)
POSITIONAL_SELECTOR_HEADER = (
    "Positional selectors in tests: A UI or E2E test locates elements by role and "
    "accessible name, label or data attribute, not by DOM position, hashed CSS-module "
    "class name or screen coordinates. Replace it; never suppress it."
)
SELECTOR_DIRECT_MARKS = (":nth-", "xpath=", "__", "._")
XPATH_OPEN_MARKS = ("'//", '"//', "`//", "(//", ">> //", ".//")
XPATH_STRATEGY_MARKS = ("By.xpath", "document.evaluate")
XPATH_ALIAS_MARKS = ("xpath/", "xpath:", "'xpath'", '"xpath"') + (
    "by_xpath",
    "cy.xpath",
    ".waitForXPath",
    ".$x",
)
SELECTOR_CALL_HINTS = (
    "locator",
    "frameLocator",
    "querySelector",
    "query_selector",
    "waitForSelector",
    "wait_for_selector",
    "find_element",
    "findElement",
    "By.css",
    "By.xpath",
    "By.className",
    "cy",
    "closest",
    "matches",
    ".find",
    ".click",
    ".hover",
    "document.evaluate",
    ".$",
    ".waitForXPath",
    "webdriverio",
    "@wdio/globals",
)
PLAYWRIGHT_TAIL = (
    "wait for the element, the network call or the state instead; for a set length, "
    "install a fake clock (`page.clock.install()`, then `page.clock.{}(ms)`)"
)
WAIT_TAILS = {
    "javascript": PLAYWRIGHT_TAIL.format("runFor"),
    "python": PLAYWRIGHT_TAIL.format("run_for"),
    "dart": (
        "wait for the element or the state instead (`pumpAndSettle` or a finder "
        "wait); for a set length, use `fakeAsync` or the widget test binding"
    ),
}
TIMERS_TAIL = (
    "wait for the element, the network call or the state instead; for a set length, "
    "use the test runner's fake timers ({})"
)
RUNNER_TIMERS = {
    "vi": "`vi.useFakeTimers()`, then `vi.advanceTimersByTime(ms)`",
    "jest": "`jest.useFakeTimers()`, then `jest.advanceTimersByTime(ms)`",
    "": "`vi.useFakeTimers()` or `jest.useFakeTimers()`, then that runner's `advanceTimersByTime(ms)`",
}
VITEST = re.compile(r"""['"]vitest['"]|\bvi\s*\.""")
JEST = re.compile(r"""['"](?:bun:test|@jest/globals)['"]|\bjest\s*\.""")
PLAYWRIGHT_IMPORT = re.compile(r"""['"](?:@playwright/test|playwright)['"/]""")
WAIT_MARKS = {
    "javascript": ("Timeout", "sleep"),
    "python": ("sleep", "wait_for_timeout"),
    "dart": ("sleep", "pump", "delayed"),
}
PLAYWRIGHT_MARKS = {"javascript": "waitForTimeout", "python": "wait_for_timeout"}
WAIT_TRIGGERS = {
    "javascript": re.compile(r"(waitForTimeout|setTimeout|sleep)\s*\("),
    "python": re.compile(r"(wait_for_timeout|sleep)\s*\("),
    "dart": re.compile(r"(pump|sleep|delayed)\s*\("),
}
UI_LIBRARY = re.compile(
    r"""['"](?:@testing-library/[\w.-]+|@playwright/test|playwright|puppeteer|cypress"""
    r"|react(?:-dom|-native)?|vue|@vue/[\w.-]+|svelte|solid-js|enzyme|jsdom|happy-dom"
    r"""|webdriverio|detox)['"/]"""
)
IMPORTED = re.compile(r"(?:\bfrom|\brequire\s*\(|\bimport\s*\(?)\s*$")
PYTHON_UI_IMPORT = re.compile(
    r"(?m)^[ \t]*(?:from|import)[ \t]+(?:playwright|selenium|appium)\b"
)
PYTHON_UI_HINTS = ("playwright", "selenium", "appium")
DART_UI_HINTS = ("package:flutter_test/", "package:integration_test/")
UI_SUFFIXES = (".tsx", ".jsx")
LIVE_BINDINGS = (
    "IntegrationTestWidgetsFlutterBinding",
    "LiveTestWidgetsFlutterBinding",
)
WAIT_LOOK_BACK = 120
MEMBER = re.compile(r"\.\s*$")
AWAITED = re.compile(r"\bawait\s+$")
SLEEP_OWNER = re.compile(r"(?<![\w.])(time|asyncio)\s*\.\s*$")
AWAITED_FUTURE = re.compile(r"\bawait\s+Future\s*(?:<[^>\n]*>)?\s*\.\s*$")
PROMISE_OPEN = re.compile(
    r"\bnew\s+Promise\s*(?:<[^>\n]*>)?\s*\(\s*\(?\s*([\w$]+)\s*\)?\s*=>\s*\{?\s*"
    r"(?:(?:window|globalThis)\s*\.\s*)?$"
)
ZERO = r"0[0_]*(?:\.0*)?\s*\)"
NONZERO_ARGUMENT = re.compile(rf"\s*(?!{ZERO})[^)\s]")
RESOLVE_ARGUMENT = re.compile(rf"\s*([\w$]+)\s*,\s*(?!{ZERO})[^)\s]")
NUMBER_ARGUMENT = re.compile(rf"\s*(?!{ZERO})\d[\d_.]*\s*\)")
DURATION_ARGUMENT = re.compile(
    r"\s*(?:const\s+)?Duration\s*\((?!\s*\))(?!(?:\s*\w+\s*:\s*0\s*,?)+\s*\))"
)
PLAYWRIGHT_WAITS = frozenset({"waitForTimeout", "wait_for_timeout"})
LIVE_PUMP = "pump(Duration) on the live binding"
LIVE_DELAY = "Future.delayed on the live binding"
LIVE_WAITS = frozenset({LIVE_PUMP, LIVE_DELAY})
LOOP_HEAD = re.compile(r"\b(?:(while|for)\s*\(|(do)\s*\{)")
DO_TAIL = re.compile(r"\s*while\s*\(")
NEXT_WORD = re.compile(r"\S")
IF_HEAD = re.compile(r"\bif\s*\(")
STOP_WORD = re.compile(r"\b(?:break|return)\b")
LITERAL_WAIT = re.compile(
    r"\s*(?:[\w$]+\s*,\s*)?(?:\d[\d_.]*"
    r"|(?:const\s+)?Duration\s*\(\s*(?:\w+\s*:\s*\d[\d_]*\s*,?\s*)+\))\s*[,)]"
)
LOGICAL = re.compile(r"&&|\|\|")
STEP = re.compile(r"([\w$]+)\s*(?:\+\+|--|[-+*/]=)|(?:\+\+|--)\s*([\w$]+)")
ASSIGNMENT = re.compile(r"([\w$]+)\s*=(?![=>])([^;\n]*)")
NAMES = re.compile(r"[\w$]+")
CLOCK_READ = re.compile(
    r"\b(?:Date|DateTime|performance|clock)\s*\.\s*now\b|\bnew\s+Date\s*\(\s*\)"
)
CONSTANT = re.compile(r"true|\d[\d_]*")


def language(name: str) -> str:
    suffix = name_path(name).suffix
    if suffix in PYTHON:
        return "python"
    return "dart" if suffix == ".dart" else "javascript"


def name_before(text: str, at: int) -> bool:
    return at > 0 and (text[at - 1].isalnum() or text[at - 1] in NAME_CHARACTERS)


def argument_count(text: str, at: int) -> int | None:
    """Top-level arguments of the call that opens after the offset, or None when no call opens there."""
    opened = CALL_OPEN.match(text, at)
    if opened is None:
        return None
    depth, quote, commas, filled, index = 1, "", 0, False, opened.end()
    while index < len(text) and depth:
        character = text[index]
        if quote:
            index += character == "\\"
            quote = "" if character == quote else quote
        elif character in QUOTES:
            quote, filled = character, True
        elif character in OPENERS:
            depth += 1
        elif character in CLOSERS:
            depth -= 1
        elif character == "," and depth == 1:
            commas, filled = commas + 1, False
        elif not character.isspace():
            filled = True
        index += 1
    return commas + filled


def python_reads(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for read in TRIGGERS["python"].finditer(text):
        owner = PYTHON_OWNER.search(
            text, max(0, read.start() - LOOK_BACK), read.start()
        )
        if owner is None:
            continue
        kind, name = owner[1], read[1]
        if kind == "time" and text[owner.start() - 1 : owner.start()] == ".":
            continue
        if (
            (
                name in PYTHON_ANY_CALL.get(kind, ())
                and not ASSIGNED.match(text, read.end())
            )
            or (
                name in PYTHON_EMPTY_CALL.get(kind, ())
                and EMPTY_CALL.match(text, read.end())
            )
            or (
                name in PYTHON_ONE_ARGUMENT.get(kind, ())
                and argument_count(text, read.end()) == 1
            )
        ):
            found.append((owner.start(), f"{kind}.{name}"))
    return found


def javascript_reads(text: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for read in TRIGGERS["javascript"].finditer(text):
        at, end = read.start(), read.end()
        if name_before(text, at):
            continue
        if read[1] == "Temporal":
            if TEMPORAL_NOW.match(text, end):
                found.append((at, "Temporal.Now"))
            continue
        made = NEW_BEFORE.search(text, max(0, at - LOOK_BACK), at) is not None
        if DATE_NOW.match(text, end):
            found.append((at, "Date.now"))
        elif EMPTY_CALL.match(text, end):
            if made or text[at - 1 : at] != ".":
                found.append((at, "new Date" if made else "Date()"))
        elif made and not CALL_OPEN.match(text, end):
            found.append((at, "new Date"))
    return found


def clock_reads(kind: str, text: str) -> list[tuple[int, str]]:
    if kind == "python":
        return python_reads(text)
    if kind == "javascript":
        return javascript_reads(text)
    return [
        (read.start(), f"DateTime.{read[1]}")
        for read in TRIGGERS["dart"].finditer(text)
        if not name_before(text, read.start())
    ]


def hidden_spans(name: str, text: str, end: int) -> list[tuple[int, int, bool]]:
    """(start, end, whether a comment) of each comment and literal inside that starts by end, sorted; the scan stops after end."""
    suffix = PurePosixPath(name).suffix
    found: list[tuple[int, int, bool]] = []
    if suffix not in PYTHON:
        for comment, start, close, _ in scanned_spans(text, suffix):
            if start > end:
                break
            found.append(
                (start, close, True) if comment else (start + 1, close - 1, False)
            )
        return sorted(found)
    for mark in python_marks(text)[0]:
        if mark.start > end:
            break
        comment = mark.kind == tokenize.COMMENT
        found.append(
            (mark.start, mark.close, True)
            if comment
            else (mark.start + 1, mark.close - 1, False)
        )
    return sorted(found)


def covered(spans: list[tuple[int, int, bool]], at: int, comments: bool) -> bool:
    """Whether a comment, or with comments false any comment or literal inside, holds the offset."""
    return any(
        close > at
        for start, close, comment in spans[
            : bisect_right(spans, (at, MAX_OFFSET, True))
        ]
        if comment or not comments
    )


def clock_hits(
    name: str, text: str, shared: Callable[[], dict[str, "Fixture"]]
) -> list[str]:
    """Each line where the test file reads the real clock that no fake clock covers; in Dart nothing fakes `DateTime.now`."""
    kind = language(name)
    raw = clock_reads(kind, text)
    if not raw:
        return []
    fake = [m.start() for m in FAKES[kind].finditer(text)] if kind in FAKES else []
    end = len(text) if fake else raw[-1][0]
    spans = hidden_spans(name, text, end)
    reads = [(at, label) for at, label in raw if not covered(spans, at, False)]
    fake = [at for at in fake if not covered(spans, at, False)]
    if reads and (fake or kind == "python"):
        from clock_scope import javascript_excuser, python_excuser

        excused = (
            python_excuser(text, fake, shared())
            if kind == "python"
            else javascript_excuser(text, spans, fake)
        )
        reads = [(at, label) for at, label in reads if not excused(at)]
    if not reads:
        return []
    lines = newline_offsets(text)
    found = dict.fromkeys((bisect_left(lines, at) + 1, label) for at, label in reads)
    tail = (
        DART_HINT
        if kind == "dart"
        else "no fake clock set earlier in this test, or in a fixture or hook it uses, covers it; pass a fixed time instead"
    )
    return [
        f"{name}:{line} reads the real clock ({label}); {tail}" for line, label in found
    ]


def ui_test(kind: str, name: str, text: str) -> bool:
    """A test that drives a UI: in an E2E folder, a .tsx or .jsx file, or a file that imports a UI test library."""
    if is_e2e_test(name) or name.endswith(UI_SUFFIXES):
        return True
    if kind == "dart":
        return any(hint in text for hint in DART_UI_HINTS)
    if kind == "python":
        return any(hint in text for hint in PYTHON_UI_HINTS) and bool(
            PYTHON_UI_IMPORT.search(text)
        )
    return any(
        IMPORTED.search(text, max(0, found.start() - LOOK_BACK), found.start())
        for found in UI_LIBRARY.finditer(text)
    )


def wait_label(kind: str, text: str, trigger: re.Match[str]) -> str | None:
    """The fixed wait that the trigger word starts, or None for a fake clock's member call, a definition or a zero delay."""
    word, at, end = trigger[1], trigger.start(), trigger.end()
    if name_before(text, at):
        return None
    start = max(0, at - WAIT_LOOK_BACK)
    member = MEMBER.search(text, start, at) is not None
    if word in PLAYWRIGHT_WAITS:
        awaited = kind == "javascript" and AWAITED.search(text, start, at)
        return word if member or awaited else None
    if word == "pump":
        return LIVE_PUMP if member and DURATION_ARGUMENT.match(text, end) else None
    if word == "delayed":
        awaited = AWAITED_FUTURE.search(text, start, at)
        return LIVE_DELAY if awaited and DURATION_ARGUMENT.match(text, end) else None
    if word == "setTimeout":
        if AWAITED.search(text, start, at) and NONZERO_ARGUMENT.match(text, end):
            return "await setTimeout"
        opened = PROMISE_OPEN.search(text, start, at)
        argument = RESOLVE_ARGUMENT.match(text, end)
        if opened and argument and argument[1] == opened[1]:
            return "setTimeout in a Promise"
        return None
    if kind == "python" and (owner := SLEEP_OWNER.search(text, start, at)):
        return f"{owner[1]}.sleep" if NONZERO_ARGUMENT.match(text, end) else None
    argument = DURATION_ARGUMENT if kind == "dart" else NUMBER_ARGUMENT
    return "sleep" if not member and argument.match(text, end) else None


def masked_text(text: str, spans: list[tuple[int, int, bool]]) -> str:
    """The text with each comment and literal inside blanked, so their brackets and words count for nothing."""
    parts: list[str] = []
    last = 0
    for start, close, _ in spans:
        if start >= last:
            parts += [text[last:start], " " * (close - start)]
            last = close
    return "".join([*parts, text[last:]])


def closing(text: str, opened: int, stop: str = "") -> int:
    """The offset of the bracket that closes the one at `opened`; with `stop`, of that character at depth 0 or the first unmatched closer; else the text's end."""
    depth = 0
    for index in range(opened, len(text)):
        character = text[index]
        if character in OPENERS:
            depth += 1
        elif character in CLOSERS:
            depth -= 1
            if depth <= 0 and (depth < 0 or not stop):
                return index
        elif character == stop and not depth:
            return index
    return len(text)


def loop_parts(text: str, head: re.Match[str]) -> tuple[str, int, int, set[str]]:
    """The condition, body start and body end of the loop that starts at the match, and the names the loop steps."""
    if head[2]:
        close = closing(text, head.end() - 1)
        tail = DO_TAIL.match(text, close + 1)
        shut = closing(text, tail.end() - 1) if tail else close
        condition = text[tail.end() : shut] if tail else ""
        return condition, head.end(), close, stepped(text, head.start(), shut)
    shut = closing(text, head.end() - 1)
    header = text[head.end() : shut]
    found = NEXT_WORD.search(text, shut + 1)
    body = found.start() if found else len(text)
    pieces = header.split(";")
    condition = header if head[1] == "while" else ""
    if head[1] == "for" and len(pieces) == 3:
        condition = pieces[1]
    end = (
        closing(text, body)
        if text[body : body + 1] == "{"
        else closing(text, body, ";")
    )
    return (
        condition,
        body + (text[body : body + 1] == "{"),
        end,
        stepped(text, head.start(), end),
    )


def stepped(text: str, start: int, end: int) -> set[str]:
    """The names that the loop between the offsets steps, such as `i++`, `i += 1` or `i--`."""
    return {found[1] or found[2] for found in STEP.finditer(text, start, end)}


def checks(expression: str, skip: set[str]) -> bool:
    """Whether a loop condition or an `if` test reads a value: a part that reads the clock or names a stepped counter or a name set from the clock does not."""
    return any(
        part
        and not CLOCK_READ.search(part)
        and not CONSTANT.fullmatch(part)
        and not skip.intersection(NAMES.findall(part))
        for part in (piece.strip() for piece in LOGICAL.split(expression))
    )


def top_level(
    text: str, pattern: re.Pattern[str], start: int, end: int
) -> Iterator[re.Match[str]]:
    """Each match of the pattern between the offsets that sits outside any inner block."""
    depth, last = 0, start
    for found in pattern.finditer(text, start, end):
        depth += text.count("{", last, found.start()) - text.count(
            "}", last, found.start()
        )
        last = found.start()
        if not depth:
            yield found


def stops_on_check(text: str, start: int, end: int, skip: set[str]) -> bool:
    """Whether the loop body, before the wait at `end`, holds outside any inner block an `if` that reads a value and then breaks or returns; a braced `if` counts only when its block closes before the wait."""
    for found in top_level(text, IF_HEAD, start, end):
        shut = closing(text, found.end() - 1)
        then = NEXT_WORD.search(text, shut + 1)
        if then is None:
            return False
        block = closing(text, then.start()) if then[0] == "{" else -1
        stops = (
            block <= end and any(top_level(text, STOP_WORD, then.end(), block))
            if block >= 0
            else STOP_WORD.match(text, then.start())
        )
        if stops and checks(text[found.end() : shut], skip):
            return True
    return False


def poll_waits(
    text: str, spans: list[tuple[int, int, bool]]
) -> Callable[[int, int], bool]:
    """Whether the wait at an offset, with its argument from the second offset, is a number-literal interval of the nearest loop around it that reads a value each pass."""
    masked = masked_text(text, spans)
    heads = list(LOOP_HEAD.finditer(masked))
    starts = [head.start() for head in heads]
    tails = {
        tail.end()
        for head in heads
        if head[2]
        and (tail := DO_TAIL.match(masked, closing(masked, head.end() - 1) + 1))
    }
    clocked = {
        found[1] for found in ASSIGNMENT.finditer(masked) if CLOCK_READ.search(found[2])
    }

    def poll(at: int, end: int) -> bool:
        if not LITERAL_WAIT.match(text, end):
            return False
        for head in reversed(heads[: bisect_left(starts, at)]):
            if head.end() in tails:
                continue
            condition, start, stop, steps = loop_parts(masked, head)
            if start <= at < stop:
                skip = steps | clocked
                return checks(condition, skip) or stops_on_check(
                    masked, start, at, skip
                )
        return False

    return poll


def file_tail(kind: str, name: str, text: str) -> str:
    """The replacement that the wait message names for a wait other than Playwright's own: the page clock in a Playwright or E2E file, else the fake timers of the file's test runner."""
    if kind != "javascript" or is_e2e_test(name) or PLAYWRIGHT_IMPORT.search(text):
        return WAIT_TAILS[kind]
    runner = "vi" if VITEST.search(text) else "jest" if JEST.search(text) else ""
    return TIMERS_TAIL.format(RUNNER_TIMERS[runner])


def wait_hits(name: str, text: str) -> list[str]:
    """Each line where a UI or E2E test waits a fixed time; Playwright's fixed wait counts in any test, and `pump(Duration)` or an awaited `Future.delayed` only on the live binding, where it waits in real time; a number-literal wait that is the interval of a poll loop passes."""
    kind = language(name)
    if not any(mark in text for mark in WAIT_MARKS[kind]):
        return []
    ui = ui_test(kind, name, text)
    playwright = PLAYWRIGHT_MARKS.get(kind)
    if not ui and (playwright is None or playwright not in text):
        return []
    live = is_e2e_test(name) or any(binding in text for binding in LIVE_BINDINGS)
    raw = [
        (trigger.start(), trigger.end(), label)
        for trigger in WAIT_TRIGGERS[kind].finditer(text)
        if (label := wait_label(kind, text, trigger))
        and (ui or label in PLAYWRIGHT_WAITS)
        and (live or label not in LIVE_WAITS)
    ]
    if not raw:
        return []
    spans = hidden_spans(name, text, len(text) if kind != "python" else raw[-1][0])
    poll = poll_waits(text, spans) if kind != "python" else None
    lines = newline_offsets(text)
    tail = file_tail(kind, name, text)
    return [
        f"{name}:{bisect_left(lines, at) + 1} waits a fixed time ({label}); "
        f"{WAIT_TAILS[kind] if label in PLAYWRIGHT_WAITS else tail}"
        for at, end, label in raw
        if not covered(spans, at, False) and not (poll and poll(at, end))
    ]


def shared_fixtures(texts: dict[str, str], name: str) -> dict[str, "Fixture"]:
    """The fixtures of each conftest.py from the top folder down to the test's own folder; a nearer one wins."""
    from clock_scope import fixtures, shared_fakes

    found: dict[str, Fixture] = {}
    folders = PurePosixPath(name).parents
    for folder in reversed(folders):
        path = (folder / "conftest.py").as_posix().removeprefix("./")
        if path in texts and path != name:
            text = texts[path]
            spans = hidden_spans(path, text, len(text))
            fakes = [
                m.start()
                for m in FAKES["python"].finditer(text)
                if not covered(spans, m.start(), False)
            ]
            found |= fixtures(text, shared_fakes(text, fakes))
    return found


def _has_xpath_strategy(text: str) -> bool:
    if "find_element" not in text and "findElement" not in text:
        return False
    pos = text.find("XPATH")
    while pos >= 0:
        before = pos - 1
        while before >= 0 and text[before].isspace():
            before -= 1
        after = pos + 5
        while after < len(text) and text[after].isspace():
            after += 1
        if before >= 0 and text[before] in "(.=" and text.startswith((",", ")"), after):
            return True
        pos = text.find("XPATH", pos + 5)
    return False


def positional_selector_hits(name: str, text: str) -> list[str]:
    """Each line where a UI or E2E test uses a positional selector or coordinate click."""
    kind = language(name)
    has_click = (
        ("tapAt" in text and "Offset" in text)
        if kind == "dart"
        else ("mouse" in text and "click" in text)
    )
    has_value = any(mark in text for mark in SELECTOR_DIRECT_MARKS) or (
        "[" in text
        and (
            any(mark in text for mark in XPATH_OPEN_MARKS)
            or any(mark in text for mark in XPATH_STRATEGY_MARKS)
            or (
                ("xpath" in text or "XPath" in text or ".$x" in text)
                and any(mark in text for mark in XPATH_ALIAS_MARKS)
            )
            or _has_xpath_strategy(text)
        )
    )
    has_selector = has_value and any(hint in text for hint in SELECTOR_CALL_HINTS)
    if not has_click and not has_selector:
        return []
    from positional_selectors import positional_selector_hits as find_hits

    return find_hits(name, text, kind, has_click, has_selector)


def real_clock_kinds(
    texts: dict[str, str], sources: list[str]
) -> list[tuple[str, list[str]]]:
    """The clock, fixed-wait and positional-selector blocks for owned test or E2E files; each only when it has hits."""
    names = [
        (name, is_test_path(name_path(name)))
        for name in sorted(sources)
        if not name.startswith(UNOWNED) and name_path(name).suffix in CLOCK_SUFFIXES
    ]
    clock: list[str] = []
    waits: list[str] = []
    selectors: list[str] = []
    for name, test in names:
        text = texts[name]
        if test:
            clock.extend(clock_hits(name, text, partial(shared_fixtures, texts, name)))
        if test or is_e2e_test(name):
            waits.extend(wait_hits(name, text))
            selectors.extend(positional_selector_hits(name, text))
    return [
        (header, hits)
        for header, hits in (
            (REAL_CLOCK_HEADER, clock),
            (FIXED_WAIT_HEADER, waits),
            (POSITIONAL_SELECTOR_HEADER, selectors),
        )
        if hits
    ]
