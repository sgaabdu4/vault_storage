import json
import subprocess
import sys
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from ipaddress import ip_address
from pathlib import Path
from typing import TypedDict, cast
from urllib.parse import urlsplit

from browser_notes import PLACEHOLDER

COPY_KEY = "hardEngIndexedDB"
TRANSPORT_BYTES = 1_000_000
RESTORE_FAILED = "the browser could not restore saved IndexedDB before opening the page"
GAP = (
    "Prove the signed-in pages with the project's own browser tests, "
    "report the signed-in captures as not checked, and report this as a Hard Eng gap "
    "with the facts in this message."
)
REQUEST_JS = """const request = (operation) => new Promise((resolve, reject) => {
  operation.onsuccess = () => resolve(operation.result);
  operation.onerror = () => reject(operation.error);
});"""
RESTORE_JS = """(async (origin, marker) => {
REQUEST_JS
if (location.origin !== origin || document.body?.innerText !== marker) return false;
if ((await indexedDB.databases()).length) return JSON.stringify("already-open");
const saved = JSON.parse(SAVED);
const putRows = (store, keyPath, rows) => {
  for (const [key, value] of rows) {
    if (keyPath === null) store.add(value, key);
    else store.add(value);
  }
};
const results = await Promise.all(saved.databases.map(async ({ name, version, stores }) => {
  let place = [name];
  const opening = indexedDB.open(name, version);
  opening.onupgradeneeded = () => {
    for (const { name: storeName, keyPath, autoIncrement, indexes, rows } of stores) {
      place = [name, storeName];
      const store = opening.result.createObjectStore(storeName, { keyPath, autoIncrement });
      for (const index of indexes) store.createIndex(index.name, index.keyPath, index);
      putRows(store, keyPath, rows);
    }
  };
  let db;
  try {
    db = await request(opening);
    for (const { name: store, rows } of stores) {
      place = [name, store];
      const count = await request(db.transaction(store).objectStore(store).count());
      if (count !== rows.length) return place;
    }
    return null;
  } catch {
    return place;
  } finally {
    db?.close();
  }
}));
return JSON.stringify(results.find(Boolean) || true);
})(ORIGIN, MARKER)""".replace("REQUEST_JS", REQUEST_JS)


class Store(TypedDict):
    name: str
    rows: list[object]


class Database(TypedDict):
    name: str
    stores: list[Store]


class IndexedDB(TypedDict):
    origin: str
    databases: list[Database]


def safe_step(
    step: Callable[..., str], problem: str, *arguments: str, text: str | None = None
) -> str:
    try:
        return step(*arguments, text=text)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise ValueError(problem) from None


def _reply(step: Callable[..., str], script: str, problem: str) -> object:
    try:
        return json.loads(
            json.loads(safe_step(step, problem, "eval", "--stdin", text=script))
        )
    except (TypeError, ValueError):
        raise ValueError(problem) from None


def _place(names: list[str]) -> str:
    database, *stores = names
    place = f"database {json.dumps(database)}"
    return f"{place}, store {json.dumps(stores[0])}" if stores else place


def _state_json(state: str | Path) -> dict[str, object] | None:
    try:
        saved = json.loads(Path(state).read_text())
    except (ValueError, OSError):
        return None
    return saved if isinstance(saved, dict) else None


def _valid_origin(address: str) -> bool:
    parts = urlsplit(address)
    return (
        parts.scheme in ("http", "https")
        and bool(parts.hostname)
        and parts.username is None
        and not parts.path
        and not parts.query
        and not parts.fragment
    )


class CaptureState(str):
    """The state path shared by the pages and widths of one capture."""

    def __init__(self, path: str) -> None:
        self.copy = saved_indexed_db(path)
        self.warned = False
        self.replaced = False


def saved_indexed_db(state: str | Path) -> IndexedDB | None:
    if isinstance(state, CaptureState):
        return state.copy
    saved = _state_json(state)
    if saved is None or COPY_KEY not in saved:
        return None
    copy = cast(dict[str, object], saved[COPY_KEY])
    try:
        origin = cast(str, copy["origin"])
        databases = cast(list[Database], copy["databases"])
        if (
            not isinstance(origin, str)
            or not _valid_origin(origin)
            or not isinstance(databases, list)
            or not databases
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        print(
            "browser: skipped IndexedDB because the saved copy is invalid.",
            file=sys.stderr,
        )
        return None
    return IndexedDB(origin=origin, databases=databases)


def _state_origins(saved: dict[str, object]) -> set[str]:
    entries = saved.get("origins")
    if not isinstance(entries, list):
        return set()
    return {
        entry["origin"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("origin"), str)
    }


def _load_behind_routes(
    step: Callable[..., str],
    state: str,
    origin: str,
    marker: str,
    problem: str,
    routes: ExitStack,
) -> None:
    saved = _state_json(state)
    if saved is None:
        raise ValueError(problem)
    for address in sorted(_state_origins(saved) | {origin}):
        if not _valid_origin(address):
            raise ValueError(problem)
        route = address + "/**"
        routes.callback(safe_step, step, problem, "network", "unroute", route)
        safe_step(step, problem, "network", "route", route, "--body", marker)
    try:
        response = json.loads(
            safe_step(step, problem, "--json", "state", "load", state)
        )
        if not response["success"] or response["data"].get("skippedOrigins"):
            raise ValueError(problem)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError(problem) from None


def restore_indexed_db(
    step: Callable[..., str],
    state: str,
    copy: IndexedDB,
) -> None:
    marker = uuid.uuid4().hex
    origin = copy["origin"]
    route = f"{origin}{PLACEHOLDER}{uuid.uuid4().hex}"
    problem = RESTORE_FAILED
    script = (
        RESTORE_JS.replace("ORIGIN", json.dumps(origin))
        .replace("MARKER", json.dumps(marker))
        .replace("SAVED", json.dumps(json.dumps(copy, separators=(",", ":"))))
    )
    if len(script.encode()) > TRANSPORT_BYTES:
        raise ValueError(f"{problem} within the browser transfer limit")
    with ExitStack() as routes:
        _load_behind_routes(
            step, state, origin, marker, f"{problem} during state load", routes
        )
        safe_step(step, problem, "open", route)
        result = _reply(step, script, problem)
    if result == "already-open":
        raise ValueError(f"{problem} because a start script opened a database first")
    if result is not True:
        place = f" in {_place(result)}" if isinstance(result, list) and result else ""
        raise ValueError(f"{problem}{place}")


def try_restore(
    step: Callable[..., str], state: str, copy: IndexedDB, marker: Path | None = None
) -> bool:
    try:
        restore_indexed_db(step, state, copy)
        if marker is not None:
            marker.touch()
    except (ValueError, OSError) as error:
        step("close")
        if isinstance(state, CaptureState):
            state.copy = None
        reason = str(error) if isinstance(error, ValueError) else RESTORE_FAILED
        print(f"browser: {reason}. Using the rest of the state.", file=sys.stderr)
        return False
    except BaseException:
        step("close")
        raise
    return True


def prepare_plain_state(
    step: Callable[..., str], folder: Path, arguments: list[str], reused: bool
) -> list[str]:
    from browser_notes import _session_command, restore_marker
    from process_group import exit_when_stopped

    for index, argument in enumerate(arguments):
        if argument == "--":
            break
        option, inline, value = argument.partition("=")
        if option != "--state":
            continue
        end = index + (1 if inline else 2)
        if not inline:
            if end > len(arguments):
                return arguments
            value = arguments[index + 1]
        path = folder / value
        copy = saved_indexed_db(path)
        if copy is None:
            return arguments
        remaining = [*arguments[:index], *arguments[end:]]
        parsed = _session_command(remaining)
        replacing = next(
            (
                word.partition("=")[0]
                for word in remaining
                if word.partition("=")[0]
                in ("--relaunch", "--profile", "--cdp", "--auto-connect", "--namespace")
            ),
            None,
        )
        if reused or replacing or not parsed:
            reason = (
                f"the command uses {replacing}"
                if replacing
                else "the session is in use or unnamed"
            )
            print(f"browser: skipped IndexedDB because {reason}.", file=sys.stderr)
            return arguments
        exit_when_stopped()
        marker = restore_marker(folder, parsed[0])
        return remaining if try_restore(step, str(path), copy, marker) else arguments
    return arguments


def _host_group(host: str) -> str:
    host = host.strip(".").lower()
    try:
        return str(ip_address(host))
    except ValueError:
        return ".".join(host.rsplit(".", 2)[-2:])


def check_restored(state: str, landed: str) -> bool:
    copy = saved_indexed_db(state)
    if copy is None:
        return False
    if isinstance(state, CaptureState) and state.warned:
        return True
    parts = urlsplit(landed)
    source = urlsplit(copy["origin"])
    if _host_group(parts.hostname or "") != _host_group(source.hostname or ""):
        origin = f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"
        print(
            f"browser: the page opened on {origin}. The IndexedDB copy belongs to {copy['origin']}.",
            file=sys.stderr,
        )
        if isinstance(state, CaptureState):
            state.warned = True
    return True
