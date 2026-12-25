"""The page's own requests: the hold and log that every page of a session runs first, and the capture wait that reads the log."""

import json

from ui_measure import LIMITS
from ui_shell import EARLY_SHELL

PREFETCH_SIGNS = {
    "next-router-prefetch": "",
    "purpose": "prefetch",
    "sec-purpose": "prefetch",
}
HOLD_KEY = "__heHoldAll"
HOLD_SCRIPT = """(() => {
if (window.__heHold) return;
const HOLD = HOLD_MS;
const SIGNS = SIGNS_JSON;
const log = [];
let holdAll = false;
let emptyAll = false;
try {
  const mode = sessionStorage.getItem(HOLD_KEY_JSON);
  holdAll = mode === "hold";
  emptyAll = mode === "empty";
  sessionStorage.removeItem(HOLD_KEY_JSON);
} catch { holdAll = false; }
const emptied = (value) => Array.isArray(value) ? [] : value && typeof value === "object" ? Object.fromEntries(Object.entries(value).map(([key, item]) => [key, emptied(item)])) : value;
const emptyText = (text) => { try { return JSON.stringify(emptied(JSON.parse(text))); } catch { return text; } };
const jsonReply = (status, type) => emptyAll && status >= 200 && status < 300 && status !== 204 && /[/+]json\\s*(;|$)/i.test(type || "");
const emptyReply = (reply) => reply.clone().text().then((text) => {
  const copy = new Response(emptyText(text), { status: reply.status, statusText: reply.statusText, headers: reply.headers });
  Object.defineProperty(copy, "url", { value: reply.url });
  return copy;
}, () => reply);
const later = (entry, send) => {
  if (holdAll) entry.held = true;
  else setTimeout(send, HOLD);
};
Object.defineProperty(window, "__heHold", { value: HOLD });
Object.defineProperty(window, "__heMode", { value: holdAll ? "hold" : emptyAll ? "empty" : "" });
Object.defineProperty(window, "__heRequests", { value: log });
const storage = { pending: 0, last: 0 };
Object.defineProperty(window, "__heStorage", { value: storage });
FRAME_LOG_JS
const prefetching = (headers) => [...headers].some(([name, value]) => name in SIGNS && value.toLowerCase().includes(SIGNS[name]));
let serial = 0;
const alone = () => JSON.stringify(["alone", ++serial]);
const keyOf = (method, url, body) => {
  try {
    const text = typeof body === "string" ? body : body instanceof URLSearchParams ? body.toString() : body === undefined || body === null ? null : undefined;
    return text === undefined ? alone() : JSON.stringify(["same", String(method).toUpperCase(), new URL(String(url), location.href).href, text]);
  } catch { return alone(); }
};
const fetchKey = (input, init) => {
  try {
    const request = input instanceof Request ? input : null;
    const body = init && init.body !== undefined ? init.body : request && request.body ? {} : null;
    return keyOf((init && init.method) || (request && request.method) || "GET", request ? request.url : input, body);
  } catch { return alone(); }
};
let linked = null;
const addresses = () => {
  if (linked) return linked;
  linked = { full: new Set(), paths: new Set() };
  for (const link of document.links) {
    const url = URL.parse(String(link.href).split("#")[0]);
    if (!url) continue;
    linked.full.add(url.href);
    if (url.search) linked.paths.add(url.origin + url.pathname);
  }
  queueMicrotask(() => { linked = null; });
  return linked;
};
const linkCheck = (headers, key) => {
  if (!key.startsWith('["same","HEAD",') || [...headers].length) return false;
  const [, , href, text] = JSON.parse(key);
  const url = new URL(href.split("#")[0]);
  if (text !== null || url.origin !== location.origin) return false;
  const known = addresses();
  return known.full.has(url.href) || (!url.search && known.paths.has(url.origin + url.pathname));
};
const realFetch = window.fetch;
window.fetch = (input, init) => {
  const headers = new Headers(input instanceof Request ? input.headers : undefined);
  new Headers(init && init.headers).forEach((value, name) => headers.set(name, value));
  const key = fetchKey(input, init);
  const entry = { start: performance.now(), end: 0, prefetch: prefetching(headers) || linkCheck(headers, key), key };
  log.push(entry);
  return new Promise((resolve, reject) => later(entry, () => {
    realFetch(input, init).then(
      (reply) => { entry.end = performance.now(); resolve(jsonReply(reply.status, reply.headers.get("content-type")) ? emptyReply(reply) : reply); },
      (error) => { entry.end = performance.now(); reject(error); },
    );
  }));
};
const states = new WeakMap();
const proto = XMLHttpRequest.prototype;
const realOpen = proto.open, realSend = proto.send, realSet = proto.setRequestHeader;
const textOf = Object.getOwnPropertyDescriptor(proto, "responseText").get;
const valueOf = Object.getOwnPropertyDescriptor(proto, "response").get;
const emptyXhr = (xhr) => {
  const done = () => xhr.readyState === 4 && jsonReply(xhr.status, xhr.getResponseHeader("content-type"));
  Object.defineProperty(xhr, "responseText", { configurable: true, get: () => { const text = textOf.call(xhr); return done() ? emptyText(text) : text; } });
  Object.defineProperty(xhr, "response", { configurable: true, get: () => {
    const value = valueOf.call(xhr);
    return !done() ? value : typeof value === "string" ? emptyText(value) : xhr.responseType === "json" ? emptied(value) : value;
  } });
};
proto.open = function (method, url, async = true, ...rest) {
  const state = { sync: async === false, headers: new Headers(), entry: null, method, url };
  states.set(this, state);
  this.addEventListener("readystatechange", () => { if (this.readyState === 4 && state.entry) state.entry.end = performance.now(); });
  return realOpen.call(this, method, url, async, ...rest);
};
proto.setRequestHeader = function (name, value) {
  realSet.call(this, name, value);
  const state = states.get(this);
  if (state) state.headers.set(name, value);
};
proto.send = function (body) {
  const state = states.get(this);
  if (!state || state.sync) return realSend.call(this, body);
  state.entry = { start: performance.now(), end: 0, prefetch: prefetching(state.headers), key: keyOf(state.method, state.url, body) };
  log.push(state.entry);
  if (emptyAll) emptyXhr(this);
  later(state.entry, () => { try { realSend.call(this, body); } catch { state.entry.end = performance.now(); } });
};
const tracked = (target, ends, count = storage) => {
  count.pending += 1;
  const done = () => {
    count.pending -= 1;
    count.last = performance.now();
  };
  for (const name of ends) target.addEventListener(name, done);
  return target;
};
const scripts = { pending: 0, last: 0 };
Object.defineProperty(window, "__heScripts", { value: scripts });
const made = new WeakSet(), counted = new WeakSet();
let anyMade = false;
const RUNS = /^((text|application)[/](x-)?(java|ecma)script|text[/](javascript1[.][0-5]|jscript|livescript)|module|)$/;
const realCreate = Document.prototype.createElement;
Document.prototype.createElement = function (...args) {
  const el = realCreate.apply(this, args);
  if (el.localName === "script") { made.add(el); anyMade = true; }
  return el;
};
const loads = (s) => made.has(s) && !counted.has(s) && s.isConnected && s.hasAttribute("src") && !s.noModule && RUNS.test((s.getAttribute("type") || "").trim().toLowerCase());
const empty = new WeakSet();
const count = (s) => {
  counted.add(s);
  empty.delete(s);
  tracked(s, ["load", "error"], scripts);
};
new MutationObserver((records) => {
  if (!anyMade) return;
  for (const record of records) {
    if (empty.has(record.target)) {
      if (record.type === "childList") empty.delete(record.target);
      else if (loads(record.target)) count(record.target);
      continue;
    }
    for (const node of record.addedNodes) {
      if (!(node instanceof Element)) continue;
      for (const s of node.localName === "script" ? [node] : node.getElementsByTagName("script")) {
        if (loads(s)) count(s);
        else if (made.has(s) && s.isConnected && !s.hasAttribute("src") && !s.text) empty.add(s);
      }
    }
  }
}).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ["src"] });
if (window.IDBFactory && window.IDBDatabase) {
  const realDbOpen = IDBFactory.prototype.open;
  IDBFactory.prototype.open = function (...args) { return tracked(realDbOpen.apply(this, args), ["success", "error"]); };
  const realTransaction = IDBDatabase.prototype.transaction;
  IDBDatabase.prototype.transaction = function (...args) { return tracked(realTransaction.apply(this, args), ["complete", "abort"]); };
}
})()"""
BLANK_JS = """const body = document.body;
const painted = (el) => {
  const box = el.getBoundingClientRect();
  const s = getComputedStyle(el);
  return box.width > 0 && box.height > 0 && s.visibility !== "hidden" && (s.backgroundImage !== "none" || s.boxShadow !== "none" || !/^(transparent|rgba\\(.*, 0\\))$/.test(s.backgroundColor));
};
const blank = !body || (!body.innerText.trim() && !body.querySelector("img,svg,canvas,video,picture,iframe,object,embed,input,select,textarea") && ![...body.querySelectorAll("*")].some((el) => el.localName.includes("-") || painted(el)));"""

PLACE_JS = 'location.origin + location.pathname + (/^#!?\\//.test(location.hash) ? location.hash : "")'
SETTLE_SCRIPT = """(async () => {
const LIMITS = LIMITS_JSON;
const shifts = [];
let observer = null;
try {
  observer = new PerformanceObserver((list) => shifts.push(...list.getEntries()));
  observer.observe({ type: "layout-shift", buffered: true });
} catch { observer = null; }
const log = window.__heRequests || [];
const storage = (STORAGE_JSON && window.__heStorage) || { pending: 0, last: 0 };
const scripts = window.__heScripts || { pending: 0, last: 0 };
const loaded = performance.getEntriesByType("navigation").map((n) => n.loadEventEnd);
const files = () => performance.getEntriesByType("resource").map((r) => r.responseEnd);
const last = () => Math.max(0, ...loaded, ...files(), ...log.map((e) => Math.max(e.start, e.end)), storage.last, scripts.last, ...shifts.map((s) => s.startTime));
const inView = (i) => { const r = i.getBoundingClientRect(); return r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth; };
const loading = () => document.fonts.status === "loading" || [...document.images].some((i) => !i.complete && (i.loading !== "lazy" || inView(i)));
const busy = () => log.some((e) => !e.end && !e.held) || storage.pending > 0 || scripts.pending > 0 || loading() || performance.now() - last() < LIMITS.action_quiet_ms || document.querySelector(MARK_JSON) !== null;
const stopBy = performance.now() + LIMITS.settle_ms;
while (busy() && performance.now() < stopBy) await new Promise((done) => setTimeout(done, 50));
const limited = busy();
if (observer) observer.disconnect();
BLANK_JS
const page = performance.getEntriesByType("navigation")[0];
return JSON.stringify([page ? page.responseStatus || 0 : 0, blank, PLACE_JS, limited]);
})()"""


def settle_script(storage: bool = False) -> str:
    """The wait after the load event: until the page's own fetches, the script files that its own code adds, images and fonts are done, its early shell is gone (`ui_shell.EARLY_SHELL`) and no load event, file load, request or layout shift came for the quiet window; with `storage`, its IndexedDB opens and transactions count as requests too, at most the settle time; a frame's own requests are not in the page's timeline. It returns the page's HTTP status (0 when unknown), whether the page shows nothing, where it landed and whether the settle time ran out."""
    return (
        SETTLE_SCRIPT.replace("LIMITS_JSON", json.dumps(LIMITS))
        .replace("BLANK_JS", BLANK_JS)
        .replace("MARK_JSON", json.dumps(EARLY_SHELL))
        .replace("PLACE_JS", PLACE_JS)
        .replace("STORAGE_JSON", json.dumps(storage))
    )


def hold_script() -> str:
    """The script that every page of a session runs first: each fetch and XHR waits the same time before it is sent, and its own start and end are logged; IndexedDB opens and transactions in flight are counted apart from that log, so request findings never see them; a page opened with the hold key set to `hold` in session storage holds every request for that open, and one opened with it set to `empty` gets every list in a JSON reply emptied."""
    script = HOLD_SCRIPT.replace("HOLD_MS", str(LIMITS["request_hold_ms"])).replace(
        "HOLD_KEY_JSON", json.dumps(HOLD_KEY)
    )
    from ui_flash import frame_log

    script = script.replace(
        "FRAME_LOG_JS",
        frame_log(LIMITS["remount_window_ms"], LIMITS["revisit_text_share"]),
    )
    return script.replace("SIGNS_JSON", json.dumps(PREFETCH_SIGNS))
