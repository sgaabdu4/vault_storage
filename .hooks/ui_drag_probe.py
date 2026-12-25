"""The browser drag probe: a frame log that a real mouse drag fills, and the judge that reads it."""

import argparse
import json
import re
import sys
from itertools import pairwise
from pathlib import Path
from typing import TypedDict

Box = list[float]


class Frame(TypedDict):
    down: bool
    pointer: Box | None
    scroll: float
    page: float
    head: Box | None
    cover: bool
    moving: list[Box]
    sibs: list[Box]
    anims: int


Start = TypedDict(
    "Start",
    {
        "item": Box,
        "head": Box | None,
        "list": Box,
        "scroll": float,
        "view": Box,
        "overflow": bool,
        "viewport": float,
        "reduced": bool,
        "image": bool,
    },
)


class Log(TypedDict):
    start: Start
    frames: list[Frame]
    grabbed: Box | None
    changes: int
    native: bool
    order: list[int]
    markers: list[Box]
    grown: Box


STEPS = 20
DRIFT_PX = 8
DRIFT_SHARE = 0.2
SAME_PX = 2
UNJUDGED = (
    "other items that move: the items are neither one line nor a grid of equal sizes"
)
ITEM_SHARE = 0.25
TILE_SHARE = 0.5
SETTLE_FRAMES = 40
LOG_JS = r"""(() => {
const item = document.querySelector(__ITEM__), named = document.querySelector(__TO__);
const grip = item && (__HANDLE__ === null ? item : item.querySelector(__HANDLE__));
if (!item || !named || !grip) return JSON.stringify({ missing: !item ? __ITEM__ : !named ? __TO__ : __HANDLE__ });
const list = item.parentElement;
const to = [...list.children].find((el) => el.contains(named)) || named;
let scroller = document.scrollingElement;
for (let n = list; n && n !== document.body; n = n.parentElement) {
  const s = getComputedStyle(n);
  if (/(auto|scroll)/.test(s.overflowY) && n.scrollHeight > n.clientHeight + 1) { scroller = n; break; }
}
const head = document.querySelector("header, h1");
const box = (el) => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
const centre = (r) => [r[0] + r[2] / 2, r[1] + r[3] / 2];
const siblings = [...list.children].filter((el) => el !== item);
const start = box(item), from = centre(box(grip)), aim = box(to);
const target = [aim[0] + from[0] - start[0], aim[1] + from[1] - start[1]];
const view = scroller === document.scrollingElement ? [0, 0, innerWidth, innerHeight] : box(scroller);
const zone = Math.min(start[3], view[3] / 3);
const inside = (p) => p[0] >= 0 && p[0] <= innerWidth && p[1] >= Math.max(0, view[1]) + zone
  && p[1] <= Math.min(innerHeight, view[1] + view[3]) - zone;
if (!inside(from)) return JSON.stringify({ offscreen: __ITEM__ });
if (!inside(target)) return JSON.stringify({ offscreen: __TO__ });
const media = [...item.querySelectorAll("img, video, canvas")]
  .some((el) => { const r = el.getBoundingClientRect(); return r.width * r.height >= start[2] * start[3] / 2; });
const text = item.textContent;
const log = {
  start: { item: start, head: head && box(head), list: box(list), scroll: scroller.scrollTop, view,
    overflow: list.scrollHeight > list.clientHeight + 1
      || list.getBoundingClientRect().bottom - view[1] + scroller.scrollTop > view[3] + 1,
    viewport: innerHeight, reduced: matchMedia("(prefers-reduced-motion: reduce)").matches, image: media },
  frames: [], grabbed: null, changes: 0, native: false, order: [[...list.children].indexOf(item), -1, [...list.children].indexOf(to)], grown: [0, 0],
};
let pointer = null, down = false, ticking = true;
const sizeOf = (el) => {
  const s = getComputedStyle(el);
  if (el === list) return [0, 0, parseFloat(s.paddingLeft) + parseFloat(s.paddingRight), parseFloat(s.paddingTop) + parseFloat(s.paddingBottom)];
  if (s.display === "none" || /^(absolute|fixed)$/.test(s.position)) return [0, 0, 0, 0];
  const r = el.getBoundingClientRect();
  return [el.offsetWidth ?? r.width, el.offsetHeight ?? r.height, parseFloat(s.marginLeft) + parseFloat(s.marginRight), parseFloat(s.marginTop) + parseFloat(s.marginBottom)];
};
const first = new Map([list, ...siblings].map((el) => [el, sizeOf(el)])), extras = new Map(), grew = [];
const hidden = (size) => !size[0] && !size[1];
// What opens in the list mid-drag: a drop place that was not shown, and what grew from its first size.
const flowExtras = () => {
  const now = [];
  for (const el of [list, ...list.children]) {
    if (el === item) continue;
    const size = sizeOf(el), was = first.get(el);
    if (was && (el === list || !hidden(was))) {
      if (size.some((v, i) => v > was[i])) now.push([el, size]);
    } else if (!hidden(size)) extras.set(el, size.map((v, i) => Math.max(v, (extras.get(el) || [])[i] || 0)));
  }
  grew.push(now);
};
const after = (el) => el === list || el.parentElement === list ? sizeOf(el) : [0, 0, 0, 0];
const at = (e) => { if (e.isTrusted && (e.clientX || e.clientY)) pointer = [e.clientX, e.clientY]; };
const on = {
  pointermove: at, dragover: at, drag: at,
  pointerdown: (e) => { at(e); if (e.isTrusted) { down = true; if (!log.grabbed && (e.clientX || e.clientY)) log.grabbed = [e.clientX, e.clientY]; } },
  pointerup: (e) => { at(e); if (e.isTrusted) down = false; },
  dragstart: (e) => { if (e.isTrusted) log.native = true; },
  dragend: (e) => { if (e.isTrusted) down = false; },
};
for (const [type, run] of Object.entries(on)) addEventListener(type, run, true);
const watch = new MutationObserver((records) => {
  if (down) log.changes += records.filter((r) => [...r.addedNodes].some((n) => n.nodeType === 1)).length;
});
watch.observe(list, { subtree: true, childList: true });
const near = (r) => Math.abs(r.width - start[2]) < 2 && Math.abs(r.height - start[3]) < 2;
const ours = (a) => { const t = a.effect && a.effect.target; return !!t && (list.contains(t) || near(t.getBoundingClientRect())); };
const covered = () => {
  const r = head.getBoundingClientRect();
  return [0.25, 0.5, 0.75].some((f) => {
    const el = document.elementFromPoint(r.left + r.width * f, r.bottom - 2);
    return !!el && !head.contains(el);
  });
};
const tick = () => {
  if (!ticking) return;
  if (down) flowExtras();
  const moving = [...document.querySelectorAll("body *")]
    .filter((el) => !siblings.includes(el) && near(el.getBoundingClientRect())).map(box);
  log.frames.push({ down, pointer, scroll: scroller.scrollTop, page: scrollY, head: head && box(head),
    cover: !!head && covered(), moving,
    sibs: siblings.map(box), anims: document.getAnimations().filter((a) => a.playState === "running" && ours(a)).length });
  if (log.frames.length < 3000) requestAnimationFrame(tick);
};
requestAnimationFrame(tick);
const finish = () => {
  ticking = false;
  watch.disconnect();
  for (const [type, run] of Object.entries(on)) removeEventListener(type, run, true);
  delete window.__heDrag;
  log.markers = [...extras].filter(([el]) => hidden(after(el))).map(([, size]) => size);
  // Growth that is still there after the drop is a change of the list, not a drop place.
  for (const now of grew) {
    const sum = [0, 0];
    for (const [el, size] of now) {
      const was = first.get(el), end = after(el);
      size.forEach((v, i) => { sum[i % 2] += Math.max(0, v - Math.max(was[i], end[i])); });
    }
    log.grown = [Math.max(log.grown[0], sum[0]), Math.max(log.grown[1], sum[1])];
  }
  log.order[1] = item.isConnected ? (item.parentElement === list ? [...list.children].indexOf(item) : -1)
    : [...list.children].findIndex((el) => el.textContent === text);
  return log;
};
Object.defineProperty(window, "__heDrag", { value: finish, configurable: true });
return JSON.stringify({ from, to: target, host: location.host });
})()"""
READ_JS = "JSON.stringify(window.__heDrag ? window.__heDrag() : null)"
PLACEHOLDER = re.compile(r"__(ITEM|TO|HANDLE)__")


def log_script(item: str, to: str, handle: str | None = None) -> str:
    values = {"ITEM": item, "TO": to, "HANDLE": handle}
    return PLACEHOLDER.sub(lambda found: json.dumps(values[found[1]]), LOG_JS)


def path(start: list[float], end: list[float]) -> list[tuple[int, int]]:
    """The pointer stops of one drag: small first steps that start any library's drag, then even steps to the target."""
    return [
        (
            round(start[0] + (end[0] - start[0]) * step / STEPS),
            round(start[1] + (end[1] - start[1]) * step / STEPS),
        )
        for step in range(1, STEPS + 1)
    ]


def _shift(a: list[float], b: list[float]) -> float:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def _overlap(a: list[float], b: list[float]) -> bool:
    return (
        a[0] < b[0] + b[2]
        and b[0] < a[0] + a[2]
        and a[1] < b[1] + b[3]
        and b[1] < a[1] + a[3]
    )


def _in_edge(y: float, view: list[float], item_height: float) -> bool:
    zone = min(item_height, view[3] / 3)
    return y < view[1] + zone or y > view[1] + view[3] - zone


def _followed(frames: list[Frame], offset: list[float]) -> tuple[int, int]:
    """How many held frames there are, and how many keep a box at the grab offset from the pointer."""
    held = [(f, p) for f in frames if f["down"] and (p := f["pointer"])][3:]
    kept = 0
    for frame, pointer in held:
        x, y = pointer[0] - offset[0], pointer[1] - offset[1]
        if any(_shift(b, [x, y]) <= DRIFT_PX for b in frame["moving"]):
            kept += 1
    return len(held), kept


def _jumped(a: Frame, b: Frame, start: Start) -> bool:
    """The page or the list scrolled between two frames while the held pointer was away from that scroller's edge."""
    pointer = b["pointer"]
    if not b["down"] or not pointer:
        return False
    page = [0.0, 0.0, 0.0, start["viewport"]]
    return (
        abs(b["page"] - a["page"]) > 1
        and not _in_edge(pointer[1], page, start["item"][3])
    ) or (
        abs(b["scroll"] - a["scroll"]) > 1
        and not _in_edge(pointer[1], start["view"], start["item"][3])
    )


def _start_faults(start: Start) -> list[str]:
    item = start["item"]
    faults = []
    if not start["overflow"]:
        faults.append(
            "the list does not overflow the screen; drag over realistic data that does"
        )
    if item[3] > ITEM_SHARE * start["viewport"]:
        faults.append(
            f"the item is {round(item[3])} px high, over a quarter of the "
            f"{start['viewport']} px screen; keep it compact"
        )
    if start["image"] and item[2] > TILE_SHARE * start["list"][2]:
        faults.append(
            "a media item spans most of the list width; reorder media as a grid of tiles"
        )
    return faults


def _held_faults(log: Log, grabbed: Box) -> list[str]:
    start, frames = log["start"], log["frames"]
    item = start["item"]
    offset = [grabbed[0] - item[0], grabbed[1] - item[1]]
    faults = []
    pairs = list(pairwise(frames))
    if any(_jumped(a, b, start) for a, b in pairs):
        faults.append(
            "the page scrolled while the pointer was away from the edge (a page jump)"
        )
    if any(
        a["head"]
        and b["head"]
        and abs(b["page"] - a["page"]) <= 1
        and abs(b["scroll"] - a["scroll"]) <= 1
        and _shift(a["head"], b["head"]) > 1
        for a, b in pairs
    ):
        faults.append("the page header or title moved during the drag")
    if not log["native"]:
        held, kept = _followed(frames, offset)
        if held and kept < (1 - DRIFT_SHARE) * held:
            faults.append(
                f"the item left the pointer in {held - kept} of {held} held frames "
                f"(more than {DRIFT_PX} px from where it was grabbed)"
            )
    if any(
        f["down"]
        and f["cover"]
        and (head := f["head"])
        and any(_overlap(b, head) for b in f["moving"])
        for f in frames
    ):
        faults.append("the dragged item covered the page header or title")
    return faults


def _room_made(log: Log) -> bool:
    start, frames = log["start"], log["frames"]
    still = [
        f
        for f in frames
        if abs(f["scroll"] - start["scroll"]) <= 1
        and abs(f["page"] - frames[0]["page"]) <= 1
    ]
    return log["changes"] > 0 or any(
        f["down"]
        and any(_shift(b, s) > 1 for b, s in zip(f["sibs"], frames[0]["sibs"]))
        for f in still
    )


class Items(TypedDict):
    """The items of the list that have a box, the dragged one at `at`; `sibs` picks the others from a frame."""

    slots: list[Box]
    sibs: list[int]
    at: int
    now: int
    aim: int


def _items(log: Log) -> Items:
    at, now, aim = log["order"]
    others = log["frames"][0]["sibs"]
    every = [*others[:at], log["start"]["item"], *others[at:]]
    # A template, a hidden input or a closed drop place has no area, so it holds no slot.
    kept = [i for i, box in enumerate(every) if i == at or all(box[2:])]
    place = {old: new for new, old in enumerate(kept)}
    return {
        "slots": [every[i] for i in kept],
        "sibs": [i - (i > at) for i in kept if i != at],
        "at": place[at],
        "now": place.get(now, -1),
        "aim": place.get(aim, -1),
    }


def _layout(slots: list[Box]) -> str | None:
    """A column, a row, a grid of equal sizes, or None for a layout where a new order can move items anywhere."""
    same = [
        all(abs(box[i] - slots[0][i]) <= SAME_PX for box in slots) for i in range(4)
    ]
    if same[0]:
        return "column"
    if same[1]:
        return "row"
    return "grid" if same[2] and same[3] else None


def not_judged(log: Log) -> list[str]:
    """What the judge leaves out of this drag, for its record."""
    if not log["frames"]:
        return []
    return [UNJUDGED] if _layout(_items(log)["slots"]) is None else []


def _next_cell(slots: list[Box], index: int) -> Box:
    """The cell after the item at `index` in a grid, also past the last item."""
    if index + 1 < len(slots):
        return slots[index + 1]
    columns = sorted({box[0] for box in slots})
    rows = sorted({box[1] for box in slots})
    x, y = slots[index][:2]
    if x < columns[-1]:
        return [next(column for column in columns if column > x), y]
    return [columns[0], y + (rows[1] - rows[0] if len(rows) > 1 else slots[index][3])]


def _gap(a: Box, b: Box, axis: int) -> float:
    """The space between two boxes on one axis, in either order."""
    return max(a[axis], b[axis]) - min(a[axis] + a[axis + 2], b[axis] + b[axis + 2])


def _room(
    items: Items, index: int, layout: str, markers: list[Box], grown: Box
) -> tuple[Box, Box]:
    """The lowest and highest corner that the item at `index` may take to make room for the dragged item."""
    slots, start = items["slots"], items["at"]
    own = slots[index]
    near = slots[index - 1 if index > start else index + 1]
    places = [own[:2], near[:2]]
    axis = 0 if layout == "row" else 1
    gap, forward = 0.0, 1
    if layout == "grid":
        if markers:
            places.append(_next_cell(slots, index)[:2])
    else:
        # The step is the dragged item's own size plus the larger gap beside it.
        beside = [slots[i] for i in (start - 1, start + 1) if 0 <= i < len(slots)]
        gap = max(_gap(slots[start], other, axis) for other in beside)
        # A reversed list runs toward the start of its axis.
        forward = -1 if slots[-1][axis] < slots[0][axis] else 1
        shifted = own[:2]
        step = slots[start][axis + 2] + gap
        shifted[axis] += (-forward if index > start else forward) * step
        places.append(shifted)
    low = [min(p[0] for p in places), min(p[1] for p in places)]
    high = [max(p[0] for p in places), max(p[1] for p in places)]
    # What opens in the list during the drag pushes the later items on.
    for side in (0, 1) if layout == "grid" else (axis,):
        more = grown[side]
        if layout != "grid":
            more += max((m[side] + max(m[side + 2], gap) for m in markers), default=0)
        if forward > 0:
            high[side] += more
        else:
            low[side] -= more
    return low, high


def _strayed(box: Box, low: Box, high: Box) -> bool:
    """Whether a box that is still on the page sits outside the corners `low` and `high`."""
    return any(box[2:]) and any(
        not low[axis] - DRIFT_PX <= box[axis] <= high[axis] + DRIFT_PX
        for axis in (0, 1)
    )


def _at_slot(box: Box, slot: Box) -> bool:
    return _shift(box[:2], slot[:2]) <= DRIFT_PX


def _swapped(items: Items, settled: list[Box]) -> int:
    """The sibling that traded places with the dragged item, when it alone left its slot; else -1."""
    slots, at, aim = items["slots"], items["at"], items["aim"]
    others = slots[:at] + slots[at + 1 :]
    if aim < 0 or aim == at or not settled:
        return -1
    target = aim - (aim > at)
    traded = all(
        _at_slot(box, slots[at] if i == target else slot)
        for i, (box, slot) in enumerate(zip(settled, others))
    )
    return target if traded else -1


def _moved_others(log: Log) -> bool:
    """Whether an item other than the dragged one changed place for a reason other than making room."""
    start, frames = log["start"], log["frames"]
    if not frames[0]["sibs"]:
        return False
    items = _items(log)
    slots, at, aim = items["slots"], items["at"], items["aim"]
    layout = _layout(slots)
    if len(slots) < 2 or layout is None:
        return False
    others = slots[:at] + slots[at + 1 :]
    indices = [i for i in range(len(slots)) if i != at]
    still = [
        f
        for f in frames
        if abs(f["scroll"] - start["scroll"]) <= 1
        and abs(f["page"] - frames[0]["page"]) <= 1
    ]

    def placed(frame: Frame) -> list[Box]:
        return [frame["sibs"][i] for i in items["sibs"] if i < len(frame["sibs"])]

    # Frames between the release and the settled list show the drop animation.
    held = [placed(f) for f in still if f["down"]]
    settled = placed(still[-1]) if still and not still[-1]["down"] else []
    target = _swapped(items, settled)
    rooms = [_room(items, i, layout, log["markers"], log["grown"]) for i in indices]
    if target >= 0:
        # A swap: the item under the pointer may wait in the dragged item's slot.
        start_slot = slots[at][:2]
        rooms = [
            (
                [min(a, b) for a, b in zip(low, start_slot)],
                [max(a, b) for a, b in zip(high, start_slot)],
            )
            for low, high in rooms
        ]
    if any(_strayed(box, *room) for boxes in held for box, room in zip(boxes, rooms)):
        return True
    if not settled:
        return False
    if any(
        i != target and _strayed(box, *_room(items, index, layout, [], [0, 0]))
        for i, (box, index) in enumerate(zip(settled, indices))
    ):
        return True
    if aim < 0:
        return False
    first, last = min(at, aim), max(at, aim, items["now"])
    return any(
        _strayed(box, slot[:2], slot[:2])
        for box, slot, index in zip(settled, others, indices)
        if not first <= index <= last
    )


def _drop_faults(log: Log) -> list[str]:
    start, frames = log["start"], log["frames"]
    faults = []
    released = next(
        (
            i
            for i, f in enumerate(frames)
            if i and frames[i - 1]["down"] and not f["down"]
        ),
        None,
    )
    if released is None:
        faults.append("no release was logged; the drag never dropped")
    else:
        after = frames[released : released + SETTLE_FRAMES]
        steps = sum(a["moving"] != b["moving"] for a, b in pairwise(after))
        animated = any(f["anims"] for f in after) or steps > 1
        if start["reduced"] and animated:
            faults.append("the drop animates under prefers-reduced-motion: reduce")
        elif not start["reduced"] and not animated:
            faults.append("the drop jumps into place with no animation")
    was, now, aim = log["order"]
    if was == now:
        faults.append("the drop left the item in its old place")
    elif aim >= 0 and now != aim:
        faults.append(
            f"the drop put the item at place {now}, not the target's place {aim}"
        )
    return faults


def drag_faults(log: Log) -> list[str]:
    """Each way the logged drag breaks the Drag row of ux.md; empty when it passes."""
    faults = _start_faults(log["start"])
    frames = log["frames"]
    grabbed = log["grabbed"]
    if grabbed is None or not any(f["down"] and f["pointer"] for f in frames):
        return [*faults, "no held pointer frame was logged; the drag did not start"]
    faults += _held_faults(log, grabbed)
    if not _room_made(log):
        faults.append("no frame showed siblings making room or a drop marker")
    if _moved_others(log):
        faults.append(
            "another item changed place for a reason other than making room; keep "
            "each slot still while items load or upload during a drag"
        )
    return faults + _drop_faults(log)


def drag(root: Path, argv: list[str]) -> int:
    """Drag one item of the open page to another with real mouse steps, and judge every frame of it."""
    from browser import ensure_tool, limit_sessions, output_folder, require, run_tool
    from browser_notes import note_navigation

    parser = argparse.ArgumentParser(prog="hard-eng.py browser drag")
    parser.add_argument("--session", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--item", required=True)
    parser.add_argument("--to", required=True)
    parser.add_argument("--handle")
    args = parser.parse_args(argv)
    tool, folder = ensure_tool(), output_folder(root)
    limit_sessions(tool, folder, args.session)
    session = args.session

    def step(*arguments: str) -> str:
        return require(run_tool(tool, folder, session, *arguments))

    script = log_script(args.item, args.to, args.handle)
    reply = json.loads(json.loads(step("eval", script)))
    if "missing" in reply:
        raise ValueError(f"no element on the open page matches {reply['missing']}")
    if "offscreen" in reply:
        raise ValueError(
            f"{reply['offscreen']} is off screen or at its edge, where auto-scroll "
            "moves the list; drag between items in the middle of the screen"
        )
    start = [str(round(value)) for value in reply["from"]]
    note_navigation(folder, session, "drag")
    step("mouse", "move", *start)
    step("mouse", "down")
    for x, y in path(reply["from"], reply["to"]):
        step("mouse", "move", str(x), str(y))
    step("mouse", "up")
    step("wait", "800")
    log = json.loads(json.loads(step("eval", READ_JS)))
    faults = drag_faults(log)
    record = folder / f"{args.name}-drag.json"
    found = {
        "faults": faults,
        "not_judged": not_judged(log),
        "host": reply["host"],
        "start": log["start"],
    }
    record.write_text(json.dumps(found, indent=2))
    print(record)
    for fault in faults:
        print(f"drag: {fault}", file=sys.stderr)
    return 1 if faults else 0
