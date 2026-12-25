"""Hard Eng's Git hook launchers, and how to tell one from a project's own hook; it loads only `os`, so the command hook can read a hook file without loading the installer."""

import os

PYTHON_LAUNCHER = """#!/usr/bin/env python3
import subprocess
import sys

root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
sys.exit(subprocess.call([sys.executable, root + "/.hooks/hard-eng.py", "pre-push"]))
"""
SHELL_LAUNCHER = '#!/usr/bin/env sh\nexec python3 "$(git rev-parse --show-toplevel)/.hooks/hard-eng.py" pre-push\n'
CHAINED_LAUNCHER = """#!/usr/bin/env sh
original="$0.project"
input=$(mktemp) || exit 1
trap 'rm -f "$input"' EXIT
cat > "$input"
if [ -x "$original" ]; then
  "$original" "$@" < "$input" || exit $?
fi
python3 "$(git rev-parse --show-toplevel)/.hooks/hard-eng.py" pre-push < "$input"
"""


def husky_form(launcher: str, hook: str) -> str:
    return launcher.replace(
        f'if [ -x "{hook}" ]; then\n  "{hook}" "$@"',
        f'if [ -f "{hook}" ]; then\n  sh -e "{hook}" "$@"',
    )


HUSKY_CHAINED_LAUNCHER = husky_form(CHAINED_LAUNCHER, "$original")
RUN_PROJECT_HOOK = """#!/usr/bin/env sh
if [ -x "$0.project" ]; then
  "$0.project" "$@" || exit $?
fi
"""
PREPARE_WORKTREE = """common=$(git rev-parse --path-format=absolute --git-common-dir)
case "$common" in */.git) runner="${common%/.git}/.hooks/ship_actions.py" ;; *) exit 0 ;; esac
[ ! -f "$runner" ] || python3 "$runner" "$(git rev-parse --show-toplevel)" || echo "Hard Eng could not prepare this worktree." >&2
"""
OLD_WORKTREE_LAUNCHER = (
    RUN_PROJECT_HOOK + 'case "$1" in ""|*[!0]*) exit 0 ;; esac\n' + PREPARE_WORKTREE
)
OLD_HUSKY_WORKTREE_LAUNCHER = husky_form(OLD_WORKTREE_LAUNCHER, "$0.project")
WORKTREE_LAUNCHER = (
    RUN_PROJECT_HOOK
    + """case "${0##*/}" in
post-merge) old=ORIG_HEAD ;;
post-rewrite) [ "$1" = rebase ] || exit 0; old=ORIG_HEAD ;;
*) case "$1" in ""|*[!0]*) [ "$3" = 1 ] || exit 0; old=$1 ;; *) old= ;; esac ;;
esac
if [ -n "$old" ]; then
  [ -f .gitmodules ] || exit 0
  git diff-tree -r "$old" HEAD 2>/dev/null | grep -Eq '^:(160000 |[0-7]+ 160000 )' || exit 0
  [ "$old" = ORIG_HEAD ] || [ ! -s "$(git rev-parse --git-path rebase-merge/git-rebase-todo)" ] || exit 0
  [ ! -f .hooks/submodules.py ] || python3 .hooks/submodules.py "$old" HEAD
  exit 0
fi
"""
    + PREPARE_WORKTREE
)
HUSKY_WORKTREE_LAUNCHER = husky_form(WORKTREE_LAUNCHER, "$0.project")
LAUNCHERS = {
    PYTHON_LAUNCHER,
    SHELL_LAUNCHER,
    CHAINED_LAUNCHER,
    HUSKY_CHAINED_LAUNCHER,
    WORKTREE_LAUNCHER,
    HUSKY_WORKTREE_LAUNCHER,
    OLD_WORKTREE_LAUNCHER,
    OLD_HUSKY_WORKTREE_LAUNCHER,
}
HUSKY_SHIM = '#!/usr/bin/env sh\n. "$(dirname "$0")/h"'


def is_own(root: str | os.PathLike[str], hook: str | os.PathLike[str]) -> bool:
    if os.path.islink(hook):
        return os.path.realpath(hook) == os.path.join(
            os.path.realpath(root), ".hooks", "hard-eng.py"
        )
    if not os.path.isfile(hook):
        return False
    with open(hook, errors="replace") as text:
        return text.read() in LAUNCHERS


def hook_identity(hook: str | os.PathLike[str]) -> str:
    """One name for a hook file in each spelling of its folder: links in the folders above it are followed, a link that is the hook itself is not."""
    folder, name = os.path.split(os.fspath(hook).rstrip("/"))
    return os.path.join(os.path.realpath(folder), name)


def project_hook(
    root: str | os.PathLike[str],
    owner: str | os.PathLike[str],
    hook: str | os.PathLike[str],
) -> str:
    """The hook Git really runs: Husky's own `.husky/_` hook in `owner` runs the project's hook of the same name in `root`'s `.husky`; Husky finds it two folder names above its own path, so a link to `_` in another folder runs none."""
    folder, name = os.path.split(hook)
    while folder.endswith("/."):
        folder = folder[:-2].rstrip("/")
    husky = os.path.join(owner, ".husky")
    if (
        hook_identity(hook) != hook_identity(os.path.join(husky, "_", name))
        or os.path.realpath(os.path.dirname(folder)) != os.path.realpath(husky)
        or os.path.islink(hook)
    ):
        return os.fspath(hook)
    if not os.path.isfile(hook):
        return os.fspath(hook)
    with open(hook) as text:
        shim = text.read().rstrip("\n") == HUSKY_SHIM
    if shim and os.path.isfile(os.path.join(folder, "h")):
        return os.path.join(root, ".husky", name)
    return os.fspath(hook)
