"""Select PR attachments from declared, inspected visual comparison evidence."""

from __future__ import annotations

import fnmatch
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

if TYPE_CHECKING:
    from ui_proof import Change, Described

BEFORE_AFTER_LABEL = re.compile(
    r"(?m)^[ \t]*(?:Before|After):[ \t]*(?:\r?\n(?:[ \t]*\r?\n)*[ \t]*)?(?:!?\[[^\]\r\n]*\]\(|<?https?://|/uploads/|/-/project/)"
)
UI_APPEARANCE_UNCHANGED = re.compile(
    r"^UI appearance: unchanged(?:[ \t]*—[ \t]*(.*))?$", re.MULTILINE
)

_ASSET_URL = r"https://github\.com/user-attachments/assets/[^)\s?#]+"
_BEFORE = re.compile(
    rf"^\s*Before:\s*!\[[^\]\r\n]*\]\(({_ASSET_URL})\)\s*$",
    re.MULTILINE,
)
_AFTER = re.compile(
    rf"^\s*After:\s*!\[[^\]\r\n]*\]\(({_ASSET_URL})\)\s*$",
    re.MULTILINE,
)
_RAW_BEFORE = re.compile(
    rf"^[ \t]*Before:[ \t]*\r?\n(?:[ \t]*\r?\n)*[ \t]*({_ASSET_URL})[ \t]*\r?$",
    re.MULTILINE,
)
_RAW_AFTER = re.compile(
    rf"^[ \t]*After:[ \t]*\r?\n(?:[ \t]*\r?\n)*[ \t]*({_ASSET_URL})[ \t]*\r?$",
    re.MULTILINE,
)


_LOCAL_LINK = r"(?!https?://|/uploads/|/-/project/)[^)\s?#]+"
_LOCAL_BEFORE = re.compile(
    rf"^\s*Before:\s*!\[[^\]\r\n]*\]\(({_LOCAL_LINK})\)\s*$", re.MULTILINE
)
_LOCAL_AFTER = re.compile(
    rf"^\s*After:\s*!\[[^\]\r\n]*\]\(({_LOCAL_LINK})\)\s*$", re.MULTILINE
)

_GL_UPLOAD_ABS = r"https://[^/\s?#]+/(?:[^)\s?#]+/)?(?:-/project/\d+/)?uploads/[0-9a-f]{32}/[^)\s?#]+"
_GL_UPLOAD_REL = r"/(?:-/project/\d+/)?uploads/[0-9a-f]{32}/[^)\s?#]+"
_GL_UPLOAD_URL = rf"(?:{_GL_UPLOAD_ABS}|{_GL_UPLOAD_REL})"
_GL_BEFORE = re.compile(
    rf"^\s*Before:\s*!\[[^\]\r\n]*\]\(({_GL_UPLOAD_URL})\)\s*$",
    re.MULTILINE,
)
_GL_AFTER = re.compile(
    rf"^\s*After:\s*!\[[^\]\r\n]*\]\(({_GL_UPLOAD_URL})\)\s*$",
    re.MULTILINE,
)
_GL_RAW_BEFORE = re.compile(
    rf"^[ \t]*Before:[ \t]*\r?\n(?:[ \t]*\r?\n)*[ \t]*({_GL_UPLOAD_URL})[ \t]*\r?$",
    re.MULTILINE,
)
_GL_RAW_AFTER = re.compile(
    rf"^[ \t]*After:[ \t]*\r?\n(?:[ \t]*\r?\n)*[ \t]*({_GL_UPLOAD_URL})[ \t]*\r?$",
    re.MULTILINE,
)


def _resolve_gitlab_urls(
    urls: list[str], gitlab_host: str, gitlab_project: str | None
) -> list[str]:
    host = gitlab_host.lower().removesuffix(":443")
    resolved: list[str] = []
    for url in urls:
        if url.startswith("/-/project/"):
            resolved.append(f"https://{host}{url}")
        elif url.startswith("/uploads/"):
            proj = f"/{gitlab_project.strip('/')}" if gitlab_project else ""
            resolved.append(f"https://{host}{proj}{url}")
        elif url.lower().startswith("https://"):
            parsed = urlparse(url)
            url_host = parsed.netloc.lower().removesuffix(":443")
            if url_host == host:
                resolved.append(f"https://{host}{parsed.path}")
    return resolved


def local_picture_links(body: str) -> list[str]:
    return _LOCAL_BEFORE.findall(body) + _LOCAL_AFTER.findall(body)


def _local_pictures(body: str, folder: Path | None) -> tuple[list[str], list[str]]:
    """The labelled local picture paths of a body that is not sent yet, read from the folder of the body file; ValueError names the first file that does not exist."""
    if folder is None:
        return [], []
    found: list[list[str]] = []
    for pattern in (_LOCAL_BEFORE, _LOCAL_AFTER):
        paths = [str(folder / link) for link in pattern.findall(body)]
        missing = next((path for path in paths if not Path(path).is_file()), None)
        if missing is not None:
            raise ValueError(f"The picture file {missing} in the body does not exist")
        found.append(paths)
    return found[0], found[1]


def _picture_fault(before: list[str], after: list[str], urls: list[str]) -> str:
    if not before:
        return "the body has no `Before:` picture"
    if len(before) != len(after):
        return f"the Before and After pictures differ in number ({len(before)} and {len(after)})"
    if len(set(urls)) != len(urls):
        return "the body repeats a picture link"
    return ""


def attachment_urls(
    body: str,
    paths: list[str],
    patterns: list[str],
    *,
    gitlab_host: str | None = None,
    gitlab_project: str | None = None,
    gitlab: tuple[str, str | None] | None = None,
    local: Path | None = None,
) -> list[str]:
    if gitlab is not None:
        gitlab_host, gitlab_project = gitlab
    if not any(
        fnmatch.fnmatchcase(path, pattern) for path in paths for pattern in patterns
    ):
        return []
    unchanged = UI_APPEARANCE_UNCHANGED.findall(body)
    if unchanged:
        if (
            len(unchanged) != 1
            or not unchanged[0].strip()
            or BEFORE_AFTER_LABEL.search(body)
        ):
            raise ValueError(
                "Unchanged UI requires one comparison note and no Before/After attachments"
            )
        return []
    own_before, own_after = _local_pictures(body, local)
    if gitlab_host is not None:
        before = _resolve_gitlab_urls(
            _GL_BEFORE.findall(body) + _GL_RAW_BEFORE.findall(body),
            gitlab_host,
            gitlab_project,
        )
        after = _resolve_gitlab_urls(
            _GL_AFTER.findall(body) + _GL_RAW_AFTER.findall(body),
            gitlab_host,
            gitlab_project,
        )
    else:
        before = _BEFORE.findall(body) + _RAW_BEFORE.findall(body)
        after = _AFTER.findall(body) + _RAW_AFTER.findall(body)
    before += own_before
    after += own_after
    urls = before + after
    fault = _picture_fault(before, after, urls)
    if fault:
        upload_hint = (
            "Before the MR exists, a local picture path after each label counts for `pr-text --body-file`, but `glab mr create` does not upload it. "
            "Upload with GitLab MR attachments or `glab api -X POST projects/:id/uploads --form file=@<path>` "
            "and place the returned `/uploads/...` links under `Before:`/`After:` with "
            "`glab mr update <iid> --description-file <body.md>` (`glab mr update --attach` appends unlabelled links at the end) "
            if gitlab_host is not None
            else "Before the PR exists, put a local picture path after each label in the body file; it counts for `pr-text --body-file`, "
            "and for `gh pr create` when the command names the same file with `--attach`. "
            "Once the PR exists, upload with `gh pr edit <url> --body-file <body.md> --attach <before> --attach <after>` "
        )
        raise ValueError(
            "UI changes require distinct Before and After attachments or an explained unchanged appearance: "
            f"{fault}. "
            "The body needs a `Before:` line and an `After:` line, each followed by its image or video "
            "(a local path in the body file before `--attach`, or an uploaded asset). "
            "An `--attach` with no labelled local reference appends unlabelled images that do not count. "
            "`look` judges every `After:` image; put an extra picture under an `Evidence:` line, which no pair counts. "
            + upload_hint
            + "(he-ship checks: UI evidence in the PR)"
        )
    return urls


def after_attachment_count(
    body: str, gitlab: tuple[str, str | None] | None = None, local: Path | None = None
) -> int:
    """Number of unique labelled After attachments in the body, even when Before is missing; a local path counts when `local` is set."""
    if gitlab is not None:
        urls = _resolve_gitlab_urls(
            _GL_AFTER.findall(body) + _GL_RAW_AFTER.findall(body),
            gitlab[0],
            gitlab[1],
        )
    else:
        urls = _AFTER.findall(body) + _RAW_AFTER.findall(body)
    if local is not None:
        urls += [str(local / link) for link in _LOCAL_AFTER.findall(body)]
    return len(dict.fromkeys(urls))


def motion_problem(root: Path, changes: Sequence[Change], videos: int) -> str | None:
    """A UI change that adds a drag, swipe or animation needs an After video, since stills cannot show it move."""
    if videos:
        return None
    from ui_drag import motion_files

    moving = motion_files((c.path, c.patch) for c in changes)
    if moving:
        from gate_config import generated_sources

        skipped = generated_sources(root, moving)
        moving = [name for name in moving if name not in skipped]
    if not moving:
        return None
    return (
        f"{', '.join(moving)} add a drag, swipe or animation, and stills cannot show it; "
        "add a `Before:` and `After:` pair whose After is a video of it moving "
        "(the test runner's video of the journey, on the deployed test site)"
    )


def later_base_commits(
    root: Path, merged: str, base_ref: str, head: str, digests: set[str]
) -> tuple[list[str], list[str]]:
    """The commits of the capture and look records of the After images (by digest) that delivered also judges."""
    from delivered_wait import later_base_problem
    from look_records import on_branch, record_heads
    from ui_proof import browser_record_files
    from update import COMMIT_ID

    taken = {
        str(record.get("commit"))
        for _, record in browser_record_files(root)
        if record.get("sha256") in digests
    }
    judged: list[str] = []
    refused: list[str] = []
    for commit in sorted(
        name
        for name in taken | record_heads(root, digests)
        if COMMIT_ID.fullmatch(name)
    ):
        if commit in (merged, head) or on_branch(root, commit, merged):
            continue
        if problem := later_base_problem(root, merged, commit, base_ref):
            refused.append(f"The capture at {commit[:12]} is not judged: {problem}.")
        else:
            judged.append(commit)
    return judged, refused


def kept_captures(root: Path, head: str) -> Path | None:
    """The folder of the capture records that ready kept for this head, when ready kept any."""
    from challenge import store

    folder = store(root, head, "browser")
    return folder if folder.is_dir() else None


MERGE_ROUTE = (
    "A PR that was merged outside ship has more routes: in a clean checkout of the base branch at its merge commit ({commit}), "
    "or at a later commit that changed only test files, plans and Hard Eng files, take the After images again "
    "(`browser capture` for a web screen, native screenshots for a native one), then run "
    "`{look_cmd}`; put those After images and the `Look review:` block in the PR body, replace any Before image of the body that is gone with a capture of the base branch from before the merge, then run delivered again. "
    "When the screen has findings in parts that the PR did not change, fix the screen on the base branch through a normal PR; "
    "then in a clean checkout of the base branch at or after that fix, run `browser capture` and `{look_cmd}`, "
    "put the After images and the `Look review:` block in the merged PR's body, and run delivered again. "
    "{closing}"
)


def has_pr_plan(
    root: Path, plan: Path | None, files: Sequence[Mapping[str, object]]
) -> bool:
    """Whether this PR changes `plan`, the plan in the checkout that ship already validated."""
    if plan is None:
        return False
    rel = plan.resolve().relative_to(root.resolve()).as_posix()
    return rel in {
        str(item["filename"]) for item in files if item.get("status") != "removed"
    }


def merge_route(commit: str, has_plan: bool) -> str:
    """The delivered fallback instructions: include `--plan` only when the PR changed its plan."""
    look_cmd = (
        "look --plan <plan file> <After images>" if has_plan else "look <After images>"
    )
    closing = (
        "A counted design finding or a new measure finding still refuses."
        if has_plan
        else "Delivered then judges the whole screen at that later commit, and a finding there still refuses."
    )
    return MERGE_ROUTE.format(commit=commit[:12], look_cmd=look_cmd, closing=closing)


def merged_problem(
    root: Path,
    pull: Described,
    merged: str,
    problem: str,
    judged_at: Callable[[str], str | None],
    after_urls: list[str],
    plan: Path | None,
    files: Sequence[Mapping[str, object]],
    downloaded: dict[str, bytes] | None = None,
) -> str | None:
    """What a merged PR lacks when its head cannot be judged: None when the same screen evidence passes at the merge commit, or at a later base commit; else the head's problem, the route and what each commit lacked."""
    from ui_proof import _download_all, sha256

    notes: list[str] = []
    at_merge = judged_at(merged)
    if at_merge is None:
        return None
    if at_merge != problem:
        notes.append(f"At the merge commit: {at_merge}")
    try:
        digests = {sha256(data) for data in _download_all(root, after_urls, downloaded)}
    except ValueError:
        digests = set()
    later, refused = later_base_commits(
        root, merged, pull.base_ref, pull.head_sha, digests
    )
    for commit in later:
        at_later = judged_at(commit)
        if at_later is None:
            return None
        notes.append(f"At the later base commit ({commit[:12]}): {at_later}")
    route = merge_route(merged, has_pr_plan(root, plan, files))
    return " ".join([f"{problem}. {route}", *notes, *refused])


def keep_captures(
    root: Path,
    pull: Described,
    digests: set[str],
    visible: list[str],
    plan_text: str,
) -> None:
    """Keep the capture records that ready judged for this head where every checkout of the repository finds them: every width of each capture set of an After image or of an image of the look record whose block the body holds, every capture set of the same screens, which holds the base capture of old findings, and both sets of each unchanged pair when a visible change judged it. Nothing is written when no capture record was judged."""
    from challenge import store
    from look import block_text, listed_images
    from look_records import records_for
    from ui_proof import (
        UNCHANGED_LINE,
        _stem,
        browser_record_files,
        reference_section,
    )
    from ui_regress import retain_comparison_screen

    if digests:
        text = pull.body.replace("\r\n", "\n")
        digests |= {
            str(item["sha256"])
            for record in records_for(root, pull.head_sha)
            if block_text(record) in text
            for item in listed_images(record)
        }
    items = browser_record_files(root)
    stems = {_stem(record) for _, record in items if record["sha256"] in digests}
    after = [record for _, record in items if _stem(record) in stems]
    stems |= {
        _stem(record)
        for _, record in items
        if any(retain_comparison_screen(record, judged) for judged in after)
    }
    if visible and UNCHANGED_LINE.match(reference := reference_section(plan_text)):
        from ui_unchanged import pair_stems, unchanged_pairs

        for pair in unchanged_pairs(reference):
            stems |= set(pair_stems(root, pair)[0])
    folder = store(root, pull.head_sha, "browser")
    if folder.is_dir():
        shutil.rmtree(folder)
    if not stems:
        return
    folder.mkdir(parents=True)
    for path, record in items:
        if _stem(record) in stems:
            shutil.copy2(path, folder / path.name)
