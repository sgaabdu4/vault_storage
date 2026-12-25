"""The view facts of a capture: for each measured element, its box, whether the window and every clipping box show it whole, and what covers its centre."""

VIEW_RULES = {"covered-text": "Widths", "clipped-menu": "Widths"}
_VIEW_JS = r"""const viewPort = { left: 0, top: 0, right: innerWidth, bottom: innerHeight, by: ["", "", "", ""], of: [null, null, null, null] };
const viewRooms = new Map(), viewInsides = new Map();
const pageBox = (n) => n === document.body || n === document.documentElement;
const holdsFixed = (t) => [t.transform, t.translate, t.scale, t.rotate, t.filter, t.backdropFilter, t.perspective].some((value) => value !== "none") || /paint|layout|strict|content/.test(t.contain) || /transform|filter|perspective/.test(t.willChange);
const holderOf = (el, s) => {
  if (s.position !== "absolute" && s.position !== "fixed") return el.parentElement;
  let n = el.parentElement;
  while (n && !pageBox(n)) { const t = getComputedStyle(n); if ((s.position === "absolute" && t.position !== "static") || holdsFixed(t)) return n; n = n.parentElement; }
  return null;
};
const viewportAnchor = memo((el) => {
  const style = getComputedStyle(el);
  if (style.position === "fixed" && !el.offsetParent && !holderOf(el, style)) return el;
  return el.parentElement ? viewportAnchor(el.parentElement) : null;
});
const roomOf = (el) => {
  if (!viewRooms.has(el)) {
    const s = getComputedStyle(el), holder = holderOf(el, s);
    viewRooms.set(el, holder && !pageBox(holder) ? insideOf(holder) : viewPort);
  }
  return viewRooms.get(el);
};
const insideOf = (n) => {
  if (!viewInsides.has(n)) {
    const room = roomOf(n), s = getComputedStyle(n), cutX = s.overflowX !== "visible", cutY = s.overflowY !== "visible";
    if (!cutX && !cutY) viewInsides.set(n, room);
    else {
      const b = n.getBoundingClientRect(), left = b.left + n.clientLeft, top = b.top + n.clientTop;
      const own = [left, top, left + n.clientWidth, top + n.clientHeight], keep = [room.left, room.top, room.right, room.bottom];
      const by = [...room.by], of = [...room.of], who = name(n);
      [0, 1, 2, 3].forEach((i) => { if (i % 2 ? cutY : cutX) { const tighter = i < 2 ? own[i] > keep[i] : own[i] < keep[i]; if (tighter) { keep[i] = own[i]; by[i] = who; of[i] = n; } } });
      viewInsides.set(n, { left: keep[0], top: keep[1], right: keep[2], bottom: keep[3], by, of });
    }
  }
  return viewInsides.get(n);
};
const pageScroller = document.scrollingElement;
const VIEW_CONTROLS = (CONTROLS + ",summary,label[for],label:has(input:not([type=hidden]),select,textarea),[role=tab],[role=switch],[role=checkbox],[role=radio],[role=slider],[role=combobox],[role=textbox],[role=spinbutton],[role=menuitem],[role=menuitemcheckbox],[role=menuitemradio],[role=option],[role=treeitem],[contenteditable]:not([contenteditable=false])").replaceAll("[role=", "[role~=");
const NOTICE_ROLES = "[role~=status],[role~=alert]";
const rootOverflow = getComputedStyle(document.documentElement);
const bodyOverflowPropagates = rootOverflow.overflowX === "visible" && rootOverflow.overflowY === "visible"
  && rootOverflow.contain === "none" && getComputedStyle(document.body).contain === "none";
const pageCanClearBar = () => pageScroller.scrollHeight > innerHeight + 1 && !/hidden|clip/.test(
  bodyOverflowPropagates ? getComputedStyle(document.body).overflowY : rootOverflow.overflowY);
const isInnerScrollBox = (n) => n !== pageScroller && n !== document.documentElement
  && (n !== document.body || !bodyOverflowPropagates);
const stickyScroller = (el) => {
  for (let n = el.parentElement; n && isInnerScrollBox(n); n = n.parentElement) {
    const s = getComputedStyle(n);
    if (s.display !== "contents" && s.overflowY !== "visible" && s.overflowY !== "clip") return n;
  }
  return pageScroller;
};
const scrollerTop = (scroller) => scroller === pageScroller ? 0 : scroller.getBoundingClientRect().top + scroller.clientTop;
const movesTextUp = (scroller) => {
  for (let n = scroller; n; n = n.parentElement) {
    const s = getComputedStyle(n), [x, y = x] = s.scale.split(" ");
    if (parseFloat(y) <= 0 || s.rotate !== "none" || (s.transform !== "none" && new DOMMatrixReadOnly(s.transform).m22 <= 0)) return false;
  }
  return true;
};
const movesWithScroller = (el, scroller, style, top, distance) => {
  for (let n = el; n !== scroller; n = n.parentElement) {
    const s = getComputedStyle(n);
    if (s.position === "fixed" && !n.offsetParent) return false;
    if ((s.position === "absolute" || s.position === "fixed") && scroller !== pageScroller && !scroller.contains(n.offsetParent ?? null)) return false;
    if (s.position === "absolute" && scroller === document.body && scroller !== pageScroller
      && n.offsetParent === scroller && style.position === "static" && !holdsFixed(style)) return false;
    if (s.position === "sticky" && stickyScroller(n) === scroller) {
      const box = n.getBoundingClientRect();
      if (s.bottom !== "auto") {
        const pin = top + scroller.clientHeight - parseFloat(s.bottom);
        if (!s.bottom.endsWith("px") || box.bottom >= pin - 1) return false;
      }
      if (s.top !== "auto") {
        const pin = top + parseFloat(s.top);
        if (!s.top.endsWith("px") || box.top < pin + distance) return false;
      }
    }
  }
  return true;
};
const scrollCanClear = (el, scroller, box, edgesFor, travel = Infinity) => {
  const style = getComputedStyle(scroller);
  const scrollable = scroller === pageScroller ? pageCanClearBar() : scrollsY(scroller, style);
  if (!scrollable) return false;
  const verticalWriting = style.writingMode !== "horizontal-tb";
  const reverse = (style.display === "flex" || style.display === "inline-flex")
    && style.flexDirection === (verticalWriting ? "row-reverse" : "column-reverse");
  const snap = style.scrollSnapType.split(" ", 1)[0];
  if (reverse || snap === "y" || snap === "both" || snap === (verticalWriting ? "inline" : "block")) return false;
  if (!movesTextUp(scroller) || (scroller !== pageScroller && Math.abs(scroller.getBoundingClientRect().height - scroller.offsetHeight) > 1)) return false;
  const fragments = textFragments(el, box, scroller), top = scrollerTop(scroller);
  if (!fragments) return false;
  const port = scroller === pageScroller ? { top, bottom: innerHeight } : clipBounds(
    { top, bottom: top + scroller.clientHeight }, scroller, document.body);
  const remaining = scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop;
  const visibleTop = Math.max(0, port.top);
  for (const fragment of fragments) {
    const { moving, fixed, uncertain } = edgesFor(fragment, scroller);
    if (uncertain) return false;
    const edge = Math.min(moving, fixed, port.bottom);
    const shift = fragment.bottom - edge;
    if (shift <= 0) continue;
    if (fragment.bottom - moving > travel || shift > remaining || fragment.top - shift < visibleTop || !fragment.owner
      || !movesWithScroller(fragment.owner, scroller, style, top, shift)) return false;
  }
  return true;
};
const inFlowBox = (el) => {
  const s = getComputedStyle(el);
  return el.getClientRects().length && s.cssFloat === "none" && !/^(absolute|fixed)$/.test(s.position);
};
const previousFlowBox = (el, parent) => {
  for (let n = el; n !== parent;) {
    if (!n.previousSibling) { n = n.parentElement; continue; }
    n = n.previousSibling;
    if (n.nodeType === Node.TEXT_NODE && n.nodeValue.trim()) return n;
    if (!(n instanceof Element)) continue;
    const [box] = getComputedStyle(n).display === "contents" ? lastFlowNode(n) : [n];
    if (box && (!(box instanceof Element) || inFlowBox(box))) return box;
  }
  return null;
};
const flowChildren = (el) => [...el.children].flatMap((n) => getComputedStyle(n).display === "contents" ? flowChildren(n) : [n]);
const hasAnonymousItem = (el) => [...el.childNodes].some((node) =>
  node.nodeType === Node.TEXT_NODE ? !!node.nodeValue.trim()
    : node instanceof Element && getComputedStyle(node).display === "contents" && hasAnonymousItem(node));
const flexOrder = (parent) => flowChildren(parent).filter(inFlowBox)
  .sort((a, b) => +getComputedStyle(a).order - +getComputedStyle(b).order);
const lastFlowNode = (el) => [...el.childNodes].flatMap((node) => {
  if (node.nodeType === Node.TEXT_NODE) return node.nodeValue.trim() ? [node] : [];
  if (!(node instanceof Element)) return [];
  if (getComputedStyle(node).display === "contents") return lastFlowNode(node);
  return inFlowBox(node) ? [node] : [];
}).slice(-1);
const adjoiningMargin = (previous, following) => {
  let positive = Math.max(0, following), negative = Math.min(0, following);
  for (let n = previous; n;) {
    const s = getComputedStyle(n);
    if (n !== previous && s.display.startsWith("inline")) break;
    const margin = parseFloat(s.marginBottom) || 0;
    positive = Math.max(positive, margin);
    negative = Math.min(negative, margin);
    if (s.display !== "block" || !/^(visible|clip)$/.test(s.overflowY) || parseFloat(s.paddingBottom)
      || parseFloat(s.borderBottomWidth) || parseFloat(s.minHeight) || /layout|paint|content|strict/.test(s.contain)
      || n.computedStyleMap().get("height")?.value !== "auto") break;
    [n] = lastFlowNode(n);
    if (!(n instanceof Element)) break;
  }
  return positive + negative;
};
const gapLength = (gap, height) => {
  if (gap instanceof CSSUnitValue) return gap.unit === "percent" ? gap.value * height / 100 : gap.unit === "number" ? gap.value : gap.to("px").value;
  if (gap instanceof CSSMathSum) return [...gap.values].reduce((sum, term) => sum + gapLength(term, height), 0);
  if (gap instanceof CSSMathNegate) return -gapLength(gap.value, height);
  if (gap instanceof CSSMathMin) return Math.min(...[...gap.values].map((term) => gapLength(term, height)));
  if (gap instanceof CSSMathMax) return Math.max(...[...gap.values].map((term) => gapLength(term, height)));
  if (gap instanceof CSSMathClamp) return Math.max(gapLength(gap.lower, height), Math.min(gapLength(gap.value, height), gapLength(gap.upper, height)));
  return 0;
};
const columnGap = (el) => {
  const gap = el.computedStyleMap().get("row-gap");
  if (gap instanceof CSSKeywordValue || gap.unit === "px") return gapLength(gap, 0);
  for (let n = el; ; n = n.parentElement) {
    const height = n.computedStyleMap().get("height");
    const relativeHeight = height?.unit === "percent" || (height instanceof CSSMathValue && /%/.test(height.toString()));
    if (height?.unit === "px" || (n === document.documentElement && relativeHeight)) {
      const style = getComputedStyle(el);
      return gapLength(gap, el.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom));
    }
    const parent = n.parentElement && getComputedStyle(n.parentElement), style = getComputedStyle(n);
    const alignment = style.alignSelf === "auto" ? parent?.alignItems : style.alignSelf;
    const flexSized = height?.value === "auto" && parent && /^(inline-)?flex$/.test(parent.display)
      && parent.writingMode === "horizontal-tb" && (parent.flexDirection.startsWith("column")
        ? +style.flexGrow > 0 || /(?:px|%)$/.test(style.flexBasis) : parent.flexWrap === "nowrap" && /^(normal|stretch)$/.test(alignment));
    if (n === document.documentElement || (!relativeHeight && !flexSized)) return gapLength(gap, 0);
  }
};
const axisTransform = (transform) => {
  const matrix = new DOMMatrix(transform === "none" ? undefined : transform);
  const axes = { x: matrix.m41, y: matrix.m42, scaleX: matrix.m11, scaleY: matrix.m22 };
  matrix.m11 = matrix.m22 = 1;
  matrix.m41 = matrix.m42 = matrix.m43 = 0;
  return matrix.isIdentity ? axes : null;
};
const layoutTop = (el, style) => {
  const matrix = axisTransform(style.transform);
  if (!matrix || style.rotate !== "none") return Infinity;
  const [first, second = first] = (style.scale === "none" ? "1" : style.scale).split(" ");
  const scale = Number(second), height = el.offsetHeight;
  const [, vertical = "0px"] = cssParts(style.translate);
  const [, origin] = cssParts(style.transformOrigin);
  const shift = styleLength(vertical, height) + scale * matrix.y + (1 - scale * matrix.scaleY) * styleLength(origin, height);
  return el.getBoundingClientRect().top - shift;
};
const precedingInlineBottom = (el, holder, line) => {
  let bottom = -Infinity;
  for (let n = previousFlowBox(el, holder); n instanceof Element; n = previousFlowBox(n, holder)) {
    const style = getComputedStyle(n);
    if (!style.display.startsWith("inline") || style.position !== "static") break;
    const rect = n.getBoundingClientRect();
    if (rect.bottom <= line.top || rect.top >= line.bottom) break;
    bottom = Math.max(bottom, rect.bottom + (parseFloat(style.marginBottom) || 0));
  }
  return bottom;
};
const stickyTravel = memo((bar) => {
  let holder = bar.parentElement;
  while (getComputedStyle(holder).display === "contents") holder = holder.parentElement;
  const parent = getComputedStyle(holder);
  const column = (parent.display === "flex" || parent.display === "inline-flex")
    && parent.flexDirection === "column" && parent.writingMode === "horizontal-tb";
  const barStyle = getComputedStyle(bar);
  const fromStart = /^(normal|start|flex-start)$/.test(parent.justifyContent);
  if (column && ["::before", "::after"].some((pseudo) => {
    const part = getComputedStyle(holder, pseudo);
    if (!generatesBox(part) || positionedPart(part)) return false;
    return !fromStart || +part.order < +barStyle.order || (part.order === barStyle.order && pseudo === "::before");
  })) return 0;
  const items = column ? flexOrder(holder) : [];
  const previous = column ? items[items.indexOf(bar) - 1] : previousFlowBox(bar, holder);
  if (!previous) return 0;
  const after = parseFloat(barStyle.marginTop) || 0;
  const siblingStyle = previous instanceof Element ? getComputedStyle(previous) : null;
  if (!siblingStyle || (!column && /^(inline|inline-block)$/.test(siblingStyle.display))) {
    if (!/^(block|flow-root)$/.test(parent.display) || parent.writingMode !== "horizontal-tb"
      || barStyle.display.startsWith("inline") || barStyle.cssFloat !== "none"
      || (siblingStyle && (siblingStyle.verticalAlign !== "baseline" || siblingStyle.position !== "static"))) return 0;
    const range = document.createRange();
    range.selectNodeContents(previous);
    const inlineBlock = siblingStyle?.display === "inline-block";
    const bounds = inlineBlock ? previous.getBoundingClientRect() : null;
    const line = [...range.getClientRects()].findLast((rect) => !bounds
      || (rect.bottom <= bounds.bottom && rect.top >= bounds.top));
    if (!line) return 0;
    const style = siblingStyle ?? getComputedStyle(previous.parentElement);
    const height = (value) => value === "normal" ? line.height : parseFloat(value);
    const leading = (Math.max(height(style.lineHeight), height(parent.lineHeight)) - line.height) / 2;
    const bottom = bounds ? bounds.bottom + (parseFloat(siblingStyle.marginBottom) || 0) : -Infinity;
    const ownBottom = bounds && siblingStyle.overflowY !== "visible" ? bottom : Math.max(bottom, line.bottom + leading);
    const lineBottom = Math.max(ownBottom, precedingInlineBottom(previous, holder, line));
    return Math.max(0, lineBottom + after - layoutTop(bar, barStyle));
  }
  const relative = siblingStyle.position === "relative" ? siblingStyle.top : "auto";
  const fromBottom = relative === "auto" && siblingStyle.position === "relative";
  const offset = fromBottom ? siblingStyle.bottom : relative;
  const matrix = axisTransform(siblingStyle.transform);
  if ((parent.display !== "block" && parent.display !== "flow-root" && !column)
    || siblingStyle.position === "sticky"
    || (offset !== "auto" && !offset.endsWith("px"))
    || siblingStyle.rotate !== "none" || siblingStyle.scale !== "none"
    || matrix?.scaleX !== 1 || matrix.scaleY !== 1) return 0;
  const before = parseFloat(siblingStyle.marginBottom) || 0;
  const margins = column ? before + after : adjoiningMargin(previous, after);
  const gap = column ? columnGap(holder) : 0;
  const offsetY = offset === "auto" ? 0 : parseFloat(offset) * (fromBottom ? -1 : 1);
  const previousBottom = layoutTop(previous, siblingStyle) + previous.getBoundingClientRect().height - offsetY;
  let flowTop = previousBottom + margins + gap;
  if (column && /^space-(between|around|evenly)$/.test(parent.justifyContent)) {
    if (hasAnonymousItem(holder)) return 0;
    const contentHeight = holder.clientHeight - parseFloat(parent.paddingTop) - parseFloat(parent.paddingBottom);
    const occupied = items.reduce((sum, item) => {
      const s = getComputedStyle(item);
      return sum + item.offsetHeight + parseFloat(s.marginTop) + parseFloat(s.marginBottom);
    }, gap * (items.length - 1));
    const spaces = { "space-between": items.length - 1, "space-around": items.length, "space-evenly": items.length + 1 };
    flowTop += Math.max(0, contentHeight - occupied) / spaces[parent.justifyContent];
  }
  return Math.max(0, flowTop - layoutTop(bar, barStyle));
});
const scrollCanClearBar = (el, box, anchor, edgesFor, travel) => {
  for (let n = el; n && isInnerScrollBox(n); n = n.parentElement) {
    if (n === anchor) return scrollCanClear(el, n, box, edgesFor, travel);
    if (scrollCanClear(el, n, box, edgesFor)) return true;
  }
  return anchor === pageScroller && scrollCanClear(el, pageScroller, box, edgesFor, travel);
};
const pointIn = (r, x, y) => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
const generatedImage = (s) => s.content.startsWith("url(");
const visibleFill = (n, s) => n.matches("img,video,canvas") || generatedImage(s) || s.backgroundImage !== "none" || s.backdropFilter !== "none" || opaque(s.backgroundColor);
const visiblePaint = (n) => n.checkVisibility({ opacityProperty: true, visibilityProperty: true });
const boxlessPaint = (el, style) => {
  if (style.display !== "contents" || +style.opacity === 0) return false;
  let holder = el.parentElement;
  while (holder && getComputedStyle(holder).display === "contents" && +getComputedStyle(holder).opacity > 0)
    holder = holder.parentElement;
  return !!holder?.checkVisibility({ opacityProperty: true });
};
const hasBorder = (s) => [s.borderTopWidth, s.borderRightWidth, s.borderBottomWidth, s.borderLeftWidth].some((width) => parseFloat(width) > 0);
const generatesBox = (s) => s.display !== "none" && s.content !== "none" && s.content !== "normal";
const generatedBoxes = (el) => ["::before", "::after"].map((part) => getComputedStyle(el, part)).filter(generatesBox);
const transformHasArea = (value) => {
  if (value === "none") return true;
  const matrix = new DOMMatrixReadOnly(value);
  return !matrix.is2D || matrix.a * matrix.d !== matrix.b * matrix.c;
};
const generatedParts = (el) => generatedBoxes(el)
  .filter((s) => s.visibility === "visible" && +s.opacity > 0
    && !s.scale.split(" ").some((value) => parseFloat(value) === 0) && transformHasArea(s.transform));
const partPrintsText = (s) => /^(["']).+\1$|\bcounters?\(/.test(s.content);
const generatedText = (el) => generatedParts(el).filter(partPrintsText);
const positionedPart = (part) => part.position === "absolute" || part.position === "fixed";
const partCanExtend = (part) => positionedPart(part)
  || [part.transform, part.translate, part.rotate, part.scale, part.boxShadow].some((value) => value !== "none")
  || (part.position !== "static" && [part.top, part.right, part.bottom, part.left].some((value) => value !== "auto"))
  || [part.marginTop, part.marginRight, part.marginBottom, part.marginLeft].some((value) => parseFloat(value) < 0);
const scaledBox = (el) => {
  const rect = el.getBoundingClientRect();
  const svg = el instanceof SVGSVGElement && !el.ownerSVGElement ? getComputedStyle(el) : null;
  const size = (offset, client, start, end) => offset
    ?? (svg ? client + parseFloat(svg[`border${start}Width`]) + parseFloat(svg[`border${end}Width`]) : 0);
  const width = size(el.offsetWidth, el.clientWidth, "Left", "Right");
  const height = size(el.offsetHeight, el.clientHeight, "Top", "Bottom");
  return {
    ...rect.toJSON(),
    scaleX: width ? rect.width / width : 1,
    scaleY: height ? rect.height / height : 1,
  };
};
const cssParts = (value, separator = " ") => {
  const parts = [];
  let depth = 0, start = 0;
  for (let i = 0; i < value.length; i += 1) {
    const char = value[i];
    if (char === "(") depth += 1;
    else if (char === ")") depth -= 1;
    else if (char === separator && !depth) { if (i > start) parts.push(value.slice(start, i).trim()); start = i + 1; }
  }
  parts.push(value.slice(start).trim());
  return parts;
};
const styleLength = (value, axis) => /^[-.\d]+(px|%)?$/.test(value)
  ? parseFloat(value) * (value.endsWith("%") ? axis / 100 : 1)
  : gapLength(CSSNumericValue.parse(value), axis);
const partOffset = (start, end, marginStart, marginEnd, partSize, ownerSize) => {
  if (start.endsWith("px")) return parseFloat(start) + (parseFloat(marginStart) || 0);
  if (end.endsWith("px")) return ownerSize - partSize - parseFloat(end) - (parseFloat(marginEnd) || 0);
  return NaN;
};
const partSize = (part, axis, start, end) => parseFloat(part[axis]) + (part.boxSizing === "border-box" ? 0 :
  [part[`padding${start}`], part[`padding${end}`], part[`border${start}Width`], part[`border${end}Width`]]
    .reduce((sum, length) => sum + parseFloat(length), 0));
const partBounds = (el, part) => {
  const matrix = axisTransform(part.transform);
  if (!positionedPart(part) || !part.height.endsWith("px") || !matrix) return null;
  const fixed = part.position === "fixed";
  let owner = el;
  for (; owner; owner = owner.parentElement) {
    const s = getComputedStyle(owner);
    if (s.display !== "contents" && ((!fixed && s.position !== "static") || holdsFixed(s))) break;
  }
  if (!owner && !fixed) return null;
  const box = owner ? scaledBox(owner) : { top: 0, left: 0, scaleX: 1, scaleY: 1 };
  const height = partSize(part, "height", "Top", "Bottom");
  const [scaleX, scaleY = scaleX] = (part.scale === "none" ? "1" : part.scale).split(" ").map(Number);
  const partScaleX = scaleX * matrix.scaleX, partScaleY = scaleY * matrix.scaleY;
  if (!(partScaleX > 0 && partScaleY > 0) || part.rotate !== "none") return null;
  const [originX, originY] = part.transformOrigin.split(" ");
  const origin = (value, axis) => parseFloat(value) * (value.endsWith("%") ? axis / 100 : 1);
  const [offsetX, offsetY = "0px"] = cssParts(part.translate === "none" ? "0px" : part.translate);
  const dy = styleLength(offsetY, height);
  const baseY = partOffset(part.top, part.bottom, part.marginTop, part.marginBottom, height, owner?.clientHeight ?? innerHeight);
  if (!Number.isFinite(baseY)) return null;
  const localY = (owner ? owner.clientTop - owner.scrollTop : 0) + baseY + dy + scaleY * matrix.y + (1 - partScaleY) * origin(originY, height);
  const top = box.top + localY * box.scaleY, visibleHeight = height * partScaleY * box.scaleY;
  const vertical = { top, bottom: top + visibleHeight, height: visibleHeight, scaleY: partScaleY * box.scaleY, owner };
  if (!part.width.endsWith("px")) return vertical;
  const width = partSize(part, "width", "Left", "Right");
  const dx = styleLength(offsetX, width);
  const baseX = partOffset(part.left, part.right, part.marginLeft, part.marginRight, width, owner?.clientWidth ?? pageScroller.clientWidth);
  if (!Number.isFinite(baseX)) return vertical;
  const localX = (owner ? owner.clientLeft - owner.scrollLeft : 0) + baseX + scaleX * matrix.x + dx + (1 - partScaleX) * origin(originX, width);
  const left = box.left + localX * box.scaleX, visibleWidth = width * partScaleX * box.scaleX;
  return { ...vertical, left, right: left + visibleWidth, width: visibleWidth, scaleX: partScaleX * box.scaleX };
};
const gridPartBounds = (el, style, part) => {
  const inFlow = part.position === "static" || (part.position === "relative"
    && [part.top, part.right, part.bottom, part.left].every((value) => value === "auto" || value === "0px"));
  if (!style.display.endsWith("grid") || !inFlow
    || [part.transform, part.translate, part.rotate, part.scale].some((value) => value !== "none")
    || [part.marginTop, part.marginBottom, part.marginLeft, part.marginRight].some((value) => value !== "0px")) return null;
  const box = scaledBox(el), content = borderInset(box, style, true);
  const width = content.right - content.left, height = content.bottom - content.top;
  const spans = (track, scale, measured, space) => /^[-.\d]+px$/.test(track)
    && Math.abs(parseFloat(track) * scale - space) <= 1 && Math.abs(measured * scale - space) <= 1;
  if (!spans(style.gridTemplateColumns, box.scaleX, partSize(part, "width", "Left", "Right"), width)
    || !spans(style.gridTemplateRows, box.scaleY, partSize(part, "height", "Top", "Bottom"), height)) return null;
  return { ...content, width, height, scaleX: box.scaleX, scaleY: box.scaleY, owner: el };
};
const generatedBottom = (el, box, generated) => {
  const s = getComputedStyle(el);
  const inline = generated.every((part) => part.display === "inline" && part.position === "static"
    && part.verticalAlign === "baseline" && part.fontSize === s.fontSize && part.lineHeight === s.lineHeight);
  const padding = inline && s.display === "block" && s.writingMode === "horizontal-tb" && s.transform === "none"
    ? parseFloat(s.paddingBottom) + parseFloat(s.borderBottomWidth) : 0;
  return box.bottom - padding;
};
const clipMovesWith = (el, scroller) => {
  const anchor = viewportAnchor(el);
  return el !== scroller && scroller.contains(el) && (!anchor || anchor.contains(scroller));
};
const clipBounds = (box, parent, el, overflow = parent, moving = null, paintMotion = null) => {
  let { left = -Infinity, right = Infinity, top, bottom } = box;
  let contentTop, contentBottom;
  for (let n = parent; el.contains(n); n = n.parentElement) {
    if (n === moving) { contentTop = top; contentBottom = bottom; }
    const style = getComputedStyle(n);
    if (hasLegacyClip(style)) {
      ({ left, right, top, bottom } = intersectPaint({ left, right, top, bottom }, legacyClip(scaledBox(n), style)));
    }
    const movingPaintClip = paintMotion && !paintMotion.bar.contains(n) && clipMovesWith(n, paintMotion.scroller);
    if (style.clipPath !== "none") {
      const inset = insetPaint(scaledBox(n), style, n);
      left = Math.max(left, inset.left); right = Math.min(right, inset.right);
      if (!movingPaintClip) { top = Math.max(top, inset.top); bottom = Math.min(bottom, inset.bottom); }
    }
    const paint = /paint|strict|content/.test(style.contain);
    if (n === overflow) overflow = /^(absolute|fixed)$/.test(style.position) ? n.offsetParent : n.parentElement;
    else if (!paint) continue;
    if (!paint && n === document.body && bodyOverflowPropagates) continue;
    const cutX = paint || style.overflowX !== "visible", cutY = paint || style.overflowY !== "visible";
    if (style.display === "contents" || style.display === "inline" || (!cutX && !cutY)) continue;
    const rect = scaledBox(n), clipTop = rect.top + n.clientTop * rect.scaleY, clipLeft = rect.left + n.clientLeft * rect.scaleX;
    const paddingBox = { left: clipLeft, top: clipTop, right: clipLeft + n.clientWidth * rect.scaleX, bottom: clipTop + n.clientHeight * rect.scaleY };
    if (n === moving && (bottom <= paddingBox.top || top >= paddingBox.bottom)) return { left, right, top, bottom: top };
    const clipBox = paint || style.overflowY === "clip" || style.overflowX === "clip" ? overflowClipBox(rect, paddingBox, style) : paddingBox;
    if (n !== moving && cutY && !movingPaintClip) {
      const vertical = paint || style.overflowY === "clip" ? clipBox : paddingBox;
      top = Math.max(top, vertical.top);
      bottom = Math.min(bottom, vertical.bottom);
    }
    if (cutX) {
      const horizontal = paint || style.overflowX === "clip" ? clipBox : paddingBox;
      left = Math.max(left, horizontal.left);
      right = Math.min(right, horizontal.right);
    }
  }
  return { left, right, top, bottom, contentTop: contentTop ?? top, contentBottom: contentBottom ?? bottom };
};
const insetPaint = (box, style, el = null) => {
  const clip = style.clipPath;
  if (/^circle\(0(?:px|%)?(?:[ )])/.test(clip))
    return { left: box.left, right: box.left, top: box.top, bottom: box.top };
  const parts = cssParts(clip);
  const inset = parts.find((part) => part.startsWith("inset("))?.slice(6, -1).split(" round ")[0].trim();
  if (inset) {
    if (el instanceof SVGGraphicsElement && el.ownerSVGElement) {
      const bounds = svgClipBox(el, box, parts.includes("view-box"));
      if (!bounds) return box;
      box = bounds;
    }
    const reference = parts.find((part) => /^(content|padding|margin)-box$/.test(part));
    let bounds = box;
    if (reference === "content-box" || reference === "padding-box") bounds = borderInset(box, style, reference === "content-box");
    else if (reference === "margin-box") {
      const margin = (side, scale = 1) => (parseFloat(style[`margin${side}`]) || 0) * scale;
      bounds = {
        top: box.top - margin("Top", box.scaleY), bottom: box.bottom + margin("Bottom", box.scaleY),
        left: box.left - margin("Left", box.scaleX), right: box.right + margin("Right", box.scaleX),
      };
    }
    const [top, right = top, bottom = top, left = right] = cssParts(inset);
    const size = (edge, axis, scale = 1) => styleLength(edge, axis / scale) * scale;
    const width = bounds.right - bounds.left, height = bounds.bottom - bounds.top;
    try {
      return {
        top: bounds.top + size(top, height, box.scaleY), bottom: bounds.bottom - size(bottom, height, box.scaleY),
        left: bounds.left + size(left, width, box.scaleX), right: bounds.right - size(right, width, box.scaleX),
      };
    } catch { return bounds; }
  }
  return { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity };
};
const intersectPaint = (bounds, inset) => ({
    left: Math.max(bounds.left ?? -Infinity, inset.left), right: Math.min(bounds.right ?? Infinity, inset.right),
    top: Math.max(bounds.top, inset.top), bottom: Math.min(bounds.bottom, inset.bottom),
});
const hasLegacyClip = (style) => style.clip.startsWith("rect(") && /^(absolute|fixed)$/.test(style.position);
const legacyClip = (box, style) => {
  const [top, right, bottom, left] = cssParts(style.clip.slice(5, -1), ",");
  const offset = (raw, scale, extent) => raw === "auto" ? extent : parseFloat(raw) * scale;
  return {
    top: box.top + offset(top, box.scaleY, 0),
    bottom: box.top + offset(bottom, box.scaleY, box.height),
    left: box.left + offset(left, box.scaleX, 0),
    right: box.left + offset(right, box.scaleX, box.width),
  };
};
const paintInset = (box, style) => {
  const inset = insetPaint(box, style);
  return hasLegacyClip(style) ? intersectPaint(inset, legacyClip(box, style)) : inset;
};
const clippedPart = (bounds, part) => intersectPaint(bounds, paintInset(bounds, part));
const borderRects = (box, clip, style) => {
  const edge = (side, start, end, direction, scale) => {
    const width = parseFloat(style[`border${side}Width`]) * (scale ?? 1);
    if (!width || !opaque(style[`border${side}Color`])) return [];
    const trim = direction > 0 ? Math.min : Math.max;
    return [{ ...clip, [end]: trim(clip[end], box[start] + direction * width) }];
  };
  return [
    ...edge("Top", "top", "bottom", 1, box.scaleY), ...edge("Bottom", "bottom", "top", -1, box.scaleY),
    ...edge("Left", "left", "right", 1, box.scaleX), ...edge("Right", "right", "left", -1, box.scaleX),
  ];
};
SVG_PAINT_JS
const borderInset = (box, style, includePadding = false) => {
  const inset = (side, scale) => (parseFloat(style[`border${side}Width`]) + (includePadding ? parseFloat(style[`padding${side}`]) : 0)) * scale;
  return {
    left: box.left + inset("Left", box.scaleX), right: box.right - inset("Right", box.scaleX),
    top: box.top + inset("Top", box.scaleY), bottom: box.bottom - inset("Bottom", box.scaleY),
  };
};
const overflowClipBox = (rect, paddingBox, style) => {
  const parts = cssParts(style.overflowClipMargin);
  const margin = parseFloat(parts.find((part) => part.endsWith("px"))) || 0;
  const reference = parts.includes("border-box") ? rect
    : parts.includes("content-box") ? borderInset(rect, style, true) : paddingBox;
  const x = margin * rect.scaleX, y = margin * rect.scaleY;
  return { left: reference.left - x, right: reference.right + x, top: reference.top - y, bottom: reference.bottom + y };
};
const backgroundLayer = (value, index) => {
  const values = cssParts(value, ",");
  return values[index % values.length];
};
const backgroundRect = (box, style, index) => {
  const clip = backgroundLayer(style.backgroundClip, index);
  return clip === "padding-box" || clip === "content-box" ? borderInset(box, style, clip === "content-box") : box;
};
const backgroundImageRect = (box, style, clip, index) => {
  if (backgroundLayer(style.backgroundRepeat, index) !== "no-repeat"
    || backgroundLayer(style.backgroundAttachment, index) !== "scroll") return clip;
  const [rawWidth, rawHeight] = cssParts(backgroundLayer(style.backgroundSize, index));
  const positionX = backgroundLayer(style.backgroundPositionX, index);
  const positionY = backgroundLayer(style.backgroundPositionY, index);
  const measurable = (value) => /^[-.\d]+(px|%)$/.test(value ?? "");
  if (![rawWidth, rawHeight].every(measurable)) return clip;
  const reference = backgroundLayer(style.backgroundOrigin, index);
  const origin = reference === "border-box" ? box : borderInset(box, style, reference === "content-box");
  const spaceX = origin.right - origin.left, spaceY = origin.bottom - origin.top;
  const width = styleLength(rawWidth, spaceX / box.scaleX) * box.scaleX;
  const height = styleLength(rawHeight, spaceY / box.scaleY) * box.scaleY;
  try {
    const left = origin.left + styleLength(positionX, (spaceX - width) / box.scaleX) * box.scaleX;
    const top = origin.top + styleLength(positionY, (spaceY - height) / box.scaleY) * box.scaleY;
    return intersectPaint({ left, right: left + width, top, bottom: top + height }, clip);
  } catch { return clip; }
};
const insetShadows = (box, style) => cssParts(style.boxShadow, ",").flatMap((shadow) => {
  const [color, rawX, rawY, rawBlur, rawSpread, kind] = cssParts(shadow);
  if (kind !== "inset" || !opaque(color)) return [];
  const x = parseFloat(rawX), y = parseFloat(rawY);
  const spread = parseFloat(rawSpread) + parseFloat(rawBlur) * 1.5;
  const inner = borderInset(box, style);
  return [
    { ...inner, right: inner.left + (spread + x) * box.scaleX },
    { ...inner, left: inner.right - (spread - x) * box.scaleX },
    { ...inner, bottom: inner.top + (spread + y) * box.scaleY },
    { ...inner, top: inner.bottom - (spread - y) * box.scaleY },
  ].map((rect) => ({ ...intersectPaint(rect, inner), blurred: parseFloat(rawBlur) > 0 }));
});
const outerShadows = (box, style) => cssParts(style.boxShadow, ",").flatMap((shadow) => {
  const [color, rawX, rawY, rawBlur, rawSpread, kind] = cssParts(shadow);
  if (kind === "inset" || !rawSpread || !opaque(color)) return [];
  const x = parseFloat(rawX), y = parseFloat(rawY), span = parseFloat(rawSpread) + parseFloat(rawBlur) * 1.5;
  const left = box.left + (x - span) * box.scaleX, right = box.right + (x + span) * box.scaleX;
  const top = box.top + (y - span) * box.scaleY, bottom = box.bottom + (y + span) * box.scaleY;
  const fromTop = Math.max(top, box.top), toBottom = Math.min(bottom, box.bottom);
  return [
    { left, right, top, bottom: Math.min(bottom, box.top) },
    { left, right, top: Math.max(top, box.bottom), bottom },
    { left, right: Math.min(right, box.left), top: fromTop, bottom: toBottom },
    { left: Math.max(left, box.right), right, top: fromTop, bottom: toBottom },
  ].map((rect) => ({ ...intersectPaint(rect, paintInset(box, style)), blurred: parseFloat(rawBlur) > 0 }));
});
const fillPaint = (box, clip, el, style) => {
  if (style.backdropFilter !== "none" || generatedImage(style) || el.matches("img,video,canvas")) return [clip];
  const images = cssParts(style.backgroundImage, ",");
  const bounds = (index) => intersectPaint(backgroundRect(box, style, index), clip);
  const withinText = (rect, index) => backgroundLayer(style.backgroundClip, index) === "text"
    ? (textFragments(el, box, null, false) ?? []).map((fragment) => intersectPaint(rect, fragment))
    : [rect];
  const fill = opaque(style.backgroundColor) ? withinText(bounds(images.length - 1), images.length - 1) : [];
  return fill.concat(images.flatMap((image, index) =>
    image === "none" ? [] : withinText(backgroundImageRect(box, style, bounds(index), index), index)));
};
const surfacePaint = (box, clip, el, style, svg = false) => [
  ...fillPaint(box, clip, el, style),
  ...(svg ? svgRects(el, clip) : []),
  ...borderRects(box, clip, style),
  ...insetShadows(box, style).map((shadow) => ({ ...intersectPaint(shadow, clip), blurred: shadow.blurred })),
];
const trailingPartTop = (el, content, scale, part, leading) => {
  const [previous] = lastFlowNode(el);
  const margin = parseFloat(part.marginTop) || 0;
  if (!previous) {
    const before = getComputedStyle(el, "::before");
    if (!generatesBox(before) || positionedPart(before)) return content.top + margin * scale;
    if (leading?.part.display === "block" && leading.part.height.endsWith("px"))
      return leading.rect.bottom + Math.max(parseFloat(leading.part.marginBottom) || 0, margin) * scale;
    return NaN;
  }
  if (!(previous instanceof Element)) return NaN;
  const style = getComputedStyle(previous);
  if (style.display !== "block" || style.position !== "static" || partCanExtend(style)) return NaN;
  return previous.getBoundingClientRect().bottom + adjoiningMargin(previous, margin) * scale;
};
const flowGeneratedPart = (el, style, box, pseudo, leading = null) => {
  const part = getComputedStyle(el, pseudo);
  if (!generatesBox(part) || style.display !== "block" || style.writingMode !== "horizontal-tb"
    || !/^(block|inline)$/.test(part.display) || part.position !== "static"
    || part.visibility !== "visible" || +part.opacity === 0 || partCanExtend(part)) return null;
  const trailing = pseudo === "::after";
  if (trailing && (part.display !== "block" || part.clear !== "none")) return null;
  const content = borderInset(box, style, true);
  const rect = { ...content, scaleX: box.scaleX, scaleY: box.scaleY };
  const partTop = trailing ? trailingPartTop(el, content, box.scaleY, part, leading)
    : content.top + (parseFloat(part.marginTop) || 0) * box.scaleY;
  if (!Number.isFinite(partTop)) return null;
  if (part.display === "block" && part.width.endsWith("px") && part.height.endsWith("px")) {
    const width = partSize(part, "width", "Left", "Right") * box.scaleX;
    const space = content.right - content.left - width;
    const justify = part.justifySelf === "auto" ? style.justifyItems : part.justifySelf;
    const right = justify === "right" || (justify === "end" && part.direction === "ltr")
      || (justify === "start" && part.direction === "rtl");
    rect.left += (parseFloat(part.marginLeft) || 0) * box.scaleX
      + space * (justify === "center" ? .5 : right ? 1 : 0);
    rect.right = rect.left + width;
    rect.top = partTop;
    rect.bottom = partTop + partSize(part, "height", "Top", "Bottom") * box.scaleY;
  }
  return { part, rect, clip: clippedPart(rect, part), top: partTop };
};
const labelInk = (part, text, rect, alignment, centered = false) => {
  if (!measureCtx || !opaque(part.webkitTextFillColor || part.color)) return null;
  measureCtx.font = part.font || `${part.fontWeight} ${part.fontSize} ${part.fontFamily}`;
  const metrics = measureCtx.measureText(text);
  const width = text ? metrics.width * rect.scaleX : rect.right - rect.left;
  const difference = rect.right - rect.left - width;
  const layoutUnit = rect.scaleX / 64;
  if (!width || (!centered && difference < -layoutUnit)) return null;
  const right = alignment === "right" || (alignment === "end" && part.direction === "ltr")
    || (alignment === "start" && part.direction === "rtl");
  const left = rect.left + difference * (alignment === "center" ? .5 : right ? 1 : 0);
  const height = (parseFloat(part.lineHeight) || metrics.fontBoundingBoxAscent + metrics.fontBoundingBoxDescent) * rect.scaleY;
  const top = centered ? (rect.top + rect.bottom - height) / 2 : rect.top;
  return { left, right: left + width, top, bottom: top + height };
};
const leadingGeneratedLabel = (style, { part, rect, clip, top }) => {
  if (!/^"[^"\\]+"$/.test(part.content)) return null;
  const ink = labelInk(part, part.content.slice(1, -1), { ...rect, top },
    part.display === "block" ? part.textAlign : style.textAlign);
  return ink && intersectPaint(ink, clip);
};
const textFragments = (el, fallback, moving, useFallback = true, fixedBar = null) => {
  const range = document.createRange();
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  const fragments = [];
  const visible = useFallback ? alive : visiblePaint;
  let measuredText = false;
  const add = (rect, owner, start = rect.top, end = rect.bottom, paint = null) => {
    if (end <= start) return;
    fragments.push({ left: rect.left, right: rect.right, top: start, bottom: end, owner, ...paint });
  };
  for (let node = el; node; node = walker.nextNode()) {
    if (node.nodeType === Node.ELEMENT_NODE) {
      if (framed.has(node) || (!visible(node) && !boxlessPaint(node, getComputedStyle(node)))) continue;
      if (!useFallback && node.matches("input:is([type=button],[type=submit],[type=reset])")) {
        const style = getComputedStyle(node), box = scaledBox(node);
        const content = { ...box, ...borderInset(box, style, true) };
        const defaultLabel = node.type !== "button" && !node.hasAttribute("value");
        const ink = (node.value || defaultLabel) && labelInk(style, node.value, content, style.textAlign, true);
        if (ink) {
          const clipped = clipBounds(intersectPaint(ink, content), node, document.body, node, moving, fixedBar);
          add(clipped, node, clipped.top, clipped.bottom, { color: style.webkitTextFillColor });
        }
      }
      const parts = generatedText(node), inFlow = parts.filter((part) => !positionedPart(part));
      if (useFallback && inFlow.length) {
        if (moving && inFlow.some(partCanExtend)) return null;
        measuredText = true;
        if (node === el) add(fallback, el, fallback.top, generatedBottom(el, fallback, inFlow));
        else if (getComputedStyle(node).display !== "inline") add(fallback, node);
        else {
          const clipped = clipBounds(node.getBoundingClientRect(), node, document.body, node, moving, fixedBar);
          if (clipped.top < clipped.bottom) add(clipped, node);
        }
      }
      for (const part of parts.filter(positionedPart)) {
        const box = partBounds(node, part);
        if (!box) return null;
        measuredText = true;
        const clipped = clipBounds(clippedPart(box, part), node, document.body, box.owner, moving, fixedBar);
        if (clipped.top >= clipped.bottom || clipped.left >= clipped.right) continue;
        const owner = moving ? (moving.contains(box.owner) ? box.owner : null) : node;
        add(clipped, owner, clipped.top, clipped.bottom, {
          color: part.color, viewportFixed: part.position === "fixed" && !box.owner, containingBlock: box.owner,
        });
      }
      continue;
    }
    if (!node.nodeValue.trim()) continue;
    let parent = node.parentElement;
    const style = getComputedStyle(parent);
    if (style.visibility !== "visible") continue;
    while (getComputedStyle(parent).display === "contents") parent = parent.parentElement;
    if (!visible(parent) || framed.has(parent)) continue;
    range.selectNodeContents(node);
    for (const r of range.getClientRects()) {
      if (r.width <= 0) continue;
      measuredText = true;
      const clipped = clipBounds(r, node.parentElement, document.body, node.parentElement, moving, fixedBar);
      if (clipped.top < clipped.bottom && clipped.left < clipped.right) {
        add(clipped, parent, clipped.contentTop, clipped.contentBottom);
      }
    }
  }
  if (useFallback && !fragments.length && !measuredText) add(fallback, el);
  return fragments;
};
const hasMovingClip = (bar, scroller) => {
  for (let n = bar.parentElement; n; n = n.parentElement) {
    const style = getComputedStyle(n);
    if (clipMovesWith(n, scroller) && (style.clipPath !== "none" || style.overflowY !== "visible")) return true;
  }
  return false;
};
const paintContainingBlock = (node, bar) => {
  for (let n = node; n && n !== bar; n = n.parentElement) {
    const style = getComputedStyle(n);
    if (!positionedPart(style)) continue;
    const holder = n.offsetParent ?? holderOf(n, style);
    if (holder && !bar.contains(holder)) return holder;
  }
  return null;
};
const measureBarPaint = (bar, scroller = null) => {
  const rect = scaledBox(bar);
  const style = getComputedStyle(bar), parent = bar.parentElement;
  const motion = scroller ? { bar, scroller } : null;
  const clipPaint = (box, owner, overflow) => clipBounds(box, owner, document.documentElement,
    overflow, null, motion);
  const surface = clipPaint(clippedPart(rect, style), parent, style.position === "fixed" ? null : parent);
  const paint = new Set();
  const unmeasured = [];
  const add = (box, parent, overflow, element, style, svg) => {
    const clip = clippedPart(box, style);
    const fixedToViewport = bar.contains(viewportAnchor(element)) || (style.position === "fixed" && overflow === null);
    const containingBlock = positionedPart(style) && overflow && !bar.contains(overflow)
      ? overflow : paintContainingBlock(element, bar);
    for (const rect of [...surfacePaint(box, clip, element, style, svg), ...outerShadows(box, style)]) {
      const clipped = clipPaint(rect, parent, overflow);
      if (clipped.top < clipped.bottom && clipped.left < clipped.right)
        paint.add({ ...clipped, element, blurred: rect.blurred, fixedToViewport, containingBlock });
    }
  };
  const leading = flowGeneratedPart(bar, style, rect, "::before");
  for (const flow of [leading, flowGeneratedPart(bar, style, rect, "::after", leading)]) {
    if (flow?.part.display === "block" && flow.part.width.endsWith("px") && flow.part.height.endsWith("px"))
      add(flow.rect, bar, bar, bar, flow.part, false);
  }
  for (const n of [bar, ...bar.querySelectorAll("*")]) {
    if (framed.has(n)) continue;
    const style = getComputedStyle(n), svg = n.matches("svg");
    const visible = visiblePaint(n);
    if (n !== bar && visible && (svg || visibleFill(n, style) || hasBorder(style) || style.boxShadow !== "none")) {
      const parent = /^(absolute|fixed)$/.test(style.position) ? n.offsetParent ?? holderOf(n, style) : n.parentElement;
      add(scaledBox(n), n.parentElement, parent, n, style, svg);
    }
    if (!visible && !boxlessPaint(n, style)) continue;
    for (const part of generatedParts(n)) {
      const paintedSurface = visibleFill(n, part) || hasBorder(part) || part.boxShadow !== "none";
      if (!paintedSurface && !(partPrintsText(part) && opaque(part.color))) continue;
      const bound = partBounds(n, part) ?? gridPartBounds(n, style, part);
      if (bound?.left !== undefined) {
        if (paintedSurface) add(bound, n, bound.owner, n, part, false);
      } else if (partCanExtend(part)) {
        const clip = clipPaint({ top: -Infinity, bottom: Infinity }, n,
          positionedPart(part) ? bound?.owner ?? null : n);
        if (clip.left < clip.right && clip.top < clip.bottom) unmeasured.push(clip);
      }
    }
  }
  const paints = visiblePaint(bar);
  const filled = paints && visibleFill(bar, style);
  const anchor = { ...surface, top: surface.bottom };
  const shadows = outerShadows(rect, style).map((box) => ({
    ...clipPaint(box, parent, style.position === "fixed" ? null : parent), blurred: box.blurred,
  }));
  const own = (paints ? [...surfacePaint(rect, surface, bar, style), ...shadows] : [])
    .filter((box) => box.top < box.bottom && box.left < box.right)
    .map((box) => ({ ...box, element: bar, wrapper: true, fixedToViewport: viewportAnchor(bar) === bar }));
  const labels = (textFragments(bar, rect, null, false, motion) ?? [])
    .filter((box) => box.owner && visiblePaint(box.owner) && opaque(box.color ?? getComputedStyle(box.owner).color)
      && !own.some((surface) => box.left >= surface.left && box.right <= surface.right && box.top >= surface.top && box.bottom <= surface.bottom))
    .map((box) => ({ ...box, element: box.owner, fixedToViewport: box.viewportFixed || bar.contains(viewportAnchor(box.owner)),
      containingBlock: box.containingBlock && !bar.contains(box.containingBlock) ? box.containingBlock : paintContainingBlock(box.owner, bar) }));
  if (!filled && leading) {
    const label = leadingGeneratedLabel(style, leading);
    if (label && label.left < label.right && label.top < label.bottom) labels.push({
      ...clipPaint(label, bar, bar), element: bar, fixedToViewport: viewportAnchor(bar) === bar,
    });
  }
  const connected = [anchor, ...own];
  const touches = (box, other) => box.bottom >= other.top - 1 && box.top <= other.bottom + 1
    && box.right >= other.left - 1 && box.left <= other.right + 1;
  for (const joined of connected) {
    for (const box of paint) {
      if (!touches(box, joined)) continue;
      connected.push(box);
      paint.delete(box);
    }
  }
  for (const label of labels) {
    if (touches(label, surface) || connected.some((box) => touches(label, box))) connected.push(label);
    else paint.add(label);
  }
  return { surface, filled, paint: connected.slice(1), detached: paint, unmeasured };
};
const barPaint = memo((bar) => measureBarPaint(bar));
const barPaintForScroll = memo((bar) => {
  const cache = new Map();
  return (scroller) => {
    if (!cache.has(scroller)) cache.set(scroller, hasMovingClip(bar, scroller) ? measureBarPaint(bar, scroller) : barPaint(bar));
    return cache.get(scroller);
  };
});
const overlapsColumn = (box, column) => box.left < column.right && box.right > column.left;
const overlapsText = (box, fragment) => overlapsColumn(box, fragment) && box.top < fragment.bottom && box.bottom > fragment.top;
const controlOf = (element) => element.closest(VIEW_CONTROLS);
const associatedControl = (control) => control?.control ?? control;
const barControls = memo((bar) => {
  const visible = [...bar.querySelectorAll(VIEW_CONTROLS)].filter((control) => {
    if (!visiblePaint(control)) return false;
    const bounds = intersectPaint(clipBounds(control.getBoundingClientRect(), control, document.documentElement), viewPort);
    return bounds.left < bounds.right && bounds.top < bounds.bottom;
  });
  return { visible, associated: new Set(visible.map(associatedControl)) };
});
const bottomBarAt = (hit, el, mark, x, y) => {
  let retained = null;
  for (let n = hit; n && !n.contains(el); n = n.parentElement) {
    const s = getComputedStyle(n);
    if (n.matches("dialog,[role~=dialog],[role~=alertdialog],:popover-open")) return null;
    const fixed = s.position === "fixed" && n instanceof HTMLElement && !n.offsetParent;
    const scroller = fixed ? pageScroller : s.position === "sticky" && s.bottom !== "auto" ? stickyScroller(n) : null;
    if (!scroller?.contains(el)) continue;
    if (n.matches(NOTICE_ROLES)) return null;
    const r = n.getBoundingClientRect();
    const atEdge = Math.abs(r.bottom - scrollerTop(scroller) - scroller.clientHeight) <= 1;
    const standalone = n.matches(VIEW_CONTROLS);
    const landmark = n.matches("nav,footer,[role=navigation],[role=contentinfo],[role=toolbar]");
    if (!standalone && (r.width <= r.height || (!landmark && r.width * 2 < scroller.clientWidth))) continue;
    if (!atEdge) continue;
    if (!n.checkVisibility({ opacityProperty: true })) return { bar: n, clears: true, paintsHit: false };
    retained ??= n;
    if (!standalone && controlOf(hit)?.contains(n)) continue;
    const { surface, filled, paint, detached, unmeasured } = barPaint(n);
    const visibleHit = alive(hit);
    const centrePaint = paint.some((box) => pointIn(box, x, y));
    const fragments = textFragments(el, mark, null);
    const overlapsLine = (box) => fragments?.some((fragment) => overlapsText(box, fragment));
    const coversLine = (box) => fragments
      ? (!box.blurred || pointIn(box, x, y)) && overlapsLine(box)
      : pointIn(box, x, y);
    const notice = [...paint, ...detached].find((box) => box.element.closest(NOTICE_ROLES) && coversLine(box));
    if (notice) return { bar: n, clears: false, paintsHit: true, hit: notice.element.closest(NOTICE_ROLES) };
    if ([...detached].some(coversLine)) return { bar: n, clears: false, paintsHit: true };
    if (standalone) {
      const covered = paint.some(coversLine) || unmeasured.some(coversLine);
      return { bar: n, clears: !covered, paintsHit: covered };
    }
    const { visible, associated } = barControls(n);
    if (associated.size === 1) {
      const spansBar = (box) => box.left <= r.left + 1 && box.right >= r.right - 1 && box.top <= r.top + 1 && box.bottom >= r.bottom - 1;
      const isControlPaint = (box) => associated.has(associatedControl(controlOf(box.element)));
      const controlFillsBar = visible.some((control) => spansBar(control.getBoundingClientRect()));
      const paintedControl = paint.find((box) => isControlPaint(box) && coversLine(box));
      const backdrop = (box) => !isControlPaint(box) && spansBar(box) && !(controlFillsBar && box.wrapper);
      const overControl = visible.some((control) => pointIn(control.getBoundingClientRect(), x, y));
      const independentPaint = (!overControl && centrePaint)
        || (!filled && !paintedControl && paint.some((box) => box.wrapper && coversLine(box)));
      if ((!filled || controlFillsBar) && !independentPaint && !paint.some(backdrop)) {
        const hitPaint = paint.some((box) => box.element !== n && box.element.contains(hit) && pointIn(box, x, y));
        if (paintedControl) return { bar: n, clears: false, paintsHit: true, hit: hitPaint ? hit : paintedControl.element };
        const hitControl = visible.find((control) => pointIn(control.getBoundingClientRect(), x, y));
        if (visibleHit && hitControl && !filled) {
          const covered = paint.some(coversLine) || unmeasured.some(coversLine);
          return { bar: n, clears: !covered, paintsHit: covered };
        }
        if (visibleHit) continue;
      }
    }
    const measured = paint.filter((box) => !box.blurred || pointIn(box, x, y));
    const paintsHit = fragments ? measured.some(overlapsLine) : centrePaint;
    const unmeasuredHit = unmeasured.some((box) => fragments ? overlapsLine(box) : pointIn(box, x, y));
    if (!paintsHit && !unmeasuredHit) {
      if (!visibleHit || centrePaint || pointIn(surface, x, y)) return { bar: n, clears: true, paintsHit: false };
      continue;
    }
    const edgesFor = (column, scrollBox) => {
      const clearance = barPaintForScroll(n)(scrollBox);
      let moving = Infinity, fixed = Infinity;
      let uncertain = clearance.unmeasured.some((box) => overlapsColumn(box, column));
      for (const box of clearance.paint) {
        if (box.blurred && !pointIn(box, x, y)) continue;
        if (!overlapsColumn(box, column)) continue;
        const holder = box.containingBlock;
        if (holder && (holder === scrollBox || clipMovesWith(holder, scrollBox))) {
          uncertain ||= overlapsText(box, column);
          continue;
        }
        if (box.fixedToViewport) fixed = Math.min(fixed, box.top);
        else moving = Math.min(moving, box.top);
      }
      return { moving, fixed, uncertain };
    };
    const travel = fixed ? Infinity : stickyTravel(n);
    return { bar: n, clears: scrollCanClearBar(el, mark, scroller, edgesFor, travel), paintsHit: true };
  }
  return retained ? { bar: retained, clears: false } : null;
};
const textCoverAt = (hit, el, mark, x, y) => {
  let bottom = bottomBarAt(hit, el, mark, x, y);
  if (!bottom?.clears) return { hit: bottom?.hit ?? hit, paintsHit: bottom?.paintsHit, bottom: !!bottom };
  const under = document.elementsFromPoint(x, y).find((under) => {
    if (bottom.bar.contains(under)) return false;
    if (el.contains(under)) { bottom = null; return true; }
    bottom = bottomBarAt(under, el, mark, x, y);
    return !bottom?.clears;
  });
  return { hit: bottom?.hit ?? under, paintsHit: bottom?.paintsHit, bottom: !!bottom };
};
const paintsAt = (n, x, y) => {
  const s = getComputedStyle(n), box = scaledBox(n);
  if (!pointIn(box, x, y) || !visiblePaint(n)) return false;
  if (n.matches("img,video,canvas,svg") || painted(n, s) || rgb(s.backgroundColor)[3] >= 0.99) return true;
  const clips = cssParts(s.backgroundImage, ",").map((image, index) => image.startsWith("url(") && intersectPaint(backgroundRect(box, s, index), box));
  return clips.map((clip, index) => clip && backgroundImageRect(box, s, clip, index)).some((area, index) => area && (area !== clips[index] || backgroundLayer(s.backgroundRepeat, index) === "repeat" || backgroundLayer(s.backgroundSize, index) === "cover") && pointIn(area, x, y));
};
const coveredAt = (el, hit, paintsHit, x, y) => {
  const by = !hit ? null : el.contains(hit) ? "" : hit.contains(el) ? null : name(hit);
  let layer = !!paintsHit;
  for (let n = by ? hit : null; n && !layer && !n.contains(el); n = n.parentElement) layer = paintsAt(n, x, y);
  return { by, layer };
};
const viewKinds = new Set([...controls, ...texts, ...[...document.querySelectorAll("img,video,canvas,svg")].filter((el) => shownOf(el) && !el.closest('[aria-hidden="true"]') && !el.closest(CONTROLS) && !el.parentElement.closest("svg"))]);
CLEAR_COVER_JSconst viewCounts = new Map(), textKinds = new Set(texts), viewItems = [];
for (const el of document.body.querySelectorAll("*")) {
  if (!viewKinds.has(el)) continue;
  const key = name(el), index = viewCounts.get(key) || 0;
  viewCounts.set(key, index + 1);
  const b = el.getBoundingClientRect(), room = roomOf(el);
  const edges = [b.left < room.left - 1, b.top < room.top - 1, b.right > room.right + 1, b.bottom > room.bottom + 1];
  const cut = edges.findIndex(Boolean);
  const mark = (getComputedStyle(el).display.startsWith("inline") && el.getClientRects()[0]) || b;
  const x = (mark.left + mark.right) / 2, y = (mark.top + mark.bottom) / 2;
  const barText = textKinds.has(el) && !el.closest(VIEW_CONTROLS);
  let cover = null, bottomCover = false;
  if (x > room.left && x < room.right && y > room.top && y < room.bottom) {
    const hit = document.elementFromPoint(x, y);
    let seen = null;
    if (textKinds.has(el) && hit && !el.contains(hit) && !hit.contains(el)) {
      const result = textCoverAt(hit, el, b, x, y);
      seen = coveredAt(el, result.hit, result.paintsHit, x, y);
      if (barText) bottomCover = result.bottom;
    }
    const first = seen && barText ? seen : coveredAt(el, hit, false, x, y);
    seen ??= first;
    cover = first.by;
    if (seen.layer && textKinds.has(el) && getComputedStyle(el).pointerEvents !== "none") {
      found.push({ rule: "covered-text", at: key, by: seen.by });
    }
  }
  const item = [key, index, Math.round(b.left), Math.round(b.top), Math.round(b.width), Math.round(b.height), cut < 0 ? "" : room.by[cut] || "the window", cover];
  if (bottomCover && cover) item.push(true);
  else if (cover && barText && clearOver(el, x, y)) item.push(false, true);
  viewItems.push(item);
}
const view = { window: [innerWidth, innerHeight], items: viewItems, coverRule: 1, ...behindModal() };
const pinned = (el) => { for (let n = el; n && !pageBox(n); n = n.parentElement) if (getComputedStyle(n).position === "fixed") return true; return false; };
for (const menu of document.querySelectorAll("[role=menu],[role=listbox],[popover]")) {
  if (!shownOf(menu) || (menu.matches("[popover]") && !menu.matches(":popover-open"))) continue;
  const b = menu.getBoundingClientRect(), room = roomOf(menu);
  if (b.right <= room.left || b.left >= room.right || b.bottom <= room.top || b.top >= room.bottom) continue;
  const sides = [b.left < room.left - 1, b.top < room.top - 1, b.right > room.right + 1, b.bottom > room.bottom + 1];
  const side = sides.findIndex((cut, i) => cut && (room.of[i] ? /hidden|clip/.test(getComputedStyle(room.of[i])[i % 2 ? "overflowY" : "overflowX"]) : pinned(menu)));
  if (side >= 0) found.push({ rule: "clipped-menu", at: name(menu), by: room.by[side] || "the window" });
}
"""


def view_script() -> str:
    from ui_view_behind import joined

    return joined(_VIEW_JS)
