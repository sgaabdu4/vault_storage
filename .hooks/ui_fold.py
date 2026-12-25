"""The fold-away header probe of a capture: a toggle whose header row shows a title outside it, and which folds the content under that row, must also open from that title. It taps each title after the picture and undoes each change; `capture` runs it, since it reopens the page for each width."""

import json
from pathlib import Path

PROBE_JS = r"""const frame = () => new Promise((done) => requestAnimationFrame(() => done()));
const hit = (title, toggle) => {
  title.scrollIntoView({ block: "center" });
  const r = title.getBoundingClientRect();
  const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  return at && (toggle.contains(at) || (title.contains(at) && !at.closest(CONTROLS))) ? at : null;
};
const fold = (region) => [region.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }), Math.round(region.getBoundingClientRect().height)].join();
const start = performance.now(), scrolled = [scrollX, scrollY], found = [], seen = new Set();
const toggles = [...document.querySelectorAll("[aria-expanded]")], states = toggles.map((t) => t.getAttribute("aria-expanded"));
for (let steps = 0; steps < 12 && performance.now() - start <= 1500; steps++) {
  const next = foldCandidates().find(({ toggle }) => !seen.has(toggle));
  if (!next) break;
  const { toggle, title, region } = next;
  seen.add(toggle);
  const before = toggle.getAttribute("aria-expanded");
  const page = [location.href, document.body.innerText.length];
  const tap = hit(title, toggle);
  if (!tap) continue;
  tap.click();
  await frame();
  if (location.href !== page[0] || !toggle.isConnected) break;
  if (toggle.getAttribute("aria-expanded") !== before) {
    toggle.click();
    await frame();
    if (location.href !== page[0] || !toggle.isConnected) break;
    continue;
  }
  if (document.body.innerText.length !== page[1]) break;
  const closed = fold(region);
  toggle.click();
  await frame();
  const folds = fold(region) !== closed;
  toggle.click();
  await frame();
  if (folds) found.push({ rule: "fold-header", at: hide(title.textContent.trim()).slice(0, 40), toggle: hide((toggle.getAttribute("aria-label") || toggle.textContent || "").trim()).slice(0, 40), why: "a fold-away header opens only from its small button; make the whole header the button" });
}
for (const [n, toggle] of toggles.entries()) if (toggle.isConnected && toggle.getAttribute("aria-expanded") !== states[n]) { toggle.click(); await frame(); }
scrollTo(scrolled[0], scrolled[1]);
return JSON.stringify(found);
})()"""


def fold_findings(tool: str, folder: Path, session: str) -> list[dict[str, object]]:
    """The fold-away headers of the open page that do not open from their title; run after the picture, since the probe taps the page."""
    from browser import CANDIDATES_JS, HIDE_JS, require, run_tool

    script = "(async () => {\n" + HIDE_JS + CANDIDATES_JS + PROBE_JS
    reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
    return json.loads(json.loads(reply))
