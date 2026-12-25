"""What the Complete check will ask for, said while there is still time (#1893): the changed calls to outside services that need a real run, and the changed screens with no judged picture. Both only print; they refuse nothing."""

import re
from collections.abc import Collection
from pathlib import Path, PurePosixPath
from subprocess import CalledProcessError

AHEAD = frozenset({"Draft", "Ready"})
SOURCES = frozenset(
    [
        ".py",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".dart",
        ".go",
        ".rs",
        ".swift",
        ".kt",
        ".java",
        ".rb",
        ".php",
    ]
)
# A call that leaves the program by its name: a web request, or the client of a hosted service.
OUTSIDE = re.compile(
    r"""(?<![\w.])(?:(?:window|globalThis)\s*\.\s*)?(?:fetch|urlopen|ky|got|axios)\s*\("""
    r"""|\b(?:axios|requests|httpx|https?|dio|_dio|ky|got|reqwest)\s*(?:\.|::)\s*(?:get|Get|post|Post|PostForm|Head|put|patch|delete|head|request|send|fetch|stream|download|multipartRequest)\s*(?:<[^()\n]*>)?\("""
    r"""|\b(?:urllib\.request\.)urlopen\s*\(|\bURLSession\b[\w.]*\.(?:data|dataTask|upload|download)\s*\("""
    r"""|\b(?:_?(?:supabase|supabaseClient|supabaseAdmin)|Supabase\s*\.\s*instance\s*\.\s*client)\s*\.\s*(?:from|rpc|schema|auth|storage|functions|channel)\b"""
    r"""|\b_?(?:databases|tablesDB|tablesDb)\s*\.\s*[a-z]\w*\s*\("""
    r"""|\b_?(?:stripe|openai|anthropic|resend|twilio|sendgrid|appwrite|firestore)\s*\.\s*[\w.]*[a-z]\w*\s*\("""
)
OPENED = re.compile(r"\s*\(")
LINK = re.compile(r"\s*[?!]?\.\s*\w+\s*(?:<[^()\n]*>)?\(")
SHOWN = 20
CALLS = (
    "Hard Eng: ahead: {plans} is not Complete yet, and this change has {count} changed "
    "{calls} to outside services. Each one needs one recorded real run BEFORE the push "
    "(HE-REAL-SERVICE-RUN):\n{places}\nRecord it with: {how}\n"
    "The list is made from the names of well-known clients. A call through another "
    "client, and the code that builds a request or reads a reply, needs the run too."
)
SCREENS = (
    "Hard Eng: ahead: these changed screens have no picture that a clean `look` judged "
    "at this commit: {routes}. The Complete check asks for them. {prepare}"
)


def _chain_end(code: str, at: int) -> int:
    """The end of the calls that follow `at` in one chain, as in `client.from(...).insert(...)`."""
    from backend_queries import _call_end

    if opened := OPENED.match(code, at):
        at = _call_end(code, opened.end() - 1)
    while link := LINK.match(code, at):
        at = _call_end(code, link.end() - 1)
    return at


def call_lines(text: str, suffix: str, changed: Collection[int]) -> list[int]:
    """The line of each outside call that holds one of the changed lines, from its first line to its last."""
    from backend_queries import _call_end, _in_literal, scanned_code

    if not OUTSIDE.search(text):
        return []
    code, literals = scanned_code(text, suffix)
    found: list[int] = []
    for hit in OUTSIDE.finditer(code):
        if _in_literal(literals, hit.start()):
            continue
        at = hit.end() - 1
        first = code.count("\n", 0, hit.start()) + 1
        end = _call_end(code, at) if code[at] == "(" else _chain_end(code, at + 1)
        last = first + code.count("\n", hit.start(), end)
        if any(first <= line <= last for line in changed):
            found.append(first)
    return list(dict.fromkeys(found))


def outside_calls(root: Path, base: str) -> list[str]:
    """The `file:line` of each changed outside call of the product code since `base`."""
    from comments import diff_lines
    from plans import _is_test

    places: list[str] = []
    for name, lines in sorted(diff_lines(root, base)[0].items()):
        path = PurePosixPath(name)
        own = path.parts[0] in {".agents", ".hooks", ".github"}
        if own or path.suffix not in SOURCES or _is_test(path):
            continue
        if not (root / name).is_file() or (root / name).is_symlink():
            continue
        text = (root / name).read_text(errors="replace")
        numbers = {number for number, _ in lines}
        places += [f"{name}:{n}" for n in call_lines(text, path.suffix, numbers)]
    return places


def _without_run(plans: dict[str, str]) -> list[str]:
    """The plans that hold no finished real run and no skip that the user decided."""
    from plan_runs import REAL, USER_SKIP, run_line
    from plans import _parse_sections

    owing: list[str] = []
    for name, text in plans.items():
        try:
            sections, _ = _parse_sections(text, allow_placeholders=True)
            kind, words = run_line(sections.get("Verification", ""), REAL, "Ready")
        except ValueError:
            kind, words = "", ""
        if kind != "Passed" and not (kind == "N/A" and USER_SKIP.match(words)):
            owing.append(name)
    return owing


def _calls_note(root: Path, base: str | None, changed: set[str]) -> str:
    """The changed outside calls that need a real run before the push, while a plan of the change is Draft or Ready; empty with none."""
    from local_ui_proof import _active_plan_texts, diff_point
    from real_service import HOW

    if not (owing := _without_run(_active_plan_texts(root, base, changed, AHEAD))):
        return ""
    if not (places := outside_calls(root, diff_point(root, base))):
        return ""
    more = len(places) - SHOWN
    listed = [f"  - {place}" for place in places[:SHOWN]]
    return CALLS.format(
        plans=", ".join(owing),
        count=len(places),
        calls="call" if len(places) == 1 else "calls",
        places="\n".join([*listed, *([f"  - and {more} more"] * (more > 0))]),
        how=HOW.format(plan=owing[0]),
    )


def calls_note(root: Path, base: str | None, changed: set[str]) -> str:
    """`_calls_note`, or an empty text when the plans or the sources cannot be read: the check that needs them names that fault, and a note refuses nothing."""
    try:
        return _calls_note(root, base, changed)
    except (ValueError, OSError, CalledProcessError):
        return ""


def _judged_routes(root: Path, evidence: Path, head: str) -> set[str]:
    """The route of each picture that a clean look record of this head judged."""
    from look_pictures import Pictures
    from look_records import record_files

    known = Pictures.read(evidence)
    routes: set[str] = set()
    for _, record in record_files(root, head, evidence):
        images = record.get("images")
        for item in images if isinstance(images, list) else []:
            if item.get("read") is True:
                name, digest = str(item.get("name")), str(item.get("sha256"))
                routes.add(known.route(name, digest, str(item.get("route") or "")))
    return routes - {""}


def _screens_note(root: Path, base: str | None = None) -> str:
    """The changed routes that no clean look record of this head judged, as the Complete check groups them; empty when it lacks none, or when the change shows nothing."""
    from local_ui_proof import _active_plan_texts, evidence_root, local_visible_context
    from ui_drift import library_file
    from ui_needs import _plan_routes, group_keys, prepare_command
    from ui_proof import on_route

    if (context := local_visible_context(root, base)) is None:
        return ""
    head, _, _, changed, visible, _ = context
    active = _active_plan_texts(root, base, changed, AHEAD | {"Complete"})
    plan_routes = _plan_routes(active, visible)[0]
    split = bool(plan_routes) and library_file(root, visible) is not None
    groups = [group for group in group_keys(plan_routes, split) if group]
    judged = _judged_routes(root, evidence_root(root), head) if groups else set[str]()
    missing = [
        " or ".join(group)
        for group in groups
        if not any(on_route(page, route) for page in judged for route in group)
    ]
    if not missing:
        return ""
    return SCREENS.format(routes=", ".join(missing), prepare=prepare_command([]))


def screens_note(root: Path, base: str | None = None) -> str:
    """`_screens_note`, or an empty text when the plans or the pictures cannot be read: the check that needs them names that fault, and a note refuses nothing."""
    try:
        return _screens_note(root, base)
    except (ValueError, OSError, CalledProcessError):
        return ""


def say_ahead(root: Path, base: str | None, changed: set[str]) -> None:
    """Print both notes of a check that is asked for no Complete stage."""
    for note in (calls_note(root, base, changed), screens_note(root, base)):
        if note:
            print(note)
