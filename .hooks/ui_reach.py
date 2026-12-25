"""Page script text for the reach facts of `browser measure`: how far a control sits from the text before it in its row, and which controls belong to a page bar, a control group or the page title."""

REACH_JS = """const lines = [];
for (const host of texts) {
  if (host.closest(CONTROLS) && !host.closest("a[href],[role=link]")) continue;
  for (const n of host.childNodes) {
    if (n.nodeType !== 3 || !n.nodeValue.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(n);
    const rects = [...range.getClientRects()].filter((r) => r.width > 1 && r.height > 1);
    if (rects.length) lines.push({ n, host, rects });
  }
}
const bands = new Map(), bandsOf = (top, bottom) => Array.from({ length: Math.floor(bottom / 64) - Math.floor(top / 64) + 1 }, (_, k) => Math.floor(top / 64) + k);
lines.forEach((run, i) => new Set(run.rects.flatMap((r) => bandsOf(r.top, r.bottom))).forEach((k) => (bands.get(k) || bands.set(k, []).get(k)).push(i)));
const linesBeside = (b) => [...new Set(bandsOf(b.top, b.bottom).flatMap((k) => bands.get(k) || []))].sort((x, y) => x - y).map((i) => lines[i]);
const reach = [];
const seenReach = new Set();
const blockOf = (el) => { let b = el; while (b && ["inline", "contents"].includes(getComputedStyle(b).display)) b = b.parentElement; return b; };
const REGIONS = "main,nav,aside,header,footer,dialog,form,section[aria-label],section[aria-labelledby],[role=main],[role=navigation],[role=complementary],[role=banner],[role=contentinfo],[role=dialog],[role=region]";
const regionOf = (el) => (el ? el.closest(REGIONS) : null);
const banner = (el) => Boolean(el.closest("header")) && !el.closest("main,article,section,aside,[role=main]");
const pageHead = [...document.querySelectorAll("h1")].find((h) => !banner(h) && shown(h)) || [...document.querySelectorAll("main :is(h1,h2,[role=heading])")].find(shown), headBox = pageHead?.getBoundingClientRect();
let headRow = pageHead?.parentElement;
while (headRow && headRow !== document.body && !headRow.querySelector(CONTROLS)) headRow = headRow.parentElement;
if (headRow === document.body || (headRow?.localName === "header" && banner(headRow))) headRow = null;
const titleRow = (el, b) => Boolean(headRow?.contains(el)) && !pageHead.contains(el) && headBox.top < b.bottom && headBox.bottom > b.top;
const boxesOf = (el) => {
  if (getComputedStyle(el).display !== "contents") return [...el.getClientRects()];
  const range = document.createRange();
  range.selectNodeContents(el);
  return [...range.getClientRects()];
};
const rowBoxes = (el) => {
  const s = getComputedStyle(el);
  return /^(absolute|fixed)$/.test(s.position) || cutOut(s) ? [] : boxesOf(el).filter((r) => r.width > 1 && r.height > 1);
};
const listRow = (el, b, part) => {
  for (let n = el; n !== part; n = n.parentElement) for (let o = n.nextElementSibling; o; o = o.nextElementSibling) if (o.localName === n.localName && o.className === n.className && o.querySelector(CONTROLS) && o.getBoundingClientRect().top >= b.bottom - 1) return true;
  return false;
};
const underTitle = (el, b) => {
  if (!pageHead || pageHead.contains(el) || b.top < headBox.bottom - 1 || el.matches("input:not([type=button],[type=submit],[type=reset],[type=image]),select,textarea,[role=switch],[role=checkbox],[role=radio],[role=slider],[role=combobox]") || el.closest("li,tr,[role=listitem],[role=row],form,fieldset,article,section,aside,[role=region],[role=form]")?.contains(pageHead) === false) return false;
  let block = pageHead;
  while (block.parentElement && !block.parentElement.contains(el)) block = block.parentElement;
  const holder = block.parentElement;
  if (!holder || holder.matches("body,form,dialog") || (holder.matches("main,[role=main]") && block.localName !== "header")) return false;
  const row = [];
  let next = block.nextElementSibling;
  for (; next && !next.contains(el); next = next.nextElementSibling) {
    const boxes = rowBoxes(next);
    if (!boxes.every((r) => r.top < b.bottom - 1 && r.bottom > b.top + 1)) return false;
    if (boxes.length) row.push(next);
  }
  if (!next || (holder.matches("main,[role=main]") && listRow(el, b, next))) return false;
  row.push(next);
  for (let n = el.parentElement; n !== holder; n = n.parentElement) if (boxed(n) || getComputedStyle(n).boxShadow !== "none") return false;
  const above = (r) => r.bottom <= b.top + 1, inRow = (n) => row.some((part) => part.contains(n));
  return !lines.some((run) => run.rects.some(above) && inRow(run.n)) && !controls.some((c) => above(c.getBoundingClientRect()) && inRow(c));
};
const grouped = (el, b) => {
  if (el.closest("[role=toolbar],[role=menubar],[role=tablist]") || titleRow(el, b) || underTitle(el, b)) return true;
  for (let n = el; n; n = n.parentElement) if (n.matches(BARS) && pageBar(n)) return true;
  return false;
};
for (const el of controls) {
  const at = factName(el);
  if (!at) continue;
  const b = el.getBoundingClientRect();
  if (grouped(el, b)) {
    reach.push({ at, grouped: true });
    continue;
  }
  const chain = new Map();
  let depth = 0;
  for (let p = el.parentElement; p; p = p.parentElement) chain.set(p, depth++);
  let best = null;
  const region = regionOf(el.parentElement);
  let apart = false;
  for (const run of linesBeside(b)) {
    if (el.contains(run.n) || !(el.compareDocumentPosition(run.n) & Node.DOCUMENT_POSITION_PRECEDING)) continue;
    const near = run.rects.filter((r) => r.top < b.bottom - 1 && r.bottom > b.top + 1 && r.right <= b.left + 1);
    if (!near.length) continue;
    if (regionOf(run.host) !== region) { apart = true; continue; }
    let common = run.host;
    while (common && !chain.has(common)) common = common.parentElement;
    if (!common) continue;
    const right = Math.max(...near.map((r) => r.right)), level = chain.get(common);
    if (!best || level < best.level || (level === best.level && right > best.right)) best = { level, right, common, text: run.n.nodeValue };
  }
  const block = best && blockOf(best.common);
  if (!block) {
    if (!best && apart) reach.push({ at, grouped: true });
    continue;
  }
  const rect = block.getBoundingClientRect(), s = getComputedStyle(block);
  const row = rect.width - ["paddingLeft", "paddingRight", "borderLeftWidth", "borderRightWidth"].reduce((sum, k) => sum + (parseFloat(s[k]) || 0), 0);
  const fact = { at, to: firstChars(hide(best.text.replace(/\\s+/g, " ").trim())), gap: Math.max(0, Math.round(b.left - best.right)), row: Math.round(row) };
  const key = JSON.stringify(fact);
  if (!seenReach.has(key)) { seenReach.add(key); reach.push(fact); }
}"""
