"""Bounds of SVG paint in browser view measurements."""

SVG_PAINT_JS = r"""const svgClipBox = (el, box, viewBox) => {
  const matrix = el.getScreenCTM();
  if (!matrix || matrix.a <= 0 || matrix.d <= 0 || matrix.b || matrix.c) return null;
  const scale = { scaleX: matrix.a, scaleY: matrix.d };
  if (!viewBox) return { ...box, ...scale };
  const svg = el.ownerSVGElement, view = svg.viewBox.baseVal;
  const left = matrix.e + view.x * scale.scaleX, top = matrix.f + view.y * scale.scaleY;
  return {
    ...scale, left, top, right: left + (view.width || svg.clientWidth) * scale.scaleX,
    bottom: top + (view.height || svg.clientHeight) * scale.scaleY,
  };
};
const svgShapes = (parent) => [...parent.children].flatMap((child) =>
  child.matches("g") ? svgShapes(child) : child instanceof SVGGraphicsElement
    && !child.matches("defs,symbol,clipPath,mask,pattern,marker") ? [child] : []);
const svgColorPaint = (color, opacity) => +opacity > 0 && (color.startsWith("url(") || opaque(color));
const svgMediaApplies = (media) => !media?.mediaText || matchMedia(media.mediaText).matches;
const svgMatchedDeclarations = memo((ref) => stylesheetDeclarations(ref.getRootNode()).flatMap(({ selector, style, conditions }) => {
  if (conditions.some((rule) => !svgMediaApplies(rule.media)
    || (rule instanceof CSSSupportsRule && !CSS.supports(rule.conditionText)))) return [];
  try { return ref.matches(selector) ? [style] : []; } catch { return []; }
}));
const svgDeclarationsFor = (ref, key) => {
  const declarations = [ref.style, ...svgMatchedDeclarations(ref)]
    .filter((style) => style.getPropertyValue(key));
  const important = declarations.filter((style) => style.getPropertyPriority(key) === "important");
  if (important.length) return important[0] === ref.style ? [ref.style] : important;
  return declarations[0] === ref.style ? [ref.style] : declarations;
};
const svgInheritsPaint = (value) => ["inherit", "unset"].includes(value.trim());
let svgCascadeProbe = 0;
const svgWinningInheritance = (ref, key) => {
  const declarations = svgDeclarationsFor(ref, key);
  if (!declarations.length) return svgInheritsPaint(ref.getAttribute(key) || "inherit");
  const inherited = declarations.filter((style) => svgInheritsPaint(style.getPropertyValue(key)));
  if (!inherited.length || inherited.length === declarations.length)
    return inherited.length > 0;
  const probe = "--he-svg-cascade-" + (++svgCascadeProbe);
  try {
    for (const style of declarations)
      style.setProperty(probe, inherited.includes(style) ? "inherited" : "authored", style.getPropertyPriority(key));
    return getComputedStyle(ref).getPropertyValue(probe).trim() === "inherited";
  } finally {
    for (const style of declarations) style.removeProperty(probe);
  }
};
const svgInstanceProperty = (shape, ref) => {
  const use = getComputedStyle(shape);
  if (ref === shape || !(ref instanceof SVGGeometryElement)) return (key) => use.getPropertyValue(key);
  const target = getComputedStyle(ref), parent = getComputedStyle(ref.parentElement);
  return (key) => {
    const value = target.getPropertyValue(key), inherited = use.getPropertyValue(key);
    if (value === inherited || value !== parent.getPropertyValue(key)) return value;
    return svgWinningInheritance(ref, key) ? inherited : value;
  };
};
const svgRects = (svg, clip) => svgShapes(svg).filter(visiblePaint).flatMap((shape) => {
    const ref = shape instanceof SVGUseElement && shape.href.baseVal.startsWith("#")
      ? shape.ownerDocument.getElementById(shape.href.baseVal.slice(1)) : shape;
    const read = svgInstanceProperty(shape, ref);
    if (read("visibility") !== "visible" || read("display") === "none"
      || (ref instanceof SVGGeometryElement && +getComputedStyle(ref).opacity === 0)) return [];
    const fill = !ref?.matches("line") && svgColorPaint(read("fill"), read("fill-opacity"));
    const stroke = parseFloat(read("stroke-width")) > 0 && svgColorPaint(read("stroke"), read("stroke-opacity"));
    const other = !(ref instanceof SVGGeometryElement)
      || [getComputedStyle(shape).filter, read("filter"), read("marker-start"), read("marker-mid"), read("marker-end")]
        .some((value) => value && value !== "none");
    if (!fill && !stroke && !other) return [];
    let bounds = stroke || other ? clip : shape.getBoundingClientRect();
    if (ref !== shape && ref instanceof SVGGeometryElement)
      bounds = intersectPaint(bounds, insetPaint(scaledBox(shape), getComputedStyle(ref), shape));
    return [clipBounds(bounds, shape, svg)];
});
"""
