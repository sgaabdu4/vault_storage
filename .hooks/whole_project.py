"""The full check judges every tracked file and every new file that Git does not ignore, with the patterns of the changed-file checks, old code included."""

import os
import re
import subprocess
import tomllib
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path, PurePosixPath

from command_words import assigns_variables
from comments import (
    COMMENT_HEADER,
    HASH,
    RETRY_WORDS,
    SCAN_IGNORES,
    SECURITY_OFF,
    SECURITY_WORDS,
    SLASH,
    SWITCH_OFF_HEADER,
    SWITCH_OFF_WORDS,
    block_hits,
    comment_map,
    entry_file,
    marks_in_file,
    pattern_switch_offs,
    security_hits,
)
from dependency_graph import is_workflow
from fallow_settings import SETTINGS_FILES, settings_switch_offs
from flutter_screens import flutter_packages
from gate_times import RuleTimes
from generated_marks import RECORD, copy_findings, generated_sources, record_skip
from gitleaks_rules import DEFAULT_RULE_IDS
from gitleaks_scan import config_variable_hits
from plans import _is_test as is_test_path
from project_files import (
    GIT_LISTING,
    NIGHTLY_CONFIGS,
    NIGHTLY_UNCONFIGURED,
    UNOWNED,
    is_link,
    is_plugin_mcp_path,
    keeping,
    left_out,
    name_path,
    official_copy,
    project_names,
)
from ruff_settings import SETTINGS_FILES as RUFF_FILES
from ruff_settings import settings_switch_offs as ruff_switch_offs
from rust_settings import CLIPPY_FILES, rust_file_hits
from shellcheck_rc import rc_hits
from shipping import ShippingError, load_policy
from source_scan import keeping_scans, lacks, may_hold_block
from workflow_blocking import hard_eng_workflow, workflow_hits

OPEN_COMMENT = re.compile(r"/\*(?!.*\*/)")
LINE_IGNORES = {".gitleaksignore", ".semgrepignore"}
TEXT_SUFFIXES = {
    *HASH,
    *SLASH,
    ".md",
    ".sql",
    ".json",
    ".jsonc",
    ".toml",
    ".yaml",
    ".yml",
    ".xcscheme",
    ".xctestplan",
}
LINKED_NAMES = {
    *LINE_IGNORES,
    ".gitleaks.toml",
    *SETTINGS_FILES,
    *RUFF_FILES,
    "Cargo.toml",
    *CLIPPY_FILES,
    "deno.json",
    "deno.jsonc",
}
MARKER_WORDS = ("TODO", "FIXME", "HACK", "XXX")
MARKER = re.compile(rf"\b({'|'.join(MARKER_WORDS)})\b")
ALLOWLIST_LINE = re.compile(r"\s*(\[\[?[\w.-]*allowlists?\]\]?|[\w.-]*allowlists?\s*=)")
PATHS_LINE = re.compile(r"\s*paths\s*=")
DISABLED_LINE = re.compile(r"\s*disabledRules\s*=")
MARKER_HEADER = (
    "HE-COMMENT-LINES: A TODO, FIXME, HACK or XXX marker excuses unfinished work: "
    "fix the cause now and delete the comment; never suppress it."
)
CONSTRAINT_PHRASES = (
    "do not remove",
    "do not change",
    "keep in sync",
    "must match",
    "must stay",
)
CONSTRAINT_HEADER = (
    "HE-COMMENT-LINES: this comment states a constraint; "
    "prove it with a type, test or lint, then delete it."
)
MARKDOWN_HEADER = (
    "HE-NAMED-MARKDOWN: A markdown file that no other tracked file names has no reader: "
    "fix it at the cause, so name it where a reader opens it or delete it; never suppress it."
)
UI_HEADER = (
    "HE-UI-SOURCE: A screen takes its colours, sizes and base elements from the token files "
    "and the shared library: use a token or a library part, never a typed value. The rule is intended and has no waiver; fix the project, never suppress it."
)
MARKDOWN_NAME = re.compile(r"[\w.+-]+\.md\b")
NEEDS_NO_LINK = {
    "README",
    "AGENTS",
    "AGENTS.OVERRIDE",
    "PRODUCT",
    "DESIGN",
    "SECURITY",
    "CHANGELOG",
    "PLAN",
    "DECISION",
    "SKILL",
    "CONTRIBUTING",
    "CODE_OF_CONDUCT",
    "SUPPORT",
    "GOVERNANCE",
    "MAINTAINERS",
    "CODEOWNERS",
    "LICENSE",
    "NOTICE",
}
NEEDS_NO_LINK_FOLDERS = (
    "docs/adr/",
    "docs/requirements.md",
    ".github/",
    ".gitlab/",
    *UNOWNED,
)


def listed_names(root: Path) -> list[str]:
    listing = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listed = subprocess.check_output(
        [*GIT_LISTING, *listing, *left_out()], cwd=root, text=True
    )
    return sorted({name for name in listed.split("\0") if name})


def tracked_files(root: Path, names: list[str] | None = None) -> list[str]:
    return [
        name
        for name in (listed_names(root) if names is None else names)
        if os.path.isfile(f"{root}/{name}") and not is_link(root, name)
    ]


def is_settings_name(name: str) -> bool:
    return name_path(name).name in LINKED_NAMES or name.endswith(
        (".cargo/config", ".cargo/config.toml")
    )


def linked_folder_files(root: Path, name: str, names: list[str]) -> list[str] | None:
    """The listed files below the folder of the repository that the link `name` leads to, or None when it leads to no such folder. A link to the repository folder itself holds every other listed file."""
    try:
        target = (root / name).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None
    if not (root / name).is_dir():
        return None
    if target == ".":
        return [other for other in names if other != name]
    return [other for other in names if other.startswith(target.rstrip("/") + "/")]


def linked_folder_hits(root: Path, name: str, names: list[str]) -> list[str]:
    """A link to a folder that holds a settings file, or a `.cargo` folder link, since the checks read those files by their path."""
    files = linked_folder_files(root, name, names)
    if files is None:
        return []
    held = [other for other in files if is_settings_name(other)]
    if held or PurePosixPath(name).name == ".cargo":
        inside = f" that holds {held[0]}" if held else ""
        return [
            f"{name}:1 is a link to a folder{inside}, which hides settings lines from every check; make it a real folder"
        ]
    return []


def linked_settings(root: Path, names: list[str]) -> list[str]:
    """Ignore and settings files that no check reads through a link, so a link hides their lines."""
    found = [
        f"{name}:1 is a link, which hides the lines of this file from every check; make it a regular file"
        for name in names
        if not name.startswith(UNOWNED)
        and is_settings_name(name)
        and is_link(root, name)
    ]
    for name in names:
        if not name.startswith(UNOWNED) and is_link(root, name):
            found += linked_folder_hits(root, name, names)
    return found


def gitleaks_switch_offs(name: str, text: str) -> list[str]:
    """Allowlist entries and disabled rules of a Gitleaks config; its detection rules stay."""
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    lines = text.splitlines()

    def at(pattern: re.Pattern[str]) -> list[int]:
        return [n for n, line in enumerate(lines, 1) if pattern.match(line)] or [1]

    allowlisted = "allowlist" in config or "allowlists" in config
    allowlisted = allowlisted or any(
        "allowlist" in rule or "allowlists" in rule for rule in config.get("rules", [])
    )
    found = [f"{name}:{n} holds an allowlist" for n in at(ALLOWLIST_LINE)]
    found = found if allowlisted else []
    if "paths" in config:
        found += [f"{name}:{n} holds a list of paths" for n in at(PATHS_LINE)]
    for rule in config.get("rules", []):
        rule_id = rule.get("id") if isinstance(rule, dict) else None
        if rule_id in DEFAULT_RULE_IDS:
            number = next(
                (
                    n
                    for n, line in enumerate(lines, 1)
                    if re.match(rf"\s*id\s*=\s*['\"]{re.escape(rule_id)}['\"]", line)
                ),
                1,
            )
            found.append(
                f"{name}:{number} overrides the default rule {rule_id}; give a new rule its own id"
            )
    extend = config.get("extend")
    if not isinstance(extend, dict) or extend.get("useDefault") is not True:
        found.append(
            f"{name}:1 drops the default rules without [extend] useDefault = true"
        )
    if isinstance(extend, dict) and (off := extend.get("disabledRules")):
        found += [f"{name}:{n} disables the rules {off!r}" for n in at(DISABLED_LINE)]
    return found


def cargo_switch_offs(name: str, text: str) -> list[str]:
    """Lint levels of allow in a Cargo manifest: `[lints]` and `[workspace.lints]` tables, by string or by `level`."""
    try:
        config = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return []
    tables = [config.get("lints"), config.get("workspace", {}).get("lints")]
    off: list[str] = []

    def walk(table: object, path: str) -> None:
        if not isinstance(table, dict):
            return
        for key, value in table.items():
            if value == "allow" or (key == "level" and value == "allow"):
                off.append(path if key == "level" else f"{path}.{key}")
            else:
                walk(value, f"{path}.{key}")

    for table in tables:
        walk(table, "lints")
    lines = text.splitlines()
    return [
        f"{name}:{_line(lines, hit.rsplit('.', 1)[-1])} sets the lint {hit.removeprefix('lints.')} to 'allow'"
        for hit in off
    ]


def _line(lines: list[str], key: str) -> int:
    pattern = re.compile(
        rf"^\s*(?:\[.*\b{re.escape(key)}\b.*\]|\"?{re.escape(key)}\"?\s*=)"
    )
    return next((n for n, line in enumerate(lines, 1) if pattern.match(line)), 1)


def config_switch_offs(root: Path, name: str, base: str, text: str) -> list[str]:
    found = rust_file_hits(name, text)
    if base in {".shellcheckrc", "shellcheckrc"}:
        found += rc_hits(name, text)
    if base == ".gitleaks.toml":
        found += gitleaks_switch_offs(name, text)
    if assigns_variables(name):
        found += config_variable_hits(name, text)
    if base == "Cargo.toml":
        found += cargo_switch_offs(name, text)
    if base in SETTINGS_FILES:
        found += settings_switch_offs(root, name, text)
    if base in RUFF_FILES:
        found += ruff_switch_offs(root, name, text)
    if base == "pyproject.toml":
        from python_dead_code import settings_switch_offs as dead_code_switch_offs

        found += dead_code_switch_offs(root, name, text)
    if base in {"deno.json", "deno.jsonc"}:
        from deno_setup import deno_settings_switch_offs

        found += deno_settings_switch_offs(root, name, text)
    return found


def file_switch_offs(root: Path, name: str, text: str) -> list[str]:
    """`pattern_switch_offs` of every line; a file that holds no word of its forms is judged only for a Deno option that an escape spells."""
    words = SWITCH_OFF_WORDS.get(name_path(name).suffix)
    lines = list(enumerate(text.splitlines(), 1))
    if words is None or not lacks(text, words):
        return pattern_switch_offs(root, name, lines, "holds")
    return marks_in_file(root, name, lines, "holds") if "\\" in text else []


def switch_offs(
    root: Path, texts: dict[str, str], skipped: set[str] | None = None
) -> list[str]:
    from pbt_guards import pbt_file_hits

    owned = [name for name in texts if not name.startswith(UNOWNED)]
    if skipped is None:
        skipped = generated_sources(root, owned)
    found: list[str] = []
    for name in (name for name in owned if name not in skipped):
        text = texts[name]
        base = name_path(name).name
        entries = entry_file(root, name, LINE_IGNORES)
        if hard_eng_workflow(name, root):
            found += workflow_hits(name, text, texts.get("hard-eng.gates.json"))
        if (
            entries
            or hard_eng_workflow(name, root)
            or (not lacks(text, SECURITY_WORDS) and SECURITY_OFF.search(text))
            or any(w in text for w in RETRY_WORDS)
        ):
            lines = list(enumerate(text.splitlines(), 1))
            found += security_hits(root, name, lines, "holds", entries)
        found += file_switch_offs(root, name, text)
        found += config_switch_offs(root, name, base, text)
        found += pbt_file_hits(name, text, "holds", root=root, texts=texts)
    return found


def source_names(
    root: Path, texts: dict[str, str], skipped: set[str] | None = None
) -> list[str]:
    names = [
        name
        for name in texts
        if Path(name).suffix in HASH | SLASH and not name.startswith(".agents/")
    ]
    if skipped is None:
        skipped = generated_sources(root, names)
    return [name for name in names if name not in skipped]


def excuse_markers(root: Path, texts: dict[str, str], names: list[str]) -> list[str]:
    return [
        f"{name}:{number} holds a {hit[0]} marker"
        for name in names
        if any(word in texts[name] for word in MARKER_WORDS)
        and MARKER.search(texts[name])
        for number, comment in comment_map(root / name, texts[name], True).items()
        if (hit := MARKER.search(comment))
    ]


def _word_boundary_phrase(text: str, phrase: str) -> bool:
    lowered = text.lower()
    start = lowered.find(phrase)
    while start != -1:
        end = start + len(phrase)
        left = start == 0 or not (
            lowered[start - 1].isalnum() or lowered[start - 1] == "_"
        )
        right = end == len(lowered) or not (
            lowered[end].isalnum() or lowered[end] == "_"
        )
        if left and right:
            return True
        start = lowered.find(phrase, start + 1)
    return False


def _matching_constraint(comment: str) -> str | None:
    for phrase in CONSTRAINT_PHRASES:
        if _word_boundary_phrase(comment, phrase):
            return phrase
    return None


def constraint_comments(
    root: Path,
    texts: dict[str, str],
    sources: list[str],
    added: dict[str, list[tuple[int, str]]] | None,
) -> list[str]:
    """Added one-line comments holding a prose constraint phrase; `comment_map` runs only after a substring hit."""
    if not added:
        return []
    hits: list[str] = []
    for name in sources:
        lines = added.get(name)
        if not lines:
            continue
        touched = {
            number
            for number, text in lines
            if any(phrase in text.lower() for phrase in CONSTRAINT_PHRASES)
        }
        if not touched:
            continue
        comments = comment_map(root / name, texts[name], True)
        for number in sorted(touched):
            if (comment := comments.get(number)) and (
                phrase := _matching_constraint(comment)
            ):
                hits.append(f"{name}:{number} holds `{phrase}`")
    return hits


def unnamed_markdown(texts: dict[str, str]) -> list[str]:
    targets = {
        name: basename
        for name in texts
        if name[-3:] == ".md"
        and not name.startswith(NEEDS_NO_LINK_FOLDERS)
        and (basename := name.rpartition("/")[2])[:-3].upper() not in NEEDS_NO_LINK
    }
    if not targets:
        return []
    basenames = set(targets.values())
    named: dict[str, set[str]] = {}
    for name, text in texts.items():
        if ".md" not in text:
            continue
        if (
            name[-12:] == "/SOURCE.json"
            and (copy := official_copy(name)) is not None
            and name == f"{copy}/SOURCE.json"
        ):
            import json

            try:
                record = json.loads(text)
            except ValueError:
                record = None
            if isinstance(record, dict) and isinstance(record.get("files"), dict):
                del record["files"]
                text = json.dumps(record, ensure_ascii=False)
        for hit in MARKDOWN_NAME.findall(text):
            if hit in basenames:
                named.setdefault(hit, set()).add(name)
    return [
        f"{name}:1 is named by no other tracked file"
        for name, basename in targets.items()
        if not named.get(basename, set()) - {name}
    ]


def binary(name: str, data: bytes) -> bool:
    """Git's NUL test, kept only for bytes that are not UTF-8 and a name no check reads as code or settings."""
    if b"\0" not in data[:8000] or PurePosixPath(name).suffix in TEXT_SUFFIXES:
        return False
    if PurePosixPath(name).name in SCAN_IGNORES:
        return False
    try:
        data.decode()
    except UnicodeDecodeError:
        return True
    return False


def text_files(root: Path, names: list[str] | None = None) -> dict[str, str]:
    """Tracked and new text files; a NUL byte cannot hide code or settings from the pass."""
    texts: dict[str, str] = {}
    for name in tracked_files(root, names):
        data = (root / name).read_bytes()
        if not binary(name, data):
            text = data.decode(errors="replace")
            texts[name] = text.replace("\r\n", "\n").replace("\r", "\n")
    return texts


UI_FILE_SUFFIXES = (".tsx", ".jsx", ".vue", ".svelte", ".astro") + (
    ".css",
    ".scss",
    ".less",
    ".html",
)
JSX_OPEN = re.compile(
    r"(?:^|[=(?:]|return|=>|&&|\|\|)\s*<[A-Za-z][\w.]*\b[^<>]*>", re.MULTILINE
)
JSX_CLOSE = re.compile(r"</[A-Za-z][\w.]*>|/>")
WIDGET_WORD = re.compile(r"Widget\b")
HTML_TEMPLATE = re.compile(r"\b(?:html|svg)\s*`\s*<")
SWIFT_UI = re.compile(r"^import\s+(?:SwiftUI|UIKit)\b", re.MULTILINE)
COMPOSE = re.compile(r"@Composable\b|\bandroidx\.compose\b")
ANDROID_LAYOUT = re.compile(r"(?:^|/)res/layout[\w-]*/[^/]+\.xml$")
FLUTTER_SDK = re.compile(r"^\s*sdk:\s*flutter\b", re.MULTILINE)


def holds_ui(name: str, text: str, flutter_bases: set[str]) -> bool:
    if name.endswith(UI_FILE_SUFFIXES) or ANDROID_LAYOUT.search(name):
        return True
    if name.endswith((".js", ".ts")):
        return bool(
            (JSX_OPEN.search(text) and JSX_CLOSE.search(text))
            or HTML_TEMPLATE.search(text)
        )
    if name.endswith(".swift"):
        return bool(SWIFT_UI.search(text))
    if name.endswith(".kt"):
        return bool(COMPOSE.search(text))
    return (
        name.endswith(".dart")
        and bool(WIDGET_WORD.search(text))
        and any(name.startswith(f"{base}lib/") for base in flutter_bases)
    )


def first_ui_file(root: Path, texts: dict[str, str]) -> str | None:
    """The first UI source file of a project with no ui_paths that the exemption reader does not exempt, read from the file list the pass already holds."""
    bases = set(flutter_packages(root)) | {
        name.removesuffix("pubspec.yaml")
        for name, text in texts.items()
        if name.endswith("pubspec.yaml") and FLUTTER_SDK.search(text)
    }
    names = [
        name
        for name, text in texts.items()
        if not name.startswith(UNOWNED)
        and not is_test_path(name_path(name))
        and holds_ui(name, text, bases)
    ]
    if not names:
        return None
    from ui_exempt import exemption, image_parts, pdf_scripts

    pdf_names, image_names = pdf_scripts(texts), image_parts(texts)
    names = [
        name
        for name in names
        if not exemption(name, texts[name], pdf_names, image_names)
    ]
    skipped = generated_sources(root, names)
    return next((name for name in names if name not in skipped), None)


def ui_hits(root: Path, texts: dict[str, str]) -> list[str]:
    try:
        policy = load_policy(root, required=False)
    except ShippingError:
        return []
    if policy is None:
        return []
    if not policy["ui_paths"]:
        found = first_ui_file(root, texts)
        return [f"UI files found at {found}; add them to ui_paths."] if found else []
    from ui_whole import ui_findings_whole

    return ui_findings_whole(root, texts, policy["ui_paths"], policy["ui_library"])


def workflow_mise_token_hits(workflows: dict[str, str], skipped: set[str]) -> list[str]:
    names = [
        name
        for name, text in workflows.items()
        if name not in skipped and not name.startswith(UNOWNED) and "mise" in text
    ]
    if not names:
        return []
    from ci_cache import mise_token_hits

    return [
        hit for name in sorted(names) for hit in mise_token_hits(name, workflows[name])
    ]


def workflow_secret_upload_hits(
    pipelines: dict[str, str], skipped: set[str]
) -> list[str]:
    names = [
        name
        for name, text in pipelines.items()
        if name not in skipped
        and not name.startswith(UNOWNED)
        and (
            ("upload-artifact" in text and "secrets" in text.lower())
            or (name == ".gitlab-ci.yml" and "artifacts" in text)
        )
    ]
    if not names:
        return []
    from ci_secret_upload import secret_upload_hits

    return [
        hit
        for name in sorted(names)
        for hit in secret_upload_hits(name, pipelines[name])
    ]


def _has_e2e_files(texts: dict[str, str]) -> bool:
    for name, text in texts.items():
        if name.startswith(UNOWNED):
            continue
        low = name.lower()
        if (
            low.startswith(".github/workflows/")
            and low.endswith((".yml", ".yaml"))
            and any(word in text.lower() for word in ("playwright", "cypress", "e2e"))
        ):
            return True
        if low.endswith("package.json") and any(
            word in text.lower() for word in ("playwright", "cypress", "e2e")
        ):
            return True
        parts = PurePosixPath(low).parts
        if any(part in {"e2e", "playwright", "cypress"} for part in parts[:-1]):
            return True
        base = parts[-1] if parts else ""
        if base.startswith(("playwright", "cypress")) or (
            "e2e" in base
            and not base.startswith("test_")
            and not base.endswith("_test.py")
        ):
            return True
        if "@playwright/test" in text and not low.endswith(".py"):
            return True
        if low.endswith(".py") and (
            "import playwright" in text or "from playwright" in text
        ):
            return True
    return False


def e2e_project_kinds(root: Path, texts: dict[str, str]) -> list[tuple[str, list[str]]]:
    if not _has_e2e_files(texts):
        return []
    from e2e_cleanup import E2E_CLEANUP_HEADER, e2e_cleanup_hits
    from e2e_ports import E2E_PORT_HEADER, e2e_port_hits

    kinds: list[tuple[str, list[str]]] = []
    if cleanup_hits := e2e_cleanup_hits(root, texts):
        kinds.append((E2E_CLEANUP_HEADER, cleanup_hits))
    if port_hits := e2e_port_hits(texts):
        kinds.append((E2E_PORT_HEADER, port_hits))
    return kinds


def workflow_reuse_hits(pipelines: dict[str, str]) -> list[str]:
    hits: list[str] = []
    for name, text in pipelines.items():
        if "reuse" not in text or "hard-eng.py" not in text:
            continue
        if name != ".gitlab-ci.yml" and "jobs" not in text:
            continue
        from reuse_rules import reuse_hits

        hits.extend(reuse_hits(name, text))
    return hits


def workflow_texts(texts: dict[str, str]) -> dict[str, str]:
    return {
        name: text
        for name, text in texts.items()
        if name.startswith(".github/workflows/") and is_workflow(name)
    }


def pipeline_kinds(
    texts: dict[str, str], skipped: set[str]
) -> list[tuple[str, list[str]]]:
    """The findings that one pipeline file's text decides."""
    workflows = workflow_texts(texts)
    kinds: list[tuple[str, list[str]]] = []
    if mise_hits := workflow_mise_token_hits(workflows, skipped):
        from ci_cache import MISE_TOKEN_HEADER

        kinds.append((MISE_TOKEN_HEADER, mise_hits))
    pipelines = (
        {**workflows, ".gitlab-ci.yml": texts[".gitlab-ci.yml"]}
        if ".gitlab-ci.yml" in texts
        else workflows
    )
    if upload_hits := workflow_secret_upload_hits(pipelines, skipped):
        from ci_secret_upload import SECRET_UPLOAD_HEADER

        kinds.append((SECRET_UPLOAD_HEADER, upload_hits))
    if reuse_hits := workflow_reuse_hits(pipelines):
        from reuse_rules import REUSE_HEADER

        kinds.append((REUSE_HEADER, reuse_hits))
    return kinds


def workflow_kinds(
    root: Path, texts: dict[str, str], skipped: set[str]
) -> list[tuple[str, list[str]]]:
    """The workflow findings, each kind under its header; a kind with no finding loads nothing."""
    workflows = workflow_texts(texts)
    kinds = pipeline_kinds(texts, skipped)
    kinds += e2e_project_kinds(root, texts)
    if any(
        "production" in text.lower() or "google_play" in text or "app_store" in text
        for name, text in texts.items()
        if is_workflow(name) or name in (".gitlab-ci.yml", "codemagic.yaml")
    ):
        from store_release import release_kinds

        kinds += release_kinds(root, texts)
    has_nightly = NIGHTLY_UNCONFIGURED[0] is not root
    for text in workflows.values():
        if (
            not has_nightly
            and "schedule" in text
            and "hard-eng.py" in text
            and "nightly-e2e" in text
            and (
                "file-issues" in text
                or (
                    "cors-check" in text
                    and "--responses" not in text
                    and "--url" not in text
                )
            )
        ):
            has_nightly = True
    if has_nightly and (workflows or (NIGHTLY_CONFIGS and root in NIGHTLY_CONFIGS)):
        from e2e_cleanup import E2E_CLEANUP_HEADER
        from nightly_e2e_workflow import nightly_workflow_hits

        if nightly_hits := nightly_workflow_hits(root, workflows):
            kinds.append((E2E_CLEANUP_HEADER, nightly_hits))
    return kinds


def whole_scan(changed: set[str] | None) -> bool:
    from project_files import is_ci_env

    return changed is None or is_ci_env() or bool(os.environ.get("CI"))


def _mcp_drift_needed(
    texts: dict[str, str],
    changed: set[str] | None,
    scan_all: bool,
    has_plugins: bool,
) -> bool:
    mcp_scan = scan_all or (
        changed is not None
        and (
            ".mcp.json" in changed
            or ".codex/config.toml" in changed
            or ".agents/mcp_config.json" in changed
            or any(is_plugin_mcp_path(name) for name in changed)
        )
    )
    return mcp_scan and (
        ".mcp.json" in texts
        or ".codex/config.toml" in texts
        or ".agents/mcp_config.json" in texts
        or (has_plugins and any(is_plugin_mcp_path(name) for name in texts))
    )


def _recording_needed(changed: set[str] | None, scan_all: bool) -> bool:
    if scan_all or changed is None:
        return True
    named = [
        name
        for name in changed
        if name.startswith((".github/", ".gitlab", "scripts/"))
        or name.endswith("package.json")
    ]
    if not named:
        return False
    from local_stack import SCRIPT, ci_file

    return any(
        ci_file(name) or name == SCRIPT or name.endswith("package.json")
        for name in named
    )


def suite_kinds(
    root: Path, texts: dict[str, str], changed: set[str] | None
) -> list[tuple[str, list[str]]]:
    from unrun_tests import unrun_kinds

    return unrun_kinds(root, texts, changed)


def ai_retry_kinds(
    texts: dict[str, str], sources: list[str]
) -> list[tuple[str, list[str]]]:
    candidates = [
        name
        for name in sources
        if not name.startswith(UNOWNED)
        and not is_test_path(name_path(name))
        and (
            name.endswith(".py")
            or name_path(name).suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}
        )
        and ("openai" in texts[name] or "anthropic" in texts[name])
    ]
    if not candidates:
        return []
    from ai_retries import AI_RETRY_HEADER, ai_retry_hits

    hits = ai_retry_hits(texts, candidates)
    return [(AI_RETRY_HEADER, hits)] if hits else []


@keeping("folders")
@keeping_scans()
def whole_kinds(
    root: Path,
    changed: set[str] | None = None,
    added: dict[str, list[tuple[int, str]]] | None = None,
    removed: dict[str, list[tuple[int, str]]] | None = None,
    renames: dict[str, str] | None = None,
    times: RuleTimes | None = None,
    base: str | None = None,
) -> list[tuple[str, list[str]]]:
    """Each rule's header and hits; the setup step to list UI files comes last under an empty header."""
    from doc_checks import DOC_HEADER, SKILL_HEADER, doc_hits, skill_hits
    from env_config import ENV_CONFIG_HEADER, env_config_findings
    from formal_gates import FORMAL_HEADER, formal_prover_gate_hits
    from python_dead_code import DEAD_CODE_HEADER, dead_code_hits
    from rule_files import RULE_FILES_HEADER, long_reference_hits, rule_file_hits
    from sql_invariants import SQL_INVARIANT_HEADER, sql_project_checks
    from supabase_setup import RLS_AUTH_HEADER

    names = listed_names(root)
    texts = text_files(root, project_names(root, names, legacy_hooks=False))
    skipped = generated_sources(root, [n for n in texts if not n.startswith(UNOWNED)])
    skipped |= record_skip(root) if RECORD in texts else set()
    sources = source_names(root, texts)
    lap = (times or RuleTimes()).lap
    lap("Reading the files", [])
    rls_hits, sql_hits = sql_project_checks(root, texts, changed)
    lap(SQL_INVARIANT_HEADER, sql_hits)
    scan_all = changed is None or whole_scan(changed)
    kinds = [
        lap(
            SWITCH_OFF_HEADER,
            [
                *switch_offs(root, texts, skipped),
                *linked_settings(root, names),
                *copy_findings(root),
            ],
        ),
        lap(FORMAL_HEADER, formal_prover_gate_hits(root, texts)),
        lap(MARKER_HEADER, excuse_markers(root, texts, sources)),
        lap(CONSTRAINT_HEADER, constraint_comments(root, texts, sources, added)),
        lap(
            COMMENT_HEADER,
            [
                hit
                for name in sources
                if may_hold_block(name, texts[name], OPEN_COMMENT)
                for hit in block_hits(name, root / name, texts[name])
            ],
        ),
        lap(MARKDOWN_HEADER, unnamed_markdown(texts)),
        lap(
            RULE_FILES_HEADER,
            [
                *rule_file_hits(root, names),
                *long_reference_hits(root, texts, changed, added, removed, names),
            ],
        ),
        lap(DOC_HEADER, doc_hits(root, names, texts, changed, removed, renames, base)),
        lap(SKILL_HEADER, skill_hits(root, names, texts)),
        (RLS_AUTH_HEADER, rls_hits),
        (SQL_INVARIANT_HEADER, sql_hits),
        lap(DEAD_CODE_HEADER, dead_code_hits(root, texts)),
        lap(
            ENV_CONFIG_HEADER,
            env_config_findings(
                root,
                names,
                texts,
                recording=partial(_recording_needed, changed, scan_all),
            ),
        ),
    ]
    kinds += workflow_kinds(root, texts, skipped)
    lap("Workflow and E2E rules", [])
    kinds += suite_kinds(root, texts, changed)
    lap("HE-TEST-RUNS", [])
    kinds += ai_retry_kinds(texts, sources)
    from source_scan import reply_candidates

    scanned = (
        sources
        if scan_all
        else [name for name in sorted(changed) if name not in skipped]
    )
    if own := reply_candidates(root, scanned, UNOWNED, texts):
        from changed_scans import scan_kinds

        kinds += scan_kinds(root, own, texts)
    lap("Backend query and AI retry rules", [])
    from e2e_writes import E2E_WRITE_HEADER, e2e_write_hits

    journeys = [name for name in scanned if not name.startswith(UNOWNED)]
    kinds.append(lap(E2E_WRITE_HEADER, e2e_write_hits(texts, journeys)))
    from real_clock import real_clock_kinds

    kinds.extend(real_clock_kinds(texts, sources))
    lap("Test clock rules", [])
    has_plugins = any(name[:16] == ".agents/plugins/" for name in texts)
    if has_plugins:
        from agy_plugins import AGY_PLUGIN_HEADER, agy_plugin_hits

        if plugin_hits := agy_plugin_hits(root, texts):
            kinds.append((AGY_PLUGIN_HEADER, plugin_hits))
    if _mcp_drift_needed(texts, changed, scan_all, has_plugins):
        from mcp_sync import MCP_DRIFT_HEADER, mcp_drift_hits

        if drift_hits := mcp_drift_hits(texts, root):
            kinds.append((MCP_DRIFT_HEADER, drift_hits))
    lap("Plugin and MCP rules", [])
    if ui := ui_hits(root, texts):
        from ui_whole import ui_kind

        kinds.append(ui_kind(UI_HEADER, texts, ui))
    lap(UI_HEADER, ui)
    return kinds


def design_kinds(
    root: Path, changed: set[str], base: str | None
) -> list[tuple[str, list[str]]]:
    """What the branch adds to the shared library; it joins after the debt record, so no record holds or excuses it. A change of no library file and no settings loads nothing."""
    try:
        policy = load_policy(root, required=False) if changed else None
    except ShippingError:
        return []
    library = policy["ui_library"] if policy else []
    if not library or not any(
        name == "hard-eng.gates.json" or fnmatchcase(name, entry)
        for name in changed
        for entry in library
    ):
        return []
    from design_change import DESIGN_HEADER, design_problems

    found = design_problems(root, changed, base, library)
    return [(DESIGN_HEADER, found)] if found else []


def whole_blocks(
    root: Path,
    changed: set[str] | None = None,
    added: dict[str, list[tuple[int, str]]] | None = None,
    base: str | None = None,
    removed: dict[str, list[tuple[int, str]]] | None = None,
    renames: dict[str, str] | None = None,
    *,
    times: RuleTimes | None = None,
) -> list[str]:
    """The findings beyond `hard-eng.debt.json`, one block per rule."""
    kinds = whole_kinds(root, changed, added, removed, renames, times, base)
    if (root / "hard-eng.debt.json").is_file():
        from debt_rules import recorded_rules

        kinds = recorded_rules(root, kinds, added or {}, base, changed)
    kinds += design_kinds(root, changed or set(), base)
    return [
        "\n".join([header, *(f"  {hit}" for hit in found)]) if header else found[0]
        for header, found in kinds
        if found
    ]


def validate_whole_project(root: Path, changed: set[str] | None = None) -> None:
    if blocks := whole_blocks(root, changed):
        raise ValueError("\n".join(blocks))
