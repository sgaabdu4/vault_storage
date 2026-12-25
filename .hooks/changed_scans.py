"""Backend query names and silent reply drops in the sources that `source_scan.reply_candidates` picked: a local check passes the changed ones, and the full check in CI every owned one. The quick check also applies here the full check's one-file text rules to changed files."""

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath

QUERY_MARK = re.compile(r"Query\.|\.\s*from\(\s*['\"]")
FAILURE_MARK = re.compile(
    r"\.ok\s*[):]|\.ok\s*(?:===?|is)\s*(?:false|False)"
    r"|\.status(?:Code|_code)?\s*(?:>=?\s*(?:400|399)|!==?\s*200)"
)


def scan_kinds(
    root: Path, own: dict[str, str], every: dict[str, str] | None = None
) -> list[tuple[str, list[str]]]:
    """Each scan's header and hits. A scan module loads only for a file that holds its query call or failure check. A caller that passes `every` read every file and dropped generated ones; without it, a hit in a generated file is dropped."""
    queried = {name: text for name, text in own.items() if QUERY_MARK.search(text)}
    failing = {name: text for name, text in own.items() if FAILURE_MARK.search(text)}
    found: list[tuple[str, list[str]]] = []
    if queried:
        from backend_queries import (
            BACKEND_QUERY_HEADER,
            backend_query_hits,
            schema_texts,
        )

        schemas = schema_texts(root, queried, every)
        hits = backend_query_hits(schemas | queried, list(queried))
        found.append((BACKEND_QUERY_HEADER, hits))
    if failing:
        from silent_drops import SILENT_DROP_HEADER, silent_drop_hits

        found.append((SILENT_DROP_HEADER, silent_drop_hits(failing, list(failing))))
    return found if every is not None else without_generated(root, list(own), found)


def without_generated(
    root: Path, names: list[str], found: list[tuple[str, list[str]]]
) -> list[tuple[str, list[str]]]:
    """The hits without those of generated files; Git is asked only about the files that have a hit."""
    if not any(hits for _, hits in found):
        return found
    from generated_marks import generated_sources

    hit = [
        name
        for name in names
        if any(line.startswith(f"{name}:") for _, hits in found for line in hits)
    ]
    skipped = generated_sources(root, hit)
    return [
        (header, [line for line in hits if line.partition(":")[0] not in skipped])
        for header, hits in found
    ]


def refuse(kinds: list[tuple[str, list[str]]]) -> None:
    blocks = [
        "\n".join([header, *(f"  {hit}" for hit in hits)])
        for header, hits in kinds
        if hits
    ]
    if blocks:
        raise ValueError("\n".join(blocks))


def scan_refusal(root: Path, own: dict[str, str]) -> None:
    """The quick check refuses a changed source that names an unknown backend field or drops a failed reply."""
    refuse(scan_kinds(root, own))


def quick_rules(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    removed: dict[str, list[tuple[int, str]]],
    changed: set[str],
    base: str,
) -> list[Callable[[], object]]:
    """The rules that the quick check reads from the changed files alone, in the order that it runs them."""
    from env_config import env_config_quick_check

    return [
        lambda: text_rule_refusal(root, added, removed, base),
        lambda: env_config_quick_check(root, added, changed, base=base),
    ]


def text_rule_refusal(
    root: Path,
    added: dict[str, list[tuple[int, str]]],
    removed: dict[str, list[tuple[int, str]]],
    base: str,
) -> None:
    """The quick check applies the full check's rules that one file's text decides to each file with a changed line; a changed Python test brings the conftest.py files whose fake clocks cover it."""
    changed = added.keys() | removed.keys()
    if not changed:
        return
    from e2e_writes import E2E_WRITE_HEADER, e2e_write_hits
    from project_files import UNOWNED, project_names
    from real_clock import real_clock_kinds
    from whole_project import (
        CONSTRAINT_HEADER,
        MARKER_HEADER,
        ai_retry_kinds,
        constraint_comments,
        excuse_markers,
        pipeline_kinds,
        source_names,
        text_files,
    )

    conftests = {
        (folder / "conftest.py").as_posix()
        for name in changed
        if name.endswith(".py")
        for folder in PurePosixPath(name).parents
    }
    listed = sorted(changed | conftests)
    texts = text_files(root, project_names(root, listed, legacy_hooks=False))
    held = [name for name in sorted(changed) if name in texts]
    sources = [name for name in source_names(root, texts, set()) if name in changed]
    journeys = [name for name in held if not name.startswith(UNOWNED)]
    kinds = [
        (MARKER_HEADER, excuse_markers(root, texts, sources)),
        (CONSTRAINT_HEADER, constraint_comments(root, texts, sources, added)),
        *pipeline_kinds({name: texts[name] for name in held}, set()),
        *ai_retry_kinds(texts, sources),
        (E2E_WRITE_HEADER, e2e_write_hits(texts, journeys)),
        *real_clock_kinds(texts, sources),
    ]
    kinds = [(h, hits) for h, hits in without_generated(root, held, kinds) if hits]
    if kinds and (root / "hard-eng.debt.json").is_file():
        from debt_rules import recorded_rules

        kinds = recorded_rules(
            root, kinds, added, base, set(changed), check_fixed=False
        )
    refuse(kinds)
