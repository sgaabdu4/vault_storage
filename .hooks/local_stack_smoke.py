"""`local-stack smoke`: check the running local backend with the values in environments/local.json."""

from __future__ import annotations

import ipaddress
import json
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from env_config_values import find_leaf, flatten_json
from local_stack import project_backends
from local_stack_layout import LOCAL_FILE

type Fetch = Callable[[str, dict[str, str]], int]
type Leaf = tuple[str, str]
TIMEOUT_SECONDS = 10


def _opener() -> urllib.request.OpenerDirector:
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler,
        urllib.request.HTTPDefaultErrorHandler,
        urllib.request.HTTPErrorProcessor,
    ):
        opener.add_handler(handler())
    return opener


def fetch_status(url: str, headers: dict[str, str]) -> int:
    """The HTTP status of a GET; 0 when nothing answers."""
    try:
        with _opener().open(
            urllib.request.Request(url, headers=headers), timeout=TIMEOUT_SECONDS
        ) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


def _local(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "http":
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _reached(
    base: Leaf, named: Leaf, url: str, headers: dict[str, str], fetch: Fetch
) -> list[str]:
    if not _local(base[1]):
        return [
            f"{LOCAL_FILE} {base[0]} is {base[1]}, not an http URL on this machine; point it at the local stack"
        ]
    code = fetch(url, headers)
    return (
        []
        if code == 200
        else [
            f"{LOCAL_FILE} {named[0]}: GET {url} answered {code or 'nothing'}, not 200"
        ]
    )


def supabase_failures(
    leaves: dict[tuple[str, ...], tuple[str, object]],
    status: dict[str, object],
    fetch: Fetch,
) -> list[str]:
    url = find_leaf(leaves, {"supabase", "url"})
    key = find_leaf(leaves, {"supabase", "publishable"}, {"supabase", "anon"})
    if url is None or key is None:
        return [
            f"{LOCAL_FILE} has no Supabase {what} (a key path with the words supabase and {words})"
            for what, words, leaf in (
                ("URL", "url", url),
                ("publishable key", "publishable", key),
            )
            if leaf is None
        ]
    failures: list[str] = []
    served = str(status.get("API_URL", "")).rstrip("/")
    if url[1].rstrip("/") != served:
        failures.append(
            f"{LOCAL_FILE} {url[0]} is {url[1]}, but the local stack serves {served or 'no API URL'}"
        )
    if key[1] not in {status.get("PUBLISHABLE_KEY"), status.get("ANON_KEY")}:
        failures.append(
            f"{LOCAL_FILE} {key[0]} is not the local stack's publishable key"
        )
    return failures + _reached(
        url, url, url[1].rstrip("/") + "/rest/v1/", {"apikey": key[1]}, fetch
    )


def appwrite_failures(
    leaves: dict[tuple[str, ...], tuple[str, object]], fetch: Fetch
) -> list[str]:
    endpoint = find_leaf(leaves, {"appwrite", "endpoint"}, {"appwrite", "url"})
    project = find_leaf(leaves, {"appwrite", "project", "id"}, {"appwrite", "project"})
    if endpoint is None or project is None:
        return [
            f"{LOCAL_FILE} has no Appwrite {what} (a key path with the words appwrite and {words})"
            for what, words, leaf in (
                ("endpoint", "endpoint", endpoint),
                ("project ID", "project", project),
            )
            if leaf is None
        ]
    root = endpoint[1].rstrip("/")
    health = _reached(endpoint, endpoint, f"{root}/health/version", {}, fetch)
    return health or _reached(
        endpoint,
        project,
        f"{root}/locale/codes",
        {"X-Appwrite-Project": project[1]},
        fetch,
    )


def smoke_failures(
    root: Path, names: list[str], status_text: str | None, fetch: Fetch
) -> list[str]:
    try:
        data = json.loads((root / LOCAL_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"{LOCAL_FILE} cannot be read: {error}"]
    leaves = flatten_json(data) if isinstance(data, dict) else {}
    failures: list[str] = []
    backends = project_backends(names)
    if "Supabase" in backends:
        try:
            status = json.loads(status_text or "")
        except ValueError:
            status = None
        if not isinstance(status, dict):
            failures.append(
                "pass the output of `supabase status -o json` with --supabase-status"
            )
        else:
            failures.extend(supabase_failures(leaves, status, fetch))
    if "Appwrite" in backends:
        failures.extend(appwrite_failures(leaves, fetch))
    if not backends:
        failures.append("the project tracks no Supabase or Appwrite config")
    return failures


def smoke_command(root: Path, status_file: str | None) -> int:
    from whole_project import listed_names

    text = None
    if status_file == "-":
        text = sys.stdin.read()
    elif status_file:
        text = Path(status_file).read_text(encoding="utf-8")
    failures = smoke_failures(root, listed_names(root), text, fetch_status)
    for failure in failures:
        print(f"Local stack smoke: {failure}")
    if not failures:
        print(f"Local stack smoke: passed with {LOCAL_FILE}.")
    return 1 if failures else 0
