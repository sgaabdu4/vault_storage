"""Page script text for the list-row checks: a row that the page marks as chosen is filled whole with no divider line touching its fill, and repeated rows that open other content show a cue that they do."""

import json

ROWS = "li,[role=listitem],[role=option],[role=treeitem]"
MARKED = '[aria-pressed=true],[aria-selected=true],[aria-current]:not([aria-current=false],[aria-current=""])'
CHOSEN_ROW_JS = r"""const ROWS = ROWS_JSON;
const MARKED = MARKED_JSON;
const bgOf = (e) => getComputedStyle(e).backgroundColor;
const ownControls = new Map();
for (const c of controls) {
  const row = c.closest(ROWS);
  if (!row) continue;
  if (!ownControls.has(row)) ownControls.set(row, []);
  ownControls.get(row).push(c);
}
const actionOf = (row) => {
  const actions = (ownControls.get(row) || []).filter((c) => c.matches("button,a[href],[role=button]"));
  return actions.length === 1 ? actions[0] : null;
};
const chosen = new Map();
for (const mark of document.querySelectorAll(MARKED)) {
  const row = mark.closest(ROWS);
  if (row && !chosen.has(row) && visible(mark) && (mark === row || mark === actionOf(row))) chosen.set(row, mark);
}
const references = new Map();
const referencesOf = (row) => {
  const parent = row.parentElement;
  if (!references.has(parent)) {
    const fills = { row: new Set(), action: new Set() };
    for (const n of parent.children) {
      if (!n.matches(ROWS) || chosen.has(n) || !visible(n)) continue;
      fills.row.add(bgOf(n));
      fills.action.add(bgOf(actionOf(n) || n));
    }
    references.set(parent, fills);
  }
  return references.get(parent);
};
const drawnLine = (e) => { const s = getComputedStyle(e); return s.display !== "none" && s.visibility !== "hidden" && +s.opacity > 0; };
const edgeOf = (r, side) => {
  const s = getComputedStyle(r), w = parseFloat(s["border" + side + "Width"]);
  const b = r.getBoundingClientRect();
  if (!drawnLine(r) || !(w > 0) || s["border" + side + "Style"] === "none" || !opaque(s["border" + side + "Color"])) return null;
  return side === "Top" ? { left: b.left, right: b.right, top: b.top, bottom: b.top + w } : { left: b.left, right: b.right, top: b.bottom - w, bottom: b.bottom };
};
const ruleOf = (bar) => bar && bar.matches("hr,[role=separator]") ? edgeOf(bar, "Top") || edgeOf(bar, "Bottom") || (drawnLine(bar) && opaque(bgOf(bar)) ? bar.getBoundingClientRect() : null) : null;
const rendered = (row, side) => { let n = row[side]; while (n && getComputedStyle(n).display === "none") n = n[side]; return n; };
const within = (f, b) => b.left >= f.left - 1 && b.right <= f.right + 1 && b.top >= f.top - 1 && b.bottom <= f.bottom + 1;
for (const [row, mark] of chosen) {
  const refs = referencesOf(row);
  if (!refs.row.size) continue;
  const fills = [[row, refs.row], [actionOf(row), refs.action]]
    .filter(([e, same]) => e && opaque(bgOf(e)) && !same.has(bgOf(e)))
    .map(([e]) => e.getBoundingClientRect());
  if (!fills.length) continue;
  const own = ownControls.get(row) || [];
  const why = [];
  if (!fills.some((f) => own.every((c) => within(f, c.getBoundingClientRect())))) {
    const widest = fills.reduce((a, b) => (b.width > a.width ? b : a));
    why.push("fill misses " + name(own.find((c) => !within(widest, c.getBoundingClientRect()))));
  }
  const before = rendered(row, "previousElementSibling"), after = rendered(row, "nextElementSibling");
  const lines = [edgeOf(row, "Top"), edgeOf(row, "Bottom"), before && edgeOf(before, "Bottom"), after && edgeOf(after, "Top"), ruleOf(before), ruleOf(after)].filter(Boolean);
  if (fills.some((f) => lines.some((l) => l.left < f.right + 1 && f.left < l.right + 1 && l.top <= f.bottom + 1 && f.top <= l.bottom + 1))) why.push("divider touches the fill");
  if (why.length) found.push({ rule: "chosen-row", at: name(mark), why });
}
"""


SCROLL_BOX_JS = r"""const shortScrollBox = (el, s) => {
  if ((s.overflowY !== "auto" && s.overflowY !== "scroll") || el.scrollHeight <= el.clientHeight + 1 || el.clientHeight >= innerHeight * LIMITS.scroll_box_share) return;
  let host = el;
  for (let n = 0; n < 4 && host.children.length === 1; n++) host = host.children[0];
  if (host.tagName === "TABLE" && host.tBodies.length) host = host.tBodies[0];
  const rows = [...host.children].filter(visible);
  if (rows.length < 2 || rows.some((r) => r.tagName !== rows[0].tagName)) return;
  const row = rows[0].getBoundingClientRect().height;
  if (el.clientHeight + 1 < row) found.push({ rule: "short-scroll-box", at: name(el), height: Math.round(el.clientHeight), row: Math.round(row), viewport: [innerWidth, innerHeight] });
};
const scrollsY = (el, s) => (s.overflowY === "auto" || s.overflowY === "scroll") && el.scrollHeight > el.clientHeight + 1;
const POPUP = "textarea,pre,code,dialog,[role=dialog],[role=listbox],[role=menu],[role=combobox]";
const pageScrolls = () => {
  const root = getComputedStyle(document.documentElement).overflowY;
  return document.scrollingElement.scrollHeight > innerHeight + 1 && !/hidden|clip/.test(root === "visible" ? getComputedStyle(document.body).overflowY : root);
};
const scrollsX = (el, s) => (s.overflowX === "auto" || s.overflowX === "scroll") && el.scrollWidth > el.clientWidth + 1;
const nestedOn = (el, scrolls, axis) => {
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) if (scrolls(p, getComputedStyle(p))) return found.push({ rule: "nested-scroll", at: name(el), outer: name(p), axis, viewport: [innerWidth, innerHeight] });
  return 0;
};
const scrollRange = (el, s) => {
  if (el.matches(POPUP) || /^(absolute|fixed)$/.test(s.position)) return;
  if (scrollsX(el, s)) nestedOn(el, scrollsX, "x");
  if (!scrollsY(el, s) || nestedOn(el, scrollsY, "y")) return;
  let limit = innerHeight, fixed = false;
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const ps = getComputedStyle(p);
    if (ps.position === "fixed") fixed = true;
    if (ps.overflowY !== "visible") limit = Math.min(limit, p.getBoundingClientRect().bottom);
  }
  const hidden = el.getBoundingClientRect().bottom - limit;
  if (hidden > 1 && (fixed || !pageScrolls())) found.push({ rule: "cut-scroll-area", at: name(el), hidden: Math.round(hidden), viewport: [innerWidth, innerHeight] });
};
const innerScroller = (t, el) => { for (let p = t.parentElement; p && p !== el; p = p.parentElement) if (scrollsY(p, getComputedStyle(p))) return true; return false; };
const clippedBox = (el, s) => {
  if (!/hidden|clip/.test(s.overflowY) || el === document.body || el === document.documentElement || el.clientHeight < 2 || el.matches(POPUP) || s.textOverflow === "ellipsis" || !/^(none|)$/.test(s.webkitLineClamp || "")) return;
  const hidden = el.scrollHeight - el.clientHeight;
  if (hidden < (parseFloat(s.lineHeight) || parseFloat(s.fontSize) * 1.2) || el.parentElement?.querySelector("[aria-expanded],summary")) return;
  const bottom = el.getBoundingClientRect().bottom;
  const cut = [...el.querySelectorAll("*")].some((t) => [...t.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim()) && !/^(absolute|fixed)$/.test(getComputedStyle(t).position) && t.getBoundingClientRect().top >= bottom - 1 && !innerScroller(t, el));
  if (cut) found.push({ rule: "clipped-box", at: name(el), hidden: Math.round(hidden), viewport: [innerWidth, innerHeight] });
};
const scrollBox = (el, s) => { shortScrollBox(el, s); scrollRange(el, s); clippedBox(el, s); };
"""
ROW_CUE_JS = r"""const cueGlyph = /[›»>→⟩❯▸▶]\s*$/;
const opensOf = (action, row) => {
  if (action.matches(":disabled") || action.getAttribute("aria-disabled") === "true") return null;
  const to = (action.getAttribute("aria-controls") || "").split(/\s+/).map((id) => document.getElementById(id)).find((t) => t && !row.contains(t));
  if (to) return "#" + to.id;
  const pop = action.getAttribute("aria-haspopup");
  if (pop && pop !== "false") return pop === "true" ? "menu" : pop;
  const href = action.tagName === "A" ? action.getAttribute("href") : null;
  if (href && !/^(#(?![\/!])|javascript:)/.test(href)) return "link";
  return ["aria-pressed", "aria-selected", "aria-current"].some((a) => action.hasAttribute(a) || row.hasAttribute(a)) ? paneBeside(row.parentElement) : null;
};
const panes = new Map();
const paneBeside = (list) => {
  if (!panes.has(list)) {
    const side = list.getBoundingClientRect();
    let found = null;
    for (let host = list.parentElement, n = 0; host && !found && n < 4; host = host.parentElement, n++) {
      found = [...host.querySelectorAll("section,article,main,[role=region],[role=tabpanel]")].find((p) => {
        if (!(p.hasAttribute("aria-label") || p.hasAttribute("aria-labelledby")) || list.contains(p) || p.contains(list) || !shown(p)) return false;
        const b = p.getBoundingClientRect();
        return b.top < side.bottom && b.bottom > side.top;
      }) || null;
    }
    panes.set(list, found && name(found));
  }
  return panes.get(list);
};
const stacked = (rows) => rows.every((r, i) => i === 0 || r.row.getBoundingClientRect().top >= rows[i - 1].row.getBoundingClientRect().bottom - 1);
const NAVIGATION = "nav,header,footer,[role=navigation],[role=menu],[role=menubar],[role=tablist],[role=toolbar]";
const showsCue = (action, row) => {
  if (action.tagName === "A") {
    const link = getComputedStyle(action);
    if (link.textDecorationLine.includes("underline") || link.color !== getComputedStyle(row).color) return true;
  }
  if (cueGlyph.test(row.innerText || "")) return true;
  const fill = bgOf(row);
  if ([...row.querySelectorAll("*")].some((d) => d !== action && shown(d) && (d.innerText || "").trim() && opaque(bgOf(d)) && bgOf(d) !== fill && parseFloat(getComputedStyle(d).borderTopLeftRadius) > 0)) return true;
  const box = row.getBoundingClientRect(), middle = box.left + box.width / 2, rtl = getComputedStyle(row).direction === "rtl";
  return [...row.querySelectorAll("svg,img,[aria-hidden=true],[role=img]")].some((d) => {
    if (!shown(d)) return false;
    const b = d.getBoundingClientRect(), x = b.left + b.width / 2;
    return rtl ? x < middle : x > middle;
  });
};
const openRows = new Map();
for (const row of ownControls.keys()) {
  const action = actionOf(row);
  const opens = action && row.parentElement ? opensOf(action, row) : null;
  if (!opens || row.closest(NAVIGATION)) continue;
  if (!openRows.has(row.parentElement)) openRows.set(row.parentElement, []);
  openRows.get(row.parentElement).push({ row, opens, bare: !showsCue(action, row) });
}
for (const list of openRows.values()) {
  const bare = list.find((r) => r.bare);
  if (bare && list.length > 1 && stacked(list)) found.push({ rule: "row-cue", at: name(bare.row), opens: bare.opens });
}
"""


def row_script() -> str:
    return (
        CHOSEN_ROW_JS.replace("ROWS_JSON", json.dumps(ROWS)).replace(
            "MARKED_JSON", json.dumps(MARKED)
        )
        + SCROLL_BOX_JS
        + ROW_CUE_JS
    )
