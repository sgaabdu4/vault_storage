"""Page script text for the alignment rules of `browser measure`: shared edges, column starts, baselines, list headers, leads, stacked cards, cut labels, the type scale and corner stripes. It reads the shared element pass of ui_shape."""

import json

ALIGNMENT_LIMITS = {
    "edge_seen": 2,
    "edge_max": 16,
    "column_px": 1,
    "baseline_px": 1,
    "lead_px": 2,
    "lead_max": 96,
    "stripe_px": 3,
    "type_sizes": 9,
    "desktop_px": 1024,
    "card_px": 60,
    "line_rows": 80,
}
ALIGNMENT_RULES = {
    "near-edge": "Alignment",
    "column-edge": "Alignment",
    "cell-baseline": "Alignment",
    "list-header-edge": "Alignment",
    "leading-align": "Alignment",
    "stacked-card-edges": "Alignment",
    "same-style-facts": "Craft",
    "type-scale": "Craft",
    "corner-stripe": "Craft",
    "cut-label": "Widths",
}
ALIGNMENT_JS = r"""{
const AL = ALIGN_JSON;
const round = (v) => Math.round(v);
const cutAlign = (s) => /center|right|end/.test(s.textAlign);
const CELLS = "td,th,[role=cell],[role=gridcell],[role=columnheader],[role=rowheader]";
const CONTROLISH = "button,select,input,[role=button]";
const overlapY = (a, z) => Math.min(a.bottom, z.bottom) - Math.max(a.top, z.top);
const overlapX = (a, z) => Math.min(a.right, z.right) - Math.max(a.left, z.left);
const fonts = new Map();
let canvas = null;
const fontOf = (s) => {
  const font = `${s.fontStyle} ${s.fontWeight} ${s.fontSize} ${s.fontFamily}`;
  if (!fonts.has(font)) {
    canvas = canvas || document.createElement("canvas").getContext("2d");
    canvas.font = font;
    const m = canvas.measureText("Hx");
    fonts.set(font, { ascent: m.fontBoundingBoxAscent, cap: m.actualBoundingBoxAscent });
  }
  return fonts.get(font);
};
const lineHeightOf = (s) => parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.2;

const CELL_TAGS = new Set(["TD", "TH"]);
const isCell = (el) => CELL_TAGS.has(el.tagName) || (el.hasAttribute("role") && el.matches(CELLS));
const LIST_TAGS = new Set(["UL", "OL"]);
const cellOf = new Map(), nest = new Map();
for (const el of els) {
  const p = el.parentElement;
  cellOf.set(el, isCell(el) ? el : (p && cellOf.get(p)) || null);
  const up = (p && nest.get(p)) || 0;
  const li = Math.min(7, (up & 7) + (el.tagName === "LI" ? 1 : 0));
  const lists = Math.min(7, ((up >> 3) & 7) + (LIST_TAGS.has(el.tagName) ? 1 : 0));
  const tree = up >> 6 || (el.hasAttribute("aria-level") || el.getAttribute("role") === "tree" ? 1 : 0);
  nest.set(el, li | (lists << 3) | (tree << 6));
}
const nested = (el) => { const n = nest.get(el); return (n & 7) > 1 || ((n >> 3) & 7) > 1 || n >> 6 > 0; };
const blockOf = (el) => { let p = el; while (p && inlineOf(p)) p = p.parentElement; return p; };
const startsItsBlock = (el) => {
  const cell = cellOf.get(el);
  const owner = cell && cell !== el ? cell : inlineOf(el) ? blockOf(el.parentElement || el) : null;
  if (!owner || owner === document.body || !info.has(owner)) return true;
  const first = firstTextOf(owner), mine = firstTextOf(el);
  return !!first && !!mine && first.el === mine.el;
};
const FIELDS = new Set(["INPUT", "SELECT", "TEXTAREA"]);
const FLOWS = new Set(["block", "table-cell", "list-item"]);
const textStart = (el, s, b) => {
  if (!FLOWS.has(s.display) || s.direction !== "ltr" || s.float !== "none" || s.listStylePosition === "inside") return firstTextOf(el);
  const top = b.top + (parseFloat(s.borderTopWidth) || 0) + (parseFloat(s.paddingTop) || 0);
  const left = b.left + (parseFloat(s.borderLeftWidth) || 0) + (parseFloat(s.paddingLeft) || 0) + (parseFloat(s.textIndent) || 0);
  return { left, right: b.right - (parseFloat(s.borderRightWidth) || 0) - (parseFloat(s.paddingRight) || 0), top, bottom: top + Math.min(lineHeightOf(s), b.height) };
};
const ICONS = "svg,img,picture,canvas,[role=img]";
const leadPart = memo((el) => (el.matches(ICONS) || box.has(el) ? el : (kids.get(el) || NONE).reduce((got, k) => got || leadPart(k), null)));
const labelStart = (owner, t) => {
  let left = t.left, block = t;
  for (let h = t.el; h; h = h === owner ? null : h.parentElement) {
    for (const k of kids.get(h) || NONE) {
      const part = (k.matches(ICONS) || !firstTextOf(k)) && !/absolute|fixed/.test(info.get(k).s.position) ? leadPart(k) : null;
      if (!part) continue;
      const pb = info.get(part).b;
      if (pb.right <= t.left + 1 && pb.bottom > block.top && pb.top < block.bottom && pb.width <= AL.lead_max && pb.height <= AL.lead_max) left = Math.min(left, pb.left);
    }
    if (info.has(h)) block = info.get(h).b;
  }
  return left;
};
const itemsIn = new Map();
const addItem = (c, item) => { if (!itemsIn.has(c)) itemsIn.set(c, []); itemsIn.get(c).push(item); };
const widthOf = (c) => (info.get(c) || { b: { width: innerWidth } }).b.width;
const inFront = (el, first) => [...el.querySelectorAll("*")].some((d) => {
  const at = info.get(d);
  return !!at && at.b.width > 0 && at.b.left < first.left - 1 && (box.has(d) || !d.contains(first.el));
});
const lineLead = (el, first) => [...el.querySelectorAll("*")].find((d) => {
  const at = info.get(d);
  return !!at && (box.has(d) || d.matches(ICONS)) && at.b.width > 0 && at.b.left < first.left - 1 && at.b.top < first.bottom && at.b.bottom > first.top && !/absolute|fixed/.test(at.s.position);
});
const inButton = new Set();
for (const el of els) {
  const { s, b } = info.get(el);
  const c = cont.get(el);
  const blockButton = !box.has(el) && (el.tagName === "BUTTON" || el.getAttribute("role") === "button") && b.width >= widthOf(c) / 2;
  const under = inButton.has(shownUp.get(el));
  if (under || blockButton) inButton.add(el);
  if (under || s.position === "absolute" || s.position === "fixed") continue;
  const isBox = box.has(el) || blockButton;
  const t = !isBox && hasText(el) && !cutAlign(s) ? textStart(el, s, b) : null;
  if (!isBox && !t) continue;
  if (nested(el)) continue;
  if (t) {
    if (!startsItsBlock(el)) continue;
    addItem(c, { el, kind: "text", left: t.left, right: t.right, top: t.top, bottom: t.bottom });
    continue;
  }
  const field = FIELDS.has(el.tagName) ? b.left + (parseFloat(s.borderLeftWidth) || 0) + (parseFloat(s.paddingLeft) || 0) : null;
  const first = field === null ? firstTextOf(el) : null;
  const lead = blockButton ? (first && lineLead(el, first)) || kids.get(el).find((k) => info.get(k).b.width > 0) : null;
  const textLed = blockButton && !!first && !inFront(el, first);
  const left = textLed ? first.left : blockButton ? Math.min(lead ? info.get(lead).b.left : Infinity, first ? first.left : Infinity, b.right) : b.left;
  addItem(c, { el, kind: "box", left, right: b.right, top: b.top, bottom: b.bottom, field, first, textLed, paintLed: !!lead && box.has(lead), bleed: !blockButton && fullBleed(el) });
}
const lookOf = memo((el) => { const s = info.get(el).s; return el.tagName + "|" + s.borderLeft + "|" + s.borderTopLeftRadius + "|" + s.boxShadow; });
const SCREEN_PX = innerHeight;
const sectionOf = memo((el) => el.parentElement && el.parentElement.closest("section,article,[role=region]"));
const seenTogether = (a, z) => Math.max(a.top, z.top) - Math.min(a.bottom, z.bottom) <= SCREEN_PX || (sectionOf(a.el) !== null && sectionOf(a.el) === sectionOf(z.el));
const pairsWith = (rep, entry, group) => seenTogether(rep, entry)
  && !(group === "text" && Math.abs(rep.box - entry.box) < AL.edge_seen && lookOf(rep.el) !== lookOf(entry.el))
  && !rep.el.contains(entry.el) && !entry.el.contains(rep.el);
const firstOf = (list, ok) => { let lo = 0, hi = list.length; while (lo < hi) { const mid = (lo + hi) >> 1; if (ok(list[mid])) hi = mid; else lo = mid + 1; } return lo; };
const SCAN_MISSES = 16;
const pairStep = (entry, rep, group) => {
  if (!pairsWith(rep, entry, group)) return 1;
  const off = entry.v - rep.base;
  if (off < AL.edge_seen) {
    if (entry.told === null) { entry.base = rep.base; entry.told = rep.told || (rep.told = new Map()); }
    return 0;
  }
  if (off >= AL.edge_max) return 0;
  const told = entry.told || (entry.told = new Map()), last = told.get(rep.base);
  if (!last || !seenTogether(last, entry)) { told.set(rep.base, entry); report({ rule: "near-edge", group, edges: [round(rep.base), round(entry.v)], at: gist(entry.el), selector: selectorOf(entry.el), with: gist(rep.el), with_selector: selectorOf(rep.el), limit: [AL.edge_seen, AL.edge_max] }); }
  return 2;
};
const LISTS = [], SPOTS = [];
const seekTo = (cut) => { for (let k = 0; k < LISTS.length; k++) SPOTS[k] = Math.min(SPOTS[k], firstOf(LISTS[k], (c) => c.at >= cut) - 1); };
const addList = (list) => { if (list && list.length) { LISTS.push(list); SPOTS.push(list.length - 1); } };
const indexUpTo = (ix, entries, at) => {
  for (; ix.done < at; ix.done++) {
    const c = entries[ix.done], h = c.bottom - c.top, s = sectionOf(c.el);
    if (h > SCREEN_PX) ix.tall.push(c);
    else {
      if (h > ix.reach) ix.reach = h;
      const b = Math.floor(c.top / SCREEN_PX);
      if (!ix.buckets.has(b)) ix.buckets.set(b, []);
      ix.buckets.get(b).push(c);
    }
    if (s) { if (!ix.sections.has(s)) ix.sections.set(s, []); ix.sections.get(s).push(c); }
  }
};
const viaIndex = (ix, entries, entry, group, lo, hi, below) => {
  indexUpTo(ix, entries, entry.at);
  LISTS.length = 0; SPOTS.length = 0;
  for (let b = Math.floor((entry.top - SCREEN_PX - ix.reach) / SCREEN_PX), end = Math.floor((entry.bottom + SCREEN_PX) / SCREEN_PX); b <= end; b++) addList(ix.buckets.get(b));
  addList(ix.tall);
  const s = sectionOf(entry.el);
  if (s) addList(ix.sections.get(s));
  let anchored = entry.told !== null, seen = null;
  const cut = anchored ? Math.min(hi, below) : hi;
  if (cut < entry.at) seekTo(cut);
  for (;;) {
    let best = -1, bestAt = lo - 1;
    for (let k = 0; k < LISTS.length; k++) { const j = SPOTS[k]; if (j >= 0 && LISTS[k][j].at > bestAt) { best = k; bestAt = LISTS[k][j].at; } }
    if (best < 0) return;
    const c = LISTS[best][SPOTS[best]--];
    if (c === seen || (anchored && c.at >= below)) continue;
    seen = c;
    if (pairStep(entry, c, group) === 2) return;
    if (!anchored && entry.told !== null) { anchored = true; seekTo(below); }
  }
};
const edgePairs = (entries, group) => {
  if (entries.length < 2) return;
  entries.sort((a, z) => a.v - z.v);
  for (let at = 0; at < entries.length; at++) { const entry = entries[at]; entry.at = at; entry.base = entry.v; entry.told = null; }
  let ix = null, below = 0, lowest = 0;
  for (const entry of entries) {
    while (entries[below].v <= entry.v - AL.edge_seen) below++;
    while (entry.v - entries[lowest].v >= AL.edge_max) lowest++;
    if (ix !== null) { viaIndex(ix, entries, entry, group, lowest, entry.at, below); continue; }
    let i = entry.at - 1, misses = 0, step = 0;
    for (; i >= lowest; i--) {
      if (entry.told !== null && i >= below) { i = below; continue; }
      step = pairStep(entry, entries[i], group);
      if (step === 2 || (step === 1 && ++misses > SCAN_MISSES)) break;
    }
    if (step === 1 && misses > SCAN_MISSES) {
      ix = { buckets: new Map(), tall: [], sections: new Map(), reach: 0, done: 0 };
      viaIndex(ix, entries, entry, group, lowest, i, below);
    }
  }
};
for (const items of itemsIn.values()) {
  if (items.length < 2) continue;
  items.sort((a, z) => a.left - z.left);
  const starts = items.filter((it, i) => {
    for (let j = 0; j < i; j++) if (items[j].right <= it.left && overlapY(items[j], it) > 0.5) return false;
    return true;
  });
  const lefts = [], inners = [];
  for (const it of starts) {
    if (it.kind === "text") {
      if (!centredText(it.el)) lefts.push({ v: it.left, el: it.el, top: it.top, bottom: it.bottom });
      continue;
    }
    if (!it.bleed && !it.textLed) (it.paintLed ? inners : lefts).push({ v: it.left, el: it.el, top: it.top, bottom: it.bottom, box: it.left });
    const v = it.field !== null ? it.field : it.first && !cutAlign(it.first.s) && !textCentredIn(it.el, it.first) ? labelStart(it.el, it.first) : null;
    if (v !== null && it.bleed && it.field === null && v < it.first.left) lefts.push({ v, el: it.el, top: it.top, bottom: it.bottom });
    else if (v !== null) inners.push({ v, el: it.el, top: it.top, bottom: it.bottom, box: it.left });
  }
  edgePairs(lefts, "box");
  edgePairs(inners, "text");
}

for (const el of els) {
  if (lineRows.length >= AL.line_rows || !(/^(inline-)?(flex|grid)$/.test(info.get(el).s.display) || el.tagName === "TR" || el.getAttribute("role") === "row")) continue;
  const items = (kids.get(el) || NONE).map((k) => ({ k, t: firstTextOf(k) })).filter((x) => x.t).sort((a, z) => a.t.top - z.t.top);
  let group = [], bottom = -Infinity;
  const flush = () => {
    if (group.length > 1) for (const { k, t } of group) if (lineRows.length < AL.line_rows) lineRows.push({ at: gist(k), base: px1(t.top + fontOf(t.s).ascent), top: px1(t.top), bottom: px1(t.bottom), group: gist(el) });
    group = [];
  };
  for (const it of items) {
    if (group.length && it.t.top >= bottom - 0.5) { flush(); bottom = -Infinity; }
    group.push(it);
    bottom = Math.max(bottom, it.t.bottom);
  }
  flush();
}

const tables = [...document.querySelectorAll("table,[role=grid]")].filter((t) => info.has(t));
for (const table of tables) {
  const rows = [...table.querySelectorAll("tr,[role=row]")].filter((r) => info.has(r) && r.closest("table,[role=grid]") === table);
  const columns = new Map();
  for (const row of rows) {
    const cells = [...row.children].filter((c) => info.has(c) && c.matches(CELLS));
    const lines = [];
    cells.forEach((cell, i) => {
      const t = firstTextOf(cell);
      if (!t) { noteSkip(cell, "table-cell: no text"); return; }
      const align = cutAlign(t.s) ? (/center/.test(t.s.textAlign) ? "center" : "end") : "start";
      if (align !== "center") {
        if (!columns.has(i + 1)) columns.set(i + 1, []);
        columns.get(i + 1).push({ cell, t, align, v: align === "end" ? t.right : t.left });
      } else noteSkip(cell, "column-edge: centred text");
      if (t.el.closest(CONTROLISH)) { if (cells.length > 1) noteSkip(cell, "cell-baseline: cell starts with a control"); return; }
      const cb = info.get(cell).b;
      let line = lines.find((l) => overlapY(l, cb) > 0);
      if (!line) lines.push((line = { top: cb.top, bottom: cb.bottom, baselines: [] }));
      line.baselines.push(t.top + fontOf(t.s).ascent);
    });
    for (const line of lines) {
      const { baselines } = line;
      const off = baselines.length > 1 ? Math.max(...baselines) - Math.min(...baselines) : 0;
      if (off > AL.baseline_px) {
        const at = gist(row);
        report(() => {
          let loB = Infinity, hiB = -Infinity, loCell = null, hiCell = null;
          for (const cell of cells) {
            const t = firstTextOf(cell);
            if (!t || t.el.closest(CONTROLISH) || lines.find((l) => overlapY(l, info.get(cell).b) > 0) !== line) continue;
            const bVal = t.top + fontOf(t.s).ascent;
            if (bVal < loB) { loB = bVal; loCell = cell; }
            if (bVal > hiB) { hiB = bVal; hiCell = cell; }
          }
          const [loP, hiP] = pairPx(loB, hiB, AL.baseline_px);
          return { rule: "cell-baseline", at, elements: [gist(loCell), gist(hiCell)], selectors: [pathOf(loCell), pathOf(hiCell)], baselines: [loP, hiP], off: Number((hiP - loP).toFixed(2)), limit: AL.baseline_px };
        }, { rule: "cell-baseline", at, off: Math.round(off * 10) / 10 });
      }
    }
  }
  const offColumn = (entries) => new Set(entries.map((e) => e.align)).size > 1 || Math.max(...entries.map((e) => e.v)) - Math.min(...entries.map((e) => e.v)) > AL.column_px;
  for (const [column, all] of columns) {
    if (!offColumn(all)) continue;
    const entries = [];
    for (const e of all) {
      if (textCentredIn(e.cell, e.t)) noteSkip(e.cell, "column-edge: centred text");
      else entries.push(e);
    }
    if (!entries.length || !offColumn(entries)) continue;
    const edges = [...new Set(entries.map((e) => round(e.v)))].sort((a, z) => a - z);
    const at = gist(entries[0].cell);
    report(() => {
      let lo = entries[0], hi = entries[0];
      for (const e of entries) { if (e.v < lo.v) lo = e; if (e.v > hi.v) hi = e; }
      if (hi.v - lo.v <= AL.column_px) hi = entries.find((e) => e.align !== lo.align);
      const values = hi.v - lo.v > AL.column_px ? pairPx(lo.v, hi.v, AL.column_px) : [round(lo.v), round(hi.v)];
      return { rule: "column-edge", at, elements: [gist(lo.cell), gist(hi.cell)], selectors: [pathOf(lo.cell), pathOf(hi.cell)], column, edges, values, ...(lo.align !== hi.align ? { aligns: [lo.align, hi.align] } : {}), limit: AL.column_px };
    }, { rule: "column-edge", at, column, edges });
  }
}

const sameLine = (list) => list.every((it) => overlapY(it.t, list[0].t) > 0);
const headerOf = (h) => {
  const all = (kids.get(h) || []).map((c) => ({ c, t: firstTextOf(c) })).filter((it) => it.t && !it.t.el.closest(CONTROLISH));
  if (all.some((it) => it.t.el.closest("h1,h2,h3,h4,h5,h6,[role=heading]") || (box.has(it.c) && box.get(it.c).c !== SQUARE))) return null;
  const plain = all.filter((it) => !it.t.el.closest("a[href],[role=link]"));
  const items = plain.length && plain.length < all.length ? plain : all;
  const oneLine = items.every(({ c, t }) => info.get(c).b.height <= lineHeightOf(t.s) * 1.5 + (parseFloat(info.get(c).s.paddingTop) || 0) + (parseFloat(info.get(c).s.paddingBottom) || 0));
  return items.length > 1 && oneLine && sameLine(items) ? items : null;
};
const END = /right|end/;
const sign = (el) => el.tagName + ":" + kids.get(el).map((c) => c.tagName).join(",");
const headerOver = (h, row) => {
  const items = headerOf(h);
  if (!items) return null;
  const matches = items.map(({ c, t }) => {
    const match = kids.get(row).find((rc) => info.get(rc).b.left <= t.left + LIMITS.edge_min && info.get(rc).b.right > t.left + LIMITS.edge_min);
    if (!match) return null;
    const hb = info.get(c).b, rb = info.get(match).b, shared = overlapX(hb, rb) * 2;
    return shared > hb.width && shared > rb.width ? match : null;
  });
  return matches.includes(null) || new Set(matches).size < matches.length ? null : { items, matches };
};
for (const group of repeated) {
  const list = group[0].parentElement;
  if (!list || group[0].closest("table,[role=grid]")) continue;
  const around = kids.get(list.parentElement || document.body) || [];
  const index = around.indexOf(list);
  const before = index > 0 ? around[index - 1] : null;
  const first = (kids.get(list) || [])[0];
  let found = before && headerOver(before, group[0]);
  if (!found && first && first !== group[0]) found = headerOver(first, group[0]);
  if (!found && group.length > 2 && sign(group[0]) !== sign(group[1])) found = headerOver(group[0], group[1]);
  if (!found) continue;
  const { items, matches } = found;
  for (const [i, { c, t }] of items.entries()) {
    const match = matches[i];
    const text = firstTextOf(match);
    if (!text || text.el.closest(CONTROLISH)) { noteSkip(match, text ? "list-header-edge: cell starts with a control" : "list-header-edge: empty cell"); continue; }
    const end = END.test(t.s.textAlign) && END.test(text.s.textAlign);
    const head = end ? t.right : t.left;
    if (Math.abs(head - (end ? text.right : text.left)) <= LIMITS.scale_px) continue;
    const row = end ? text.right : textCentredIn(match, text) ? info.get(match).b.left : text.left;
    if (Math.abs(head - row) > LIMITS.scale_px) {
      const at = gist(c);
      report(() => {
        const [hVal, rVal] = pairPx(head, row, LIMITS.scale_px);
        return { rule: "list-header-edge", at, selector: pathOf(c), with: gist(match), with_selector: pathOf(match), header: hVal, row: rVal, limit: LIMITS.scale_px };
      }, { rule: "list-header-edge", at, header: round(head), row: round(row) });
    }
  }
}

const MEDIA = new Set(["IMG", "SVG", "VIDEO", "CANVAS", "PICTURE"]);
for (const [parent, own] of kids) {
  if (own.length < 2 || parent === document.body) continue;
  const ps = info.get(parent).s;
  if (!/flex/.test(ps.display) || !ps.flexDirection.startsWith("row")) continue;
  const lead = own[0], block = own[1];
  const lb = info.get(lead).b, bb = info.get(block).b;
  const isMedia = MEDIA.has(lead.tagName.toUpperCase()) || lead.getAttribute("role") === "img" || (box.has(lead) && !firstTextOf(lead));
  if (!isMedia || lb.width > AL.lead_max || lb.height > AL.lead_max) continue;
  const t = firstTextOf(block);
  if (!t) continue;
  const lh = lineHeightOf(t.s);
  if (bb.height < lh * 1.8) continue;
  const font = fontOf(t.s);
  const lineTop = t.top - (lh - (t.bottom - t.top)) / 2;
  const reach = [lineTop, t.top + font.ascent - font.cap];
  const centre = (lb.top + lb.bottom) / 2;
  const meets = reach.some((y) => Math.abs(lb.top - y) <= AL.lead_px)
    || Math.abs(centre - (lineTop + lh / 2)) <= AL.lead_px
    || Math.abs(centre - (bb.top + bb.bottom) / 2) <= AL.lead_px
    || Math.abs(lb.bottom - (t.top + font.ascent)) <= AL.lead_px;
  if (!meets) {
    const at = gist(block), leadAt = gist(lead);
    report(() => {
      const [leadTop, lineT] = pairPx(lb.top, lineTop, AL.lead_px);
      return { rule: "leading-align", at, selector: pathOf(block), lead: leadAt, lead_selector: pathOf(lead), top: Number((leadTop - lineT).toFixed(2)), values: [leadTop, lineT], limit: AL.lead_px };
    }, { rule: "leading-align", at, lead: leadAt, top: round(lb.top - lineTop) });
  }
}

if (innerWidth >= AL.desktop_px) {
  for (const el of els) {
    const s = info.get(el).s;
    if (s.textOverflow !== "ellipsis" || el.scrollWidth <= el.clientWidth + 1) continue;
    if (el.closest("nav,aside,[role=navigation]") && el.closest("a,button,[role=button],[role=link],[role=tab],[role=menuitem]")) report({ rule: "cut-label", at: gist(el) });
  }
}

const sizes = new Set();
for (const el of els) if (hasText(el) && visible(el)) sizes.add(px1(parseFloat(info.get(el).s.fontSize)));
if (sizes.size >= AL.type_sizes) report({ rule: "type-scale", count: sizes.size, sizes: [...sizes].sort((a, z) => a - z) });

const SIDE_KEYS = ["Top", "Right", "Bottom", "Left"];
for (const [el, e] of box) {
  if (e.c === SQUARE) continue;
  const s = info.get(el).s;
  const widths = SIDE_KEYS.map((side) => (s["border" + side + "Style"] === "none" ? 0 : parseFloat(s["border" + side + "Width"]) || 0));
  const thick = widths.filter((w) => w >= AL.stripe_px);
  const radius = Math.max(...e.c.map((k) => k.px));
  if (thick.length === 1 && widths.filter((w) => w < LIMITS.scale_px).length === 3 && radius > 0) {
    report({ rule: "corner-stripe", at: gist(el), side: SIDE_KEYS[widths.indexOf(thick[0])].toLowerCase(), width: round(thick[0]), radius });
  }
}

const PAGE_MARKS = "nav,aside,main,[role=banner],[role=contentinfo],[role=navigation],[role=complementary],[role=main]";
const pageMark = (el) => el.matches(PAGE_MARKS) || ((el.tagName === "HEADER" || el.tagName === "FOOTER") && !el.parentElement.closest("article,aside,main,nav,section"));
let contentBoxes = null;
const contentBetween = (a, z) => {
  contentBoxes = contentBoxes || els.filter((el) => (hasText(el) || el.matches(ICONS)) && visible(el)).map((el) => info.get(el).b);
  const left = Math.min(a.left, z.left), right = Math.max(a.right, z.right);
  return contentBoxes.some((b) => b.top >= a.bottom - 1 && b.bottom <= z.top + 1 && b.right > left && b.left < right);
};
const stackedTogether = (a, z) => a.el.parentElement === z.el.parentElement || (z.top - a.bottom <= SCREEN_PX && !contentBetween(a, z));
const cardsIn = new Map();
for (const [el, e] of box) {
  if (e.b.height < AL.card_px) continue;
  const s = info.get(el).s;
  if (s.display.startsWith("inline") || FIELDS.has(el.tagName) || el.tagName === "BUTTON") continue;
  const up = el.parentElement && info.get(el.parentElement);
  const filled = opaque(s.backgroundColor) && (!up || s.backgroundColor !== up.s.backgroundColor);
  if (!filled && s.boxShadow === "none" && !SIDE_KEYS.every((side) => s["border" + side + "Style"] !== "none" && parseFloat(s["border" + side + "Width"]) >= 1 && opaque(s["border" + side + "Color"]))) continue;
  if ((e.c !== SQUARE && e.c.every((k) => k.clamped)) || (!kids.get(el).length && !hasText(el)) || pageMark(el)) continue;
  const c = cont.get(el);
  if (!cardsIn.has(c)) cardsIn.set(c, []);
  cardsIn.get(c).push({ el, ...e.b.toJSON(), placed: [el, el.parentElement].some((x) => info.has(x) && /absolute|fixed/.test(info.get(x).s.position)), bar: s.position === "sticky" || s.position === "fixed" || el.getAttribute("role") === "tablist" || fullBleed(el) });
}
const besideIn = new Map();
for (const cards of cardsIn.values()) {
  if (cards.length < 2) continue;
  if (cards.length > 200) { for (const card of cards) noteSkip(card.el, "stacked-card-edges: over 200 cards in container"); continue; }
  const besideSibling = (a) => {
    const p = a.el.parentElement;
    if (!besideIn.has(p)) {
      const row = [...p.children].filter((k) => info.has(k)).map((k) => ({ k, b: info.get(k).b })).sort((x, y) => x.b.top - y.b.top), beside = new Set();
      for (let i = 0; i < row.length; i++) for (let j = i + 1; j < row.length && row[j].b.top < row[i].b.bottom - LIMITS.scale_px; j++) if (overlapX(row[i].b, row[j].b) <= 0) beside.add(row[i].k).add(row[j].k);
      besideIn.set(p, beside);
    }
    return besideIn.get(p).has(a.el);
  };
  const alone = cards.filter((a) => !besideSibling(a) && !cards.some((z) => z !== a && overlapY(a, z) > LIMITS.scale_px)).sort((a, z) => a.top - z.top);
  for (let i = 1; i < alone.length; i++) {
    const a = alone[i - 1], z = alone[i];
    if (a.bar || z.bar || overlapX(a, z) <= LIMITS.scale_px) continue;
    const left = Math.abs(a.left - z.left), right = Math.abs(a.right - z.right);
    const centred = a.placed && z.placed && Math.abs(left - right) <= AL.edge_seen && (a.left - z.left) * (a.right - z.right) < 0;
    if ((left > LIMITS.scale_px || right > LIMITS.scale_px) && !centred && stackedTogether(a, z)) {
      const at = gist(z.el), above = gist(a.el);
      report(() => {
        const leftEdges = left > LIMITS.scale_px ? pairPx(a.left, z.left, LIMITS.scale_px) : [round(a.left), round(z.left)];
        const rightEdges = right > LIMITS.scale_px ? pairPx(a.right, z.right, LIMITS.scale_px) : [round(a.right), round(z.right)];
        return { rule: "stacked-card-edges", at, selector: pathOf(z.el), above, above_selector: pathOf(a.el), left: Number(Math.abs(leftEdges[0] - leftEdges[1]).toFixed(2)), right: Number(Math.abs(rightEdges[0] - rightEdges[1]).toFixed(2)), left_edges: leftEdges, right_edges: rightEdges, limit: LIMITS.scale_px };
      }, { rule: "stacked-card-edges", at, above, left: round(left), right: round(right) });
    }
  }
}

const owned = new Set(repeated.flat());
const likeBuilt = (part) => cellOf.get(part) === part || (kids.get(part.parentElement) || NONE).some((o) => o !== part && o.tagName === part.tagName && sign(o) === sign(part));
const ACTIONS = "a[href],button,[role=link],[role=button]";
const ownerOf = new Map();
for (const el of els) {
  const p = el.parentElement;
  ownerOf.set(el, owned.has(el) || cellOf.get(el) === el ? el : (p && ownerOf.get(p)) || null);
}
const leaves = new Map();
for (const el of els) {
  const owner = ownerOf.get(el);
  if (!owner || !hasText(el) || !visible(el)) continue;
  const { s, b } = info.get(el);
  const t = firstTextOf(el);
  const pad = (parseFloat(s.paddingTop) || 0) + (parseFloat(s.paddingBottom) || 0);
  if (!t || b.height > lineHeightOf(s) * 1.5 + pad) continue;
  if (!leaves.has(owner)) leaves.set(owner, []);
  leaves.get(owner).push({ el, s, t });
}
for (const [owner, list] of leaves) {
  for (let i = 1; i < list.length; i++) {
    const a = list[i - 1], z = list[i];
    const stacked = z.t.top >= a.t.bottom - LIMITS.scale_px && overlapX(a.t, z.t) > 0;
    if (stacked && ["fontSize", "fontWeight", "color"].every((k) => a.s[k] === z.s[k])) {
      if (a.el.closest(ACTIONS) || z.el.closest(ACTIONS)) continue;
      if (likeBuilt(owner)) report({ rule: "same-style-facts", at: gist(owner), lines: [gist(a.el), gist(z.el)], selectors: [selectorOf(a.el), selectorOf(z.el)], size: round(parseFloat(z.s.fontSize)), weight: Number(z.s.fontWeight), color: z.s.color });
      break;
    }
  }
}
}
"""


def alignment_script() -> str:
    """The alignment rules of a page, after the shared element pass."""
    return ALIGNMENT_JS.replace("ALIGN_JSON", json.dumps(ALIGNMENT_LIMITS))
