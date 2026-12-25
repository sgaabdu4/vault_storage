"""The `Controls:` line of a visible-change plan: each control names the shared part it reuses, or a new part with a mockup that `look` has opened."""

import os
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from plan_parent import outside_code, without_code

MOCKUP_OPEN = " — mockup !["
_SKIP = object()
_CHECK_GIT = object()
SKIP_IGNORE: list[bool] = []


def plain_word(text: str) -> bool:
    return bool(text) and "`" not in text and "".join(text.split()) == text


def reused_part(entry: str) -> str | None:
    head, found, rest = entry.partition(" — reuses `")
    part = rest[:-1]
    return part if head and found and rest.endswith("`") and plain_word(part) else None


def new_part(entry: str) -> tuple[bool, str | None]:
    """Whether the entry is a `— new` entry, and the mockup path it names, if any."""
    head, found, rest = entry.partition(" — new `")
    part, tick, tail = rest.partition("`")
    if not (head and found and tick and plain_word(part)):
        return False, None
    if not tail:
        return True, None
    inner = tail[len(MOCKUP_OPEN) :].removesuffix(")")
    alt, close, url = inner.partition("](")
    shaped = tail.startswith(MOCKUP_OPEN) and tail.endswith(")") and close
    clean = "]" not in alt and "\n" not in alt and ")" not in url
    named = bool(url) and not any(c.isspace() for c in url)
    return (True, url) if shaped and clean and named else (False, None)


def plan_root(plan: Path) -> Path | None:
    for folder in plan.resolve().parents:
        if (folder / ".git").exists():
            return folder
    return None


def look_folders(root: Path) -> list[Path]:
    """The `look` record folder of every worktree of the repository: a pre-push check runs in a fresh worktree of the pushing checkout."""
    import subprocess

    done = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if not done.stdout.strip():
        return []
    common = root / done.stdout.strip()
    return [common / "hard-eng/look", *common.glob("worktrees/*/hard-eng/look")]


def looked_hashes(root: Path, digest: str) -> bool | None:
    """Whether a `look` record of any worktree of this repository opened this image and leaves nothing counted against it: the newest record with a verdict decides. None when no record opened it."""
    import json

    opened = False
    newest: tuple[int, dict[str, object]] | None = None
    for folder in look_folders(root):
        for path in folder.glob("*.json"):
            try:
                record = json.loads(path.read_text())
                if not any(
                    i["sha256"] == digest and i["read"] is True
                    for i in record["images"]
                ):
                    continue
                opened = True
                if record.get("outcome") in ("clean", "findings"):
                    at = path.stat().st_mtime_ns
                    if newest is None or at > newest[0]:
                        newest = at, record
            except (OSError, ValueError, KeyError, TypeError):
                continue
    if newest is None:
        return True if opened else None
    if newest[1]["outcome"] == "clean":
        return True
    from look_records import failing_images

    failing = failing_images(newest[1])
    return failing is not None and digest not in failing


def look_fails(root: Path, digest: str) -> list[str] | None:
    """None when no `look` record opened the image; an empty list when one passes it; else the rules that a record fails it on."""
    import json

    from look_records import failing_images
    from plans import split_rule_line

    fails: list[str] | None = None
    for folder in look_folders(root):
        for path in folder.glob("*.json"):
            try:
                record = json.loads(path.read_text())
                images = record["images"]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if not any(
                i.get("sha256") == digest and i.get("read") is True for i in images
            ):
                continue
            failing = (
                set() if record.get("outcome") == "clean" else failing_images(record)
            )
            if failing is not None and digest not in failing:
                return []
            lines = [*record.get("rules", []), *record.get("reviewer_fails", [])]
            fails = [
                split_rule_line(line)[0]
                for line in lines
                if split_rule_line(line)[1] == "Fail"
            ] or ["an unnamed rule"]
    return fails


class WithoutIgnoreCheck:
    """Defer reused-part ignore checks during native validation so ship's tracked_problem runs first."""

    def __enter__(self) -> None:
        SKIP_IGNORE.append(True)

    def __exit__(self, *_: object) -> None:
        SKIP_IGNORE.pop()


def symlink_prefix(relative: Path, top: Path) -> str:
    """Stop at the first symlink component under `top`, so Git never sees a path beyond a symlink."""
    current = top
    parts: list[str] = []
    for part in relative.parts:
        current = current / part
        parts.append(part)
        if current.is_symlink():
            break
    return "/".join(parts)


def lexical_path(raw: Path, top: Path) -> Path | None:
    """The path relative to `top`, resolving a checkout-alias prefix without expanding symlinks inside `top`."""
    if raw.is_relative_to(top):
        return raw.relative_to(top)
    for parent in reversed(raw.parents):
        resolved = parent.resolve()
        if resolved.is_relative_to(top):
            return resolved.relative_to(top) / raw.relative_to(parent)
    return None


def relative_paths(path: str, root: Path) -> set[str]:
    """The lexical path (stopped at any symlink) and resolved target inside `root`, for Git ignore checks."""
    top = root.resolve()
    found: set[str] = set()
    resolved = (top / path).resolve()
    if resolved != top and resolved.is_relative_to(top):
        found.add(resolved.relative_to(top).as_posix())
    lexical = lexical_path(Path(os.path.normpath(top / path)), top)
    if lexical is not None and lexical.parts:
        found.add(symlink_prefix(lexical, top))
    return found


def clean_regular(held: str, name: str) -> bool:
    """Whether `name` is an unmodified tracked regular file in `held`, so neither it nor any parent is a symlink."""
    needle = f"\t{name}\0"
    at = held.find(needle)
    if at < 0:
        return False
    matched = False
    while at >= 0:
        start = held.rfind("\0", 0, at) + 1
        meta = held[start:at]
        if "\t" not in meta:
            if not (
                meta.startswith(("H 100644 ", "H 100755 ")) and meta.endswith(" 0")
            ):
                return False
            matched = True
        at = held.find(needle, at + 1)
    return matched


def in_listing(held: str, name: str, *, mode: str = "") -> bool:
    """Whether `name` is in a `listed_with_blobs` string without parsing every other path."""
    if not mode and (held.startswith(f"? {name}\0") or f"\0? {name}\0" in held):
        return True
    needle = f"\t{name}\0"
    at = held.find(needle)
    while at >= 0:
        start = held.rfind("\0", 0, at) + 1
        meta = held[start:at]
        if "\t" not in meta and (not mode or f" {mode} " in meta):
            return True
        at = held.find(needle, at + 1)
    return False


def under_gitlink(held: str, name: str) -> bool:
    parts = name.split("/")
    return any(
        in_listing(held, "/".join(parts[:index]), mode="160000")
        for index in range(1, len(parts))
    )


def fast_name(path: str, root: Path) -> str | None:
    """Repository-relative spelling of `path` using string normalization only, or None if it needs resolution."""
    if ".." in path.split("/"):
        return None
    if path.startswith("/"):
        norm = Path(os.path.normpath(path))
        if not norm.is_relative_to(root):
            return None
        return norm.relative_to(root).as_posix()
    return os.path.normpath(path)


def on_disk_case(name: str, top: Path) -> str:
    """The on-disk spelling of `name` under `top`, so a case-insensitive or Unicode-normalizing checkout matches Git's listing."""
    current = top
    parts: list[str] = []
    for part in name.split("/"):
        try:
            entries = os.listdir(current)
        except OSError:
            return name
        if part in entries:
            exact = part
        elif part.isascii():
            folded = part.casefold()
            exact = next(
                (
                    item
                    for item in entries
                    if item.isascii() and item.casefold() == folded
                ),
                part,
            )
        else:
            import unicodedata

            folded = unicodedata.normalize("NFC", part).casefold()
            exact = next(
                (
                    item
                    for item in entries
                    if unicodedata.normalize("NFC", item).casefold() == folded
                ),
                part,
            )
        parts.append(exact)
        current = current / exact
    return "/".join(parts)


def same_entry(first: Path, second: Path) -> bool:
    try:
        return os.path.samestat(os.lstat(first), os.lstat(second))
    except OSError:
        return False


def listed_or_gitlink(held: str, name: str, root: Path) -> bool:
    if in_listing(held, name) or under_gitlink(held, name):
        return True
    top = root.resolve()
    disk = on_disk_case(name, top)
    variants = {disk}
    if not disk.isascii():
        import unicodedata

        variants.add(unicodedata.normalize("NFC", disk))
        variants.add(unicodedata.normalize("NFD", disk))
    variants.discard(name)
    return any(
        same_entry(top / name, top / variant)
        and (in_listing(held, variant) or under_gitlink(held, variant))
        for variant in variants
    )


def ignore_state(root: Path) -> str | object:
    """Resolve once per Controls pass: skip, raw held listing string, or fallback to Git."""
    from generated_marks import (
        ONE_COMMIT,
        held_listing,
        pre_push_snapshot,
        repository_top,
    )

    if ONE_COMMIT in os.environ and pre_push_snapshot(repository_top(root)):
        return _SKIP
    held = held_listing(root)
    return _CHECK_GIT if held is None else held


def is_ignored(path: str, root: Path, state: str | object) -> bool:
    """Whether Git ignores `path` or its resolved target inside `root`, reusing any held listing."""
    if state is _SKIP:
        return False
    if isinstance(state, str):
        fast = (
            path
            if not path.startswith(("/", ".")) and "//" not in path and "/." not in path
            else fast_name(path, root)
        )
        if fast is not None and clean_regular(state, fast):
            return False
    names = relative_paths(path, root)
    if not names:
        return False
    if isinstance(state, str):
        return any(not listed_or_gitlink(state, name, root) for name in names)
    import subprocess

    ignored = subprocess.run(
        ["git", "check-ignore", "--", *sorted(names)],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return ignored.returncode == 0


def mockup_problem(
    entry: str,
    mockup: str,
    root: Path,
    get_state: Callable[[Path], str | object],
) -> str | None:
    image = root / mockup
    if (
        mockup.startswith(("http://", "https://"))
        or not image.is_file()
        or not image.resolve().is_relative_to(root.resolve())
    ):
        return f"Controls: the mockup in `{entry}` must be an image file in the repository, written as a path from the repository root, and `{mockup}` is not"
    import hashlib

    if is_ignored(mockup, root, get_state(root)):
        return f"Controls: the mockup `{mockup}` is ignored by Git; move it to a tracked path or remove the ignore rule"
    if os.environ.get("GITHUB_ACTIONS") or os.environ.get("GITLAB_CI") == "true":
        return None
    seen = looked_hashes(root, hashlib.sha256(image.read_bytes()).hexdigest())
    if seen is None:
        return f"Controls: the mockup `{mockup}` has no `look` record; run `python3 .hooks/hard-eng.py look {mockup}`"
    if not seen:
        return (
            f"Controls: the newest `look` record of the mockup `{mockup}` holds a "
            "counted item against it, or a Fail that names no image; fix the image or "
            "dispute the item, then run `python3 .hooks/hard-eng.py look "
            f"{mockup}` again"
        )
    return None


def is_tracked(part: str, root: Path) -> bool:
    import subprocess

    listed = subprocess.run(
        ["git", "ls-files", "--error-unmatch", "--", part],
        cwd=root,
        capture_output=True,
        check=False,
    )
    return listed.returncode == 0


def has_symlink(part: str, root: Path) -> bool:
    top = root.resolve()
    return (top / part).resolve() != Path(os.path.normpath(top / part))


def part_problem(
    part: str,
    root: Path,
    tracked: bool,
    get_state: Callable[[Path], str | object],
) -> str | None:
    """The shared part must be a file under the project's `ui_paths` when it has any, and not a test file; the full gate also needs it tracked."""
    from plans import _is_test

    if not (root / part).is_file():
        return f"Controls: the shared part `{part}` must be one file of the repository"
    if _is_test(PurePosixPath(part)):
        return (
            f"Controls: the shared part `{part}` is a test file, not a shared component"
        )
    if tracked and not is_tracked(part, root):
        return f"Controls: the shared part `{part}` is not a tracked file"
    if (
        not SKIP_IGNORE
        and (not tracked or has_symlink(part, root))
        and is_ignored(part, root, get_state(root))
    ):
        return f"Controls: the shared part `{part}` is ignored by Git; move it to a tracked path or remove the ignore rule"
    import fnmatch
    import json

    try:
        policy = json.loads((root / "hard-eng.gates.json").read_text())
        patterns = policy["shipping"]["ui_paths"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if patterns and not any(fnmatch.fnmatchcase(part, pattern) for pattern in patterns):
        return f"Controls: the shared part `{part}` is not under the project's ui_paths ({', '.join(patterns)})"
    return None


def entry_problem(
    entry: str,
    root: Path | None,
    tracked: bool,
    get_state: Callable[[Path], str | object],
) -> str | None:
    if reused := reused_part(entry):
        return None if root is None else part_problem(reused, root, tracked, get_state)
    if tracked:
        return None
    is_new, mockup = new_part(entry)
    if not is_new:
        return f"Controls: `{entry}` needs `— reuses `<repo path>`` or `— new `<repo path>` — mockup ![..](..)``"
    if mockup is None:
        return f"Controls: the new shared part in `{entry}` needs a mockup image"
    return None if root is None else mockup_problem(entry, mockup, root, get_state)


def control_entries(content: str) -> list[str] | None:
    """The entries of the one `Controls:` line, none for `None — reason`; None when the section has no such single line."""
    found = [
        line[9:] for _, line in outside_code(content) if line.startswith("Controls:")
    ]
    if len(found) != 1 or not (line := found[0].strip()):
        return None
    if line.startswith("None — ") and line[7:8].strip():
        return []
    return line.split("; ")


def controls_problem(
    content: str, root: Path | None, tracked: bool = False
) -> str | None:
    entries = control_entries(content)
    if entries is None:
        return "ux_reference needs one `Controls:` line: each changed or new control with the shared part it reuses, or `None — reason`"
    cached: list[str | object] = []

    def get_state(repo: Path) -> str | object:
        if not cached:
            cached.append(ignore_state(repo))
        return cached[0]

    for entry in entries:
        if problem := entry_problem(entry, root, tracked, get_state):
            return problem
    return None


def judged_controls(
    content: str, root: Path | None, age: Callable[[], bool] | None
) -> None:
    """A Complete plan untouched since the last Hard Eng update may predate the Controls line."""
    problem = controls_problem(content, root)
    if problem and (
        "\nControls:" in f"\n{without_code(content)}" or age is None or age()
    ):
        raise ValueError(problem)


def tracked_problem(content: str, root: Path | None) -> str | None:
    """The full gate's extra check for a plan that has a `Controls:` line: each reused part is tracked by Git."""
    if "\nControls:" not in f"\n{without_code(content)}":
        return None
    return controls_problem(content, root, tracked=True)
