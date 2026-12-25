"""Native context/completion responses; Git records scope, never gate results."""

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from claude_files import claude_files
from gate_config import JsonObject, JsonValue, nonproduction_source, repository_files
from hook_launchers import project_hook
from project_files import (
    GIT_LISTING,
    LEFT_OUT,
    NIGHTLY_UNCONFIGURED,
    PROBLEMS_HEADER,
    keeping,
    left_out,
    problem_note,
)

if TYPE_CHECKING:
    from taken_plans import Again

HOOK_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,200}")
CLAUDE_WRAPPERS = frozenset({"CLAUDE.md", "CLAUDE.local.md"})

UNCHANGED_PASS = "Hard Eng: unchanged since last passing check; not rerun."
SHIP_CLAIM = re.compile(r"^[*_ ]*Ready for ship[*_]*\s*[—–-]", re.MULTILINE)


def replaces_agents(path: Path) -> bool:
    return path.is_symlink() or path.exists()


def instruction_suffix(content: str) -> str:
    end = "<!-- hard-eng:end -->\n"
    if (
        content.startswith("<!-- hard-eng:start -->\n")
        and content.endswith(end)
        and content.count("<!-- hard-eng:end -->") == 1
    ):
        return ""
    return content.split(end + "\n", 1)[-1]


def preserved_instructions(root: Path, base: str, names: set[str]) -> bool:
    for name in names & {"AGENTS.md", "CLAUDE.md", "AGENTS.override.md"}:
        blob = f"{base}:{name}"
        original = subprocess.run(
            ["git", "show", blob],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        ).stdout
        if not (root / name).is_file() or instruction_suffix(
            original
        ) != instruction_suffix((root / name).read_text()):
            return False
    return True


def configure_instructions(
    root: Path, source: Path, previous: Path | None, changes: dict[str, str]
) -> list[str]:
    from update import contained

    start, end = "<!-- hard-eng:start -->", "<!-- hard-eng:end -->"
    instructions = {
        "AGENTS.md": (source / "AGENTS.md").read_text().rstrip(),
    }
    listed = claude_files(root)
    retired: list[str] = []
    replacing: list[str] = []
    for name in sorted(
        name
        for name in {*listed, "CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"}
        if Path(name).name in CLAUDE_WRAPPERS and replaces_agents(root / name)
    ):
        path = root / name
        linked = path.is_symlink() and path.resolve() in {
            (root / "AGENTS.md").resolve(),
            path.with_name("AGENTS.md").resolve(),
        }
        imported = (
            not path.is_symlink()
            and path.is_file()
            and path.read_text().strip()
            in {
                CLAUDE_IMPORT.strip(),
                "@AGENTS.md",
                (CLAUDE_IMPORT + "@AGENTS.md").strip(),
                "@.agents/hard-eng/current/AGENTS.md",
            }
        )
        if linked or imported:
            if not contained(root, path):
                raise ValueError(
                    f"{name} is reached through a linked directory; preserve and review its shared instructions before retiring it"
                )
            retired.append(name)
        else:
            replacing.append(name)
    if replacing:
        raise ValueError(
            "Repository CLAUDE instructions prevent native AGENTS.md loading: "
            + ", ".join(replacing)
            + "; review their rules and imports, move shared guidance to the matching AGENTS.md, "
            "keep private/local guidance out of tracked files, then remove these CLAUDE files and rerun setup"
        )
    ancestors = [
        parent / name
        for parent in root.parents
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md")
        if replaces_agents(parent / name)
        and not (parent == Path.home() and name == ".claude/CLAUDE.md")
    ]
    if ancestors:
        raise ValueError(
            "Ancestor CLAUDE instructions prevent native AGENTS.md loading: "
            + ", ".join(map(str, ancestors))
            + "; review their rules and imports at their owning directory before retiring them; "
            "setup cannot change instruction files outside the target repository"
        )
    if (root / "AGENTS.override.md").exists():
        instructions["AGENTS.override.md"] = (
            "Read and follow [shared instructions](AGENTS.md) before repository work."
        )
    for name, content in instructions.items():
        target = root / name
        existing = target.read_bytes().decode("utf-8") if target.exists() else ""
        if start in existing or end in existing:
            old = (
                ((previous or source) / name).read_text().rstrip()
                if name == "AGENTS.md"
                else content
            )
            prefix = f"{start}\n{old}\n{end}\n\n"
            existing = prefix if existing == prefix.removesuffix("\n") else existing
            if (
                existing.count(start) != 1
                or existing.count(end) != 1
                or not existing.startswith(prefix)
            ):
                raise ValueError(
                    f"Local Hard Eng instructions differ or have conflicting markers in {name}; preserve them and resolve before replacing them"
                )
            existing = existing[len(prefix) :]
        changes[name] = f"{start}\n{content}\n{end}\n" + (
            f"\n{existing}" if existing else ""
        )
    return retired


def project_pre_push(root: Path, hook: Path) -> Path:
    """Validate repository hook ownership and preserve Husky's forwarding shim.

    A linked worktree may run the hooks of the repository's common checkout.
    """
    owner = root
    if not hook.parent.resolve().is_relative_to(root.resolve()):
        common = Path(
            subprocess.check_output(
                ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                cwd=root,
                text=True,
            ).strip()
        ).resolve()
        directory = hook.parent.resolve()
        if directory != common / "hooks":
            if common.name != ".git" or not directory.is_relative_to(common.parent):
                origin = (
                    subprocess.run(
                        ["git", "config", "--show-origin", "core.hooksPath"],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    .stdout.strip()
                    .replace("\t", " as ")
                )
                raise ValueError(
                    f"Git hooks point outside this repository: {directory} is not under {root}"
                    + (f" (core.hooksPath set in {origin})" if origin else "")
                )
            owner, hook = common.parent, directory / hook.name
    return Path(project_hook(root, owner, hook))


def hook_events(agent: str) -> dict[str, str]:
    if agent not in HOOK_FILES:
        raise ValueError("Unsupported native agent; use Claude, Codex or Antigravity")
    return {"session": "SessionStart", "stop": "Stop"}


def owned_hook_entry(
    agent: str,
    event: str,
    command: str,
    timeout: int,
    status_message: str | None = None,
) -> JsonObject:
    """Build one exact managed hook entry for setup and legacy migration."""
    call = f"{command} {event} {agent}"
    handler: JsonObject = {"type": "command", "command": call, "timeout": timeout}
    if status_message is not None:
        handler["statusMessage"] = status_message
    return {"hooks": [handler]}


HOOK_TIMEOUTS = {"session": 60, "stop": 3600}
OLD_TOOL_COMMAND = 'python3 "$(git rev-parse --show-toplevel 2>/dev/null)/.hooks/{}.py" 2>/dev/null || true'
TOOL_COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/.hooks/{}.py" 2>/dev/null || true'
POLL_COMMAND = TOOL_COMMAND.format("polling")
POLL_HOOK: JsonObject = {
    "matcher": "Bash",
    "hooks": [{"type": "command", "command": POLL_COMMAND, "timeout": 5}],
}
PREVIEW_COMMAND = TOOL_COMMAND.format("previews")
PREVIEW_HOOK: JsonObject = {
    "matcher": "Artifact",
    "hooks": [{"type": "command", "command": PREVIEW_COMMAND, "timeout": 5}],
}
PR_TOOL_HOOK: JsonObject = {
    "matcher": "mcp__.*pull_request_(create|update)",
    "hooks": [{"type": "command", "command": POLL_COMMAND, "timeout": 5}],
}
QUESTION_HOOK: JsonObject = {**POLL_HOOK, "matcher": "AskUserQuestion"}
CLAUDE_TOOL_HOOKS = [POLL_HOOK, PR_TOOL_HOOK, PREVIEW_HOOK, QUESTION_HOOK]
# Its own script: hard-eng.py loads gate_runner, which loads every gate module.
FAILURE_COMMAND = TOOL_COMMAND.format("failures")
FAILURE_HOOK: JsonObject = {
    "hooks": [{"type": "command", "command": FAILURE_COMMAND, "timeout": 5}]
}
CODEX_HOOK_STATUS = {
    "session": "Hard Eng: updating project setup",
    "stop": "Hard Eng: verifying changes",
}


def _old_tool_entry(script: str, matcher: str | None) -> JsonObject:
    handler: JsonObject = {
        "type": "command",
        "command": OLD_TOOL_COMMAND.format(script),
        "timeout": 5,
    }
    return {"matcher": matcher, "hooks": [handler]} if matcher else {"hooks": [handler]}


def _remove_owned_entry(hooks: JsonObject, native: str, owned: JsonObject) -> None:
    entries = hooks.get(native)
    if not isinstance(entries, list) or owned not in entries:
        return
    while owned in entries:
        entries.remove(owned)
    if not entries:
        del hooks[native]


def remove_routine_hooks(current: JsonObject, agent: str, command: str) -> None:
    """Remove only registrations previously installed by us, including old-generation scripts."""
    hooks = current.get("hooks", {})
    if not isinstance(hooks, dict):
        raise TypeError("Conflicting hooks: expected an object")
    for event, native in (
        ("prompt", "UserPromptSubmit"),
        ("tool", "PostToolUse"),
        ("failure", "PostToolUseFailure"),
    ):
        call = f"{command} {event} {agent}"
        owned: JsonObject = {
            "hooks": [{"type": "command", "command": call, "timeout": 10}]
        }
        _remove_owned_entry(hooks, native, owned)
    if agent == "claude":
        for native, script, matcher in (
            ("PreToolUse", "polling", "Bash"),
            ("PreToolUse", "previews", "Artifact"),
            ("PostToolUseFailure", "failures", None),
        ):
            _remove_owned_entry(hooks, native, _old_tool_entry(script, matcher))
    if agent == "codex":
        for event in CODEX_HOOK_STATUS:
            _remove_owned_entry(
                hooks,
                hook_events(agent)[event],
                owned_hook_entry(agent, event, command, 3600),
            )
    status = CODEX_HOOK_STATUS["session"] if agent == "codex" else None
    _remove_owned_entry(
        hooks,
        hook_events(agent)["session"],
        owned_hook_entry(agent, "session", command, 3600, status_message=status),
    )
    remove_old_generation(hooks)
    if current.get("outputStyle") == "Plain English":
        del current["outputStyle"]


CODEX_RULES_FILE = ".codex/rules/hard-eng.rules"
HOOK_FILES = {
    "claude": ".claude/settings.json",
    "codex": ".codex/hooks.json",
    "agy": ".agents/hooks.json",
}


CLAUDE_ATTRIBUTION = re.compile(
    r"^(?:Co-Authored-By:.*noreply@anthropic\.com|Claude-Session:.*"
    r"|[ \t]*(?:🤖[ \t]*|_)?Generated (?:with|by) \[Claude Code\]\(.*|https://claude\.ai/code/session_\S+)",
    re.IGNORECASE | re.MULTILINE,
)


def attribution_off(root: Path, kind: str) -> bool:
    try:
        settings = json.loads((root / HOOK_FILES["claude"]).read_text())
    except (OSError, ValueError):
        return False
    attribution = settings.get("attribution") if isinstance(settings, dict) else None
    return isinstance(attribution, dict) and attribution.get(kind) == ""


def without_attribution_footer(text: str) -> str:
    """The cloud GitHub proxy appends this footer to every PR body it writes."""
    lines = text.rstrip().splitlines()
    end = len(lines)
    while end and (
        CLAUDE_ATTRIBUTION.search(lines[end - 1])
        or lines[end - 1].strip() in {"", "---"}
    ):
        end -= 1
    if not any(CLAUDE_ATTRIBUTION.search(line) for line in lines[end:]):
        return text
    return "\n".join(lines[:end]) + "\n"


def reject_attribution(
    root: Path, kind: str, text: str, where: str, error: type[ValueError] = ValueError
) -> None:
    """Enforce the committed Claude setting that turns this attribution off."""
    if not attribution_off(root, kind):
        return
    if found := CLAUDE_ATTRIBUTION.search(text):
        raise error(
            f"{where} has Claude attribution, which .claude/settings.json turns off: "
            f"{found.group().strip()}"
        )


CLAUDE_IMPORT = "<!-- hard-eng:start -->\n@AGENTS.md\n<!-- hard-eng:end -->\n\n"
OLD_GENERATION_SCRIPT = re.compile(r"\.hard-eng\b|\.agents/hard-eng/")


def _old_generation(handler: JsonValue) -> bool:
    if not isinstance(handler, dict):
        return False
    calls = [
        handler[key] for key in ("command", "bash", "powershell") if key in handler
    ]
    obsolete = any(
        isinstance(call, str) and OLD_GENERATION_SCRIPT.search(call) for call in calls
    )
    legacy = (
        r'(?:bash|sh) (?:"\$\((?:env -u GIT_DIR )?git rev-parse --show-toplevel\)/|[^ \n;&|"\']*/)?'
        r'(?:\.hard-eng/(?:bootstrap|hook)\.sh|\.agents/hard-eng/current/scripts/hooks/agent-hook\.sh)"?(?: [a-z-]+)*'
    )
    if obsolete and any(
        not isinstance(call, str) or not re.fullmatch(legacy, call) for call in calls
    ):
        raise ValueError(
            "Legacy Hard Eng hook contains custom commands; preserve the separate project checks and remove the retired command before setup."
        )
    return obsolete


def remove_old_generation(hooks: JsonObject) -> None:
    for native, entries in list(hooks.items()):
        if isinstance(entries, list):
            kept = _without_old_generation(entries)
            if not kept and entries:
                del hooks[native]
            elif kept != entries:
                hooks[native] = kept


def _without_old_generation(entries: list[JsonValue]) -> list[JsonValue]:
    kept: list[JsonValue] = []
    for entry in entries:
        inner = entry.get("hooks") if isinstance(entry, dict) else None
        if isinstance(entry, dict) and isinstance(inner, list):
            handlers = [item for item in inner if not _old_generation(item)]
            if handlers:
                kept.append(
                    entry if handlers == inner else {**entry, "hooks": handlers}
                )
        elif not _old_generation(entry):
            kept.append(entry)
    return kept


def learning_context(event: str) -> str:
    return f"HE Learn ({event}): repeat failure or lasting decision → .agents/skills/he-learn/SKILL.md; else continue."


def context_output(native: str, message: str) -> JsonObject:
    return {
        "hookSpecificOutput": {
            "hookEventName": native,
            "additionalContext": message,
        }
    }


def session_state(root: Path, payload: JsonObject) -> Path | None:
    identifier = payload.get(
        "session_id", payload.get("sessionId", payload.get("conversationId"))
    )
    if not isinstance(identifier, str) or not HOOK_IDENTIFIER.fullmatch(identifier):
        return None
    return root / ".hard-eng/sessions" / (identifier + ".json")


def live_siblings(state: Path) -> list[str]:
    """Refresh this session's state time, then list the other states written in the last 30 minutes; no file opened."""
    with suppress(OSError), os.scandir(state.parent) as entries:
        os.utime(state)
        late, found = time.time() - 1800, [e for e in entries if e.name[-5:] == ".json"]
        return [
            e.path for e in found if e.path != str(state) and e.stat().st_mtime > late
        ]
    return []


def untracked(root: Path) -> list[str]:
    listing = [*GIT_LISTING, "ls-files", "-z", "--others", "--exclude-standard"]
    return subprocess.check_output([*listing, *left_out()], cwd=root, text=True).split(
        "\0"
    )


def dirty_files(
    root: Path, base: str, others: Callable[[], list[str]] | None = None
) -> dict[str, str]:
    """Content hash of each file differing from base; absent files hash to ''."""
    listing = ["git", "diff", "--name-only", "-z", base, "--"]
    names = subprocess.check_output([*listing, *left_out()], cwd=root, text=True).split(
        "\0"
    )
    names += others() if others else untracked(root)
    digests = dict.fromkeys(set(names) - {""}, "")
    for name in digests:
        if (root / name).is_file():
            import hashlib

            with (root / name).open("rb") as file:
                digests[name] = hashlib.file_digest(file, "sha256").hexdigest()
    return digests


def gate_status(root: Path) -> str:
    """Say whether `check` can start, so an install never looks active while broken."""
    from gate_config import SOURCE_FILE, load_groups

    failures = (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError)
    try:
        load_groups(root, starting=True)
        status = "Gates: ok."
    except ModuleNotFoundError as error:
        if error.name != "yaml":
            raise
        status = "Gates: not checked at session start — this python3 has no PyYAML; `check` installs it and runs them."
    except failures as error:
        first, _, rest = str(error).strip().partition("\n")
        more = " (`python3 .hooks/hard-eng.py check` prints the rest)" if rest else ""
        status = "Gates: not runnable — " + " ".join(first.split()) + more
    if NIGHTLY_UNCONFIGURED[0] is not root and "not runnable" not in status:
        from project_files import nightly_status

        status += nightly_status(root)
    try:
        pending: list[str] = [
            line[3:]
            for line in subprocess.check_output(
                [
                    *GIT_LISTING,
                    "--no-optional-locks",
                    "status",
                    "--porcelain",
                    "--untracked-files=all",
                    "--",
                    ".hooks",
                    ".agents/skills",
                    "hard-eng.gates.json",
                    ".husky/pre-push",
                ],
                cwd=root,
                text=True,
            ).splitlines()
        ]
    except (OSError, subprocess.SubprocessError):
        pending = []
    if pending and (root / SOURCE_FILE).exists():
        from update import install_paths

        status += (
            " Uncommitted Hard Eng paths block updates + new worktrees; commit: "
            + install_paths(pending)
        )
    return status


def record_session(root: Path, payload: JsonObject) -> bool:
    """Save the session's Git base before a background update can move HEAD."""
    from project_files import background, clean_tree, log_size

    state = session_state(root, payload)
    if state is None or state.exists():
        return True
    failures = (OSError, subprocess.SubprocessError)
    try:
        tree = clean_tree(root)
        if tree is None:
            return False
        state.parent.mkdir(parents=True, exist_ok=True)
        others = None if tree[1] else background(lambda: untracked(root), failures)
        dirty = dirty_files(root, tree[0], others) if others else {}
        saved = {
            "base": tree[0],
            "dirty": dirty,
            "started": time.time(),
            "log_size": log_size(root),
        }
        state.write_text(json.dumps(saved))
    except failures:
        return False
    return True


def session_context(root: Path, payload: JsonObject) -> str:
    from project_files import background
    from update_runner import failed_update, start_update

    failures = (OSError, ValueError, subprocess.SubprocessError)
    gates, scan = background(lambda: gate_status(root), (*failures, TypeError)), None
    if os.name == "posix":
        from process_group import process_table, stop_idle_codex_brokers

        scan = background(process_table, failures)
    recorded = record_session(root, payload)
    try:
        messages = [start_update(root)]
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        messages = [failed_update(error)]
    from hook_chain import restore_note

    if note := restore_note(root):
        messages.append(note)
    if (state := session_state(root, payload)) and live_siblings(state):
        from shared_checkout import START_WARNING

        messages.append(START_WARNING)
    messages.append(gates())
    if scan is not None:
        try:
            brokers, processes = stop_idle_codex_brokers(scan())
        except failures as error:
            messages.append(f"Idle Codex broker cleanup failed: {error}")
            brokers = processes = 0
        if brokers:
            messages.append(
                f"Stopped {brokers} idle Codex brokers ({processes} processes)."
            )
    messages.append(
        "Open the task's skill first: he-plan, he-build, he-ship or code-review. "
        "Tests fail before your edits → fix only that and stop; the feature waits until that fix merges."
    )
    if not recorded:
        messages.append("Session revision unavailable → full checks.")
    messages.append(
        "MCPs: use when relevant; verify a real call before relying (registration ≠ ready); unavailable → warn + continue."
    )
    messages.append(learning_context("start/resume"))
    return "\n".join(messages)


def integrated_services(root: Path, files: list[Path] | None = None) -> list[str]:
    import supabase_setup as sb
    from forge import detect_forge
    from source_scan import JAVASCRIPT

    patterns = {
        "Sentry": r"(?:from\s+['\"]@sentry/|require\(['\"]@sentry/|import\s+sentry_sdk|from\s+sentry_sdk\b|package:sentry(?:_flutter)?/)",
        "Appwrite": r"(?:from\s+['\"](?:node-)?appwrite['\"]|require\(['\"](?:node-)?appwrite['\"]|from\s+appwrite\b|import\s+appwrite\b|package:(?:dart_)?appwrite/)",
        "Dart": r"\b(?:import|export)\s+['\"](?:dart:|package:)",
    }
    suffixes = {".py", ".dart", *JAVASCRIPT}
    files = repository_files(root) if files is None else files
    scopes = sb.supabase_deno_alias_scopes(root, files)
    found = {"Trello"} if (root / "trello.json").is_file() else set()
    if detect_forge(root) == "gitlab":
        found.add("GitLab")
    for path in files:
        relative = path.relative_to(root)
        if nonproduction_source(relative) or {".agents", ".claude", ".hooks"} & set(
            relative.parts
        ):
            continue
        if path.name == "pubspec.yaml":
            found.add("Dart")
        if path.name in {"appwrite.json", "appwrite.config.json"}:
            found.add("Appwrite")
        if sb.is_supabase_config(relative):
            found.add("Supabase")
        if path.suffix in suffixes:
            source = path.read_text(errors="replace")
            found.update(
                name for name, pattern in patterns.items() if re.search(pattern, source)
            )
            if sb.uses_supabase(source, path.suffix, sb.deno_aliases_for(path, scopes)):
                found.add("Supabase")
    return sorted(found)


def check_words(base: str, building: bool) -> list[str]:
    stage = ["--plan-stage", "Ready"] if building else []
    return ["check", "--quick", "--base", base, *stage]


def run_check(
    root: Path, base: str, building: bool, look: str = "first", since: int = 0
) -> tuple[int, str]:
    import tempfile

    with tempfile.TemporaryFile() as log:
        check: subprocess.Popen[bytes] | None = None

        def stop_check(signum: int, _frame: object) -> None:
            if check is None:
                raise SystemExit(128 + signum)
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(check.pid, signum)

        # An interrupted Stop hook must not leave the check's tools running.
        previous = signal.signal(signal.SIGTERM, stop_check)
        try:
            check = subprocess.Popen(
                [
                    sys.executable,
                    str(root) + "/.hooks/hard-eng.py",
                    *check_words(base, building),
                    "--stop-look",
                    look,
                ],
                cwd=root,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env={**os.environ, "HARD_ENG_STOP_FROM": str(since)}
                if since or "HARD_ENG_STOP_FROM" in os.environ
                else None,
            )
            returncode = check.wait(timeout=3500)
        except subprocess.TimeoutExpired:
            stop_check(signal.SIGKILL, None)
            if check is not None:
                check.wait()
            raise
        finally:
            signal.signal(signal.SIGTERM, previous)
        log.seek(0)
        text = log.read().decode("utf-8", errors="replace")
        if PROBLEMS_HEADER in text:
            text = text.replace(problem_note(root), "")
        if returncode == 0:
            return returncode, text
        from failed_gates import failure_summary

        return returncode, failure_summary(text)


def last_check(state: Path | None) -> JsonObject:
    """The session state, which keeps what the last passing check and the last failing check saw."""
    if state is None or not state.exists():
        return {}
    saved = json.loads(state.read_text())
    return saved if isinstance(saved, dict) else {}


def remember(state: Path | None, key: str, value: JsonValue) -> None:
    """Record what the last check saw under `key`, so an unchanged turn need not rerun it."""
    if state is not None and state.exists():
        saved = json.loads(state.read_text())
        state.write_text(json.dumps({**saved, key: value}))


def kept_reply(
    root: Path, saved: JsonObject, verified: JsonObject
) -> JsonObject | None:
    from process_group import lock_time
    from turn_text import failed_block

    if saved.get("verified") == verified:
        return with_freshness(root, {"systemMessage": UNCHANGED_PASS})
    failed = saved.get("failed")
    if not (
        isinstance(failed, dict)
        and failed.get("verified") == verified
        and lock_time(failed.get("lock")) == failed.get("at")
    ):
        return None
    rerun = " ".join(check_words(str(verified["base"]), verified["building"] is True))
    return failed_block(
        str(failed.get("output")),
        f"\nHard Eng: unchanged since the last failing check; not rerun. Cause fixed with no file edit → run `python3 .hooks/hard-eng.py {rerun}`; the next Stop then checks again.",
        learning_context("failed verification"),
    )


def saved_session(state: Path | None) -> tuple[str, JsonObject]:
    if state is None or not state.exists():
        return "HEAD", {}
    saved = json.loads(state.read_text())
    if not isinstance(saved, dict):
        raise TypeError("Invalid session state: expected an object")
    base, before = saved.get("base"), saved.get("dirty", {})
    if not isinstance(base, str) or not base.strip():
        raise ValueError("Invalid session state: expected a nonempty Git base")
    if not isinstance(before, dict):
        raise TypeError("Invalid session state: expected a dirty-file object")
    return base, before


def session_scope(root: Path, base: str, recorded: bool = True) -> tuple[str, str, str]:
    """Commits already on a remote passed pre-push and are not this session's change; the commit of HEAD comes with the base, and the newest pushed commit when the branch no longer holds the base."""
    listing = ["rev-list", "--first-parent", "--parents", "HEAD", "--not", "--remotes"]
    unpushed = subprocess.check_output(
        ["git", *listing], cwd=root, text=True
    ).splitlines()
    if unpushed:
        head, point = unpushed[0].split()[0], "".join(unpushed[-1].split()[1:2])
    else:
        head = point = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        ).stdout.strip()
    if not point or point == base:
        return base, head, ""
    if not recorded:
        return point, head, ""
    older = subprocess.run(
        ["git", "merge-base", "--is-ancestor", point, base],
        cwd=root,
        check=False,
        capture_output=True,
    )
    if older.returncode > 1:
        raise subprocess.SubprocessError(f"Git cannot read the session base {base}")
    if older.returncode:
        return point, head, ""
    held = any(line.split()[0] == base for line in unpushed)
    return base, head, "" if held else point


def with_freshness(root: Path, output: JsonObject) -> JsonObject:
    from update_runner import freshness_note

    note = freshness_note(root)
    if not note:
        return output
    shown = output.get("systemMessage")
    return {**output, "systemMessage": f"{shown}\n{note}" if shown else note}


def unchanged_notice(root: Path, notice: str, again: "Again | None") -> JsonObject:
    from turn_text import gates_said

    message = f"No changes since session base in {root}, so {gates_said(again)}."
    if again:
        message = f"No changes of this branch since session base in {root}, only plans that it took unchanged; {gates_said(again)}."
    message += " Edits in another folder or clone are not checked here."
    return with_freshness(
        root, {"systemMessage": f"{notice}. {message}" if notice else message}
    )


@keeping("listings")
def completion(root: Path, payload: JsonObject, agent: str | None = None) -> JsonObject:
    from settings_merge import paused_turn
    from turn_text import with_turn_problems

    if (output := paused_turn(payload)) == {}:
        return output
    if output is None:
        seen: list[tuple[str, list[str], str]] = []
        try:
            output = checked_session(root, payload, agent, seen)
            session = seen[-1] if seen else None
            output = with_turn_problems(payload, output, root, session)
        finally:
            LEFT_OUT.clear()
    if not (note := problem_note(root)):
        return output
    note, shown = note.rstrip("\n"), output.get("systemMessage")
    return {**output, "systemMessage": f"{shown}\n{note}" if shown else note}


def checked_session(
    root: Path,
    payload: JsonObject,
    agent: str | None,
    seen: list[tuple[str, list[str], str]],
    again: "Again | None" = None,
) -> JsonObject:
    from plans import planning_feedback, planning_only
    from project_files import background
    from settings_merge import compared_with, planning_clear, planning_hold
    from turn_text import gates_said, pushed_files

    state = session_state(root, payload)
    recorded = state is not None and state.exists()
    base, before = saved_session(state)
    failures = (OSError, ValueError, TypeError, subprocess.SubprocessError)
    try:
        others = background(lambda: untracked(root), failures)
        # A recorded session holds the full commit ID that Git gave at its start.
        if len(base) not in (40, 64) or not base.isalnum():
            verify = ["rev-parse", "--verify", "--end-of-options", f"{base}^{{commit}}"]
            base = subprocess.check_output(
                ["git", *verify], cwd=root, text=True
            ).strip()
        (base, head, point), start = session_scope(root, base, recorded), base
        current = dirty_files(root, base, others)
        if again:
            again.require_same(current)
        names = [name for name, digest in current.items() if before.get(name) != digest]
        if recorded and state and (siblings := live_siblings(state)):
            from shared_checkout import later_notice

            new = set(others()) - set(before)
            if note := later_notice(state, siblings, names, new):
                return with_freshness(root, {"systemMessage": note})
        seen.append((base, names, start if recorded else base))
        pushed = pushed_files(root, seen[-1])
        notice, unfinished = planning_feedback(root, set(names), pushed)
        if unfinished:
            only = planning_only(root, set(names))
            held = planning_hold(state, notice, (base, current), only, bool(again))
            shown = again.refused(str(held.get("reason"))) if again else held
            return shown if "decision" in held else with_freshness(root, held)
        planning_clear(state)
        if not names and (recorded or notice):
            return unchanged_notice(root, notice, again)
        if notice and planning_only(root, set(names)):
            words = f"{notice}. Planning-only; {gates_said(again)}."
            return with_freshness(root, {"systemMessage": words})
        tip = None if any(others()) else head
        base = compared_with(root, base, point, others())
        scope = (base, current, names, notice, tip)
        return checked_changes(root, payload, state, agent, scope, seen, again)
    except failures as error:
        if again:
            raise
        return {
            "decision": "block",
            "reason": f"Verification could not run: {str(error).rstrip('. ')}. Report it; repair only within the authorized task. No new authority.",
        }


def checked_changes(
    root: Path,
    payload: JsonObject,
    state: Path | None,
    agent: str | None,
    scope: tuple[str, dict[str, str], list[str], str, str | None],
    seen: list[tuple[str, list[str], str]],
    again: "Again | None",
) -> JsonObject:
    """Run the check on the session's changes; a split keeps Semgrep's taint analysis bounded."""
    from plans import build_in_progress
    from process_group import covering_minutes, lock_and_pass, lock_time, passed_note
    from turn_text import (
        failed_block,
        held_elsewhere,
        last_message,
        passed_notice,
        run_looks,
        show_decisions,
    )

    base, current, changed, notice, tip = scope
    # HE Build keeps a plan Ready until its final gate; only its handoff needs Complete.
    building = not SHIP_CLAIM.search(last_message(payload)) and build_in_progress(
        root, set(changed)
    )
    verified: JsonObject = {
        "base": base,
        "files": dict(current),
        "building": building,
    }
    saved = last_check(state)
    if saved and not again and (kept := kept_reply(root, saved, verified)):
        return kept
    held, passed, lock = lock_and_pass(root)
    if held:
        return again.stop() if again else held_elsewhere(building)
    covered = None if building else covering_minutes(root, passed, tip, base)
    if covered is None:
        run = partial(run_check, root, base, building)
        look = partial(checked_session, root, payload, agent, seen)
        turn = (current, saved, seen, look)
        result = run_looks(root, run, turn, again)
        if isinstance(result, dict):
            return result
        returncode, output = result
    else:
        returncode, output, notice = 0, "", notice or passed_note(*covered)
    decisions = show_decisions(root, changed, state)
    if returncode == 0:
        if state is not None and not state.exists():
            # A session that began outside this project passes once, then compares later turns.
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"base": base, "dirty": {}}))
        if not again:
            # The answer without the taken plans holds for this branch alone, and a branch can change with no file.
            remember(state, "verified", verified)
        if decisions:
            return {"decision": "block", "reason": decisions.strip()}
        return with_freshness(root, passed_notice(building, notice, agent, output))
    from failures import repeat_note

    if saved and output.startswith("Failed gates: "):
        remember(
            state,
            "failed",
            {
                "verified": verified,
                "output": output,
                "lock": lock,
                "at": lock_time(lock),
            },
        )
    notes = decisions + repeat_note(root, output)
    return failed_block(output, notes, learning_context("failed verification"))


def handle_event(root: Path, event: str, agent: str) -> int:
    output: JsonObject
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise TypeError("Hook input must be a JSON object")
        native = hook_events(agent).get(event)
        if native is None:
            raise ValueError("Unsupported native hook event")
        if event == "stop":
            output = completion(root, payload, agent)
        elif agent == "agy" and payload.get("parentConversationId"):
            output = {"injectSteps": []}
        else:
            from models import session_note

            message = session_context(root, payload) + session_note(root, agent)
            # Codex loads AGENTS.override.md natively; Claude and Antigravity load AGENTS.md.
            if agent in {"claude", "agy"} and (root / "AGENTS.override.md").is_file():
                message += "\nProject rules also in AGENTS.override.md → read it now + follow it."
            output = context_output(native, message)
            summary = "Hard Eng startup: " + " ".join(message.splitlines()[:2])
            output["systemMessage"] = message if agent == "agy" else summary
    except (OSError, ValueError, TypeError) as error:
        message = (
            f"Hard Eng hook failed: {error}. Continue; don't claim verification passed."
        )
        output = (
            {"decision": "block", "reason": message}
            if event == "stop"
            else {"systemMessage": message}
        )
    if agent == "agy" and "injectSteps" not in output:
        from settings_merge import agy_event_output

        output = agy_event_output(event, output)
    print(json.dumps(output))
    return 0
