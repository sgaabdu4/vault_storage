"""The pages of one `browser capture`: a URL, a states file or a record's replay; the click and wait steps of each page; and one summary line for each page."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import NamedTuple

STEP_VERBS = frozenset({"click", "wait"})
CSS_ESC_BODY = r"[0-9a-fA-F]{1,6}(?:\r\n|[ \t\r\n\f])?|\r\n|[\s\S]"
CSS_ESC = rf"\\(?:{CSS_ESC_BODY})"
ATTR_STEP = re.compile(
    rf"\[\s*((?:{CSS_ESC}|[^\s=~|^$*\]])+)\s*[~|^$*]?=\s*(?:\"((?:{CSS_ESC}|[^\"\\])*)\"|'((?:{CSS_ESC}|[^'\\])*)'|((?:{CSS_ESC}|[^\s\]])+))"
)
QUOTED_TEXT = re.compile(rf'"((?:{CSS_ESC}|[^"\\])*)"|\'((?:{CSS_ESC}|[^\'\\])*)\'')
OPEN_DIALOGS_JS = r"""(() => {
HIDE_JSFN
const reached = (el) => {
  let { top, bottom } = el.getBoundingClientRect(), up = scrollY, end = Math.max(innerHeight, document.documentElement.scrollHeight);
  for (let n = el; n && n !== document.body; n = n.parentElement) {
    const s = getComputedStyle(n);
    if (n !== el && s.overflow !== "visible") {
      const box = n.getBoundingClientRect();
      if (box.width < 1 || box.height < 1) return false;
      if (/auto|scroll/.test(s.overflowY) && n.scrollHeight > n.clientHeight) {
        if (bottom + n.scrollTop <= box.top) return false;
        ({ top, bottom } = box);
      }
    }
    if (s.position === "fixed") { up = 0; end = innerHeight; break; }
  }
  return bottom + up > 0 && top + up < end;
};
const onPage = (el) => {
  const box = el.getBoundingClientRect();
  return box.width > 1 && box.height > 1 && box.right > 0 && box.left < innerWidth
    && el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && reached(el);
};
const lines = (root, skipped) => {
  const found = [];
  let last = null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const el = n.parentElement;
    if (!n.data.trim() || !onPage(el)) continue;
    if (skipped && el.closest(skipped)) { last = null; continue; }
    let block = el;
    while (getComputedStyle(block).display.startsWith("inline")) block = block.parentElement;
    if (block === last) found[found.length - 1] += hide(n.data);
    else found.push(hide(n.data));
    last = block;
  }
  return found.map((line) => line.replace(/\s+/g, "").toLowerCase());
};
const key = Symbol.for("hard-eng-standing");
if (!window[key]) Object.defineProperty(window, key, { value: new WeakSet() });
const boxes = "[role=dialog],[role=alertdialog],dialog[open]";
const outside = lines(document.body, boxes).join("");
const dialogs = [...document.querySelectorAll(boxes)]
  .filter((dialog) => !dialog.closest("[aria-hidden=true],[inert]") && [dialog, ...dialog.querySelectorAll("*")].some(onPage))
  .map((dialog) => {
    const controls = "button,a[href],[role=button],[role=link]";
    const title = (dialog.getAttribute("aria-labelledby") ?? "").split(/\s+/)
      .filter((id) => id && !document.getElementById(id)?.contains(dialog)).map((id) => "#" + CSS.escape(id));
    const titles = ["h1", "h2", "h3", "h4", "h5", "h6", "[role=heading]"], links = "a[href],[role=link]";
    const text = lines(dialog, [controls, ...titles, ...title].join());
    const menu = !text.length && dialog.querySelectorAll(links).length > 1;
    const named = menu ? lines(dialog, ["button,[role=button]", ...titles.map((name) => `${name}:not(:has(${links}))`), ...title].join()) : text;
    const own = named.length && (menu || named.some((line) => !outside.includes(line))) ? named : lines(dialog, controls);
    const stood = window[key].has(dialog);
    if (MARK) window[key].add(dialog);
    return [lines(dialog).join(""), own, stood];
  });
return JSON.stringify({ dialogs, text: lines(document.body).join("") });
})()"""
CSS_ESCAPE = re.compile(rf"\\({CSS_ESC_BODY})")
META_NAME = re.compile(r"[A-Za-z0-9_.:-]+")
BUILD_ID = re.compile(r"[0-9a-f]{7,64}")


class Page(NamedTuple):
    name: str
    url: str
    steps: list[list[str]]


def read_steps(steps: object, where: str) -> list[list[str]]:
    from browser import MAX_NOTED_STEPS

    if not isinstance(steps, list) or len(steps) > MAX_NOTED_STEPS:
        raise ValueError(
            f"{where}: steps must be a list of at most {MAX_NOTED_STEPS} steps"
        )
    read: list[list[str]] = []
    for step in steps:
        match step:
            case ["wait", int(wait)] if not isinstance(wait, bool) and wait >= 0:
                read.append(["wait", str(wait)])
            case [str(verb), str(target)] if verb in STEP_VERBS and target:
                read.append([verb, target])
            case _:
                raise ValueError(
                    f'{where}: a step is click or wait with one selector, such as ["click", "#open"], '
                    f'["wait", "#dialog"] or ["wait", 600], not {json.dumps(step)}'
                )
    return read


def read_json(path: str, kind: str) -> object:
    try:
        return json.loads(Path(path).read_text())
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not a {kind}: {error}") from None


def read_states(path: str) -> list[Page]:
    from browser_notes import SESSION_NAME

    entries = read_json(path, "states file")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{path}: a states file is a list of pages")
    pages: list[Page] = []
    for entry in entries:
        found = entry if isinstance(entry, dict) else {}
        name, url = found.get("name"), found.get("url")
        if not isinstance(name, str) or not SESSION_NAME.fullmatch(name):
            raise ValueError(
                f"{path}: each page needs a name of letters, digits, _ and -, as it names "
                f"the image files, not {json.dumps(name)}"
            )
        if name in {page.name for page in pages}:
            raise ValueError(f"{path}: two pages have the name {name}")
        if not isinstance(url, str) or not url:
            raise ValueError(f"{path}: page {name} needs a url")
        pages.append(
            Page(name, url, read_steps(found.get("steps"), f"{path}: page {name}"))
        )
    return pages


def replay_page(path: str) -> Page:
    record = read_json(path, "capture record")
    found = record if isinstance(record, dict) else {}
    replay, image = found.get("replay"), found.get("image")
    if not isinstance(replay, dict) or not isinstance(url := replay.get("url"), str):
        raise TypeError(
            f"{path} has no replay: only a `browser capture` record keeps one, and not when "
            "its URL or steps held a password, a secret or an email; capture the page again with its "
            "url or a states file"
        )
    name, _, width = Path(str(image)).stem.rpartition("-")
    if not name or not width.isdigit():
        raise ValueError(f"{path} names no <name>-<width>.png image")
    return Page(name, url, read_steps(replay.get("steps"), path))


def pages_of(args: argparse.Namespace) -> list[Page]:
    if (args.states or args.again) and args.name:
        raise ValueError(
            "--name works only with a url: a states file names each page, and a record keeps its name"
        )
    if args.states:
        return read_states(args.states)
    if args.again:
        return [replay_page(args.again)]
    return [Page(args.name or "capture", args.url, [])]


class ScriptRan(ValueError):
    """A script file ran although its requests were blocked, so the page before its code cannot be read."""


class ClickFailed(ValueError):
    def __init__(
        self, step: int, selector: str, done: subprocess.CompletedProcess[str]
    ) -> None:
        super().__init__(f"click step {step + 1} failed on {selector}")
        self.step, self.selector, self.done = step, selector, done


def take_steps(tool: str, folder: Path, session: str, steps: list[list[str]]) -> None:
    from browser import require, run_tool
    from browser_notes import record_action

    for index, step in enumerate(steps):
        record_action(folder, ["--session", session, *step], manual=False)
        done = run_tool(tool, folder, session, *step)
        if done.returncode and step[0] == "click":
            raise ClickFailed(index, step[1], done)
        require(done)


def absent_allowed(url: str, before: tuple[str, bool], after: tuple[str, bool]) -> bool:
    """Whether the page sat on the asked route and was settled both before the steps and after the failed click, so a missing control is not a slow page, a redirect or a sign-in page at another route."""
    from urllib.parse import urlsplit

    from route_privacy import route_location

    asked = route_location(urlsplit(url))
    return all(
        not busy and route_location(urlsplit(landed)) == asked
        for landed, busy in (before, after)
    )


def _control_absent(
    tool: str,
    folder: Path,
    args: argparse.Namespace,
    start: tuple[str, bool],
    selector: str,
) -> bool:
    from browser import run_tool
    from ui_requests import settle_script

    reply = run_tool(
        tool, folder, args.session, "eval", "--stdin", text=settle_script()
    )
    if reply.returncode:
        return False
    _, _, landed, busy = json.loads(json.loads(reply.stdout))
    if not absent_allowed(args.url, start, (str(landed), bool(busy))):
        return False
    # The tool's `get count` answers 0 for a selector it cannot read, so the page counts it.
    count = run_tool(
        tool,
        folder,
        args.session,
        "eval",
        "--stdin",
        text="(() => { try { return document.querySelectorAll("
        f"{json.dumps(selector)}).length }} catch {{ return -1 }} }})()",
    )
    return count.returncode == 0 and count.stdout.strip() == "0"


def refuse_other_build(tool: str, root: Path, session: str) -> None:
    """With `browser.build_meta` set in hard-eng.gates.json, refuse a page whose meta tag of that name does not hold the commit of the checkout, as a server of an older build shows; only a `file:` page, such as an HTML mock, may have no tag."""
    from browser import output_folder, require, run_tool

    path = root / "hard-eng.gates.json"
    settings = json.loads(path.read_text()) if path.is_file() else {}
    section = settings.get("browser") if isinstance(settings, dict) else None
    name = section.get("build_meta") if isinstance(section, dict) else None
    if name is None:
        return
    if not isinstance(name, str) or not META_NAME.fullmatch(name):
        raise TypeError("browser.build_meta must be the name of a meta tag")
    script = (
        "JSON.stringify([location.protocol, "
        f"document.querySelector('meta[name=\"{name}\"]')?.content ?? null])"
    )
    folder = output_folder(root)
    reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
    protocol, shown = json.loads(json.loads(reply))
    if shown is None and protocol == "file:":
        return
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    build = str(shown or "").strip().lower()
    if BUILD_ID.fullmatch(build) and head.startswith(build):
        return
    other = f"names build {build[:12]}" if BUILD_ID.fullmatch(build) else "names none"
    raise ValueError(
        f"the meta tag {name} of the page {other}, but the checkout is at commit {head[:12]}. "
        "No image was kept. Start or build the app again from this commit, then capture again"
    )


def absent_record(root: Path, image: Path, width: int, step: int, opening: str) -> Path:
    """Keep, in place of the image, the record that the click step's control is absent at this commit and width; `keep_replay` adds the steps."""
    from browser import forget
    from capture_inputs import recorded_inputs
    from ui_measure import checkout_state

    forget([image])
    payload: dict[str, object] = {
        "absent": {"step": step},
        "width": width,
        "viewport_height": 900,
        **checkout_state(root),
        **recorded_inputs(root),
    }
    if opening:
        payload["replay"] = {"opening": opening}
    image.with_suffix(".json").write_text(json.dumps(payload, indent=2) + "\n")
    return image


def _unescape_css(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        part = match.group(1)
        if part in ("\r\n", "\n", "\r", "\f"):
            return ""
        if len(part) > 1 or part in "0123456789abcdefABCDEF":
            try:
                code = int(part.strip(), 16)
                return chr(code) if 0 < code <= 0x10FFFF else "\ufffd"
            except ValueError:
                return part
        return part

    return CSS_ESCAPE.sub(replace, text) if "\\" in text else text


def _secret_fragment(text: str) -> bool:
    from route_privacy import _secret_pair, recorded_route
    from secret_text import is_secret_value, parse_url_safe

    text = _unescape_css(text)
    if not text:
        return False
    _, _, _, username, password, _ = parse_url_safe(text)
    if username or password or is_secret_value(text) or recorded_route(text) != text:
        return True
    before, _, _ = text.partition("#")
    if "?" not in before and "=" in before:
        return any(_secret_pair(pair) for pair in before.split("&"))
    return False


def _step_has_secret(target: str) -> bool:
    from route_privacy import recorded_route
    from secret_text import is_secret_key, is_secret_value

    for match in ATTR_STEP.finditer(target):
        attr, q1, q2, bare = match.groups()
        value = q1 or q2 or bare or ""
        if value and (is_secret_key((_unescape_css(attr),)) or _secret_fragment(value)):
            return True
    for match in QUOTED_TEXT.finditer(target):
        if _secret_fragment(match.group(1) or match.group(2) or ""):
            return True
    plain = _unescape_css(target)
    return (
        recorded_route(plain) != plain
        or is_secret_value(plain)
        or any(is_secret_value(word) for word in plain.split())
    )


def keep_replay(images: list[Path], page: Page) -> None:
    from os import environ
    from urllib.parse import urlsplit

    from browser_notes import BROWSER_ARGS, start_script_hashes
    from route_privacy import recorded_route

    parts = urlsplit(page.url)
    hidden_url = bool(
        parts.username or parts.password or recorded_route(page.url) != page.url
    )
    hidden_steps = any(_step_has_secret(step[1]) for step in page.steps)
    if hidden_steps:
        digest = hashlib.sha256(json.dumps(page.steps).encode()).hexdigest()
        replay: dict[str, object] = {"steps_hash": digest}
    else:
        replay = {"steps": page.steps}
        if not hidden_url:
            replay["url"] = page.url
    scripts = start_script_hashes([])
    custom_opening = scripts is None or bool(environ.get(BROWSER_ARGS))
    for image in images:
        record = image.with_suffix(".json")
        payload = json.loads(record.read_text())
        payload["replay"] = {**payload.get("replay", {}), **replay}
        if custom_opening:
            payload["replay"].pop("opening", None)
        if scripts:
            payload["start_scripts"] = scripts
        record.write_text(json.dumps(payload, indent=2) + "\n")


def printed_path(image: Path) -> Path:
    record = image.with_suffix(".json")
    return record if "absent" in json.loads(record.read_text()) else image


def page_line(name: str, images: list[Path]) -> tuple[str, bool]:
    records = [json.loads(image.with_suffix(".json").read_text()) for image in images]
    taken = [record for record in records if "absent" not in record]
    parts = []
    if missing := [record for record in records if "absent" in record]:
        widths = ", ".join(f"{record['width']} px" for record in missing)
        step = int(missing[0]["absent"]["step"]) + 1
        parts.append(
            f"click step {step} finds no element at {widths}, so no image was kept there; "
            "at a base, the absent record lets the push check pass a state that the base cannot reach"
        )
    found = [
        f"{record['width']} px "
        + ", ".join(
            f"{rule} x{count}"
            for rule, count in Counter(
                item["rule"] for item in record["findings"]
            ).items()
        )
        for record in taken
        if record["findings"]
    ]
    first = (taken or records)[0]
    commit = str(first.get("commit") or "no commit")[:12]
    dirty = ", uncommitted screen changes" if first.get("dirty") else ""
    where = f" at {first['route']}" if taken else ""
    shown = ["; ".join(found) or "clean"] if taken else []
    line = f"browser: {name}{where}: {'; '.join([*shown, *parts])} (commit {commit}{dirty})"
    return line, bool(found or missing)


def refuse_route_scripts(folder: Path, session: str, between: bool) -> None:
    from browser import INIT_SCRIPTS
    from browser_notes import ROUTE_FLAG, route_scripts

    if scripts := route_scripts(folder, session):
        from shlex import quote

        own = os.environ.get(INIT_SCRIPTS, "").split(",")
        ready = ",".join(dict.fromkeys(name for name in (*own, *scripts) if name))
        closes = (
            "between pages or widths, and the first close ends them"
            if between
            else "to restore the IndexedDB of the saved state, and that close ends them"
        )
        raise ValueError(
            f"session {session} holds start scripts from {ROUTE_FLAG}. This capture closes "
            f"the session {closes}, so nothing "
            f"was captured. Set {INIT_SCRIPTS}={quote(ready)} and capture with "
            "another session name; then they run at every width and page."
        )


def run_capture(root: Path, argv: list[str]) -> int:
    from browser import (
        capture_widths,
        ensure_tool,
        limit_sessions,
        output_folder,
        refuse_dead_local_server,
        run_tool,
    )
    from process_group import exit_when_stopped

    exit_when_stopped()
    parser = argparse.ArgumentParser(prog="hard-eng.py browser capture")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("url", nargs="?")
    source.add_argument("--states")
    source.add_argument("--again")
    parser.add_argument("--session", required=True)
    parser.add_argument("--state")
    parser.add_argument("--ring", action="append", default=[])
    parser.add_argument("--name")
    args = parser.parse_args(argv)
    pages = pages_of(args)
    if args.state:
        from browser_indexed_db import CaptureState

        args.state = CaptureState(str(Path(args.state).resolve()))
    tool, folder = ensure_tool(), output_folder(root)
    args.reused = limit_sessions(tool, folder, args.session)
    between = len(pages) > 1 or bool(pages[0].steps)
    if between or (args.state and args.state.copy):
        refuse_route_scripts(folder, args.session, between)
    was_open, keep = args.reused, False
    found = False
    try:
        for index, page in enumerate(pages):
            args.name, args.url, args.steps = page
            args.dialogs, args.standing = list[list[str]](), list[str]()
            if index:
                args.reused = (
                    run_tool(tool, folder, args.session, "close").returncode != 0
                )
            try:
                images = capture_widths(tool, root, folder, args)
            except ScriptRan:
                keep = was_open and not index
                if keep:
                    print(
                        f"browser: {args.session} was already open, so it is left open",
                        file=sys.stderr,
                    )
                raise
            except ValueError:
                refuse_dead_local_server(args.url)
                raise
            keep_replay(images, page)
            print("\n".join(str(printed_path(i)) for i in images), flush=True)
            line, page_found = page_line(page.name, images)
            print(line, file=sys.stderr, flush=True)
            found = found or page_found
    finally:
        if not keep:
            run_tool(tool, folder, args.session, "close")
    return 1 if found else 0


def _absent_or_error(
    tool: str,
    root: Path,
    args: argparse.Namespace,
    width: int,
    start: tuple[str, bool],
    failed: ClickFailed,
) -> Path:
    from browser import output_folder, require

    folder = output_folder(root)
    if not _control_absent(tool, folder, args, start, failed.selector):
        require(failed.done)
        raise failed
    refuse_other_build(tool, root, args.session)
    image = folder / f"{args.name}-{width}.png"
    return absent_record(root, image, width, failed.step, "fresh")


def note_settle_limit(width: int) -> None:
    print(
        f"browser: the page was still busy when the settle limit ended at width {width}; "
        "its record marks it",
        file=sys.stderr,
    )


def lost_dialog(kept: list[list[str]], shown: list[list[str]], text: str) -> bool:
    """Whether fewer dialogs are open than at the first width and one of those has a line that the page does not show, or has no line; a title counts only when the page shows each other line outside the dialogs too, and in a dialog with two or more links and no text the links count in place of the title."""
    return len(shown) < len(kept) and any(
        not lines or any(line not in text for line in lines) for lines in kept
    )


def read_dialogs(
    tool: str, folder: Path, session: str, mark: bool = False
) -> tuple[list[tuple[str, list[str], bool]], str]:
    """The whole text and the lines of each open dialog and whether an earlier read marked that element, and the text that the page shows; emails and phones are hidden as in the picture."""
    from browser import HIDE_JS, require, run_tool

    script = OPEN_DIALOGS_JS.replace("HIDE_JSFN", HIDE_JS)
    script = script.replace("MARK", json.dumps(mark))
    reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
    page = json.loads(json.loads(reply))
    return [(whole, lines, stood) for whole, lines, stood in page["dialogs"]], str(
        page["text"]
    )


def opened(
    dialogs: list[tuple[str, list[str], bool]], standing: list[str]
) -> list[list[str]]:
    """The lines of each dialog less those that stood open before the steps: the same element, or the same whole text on a page that a step loaded or drew again."""
    rest = list(standing)
    for whole, _, stood in dialogs:
        if stood and whole in rest:
            rest.remove(whole)
    return [
        lines
        for whole, lines, stood in dialogs
        if not stood and (whole not in rest or rest.remove(whole))
    ]


def note_standing(
    tool: str, folder: Path, args: argparse.Namespace, width: int
) -> None:
    """Mark each dialog that stands open before the steps and keep its text, at each width that is checked."""
    from browser import WIDTHS

    if width == WIDTHS[0] or args.dialogs:
        dialogs, _ = read_dialogs(tool, folder, args.session, mark=True)
        args.standing = [whole for whole, _, _ in dialogs]


def refuse_lost_dialog(
    tool: str, folder: Path, args: argparse.Namespace, width: int
) -> None:
    """Keep the text lines of each dialog that the steps opened at the first width, and refuse a later width that lost one."""
    from browser import WIDTHS, forget

    first = width == WIDTHS[0]
    if not first and not args.dialogs:
        return
    dialogs, text = read_dialogs(tool, folder, args.session)
    shown = opened(dialogs, args.standing)
    if first:
        args.dialogs = shown
    elif lost_dialog(args.dialogs, shown, text):
        forget([folder / f"{args.name}-{each}.png" for each in WIDTHS])
        raise ValueError(
            f"a dialog that was open at width {WIDTHS[0]} is not open at width {width} after "
            "the same steps, so no image of this page was kept"
        )


def capture_stepped_page(
    tool: str, root: Path, args: argparse.Namespace, width: int
) -> Path:
    """Open a stepped page in a new session at each width, run its steps, and shoot it."""
    from browser import (
        output_folder,
        refuse_sign_in_page,
        require,
        run_tool,
        shoot_page,
    )
    from browser_notes import pointer_file
    from ui_requests import settle_script

    folder = output_folder(root)
    if args.state:
        from ui_load_frames import set_viewport, tool_steps

        step_tool, _, _ = tool_steps(tool, root, args.session)
        set_viewport(step_tool, width, args.state, close=True)
    else:
        run_tool(tool, folder, args.session, "close")
        require(
            run_tool(tool, folder, args.session, "set", "viewport", str(width), "900")
        )
    require(run_tool(tool, folder, args.session, "open", args.url))
    require(run_tool(tool, folder, args.session, "wait", "--load", "load"))
    limited = False
    start = ("", True)
    rounds: list[list[list[str]]] = [[], args.steps]
    for taken in rounds:
        try:
            take_steps(tool, folder, args.session, taken)
        except ClickFailed as failed:
            return _absent_or_error(tool, root, args, width, start, failed)
        reply = require(
            run_tool(
                tool, folder, args.session, "eval", "--stdin", text=settle_script()
            )
        )
        status, blank, landed, busy = json.loads(json.loads(reply))
        limited = limited or busy
        if status >= 400:
            raise ValueError(
                f"the page answered HTTP {status} at width {width}, so no image was kept"
            )
        if blank:
            raise ValueError(
                f"the page is blank at width {width}: it shows no text and draws nothing, "
                "so no image was kept"
            )
        if args.state:
            from browser_indexed_db import check_restored

            refuse_sign_in_page(root, args, str(landed), width)
            check_restored(args.state, str(landed))
        if busy:
            from ui_shell import wait_for_app

            wait_for_app(tool, folder, args.session, width, wait=False)
        if not taken:
            start = (str(landed), bool(busy))
            note_standing(tool, folder, args, width)
    if limited:
        note_settle_limit(width)
    pointer_file(folder, args.session).unlink(missing_ok=True)
    return shoot_page(
        tool,
        root,
        args.session,
        args.ring,
        args.name,
        width,
        settle_limit=limited,
        after_shot=lambda: refuse_lost_dialog(tool, folder, args, width),
        opening="fresh",
    )
