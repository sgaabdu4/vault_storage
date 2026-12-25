"""What a capture reads from the page with its data requests held, and whether a failed or empty state still shows that loading view."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass

PAGE_TEXT = "document.body ? document.body.innerText : ''"
QUIET_MS = 5000
MARK_MS = 60_000
STAMP = re.compile(r"\d{10,}(\.\d+)?")
CACHE_MARK = (
    "(number) => Math.abs(number * (number.split('.')[0].length < 12 ? 1000 : 1)"
    f" - performance.timeOrigin - entry.start) < {MARK_MS} ? '0' : number"
)
TEXT_AND_REQUESTS = (
    f"((sent) => [{PAGE_TEXT}, sent.filter((entry) => !entry.end"
    f" || performance.now() - entry.start < {QUIET_MS}).length,"
    f" new Set(sent.map((entry) => entry.key.replace(/{STAMP.pattern}/g, {CACHE_MARK}))).size < sent.length])"
    "((window.__heRequests || []).filter((entry) => !entry.prefetch))"
)
REQUESTS = (
    "(window.__heRequests || []).filter((entry) => !entry.prefetch)"
    ".map((entry) => [entry.key, entry.start, entry.end])"
)
BUSY = "[aria-busy=true],[role=progressbar],progress"
WAITING = (
    "[aria-busy=true],[role=progressbar]:not([aria-valuenow]),progress:not([value])"
)
VIEW_SCRIPT = (
    "((shown) => { const all = (root) => [...root.querySelectorAll('*')]"
    ".flatMap((el) => (el.shadowRoot ? [el, ...all(el.shadowRoot)] : [el]));"
    " const drawn = (el) => el.offsetWidth && el.offsetHeight && shown(el);"
    " const place = (el) => { let x = 0, y = 0; for (let box = el; box; box = box.offsetParent) { x += box.offsetLeft; y += box.offsetTop; } return [x, y]; };"
    " const key = (el) => [el.localName, ...place(el), el.offsetWidth, el.offsetHeight].join(' ');"
    " const spun = new Set(document.getAnimations().filter((run) => run.playState === 'running'"
    " && run.effect && run.effect.getComputedTiming().iterations === Infinity).map((run) => run.effect.target));"
    " const seen = document.body ? all(document.body) : [];"
    " const name = (el) => (el.id ? `${el.localName}#${el.id}` : [el.localName,"
    " ...['role', 'aria-label', 'aria-labelledby', 'class'].map((key) => el.getAttribute(key))].join('|'));"
    " const roots = [document.documentElement, document.body].filter(Boolean);"
    f" const marks = [...roots, ...seen].filter((el) => (el.matches({json.dumps(BUSY)}) || spun.has(el)) && shown(el)).map(name);"
    " return RESULT; })((el) => el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }))"
)
LAYOUT = (
    "seen.filter(drawn).map(key).join('|').split('')"
    ".reduce((hash, letter) => (hash * 31 + letter.charCodeAt(0)) | 0, 0)"
)
BONES = (
    "(() => { const clear = (color) => /^rgba\\(.*,\\s*0\\)$|\\/\\s*0\\)$/.test(color);"
    " const painted = (style) => !clear(style.backgroundColor) || style.backgroundImage !== 'none'"
    " || ['Top', 'Right', 'Bottom', 'Left'].some((side) => parseFloat(style[`border${side}Width`]) && !clear(style[`border${side}Color`]));"
    " const control = (el) => el.closest('a[href],button,input,select,textarea,img,[role=button],[role=link],[role=img]');"
    " const box = (el) => !el.shadowRoot && !el.children.length && !el.textContent.trim() && drawn(el) && big(el) && painted(getComputedStyle(el));"
    " const big = (el) => Math.max(el.getBoundingClientRect().width, el.getBoundingClientRect().height) > 64;"
    " const shapes = (el) => el.localName === 'svg' && !el.parentElement.closest('svg') && shown(el) && big(el)"
    " && el.querySelectorAll('rect').length > 1 && ![...el.querySelectorAll('text')].some((text) => text.textContent.trim());"
    " return seen.filter((el) => el.getRootNode() === document && !control(el) && (box(el) || shapes(el))).map(name); })()"
)
HELD = VIEW_SCRIPT.replace("RESULT", f"[{LAYOUT}, marks, {BONES}, {REQUESTS}]")
VIEW = VIEW_SCRIPT.replace("RESULT", f"[{LAYOUT}, marks]")
LOADED = VIEW_SCRIPT.replace("RESULT", f"[marks, {BONES}, {REQUESTS}]")
MARKS = VIEW_SCRIPT.replace("RESULT", "marks")
WAITS = VIEW_SCRIPT.replace(
    "RESULT",
    f"[...roots, ...seen].filter((el) => (el.matches({json.dumps(WAITING)}) || spun.has(el)) && shown(el)).map(name)",
)
NOT_SHOWN = {"error": "failure-not-shown", "empty": "empty-not-shown"}

Step = Callable[..., str]


@dataclass
class Held:
    """The held page: its text, layout, loading marks and skeleton bones, the loaded page's marks (None when unknown), whether it is a loading view, the keys of its data requests, the number that the loaded page sends only after a reply, the wait selectors that it shows already, the frame parts of the loaded page and the place of the first blocked read."""

    text: str
    layout: int
    marks: list[str]
    loaded: list[str] | None
    loading: bool
    bones: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    later: int = 0
    shown: tuple[str, ...] = ()
    parts: tuple[str, ...] = ()
    place: str = ""


def unstamped(key: str) -> str:
    """The request key with each number of 10 digits or longer, such as a timestamp, made the same."""
    return STAMP.sub("0", key)


def read_held(step: Step, blank: bool) -> Held:
    """The open held page, a loading view unless blank until `loading_view` reads it against the loaded page."""
    layout, marks, bones, requests = json.loads(step("eval", HELD))
    text = json.loads(step("eval", PAGE_TEXT))
    keys = tuple(unstamped(key) for key, _, _ in requests)
    return Held(text, layout, marks, [], not blank, tuple(bones), keys)


def later_requests(requests: list[tuple[str, float, float]], held: Held) -> int:
    """How many data requests of the loaded page started after its first reply and were not sent by the held page, which gets no reply."""
    replies = [end for _, _, end in requests if end]
    if not replies:
        return 0
    first = min(replies)
    return sum(
        start >= first and unstamped(key) not in held.keys for key, start, _ in requests
    )


def loading_view(step: Step, held: Held, limited: bool) -> Held:
    """The held page read against the open loaded page: it keeps only the loading marks that the loaded page lacks, and is a loading view only with one of them or a skeleton bone (a painted box with no text, or SVG box shapes larger than an icon) that the loaded page lacks; a loaded page still busy at the settle limit is no reference, so its loaded marks are unknown (None)."""
    loaded, kept, requests = json.loads(step("eval", LOADED))
    held.later = later_requests(requests, held)
    if limited:
        held.loaded = None
        return held
    held.marks = [mark for mark in held.marks if mark not in loaded]
    held.loaded = loaded
    skeleton = any(bone not in kept for bone in held.bones)
    held.loading = held.loading and (bool(held.marks) or skeleton)
    return held


def still_held(
    step: Step, opened: tuple[bool, str] | None, held: Held, failed: bool = True
) -> bool:
    """Whether the open page still shows the held loading view while a data request is pending or started in the last `QUIET_MS`, or, when its requests `failed`, after it sent one request to the same address more than once (a number that is the time of the send, as a cache mark is, makes no new address), since such a page retries and may wait longer than that before its next try."""
    if opened is None or not held.loading:
        return False
    text, recent, repeated = json.loads(step("eval", TEXT_AND_REQUESTS))
    return bool(recent or (failed and repeated)) and in_loading_view(step, held, text)


def in_loading_view(step: Step, held: Held, text: str) -> bool:
    """Whether the open page with `text` still shows the held loading view: the held text with a mark the loaded page lacks, or with no loading mark on the held page and the held layout; with unknown loaded marks, the held text alone."""
    if not held.loading or text != held.text:
        return False
    if held.loaded is None:
        return True
    loaded = held.loaded
    if held.marks:
        return any(mark not in loaded for mark in json.loads(step("eval", MARKS)))
    layout, marks = json.loads(step("eval", VIEW))
    return layout == held.layout or any(mark not in loaded for mark in marks)


def not_shown(
    step: Step,
    state: str,
    held: Held,
    page: tuple[bool, str] | None,
    landed: str,
) -> tuple[bool, list[dict[str, object]]] | None:
    """The fault of a state page that went quiet on the held loading view, so the user still sees loading; None for any other page, and when the loaded marks are unknown. Skeleton bones count only in the failed open, where a kept first view hides the failure; an empty reply may keep a first-view notice with painted boxes, so an empty page faults only on a loading mark."""
    if page is None or page[1] != landed or not held.loading or held.loaded is None:
        return None
    if state == "empty" and not held.marks:
        return None
    if not in_loading_view(step, held, json.loads(step("eval", PAGE_TEXT))):
        return None
    return page[0], [{"rule": NOT_SHOWN[state], "at": "page"}]
