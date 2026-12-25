"""Report each pinned tool or action that trails its newest stable release, and move the tool pins for the bump job."""

import hashlib
import re
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from freshness import (
    Fetch,
    fetch_json,
    github_releases,
    hold_for,
    newer,
    newest,
    npm_record,
    pypi_eligible,
    released_before,
    validate_holds,
)
from gate_config import JsonObject
from project_files import PIN_TABLE, SOURCE_FILE, parallel_map
from tool_setup import (
    PACKAGES,
    RELEASE_AGE_SECONDS,
    SHELL_SHA256,
    SHELL_VERSION,
    TOOL_VERSIONS,
)

TOOL_HOLDS: list[JsonObject] = [
    {
        "package": "semgrep",
        "version": "1.190.0",
        "reason": "Semgrep 1.188.0 to 1.190.0 miss 22 await-in-loop findings that 1.187.0 reports (semgrep/semgrep#12131); the pin moves when a release passes the reviewer-input hot-path test",
        "until": "2026-12-26",
    },
    {
        "package": "mcp-server-appwrite",
        "version": "3.2.3",
        "reason": "PyPI holds no Windows x86-64 file and no musl Linux file for 3.2.3 (the package reached its storage limit), so the pinned start line fails on those systems; the pin moves when a release has all seven files that 3.2.1 has",
        "until": "2026-12-31",
    },
]

GITHUB_TOOLS = {"uv": "astral-sh/uv", "deno": "denoland/deno", "bun": "oven-sh/bun"}
NPM_TOOLS = {
    "mise": "@jdxcode/mise",
    "supabase": "supabase",
    "appwrite-cli": "appwrite-cli",
}
RELEASE_TAG = re.compile(r"(?:bun-)?v?(\d+(?:\.\d+)+)")
SHELL = "chrome-headless-shell"
SHELL_CHANNEL = "https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions.json"
SHELL_DATES = "https://chromiumdash.appspot.com/fetch_releases?channel=Stable&platform=Linux&num=40"
PINS = {**TOOL_VERSIONS, SHELL: SHELL_VERSION}
WORKFLOW_PINS = {
    "mise": (r"(\[:lower:\]'\)@)", r'(?=")'),
    "uv": (r"((?<![\w-])uv@)", r"(?![\w.+-])"),
    "bun": (r"(steps\.impact\.outputs\.bun \|\| '|bun-version: )", r"(?=['\n])"),
}
Pin = tuple[str, str]
Row = tuple[str, str, str]
PIN_BLOCK = re.compile(r"(?ms)^(?:TOOL_VERSIONS|SHELL_SHA256)\b[^\n=]* = \{\n.*?^\}$")
PIN_VALUE = re.compile(r'(?m)^(    "[\w-]+": ")[\w.+-]+(",)$')
SHELL_LINE = re.compile(r'(?m)^(SHELL_VERSION = ")[\w.+-]+(")$')
MASK = r"\g<1><pin>"


def source(tool: str) -> tuple[str, str]:
    """Where the releases of a tool or an `owner/name` action are published: PyPI, npm or GitHub, and its name there."""
    if "/" in tool:
        return "github", tool
    if tool in GITHUB_TOOLS:
        return "github", GITHUB_TOOLS[tool]
    if tool in NPM_TOOLS:
        return "npm", NPM_TOOLS[tool]
    spec = PACKAGES.get(tool, "")
    if spec.startswith("npm:"):
        return "npm", spec.removeprefix("npm:")
    if spec.startswith("aqua:"):
        return "github", spec.removeprefix("aqua:")
    return "pypi", tool


def npm_newest(name: str, fetch: Fetch, cutoff: datetime) -> str | None:
    versions, package = npm_record(name, fetch)
    times = package.get("time")
    times = times if isinstance(times, dict) else {}
    return newest(
        [item for item in versions if released_before(times.get(item), cutoff)]
    )


def github_newest(repository: str, fetch: Fetch, cutoff: datetime) -> str | None:
    found = (
        (RELEASE_TAG.fullmatch(str(item.get("tag_name"))), item)
        for item in github_releases(repository, fetch)
    )
    return newest(
        [
            tag[1]
            for tag, item in found
            if tag
            and item.get("draft") is False
            and item.get("prerelease") is False
            and released_before(item.get("published_at"), cutoff)
        ]
    )


def shell_newest(fetch: Fetch, cutoff: datetime) -> str | None:
    """Chrome for Testing's Stable version, once Chrome's own Stable release of that version is old enough."""
    found = fetch(SHELL_CHANNEL)
    for key in ("channels", "Stable", "version"):
        found = found.get(key) if isinstance(found, dict) else None
    releases = fetch(SHELL_DATES)
    if not isinstance(found, str) or not isinstance(releases, list):
        raise TypeError("Chrome for Testing returned an unreadable record")
    shipped = [
        item.get("time")
        for item in releases
        if isinstance(item, dict) and item.get("version") == found
    ]
    old = cutoff.timestamp() * 1000
    return (
        found if any(isinstance(t, int | float) and t <= old for t in shipped) else None
    )


def newest_release(tool: str, fetch: Fetch, now: datetime) -> str | None:
    kind, name = source(tool)
    cutoff = now - timedelta(seconds=RELEASE_AGE_SECONDS)
    if tool == SHELL:
        return shell_newest(fetch, cutoff)
    if kind == "pypi":
        return pypi_eligible(name, fetch, cutoff, None)
    if kind == "npm":
        return npm_newest(name, fetch, cutoff)
    return github_newest(name, fetch, cutoff)


def stale_pins(
    fetch: Fetch,
    now: datetime,
    holds: list[JsonObject],
    actions: Sequence[Pin] = (),
) -> tuple[list[Row], list[str]]:
    """The trailing pins of the tool table and of these actions."""
    return trailing([*sorted(PINS.items()), *actions], fetch, now, holds)


def trailing(
    pins: list[Pin], fetch: Fetch, now: datetime, holds: list[JsonObject]
) -> tuple[list[Row], list[str]]:
    """(tool, pin, newest release past the cutoff) for each pin that trails with no hold, and one line for each failed lookup."""
    validate_holds(holds, now.date())
    tools = list(dict(pins))

    def look(tool: str) -> str | None | Exception:
        try:
            return newest_release(tool, fetch, now)
        except (OSError, TypeError, ValueError, KeyError) as error:
            return error

    found = dict(zip(tools, parallel_map(look, tools), strict=True))
    failed = [
        f"{tool}: lookup failed: {target!r}"
        for tool, target in found.items()
        if isinstance(target, Exception)
    ]
    stale = []
    for tool, pinned in pins:
        target = found[tool]
        if isinstance(target, str) and newer(target, pinned):
            row = (tool, pinned, target)
            if hold := hold_for(row, holds, now.date()):
                print(
                    f"{tool}: held at {pinned} until {hold['until']}: {hold['reason']}"
                )
            else:
                stale.append(row)
    return stale, failed


def pin_check(
    fetch: Fetch,
    now: datetime,
    holds: list[JsonObject],
    actions: Sequence[Pin] = (),
) -> int:
    stale, failed = stale_pins(fetch, now, holds, actions)
    for line in failed:
        print(line)
    for tool, pinned, target in stale:
        print(
            f"{tool}: pinned {pinned}, newest stable release at least 2 days old {target}"
        )
    if stale or failed:
        print(
            "Move each pin in TOOL_VERSIONS in .hooks/tool_setup.py in a PR whose tests pass "
            "(the headless shell: SHELL_VERSION with each platform's SHELL_SHA256; "
            "an action: its commit and its version comment in each file of ACTION_PIN_FILES "
            "in .hooks/action_pins.py), "
            "or add a dated hold to TOOL_HOLDS in .hooks/tool_pins.py that names the reason."
        )
        return 1
    print(
        "No pinned tool or action trails its newest stable release without a hold "
        f"({len(PINS) + len(actions)} checked)"
    )
    return 0


def action_notice(root: Path, fetch: Fetch, now: datetime) -> None:
    """Tell a CI run which action pins of the project's own workflow files trail; it changes no result."""
    from action_pins import project_action_pins

    behind, failed = trailing(project_action_pins(root), fetch, now, TOOL_HOLDS)
    for line in failed:
        print(line)
    if behind:
        moves = "; ".join(f"{name} {old} → {new}" for name, old, new in behind)
        print(
            f"::notice title=Action pins behind::{moves}. Each target is the newest stable "
            "release that is at least 2 days old. Move the commit and the version comment "
            "of each pin. This notice fails no check."
        )


def pin_form(tool: str, version: str) -> re.Pattern[str]:
    """A workflow line form that holds the tool's pin; group 1 is the text before the version."""
    before, after = WORKFLOW_PINS[tool]
    return re.compile(f"{before}({version}){after}", re.MULTILINE)


def table_form(name: str, value: str) -> re.Pattern[str]:
    return re.compile(f'(?m)^(    "{re.escape(name)}": ")({value})(",)$')


def swap(text: str, form: re.Pattern[str], new: str) -> str:
    moved, count = form.subn(
        lambda found: found[1] + new + found.string[found.end(2) : found.end()], text
    )
    if count != 1:
        raise ValueError(
            f"{PIN_TABLE}: the line {form.pattern} is there {count} times, not once"
        )
    return moved


def archive_sha256(url: str) -> str:
    from https_open import open_https

    digest = hashlib.sha256()
    with open_https(urllib.request.Request(url), 300) as reply:
        while chunk := reply.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def move_pins(root: Path, rows: list[Row], archive: Callable[[str], str]) -> list[str]:
    """Move each trailing pin in the pin table and in every workflow line that holds it; nothing is written until every move is ready."""
    from browser_engine import SHELL_URL

    table = root / PIN_TABLE
    texts = {table: table.read_text()}
    workflows = sorted((root / ".github").rglob("*.yml"))
    texts |= {path: path.read_text() for path in workflows}
    for tool, pinned, target in rows:
        if tool == SHELL:
            text = swap(
                texts[table],
                re.compile(f'(?m)^(SHELL_VERSION = ")({re.escape(pinned)})(")$'),
                target,
            )
            for name in SHELL_SHA256:
                url = SHELL_URL.format(version=target, platform=name)
                text = swap(text, table_form(name, "[0-9a-f]{64}"), archive(url))
            texts[table] = text
            continue
        texts[table] = swap(texts[table], table_form(tool, re.escape(pinned)), target)
        if tool in WORKFLOW_PINS:
            form, moved = pin_form(tool, re.escape(pinned)), rf"\g<1>{target}"
            for path in workflows:
                texts[path] = form.sub(moved, texts[path])
    for path, text in texts.items():
        if path.read_text() != text:
            path.write_text(text)
    return [
        f"{PIN_TABLE}: {tool} {pinned} -> {target}" for tool, pinned, target in rows
    ]


def masked_pins(text: str) -> str:
    """The text with each pin that the bump job moves masked, so a pin move alone leaves it unchanged."""
    text = PIN_BLOCK.sub(lambda block: PIN_VALUE.sub(MASK + r"\g<2>", block[0]), text)
    text = SHELL_LINE.sub(MASK + r"\g<2>", text)
    for tool in WORKFLOW_PINS:
        text = pin_form(tool, r"[\w.+-]+").sub(MASK, text)
    return text


def bump_pins(root: Path) -> tuple[list[str], list[str]]:
    """The pins the bump job moved, or the failed lookups and no move."""
    rows, failed = stale_pins(fetch_json, datetime.now(UTC), TOOL_HOLDS)
    return ([] if failed else move_pins(root, rows, archive_sha256)), failed


def tool_pins_command(root: Path) -> int:
    """The daily check; an installed project owns its workflow files, so only Hard Eng itself reads action pins."""
    actions: list[Pin] = []
    if not (root / SOURCE_FILE).exists():
        from action_pins import action_pins

        actions = action_pins(root)
    return pin_check(fetch_json, datetime.now(UTC), TOOL_HOLDS, actions)
