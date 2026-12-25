"""Write JSON in the layout that the root Biome config of a project sets; only a write of a JSON file loads this module."""

import json
import re
from pathlib import Path

JSONC = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)
TRAILING_COMMA = re.compile(r",(\s*[}\]])")


def json_layout(root: Path) -> tuple[str, int, int]:
    """Read the root Biome config's JSON formatting, else use Prettier's defaults."""
    for name in ("biome.json", "biome.jsonc"):
        if (root / name).is_file():
            formatter, own = biome_formatters(root / name, set())
            options = {**formatter, **own}
            tab = int(options.get("indentWidth", 2))
            unit = "\t" if options.get("indentStyle", "tab") == "tab" else " " * tab
            return unit, tab, int(options.get("lineWidth", 80))
    return "  ", 2, 80


def expanded(value: object) -> bool:
    if isinstance(value, dict):
        return bool(value)
    return isinstance(value, list) and any(expanded(item) for item in value)


def json_text(
    value: object, layout: tuple[str, int, int], indent: str = "", used: int = 0
) -> str:
    unit, tab, width = layout
    if isinstance(value, list) and not expanded(value):
        flat = json.dumps(value, separators=(", ", ": "))
        if used + len(flat) <= width:
            return flat
    if not isinstance(value, (dict, list)) or not value:
        return json.dumps(value)
    inner = indent + unit
    entries = (
        [(f"{json.dumps(key)}: ", item) for key, item in value.items()]
        if isinstance(value, dict)
        else [("", item) for item in value]
    )
    last = len(entries) - 1
    body = ",\n".join(
        inner
        + head
        + json_text(
            item,
            layout,
            inner,
            len((inner + head).expandtabs(tab)) + (index < last),
        )
        for index, (head, item) in enumerate(entries)
    )
    opening, closing = "{}" if isinstance(value, dict) else "[]"
    return f"{opening}\n{body}\n{indent}{closing}"


def biome_formatters(
    path: Path, seen: set[Path]
) -> tuple[dict[str, int | str], dict[str, int | str]]:
    """The formatter and json.formatter options of a Biome file after the local files it extends."""
    path = path.resolve()
    if path in seen or not path.is_file():
        return {}, {}
    seen.add(path)
    try:
        text = JSONC.sub(lambda match: match[1] or "", path.read_text())
        config = json.loads(TRAILING_COMMA.sub(r"\1", text))
    except (OSError, ValueError):
        return {}, {}
    extends = config.get("extends", [])
    formatter: dict[str, int | str] = {}
    own: dict[str, int | str] = {}
    for name in [extends] if isinstance(extends, str) else extends:
        if not isinstance(name, str):
            continue
        inherited = biome_formatters(path.parent / name, seen)
        formatter, own = {**formatter, **inherited[0]}, {**own, **inherited[1]}
    return (
        {**formatter, **config.get("formatter", {})},
        {**own, **config.get("json", {}).get("formatter", {})},
    )
