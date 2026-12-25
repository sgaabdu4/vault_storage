"""Page script text for the page fault rules of `browser measure`: heading and action-row gaps, stuck hidden text, long lines, edge text, nested cards and broken images. It reads the shared element pass of ui_shape."""

FAULT_RULES = {
    "heading-gap": "Spacing",
    "action-row-gap": "Spacing",
    "touching-blocks": "Spacing",
    "edge-text": "Spacing",
    "stuck-hidden": "States",
    "broken-image": "States",
    "empty-busy": "States",
    "late-image": "States",
    "late-font": "States",
    "long-line": "Craft",
    "nested-card": "No clutter",
    "field-text": "Accessibility",
}
FAULTS_JS = r"""{
const HEADING = "h1,h2,h3,h4,h5,h6,[role=heading]";
const reportAt = (el, finding) => report({ ...finding, element_path: pathOf(el) });
const preview = (el) => info.get(el).s.pointerEvents === "none" || !!el.closest('[aria-hidden="true"],[role=img],[inert]');
const stacked = (el) => !/^(absolute|fixed)$/.test(info.get(el).s.position);
const sibling = (el, step) => { for (let n = el[step]; n; n = n[step]) if (info.has(n)) return stacked(n) ? n : null; return null; };
const textParts = (el) => [...el.querySelectorAll("*")].filter((t) => info.has(t) && hasText(t));
const textNodes = (el) => { const out = [], walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); for (let n = walker.nextNode(); n; n = walker.nextNode()) out.push(n); return out; };
const ownText = (el) => [...el.childNodes].filter((k) => k.nodeType === 3);
const flowText = (el) => /^(inline-)?(flex|grid)$/.test(info.get(el).s.display) ? ownText(el) : textNodes(el).filter((n) => { for (let p = n.parentElement; p && p !== el; p = p.parentElement) if (!/^(inline|contents)$/.test(getComputedStyle(p).display)) return false; return true; });
const lineBoxes = (nodes) => {
  const rows = [], range = document.createRange();
  for (const n of nodes) {
    if (!n.nodeValue.trim()) continue;
    range.selectNodeContents(n);
    for (const q of range.getClientRects()) {
      if (q.width <= 0.5) continue;
      const row = rows.find((r) => q.top < r.bottom - 1 && q.bottom > r.top + 1);
      if (row) Object.assign(row, { left: Math.min(row.left, q.left), right: Math.max(row.right, q.right), top: Math.min(row.top, q.top), bottom: Math.max(row.bottom, q.bottom) });
      else rows.push({ left: q.left, right: q.right, top: q.top, bottom: q.bottom });
    }
  }
  return rows;
};
const textSize = (el) => { const t = hasText(el) ? el : textParts(el)[0]; return t ? parseFloat(info.get(t).s.fontSize) : 0; };
const largest = (el) => Math.max(0, ...[el, ...textParts(el)].filter((t) => info.has(t) && hasText(t)).map((t) => parseFloat(info.get(t).s.fontSize)));
const grouped = (el, next) => (textParts(el).length >= 2 || lineBoxes(textNodes(el)).length >= 2) && largest(el) >= textSize(next);
for (const h of els) {
  if (!h.matches(HEADING) || !stacked(h) || preview(h)) continue;
  const up = sibling(h, "previousElementSibling"), down = sibling(h, "nextElementSibling");
  if (!up || !down || up.matches(HEADING) || down.matches(HEADING) || !grouped(up, down)) continue;
  const hb = info.get(h).b, above = hb.top - info.get(up).b.bottom, below = info.get(down).b.top - hb.bottom;
  if (above >= -1 && below >= -1 && above <= below + 0.5) report({ rule: "heading-gap", at: gist(h), above: px1(above), below: px1(below) });
}
const block = (SCALE.block || [])[0];
const lastHeading = (el) => { const t = textParts(el).pop(), h = t && t.closest(HEADING); return h && el.contains(h) ? h : null; };
const FIELDS = "input:not([type=button],[type=submit],[type=reset]),select,textarea,[role=textbox],[role=combobox],[role=searchbox]";
const TYPED = "input:not([type=checkbox],[type=radio],[type=range],[type=color],[type=file],[type=image],[type=hidden]),select,textarea";
if (innerWidth < 768) for (const el of els) if (el.matches(FIELDS) && el.matches(TYPED) && !preview(el) && parseFloat(info.get(el).s.fontSize) < 16) report({ rule: "field-text", at: gist(el), px: parseFloat(info.get(el).s.fontSize) });
const nextBlock = (el) => {
  for (let n = el; n.parentElement; n = n.parentElement) {
    for (let k = n.nextElementSibling; k; k = k.nextElementSibling) if (info.has(k)) return stacked(k) ? k : null;
    if (n.parentElement.matches("body,main,[role=main]") || !info.has(n.parentElement) || box.has(n.parentElement) || !stacked(n.parentElement)) return null;
  }
  return null;
};
const actionRow = (el) => !el.matches(FIELDS) && (el.matches(CONTROLS) || ([...el.querySelectorAll(CONTROLS)].some((c) => info.has(c) && !c.matches(FIELDS)) && !hasText(el) && !el.querySelector(HEADING) && textParts(el).every((t) => t.closest(CONTROLS))));
for (const row of els) {
  if (!actionRow(row) || !stacked(row) || preview(row)) continue;
  const up = sibling(row, "previousElementSibling"), down = nextBlock(row);
  const head = up && (up.matches(HEADING) ? up : lastHeading(up));
  if (!head || !down || down.matches(HEADING)) continue;
  const parts = [row, ...row.querySelectorAll(CONTROLS)].filter((c) => info.has(c) && c.matches(CONTROLS));
  const top = Math.min(...parts.map((c) => info.get(c).b.top)), bottom = Math.max(...parts.map((c) => info.get(c).b.bottom));
  const above = top - info.get(head).b.bottom, below = info.get(down).b.top - bottom;
  if (above < -1 || below < -1) continue;
  if (above >= below - 0.5 || (block !== undefined && below < block - 0.5)) report({ rule: "action-row-gap", at: gist(row), above: px1(above), below: px1(below), block: block ?? null });
}
const GROUPS = CONTROLS + ",[role=group],[role=radiogroup],[role=toolbar],[role=tablist],[role=menu],[role=menubar],[role=listbox]";
const draws = (s, side) => {
  const w = parseFloat(s[`border${side}Width`]) || 0;
  return s.boxShadow !== "none" || /gradient|url\(/.test(s.backgroundImage) || (s.backgroundColor !== "rgba(0, 0, 0, 0)" && opaque(s.backgroundColor)) || (w >= 1 && s[`border${side}Style`] !== "none" && opaque(s[`border${side}Color`]));
};
const drawsSide = (el, side) => draws(info.get(el).s, side);
const TABLES = "table,[role=table],[role=grid],[role=treegrid]";
const PARTS = "caption,colgroup,thead,tbody,tfoot,tr,td,th,[role=rowgroup],[role=row],[role=cell],[role=gridcell]";
const ofOneTable = (a, b) => a.matches(PARTS) && b.matches(PARTS) && !!a.closest(TABLES) && a.closest(TABLES) === b.closest(TABLES);
const VALUE_FIELDS = "input:not([type=checkbox],[type=radio],[type=range],[type=color],[type=image],[type=hidden]),select,textarea";
const TEXT_EDGED = "button,a[href],[role=button],[role=link]";
const generated = (el) => ["::before", "::after"].some((p) => !/^(none|normal)$/.test(getComputedStyle(el, p).content));
const drawnPseudos = (el, side) => ["::before", "::after"].map((p) => getComputedStyle(el, p)).filter((s) => !/^(none|normal)$/.test(s.content) && s.display !== "none" && s.visibility !== "hidden" && s.opacity !== "0" && draws(s, side));
const paintsEdge = (el, side) => drawnPseudos(el, side).some((s) => /^(absolute|fixed)$/.test(s.position) && parseFloat(s[side.toLowerCase()]) <= 0.5);
const pen = document.createElement("canvas").getContext("2d");
const inkHeight = (s) => {
  pen.font = `${s.fontStyle} ${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
  const m = pen.measureText("x");
  return m.fontBoundingBoxAscent + m.fontBoundingBoxDescent;
};
const rowsShown = (el, width) => el.matches("select") ? el.options.length : (el.value || el.placeholder).split("\n").reduce((n, line) => n + Math.max(1, Math.ceil(pen.measureText(line).width / width)), 0) * !!(el.value || el.placeholder);
const valueLine = (el, side) => {
  if (drawsSide(el, side)) return null;
  const { s, b } = info.get(el);
  const inset = (edge) => parseFloat(s[`border${edge}Width`]) + parseFloat(s[`padding${edge}`]);
  const top = b.top + inset("Top"), bottom = b.bottom - inset("Bottom"), ink = inkHeight(s);
  if (el.matches("textarea,select[multiple]")) {
    const rows = rowsShown(el, b.width - inset("Left") - inset("Right")), line = parseFloat(s.lineHeight) || ink, half = Math.max(0, line - ink) / 2;
    return rows ? [{ top: top + half, bottom: Math.min(bottom, top + rows * line - half) }] : [];
  }
  if (el.matches("input:not([type=file],[type=date],[type=time],[type=datetime-local],[type=month],[type=week],[type=button],[type=submit],[type=reset])") && !el.value && !el.placeholder) return [];
  if (el.matches("input[type=file]")) {
    const button = getComputedStyle(el, "::file-selector-button");
    const height = ["paddingTop", "paddingBottom", "borderTopWidth", "borderBottomWidth"].reduce((sum, k) => sum + parseFloat(button[k]), ink);
    return [{ top, bottom: Math.min(bottom, top + height) }];
  }
  const spare = Math.max(0, bottom - top - ink) / 2;
  return [{ top: top + spare, bottom: bottom - spare }];
};
const painted = (c, el) => {
  while (c !== el && getComputedStyle(c).display === "contents") c = c.parentElement;
  if (!c.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
  for (; c !== el; c = c.parentElement) {
    const s = getComputedStyle(c), r = c.getBoundingClientRect();
    // Text for screen readers only is clipped to nothing.
    if (s.clip !== "auto" || /inset\((50|100)%/.test(s.clipPath) || (s.overflow !== "visible" && s.display !== "contents" && (r.width <= 1 || r.height <= 1))) return false;
  }
  return true;
};
// A rect without the part that a box between its element and the control cuts off.
const uncut = (r, c, el) => {
  let { left, right, top, bottom } = r;
  for (; c !== el; c = c.parentElement) {
    const s = getComputedStyle(c);
    if (s.overflow === "visible" || /^(inline|contents)$/.test(s.display)) continue;
    const b = c.getBoundingClientRect();
    left = Math.max(left, b.left); right = Math.min(right, b.right); top = Math.max(top, b.top); bottom = Math.min(bottom, b.bottom);
  }
  return { left, right, top, bottom, width: right - left, height: bottom - top };
};
// The text, icons and drawn parts of a control that draws no edge, kept inside its box.
const content = (el, side) => {
  const rects = [], range = document.createRange(), b = info.get(el).b;
  for (const n of textNodes(el)) {
    if (!n.nodeValue.trim() || !painted(n.parentElement, el)) continue;
    range.selectNodeContents(n);
    rects.push(...[...range.getClientRects()].map((r) => uncut(r, n.parentElement, el)));
  }
  for (const c of el.querySelectorAll("*")) {
    if (c.parentElement.closest("svg") || !painted(c, el)) continue;
    if (c.matches("img,svg,video,canvas,input,select,textarea,hr") || (info.has(c) && drawsSide(c, side)) || (generated(c) && !c.textContent.trim())) rects.push(uncut(c.getBoundingClientRect(), c.parentElement, el));
  }
  // A button that shows only a drawn ::before or ::after holds it in the middle of its content box.
  if (!rects.length) for (const s of drawnPseudos(el, side)) {
    const own = info.get(el).s, inset = (edge) => parseFloat(own[`border${edge}Width`]) + parseFloat(own[`padding${edge}`]);
    const top = b.top + inset("Top"), bottom = b.bottom - inset("Bottom"), spare = Math.max(0, bottom - top - (parseFloat(s.height) || 0)) / 2;
    if (!/^(absolute|fixed)$/.test(s.position) && parseFloat(s.height) > 0) rects.push({ left: b.left, right: b.right, width: b.right - b.left, height: bottom - top - 2 * spare, top: top + spare, bottom: bottom - spare });
  }
  return rects.filter((r) => r.width > 0.5 && r.height > 0.5 && r.right > b.left && r.left < b.right && r.bottom > b.top && r.top < b.bottom)
    .map((r) => ({ top: Math.max(r.top, b.top), bottom: Math.min(r.bottom, b.bottom) }));
};
const textLines = (el, side) => {
  if (el.matches(VALUE_FIELDS)) return valueLine(el, side);
  if (!el.matches(TEXT_EDGED) || drawsSide(el, side) || paintsEdge(el, side)) return null;
  return content(el, side);
};
const hard = (el, side) => el.matches(CONTROLS + ",img,svg,video,canvas,hr") || (box.has(el) && drawsSide(el, side));
const inkEdge = (el, bottom) => {
  let edge = null;
  const side = bottom ? "Bottom" : "Top";
  for (const n of [el, ...el.querySelectorAll("*")]) {
    if (!info.has(n) || preview(n) || (n.closest("svg") !== null && n.tagName !== "svg")) continue;
    const holder = n === el ? null : n.parentElement.closest(CONTROLS);
    if (el.contains(holder) && info.has(holder)) continue;
    const lines = n.matches(CONTROLS) ? textLines(n, side) : null, firm = !!lines || hard(n, side);
    if (lines && !lines.length) continue;
    if (!firm && !hasText(n)) continue;
    const v = lines ? (bottom ? Math.max(...lines.map((r) => r.bottom)) : Math.min(...lines.map((r) => r.top))) : bottom ? info.get(n).b.bottom : info.get(n).b.top;
    if (!edge || (bottom ? v > edge.v + 0.5 : v < edge.v - 0.5) || (Math.abs(v - edge.v) <= 0.5 && firm && !edge.firm)) edge = { v, firm, el: n };
  }
  return edge;
};
const touchStep = (el) => { const steps = [...SCALE.spacing, ...SCALE.spacing_em.map((f) => f * parseFloat(info.get(el).s.fontSize))].filter((v) => v > 0); return steps.length ? Math.min(...steps) : 0; };
const square = (el) => cornerPx(info.get(el).s, info.get(el).b).every((k) => k.px === 0);
const bandWide = (el) => info.get(el).b.width >= document.documentElement.clientWidth - 1;
for (const b of els) {
  const a = sibling(b, "previousElementSibling");
  if (!a || !stacked(b) || info.get(b).s.display.startsWith("inline") || info.get(a).s.display.startsWith("inline") || preview(b) || b.parentElement.closest(GROUPS)) continue;
  if (ofOneTable(a, b) || a.matches("label,legend") || b.matches("label,legend") || (a.tagName === b.tagName && a.className === b.className && square(a) && square(b))) continue;
  const ab = info.get(a).b, bb = info.get(b).b;
  if (Math.min(ab.right, bb.right) - Math.max(ab.left, bb.left) <= 1 || bb.top < ab.bottom - 0.5) continue;
  const up = inkEdge(a, true), down = inkEdge(b, false);
  if (!up || !down || !up.firm || !down.firm || (bandWide(up.el) && bandWide(down.el))) continue;
  const ue = info.get(up.el).b, de = info.get(down.el).b;
  if (Math.min(ue.right, de.right) - Math.max(ue.left, de.left) <= 1) continue;
  const gap = down.v - up.v;
  if (gap >= -0.5 && (gap <= 0.5 || gap < touchStep(b) - 0.5)) reportAt(b, { rule: "touching-blocks", at: gist(b), above: gist(a), above_path: pathOf(a), gap: px1(gap) });
}
const measureChars = (SCALE.measure || [])[0] || 80;
const pageWidth = document.documentElement.clientWidth;
for (const el of els) {
  if (preview(el)) continue;
  const own = hasText(el) ? lineBoxes(ownText(el)) : [];
  const side = own.some((r) => Math.abs(r.left) <= 0.5) ? "left" : own.some((r) => Math.abs(r.right - pageWidth) <= 0.5) ? "right" : "";
  if (side) report({ rule: "edge-text", at: gist(el), side });
  if (!el.matches("p,li,dd,blockquote") || el.closest("table,pre,code,nav," + CONTROLS)) continue;
  const flow = flowText(el), rows = lineBoxes(flow);
  const total = rows.reduce((sum, r) => sum + r.right - r.left, 0), chars = flow.map((n) => n.nodeValue).join("").replace(/\s+/g, " ").trim().length;
  if (!total || !chars) continue;
  if (Math.max(...rows.map((r) => r.right - r.left)) * chars / total <= measureChars * 0.85) continue;
  const counts = new Map(), range = document.createRange();
  for (const n of flow) for (let i = 0; i < n.nodeValue.length; i++) {
    range.setStart(n, i);
    range.setEnd(n, i + 1);
    const q = range.getClientRects()[0], row = q && q.width > 0 && rows.find((r) => q.top < r.bottom - 1 && q.bottom > r.top + 1);
    if (row) counts.set(row, (counts.get(row) || 0) + 1);
  }
  const longest = Math.max(0, ...counts.values());
  if (longest > measureChars) reportAt(el, { rule: "long-line", at: gist(el), chars: longest, measure: measureChars });
}
const NOT_CARD = CONTROLS + ",img,svg,video,canvas,picture,pre,code,hr,[role=alert],[role=status]";
const card = memo((el) => {
  const s = info.get(el).s;
  if (el.matches(NOT_CARD) || !(edged(s) || s.boxShadow !== "none") || cornerPx(s, info.get(el).b).every((k) => k.px === 0)) return false;
  const parts = textParts(el).filter((t) => !t.closest(CONTROLS) && !preview(t));
  return parts.length >= 2 || parts.some((t) => t.closest(HEADING));
});
for (const el of els) {
  if (!card(el) || preview(el)) continue;
  let outer = el.parentElement;
  while (outer && !(info.has(outer) && card(outer))) outer = outer.parentElement;
  if (outer) reportAt(el, { rule: "nested-card", at: gist(el), outer: gist(outer) });
}
for (const img of document.images) {
  if (framed.has(img) || !img.checkVisibility()) continue;
  const src = (img.getAttribute("src") || "").trim(), set = (img.getAttribute("srcset") || "").trim();
  const empty = !src && !set && !(img.parentElement && img.parentElement.matches("picture") && img.parentElement.querySelector("source[srcset]"));
  const status = (performance.getEntriesByName(img.currentSrc)[0] || {}).responseStatus || 0;
  const failed = !empty && img.complete && img.naturalWidth === 0 && img.naturalHeight === 0 && (status >= 400 || !/^data:image\/svg|\.svg([?#]|$)/i.test(img.currentSrc || src));
  if (empty || failed) report({ rule: "broken-image", at: firstChars(hide(img.getAttribute("alt") || "img")), why: empty ? "no source" : "load failed" });
}
const main = document.querySelector("main,[role=main]") || document.body;
const named = [];
for (const c of document.querySelectorAll("[aria-controls]")) for (const id of c.getAttribute("aria-controls").split(/\s+/)) { const t = id && document.getElementById(id); if (t) named.push(t); }
const veiled = (el) => el.checkVisibility() && !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
const hiders = new Set();
for (const el of main.querySelectorAll("*")) {
  if (framed.has(el) || !hasText(el) || !veiled(el) || el.closest(CONTROLS + ",nav,dialog,[popover],[role=tooltip],[role=menu],[role=listbox]")) continue;
  const b = el.getBoundingClientRect();
  if (b.width <= 1 || b.height <= 1 || b.bottom <= 0 || b.top >= innerHeight || named.some((t) => t.contains(el))) continue;
  let hider = el;
  while (hider.parentElement && hider.parentElement !== main && veiled(hider.parentElement)) hider = hider.parentElement;
  const twin = hider.parentElement && [...hider.parentElement.children].some((k) => k !== hider && k.tagName === hider.tagName && k.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }));
  if (!twin && !hiders.has(hider)) { hiders.add(hider); report({ rule: "stuck-hidden", at: gist(hider) }); }
}
}
"""


def faults_script() -> str:
    """The page fault rules of a page, after the shared element pass."""
    return FAULTS_JS
