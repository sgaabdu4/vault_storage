"""The states of a capture: the frame parts before the page's code runs, while its data requests are held and when it is loaded, the page with empty and with failed data replies, and the findings from comparing them."""

import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import cast

from browser_states import ScriptRan
from ui_held_view import (
    Held,
    loading_view,
    not_shown,
    read_held,
    still_held,
)
from ui_requests import BLANK_JS, HOLD_KEY, PLACE_JS, settle_script

NEW_PROCESS = ("open", "data:text/html,")
BLOCK_SCRIPTS = ("network", "route", "**", "--abort", "--resource-type", "script")
FAIL_DATA = ("network", "route", "**", "--abort", "--resource-type", "xhr,fetch")
HOLD_ON = f"sessionStorage.setItem({json.dumps(HOLD_KEY)}, 'hold')"
EMPTY_ON = ("eval", f"sessionStorage.setItem({json.dumps(HOLD_KEY)}, 'empty')")
MODE = "window.__heMode || ''"
RETRY_WAITS = 8
FRAME_PARTS = (
    "header,nav,h1,[role=banner],[role=navigation],"
    ":is(header,[role=banner]) :is(a,button,[role=button])"
)
CONTENT = "article,section,aside,dialog,li,[role=dialog]"
MOVE_PX = 1
END_WIDTHS = {390: 320, 1280: 3840}
END_RULES = frozenset(
    [
        "overflow",
        "clipped-control",
        "clipped-chrome",
        "clipped-box",
        "clipped-menu",
        "tap-size",
        "long-line",
    ]
)
MOVES = 3
WAIT_READY_JS = """(async () => {
const sel = SEL_JSON;
const stopBy = performance.now() + WAIT_MS;
const ready = () => {
  try {
    const el = document.querySelector(sel);
    if (!el || !el.checkVisibility({ checkVisibilityCSS: true })) return false;
    const box = el.getBoundingClientRect();
    return box.width > 0 || box.height > 0;
  } catch { return false; }
};
while (!ready() && performance.now() < stopBy) await new Promise((done) => setTimeout(done, 50));
return ready();
})()"""
VISIBLE = "{ checkOpacity: true, checkVisibilityCSS: true }"
FRAME_SCRIPT = """(() => {
BLANK_JS
const VISIBLE = VISIBLE_OPTIONS;
const NAMES = new Set(["header", "nav", "h1", "a", "button"]);
const BAR = "header,[role=banner]";
const counts = {};
const parts = {};
for (const el of document.querySelectorAll(PARTS_JSON)) {
  const box = el.getBoundingClientRect();
  if (!el.checkVisibility(VISIBLE) || box.width < 1 || box.height < 1) continue;
  const bar = el.matches(BAR) ? el : el.closest(BAR);
  const own = bar || el;
  if (el.localName !== "h1" && own.parentElement && own.parentElement.closest(CONTENT_JSON)) continue;
  if (el.localName !== "h1" && own.closest("main") && !own.querySelector("h1")) continue;
  const name = NAMES.has(el.localName) ? el.localName : el.getAttribute("role");
  counts[name] = (counts[name] || 0) + 1;
  parts[`${name} ${counts[name]}`] = [box.left, box.top + scrollY, box.right, box.bottom + scrollY].map(Math.round);
}
const ran = performance.getEntriesByType("resource").some((e) => e.initiatorType === "script" && e.responseStatus > 0);
const holds = (window.__heRequests || []).some((entry) => entry.held && !entry.prefetch);
BUSY_JS
const status = performance.getEntriesByType("navigation")[0]?.responseStatus || 0;
return JSON.stringify({ blank, parts, ran, holds, busy, status, place: PLACE_JS });
})()""".replace("VISIBLE_OPTIONS", VISIBLE)
BUSY_JS = """const animated = (root) => root.getAnimations({ subtree: true }).some((a) => a.playState === "running" || a.pending);
const onTop = (root) => root.querySelector(":modal,:popover-open,:fullscreen") !== null;
const unjudged = (root) => animated(root) || onTop(root) || [root, ...root.querySelectorAll("*")].some((el) => el.shadowRoot && unjudged(el.shadowRoot));
const busy = [], busyCounts = {}, regions = (window.__heBusy = {});
for (const el of document.querySelectorAll('[aria-busy="true"]')) {
  const count = (busyCounts[el.localName] = (busyCounts[el.localName] || 0) + 1);
  if (!unjudged(el)) busy.push(`${el.localName} ${count}`);
  regions[`${el.localName} ${count}`] = el;
}"""
PAINT_REGION = """(() => {
const region = window.__heBusy?.[AT];
if (!region) return false;
window.__heStyle = region.getAttribute("style");
region.style.setProperty("transition", "none", "important");
for (const [name, value] of Object.entries(PAINT)) region.style.setProperty(name, value, "important");
return true;
})()"""
RESTORE_REGION = """(() => {
const region = window.__heBusy?.[AT], own = window.__heStyle;
if (!region) return false;
const kept = region.isConnected && Object.keys(PAINT).every((name) => region.style.getPropertyPriority(name) === "important");
region.style.cssText = `${own || ""};transition:none!important`;
getComputedStyle(region).opacity;
region.style.cssText = own || "";
if (region.getAttribute("style") !== own) {
  if (own === null) region.removeAttribute("style");
  else region.setAttribute("style", own);
}
return kept;
})()"""
MARK = {"background": "#f0f"}
CORNER = {"background": "linear-gradient(#f0f, #f0f) 100% 100% / 2px 2px no-repeat"}
HIDE = {"opacity": "0", "visibility": "hidden"}
WHOLE_PAGE = "--full"
WATCH = (3, 30)

Finding = dict[str, object]
Frame = dict[str, object]
type StateMeasure = Callable[[], tuple[list[Finding], bool]]
type Findings = Callable[[], list[Finding]]


def tool_steps(
    tool: str, root: Path, session: str, check_folds: bool = False
) -> tuple[Callable[..., str], StateMeasure, Findings]:
    """A step of the capture's session that fails on a tool error, its page measure, and its fold probe. A step with `--state` that starts the browser again marks the state, since what the session held is gone."""
    from browser import measure_page, output_folder, require, run_tool
    from ui_scale import design_scale

    folder = output_folder(root)

    def step(*arguments: str, text: str | None = None) -> str:
        done = run_tool(tool, folder, session, *arguments, text=text)
        output = require(done)
        if arguments[:1] == ("--state",) and "relaunched browser" in done.stderr:
            from browser_indexed_db import CaptureState

            if isinstance(state := arguments[1], CaptureState):
                state.replaced = True
        return output

    def measure() -> tuple[list[Finding], bool]:
        found, _, has_folds = measure_page(
            tool, folder, session, design_scale(root), check_folds=check_folds
        )
        return found, has_folds

    def probe() -> list[Finding]:
        from ui_fold import fold_findings

        return fold_findings(tool, folder, session)

    return step, measure, probe


def frame_script() -> str:
    """The page's blank flag, the box of each visible frame part keyed by its name and order, the page's place and HTTP status, whether a script file loaded, whether a data request is held, and the name of each busy region in which the browser lists no running animation, since a picture of one shows a single moment, and no open modal dialog, popover or full-screen part, since hiding the region may leave it on the screen."""
    return (
        FRAME_SCRIPT.replace("BUSY_JS", BUSY_JS)
        .replace("BLANK_JS", BLANK_JS)
        .replace("PLACE_JS", PLACE_JS)
        .replace("PARTS_JSON", json.dumps(FRAME_PARTS))
        .replace("CONTENT_JSON", json.dumps(CONTENT))
    )


def page_frame(step: Callable[..., str]) -> Frame:
    return json.loads(json.loads(step("eval", "--stdin", text=frame_script())))


def set_viewport(
    step: Callable[..., str], width: int, state: str | None, *, close: bool = False
) -> None:
    command = ("set", "viewport", str(width), "900")
    if state:
        from browser_indexed_db import CaptureState, try_restore

        if not isinstance(state, CaptureState):
            state = CaptureState(state)
        if close or state.copy is not None:
            step("close")
            state.replaced = True
        if state.copy is None or not try_restore(step, state, state.copy):
            step("--state", state, *command)
            return
    elif close:
        step("close")
    step(*command)


def fresh_open(
    step: Callable[..., str],
    width: int,
    state: str | None,
    origin_url: str | None = None,
) -> None:
    """Start a fresh session at `width` with `--state` reloaded; when `origin_url` is given, land on it with scripts blocked and follow its redirects, then clear what inline code stored in sessionStorage, so the next open runs on the app's origin as a first visit."""
    set_viewport(step, width, state, close=True)
    if origin_url is not None:
        step(*BLOCK_SCRIPTS)
        step("open", origin_url)
        step("wait", "--load", "load")
        step("eval", "sessionStorage.clear()")
        step("network", "unroute", "**")


def frames_before_code(
    step: Callable[..., str],
    url: str,
    state: str | None,
    fresh_widths: bool,
) -> dict[int, Frame]:
    """The page at each width with every script request blocked, taken before any open that lets the browser keep a script file, since a kept file runs past the block. A session that was in use may keep one already, in the memory of its page's process, so it first opens a `data:` page, which gets another process and keeps the session's cookies and storage."""
    from browser import WIDTHS

    frames: dict[int, Frame] = {}
    for width in WIDTHS:
        fresh = width == WIDTHS[0] or fresh_widths
        set_viewport(step, width, state if fresh else None, close=fresh_widths)
        if fresh:
            if not fresh_widths:
                with suppress(ValueError):
                    step(*NEW_PROCESS)
            step(*BLOCK_SCRIPTS)
        step("open", url)
        step("wait", "--load", "load")
        frames[width] = page_frame(step)
        if frames[width]["ran"]:
            step("network", "unroute", "**")
            raise ScriptRan(
                f"a script file of the page ran at width {width} although the capture blocked "
                "script requests, because the browser served it itself, as a service worker does, "
                "so no image was kept; capture with a new --session name, and give --state FILE "
                "when the page needs a sign-in; when a new session is refused too, turn the "
                "service worker off in the test setup"
            )
    step("network", "unroute", "**")
    return frames


def reread_before_code(
    step: Callable[..., str],
    url: str,
    state: str | None,
    records: dict[int, tuple[Path, Held]],
) -> None:
    """Keep a `blank-before-code` or `frame-after-code` finding only when a second blocked read, in a new session, finds it too: a page or part that comes and goes between takes is no fault of the page's code. A second read that lands on another page, such as a sign-in page, or gets an error status, cannot judge it, so the first finding stays."""
    for width, (record, held) in records.items():
        payload = json.loads(record.read_text())
        early = {"blank-before-code", "frame-after-code"}
        findings = [item for item in payload["findings"] if item["rule"] in early]
        if not findings:
            continue
        set_viewport(step, width, state, close=True)
        step(*BLOCK_SCRIPTS)
        step("open", url)
        step("wait", "--load", "load")
        again = page_frame(step)
        step("network", "unroute", "**")
        other = str(again.get("place", "")) != held.place
        if other or cast(int, again.get("status", 0)) >= 400:
            continue
        parts = cast(dict[str, list[int]], again["parts"])
        kept = [item for item in findings if item["rule"] == "frame-after-code"]
        if findings != kept:
            kept = (
                findings
                if again["blank"]
                else [{"rule": "frame-after-code", "at": at} for at in held.parts]
            )
        payload["findings"] = [
            item for item in payload["findings"] if item["rule"] not in early
        ] + [
            item
            for item in kept
            if item["rule"] != "frame-after-code" or item["at"] not in parts
        ]
        record.write_text(json.dumps(payload, indent=2) + "\n")


def loaded_findings(
    step: Callable[..., str],
    early: tuple[Frame, Frame],
    held: object,
    limited: bool,
) -> list[Finding]:
    """With the loaded page open: read the held page against it, then compare the frames before the code, while the data loads and when loaded."""
    view = cast(Held, held)
    loading_view(step, view, limited)
    loaded = page_frame(step)
    view.parts = tuple(cast(dict[str, list[int]], loaded["parts"]))
    view.place = str(early[0].get("place", ""))
    return frame_findings(*early, loaded)


def frame_findings(before: Frame, loading: Frame, loaded: Frame) -> list[Finding]:
    """A blank page or a missing frame part before the code runs, a frame part that is missing or moved while the data loads, and a busy region that shows nothing then."""
    parts = cast(dict[str, list[int]], loaded["parts"])
    early = cast(dict[str, list[int]], before["parts"])
    held = cast(dict[str, list[int]], loading["parts"])
    found: list[Finding] = (
        [{"rule": "blank-before-code", "at": "page"}]
        if before["blank"]
        else [
            {"rule": "frame-after-code", "at": part}
            for part in parts
            if part not in early
        ]
    )
    moved: list[Finding] = [
        {"rule": "frame-moved", "at": part}
        for part, box in parts.items()
        if part not in held
        or any(abs(a - b) > MOVE_PX for a, b in zip(box, held[part], strict=True))
    ]
    return found + moved + empty_busy(loading)


def picture(step: Callable[..., str], file: Path, *options: str) -> bytes:
    """One picture of the held page; it shows page data, so its file goes at once."""
    step("screenshot", *options, str(file))
    data = file.read_bytes()
    file.unlink()
    return data


def painted_picture(
    step: Callable[..., str], file: Path, at: str, paint: dict[str, str], *options: str
) -> bytes | None:
    """The picture with one style forced on the region, which then gets its own style back; None when the region left the page or lost the forced style, so the picture proves nothing."""
    region, forced = json.dumps(at), json.dumps(paint)
    step("eval", PAINT_REGION.replace("[AT]", f"[{region}]").replace("PAINT", forced))
    try:
        data = picture(step, file, *options)
    finally:
        restore = RESTORE_REGION.replace("[AT]", f"[{region}]")
        kept = json.loads(step("eval", restore.replace("PAINT", forced)))
    return data if kept else None


def proven_empty(step: Callable[..., str], held: Frame) -> list[str]:
    """The busy regions of the held page that a mark shows on the screen (so in view, on a page that does not move), that are not cut off (a mark in the last corner changes the whole page) and show nothing (hiding them changes no byte of the whole page). A region that changes the screen when it hides needs no picture of the whole page. No region gets a finding when the last pictures, for the seconds and the pictures of `WATCH`, see the page change."""
    if not held.get("holds") or not held["busy"]:
        return []
    empty: list[str] = []
    with TemporaryDirectory(prefix="hard-eng-look-") as folder:
        file = Path(folder) / "held.png"
        screen, page = picture(step, file), None
        for at in cast(list[str], held["busy"]):
            if painted_picture(step, file, at, MARK) in (None, screen):
                continue
            if painted_picture(step, file, at, HIDE) != screen:
                continue
            page = page or picture(step, file, WHOLE_PAGE)
            if painted_picture(step, file, at, CORNER, WHOLE_PAGE) in (None, page):
                continue
            if painted_picture(step, file, at, HIDE, WHOLE_PAGE) == page:
                empty.append(at)
        if not empty or picture(step, file) != screen:
            return []
        seconds, pictures = WATCH
        end, taken = monotonic() + seconds, 0
        while picture(step, file, WHOLE_PAGE) == page:
            taken += 1
            if taken >= pictures and monotonic() >= end:
                return empty
    return []


def empty_busy(held: Frame) -> list[Finding]:
    return [
        {"rule": "empty-busy", "at": at}
        for at in cast(list[str], held.get("empty", []))
    ]


StatePage = tuple[bool, list[Finding]]


def settled(
    step: Callable[..., str], storage: bool = False
) -> tuple[int, bool, str, bool]:
    """The open page's HTTP status, blank flag, landing place and settle-limit flag once it is still."""
    status, blank, landed, limited = json.loads(
        json.loads(step("eval", "--stdin", text=settle_script(storage)))
    )
    return int(status), bool(blank), str(landed), bool(limited)


def settled_after_moves(
    step: Callable[..., str], storage: bool = False
) -> tuple[int, bool, str, bool]:
    """`settled` for a page that may move to another page while it settles, as an app does after a failed session request."""
    for _ in range(MOVES):
        try:
            return settled(step, storage)
        except ValueError as error:
            if "navigated" not in str(error):
                raise
            step("wait", "--load", "load")
    return settled(step, storage)


def measured_in_place(
    step: Callable[..., str],
    measure: Callable[[], tuple[list[Finding], bool]],
    landed: str,
    probe: Callable[[], list[Finding]],
) -> list[Finding] | None:
    """The open page's findings, or None when it leaves `landed` during or right after the measure, as an app does after a failed session request."""
    try:
        found, has_folds = measure()
        if json.loads(step("eval", PLACE_JS)) != landed:
            return None
        return found + (probe() if has_folds else [])
    except ValueError as error:
        if "navigated" not in str(error):
            raise
        return None


def state_open(
    step: Callable[..., str],
    url: str,
    setup: tuple[str, ...],
    mode: str,
    on_miss: Callable[[str], None] | None = None,
) -> tuple[bool, str] | None:
    """Open the page after `setup` and return its blank flag and landing place; the mode key lives on the current page's origin, so a page that moved to another origin takes it on a second try, and None means the key never reached the page."""
    landed = url
    for _ in range(2):
        if setup:
            step(*setup)
        step("open", url)
        step("wait", "--load", "load")
        _, blank, landed, _ = settled_after_moves(step)
        if not mode or json.loads(step("eval", MODE)) == mode:
            return blank, landed
    if on_miss is not None:
        on_miss(landed)
    return None


def held_page(
    step: Callable[..., str],
    measure: Callable[[], list[Finding]],
    url: str,
    width: int,
    session: str,
    wait_steps: Sequence[Sequence[str]],
    state: str | None,
    on_miss: Callable[[str], None],
) -> tuple[bool, Frame, list[Finding], Held]:
    """Open the page with its data requests held; its blank flag, frame parts, findings and held view. A page with steps starts from a new session."""
    if wait_steps:
        fresh_open(step, width, state, url)
    else:
        step("set", "viewport", str(width), "900")
    held = state_open(step, url, ("eval", HOLD_ON), "hold", on_miss)
    if held is None:
        raise ValueError(
            f"the capture could not hold the page's data requests at width {width}; "
            f"close session {session} and capture again"
        )
    loading, found = page_frame(step), measure()
    view = read_held(step, held[0])
    view.shown = tuple(
        target
        for _, target in wait_steps
        if not target.isdigit() and shows(step, target, 0)
    )
    loading["empty"] = proven_empty(step, loading)
    return held[0], loading, found, view


def check_settled(step: Callable[..., str], width: int) -> tuple[str, bool]:
    """Wait for the open page to settle; where it landed and whether the settle limit ended first; an error or blank page keeps no image."""
    status, blank, landed, limited = settled_after_moves(step)
    if status >= 400:
        raise ValueError(
            f"the page answered HTTP {status} at width {width}, so no image was kept"
        )
    if blank:
        raise ValueError(
            f"the page is blank at width {width}: it shows no text and draws nothing, "
            "so no image was kept"
        )
    return landed, limited


def loaded_open(
    step: Callable[..., str],
    url: str,
    width: int,
    fresh: bool,
    state: str | None,
) -> tuple[str, bool]:
    """Open the page and wait for its load event and a still layout, not for network idle: a payment, chat or analytics frame keeps a connection open."""
    if fresh:
        fresh_open(step, width, state)
    step("open", url)
    step("wait", "--load", "load")
    return check_settled(step, width)


def past_held(
    step: Callable[..., str],
    opened: tuple[bool, str] | None,
    held: Held,
    failed: bool = True,
) -> tuple[bool, str] | None:
    """Wait while the page still shows the held loading view, as an app that retries a failed request does, and return its blank flag and landing place; None when it never moved past it. A held page that is no loading view, a page that left that view, or a page with no data request pending or started lately, is not waited on, so a blank state page is judged as blank, a static page costs no wait and a quiet page goes to `not_shown`."""
    for _ in range(RETRY_WAITS):
        if not still_held(step, opened, held, failed):
            return opened
        step("wait", "1000")
        _, blank, landed, _ = settled_after_moves(step)
        opened = (blank, landed)
    return None if still_held(step, opened, held, failed) else opened


def shows(step: Callable[..., str], selector: str, limit: int) -> bool:
    """Whether an element of `selector` is visible within `limit` ms."""
    script = WAIT_READY_JS.replace("SEL_JSON", json.dumps(selector)).replace(
        "WAIT_MS", str(limit)
    )
    return bool(json.loads(step("eval", "--stdin", text=script)))


def past_loading_view(
    step: Callable[..., str], held: Held, landed: str, width: int
) -> str:
    """Where the loaded page landed once it is past the held loading view. Only a data request that is open now and stays open through the wait, with the held text and a mark of the held page that waits (busy, an endless animation, or a progress bar with no value), keeps no image; a request that ends and is sent again proves nothing. A finished page can hold a painted box or a goal bar beside a live channel, so those keep the image and print a note."""
    from ui_held_view import LOADED, PAGE_TEXT, WAITS

    def open_in_view() -> set[tuple[str, float]]:
        marks, bones, requests = json.loads(step("eval", LOADED))
        there = set(held.marks) & set(marks) or set(held.bones) & set(bones)
        if not there or json.loads(step("eval", PAGE_TEXT)) != held.text:
            return set()
        return {(key, start) for key, start, end in requests if not end}

    waiting = open_in_view() if held.loading else set()
    if not waiting:
        return landed
    for _ in range(RETRY_WAITS):
        step("wait", "1000")
        _, _, now, _ = settled_after_moves(step)
        waiting &= open_in_view()
        if now != landed or not waiting:
            return check_settled(step, width)[0]
    if not set(held.marks) & set(json.loads(step("eval", WAITS))):
        print(
            f"browser: at width {width} the page shows the text and empty boxes of its held view while a data request is open; "
            "if a box is a skeleton, give the capture the data that the page waits for"
        )
        return landed
    raise ValueError(
        f"the loaded page still shows the loading view of the page with its data requests held at width {width} "
        "while a data request is still open, so no image was kept; give the capture the data that the page waits for"
    )


def _wait_ready(
    step: Callable[..., str],
    opened: tuple[bool, str] | None,
    wait_steps: Sequence[Sequence[str]],
) -> tuple[bool, str] | None:
    """Apply wait-only readiness steps with a bounded timeout on empty and error opens; None when a numeric wait is longer than that bound, a selector never appears or the page navigates away."""
    if opened is None or not wait_steps:
        return opened
    limit = RETRY_WAITS * 1000
    for wait_step in wait_steps:
        target = wait_step[1]
        if target.isdigit():
            if int(target) > limit:
                return None
            step("wait", target)
            continue
        try:
            ready = shows(step, target, limit)
        except ValueError as error:
            if "navigated" not in str(error):
                raise
            return None
        if not ready:
            return None
    _, blank, landed, _ = settled_after_moves(step)
    return blank, landed


def _judge_state(
    step: Callable[..., str],
    measure: Callable[[], tuple[list[Finding], bool]],
    landed: str,
    probe: Callable[[], list[Finding]],
    page: tuple[bool, str] | None,
) -> StatePage | None:
    if page is None or page[1] != landed:
        return None
    found = measured_in_place(step, measure, landed, probe)
    return None if found is None else (page[0], found)


def end_page(
    step: Callable[..., str],
    measure: Callable[[], tuple[list[Finding], bool]],
    url: str,
    landed: str,
    end: int,
    wait_steps: Sequence[Sequence[str]],
    auth_state: str | None,
) -> StatePage | None:
    """The loaded page at one end of the screen range: measured only, with no picture, and opened again, since the captured page holds fixed boxes in place of its frames."""
    if wait_steps:
        fresh_open(step, end, auth_state)
    else:
        step("set", "viewport", str(end), "900")
    opened = _wait_ready(step, state_open(step, url, (), ""), wait_steps)
    page = _judge_state(step, measure, landed, list, opened)
    return page and (False, [item for item in page[1] if item["rule"] in END_RULES])


def state_page(
    step: Callable[..., str],
    judge: Callable[[tuple[bool, str] | None], StatePage | None],
    state: str,
    opened: tuple[bool, str] | None,
    place: tuple[Sequence[Sequence[str]], Held, str],
) -> StatePage | None:
    """One state open after its setup: a reached wait selector that the held page did not show counts as moved past that page; else the held wait, then the not-shown fault or the measure."""
    wait_steps, held, landed = place
    ready = _wait_ready(step, opened, wait_steps)
    if ready is not None and any(
        not target.isdigit() and target not in held.shown for _, target in wait_steps
    ):
        return judge(ready)
    page = past_held(step, ready, held, state == "error")
    return not_shown(step, state, held, page, landed) or judge(page)


def state_pages(
    step: Callable[..., str],
    measure: Callable[[], tuple[list[Finding], bool]],
    url: str,
    places: Mapping[int, tuple[Path, str, object]],
    probe: Callable[[], list[Finding]],
    wait_steps: Sequence[Sequence[str]],
    auth_state: str | None,
) -> dict[int, dict[str, StatePage | None]]:
    """At each width, the ends of the screen range (`END_WIDTHS`), each kept with the nearest captured width under a state named after the end, then the page with every data request failed, then with every list in its JSON data replies emptied; taken after every loaded capture, so a page that signs out or keeps the empty list cannot change them, and the error first, so a kept empty list cannot show in it. A page that goes quiet on the held loading view gets its not-shown fault. A page that lands elsewhere than the loaded page, never reaches its wait step, keeps sending requests on the held page or leaves while it is measured is None."""
    pages: dict[int, dict[str, StatePage | None]] = {width: {} for width in places}
    for width in sorted(END_WIDTHS.keys() & places):
        end, landed = END_WIDTHS[width], places[width][1]
        pages[width][f"{end} px"] = end_page(
            step, measure, url, landed, end, wait_steps, auth_state
        )
    if not wait_steps:
        step(*FAIL_DATA)
    for state, setup in (("error", ()), ("empty", EMPTY_ON)):
        for width, (_, landed, held) in places.items():
            if wait_steps:
                fresh_open(step, width, auth_state, url if setup else None)
                if not setup:
                    step(*FAIL_DATA)
            else:
                step("set", "viewport", str(width), "900")
            opened = state_open(step, url, setup, state if setup else "")
            pages[width][state] = state_page(
                step,
                lambda page, landed=landed: _judge_state(
                    step, measure, landed, probe, page
                ),
                state,
                opened,
                (wait_steps, cast(Held, held), landed),
            )
        if not setup and not wait_steps:
            step("network", "unroute", "**")
    return pages


def state_extra(
    state: str, blank: bool, found: list[Finding], loaded: list[Finding]
) -> list[Finding]:
    """A blank state page, and the state page's findings beyond the loaded page's."""
    marked: list[Finding] = (
        [{"rule": "blank-state", "at": "page", "state": state}] if blank else []
    )
    return marked + state_only(state, found, loaded)


def add_states(
    pages: dict[int, dict[str, StatePage | None]],
    places: Mapping[int, tuple[Path, str, object]],
    reread: tuple[Callable[..., str], str, str | None],
    kept: bool | None,
) -> None:
    """Add each reached state page's findings to the record of its width; name in the record and on the screen each state not reached, such as a sign-in page after a failed session request, so it is neither judged nor passed unseen. A loading state after an earlier reply is named the same way, and so is a session that was in use and was `kept`; a `--state` file that started its browser again is only named on the screen. First, each finding of the page before its code is read again."""
    reread_before_code(
        *reread,
        {width: (place[0], cast(Held, place[2])) for width, place in places.items()},
    )
    if kept:
        print(
            "browser: the session was already open, so the capture kept its cookies, "
            "storage and settings; each record names it",
            file=sys.stderr,
        )
    elif kept is False:
        print(
            "browser: the session was already open, but --state started its browser again, "
            "so the cookies and storage that it held are gone",
            file=sys.stderr,
        )
    for width, (record, _, held) in places.items():
        payload = json.loads(record.read_text())
        loaded = [item for item in payload["findings"] if "state" not in item]
        missed: list[str] = []
        for state, page in pages[width].items():
            if page is None:
                missed.append(state)
            elif state.endswith(" px"):
                payload["findings"] += end_only(state, page[1], loaded)
            else:
                payload["findings"] += state_extra(state, *page, loaded)
        if kept:
            payload["session_in_use"] = True
        if missed:
            payload["states_not_reached"] = missed
            print(
                f"browser: the {' and '.join(missed)} state at width {width} left the page, "
                "never reached its wait step or never moved past the held page, so its "
                "faults were not measured; "
                "its record names it",
                file=sys.stderr,
            )
        if later := cast(Held, held).later:
            payload["later_loading_not_judged"] = later
            print(
                f"browser: at width {width}, {later} data requests started only after an "
                "earlier reply, so the loading state while they wait was not judged; "
                "its record names it",
                file=sys.stderr,
            )
        record.write_text(json.dumps(payload, indent=2) + "\n")


def end_only(state: str, found: list[Finding], loaded: list[Finding]) -> list[Finding]:
    """The findings of an end of the screen range that the captured width does not show at the same place, whatever their sizes."""
    seen = {(item["rule"], item.get("at")) for item in loaded}
    return [
        {**item, "state": state}
        for item in found
        if (item["rule"], item.get("at")) not in seen
    ]


def state_only(
    state: str, found: list[Finding], loaded: list[Finding]
) -> list[Finding]:
    """The state page's position-backed findings and its extra findings beyond the loaded page, marked with the state."""
    seen = Counter(
        json.dumps(item, sort_keys=True)
        for item in loaded
        if not item.get("element_path")
    )
    extra: list[Finding] = []
    for item in found:
        if not item.get("element_path"):
            key = json.dumps(item, sort_keys=True)
            if seen[key]:
                seen[key] -= 1
                continue
        extra.append({**item, "state": state})
    return extra
