import os
from collections.abc import Callable, Sequence

ENDS = ("&&", ";", "\n")
SPACES = " \t"
WORD_ENDS = frozenset(" \t\n;&|<>()")
# Below `command_guard.TIME_LIMIT`, so the refusal is written before that clock ends the hook.
BUDGET = 3.0
COLLECT = 0.2
RETRY_FLOOR = 1.0
LINE_WIDTH = 160
NULL: list[int] = []


class GuardedGitError(ValueError):
    """A guarded check that ran out of time, could not start Git, or got an exit that no call accepts; its text is the refusal sentence."""

    def __init__(self, cause: str, detail: str = "") -> None:
        self.cause = cause
        self.detail = detail
        self.found: list[str] = []
        super().__init__(self.sentence())

    def with_found(self, found: list[str]) -> None:
        """Name the problems that the check found before it stopped."""
        self.found = [*found, *self.found]
        self.args = (self.sentence(),)

    def sentence(self) -> str:
        seconds = f"{BUDGET:g} second{'' if BUDGET == 1 else 's'}"
        what = {
            "budget": f"The check of the other checkout ran out of time after {seconds}",
            "failed": f"Git failed while checking the other checkout ({self.detail})",
            "start": f"Git could not start for the check of the other checkout ({self.detail})",
        }[self.cause]
        if self.found:
            early = (
                " and stopped early"
                if self.cause == "budget"
                else ", so the check stopped early"
            )
            return (
                f"{what}{early}. It found these problems so far: {'; '.join(self.found)}. "
                "Fix them, then run the command again, or run it from that checkout's own session."
            )
        if self.cause == "budget":
            return f"{what}, so nothing was judged. Run the command again, or run it from that checkout's own session."
        return (
            f"{what}, so nothing was judged. Fix the Git setup that the error names, "
            "or run the command from that checkout's own session."
        )


def pass_refusal(error: Exception) -> None:
    """Raise `error` again when it is a guarded check's refusal, so that no catch turns it into a finding."""
    if isinstance(error, GuardedGitError):
        raise error


def add_findings(error: Exception, found: list[str]) -> None:
    """Name in a guarded check's refusal the problems found before it; any other error stays as it is."""
    if isinstance(error, GuardedGitError):
        error.with_found(found)


def error_line(text: str) -> str:
    """The last line of Git's error text, with no control characters and at most `LINE_WIDTH` characters."""
    lines = [line for line in text.splitlines() if line.strip()]
    kept = "".join(
        letter for letter in (lines[-1] if lines else "") if letter.isprintable()
    )
    return kept.strip()[:LINE_WIDTH]


def time_left() -> float:
    """The time left before the deadline: the budget from the hook start, or the whole budget outside the hook."""
    import time

    from command_guard import STARTED

    return (
        (time.monotonic() if STARTED is None else STARTED) + BUDGET - time.monotonic()
    )


def guarded_bytes(
    command: Sequence[str],
    cwd: os.PathLike[str] | str,
    env: dict[str, str],
    *,
    data: bytes | None = None,
    answers: tuple[int, ...] = (0, 1),
) -> tuple[int, bytes, str]:
    """The one way a guarded check starts Git: closed standard input (or `data` on a pipe), its own process group, the time left, and an exit in `answers`; the exit, the output as Git wrote it, and the error text."""
    import signal
    import subprocess

    left = time_left()
    if left <= 0:
        raise GuardedGitError("budget")
    if not NULL:
        NULL.append(os.open(os.devnull, os.O_RDONLY))
    try:
        process = subprocess.Popen(
            list(command),
            cwd=cwd,
            env=env,
            stdin=NULL[0] if data is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as error:
        raise GuardedGitError("start", error_line(str(error))) from error
    try:
        out, err = process.communicate(data, timeout=left)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.communicate(timeout=COLLECT)
        except subprocess.TimeoutExpired:
            # A child outside the group keeps the output open; the refusal does not wait for it.
            for pipe in (process.stdin, process.stdout, process.stderr):
                if pipe is not None:
                    pipe.close()
        raise GuardedGitError("budget") from None
    said = err.decode(errors="replace")
    if process.returncode not in answers:
        raise GuardedGitError(
            "failed", error_line(said) or f"exit {process.returncode}"
        )
    return process.returncode, out, said


def guarded_run(
    command: Sequence[str],
    cwd: os.PathLike[str] | str,
    env: dict[str, str],
    *,
    answers: tuple[int, ...] = (0, 1),
    errors: str = "strict",
) -> tuple[int, str, str]:
    """`guarded_bytes` with the output as text: UTF-8 decoded with `errors`, every line end a line feed."""
    code, out, said = guarded_bytes(command, cwd, env, answers=answers)
    text = out.decode(errors=errors).replace("\r\n", "\n").replace("\r", "\n")
    return code, text, said


def guarded_output(
    command: Sequence[str],
    cwd: os.PathLike[str] | str,
    env: dict[str, str],
    answers: tuple[int, ...] = (0,),
) -> str:
    """The output of `guarded_run`; an exit in `answers` other than 0 raises `CalledProcessError`, and 128 there refuses unless the last word is a missing name."""
    from subprocess import CalledProcessError

    code, out, said = guarded_run(command, cwd, env, answers=answers)
    if code == 128:
        missing_name(cwd, command[-1], env, said)
    if code:
        raise CalledProcessError(code, command, out, said)
    return out


def guarded_text(
    root: os.PathLike[str] | str, reference: str, name: str, env: dict[str, str]
) -> str | None:
    """The text of the file `name` at `reference`; none when it is absent there or no file."""
    listing = ["git", "ls-tree", "-z", "--full-tree", reference, "--", name]
    entry = guarded_output(listing, root, env)
    kind, _, rest = entry.partition(" ")[2].partition(" ")
    if kind != "blob":
        return None
    blob = ["git", "cat-file", "blob", rest.partition("\t")[0]]
    return guarded_output(blob, root, env)


def missing_name(
    root: os.PathLike[str] | str, name: str, env: dict[str, str], said: str
) -> None:
    """After a Git exit 128 on `name`: return when Git's error text `said`, or else a second question, tells that the name is missing; refuse with that text when it exists, as then the checkout is broken."""
    if said.strip() == f"fatal: Not a valid object name {name}":
        return
    verify = ["git", "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"]
    if guarded_run(verify, root, env)[0] == 0:
        raise GuardedGitError("failed", error_line(said) or "exit 128")


def _leading_cd(command: str, cwd: str) -> tuple[str, str] | None:
    """Where the rest of a command that starts with a plain, quoted or `-P` `cd` runs, and that rest; None for any other form, or when the rest does not run."""
    rest = command[3:].lstrip(SPACES)
    physical = rest[:3] == "-P "
    if physical:
        rest = rest[3:].lstrip(SPACES)
    if rest[:1] in ("'", '"'):
        end = rest.find(rest[0], 1)
        if end < 0:
            return None
        folder, rest = rest[1:end], rest[end + 1 :]
    else:
        size = next(
            (at for at, letter in enumerate(rest) if letter in WORD_ENDS), len(rest)
        )
        folder, rest = rest[:size], rest[size:]
    rest = rest.lstrip(SPACES)
    if rest[:1] == "#":
        rest = rest[rest.find("\n") :] if "\n" in rest else ""
    mark = next((mark for mark in ENDS if rest.startswith(mark)), "")
    tail = rest[len(mark) :].strip() if mark else ""
    if not folder or not tail or any(letter in folder for letter in "$`\\"):
        return None
    target = os.path.join(cwd, os.path.expanduser(folder))
    target = os.path.realpath(target) if physical else os.path.normpath(target)
    if os.path.isdir(target):
        return target, tail
    return None if mark == "&&" else (cwd, tail)


def _gitdir(root: str) -> str | None:
    """The Git folder that a linked worktree's `.git` file names."""
    try:
        with open(os.path.join(root, ".git")) as handle:
            line = handle.read().strip()
    except OSError:
        return None
    if not line.startswith("gitdir: "):
        return None
    return os.path.realpath(os.path.join(root, line.removeprefix("gitdir: ")))


def _common(root: str) -> str | None:
    marker = os.path.join(root, ".git")
    if os.path.isdir(marker):
        return os.path.realpath(marker)
    if (gitdir := _gitdir(root)) is None:
        return None
    try:
        with open(os.path.join(gitdir, "commondir")) as handle:
            return os.path.realpath(os.path.join(gitdir, handle.read().strip()))
    except OSError:
        return None


def _member(root: str, common: str) -> bool:
    """Whether `root` is a worktree that the session repository registers, read from files alone."""
    marker = os.path.join(root, ".git")
    if os.path.islink(marker):
        return False
    if os.path.isdir(marker):
        return os.path.realpath(marker) == common
    gitdir = _gitdir(root)
    if gitdir is None or os.path.dirname(gitdir) != os.path.join(common, "worktrees"):
        return False
    try:
        with open(os.path.join(gitdir, "gitdir")) as handle:
            back = handle.read().strip()
    except OSError:
        return False
    return os.path.realpath(os.path.join(gitdir, back)) == os.path.realpath(marker)


def _payload(
    payload: dict[str, object], command: str, folder: str
) -> dict[str, object]:
    """The same payload, acting in `folder` with `command`."""
    moved = dict(payload)
    call = payload.get("toolCall")
    if isinstance(call, dict) and isinstance(args := call.get("args"), dict):
        moved["toolCall"] = {
            **call,
            "args": {**args, "CommandLine": command, "Cwd": folder},
        }
    else:
        tool_input = payload.get("tool_input")
        moved["tool_input"] = {
            **(tool_input if isinstance(tool_input, dict) else {}),
            "command": command,
        }
    if "cwd" in payload or "toolCall" not in payload:
        moved["cwd"] = folder
    return moved


def judge(
    payload: dict[str, object],
    command: str,
    cwd: str,
    decide: Callable[[object, str], dict[str, object] | None],
) -> dict[str, object] | None:
    from command_guard import sibling_context

    if (found := _leading_cd(command, cwd)) is None:
        return None
    folder, tail = found
    root = sibling_context(folder)
    return decide(_payload(payload, tail, folder), root) if root is not None else None


def registered_sibling(root: str, session: str) -> bool:
    common = _common(session)
    return common is not None and _member(root, common)


def guarded_git_env() -> dict[str, str]:
    env = {
        **os.environ,
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    }
    env.pop("GIT_CONFIG_PARAMETERS", None)
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    for key, value in (
        ("core.hooksPath", os.devnull),
        ("diff.autoRefreshIndex", "false"),
        ("core.fsmonitor", ""),
    ):
        env[f"GIT_CONFIG_KEY_{count}"] = key
        env[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return env


def guarded_diff_command() -> tuple[str, ...]:
    from project_files import GIT_LISTING

    return (
        *GIT_LISTING,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--submodule=short",
        "--ignore-submodules=dirty",
    )


def guarded_diff_env(
    root: os.PathLike[str], env: dict[str, str] | None = None
) -> dict[str, str]:
    """`env` (or a new guarded environment) completed for the compares in `root`, read once."""
    base = guarded_git_env() if env is None else env
    _, configured, _ = guarded_run(
        [
            "git",
            "config",
            "--null",
            "--name-only",
            "--get-regexp",
            r"^filter\..*\.(clean|smudge|process|required)$",
        ],
        root,
        base,
    )
    env = dict(base)
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    for key in filter(None, configured.split("\0")):
        value = "false" if key.endswith(".required") else ""
        env[f"GIT_CONFIG_KEY_{count}"] = key
        env[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    env["GIT_CONFIG_COUNT"] = str(count)
    return env
