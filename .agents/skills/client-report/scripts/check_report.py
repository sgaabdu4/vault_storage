import argparse
import os
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import override

CODE = re.compile(r"\b[A-Z][0-9]+\b")
SHOWN = ("alt",)
INLINE = {"a", "b", "code", "em", "i", "mark", "small", "span", "strong", "u"}
BLOCK = "\x00"
PLACEHOLDER = re.compile(r"\[[^\]\x00]*\]")
SECTIONS = (
    "Where it stands",
    "What is live",
    "How it was checked",
    "Not checked",
    "Everything left",
)
TEMPLATE = "docs/client-report/template.html"
HEADING = re.compile(r"h[1-6]")
SYMBOLS = re.compile(r"\s*([{};,])\s*|(:)\s+")


STEP_OPEN = re.compile(
    r"\bopen\s+(?:the\s+)?(?!questions?\b|issues?\b|items?\b|tasks?\b|bugs?\b|threads?\b)[A-Za-z0-9][A-Za-z0-9\s-]{0,40}\b(?:page|screen|tab|view|dashboard|console|portal|app|site|form|settings|list|link|url)\b",
    re.IGNORECASE,
)
STEP_SIGN_IN = re.compile(
    r"\b(?:sign\s+in|log\s+in)\b(?!\s+(?:was|were|is|are|works?|worked|passed|failed)\b)",
    re.IGNORECASE,
)
STEP_PAY = re.compile(
    r"\bpay\b(?!\s+(?:was|were|is|are)\b)",
    re.IGNORECASE,
)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
LOGIN_RE = re.compile(
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|\b(?:username|password|passcode|pin)\s*[:=]\s*\S+",
    re.IGNORECASE,
)
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
LINKS_TABLE_REF = re.compile(r"\blinks\s+and\s+logins\b", re.IGNORECASE)
STAGE_BOX = "what is needed before each next stage"


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.css: list[str] = []
        self.text: list[str] = []
        self.inline_style = False
        self.linked_sheet = False
        self.inside = ""
        self.headings: list[str] = []
        self.in_heading = False
        self.steps: list[tuple[str, list[str]]] = []
        self._lists: list[str] = []
        self._items: list[tuple[list[str], list[str], bool]] = []
        self._in_links_section = False
        self._in_table = False
        self._row_buf: list[str] | None = None
        self._row_hrefs: list[str] = []
        self.links_rows: list[tuple[str, list[str]]] = []

    def _track_guide_start(self, tag: str, attr_map: dict[str, str | None]) -> None:
        if tag in {"ol", "ul"}:
            self._lists.append(tag)
        elif tag == "li":
            heading = (
                " ".join(self.headings[-1].split()).lower() if self.headings else ""
            )
            step = self._lists[-1:] == ["ol"] and heading != STAGE_BOX
            self._items.append(([], [], step))
        elif tag == "table" and self._in_links_section:
            self._in_table = True
        elif tag == "tr" and self._in_table:
            self._row_buf = list[str]()
            self._row_hrefs = list[str]()
        elif tag == "a" and (href := (attr_map.get("href") or "").strip()):
            if self._items:
                self._items[-1][1].append(href)
            if self._row_buf is not None:
                self._row_hrefs.append(href)
        if self._items and tag == "br":
            self._items[-1][0].append(" ")
        if self._row_buf is not None and tag in {"td", "th", "br"}:
            self._row_buf.append(" ")

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.inside = tag if tag in {"style", "script"} else ""
        attr_map = dict(attrs)
        if HEADING.fullmatch(tag):
            self.in_heading = True
            self.headings.append("")
        if tag == "style":
            self.css.append(f"<style {sorted(attrs)}>;")
        self._track_guide_start(tag, attr_map)
        if tag not in INLINE:
            self.text.append(" " if tag == "br" else BLOCK)
            if self.in_heading:
                self.headings[-1] += " "
        for name, value in attrs:
            self.inline_style |= name == "style"
            self.text += [BLOCK, value or "", BLOCK] if name in SHOWN else []
        rel = attr_map.get("rel") or ""
        self.linked_sheet |= tag == "link" and "stylesheet" in rel.lower().split()

    @override
    def handle_endtag(self, tag: str) -> None:
        self.inside = ""
        if HEADING.fullmatch(tag):
            self.in_heading = False
            heading_text = " ".join(self.headings[-1].split()) if self.headings else ""
            self._in_links_section = bool(LINKS_TABLE_REF.search(heading_text))
        if tag in {"ol", "ul"} and self._lists:
            self._lists.pop()
        if tag == "li" and self._items:
            words, hrefs, step = self._items.pop()
            if step:
                self.steps.append((" ".join("".join(words).split()), hrefs))
        if tag == "tr" and self._row_buf is not None:
            self.links_rows.append(
                (" ".join("".join(self._row_buf).split()), list(self._row_hrefs))
            )
            self._row_buf = None
            self._row_hrefs = []
        if tag == "table":
            self._in_table = False
        if tag not in INLINE and tag != "br":
            self.text.append(BLOCK)

    @override
    def handle_data(self, data: str) -> None:
        if self.inside == "style":
            self.css.append(data)
        elif not self.inside:
            self.text.append(data)
            if self.in_heading:
                self.headings[-1] += data
            if self._items:
                self._items[-1][0].append(data)
            if self._row_buf is not None:
                self._row_buf.append(data)


def read(path: Path) -> Page:
    page = Page()
    page.feed(path.read_text())
    return page


def squeeze(css: list[str]) -> str:
    return SYMBOLS.sub(
        lambda m: m.group(1) or ":", re.sub(r"\s+", " ", "".join(css))
    ).strip()


def problems(report: Path, template: Path) -> list[str]:
    if not template.is_file():
        return [
            (
                f"no saved template at {template}; "
                "copy assets/starter.html there, show the user the report, "
                "and commit it only after approval"
            )
        ]
    page = read(report)
    found: list[str] = []
    if squeeze(page.css) != squeeze(read(template).css):
        found.append(
            "report CSS differs from the saved template; "
            "copy the template and change only the text"
        )
    if page.inline_style:
        found.append("report sets style in a tag; use a class from the template")
    if page.linked_sheet:
        found.append("report links a stylesheet; the template holds all CSS")
    shown = "".join(page.text)
    found += [
        f"report lacks the section {name!r}"
        for name in SECTIONS
        if name.lower() not in {" ".join(h.split()).lower() for h in page.headings}
    ]
    found += [
        f"text holds the placeholder {mark!r}; replace it with real text"
        for mark in PLACEHOLDER.findall(" ".join(shown.split()))
    ]
    found += [
        f"text holds the code {code!r}; write the item in full"
        for code in CODE.findall(shown)
    ]
    found += guide_step_problems(page)
    return found


def _row_has_link(row_text: str, hrefs: list[str]) -> bool:
    return any(URL_RE.match(h) for h in hrefs) or bool(URL_RE.search(row_text))


def guide_step_problems(page: Page) -> list[str]:
    has_table_link = any(_row_has_link(r, h) for r, h in page.links_rows)
    has_table_login = any(LOGIN_RE.search(r) for r, _ in page.links_rows)
    has_table_card = any(CARD_RE.search(r) for r, _ in page.links_rows)
    found: list[str] = []
    for step_text, hrefs in page.steps:
        points_table = bool(LINKS_TABLE_REF.search(step_text))
        if (
            STEP_OPEN.search(step_text)
            and not _row_has_link(step_text, hrefs)
            and not (points_table and has_table_link)
        ):
            found.append(
                f"guide step {step_text!r} says open without a link or Links and logins table entry"
            )
        if (
            STEP_SIGN_IN.search(step_text)
            and not LOGIN_RE.search(step_text)
            and not (points_table and has_table_login)
        ):
            found.append(
                f"guide step {step_text!r} says sign in without a login or Links and logins table entry"
            )
        if (
            STEP_PAY.search(step_text)
            and not CARD_RE.search(step_text)
            and not (points_table and has_table_card)
        ):
            found.append(
                f"guide step {step_text!r} says pay without a test card or Links and logins table entry"
            )
    return found


HEX = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
HEAD_REF = re.compile(r"^ref:[ \t\n\r]*refs/")


def _valid_head(head: Path) -> bool:
    if not head.is_file():
        return False
    text = head.read_text(errors="replace").strip()
    return bool(HEAD_REF.match(text) or HEX.fullmatch(text))


def _requires_target(text: str) -> bool:
    return text.endswith(("/", "\\", "/.", "\\.")) or text in (".", "..")


def _has_existing_parent(path: Path, raw: str) -> bool:
    must_exist = _requires_target(raw)
    cur = path
    seen: set[Path] = set()
    while cur.is_symlink():
        if cur in seen or len(seen) >= 40:
            return False
        seen.add(cur)
        target_text = os.readlink(cur)
        if _requires_target(target_text):
            must_exist = True
        link = Path(target_text)
        cur = link if link.is_absolute() else (cur.parent / link)
    return cur.exists() if must_exist else cur.parent.is_dir()


def _check_gitdir(gitdir: Path) -> str:
    if not _valid_head(gitdir / "HEAD"):
        return "invalid"
    commondir = gitdir / "commondir"
    if commondir.is_file():
        raw = commondir.read_text(errors="replace").rstrip("\r\n")
        if not raw:
            return "stop"
        target = Path(raw)
        common = target if target.is_absolute() else (gitdir / target)
        if not _has_existing_parent(common, raw):
            return "stop"
    else:
        common = gitdir
    ok = (common / "objects").is_dir() and (common / "refs").is_dir()
    return "valid" if ok else "invalid"


def saved_template() -> Path | None:
    cwd = Path.cwd().resolve()
    if ".git" in cwd.parts:
        return None
    for folder in (cwd, *cwd.parents):
        marker = folder / ".git"
        if marker.is_dir():
            status = _check_gitdir(marker)
            if status == "valid":
                return folder / TEMPLATE
            if status == "stop":
                return None
            continue
        if marker.is_file():
            lines = marker.read_text(errors="replace").splitlines()
            if not lines or not lines[0].startswith("gitdir:"):
                return None
            target = Path(lines[0].removeprefix("gitdir:").strip())
            gitdir = target if target.is_absolute() else (folder / target)
            return folder / TEMPLATE if _check_gitdir(gitdir) == "valid" else None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check a client report against its saved template."
    )
    parser.add_argument("report", type=Path)
    parser.add_argument("--template", type=Path, default=None)
    args = parser.parse_args()
    template = args.template or saved_template()
    if template is None:
        print("run inside the project's git checkout")
        return 1
    found = problems(args.report, template)
    print("".join(f"{line}\n" for line in found), end="")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
