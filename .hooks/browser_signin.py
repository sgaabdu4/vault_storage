import argparse
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from browser import (
    browser_roles,
    ensure_tool,
    limit_sessions,
    login_place,
    output_folder,
    require,
    run_tool,
)
from browser_indexed_db import (
    COPY_KEY,
    GAP,
    REQUEST_JS,
    RESTORE_JS,
    TRANSPORT_BYTES,
    IndexedDB,
    _place,
    _reply,
    _state_json,
    restore_indexed_db,
    safe_step,
)
from gate_config import parse_config

DUMP_JS = """(async () => {
REQUEST_JS
const valueKind = (value, seen) => {
  if (value === null || typeof value === "string" || typeof value === "boolean") return "";
  if (typeof value === "number") {
    return Number.isFinite(value) && !Object.is(value, -0) ? "" : "a non-finite number or negative zero";
  }
  if (typeof value !== "object") return "a non-JSON primitive";
  if (seen.has(value)) return "a shared or cyclic reference";
  seen.add(value);
  const keys = Object.keys(value);
  if (Array.isArray(value)) {
    if (keys.length !== value.length || keys.some((key, i) => key !== String(i))) return "a non-JSON array";
  } else if (Object.getPrototypeOf(value) !== Object.prototype) {
    if (value instanceof Blob) return "a Blob";
    if (value instanceof Date) return "a Date";
    if (ArrayBuffer.isView(value) || value instanceof ArrayBuffer) return "binary data";
    return "a non-JSON object";
  }
  for (const key of keys) {
    const kind = valueKind(value[key], seen);
    if (kind) return kind;
  }
  return "";
};
const readStore = (db, name, preceding) => {
  const store = db.transaction(name).objectStore(name);
  const { keyPath, autoIncrement } = store;
  const indexes = Array.from(store.indexNames, (indexName) => {
    const { name, keyPath, unique, multiEntry } = store.index(indexName);
    return { name, keyPath, unique, multiEntry };
  });
  const saved = { name, keyPath, autoIncrement, indexes, rows: [] };
  if (exceedsLimit(saved, preceding)) return null;
  return new Promise((resolve, reject) => {
    const scan = store.openCursor();
    scan.onerror = () => reject(scan.error);
    scan.onsuccess = () => {
      try {
        const cursor = scan.result;
        if (!cursor) return resolve(saved);
        const row = [cursor.key, cursor.value];
        const kind = valueKind(row, new WeakSet());
        if (kind) return resolve({ kind });
        if (exceedsLimit(row, saved.rows.length)) return resolve(null);
        saved.rows.push(row);
        cursor.continue();
      } catch (error) {
        reject(error);
      }
    };
  });
};
const asciiJson = (value) => JSON.stringify(value).replace(/[^\\x20-\\x7e]/g,
  (character) => "\\\\u" + character.charCodeAt(0).toString(16).padStart(4, "0"));
const wireSize = (value) => asciiJson(asciiJson(value)).length;
const databases = [];
let bytes = wireSize({ origin: location.origin, databases }) + asciiJson(location.origin).length + RESTORE_OVERHEAD;
const exceedsLimit = (value, preceding) => {
  bytes += wireSize(value) - 2 + (preceding ? 1 : 0);
  return bytes > SIZE_LIMIT;
};
for (const { name, version } of await indexedDB.databases()) {
  const start = bytes + (databases.length ? 1 : 0);
  const tooLarge = (...place) => JSON.stringify({ tooLarge: place, bytes: bytes - start });
  if (exceedsLimit({ name, version, stores: [] }, databases.length)) return tooLarge(name);
  let db;
  try {
    db = await request(indexedDB.open(name, version));
    const stores = [];
    for (const storeName of db.objectStoreNames) {
      try {
        const store = await readStore(db, storeName, stores.length);
        if (!store) return tooLarge(name, storeName);
        if (store.kind) return JSON.stringify({ error: [name, storeName], kind: store.kind });
        stores.push(store);
      } catch {
        return JSON.stringify({ error: [name, storeName] });
      }
    }
    databases.push({ name, version, stores });
  } catch {
    return JSON.stringify({ error: [name] });
  } finally {
    db?.close();
  }
}
return JSON.stringify({ origin: location.origin, databases });
})()""".replace("REQUEST_JS", REQUEST_JS).replace("SIZE_LIMIT", str(TRANSPORT_BYTES))
CHECK_JS = """(async (origin, wanted) => {
REQUEST_JS
if (location.origin !== origin) return JSON.stringify(false);
const present = new Set((await indexedDB.databases()).map(({ name }) => name));
const kept = [];
for (const [name, stores] of wanted) {
  if (!present.has(name) || !stores.length) continue;
  const opening = indexedDB.open(name);
  opening.onupgradeneeded = () => opening.transaction.abort();
  let db;
  try {
    db = await request(opening);
    const found = stores.filter((store) => db.objectStoreNames.contains(store));
    if (!found.length) continue;
    const transaction = db.transaction(found);
    const counts = await Promise.all(found.map(async (store) => {
      try { return await request(transaction.objectStore(store).count()); }
      catch { return null; }
    }));
    const failed = counts.indexOf(null);
    if (failed !== -1) return JSON.stringify({ error: [name, found[failed]] });
    found.forEach((store, i) => { if (counts[i]) kept.push([name, store]); });
  } catch {
    return JSON.stringify({ error: [name] });
  } finally {
    db?.close();
  }
}
return JSON.stringify(kept);
})(ORIGIN, WANTED)""".replace("REQUEST_JS", REQUEST_JS)
COUNT_JS = """(async () => {
REQUEST_JS
let records = 0;
for (const { name } of await indexedDB.databases()) {
  const opening = indexedDB.open(name);
  opening.onupgradeneeded = () => opening.transaction.abort();
  const db = await request(opening);
  try {
    const stores = [...db.objectStoreNames];
    if (!stores.length) continue;
    const transaction = db.transaction(stores);
    const counts = await Promise.all(stores.map((store) => request(transaction.objectStore(store).count())));
    records += counts.reduce((sum, count) => sum + count, 0);
  } finally {
    db.close();
  }
}
return JSON.stringify([location.origin, records]);
})()""".replace("REQUEST_JS", REQUEST_JS)
LOGIN_FORM = """[...document.querySelectorAll('input[type="password"]')]
  .some((input) => input.checkVisibility(VISIBLE))"""


def environment_value(name: str, env_file: Path | None) -> str:
    if name in os.environ:
        return os.environ[name]
    if env_file is not None and env_file.is_file():
        for line in env_file.read_text().splitlines():
            key, _, value = line.removeprefix("export ").partition("=")
            if key.strip() == name:
                return value.strip().strip("'\"")
    raise ValueError(f"{name} is not set in the environment or the role's env_file")


def landing_page(step: Callable[..., str], login_url: str, incomplete: str) -> str:
    from ui_load_frames import VISIBLE, settled_after_moves

    login = login_place(login_url)
    deadline = time.monotonic() + 6
    try:
        while True:
            status, _, landed, _ = settled_after_moves(step, storage=True)
            parts = urlsplit(landed)
            if status >= 400:
                incomplete = (
                    f"The landing page answered HTTP {status}. Check the role URL."
                )
                break
            if parts.scheme not in ("http", "https") or not parts.hostname:
                break
            if login_place(landed) == login:
                if time.monotonic() < deadline:
                    step("wait", "200")
                    continue
                if json.loads(step("eval", LOGIN_FORM.replace("VISIBLE", VISIBLE))):
                    break
            return parts._replace(
                netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment=""
            ).geturl()
    except (ValueError, TypeError):
        raise ValueError(incomplete) from None
    raise ValueError(incomplete)


def reopen(
    step: Callable[..., str], state: Path, landing: str, copy: IndexedDB | None
) -> str:
    from ui_load_frames import settled_after_moves

    if copy:
        restore_indexed_db(step, str(state), copy)
    try:
        if copy:
            step("open", landing)
        else:
            step("--state", str(state), "open", landing)
        step("wait", "--load", "load")
        status, _, where, _ = settled_after_moves(step, storage=True)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise ValueError("the browser could not reopen the page") from None
    if status >= 400:
        raise ValueError(f"the landing page answered HTTP {status}. Check the role URL")
    return where


def filter_stores(step: Callable[..., str], copy: IndexedDB) -> bool:
    wanted = [
        [db["name"], [store["name"] for store in db["stores"]]]
        for db in copy["databases"]
    ]
    script = CHECK_JS.replace("ORIGIN", json.dumps(copy["origin"])).replace(
        "WANTED", json.dumps(wanted)
    )
    problem = "the browser could not check IndexedDB"
    result = _reply(step, script, problem)
    if isinstance(result, dict) and "error" in result:
        raise ValueError(f"{problem}: {_place(result['error'])}")
    if not isinstance(result, list):
        raise TypeError(problem)
    present = {tuple(pair) for pair in result}
    for db in copy["databases"]:
        for store in db["stores"]:
            if (db["name"], store["name"]) not in present:
                store["rows"].clear()
    return bool(present)


class CopyRefused(ValueError):
    pass


def dump_indexed_db(step: Callable[..., str]) -> IndexedDB:
    parse_error = "IndexedDB because the browser reply could not be parsed"
    script = DUMP_JS.replace("RESTORE_OVERHEAD", str(len(RESTORE_JS) + 128))
    try:
        output = step("eval", "--stdin", text=script)
    except (TimeoutError, subprocess.TimeoutExpired):
        raise CopyRefused("IndexedDB due to a browser timeout") from None
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise CopyRefused("IndexedDB due to a browser eval error") from None
    try:
        copy = json.loads(json.loads(output))
    except (TypeError, ValueError, RecursionError):
        raise CopyRefused(parse_error) from None
    if not isinstance(copy, dict):
        raise CopyRefused(parse_error)
    if "error" in copy:
        kind = copy.get("kind")
        reason = f" contains {kind} and" if isinstance(kind, str) else ""
        raise CopyRefused(
            f"IndexedDB {_place(copy['error'])}{reason} could not be saved faithfully"
        )
    if "tooLarge" in copy:
        raise CopyRefused(
            f"IndexedDB {_place(copy['tooLarge'])} needs at least {copy['bytes']} bytes. "
            f"The full copy exceeds the {TRANSPORT_BYTES}-byte browser transfer limit"
        )
    if not isinstance(copy.get("origin"), str) or not isinstance(
        copy.get("databases"), list
    ):
        raise CopyRefused(parse_error)
    return IndexedDB(origin=copy["origin"], databases=copy["databases"])


def save_page_state(
    step: Callable[..., str], pending: Path, landing: str
) -> tuple[Path, IndexedDB | None, str]:
    safe_step(
        step,
        "the browser could not save the sign-in state",
        "state",
        "save",
        str(pending),
    )
    encrypted = pending.with_suffix(".json.enc")
    if encrypted.is_file():
        return encrypted, None, "IndexedDB because the native state is encrypted"
    try:
        copy = dump_indexed_db(step)
    except CopyRefused as error:
        return pending, None, str(error)
    parts = urlsplit(landing)
    if copy["origin"] != f"{parts.scheme}://{parts.netloc}":
        return (
            pending,
            None,
            "IndexedDB because the page moved before the browser could save it",
        )
    return pending, (copy if copy["databases"] else None), ""


def check_saved(
    step: Callable[..., str],
    state: Path,
    landing: str,
    login_url: str,
    copy: IndexedDB | None,
    *,
    retry: bool,
) -> bool:
    try:
        if retry:
            safe_step(
                step, "the browser could not close the verification session", "close"
            )
        where = reopen(step, state, landing, copy)
    except ValueError as error:
        raise CopyRefused(str(error)) from None
    at_login = login_place(where) == login_place(login_url)
    if at_login and login_place(landing) != login_place(login_url):
        raise ValueError(
            "The saved state can hold cookies, localStorage, sessionStorage and supported IndexedDB. "
            "On reopening, this app returned to login. "
            f"It keeps its sign-in in a place that could not be saved. {GAP}"
        )
    if copy:
        try:
            present = filter_stores(step, copy)
        except (TypeError, ValueError) as error:
            raise CopyRefused(str(error)) from None
        if not present:
            raise CopyRefused("no IndexedDB store held rows after a test load")
    return not at_login


def holds_nothing(saved: object) -> bool:
    """A saved state with no cookie, no storage entry and no IndexedDB copy, so a later run restores nothing from it."""
    if not isinstance(saved, dict) or saved.get("cookies") or COPY_KEY in saved:
        return False
    origins = saved.get("origins")
    return not any(
        isinstance(origin, dict)
        and any(isinstance(value, list) and value for value in origin.values())
        for origin in (origins if isinstance(origins, list) else [])
    )


def encrypted_holds_nothing(
    step: Callable[..., str], state: Path, landing: str
) -> bool:
    """An encrypted state that the tool reads back with no cookie and no storage entry, from a page that holds no IndexedDB record; a failed read keeps the state. Only counts leave this function."""
    parts = urlsplit(landing)
    try:
        shown = json.loads(step("state", "show", str(state), "--json"))
        saved = shown["data"]["state"] if shown.get("success") is True else None
        if not isinstance(saved, dict):
            raise TypeError
        if not holds_nothing(saved):
            return False
        match _reply(step, COUNT_JS, "IndexedDB records"):
            case [origin, int() as records] if (
                origin == f"{parts.scheme}://{parts.netloc}"
            ):
                return records == 0
            case _:
                raise TypeError
    except (
        AttributeError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ):
        print(
            "browser: the saved state is encrypted and was not checked for content.",
            file=sys.stderr,
        )
        return False


def add_copy(state: Path, copy: IndexedDB) -> str:
    saved = _state_json(state)
    if saved is None:
        return "IndexedDB because the native state is not JSON"
    saved[COPY_KEY] = copy
    state.write_text(json.dumps(saved) + "\n")
    return ""


def verify_page_state(
    step: Callable[..., str],
    state: Path,
    landing: str,
    login_url: str,
    copy: IndexedDB | None,
    skipped: str,
) -> None:
    attempts = (copy, None) if copy else (None,)
    for index, candidate in enumerate(attempts):
        try:
            verified = check_saved(
                step, state, landing, login_url, candidate, retry=bool(index)
            )
        except CopyRefused as error:
            if candidate:
                skipped = f"IndexedDB because {str(error).rstrip('. ')}"
                continue
            reason = f"{skipped} and " if skipped else ""
            skipped = f"{reason}the sign-in check because {error}"
        except ValueError as error:
            if skipped:
                raise ValueError(f"{skipped}. {error}") from None
            raise
        else:
            if candidate:
                skipped = add_copy(state, candidate)
            if not verified:
                print(
                    "browser: the saved sign-in check cannot tell whether the app signed in at its login URL",
                    file=sys.stderr,
                )
        break
    if skipped:
        print(f"browser: skipped {skipped}.", file=sys.stderr)


def signin(root: Path, argv: list[str]) -> int:
    from process_group import exit_when_stopped

    exit_when_stopped()
    parser = argparse.ArgumentParser(prog="hard-eng.py browser signin")
    parser.add_argument("role")
    parser.add_argument("--session", required=True)
    args = parser.parse_args(argv)
    roles = browser_roles(
        parse_config(
            (root / "hard-eng.gates.json").read_text(), require_impact_review=False
        )
    )
    if args.role not in roles:
        raise ValueError(f"browser.roles has no role {args.role}")
    role = roles[args.role]
    folder = output_folder(root)
    state = folder / "state" / f"{args.role}.json"
    state.parent.mkdir(exist_ok=True)
    state.unlink(missing_ok=True)
    state.with_suffix(".json.enc").unlink(missing_ok=True)
    env_file = root / role["env_file"] if "env_file" in role else None
    username = environment_value(role["username_env"], env_file)
    password = environment_value(role["password_env"], env_file)
    tool = ensure_tool()
    limit_sessions(tool, folder, args.session)
    login = f"{args.role}-{uuid.uuid4().hex[:12]}"
    again = (
        f"Check the role URL and credential names {role['username_env']} and {role['password_env']}, "
        f"then run `hard-eng.py browser signin {args.role} --session <new-name>` again."
    )
    incomplete = f"the sign-in did not complete within the wait limit. {again}"

    def step(*arguments: str, text: str | None = None) -> str:
        return require(
            run_tool(tool, folder, args.session, *arguments, text=text), password
        )

    with TemporaryDirectory(dir=state.parent, prefix=".signin-") as temporary:
        try:
            safe_step(
                step,
                incomplete,
                "auth",
                "save",
                login,
                "--url",
                role["url"],
                "--username",
                username,
                "--password-stdin",
                text=password,
            )
            safe_step(step, incomplete, "auth", "login", login)
            landing = landing_page(step, role["url"], incomplete)
            pending, copy, skipped = save_page_state(
                step, Path(temporary) / state.name, landing
            )
            pending.chmod(0o600)
            empty = pending.suffix == ".enc" and encrypted_holds_nothing(
                step, pending, landing
            )
        finally:
            run_tool(tool, folder, args.session, "auth", "delete", login)
            closed = run_tool(tool, folder, args.session, "close")
        if closed.returncode:
            print(
                "browser: skipped IndexedDB and the sign-in check because the browser could not close the sign-in session.",
                file=sys.stderr,
            )
        else:
            try:
                verify_page_state(step, pending, landing, role["url"], copy, skipped)
            finally:
                run_tool(tool, folder, args.session, "close")
        if empty or (pending.suffix == ".json" and holds_nothing(_state_json(pending))):
            raise ValueError(
                "the sign-in did not complete. The app saved nothing in time that a later run can restore: "
                f"no cookie, no storage and no IndexedDB copy. {again}"
            )
        state = pending.replace(state.parent / pending.name)
    print(state)
    return 0
