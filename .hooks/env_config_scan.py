"""HE-ENV-CONFIG: single-owner validation, exempt path rules, and linear hard-coded value scanning."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from env_config_names import ENV_DIR
from env_config_parity import safe_owner_pattern
from env_config_reads import env_read_lines, string_literals
from env_config_values import (
    PROJECT_ID_KEYS,
    FlatEnv,
    canonical_bare_domain,
    canonical_url_and_host,
    display_key,
    flatten_json,
    has_symlink_component,
    is_isolating_key,
    per_project_hosts,
)
from generated_marks import generated_sources
from plans import _is_test as is_test_path
from project_files import PACKAGE_MANIFESTS, UNOWNED, name_path
from secret_text import GOOGLE_API_KEY_RE, PUBLIC_API_QUALIFIERS, key_words
from source_scan import lacks

SOURCE_SUFFIXES = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".py",
    ".dart",
    ".swift",
    ".rs",
    ".go",
)
EXEMPT_FOLDERS = frozenset(
    {
        "scripts",
        "script",
        "tool",
        "tools",
        "e2e",
        "fixtures",
        "fixture",
        "mocks",
        "mock",
        "testdata",
        "testsupport",
        "test-support",
        "test_support",
        "testhelpers",
        "test-helpers",
        "test_helpers",
        "__mocks__",
        "__fixtures__",
    }
)
BUILD_CONFIG_RE = re.compile(
    r"^(?:"
    r"(?:next|vite|vitest|wrangler|playwright(?:\.[^.]+)?|jest|postcss|tailwind|"
    r"drizzle|prisma|open-next|capacitor|webpack|rollup|metro|babel|astro|svelte|"
    r"nuxt|eslint|prettier|tsup|esbuild|sentry(?:\.[^.]+)?)\.config\."
    r"|vitest\.workspace\."
    r")",
    re.IGNORECASE,
)
CANONICAL_CONFIG_STEMS = frozenset(
    {
        "config",
        "env",
        "environment",
        "environments",
        "app_config",
        "app-config",
        "appconfig",
        "env_config",
        "env-config",
        "envconfig",
        "runtime_config",
        "runtime-config",
        "runtimeconfig",
    }
)
PUBLIC_VENDOR_KEY_RE = re.compile(r"^(?:pk_(?:live|test)_|sb_publishable_)")
GENERIC_ENV_WORDS = frozenset(
    {
        "local",
        "dev",
        "development",
        "staging",
        "stage",
        "stg",
        "preview",
        "prod",
        "prd",
        "production",
        "test",
    }
)
HOST_LEAF_WORDS = frozenset({"host", "hostname", "domain"})
GLOB_META_RE = re.compile(r"[*?\[\]]")
URL_END_BOUNDARY = frozenset(" /?#\"'`,;)]}>\t\r\n")

type TargetEntry = tuple[str, str, str, str]
type TargetMatcher = tuple[
    dict[str, tuple[str, str]],
    re.Pattern[str] | None,
    dict[str, tuple[str, str, str]],
]


def _normalize_glob(pattern: str) -> str:
    return pattern.strip().removeprefix("./")


def segment_match(name: str, pattern: str) -> bool:
    """Match POSIX path segments strictly with equal segment counts (`*` never crosses `/`, `**` refused)."""
    name_parts = PurePosixPath(name).parts
    pat_parts = PurePosixPath(_normalize_glob(pattern)).parts
    if "**" in pat_parts or len(name_parts) != len(pat_parts):
        return False
    return all(
        fnmatch.fnmatchcase(seg, pat)
        for seg, pat in zip(name_parts, pat_parts, strict=True)
    )


def is_exempt_source(name: str) -> bool:
    """Files exempt from production single-config-owner scanning."""
    path = name_path(name)
    if path.suffix not in SOURCE_SUFFIXES or path.name.endswith(
        (".d.ts", ".d.mts", ".d.cts")
    ):
        return True
    if name.startswith(UNOWNED) or is_test_path(path) or path.name.endswith("_test.go"):
        return True
    if EXEMPT_FOLDERS.intersection(part.lower() for part in path.parts[:-1]):
        return True
    return path.name == "Package.swift" or bool(BUILD_CONFIG_RE.match(path.name))


def _package_root_for(name: str, package_roots: set[str]) -> str:
    for parent in PurePosixPath(name).parents:
        folder = parent.as_posix()
        if folder in package_roots:
            return folder
    return "."


def _discover_package_roots(root: Path, names: list[str]) -> set[str]:
    roots = {"."}
    for name in names:
        path = name_path(name)
        if (
            path.name in PACKAGE_MANIFESTS
            and not has_symlink_component(root, name)
            and (root / name).is_file()
        ):
            roots.add(path.parent.as_posix())
    return roots


def _is_public_provider_api_key(key_path: tuple[str, ...]) -> bool:
    if not key_path:
        return False
    words = key_words(key_path[-1])
    if words[-2:] != ["api", "key"]:
        return False
    if set(words) & PUBLIC_API_QUALIFIERS:
        return True
    return len(key_path) >= 2 and "firebase" in key_words(key_path[-2])


def _classify_isolating_str(
    key_path: tuple[str, ...],
    value: str,
    label: str,
    leaf_words: list[str],
    *,
    is_explicit_pid: bool,
) -> list[tuple[str, str, str]]:
    is_host_leaf = bool(leaf_words and leaf_words[-1] in HOST_LEAF_WORDS)
    if (is_host_leaf or is_isolating_key(key_path)) and (
        bare := canonical_bare_domain(value)
    ):
        return [(bare, label, "domain")]
    if is_isolating_key(key_path) or _is_public_provider_api_key(key_path):
        min_len = 3 if ((value.isascii() and value.isdigit()) or is_explicit_pid) else 6
        return [(value, label, "token" if len(value) >= min_len else "exact")]
    return []


def _classify_str_hardcoded(
    key_path: tuple[str, ...], value: str
) -> list[tuple[str, str, str]]:
    if not value:
        return []
    label = display_key(key_path)
    leaf_words = key_words(key_path[-1]) if key_path else []
    is_explicit_pid = "".join(leaf_words) in PROJECT_ID_KEYS
    if value.lower() in GENERIC_ENV_WORDS:
        return [(value, label, "exact")] if is_explicit_pid else []
    canon_url, _ = canonical_url_and_host(value)
    if canon_url is not None and len(canon_url) >= 10:
        found = [(canon_url, label, "url")]
        found.extend((host, label, "domain") for host in per_project_hosts(value))
        return found
    if PUBLIC_VENDOR_KEY_RE.search(value) or GOOGLE_API_KEY_RE.fullmatch(value):
        return [(value, label, "token")]
    if proj_hosts := per_project_hosts(value):
        return [(host, label, "domain") for host in proj_hosts]
    return _classify_isolating_str(
        key_path, value, label, leaf_words, is_explicit_pid=is_explicit_pid
    )


def _classify_hardcoded(
    key_path: tuple[str, ...], raw_val: object
) -> list[tuple[str, str, str]]:
    if isinstance(raw_val, list):
        out: list[tuple[str, str, str]] = []
        for item in raw_val:
            if isinstance(item, dict):
                for sub_path, (_, sub_val) in sorted(flatten_json(item).items()):
                    out.extend(_classify_hardcoded((*key_path, *sub_path), sub_val))
            else:
                out.extend(_classify_hardcoded(key_path, item))
        return out
    if isinstance(raw_val, dict):
        return [
            entry
            for sub_path, (_, sub_val) in sorted(flatten_json(raw_val).items())
            for entry in _classify_hardcoded((*key_path, *sub_path), sub_val)
        ]
    if isinstance(raw_val, bool) or raw_val is None:
        return []
    if isinstance(raw_val, (int, float)):
        if not is_isolating_key(key_path):
            return []
        num = (
            int(raw_val)
            if isinstance(raw_val, float) and raw_val.is_integer()
            else raw_val
        )
        text = str(num)
        return [(text, display_key(key_path), "token" if len(text) >= 3 else "exact")]
    if isinstance(raw_val, str):
        return _classify_str_hardcoded(key_path, raw_val.strip())
    return []


def extract_hardcoded_targets(parsed: dict[str, FlatEnv]) -> list[TargetEntry]:
    """Return `(value, env, display_key, kind)` tuples worth scanning in source literals."""
    seen: dict[tuple[str, str], tuple[str, str]] = {}
    for env, leaves in sorted(parsed.items()):
        for key_path, (_, raw_val) in sorted(leaves.items()):
            for value, label, kind in _classify_hardcoded(key_path, raw_val):
                seen.setdefault((value, kind), (env, label))
    return [
        (value, env, label, kind)
        for (value, kind), (env, label) in sorted(
            seen.items(), key=lambda item: (-len(item[0][0]), item[0][0], item[0][1])
        )
    ]


def compile_target_matcher(targets: list[TargetEntry]) -> TargetMatcher:
    """Compile one O(N) alternation regex and exact lookup table for all target values."""
    exact_map: dict[str, tuple[str, str]] = {}
    sub_map: dict[str, tuple[str, str, str]] = {}
    for value, env, label, kind in targets:
        if kind == "exact":
            exact_map.setdefault(value, (env, label))
        else:
            sub_map.setdefault(value.lower(), (env, label, kind))
    if not sub_map:
        return exact_map, None, sub_map
    ordered = sorted(sub_map, key=lambda s: (-len(s), s))
    pattern = re.compile("|".join(re.escape(item) for item in ordered), re.IGNORECASE)
    return exact_map, pattern, sub_map


def _boundary_ok(text: str, start: int, end: int, kind: str) -> bool:
    before = text[start - 1] if start > 0 else ""
    after = text[end] if end < len(text) else ""
    if kind == "url":
        if before and (before.isalnum() or before in "_-"):
            return False
        return not after or after in URL_END_BOUNDARY
    if kind == "domain":
        if before and (before.isalnum() or before in "._-@"):
            return False
        return not after or not (after.isalnum() or after in "._-")
    if before and (before.isalnum() or before == "_"):
        return False
    return not after or not (after.isalnum() or after == "_")


type HardcodedMatch = tuple[str, int, str, str, str]


class SourceFacts(NamedTuple):
    """Reusable per-tree production source facts independent of `environments/*.json` contents."""

    symlinks: list[str]
    production: list[str]
    package_roots: set[str]
    env_reads: dict[str, list[int]]
    explicit_owners: tuple[set[str], list[str]] | None
    literals: dict[str, list[tuple[int, str]]]


EMPTY_SOURCE_FACTS = SourceFacts([], [], set(), {}, None, {})


type FileMatches = list[tuple[int, str, str, str]]


class SourceScan(NamedTuple):
    """Cached live source-scan state reusable for base comparisons."""

    facts: SourceFacts
    targets: list[TargetEntry]
    hits: list[str]
    hardcoded: list[HardcodedMatch]


EMPTY_SOURCE_SCAN = SourceScan(EMPTY_SOURCE_FACTS, [], [], [])


def _file_literals(
    name: str, text: str, cache: dict[str, list[tuple[int, str]]] | None
) -> list[tuple[int, str]]:
    if cache is None:
        return string_literals(name, text)
    if (lits := cache.get(name)) is None:
        lits = cache[name] = string_literals(name, text)
    return lits


def _scan_literal_subs(
    literal: str,
    pattern: re.Pattern[str] | None,
    sub_map: dict[str, tuple[str, str, str]],
) -> list[tuple[str, str, str]]:
    if pattern is None:
        return []
    found: list[tuple[str, str, str]] = []
    for match in pattern.finditer(literal):
        value = match.group(0).lower()
        entry = sub_map.get(value)
        if entry is not None and _boundary_ok(
            literal, match.start(), match.end(), entry[2]
        ):
            found.append((entry[0], entry[1], value))
    return found


def _append_unique(
    matches: FileMatches,
    seen: set[tuple[int, str, str, str]],
    item: tuple[int, str, str, str],
) -> None:
    if item not in seen:
        seen.add(item)
        matches.append(item)


def _holds_no_target(
    name: str,
    text: str,
    exact_map: dict[str, tuple[str, str]],
    sub_map: dict[str, tuple[str, str, str]],
) -> bool:
    """Whether no literal of the file can hold a target: a value that no escape or doubled brace spells must stand in the text itself."""
    if "\\" in text or (name.endswith(".py") and "{{" in text):
        return False
    if not (text.isascii() or "".join(sub_map).isascii()):
        return False
    return not any(value in text for value in exact_map) and lacks(text, sub_map)


def _hardcoded_matches(
    name: str,
    text: str,
    targets: list[TargetEntry],
    *,
    matcher: TargetMatcher | None = None,
    literals: dict[str, list[tuple[int, str]]] | None = None,
) -> FileMatches:
    if not targets:
        return []
    exact_map, pattern, sub_map = (
        matcher if matcher is not None else compile_target_matcher(targets)
    )
    matches: FileMatches = []
    if _holds_no_target(name, text, exact_map, sub_map):
        return matches
    seen: set[tuple[int, str, str, str]] = set()
    for line_no, literal in _file_literals(name, text, literals):
        stripped = literal.strip()
        if not stripped:
            continue
        if (exact := exact_map.get(stripped)) is not None:
            _append_unique(matches, seen, (line_no, exact[0], exact[1], stripped))
        for env, label, value in _scan_literal_subs(literal, pattern, sub_map):
            _append_unique(matches, seen, (line_no, env, label, value))
    return matches


def format_hardcoded_hits(
    name: str, matches: list[tuple[int, str, str, str]]
) -> list[tuple[int, str]]:
    """Deduplicate raw `(line_no, env, label, matched_value)` matches into `(line_no, message)` findings."""
    hits: list[tuple[int, str]] = []
    seen: set[tuple[int, str, str]] = set()
    for line_no, env, label, _ in matches:
        if (line_no, env, label) not in seen:
            seen.add((line_no, env, label))
            hits.append(
                (
                    line_no,
                    f"{name}:{line_no} hard-codes {label} from {ENV_DIR}/{env}.json; read it from the config owner",
                )
            )
    return hits


def hardcoded_value_hits(
    name: str,
    text: str,
    targets: list[TargetEntry],
    *,
    matcher: TargetMatcher | None = None,
) -> list[tuple[int, str]]:
    """Return `(line_no, message)` pairs for hard-coded environment values found in `name`."""
    return format_hardcoded_hits(
        name, _hardcoded_matches(name, text, targets, matcher=matcher)
    )


def validate_owner_patterns(
    owners: list[str], production_names: list[str], package_roots: set[str]
) -> tuple[set[str], list[str]]:
    """Validate `shipping.config_owners` with segment-strict matching and anti-bypass checks."""
    findings: list[str] = []
    matched_owners: set[str] = set()
    production_set = set(production_names)
    for raw in owners:
        pattern = _normalize_glob(raw)
        if "**" in PurePosixPath(pattern).parts or "**" in pattern:
            findings.append(
                f"hard-eng.gates.json: config_owners entry {safe_owner_pattern(raw)} cannot use '**'; "
                "use exact paths or single-segment globs like apps/*/src/config.ts"
            )
            continue
        final = PurePosixPath(pattern).name
        has_glob = bool(GLOB_META_RE.search(pattern))
        if has_glob and GLOB_META_RE.search(final):
            findings.append(
                f"hard-eng.gates.json: config_owners entry {safe_owner_pattern(raw)} uses a filename wildcard; "
                "name the exact config file (for example apps/*/src/config.ts)"
            )
            continue
        hits: list[str] = (
            [name for name in production_names if segment_match(name, pattern)]
            if has_glob
            else ([pattern] if pattern in production_set else [])
        )
        if not hits:
            findings.append(
                f"hard-eng.gates.json: config_owners entry {safe_owner_pattern(raw)} matches no production source file"
            )
        matched_owners.update(hits)
    by_pkg: dict[str, list[str]] = {}
    for name in production_names:
        by_pkg.setdefault(_package_root_for(name, package_roots), []).append(name)
    for pkg, files in sorted(by_pkg.items()):
        if len(files) >= 2 and all(name in matched_owners for name in files):
            findings.append(
                f"hard-eng.gates.json: config_owners covers every production source file in {pkg}; "
                "list only the config owner modules"
            )
    return matched_owners, findings


def _implicit_canonical_owners(
    production_names: list[str],
    package_roots: set[str],
    is_active: Callable[[str], bool],
) -> tuple[set[str], list[str]]:
    by_pkg: dict[str, list[str]] = {}
    for name in production_names:
        if name_path(name).stem.lower() in CANONICAL_CONFIG_STEMS:
            by_pkg.setdefault(_package_root_for(name, package_roots), []).append(name)
    exempt: set[str] = set()
    findings: list[str] = []
    for pkg, files in sorted(by_pkg.items()):
        active = [name for name in files if is_active(name)]
        if len(active) <= 1:
            exempt.update(active if active else files[:1])
        else:
            joined = ", ".join(sorted(active))
            findings.append(
                f"{pkg}: multiple config files read or hold environment values ({joined}); "
                "consolidate into one config owner or declare exact paths in shipping.config_owners"
            )
    return exempt, findings


def _production_names(root: Path, texts: dict[str, str]) -> list[str]:
    candidates = [name for name in sorted(texts) if not is_exempt_source(name)]
    skipped = generated_sources(root, candidates)
    return [name for name in candidates if name not in skipped]


def _source_symlink_findings(root: Path, all_names: list[str]) -> list[str]:
    return [
        f"{name}:1 is a symlink; keep production source files as regular files"
        for name in sorted(all_names)
        if not is_exempt_source(name) and has_symlink_component(root, name)
    ]


def collect_source_facts(
    root: Path, all_names: list[str], texts: dict[str, str], owners: list[str]
) -> SourceFacts:
    """Collect production source paths, package roots, symlinks, explicit owners, and non-owner direct env reads once."""
    symlinks = _source_symlink_findings(root, all_names)
    production = _production_names(root, texts)
    package_roots = _discover_package_roots(root, all_names)
    explicit = (
        validate_owner_patterns(owners, production, package_roots) if owners else None
    )
    skip = explicit[0] if explicit is not None else set()
    env_reads = {
        name: env_read_lines(name, texts[name])
        for name in production
        if name not in skip
    }
    return SourceFacts(symlinks, production, package_roots, env_reads, explicit, {})


def evaluate_source_facts(
    facts: SourceFacts,
    texts: dict[str, str],
    targets: list[TargetEntry],
) -> tuple[list[str], list[HardcodedMatch]]:
    """Evaluate environment-dependent owner and hardcoded-value findings reusing `SourceFacts` and cached literals."""
    matcher = compile_target_matcher(targets) if targets else None
    cached: dict[str, FileMatches] = {}

    def file_matches(name: str) -> FileMatches:
        if (hits := cached.get(name)) is None:
            hits = cached[name] = _hardcoded_matches(
                name, texts[name], targets, matcher=matcher, literals=facts.literals
            )
        return hits

    findings = list(facts.symlinks)
    owner_files, owner_errors = (
        facts.explicit_owners
        if facts.explicit_owners is not None
        else _implicit_canonical_owners(
            facts.production,
            facts.package_roots,
            lambda name: bool(facts.env_reads[name] or file_matches(name)),
        )
    )
    findings.extend(owner_errors)
    hardcoded: list[HardcodedMatch] = []
    for name in facts.production:
        if name in owner_files:
            continue
        for line_no in facts.env_reads[name]:
            findings.append(
                f"{name}:{line_no} reads environment variables outside a config owner; "
                "move reads into the package config owner (or declare it in shipping.config_owners)"
            )
        raw = file_matches(name)
        hardcoded.extend(
            (name, line_no, env, label, val) for line_no, env, label, val in raw
        )
        findings.extend(message for _, message in format_hardcoded_hits(name, raw))
    return findings, hardcoded


def shifted_hardcoded_hits(
    scan: SourceScan, texts: dict[str, str], base_parsed: dict[str, FlatEnv]
) -> list[str]:
    """Hard-coded matches live under edited `environments/*.json` that were absent on the base."""
    from collections import Counter

    base_targets = extract_hardcoded_targets(base_parsed)
    if base_targets == scan.targets:
        return []
    _, base_hardcoded = evaluate_source_facts(scan.facts, texts, base_targets)
    by_file: dict[str, list[tuple[int, str, str, str]]] = {}
    for name, line_no, env, label, val in Counter(scan.hardcoded) - Counter(
        base_hardcoded
    ):
        by_file.setdefault(name, []).append((line_no, env, label, val))
    return [
        msg
        for name in sorted(by_file)
        for _, msg in format_hardcoded_hits(name, sorted(by_file[name]))
    ]


def scan_source_findings(
    root: Path,
    all_names: list[str],
    texts: dict[str, str],
    parsed: dict[str, FlatEnv],
    owners: list[str],
    added: dict[str, list[tuple[int, str]]],
) -> list[str]:
    """Scan added lines of changed production sources for env reads and hard-coded values."""
    production = _production_names(root, texts)
    package_roots = _discover_package_roots(root, all_names)
    targets = extract_hardcoded_targets(parsed)
    matcher = compile_target_matcher(targets) if targets else None
    owner_files, _ = (
        validate_owner_patterns(owners, production, package_roots)
        if owners
        else _implicit_canonical_owners(
            production,
            package_roots,
            lambda name: bool(
                env_read_lines(name, texts[name])
                or _hardcoded_matches(name, texts[name], targets, matcher=matcher)
            ),
        )
    )
    findings: list[str] = []
    for name in production:
        if name not in added or name in owner_files:
            continue
        allowed_lines = {line_no for line_no, _ in added[name]}
        text = texts[name]
        for line_no in env_read_lines(name, text):
            if line_no in allowed_lines:
                findings.append(
                    f"{name}:{line_no} reads environment variables outside a config owner; "
                    "move reads into the package config owner (or declare it in shipping.config_owners)"
                )
        for line_no, message in hardcoded_value_hits(
            name, text, targets, matcher=matcher
        ):
            if line_no in allowed_lines:
                findings.append(message)
    return findings
