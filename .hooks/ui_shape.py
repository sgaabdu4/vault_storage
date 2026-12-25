"""Page script text for the geometry rules of `browser measure`: one pass over the shown elements, then the shape rules that read it."""

import json

from ui_alignment import ALIGNMENT_RULES, alignment_script
from ui_faults import FAULT_RULES, faults_script
from ui_motion import MOTION_RULES, motion_script
from ui_spacing import SPACING_RULES, spacing_script
from ui_sprawl import SPRAWL_RULES, sprawl_script
from ui_view import VIEW_RULES

GEOMETRY_LIMITS = {"radius_mix": 3, "scale_px": 1, "edge_min": 0.5}
GEOMETRY_RULES = (
    {
        "off-scale-radius": "Design system",
        "nested-radius": "Design system",
        "radius-mix": "Design system",
        "flush-content": "Spacing",
        "tab-bar-edge": "Alignment",
        "failure-not-shown": "States",
        "empty-not-shown": "States",
    }
    | SPACING_RULES
    | ALIGNMENT_RULES
    | MOTION_RULES
    | SPRAWL_RULES
    | FAULT_RULES
    | VIEW_RULES
)
MEMO_JS = r"""const memo = (f) => { const m = new Map(); return (el) => { if (!m.has(el)) m.set(el, f(el)); return m.get(el); }; };
const decorated = memo(DECORATED_JSFN);
const firstChars = (text) => Array.from(text.slice(0, 60)).slice(0, 30).join("");
const selectorOf = (el) => { const n = el.getAttribute("name"); return el.tagName.toLowerCase() + (n ? `[name="${n}"]` : ""); };
const idxMemo = new Map(), pathMemo = new Map();
const childIndex = (n) => {
  const hit = idxMemo.get(n);
  if (hit !== undefined) return hit;
  if (n.parentElement.firstElementChild === n) return 1;
  let i = 0;
  for (const c of n.parentElement.children) idxMemo.set(c, ++i);
  return idxMemo.get(n);
};
const pathOf = (el) => {
  if (!el.parentElement) return CSS.escape(el.localName);
  let hit = pathMemo.get(el);
  if (hit === undefined) {
    hit = `${pathOf(el.parentElement)} > ${CSS.escape(el.localName)}:nth-child(${childIndex(el)})`;
    pathMemo.set(el, hit);
  }
  return hit;
};
const shownOf = memo(shown);
const visible = (el) => !decorated(el) && shownOf(el);
const tapBox = (el) => {
  const b = el.getBoundingClientRect();
  let width = b.width, height = b.height;
  for (const p of ["::after", "::before"]) {
    const s = getComputedStyle(el, p);
    if (s.content === "none" || s.position !== "absolute" || s.pointerEvents === "none") continue;
    width = Math.max(width, parseFloat(s.width) || 0);
    height = Math.max(height, parseFloat(s.height) || 0);
  }
  return { width, height };
};
const spotsSeen = new Map();
const FRAME = "header,nav,footer,[role=banner],[role=navigation],[role=contentinfo]";
const PAGE_OWN = "main,article,aside,section,dialog,[role=main],[role=article],[role=complementary],[role=region],[role=dialog],[aria-modal=true]";
const partOf = memo((el) => {
  let part = null;
  for (let n = el.closest(FRAME); n; n = n.parentElement && n.parentElement.closest(FRAME)) part = n;
  return part && !part.closest(PAGE_OWN) ? part : null;
});
const kindOf = (part) => part.matches("footer,[role=contentinfo]") ? "footer" : part.matches("nav,[role=navigation]") ? "nav" : "header";
const frameRegion = (el) => { const part = partOf(el); return part ? kindOf(part) : ""; };
const partBoxes = () => {
  const held = new Map();
  for (const el of els) {
    const part = partOf(el);
    if (!part) continue;
    const b = info.get(el).b, u = held.get(part) || b;
    held.set(part, { left: Math.min(u.left, b.left), top: Math.min(u.top, b.top), right: Math.max(u.right, b.right), bottom: Math.max(u.bottom, b.bottom) });
  }
  return [...held].map(([part, u]) => [kindOf(part), Math.floor(u.left), Math.floor(u.top), Math.ceil(u.right) - Math.floor(u.left), Math.ceil(u.bottom) - Math.floor(u.top)]);
};
const spotEls = new Map();
const markSpot = (el, item) => { const key = JSON.stringify(item); spotEls.set(key, (spotEls.get(key) || new Set()).add(el)); spotsSeen.set(item.at, (spotsSeen.get(item.at) || new Set()).add(frameRegion(el))); return item; };
const spotCounts = () => Object.fromEntries([...spotEls].filter(([, seen]) => seen.size > 1).map(([key, seen]) => [key, seen.size]));
const sharedParts = () => Object.fromEntries([...spotsSeen].filter(([, kinds]) => kinds.size === 1 && !kinds.has("")).map(([at, kinds]) => [at, [...kinds][0]]));"""
BASE_JS = r"""const SCALE = SCALE_JSON;
const firstText = (el, pick) => {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  let n = walker.nextNode();
  for (let i = 0; n && i < 20; i++, n = walker.nextNode()) {
    const found = pick(n);
    if (found !== undefined) return found;
  }
};
const gist = (el) => firstText(el, (n) => {
  const t = framed.has(n.parentElement) ? "" : n.nodeValue.trim();
  if (t) return firstChars(hide(t.replace(/\s+/g, " ")));
}) ?? (frameTops.has(el) && frameBox(el) ? "iframe" : el.tagName.toLowerCase());
const NON_BOX = new Set(["SCRIPT", "STYLE", "LINK", "META", "TEMPLATE", "NOSCRIPT", "BR", "WBR", "OPTION", "OPTGROUP", "COL", "COLGROUP", "SOURCE", "TRACK", "PARAM", "AREA", "DEFS", "TITLE", "DESC", "METADATA", "LINEARGRADIENT", "RADIALGRADIENT", "STOP", "PATTERN", "CLIPPATH", "MASK", "FILTER", "SYMBOL", "MARKER", "ANIMATE", "ANIMATETRANSFORM", "SET", "VIEW"]);
const els = [], skipped = [], skippedByEl = new Map();
const pairPx = (a, b, limit) => {
  for (const scale of [1, 10, 100]) {
    const ix = Math.round(a * scale), iy = Math.round(b * scale);
    if (Math.abs(iy - ix) > limit * scale) return [ix / scale, iy / scale];
  }
  return [a, b];
};
const noteSkip = (el, why) => {
  const existing = skippedByEl.get(el);
  if (existing) {
    if (!existing.reasons.includes(why)) {
      existing.reasons.push(why);
      existing.item.why = existing.reasons.join("; ");
    }
    return;
  }
  const item = { at: gist(el), selector: pathOf(el), why };
  skippedByEl.set(el, { item, reasons: [why] });
  skipped.push(item);
};
const skipReason = (el) => {
  const tag = el.tagName.toUpperCase();
  if (NON_BOX.has(tag) || framed.has(el) || (modal && !modal.contains(el))) return "";
  if (el.namespaceURI === "http://www.w3.org/2000/svg" && /^fe/i.test(el.localName)) return "";
  const s = getComputedStyle(el);
  if (s.display === "none" || s.visibility === "hidden" || +s.opacity <= 0 || el.closest("[inert]")) return "";
  if (s.display === "contents") {
    let p = el.parentElement;
    while (p && getComputedStyle(p).display === "contents") p = p.parentElement;
    return !p || alive(p) ? "display: contents has no box" : "";
  }
  if (!alive(el)) return "";
  if (cutOut(s)) return "clipped out";
  const b = el.getBoundingClientRect();
  if (b.width === 0 && b.height === 0) return "zero-size box";
  if (b.height === 0) return "zero-height box";
  if (b.width === 0) return "zero-width box";
  if (b.height <= 1 || b.width <= 1) return "box <= 1 px";
  if (b.right + scrollX <= 0 || b.bottom + scrollY <= 0) return "off-screen";
  return "";
};
for (const el of document.body.querySelectorAll("*")) {
  if (shownOf(el)) els.push(el);
  else {
    const why = skipReason(el);
    if (why) noteSkip(el, why);
  }
}
const info = new Map();
for (const el of els) info.set(el, { s: getComputedStyle(el), b: el.getBoundingClientRect() });
const px1 = (v) => Math.round(v * 10) / 10;
const near = (list, v) => list.some((x) => Math.abs(x - v) <= LIMITS.scale_px);
const edged = (s) => ["Top", "Right", "Bottom", "Left"].some((side) => s["border" + side + "Width"] !== "0px" && s["border" + side + "Style"] !== "none" && parseFloat(s["border" + side + "Width"]) >= 1 && opaque(s["border" + side + "Color"]));
const painted = (el, s) => {
  if (s.boxShadow !== "none" || /gradient/.test(s.backgroundImage) || edged(s)) return true;
  if (s.backgroundColor === "rgba(0, 0, 0, 0)" || !opaque(s.backgroundColor)) return false;
  const up = el.parentElement && (info.get(el.parentElement) || { s: getComputedStyle(el.parentElement) }).s;
  return !up || s.backgroundColor !== up.backgroundColor;
};
const SQUARE = Object.freeze([0, 0, 0, 0].map(() => Object.freeze({ px: 0, clamped: false })));
const cornerPx = (s, b) => {
  if (s.borderTopLeftRadius === "0px" && s.borderTopRightRadius === "0px" && s.borderBottomRightRadius === "0px" && s.borderBottomLeftRadius === "0px") return SQUARE;
  const small = Math.min(b.width, b.height), half = small / 2;
  return ["TopLeft", "TopRight", "BottomRight", "BottomLeft"].map((corner) => {
    const first = s["border" + corner + "Radius"].split(" ")[0];
    const declared = first.endsWith("%") ? small * parseFloat(first) / 100 : parseFloat(first) || 0;
    return { px: px1(Math.min(declared, half)), clamped: declared > 0 && declared >= half };
  });
};
const box = new Map(), anc = new Map(), shapes = [], seenShapes = new Set(), screenParts = [], lineRows = [];
let emptyShare = null;
const motions = new Set();
for (const el of els) {
  const { s, b } = info.get(el);
  const parent = el.parentElement;
  const up = parent && (box.has(parent) ? parent : anc.get(parent));
  if (up) anc.set(el, up);
  if (!painted(el, s) && !frameTops.has(el)) continue;
  const c = cornerPx(s, b);
  box.set(el, { b, c });
  const key = `${Math.round(b.width)}x${Math.round(b.height)}:${c.map((k) => k.px)}`;
  if (!seenShapes.has(key)) { seenShapes.add(key); shapes.push({ at: gist(el), w: Math.round(b.width), h: Math.round(b.height), corners: c.map((k) => k.px) }); }
}
const NONE = [];
const kids = new Map();
for (const el of [document.body, ...els]) kids.set(el, el.childElementCount ? [...el.children].filter((c) => info.has(c)) : NONE);
const repeated = [];
for (const [parent, own] of kids) {
  const bySign = new Map();
  for (const c of own) {
    if (!box.has(c) && kids.get(c).length < 2) continue;
    bySign.set(c.tagName, [...(bySign.get(c.tagName) || []), c]);
  }
  for (const group of bySign.values()) if (group.length > 1) repeated.push(group);
}
const firstTextOf = memo((el) => firstText(el, (n) => {
  const at = n.nodeValue.trim() && n.parentElement && info.get(n.parentElement);
  if (!at) return undefined;
  const range = document.createRange();
  range.selectNodeContents(n);
  const r = [...range.getClientRects()].find((q) => q.width > 0);
  if (r) return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, s: at.s, el: n.parentElement };
}) ?? null);
const autoSide = (el, side) => String(el.computedStyleMap().get("margin-" + side)) === "auto";
const hasText = memo((el) => { for (const n of el.childNodes) if (n.nodeType === 3 && n.nodeValue.trim()) return true; return false; });
const inlineOf = (el) => !!info.get(el) && info.get(el).s.display === "inline";
const CENTRE = /center/;
const centresKids = (s) => {
  const d = s.display;
  if (/grid/.test(d)) return CENTRE.test(s.justifyItems) || CENTRE.test(s.justifyContent);
  return /flex/.test(d) && CENTRE.test(s.flexDirection.startsWith("row") ? s.justifyContent : s.alignItems);
};
const middleOf = (el, r) => {
  const { s, b } = info.get(el);
  const left = b.left + (parseFloat(s.borderLeftWidth) || 0) + (parseFloat(s.paddingLeft) || 0);
  const right = b.right - (parseFloat(s.borderRightWidth) || 0) - (parseFloat(s.paddingRight) || 0);
  return Math.abs(r.left + r.right - left - right) <= 2;
};
const flowSpan = (el, r) => {
  let left = r.left, right = r.right;
  for (const k of kids.get(el) || NONE) {
    const { s, b } = info.get(k);
    if (s.position === "absolute" || s.position === "fixed") continue;
    left = Math.min(left, b.left - (parseFloat(s.marginLeft) || 0));
    right = Math.max(right, b.right + (parseFloat(s.marginRight) || 0));
  }
  return { left, right };
};
const centredItem = (h, t) => {
  let p = h.parentElement;
  while (p && !info.has(p)) p = p.parentElement;
  if (!p) return false;
  const ps = info.get(p).s, d = ps.display, grid = /grid/.test(d);
  if (!grid && !/flex/.test(d)) return false;
  const hs = info.get(h).s;
  if (!(grid ? CENTRE.test(ps.justifyContent) || CENTRE.test(hs.justifySelf === "auto" ? ps.justifyItems : hs.justifySelf) : ps.flexDirection.startsWith("row") ? CENTRE.test(ps.justifyContent) : CENTRE.test(hs.alignSelf === "auto" ? ps.alignItems : hs.alignSelf))) {
    const ml = parseFloat(hs.marginLeft) || 0;
    if (ml <= LIMITS.edge_min || Math.abs(ml - (parseFloat(hs.marginRight) || 0)) > LIMITS.edge_min || !autoSide(h, "left") || !autoSide(h, "right")) return false;
  }
  const r = t || firstTextOf(h);
  return !!r && middleOf(p, r);
};
const textCentredIn = (owner, t) => {
  if (centresKids(t.s) && middleOf(t.el, flowSpan(t.el, t))) return true;
  for (let h = t.el; h && h !== owner; h = h.parentElement) if (info.has(h) && centredItem(h, t)) return true;
  return false;
};
const centredText = (el) => {
  const r = centresKids(info.get(el).s) && firstTextOf(el);
  if (r && middleOf(el, flowSpan(el, r))) return true;
  for (let h = el; h; h = h.parentElement) {
    if (!info.has(h)) continue;
    if (centredItem(h, null)) return true;
    if (!inlineOf(h)) return false;
  }
  return false;
};
const LANDMARKS = "main,nav,aside,header,footer,[role=main],[role=navigation],[role=region]";
const cont = new Map(), shownUp = new Map();
for (const el of els) {
  let p = el.parentElement;
  while (p && p !== document.body && !info.has(p)) p = p.parentElement;
  shownUp.set(el, p);
  cont.set(el, !p || p === document.body ? document.body : box.has(p) || p.matches(LANDMARKS) ? p : cont.get(p));
}
const spans = (b, c) => b.left <= c.left + LIMITS.edge_min && b.right >= c.right - LIMITS.edge_min;
const VIEWPORT = { left: 0, right: document.documentElement.clientWidth };
const insideBorder = (el) => {
  const { s, b } = info.get(el);
  return { left: b.left + (parseFloat(s.borderLeftWidth) || 0), right: b.right - (parseFloat(s.borderRightWidth) || 0) };
};
const fullBleed = (el) => {
  const b = info.get(el).b, c = cont.get(el);
  return spans(b, VIEWPORT) || (c !== document.body && spans(b, insideBorder(c)));
};
const once = new Set();
const report = (item, keyItem = item) => {
  const key = JSON.stringify(keyItem);
  if (!once.has(key)) { once.add(key); found.push(typeof item === "function" ? item() : item); }
};
"""
SHAPE_JS = r"""if (SCALE.rounded.length) {
  for (const [el, e] of box) {
    const off = e.c.filter((k) => k.px > 0 && !k.clamped && !near(SCALE.rounded, k.px));
    if (off.length) report(markSpot(el, { rule: "off-scale-radius", at: gist(el), px: Math.max(...off.map((k) => k.px)), scale: SCALE.rounded }));
  }
}
const CORNER_SIDES = [["left", "top"], ["right", "top"], ["right", "bottom"], ["left", "bottom"]];
const inset = (side, c, p) => (side === "left" ? c.left - p.left : side === "right" ? p.right - c.right : side === "top" ? c.top - p.top : p.bottom - c.bottom);
for (const [el, e] of box) {
  const outer = anc.get(el) && box.get(anc.get(el));
  if (!outer) continue;
  let worst = null;
  CORNER_SIDES.forEach(([x, y], i) => {
    const r = e.c[i], R = outer.c[i].px;
    if (r.clamped || r.px <= 0 || R <= 0) return;
    const ix = inset(x, e.b, outer.b), iy = inset(y, e.b, outer.b);
    if (ix < 0 || iy < 0 || ix >= R / 2 || iy >= R / 2) return;
    const over = r.px - (R - Math.min(ix, iy)) - LIMITS.scale_px;
    if (over > 0 && (!worst || over > worst.over)) worst = { over, px: r.px, outer: R, inset: Math.round(Math.min(ix, iy)) };
  });
  if (worst) report(markSpot(el, { rule: "nested-radius", at: gist(el), px: worst.px, outer: worst.outer, inset: worst.inset }));
}
const radiiIn = new Map();
for (let i = els.length - 1; i >= 0; i--) {
  const el = els[i], e = box.get(el);
  let set = radiiIn.get(el);
  if (e) {
    set = set || new Set();
    for (const k of e.c) if (k.px > 0 && !k.clamped) set.add(k.px);
  }
  if (!set || !set.size) continue;
  radiiIn.set(el, set);
  const p = el.parentElement;
  if (!p) continue;
  if (!radiiIn.has(p)) radiiIn.set(p, new Set());
  for (const v of set) radiiIn.get(p).add(v);
}
for (const group of repeated) {
  for (const part of group) {
    const set = radiiIn.get(part);
    if (set && set.size > LIMITS.radius_mix) report({ rule: "radius-mix", at: gist(part), radii: [...set].sort((a, z) => a - z) });
  }
}
"""


def geometry_script(scale: dict[str, list[float]]) -> str:
    """The geometry rules of a page: the shared element pass, then each rule family."""
    from ui_flush import flush_script

    wanted = {
        group: scale.get(group, [])
        for group in (
            "spacing",
            "rounded",
            "spacing_em",
            "spacing_unit",
            "block",
            "measure",
        )
    }
    return (
        BASE_JS.replace("SCALE_JSON", json.dumps(wanted))
        + SHAPE_JS
        + spacing_script()
        + alignment_script()
        + motion_script()
        + sprawl_script()
        + faults_script()
        + flush_script()
    )
