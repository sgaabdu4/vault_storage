"""`hard-eng.py mistakes`: group Stop hook failure records and plan Retro lines by kind and print kinds seen 2+ times with no check."""

import json
import re
import sys
from collections import Counter
from pathlib import Path

from plans import plan_files
from requirement_registry import REQUIREMENT_ID, registry_entries
from run_recap import BLOCK, EDITS, LABELS

USAGE = (
    "usage: hard-eng.py mistakes\n\n"
    "Group Stop hook failure records (.hard-eng/failures.json) and plan Retro lines by kind,\n"
    "and print kinds seen 2 or more times with no check."
)
NUMBERED_ITEM = re.compile(r"(?:^|\s)\(\d+\)\s+")
LEADING_TAG = re.compile(r"^(?:fail(?:ed)?|error|hard eng)\b[:\s-]*", re.IGNORECASE)
FILE_LOC = re.compile(r"^[\w./-]+\.[A-Za-z0-9]+(?::#?)+:\s*")
SUMMARY_LINE = re.compile(
    r"^(?:failed gates:|first lines of the other failing gates[;:]|"
    r"hard eng:\s*verification failed|fail\s+\S+\s*\(|"
    r"found\s+(?:\d+|#)\s+errors?\.?$|info\s+(?:\d+|#)\s+diagnostics?\b|"
    r"(?:-->|->)\s*[\w./-]+\.[A-Za-z0-9]+:)",
    re.IGNORECASE,
)
TEST_REF = re.compile(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|dart|rs|swift|go)::[A-Za-z_]\w*")
NOISE = re.compile(r"`[^`]*`|\b[0-9a-f]{7,}\b|\b\d+\b")
SKIP_RETRO = ("none", "n/a", "pending", "[todo:")
FORMATTER_PATH_LINES = ("would reformat:", "--- ", "+++ ")
RECAP_LINE = re.compile(
    "|".join(re.escape(start) for start in (BLOCK, *LABELS, EDITS)),
    re.IGNORECASE,
)


def _diagnostic_lines(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    gates = [
        f"gate {name.strip().removesuffix(' @ .')}"
        for line in lines
        if line.lower().startswith("failed gates:")
        for name in line.partition(":")[2].split(",")
        if name.strip()
    ]
    return [
        line
        for line in lines
        if not SUMMARY_LINE.match(line)
        and not RECAP_LINE.match(line)
        and not line.lower().startswith(FORMATTER_PATH_LINES)
    ] + gates


def _normalize_kind(text: str) -> str:
    cleaned = FILE_LOC.sub("", text.strip())
    cleaned = LEADING_TAG.sub("", cleaned)
    compact = " ".join(NOISE.sub("", cleaned.lower()).split()).strip(" .,:;-—–")
    return compact[:80]


def _has_check(text: str, checked_ids: set[str]) -> bool:
    if TEST_REF.search(text):
        return True
    return any(req in checked_ids for req in REQUIREMENT_ID.findall(text))


def _stop_failure_sightings(
    root: Path, checked_ids: set[str]
) -> list[tuple[str, int, bool]]:
    path = root / ".hard-eng/failures.json"
    try:
        loaded: object = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    if not isinstance(loaded, dict):
        return []
    found: list[tuple[str, int, bool]] = []
    for value in loaded.values():
        if (
            isinstance(value, list)
            and len(value) >= 3
            and isinstance(value[0], int)
            and isinstance(value[2], str)
            and value[0] > 0
        ):
            record_kinds: dict[str, bool] = {}
            for line in _diagnostic_lines(value[2]):
                kind = _normalize_kind(line)
                if kind:
                    record_kinds[kind] = record_kinds.get(kind, False) or _has_check(
                        line, checked_ids
                    )
            for kind, checked in record_kinds.items():
                found.append((kind, value[0], checked))
    return found


def _retro_items(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped or stripped.lower().startswith(SKIP_RETRO):
        return []
    parts = [part.strip() for part in NUMBERED_ITEM.split(stripped) if part.strip()]
    return parts if len(parts) > 1 else [stripped]


def _retro_sightings(root: Path, checked_ids: set[str]) -> list[tuple[str, int, bool]]:
    found: list[tuple[str, int, bool]] = []
    for plan in plan_files(root):
        for line in plan.read_text(errors="replace").splitlines():
            if not line.startswith("Retro:"):
                continue
            for item in _retro_items(line[6:]):
                cause, arrow, prevention = item.partition("→")
                if not arrow:
                    cause, _, prevention = item.partition("->")
                kind = _normalize_kind(cause)
                if kind:
                    checked = _has_check(prevention or item, checked_ids)
                    found.append((kind, 1, checked))
    return found


def repeated_mistakes(root: Path) -> list[tuple[int, str]]:
    """Kinds seen 2 or more times across Stop failures and plan Retro lines with no check."""
    entries, _ = registry_entries(root)
    checked_ids = {req for req, (proof, _) in entries.items() if proof == "check"}
    counts: Counter[str] = Counter()
    covered: set[str] = set()
    for kind, times, has_check in (
        *_stop_failure_sightings(root, checked_ids),
        *_retro_sightings(root, checked_ids),
    ):
        counts[kind] += times
        if has_check:
            covered.add(kind)
    return sorted(
        (
            (count, kind)
            for kind, count in counts.items()
            if count >= 2 and kind not in covered
        ),
        key=lambda row: (-row[0], row[1]),
    )


def mistakes_command(root: Path, argv: list[str]) -> int:
    if argv in (["-h"], ["--help"]):
        print(USAGE)
        return 0
    if argv:
        print(f"Hard Eng: mistakes takes no arguments.\n{USAGE}", file=sys.stderr)
        return 1
    found = repeated_mistakes(root)
    if not found:
        print("No repeated mistake kinds without a check.")
        return 0
    for count, kind in found:
        print(f"{count}  {kind}")
    return 0
