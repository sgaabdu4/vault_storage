"""Whether a requirements text file or a Deno manifest changed only the versions of its packages: every other part of the file must be equal."""

import json
import re
from pathlib import PurePosixPath
from typing import NamedTuple

from dependency_versions import MASK, VERSION
from untrusted_input import jsonc_config

COMMENT = re.compile(r"(?:^|\s+)#.*$")
HASH = re.compile(r"\s--hash(?:=|\s+)(\w+):([0-9a-fA-F]+)(?=\s|$)")
OPERATOR = r"(?:===|[<>=!~]=|[<>])"
PIN = re.compile(
    r"([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?(?:\s*\[[^\]]*\])?)\s*"
    rf"({OPERATOR}\s*[\w.*+!-]+(?:\s*,\s*{OPERATOR}\s*[\w.*+!-]+)*)\s*(;.*)?"
)
SPECIFIER = re.compile(r"((?:npm|jsr):/?(?:@[^/@]+/)?[^/@]+@)([^/]+)(/.*)?")
DENO_MANIFESTS = ("deno.json", "deno.jsonc")


class Line(NamedTuple):
    shape: str
    algorithms: list[str]
    version: str
    hashes: list[str]


def logical_lines(text: str) -> list[str]:
    """The lines that pip reads: joined at a backslash, with no comment and no empty line."""
    found: list[str] = []
    part = ""
    for line in text.splitlines():
        comment = COMMENT.match(line)
        if line.endswith("\\") and not comment:
            part += line.strip("\\")
            continue
        found.append(part + (" " if comment else "") + line)
        part = ""
    return [kept for line in [*found, part] if (kept := COMMENT.sub("", line).strip())]


def read_line(line: str) -> Line:
    """A package line with its version masked and its hashes apart; any other line stays whole."""
    hashes = HASH.findall(line)
    bare = HASH.sub("", line).strip()
    pin = PIN.fullmatch(bare)
    return Line(
        f"{pin[1]} {MASK} {pin[3] or ''}" if pin else bare,
        sorted({algorithm for algorithm, _ in hashes}),
        pin[2] if pin else "",
        sorted(value for _, value in hashes),
    )


def _moved(was: Line, now: Line) -> bool:
    return (
        was.version != now.version
        and was.shape == now.shape
        and was.algorithms == now.algorithms
    )


def requirements_versions_only(before: str, after: str) -> bool:
    """Each line is equal, or its version moved; a hash changes only with the version of its line."""
    old, new = (
        [read_line(line) for line in logical_lines(text)] for text in (before, after)
    )
    return len(old) == len(new) and all(
        was == now or _moved(was, now) for was, now in zip(old, new, strict=True)
    )


def _specifier(value: object) -> object:
    found = SPECIFIER.fullmatch(value) if isinstance(value, str) else None
    if found is None or not VERSION.fullmatch(found[2]):
        return value
    return f"{found[1]}{MASK}{found[3] or ''}"


def deno_shape(file: str, text: str) -> str:
    """The manifest with the version of each `npm:` and `jsr:` import masked."""
    try:
        config = json.loads(text)
    except ValueError:
        config = jsonc_config(file, text)
    if isinstance(config, dict) and isinstance(imports := config.get("imports"), dict):
        masked = {name: _specifier(value) for name, value in imports.items()}
        config = {**config, "imports": masked}
    return json.dumps(config, sort_keys=True)


def text_versions_only(file: str, before: str, after: str) -> bool:
    if PurePosixPath(file).suffix == ".txt":
        return requirements_versions_only(before, after)
    return file in DENO_MANIFESTS and deno_shape(file, before) == deno_shape(
        file, after
    )
