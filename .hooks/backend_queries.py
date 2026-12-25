"""Query names that the backend schema does not hold: Appwrite against appwrite.config.json, Supabase against the generated Database types."""

import json
import re
import subprocess
from bisect import bisect_right
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from posixpath import splitext

from plans import _is_test as is_test_path
from source_scan import JAVASCRIPT, blank_spans, scanned_spans, unescape_js_string

BACKEND_QUERY_HEADER = (
    "Backend query name missing from the schema: each name in an Appwrite query "
    "must be a column in appwrite.config.json and each query must fit 4096 "
    "characters; each Supabase table and column must be in the generated "
    "Database types. The real service refuses the query with HTTP 400."
)
APPWRITE_CONFIGS = frozenset({"appwrite.config.json", "appwrite.json"})
APPWRITE_SYSTEM = frozenset(
    {
        "$id",
        "$sequence",
        "$createdAt",
        "$updatedAt",
        "$permissions",
        "$tableId",
        "$collectionId",
        "$databaseId",
    }
)
APPWRITE_QUERY_LIMIT = 4096
SERVICE_FIELDS = {
    r"Users|users\s*\.\s*list\w*": (
        "name email phone status passwordUpdate registration emailVerification "
        "phoneVerification passwordPwned labels impersonator accessedAt userId "
        "provider providerUid providerEmail providerAccessTokenExpiry "
        "providerId identifier providerType"
    ),
    r"Teams|teams\s*\.\s*list\w*": (
        "name total billingPlan userId teamId invited joined confirm roles"
    ),
    r"Storage|storage\s*\.\s*list\w*": (
        "enabled name fileSecurity maximumFileSize encryption antivirus "
        "transformations stripMetadata folder signature mimeType sizeOriginal "
        "chunksTotal chunksUploaded"
    ),
    r"Messaging|messaging\s*\.\s*list\w*": (
        "scheduledAt deliveredAt deliveredTotal status description providerType "
        "users targets name emailTotal smsTotal pushTotal targetId topicId "
        "userId provider type enabled providerId identifier"
    ),
    r"Functions|functions\s*\.\s*list\w*": (
        "name enabled runtime deploymentId schedule scheduleNext "
        "schedulePrevious timeout entrypoint commands installationId trigger "
        "status responseStatusCode duration requestMethod requestPath buildSize "
        "sourceSize totalSize buildDuration activate type key resourceType "
        "resourceId secret"
    ),
    r"Account|account\s*\.\s*listIdentities": (
        "userId provider providerUid providerEmail providerAccessTokenExpiry"
    ),
}
SERVICES = tuple(
    (re.compile(rf"\b(?:{marker})\b"), names.split())
    for marker, names in SERVICE_FIELDS.items()
)
NAMED_METHODS = (
    "equal|notEqual|lessThan|lessThanEqual|greaterThan|greaterThanEqual|between"
    "|notBetween|isNull|isNotNull|startsWith|endsWith|notStartsWith|notEndsWith"
    "|contains|notContains|containsAny|containsAll|search|notSearch|orderAsc|orderDesc"
)
STRING = r"""r?(?:'(?:\\.|[^'\\\n])*'|"(?:\\.|[^"\\\n])*")"""
LITERAL = rf"""(?:{STRING}|-?\d+(?:\.\d+)?|true|false|null)"""
APPWRITE_CALL = re.compile(rf"Query\.({NAMED_METHODS})\(\s*({STRING})\s*[,)]")
APPWRITE_VALUES = re.compile(r"\s*(?:,\s*([^()]*?))?\s*\)")
APPWRITE_SELECT = re.compile(r"Query\.select\(\s*\[([^\[\]]*)\]\s*\)")
ONLY_LITERALS = re.compile(
    rf"\s*(?:\[\s*(?:{LITERAL}\s*(?:,\s*{LITERAL}\s*)*,?\s*)?\]|{LITERAL})\s*"
)
LITERAL_ITEM = re.compile(LITERAL)
SUPABASE_FROM = re.compile(
    r"(?<![\w$])([\w$]+)\s*\.\s*from\(\s*(['\"])([A-Za-z_]\w*)\2\s*\)"
)
CHAIN_LINK = re.compile(r"\s*\??\.\s*[A-Za-z_$][\w$]*")
SUPABASE_NAMED = re.compile(
    r"\.\s*(select|eq|neq|gt|gte|lt|lte|like|ilike|is|in|contains|containedBy"
    r"|rangeGt|rangeGte|rangeLt|rangeLte|rangeAdjacent|overlaps|textSearch|not"
    r"|filter|order)\(\s*(['\"])((?:\\.|(?!\2).)*)\2"
)
SUPABASE_TYPES = re.compile(r"(?m)^export type Database = \{$")
SUPABASE_MARK = "export type Database = {"
APPWRITE_ENDS = tuple(sorted(APPWRITE_CONFIGS))
APPWRITE_SPECS = tuple(f":(glob)**/{name}" for name in sorted(APPWRITE_CONFIGS))
TS_SPECS = tuple(f"*{suffix}" for suffix in sorted(JAVASCRIPT))
PLAIN_NAME = re.compile(r"[A-Za-z_]\w*")
DART_INTERPOLATION = re.compile(r"(?<!\\)\$")
STRING_LITERAL = re.compile(STRING)
ALIAS = re.compile(r"^[A-Za-z_]\w*:(?!:)")
TS_KEY = re.compile(
    r"""^\s*(?:"([^"]+)"|'([^']+)'|([A-Za-z_$][\w$]*))\??\s*:\s*(.*)$"""
)


def _string_value(literal: str, dart: bool) -> str | None:
    """The text of a string literal, or None when a Dart string interpolates."""
    raw = literal.startswith("r")
    body = literal[2:-1] if raw else literal[1:-1]
    if dart and not raw and DART_INTERPOLATION.search(body):
        return None
    return body if raw else unescape_js_string(body)


def appwrite_columns(texts: dict[str, str]) -> frozenset[str] | None:
    """Every column key in each tracked Appwrite config; None when no config holds a table."""
    found: set[str] = set()
    tables = False
    for name, text in texts.items():
        if name.rpartition("/")[2] not in APPWRITE_CONFIGS:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for owner, inner in (("tables", "columns"), ("collections", "attributes")):
            items = data.get(owner) if isinstance(data, dict) else None
            for item in items if isinstance(items, list) else ():
                if not isinstance(item, dict) or not isinstance(item.get(inner), list):
                    continue
                tables = True
                found.update(
                    column["key"]
                    for column in item[inner]
                    if isinstance(column, dict) and isinstance(column.get("key"), str)
                )
    return frozenset(found) if tables else None


def _known(name: str, columns: frozenset[str]) -> bool:
    if name == "*" or name in APPWRITE_SYSTEM:
        return True
    return name.split(".", 1)[0] in columns


def _serialized(method: str, attribute: str, values: str, dart: bool) -> str | None:
    """The query as the SDK sends it, when every value is a literal."""
    items: list[object] = []
    for match in LITERAL_ITEM.finditer(values):
        token = match[0]
        if token[0] in "'\"r" and token not in {"true", "false"}:
            value = _string_value(token, dart)
            if value is None:
                return None
            items.append(value)
        else:
            items.append(json.loads(token))
    return json.dumps(
        {"method": method, "attribute": attribute, "values": items},
        separators=(",", ":"),
        ensure_ascii=False,
    )


def scanned_code(text: str, suffix: str) -> tuple[str, list[tuple[int, int]]]:
    """The text with comments blanked, and the span of each string literal, from one scan."""
    spans = scanned_spans(text, suffix)
    code = blank_spans(
        text, ((start, close) for comment, start, close, _ in spans if comment)
    )
    literals = [
        (start, close)
        for comment, start, close, _ in spans
        if not comment and text[start] in "'\"`r}"
    ]
    return code, literals


def _in_literal(spans: list[tuple[int, int]], at: int) -> bool:
    index = bisect_right(spans, at, key=lambda span: span[0]) - 1
    return index >= 0 and spans[index][0] < at < spans[index][1]


def _queries(pattern: re.Pattern[str], code: str) -> Iterator[re.Match[str]]:
    """Each match that starts at a `Query.` with no name character before it; `sdk.Query.` counts."""
    at = code.find("Query.")
    while at >= 0:
        if (at == 0 or not (code[at - 1].isalnum() or code[at - 1] in "_$")) and (
            match := pattern.match(code, at)
        ):
            yield match
        at = code.find("Query.", at + 6)


def _named_hits(
    name: str, code: str, spans: list[tuple[int, int]], columns: frozenset[str]
) -> list[str]:
    dart = name.endswith(".dart")
    hits: list[str] = []
    for match in _queries(APPWRITE_CALL, code):
        attribute = _string_value(match[2], dart)
        if attribute is None or _in_literal(spans, match.start()):
            continue
        rest = APPWRITE_VALUES.match(code, match.end() - 1)
        values = (rest[1] or "") if rest else ""
        sent = (
            _serialized(match[1], attribute, values, dart)
            if 2 * len(values) + len(attribute) + 60 > APPWRITE_QUERY_LIMIT
            and ONLY_LITERALS.fullmatch(values)
            else None
        )
        missing = bool(attribute) and not _known(attribute, columns)
        if not missing and not (sent and len(sent) > APPWRITE_QUERY_LIMIT):
            continue
        line = code.count("\n", 0, match.start()) + 1
        if missing:
            hits.append(
                f"{name}:{line}: Query.{match[1]} names '{attribute}', "
                "which no table in appwrite.config.json holds"
            )
        if sent and len(sent) > APPWRITE_QUERY_LIMIT:
            hits.append(
                f"{name}:{line}: Query.{match[1]} is {len(sent)} characters; "
                f"the limit is {APPWRITE_QUERY_LIMIT}"
            )
    return hits


def _select_hits(
    name: str, code: str, spans: list[tuple[int, int]], columns: frozenset[str]
) -> list[str]:
    hits: list[str] = []
    for match in _queries(APPWRITE_SELECT, code):
        if _in_literal(spans, match.start()):
            continue
        for item in STRING_LITERAL.finditer(match[1]):
            field = _string_value(item[0], name.endswith(".dart"))
            if field is not None and not _known(field, columns):
                line = code.count("\n", 0, match.start()) + 1
                hits.append(
                    f"{name}:{line}: Query.select names '{field}', "
                    "which no table in appwrite.config.json holds"
                )
    return hits


def appwrite_hits(name: str, text: str, columns: frozenset[str]) -> list[str]:
    """A file whose raw text has no candidate is not scanned; comments and literals only remove candidates."""
    if not _named_hits(name, text, [], columns) + _select_hits(name, text, [], columns):
        return []
    code, spans = scanned_code(text, splitext(name)[1])
    known = columns.union(*(names for marker, names in SERVICES if marker.search(code)))
    return _named_hits(name, code, spans, known) + _select_hits(
        name, code, spans, known
    )


def _close(lines: list[str], start: int) -> int:
    depth = 0
    for index in range(start, len(lines)):
        depth += lines[index].count("{") - lines[index].count("}")
        if depth <= 0:
            return index
    return len(lines) - 1


def supabase_columns(text: str) -> dict[str, frozenset[str]]:
    """Each table and view of the generated `Database` type, with the columns of its Row."""
    lines = text.splitlines()
    found: dict[str, set[str]] = {}
    for index, line in enumerate(lines):
        if line.strip() not in {"Tables: {", "Views: {"}:
            continue
        end = _close(lines, index)
        at = index + 1
        while at < end:
            key = TS_KEY.match(lines[at])
            if key is None or not key[4].startswith("{"):
                at += 1
                continue
            table = key[1] or key[2] or key[3]
            close = _close(lines, at)
            row = next(
                (n for n in range(at, close) if lines[n].strip() == "Row: {"), None
            )
            if row is not None:
                for column in lines[row + 1 : _close(lines, row)]:
                    if found_key := TS_KEY.match(column):
                        name = found_key[1] or found_key[2] or found_key[3]
                        found.setdefault(table, set()).add(name)
            found.setdefault(table, set())
            at = close + 1
    return {table: frozenset(columns) for table, columns in found.items()}


def _select_names(select: str) -> list[str]:
    """The plain column names of a PostgREST select; embeds, counts and other forms are skipped."""
    names: list[str] = []
    depth, part = 0, ""
    for character in select + ",":
        if character == "," and depth == 0:
            item = part.strip().removeprefix("...")
            part = ""
            if "(" in item or not item or item == "*":
                continue
            item = ALIAS.sub("", item)
            item = item.split("::", 1)[0].split("->", 1)[0].strip()
            if PLAIN_NAME.fullmatch(item):
                names.append(item)
            continue
        depth += (character == "(") - (character == ")")
        part += character
    return names


def supabase_hits(name: str, text: str, tables: dict[str, frozenset[str]]) -> list[str]:
    """A file whose raw text has no candidate is not scanned; comments and literals only remove candidates."""
    if not _supabase_hits(name, text, [], tables):
        return []
    code, spans = scanned_code(text, splitext(name)[1])
    return _supabase_hits(name, code, spans, tables)


def _supabase_hits(
    name: str,
    code: str,
    spans: list[tuple[int, int]],
    tables: dict[str, frozenset[str]],
) -> list[str]:
    hits: list[str] = []
    for match in SUPABASE_FROM.finditer(code):
        receiver, table = match[1], match[3]
        if (
            receiver == "storage"
            or receiver[0].isupper()
            or _in_literal(spans, match.start())
        ):
            continue
        line = code.count("\n", 0, match.start()) + 1
        if table not in tables:
            hits.append(
                f"{name}:{line}: from('{table}') names a table that the Database types do not hold"
            )
            continue
        chain = code[match.end() : _chain_end(code, match.end())]
        for call in SUPABASE_NAMED.finditer(chain):
            names = (
                _select_names(call[3])
                if call[1] == "select"
                else [call[3].split("->", 1)[0]]
                if PLAIN_NAME.fullmatch(call[3].split("->", 1)[0])
                else []
            )
            for column in names:
                if column not in tables[table]:
                    where = line + chain.count("\n", 0, call.start())
                    hits.append(
                        f"{name}:{where}: .{call[1]}('{column}') on {table} names a column that the Database types do not hold"
                    )
    return hits


def _chain_end(code: str, at: int) -> int:
    """Where the method chain joined to a call ends: after the last `.name(...)` link, whatever lines or semicolons follow."""
    while (link := CHAIN_LINK.match(code, at)) is not None:
        at = link.end()
        if code.startswith("(", at):
            at = _call_end(code, at)
    return at


def _call_end(code: str, at: int) -> int:
    depth = 0
    while at < len(code):
        char = code[at]
        if char in "'\"`":
            at = code.find(char, at + 1)
            while at > 0 and code[at - 1] == "\\":
                at = code.find(char, at + 1)
            if at < 0:
                return len(code)
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return at + 1
        at += 1
    return at


def _queries_supabase(text: str) -> bool:
    return "from(" in text and any(
        not found[1][0].isupper() for found in SUPABASE_FROM.finditer(text)
    )


def _schema_names(root: Path, appwrite: bool, supabase: bool) -> list[str]:
    """Schema file names; the Appwrite configs come from the listing that the check already holds, else from the Git index."""
    from generated_marks import held_listing, listed_paths
    from project_files import GIT_LISTING

    listed = held_listing(root)
    names = [
        name
        for name in (listed_paths(listed) if appwrite and listed else ())
        if name.endswith(APPWRITE_ENDS) and name.rpartition("/")[2] in APPWRITE_CONFIGS
    ]
    appwrite = appwrite and listed is None
    lookups = [["ls-files", "-z", "--cached", "--", *APPWRITE_SPECS]] * appwrite
    lookups += [
        ["grep", "-l", "-z", "-F", "-e", SUPABASE_MARK, "--", *TS_SPECS]
    ] * supabase
    return names + [
        name
        for lookup in lookups
        for name in subprocess.run(
            [*GIT_LISTING, *lookup],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split("\0")
        if name
    ]


def schema_texts(
    root: Path, own: dict[str, str], every: dict[str, str] | None = None
) -> dict[str, str]:
    """The Appwrite configs and generated Supabase types that the queries in `own` are checked against: taken from `every` when the caller read every file, else found in the Git index; none when `own` holds no query."""
    appwrite = any("Query." in text for text in own.values())
    supabase = any(
        splitext(name)[1] in JAVASCRIPT and _queries_supabase(text)
        for name, text in own.items()
    )
    if not (appwrite or supabase):
        return {}
    if every is not None:
        return {
            name: text
            for name, text in every.items()
            if (
                appwrite
                and name.endswith(APPWRITE_ENDS)
                and name.rpartition("/")[2] in APPWRITE_CONFIGS
            )
            or (supabase and splitext(name)[1] in JAVASCRIPT and SUPABASE_MARK in text)
        }
    found: dict[str, str] = {}
    for name in _schema_names(root, appwrite, supabase):
        try:
            found[name] = (root / name).read_text(errors="replace")
        except OSError:
            continue
    return found


def backend_query_hits(texts: dict[str, str], sources: list[str]) -> list[str]:
    """Appwrite and Supabase query names checked against the project's own schema files."""
    hits: list[str] = []
    sources = [name for name in sources if not is_test_path(PurePosixPath(name))]
    columns = appwrite_columns(texts)
    if columns is not None:
        for name in sources:
            suffix = splitext(name)[1]
            if (suffix in JAVASCRIPT or suffix == ".dart") and "Query." in texts[name]:
                hits += appwrite_hits(name, texts[name], columns)
    typed = [
        name
        for name in texts
        if splitext(name)[1] in JAVASCRIPT
        and SUPABASE_MARK in texts[name]
        and SUPABASE_TYPES.search(texts[name])
    ]
    if typed:
        tables: dict[str, frozenset[str]] = {}
        for name in typed:
            for table, names in supabase_columns(texts[name]).items():
                tables[table] = tables.get(table, frozenset()) | names
        for name in sources:
            if (
                name not in typed
                and splitext(name)[1] in JAVASCRIPT
                and ".from(" in texts[name]
            ):
                hits += supabase_hits(name, texts[name], tables)
    return hits
