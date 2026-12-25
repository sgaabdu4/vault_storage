"""`live-change`: a checked bulk edit of live rows; a row outside the ID list that changes fails the run and the undo is printed. Also the command hook's rule for a project script run with production settings."""

import json
import os
import re
import shlex
import subprocess
import tempfile
from argparse import Namespace
from contextlib import suppress
from itertools import pairwise
from pathlib import Path, PurePosixPath

from env_config_names import ENV_DIR
from source_scan import HASH, SLASH

LIVE_CHANGE_SECONDS = 600
CODE_SUFFIXES = HASH | SLASH | {".rb", ".go", ".php", ".pl", ".sql"}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
COPIERS = frozenset(("cp", "mv", "ln", "install", "rsync"))
PLAN_LINE = re.compile(r"(?m)^[ \t]*(?:[-*+][ \t]+)?Live data: *`?([^`;\s]+)`?(.*)$")
WRITE_LINE = re.compile(r"; dry run: \d[\d,]* rows?; backup: \S")
READ_LINE = re.compile(r"; read only\s*")
INSPECT_ONLY = frozenset(
    ("ls", "cat", "head", "tail", "wc", "grep", "rg", "diff", "stat")
    + ("git", "echo", "printf", "cut", "jq", "sort", "uniq", "tr", "gh")
)
LOADERS = frozenset(("source", ".", "set", "export"))
WRAPPERS = frozenset(("command", "builtin", "env"))
WRITES = frozenset((">", ">>", ">|", "&>", "&>>"))
EXISTS = frozenset(("-e", "-f"))
SETTINGS_TARGET = re.compile(
    rf"(?:^|/)(?:\.env(?:\.[\w-]+)?(?:\.local)?|{re.escape(ENV_DIR)}/[\w-]+\.json)$"
)
RUN_RULE = (
    "A production run passes when every program in it only inspects files (such as `cat`, `grep`, `jq` or `git`) "
    "and nothing writes a settings file's content to a file, "
    "or from a merged, clean checkout that is current with the base branch, whose Ready plan has a line "
    "for each program that runs with production settings, naming its script path inside the checkout "
    "or its tool name such as `psql`: "
    "`Live data: <item>; dry run: <N> rows; backup: <path>`, or `Live data: <item>; read only`. "
    "Run a change of rows as the `--apply` command of `live-change` "
    "(see Production scripts in .agents/skills/he/references/env-config.md, HE-SEND-LIMIT)."
)


class LiveChangeError(Exception):
    pass


def read_ids(path: Path) -> list[str]:
    """One ID on each line; blank lines and lines that start with # are skipped."""
    ids = [
        line.strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not ids:
        raise LiveChangeError(f"{path} lists no row ID")
    return ids


def _rows(output: str, key: str | None) -> dict[str, object]:
    try:
        data = json.loads(output)
    except ValueError as error:
        raise LiveChangeError(
            f"the snapshot command printed no JSON: {error}"
        ) from error
    if isinstance(data, dict):
        return {str(row_id): row for row_id, row in data.items()}
    if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
        raise LiveChangeError(
            "the snapshot command must print a JSON list of rows or an object of rows by ID"
        )
    rows: dict[str, object] = {}
    for row in data:
        name = key or ("$id" if "$id" in row else "id")
        if name not in row:
            raise LiveChangeError(f"a snapshot row has no '{name}' field; pass --key")
        rows[str(row[name])] = row
    return rows


def _run(command: str, root: Path) -> str:
    try:
        done = subprocess.run(
            shlex.split(command),
            cwd=root,
            capture_output=True,
            text=True,
            timeout=LIVE_CHANGE_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LiveChangeError(f"`{command}` did not run: {error}") from error
    if done.returncode:
        raise LiveChangeError(
            f"`{command}` exited {done.returncode}: {done.stderr.strip() or done.stdout.strip()}"
        )
    return done.stdout


def changed_rows(before: dict[str, object], after: dict[str, object]) -> list[str]:
    """Each row ID that was added, removed or changed."""
    return sorted(
        row_id
        for row_id in before.keys() | after.keys()
        if before.get(row_id) != after.get(row_id)
    )


def undo_rows(before: dict[str, object], changed: list[str]) -> list[str]:
    """The value of each changed row before the change; `null` for a row that the change added."""
    return [
        json.dumps({"id": row_id, "before": before.get(row_id)}) for row_id in changed
    ]


def live_change(
    root: Path,
    ids_file: Path,
    snapshot: str,
    apply: str,
    *,
    yes: bool,
    key: str | None = None,
) -> int:
    """Without --yes, a dry run: show the listed rows and the command. With --yes: snapshot, apply, snapshot, compare."""
    ids = read_ids(ids_file)
    before = _rows(_run(snapshot, root), key)
    if missing := [row_id for row_id in ids if row_id not in before]:
        raise LiveChangeError(f"listed rows not in the snapshot: {', '.join(missing)}")
    folder = Path(tempfile.mkdtemp(prefix="hard-eng-live-change-"))
    (folder / "before.json").write_text(json.dumps(before, indent=2, sort_keys=True))
    if not yes:
        print(
            f"Dry run: {len(ids)} listed rows; the before snapshot is {folder / 'before.json'}."
        )
        for row_id in ids:
            print(json.dumps({"id": row_id, "row": before[row_id]}))
        print(f"Apply command, not run: {apply}")
        print("Run again with --yes to apply the change and compare the rows.")
        return 0
    return _apply_and_compare(root, ids, snapshot, apply, key, before, folder)


def _apply_and_compare(
    root: Path,
    ids: list[str],
    snapshot: str,
    apply: str,
    key: str | None,
    before: dict[str, object],
    folder: Path,
) -> int:
    try:
        _run(apply, root)
        failure = None
    except LiveChangeError as error:
        failure = str(error)
    try:
        after = _rows(_run(snapshot, root), key)
    except LiveChangeError as error:
        print(f"Failed: the second snapshot failed: {error}")
        print(f"Undo: put back the rows from {folder / 'before.json'}.")
        return 1
    (folder / "after.json").write_text(json.dumps(after, indent=2, sort_keys=True))
    changed = changed_rows(before, after)
    outside = [row_id for row_id in changed if row_id not in set(ids)]
    unchanged = [row_id for row_id in ids if row_id not in changed]
    print(f"Changed rows: {len(changed)}; snapshots in {folder}.")
    if unchanged:
        print(f"Listed rows that did not change: {', '.join(unchanged)}")
    if failure is None and not outside:
        print("Passed: only listed rows changed.")
        return 0
    if failure is not None:
        print(f"Failed: the apply command failed: {failure}")
    if outside:
        print(f"Failed: rows outside the list changed: {', '.join(outside)}")
    print("Undo: put back these values of each changed row:")
    for line in undo_rows(before, changed):
        print(line)
    return 1


def live_change_command(args: Namespace) -> int:
    """Run the commands in the current folder, as a person typing them would."""
    try:
        return live_change(
            Path.cwd(),
            Path(args.ids),
            args.snapshot,
            args.apply,
            yes=args.yes,
            key=args.key,
        )
    except (LiveChangeError, OSError) as error:
        print(f"live-change: {error}")
        return 1


def _names(word: str, flag: str) -> bool:
    """Whether a word is the helper's option `flag`, also abbreviated, as argparse reads it."""
    head = word.partition("=")[0]
    return head.startswith("--") and len(head) > 2 and flag.startswith(head)


def _option_values(words: list[str], option: str) -> list[str]:
    return [
        word.partition("=")[2] if "=" in word else after
        for word, after in pairwise([*words, ""])
        if _names(word, option)
    ]


def _git(
    root: Path,
    *arguments: str,
    env: dict[str, str] | None = None,
    answers: tuple[int, ...] = (0,),
) -> str:
    """Git's output in `root`, empty on a failed exit; a guarded check (`env`) starts it through the guarded runner, which refuses an exit not in `answers`."""
    if env is None:
        done = subprocess.run(
            ("git", *arguments), cwd=root, capture_output=True, text=True, check=False
        )
        return done.stdout.strip() if done.returncode == 0 else ""
    from project_files import GIT_LISTING
    from worktree_guard import guarded_diff_command, guarded_run

    command = (
        (*guarded_diff_command(), *arguments[1:])
        if arguments[0] == "diff"
        else (*GIT_LISTING, *arguments)
    )
    code, out, _ = guarded_run(
        command, root, env, answers=answers, errors="surrogateescape"
    )
    return out.strip() if code == 0 else ""


def _base(root: Path, env: dict[str, str] | None = None) -> str | None:
    from plans import release_references

    remotes = set(_git(root, "remote", env=env).split())
    return next(
        (
            ref
            for ref in release_references(root, env=env)
            if (not remotes or ref.partition("/")[0] in remotes)
            and _git(
                root,
                "rev-parse",
                "-q",
                "--verify",
                f"{ref}^{{commit}}",
                env=env,
                answers=(0, 1),
            )
        ),
        None,
    )


def _tracked_edits(
    root: Path, point: str, staged_too: bool, env: dict[str, str] | None
) -> str:
    """The tracked files that differ from `point`, each ended by a null; with `staged_too`, the staged ones when the work tree shows none."""
    output, diff_env = ("--name-only",), None
    if env is not None:
        from worktree_guard import guarded_diff_env

        output, diff_env = ("--numstat", "--no-renames"), guarded_diff_env(root, env)
    tracked = _git(root, "diff", "-z", *output, point, env=diff_env)
    if staged_too and not tracked:
        tracked = _git(root, "diff", "--cached", "-z", *output, point, env=diff_env)
    if diff_env is None:
        return tracked
    return "\0".join(entry.split("\t", 2)[-1] for entry in tracked.split("\0"))


def _checkout_problem(
    root: Path,
    base: str,
    env: dict[str, str] | None = None,
    *,
    allow_plan_edits: bool = True,
    include_untracked: bool = True,
) -> str | None:
    """The checkout must hold no commit that the base lacks, no tracked edit and no untracked code file, except in plan files, where the `Live data:` line is written."""
    from plans import is_plan_path

    point = (
        base
        if base == "HEAD"
        else _git(root, "merge-base", base, "HEAD", env=env, answers=(0, 1))
    )
    if not point:
        return f"the checkout shares no history with {base}"
    untracked = (
        _git(root, "ls-files", "-z", "--others", "--exclude-standard", env=env)
        if include_untracked
        else ""
    )
    try:
        modules = _submodule_modes(root, env) if env is not None else {}
        tracked = _tracked_edits(root, point, base == "HEAD" and not untracked, env)
    except (OSError, ValueError) as error:
        if env is not None:
            from worktree_guard import pass_refusal

            pass_refusal(error)
        return f"the checkout could not be compared ({error})"
    changed = [
        name
        for name in tracked.split("\0")
        + [
            name
            for name in untracked.split("\0")
            if not allow_plan_edits or PurePosixPath(name).suffix in CODE_SUFFIXES
        ]
        if name
        and modules.get(name) != "all"
        and (not allow_plan_edits or not is_plan_path(Path(name)))
    ]
    if changed:
        return (
            f"the checkout has unmerged commits, local edits or untracked code outside the plans "
            f"({', '.join(changed[:3])}): commit and merge them into {base}, or remove them (`git status` lists them; "
            f"untracked files stay after `git switch`). Then run from {base} itself (`git switch --detach {base}`): "
            "after a squash or rebase merge, the branch's own commits still count as unmerged"
        )
    if base != "HEAD" and _git(root, "rev-parse", base, env=env) != point:
        return (
            f"the checkout is behind {base}, so a script may run as an older version: pull first "
            f"(`git pull`, or `git switch --detach {base}`)"
        )
    try:
        return (
            _submodule_checkout_problem(root, env, modules) if env is not None else None
        )
    except (OSError, ValueError) as error:
        if env is not None:
            from worktree_guard import pass_refusal

            pass_refusal(error)
        return f"the checkout could not be compared ({error})"


def _submodule_modes(root: Path, env: dict[str, str]) -> dict[str, str]:
    from submodules import submodule_names

    gitlinks = [
        record.partition("\t")[2]
        for record in _git(root, "ls-files", "--stage", "-z", env=env).split("\0")
        if record.startswith("160000 ")
    ]
    if not gitlinks:
        return {}
    names = (
        submodule_names(root, env, guarded=True)
        if (root / ".gitmodules").is_file()
        else {}
    )
    default = _setting(root, env, "--get", "diff.ignoreSubmodules")
    modes: dict[str, str] = {}
    for name in gitlinks:
        key = f"submodule.{names.get(name, name)}.ignore"
        modes[name] = (
            _setting(root, env, "--get", key)
            or _setting(root, env, "--file", ".gitmodules", "--get", key)
            or default
        )
    return modes


def _setting(root: Path, env: dict[str, str], *arguments: str) -> str:
    return _git(root, "config", *arguments, env=env, answers=(0, 1))


def _submodule_checkout_problem(
    root: Path, env: dict[str, str], modes: dict[str, str]
) -> str | None:
    for name, ignore in modes.items():
        nested = root / name
        if not (nested / ".git").exists():
            continue
        if not nested.resolve().is_relative_to(root.resolve()):
            return f"submodule {name} resolves outside the checkout"
        if ignore in ("dirty", "all"):
            continue
        if problem := _checkout_problem(
            nested,
            "HEAD",
            env,
            allow_plan_edits=False,
            include_untracked=ignore != "untracked",
        ):
            return f"in submodule {name}, {problem}"
    return None


def production_run_problem(
    command: str, text: str, reference: str, cwd: str, scripts: dict[str, str]
) -> str | None:
    """Why a command that names production settings, or that the helper runs with them (`reference` not in `text`), is refused: it passes only when it only inspects files, or from a merged, clean checkout with a Ready plan line for each program that runs with them; a copy of production settings into another settings file is always refused."""
    segments = _segments(command)
    if not segments:
        return (
            f"this command names production settings (`{reference}`), but the hook cannot read its words, so it "
            f"cannot tell which programs run with them. Run each program as its own plain command. {RUN_RULE}"
        )
    runs = segments + [
        words for script in scripts.values() for words in _segments(script)
    ]
    if _copies_settings([command, *scripts.values()], runs):
        return (
            f"this copies production settings (`{reference}`) into a settings file, or writes into one from a command "
            "that names them, so later commands would run with production settings that the hook cannot see. "
            "Name the production settings file in the command that needs it, and change a settings file with an "
            "edit tool (HE-SEND-LIMIT)."
        )
    if (helper := _helper(segments)) is not None:
        return _helper_problem(helper, segments, cwd)
    if _inspects_only(command, segments):
        return None
    if why := _plan_problem(
        text, Path(cwd), _runs(runs, reference not in text, set(scripts))
    ):
        return (
            f"this command names production settings (`{reference}`), so it is a production run, and {why}. "
            f"{RUN_RULE}"
        )
    return None


def _segments(command: str) -> list[list[str]]:
    from merge_guard import SUBSTITUTION_MARKS, command_segments

    if any(mark in command for mark in SUBSTITUTION_MARKS):
        return []
    with suppress(ValueError):
        return _rejoined(command_segments(command, fold=False, mark=True))
    return []


def _rejoined(segments: list[list[str]]) -> list[list[str]]:
    """The segments with the words after each `$(…)`, which the reader marks where it ends, put back into the command that holds it; the first command inside a `$(…)` knows that command."""
    from merge_guard import SUBSTITUTION_MARKS

    opener, closer = SUBSTITUTION_MARKS
    found: list[list[str]] = []
    openers: list[list[str]] = []
    expect: list[str] | None = None
    for words in segments:
        if words[:1] and words[0].startswith(closer):
            if not openers:
                raise ValueError("a substitution end with no start")
            holder = openers.pop()
            holder[-1] = holder[-1].replace(opener, "")
            holder.extend([words[0][1:]] * bool(words[0][1:]) + words[1:])
        elif words:
            holder = words if expect is None else Inside(words, expect)
            found.append(holder)
        else:
            continue
        expect = None
        if holder[-1].endswith(opener + "$"):
            openers.append(holder)
            expect = holder
    for words in found:
        words[:] = [word.replace(opener, "") for word in words]
    return found


class Inside(list[str]):
    """The first command inside a `$(…)`, with the command that holds the `$(…)`."""

    def __init__(self, words: list[str], holder: list[str]) -> None:
        super().__init__(words)
        self.holder = holder


def _helper_problem(
    helper: list[str], segments: list[list[str]], cwd: str
) -> str | None:
    """The helper's scripts are judged like any production run when the helper runs with production settings; other programs in the command are judged apart, and a loader such as `source` needs no line."""
    from production_scan import lowered, production_reference

    options = [
        value
        for option in ("--snapshot", "--apply")
        for value in _option_values(helper, option)
        if value
    ]
    own = [w for w in helper if not any(w.endswith(v) for v in options)]
    others = [words for words in segments if words is not helper]
    loaders = [words for words in others if _program(words) in LOADERS]
    around = " ".join(shlex.join(words) for words in [own, *loaders])
    inherited = production_reference(lowered(around))
    if problem := next(
        (
            p
            for value in _helper_values(helper)
            if (p := _value_problem(value, cwd, inherited))
        ),
        None,
    ):
        return problem
    rest = [words for words in others if _program(words) not in LOADERS]
    loaded = production_reference(lowered(" ".join(map(shlex.join, loaders))))
    return (
        _value_problem("; ".join(map(shlex.join, rest)), cwd, loaded) if rest else None
    )


def _value_problem(value: str, cwd: str, inherited: str | None = None) -> str | None:
    from production_scan import lowered, production_problem

    return production_problem(value, lowered(value), cwd, inherited)


def _helper(segments: list[list[str]]) -> list[str] | None:
    return next(
        (
            words
            for words in segments
            if "live-change" in words and any(w.endswith("hard-eng.py") for w in words)
        ),
        None,
    )


def _helper_values(words: list[str]) -> list[str]:
    """The helper's `--snapshot` value, and its `--apply` value when it runs with `--yes`."""
    yes = any(_names(word, "--yes") for word in words)
    values = _option_values(words, "--snapshot")
    return values + (_option_values(words, "--apply") if yes else [])


def _inspects_only(command: str, segments: list[list[str]]) -> bool:
    """Every program only inspects files, and no redirect writes a settings file's content to a file; a leading `cd <one path> &&` counts too."""
    if segments and segments[0][0] == "cd":
        first = segments[0]
        if (
            len(first) != 2
            or first[1].startswith("-")
            or _shell_words(command)[:3] != [*first, "&&"]
        ):
            return False
        segments = segments[1:]
    if not segments or not (
        _tests_in_loop(segments)
        if segments[0][0] == "for"
        else all(map(_inspects, segments))
    ):
        return False
    shell = _view_words(command)
    return not (
        _reads_settings(shell)
        and any(target != "/dev/null" for target in _redirect_targets(shell))
    )


def _inspects(words: list[str]) -> bool:
    """The program only reads: `sort` without an output option, `uniq` without an output file and `xargs` with no program count too."""
    run = _run_words(words)
    name, arguments = (run[0].rsplit("/", 1)[-1], run[1:]) if run else ("", list[str]())
    if name == "sort":
        return not any(
            w.startswith("--o") or (w[:1] == "-" and w[1:2] != "-" and "o" in w)
            for w in arguments
        )
    if name == "uniq":
        return sum(w[:1] != "-" and not w.isdigit() for w in arguments) < 2
    if name == "xargs":
        return all(w[:1] == "-" for w in arguments)
    if name in ("test", "["):
        return _exists_test(run)
    return name in INSPECT_ONLY


def _exists_test(words: list[str]) -> bool:
    """`test` or `[ … ]` with `-e` or `-f`, maybe after `!`, on one plain word: it reads no file content."""
    if words[:1] == ["["] and words[-1:] == ["]"]:
        body = words[1:-1]
    elif words[:1] == ["test"]:
        body = words[1:]
    else:
        return False
    if body[:1] == ["!"]:
        body = body[1:]
    return len(body) == 2 and body[0] in EXISTS and _plain(body[1])


def _plain(word: str) -> bool:
    return word != "$" and "$(" not in word and "`" not in word


def _tests_in_loop(segments: list[list[str]]) -> bool:
    """A `for` loop over plain words whose body is one existence test, with only `echo` and `exit` when it fails; the loop head alone counts too."""
    head, *rest = segments
    if head[2:3] != ["in"] or not all(map(_plain, head)) or rest[:1] == []:
        return False
    body, tail = rest[0], rest[1:]
    if body == ["do"]:
        return not tail
    return (
        body[:1] == ["do"]
        and _exists_test(body[1:])
        and tail[-1:] == [["done"]]
        and all(map(_on_failure, tail[:-1]))
    )


def _on_failure(words: list[str]) -> bool:
    words = words[1:] if words[:1] == ["{"] else words
    return (
        words in (["}"], [])
        or words[:1] == ["echo"]
        or (len(words) == 2 and words[0] == "exit" and words[1].isdigit())
    )


def _reads_settings(shell: list[str]) -> bool:
    """A shell word, not a quoted text with spaces or a heredoc body, names a production settings file."""
    from production_scan import lowered, production_reference

    return any(
        not any(letter.isspace() for letter in word)
        and production_reference(lowered(word))
        for word in shell
    )


def _redirect_targets(shell: list[str]) -> list[str]:
    return [target for mark, target in pairwise(shell) if mark in WRITES]


def _view_words(command: str) -> list[str]:
    """The shell words as bash reads them: quotes removed, operators split out, comments dropped and each heredoc body one word."""
    from merge_guard import bash_view

    return _shell_words(bash_view(command))


def _shell_words(command: str) -> list[str]:
    """The command's shell words with its operators split out and its comment dropped; empty when it does not parse."""
    try:
        return list(shlex.shlex(command, posix=True, punctuation_chars=True))
    except ValueError:
        return []


def _run_words(words: list[str]) -> list[str]:
    """The words from the program on: leading assignments, and `command` or `builtin` with their options, dropped."""
    index, wrapped = 0, False
    while index < len(words) and (
        ASSIGNMENT.match(words[index])
        or words[index] in WRAPPERS
        or (wrapped and words[index][:1] == "-")
    ):
        wrapped = wrapped or words[index] in WRAPPERS
        index += 1
    return words[index:]


def _program(words: list[str]) -> str:
    run = _run_words(words)
    return run[0].rsplit("/", 1)[-1] if run else ""


def _copies_settings(texts: list[str], segments: list[list[str]]) -> bool:
    """A copy, move or link of a production settings file into another settings file, or, in a command that names production settings, a write to one with `tee` or a redirect."""
    from production_scan import production_reference

    for words in segments:
        run = _run_words(words)
        name = _program(words)
        if (
            name in COPIERS
            and len(run) > 2
            and production_reference(" ".join(run[1:-1]).lower())
            and SETTINGS_TARGET.search(run[-1])
        ):
            return True
        if name == "tee" and any(SETTINGS_TARGET.search(w) for w in run[1:]):
            return True
    return any(
        SETTINGS_TARGET.search(target)
        for text in texts
        for target in _redirect_targets(_view_words(text))
    )


def _runs(segments: list[list[str]], loaded: bool, ran: set[str]) -> list[list[str]]:
    """The segments that run a program with production settings: each that names a settings file, and each after a loader such as `source` or `export $(cat …)` that loads one (or each, when the helper passes them on), and the program given a `$(…)` whose first command reads one, with each after it; a `bash -c` or `eval` body counts by its own segments, and a run of a package script that was read passes the settings to the programs in the script, which come after the command's own segments; loaders and inspect-only programs need no line."""
    from production_scan import lowered, production_reference, run_names, shell_bodies

    runs: list[list[str]] = []
    loader = False
    fed = False
    for words in segments:
        names = production_reference(lowered(" ".join(words))) is not None
        inside = isinstance(words, Inside)
        holder = words.holder if names and inside else None
        fed = fed or holder is not None
        while holder is not None:
            if (
                holder not in runs
                and _program(holder) not in LOADERS
                and not _inspects(holder)
            ):
                runs.append(holder)
            holder = getattr(holder, "holder", None)
        loader = loader or _loads(words)
        loaded = loaded or (names and loader)
        if (
            not (names or loaded or (fed and not inside))
            or _program(words) in LOADERS
            or _inspects(words)
        ):
            continue
        if bodies := shell_bodies(words):
            outer = [w for w in words if w not in bodies]
            here = (
                loaded
                or fed
                or production_reference(lowered(" ".join(outer))) is not None
            )
            runs += [
                run for body in bodies for run in _runs(_segments(body), here, ran)
            ]
            loaded = loaded or bool(ran.intersection(run_names(shlex.join(words))))
        elif ran.intersection(run_names(shlex.join(words))):
            loaded = True
        else:
            runs.append(words)
    return runs


def _loads(words: list[str]) -> bool:
    name = _program(words)
    return name in {"source", ".", "export"} or (
        name == "set" and ("-a" in words or "allexport" in words)
    )


def _plan_problem(text: str, cwd: Path, runs: list[list[str]]) -> str | None:
    from command_guard import sibling_context
    from production_scan import lowered, production_tokens

    env = None
    if sibling_context(str(cwd)) is not None:
        from worktree_guard import guarded_git_env

        env = guarded_git_env()
    top = _git(cwd, "rev-parse", "--show-toplevel", env=env)
    if not top:
        return "it runs outside any checkout"
    root = Path(top)
    base = _base(root, env)
    if base is None:
        return "no base branch ref is found (with a remote, only its refs count: run `git fetch`)"
    if problem := _checkout_problem(root, base, env):
        return problem
    usable, other = _plan_items(root, env)
    places = (os.path.realpath(root).lower(), os.path.realpath(cwd).lower())
    named = _named(usable, production_tokens(text), places)
    if not named and (wrong := _named(other, production_tokens(text), places)):
        return (
            f"the Ready plan lines for `{wrong[0]}` do not match a form below "
            "(a line of another form for the same item also cancels a read-only line)"
        )
    for words in runs:
        if not _named(usable, production_tokens(lowered(" ".join(words))), places):
            return (
                f"`{shlex.join(words)}` runs with production settings and no Ready plan line names its script "
                "or tool: each program that runs with production settings needs its own line"
            )
    if not named:
        return "no Ready plan has a `Live data:` line for an item in it"
    if missing := next(
        (
            item
            for item in named
            if "/" in item
            and not _git(
                root,
                "rev-parse",
                "-q",
                "--verify",
                f"{base}:{item}",
                env=env,
                answers=(0, 1),
            )
        ),
        None,
    ):
        return f"`{missing}` is not on {base} (if it merged, run `git fetch` first)"
    return None


def _named(items: list[str], tokens: list[str], places: tuple[str, str]) -> list[str]:
    """The items that appear in the tokens: a tool name as a word or a path's last part, a script path only as the same path inside the checkout."""
    root, here = places
    found: list[str] = []
    for item in items:
        name = item.rpartition("/")[2].lower()
        if name == item.lower():
            hit = any(t == name or t.endswith(f"/{name}") for t in tokens)
        else:
            target = os.path.join(root, item.lower())
            hit = any(
                os.path.realpath(os.path.join(here, t)).lower() == target
                for t in tokens
                if t.rpartition("/")[2] == name
            )
        if hit:
            found.append(item)
    return found


def _plan_items(
    root: Path, env: dict[str, str] | None = None
) -> tuple[list[str], list[str]]:
    """The items that Ready plans name with a write line, or with a read-only line when no Ready plan names them in another form; and the other named items."""
    from plans import header_status, plan_files

    kinds: dict[str, set[str]] = {}
    for path in plan_files(root, env):
        try:
            content = path.read_text()
            ready = header_status(content) == "Ready"
        except (OSError, UnicodeError, ValueError):
            continue
        for item, rest in PLAN_LINE.findall(content) if ready else ():
            kinds.setdefault(item, set()).add(
                "write"
                if WRITE_LINE.match(rest)
                else "read"
                if READ_LINE.fullmatch(rest)
                else "open"
            )
    usable = [
        item for item, found in kinds.items() if "write" in found or found == {"read"}
    ]
    return usable, [item for item in kinds if item not in usable]
