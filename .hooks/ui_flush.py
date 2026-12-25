"""Page script text for the edge rules of `browser measure`: text or a drawn button that touches a visible border or a divider between two panes, and a tab bar that lines up with nothing in the frame under it. It reads the shared element pass of ui_shape."""

import json

FLUSH_LIMITS = {
    "flush_px": 2,
    "pane_width": 120,
    "pane_height": 60,
    "lead_px": 6,
    "line_contrast": 1.05,
    "divider_px": 4,
    "bar_gap": 48,
    "tile_gap": 16,
    "wide_share": 0.8,
    "cell_set": 3,
}
FLUSH_JS = r"""{
const FL = FLUSH_JSON;
const OWN_EDGES = "table,[role=table],[role=grid],[role=treegrid],[role=tree],pre,code,[contenteditable],[role=textbox],[role=toolbar],[role=tablist],[role=menu],[role=menubar],[role=listbox],[role=group],[role=radiogroup],[role=img],[aria-hidden=true],[inert],svg,legend";
const roomy = (el) => { const { s, b } = info.get(el); return b.width >= FL.pane_width && b.height >= FL.pane_height && !s.display.startsWith("inline") && !el.matches(CONTROLS + "," + OWN_EDGES); };
const seenOn = (colour, el) => {
  const under = solid(el);
  if (!under) return true;
  const c = rgb(colour), over = under.map((v, i) => c[i] * c[3] + v * (1 - c[3]));
  return (Math.max(lum(over), lum(under)) + 0.05) / (Math.min(lum(over), lum(under)) + 0.05) >= FL.line_contrast;
};
const lineAt = memo((el) => {
  const { s, b } = info.get(el), lines = {};
  for (const side of ["Left", "Right", "Top", "Bottom"]) {
    const wide = parseFloat(s[`border${side}Width`]) || 0, colour = s[`border${side}Color`];
    if (wide < 1 || s[`border${side}Style`] === "none" || !opaque(colour) || !seenOn(colour, el)) continue;
    const key = side.toLowerCase(), way = side === "Left" || side === "Top" ? 1 : -1;
    lines[key] = { v: b[key] + way * wide, outer: b[key], colour };
  }
  return lines;
});
const inFlow = (el) => !/^(absolute|fixed)$/.test(info.get(el).s.position);
const isDivider = (el, b) => { const s = getComputedStyle(el); return b.width >= 1 && b.width <= FL.divider_px && s.visibility !== "hidden" && !/^(absolute|fixed)$/.test(s.position) && opaque(s.backgroundColor) && seenOn(s.backgroundColor, el.parentElement); };
const paneLines = memo((el) => {
  const lines = {};
  if (!roomy(el)) return lines;
  const b = info.get(el).b;
  for (const other of [el.previousElementSibling, el.nextElementSibling]) {
    if (!other) continue;
    const ob = other.getBoundingClientRect(), side = ob.right <= b.left + 1 ? "left" : ob.left >= b.right - 1 ? "right" : "";
    if (!side || Math.min(b.bottom, ob.bottom) - Math.max(b.top, ob.top) < FL.pane_height) continue;
    const far = side === "left" ? "right" : "left", line = info.has(other) && inFlow(other) && roomy(other) && lineAt(other)[far];
    if (line && seenOn(line.colour, el)) lines[side] = { v: line.outer, by: other };
    else if (isDivider(other, ob)) lines[side] = { v: ob[far], by: other };
  }
  return lines;
});
const cellSet = memo((el) => {
  const { b } = info.get(el);
  return (kids.get(el.parentElement) || []).filter((o) => { const ob = info.get(o).b; return Math.abs(ob.width - b.width) <= 1 && Math.abs(ob.height - b.height) <= 1; }).length >= FL.cell_set;
});
const flushAt = (item, start, judge) => {
  const open = new Set(item.top === undefined ? ["left", "right"] : ["left", "right", "top"]);
  for (let p = start; p && p !== document.body && open.size; p = p.parentElement) {
    if (!info.has(p)) { if (getComputedStyle(p).display === "contents") continue; return; }
    const { s, b } = info.get(p), lines = lineAt(p), panes = paneLines(p), framed = Object.keys(lines).length === 4;
    if (p.scrollWidth > p.clientWidth + 1 && /auto|scroll/.test(s.overflowX)) { open.delete("left"); open.delete("right"); }
    if (p.scrollTop > 0) open.delete("top");
    if (s.overflowX !== "visible") { if (item.left < b.left - 0.5) open.delete("left"); if (item.right > b.right + 0.5) open.delete("right"); }
    for (const side of [...open]) {
      const line = side === "top" && !framed ? null : lines[side] || panes[side];
      if (!line) continue;
      open.delete(side);
      const gap = side === "right" ? line.v - item.right : item[side] - line.v;
      if (roomy(p) && gap >= (side === "top" ? -1.5 : -0.5) && gap <= FL.flush_px && !(gap > 0.5 && cellSet(p))) judge(side, gap, line.by || p, p);
    }
    if (!inFlow(p) || s.transform !== "none" || s.translate !== "none" || (box.has(p) && s.display.startsWith("inline")) || (p.matches(CONTROLS) && box.has(p))) return;
  }
};
const told = new Map();
const tell = (el) => (side, gap, owner, pane) => {
  if (!told.has(pane)) told.set(pane, new Set());
  if (told.get(pane).has(side)) return;
  told.get(pane).add(side);
  report({ rule: "flush-content", at: gist(el), selector: pathOf(el), side, gap: px1(Math.max(0, gap)), border: gist(owner), border_selector: pathOf(owner), limit: FL.flush_px });
};
const headingTop = (host, rects) => {
  if (!host.closest("h1,h2,h3,h4,h5,h6,[role=heading]")) return undefined;
  const first = rects.reduce((up, r) => (r.top < up.top ? r : up)), lead = (parseFloat(info.get(host).s.lineHeight) - first.height) / 2 || 0;
  return lead > FL.lead_px ? undefined : first.top - lead;
};
for (const host of texts) {
  if (!info.has(host) || host.closest(OWN_EDGES) || !info.get(host).s.writingMode.startsWith("horizontal")) continue;
  const rects = [], range = document.createRange();
  for (const n of host.childNodes) {
    if (n.nodeType !== 3 || !n.nodeValue.trim()) continue;
    range.selectNodeContents(n);
    rects.push(...[...range.getClientRects()].filter((r) => r.width > 1 && r.height > 1));
  }
  if (!rects.length) continue;
  flushAt({ left: Math.min(...rects.map((r) => r.left)), right: Math.max(...rects.map((r) => r.right)), top: headingTop(host, rects) }, host, tell(host));
}
const PRESSED = "button,a[href],[role=button],[role=link],input[type=button],input[type=submit],input[type=reset]";
const drawnButtons = controls.filter((c) => c.matches(PRESSED) && info.has(c) && boxed(c));
const MEDIA = "img,svg,picture,video,canvas";
const wordless = (el) => el.localName !== "input" && !el.textContent.trim();
const filled = (el, b) => wordless(el) && [...el.querySelectorAll(MEDIA)].some((m) => { const r = m.getBoundingClientRect(); return r.width >= b.width - 2 * FL.flush_px && r.height >= b.height - 2 * FL.flush_px; });
const joined = (b, side, reach) => drawnButtons.some((o) => { const ob = info.get(o).b; return overlaps({ ...ob.toJSON(), left: ob.left - reach, right: ob.right + reach }, b) && (side === "left" ? ob.left >= b.right - 1 : ob.right <= b.left + 1); });
const onRule = (el, b) => { for (let p = el.parentElement; p && info.has(p); p = p.parentElement) { const { top, bottom } = lineAt(p); if ((top && Math.abs(b.top - top.v) <= FL.flush_px) || (bottom && Math.abs(bottom.v - b.bottom) <= FL.flush_px)) return true; } return false; };
const inItsRow = (el, b) => {
  const up = el.parentElement, others = (kids.get(up) || []).filter((o) => { const ob = info.get(o).b; return o !== el && Math.min(b.bottom, ob.bottom) > Math.max(b.top, ob.top) + 1; });
  if (others.some((o) => o.matches(MEDIA) && info.get(o).b.height >= b.height)) return true;
  const full = (r) => r.height >= up.getBoundingClientRect().height - 2 * FL.flush_px;
  return full(b) && others.some((o) => { const ob = info.get(o).b; return (box.has(up) || (full(ob) && !o.matches(PRESSED))) && (ob.right <= b.left + 1 || ob.left >= b.right - 1); });
};
const squareAt = (el, side) => {
  const corners = box.get(el)?.c.map((k) => k.px);
  if (!corners) return false;
  const [tl, tr, br, bl] = corners, [here, there] = side === "left" ? [[tl, bl], [tr, br]] : [[tr, br], [tl, bl]];
  return here.every((v) => !v) && there.some((v) => v);
};
const spansPane = (el, b, pane) => {
  for (let p = el.parentElement; p; p = p.parentElement) {
    if ((p === pane || /auto|scroll/.test(getComputedStyle(p).overflowY)) && b.width >= FL.wide_share * p.clientWidth) return true;
    if (p === pane) return false;
  }
  return false;
};
for (const el of drawnButtons) {
  const { b } = info.get(el), up = el.parentElement;
  if (!inFlow(el) || el.closest(OWN_EDGES) || filled(el, b) || inItsRow(el, b)) continue;
  flushAt({ left: b.left, right: b.right }, up, (side, gap, owner, pane) => {
    if (joined(b, side, wordless(el) ? FL.tile_gap : 1) || squareAt(el, side) || onRule(el, b) || spansPane(el, b, pane) || b.height >= info.get(pane).b.height - 2 * FL.flush_px) return;
    tell(el)(side, gap, owner, pane);
  });
}

const besideStart = (el, b, rtl) => kids.get(el.parentElement).some((o) => { const ob = info.get(o).b; return o !== el && (rtl ? ob.left >= b.right - 1 : ob.right <= b.left + 1) && Math.min(b.bottom, ob.bottom) > Math.max(b.top, ob.top) + 1; });
const blank = (el) => el.matches("div,span") && !el.firstElementChild && !hasText(el) && !box.has(el);
const underBar = (bar, b, rtl) => {
  for (let n = bar; kids.has(n.parentElement) && !besideStart(n, b, rtl); n = n.parentElement) {
    if (n !== bar && box.has(n)) return null;
    const row = kids.get(n.parentElement);
    const next = row.slice(row.indexOf(n) + 1).find((o) => info.get(o).b.top >= b.bottom - 1 && !blank(o));
    if (next) return next;
    if (n.parentElement.matches("body,main,[role=main]")) return null;
  }
  return null;
};
const frameIn = (el, start) => { for (let n = el; n && inFlow(n) && !hasText(n); n = kids.get(n)[0]) { if (autoSide(n, start)) return null; if (Object.keys(lineAt(n)).length === 4) return roomy(n) ? n : null; } return null; };
const innerSpan = (el) => {
  const s = getComputedStyle(el), r = el.getBoundingClientRect(), inset = (side) => (parseFloat(s[`border${side}Width`]) || 0) + (parseFloat(s[`padding${side}`]) || 0);
  return { left: r.left + inset("Left"), right: r.right - inset("Right") };
};
const centred = (r, span) => Math.abs(r.left + r.right - span.left - span.right) <= 2 * FL.flush_px;
for (const bar of els) {
  if (!bar.matches("[role=tablist]:not([aria-orientation=vertical])") || !inFlow(bar) || bar.scrollWidth > bar.clientWidth + 1) continue;
  const { s, b } = info.get(bar), tabs = [...bar.querySelectorAll("[role=tab]")].filter((t) => info.has(t)).sort((x, y) => info.get(x).b.left - info.get(y).b.left);
  const rtl = s.direction === "rtl", start = rtl ? "right" : "left", end = rtl ? "left" : "right";
  if (tabs.length < 2 || autoSide(bar, start) || /center|end|right|space/.test(s.justifyContent)) continue;
  const next = underBar(bar, b, rtl), frame = next && frameIn(next, start);
  if (!frame) continue;
  const fb = info.get(frame).b, ends = [tabs[0], tabs[tabs.length - 1]], [lead, trail] = rtl ? [ends[1], ends[0]] : ends;
  const first = info.get(ends[0]).b, last = info.get(ends[1]).b, away = fb.top - b.bottom;
  const rows = [info.get(next).b, innerSpan(next.parentElement)], run = { left: first.left, right: last.right };
  if (away < FL.flush_px || away > FL.bar_gap || last.top >= first.bottom || Math.abs(info.get(trail).b[end] - fb[end]) <= FL.flush_px) continue;
  if (centred(run, fb) || rows.some((row) => centred(run, row) || Math.abs(run[end] - row[end]) <= FL.flush_px || (fb.left - row.left > FL.flush_px && centred(fb, row)))) continue;
  const edges = [box.has(bar) ? b[start] : null, info.get(lead).b[start], firstTextOf(lead)?.[start]].filter((v) => v != null);
  const pad = (parseFloat(info.get(frame).s[rtl ? "borderRightWidth" : "borderLeftWidth"]) || 0) + (parseFloat(info.get(frame).s[rtl ? "paddingRight" : "paddingLeft"]) || 0);
  const lines = [fb[start], fb[start] + (rtl ? -pad : pad), firstTextOf(frame)?.[start]].filter((v) => v !== undefined);
  for (let n = kids.get(frame)[0]; n; n = kids.get(n)[0]) lines.push(info.get(n).b[start]);
  if (edges.some((v) => lines.some((x) => Math.abs(v - x) <= FL.flush_px))) continue;
  report({ rule: "tab-bar-edge", at: gist(bar), selector: pathOf(bar), frame: gist(frame), frame_selector: pathOf(frame), bar_edges: edges.map(px1), frame_edges: [...new Set(lines.map(px1))], limit: FL.flush_px });
}
}
"""


def flush_script() -> str:
    """The edge rules of a page, after the shared element pass."""
    return FLUSH_JS.replace("FLUSH_JSON", json.dumps(FLUSH_LIMITS))
