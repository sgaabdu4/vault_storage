"""The Rust `cfg_attr` switch-offs of a changed file; only the line scan of a Rust file loads this module, so no other check compiles its pattern (#1080)."""

import re
from pathlib import Path

from source_scan import code_without_comments, without_literals

RUST_CFG_ATTR = re.compile(
    r"#\s*!?\s*\[\s*cfg_attr\s*\([^\]]*?\b(?:(?:allow|expect)\s*\(|ignore\b)"
    r"|#\s*!?\s*\[\s*cfg(?:_attr)?\s*\([^\]]*?\bnot\s*\(\s*clippy\s*\)"
)


def rust_cfg_attr_hits(
    root: Path, name: str, lines: list[tuple[int, str]], verb: str
) -> list[str]:
    """A `cfg_attr` that allows or ignores, or a `cfg` or `cfg_attr` that holds `not(clippy)`, read as Rust reads it: across lines, outside comments and strings."""
    try:
        raw = (root / name).read_text(errors="replace")
    except OSError:
        return []
    if "cfg" not in raw:
        return []
    masked = without_literals(name, code_without_comments(raw, ".rs"))
    wanted = {number for number, _ in lines}
    found = []
    for hit in RUST_CFG_ATTR.finditer(masked):
        first = masked.count("\n", 0, hit.start()) + 1
        last = first + hit[0].count("\n")
        if wanted.intersection(range(first, last + 1)):
            found.append(f"{name}:{first} {verb} {' '.join(hit[0].split())!r}")
    return found
