"""Detect GitHub vs GitLab and provide GitLab remote, MR URL, and glab primitives."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path
from time import sleep
from typing import TYPE_CHECKING, cast
from urllib.parse import quote, urlparse

from gate_config import JsonValue
from project_files import is_gitlab_ci

if TYPE_CHECKING:
    from shipping import ShippingError

SEGMENT = re.compile(r"^[A-Za-z0-9_.-]+$")
SCP_REMOTE = re.compile(r"^[^@\s/:]+@([^:\s/]+):(.+)$")
GITLAB_MR_URL = re.compile(
    r"^https://([^/\s?#]+)/(.+?)/-/merge_requests/([1-9][0-9]*)/?$"
)
GITLAB_SSH_PREFIX = re.compile(
    r"^(?:ssh://)?[^@\s/:]+@(?:gitlab\.[^:/\s]+|[^:/\s]+\.gitlab\.[^:/\s]+)[:/]",
    re.IGNORECASE,
)
RATE_LIMITED = re.compile(r"\brate limited\b|\(HTTP 429\)")
RETRY_AFTER = re.compile(r"retry after ((?:\d+(?:\.\d+)?(?:ms|h|m|s))+)")
DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")
DURATION_SECONDS = {"h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
READ_TRIES = 5
READ_WAIT_SECONDS = 300.0
READ_BACKOFF_SECONDS = 10.0
_GIVEN_UP: list[str] = []
NO_TOKEN = "No token found"
_SIGNED_OUT: dict[tuple[str, str | None], str] = {}


def valid_project_path(raw: str) -> str | None:
    """Validate an owner/repo or group/subgroup/project path without .git."""
    cleaned = raw.strip("/").removesuffix(".git")
    parts: list[str] = cleaned.split("/") if cleaned else []
    if len(parts) < 2:
        return None
    if any(
        part in {"", ".", "..", "-"} or not SEGMENT.fullmatch(part) for part in parts
    ):
        return None
    return "/".join(parts)


def parse_remote_url(remote_url: str) -> tuple[str, str, str] | None:
    """Return (scheme, lowercase host, project path) for a Git remote."""
    value = remote_url.strip()
    if not value:
        return None
    if match := SCP_REMOTE.fullmatch(value):
        scheme, host, raw_path = "ssh", match.group(1).lower(), match.group(2)
    else:
        parsed = urlparse(value)
        if (
            parsed.scheme not in {"https", "ssh", "http", "git"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
        ):
            return None
        scheme = parsed.scheme
        hostname = parsed.hostname.lower()
        default_port = 443 if scheme == "https" else 80 if scheme == "http" else None
        host = (
            f"{hostname}:{parsed.port}"
            if scheme in {"https", "http"}
            and parsed.port is not None
            and parsed.port != default_port
            else hostname
        )
        raw_path = parsed.path
    project = valid_project_path(raw_path)
    return (scheme, host, project) if project is not None else None


def is_github_host(host: str) -> bool:
    """Whether a hostname or SSH alias clearly identifies GitHub."""
    lower = host.lower().split(":", 1)[0]
    return (
        lower == "github.com"
        or lower.endswith(".github.com")
        or lower.startswith(("github.", "github-"))
    )


def is_gitlab_host(host: str) -> bool:
    """Whether a hostname clearly identifies GitLab SaaS or a GitLab host."""
    lower = host.lower().split(":", 1)[0]
    return lower == "gitlab.com" or lower.startswith("gitlab.") or ".gitlab." in lower


def is_gitlab_only() -> bool:
    return is_gitlab_ci() and os.environ.get("GITHUB_ACTIONS") != "true"


def is_ci_host(host: str) -> bool:
    """Whether a remote's host is the forge of this CI run: GitHub on GitHub Actions, else the GitLab host that the run names, a self-hosted one too."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return is_github_host(host)
    server = os.environ.get("CI_SERVER_HOST", "").lower()
    return is_gitlab_ci() and host.lower().split(":", 1)[0] == server


def ci_job_repository(root: Path, workspace_var: str, repo_var: str) -> bool:
    """Whether root belongs to the CI job's checked-out project."""
    workspace = os.environ.get(workspace_var, "")
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not workspace or not top:
        return False
    top_path, base = Path(top).resolve(), Path(workspace).resolve()
    if top_path == base:
        return True
    name = os.environ.get(repo_var, "").lower()
    origin = (
        subprocess.run(
            ["git", "config", "--get", "remote.origin.url"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        .stdout.strip()
        .lower()
    )
    return bool(
        name
        and base in top_path.parents
        and origin.removesuffix(".git").endswith(("/" + name, ":" + name))
    )


def require_ci_checkout(
    root: Path, sha_var: str, workspace_var: str, repo_var: str, fix_hint: str
) -> None:
    sha = os.environ.get(sha_var, "")
    if not sha or not ci_job_repository(root, workspace_var, repo_var):
        return
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if head != sha:
        raise ValueError(
            f"The checkout is at {head or 'no commit'}, not at {sha_var} {sha}, "
            f"so the check would judge another tree; {fix_hint}"
        )


def request_merge(root: Path) -> list[str]:
    """HEAD, its base tip and the request's head, when HEAD is the merge commit that a GitHub pull_request run or a GitLab merged-results pipeline checks out; else empty. Outside such a run a merge at a branch tip has the branch's own work as its first parent."""
    merged = os.environ.get("CI_MERGE_REQUEST_EVENT_TYPE") == "merged_result" or (
        os.environ.get("GITHUB_ACTIONS") == "true"
        and os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
    )
    if not merged:
        return []
    listed = subprocess.run(
        ["git", "rev-list", "--parents", "-n1", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    return listed if len(listed) == 3 else []


def request_base(root: Path, base: str | None) -> str | None:
    """The base tip that the request's merge commit holds, when the given base is an older commit of it: the event can name an old base, and GitLab names the fork point. Every other base stays as given (#1256)."""
    if not base or not (merge := request_merge(root)):
        return base
    head, tip, _ = merge
    named = "CI_COMMIT_SHA" if is_gitlab_only() else "GITHUB_SHA"
    given = subprocess.run(
        [
            "git",
            "rev-parse",
            "-q",
            "--verify",
            "--end-of-options",
            base + "^{commit}",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if os.environ.get(named) != head or given in ("", tip):
        return base
    older = subprocess.run(
        ["git", "merge-base", "--is-ancestor", given, tip],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if older.returncode:
        return base
    print(
        f"Request base {given[:12]} is older than the base tip {tip[:12]} in the "
        "merge commit that this run checks; checking changes since that tip.",
        file=sys.stderr,
    )
    return tip


def remote_origin_url(root: Path, env: dict[str, str] | None = None) -> str:
    if env is not None:
        from worktree_guard import guarded_run

        code, url, _ = guarded_run(
            ["git", "config", "--get", "remote.origin.url"], root, env
        )
        return url.strip() if code == 0 else ""
    done = subprocess.run(
        ["git", "config", "--get", "remote.origin.url"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def _has_github_workflows(root: Path) -> bool:
    folder = root / ".github/workflows"
    return folder.is_dir() and any(
        path.is_file() and path.suffix in {".yml", ".yaml"} for path in folder.glob("*")
    )


def configured_forge(root: Path) -> str | None:
    """Return explicit shipping.forge ('github' or 'gitlab') from hard-eng.gates.json if set."""
    gates = root / "hard-eng.gates.json"
    if not gates.is_file():
        return None
    try:
        data = json.loads(gates.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    shipping = data.get("shipping") if isinstance(data, dict) else None
    forge = shipping.get("forge") if isinstance(shipping, dict) else None
    return forge if forge in {"github", "gitlab"} else None


def verify_forge_match(root: Path, pr_url: str) -> bool:
    """Return True for a GitLab MR URL, raising if shipping.forge contradicts the URL."""
    from shipping import ShippingError

    gitlab = is_gitlab_mr_url(pr_url)
    explicit = configured_forge(root)
    if gitlab and explicit == "github":
        raise ShippingError("shipping policy sets forge=github for a GitLab MR URL")
    if not gitlab and explicit == "gitlab":
        raise ShippingError("shipping policy sets forge=gitlab for a non-GitLab URL")
    return gitlab


def repo_root_for(cwd: Path) -> Path:
    """Return the Git worktree top-level directory for cwd, falling back to cwd."""
    done = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    top = done.stdout.strip()
    return Path(top) if done.returncode == 0 and top else cwd


def detect_forge(root: Path, env: dict[str, str] | None = None) -> str:
    """Return 'gitlab' only when GitLab signals apply; default to 'github'."""
    if explicit := configured_forge(root):
        return explicit
    parsed = parse_remote_url(remote_origin_url(root, env))
    if parsed is not None:
        _, host, _ = parsed
        if is_github_host(host):
            return "github"
        if is_gitlab_host(host):
            return "gitlab"
    if is_gitlab_ci() and os.environ.get("GITHUB_ACTIONS") != "true":
        return "gitlab"
    if (
        parsed is not None
        and (root / ".gitlab-ci.yml").is_file()
        and not _has_github_workflows(root)
    ):
        return "gitlab"
    return "github"


def request_word(root: Path) -> str:
    return "merge request" if detect_forge(root) == "gitlab" else "pull request"


def parse_gitlab_mr_url(url: str) -> tuple[str, str, int] | None:
    """Return (host, project_path, iid) for an https GitLab merge request URL."""
    match = GITLAB_MR_URL.fullmatch(url.strip())
    if match is None:
        return None
    host = match.group(1).lower().removesuffix(":443")
    if is_github_host(host):
        return None
    project = valid_project_path(match.group(2))
    if project is None:
        return None
    return host, project, int(match.group(3))


def is_gitlab_mr_url(url: str) -> bool:
    return parse_gitlab_mr_url(url) is not None


def gitlab_origin(remote_url: str) -> tuple[str, str]:
    """Return (host, lowercase project_path) for a GitLab origin remote."""
    from shipping import ShippingError

    parsed = parse_remote_url(remote_url)
    if parsed is None or is_github_host(parsed[1]):
        raise ShippingError("origin must be a GitLab remote")
    return parsed[1], parsed[2].lower()


def pr_address(root: Path, pr: str) -> str:
    """The URL of a PR or MR given by URL or by its number on origin."""
    if not pr.isdecimal():
        return pr
    from shipping import git, origin_repository

    remote = git(root, "remote", "get-url", "origin").strip()
    host = (parse_remote_url(remote) or ("", "", ""))[1]
    forge = configured_forge(root)
    if forge is None and (is_github_host(host) or is_gitlab_host(host)):
        forge = "gitlab" if is_gitlab_host(host) else "github"
    if (forge or detect_forge(root)) == "gitlab":
        host, project = gitlab_origin(remote)
        return f"https://{host}/{project}/-/merge_requests/{pr}"

    return f"https://github.com/{origin_repository(remote)}/pull/{pr}"


def project_api_path(project: str) -> str:
    return quote(project, safe="")


def glab_host_env(hostname: str | None) -> dict[str, str] | None:
    if not hostname:
        return None
    value = f"https://{hostname}" if ":" in hostname else hostname
    return os.environ | {"GITLAB_HOST": value}


def glab_repo_arg(host: str, project: str) -> str:
    return project if ":" in host else f"{host}/{project}"


def glab_host_args(hostname: str | None) -> list[str]:
    return ["--hostname", hostname] if hostname and ":" not in hostname else []


def signed_out(root: Path, hostname: str | None) -> str:
    """After a failed glab call: a hint when glab has no token for the host, from one `glab auth status` per project and host."""
    key = (str(root), hostname)
    if key not in _SIGNED_OUT:
        try:
            status = subprocess.run(
                ["glab", "auth", "status", *glab_host_args(hostname)],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=60,
                env=glab_host_env(hostname),
                check=False,
            ).stderr
        except (OSError, subprocess.SubprocessError):
            status = ""
        _SIGNED_OUT[key] = (
            f". glab is signed out of {hostname or 'this GitLab host'}: set GITLAB_TOKEN to an access token for it"
            if NO_TOKEN in status
            else ""
        )
    return _SIGNED_OUT[key]


def glab_failure(root: Path, hostname: str | None, message: str) -> ShippingError:
    """A failed glab call; a rate limit gets the sign-in hint only once its reads give up, so a read that waits and then passes runs no status check."""
    from shipping import ShippingError

    hint = "" if RATE_LIMITED.search(message) else signed_out(root, hostname)
    return ShippingError(message + hint)


def glab(
    root: Path, *args: str, hostname: str | None = None, timeout: float = 30.0
) -> str:
    from shipping import ShippingError, _run

    try:
        return _run(root, "glab", args, timeout, env=glab_host_env(hostname))
    except ShippingError as error:
        raise glab_failure(root, hostname, str(error)) from error


def rate_limit_wait(message: str, tries: int) -> float | None:
    """Seconds to wait before a refused read runs again: the time glab names, else a backoff; None when the refusal is no rate limit."""
    if not RATE_LIMITED.search(message):
        return None
    if found := RETRY_AFTER.search(message):
        parts = DURATION_PART.findall(found[1])
        return max(1.0, sum(float(n) * DURATION_SECONDS[unit] for n, unit in parts))
    return READ_BACKOFF_SECONDS * 2 ** (tries - 1)


def glab_read[T](read: Callable[[], T], root: Path, hostname: str | None) -> T:
    """Run one GitLab read; a rate limit waits and reads again, at most READ_TRIES tries and READ_WAIT_SECONDS of waiting. Once one read gives up, every later refusal of the process fails with its error."""
    from shipping import ShippingError

    tries, waited = 0, 0.0
    while True:
        tries += 1
        try:
            return read()
        except ShippingError as error:
            wait = rate_limit_wait(str(error), tries)
            if wait is None:
                raise
            if _GIVEN_UP:
                raise ShippingError(_GIVEN_UP[0]) from error
            if tries >= READ_TRIES or waited + wait > READ_WAIT_SECONDS:
                _GIVEN_UP.append(
                    f"{error}; waited {waited:g} seconds over {tries} tries"
                    + signed_out(root, hostname)
                )
                raise ShippingError(_GIVEN_UP[0]) from error
            sleep(wait)
            waited += wait


def glab_api(
    root: Path,
    endpoint: str,
    *,
    hostname: str | None = None,
    paginate: bool = False,
    extra: tuple[str, ...] = (),
) -> str:
    args = [
        "api",
        *glab_host_args(hostname),
        *(["--paginate"] if paginate else []),
        *extra,
        endpoint,
    ]
    return glab_read(lambda: glab(root, *args, hostname=hostname), root, hostname)


def parse_paginated_json(text: str, description: str) -> list[dict[str, JsonValue]]:
    """Parse JSON array, concatenated arrays ([...][...]), or NDJSON objects into a list of dicts."""
    from shipping import ShippingError

    decoder = json.JSONDecoder()
    items: list[dict[str, JsonValue]] = []
    pos, length = 0, len(text)
    while pos < length:
        while pos < length and text[pos].isspace():
            pos += 1
        if pos >= length:
            break
        try:
            value, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError as error:
            raise ShippingError(f"{description} returned invalid JSON") from error
        pos = end
        if isinstance(value, list):
            if any(not isinstance(item, dict) for item in value):
                raise ShippingError(f"{description} must return a list of objects")
            items.extend(cast(list[dict[str, JsonValue]], value))
        elif isinstance(value, dict):
            items.append(cast(dict[str, JsonValue], value))
        else:
            raise ShippingError(f"{description} must return a list of objects")
    return items


def _ci_api_candidates() -> tuple[str, list[dict[str, str]]] | None:
    base = os.environ.get("CI_API_V4_URL", "").rstrip("/")
    if not base.startswith("https://"):
        return None
    headers_list: list[dict[str, str]] = []
    if token := os.environ.get("GITLAB_TOKEN"):
        headers_list.append({"PRIVATE-TOKEN": token})
    if token := os.environ.get("CI_JOB_TOKEN"):
        headers_list.append({"JOB-TOKEN": token})
    return (base, headers_list) if headers_list else None


def _ci_api_bytes_request(
    url: str, headers: dict[str, str], description: str
) -> tuple[bytes, str]:
    import http.client

    import https_open
    from shipping import ShippingError

    req = urllib.request.Request(url, headers=headers)
    try:
        with https_open.open_https(req, timeout=30) as resp:
            body = resp.read()
            next_page = (resp.headers.get("X-Next-Page") or "").strip()
            return body, next_page
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise ShippingError(
            f"{description} failed via GitLab CI API: {error}"
        ) from error


def _ci_api_bytes_with_fallback(
    url: str, candidates: list[dict[str, str]], description: str
) -> tuple[bytes, str]:
    from shipping import ShippingError

    last_error: ShippingError | None = None
    for headers in candidates:
        try:
            return _ci_api_bytes_request(url, headers, description)
        except ShippingError as error:
            last_error = error
    assert last_error is not None
    raise last_error


def _ci_api_request_with_fallback(
    url: str, candidates: list[dict[str, str]], description: str
) -> tuple[str, str]:
    body, next_page = _ci_api_bytes_with_fallback(url, candidates, description)
    return body.decode("utf-8"), next_page


def gitlab_ci_api_bytes(endpoint: str, description: str) -> bytes | None:
    """Fetch binary bytes directly via CI_API_V4_URL + GITLAB_TOKEN/CI_JOB_TOKEN when configured."""
    cfg = _ci_api_candidates()
    if cfg is None:
        return None
    base, candidates = cfg
    body, _ = _ci_api_bytes_with_fallback(
        f"{base}/{endpoint.lstrip('/')}", candidates, description
    )
    return body


def gitlab_ci_api_json(endpoint: str, description: str) -> JsonValue | None:
    """Fetch a JSON endpoint directly via CI_API_V4_URL + GITLAB_TOKEN/CI_JOB_TOKEN when configured."""
    from shipping import _json

    cfg = _ci_api_candidates()
    if cfg is None:
        return None
    base, candidates = cfg
    body, _ = _ci_api_request_with_fallback(
        f"{base}/{endpoint.lstrip('/')}", candidates, description
    )
    return _json(body, description)


def _ci_api_items(endpoint: str, description: str) -> list[dict[str, JsonValue]] | None:
    cfg = _ci_api_candidates()
    if cfg is None:
        return None
    base, candidates = cfg
    items: list[dict[str, JsonValue]] = []
    page = "1"
    sep = "&" if "?" in endpoint else "?"
    while True:
        url = f"{base}/{endpoint.lstrip('/')}{sep}page={page}"
        body, next_page = _ci_api_request_with_fallback(url, candidates, description)
        items.extend(parse_paginated_json(body, description))
        if not next_page.isdigit() or next_page == page:
            break
        page = next_page
    return items


def glab_api_json(
    root: Path,
    endpoint: str,
    description: str,
    *,
    hostname: str | None = None,
    paginate: bool = False,
) -> JsonValue:
    from shipping import _json

    if (
        is_gitlab_ci()
        and shutil.which("glab") is None
        and (direct := gitlab_ci_api_json(endpoint, description)) is not None
    ):
        return direct
    return _json(
        glab_api(root, endpoint, hostname=hostname, paginate=paginate), description
    )


def gitlab_mr(root: Path, host: str, project: str, iid: int) -> JsonValue:
    """One read of a merge request alone."""
    endpoint = f"projects/{project_api_path(project)}/merge_requests/{iid}"
    return glab_api_json(root, endpoint, "MR query", hostname=host)


def glab_api_items(
    root: Path,
    endpoint: str,
    description: str,
    *,
    hostname: str | None = None,
) -> list[dict[str, JsonValue]]:
    if (
        is_gitlab_ci()
        and shutil.which("glab") is None
        and (direct := _ci_api_items(endpoint, description)) is not None
    ):
        return direct
    text = glab_api(
        root,
        endpoint,
        hostname=hostname,
        paginate=True,
        extra=("--output", "ndjson"),
    )
    return parse_paginated_json(text, description)


def release_branch(root: Path, env: dict[str, str] | None = None) -> str:
    """The remote's default branch as this clone's origin/HEAD file records it, else as CI records it, since a CI checkout has no origin/HEAD, else as git reads it from a reftable clone, which keeps no such file; no network call."""
    if name := seen_default(root):
        return name
    try:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        name = event["repository"]["default_branch"]
    except (KeyError, OSError, TypeError, ValueError):
        if gitlab := os.environ.get("CI_DEFAULT_BRANCH", "") if is_gitlab_ci() else "":
            return gitlab
        if not reftable(root):
            return ""
        from plans import origin_default

        return origin_default(root, env)
    return name if isinstance(name, str) else ""


def reftable(root: Path) -> bool:
    try:
        return (common_folder(root) / "reftable").is_dir()
    except (OSError, IndexError):
        return False


def common_folder(root: Path) -> Path:
    from project_files import git_folder

    folder = git_folder(root)
    common = folder / "commondir"
    return folder / common.read_text().strip() if common.is_file() else folder


def seen_default(root: Path) -> str:
    """The branch that the clone's `refs/remotes/origin/HEAD` file names, read with no process start; empty when the file is missing."""
    mark = "ref: refs/remotes/origin/"
    try:
        head = (common_folder(root) / "refs/remotes/origin/HEAD").read_text().strip()
    except (OSError, IndexError):
        return ""
    return head.removeprefix(mark) if head.startswith(mark) else ""
