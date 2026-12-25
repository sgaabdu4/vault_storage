"""The join of the CI shards names each test file whose stored time is wrong, with the number to store."""

import json
import os
from pathlib import Path
from statistics import median

from reports import junit_root
from shards import SHARD_TIMES_FILE, scaled_weights

EXTRA_SHARE = 0.15
EXTRA_SECONDS = 30
ENOUGH = 3
RUNNER_SPREAD = 1.6


def measured_seconds(run: Path, names: set[str], report: str) -> dict[str, float]:
    """Worker seconds of each test file in one run: a JUnit file, or a folder of them."""
    seconds: dict[str, float] = {}
    for path in [run] if run.is_file() else sorted(run.rglob(Path(report).name)):
        for case in junit_root(path).iter("testcase"):
            parts = case.get("classname", "").split(".")
            while parts and "/".join(parts) + ".py" not in names:
                parts.pop()
            if parts:
                name = "/".join(parts) + ".py"
                seconds[name] = seconds.get(name, 0.0) + float(case.get("time", 0))
    return seconds


def name_slow_files(
    stored: dict[str, int], lists: list[list[str]], report: Path
) -> None:
    """Print the files whose extra time is above 15% of the mean shard. A file is compared at the pace of the other files of its shard, so a slow runner alone names no file. With fewer than three others, the pace comes from all shards, and only a file slower than the known spread of runner speed is named."""
    everything = {name for names in lists for name in names}
    measured = measured_seconds(report, everything, report.name)
    paces = {
        name: 1000 * seconds / stored[name]
        for name, seconds in measured.items()
        if name in stored and seconds
    }
    weights = scaled_weights(stored, dict.fromkeys(measured, 1))
    limit = max(EXTRA_SECONDS, EXTRA_SHARE * sum(measured.values()) / len(lists or [1]))
    slow: dict[str, int] = {}
    for names in lists:
        for name in names:
            if measured.get(name, 0) <= limit:
                continue
            others = [paces[n] for n in names if n in paces and n != name]
            alone = len(others) < ENOUGH
            if alone:
                others = [pace for n, pace in paces.items() if n != name]
            pace = median(others or [1.0])
            expected = weights[name] * pace / 1000
            if alone and measured[name] <= expected * RUNNER_SPREAD:
                continue
            if measured[name] - expected > limit:
                slow[name] = round(1000 * measured[name] / pace)
    if not slow:
        return
    text = (
        f"{len(slow)} test file(s) took much longer than the split expects, so one "
        f"test job gets too much work. Store these numbers in {SHARD_TIMES_FILE}:\n"
    ) + "\n".join(
        f"  {json.dumps(name)}: {number} ({was(stored.get(name))})"
        for name, number in sorted(slow.items())
    )
    if os.environ.get("GITHUB_ACTIONS") == "true":
        line = text.replace("%", "%25").replace("\n", "%0A")
        text = f"::warning title=Stored test times::{line}"
    print(text, flush=True)


def was(stored: int | None) -> str:
    return f"was {stored / 1000:.0f} s" if stored else "no stored time"
