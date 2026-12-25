"""One browser command for agents: plain steps, sign-in per role and full-page captures."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from gate_config import GateConfig, parse_config

TOOL = "agent-browser"
INIT_SCRIPTS = "AGENT_BROWSER_INIT_SCRIPTS"
RELAUNCH = re.compile(r"init-scripts: (?!default )\S.*relaunched browser")
IDLE_LIMIT = "AGENT_BROWSER_IDLE_TIMEOUT_MS"
EXECUTABLE = "AGENT_BROWSER_EXECUTABLE_PATH"
ABORTED = ". The headless shell opens no PDF or other download, so that page has nothing to show; no image was kept."
IDLE_MS = "300000"
MAX_SESSIONS = 4
ROLE_NAME = re.compile(r"[A-Za-z0-9_-]+")
USAGE = (
    "browser --session S <agent-browser step>: run one step from .hard-eng/browser. "
    "browser capture <url> --session S [--state FILE] [--ring SELECTOR] [--name NAME]: "
    "whole-page images at the standard widths with red boxes and hidden emails and phones, "
    "and a measured record for each image; one line for each page, and exit 1 when a page has findings. "
    "browser capture --states FILE|--again RECORD --session S [--state FILE] [--ring SELECTOR]: each page of a JSON "
    'states file ([{name, url, steps}], steps only ["click", SELECTOR] or ["wait", SELECTOR or ms]), '
    "or the page that a capture record's replay names. "
    "browser measure --session S --name NAME [--ring SELECTOR]: the same for the open "
    "session's page at its current width. "
    "browser drag --session S --name NAME --item SELECTOR --to SELECTOR [--handle SELECTOR]: "
    "drag the item, by its handle when given, to the on-screen target with real mouse steps "
    "and judge every frame against the Drag row of ux.md. "
    "browser signin <role> --session S: save a session file for a role of hard-eng.gates.json. "
    "Every step needs its own --session; close --all is refused."
)
TIMEOUT = 600
STEP_TIMEOUT = 300
REFRESH_SECONDS = 24 * 60 * 60
WIDTHS = (390, 768, 1280)
PORTS = {"http": 80, "https": 443}
NO_REPLY = "the command reached the daemon but no response came back"
READABLE_KINDS = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
SHARED = (
    "Each agent keeps its own browser session: pass --session NAME, and never "
    "`close --all`, because parallel agents share the tool."
)
USERNS_LIMIT = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
NO_SANDBOX = re.compile(r"(?:^|[\s,])--no-sandbox(?=$|[\s,=])")
MAX_NOTED_STEPS = 8

EMAIL = r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
HIDE_JS = r"""const phone = /(?<!\d)(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,5}\)|\d{2,5})[\s.-]?\d{3,5}(?:[\s.-]?\d{3,5})?(?!\d)/g;
const hide = (text) => text
  .replace(/EMAIL/g, "[hidden]")
  .replace(phone, (found) => (found.replace(/\D/g, "").length >= 9 ? "[hidden]" : found));
""".replace("EMAIL", EMAIL)
CANDIDATES_JS = r"""const CONTROLS = "a[href],button,input,select,textarea,summary,label,[role=button],[role=link],[role=tab],[tabindex]:not([tabindex='-1'])";
const foldCandidates = () => {
const shown = (e) => e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) && e.getBoundingClientRect().width > 0;
const ownText = (e) => [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
const out = [];
for (const toggle of document.querySelectorAll("[aria-expanded]")) {
  if (out.length >= 12) break;
  if (!shown(toggle) || toggle.matches("[aria-haspopup]:not([aria-haspopup=false]),[role=combobox]") || toggle.closest("tr,[role=row],[role=treeitem],[role=gridcell],[role=option]")) continue;
  const box = toggle.getBoundingClientRect();
  const beside = (t) => { const r = t.getBoundingClientRect(); return r.top < box.bottom && r.bottom > box.top; };
  let title = null, row = toggle.parentElement;
  for (let n = 0; row && row !== document.body && n < 3; row = row.parentElement, n++) {
    if (row.getBoundingClientRect().height > 120) break;
    title = [...row.querySelectorAll("*")].find((t) => !toggle.contains(t) && !t.closest(CONTROLS) && shown(t) && ownText(t) && beside(t)) || null;
    if (title) break;
  }
  if (!title) continue;
  const named = (toggle.getAttribute("aria-controls") || "").split(/\s+/).filter(Boolean)[0];
  const region = named ? document.getElementById(named) : row.nextElementSibling;
  if (region && !region.contains(row) && !region.matches("nav,[role=navigation],dialog,[role=dialog],[role=menu],[role=listbox],[popover]") && !/^(absolute|fixed)$/.test(getComputedStyle(region).position)) out.push({ toggle, title, region });
}
return out;
};
"""
FOLD_CHECK_JS = f"(() => {{\n{CANDIDATES_JS}return foldCandidates().length > 0;\n}})()"
PAGE_SCRIPT = (
    "(async () => {\n"
    + HIDE_JS
    + CANDIDATES_JS
    + """const hideText = (node) => {
  if (node.parentElement?.closest("script,style,noscript")) return;
  const text = hide(node.nodeValue);
  if (text !== node.nodeValue) node.nodeValue = text;
};
const away = (frame) => { if (frame.matches("[sandbox]:not([sandbox~=allow-same-origin])")) return true; const src = frame.getAttribute("src");
  try { const url = new URL(src, frame.baseURI); return !!src && !frame.hasAttribute("srcdoc") && !/^(about|javascript):$/.test(url.protocol) && url.origin !== frame.ownerDocument.defaultView.location.origin; } catch (error) { return false; } };
const replaceFrame = (frame, opaque = false) => {
  if (!frame.isConnected) return;
  const box = frame.getBoundingClientRect(), style = getComputedStyle(frame);
  const holder = frame.ownerDocument.createElement("div");
  for (const name of ["id", "class", "style", "hidden"]) {
    const value = frame.getAttribute(name);
    if (value !== null) holder.setAttribute(name, value);
  }
  holder.setAttribute("data-hard-eng-frame", opaque || (frame.matches("iframe,frame") && away(frame)) ? "opaque" : "");
  holder.append(Object.assign(frame.ownerDocument.createElement("span"), { textContent: "[frame hidden]" }));
  Object.assign(holder.style, {
    boxSizing: "border-box", overflow: "hidden", background: "#888", color: "#fff", font: "12px sans-serif",
  });
  Object.assign(holder.style, frame.getClientRects().length ? { width: box.width + "px", height: box.height + "px" } : { width: style.width, height: style.height });
  if (style.display === "inline") holder.style.display = "inline-block";
  frame.replaceWith(holder);
};
const observer = new MutationObserver((changes) => {
  for (const change of changes) {
    if (change.type === "characterData") hideText(change.target);
    else if (change.type === "attributes" && change.target.matches("iframe,frame")) replaceFrame(change.target);
    else change.addedNodes.forEach(hideAll);
  }
});
const watch = (root) => {
  hideAll(root);
  observer.observe(root, {
    subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["src", "srcdoc"],
  });
};
const wrap = (view) => {
  const attach = view.Element.prototype.attachShadow;
  if (attach.hardEngWrapped) return;
  const wrapped = function (init) {
    const root = attach.call(this, init);
    watch(root);
    return root;
  };
  wrapped.hardEngWrapped = true;
  view.Element.prototype.attachShadow = wrapped;
};
wrap(window);
const watchFrame = (frame) => {
  let inner = null;
  try { inner = frame.contentDocument; } catch (error) { inner = null; }
  if (!inner?.body || !READABLE.includes(inner.contentType) || (inner.URL === "about:blank" && frame.getAttribute("src"))) return replaceFrame(frame, !inner);
  frame.dataset.hardEngRead = "";
  wrap(inner.defaultView);
  if (!frame.hardEngWatched) {
    frame.hardEngWatched = true;
    frame.addEventListener("load", () => watchFrame(frame));
  }
  watch(inner.body);
};
const hideAll = (root) => {
  if (root.nodeType === Node.TEXT_NODE) return hideText(root);
  if (root.nodeType !== Node.ELEMENT_NODE && root.nodeType !== Node.DOCUMENT_FRAGMENT_NODE) return;
  const walker = (root.ownerDocument || document).createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) hideText(node);
  for (const element of [root, ...root.querySelectorAll("*")]) {
    if (element.matches?.("input,textarea") && element.type !== "password") element.value = hide(element.value);
    if (element.shadowRoot) watch(element.shadowRoot);
    if (element.matches?.("iframe,frame")) watchFrame(element);
    else if (element.matches?.("object,embed")) replaceFrame(element);
  }
};
const placed = () => String([...document.querySelectorAll("body *")].map((element) => { const box = element.getBoundingClientRect(); return [box.left, box.top, box.width, box.height].map(Math.round); })), before = placed(); watch(document.body); window.hardEngMasked = true;
const unmoved = !scrollX && !scrollY && placed() === before, pageHeight = document.documentElement.scrollHeight;
const fixed = [...document.body.querySelectorAll("*")].flatMap((element) => {
  const style = getComputedStyle(element);
  const box = element.getBoundingClientRect();
  const inside = box.left >= -1 && box.top >= -1 && box.right <= innerWidth + 1 && box.bottom <= innerHeight + 1;
  return style.position === "fixed" && box.width && box.height && inside ? [{ element, style, box }] : [];
});
window.hardEngMoved = fixed.map(({ element }) => [element, element.hasAttribute("style") ? element.style.cssText : null]);
for (const { element, style, box } of fixed) {
  const atBottom = style.top === "auto" || box.top + box.height / 2 > innerHeight / 2;
  Object.assign(element.style, {
    top: "0px", left: "0px", bottom: "auto", right: "auto",
    width: box.width + "px", height: box.height + "px", boxSizing: "border-box",
  });
  const now = element.getBoundingClientRect();
  element.style.top = (atBottom ? pageHeight - innerHeight : 0) + box.top - now.top - scrollY + "px";
  element.style.left = box.left - now.left + "px";
}
document.querySelectorAll("[data-he-ring]").forEach((ring) => ring.remove());
const missing = [];
const boxes = [];
for (const selector of RINGS) {
  let found = [];
  try { found = [...document.querySelectorAll(selector)]; } catch (error) { found = []; }
  const shown = found.filter((element) => {
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0;
  });
  if (!shown.length) missing.push(selector);
  for (const element of shown) {
    const box = element.getBoundingClientRect();
    boxes.push({
      x: Math.round(box.left + scrollX),
      y: Math.round(box.top + scrollY),
      w: Math.round(box.width),
      h: Math.round(box.height),
    });
    const ring = document.createElement("div");
    ring.dataset.heRing = "";
    Object.assign(ring.style, {
      position: "absolute", left: box.left + scrollX + "px", top: box.top + scrollY + "px",
      width: box.width + "px", height: box.height + "px", boxSizing: "border-box",
      border: "3px solid red", pointerEvents: "none", zIndex: "2147483647",
    });
    document.documentElement.appendChild(ring);
  }
}
return JSON.stringify({ missing, boxes, folds: foldCandidates().length > 0, unmoved });
})()""".replace("READABLE", json.dumps(sorted(READABLE_KINDS)))
)


FRAME_CHECK = """(() => {
const unread = (root) => [...root.querySelectorAll("*")].reduce((count, element) => {
  if (element.matches("object,embed")) return count + 1;
  if (element.shadowRoot) count += unread(element.shadowRoot);
  if (!element.matches("iframe,frame")) return count;
  if (!("hardEngRead" in element.dataset)) return count + 1;
  try {
    const inner = element.contentDocument;
    return READABLE.includes(inner.contentType) ? count + unread(inner) : count + 1;
  } catch (error) { return count + 1; }
}, 0);
return unread(document);
})()""".replace("READABLE", json.dumps(sorted(READABLE_KINDS)))
DOCUMENT_STATE = "[document.contentType, window.hardEngMasked === true]"
RESTORE_MOVED = "window.hardEngMoved.splice(0).forEach(([element, style]) => style === null ? element.removeAttribute('style') : (element.style.cssText = style));"
AFTER_CAPTURE = (
    RESTORE_MOVED
    + "JSON.stringify([location.href, innerHeight, performance.timeOrigin, performance.getEntriesByType('navigation')[0]?.name])"
)


def browser_roles(config: GateConfig) -> dict[str, dict[str, str]]:
    """Each `browser.roles` entry: a login page and the names of the variables that hold its sign-in."""
    section = config.get("browser", {})
    roles = section.get("roles", {}) if isinstance(section, dict) else None
    if not isinstance(roles, dict):
        raise TypeError("browser must be an object whose roles is an object")
    required = {"url", "username_env", "password_env"}
    for name, role in roles.items():
        if (
            not ROLE_NAME.fullmatch(name)
            or not isinstance(role, dict)
            or not required <= role.keys() <= required | {"env_file"}
            or not all(isinstance(value, str) and value for value in role.values())
        ):
            raise TypeError(
                f"browser.roles.{name} needs url, username_env and password_env as text, "
                "and may have env_file; the role name uses letters, digits, - and _"
            )
    return cast(dict[str, dict[str, str]], roles)


def output_folder(root: Path) -> Path:
    folder = root / ".hard-eng/browser"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def ensure_tool() -> str:
    """Install agent-browser and the pinned headless shell when missing, else reuse them offline; look for a newer agent-browser once a day, and remove old browser copies after an install."""
    import fcntl
    from contextlib import redirect_stdout

    from browser_engine import agent_browser, install_shell, remove_old_browsers
    from tool_setup import package_spec, provision_batch, shared_tool_folder

    stamp = shared_tool_folder() / "browser-refreshed"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    lock = (stamp.parent / "browser-install.lock").open("a")
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with redirect_stdout(sys.stderr):
            due = (
                not stamp.exists()
                or time.time() - stamp.stat().st_mtime > REFRESH_SECONDS
            )
            batch = [package_spec(TOOL)]
            try:
                provision_batch(batch, TIMEOUT, offline=not due)
            except (subprocess.SubprocessError, OSError, ValueError):
                if not due:
                    raise
                provision_batch(batch, TIMEOUT, offline=True)
                due = False
            tool = agent_browser()
            if tool is None:
                raise ValueError(f"{TOOL} is not on PATH after its install")
            if install_shell(TIMEOUT) or due:
                remove_old_browsers(tool, stamp.parent)
            if due:
                stamp.touch()
    return tool


def sandbox_refusal(steps: list[str]) -> str | None:
    if any(
        NO_SANDBOX.search(text)
        for text in [*steps, os.environ.get("AGENT_BROWSER_ARGS", "")]
    ):
        return (
            "browser: --no-sandbox is refused, because it lets a page reach this "
            "machine and the signed-in session files."
        )
    if USERNS_LIMIT.is_file() and USERNS_LIMIT.read_text().strip() == "1":
        from browser_engine import profile_current, root_step

        if not profile_current():
            return (
                "browser: this Linux limits user namespaces through AppArmor, so Chrome "
                "cannot start its sandbox. Never pass --no-sandbox. Ask the user to run "
                f"once, as root:\n{root_step()}"
            )
    return None


def refusal(steps: list[str]) -> str | None:
    if not any(step == "--session" or step.startswith("--session=") for step in steps):
        return "browser: pass --session NAME. " + SHARED
    if "close" in steps and "--all" in steps:
        return "browser: `close --all` would end other agents' browsers. " + SHARED
    return None


def hold_script_file() -> str | None:
    """The file of the script that makes every request of a page wait the same time; it sits in the shared tool folder, named by its text, so no checkout changes."""
    from tool_setup import shared_tool_folder
    from ui_requests import hold_script

    text = hold_script()
    path = (
        shared_tool_folder()
        / f"request-hold-{hashlib.sha256(text.encode()).hexdigest()[:12]}.js"
    )
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        partial.write_text(text)
        partial.replace(path)
    return str(path)


def checkout_space(folder: Path, session: str = "") -> dict[str, str]:
    """Sessions live in the home folder; a namespace per checkout keeps worktrees apart, an idle session shuts itself down after a fixed time, every session runs the pinned headless shell with WebMCP off so no tool text joins the eval output, and each page starts with the same request delay, beside the init scripts that the user's environment and the session's route name."""
    from browser_engine import shell_path
    from browser_notes import route_scripts

    digest = hashlib.sha256(str(folder.resolve()).encode()).hexdigest()[:10]
    env = {
        **os.environ,
        "AGENT_BROWSER_NAMESPACE": "he-" + digest,
        IDLE_LIMIT: IDLE_MS,
        EXECUTABLE: str(shell_path()),
        "AGENT_BROWSER_NO_WEBMCP": "1",
    }
    scripts = [
        env.get(INIT_SCRIPTS),
        *route_scripts(folder, session),
        hold_script_file(),
    ]
    env[INIT_SCRIPTS] = ",".join(dict.fromkeys(script for script in scripts if script))
    return env


def step_session(steps: list[str]) -> str:
    for index, step in enumerate(steps):
        if step == "--session":
            return steps[index + 1] if index + 1 < len(steps) else ""
        if step.startswith("--session="):
            return step.removeprefix("--session=")
    return ""


def limit_sessions(tool: str, folder: Path, session: str) -> bool:
    """Enforce the checkout's browser limit and report whether the named session could hold prior state."""
    from browser_notes import SESSION_NAME, forget_session
    from process_group import run_in_group

    done = run_in_group(
        [tool, "session", "list", "--json"],
        cwd=folder,
        env=checkout_space(folder, session),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        errors="replace",
        timeout=STEP_TIMEOUT,
    )
    try:
        payload = json.loads(done.stdout)
        open_names = [
            str(name) for name in (payload.get("data") or payload)["sessions"]
        ]
    except (ValueError, KeyError, TypeError, AttributeError):
        return True
    if session not in open_names and SESSION_NAME.fullmatch(session):
        forget_session(folder, session)
    if session in open_names or len(open_names) < MAX_SESSIONS:
        return session in open_names
    closers = "; ".join(
        f"python3 .hooks/hard-eng.py browser --session {name} close"
        for name in open_names
    )
    raise ValueError(
        f"this checkout holds {len(open_names)} open browser sessions ({', '.join(open_names)}), "
        f"the most it may hold, and {session} is a new one. Close one first: {closers}"
    )


def run_tool(
    tool: str, folder: Path, session: str, *arguments: str, text: str | None = None
) -> subprocess.CompletedProcess[str]:
    from process_group import run_in_group

    space = checkout_space(folder, session)
    done = run_in_group(
        [tool, "--session", session, *arguments],
        cwd=folder,
        env=space,
        input=text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        errors="replace",
        timeout=STEP_TIMEOUT,
    )
    if arguments[:1] == ("close",):
        closed(tool, folder, session, space)
    return done


def closed(tool: str, folder: Path, session: str, space: dict[str, str]) -> None:
    """A session that the tool no longer lists leaves no init scripts and no pointer note; the checkout's last one leaves no namespace folder."""
    from browser_engine import drop_namespace
    from browser_notes import SESSION_NAME, forget_session

    still_open = drop_namespace(tool, folder, space)
    known = still_open is not None and session not in still_open
    if known and SESSION_NAME.fullmatch(session):
        forget_session(folder, session)


def require(result: subprocess.CompletedProcess[str], secret: str = "") -> str:
    if result.returncode:
        message = (result.stderr or result.stdout).strip()
        download = ABORTED if "net::ERR_ABORTED" in message else ""
        raise ValueError(
            f"{TOOL} failed: {message.replace(secret, '***') if secret else message}{download}"
        )
    if RELAUNCH.search(result.stderr):
        raise ValueError(
            f"{TOOL} started the page again because the init scripts of this step differ from the steps before it, "
            "so the page state is gone and no image was kept. Close the session and open the page again "
            f"with `browser --session NAME open --init-script <file> <url>`: {result.stderr.strip()}"
        )
    return result.stdout


def unread_frames(tool: str, folder: Path, session: str, width: int) -> None:
    if json.loads(require(run_tool(tool, folder, session, "eval", FRAME_CHECK))):
        raise ValueError(
            f"a frame or embed that the capture could not read was on the page at width {width}, "
            "so it could show personal data; no image was kept"
        )


def require_readable_document(
    tool: str, folder: Path, session: str, masked: bool = False
) -> None:
    """Refuse a document that the page script cannot read and mask; the browser reports its kind. With `masked`, also refuse a document that is not the one the page script hid personal data in."""
    kind, hidden = json.loads(
        require(run_tool(tool, folder, session, "eval", DOCUMENT_STATE))
    )
    if kind not in READABLE_KINDS:
        raise ValueError(
            f"the document is {kind}, which capture cannot read to hide emails and phones, "
            "so no image was kept"
        )
    if masked and not hidden:
        raise ValueError(
            "the page changed to another document after its emails and phones were hidden, "
            "so no image was kept"
        )


def eval_flags(tool: str, folder: Path, session: str, script: str) -> list[bool]:
    """The list of true and false values that a script run in the open page returns."""
    reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
    return cast(list[bool], json.loads(json.loads(reply)))


def axe_on_screen(tool: str, folder: Path, session: str) -> list[dict[str, object]]:
    """The axe violations on elements the page shows: none inside a frame the page cannot read, none behind a modal and no contrast finding on decoration."""
    from ui_axe import AXE_TAGS, axe_findings
    from ui_measure import behind_script, decoration_script, readable_frames_script

    audit = require(
        run_tool(tool, folder, session, "a11y", "--tags", AXE_TAGS, "--json")
    )
    axe = axe_findings(audit)
    if framed := [item for item in axe if "frames" in item]:
        paths = [cast(list[str], item["frames"]) for item in framed]
        readable = eval_flags(tool, folder, session, readable_frames_script(paths))
        opaque = [item for item, flag in zip(framed, readable, strict=True) if not flag]
        axe = [
            {key: value for key, value in item.items() if key != "frames"}
            for item in axe
            if not any(item is gone for gone in opaque)
        ]
    if axe:
        gone = eval_flags(
            tool, folder, session, behind_script([str(item["at"]) for item in axe])
        )
        axe = [item for item, flag in zip(axe, gone, strict=True) if not flag]
    contrast = [item for item in axe if item["rule"] == "contrast"]
    if contrast:
        flags = eval_flags(
            tool,
            folder,
            session,
            decoration_script([str(item["at"]) for item in contrast]),
        )
        skipped = [item for item, flag in zip(contrast, flags, strict=True) if flag]
        axe = [item for item in axe if not any(item is gone for gone in skipped)]
    return axe


def measure_page(
    tool: str,
    folder: Path,
    session: str,
    scale: dict[str, list[float]],
    check_folds: bool = False,
) -> tuple[list[dict[str, object]], dict[str, object], bool]:
    """The faults and the measured values of the page as it is now: the page script and axe, before anything draws on it."""
    from browser_notes import session_actions
    from ui_measure import measure_script, measured_findings, same_element_script
    from ui_motion import reduced_findings

    script = measure_script(session_actions(folder, session), scale, check_folds)
    script = f"window.__heDesign = {json.dumps(scale)};\n{script}"
    reply = require(run_tool(tool, folder, session, "eval", "--stdin", text=script))
    page = json.loads(json.loads(reply))
    measured = cast(dict[str, object], page["measured"])
    if page.get("missing"):
        raise ValueError(
            "the open page has no fixed request delay, because its session was opened outside this command; "
            f"close session {session} and open the page again with `browser --session {session} open <url>`"
        )
    axe = axe_on_screen(tool, folder, session)
    own = [item for item in page["found"] if item["rule"] == "contrast"]
    axe_contrast = [str(item["at"]) for item in axe if item["rule"] == "contrast"]
    if own and axe_contrast:
        same = eval_flags(
            tool,
            folder,
            session,
            same_element_script(axe_contrast, [str(item["path"]) for item in own]),
        )
        own = [item for item, flag in zip(own, same, strict=True) if not flag]
    others = measured_findings(page["found"], page.get("route", ""))
    own_clean = [
        {key: value for key, value in item.items() if key != "path"} for item in own
    ]
    others += reduced_findings(tool, folder, session, page.get("reduced"))
    return [*others, *axe, *own_clean], measured, bool(page.get("folds"))


def check_session_image(tool: str, root: Path, session: str) -> None:
    from browser_notes import PLACEHOLDER, restore_marker

    folder = output_folder(root)
    if restore_marker(folder, session).is_file():
        landed = require(run_tool(tool, folder, session, "get", "url"))
        if urlsplit(landed.strip()).path.startswith(PLACEHOLDER):
            raise ValueError(
                "The session is on the restore page. Please open the real page first."
            )


def shoot_page(
    tool: str,
    root: Path,
    session: str,
    rings: list[str],
    name: str,
    width: int,
    settle_limit: bool = False,
    after_shot: Callable[[], None] | None = None,
    loading: tuple[bool, list[dict[str, object]]] | None = None,
    frames: list[dict[str, object]] | None = None,
    manual: bool = False,
    opening: str = "",
) -> Path:
    """Measure the open page, hide personal data, draw rings and keep an image with its record; a capture adds the held page's blank flag and own findings, and the frame findings. `after_shot` reads the page as the picture shows it, before the fold probe taps it, and an error there keeps no image."""
    from browser_notes import measure_start, noted_steps, pointer_held, session_actions
    from browser_states import refuse_other_build
    from ui_measure import write_record

    folder = output_folder(root)
    check_session_image(tool, root, session)
    require_readable_document(tool, folder, session)
    refuse_other_build(tool, root, session)
    held_pointer = pointer_held(folder, session)
    if not held_pointer:
        require(run_tool(tool, folder, session, "mouse", "move", "-1", "-1"))
    from ui_one_state import mark_changed, take
    from ui_scale import design_scale

    image = folder / f"{name}-{width}.png"
    try:
        findings, measured, page_result, after = take(
            tool, folder, session, rings, image, width, design_scale(root)
        )
        ring_boxes = cast(list[dict[str, int]], page_result["boxes"])
        route, viewport_height, loaded_at, loaded = after
        if after_shot is not None:
            after_shot()
        if not manual and page_result.get("folds"):
            from ui_fold import fold_findings

            findings += fold_findings(tool, folder, session)
        if loading is not None:
            from ui_late import late_findings
            from ui_load_frames import state_extra

            findings += state_extra("loading", *loading, findings)
            findings += late_findings(tool, folder, session)
        findings += frames or []
        actions = session_actions(folder, session)
        start, opened_at, context, scripts, loaded = measure_start(
            folder, session, loaded_at, manual, loaded
        )
        before = [verb for stamp, verb in actions if opened_at <= stamp <= loaded_at]
        record = write_record(
            root,
            image,
            width,
            findings,
            route,
            ring_boxes=ring_boxes,
            measured=measured,
            image_height=int.from_bytes(image.read_bytes()[20:24], "big"),
            viewport_height=viewport_height,
            **noted_steps(folder, session, loaded_at),
            settle_limit=settle_limit,
            pointer_held=held_pointer,
            navigation_steps=(before + context)[-MAX_NOTED_STEPS:] if manual else None,
            manual_start=start,
            loaded_url=loaded,
            start_scripts=scripts,
            opening=opening,
            unmoved=page_result.get("unmoved") is True and "changed" not in page_result,
        )
        mark_changed(record, page_result, width)
    except ValueError:
        forget([image])
        run_tool(tool, folder, session, "eval", RESTORE_MOVED)
        raise
    except BaseException:
        forget([image])
        raise
    return image


def capture_page(
    tool: str,
    root: Path,
    args: argparse.Namespace,
    width: int,
    before: dict[str, object],
) -> tuple[Path, str, object]:
    """Open the page with its data requests held and measure it, then open it loaded (`ui_load_frames.loaded_open`); the image, where the page landed and the held view."""
    import ui_load_frames as load
    from browser_notes import pointer_file
    from ui_shell import wait_for_app

    folder = output_folder(root)
    step, measure, _ = load.tool_steps(tool, root, args.session)
    fresh = bool(args.steps)

    def check_login(landed: str) -> None:
        if args.state:
            refuse_sign_in_page(root, args, landed, width)

    blank, loading, held_found, held = load.held_page(
        step,
        lambda: measure()[0],
        args.url,
        width,
        args.session,
        args.steps,
        args.state,
        check_login,
    )
    landed, limited = load.loaded_open(step, args.url, width, fresh, args.state)
    check_login(landed)
    if limited:
        wait_for_app(tool, folder, args.session, width, wait=False)
    if args.steps:
        from browser_states import take_steps

        take_steps(tool, folder, args.session, args.steps)
        landed, busy = load.check_settled(step, width)
        check_login(landed)
        if busy:
            wait_for_app(tool, folder, args.session, width, wait=False)
        limited = limited or busy
    landed = load.past_loading_view(step, held, landed, width)
    check_login(landed)
    if limited:
        from browser_states import note_settle_limit

        note_settle_limit(width)
    if args.state:
        from browser_indexed_db import check_restored

        check_restored(args.state, landed)
    frames = load.loaded_findings(step, (before, loading), held, limited)
    pointer_file(folder, args.session).unlink(missing_ok=True)
    opening = (
        ""
        if args.reused and not (args.state and args.state.replaced)
        else "plain-batch"
    )
    image = shoot_page(
        tool,
        root,
        args.session,
        args.ring,
        args.name,
        width,
        settle_limit=limited,
        loading=(blank, held_found),
        frames=frames,
        opening="fresh" if fresh else opening,
    )
    return image, landed, held


def login_place(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None and parts.port != PORTS.get(parts.scheme):
        host += f":{parts.port}"
    return f"{parts.scheme}://{host}{parts.path.rstrip('/')}"


def refuse_sign_in_page(
    root: Path, args: argparse.Namespace, landed: str, width: int
) -> None:
    """With a saved sign-in, landing on its role's sign-in page means the sign-in no longer works; `signin` names the state file after its role, and only the origin and path are compared, since a redirect adds a query."""
    from route_privacy import recorded_route

    role = Path(str(args.state).removesuffix(".enc")).stem
    try:
        text = (root / "hard-eng.gates.json").read_text()
    except OSError:
        return
    roles = browser_roles(parse_config(text, require_impact_review=False))
    login = roles.get(role, {}).get("url")
    if login and login_place(landed) == login_place(login) != login_place(args.url):
        from browser_indexed_db import GAP

        address = recorded_route(login_place(login))
        raise ValueError(
            f"the page went to the {role} sign-in page {address} at width {width} because "
            "the saved sign-in no longer works. No image was kept. "
            f"Run `hard-eng.py browser signin {role} --session <new-name>` to save a fresh sign-in. "
            f"If the same capture goes to the sign-in page again right after that, stop retrying. {GAP}"
        )


def forget(images: list[Path]) -> None:
    for image in images:
        image.unlink(missing_ok=True)
        image.with_suffix(".json").unlink(missing_ok=True)


def refuse_dead_local_server(url: str) -> None:
    """After a failed capture, name the cause with one line when the page is on this machine and nothing answers at its address, since the local server ends with the command that started it."""
    from ipaddress import ip_address
    from socket import create_connection

    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https"):
        return
    try:
        local = ip_address(host).is_loopback
    except ValueError:
        local = host == "localhost"
    if not local:
        return
    try:
        create_connection((host, parts.port or PORTS[parts.scheme]), timeout=3).close()
    except OSError:
        raise ValueError(f"no server answers at {url}") from None


def capture_all(tool: str, root: Path, args: argparse.Namespace) -> list[Path]:
    images: list[Path] = []
    try:
        if any(step[:1] == ["click"] for step in args.steps):
            from browser_states import capture_stepped_page

            for width in WIDTHS:
                images.append(capture_stepped_page(tool, root, args, width))
            return images
        import ui_load_frames as load

        step, measure, probe = load.tool_steps(
            tool, root, args.session, check_folds=True
        )
        before = load.frames_before_code(step, args.url, args.state, bool(args.steps))
        places: dict[int, tuple[Path, str, object]] = {}
        for width in WIDTHS:
            image, landed, held = capture_page(tool, root, args, width, before[width])
            images.append(image)
            places[width] = (image.with_suffix(".json"), landed, held)
        pages = load.state_pages(
            step, measure, args.url, places, probe, args.steps, args.state
        )
        lost = bool(args.state and args.state.replaced)
        use = None if args.steps or not args.reused else not lost
        load.add_states(pages, places, (step, args.url, args.state), use)
    except BaseException:
        forget(images)
        raise
    return images


def capture_widths(
    tool: str, root: Path, folder: Path, args: argparse.Namespace
) -> list[Path]:
    """Capture the page at each width; one error of the tool that says no reply came back closes the session and takes the whole page once more, since a capture with no click step only opens, waits and reads a page; a click step can send a form, so a page with a click step is not taken again."""
    try:
        return capture_all(tool, root, args)
    except ValueError as error:
        if NO_REPLY not in str(error) or any(
            step[:1] == ["click"] for step in args.steps
        ):
            raise
    print(
        f"browser: retried the capture of {args.url}: the tool gave no reply",
        file=sys.stderr,
    )
    args.reused = run_tool(tool, folder, args.session, "close").returncode != 0
    return capture_all(tool, root, args)


def capture(root: Path, argv: list[str]) -> int:
    from browser_states import run_capture

    return run_capture(root, argv)


def measure(root: Path, argv: list[str]) -> int:
    """Measure and capture the open session's page at its current width, and leave the session open."""
    parser = argparse.ArgumentParser(prog="hard-eng.py browser measure")
    parser.add_argument("--session", required=True)
    parser.add_argument("--ring", action="append", default=[])
    parser.add_argument("--name", required=True)
    args = parser.parse_args(argv)
    tool, folder = ensure_tool(), output_folder(root)
    limit_sessions(tool, folder, args.session)
    from browser_states import page_line

    width = int(
        json.loads(require(run_tool(tool, folder, args.session, "eval", "innerWidth")))
    )
    from ui_shell import wait_for_app

    wait_for_app(tool, folder, args.session, width)
    image = shoot_page(
        tool, root, args.session, args.ring, args.name, width, manual=True
    )
    print(image)
    line, found = page_line(args.name, [image])
    if found:
        print(line, file=sys.stderr)
    return 0


def dispatch(root: Path, argv: list[str]) -> int:
    if argv[:1] in (["capture"], ["measure"]):
        from tool_setup import ensure_python_runtime

        ensure_python_runtime()
    if argv[:1] == ["capture"]:
        return capture(root, argv[1:])
    if argv[:1] == ["signin"]:
        from browser_signin import signin

        return signin(root, argv[1:])
    if argv[:1] == ["measure"]:
        return measure(root, argv[1:])
    if argv[:1] == ["drag"]:
        from ui_drag_probe import drag

        return drag(root, argv[1:])
    if reason := refusal(argv):
        print(reason, file=sys.stderr)
        return 2
    return plain_steps(root, argv)


def plain_steps(root: Path, argv: list[str]) -> int:
    from browser_notes import (
        _session_command,
        keep_route_scripts,
        record_action,
        record_pointer,
        route_file,
        split_route_scripts,
    )

    folder = output_folder(root)
    session = step_session(argv)
    steps, scripts = split_route_scripts(argv)
    tool = ensure_tool()
    reused = limit_sessions(tool, folder, session)
    if scripts:
        keep_route_scripts(folder, session, scripts)
    if any(word.partition("=")[0] == "--state" for word in steps):
        from browser_indexed_db import prepare_plain_state

        def state_step(*arguments: str, text: str | None = None) -> str:
            return require(run_tool(tool, folder, session, *arguments, text=text))

        steps = prepare_plain_state(state_step, folder, steps, reused)
        if scripts and not route_file(folder, session).is_file():
            keep_route_scripts(folder, session, scripts)
    parsed = _session_command(steps)
    if parsed and parsed[1][:1] == ["screenshot"]:
        check_session_image(tool, root, session)
    record_action(folder, steps, reused=reused)
    record_pointer(folder, steps)
    space = checkout_space(folder, session)
    if "close" in steps:
        done = subprocess.run(
            [tool, *steps], cwd=folder, env=space, check=False, timeout=STEP_TIMEOUT
        )
        closed(tool, folder, session, space)
        return done.returncode
    os.chdir(folder)
    os.execve(tool, [tool, *steps], space)


def run(root: Path, argv: list[str]) -> int:
    """The launcher's entry for `browser` and for `look`, which shares its fast start."""
    if argv[0] == "look":
        from look import look_main

        return look_main(root, argv[1:])
    return browser_command(root, argv[1:])


def browser_command(root: Path, argv: list[str]) -> int:
    if reason := sandbox_refusal(argv):
        print(reason, file=sys.stderr)
        return 2
    try:
        return dispatch(root, argv)
    except (ValueError, TypeError, OSError, subprocess.SubprocessError) as error:
        from browser_engine import read_site

        print(f"Hard Eng: {error}{read_site(error)}", file=sys.stderr)
        return 1


def add_browser_command(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    add_parser(
        "browser",
        help="Drive a real browser with agent-browser: plain steps, capture, signin",
        description=USAGE,
    )
