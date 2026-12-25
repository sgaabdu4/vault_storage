"""Which fake clock covers a clock read in a test: one earlier in the same test, in a fixture, setup hook or decorator that runs first, or a setting at the top of the file; an import never counts."""

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.ClassDef)
IMPORTS = (ast.Import, ast.ImportFrom)
FIXTURE = re.compile(r"\bfixture\b")
AUTOUSE = re.compile(r"\bautouse\s*=\s*True\b")
MARKED = re.compile(r"\busefixtures\s*\(([^)]*)\)")
QUOTED = re.compile(r"['\"](\w+)['\"]")
HOOKS = frozenset({"setUp", "setUpClass", "setup_method", "setup_class"})
BLOCK = re.compile(r"\b(describe|it|test|beforeEach|beforeAll)\b(?:\s*\.\s*\w+)*\s*\(")
TESTS = frozenset({"it", "test"})
HOOK_BLOCKS = frozenset({"beforeEach", "beforeAll"})
MODULE_LINE = re.compile(r"^\s*(?:import|export)\b|\brequire\s*\(")

Span = tuple[int, int]
Excused = Callable[[int], bool]


@dataclass(frozen=True)
class Fixture:
    faked: bool
    uses: tuple[str, ...]
    autouse: bool


class Offsets:
    """Character offsets of AST positions, which count UTF-8 bytes within a line."""

    def __init__(self, text: str) -> None:
        self.lines = text.splitlines(keepends=True)
        self.starts = [0]
        for line in self.lines:
            self.starts.append(self.starts[-1] + len(line))

    def at(self, line: int, column: int) -> int:
        text = self.lines[line - 1] if line <= len(self.lines) else ""
        return self.starts[line - 1] + len(
            text.encode()[:column].decode(errors="ignore")
        )

    def span(self, node: ast.stmt) -> Span:
        decorators: list[ast.expr] = getattr(node, "decorator_list", [])
        marks = [(item.lineno, item.col_offset) for item in decorators]
        first = min([(node.lineno, node.col_offset), *marks])
        end = (node.end_lineno or node.lineno, node.end_col_offset or 0)
        return self.at(*first), self.at(*end)


def parse(text: str) -> ast.Module | None:
    try:
        return ast.parse(text)
    except (SyntaxError, ValueError):
        return None


def inside(span: Span, at: int) -> bool:
    return span[0] <= at < span[1]


def fixtures(text: str, fakes: list[int]) -> dict[str, Fixture]:
    """Each top-level fixture of a module, whether it sets a fake clock itself, the fixtures it takes and whether it applies to every test."""
    tree = parse(text)
    if tree is None:
        return {}
    offsets = Offsets(text)
    found = {}
    for node in tree.body:
        if not isinstance(node, FUNCTIONS):
            continue
        marks = " ".join(
            ast.get_source_segment(text, item) or "" for item in node.decorator_list
        )
        if not FIXTURE.search(marks):
            continue
        span = offsets.span(node)
        found[node.name] = Fixture(
            any(inside(span, at) for at in fakes),
            tuple(argument.arg for argument in node.args.args),
            bool(AUTOUSE.search(marks)),
        )
    return found


def faked(
    name: str, known: dict[str, Fixture], seen: frozenset[str] = frozenset()
) -> bool:
    fixture = known.get(name)
    if fixture is None or name in seen:
        return False
    return fixture.faked or any(
        faked(use, known, seen | {name}) for use in fixture.uses
    )


def used_fixtures(text: str, node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    marks = " ".join(
        ast.get_source_segment(text, item) or "" for item in node.decorator_list
    )
    named = [QUOTED.findall(listed) for listed in MARKED.findall(marks)]
    return [argument.arg for argument in node.args.args] + [
        n for names in named for n in names
    ]


def class_faked(node: ast.ClassDef, offsets: Offsets, fakes: list[int]) -> bool:
    """A fake on the class, in its body outside test methods, or in a setup hook."""
    methods = [
        offsets.span(item)
        for item in node.body
        if isinstance(item, FUNCTIONS) and item.name not in HOOKS
    ]
    span = offsets.span(node)
    return any(
        inside(span, at) and not any(inside(method, at) for method in methods)
        for at in fakes
    )


def outside_imports(
    tree: ast.Module, offsets: "Offsets", fakes: list[int]
) -> list[int]:
    blocked = [
        offsets.span(node) for node in ast.walk(tree) if isinstance(node, IMPORTS)
    ]
    return [at for at in fakes if not any(inside(span, at) for span in blocked)]


def shared_fakes(text: str, fakes: list[int]) -> list[int]:
    """The fakes of a conftest.py that its import lines do not hold; a conftest that does not parse shares none."""
    tree = parse(text)
    return [] if tree is None else outside_imports(tree, Offsets(text), fakes)


def python_excuser(text: str, fakes: list[int], shared: dict[str, Fixture]) -> Excused:
    """Whether a fake clock covers a read at an offset; a module that does not parse excuses nothing."""
    tree = parse(text)
    if tree is None:
        return lambda _at: False
    offsets = Offsets(text)
    fakes = outside_imports(tree, offsets, fakes)
    known = {**shared, **fixtures(text, fakes)}
    scopes = [
        (offsets.span(node), node)
        for node in ast.walk(tree)
        if isinstance(node, SCOPES)
    ]
    module = [at for at in fakes if not any(inside(span, at) for span, _ in scopes)]
    automatic = any(
        fixture.autouse and faked(name, known) for name, fixture in known.items()
    )

    def excused(at: int) -> bool:
        chain = [(span, node) for span, node in scopes if inside(span, at)]
        if any(fake < at for fake in module):
            return True
        if not any(isinstance(node, FUNCTIONS) for _, node in chain):
            return False
        for span, node in chain:
            if isinstance(node, ast.ClassDef):
                if class_faked(node, offsets, fakes):
                    return True
            elif any(span[0] <= fake < at for fake in fakes) or any(
                faked(name, known) for name in used_fixtures(text, node)
            ):
                return True
        return automatic

    return excused


def closing(masked: str, start: int) -> int | None:
    depth = 0
    for index in range(start, len(masked)):
        if masked[index] == "(":
            depth += 1
        elif masked[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return None


def javascript_excuser(
    text: str, hidden: list[tuple[int, int, bool]], fakes: list[int]
) -> Excused:
    """Whether a fake clock covers a read: earlier in the same test, in a before hook of a describe that holds the read, or in a describe body or the top of the file; unbalanced brackets excuse nothing."""
    masked = list(text)
    for start, close, _ in hidden:
        masked[start:close] = " " * (close - start)
    flat = "".join(masked)
    blocks: list[tuple[str, int, int]] = []
    for call in BLOCK.finditer(flat):
        end = closing(flat, call.end() - 1)
        if end is None:
            return lambda _at: False
        blocks.append((call[1], call.start(), end))
    starts = [
        0,
        *(index + 1 for index, character in enumerate(text) if character == "\n"),
    ]

    def line_of(at: int) -> str:
        begin = max(start for start in starts if start <= at)
        end = text.find("\n", begin)
        return text[begin : end if end >= 0 else len(text)]

    fakes = [at for at in fakes if not MODULE_LINE.search(line_of(at))]

    def around(at: int) -> list[tuple[str, int, int]]:
        return sorted((b for b in blocks if b[1] < at < b[2]), key=lambda b: b[1])

    def scope_of(chain: list[tuple[str, int, int]]) -> Span:
        described = [b for b in chain if b[0] == "describe"]
        return (described[-1][1], described[-1][2]) if described else (0, len(text))

    def covers(fake: int, at: int) -> bool:
        chain = around(fake)
        tests = [b for b in chain if b[0] in TESTS]
        if tests:
            return tests[-1][1] < at < tests[-1][2] and fake < at
        hooks = [b for b in chain if b[0] in HOOK_BLOCKS]
        scope = scope_of([b for b in chain if not hooks or b[1] < hooks[-1][1]])
        if not inside(scope, at):
            return False
        return (
            bool(hooks)
            or fake < at
            or any(b[0] not in {"describe"} for b in around(at))
        )

    return lambda at: any(covers(fake, at) for fake in fakes)
