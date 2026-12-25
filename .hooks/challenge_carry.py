"""Carry a clean `challenge` review across proven safe commits or rebases, or settle answered findings in code."""

from __future__ import annotations

import ast
import json
import posixpath
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import unquote

from challenge import (
    FINDING_START,
    branch_reflog,
    common_dir,
    git_text,
    store,
    unanswered_findings,
)
from change_size import _is_protected, configured_packages
from dependency_graph import impact_inputs, owner_language
from plans import default_branch_point, is_documentation, is_plan_path
from project_files import _is_dependency_file
from rule_files import is_rule_file

if TYPE_CHECKING:
    from dart_pubspec import DartIndex
    from gate_config import Group
    from python_package_layout import PyLayout

    _JsContext = tuple[set[str], tuple[tuple[str, bool], ...]]
    _ImportIndexes = tuple[PyLayout | None, DartIndex | None, _JsContext, set[str]]

REVIEW_INPUTS = frozenset(
    {
        "docs/requirements.md",
        ".agents/models.json",
        ".hooks/challenge.py",
        ".hooks/challenge_away.py",
        ".hooks/challenge_bundle.py",
        ".hooks/challenge_carry.py",
        ".hooks/challenge_host.py",
        ".hooks/challenge_label.py",
        ".hooks/challenge_memory.py",
        ".hooks/challenge_quiet.py",
        ".hooks/challenge_tree.py",
        ".hooks/models.py",
        ".gitlab-ci.yml",
        ".husky/pre-push",
    }
)
REVIEW_FOLDERS = (
    ".agents/skills/code-review/",
    ".claude/skills/code-review/",
    ".claude/rules/",
    ".github/workflows/",
)
REVIEW_REFERENCES = ".agents/skills/code-review/references/*.md"
HARD_ENG_ENTRY = ".hooks/hard-eng.py"
MESSAGES = "--format=%B%x00"
SUBMODULES = "--ignore-submodules=none"
RAW_DIFF = ("diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", SUBMODULES)
REGULAR_MODES = frozenset({"000000", "100644", "100755"})
SPEC_DOCS = frozenset({"design.md", "ui-library.md"})
JS_SUFFIXES = frozenset({".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts"})
ANALYZABLE_SUFFIXES = frozenset({".py", ".dart", ".rs", *JS_SUFFIXES})
HARNESS_FILES = frozenset({"conftest.py", "setup.py", "setup.cfg", "manage.py"})
BARREL_NAMES = frozenset(
    {
        "__init__.py",
        "index.js",
        "index.jsx",
        "index.ts",
        "index.tsx",
        "index.mjs",
        "index.cjs",
        "index.mts",
        "index.cts",
        "mod.rs",
        "lib.rs",
    }
)
JS_DYNAMIC_IMPORT = re.compile(r"\b(?:import|require)\s*\(\s*(?!['\"])")
JS_LOCAL_PREFIXES = ("/", "@/", "~/", "#", "$")
JS_BUILTIN_PREFIXES = ("node:", "bun:")
JS_DEP_SECTIONS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)
JS_LOCAL_VERSIONS = ("workspace:", "file:", "link:", "portal:", ".", "/")
RUST_UNRESOLVED_RE = re.compile(
    r"\b(?:crate|super)::\{|(?:\bsuper::){2}|#\s*\[\s*path\s*="
)
RUST_INLINE_USE_RE = re.compile(r"\b(crate|super)::([A-Za-z_]\w*(?:::[A-Za-z_]\w*)*)")
RUST_PATH_ROOT_RE = re.compile(r"\b([A-Za-z_]\w*)::")
SAME_CHANGE = "same-change-rebase"
CARRIED_MESSAGES = {
    "hard-eng-update": "the base gained only Hard Eng files.",
    "plan-only": "only plan or docs files changed.",
    "disjoint-rebase": "the branch change is unchanged and the base changes are disjoint.",
    SAME_CHANGE: "the branch change is unchanged and the delta round has nothing to read.",
}


def _doc_links(name: str, text: str) -> set[str]:
    import rule_files

    linked: set[str] = set()
    for _, line in rule_files.prose_lines(text):
        for target in rule_files.link_targets(line):
            if not rule_files.ELSEWHERE.match(target):
                path = unquote(target).partition("#")[0]
                linked.add(
                    posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
                )
    return linked


def linked_files(root: Path, *points: str) -> set[str]:
    """The files that the rule files and the code-review references link to, read at the given revisions."""
    import update

    revisions = tuple(dict.fromkeys(points))
    if not revisions:
        return set()
    try:
        listing = git_text(
            root,
            "grep",
            "-I",
            "--no-color",
            "-n",
            "-e",
            "",
            *revisions,
            "--",
            *sorted(update.RULE_FILES),
            REVIEW_REFERENCES,
        )
    except subprocess.CalledProcessError:
        return set()
    texts: dict[tuple[str, str], list[str]] = {}
    for row in listing.splitlines():
        parts = row.split(":", 3)
        if len(parts) == 4:
            texts.setdefault((parts[0], parts[1]), []).append(parts[3])
    linked: set[str] = set()
    seen_docs: set[tuple[str, str]] = set()
    for (_, name), lines in texts.items():
        joined = "\n".join(lines)
        if (name, joined) not in seen_docs:
            seen_docs.add((name, joined))
            linked.update(_doc_links(name, joined))
    return linked


def reads_review(name: str, linked: set[str]) -> bool:
    import agent_hooks
    import update

    kept = {*agent_hooks.HOOK_FILES.values(), agent_hooks.CODEX_RULES_FILE}
    return (
        name in REVIEW_INPUTS | update.RULE_FILES | kept | {HARD_ENG_ENTRY}
        or name.startswith(REVIEW_FOLDERS)
        or any(
            name == target or name.startswith(target.rstrip("/") + "/")
            for target in linked
        )
    )


def last_completed_review(
    root: Path, revision: str, *, once: bool = False
) -> tuple[str, dict[str, str]]:
    """The newest completed review of this branch since it was made, as its commit and record; empty when none exists, or when it counts for its run only and `once` is not asked."""
    common: Path | None = None
    for index, (commit, made) in enumerate(branch_reflog(root)):
        if made and not index:
            break
        common = common or common_dir(root)
        done = store(root, commit, common=common).with_suffix(".json")
        record = json.loads(done.read_text()) if done.is_file() else {}
        if made and not (
            record.get("carried_from") or record.get("revision") == commit
        ):
            break
        if record and not record["outcome"].startswith("not done"):
            if commit == revision or (record.get("once") and not once):
                return "", {}
            return commit, record
    return "", {}


def carry_source(root: Path, revision: str) -> tuple[str, dict[str, str]]:
    """The newest completed review of this branch since it was made, when it is clean and of an earlier head; else nothing."""
    commit, record = last_completed_review(root, revision)
    return (commit, record) if commit and record["outcome"] == "clean" else ("", {})


def change_of(root: Path, point: str, head: str) -> tuple[str, str]:
    """The change from a point to a head, file for file and blob for blob, and its commit messages."""
    return git_text(root, *RAW_DIFF, point, head), git_text(
        root, "log", MESSAGES, f"{point}..{head}"
    )


def same_change(root: Path, old: tuple[str, str], new: tuple[str, str]) -> bool:
    """Whether the change from one point to one head is, file for file and blob for blob, the change from the other, with the same commit messages."""
    return change_of(root, *old) == change_of(root, *new)


def rebased_head(
    root: Path, old: tuple[str, str], point: str, revision: str
) -> str | None:
    """The commit below `revision` that holds the change from `old`, after a rebase onto `point`; None when no commit does."""
    wanted = change_of(root, *old)
    for commit in git_text(root, "rev-list", f"{point}..{revision}").split()[1:]:
        if change_of(root, point, commit) == wanted:
            return commit
    return None


def carry_to(
    root: Path,
    record: dict[str, str],
    revision: str,
    point: str,
    source: str,
    *,
    reason: str = "hard-eng-update",
) -> dict[str, str]:
    """A clean review of the commit `source`, written as the review of `revision`, which covers the branch from `point`."""
    found = {
        **record,
        "revision": revision,
        "covers": point,
        "carried_from": source,
        "carried_reason": reason,
    }
    found.pop("settled_from", None)
    found.pop("tree", None)
    found.pop("seen", None)
    store(root, revision).with_suffix(".json").write_text(json.dumps(found))
    return found


def clean_start(
    root: Path,
    point: str,
    revision: str | None = None,
    common: Path | None = None,
) -> tuple[str | None, str]:
    """Where a plain `challenge` starts: the newest clean review of this branch when it was an open round and covers the branch from `point`, or, after a rebase, its commit that holds the same change; else the branch point, since a clean closing round checked only old points."""
    if not any(store(root, "", common=common).glob("*.json")):
        return None, point
    revision = revision or git_text(root, "rev-parse", "HEAD")
    head, record = carry_source(root, revision)
    covers = record.get("covers")
    if not (head and isinstance(covers, str)) or record.get("closing"):
        return None, point
    try:
        if covers == point:
            git_text(root, "merge-base", "--is-ancestor", head, revision)
            return head, point
        git_text(root, "merge-base", "--is-ancestor", covers, point)
        start = rebased_head(root, (covers, head), point, revision)
        if start is None:
            return None, point
        reason = _base_carry_reason(root, covers, point, start)
    except subprocess.CalledProcessError:
        return None, point
    if not reason:
        return None, point
    carry_to(root, record, start, point, head, reason=reason)
    return start, point


def _raw_diff_entries(root: Path, start: str, end: str) -> list[tuple[str, str, str]]:
    """Each changed path between `start` and `end` as `(old_mode, new_mode, path)`."""
    raw = subprocess.run(
        ["git", *RAW_DIFF, "-z", start, end],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    parts = raw.split("\0")
    entries: list[tuple[str, str, str]] = []
    index = 0
    while index + 1 < len(parts) and parts[index].startswith(":"):
        fields = parts[index][1:].split(" ")
        entries.append((fields[0], fields[1], parts[index + 1]))
        index += 2
    return entries


def is_safe_plan_or_doc(
    name: str, linked: set[str], packages: dict[str, Group]
) -> bool:
    """Whether `name` is a plan file or plain documentation Markdown that code gates already cover, never rule text, config, or JS site content."""
    if is_plan_path(Path(name)):
        return True
    posix = PurePosixPath(name)
    if posix.suffix.lower() != ".md" or is_rule_file(name):
        return False
    if posix.name.startswith(".") or any(
        part.startswith(".") for part in posix.parts[:-1]
    ):
        return False
    if posix.name.lower() in SPEC_DOCS or reads_review(name, linked):
        return False
    return is_documentation(Path(name), owner_language(packages, name))


def _plan_or_doc_only(root: Path, start: str, revision: str, point: str) -> bool:
    """Whether every change between `start` and `revision` is a regular-file plan or safe documentation edit."""
    entries = _raw_diff_entries(root, start, revision)
    if not entries or any(
        old_mode not in REGULAR_MODES or new_mode not in REGULAR_MODES
        for old_mode, new_mode, _ in entries
    ):
        return False
    names = [name for _, _, name in entries]
    if all(is_plan_path(Path(name)) for name in names):
        return True
    linked = linked_files(root, point, revision)
    packages = configured_packages(root, revision=revision)
    return all(is_safe_plan_or_doc(name, linked, packages) for name in names)


def _is_analyzable_base_code(name: str) -> bool:
    posix = PurePosixPath(name)
    if posix.name.startswith(".") or any(
        part.startswith(".") for part in posix.parts[:-1]
    ):
        return False
    if (
        is_rule_file(name)
        or _is_protected(posix)
        or _is_dependency_file(posix)
        or posix.name in HARNESS_FILES
    ):
        return False
    return posix.suffix.lower() in ANALYZABLE_SUFFIXES


def _touches_ancestor_barrel(remaining_code: set[str], branch_code: set[str]) -> bool:
    branch_dirs = {
        parent for name in branch_code for parent in PurePosixPath(name).parents
    }
    return any(
        PurePosixPath(name).name in BARREL_NAMES
        and PurePosixPath(name).parent in branch_dirs
        for name in remaining_code
    )


def _touches_impact_inputs(
    packages: dict[str, Group], remaining: set[str], branch_code: set[str]
) -> bool:
    branch_pkgs: set[str] = set()
    for name in branch_code:
        matches = [path for path in packages if Path(name).is_relative_to(path)]
        if matches:
            branch_pkgs.add(max(matches, key=len))
    for pkg_path in branch_pkgs:
        try:
            prefixes = impact_inputs(packages[pkg_path])
        except ValueError:
            return True
        for name in remaining:
            rel = PurePosixPath(name)
            if any(rel == pref or rel.is_relative_to(pref) for pref in prefixes):
                return True
    return False


def _has_py_dynamic_import(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id in {"__import__", "import_module"}:
            return True
        if isinstance(func, ast.Attribute) and func.attr == "import_module":
            return True
    return False


def _batch_git_specs(
    root: Path, specs: list[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """Read multiple `(rev, path)` blobs in a single `git cat-file --batch` call."""
    from plan_texts import batch_git_texts

    expressions = {f"{rev}:{name}": (rev, name) for rev, name in specs}
    texts = batch_git_texts(root, list(expressions))
    return {expressions[spec]: text for spec, text in texts.items()}


def _batch_git_blobs(root: Path, rev: str, names: set[str]) -> dict[str, str]:
    """Read multiple blobs at `rev` in a single `git cat-file --batch` call."""
    raw = _batch_git_specs(root, [(rev, name) for name in sorted(names)])
    return {name: text for (_, name), text in raw.items()}


def _js_package_name(spec: str) -> str:
    parts = spec.split("/")
    if spec.startswith("@"):
        return "/".join(parts[:2]) if len(parts) >= 2 and parts[1] else ""
    return parts[0]


def _collect_package_json(text: str, declared: set[str], local: set[str]) -> None:
    try:
        data = json.loads(text)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    if isinstance(name := data.get("name"), str) and name:
        local.add(name)
    for section in JS_DEP_SECTIONS:
        deps = data.get(section)
        if not isinstance(deps, dict):
            continue
        for dep, ver in deps.items():
            if not isinstance(dep, str):
                continue
            if isinstance(ver, str) and not ver.startswith(JS_LOCAL_VERSIONS):
                declared.add(dep)
            else:
                local.add(dep)


def _tsconfig_aliases(
    configs: dict[str, str],
) -> tuple[tuple[str, bool], ...] | None:
    if not configs:
        return ()
    from untrusted_input import jsonc_config

    aliases: list[tuple[str, bool]] = []
    for name, text in configs.items():
        try:
            data = jsonc_config(name, text)
        except (ValueError, TypeError):
            return None
        options = data.get("compilerOptions")
        paths = options.get("paths") if isinstance(options, dict) else None
        if not isinstance(paths, dict):
            continue
        for key in paths:
            if isinstance(key, str) and key:
                aliases.append((key.split("*", 1)[0], "*" in key))
    return tuple(aliases)


def _js_context(pkg_blobs: dict[str, str], config_blobs: dict[str, str]) -> _JsContext:
    if not pkg_blobs:
        return set(), ()
    declared: set[str] = set()
    local: set[str] = set()
    for text in pkg_blobs.values():
        _collect_package_json(text, declared, local)
    aliases = _tsconfig_aliases(config_blobs)
    if aliases is None:
        return set(), ()
    return declared - local, aliases


def _rust_workspace_crates(manifests: dict[str, str]) -> set[str]:
    if not manifests:
        return set()
    import tomllib

    crates: set[str] = set()
    for text in manifests.values():
        try:
            data = tomllib.loads(text)
        except ValueError:
            continue
        pkg = data.get("package")
        name = pkg.get("name") if isinstance(pkg, dict) else None
        if isinstance(name, str) and name:
            crates.add(name.replace("-", "_"))
    return crates


def _python_file_imports(
    rel: str, text: str, py_layout: PyLayout | None
) -> set[str] | None:
    import bloat_audit

    if py_layout is None:
        return None
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    if _has_py_dynamic_import(tree):
        return None
    return bloat_audit._python_imports(rel, tree, py_layout)


def _matches_ts_alias(spec: str, aliases: tuple[tuple[str, bool], ...]) -> bool:
    return any(
        spec.startswith(prefix) if wildcard else spec == prefix
        for prefix, wildcard in aliases
    )


def _js_file_imports(
    rel: str, text: str, all_set: set[str], js_ctx: _JsContext
) -> set[str] | None:
    import bloat_audit

    if JS_DYNAMIC_IMPORT.search(text):
        return None
    external_deps, aliases = js_ctx
    targets: set[str] = set()
    for match in bloat_audit.JS_IMPORT_RE.finditer(text):
        spec = match[1] or match[2]
        if not spec or spec.startswith(JS_BUILTIN_PREFIXES):
            continue
        if spec.startswith("."):
            hit = bloat_audit._resolve_js_spec(rel, spec, all_set)
            if hit is None:
                return None
            targets.add(hit)
            continue
        if (
            spec.startswith(JS_LOCAL_PREFIXES)
            or _matches_ts_alias(spec, aliases)
            or _js_package_name(spec) not in external_deps
        ):
            return None
    targets.discard(rel)
    return targets


def _rust_mod_target(rel: str, mod: str, all_set: set[str]) -> str | None:
    posix = PurePosixPath(rel)
    parent = posix.parent
    base = (
        parent if posix.name in {"lib.rs", "main.rs", "mod.rs"} else parent / posix.stem
    )
    for candidate in (f"{base}/{mod}.rs", f"{base}/{mod}/mod.rs"):
        clean = candidate.removeprefix("./")
        if clean in all_set:
            return clean
    return None


def _rust_file_imports(
    rel: str, text: str, all_set: set[str], workspace_crates: set[str]
) -> set[str] | None:
    import bloat_audit

    posix = PurePosixPath(rel)
    if RUST_UNRESOLVED_RE.search(text):
        return None
    non_root = posix.parts[:1] != ("src",)
    if (non_root or workspace_crates) and any(
        (non_root and match[1] == "crate") or match[1] in workspace_crates
        for match in RUST_PATH_ROOT_RE.finditer(text)
    ):
        return None
    targets: set[str] = set()
    for match in bloat_audit.RUST_MOD_RE.finditer(text):
        hit = _rust_mod_target(rel, match[1], all_set)
        if hit is None:
            return None
        targets.add(hit)
    for match in RUST_INLINE_USE_RE.finditer(text):
        base = PurePosixPath("src") if match[1] == "crate" else posix.parent.parent
        chain = match[2].split("::")
        hit = next(bloat_audit.rust_chain_targets(base, chain, all_set), None)
        if hit is None:
            return None
        targets.add(hit)
    targets.discard(rel)
    return targets


def _extract_file_imports(
    rel: str,
    text: str,
    all_set: set[str],
    indexes: _ImportIndexes,
) -> set[str] | None:
    import bloat_audit

    py_layout, dart_index, js_ctx, rust_crates = indexes
    suffix = PurePosixPath(rel).suffix.lower()
    if suffix == ".py":
        return _python_file_imports(rel, text, py_layout)
    if suffix in JS_SUFFIXES:
        return _js_file_imports(rel, text, all_set, js_ctx)
    if suffix == ".dart":
        return (
            None
            if dart_index is None
            else bloat_audit._dart_imports(rel, text, all_set, dart_index)
        )
    if suffix == ".rs":
        return _rust_file_imports(rel, text, all_set, rust_crates)
    return None


def _file_targets(
    rel: str,
    texts: list[str],
    all_set: set[str],
    indexes: _ImportIndexes,
) -> set[str] | None:
    targets: set[str] = set()
    for text in texts:
        found = _extract_file_imports(rel, text, all_set, indexes)
        if found is None:
            return None
        targets.update(found)
    return targets


def _forward_reach(
    root: Path,
    rev: str,
    seeds: set[str],
    forbidden: set[str],
    all_set: set[str],
    indexes: _ImportIndexes,
    prefetched: dict[str, str],
    fetched: set[str],
    extra_blobs: dict[str, str] | None = None,
) -> bool:
    """Whether every reachable static import from `seeds` resolves cleanly and stays disjoint from `forbidden`."""
    seen = set(seeds)
    frontier = set(seeds)
    extra = extra_blobs or {}
    while frontier:
        missing = frontier - fetched
        if missing:
            prefetched.update(_batch_git_blobs(root, rev, missing))
            fetched.update(missing)
        next_frontier: set[str] = set()
        for rel in sorted(frontier):
            texts = [source[rel] for source in (prefetched, extra) if rel in source]
            targets = _file_targets(rel, texts, all_set, indexes)
            if targets is None or not targets.isdisjoint(forbidden):
                return False
            fresh = {
                target
                for target in targets - seen
                if PurePosixPath(target).suffix.lower() in ANALYZABLE_SUFFIXES
            }
            seen.update(fresh)
            next_frontier.update(fresh)
        frontier = next_frontier
    return True


def _manifest_sets(
    tracked: list[str], wanted_suffixes: set[str]
) -> tuple[set[str], set[str], set[str]]:
    pkg_files: set[str] = set()
    ts_configs: set[str] = set()
    cargo_files: set[str] = set()
    need_js = bool(wanted_suffixes & JS_SUFFIXES)
    need_rs = ".rs" in wanted_suffixes
    if not (need_js or need_rs):
        return pkg_files, ts_configs, cargo_files
    for name in tracked:
        posix = PurePosixPath(name)
        if need_rs and posix.name == "Cargo.toml":
            cargo_files.add(name)
        elif need_js and "node_modules" not in posix.parts:
            if posix.name == "package.json":
                pkg_files.add(name)
            elif posix.suffix.lower() in {".json", ".jsonc"} and posix.name.startswith(
                ("tsconfig", "jsconfig")
            ):
                ts_configs.add(name)
    return pkg_files, ts_configs, cargo_files


def _imports_disjoint(
    root: Path,
    old: str,
    point: str,
    rebased: str,
    branch_code: set[str],
    remaining_code: set[str],
) -> bool:
    """Whether `remaining_code` and `branch_code` have no direct or transitive static import edge in either direction."""
    from python_package_layout import build_py_layout

    tracked = [
        name
        for name in subprocess.check_output(
            ["git", "ls-tree", "-r", "--name-only", "-z", rebased],
            cwd=root,
            text=True,
        ).split("\0")
        if name
    ]
    tracked_set = set(tracked)
    all_set = tracked_set | remaining_code | branch_code
    wanted_suffixes = {
        PurePosixPath(name).suffix.lower() for name in branch_code | remaining_code
    }
    py_files = (
        [name for name in all_set if name.endswith(".py")]
        if ".py" in wanted_suffixes
        else []
    )
    py_layout = (
        build_py_layout(root, py_files, repo_paths=tracked) if py_files else None
    )
    dart_index: DartIndex | None = None
    if ".dart" in wanted_suffixes:
        from dart_pubspec import load_dart_index

        dart_index = load_dart_index(
            root,
            [name for name in tracked if PurePosixPath(name).name == "pubspec.yaml"],
        )
    pkg_files, ts_configs, cargo_files = _manifest_sets(tracked, wanted_suffixes)
    initial_rebased = (
        branch_code | remaining_code | pkg_files | ts_configs | cargo_files
    )
    deleted_branch = branch_code - tracked_set
    specs = [
        *((rebased, name) for name in sorted(initial_rebased)),
        *((old, name) for name in sorted(remaining_code)),
        *((point, name) for name in sorted(deleted_branch)),
    ]
    batched = _batch_git_specs(root, specs)
    prefetched = {
        name: batched[(rebased, name)]
        for name in initial_rebased
        if (rebased, name) in batched
    }
    fetched = set(initial_rebased)
    js_ctx = _js_context(
        {name: prefetched[name] for name in pkg_files if name in prefetched},
        {name: prefetched[name] for name in ts_configs if name in prefetched},
    )
    rust_crates = _rust_workspace_crates(
        {name: prefetched[name] for name in cargo_files if name in prefetched}
    )
    indexes: _ImportIndexes = (py_layout, dart_index, js_ctx, rust_crates)
    branch_extra = {
        name: batched[(point, name)]
        for name in deleted_branch
        if (point, name) in batched
    }
    old_blobs = {
        name: batched[(old, name)] for name in remaining_code if (old, name) in batched
    }
    return _forward_reach(
        root,
        rebased,
        branch_code,
        remaining_code,
        all_set,
        indexes,
        prefetched,
        fetched,
        branch_extra,
    ) and _forward_reach(
        root,
        rebased,
        remaining_code,
        branch_code,
        all_set,
        indexes,
        prefetched,
        fetched,
        old_blobs,
    )


def _base_carry_reason(root: Path, old: str, point: str, rebased: str) -> str | None:
    """`'hard-eng-update'`, `'disjoint-rebase'`, or None when base changes since `old` require a review."""
    import update
    from release_history import recorded_revisions

    entries = _raw_diff_entries(root, old, point)
    if not entries or any(
        old_mode not in REGULAR_MODES or new_mode not in REGULAR_MODES
        for old_mode, new_mode, _ in entries
    ):
        return None
    names = {name for _, _, name in entries}
    linked = linked_files(root, point, rebased)
    if any(reads_review(name, linked) for name in names):
        return None
    found = recorded_revisions(root, old)
    proven = (
        update.proven_installed(root, old, names, *found)
        if found is not None and found[0] != found[1]
        else set()
    )
    remaining = names - proven
    if not remaining:
        return "hard-eng-update"
    branch_names = {name for _, _, name in _raw_diff_entries(root, point, rebased)}
    if remaining & branch_names:
        return None
    packages = configured_packages(root, revision=rebased)
    remaining_docs = {
        name for name in remaining if is_safe_plan_or_doc(name, linked, packages)
    }
    remaining_code = remaining - remaining_docs
    if not all(_is_analyzable_base_code(name) for name in remaining_code):
        return None
    if not remaining_code:
        return "disjoint-rebase"
    branch_code = {
        name for name in branch_names if not is_safe_plan_or_doc(name, linked, packages)
    }
    if not all(
        PurePosixPath(name).suffix.lower() in ANALYZABLE_SUFFIXES
        for name in branch_code
    ):
        return None
    if _touches_ancestor_barrel(remaining_code, branch_code) or _touches_impact_inputs(
        packages, remaining, branch_code
    ):
        return None
    return (
        "disjoint-rebase"
        if _imports_disjoint(root, old, point, rebased, branch_code, remaining_code)
        else None
    )


def _settled_in_code(
    root: Path,
    revision: str,
    point: str,
    head: str,
    record: dict[str, str],
) -> dict[str, str]:
    """Settle a findings round as clean in code when only plan files changed since `head` and every cited finding is answered."""
    if record.get("covers") != point:
        return {}
    git_text(root, "merge-base", "--is-ancestor", head, revision)
    entries = _raw_diff_entries(root, head, revision)
    if not entries or any(
        old_mode not in REGULAR_MODES
        or new_mode not in REGULAR_MODES
        or not is_plan_path(Path(name))
        for old_mode, new_mode, name in entries
    ):
        return {}
    output = Path(record.get("output", ""))
    text = output.read_text(errors="replace") if output.is_file() else ""
    if not any(FINDING_START.match(line) for line in text.splitlines()):
        return {}
    if unanswered_findings(root, record, revision, point=point):
        return {}
    dest = store(root, revision)
    dest.parent.mkdir(parents=True, exist_ok=True)
    out_file = dest.with_suffix(".txt")
    out_file.write_text(
        f"Settled in code from the review by {record['reviewer']} at {head}: "
        "every finding is answered by a plan decline or Decision line and nothing else changed.\n"
        "VERDICT: clean\n"
    )
    settled: dict[str, str] = {
        "reviewer": record["reviewer"],
        "revision": revision,
        "outcome": "clean",
        "covers": point,
        "output": str(out_file),
        "closing": "yes",
        "settled_from": head,
    }
    if fresh := record.get("fresh"):
        settled["fresh"] = fresh
    if via := record.get("via"):
        settled["via"] = via
    if model := record.get("model"):
        settled["model"] = model
    if once := record.get("once"):
        settled["once"] = once
    dest.with_suffix(".json").write_text(json.dumps(settled))
    return settled


def _carry_clean(
    root: Path,
    revision: str,
    point: str,
    old: str,
    head: str,
    record: dict[str, str],
) -> dict[str, str]:
    from challenge_tree import review_tree

    if old == point:
        if record.get("once") and (
            len(set(git_text(root, "rev-parse", f"{head}^", f"{revision}^").split()))
            > 1
        ):
            git_text(root, "merge-base", "--is-ancestor", head, revision)
        if _plan_or_doc_only(root, head, revision, review_tree(point) or point):
            return carry_to(root, record, revision, point, head, reason="plan-only")
        return {}
    git_text(root, "merge-base", "--is-ancestor", old, point)
    if same_change(root, (old, head), (point, revision)):
        rebased = revision
    else:
        start = rebased_head(root, (old, head), point, revision)
        if start is None or not _plan_or_doc_only(root, start, revision, point):
            return {}
        rebased = start
    if reason := _base_carry_reason(root, old, point, rebased):
        return carry_to(root, record, revision, point, head, reason=reason)
    if rebased != revision:
        return {}
    return _carry_empty_delta(root, record, revision, point, head)


def _carry_empty_delta(
    root: Path, record: dict[str, str], revision: str, point: str, head: str
) -> dict[str, str]:
    """Carry a clean review of the same change when the delta round that would open has no line and no point to read."""
    from challenge_bundle import DELTA_ROUND, review_closing

    if review_closing(root, (revision, point), "clean") != [DELTA_ROUND]:
        return {}
    return carry_to(root, record, revision, point, head, reason=SAME_CHANGE)


def _carry_equal_tree(root: Path, revision: str, point: str) -> dict[str, str]:
    """Carry the clean review of an earlier commit that has the tree of `revision`, after a history rewrite such as a squash; the checkout must be clean."""
    from challenge_tree import EQUAL_TREE, equal_tree_review

    source, record = equal_tree_review(root, revision, point)
    if not source or git_text(root, "status", "--porcelain", "--untracked-files=all"):
        return {}
    return carry_to(root, record, revision, point, source, reason=EQUAL_TREE)


def carried(root: Path, revision: str, *, covers: str | None = None) -> dict[str, str]:
    """Carry a clean review across plan/docs-only commits, a Hard Eng update, a disjoint-base rebase, a same-change rebase whose delta round has nothing to read, or a history rewrite with an equal tree, or settle answered findings in code; a review that counts for its run only carries across plan/docs-only commits alone."""
    from challenge_tree import review_cover, review_tree

    head, record = last_completed_review(root, revision, once=True)
    point = covers or review_cover(root, revision, default_branch_point(root))
    old = record.get("covers")
    if not point:
        return {}
    if (record.get("once") or review_tree(point)) and (record.get("outcome"), old) != (
        "clean",
        point,
    ):
        head = ""
    if not (head and isinstance(old, str)):
        return _carry_equal_tree(root, revision, point)
    if git_text(root, "status", "--porcelain", "--untracked-files=all"):
        return {}
    try:
        if record["outcome"] == "findings":
            return _settled_in_code(root, revision, point, head, record)
        if record["outcome"] == "clean" and (
            found := _carry_clean(root, revision, point, old, head, record)
        ):
            return found
    except subprocess.CalledProcessError:
        pass
    return _carry_equal_tree(root, revision, point)


def carry_note(record: dict[str, str]) -> str:
    """The carry or settle explanation line for `shown()`, or empty when `record` ran directly."""
    if source := record.get("carried_from"):
        reason = record.get("carried_reason", "hard-eng-update")
        if reason == "equal-tree":
            return f"Carried across an equal tree from {source}: the code is the same."
        why = CARRIED_MESSAGES.get(reason, CARRIED_MESSAGES["hard-eng-update"])
        return f"Carried from the clean review at {source}: {why}"
    if settled := record.get("settled_from"):
        return (
            f"Settled in code from the review at {settled}: "
            "every finding is answered in the plans and nothing else changed."
        )
    return ""
