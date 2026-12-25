"""One measure and one picture of the open page that show the same state of it, for one capture record."""

import json
import sys
from pathlib import Path
from typing import cast

from ui_held_view import BONES, VIEW_SCRIPT

TAKES = 3
LOADING_SHARE = 0.5
CLOCK_TIMES = r"/\b\d{1,2}(:\d{2}){1,2}\b/g"
SIGNATURE = VIEW_SCRIPT.replace(
    "RESULT",
    "[[[...new Set(seen.filter(shown).map((el) => `${el.localName}|${el.getAttribute('role') || ''}`))].sort(),"
    f" [...new Set(marks)].sort(), [...new Set({BONES})].sort()],"
    f" document.body ? document.body.innerText.replace({CLOCK_TIMES}, '') : '']",
)
DROP_RINGS = (
    "document.querySelectorAll('[data-he-ring]').forEach((ring) => ring.remove())"
)


def loading_apart(first: list[object], second: list[object]) -> bool:
    """Whether one of the two reads shows the loading view of the page and the other does not: a loading mark or skeleton bone that the other lacks, with less than `LOADING_SHARE` of its text. A spinner or typing dots beside the content leave its text, so they are no loading view."""
    for one, other in ((first, second), (second, first)):
        (_, spun, bones), text = cast(tuple[list[list[str]], str], one)
        (_, kept_marks, kept_bones), kept_text = cast(
            tuple[list[list[str]], str], other
        )
        marks, rest = {*spun, *bones}, {*kept_marks, *kept_bones}
        words, others = text.split(), kept_text.split()
        if marks - rest and len("".join(words)) < LOADING_SHARE * len("".join(others)):
            return True
    return False


def mark_changed(record: Path, page: dict[str, object], width: int) -> None:
    """Name in the record, and on the screen, a page that still changed between the measure and the picture of the last take."""
    if not page.get("changed"):
        return
    payload = json.loads(record.read_text())
    payload["page_changed"] = True
    record.write_text(json.dumps(payload, indent=2) + "\n")
    print(
        f"browser: the page at width {width} still changed between the measure and the "
        f"picture after {TAKES} takes, so its findings may not match its picture; "
        "its record marks it page_changed",
        file=sys.stderr,
    )


def take(
    tool: str,
    folder: Path,
    session: str,
    rings: list[str],
    image: Path,
    width: int,
    scale: dict[str, list[float]],
) -> tuple[
    list[dict[str, object]],
    dict[str, object],
    dict[str, object],
    tuple[str, int, float, str | None],
]:
    """Measure the open page, hide personal data, draw rings and take the picture; return the findings, the measured values, the ring result and the page's address, height and load time. A page read before the measure and after the picture that differs is taken again, `TAKES` times in all; a page that still differs keeps its last take, and the ring result marks it `changed`. Only a loading view seen on one side alone in every take (`loading_apart`) is a capture fault. Layout shifts come from the first measure, since a take moves fixed boxes and words itself. The two reads around the hiding of personal data run in the script step that hides it, so the hidden text is no change."""
    from browser import (
        AFTER_CAPTURE,
        PAGE_SCRIPT,
        measure_page,
        require,
        require_readable_document,
        run_tool,
        unread_frames,
    )

    def evaluated(script: str) -> object:
        reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
        return json.loads(reply)

    def read(prefix: str = "") -> list[object]:
        return cast(list[object], evaluated(prefix + SIGNATURE))

    hiding = (
        f"(async () => {{ const before = {SIGNATURE};\nconst page = await {PAGE_SCRIPT.replace('RINGS', json.dumps(rings))};\n"
        f"return JSON.stringify([before, page, {SIGNATURE}]); }})()"
    )
    count, loading = 0, True
    shifts: list[dict[str, object]] = []
    while True:
        count += 1
        start = read() if count == 1 else read(f"{DROP_RINGS};\n")
        findings, measured, _ = measure_page(tool, folder, session, scale)
        if count == 1:
            shifts = [item for item in findings if item["rule"] == "layout-shift"]
        findings = [item for item in findings if item["rule"] != "layout-shift"]
        findings += shifts
        measured_at, reply, hidden_at = json.loads(cast(str, evaluated(hiding)))
        page = json.loads(reply)
        if missing := page["missing"]:
            raise ValueError(
                f"--ring {', '.join(missing)} matched no visible element at width {width}"
            )
        unread_frames(tool, folder, session, width)
        require_readable_document(tool, folder, session, masked=True)
        require(run_tool(tool, folder, session, "screenshot", "--full", str(image)))
        unread_frames(tool, folder, session, width)
        require_readable_document(tool, folder, session, masked=True)
        after = cast(
            tuple[str, int, float, str | None],
            json.loads(cast(str, evaluated(AFTER_CAPTURE))),
        )
        shown = read()
        if start == measured_at and hidden_at == shown:
            return findings, measured, page, after
        loading = loading and any(
            loading_apart(cast(list[object], first), cast(list[object], second))
            for first in (start, measured_at)
            for second in (hidden_at, shown)
        )
        if count < TAKES:
            continue
        if loading:
            raise ValueError(
                f"the measure and the picture showed the page's loading view on one side only "
                f"in {TAKES} takes at width {width}, so no record was kept; pause the loading "
                "in the test set-up, or capture after it ends"
            )
        return findings, measured, {**page, "changed": True}, after
