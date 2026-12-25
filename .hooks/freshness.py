"""Fail when a direct dependency trails its newest stable release that is two days old."""

import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast

from gate_config import Gate, JsonObject
from project_files import KEPT, SOURCE_FILE, keep, keeping, parallel_map
from tool_setup import RELEASE_AGE_SECONDS, release_cutoff

VERSION_LINE = re.compile(r"\S+(?: v\S+|(?=\n[├└]──))")
DIGIT_RUN = re.compile(r"\d+")
RELEASE_VERSION = re.compile(r"(\d+(?:\.\d+)*)(?:\.post(\d+))?")
PRE_RELEASE = re.compile(r"(\d+(?:\.\d+)*)[-.]?[A-Za-z]")
PUB_PIN = re.compile(
    r"\b([a-z][a-z0-9_]*) (\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.]*[0-9A-Za-z])?)"
)

WAIT = timedelta(seconds=RELEASE_AGE_SECONDS)
MAX_HOLD_DAYS = 14
HOLD_KEYS = {"package", "version", "reason", "until"}
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
Fetch = Callable[[str], object]
Stale = tuple[str, str, str]
type Waiting = Callable[[datetime], Callable[[str], bool]]


_FETCH_LOCK = threading.Lock()
_IN_FLIGHT: dict[str, threading.Event] = {}
CLI_TOKEN: list[str] = []


def judged_base() -> tuple[Path, str] | None:
    """The check root and the merge base of HEAD with the check's base; None when the check names no base."""
    root, base = keep("references", ("freshness base",), lambda: (Path(), ""))
    if not base:
        return None
    found = keep(
        "references", ("freshness merge base", base), lambda: merge_base(root, base)
    )
    return (root, found) if found else None


def judged_moment() -> datetime | None:
    named = judged_base()
    if named is None:
        return None
    return keep(
        "references", ("freshness moment", named[1]), lambda: base_moment(*named)
    )


def merge_base(root: Path, base: str) -> str | None:
    found = subprocess.run(
        ["git", "merge-base", "--end-of-options", "HEAD", base],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return None if found.returncode else found.stdout.strip()


def base_moment(root: Path, commit: str) -> datetime | None:
    stamp = subprocess.run(
        ["git", "log", "-1", "--format=%ct", "--end-of-options", commit],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if stamp.returncode or not stamp.stdout.strip().isdigit():
        return None
    return datetime.fromtimestamp(int(stamp.stdout), UTC)


def cutoff_moment(now: datetime | None = None) -> datetime:
    """The release cutoff that tool installs use, floored to the UTC day, so one commit gets one answer per day."""
    return datetime.strptime(release_cutoff(now), "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=UTC
    )


def _cached_or_claim(key: tuple[str, str], url: str) -> tuple[bool, object]:
    while True:
        with _FETCH_LOCK:
            store = KEPT.get("freshness")
            if store is not None and key in store:
                return True, store[key]
            if store is not None and (pending := _IN_FLIGHT.get(url)) is not None:
                wait_for = pending
            else:
                if store is not None:
                    _IN_FLIGHT[url] = threading.Event()
                return False, None
        wait_for.wait()


def github_token() -> str | None:
    return (
        os.environ.get("GH_TOKEN")
        or os.environ.get("GITHUB_TOKEN")
        or next(iter(CLI_TOKEN), None)
    )


def load_cli_token() -> None:
    """Read `gh auth token` once when the environment holds no token; only the source pin gate calls it, never a hook."""
    if github_token():
        return
    try:
        found = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return
    if found.returncode == 0 and found.stdout.strip():
        CLI_TOKEN.append(found.stdout.strip())


def token_hint(url: str, error: Exception) -> Exception:
    """A GitHub API refusal on a run with no token names the variable that lifts the limit."""
    import urllib.error

    if (
        isinstance(error, urllib.error.HTTPError)
        and error.code == 403
        and url.startswith("https://api.github.com/")
        and not github_token()
    ):
        from gitlab_ci import TOKEN_HINT

        return OSError(f"{error}; {TOKEN_HINT}")
    return error


def fetch_json(url: str) -> object:
    import urllib.request

    import https_open

    key = ("freshness_fetch", url)
    hit, entry = _cached_or_claim(key, url)
    if hit:
        ok, cached = cast(tuple[bool, object], entry)
        if ok:
            return cached
        raise cast(Exception, cached)
    try:
        headers = {"User-Agent": "hard-eng-freshness"}
        if url.startswith("https://api.github.com/") and (token := github_token()):
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(url, headers=headers)
        with https_open.open_https(request, timeout=60) as response:
            payload = json.load(response)
        with _FETCH_LOCK:
            if (store := KEPT.get("freshness")) is not None:
                store[key] = (True, payload)
        return payload
    except Exception as error:
        refusal = token_hint(url, error)
        with _FETCH_LOCK:
            if (store := KEPT.get("freshness")) is not None:
                store[key] = (False, refusal)
        if refusal is not error:
            raise refusal from error
        raise
    finally:
        with _FETCH_LOCK:
            if event := _IN_FLIGHT.pop(url, None):
                event.set()


def version_key(version: str, *, strict: bool) -> tuple[tuple[int, ...], int] | None:
    """Release numbers, then post number; strict allows no suffix except `.postN`; a pre-release ranks below its release."""
    release = version.partition("+")[0]
    match = RELEASE_VERSION.fullmatch(release)
    if strict and match is None:
        return None
    lead = match or PRE_RELEASE.match(release)
    numbers = [int(part) for part in DIGIT_RUN.findall(lead[1] if lead else release)]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    if match is None and lead is not None:
        return tuple(numbers), -2
    return tuple(numbers), int(match[2]) if match and match[2] else -1


def released_before(stamp: object, cutoff: datetime) -> bool:
    return isinstance(stamp, str) and datetime.fromisoformat(stamp) <= cutoff


def newest(candidates: list[str]) -> str | None:
    keyed = [(version_key(item, strict=True), item) for item in candidates]
    return max(((k, v) for k, v in keyed if k is not None), default=(None, None))[1]


def pub_versions(name: str, fetch: Fetch) -> list[JsonObject]:
    package = fetch(f"https://pub.dev/api/packages/{urllib.parse.quote(name)}")
    if not isinstance(package, dict) or not isinstance(package.get("versions"), list):
        raise TypeError(f"pub.dev returned an unreadable record for {name}")
    return [item for item in package["versions"] if not item.get("retracted")]


def pub_eligible(name: str, fetch: Fetch, cutoff: datetime, ceiling: str) -> str | None:
    return newest(
        [
            str(item["version"])
            for item in pub_versions(name, fetch)
            if released_before(item["published"], cutoff)
            and not newer(str(item["version"]), ceiling)
        ]
    )


def npm_record(name: str, fetch: Fetch) -> tuple[list[str], JsonObject]:
    """The version names and the whole registry record of one npm package."""
    package = fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
    versions = package.get("versions") if isinstance(package, dict) else None
    if not isinstance(package, dict) or not isinstance(versions, dict):
        raise TypeError(f"npm returned an unreadable record for {name}")
    return list(versions), package


def npm_versions(name: str, fetch: Fetch) -> list[str]:
    return npm_record(name, fetch)[0]


def github_releases(repository: str, fetch: Fetch) -> list[JsonObject]:
    releases = fetch(f"https://api.github.com/repos/{repository}/releases?per_page=30")
    if not isinstance(releases, list):
        raise TypeError(f"GitHub returned an unreadable record for {repository}")
    return [item for item in releases if isinstance(item, dict)]


def pypi_releases(name: str, fetch: Fetch) -> dict[str, list[JsonObject]]:
    package = fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
    if not isinstance(package, dict) or not isinstance(package.get("releases"), dict):
        raise TypeError(f"PyPI returned an unreadable record for {name}")
    return package["releases"]


def pypi_eligible(
    name: str, fetch: Fetch, cutoff: datetime, ceiling: str | None
) -> str | None:
    """The ceiling is uv's latest: it obeys the project's Python range, a newer release may not."""
    return newest(
        [
            version
            for version, files in pypi_releases(name, fetch).items()
            if files
            and not all(item.get("yanked") for item in files)
            and (ceiling is None or not newer(version, ceiling))
            and released_before(
                min(str(item["upload_time_iso_8601"]) for item in files), cutoff
            )
        ]
    )


def newer(target: str | None, current: str) -> bool:
    if target is None:
        return False
    want, have = version_key(target, strict=True), version_key(current, strict=False)
    return want is not None and have is not None and want > have


def behind(
    rows: list[tuple[str, str]],
    eligible: Callable[[str], str | None],
) -> list[Stale]:
    unique = list(dict.fromkeys(name for name, _ in rows))
    targets = dict(zip(unique, parallel_map(eligible, unique), strict=True))
    return [
        (name, current, target)
        for name, current in rows
        if (target := targets[name]) and newer(target, current)
    ]


def bun_rows(text: str) -> list[Stale]:
    if not text.lstrip().startswith("bun outdated"):
        raise ValueError("bun outdated printed no report")
    columns: list[str] = []
    rows = []
    border = frozenset("|-")
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not line.startswith("|") or set(line) <= border:
            continue
        if cells[0] == "Package":
            columns = cells
        elif columns and len(cells) == len(columns):
            row = dict(zip(columns, cells, strict=True))
            latest = row["Latest"].removesuffix("*").strip()
            if not row["Package"].endswith("(peer)") and newer(latest, row["Current"]):
                rows.append((row["Package"].partition(" ")[0], row["Current"], latest))
    return rows


def dart_rows(text: str) -> dict[str, tuple[str, str]]:
    """Name → current and the newest version pub can resolve beside the others."""
    report = json.loads(text[text.index("{") :])
    return {
        item["package"]: (item["current"]["version"], item["resolvable"]["version"])
        for item in report["packages"]
        if item["kind"] in {"direct", "dev"}
        and item.get("current")
        and item.get("resolvable")
        and item["resolvable"]["version"] != item["current"]["version"]
    }


UV_ROW = re.compile(
    r"[├└]── (?P<name>\S+) v(?P<current>\S+)(?: \([^)]*\))*? \(latest: v(?P<latest>[^)]+)\)$"
)


def uv_rows(text: str) -> list[tuple[str, str, str]]:
    if not VERSION_LINE.match(text):
        raise ValueError("uv tree printed no dependency tree")
    return list(
        dict.fromkeys(
            (match["name"].partition("[")[0], match["current"], match["latest"])
            for line in text.splitlines()
            if (match := UV_ROW.match(line))
        )
    )


def poetry_rows(text: str) -> list[Stale]:
    report = json.loads(text)
    if not isinstance(report, list):
        raise TypeError("poetry show printed no package list")
    return [
        (item["name"], item["version"], item["latest_version"])
        for item in report
        if item["latest_version"] != item["version"]
    ]


PUB_UPGRADE = ("pub", "upgrade", "--major-versions", "--unlock-transitive")
IOS_COMMAND = "flutter build ios --config-only"
MAC_STEP = f" Then, on a Mac, run `{IOS_COMMAND}` to refresh the iOS lock files."
IOS_UNREFRESHED = f"the iOS lock files are not refreshed; on a Mac, run `{IOS_COMMAND}`"
BUMP_HINT = " To apply these steps here, run `uv run --no-project --with pyyaml python .hooks/dependency_bump.py bump <steps file>`."
HOLD_HINT = (
    " Or, while a release cannot be taken yet, add a hold to this freshness check's "
    "`holds` in hard-eng.gates.json: package, version (the target above, or its "
    "series such as 5.*), reason, "
    f"and until (at most {MAX_HOLD_DAYS} days ahead)."
)
UPGRADES = {
    "bun": "bun update {recursive}--latest --minimum-release-age={age} --ignore-scripts {names}",
    "dart": f"dart {' '.join(PUB_UPGRADE)} {{names}}",
    "flutter": f"flutter {' '.join(PUB_UPGRADE)} {{names}}",
    "deno": "deno update {recursive}--latest --min-dep-age=P2D {names}",
}


def stale_dependencies(
    tool: str,
    text: str,
    fetch: Fetch,
    now: datetime,
    directory: Path | None = None,
) -> list[Stale]:
    cutoff = cutoff_moment(now)
    if tool == "bun":
        return bun_rows(text)
    if tool == "deno":
        from deno_setup import deno_stale

        return deno_stale(text, fetch, cutoff, directory)
    if tool == "poetry":
        return poetry_rows(text)
    if tool == "git":
        from source_pins import source_stale

        return source_stale(text, fetch, cutoff, directory or Path())
    if tool in {"dart", "flutter"}:
        rows = dart_rows(text)
        return behind(
            [(name, current) for name, (current, _) in rows.items()],
            lambda name: pub_eligible(name, fetch, cutoff, rows[name][1]),
        )
    rows = uv_rows(text)
    installable = {name: latest for name, _, latest in rows}
    return behind(
        [(name, current) for name, current, _ in rows],
        lambda name: pypi_eligible(name, fetch, cutoff, installable[name]),
    )


LIVE_CLOCK_TOOLS = {"bun", "poetry"}


def not_waiting(
    stale: list[Stale], waiting: Waiting | None, moment: datetime, young: str
) -> list[Stale]:
    """The stale packages whose upgrade waits on no dependency release that is too young at `moment`; prints each one that does."""
    if waiting is None or not stale:
        return stale
    ready = waiting(moment)
    early = [item for item in stale if ready(item[0])]
    for name, _, target in early:
        print(f"{name} {target} needs a dependency {young}")
    return [item for item in stale if item not in early]


def age_words(tool: str, now: datetime, dated: bool = False) -> tuple[str, str]:
    """How a message names the age that the verdict used: the live two days for Bun and Poetry, the day-floored cutoff for the rest."""
    if tool in LIVE_CLOCK_TOOLS:
        return "that is not 2 days old yet", "at least 2 days old"
    day = f"the UTC day of the merge base, {now:%Y-%m-%d}" if dated else "the UTC day"
    cutoff = (
        f"{cutoff_moment(now):%Y-%m-%d %H:%M} UTC "
        f"(the two-day cutoff counted from the start of {day})"
    )
    return f"released after {cutoff}", f"dated at or before {cutoff}"


def bun_waiting(directory: Path, recursive: bool) -> Callable[[str], bool]:
    """A release Bun cannot install yet, because a dependency it pins is younger than the wait."""

    def waiting(name: str) -> bool:
        age = f"--minimum-release-age={int(WAIT.total_seconds())}"
        done = subprocess.run(
            ["bun", "update", *(["-r"] if recursive else []), "--latest", name]
            + ["--dry-run", age, "--ignore-scripts"],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        blocked = "blocked by minimum-release-age"
        return done.returncode != 0 and blocked in done.stdout + done.stderr

    return waiting


def pub_waiting(
    tool: str, directory: Path, fetch: Fetch, now: datetime
) -> Callable[[str], bool]:
    """A release pub cannot resolve yet, because each pin that blocks it has only younger fixes."""
    cutoff = cutoff_moment(now)

    def fixed_only_later(name: str, pinned: str) -> bool:
        fixes = [
            item
            for item in pub_versions(name, fetch)
            if newer(str(item["version"]), pinned)
        ]
        return bool(fixes) and not any(
            released_before(item["published"], cutoff) for item in fixes
        )

    def waiting(name: str) -> bool:
        done = subprocess.run(
            [tool, *PUB_UPGRADE, name, "--dry-run"],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
        message = done.stdout + done.stderr
        if done.returncode == 0 or "version solving failed" not in message:
            return False
        pins = {
            found[1]: found[2]
            for found in PUB_PIN.finditer(message)
            if found[1] != name
        }
        return bool(pins) and all(fixed_only_later(*pin) for pin in pins.items())

    return waiting


def freshness_waiting(gate: Gate, directory: Path) -> Waiting | None:
    tool = Path(gate["command"][0]).name
    if tool == "bun":
        recursive = "-r" in gate["command"]
        return lambda _moment: bun_waiting(directory, recursive)
    if tool in {"dart", "flutter"}:
        return lambda moment: pub_waiting(tool, directory, fetch_json, moment)
    return None


def hold_for(stale: Stale, holds: list[JsonObject], today: date) -> JsonObject | None:
    name, _, target = stale
    return next(
        (
            hold
            for hold in holds
            if hold["package"] == name
            and holds_release(str(hold["version"]), target)
            and today <= date.fromisoformat(str(hold["until"]))
        ),
        None,
    )


def is_series(version: str) -> bool:
    prefix = version.removesuffix(".*")
    return prefix != version and "*" not in prefix and bool(prefix.strip())


def holds_release(version: str, target: str) -> bool:
    """A hold names one release, or a series such as `5.*` that holds each release starting `5.`."""
    return version == target or (is_series(version) and target.startswith(version[:-1]))


def held(stale: Stale, holds: list[JsonObject], today: date) -> bool:
    return hold_for(stale, holds, today) is not None


def validate_holds(holds: object, today: date | None = None) -> None:
    today = today or datetime.now(UTC).date()
    if not isinstance(holds, list):
        raise TypeError("holds must be a list")
    for hold in holds:
        if not isinstance(hold, dict) or set(hold) != HOLD_KEYS:
            raise ValueError("Each hold needs package, version, reason and until")
        if not all(isinstance(value, str) and value.strip() for value in hold.values()):
            raise ValueError(
                "Each hold needs a nonblank package, version, reason and until"
            )
        if "*" in hold["version"] and not is_series(hold["version"]):
            raise ValueError(
                "A hold's version names one release or a series such as 5.*"
            )
        if not DATE.fullmatch(hold["until"]):
            raise ValueError("A hold's until must be a date such as 2026-11-02")
        if date.fromisoformat(hold["until"]) > today + timedelta(days=MAX_HOLD_DAYS):
            raise ValueError(f"A hold ends within {MAX_HOLD_DAYS} days of today")


def validate_gate_holds(gate: Gate) -> None:
    if "holds" not in gate:
        return
    if gate.get("role") != "freshness":
        raise ValueError(f"{gate['name']}: only a freshness check takes holds")
    validate_holds(gate["holds"])


LOCK_FILES = {
    "bun": "bun.lock",
    "dart": "pubspec.lock",
    "deno": "deno.lock",
    "flutter": "pubspec.lock",
    "poetry": "poetry.lock",
    "uv": "uv.lock",
}


def base_pins(tool: str, directory: Path, stale: list[Stale]) -> set[str]:
    """Names of the stale entries whose pin the merge base already holds; every name when the check names no base, no lock can be read, or Git tracks no lock."""
    every = {name for name, _, _ in stale}
    named = judged_base()
    if named is None:
        return every
    root, commit = named
    top, folder = root.resolve(), directory.resolve()
    if tool == "git":
        return {
            path
            for path, pinned, _ in stale
            if pinned in base_object(top, commit, (folder / path).relative_to(top))
        }
    name = LOCK_FILES.get(tool, "")
    lock = next(
        (
            above / name
            for above in (folder, *folder.parents)
            if name and above.is_relative_to(top) and (above / name).is_file()
        ),
        None,
    )
    if lock is None:
        return every
    from dependency_versions import base_blob
    from lock_lines import holds_pin

    tracked = lock.relative_to(top).as_posix()
    blob = base_blob(top, commit, tracked)
    if blob is None and base_blob(top, "HEAD", tracked) is None:
        return every
    text = blob.decode(errors="replace") if blob else ""
    if tool in {"uv", "poetry"}:
        from poetry_freshness import canonical

        return {
            item[0] for item in stale if holds_pin(text, canonical(item[0]), item[1])
        }
    return {entry for entry, current, _ in stale if holds_pin(text, entry, current)}


def base_object(root: Path, commit: str, path: Path) -> str:
    """The merge base's tree line for a path, which names a submodule's commit, then the file's text."""
    from dependency_versions import base_blob

    listed = subprocess.run(
        ["git", "ls-tree", "--end-of-options", commit, "--", path.as_posix()],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    blob = base_blob(root, commit, path.as_posix()) or b""
    return listed.stdout + blob.decode(errors="replace")


def repair_text(
    tool: str, gate: Gate, path: Path, directory: Path, part: tuple[list[Stale], bool]
) -> str:
    """The step that repairs these stale dependencies, in this PR or as a baseline repair."""
    from dependency_bump import repair_step

    stale, on_base = part
    if tool == "deno":
        from deno_setup import deno_freshness_step

        return deno_freshness_step(directory, gate["command"], stale, on_base)
    if tool == "uv":
        from uv_freshness import uv_steps

        return uv_steps(directory, path.read_text(), stale, on_base)
    if tool == "poetry":
        from poetry_freshness import poetry_steps

        return poetry_steps(directory, stale, on_base)
    names = " ".join(dict.fromkeys(name for name, _, _ in stale))
    recursive = "-r " if "-r" in gate["command"] else ""
    step = (
        UPGRADES.get(tool, "")
        .format(recursive=recursive, names=names, age=RELEASE_AGE_SECONDS)
        .rstrip()
    )
    if tool != "flutter" or not (directory / "ios").is_dir():
        return repair_step(f"Run `{step}`", on_base)
    if sys.platform == "darwin":
        return repair_step(f"Run `{step}`, then `{IOS_COMMAND}`", on_base)
    return repair_step(f"Run `{step}`", on_base) + MAC_STEP


def failure_text(
    tool: str,
    gate: Gate,
    path: Path,
    directory: Path,
    stale: list[Stale],
    failing: set[str],
) -> str:
    """Each due dependency with its target, then the steps that repair them: first the pins this branch added or moved, then those the merge base holds; when no failing pin is on the merge base, every pin is repaired in this PR."""
    held = base_pins(tool, directory, stale)
    held = held if held & failing else set()
    parts = [
        (part, on_base)
        for on_base in (False, True)
        if (part := [item for item in stale if (item[0] in held) == on_base])
    ]
    if tool == "git":
        from source_pins import source_failure

        return source_failure(directory, parts)
    steps = " ".join(repair_text(tool, gate, path, directory, part) for part in parts)
    return "; ".join(f"{n} {c} → {t}" for n, c, t in stale) + f". {steps}"


def outdated(
    tool: str,
    path: Path,
    fetch: Fetch,
    when: tuple[datetime, date],
    directory: Path,
    holds: list[JsonObject],
) -> list[Stale]:
    try:
        stale = stale_dependencies(tool, path.read_text(), fetch, when[0], directory)
    except OSError as error:
        raise ValueError(f"Registry unreachable: {error}") from error
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{tool} output is unreadable: {error!r}") from error
    if tool == "poetry":
        from poetry_freshness import poetry_targets

        stale = poetry_targets(directory, stale)
    return [item for item in stale if not held(item, holds, when[1])]


def validate_freshness(
    path: Path,
    gate: Gate,
    fetch: Fetch = fetch_json,
    now: datetime | None = None,
    waiting: Waiting | None = None,
    directory: Path = Path(),
) -> None:
    today = now or datetime.now(UTC)
    tool = Path(gate["command"][0]).name
    holds: list[JsonObject] = gate.get("holds", [])
    with keeping("freshness"):
        due = outdated(tool, path, fetch, (today, today.date()), directory, holds)
        words = age_words(tool, today)
        stale = due = not_waiting(due, waiting, today, words[0])
        dated = judged_moment() if stale and tool not in LIVE_CLOCK_TOOLS else None
        if dated:
            from gate_cache import not_kept

            not_kept()
            names = {item[0] for item in stale}
            again = outdated(tool, path, fetch, (dated, today.date()), directory, holds)
            words = age_words(tool, dated, True)
            stale = [item for item in again if item[0] in names]
            stale = not_waiting(stale, waiting, dated, words[0])
    if stale:
        from dependency_bump import OUTDATED, repair_commands

        message = OUTDATED + failure_text(
            tool, gate, path, directory, due, {item[0] for item in stale}
        )
        hint = BUMP_HINT if repair_commands(message) else ""
        raise ValueError(message + HOLD_HINT + hint)
    print(f"Every direct dependency is on its newest release {words[1]}")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        tell_action_pins(fetch, today)


def tell_action_pins(fetch: Fetch, now: datetime) -> None:
    """The action notice of an installed project, one time for each check; only a CI run calls it, never a hook. An error in it changes no result, and the lint refuses `except Exception`, so each class that a lookup, a file, a hold or a thread can raise is named."""
    from http.client import HTTPException

    root, _ = keep("references", ("freshness base",), lambda: (Path(), ""))

    def tell() -> None:
        try:
            if (root / SOURCE_FILE).exists():
                from tool_pins import action_notice

                action_notice(root, fetch, now)
        except (
            ArithmeticError,
            AttributeError,
            HTTPException,
            ImportError,
            LookupError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
        ) as error:
            print(
                f"The action pin notice stopped: {error!r}. "
                "It changes no result of this check."
            )

    keep("references", ("action notice",), tell)
