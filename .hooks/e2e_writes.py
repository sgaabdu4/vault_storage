"""A Playwright journey that writes through the backend after its first UI step proves the backend, not the screen (e2e skill); setup hooks and fixtures may write."""

import re
from pathlib import PurePosixPath

from project_files import name_path

E2E_WRITE_HEADER = "E2E journeys: drive each step under proof in the UI; only Playwright tests are read:"
TEST_CALL = re.compile(r"\btest(?:\s*\.\s*only)?\s*\(")
UI_STEP = re.compile(r"\bpage\s*\.")
WRITE = re.compile(r"\brequest\s*\.\s*(?:post|put|patch|delete)\s*\(")
FOUND = "writes through the backend inside the journey: drive this step in the UI, or move it to a setup fixture."


def e2e_write_hits(texts: dict[str, str], names: list[str]) -> list[str]:
    from source_scan import JAVASCRIPT

    return [
        hit
        for name in sorted(names)
        if name_path(name).suffix in JAVASCRIPT
        and "@playwright/test" in (text := texts.get(name, ""))
        and WRITE.search(text)
        for hit in _hits(name, text)
    ]


def _hits(name: str, text: str) -> list[str]:
    from clock_scope import closing
    from coverage_sources import PLAYWRIGHT_IMPORT
    from source_scan import scanned_spans

    spans = [
        (start, close)
        for _, start, close, _ in scanned_spans(text, PurePosixPath(name).suffix)
    ]
    if not any(
        not any(start <= found.start() < close for start, close in spans)
        for found in PLAYWRIGHT_IMPORT.finditer(text)
    ):
        return []
    masked = list(text)
    for start, close in spans:
        masked[start:close] = " " * (close - start)
    flat = "".join(masked)
    hits: list[str] = []
    for call in TEST_CALL.finditer(flat):
        end = closing(flat, call.end() - 1)
        if end is None:
            return hits
        if step := UI_STEP.search(flat, call.end(), end):
            hits += [
                f"{name}:{text.count(chr(10), 0, write.start()) + 1} {FOUND}"
                for write in WRITE.finditer(flat, step.end(), end)
            ]
    return hits
