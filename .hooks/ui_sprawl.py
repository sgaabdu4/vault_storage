"""Page script text for the page scroll, runtime class and style sprawl rules of `browser measure`. It reads the shared element pass of ui_shape."""

import json

SPRAWL_LIMITS = {
    "label_px": 12,
    "label_track": 0.1,
    "label_count": 3,
    "heading_sets": 6,
}
SPRAWL_RULES = {
    "page-scroll": "Craft",
    "micro-label": "Craft",
    "runtime-class": "Design system",
    "heading-sprawl": "Design system",
}
SPRAWL_JS = r"""{
const SP = SPRAWL_JSON;
const root = getComputedStyle(document.documentElement), body = getComputedStyle(document.body);
const scrolls = (s) => !/^(visible|clip)$/.test(s.overflowX) || !/^(visible|clip)$/.test(s.overflowY);
const unstuck = () => scrolls(root) && scrolls(body) && els.some((el) => {
  if (info.get(el).s.position !== "sticky") return false;
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) if (scrolls((info.get(p) || { s: getComputedStyle(p) }).s)) return false;
  return true;
});
if (root.overflowY === "hidden") report({ rule: "page-scroll", at: "html", why: "scroll-lock" });
else if (root.overflowX === "hidden" && unstuck()) report({ rule: "page-scroll", at: "html", why: "overflow-x" });
if (body.overflowX === "hidden" && unstuck()) report({ rule: "page-scroll", at: "body", why: "overflow-x" });
const labels = [], sets = new Set();
for (const el of els) {
  const own = el.getAttribute("class");
  if (own && own.includes("${")) report({ rule: "runtime-class", at: gist(el), class: own.slice(0, 60) });
  if (/^H[1-6]$/.test(el.tagName)) sets.add((own || "").split(/\s+/).filter(Boolean).sort().join(" "));
  const s = info.get(el).s;
  const size = parseFloat(s.fontSize);
  if (s.textTransform === "uppercase" && size <= SP.label_px && (parseFloat(s.letterSpacing) || 0) >= size * SP.label_track && hasText(el)) labels.push(el);
}
if (labels.length >= SP.label_count) report({ rule: "micro-label", at: gist(labels[0]), count: labels.length });
if (sets.size >= SP.heading_sets) report({ rule: "heading-sprawl", count: sets.size });
}
"""


def sprawl_script() -> str:
    """The page scroll, runtime class and sprawl rules of a page, after the shared element pass."""
    return SPRAWL_JS.replace("SPRAWL_JSON", json.dumps(SPRAWL_LIMITS))
