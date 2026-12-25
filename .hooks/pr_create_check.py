"""Refuse a PR whose body breaks the PR text rules before it opens or its text changes; a Bash write must take one exact form."""

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

from gate_config import JsonObject
from merge_guard import SHELL_MARKS, SHELLS, command_segments, effective_command

PASS_FORM = (
    "Open or edit a PR with one plain `gh pr create` or `gh pr edit` and one "
    "`--body-file <file>` that exists now; check the file first with "
    "`python3 .hooks/hard-eng.py pr-text --body-file <file> --base <base>`."
)
GLAB_PASS_FORM = (
    "Open or edit an MR with one plain `glab mr create` or `glab mr update` and one "
    "`--description-file <file>` that exists now; check the file first with "
    "`python3 .hooks/hard-eng.py pr-text --body-file <file> --base <base>`."
)
DRAFT = "drop the draft flag and open it ready; `ship` refuses a draft PR."
FAR_FILES = 100
GLAB_CREATE_BODY = ("--description", "-d", "--description-file", "--fill", "-f")
GLAB_CREATE_BODY += ("--template", "--web", "-w", "--recover")
GLAB_UPDATE_BODY = ("--description", "-d", "--description-file", "--fill", "-f")
GLAB_UPDATE_BODY += ("--fill-description",)
GLAB_SWITCHES = ("--draft", "--wip", "--fill", "-f", "--fill-commit-body", "--web")
GLAB_SWITCHES += ("-w", "-y", "--yes", "--no-editor", "-r", "--ready", "--signoff")
GLAB_SWITCHES += ("--fill-description", "--fill-title", "--auto-merge", "--recover")
GLAB_SWITCHES += ("--lock-discussion", "--unlock-discussion", "--unassign", "--push")
GLAB_SWITCHES += (
    "--allow-collaboration",
    "--copy-issue-labels",
    "--squash-before-merge",
)
GLAB_SWITCHES += ("--remove-source-branch", "--create-source-branch")
PR_TOOL = re.compile(r"pull_request_(?:create|update)$")
CREATE_BODY = ("--body", "-b", "--body-file", "-F", "--fill", "-f", "--fill-first")
CREATE_BODY += ("--fill-verbose", "--template", "-T", "--editor", "-e", "--web", "-w")
CREATE_BODY += ("--recover",)
EDIT_BODY = ("--body", "-b", "--body-file", "-F")
EDIT_BODY_LOWER = ("--body", "-b", "--body-file", "-f", "--attach")
SWITCHES = ("--draft", "-d", "--fill", "-f", "--fill-first", "--fill-verbose", "--web")
SWITCHES += (
    "-w",
    "--editor",
    "-e",
    "--dry-run",
    "--no-maintainer-edit",
    "--remove-milestone",
)


def _flag(word: str, flags: tuple[str, ...]) -> str | None:
    """The flag a word sets, as `--flag`, `--flag=value` or a short `-Xvalue`."""
    for flag in flags:
        if word == flag or word.startswith(f"{flag}="):
            return flag
        if not flag.startswith("--") and word.startswith(flag) and len(word) > 2:
            return flag
    return None


def _positionals(words: list[str]) -> list[str]:
    return [
        word
        for index, word in enumerate(words)
        if not word.startswith("-")
        and (index == 0 or words[index - 1] not in ("-r", "--repo"))
    ]


def _pr_write(words: list[str]) -> bool:
    """Whether the words after `gh`, as the merge guard lowercases them, open a PR or set a PR's body."""
    positionals = _positionals(words)
    if positionals[:2] == ["pr", "create"]:
        return True
    return positionals[:2] == ["pr", "edit"] and any(
        _flag(word, EDIT_BODY_LOWER) for word in words
    )


def _mr_write(words: list[str]) -> bool:
    """Whether the words after `glab`, as the merge guard lowercases them, open an MR or set an MR's description."""
    positionals = _positionals(words)
    if positionals[:2] in (["mr", "create"], ["mr", "new"]):
        return True
    return positionals[:2] == ["mr", "update"] and any(
        _flag(word, (*GLAB_UPDATE_BODY, "--attach")) for word in words
    )


def _writes(segment: list[str]) -> bool:
    for tool, write in (("gh", _pr_write), ("glab", _mr_write)):
        name, rest = effective_command(segment, tool)
        if name == tool and write(rest[1:]):
            return True
    name, rest = effective_command(segment)
    code = set(" ".join(rest[1:]).split())
    return (name in SHELLS or name.startswith("python")) and (
        {"gh", "pr"} <= code or {"glab", "mr"} <= code
    )


def _git(
    root: Path | str,
    *arguments: str,
    env: dict[str, str] | None = None,
    answers: tuple[int, ...] = (0, 1),
    runner: bool = True,
) -> tuple[int, str]:
    """A Git read in `root`: through the guarded runner when `env` is a guarded environment, unless `runner` is false for a read of the session's own checkout."""
    if env is not None and runner:
        from worktree_guard import guarded_run

        return guarded_run(["git", *arguments], root, env, answers=answers)[:2]
    done = subprocess.run(
        ["git", *arguments],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout


def _sibling_env(root: Path, session: Path | None) -> dict[str, str] | None:
    """The guarded environment for a `root` that is not the session's own checkout, else None."""
    if session is None or session == root:
        return None
    from worktree_guard import guarded_git_env

    return guarded_git_env()


def _this_repository(root: Path, named: str, env: dict[str, str] | None = None) -> bool:
    _, origin = _git(root, "remote", "get-url", "origin", env=env, answers=(0, 2))
    slug = origin.strip().removesuffix(".git").replace(":", "/").lower()
    return slug.endswith("/" + "/".join(named.lower().split("/")[-2:]))


def _value(
    arguments: list[str], flags: list[int], names: tuple[str, ...]
) -> str | None:
    for index in flags:
        word = arguments[index]
        if word in names and index + 1 < len(arguments):
            return arguments[index + 1]
        if (flag := _flag(word, names)) is not None:
            return word.removeprefix(flag).removeprefix("=") or None
    return None


def _lines(
    cwd: str,
    *arguments: str,
    env: dict[str, str] | None = None,
    answers: tuple[int, ...] = (0, 1),
    runner: bool = True,
) -> list[str] | None:
    code, out = _git(cwd, *arguments, env=env, answers=answers, runner=runner)
    return None if code else out.splitlines()


def base_problem(
    root: Path,
    cwd: str,
    base: str | None,
    head: str | None,
    *,
    env: dict[str, str] | None = None,
    session: Path | None = None,
) -> str | None:
    """#1135: a new PR into a base far behind the branch's shipping base lists that base's work as its own; the local origin refs measure both, with no fetch. A guarded check passes its Git environment, and reads `root` through the guarded runner unless it is the `session` checkout."""
    from forge import release_branch
    from pr_text import load_pr_policy
    from project_files import keep
    from shipping import ShippingError

    try:
        policy = load_pr_policy(root, guarded=env is not None)
    except ShippingError as error:
        return str(error) if env is not None else None
    target = base or release_branch(root, env if root != session else None)
    if policy is None or target in ("", policy["base"]):
        return None
    own_base, tip = policy["base"], f"refs/heads/{head}" if head else "HEAD"
    return keep(
        "pr_bases",
        (cwd, target, own_base, tip, str(env is not None)),
        lambda: _base_gap(cwd, head, own_base, target, tip, env, Path(cwd) != session),
    )


def _base_gap(
    cwd: str,
    head: str | None,
    own_base: str,
    target: str,
    tip: str,
    env: dict[str, str] | None,
    runner: bool = True,
) -> str | None:
    branch = (
        [head]
        if head
        else _lines(
            cwd, "symbolic-ref", "--short", "-q", "HEAD", env=env, runner=runner
        )
    )
    if branch == [own_base]:
        return None
    refs = (f"refs/remotes/origin/{target}", f"refs/remotes/origin/{own_base}")
    counts = [
        _lines(
            cwd,
            "diff",
            "--name-only",
            f"{ref}...{tip}",
            env=env,
            answers=(0, 128),
            runner=runner,
        )
        for ref in refs
    ]
    if counts[0] is None or counts[1] is None:
        if env is not None and all(
            _lines(cwd, "rev-parse", "--verify", "--quiet", ref, env=env, runner=runner)
            is not None
            for ref in (*refs, tip)
        ):
            return "could not compare the local Git refs with lazy fetching disabled"
        return None
    listed, own = len(counts[0]), len(counts[1])
    if listed - own < FAR_FILES:
        return None
    return (
        f"this PR into {target} lists {listed} files, but the branch changes {own} "
        f"files against {own_base}; open it into {own_base} (`--base {own_base}`)."
    )


def _body_file(
    arguments: list[str], flags: list[int], create: bool, glab: bool = False
) -> str | None:
    """The one body file path, or None when the body comes from anywhere else or twice."""
    file_flag = "--description-file" if glab else "--body-file"
    if glab:
        body = GLAB_CREATE_BODY if create else GLAB_UPDATE_BODY
    else:
        body = CREATE_BODY if create else EDIT_BODY
    found = [
        (index, arguments[index]) for index in flags if _flag(arguments[index], body)
    ]
    if len(found) != 1:
        return None
    index, word = found[0]
    if word.startswith(f"{file_flag}="):
        return word.removeprefix(f"{file_flag}=") or None
    if word == file_flag and index + 1 < len(arguments):
        return arguments[index + 1]
    return None


def _known_base(
    root: Path, base: str | None, env: dict[str, str] | None = None
) -> str | None:
    """The base as this checkout names it, as `origin/<base>` when only the remote branch is here, and None when the checkout has neither."""
    for name in (base, f"origin/{base}") if base else ():
        code, _ = _git(
            root, "rev-parse", "--verify", "--quiet", name + "^{commit}", env=env
        )
        if code == 0:
            return name
    return None


def _runs_shell_text(command: str) -> bool:
    """Whether the command holds text that bash and shlex can read apart: a shell mark or `#` outside quotes, `$` or a backtick inside double quotes, or any backslash but a line end outside quotes."""
    if set(command).isdisjoint("'\"\\#"):
        return SHELL_MARKS.search(command) is not None
    quote = ""
    for index, letter in enumerate(command):
        if letter == "\\":
            if quote or command[index + 1 : index + 2] != "\n":
                return True
        elif quote:
            if quote == '"' and letter in "$`":
                return True
            quote = "" if letter == quote else quote
        elif letter in "'\"":
            quote = letter
        elif letter == "#" or (
            SHELL_MARKS.match(letter) and command[index - 1 : index] != "\\"
        ):
            return True
    return False


def _flag_positions(
    arguments: list[str], switches: tuple[str, ...] = SWITCHES
) -> list[int]:
    """Where gh or glab reads a flag: a flag that is not a switch takes the next word whole, even one that starts with `-`."""
    found, index = list[int](), 0
    while index < len(arguments):
        word = arguments[index]
        index += 1
        if word.startswith("-"):
            found.append(index - 1)
            spaced = len(word) == 2 or (word.startswith("--") and "=" not in word)
            index += spaced and word not in switches
    return found


def _dry_run(segment: list[str]) -> bool:
    """Whether gh reads `--dry-run` as a flag of this command, not as the value of a flag before it."""
    words = segment[3:]
    return any(words[index] == "--dry-run" for index in _flag_positions(words))


def pr_write_problem(
    command: str, cwd: str, root: Path, *, session: Path | None = None
) -> str | None:
    """Why a Bash command that opens a PR or sets its body is refused; None for any other command."""
    try:
        segments = command_segments(command)
    except ValueError:
        return f"a command that opens or edits a PR must be readable. {PASS_FORM}"
    if not any(_writes(segment) for segment in segments):
        return None
    glab = segments[0][:2] == ["glab", "mr"]
    form = GLAB_PASS_FORM if glab else PASS_FORM
    plain = len(segments) == 1 and (glab or segments[0][:2] == ["gh", "pr"])
    if not plain or _runs_shell_text(command):
        return f"this command opens or edits a PR inside other shell text. {form}"
    if not glab and _dry_run(segments[0]):
        return None
    arguments = shlex.split(command.replace("\\\n", ""))[3:]
    flags = _flag_positions(arguments, GLAB_SWITCHES if glab else SWITCHES)
    named = _value(arguments, flags, ("--repo", "-R"))
    env = _sibling_env(root, session)
    if named is not None and not (
        _this_repository(root, named, env)
        or (
            session is not None and session != root and _this_repository(session, named)
        )
    ):
        return None
    create = segments[0][2] in ("create", "new")
    drafts = ("--draft", "--wip") if glab else ("--draft", "-d")
    if create and any(
        _flag(arguments[index], drafts) and not arguments[index].endswith("=false")
        for index in flags
    ):
        return DRAFT
    path = _body_file(arguments, flags, create, glab)
    if path is None:
        file_flag = "--description-file" if glab else "--body-file"
        return f"the body must come from one `{file_flag}`. {form}"
    try:
        body = (Path(cwd) / path).read_text()
    except (OSError, UnicodeDecodeError):
        return f"the body file {path} cannot be read now. {form}"
    folder = (Path(cwd) / path).resolve().parent
    attached = {
        (Path(cwd) / value.partition("#")[0]).resolve()
        for value in _values(arguments, flags, "--attach")
    }
    base_flags = ("--target-branch", "-b") if glab else ("--base", "-B")
    base = _value(arguments, flags, base_flags[: 1 + (create or not glab)])
    head, unknown_edit_head = _head(arguments, flags, create, glab)
    checkout, unchecked_head = _pr_checkout(root, head, session, env)
    policy_root = checkout or root
    guarded = session is not None and policy_root != session
    from project_files import keeping

    with keeping("records", "pr_bases"):
        problem = (
            _unsent_picture(body, folder, attached, cwd, glab)
            or _body_problem(
                body,
                checkout,
                base,
                folder,
                unchecked_head,
                env=env if guarded else None,
            )
            or (
                _body_problem(body, session, base, folder)
                if unknown_edit_head and session is not None and session != root
                else None
            )
        )
        if problem or not create or glab:
            return problem
        head_folder = cwd if policy_root == root else str(policy_root)
        other = root if policy_root == session else session
        return base_problem(
            policy_root,
            head_folder,
            base,
            head,
            env=env,
            session=session,
        ) or (
            base_problem(other, head_folder, base, head, env=env, session=session)
            if other is not None and other != policy_root
            else None
        )


def _head(
    arguments: list[str], flags: list[int], create: bool, glab: bool
) -> tuple[str | None, bool]:
    if create:
        return (
            _value(
                arguments,
                flags,
                ("--source-branch", "-s") if glab else ("--head", "-H"),
            ),
            False,
        )
    switches = GLAB_SWITCHES if glab else SWITCHES
    operand = next(
        (
            word
            for index, word in enumerate(arguments)
            if index not in flags
            and (
                index - 1 not in flags
                or arguments[index - 1] in switches
                or "=" in arguments[index - 1]
            )
        ),
        None,
    )
    unknown = operand is not None and (operand.isdigit() or "://" in operand)
    return (None if unknown else operand), unknown


def _held_here(root: Path, head: str | None, env: dict[str, str] | None = None) -> bool:
    """Whether the PR head is the branch this checkout holds, so its diff is the PR's diff."""
    if head is None:
        return True
    _, current = _git(root, "symbolic-ref", "--short", "-q", "HEAD", env=env)
    return head.rsplit(":", 1)[-1] == current.strip()


def _pr_checkout(
    root: Path,
    head: str | None,
    session: Path | None,
    env: dict[str, str] | None = None,
) -> tuple[Path | None, str | None]:
    if session is None or session == root:
        return root, head
    if _held_here(root, head, env):
        return root, None
    if _held_here(session, head):
        return session, None
    return None, None


def _names_screen_paths(root: Path, *, guarded: bool = False) -> bool:
    """Whether the gates file names screen paths; a sibling policy must also be valid."""
    if guarded:
        from pr_text import load_pr_policy

        policy = load_pr_policy(root, guarded=True)
        return bool(policy and policy["ui_paths"])
    try:
        gates = json.loads((root / "hard-eng.gates.json").read_text())
        shipping = gates.get("shipping")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(shipping, dict) and bool(shipping.get("ui_paths"))


def _values(arguments: list[str], flags: list[int], name: str) -> list[str]:
    return [
        arguments[index + 1]
        if arguments[index] == name and index + 1 < len(arguments)
        else arguments[index].removeprefix(f"{name}=")
        for index in flags
        if arguments[index] == name or arguments[index].startswith(f"{name}=")
    ]


def _unsent_picture(
    body: str, folder: Path, attached: set[Path], cwd: str, glab: bool
) -> str | None:
    """Why a local picture path in a body that this command sends would reach the PR unshown: gh uploads only the files it names with `--attach`, and `glab mr` uploads none."""
    if "Before:" not in body and "After:" not in body:
        return None
    from ship_evidence import local_picture_links

    links = [folder / link for link in local_picture_links(body)]
    if glab and links:
        return (
            f"the description names the local picture {links[0]}, which `glab mr` does not upload; "
            f"upload it with `glab api -X POST projects/:id/uploads --form file=@{links[0]}` "
            "and put the returned `/uploads/...` link after its label."
        )
    missing = next((link for link in links if link.resolve() not in attached), None)
    if missing is None:
        return None
    return (
        f"the body names the local picture {missing}, which this command does not upload; "
        f"add `--attach {os.path.relpath(missing, cwd)}`."
    )


def pr_tool_problem(
    tool: str, tool_input: JsonObject, root: Path, cwd: str | None
) -> str | None:
    """Why a host's PR create or update tool call is refused; None when it sets no body and no draft, or names another repository."""
    body = tool_input.get("body")
    draft = tool_input.get("draft") is True
    if not PR_TOOL.search(tool) or not (draft or isinstance(body, str)):
        return None
    named = tool_input.get("repository")
    if isinstance(named, str) and named and not _this_repository(root, named):
        return None
    if draft:
        return DRAFT
    if not isinstance(body, str):
        return None
    head, base = tool_input.get("head"), tool_input.get("base")
    named_head = head if isinstance(head, str) else None
    named_base = base if isinstance(base, str) else None
    create = tool.endswith("create")
    if problem := _body_problem(body, root, named_base, head=named_head):
        return problem
    if cwd is None or not create:
        return None
    return base_problem(root, cwd, named_base, named_head)


def _body_problem(
    body: str,
    checkout: Path | None,
    base: str | None = None,
    pictures: Path | None = None,
    head: str | None = None,
    *,
    env: dict[str, str] | None = None,
) -> str | None:
    """The text rules, and CI's screen check when the project names screen paths and this checkout holds the PR head and its base; CI runs that check on every other PR."""
    from closing_words import closing_problems, unsent_closing
    from pr_text import body_problems, local_body_problems

    known, problems = None, list[str]()
    try:
        if (
            checkout is not None
            and _names_screen_paths(checkout, guarded=env is not None)
            and _held_here(checkout, head, env)
            and (base is None or (known := _known_base(checkout, base, env)))
        ):
            problems = local_body_problems(
                checkout,
                body,
                known,
                pictures,
                guarded=env is not None,
                env=env,
                so_far=problems,
            )
        else:
            problems += body_problems(body)
            if checkout:
                problems += closing_problems(body, *unsent_closing(checkout, base, env))
    except ValueError as error:
        if env is not None:
            from worktree_guard import add_findings

            add_findings(error, problems)
        raise
    return (
        f"{'\n'.join(problems)}\nFix the body, then run the command again."
        if problems
        else None
    )
