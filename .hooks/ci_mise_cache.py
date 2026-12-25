"""Migrate installed GitHub workflows to share base gate caches and cache mise tool installs."""

from __future__ import annotations

import os
import re
import sys
from contextlib import redirect_stdout, suppress
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import yaml

    Edit = tuple[int, int, str]
    Occurrences = dict[
        int, list[tuple[yaml.ScalarNode, yaml.MappingNode, yaml.MappingNode]]
    ]

from ci_jobs import (
    IMPACT_TOKEN,
    JOB_BOUNDARY,
    PERMISSIONS,
    LanguageFilter,
    bootstrap_bun,
    has_swift,
    language_groups,
    with_store_skip,
)
from gate_config import Group
from shards import (
    NATIVE_CACHE_STEP,
    RECORD_STEP,
    SAVE_STEP,
    SEED_STEP,
    SHARE_STEP,
    step_end,
    without_record,
)

MISE_CACHE_STEP = "      - name: Cache mise tool installs\n"
SETUP_BUN = "      - uses: oven-sh/setup-bun@"
CHECKS_STEP = "      - name: Run required checks\n"
DOCS_STEP = "      - name: Run the secret scan for docs-only changes\n"
MISE_CACHE_HIT_ENV = (
    "          MISE_CACHE_HIT: ${{ steps.mise-cache.outputs.cache-hit }}\n"
)
NATIVE_DATA_DIR_ENV = (
    "          HARD_ENG_NATIVE_DATA_DIR: "
    "${{ steps.impact.outputs.mise_store == 'kept' && env.MISE_DATA_DIR || "
    "format('{0}/hard-eng-tools/native/mise/data', runner.temp) }}\n"
)
PLAIN_BUN_IF = "        if: steps.impact.outputs.proven != 'true'\n"
SEED_BUN_IF = re.compile(
    r"(?m)^(      - uses: oven-sh/setup-bun@[^\n]*\n)"
    + re.escape(
        "        if: steps.impact.outputs.proven != 'true' || "
        "(steps.impact.outputs.mise_store != 'kept' && "
        "((steps.impact.outputs.tools != '' && steps.mise-cache.outputs.cache-hit != 'true') || "
        "(steps.impact.outputs.native_tools != '' && steps.native-cache.outputs.cache-hit != 'true')))\n"
    )
)
OLD_BUN_IF = re.compile(
    r"(?m)^(      - uses: oven-sh/setup-bun@[^\n]*\n)        if: steps\.impact\.outputs\.proven != 'true'\n"
)
BARE_INSTALL_LINE = re.compile(
    r'(?m)^(          )(bun x --package="\$MISE_PACKAGE" mise --no-config install [^\n]+) &&$'
)
GUARDED_INSTALL_LINE = re.compile(
    r'(?m)^(          )\{ \[ "\$MISE_CACHE_HIT" = true \] \|\| ([^;\n]+); \} &&$'
)
UNPREFIXED_EXEC_LINE = re.compile(
    r'(?m)^(          )(bun x --package="\$MISE_PACKAGE" mise --no-config exec )'
)
MISE_INSTALL_EXEC_LINE = re.compile(
    r'(?m)^(?P<indent> +)(?:\{ \[ "\$MISE_CACHE_HIT" = true \] \|\| )?'
    r"(?P<launcher>bun x (?:\S+ )+?mise --no-config) "
    r"install (?P<tools>[^&;\n]+)(?:; \})? &&\n"
    r"(?P=indent)MISE_FETCH_REMOTE_VERSIONS_CACHE=1h (?P=launcher) exec (?P=tools) -- "
)
MISE_CHECK_STEP = re.compile(
    r'(?m)^          (?:\{ \[ "\$MISE_CACHE_HIT" = true \] \|\| )?'
    r"(?P<launcher>bun x (?:\S+ )+?mise --no-config) "
    r"install (?P<tools>[\w@.+ -]+)(?:; \})? &&\n"
    r"          MISE_FETCH_REMOTE_VERSIONS_CACHE=1h (?P=launcher) exec (?P=tools) -- "
    r'uv run --no-project --with pyyaml python \.hooks/hard-eng\.py check --base "\$BASE_SHA"\n'
)
DYNAMIC_SDK_TOOLS = "          SDK_TOOLS: ${{ steps.impact.outputs.tools"
MISE_TOKEN = "          GITHUB_TOKEN: ${{ github.token }}\n"
ACTIONS_PERMISSION = (
    "  actions: read # Carry the merged PR's gate cache onto the base branch.\n"
)
CHECKS_PERMISSION = (
    "  checks: read # Verify the upstream release for scaffold-only updates.\n"
)
CALLER_WORKFLOW = "./.github/workflows/hard-eng.yml"
CALLER_PERMISSION_LINES: tuple[tuple[str, str], ...] = (
    ("contents", "contents: read"),
    ("actions", ACTIONS_PERMISSION.strip()),
    ("checks", CHECKS_PERMISSION.strip()),
    ("pull-requests", PERMISSIONS.strip()),
)


def mise_store_kept() -> bool:
    runner_temp = os.environ.get("RUNNER_TEMP")
    mise_data = os.environ.get("MISE_DATA_DIR")
    return bool(
        runner_temp
        and mise_data
        and not Path(mise_data).resolve().is_relative_to(Path(runner_temp).resolve())
    )


def _proven_selected(root: Path, base: str) -> tuple[list[Group], list[Group], bool]:
    from dependency_graph import DOCS_ROLES
    from gate_config import affected_groups, parse_config

    with redirect_stdout(sys.stderr), suppress(OSError, ValueError):
        config = parse_config(
            (root / "hard-eng.gates.json").read_text(), require_impact_review=False
        )
        groups: list[Group] = [
            *config["packages"],
            {"path": ".", "checks": config["shared"]},
        ]
        selected = affected_groups(root, groups, base)
        docs_only = (
            bool(config["packages"])
            and len(selected) == 1
            and all(gate.get("role") in DOCS_ROLES for gate in selected[0]["checks"])
        )
        return selected, groups, docs_only
    return [], [], False


def proven_outputs(
    root: Path,
    base: str,
    shard: str | None,
    languages: LanguageFilter,
    carried: bool,
    mise_kept: bool,
    is_shard: bool,
    skip_carry: bool,
) -> tuple[bool, str]:
    """Compute Swift apple flag and seed-tool outputs for a proven CI push."""
    lines: list[str] = []
    if carried:
        lines.append("base_cache=true")
    apple = False
    if not is_shard and os.environ.get("GITHUB_EVENT_NAME") == "push":
        selected, groups, docs_only = _proven_selected(root, base)
        apple = has_swift(selected)
        if selected and not mise_kept and not skip_carry:
            from ci_setup import impact_tools
            from tool_setup import required_native_packages

            with redirect_stdout(sys.stderr), suppress(OSError, ValueError):
                needed = language_groups(selected, languages)
                if shard is not None:
                    from shards import shard_groups

                    needed = shard_groups(needed, shard)
                seed = impact_tools(root, needed, groups)
                native = required_native_packages(root, needed)
                if seed:
                    lines.append("tools=" + " ".join(seed))
                    if docs_only:
                        lines.append("seed_docs=true")
                    elif bun := bootstrap_bun(seed):
                        lines.append(f"bun={bun}")
                if native:
                    lines.append("native_tools=" + " ".join(native))
    tail = ("\n" + "\n".join(lines)) if lines else ""
    return apple, tail


def strip_shard_seed(tests: str) -> str:
    """Remove native-cache and base-seeding workflow lines from numbered test shard jobs."""
    for step in (NATIVE_CACHE_STEP, SEED_STEP):
        if (start := tests.find(step)) >= 0:
            tests = tests[:start] + tests[step_end(tests, start + len(step)) :]
    tests = SEED_BUN_IF.sub(lambda match: match[1] + PLAIN_BUN_IF, tests, count=1)
    return tests.replace(NATIVE_DATA_DIR_ENV, "")


def strip_local_stack_caches(tools: str) -> str:
    """Remove gate-job mise/native caches and seed Bun guard from generated local-stack jobs."""
    if (start := tools.find(MISE_CACHE_STEP)) >= 0:
        tools = tools[:start] + tools[step_end(tools, start + len(MISE_CACHE_STEP)) :]
    return strip_shard_seed(tools)


def strip_step_cache_guards(step: str) -> str:
    """Remove cache-hit env lines and install guard from a step template slice."""
    step = step.replace(MISE_CACHE_HIT_ENV, "").replace(NATIVE_DATA_DIR_ENV, "")
    return GUARDED_INSTALL_LINE.sub(r"\1\2 &&", step)


def migrate_permissions(content: str) -> str:
    if SHARE_STEP in content and "\n  actions:" not in content:
        content = content.replace(
            "  contents: read\n", "  contents: read\n" + ACTIONS_PERMISSION, 1
        )
    if "\n  pull-requests:" not in content:
        content = content.replace(CHECKS_PERMISSION, CHECKS_PERMISSION + PERMISSIONS, 1)
    return content


def migrate_docs_token(content: str) -> str:
    """mise reads GITHUB_TOKEN, not GH_TOKEN; without it runners hit the anonymous limit."""
    start = content.find(DOCS_STEP)
    end = content.find("      - ", start + 1)
    step = content[start:end]
    if start < 0 or end < 0 or "GITHUB_TOKEN:" in step or IMPACT_TOKEN not in step:
        return content
    step = step.replace(IMPACT_TOKEN, IMPACT_TOKEN + MISE_TOKEN, 1)
    return content[:start] + step + content[end:]


def drop_tool_cache(content: str) -> str:
    """Remove the old generated hard-eng-tools cache step."""
    start = content.find("      - name: Cache native tool downloads\n")
    if start < 0:
        return content
    end = content.find("\n      - ", start + 1) + 1 or len(content)
    step = content[start:end]
    if "uses: actions/cache@" not in step or "hard-eng-tools" not in step:
        return content
    return content[:start] + content[end:]


def migrate_gate_record(template: str, content: str) -> str:
    """Give the first check run of a generated workflow the template's record of passed gates: restored before it, saved after it (also after a failure or a carried base cache), and shared from PR runs."""
    if RECORD_STEP not in template or CHECKS_STEP not in content:
        return content
    if RECORD_STEP in content and SAVE_STEP in content:
        return with_base_cache_sharing(template, content)
    old = "      - name: Keep the record of passed gates\n"
    if (found := content.find(old)) >= 0:
        content = content[:found] + content[step_end(content, found + len(old)) :]
    content = without_record(content)
    restore = template[template.index(RECORD_STEP) : template.index(CHECKS_STEP)]
    save = template.index(SAVE_STEP)
    tail = (
        step_end(template, template.index(SHARE_STEP) + len(SHARE_STEP))
        if SHARE_STEP in template
        else step_end(template, save + len(SAVE_STEP))
    )
    save_step = template[save:tail]
    start = content.index(CHECKS_STEP)
    end = step_end(content, start + len(CHECKS_STEP))
    return content[:start] + restore + content[start:end] + save_step + content[end:]


def with_base_cache_sharing(template: str, content: str) -> str:
    """Add base-branch gate-cache sharing to workflows that already hold Restore and Save."""
    add_share = SHARE_STEP in template and SHARE_STEP not in content
    content = with_store_skip(content, add_base_cache=add_share)
    if not add_share:
        return content
    share = template.index(SHARE_STEP)
    share_step = template[share : step_end(template, share + len(SHARE_STEP))]
    position = 0
    while (found := content.find(SAVE_STEP, position)) >= 0:
        end = step_end(content, found + len(SAVE_STEP))
        content = content[:end] + share_step + content[end:]
        position = end + len(share_step)
    return content


def _insert_env_lines(step: str, lines: tuple[str, ...]) -> str:
    if "        env:\n" not in step:
        return step
    missing = "".join(line for line in lines if line not in step)
    if not missing:
        return step
    env_start = step.index("        env:\n") + len("        env:\n")
    cursor = env_start
    while cursor < len(step) and step[cursor:].startswith("          "):
        next_line = step.find("\n", cursor)
        cursor = len(step) if next_line < 0 else next_line + 1
    return step[:cursor] + missing + step[cursor:]


def _guard_step_install(job: str, heading: str, *, include_native: bool) -> str:
    start = job.find(heading)
    if start < 0:
        return job
    end = step_end(job, start + len(heading))
    extra = (
        (MISE_CACHE_HIT_ENV, NATIVE_DATA_DIR_ENV)
        if include_native
        else (MISE_CACHE_HIT_ENV,)
    )
    step = _insert_env_lines(job[start:end], extra)
    step = BARE_INSTALL_LINE.sub(r'\1{ [ "$MISE_CACHE_HIT" = true ] || \2; } &&', step)
    step = UNPREFIXED_EXEC_LINE.sub(r"\1MISE_FETCH_REMOTE_VERSIONS_CACHE=1h \2", step)
    return job[:start] + step + job[end:]


def _strip_impact_cache(job: str) -> str:
    if (start := job.find(MISE_CACHE_STEP)) < 0:
        return job
    block = job[start : step_end(job, start + len(MISE_CACHE_STEP))]
    if "steps.impact.outputs.tools" not in block:
        return job
    job = strip_local_stack_caches(job)
    for heading in (DOCS_STEP, CHECKS_STEP):
        if (step_start := job.find(heading)) >= 0:
            end = step_end(job, step_start + len(heading))
            job = (
                job[:step_start]
                + strip_step_cache_guards(job[step_start:end])
                + job[end:]
            )
    return job


def _migrate_job(
    job: str,
    sdk_block: str,
    native_block: str,
    setup_if: str,
    seed_block: str,
) -> str:
    if (
        "        id: impact\n" not in job
        or SETUP_BUN not in job
        or CHECKS_STEP not in job
    ):
        return job
    if DYNAMIC_SDK_TOOLS not in job:
        return _strip_impact_cache(job)
    is_shard = '--shard "$SHARD"' in job
    if MISE_CACHE_STEP not in job:
        job = job.replace(SETUP_BUN, sdk_block + SETUP_BUN, 1)
    if not is_shard:
        if NATIVE_CACHE_STEP not in job and native_block:
            job = job.replace(SETUP_BUN, native_block + SETUP_BUN, 1)
        job = OLD_BUN_IF.sub(lambda match: match[1] + setup_if, job, count=1)
        if SEED_STEP not in job and seed_block:
            bun_start = job.index(SETUP_BUN)
            bun_end = step_end(job, bun_start + len(SETUP_BUN))
            job = job[:bun_end] + seed_block + job[bun_end:]
    for heading in (DOCS_STEP, CHECKS_STEP):
        job = _guard_step_install(job, heading, include_native=not is_shard)
    return job


def migrate_mise_cache(template: str, content: str) -> str:
    """Add MISE_DATA_DIR/installs and native-tool caching with cache-hit install skipping to generated jobs."""
    if MISE_CACHE_STEP not in template or SETUP_BUN not in template:
        return content
    cache_start = template.index(MISE_CACHE_STEP)
    sdk_block = template[
        cache_start : step_end(template, cache_start + len(MISE_CACHE_STEP))
    ]
    native_block = ""
    if (native_start := template.find(NATIVE_CACHE_STEP)) >= 0:
        native_block = template[
            native_start : step_end(template, native_start + len(NATIVE_CACHE_STEP))
        ]
    bun_start = template.index(SETUP_BUN, cache_start)
    bun_end = step_end(template, bun_start + len(SETUP_BUN))
    setup_if = next(
        (
            line
            for line in template[bun_start:bun_end].splitlines(keepends=True)
            if line.startswith("        if:")
        ),
        "",
    )
    seed_block = ""
    if (seed_start := template.find(SEED_STEP)) >= 0:
        seed_block = template[
            seed_start : step_end(template, seed_start + len(SEED_STEP))
        ]
    return "".join(
        _migrate_job(job, sdk_block, native_block, setup_if, seed_block)
        for job in JOB_BOUNDARY.split(content)
    )


def _mapping_pairs(
    node: yaml.MappingNode,
) -> dict[str, tuple[yaml.ScalarNode, yaml.Node]]:
    import yaml

    return {
        key.value: (key, value)
        for key, value in node.value
        if isinstance(key, yaml.ScalarNode)
    }


def required_caller_permissions(content: str) -> tuple[tuple[str, str], ...]:
    """Read permissions declared in hard-eng.yml that sibling caller workflows must also grant."""
    if not content or "permissions" not in content:
        return ()
    import yaml

    try:
        loaded = yaml.safe_load(content)
    except yaml.YAMLError:
        return ()
    if not isinstance(loaded, dict):
        return ()
    declared: set[str] = set()
    mappings: list[object] = [loaded.get("permissions")]
    jobs = loaded.get("jobs")
    if isinstance(jobs, dict):
        mappings.extend(
            job.get("permissions") for job in jobs.values() if isinstance(job, dict)
        )
    for mapping in mappings:
        if isinstance(mapping, dict):
            declared.update(
                scope
                for scope, level in mapping.items()
                if isinstance(scope, str) and level == "read"
            )
    return tuple(
        (scope, line) for scope, line in CALLER_PERMISSION_LINES if scope in declared
    )


def _standalone_comments(segment: str) -> list[str]:
    return [
        stripped
        for line in segment.splitlines()
        if (stripped := line.strip()).startswith("#")
    ]


def _find_anchor(segment: str) -> str:
    for line in segment.splitlines():
        for word in line.partition("#")[0].split():
            if word.startswith("&"):
                return word
    return ""


def _mapping_body_start(text: str, value: yaml.MappingNode) -> int:
    if value.flow_style:
        return text.index("{", value.start_mark.index)
    return value.value[0][0].start_mark.index if value.value else value.start_mark.index


def _mapping_lines(text: str, value: yaml.MappingNode) -> list[str]:
    lines: list[str] = []
    body_start = _mapping_body_start(text, value)
    if not value.flow_style:
        cursor = body_start
        for index, (entry_key, entry_val) in enumerate(value.value):
            if index > 0:
                lines.extend(
                    _standalone_comments(text[cursor : entry_key.start_mark.index])
                )
            nl = text.find("\n", entry_val.end_mark.index)
            line_end = nl if nl >= 0 else len(text)
            lines.append(text[entry_key.start_mark.index : line_end].rstrip())
            cursor = line_end + 1 if nl >= 0 else len(text)
        return lines
    cursor = body_start + 1
    close = value.end_mark.index - 1
    for index, (entry_key, entry_val) in enumerate(value.value):
        lines.extend(_standalone_comments(text[cursor : entry_key.start_mark.index]))
        entry = (
            f"{text[entry_key.start_mark.index : entry_key.end_mark.index]}: "
            f"{text[entry_val.start_mark.index : entry_val.end_mark.index]}"
        )
        next_bound = (
            value.value[index + 1][0].start_mark.index
            if index + 1 < len(value.value)
            else close
        )
        nl = text.find("\n", entry_val.end_mark.index)
        line_end = min(next_bound, nl) if nl >= 0 else next_bound
        inline = text[entry_val.end_mark.index : line_end]
        if "#" in inline:
            entry += " " + inline[inline.index("#") :].strip()
        lines.append(entry)
        cursor = line_end + 1 if (nl >= 0 and nl <= next_bound) else line_end
    lines.extend(_standalone_comments(text[cursor:close]))
    return lines


def _render_flow_mapping(lines: list[str], indent: str = "") -> str:
    inner = f"{indent}  "
    out: list[str] = []
    for line in lines:
        if line.startswith("#"):
            out.append(f"{inner}{line}")
        else:
            before, sep, comment = line.partition(" #")
            out.append(f"{inner}{before},{sep}{comment}" if sep else f"{inner}{line},")
    return "{\n" + "\n".join(out) + f"\n{indent}}}"


def _span_comments(
    text: str, colon: int, start: int, end: int
) -> tuple[int, str, list[str], str]:
    between = text[colon + 1 : start]
    head_line, _, rest_between = between.partition("\n")
    head_comment = head_line[head_line.index("#") :].strip() if "#" in head_line else ""
    pre_comments = _standalone_comments(rest_between)
    nl = text.find("\n", end)
    line_end = nl if nl >= 0 else len(text)
    after = text[end:line_end]
    tail_comment = after[after.index("#") :].strip() if "#" in after else ""
    return line_end, head_comment, pre_comments, tail_comment


def _alias_span(text: str, colon: int) -> tuple[int, int]:
    cursor = colon + 1
    length = len(text)
    while cursor < length:
        if text[cursor] in " \t\n":
            cursor += 1
        elif text[cursor] == "#":
            nl = text.find("\n", cursor)
            cursor = nl + 1 if nl >= 0 else length
        else:
            break
    star = token_end = cursor
    while token_end < length and text[token_end] not in ",}] \t\n#":
        token_end += 1
    return star, token_end


def _block_edit(
    text: str,
    colon: int,
    start: int,
    end: int,
    anchor: str,
    entries: list[str],
    indent: str,
) -> tuple[int, int, str]:
    line_end, head_comment, pre_comments, tail_comment = _span_comments(
        text, colon, start, end
    )
    header_parts = [part for part in (anchor, head_comment) if part]
    if "\n" not in text[colon + 1 : end] and tail_comment:
        header_parts.append(tail_comment)
        tail_comment = ""
    header = (" " + " ".join(header_parts)) if header_parts else ""
    body_lines = [*pre_comments, *entries, *([tail_comment] if tail_comment else [])]
    body = "\n".join(f"{indent}{line}" for line in body_lines)
    return colon + 1, line_end, f"{header}\n{body}"


def _mapping_occurrences(root: yaml.Node) -> Occurrences:
    import yaml

    found: Occurrences = {}
    visited: set[int] = set()

    def walk(node: yaml.Node) -> None:
        if id(node) in visited:
            return
        visited.add(id(node))
        if isinstance(node, yaml.SequenceNode):
            for item in node.value:
                walk(item)
        elif isinstance(node, yaml.MappingNode):
            for key, val in node.value:
                if isinstance(key, yaml.ScalarNode) and isinstance(
                    val, yaml.MappingNode
                ):
                    found.setdefault(id(val), []).append((key, val, node))
                walk(val)

    walk(root)
    return found


def _relocate_anchor_edit(
    text: str,
    alias_key: yaml.ScalarNode,
    alias_parent: yaml.MappingNode,
    value: yaml.MappingNode,
    anchor: str,
    step: int,
) -> Edit:
    colon = text.index(":", alias_key.end_mark.index)
    star, token_end = _alias_span(text, colon)
    prefix = f"{anchor} " if anchor else ""
    existing = _mapping_lines(text, value)
    if alias_parent.flow_style:
        raw = (
            text[_mapping_body_start(text, value) : value.end_mark.index]
            if value.flow_style
            else _render_flow_mapping(existing)
        )
        return star, token_end, f"{prefix}{raw}"
    indent = " " * (alias_key.start_mark.column + step)
    if value.flow_style and not value.value:
        end, head_comment, pre_comments, tail_comment = _span_comments(
            text, colon, star, token_end
        )
        tail = f" {tail_comment}" if tail_comment else ""
        flow_body = _render_flow_mapping(existing, indent) if existing else "{}"
        if "\n" not in text[colon + 1 : star] and not head_comment:
            return colon + 1, end, f" {prefix}{flow_body}{tail}"
        header = f" {head_comment}" if head_comment else ""
        pre = "".join(f"\n{indent}{line}" for line in pre_comments)
        return colon + 1, end, f"{header}{pre}\n{indent}{prefix}{flow_body}{tail}"
    return _block_edit(text, colon, star, token_end, anchor, existing, indent)


def _strip_anchor_edit(
    text: str, colon: int, value: yaml.MappingNode, anchor: str
) -> tuple[int, int, str] | None:
    pos = text.find(anchor, colon + 1, _mapping_body_start(text, value))
    if pos < 0:
        return None
    start = pos - 1 if pos > colon + 1 and text[pos - 1] == " " else pos
    return start, pos + len(anchor), ""


def _permission_edits(
    text: str,
    key: yaml.ScalarNode,
    value: yaml.MappingNode,
    missing: list[tuple[str, str]],
    child_indent: str,
    parent_flow: bool,
    keep_anchor: str,
) -> list[tuple[int, int, str]]:
    colon = text.index(":", key.end_mark.index)
    if value.start_mark.index < key.end_mark.index:
        star, token_end = _alias_span(text, colon)
        entries = [*_mapping_lines(text, value), *(line for _, line in missing)]
        if parent_flow:
            return [(star, token_end, _render_flow_mapping(entries))]
        return [_block_edit(text, colon, star, token_end, "", entries, child_indent)]
    if not value.flow_style and value.value:
        edits: list[tuple[int, int, str]] = []
        anchor = _find_anchor(text[colon + 1 : _mapping_body_start(text, value)])
        if (
            anchor
            and not keep_anchor
            and (dropped := _strip_anchor_edit(text, colon, value, anchor))
        ):
            edits.append(dropped)
        last_key, last_val = value.value[-1]
        indent = " " * last_key.start_mark.column
        nl = text.find("\n", last_val.end_mark.index)
        added = "".join(f"{indent}{line}\n" for _, line in missing)
        edits.append(
            (nl + 1, nl + 1, added) if nl >= 0 else (len(text), len(text), "\n" + added)
        )
        return edits
    entries = [*_mapping_lines(text, value), *(line for _, line in missing)]
    body = _mapping_body_start(text, value)
    if parent_flow:
        start = body if keep_anchor else value.start_mark.index
        return [(start, value.end_mark.index, _render_flow_mapping(entries))]
    end = value.end_mark.index
    return [_block_edit(text, colon, body, end, keep_anchor, entries, child_indent)]


def _flow_needs_comma(segment: str) -> bool:
    import yaml

    tokens = list(yaml.scan(segment))
    end = next(
        i
        for i in range(len(tokens) - 1, -1, -1)
        if isinstance(tokens[i], yaml.FlowMappingEndToken)
    )
    return end > 0 and not isinstance(
        tokens[end - 1], (yaml.FlowEntryToken, yaml.FlowMappingStartToken)
    )


def _flow_insert_point(text: str, job_node: yaml.MappingNode) -> tuple[int, str]:
    close = job_node.end_mark.index - 1
    body_start = _mapping_body_start(text, job_node)
    sep = "," if _flow_needs_comma(text[body_start : job_node.end_mark.index]) else ""
    at = close
    while at > body_start + 1 and text[at - 1] in " \t":
        at -= 1
    if at > body_start + 1 and text[at - 1] == "\n":
        return close, f"{sep} " if sep else ""
    return at, f"{sep} " if sep else " "


def _insert_job_permissions_edit(
    text: str,
    job_key: yaml.Node,
    job_node: yaml.MappingNode,
    top_val: yaml.MappingNode,
    missing: list[tuple[str, str]],
) -> tuple[int, int, str]:
    entries = [*_mapping_lines(text, top_val), *(line for _, line in missing)]
    if job_node.flow_style:
        at, prefix = _flow_insert_point(text, job_node)
        body = _render_flow_mapping(entries, " " * (job_key.start_mark.column + 2))
        return at, at, f"{prefix}permissions: {body}"
    first_key = job_node.value[0][0]
    prop_col = first_key.start_mark.column
    step = max(prop_col - job_key.start_mark.column, 2)
    prop_indent = " " * prop_col
    child_indent = " " * (prop_col + step)
    block = f"{prop_indent}permissions:\n" + "".join(
        f"{child_indent}{line}\n" for line in entries
    )
    anchor_line = (
        job_node.start_mark.index
        if job_node.start_mark.index < first_key.start_mark.index
        else job_key.end_mark.index
    )
    nl = text.find("\n", anchor_line)
    return (nl + 1, nl + 1, block) if nl >= 0 else (len(text), len(text), "\n" + block)


def _missing_scopes(
    value: yaml.MappingNode, required: tuple[tuple[str, str], ...]
) -> list[tuple[str, str]]:
    import yaml

    existing = {
        entry_key.value
        for entry_key, _ in value.value
        if isinstance(entry_key, yaml.ScalarNode)
    }
    return [(scope, line) for scope, line in required if scope not in existing]


def _is_hard_eng_caller(pairs: dict[str, tuple[yaml.ScalarNode, yaml.Node]]) -> bool:
    import yaml

    uses = pairs.get("uses")
    return (
        uses is not None
        and isinstance(uses[1], yaml.ScalarNode)
        and uses[1].value == CALLER_WORKFLOW
    )


def _anchor_policy(
    text: str,
    key: yaml.ScalarNode,
    val: yaml.MappingNode,
    occurrences: Occurrences,
    caller_job_ids: set[int],
    top_step: int,
    updated_anchors: set[int],
) -> tuple[str, list[Edit]]:
    if val.start_mark.index < key.end_mark.index:
        return "", []
    colon = text.index(":", key.end_mark.index)
    anchor = _find_anchor(text[colon + 1 : _mapping_body_start(text, val)])
    if not anchor:
        return "", []
    non_caller_aliases = [
        (ok, op)
        for ok, _, op in occurrences.get(id(val), [])
        if ok.start_mark.index != key.start_mark.index and id(op) not in caller_job_ids
    ]
    if non_caller_aliases:
        first_k, first_p = non_caller_aliases[0]
        moved = anchor if len(non_caller_aliases) > 1 else ""
        return "", [_relocate_anchor_edit(text, first_k, first_p, val, moved, top_step)]
    updated_anchors.add(id(val))
    return anchor, []


def _job_caller_edits(
    text: str,
    jk: yaml.Node,
    jn: yaml.MappingNode,
    job_perms: tuple[yaml.ScalarNode, yaml.Node],
    required: tuple[tuple[str, str], ...],
    occurrences: Occurrences,
    caller_job_ids: set[int],
    top_step: int,
    updated_anchors: set[int],
) -> list[Edit]:
    import yaml

    key, val = job_perms
    if not isinstance(val, yaml.MappingNode):
        return []
    if not (missing := _missing_scopes(val, required)):
        return []
    if id(val) in updated_anchors and val.start_mark.index < key.end_mark.index:
        return []
    step = 2 if jn.flow_style else max(key.start_mark.column - jk.start_mark.column, 2)
    indent = " " * (key.start_mark.column + step)
    keep_anchor, edits = _anchor_policy(
        text, key, val, occurrences, caller_job_ids, top_step, updated_anchors
    )
    edits.extend(
        _permission_edits(
            text, key, val, missing, indent, bool(jn.flow_style), keep_anchor
        )
    )
    return edits


def _top_caller_edits(
    text: str,
    root: yaml.MappingNode,
    jk: yaml.Node,
    jn: yaml.MappingNode,
    top_perms: tuple[yaml.ScalarNode, yaml.MappingNode],
    required: tuple[tuple[str, str], ...],
    shared_top: bool,
    top_step: int,
    seen_keys: set[int],
    updated_anchors: set[int],
) -> list[tuple[int, int, str]]:
    key, val = top_perms
    if not (missing := _missing_scopes(val, required)):
        return []
    if shared_top:
        return [_insert_job_permissions_edit(text, jk, jn, val, missing)]
    if key.start_mark.index in seen_keys:
        return []
    seen_keys.add(key.start_mark.index)
    colon = text.index(":", key.end_mark.index)
    anchor = (
        _find_anchor(text[colon + 1 : _mapping_body_start(text, val)])
        if val.start_mark.index >= key.end_mark.index
        else ""
    )
    indent = " " * (key.start_mark.column + top_step)
    if anchor:
        updated_anchors.add(id(val))
    return _permission_edits(
        text, key, val, missing, indent, bool(root.flow_style), anchor
    )


def _caller_edits(
    text: str,
    root: yaml.MappingNode,
    required: tuple[tuple[str, str], ...],
) -> list[tuple[int, int, str]]:
    import yaml

    top = _mapping_pairs(root)
    jobs_entry = top.get("jobs")
    if jobs_entry is None or not isinstance(jobs_entry[1], yaml.MappingNode):
        return []
    jobs = jobs_entry[1]
    top_step = (
        2
        if jobs.flow_style or not jobs.value
        else max(jobs.value[0][0].start_mark.column, 2)
    )
    top_perms = top.get("permissions")
    top_map = (
        (top_perms[0], top_perms[1])
        if top_perms is not None and isinstance(top_perms[1], yaml.MappingNode)
        else None
    )
    occ = _mapping_occurrences(root)
    job_rows = [
        (jk, jn, _mapping_pairs(jn))
        for jk, jn in jobs.value
        if isinstance(jn, yaml.MappingNode)
    ]
    callers = {id(jn) for _, jn, jp in job_rows if _is_hard_eng_caller(jp)}
    shared = any(
        id(jn) not in callers and "permissions" not in jp for _, jn, jp in job_rows
    ) or (
        top_map is not None
        and any(
            ok.start_mark.index != top_map[0].start_mark.index and id(op) not in callers
            for ok, _, op in occ.get(id(top_map[1]), [])
        )
    )
    edits: list[tuple[int, int, str]] = []
    seen_jobs: set[int] = set()
    seen: set[int] = set()
    updated: set[int] = set()
    for jk, jn, jp in job_rows:
        if id(jn) not in callers or id(jn) in seen_jobs:
            continue
        seen_jobs.add(id(jn))
        if (job_perms := jp.get("permissions")) is not None:
            edits.extend(
                _job_caller_edits(
                    text, jk, jn, job_perms, required, occ, callers, top_step, updated
                )
            )
        elif top_map is not None:
            edits.extend(
                _top_caller_edits(
                    text,
                    root,
                    jk,
                    jn,
                    top_map,
                    required,
                    shared,
                    top_step,
                    seen,
                    updated,
                )
            )
    return edits


def calls_hard_eng(text: str) -> bool:
    """Whether YAML workflow text has a job invoking ./.github/workflows/hard-eng.yml."""
    if not text:
        return False
    import yaml

    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    jobs = loaded.get("jobs") if isinstance(loaded, dict) else None
    return isinstance(jobs, dict) and any(
        isinstance(job, dict) and job.get("uses") == CALLER_WORKFLOW
        for job in jobs.values()
    )


def is_caller_permission_migration(before: str, after: str) -> bool:
    """Whether a planned sibling workflow change actually migrated Hard Eng caller permissions."""
    from ci_setup import migrate_tool_environment

    return (
        calls_hard_eng(before)
        and after != before
        and migrate_tool_environment(before) != after
    )


def migrated_callers(root: Path, base: str, names: list[str]) -> set[str]:
    """Regular sibling workflows whose diff from `base` migrates Hard Eng caller permissions."""
    from project_files import git_file
    from update import contained

    return {
        name
        for name in names
        if not (target := root / name).is_symlink()
        and target.is_file()
        and contained(root, target)
        and is_caller_permission_migration(
            git_file(root, base, name) or "", target.read_text(errors="replace")
        )
    }


def is_caller_workflow(root: Path, base: str, name: str) -> bool:
    """Whether `name` is a sibling workflow invoking hard-eng.yml at `base` or HEAD."""
    from project_files import git_file
    from update import is_sibling_workflow

    if not is_sibling_workflow(name):
        return False
    target = root / name
    head = (
        target.read_text(errors="replace")
        if target.is_file() and not target.is_symlink()
        else ""
    )
    return calls_hard_eng(git_file(root, base, name) or "") or calls_hard_eng(head)


def migrate_caller_permissions(
    content: str, required: tuple[tuple[str, str], ...]
) -> str:
    """Add missing Hard Eng read permissions to explicit permissions mappings of caller workflows."""
    if not required or not content:
        return content
    import yaml

    try:
        root = yaml.compose(content)
    except yaml.YAMLError:
        return content
    if not isinstance(root, yaml.MappingNode):
        return content
    edits = _caller_edits(content, root, required)
    for start, end, replacement in sorted(edits, reverse=True):
        content = content[:start] + replacement + content[end:]
    return content
