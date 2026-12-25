"""Page script text for the spacing rules of `browser measure`: gaps and padding against the DESIGN.md scale, equal gaps between equal siblings, and repeated parts that drift. It reads the shared element pass of ui_shape."""

import json

SIDES = ("top", "right", "bottom", "left")
SPACING_RULES = {
    "off-scale-space": "Spacing",
    "uneven-gap": "Spacing",
    "part-drift": "Spacing",
}
SPACING_JS = r"""{
const SIDE_NAMES = SIDES_JSON;
const MARGIN_KEYS = SIDE_NAMES.map((side) => "margin" + side[0].toUpperCase() + side.slice(1));
const PADDING_KEYS = SIDE_NAMES.map((side) => "padding" + side[0].toUpperCase() + side.slice(1));
const MARGIN_PROPS = SIDE_NAMES.map((side) => "margin-" + side), PADDING_PROPS = SIDE_NAMES.map((side) => "padding-" + side);
const CONTROLS = new Set(["BUTTON", "INPUT", "SELECT", "TEXTAREA", "SUMMARY"]);
const inline = (s) => s.display.startsWith("inline");
if (SCALE.spacing.length || SCALE.spacing_em.length) {
  const UNIT = SCALE.spacing_unit[0] || 0;
  const styleOf = (el) => (info.get(el) || { s: getComputedStyle(el) }).s;
  const rootPx = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
  const onScale = (el, v) => near(SCALE.spacing, v)
    || (UNIT > 0 && Math.abs(v - Math.round(v / UNIT) * UNIT) <= Math.min(LIMITS.scale_px, UNIT / 4))
    || (SCALE.spacing_em.length > 0 && near(SCALE.spacing_em.map((f) => f * parseFloat(styleOf(el).fontSize)), v));
  const FLUID = /\b(?:clamp|min|max)\(/;
  let fluidRules = null;
  const gatherRules = (list, out) => {
    for (const r of list) {
      if (r instanceof CSSMediaRule && !matchMedia(r.conditionText).matches) continue;
      if (r instanceof CSSStyleRule && FLUID.test(r.style.cssText)) out.push(r);
      if (r.cssRules) gatherRules(r.cssRules, out);
    }
  };
  const declaredStyles = (el) => {
    if (fluidRules === null) {
      fluidRules = [];
      for (const sheet of document.styleSheets) {
        let list = null;
        try { list = sheet.cssRules; } catch { continue; }
        gatherRules(list, fluidRules);
      }
    }
    const out = el.style && FLUID.test(el.style.cssText) ? [el.style] : [];
    for (const r of fluidRules) {
      try { if (el.matches(r.selectorText)) out.push(r.style); } catch { continue; }
    }
    return out;
  };
  const topSplit = (text, sep) => {
    const parts = [];
    let depth = 0, start = 0;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (c === "(") depth++;
      else if (c === ")") depth--;
      else if (depth === 0 && (sep === " " ? /\s/.test(c) : c === sep)) { parts.push(text.slice(start, i)); start = i + 1; }
    }
    parts.push(text.slice(start));
    return parts.map((p) => p.trim()).filter(Boolean);
  };
  const SIDE_AT = { 1: [0, 0, 0, 0], 2: [0, 1, 0, 1], 3: [0, 1, 2, 1], 4: [0, 1, 2, 3] };
  const declaredValue = (st, prop) => {
    const own = st.getPropertyValue(prop);
    if (own) return own;
    const [short, side] = prop.startsWith("row-") || prop.startsWith("column-") ? ["gap", prop.startsWith("row-") ? 0 : 1] : [prop.split("-")[0], SIDE_NAMES.indexOf(prop.split("-")[1])];
    const parts = topSplit(st.getPropertyValue(short), " ");
    if (short === "gap") return parts[Math.min(side, parts.length - 1)] || "";
    return parts.length ? parts[SIDE_AT[Math.min(parts.length, 4)][side]] : "";
  };
  const lengthIn = (el, text) => {
    let t = text.trim();
    for (let i = 0; i < 3 && t.includes("var("); i++) t = t.replace(/var\(\s*(--[\w-]+)\s*(?:,([^()]*))?\)/g, (m, name, fallback) => getComputedStyle(el).getPropertyValue(name).trim() || (fallback || "").trim());
    const hit = /^(-?[\d.]+)(px|rem|em)$/.exec(t.trim());
    return hit ? parseFloat(hit[1]) * (hit[2] === "px" ? 1 : hit[2] === "rem" ? rootPx : parseFloat(styleOf(el).fontSize)) : null;
  };
  const fluidOn = (el, prop, v) => declaredStyles(el).some((st) => {
    const call = /^(clamp|min|max)\((.*)\)$/s.exec(declaredValue(st, prop).trim());
    if (!call) return false;
    const args = topSplit(call[2], ","), fixed = args.map((a) => lengthIn(el, a));
    const tol = LIMITS.scale_px;
    if (call[1] === "clamp") return args.length === 3 && fixed[0] !== null && fixed[2] !== null && onScale(el, fixed[0]) && onScale(el, fixed[2]) && v >= fixed[0] - tol && v <= fixed[2] + tol;
    const known = fixed.filter((x) => x !== null);
    if (!known.length || known.length === args.length) return false;
    const bound = call[1] === "min" ? Math.min(...known) : Math.max(...known);
    return onScale(el, bound) && (call[1] === "min" ? v <= bound + tol : v >= bound - tol);
  });
  const offScale = (el, prop, v) => v > 0 && !onScale(el, v) && !fluidOn(el, prop, v);
  const STEP = rootPx / 4;
  const flagSpace = (el, part, v, extra) => {
    const fix = !UNIT && Math.abs(v / STEP - Math.round(v / STEP)) < 0.01 ? { fix: 'declare unit: "0.25rem" in DESIGN.md spacing if the project uses Tailwind steps' } : {};
    report(markSpot(el, { rule: "off-scale-space", at: gist(el), part, px: px1(v), ...extra, scale: SCALE.spacing, ...fix }));
  };
  for (const [parent, own] of kids) {
    if (own.length < 2) continue;
    const ps = parent === document.body ? getComputedStyle(parent) : info.get(parent).s;
    if (/flex|grid/.test(ps.display)) {
      for (const prop of ["row-gap", "column-gap"]) {
        const v = Math.abs(parseFloat(ps[prop === "row-gap" ? "rowGap" : "columnGap"]) || 0);
        if (offScale(parent, prop, v)) flagSpace(parent, "gap", v);
      }
    }
    own.forEach((el, i) => {
      const s = info.get(el).s;
      for (let k = 0; k < 4; k++) {
        const side = SIDE_NAMES[k];
        const leading = i === 0 && (side === "top" || side === "left");
        const trailing = i === own.length - 1 && (side === "bottom" || side === "right");
        if (leading || trailing || (k % 2 === 1 && inline(s))) continue;
        const v = Math.abs(parseFloat(s[MARGIN_KEYS[k]]) || 0);
        if (offScale(el, MARGIN_PROPS[k], v) && !autoSide(el, side)) flagSpace(el, "margin", v, { side });
      }
    });
  }
  for (const [el, e] of box) {
    const own = kids.get(el);
    const s = info.get(el).s;
    if (own.length < 2 || CONTROLS.has(el.tagName) || inline(s) || e.b.height < 36) continue;
    let worst = null;
    for (let k = 0; k < 4; k++) {
      const v = parseFloat(s[PADDING_KEYS[k]]) || 0;
      if ((!worst || v > worst.v) && offScale(el, PADDING_PROPS[k], v)) worst = { v, side: SIDE_NAMES[k] };
    }
    if (worst) flagSpace(el, "padding", worst.v, { side: worst.side });
  }
}
const SIDE_KEYS = SIDE_NAMES.map((side) => side[0].toUpperCase() + side.slice(1));
const partShape = (el) => {
  const s = info.get(el).s, e = box.get(el);
  const corners = !e || e.c === SQUARE ? "square" : e.c.some((k) => k.clamped) ? "round" : "rounded";
  const rules = SIDE_KEYS.map((side) => (s["border" + side + "Width"] !== "0px" && s["border" + side + "Style"] !== "none" && parseFloat(s["border" + side + "Width"]) >= 1 && opaque(s["border" + side + "Color"]) ? 1 : 0)).join("");
  return [el.getAttribute("role") || "", corners, rules, s.position === "absolute" || s.position === "fixed" ? "out" : ""].join("|");
};
const lineOf = (a, b) => (b.top >= a.bottom - 0.5 && Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 ? "column" : b.left >= a.right - 0.5 && Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1 ? "row" : "");
for (const [parent, own] of kids) {
  if (own.length < 3) continue;
  let run = [], axis = "";
  const gridded = /grid/.test((parent === document.body ? getComputedStyle(parent) : info.get(parent).s).display);
  const rowBottom = (el, nextTop) => {
    const b = info.get(el).b;
    let bottom = b.bottom;
    if (gridded) for (const o of own) {
      const oi = info.get(o), ob = oi.b;
      const end = ob.bottom > nextTop + 1 ? ob.bottom + Math.min(0, parseFloat(oi.s.marginBottom) || 0) : ob.bottom;
      if (o !== el && end <= nextTop + 1 && Math.min(b.bottom, end) - Math.max(b.top, ob.top) > 1 && (ob.left >= b.right - 0.5 || ob.right <= b.left + 0.5)) bottom = Math.max(bottom, end);
    }
    return bottom;
  };
  const unevenGaps = (list) => {
    const gaps = list.slice(1).map((el, i) => {
      const a = info.get(list[i]).b, b = info.get(el).b;
      return axis === "column" ? b.top - rowBottom(list[i], b.top) : b.left - a.right;
    });
    return Math.max(...gaps) - Math.min(...gaps) > LIMITS.scale_px ? gaps : null;
  };
  const close = () => {
    if (run.length < 3 || !unevenGaps(run)) return;
    for (let start = 0, i = 1; i <= run.length; i++) {
      if (i < run.length && partShape(run[i]) === partShape(run[start])) continue;
      const kind = run.slice(start, i), gaps = kind.length > 2 && unevenGaps(kind);
      if (gaps) {
        const autos = kind.filter((el) => SIDE_NAMES.some((side) => autoSide(el, side)));
        if (autos.length) { for (const el of autos) noteSkip(el, "uneven-gap: auto margin"); }
        else {
          const at = gist(kind[0]), roundedGaps = gaps.map((g) => Math.round(g));
          report(() => {
            let lo = 0, hi = 0;
            for (let k = 1; k < gaps.length; k++) { if (gaps[k] < gaps[lo]) lo = k; if (gaps[k] > gaps[hi]) hi = k; }
            return { rule: "uneven-gap", at, elements: [gist(kind[lo + 1]), gist(kind[hi + 1])], selectors: [pathOf(kind[lo + 1]), pathOf(kind[hi + 1])], axis, gaps: roundedGaps, values: pairPx(gaps[lo], gaps[hi], LIMITS.scale_px), limit: LIMITS.scale_px };
          }, { rule: "uneven-gap", at, axis, gaps: roundedGaps });
        }
      }
      start = i;
    }
  };
  for (const el of parent.children) {
    if (!info.has(el)) {
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) { close(); run = []; axis = ""; }
      continue;
    }
    const s = info.get(el).s;
    const flows = !inline(s) && s.position !== "absolute" && s.position !== "fixed" && s.float === "none";
    const prev = run[run.length - 1];
    const like = prev && prev.tagName === el.tagName && ["fontSize", "fontWeight"].every((k) => info.get(prev).s[k] === s[k]);
    const next = flows && like ? lineOf(info.get(prev).b, info.get(el).b) : "";
    if (next && (!axis || axis === next)) {
      axis = next;
      run.push(el);
      continue;
    }
    close();
    run = flows ? [el] : [];
    axis = "";
  }
  close();
}
const partSign = memo((el) => el.tagName + ":" + kids.get(el).map((c) => c.tagName).join(","));
const contentLeft = (el) => { const { s, b } = info.get(el); return b.left + (parseFloat(s.borderLeftWidth) || 0) + (parseFloat(s.paddingLeft) || 0); };
const contentRight = (el) => { const { s, b } = info.get(el); return b.right - (parseFloat(s.borderRightWidth) || 0) - (parseFloat(s.paddingRight) || 0); };
const rawEdgeText = memo((el) => {
  const t = firstTextOf(el);
  return t && !/center|right|end/.test(t.s.textAlign) ? t.left - contentLeft(el) : null;
});
const leftEdgeText = (el) => (rawEdgeText(el) === null || textCentredIn(el, firstTextOf(el)) ? null : rawEdgeText(el));
const dividerOf = (el) => {
  const line = el.querySelector("hr");
  const d = line && line.getBoundingClientRect();
  return d && d.width > 0 ? { left: d.left - contentLeft(el), right: contentRight(el) - d.right } : null;
};
const PART_VALUES = [
  ...SIDE_NAMES.map((side, k) => ({ what: "padding", side, edge: k % 2 === 1, of: (el) => parseFloat(info.get(el).s["padding" + side[0].toUpperCase() + side.slice(1)]) || 0 })),
  { what: "gap", of: (el) => { const s = info.get(el).s; return /flex|grid/.test(s.display) && kids.get(el).length > 1 ? Math.max(parseFloat(s.rowGap) || 0, parseFloat(s.columnGap) || 0) : null; } },
  { what: "radius", of: (el) => { const e = box.get(el); return e ? Math.max(...e.c.map((k) => k.px)) : null; } },
  { what: "text offset", of: rawEdgeText, exact: leftEdgeText },
  { what: "divider", side: "left", of: (el) => { const d = dividerOf(el); return d && d.left; } },
  { what: "divider", side: "right", of: (el) => { const d = dividerOf(el); return d && d.right; } },
];
const regionOf = (el) => { const r = el.closest(LANDMARKS); return r ? r.tagName.toLowerCase() : "body"; };
const linesOf = (el) => {
  const t = firstTextOf(el), { s, b } = info.get(el);
  if (!t) return 0;
  const vertical = ["borderTopWidth", "borderBottomWidth", "paddingTop", "paddingBottom"].reduce((sum, k) => sum + (parseFloat(s[k]) || 0), 0);
  return Math.max(1, Math.round((b.height - vertical) / (parseFloat(t.s.lineHeight) || parseFloat(t.s.fontSize) * 1.2)));
};
const seenParts = new Set(), PART_CONTROLS = "a,button,input,select,textarea,[role=button]";
const rounded = (v) => (v === null ? null : Math.round(v));
const shownRect = (node) => { const range = document.createRange(); range.selectNodeContents(node); return [...range.getClientRects()].some((q) => q.width > 0); };
const pictureLead = (el) => {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    if (n.nodeType === Node.TEXT_NODE) {
      if (n.nodeValue.trim() && n.parentElement && info.get(n.parentElement) && shownRect(n)) return 0;
    } else if (n.matches("img,svg,video,canvas,picture") && n.getBoundingClientRect().width > 0) {
      return Math.round(n.getBoundingClientRect().width / 4) * 4;
    }
  }
  return 0;
};
const largestText = (el) => {
  let px = 0;
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const at = n.nodeValue.trim() && n.parentElement && info.get(n.parentElement);
    if (at && shownRect(n)) px = Math.max(px, parseFloat(at.s.fontSize) || 0);
  }
  return Math.round(px);
};
for (const group of repeated) {
  for (const el of group) {
    if (inline(info.get(el).s)) { noteSkip(el, "part-drift: inline element"); continue; }
    if (screenParts.length >= 60) { noteSkip(el, "part-drift: 60-part capture limit"); continue; }
    const lead = kids.get(el)[0], lines = linesOf(el), controls = el.querySelectorAll(PART_CONTROLS).length;
    if (!lead && !lines && !controls && !el.matches(PART_CONTROLS + ",img,svg,video,canvas,iframe")) { noteSkip(el, "part-drift: empty repeated part"); continue; }
    const key = [regionOf(el), el.tagName.toLowerCase() + (el.getAttribute("role") || ""), el.parentElement.tagName.toLowerCase(), lead && !firstTextOf(lead) ? Math.round(info.get(lead).b.width / 4) * 4 : pictureLead(el), lines, controls, kids.get(el).map((c) => c.tagName).filter((tag, i, all) => tag !== all[i - 1]).join(), box.has(el), largestText(el)];
    const padding = PART_VALUES.slice(0, 4).map((spec) => rounded(spec.of(el))), gap = rounded(PART_VALUES[4].of(el)), radius = rounded(PART_VALUES[5].of(el));
    const sign = JSON.stringify([key, padding, gap, radius, rounded(PART_VALUES[6].of(el))]);
    if (seenParts.has(sign)) continue;
    seenParts.add(sign);
    screenParts.push({ key, at: gist(el), selector: pathOf(el), padding, gap, radius, offset: rounded(PART_VALUES[6].exact(el)) });
  }
}
const atRowEdge = (part, parts, side) => {
  const b = info.get(part).b, p = part.parentElement;
  if (!info.has(p) || Math.abs(side === "left" ? b.left - contentLeft(p) : contentRight(p) - b.right) > 1) return false;
  return parts.some((o) => {
    const ob = info.get(o).b;
    return o !== part && Math.min(b.bottom, ob.bottom) - Math.max(b.top, ob.top) > 1 && (side === "left" ? ob.left >= b.right - 0.5 : ob.right <= b.left + 0.5);
  });
};
const byRowEdge = (parts, spec) => {
  const edge = parts.filter((part) => spec.of(part) <= LIMITS.scale_px && atRowEdge(part, parts, spec.side));
  return [edge, parts.filter((part) => !edge.includes(part))];
};
const hasSpread = (parts, read) => {
  let lo = Infinity, hi = -Infinity, count = 0;
  for (const el of parts) { const v = read(el); if (v !== null) { count++; if (v < lo) lo = v; if (v > hi) hi = v; } }
  return count > 1 && hi - lo > LIMITS.scale_px;
};
const hasDrift = (parts) => PART_VALUES.some((spec) =>
  hasSpread(parts, spec.of) && (!spec.edge || byRowEdge(parts, spec).some((set) => hasSpread(set, spec.of)))
);
const driftOf = (parts) => {
  const best = new Map();
  for (const spec of PART_VALUES) {
    const read = spec.exact || spec.of;
    if (!hasSpread(parts, read)) continue;
    for (const set of spec.edge ? byRowEdge(parts, spec) : [parts]) {
      let sLo = Infinity, sHi = -Infinity, loEl = null, hiEl = null;
      const vals = [];
      for (const el of set) {
        const v = read(el);
        if (v === null) continue;
        vals.push(Math.round(v));
        if (v < sLo) { sLo = v; loEl = el; }
        if (v > sHi) { sHi = v; hiEl = el; }
      }
      const spread = vals.length > 1 ? sHi - sLo : 0;
      if (spread > LIMITS.scale_px && (!best.has(spec.what) || spread > best.get(spec.what).spread)) best.set(spec.what, { spread, side: spec.side, values: vals, lo: sLo, hi: sHi, loEl, hiEl });
    }
  }
  return best;
};
const kindOf = (el) => partShape(el) + (/grid/.test(info.get(el).s.display) ? "|grid" : /flex/.test(info.get(el).s.display) ? "|flex" : "|flow");
for (const group of repeated) {
  const bySign = new Map();
  for (const part of group) if (!inline(info.get(part).s)) bySign.set(partSign(part), [...(bySign.get(partSign(part)) || []), part]);
  for (const built of bySign.values()) {
    if (built.length < 2 || !hasDrift(built)) continue;
    const byShape = new Map();
    for (const part of built) byShape.set(kindOf(part), [...(byShape.get(kindOf(part)) || []), part]);
    for (const parts of byShape.values()) {
      if (parts.length < 2) continue;
      for (const [what, hit] of driftOf(parts)) {
        const at = gist(parts[0]), sideObj = hit.side ? { side: hit.side } : {};
        report(() => ({ rule: "part-drift", at, elements: [gist(hit.loEl), gist(hit.hiEl)], selectors: [pathOf(hit.loEl), pathOf(hit.hiEl)], what, ...sideObj, values: hit.values, pair: pairPx(hit.lo, hit.hi, LIMITS.scale_px), limit: LIMITS.scale_px }), { rule: "part-drift", at, what, ...sideObj, values: hit.values });
      }
    }
  }
}
}
"""


def spacing_script() -> str:
    """The spacing rules of a page, after the shared element pass."""
    return SPACING_JS.replace("SIDES_JSON", json.dumps(SIDES))
