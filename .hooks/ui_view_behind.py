"""The page behind an open modal dialog, for the same-on-base compare of `look` only: the box of each element outside the dialog, the area of each dialog and the names on the top dialog. No measured rule, finding or reviewer fact reads them. Also the layers over a text that paint nothing, for the base comparison."""

BEHIND_JS = r"""const behindModal = () => {
  const inside = modals.flatMap((dialog) => [dialog, ...dialog.querySelectorAll("*")]);
  const unread = (el) => el.shadowRoot || el.localName.includes("-") || el.matches("iframe,frame,object,embed");
  if (!modal || inside.some(unread)) return {};
  const painted = (el) => {
    const b = el.getBoundingClientRect();
    return el.checkVisibility({ opacityProperty: true, visibilityProperty: true }) && !cutOut(getComputedStyle(el))
      && b.right + scrollX > 0 && b.bottom + scrollY > 0 && b.width > 1 && b.height > 1;
  };
  const listed = (el) => el.matches(CONTROLS) || ownText(el)
    || (el.matches("img,video,canvas,svg") && !el.closest(CONTROLS) && !el.parentElement.closest("svg"));
  const rowOf = (el) => {
    const b = el.getBoundingClientRect(), room = roomOf(el);
    const cut = [b.left < room.left - 1, b.top < room.top - 1, b.right > room.right + 1, b.bottom > room.bottom + 1].indexOf(true);
    return [name(el), Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height), cut < 0 ? "" : room.by[cut] || "the window"];
  };
  const areaOf = (dialog) => {
    let { left, top, right, bottom } = dialog.getBoundingClientRect();
    for (const el of dialog.querySelectorAll("*")) {
      if (!painted(el)) continue;
      const b = el.getBoundingClientRect(), room = roomOf(el);
      const seen = room === viewPort ? b : { left: Math.max(b.left, room.left), top: Math.max(b.top, room.top), right: Math.min(b.right, room.right), bottom: Math.min(b.bottom, room.bottom) };
      if (seen.right <= seen.left || seen.bottom <= seen.top) continue;
      left = Math.min(left, seen.left); top = Math.min(top, seen.top);
      right = Math.max(right, seen.right); bottom = Math.max(bottom, seen.bottom);
    }
    const x = Math.floor(left), y = Math.floor(top);
    return [x, y, Math.ceil(right) - x, Math.ceil(bottom) - y];
  };
  // A text that a style sheet draws, and one that an SVG takes from another part of the page. What cannot be read exactly leaves the page behind out of the record.
  let unclear = false;
  const drawn = (el, part) => {
    const said = getComputedStyle(el, part).content;
    if (/^(none|normal)$/.test(said)) return "";
    let text = "";
    const rest = said.replace(/url\("(?:\\.|[^"\\])*"\)/g, "").replace(/"((?:\\.|[^"\\])*)"|attr\(([\w-]+)\)/g, (_, held, at) => {
      text += at ? el.getAttribute(at) || "" : held.replace(/\\(?:([0-9a-f]{1,6}) ?|(.))/gi, (_, code, sign) => (code ? String.fromCodePoint(parseInt(code, 16)) : sign));
      return "";
    });
    if (rest.trim()) unclear = true;
    return text;
  };
  const target = (el) => {
    const at = el.getAttribute("href") || el.getAttribute("xlink:href") || "";
    const part = at.startsWith("#") ? document.getElementById(at.slice(1)) : null;
    if (!part) unclear = true;
    return part;
  };
  const texts = new Map();
  const whole = (el) => {
    if (texts.has(el)) return texts.get(el);
    texts.set(el, "");
    const marked = getComputedStyle(el);
    if (marked.display === "list-item" && (/["(]/.test(marked.listStyleType) || /["(]/.test(getComputedStyle(el, "::marker").content))) unclear = true;
    const part = el.localName === "use" ? target(el) : null;
    const inner = [...el.childNodes].map((node) => (node.nodeType === 3 ? node.nodeValue
      : node.nodeType !== 1 || node.matches("script,style,template,noscript,title,desc,defs,symbol") || getComputedStyle(node).display === "none" ? "" : whole(node)));
    const text = drawn(el, "::before") + (part ? whole(part) : "") + inner.join("") + drawn(el, "::after");
    texts.set(el, text);
    return text;
  };
  const titles = (el) => { const part = el.localName === "use" && target(el); return part ? [...part.querySelectorAll("title,desc")].map((at) => at.textContent) : []; };
  const spoken = (el) => [drawn(el, "::before"), drawn(el, "::after"), ...titles(el),
    ...["aria-label", "aria-valuetext", "aria-description", "placeholder", "title", "alt", "label"].map((at) => el.getAttribute(at)),
    el.matches("input[type=button],input[type=submit],input[type=reset]") ? el.value : "",
    (el.getAttribute("aria-labelledby") || "").split(/\s+/).map((id) => document.getElementById(id)?.textContent || "").join(" "),
    el.innerText === undefined ? el.textContent : ""];
  const recorded = (text) => firstChars(hide(text.trim()));
  const onDialog = inside.filter((el) => !el.matches("script,style,template,noscript"))
    .flatMap((el) => [name(el), ...spoken(el).filter((text) => text?.trim()).map(recorded)]);
  const outside = [...document.body.querySelectorAll("*")].filter((el) => !modal.contains(el) && !framed.has(el) && listed(el) && painted(el));
  const behind = outside.map(rowOf);
  // A typed value is personal data: it is compared here and never recorded.
  const plain = (text) => text.replace(/\s+/g, " ").trim().toLowerCase();
  const typed = new Set(inside.filter((el) => el.matches("textarea,input:not([type=checkbox],[type=radio],[type=button],[type=submit],[type=reset],[type=image],[type=hidden])"))
    .flatMap((el) => { const value = plain(recorded(el.value)); return [value, value.replace(/ #\d+$/, "")]; }));
  // The whole text of an element, its drawn parts too, is compared without spaces and hidden signs, and never recorded.
  const solid = (text) => text.replace(/[\s\u00ad\u200b-\u200d\u2060\ufeff]+/g, "").toLowerCase();
  const drawnTexts = new Set(inside.flatMap((el) => [whole(el), ...spoken(el)]).filter(Boolean).map((text) => solid(hide(text))));
  if (unclear) return {};
  const onIt = (at) => { const key = solid(at); return drawnTexts.has(key) || (Array.from(at).length > 29 && [...drawnTexts].some((text) => text.startsWith(key))); };
  const held = behind.map(([at]) => at).filter((at) => typed.has(plain(at)) || onIt(at) || onIt(at.replace(/ #\d+$/, "")));
  return { behind, dialog: modals.map(areaOf), dialogNames: [...new Set([...onDialog, ...held])] };
};
"""


# Whether each layer over a text paints nothing: a press area with no paint hides no word. What cannot be read exactly counts as paint.
CLEAR_COVER_JS = r"""const lengths = (...values) => values.flatMap((value) => value.match(/-?[\d.]+(?=px)/g) ?? []).reduce((sum, value) => sum + Math.abs(value), 0);
const outlined = (s) => s.outlineStyle !== "none" && parseFloat(s.outlineWidth) > 0 && opaque(s.outlineColor);
const surfaced = (n, s) => visibleFill(n, s) || edged(s) || s.boxShadow !== "none" || s.borderImageSource !== "none" || outlined(s);
const outreach = (s) => lengths(s.boxShadow, s.filter, outlined(s) ? s.outlineWidth + " " + s.outlineOffset : "");
const overlaid = (n) => n.matches(":modal,:popover-open,:fullscreen");
// How far the shapes of an icon whose overflow is visible reach past its box, their strokes included.
const iconReach = (svg, b) => Math.max(0, ...[...svg.querySelectorAll("*")].filter((n) => n.getClientRects().length).map((n) => {
  const r = n.getBoundingClientRect(), stroke = lengths(getComputedStyle(n).strokeWidth) * Math.abs(n.getScreenCTM?.()?.a ?? 1);
  return stroke + Math.max(b.left - r.left, b.top - r.top, r.right - b.right, r.bottom - b.bottom);
}));
// How far outside its own box an element can paint: -1 for no paint, Infinity when its place cannot be read.
const paintReach = memo((n) => {
  const s = getComputedStyle(n), b = n.getBoundingClientRect(), shown = visiblePaint(n), boxless = boxlessPaint(n, s);
  if (!boxless && !n.checkVisibility({ opacityProperty: true })) return -1;
  if (n.shadowRoot || n.localName.includes("-") || (overlaid(n) && visibleFill(document.body, getComputedStyle(n, "::backdrop")))) return Infinity;
  let reach = shown && surfaced(n, s) ? outreach(s) : -1;
  if (n.matches("iframe,frame,object,embed,input,select,textarea,meter,progress")) reach = Math.max(reach, 0);
  if (n.matches("svg")) reach = Math.max(reach, outreach(s) + (s.overflow === "visible" ? iconReach(n, b) : 0));
  if (s.display === "list-item" && shown && (/["(]/.test(s.listStyleType) || getComputedStyle(n, "::marker").content !== "normal")) return Infinity;
  for (const p of generatedParts(n)) {
    if (!surfaced(n, p) && /^(""|'')$/.test(p.content)) continue;
    const spills = n.scrollWidth > n.clientWidth + 1 || n.scrollHeight > n.clientHeight + 1;
    if (boxless || partCanExtend(p) || p.float !== "none" || (n.clientWidth && spills)) return Infinity;
    const wide = lengths(p.width, p.paddingLeft, p.paddingRight, p.borderLeftWidth, p.borderRightWidth, p.marginLeft, p.marginRight);
    const high = lengths(p.height, p.paddingTop, p.paddingBottom, p.borderTopWidth, p.borderBottomWidth, p.marginTop, p.marginBottom, p.verticalAlign);
    reach = Math.max(reach, outreach(p) + Math.max(0, wide - b.width, high - b.height));
  }
  return reach;
});
const pressless = (s) => s.pointerEvents === "none";
// Paint that takes no press is in no list of what lies at a point.
const unpressed = memo((root) => [...root.querySelectorAll("*")].filter((n) => pressless(getComputedStyle(n)) || overlaid(n) || generatedParts(n).some(pressless)));
const clearOver = (el, x, y) => {
  const b = el.getBoundingClientRect();
  const zone = { left: b.left + 1, right: b.right - 1, top: b.top + b.height / 4, bottom: b.bottom - b.height / 4 };
  const meets = (r, by = 0) => r.left - by < zone.right && r.right + by > zone.left && r.top - by < zone.bottom && r.bottom + by > zone.top;
  const words = (n) => [...n.childNodes].some((node) => {
    if (node.nodeType !== 3 || !node.nodeValue.trim()) return false;
    const range = document.createRange();
    range.selectNodeContents(node);
    return [...range.getClientRects()].some((r) => meets(r));
  });
  const clear = (n) => {
    const reach = paintReach(n);
    if (reach === Infinity || (reach >= 0 && meets(n.getBoundingClientRect(), reach))) return false;
    const s = getComputedStyle(n);
    return !(visiblePaint(n) || (boxlessPaint(n, s) && s.visibility === "visible")) || !words(n);
  };
  const overAncestor = (n) => generatedParts(n).some((p) => pressless(p) && (partCanExtend(p) || p.float !== "none") && (surfaced(n, p) || !/^(""|'')$/.test(p.content)));
  if (unpressed(document.documentElement).some((n) => !el.contains(n) && (n.contains(el) ? overAncestor(n) : !clear(n)))) return false;
  for (const hit of document.elementsFromPoint(x, y)) {
    if (el.contains(hit)) return true;
    if (hit.contains(el)) return false;
    let top = hit;
    if (!clear(top)) return false;
    while (!top.parentElement.contains(el)) top = top.parentElement;
    if (![top, ...top.querySelectorAll("*")].every(clear)) return false;
  }
  return false;
};
"""


def joined(view_js: str) -> str:
    """The view script with its parts: the page behind a dialog, SVG paint, and the layers with no paint."""
    from ui_view_svg import SVG_PAINT_JS

    return (BEHIND_JS + view_js.replace("CLEAR_COVER_JS", CLEAR_COVER_JS)).replace(
        "SVG_PAINT_JS", SVG_PAINT_JS
    )
