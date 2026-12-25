"""Page script text for the screen-flash checks: the frame log of every page, the findings that read it, and the press-style reader."""

FRAME_LOG_JS = r"""const frames = [];
Object.defineProperty(window, "__heFrames", { value: frames });
const MEDIA = "img,svg,video,canvas,input,select,textarea";
const INSIDE = "main,article,section,aside,dialog,[role=main]";
const BARS = "header,nav,footer,aside";
const TABS = "[role=tablist]";
const OVERLAYS = "dialog,[role=dialog],[role=alertdialog]";
const REGION = "[role=tabpanel],section,article";
const BUSY = "[aria-busy=true],[role=progressbar],progress";
const VISIBLE = { checkOpacity: true, checkVisibilityCSS: true };
const LAID = { checkVisibilityCSS: true };
const drawn = (el) => {
  const s = getComputedStyle(el), b = el.getBoundingClientRect();
  return b.width > 1 && b.height > 1 && s.visibility !== "hidden" && s.display !== "none" && +s.opacity > 0;
};
const shownMedia = (root) => [root, ...[root, ...root.querySelectorAll("*")].flatMap((el) => (el.shadowRoot ? [el.shadowRoot] : []))]
  .flatMap((part) => [...part.querySelectorAll(MEDIA)]).filter((el) => el.checkVisibility(VISIBLE) && drawn(el));
const area = (el) => { const b = el.getBoundingClientRect(); return b.width * b.height; };
let canvasOn = false;
const canvasApp = (media) => media.length > 0 && media.every((el) => el.localName === "canvas") && Math.max(...media.map(area)) >= 0.5 * innerWidth * innerHeight;
const barText = (el) => (el.textContent || "").replace(/\s+/g, " ").trim().slice(0, 200);
const barTag = (el) => (el.matches(TABS) ? "tablist" : el.localName);
const barsOf = (node, outer, sheet) => {
  if (node.nodeType !== 1) return [];
  const bars = outer ? [] : node.matches(BARS) ? [node] : [...node.querySelectorAll(BARS)].filter((bar) => !bar.parentElement.closest(INSIDE + "," + BARS));
  if (sheet) return bars;
  if (node.matches(TABS)) return bars.length ? bars : [node];
  const tabs = node.firstElementChild ? [...node.querySelectorAll(TABS)].filter((list) => !list.parentElement.closest(OVERLAYS) && !bars.some((bar) => bar.contains(list))) : [];
  return tabs.length ? [...bars, ...tabs] : bars;
};
const removed = [], added = [];
const seen = new Set(), settled = new Map();
let hadMain = false, blankRun = null, busyRun = null, dropRun = null, dropKnown = "", visit = null, lastPath = null, pressedAt = null, pending = false, tick = 0;
const watch = (records) => {
  const now = performance.now();
  for (const m of records) {
    if (m.type === "attributes") continue;
    const at = m.target.nodeType === 1 ? m.target : null;
    const outer = Boolean(at && at.closest(INSIDE + "," + BARS)), sheet = Boolean(at && at.closest(OVERLAYS));
    for (const node of m.removedNodes) for (const el of barsOf(node, outer, sheet)) removed.push({ tag: barTag(el), id: el.id, text: barText(el), t: now, tick, paths: [lastPath, pressedAt] });
    for (const node of m.addedNodes) for (const el of barsOf(node, outer, sheet)) added.push({ el, t: now, tick });
  }
  schedule();
};
let region = null;
const panelsSeen = new WeakMap();
const renderedText = (el) => (el.checkVisibility(LAID) ? (el.innerText ?? "") : "");
const textIn = (el) => renderedText(el).trim().length;
const PRESSED = "button,[role=button]";
const slotParts = (host, still) => [...host.children].filter((el) => !still.has(el) && !el.matches(PRESSED));
const slotText = (host, still) => slotParts(host, still).reduce((sum, el) => sum + textIn(el) - [...el.querySelectorAll(PRESSED)].reduce((own, control) => own + textIn(control), 0), 0);
const wordsOf = (text) => new Set(text.toLowerCase().match(/\p{L}{2,}/gu));
const saysNews = (parts, known) => {
  const controls = parts.flatMap((el) => [...el.querySelectorAll(PRESSED)].map(renderedText));
  const held = wordsOf([known, "loading", ...controls].join(" "));
  return [...wordsOf(parts.map(renderedText).join(" "))].some((word) => !held.has(word));
};
const panelShown = (list, look = VISIBLE) => {
  const linked = [...list.querySelectorAll("[role=tab]")].map((tab) => document.getElementById(tab.getAttribute("aria-controls"))).filter(Boolean);
  return (linked.length ? linked : [...(list.parentElement?.querySelectorAll("[role=tabpanel]") ?? [])]).find((panel) => panel.checkVisibility(look));
};
let back = null;
const checkBack = () => {
  if (!back) return;
  if (back.panel.isConnected || !back.tab.isConnected || back.path !== location.pathname) { back = null; return; }
  const now = back.tab.getAttribute("aria-selected") === "true" && panelShown(back.list, LAID);
  if (now && now !== back.from) { frames.push({ kind: "tabpanel", t: back.t, id: back.panel.id }); back = null; }
};
const keepPanel = (tab, list, shown) => {
  const seen = panelsSeen.get(list) || new Map();
  panelsSeen.set(list, seen);
  const selected = list.querySelector("[role=tab][aria-selected=true]");
  if (selected === tab) return;
  if (selected && shown) seen.set(selected, { panel: shown, path: location.pathname });
  const held = seen.get(tab);
  back = held && held.path === location.pathname && !held.panel.isConnected ? { panel: held.panel, path: held.path, tab, list, from: shown, t: performance.now() } : null;
};
const use = (event) => {
  const used = event.target instanceof Element ? event.target : null;
  const tab = used && used.closest("[role=tab]");
  if (!used || (event.type === "keydown" && !tab && event.key !== "Enter" && event.key !== " ")) return;
  pressedAt = location.pathname;
  const list = tab && tab.closest(TABS);
  const part = list ? panelShown(list) : used.closest(REGION);
  if (list) keepPanel(tab, list, part);
  region = null;
  if (!part || !part.parentElement || !part.parentElement.closest("main,[role=main]")) return;
  const host = part.parentElement;
  const still = new Set([...host.children].filter((el) => el !== part && !el.matches("[role=tabpanel]")));
  const known = slotParts(host, still).map(renderedText).join(" ");
  region = { host, still, used: part, known, path: location.pathname, part: part.matches("[role=tabpanel]") ? "tabpanel" : part.localName, before: slotText(host, still), t: performance.now(), run: null };
};
addEventListener("pointerdown", use, true);
addEventListener("keydown", use, true);
const sampleRegion = (now) => {
  if (!region) return;
  const moved = region.path !== location.pathname;
  const dismissed = region.part === "article" && !region.used.isConnected;
  if (dismissed && region.run) region.run.news = true;
  if (dismissed || !region.host.isConnected || (moved && !visit.revisit)) { region = null; return; }
  if (moved) {
    region.path = location.pathname;
    region.known += " " + visit.known;
    if (region.run) region.run.path = region.path;
  }
  const size = slotText(region.host, region.still);
  if (region.run) {
    if (size >= TEXT_SHARE * region.before) { region.run.back = now; region.run = null; }
  } else if (now - region.t > REMOUNT_MS) region = null;
  else if (size < TEXT_SHARE * region.before) {
    region.run = { kind: "region", t: now, path: region.path, part: region.part };
    frames.push(region.run);
  }
  if (region?.run && !region.run.news) region.run.news = saysNews(slotParts(region.host, region.still), region.known);
};
const sample = () => {
  pending = false;
  if (!document.body) { schedule(); return; }
  const now = performance.now();
  tick++;
  for (const entry of added.splice(0)) {
    const text = entry.el.isConnected ? barText(entry.el) : "";
    const at = removed.findIndex((r) => text && r.tag === barTag(entry.el) && r.text === text && entry.t - r.t <= REMOUNT_MS);
    if (at < 0) continue;
    const [gone] = removed.splice(at, 1);
    const otherPath = gone.tag === "tablist" && gone.paths.some((from) => from !== null && from !== location.pathname);
    if (entry.tick > gone.tick && !otherPath) frames.push({ kind: "remount", t: now, since: gone.t, tag: gone.tag, id: gone.id });
  }
  while (removed.length && now - removed[0].t > REMOUNT_MS) removed.shift();
  const main = document.querySelector("main,[role=main]");
  if (main) hadMain = true;
  const root = main || (hadMain ? null : document.body);
  const text = root && root.checkVisibility(VISIBLE) ? root.innerText : "";
  const media = root && !/\S/.test(text) ? shownMedia(root) : [];
  const app = canvasApp(media);
  if (app !== canvasOn) { canvasOn = app; frames.push({ kind: "canvas", t: now, on: app }); }
  const blank = !root || !(/\S/.test(text) || media.length);
  if (blank) {
    if (!blankRun) { blankRun = { kind: "blank", t: now, frames: 0 }; frames.push(blankRun); }
    blankRun.frames++;
  } else blankRun = null;
  const path = location.pathname;
  if (path !== lastPath) { visit = { revisit: seen.has(path), t: now, known: settled.get(path) || "" }; seen.add(path); lastPath = path; busyRun = null; dropRun = null; }
  const size = text.length, held = settled.get(path) || "", before = held.length;
  const busy = Boolean(root) && [...(root.matches(BUSY) ? [root] : []), ...root.querySelectorAll(BUSY)].some(drawn);
  const run = (kind) => ({ kind, t: now, path, revisit: visit.revisit, visitT: visit.t, before, size });
  if (busy && size < TEXT_SHARE * before) {
    dropRun = null;
    if (!busyRun) { busyRun = run("loading"); frames.push(busyRun); }
    busyRun.size = Math.min(busyRun.size, size);
  } else {
    busyRun = null;
    if (!blank) {
      if (dropRun && size >= TEXT_SHARE * dropRun.before) { dropRun.back = now; dropRun = null; }
      else if (size < TEXT_SHARE * before) { dropRun = run("drop"); dropKnown = held; frames.push(dropRun); }
      if (dropRun && !dropRun.news) dropRun.news = saysNews([root], dropKnown);
      settled.set(path, text);
    }
  }
  sampleRegion(now);
  checkBack();
  if (blank || busy || removed.length) schedule();
};
const schedule = () => { if (!pending) { pending = true; requestAnimationFrame(sample); } };
new MutationObserver(watch).observe(document, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["hidden", "aria-busy", "class", "style", "open"] });
addEventListener("load", schedule);
schedule();
"""
FLASH_FINDINGS_JS = r"""const firstAction = taken.length ? taken[0].t : Infinity;
const looksPrivate = (part) => { let plain = part; try { plain = decodeURIComponent(part); } catch { plain = part; } return hide(plain) !== plain || /^[0-9a-f-]{8,}$/i.test(plain) || /^\d{5,}$/.test(plain) || (plain.length >= 16 && /\d/.test(plain)); };
const shownPath = (path) => path.split("/").map((part) => (looksPrivate(part) ? "[hidden]" : part)).join("/");
for (const entry of window.__heFrames) {
  if (entry.kind === "blank" && entry.t > firstAction && entry.frames >= LIMITS.blank_frames) found.push({ rule: "blank-main", at: "main", frames: entry.frames });
  const redrawn = entry.kind === "remount" && !(["aside", "tablist"].includes(entry.tag) && taken.some((c) => c.t > entry.since && c.t < entry.t));
  if (redrawn && entry.since > firstAction) found.push({ rule: "frame-remount", at: entry.id ? `${entry.tag}#${hide(entry.id)}` : entry.tag });
  const keptPath = (e) => taken.some((c) => c.t > e.visitT && c.t < e.t);
  const placeholder = entry.kind === "drop" && entry.back && !entry.news && !taken.some((c) => c.t > entry.t && c.t < entry.back);
  if ((entry.kind === "loading" || placeholder) && entry.t > firstAction && (entry.revisit ? entry.visitT > firstAction : keptPath(entry))) found.push({ rule: "page-loading", at: shownPath(entry.path) });
  if (entry.kind === "tabpanel" && entry.t > firstAction) {
    const at = entry.id ? `tabpanel#${hide(entry.id)}` : "tabpanel";
    if (!found.some((item) => item.rule === "frame-remount" && item.at === at)) found.push({ rule: "frame-remount", at, why: "a tab panel was mounted again on the way back; keep a shown panel mounted and hide it" });
  }
}
for (const entry of window.__heFrames) {
  if (entry.kind !== "region" || !entry.back || entry.news || entry.t <= firstAction || taken.some((c) => c.t > entry.t && c.t < entry.back)) continue;
  const at = shownPath(entry.path);
  if (!found.some((item) => item.rule === "page-loading" && item.at === at)) found.push({ rule: "page-loading", at, part: entry.part });
}
"""
PRESS_STYLE_JS = r"""const PRESS_PROPS = /^(transform|scale|translate|rotate|opacity|filter|box-shadow|color|border-color|border-(top|right|bottom|left)-color|background.*)$/;
const HOVERING = /(any-)?hover\s*(\)|:\s*hover)|(any-)?pointer\s*:\s*fine/;
const PHONE_ONLY = /\((any-)?(hover\s*:\s*none|pointer\s*:\s*(coarse|none))\)/g;
const mediaOut = (media) => { const text = media ? media.mediaText : ""; return HOVERING.test(text) || (text !== "" && !matchMedia(text.replace(PHONE_ONLY, "(min-width:0px)")).matches); };
const ACTIVE = /:active(?![-\w])/;
const splitTop = (text) => {
  const out = [];
  let depth = 0, cur = "";
  for (const ch of text) {
    if (ch === "(" || ch === "[") depth++;
    if (ch === ")" || ch === "]") depth--;
    if (ch === "," && depth === 0) { out.push(cur.trim()); cur = ""; } else cur += ch;
  }
  if (cur.trim()) out.push(cur.trim());
  return out;
};
const nestedIn = (sel, host) => splitTop(sel).map((s) => (s.includes("&") ? s.replaceAll("&", `:is(${host})`) : `:is(${host}) ${s}`)).join(", ");
const FUNCTIONAL = /^:(?:is|where)\((.*)\)$/s;
const balanced = (text) => { let depth = 0; for (const ch of text) { if (ch === "(") depth++; if (ch === ")" && --depth < 0) return false; } return depth === 0; };
const activePrefixes = (sel) => {
  const inner = FUNCTIONAL.exec(sel);
  return (inner && balanced(inner[1]) ? splitTop(inner[1]) : [sel]).map(activePrefix).filter(Boolean);
};
const activePrefix = (sel) => {
  let depth = 0, from = 0, end = -1;
  const close = (to) => { if (ACTIVE.test(sel.slice(from, to))) end = to; };
  for (let i = 0; i < sel.length; i++) {
    const ch = sel[i];
    if (ch === "(" || ch === "[") depth++;
    else if (ch === ")" || ch === "]") depth--;
    else if (depth === 0 && /[\s>+~]/.test(ch)) { close(i); from = i + 1; }
  }
  close(sel.length);
  return end < 0 ? null : sel.slice(0, end).replace(/::[\w-]+(\([^)]*\))?$/, "");
};
const pressing = [];
const pressWith = (props, host) => { if (props.some((p) => PRESS_PROPS.test(p))) pressing.push(...splitTop(host).flatMap(activePrefixes)); };
const stylesheetDeclarations = memo((root) => {
  const entries = [];
  const walkRules = (list, host, conditions) => {
    for (const rule of list) {
      try {
        const nested = rule.media || rule instanceof CSSSupportsRule ? [...conditions, rule] : conditions;
        if (rule.styleSheet) walkRules(rule.styleSheet.cssRules, host, nested);
        else if (rule.selectorText !== undefined) {
          const selector = host ? nestedIn(rule.selectorText, host) : rule.selectorText;
          entries.push({ selector, style: rule.style, conditions });
          walkRules(rule.cssRules || [], selector, conditions);
        } else if (typeof CSSNestedDeclarations !== "undefined" && rule instanceof CSSNestedDeclarations) {
          if (host) entries.push({ selector: host, style: rule.style, conditions });
        } else if (rule.cssRules) walkRules(rule.cssRules, host, nested);
      } catch { continue; }
    }
  };
  for (const sheet of [...(root.styleSheets || []), ...(root.adoptedStyleSheets || [])]) {
    try { if (!sheet.disabled) walkRules(sheet.cssRules, "", [sheet]); } catch { continue; }
  }
  return entries;
});
for (const { selector, style, conditions } of stylesheetDeclarations(document)) {
  if (!conditions.some((rule) => mediaOut(rule.media))) pressWith([...style], selector);
}
const pressed = pressing
  .map((sel) => sel.replace(/:active(?![-\w])/g, ":is(*)"))
  .filter((sel) => { try { document.createDocumentFragment().querySelector(sel); return true; } catch { return false; } })
  .join(",");
const buttonLink = (el) => { const s = getComputedStyle(el); return opaque(s.backgroundColor) || s.backgroundImage !== "none" || s.boxShadow !== "none" || (s.borderTopWidth !== "0px" && s.borderTopStyle !== "none"); };
for (const el of controls) {
  const button = el.matches("button,[role=button],input[type=button],input[type=submit],input[type=reset]") || (el.tagName === "A" && buttonLink(el));
  if (!button || el.matches(":disabled") || el.getAttribute("aria-disabled") === "true") continue;
  if (!pressed || !el.matches(pressed)) found.push(markSpot(el, { rule: "press-style", at: name(el) }));
}
"""


def frame_log(remount_ms: float, text_share: float) -> str:
    """The part of the hold script that logs blank frames, redrawn bars and page-level loading states."""
    return FRAME_LOG_JS.replace("REMOUNT_MS", str(remount_ms)).replace(
        "TEXT_SHARE", str(text_share)
    )
