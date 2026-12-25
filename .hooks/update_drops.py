"""The shipped files that an update deletes when a release stops shipping them, and verification of deleted-reference cleanups. Nothing is deleted through a link."""

import subprocess
from pathlib import Path

REGULAR_MODES = {"100644", "100755"}
SKILL_FOLDERS = (".agents/skills", ".claude/skills")
SEARCH_SECONDS = 10
MOST_LINES = 20
NAMING_HEADING = (
    "This update deletes files that these project lines still name; "
    "fix the lines in this update:"
)
SEARCH_FAILED = (
    "Hard Eng could not search for project lines that name the deleted files: "
)


def reach(root: Path, name: str, retiring: set[str]) -> str:
    """How an update reaches a shipped path: `plain`, `retiring` when it sits behind an old link that this update removes, or `linked` behind any other link, whether or not that link leads anywhere."""
    from update import contained, retired_parent

    parent = retired_parent(root, name)
    if parent is not None:
        return (
            "retiring" if parent.relative_to(root).as_posix() in retiring else "linked"
        )
    return "plain" if contained(root, root / name) else "linked"


def dropped(
    root: Path, previous: Path, names: set[str], replace: bool, retiring: set[str]
) -> dict[str, None]:
    """The files to delete among the names that the installed release shipped and the new one does not. A file behind a link that this update already retires is left alone, since the link goes first. A file behind any other linked folder, or one that the project edited, stops the update."""
    files: dict[str, None] = {}
    for name in sorted(names):
        how = reach(root, name, retiring)
        if how == "retiring":
            continue
        if how == "linked":
            raise ValueError(
                f"{name} is reached through a linked folder; preserve it and ask before updating"
            )
        target = root / name
        if not target.exists():
            continue
        if not replace and (
            target.is_symlink() or target.read_bytes() != (previous / name).read_bytes()
        ):
            raise ValueError(
                f"Local scaffold edit in {name}; preserve it and ask before updating"
            )
        files[name] = None
    return files


def deleted_names(root: Path, before: str, after: str) -> list[str]:
    """The paths in Hard Eng's own folders that `after` lacks and `before` holds; a skill of which no file is left is one path."""
    from plans import _git_output
    from update import OWN_FOLDERS

    span = ["--diff-filter=D", "--no-renames", before, after]
    lines = _git_output(root, "diff", "--name-only", *span, "--").splitlines()
    gone = [name for name in lines if name.startswith(OWN_FOLDERS)]
    skills = {
        "/".join(name.split("/")[:3]) for name in gone if name.startswith(SKILL_FOLDERS)
    }
    listing = ["ls-tree", "--name-only", after, "--", *sorted(skills)]
    if skills:
        skills -= set(_git_output(root, *listing).splitlines())
    alone = {name for name in gone if "/".join(name.split("/")[:3]) not in skills}
    return sorted(skills | alone)


def naming_note(root: Path, before: str, after: str) -> str:
    """The project lines at `after` that name a Hard Eng path which it deletes since `before`, as a note that starts with a line break; empty when none does."""
    import re

    from gate_config import SOURCE_FILE
    from update import OWN_FOLDERS

    if not (removed := deleted_names(root, before, after)):
        return ""
    own = [f":(exclude){name.rstrip('/')}" for name in (*OWN_FOLDERS, SOURCE_FILE)]
    patterns = [part for path in removed for part in ("-e", path)]
    search = ["git", "grep", "-n", "-F", "-I", "-z", "--no-color", "--no-column"]
    try:
        done = subprocess.run(
            [*search, *patterns, after, "--", ".", *own],
            cwd=root,
            capture_output=True,
            check=False,
            timeout=SEARCH_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return f"\n{SEARCH_FAILED}it took more than {SEARCH_SECONDS} seconds."
    except OSError as error:
        return f"\n{SEARCH_FAILED}{error.strerror}."
    if done.returncode > 1:
        reason = done.stderr.decode(errors="replace").strip().partition("\n")[0]
        return f"\n{SEARCH_FAILED}{reason}"
    paths = "|".join(map(re.escape, removed))
    start = r"(?:(?<![\w./+-])(?:\.{1,2}/)*|(?<=[})]/)|\$\w+/)"
    named = re.compile(rf"{start}((?:{paths})(?:/[\w./-]*\w)?)(?![\w-]|\.\w)")
    found: list[str] = []
    for row in done.stdout.decode(errors="replace").split("\n"):
        place, _, text = row.removeprefix(f"{after}:").partition("\0")
        number, _, line = text.partition("\0")
        hits = dict.fromkeys(named.findall(line))
        found += [f"  {place}:{number}: {path}" for path in hits]
    if not found:
        return ""
    more = len(found) - MOST_LINES
    rest = [f"  and {more} more"] if more > 0 else []
    return "\n".join(["", NAMING_HEADING, *found[:MOST_LINES], *rest])


def still_named(root: Path, before: str, after: str, recorded: str) -> str:
    """The note for `update-pr`, read again because a line can be corrected since; empty with no Git call when the recorded result of the update holds no such note."""
    if NAMING_HEADING not in recorded and SEARCH_FAILED not in recorded:
        return ""
    return naming_note(root, before, after).lstrip("\n")


def git_blob_mode(root: Path, revision: str, path: str) -> str | None:
    """The Git tree entry mode for `path` at `revision`, or None when absent."""
    done = subprocess.run(
        ["git", "ls-tree", "-z", revision, "--", path],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0 or not done.stdout:
        return None
    entry = done.stdout.split("\0", 1)[0]
    header, sep, _ = entry.partition("\t")
    parts = header.split()
    return parts[0] if sep and len(parts) == 3 else None


def verified_update_files(
    root: Path,
    base: str,
    names: set[str],
    found: tuple[str, str] | None = None,
) -> tuple[str, str, set[str]] | None:
    """The update and base revisions and deleted-reference cleanup paths when `names` holds only verified update files and pure deleted-reference cleanups; raises UNPROVEN if verification could not finish."""
    from local_edits import setup_may_write
    from source_trees import tell_unproven
    from update import maybe_installed, update_since, update_wrote
    from update_gates import formatter_pin_changed

    resolved = found if found is not None else update_since(root, base)
    if not names or resolved is None:
        return None
    own = {n for n in names if not (maybe_installed(n) or setup_may_write(n))}
    cleaned = deleted_path_edits(root, base, own, names) if own else set()
    if own - cleaned and not formatter_pin_changed(root, base, names):
        return None
    rest = names - cleaned
    try:
        written = update_wrote(root, base, rest, resolved, whole=True, known=True)
    except (ValueError, TypeError) as error:
        tell_unproven(error)
        return None
    return (*resolved, cleaned) if written == rest else None


def deleted_path_edits(
    root: Path, base: str, own: set[str], names: set[str]
) -> set[str]:
    """The project files among `own` whose committed text only drops names of paths this change deletes, each with its quote pair and at most one run of commas, spaces, line breaks or newline escapes, or the start of the run after it, beside it, as the update's own removal needs."""
    import re

    from plans import _git_output
    from project_files import git_file

    diff = ["diff", "--name-only", "--diff-filter=D", "--no-renames", base, "HEAD"]
    gone = set(_git_output(root, *diff, "--").splitlines()) & names
    if not gone:
        return set()
    paths = "|".join(map(re.escape, sorted(gone, key=len, reverse=True)))
    name = r"[\w./@+-]"
    hit = re.compile(rf"(?:(?<!{name})|(?<=\\n))(['\"`]?)(?:{paths})\1(?!{name})")

    def dropped_only(path: str) -> bool:
        try:
            old, new = git_file(root, base, path), git_file(root, "HEAD", path)
        except UnicodeDecodeError:
            return False
        if old is None or new is None or len(new) >= len(old):
            return False
        return only_drops(old, new, {m.start(): m.end() for m in hit.finditer(old)})

    def same_regular_mode(path: str) -> bool:
        before = git_blob_mode(root, base, path)
        return before in REGULAR_MODES and git_blob_mode(root, "HEAD", path) == before

    return {f for f in own - gone if same_regular_mode(f) and dropped_only(f)}


def joiner_stops(text: str, at: int) -> list[int]:
    """Each place where the run of commas, spaces, line breaks or newline escapes that starts at `at` may end, `at` first."""
    stops = [at]
    while at < len(text):
        step = 2 if text.startswith("\\n", at) else int(text[at] in " \t\r\n,")
        if not step:
            break
        at += step
        stops.append(at)
    return stops


def only_drops(old: str, new: str, ends: dict[int, int]) -> bool:
    """Whether `new` is `old` with some of the spans in `ends` taken out, each with at most one joiner run, or part of the run after it, beside it."""
    reach_pos: dict[int, set[int]] = {0: {0}}
    for at, char in enumerate(old):
        if not (here := reach_pos.pop(at, set())):
            continue
        jumps = joiner_stops(old, ends[at]) if at in ends else []
        if (stop := joiner_stops(old, at)[-1]) > at and stop in ends:
            jumps.append(ends[stop])
        for spot in jumps:
            reach_pos.setdefault(spot, set()).update(here)
        kept = {j + 1 for j in here if j < len(new) and new[j] == char}
        reach_pos.setdefault(at + 1, set()).update(kept)
    return len(new) in reach_pos.get(len(old), set())
