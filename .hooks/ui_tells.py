"""The critique tells that computed styles show, recorded by `browser measure` and read by `look --critique`."""

import re
from pathlib import Path
from typing import cast

TELLS = {
    "named-font": "the body or a heading uses the default Inter font",
    "purple-gradient": "a purple gradient fill",
    "button-glow": "a button with a coloured glow",
    "italic-serif-headline": "a serif headline with one italic word",
    "four-card-row": "four equal cards in one row",
}
NOT = r"\b(?:do not|don't|never|no)\b[^.\n]{0,40}?"
BANS = {
    name: re.compile(NOT + words, re.IGNORECASE)
    for name, words in {
        "named-font": r"\binter`? font",
        "purple-gradient": r"purple gradient",
        "button-glow": r"glowing button",
        "italic-serif-headline": r"serif headline with one italic word",
        "four-card-row": r"four equal stat cards",
    }.items()
}
TELLS_JS = r"""const tells = [];
{
  const told = new Set();
  const tell = (name, el) => { const at = factName(el) || el.tagName.toLowerCase(); const key = name + at; if (!told.has(key)) { told.add(key); tells.push({ tell: name, at }); } };
  const families = (s) => s.fontFamily.split(",").map((f) => f.trim().replace(/^["']|["']$/g, "").toLowerCase());
  const SERIFS = ["georgia", "times", "times new roman", "garamond", "eb garamond", "playfair display", "merriweather", "lora", "libre baskerville", "baskerville", "cormorant", "dm serif display", "fraunces", "charter", "instrument serif"];
  const serif = (s) => { const f = families(s); return (f.includes("serif") && !f.includes("sans-serif")) || SERIFS.includes(f[0]); };
  const purple = (c) => { const v = rgb(c); return v.length >= 3 && [9, 10].includes(hue(v)); };
  const glow = (shadow) => { const colour = (shadow.match(/rgba?\([^)]*\)/) || [""])[0]; const sizes = shadow.replace(colour, "").trim().split(/\s+/).map(parseFloat); const v = colour ? rgb(colour) : []; return v.length >= 3 && (v.length < 4 || v[3] > 0.2) && hue(v) !== null && sizes[0] === 0 && sizes[1] === 0 && sizes[2] >= 8; };
  const boxed = (el) => { const s = getComputedStyle(el); const v = rgb(s.backgroundColor); return parseFloat(s.borderTopWidth) >= 1 || s.boxShadow !== "none" || (v.length >= 4 && v[3] > 0); };
  const shown = new Set(rounded);
  for (const el of [document.body, ...shown]) {
    const s = getComputedStyle(el);
    if ((el === document.body || /^H[1-3]$/.test(el.tagName)) && families(s)[0] === "inter") tell("named-font", el);
    if (s.backgroundImage.includes("gradient(") && (s.backgroundImage.match(/rgba?\([^)]*\)/g) || []).some(purple)) tell("purple-gradient", el);
    if (s.boxShadow !== "none" && el.matches("button,[role=button],input[type=submit],input[type=button]") && s.boxShadow.split(/,(?![^(]*\))/).some(glow)) tell("button-glow", el);
    if (el.tagName === "H1" && s.fontStyle !== "italic" && serif(s) && [...el.querySelectorAll("*")].filter((c) => getComputedStyle(c).fontStyle === "italic").length === 1) tell("italic-serif-headline", el);
    if (el.children.length >= 4 && /grid|flex/.test(s.display)) {
      const cards = [...el.children].filter((c) => shown.has(c));
      const boxes = cards.map((c) => c.getBoundingClientRect());
      if (cards.length === 4 && cards.every(boxed) && boxes.every((b) => Math.abs(b.top - boxes[0].top) <= 2 && Math.abs(b.width - boxes[0].width) <= 2)) tell("four-card-row", el);
    }
  }
}
"""


def tells_of(measured: dict[str, object] | None) -> list[dict[str, str]] | None:
    """The tells of a measure record; None when the record has no tells field, as an older capture has none."""
    if not measured or not isinstance(found := measured.get("tells"), list):
        return None
    return [
        {"tell": str(item.get("tell")), "at": str(item.get("at"))}
        for item in cast(list[dict[str, object]], found)
        if isinstance(item, dict) and item.get("tell") in TELLS
    ]


def tell_lines(name: str, found: list[dict[str, str]]) -> list[str]:
    return [f"- {name}: {TELLS[item['tell']]} ({item['at']})" for item in found]


def banned_tells(root: Path) -> set[str]:
    """The tells that the project's DESIGN.md still bans with the starter Do's and Don'ts lines; a brand that allows one has removed its line."""
    path = root / "DESIGN.md"
    text = path.read_text(errors="replace") if path.is_file() else ""
    return {name for name, ban in BANS.items() if ban.search(text)}
