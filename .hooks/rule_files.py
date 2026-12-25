"""HE-LEAN-RULE-FILES: a rule file loads whole into every session, so its own text stays small, the files Codex loads together fit what Codex reads, and its links open."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple
from urllib.parse import unquote

from project_files import UNOWNED, is_link, name_path
from whole_project import linked_folder_files

RULE_FILE_NAMES = ("AGENTS.md", "AGENTS.override.md", "CLAUDE.md")
INSTALLED_NAMES = ("AGENTS.md", "AGENTS.override.md")
OWN_BYTES = 8000
# Codex reads 32 KiB of instruction files (project_doc_max_bytes) and drops the rest without a message.
CODEX_BYTES = 32768
# Codex's skills extension cuts an invoked skill after 8,000 bytes (ext/skills/src/render.rs).
SKILL_BYTES = 8000
# Codex 0.166 cuts the middle from one tool output near 40,000 bytes; line numbers add to a read.
REFERENCE_BYTES = 36000
REFERENCE_LINE_CHARS = 600
INSTALLED = re.compile(
    rb"<!-- hard-eng:start -->\r?\n.*?\r?\n<!-- hard-eng:end -->(?:\r?\n|\Z)", re.DOTALL
)
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)")
FENCE_OPEN = re.compile(r"[ \t]*(`{3,}|~{3,})(.*)")
LINK_START = re.compile(r"\[(?:[^\[\]\n]|\[[^\]\n]*\])*\]\(\s*")
LINK_END = re.compile(r"""\s*(?:"[^"]*"|'[^']*'|\([^)]*\))?\s*\)""")
DEFINITION = re.compile(r" {0,3}\[(?!\^)[^\]\n]+\]:\s*")
DEFINITION_END = re.compile(r"""(?:[ \t]+(?:"[^"]*"|'[^']*'|\([^)]*\)))?[ \t]*""")
ESCAPED = re.compile(r"\\([!-/:-@\[-`{-~])")
ELSEWHERE = re.compile(r"(?!file:)[a-z][a-z0-9+.-]*:|#", re.IGNORECASE)
RULE_FILES_ID = "HE-LEAN-RULE-FILES"
RULE_FILES_HEADER = (
    f"{RULE_FILES_ID}: A rule file loads whole into every session: keep the rules for every "
    "task, give each topic one route (`<when to read it> → [topic](path)`) and move its detail "
    "to the file that the route links; never suppress it."
)


def codex_file(folder: str, sizes: dict[str, int]) -> str | None:
    """The one rule file of a folder that Codex loads: the override when there is one."""
    for name in ("AGENTS.override.md", "AGENTS.md"):
        path = posixpath.join(folder, name)
        if path in sizes:
            return path
    return None


def loaded_together(name: str, sizes: dict[str, int]) -> int:
    """The bytes that Codex loads for the folder of `name`: its rule file and the one of each folder above it."""
    folders = ["", *reversed([str(parent) for parent in PurePosixPath(name).parents])]
    folders = [folder for folder in dict.fromkeys(folders) if folder != "."]
    picked = [codex_file(folder, sizes) for folder in folders]
    return sum(sizes[path] for path in picked if path)


def in_project(root: Path, path: str, names: set[str]) -> bool:
    """Whether the real path of the path lies in the repository, exists, and is a listed file or a folder of one."""
    home = root.resolve()
    real = (home / path).resolve()
    if not (real.is_relative_to(home) and real.exists()):
        return False
    led = real.relative_to(home).as_posix()
    return (
        led == "." or led in names or any(name.startswith(led + "/") for name in names)
    )


def prose_lines(text: str) -> Iterator[tuple[int, str]]:
    """The numbered lines outside code fences; a fence ends with its own character, at least as long as its start."""
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        mark = FENCE_OPEN.fullmatch(line)
        if fence:
            if (
                mark
                and mark.group(1)[0] == fence[0]
                and len(mark.group(1)) >= len(fence)
                and not mark.group(2).strip()
            ):
                fence = ""
        elif mark and not (mark.group(1)[0] == "`" and "`" in mark.group(2)):
            fence = mark.group(1)
        else:
            yield number, line


def destination(line: str, start: int) -> tuple[str, int] | None:
    """The link destination that begins at `start` and the place where it ends: `<...>`, or a path with balanced parentheses."""
    if line.startswith("<", start):
        close = line.find(">", start)
        return (line[start + 1 : close], close + 1) if close > 0 else None
    depth, end = 0, start
    while end < len(line) and not line[end].isspace():
        depth += {"(": 1, ")": -1}.get(line[end], 0)
        if depth < 0:
            break
        end += 1
    return line[start:end], end


def _definition_span(line: str) -> tuple[int, str, int] | None:
    definition = DEFINITION.match(line)
    target = destination(line, definition.end()) if definition else None
    if definition and target and DEFINITION_END.fullmatch(line, target[1]):
        return definition.end(), target[0], target[1]
    return None


def link_spans(line: str, *, hide_code: bool = False) -> Iterator[tuple[int, int, str]]:
    """Start, end and destination of each link in the visible text, outer links first."""
    shown = CODE_SPAN.sub("", line) if hide_code else line
    for at, mark in enumerate(shown):
        if mark != "[" or not (start := LINK_START.match(shown, at)):
            continue
        target = destination(shown, start.end())
        if target and target[0] and (end := LINK_END.match(shown, target[1])):
            yield at, end.end(), target[0]
    if (defined := _definition_span(line)) and defined[1]:
        yield 0, len(line), defined[1]


def link_targets(line: str) -> list[str]:
    """The destinations of the links of a line outside its code spans, also of an image in a label, and of a reference definition; a link title may follow a destination. A reference definition is read from the whole line, since its label may hold a code span, and it ends with its destination or a title, so a `[Note]: ...` sentence is none."""
    return [target for _, _, target in link_spans(line, hide_code=True)]


def destination_path(target: str) -> str:
    """The path of a link destination as written: backslash escapes removed, query and fragment cut off, still percent-encoded."""
    return ESCAPED.sub(r"\1", target).partition("#")[0].partition("?")[0]


def link_problem(root: Path, name: str, target: str, names: set[str]) -> str | None:
    """Why the link of the rule file `name` fails, or None when it opens."""
    plain = destination_path(target)
    decoded = unquote(plain)
    if decoded.startswith("/") or decoded.lower().startswith("file:"):
        return f"{target}, an absolute path that opens on one machine only"
    if ELSEWHERE.match(target):
        return None
    folder = posixpath.dirname(name)
    paths = [
        posixpath.normpath(posixpath.join(folder, raw))
        for raw in dict.fromkeys((plain, decoded))
    ]
    if any(in_project(root, path, names) for path in paths):
        return None
    return f"{paths[0]}, which is no file of the project"


def dead_links(root: Path, name: str, text: str, names: set[str]) -> list[str]:
    """The links of the project's own text that do not open."""
    hits: list[str] = []
    for number, line in prose_lines(text):
        for target in link_targets(line):
            problem = link_problem(root, name, target, names)
            if problem:
                hits.append(f"{name}:{number} links {problem}")
    return hits


class Rule(NamedTuple):
    size: int
    block: int
    own: int
    text: str


def read_rule(root: Path, name: str, listed: set[str]) -> Rule | str | None:
    """The rule file measured by the bytes on disk of the file it leads to, the finding when it is a link to no listed file of the project, or None when it is gone."""
    path = root / name
    if not (path.is_file() or path.is_symlink()):
        return None
    home = root.resolve()
    real = path.resolve()
    led = real.relative_to(home).as_posix() if real.is_relative_to(home) else None
    if not (real.is_file() and led in listed):
        return f"{name}:1 is a link that leads to no file of the project"
    data = real.read_bytes()
    found = (
        INSTALLED.match(data)
        if real.parent == home and real.name in INSTALLED_NAMES
        else None
    )
    block = found.end() if found else 0
    text = "\n" * data[:block].count(b"\n") + data[block:].decode(errors="replace")
    return Rule(len(data), block, len(data) - block, text)


def size_hits(name: str, rule: Rule, sizes: dict[str, int]) -> list[str]:
    hits: list[str] = []
    if rule.block > OWN_BYTES:
        hits.append(
            f"{name}:1 holds a Hard Eng block of {rule.block} bytes; the Hard Eng update "
            "writes that block, so project rules do not belong in it"
        )
    if rule.own > OWN_BYTES:
        hits.append(
            f"{name}:1 holds {rule.own} bytes of its own rules; the limit is {OWN_BYTES}"
        )
    total = loaded_together(name, sizes)
    if codex_file(posixpath.dirname(name), sizes) == name and total > CODEX_BYTES:
        hits.append(
            f"{name}:1 loads with the rule files above it as {total} bytes; "
            f"Codex drops what comes after {CODEX_BYTES}"
        )
    return hits


def is_rule_file(name: str) -> bool:
    return not name.startswith(UNOWNED) and name_path(name).name in RULE_FILE_NAMES


def folder_link_hits(root: Path, names: list[str]) -> list[str]:
    """A link to a folder of the repository that holds a rule file: the file loads through the link, where nothing measures it."""
    hits: list[str] = []
    for name in filter(lambda name: is_linked(root, name), names):
        files = linked_folder_files(root, name, names) or []
        held = [other for other in files if is_rule_file(other)]
        if held:
            hits.append(
                f"{name}:1 is a link to a folder that holds {held[0]}, so that rule file "
                "loads through the link and is not measured there; make it a real folder"
            )
    return hits


def is_linked(root: Path, name: str) -> bool:
    return not name.startswith(UNOWNED) and is_link(root, name)


def rule_file_hits(root: Path, names: list[str]) -> list[str]:
    listed = set(names)
    hits = folder_link_hits(root, names)
    rules: dict[str, Rule] = {}
    for name in sorted(names):
        if is_rule_file(name):
            rule = read_rule(root, name, listed)
            if isinstance(rule, str):
                hits.append(rule)
            elif rule:
                rules[name] = rule
    sizes = {name: rule.size for name, rule in rules.items()}
    for name, rule in rules.items():
        hits += size_hits(name, rule, sizes)
        hits += dead_links(root, name, rule.text, listed)
    hits += restated_checked_rules(root, rules)
    return hits


POINTER_HEAD_WORDS = 5
CLAUSE_EDGE = ".,;:!?()[]{}<>\"'`*_—–-→/+="
JOIN_WORDS = frozenset({"and", "or"})


def _plain_links(line: str) -> str:
    """Replace inline `[label](dest)` and reference `[label][ref]` links with `label` so link syntax does not count as prose."""
    out: list[str] = []
    pos = 0
    while pos < len(line):
        if line[pos] == "[":
            if start := LINK_START.match(line, pos):
                dest = destination(line, start.end())
                if dest and (end := LINK_END.match(line, dest[1])):
                    out.append(line[pos + 1 : start.end() - 2].rstrip())
                    pos = end.end()
                    continue
            close = line.find("]", pos + 1)
            if close != -1 and line[close + 1 : close + 2] == "[":
                ref_end = line.find("]", close + 2)
                if ref_end != -1:
                    out.append(line[pos + 1 : close].rstrip())
                    pos = ref_end + 1
                    continue
        out.append(line[pos])
        pos += 1
    return "".join(out)


def _clause_words(text: str) -> list[str]:
    words = []
    for raw in text.split():
        cleaned = raw.strip(CLAUSE_EDGE)
        if any(char.isalnum() for char in cleaned):
            words.append(cleaned)
    return words


def _clauses(line: str) -> list[str]:
    out: list[str] = []
    for semi in _plain_links(line).split("; "):
        out.extend(semi.split(". "))
    return out


def _is_pointer_clause(clause: str, start: int, end: int, all_ids: set[str]) -> bool:
    before = [word for word in _clause_words(clause[:start]) if word not in all_ids]
    after = [
        word
        for word in _clause_words(clause[end:])
        if word not in all_ids and word.lower() not in JOIN_WORDS
    ]
    return not after and len(before) <= POINTER_HEAD_WORDS


def _line_restatements(
    name: str, number: int, line: str, checked: set[str], all_ids: set[str]
) -> list[str]:
    if found := _definition_span(line):
        line = line[: found[0]] + line[found[2] :]
    flagged: set[str] = set()
    hits: list[str] = []
    from requirement_registry import REQUIREMENT_ID

    for clause in _clauses(line):
        for match in REQUIREMENT_ID.finditer(clause):
            req = match[0]
            if (
                req in checked
                and req not in flagged
                and not _is_pointer_clause(clause, match.start(), match.end(), all_ids)
            ):
                flagged.add(req)
                hits.append(
                    f"{name}:{number}: {req} is enforced by a check; cite the ID only"
                )
    return hits


def restated_checked_rules(root: Path, rules: dict[str, Rule]) -> list[str]:
    """Rule-file lines that name a `Proof: check` ID and restate it beyond a pointer."""
    if not any("HE-" in rule.text or "REQ-" in rule.text for rule in rules.values()):
        return []
    from requirement_registry import registry_entries

    entries, _ = registry_entries(root)
    checked = {req for req, (proof, _) in entries.items() if proof == "check"}
    if not checked:
        return []
    all_ids = set(entries)
    return [
        hit
        for name, rule in rules.items()
        if "HE-" in rule.text or "REQ-" in rule.text
        for number, line in prose_lines(rule.text)
        if "HE-" in line or "REQ-" in line
        for hit in _line_restatements(name, number, line, checked, all_ids)
    ]


INSTRUCTION_HEADER = (
    f"{RULE_FILES_ID}: An added line of an instruction file holds a form that current "
    "models over-apply: write the rule plainly, with when it applies and why, or delete the "
    "line; never suppress it."
)
SKILL_SIZE_HEADER = (
    "A changed skill file is over the size that Codex reads whole: split it at its "
    "headings into linked references, or move detail out; never suppress it."
)
RETIRED_MODEL_SOURCE = (
    'the "Retired Models" table of the Claude API skill\'s shared/models.md, '
    "cached 2026-11-03, copied 2026-12-10; Claude Sonnet 4.5 is left out, as Amazon "
    "Bedrock still serves it"
)
RETIRED_MODEL_IDS = (
    "claude-opus-4-1-20250805",
    "claude-sonnet-4-20250514",
    "claude-opus-4-20250514",
    "claude-3-haiku-20240307",
    "claude-3-7-sonnet-20250219",
    "claude-3-5-haiku-20241022",
    "claude-3-opus-20240229",
    "claude-3-5-sonnet-20241022",
    "claude-3-5-sonnet-20240620",
    "claude-3-sonnet-20240229",
    "claude-2.1",
    "claude-2.0",
)
BOOSTERS = re.compile(r"\b(?:IMPORTANT|CRITICAL|NEVER|ALWAYS|MUST)\b")
PROSE_FORMS = (
    (
        re.compile(r"(?i)\bthink (?:step by step|step-by-step)\b"),
        '"think step by step" (step by step)',
    ),
    (
        re.compile(r"</?(?:scratchpad|brainstorm)>"),
        "a scratchpad or brainstorm tag (tag)",
    ),
    (
        re.compile(
            r"(?i)(?<!\bnot )(?<!\bdon['’]t )(?<!\bnever )\bshow your reasoning\b"
        ),
        '"show your reasoning"',
    ),
)
CHECK_WORK = re.compile(
    r"(?i)\b(?:double[- ]check|re-?verify|re-?check) your "
    r"(?:work|answers?|output|response|solution|reasoning)\b"
)
SENTENCE_END = re.compile(r"(?i)(?<!\be\.g\.)(?<!\bi\.e\.)(?<=[.!?])\s+")
EMPHASIS = re.compile(r"(?<!\w)[*_]+(?=\w)|(?<=\w)[*_]+(?!\w)")
RETIREMENT_WORDS = re.compile(r"(?i)\b(?:retired|deprecated)\b")
RETIRED_MODEL = re.compile(
    rf"(?<![\w.-])(?:{'|'.join(map(re.escape, RETIRED_MODEL_IDS))})(?![\w@-]|:\d|\.\w)"
)


def retired_model(line: str) -> str | None:
    if RETIREMENT_WORDS.search(line):
        return None
    found = RETIRED_MODEL.search(line)
    return found[0] if found else None


def line_forms(line: str) -> list[str]:
    """The over-applied forms of one prose line; a code span quotes a form, so only a model ID counts inside one."""
    prose = CODE_SPAN.sub("", line)
    forms: list[str] = []
    count = len(BOOSTERS.findall(prose))
    if count > 1 and not line.lstrip().startswith(("#", "|")):
        forms.append(f"{count} capital boosters on one line (boosters)")
    plain = EMPHASIS.sub("", prose)
    forms += [label for pattern, label in PROSE_FORMS if pattern.search(plain)]
    for sentence in SENTENCE_END.split(EMPHASIS.sub("", CODE_SPAN.sub("`span`", line))):
        if "`span`" not in sentence and (found := CHECK_WORK.search(sentence)):
            forms.append(f'"{found[0]}" with no named check (check your work)')
    if model := retired_model(line):
        forms.append(
            f"retired model {model} (retired model; source: {RETIRED_MODEL_SOURCE})"
        )
    return forms


def instruction_findings(name: str, text: str, lines: set[int] | None) -> list[str]:
    """`name:line: form` for each over-applied form on the given prose lines, or on every prose line; the whole text gives the fence state."""
    return [
        f"{name}:{number}: {form}"
        for number, line in prose_lines(text)
        if lines is None or number in lines
        for form in line_forms(line)
    ]


def instruction_check(
    root: Path, added: dict[str, list[tuple[int, str]]], skills: list[str]
) -> None:
    from generated_marks import generated_sources

    skipped = generated_sources(root, sorted(added))
    found: list[str] = []
    over: list[str] = []
    for name in sorted(set(added) - skipped):
        path = root / name
        if path.is_file() and not path.is_symlink():
            text = path.read_text(errors="replace")
            found += instruction_findings(name, text, {n for n, _ in added[name]})
    for name in sorted(skills):
        path = root / name
        if path.is_file() and not path.is_symlink():
            over += skill_size(root, name, path.stat().st_size)
    blocks = [(INSTRUCTION_HEADER, found), (SKILL_SIZE_HEADER, over)]
    if refusal := [
        line
        for header, hits in blocks
        if hits
        for line in [header, *(f"  {hit}" for hit in hits)]
    ]:
        raise ValueError("\n".join(refusal))


def skill_size(root: Path, name: str, size: int) -> list[str]:
    """A project's own skill file over the bytes that Codex reads whole is a finding; under it, its room is printed. A skill that Hard Eng installed belongs to a repository that owns its size."""
    from project_files import installed_paths

    if name.startswith(tuple(installed_paths(root))):
        return []
    limit = SKILL_BYTES if name.endswith("/SKILL.md") else REFERENCE_BYTES
    if size > limit:
        return [f"{name} has {size} bytes; Codex may cut it at {limit}"]
    print(
        f"Hard Eng: {name}: {limit - size} bytes left of the {limit} that Codex reads"
    )
    return []


def _is_skill_reference(known: set[str], name: str) -> bool:
    if not name.endswith(".md") or name.startswith(".agents/skill-sources/"):
        return False
    skill, found, _ = f"/{name}".partition("/references/")
    return bool(found) and f"{skill[1:]}/SKILL.md" in known


def _reconstruct_old_text(
    new_text: str,
    added_lines: list[tuple[int, str]],
    removed_lines: list[tuple[int, str]],
) -> str:
    added_nums = {num for num, _ in added_lines}
    unchanged = [
        line
        for num, line in enumerate(new_text.splitlines(), 1)
        if num not in added_nums
    ]
    removed_map = dict(removed_lines)
    if not unchanged and not removed_map:
        return ""
    kept = iter(unchanged)
    total = len(unchanged) + len(removed_map)
    return "\n".join(
        removed_map[num] if num in removed_map else next(kept, "")
        for num in range(1, total + 1)
    )


def long_reference_hits(
    root: Path,
    texts: dict[str, str],
    changed: set[str] | None,
    added: dict[str, list[tuple[int, str]]] | None,
    removed: dict[str, list[tuple[int, str]]] | None,
    names: list[str],
) -> list[str]:
    """Full-check ratchet: the count of prose lines over 600 characters in a changed non-installed skill reference never grows."""
    if not changed or added is None:
        return []
    known = set(names)
    candidates = [
        name
        for name in sorted(changed)
        if name in texts and _is_skill_reference(known, name)
    ]
    if not candidates:
        return []
    from project_files import matches_official_copy

    hits: list[str] = []
    checked: dict[str, bool] = {}
    for name in candidates:
        if "/references/official/" in name and matches_official_copy(
            root, name, checked
        ):
            continue
        new_long = [
            (number, line)
            for number, line in prose_lines(texts[name])
            if len(line) > REFERENCE_LINE_CHARS
        ]
        if not new_long:
            continue
        old_text = _reconstruct_old_text(
            texts[name], added.get(name, []), (removed or {}).get(name, [])
        )
        old_count = sum(
            1 for _, line in prose_lines(old_text) if len(line) > REFERENCE_LINE_CHARS
        )
        if len(new_long) > old_count:
            hits += [
                f"{name}:{number}: prose line has {len(line)} characters "
                f"(limit {REFERENCE_LINE_CHARS}); split it so search tools do not cut it"
                for number, line in new_long
            ]
    return hits
