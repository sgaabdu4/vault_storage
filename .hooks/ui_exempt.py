"""HE-UI-SOURCE: which files the repository itself marks as email, standalone page, PDF, server or image code."""

import posixpath
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import PurePosixPath

from project_files import name_path
from source_scan import once

SCRIPT_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
PDF_PACKAGES = ("@react-pdf/renderer", "jspdf", "pdfmake", "pdf-lib")
PDF_MODULE = rf"(?:{'|'.join(PDF_PACKAGES)})(?:/[^'\"]*)?"
LOCAL_MODULE = r"(?P<module>\.{1,2}/[^'\"]*)"
TAG = re.compile(r"(?<![\w$.\])])<([A-Za-z_$][\w$.-]*)")
EMAIL_MODULE = r"(?:@react-email/[^'\"]+|mjml)(?:/[^'\"]*)?"
QUOTED = (
    r"\"[^\"\\\n]*(?:\\.[^\"\\\n]*)*\"|'[^'\\\n]*(?:\\.[^'\\\n]*)*'"
    r"|`[^`\\]*(?:\\.[^`\\]*)*`"
)
STRING = rf"(?P<string>{QUOTED})"
STRING_OR_COMMENT = rf"{QUOTED}|//(?<!\S//)[^\n]*|/\*.*?\*/"
COMMENT = re.compile(STRING_OR_COMMENT, re.DOTALL)
IMAGE_MODULE = r"(?:next/og|@vercel/og)"
SERVER_SUFFIXES = (".ts", ".js", ".mjs")
ROUTE_FILES = frozenset(f"route{suffix}" for suffix in SERVER_SUFFIXES)
EMAIL_FOLDERS = frozenset(("email", "emails", "mail", "mails"))
STANDALONE = re.compile(r"<!doctype html", re.IGNORECASE)
DART_PDF = re.compile(r"(?m)^\s*import\s+['\"]package:(?:pdf|printing)/")


def import_forms(module: str) -> list[re.Pattern[str]]:
    """Each form starts a line, and binds the names that the file must then use."""
    quoted = rf"['\"]{module}['\"]"
    return [
        re.compile(
            rf"(?m)^\s*import\s+(?!type\b)(?P<bound>[^;'\"]*?)\s*\bfrom\s*{quoted}"
        ),
        re.compile(
            rf"(?m)^\s*(?:const|let|var)\s+(?P<bound>\w+|\{{[^}}]*\}})\s*="
            rf"\s*(?:await\s+)?(?:require|import)\(\s*{quoted}\s*\)"
        ),
    ]


PDF_IMPORTS = import_forms(PDF_MODULE)
EMAIL_IMPORTS = import_forms(EMAIL_MODULE)
EMAIL_PACKAGES = ("@react-email/", "mjml")
IMPORTER_SUFFIXES = (*SCRIPT_SUFFIXES, ".astro")
CLAUSE_SPLIT = re.compile(r"[{},]")
IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*")
USED_NAME = re.compile(r"(?:(?<=\.\.\.)|(?<![\w$.]))[A-Za-z_$][\w$]*")


def server_file(name: str) -> bool:
    """A Next.js route handler (`route` under `app`) or a file under `pages/api`: it answers a request and draws no screen."""
    if not name.endswith(SERVER_SUFFIXES):
        return False
    inside = f"/{name}"
    return "/pages/api/" in inside or (
        "/app/" in inside and name.rpartition("/")[2] in ROUTE_FILES
    )


def bound_names(clause: str) -> set[str]:
    """The names an import clause or a destructuring binds; a type-only named item binds none."""
    names: set[str] = set()
    for part in CLAUSE_SPLIT.split(clause.replace("*", " ")):
        words = part.split()
        if not words or words[0] == "type":
            continue
        names.add(words[-1] if "as" in words or ":" in part else words[0])
    return {name for name in names if IDENTIFIER.fullmatch(name)}


def used_package(
    code: str, packages: tuple[str, ...], patterns: list[re.Pattern[str]]
) -> bool:
    return any(word in code for word in packages) and used_import(code, patterns)


def used_import(code: str, patterns: list[re.Pattern[str]]) -> bool:
    for pattern in patterns:
        for hit in pattern.finditer(code):
            rest = code[: hit.start()] + code[hit.end() :]
            if bound_names(hit["bound"]) & set(USED_NAME.findall(rest)):
                return True
    return False


def pdf_scripts(texts: Mapping[str, str]) -> frozenset[str]:
    """The held scripts that use a PDF import themselves, worked out once for each scan."""
    return frozenset(
        name
        for name, text in texts.items()
        if name.endswith(SCRIPT_SUFFIXES)
        and any(word in text for word in PDF_PACKAGES)
        and used_import(code_of(text), PDF_IMPORTS)
    )


def module_files(base: str) -> set[str]:
    """The files a local import can name; `./theme.js` also names `theme.ts`, as TypeScript resolves it."""
    stem, dot, suffix = base.rpartition(".")
    typed = {f"{stem}.ts", f"{stem}.tsx"} if dot and suffix in ("js", "jsx") else set()
    return {
        base,
        *typed,
        *(f"{base}{suffix}" for suffix in SCRIPT_SUFFIXES),
        *(f"{base}/index{suffix}" for suffix in SCRIPT_SUFFIXES),
    }


def local_pdf_part(name: str, code: str, pdf_names: frozenset[str]) -> bool:
    """A part that uses a value of a held PDF script one import away, and draws only tags named by that script's values or by a parameter (`pdf.View`); a screen of HTML or library parts that calls a PDF helper stays a screen."""
    if not pdf_names:
        return False
    local, every = import_forms(LOCAL_MODULE), import_forms(r"[^'\"]+")
    folder = posixpath.dirname(name)
    hits = [
        hit
        for pattern in local
        for hit in pattern.finditer(code)
        if pdf_names
        & module_files(posixpath.normpath(posixpath.join(folder, hit["module"])))
    ]
    if not hits:
        return False
    rest = code
    for hit in hits:
        rest = rest.replace(hit[0], "")
    used = set().union(*(bound_names(hit["bound"]) for hit in hits)) & set(
        USED_NAME.findall(rest)
    )
    if not used:
        return False
    imported = {
        bound
        for pattern in every
        for hit in pattern.finditer(code)
        for bound in bound_names(hit["bound"])
    }
    return all(
        tag.split(".")[0] in used or ("." in tag and tag.split(".")[0] not in imported)
        for tag in TAG.findall(code)
    )


def image_code(text: str, code: str | None = None) -> bool:
    return "ImageResponse" in text and used_import(
        code_of(text) if code is None else code, import_forms(IMAGE_MODULE)
    )


def module_stem(name: str) -> str:
    stem, suffix = posixpath.splitext(name)
    return (stem if suffix in SCRIPT_SUFFIXES else name).removesuffix("/index")


def _ends_word(text: str, word: str) -> bool:
    return text.endswith(word) and (
        len(text) == len(word)
        or not (text[-len(word) - 1].isalnum() or text[-len(word) - 1] == "_")
    )


def _import_prefix(before: str) -> bool:
    head = before.rstrip()
    if _ends_word(head, "from"):
        return True
    if head.endswith("("):
        callee = head[:-1].rstrip()
        return _ends_word(callee, "import") or _ends_word(callee, "require")
    return (
        len(head) < len(before)
        and head.endswith("import")
        and not head[:-6].rpartition("\n")[2].strip()
    )


def _module_specs(text: str, every: bool) -> list[str]:
    from source_scan import QUOTE_MARKS, blank_spans, scanned_spans

    spans = list(scanned_spans(text, ".tsx"))
    code = blank_spans(
        text, ((start, close) for comment, start, close, _ in spans if comment)
    )
    specs: list[str] = []
    for comment, start, close, _ in spans:
        if (
            comment
            or close - start < 2
            or text[start] not in QUOTE_MARKS
            or text[close - 1] != text[start]
        ):
            continue
        module = text[start + 1 : close - 1]
        if (every or module.startswith((".", "@/", "~/"))) and _import_prefix(
            code[:start]
        ):
            specs.append(module)
    return specs


def importers(
    texts: Mapping[str, str],
    held: Iterable[str] | None = None,
    aliased: Callable[[str, str], list[str]] | None = None,
) -> dict[str, set[str]]:
    """The files that import each held file, one import away. Every import form counts: `import`, `export ... from`, `import()` and `require`, in a script or an Astro file, by a relative path or by a `@/` or `~/` alias, which names any held file whose path ends with the rest; a test that imports one does not count. Only scripts are held by an alias unless `held` names the files. `aliased` gives the paths that any other import of a file can name, as `AtAliases.paths` does."""
    from plans import _is_test

    if held is None:
        held = [name for name in texts if name.endswith(SCRIPT_SUFFIXES)]
    by_last: dict[str, list[tuple[str, str]]] = {}
    for name in held:
        stem = module_stem(name)
        by_last.setdefault(stem.rpartition("/")[2], []).append((stem, name))
    found: dict[str, set[str]] = {}
    for name in texts:
        if not name.endswith(IMPORTER_SUFFIXES) or _is_test(PurePosixPath(name)):
            continue
        folder = posixpath.dirname(name)
        for module in _module_specs(texts[name], aliased is not None):
            if module.startswith("."):
                path = posixpath.normpath(posixpath.join(folder, module))
                targets = texts.keys() & module_files(path)
            else:
                targets = set()
                for path in aliased(name, module) if aliased else ():
                    targets |= texts.keys() & module_files(path)
                if module.startswith(("@/", "~/")):
                    rest = module_stem(module[2:])
                    targets |= {
                        kept
                        for stem, kept in by_last.get(rest.rpartition("/")[2], [])
                        if stem == rest or stem.endswith(f"/{rest}")
                    }
            for target in targets:
                found.setdefault(target, set()).add(name)
    return found


def image_parts(texts: Mapping[str, str]) -> frozenset[str]:
    """The held scripts that only image code imports, one import away, worked out once for each scan."""
    images = {
        name
        for name in texts
        if name.endswith(SCRIPT_SUFFIXES) and image_code(texts[name])
    }
    if not images:
        return frozenset()
    return frozenset(
        target
        for target, names in importers(texts).items()
        if target not in images and names <= images
    )


def code_of(text: str) -> str:
    """The text without comments; a string is read whole, so a /* inside it opens nothing, and a line comment is matched before a block comment, so a // line that holds /* hides nothing."""
    if "//" not in text and "/*" not in text:
        return text
    return once("ui code", text, lambda: COMMENT.sub(kept_string, text))


def kept_string(hit: re.Match[str]) -> str:
    return "" if hit[0][0] == "/" else hit[0]


def exemption(
    name: str,
    text: str,
    pdf_names: frozenset[str] = frozenset(),
    image_names: frozenset[str] = frozenset(),
) -> str | None:
    path = name_path(name)
    script = name.endswith(SCRIPT_SUFFIXES)
    code = code_of(text) if script or name.endswith(".dart") else ""
    if (name.endswith(".dart") and DART_PDF.search(code)) or (
        script
        and (
            used_package(code, PDF_PACKAGES, PDF_IMPORTS)
            or local_pdf_part(name, code, pdf_names)
        )
    ):
        return "pdf"
    if (
        (script and used_package(code, EMAIL_PACKAGES, EMAIL_IMPORTS))
        or path.suffix == ".mjml"
        or (path.suffix == ".html" and EMAIL_FOLDERS.intersection(path.parts[:-1]))
    ):
        return "email"
    if script and server_file(name):
        return "server"
    if script and (name in image_names or image_code(text, code)):
        return "image"
    if path.suffix in (".ts", ".js") and "<!" in code and STANDALONE.search(code):
        return "standalone"
    return None
