"""HE-UI-SOURCE drag rules for added UI lines: a hand-written drag or reorder needs a maintained drag library, and a list or item never traps page scrolling."""

import json
import re
from collections.abc import Iterable
from itertools import pairwise
from pathlib import Path, PurePosixPath

from plans import _is_test as is_test_path
from project_files import UNOWNED
from ui_rules import COMMENT_LINE
from ui_rules import MARKUP_TOKEN_SUFFIXES as MARKUP_SUFFIXES
from ui_rules import STYLE_TOKEN_SUFFIXES as STYLE_SUFFIXES

WEB_SUFFIXES = (".js", ".ts", *MARKUP_SUFFIXES)
UI_SOURCE = (*WEB_SUFFIXES, *STYLE_SUFFIXES, ".dart", ".swift")
TOUCH_MOVE = re.compile(r"(?i)touchmove")
SHORTHAND = re.compile(r"\banimation\s*:\s*([^;{}\n]+)")
ANIMATION_WORD = re.compile(r"[\w-]+")
SPINNER_NAMES = frozenset(("spin", "spinner", "loader", "loading", "pulse", "ping"))
SPINNER_FRAMES = ("spin", "spinner")
LOADING_WORDS = ("loader", "loading")
TIMED_KEYS = ("animationDuration", "animation-duration", "animation")
QUOTES = ("'", '"', "`")
MOVE_HANDLER = re.compile(
    r"(?i)(?:\bon:?|@|v-on:|\(|['\"])(?:pointer|mouse|touch)move\b"
)
COORDINATES = re.compile(r"\b(?:client|page|screen|offset|movement)[XY]\b")
POSITION = re.compile(
    r"translate|\.style\.(?:top|left|transform)\b|[\s{,](?:top|left)\s*:|\.(?:top|left)\s*="
)
DRAG_WORD = re.compile(r"(?i)drag")
REORDER = re.compile(
    r"(?i)reorder|sortable|arrayMove|\b(?:splice|toSpliced|moveBefore|insertBefore)\(|\bdrop(?!down)|\bswap"
)
FLUTTER_DRAG = re.compile(
    r"\b(?:on(?:Pan|VerticalDrag|HorizontalDrag|Drag)Update|onLongPressMoveUpdate"
    r"|onPointerMove|DragTarget)\b"
)
TOUCH_NONE = re.compile(
    r"touch-action\s*:\s*none\b|touchAction\s*:\s*['\"]none['\"]|(?<![\w-])touch-none(?![\w-])"
)
SMOOTH = re.compile(
    r"scroll-behavior\s*:\s*smooth\b|scrollBehavior\s*:\s*['\"]smooth['\"]"
    r"|(?<![\w-])scroll-smooth(?![\w-])"
)
WEB_ITEM = re.compile(
    r"(?<=\s)draggable(?:=(?:\{(?!false\})[^}]*\}|\"(?!false\")[^\"]*\"|'(?!false')[^']*'))?(?=[\s>/])"
    r"|ref=\{set\w*NodeRef\}|<(?:VueDraggable|draggable)\b|v-draggable|use:dndzone|\bcdkDrag(?![A-Za-z])"
)
HOOK_ITEM = re.compile(r"\buse(?:Sortable|Draggable)\(|\bdraggable\(\{")
HOOK_REFS = re.compile(r"\{([^{}]*)\}\s*=\s*use(?:Sortable|Draggable)\(")
HOOK_OBJECT = re.compile(
    r"\b(?:const|let|var)\s+(\w+)\s*=\s*use(?:Sortable|Draggable)\("
)
ELEMENT_REF = re.compile(r"\bdraggable\(\{[^}]*?\belement:\s*(\w+)")
SDK_REORDER = re.compile(
    r"\b(?:Sliver)?Reorderable(?:ListView|List|DragStartListener|DelayedDragStartListener)(?:\.\w+)?\("
)
TAG_REACH = 40
WEB_FIELD = re.compile(
    r"<(?:(?:input|(?:[A-Z]\w*)?Input)\b(?![^>]*type=[\"'](?:checkbox|radio|hidden|file|range)[\"'])"
    r"|textarea\b|(?:[A-Z]\w*)?(?:TextField|TextArea|Textarea)\b)|(?i:contenteditable)"
)
FLUTTER_ITEM = re.compile(
    r"\b(?:LongPress)?Draggable(?:<[^>]*>)?\(|\bReorderable\w*(?:\.\w+)?\("
)
FLUTTER_FIELD = re.compile(r"\b(?:TextField|TextFormField|CupertinoTextField)\(")
FIELD_STEP = (
    "a text field inside a draggable item makes a long item that is hard to drag. "
    "Keep the item compact: open its details in a panel or dialog from a small button"
)
MOTION = re.compile(
    r"@keyframes|\banimation\s*:\s*(?!none\b)[^;{}\n]*?(?<![\w.-])\d*\.?\d+m?s\b"
    r"|\banimation-name\s*:\s*(?!none\b)[\w-]"
    r"|(?<![\w-])animate-(?!spin\b|pulse\b|ping\b|none\b)[a-z]"
    r"|\.animate\(|startViewTransition|view-transition-name|<motion\.|AnimatePresence|\buseSpring\("
    r"|\bonSwipe\w*|\buseSwipe\w*|\bSwipe(?:able|r)\b|\bswiper\b|\bAnimationController\(|\bAnimated[A-Z]\w*\(|\bHero\(|\bDismissible\(|\bPageView\b"
    r"|\bwithAnimation\b|\.animation\(|\bDragGesture\b|matchedGeometryEffect"
)
MOTION_LINES = (MOTION, WEB_ITEM, HOOK_ITEM)
FLUTTER_MOTION = (MOTION, FLUTTER_DRAG, FLUTTER_ITEM)
WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z0-9]+")
LIST_WORDS = frozenset(
    (
        "list",
        "item",
        "row",
        "card",
        "ul",
        "ol",
        "li",
        "tr",
        "tbody",
        "sortable",
        "draggable",
        "dropzone",
        "reorder",
        "reorderable",
    )
)
HANDLE_WORDS = frozenset(("handle", "grip", "grabber"))
WEB_LIBRARIES = frozenset(
    (
        "@atlaskit/pragmatic-drag-and-drop",
        "sortablejs",
        "vue-draggable-plus",
        "svelte-dnd-action",
        "@angular/cdk",
        "react-aria",
        "react-aria-components",
        "@react-aria/dnd",
        "@formkit/drag-and-drop",
        "@hello-pangea/dnd",
        "@shopify/draggable",
    )
)
FLUTTER_PACKAGES = (
    "flutter_reorderable_grid_view",
    "reorderable_grid",
    "reorderable_grid_view",
    "animated_reorderable_list",
    "super_drag_and_drop",
)
PUBSPEC_PACKAGE = re.compile(rf"^\s+(?:{'|'.join(FLUTTER_PACKAGES)})\s*:", re.MULTILINE)
DEPENDENCY_KEYS = (
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
)
WEB_STEP = (
    "a hand-written drag move handler. Use a maintained drag library "
    "(@dnd-kit/react, Pragmatic drag and drop, SortableJS or React Aria drag and drop): "
    "it keeps the page still, the item under the pointer, animates the drop "
    "and gives touch long press and keyboard moves"
)
FLUTTER_STEP = (
    "a hand-built reorder. Use ReorderableListView, SliverReorderableList "
    "or a reorder package such as reorderable_grid or flutter_reorderable_grid_view"
)
TOUCH_STEP = (
    "touch-action: none on a list or item traps page scrolling on touch. "
    "Put it on the drag handle only"
)
SMOOTH_STEP = (
    "scroll-behavior: smooth on a drag list makes auto-scroll lag and the page jump. "
    "Remove it from the list"
)
KEYBOARD_STEP = (
    "a drag sensor list without KeyboardSensor leaves no keyboard path. "
    "Add useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates })"
)


def _words(text: str) -> set[str]:
    return {word.lower().removesuffix("s") for word in WORDS.findall(text)}


def _ancestors(root: Path, name: str, marker: str) -> list[Path]:
    """Each project file named `marker` from the file's folder up to the root."""
    return [
        root / parent / marker
        for parent in PurePosixPath(name).parents
        if (root / parent / marker).is_file()
    ]


def _has_web_library(root: Path, name: str) -> bool:
    for path in _ancestors(root, name, "package.json"):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        for key in DEPENDENCY_KEYS:
            section = data.get(key) if isinstance(data, dict) else None
            if isinstance(section, dict) and any(
                dep in WEB_LIBRARIES or dep.startswith("@dnd-kit/") for dep in section
            ):
                return True
    return False


def _has_flutter_package(root: Path, name: str) -> bool:
    return any(
        PUBSPEC_PACKAGE.search(path.read_text(errors="replace"))
        for path in _ancestors(root, name, "pubspec.yaml")
    )


def _selector(text: str, offset: int) -> str:
    """The selector of the style rule that holds `offset`, or an empty string outside a rule."""
    opened = text.rfind("{", 0, offset)
    if opened <= text.rfind("}", 0, offset):
        return ""
    start = max(text.rfind("}", 0, opened), text.rfind(";", 0, opened))
    return text[start + 1 : opened]


def _tag_start(rows: list[str], i: int) -> int:
    """The line that opens the markup tag holding line `i`, or `i` when no open tag is near."""
    for j in range(i, max(-1, i - TAG_REACH), -1):
        row = rows[j].strip()
        if j < i and row.endswith(">") and not row.endswith("=>"):
            return i
        if row.startswith("<") and not row.startswith("</"):
            return j
    return i


def _block_end(rows: list[str], start: int) -> int:
    """The last line of the block that line `start` opens; a closing bracket at its indent still belongs to it."""
    end = start
    for j in range(start + 1, len(rows)):
        row = rows[j].strip()
        if row and _indent(rows[j]) <= _indent(rows[start]) and row[0] not in ">)]}/":
            break
        end = j
    return end


def _scroll_findings(
    name: str, lines: list[tuple[int, str]], text: str | None
) -> list[str]:
    found: list[str] = []
    style = name.endswith(STYLE_SUFFIXES)
    rows = text.splitlines() if text is not None else []
    starts = (
        [0, *(i + 1 for i, c in enumerate(text) if c == "\n")]
        if style and text is not None
        else []
    )
    for number, line in lines:
        for pattern, step in ((TOUCH_NONE, TOUCH_STEP), (SMOOTH, SMOOTH_STEP)):
            if not (hit := pattern.search(line)):
                continue
            context = line
            if style and text is not None and number <= len(starts):
                context = _selector(text, starts[number - 1] + hit.start())
            elif name.endswith(MARKUP_SUFFIXES) and number <= len(rows):
                context = "\n".join(rows[_tag_start(rows, number - 1) : number])
            drag_text = context if style else (text or line)
            if pattern is SMOOTH and not (
                DRAG_WORD.search(drag_text) or REORDER.search(drag_text)
            ):
                continue
            words = _words(context)
            if words & LIST_WORDS and not words & HANDLE_WORDS:
                found.append(f"{name}:{number}: {step}")
    return found


def _web_drag(text: str) -> bool:
    return all(
        pattern.search(text) for pattern in (COORDINATES, POSITION, DRAG_WORD, REORDER)
    )


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _hook_refs(text: str) -> re.Pattern[str] | None:
    """The `ref={…}` of an element that a drag hook made draggable, by the ref names the hook hands back."""
    names = {
        part.split(":")[-1].strip()
        for found in HOOK_REFS.finditer(text)
        for part in found[1].split(",")
        if part.split(":")[0].strip().lower().endswith("ref")
    }
    names.update(ELEMENT_REF.findall(text))
    names.update(
        f"{found}.{member}"
        for found in HOOK_OBJECT.findall(text)
        for member in ("setNodeRef", "ref")
    )
    if not names:
        return None
    return re.compile(rf"\sref=\{{(?:{'|'.join(map(re.escape, sorted(names)))})\}}")


def _item_regions(name: str, rows: list[str]) -> list[tuple[int, int]]:
    """The first and last line numbers of each draggable item; indentation marks where an item ends."""
    if name.endswith(".dart"):
        starts = [i for i, row in enumerate(rows) if FLUTTER_ITEM.search(row)]
    elif name.endswith(MARKUP_SUFFIXES):
        refs = _hook_refs("\n".join(rows))
        starts = [
            _tag_start(rows, i)
            for i, row in enumerate(rows)
            if WEB_ITEM.search(row) or (refs and refs.search(row))
        ]
    else:
        return []
    return [(start + 1, _block_end(rows, start) + 1) for start in starts]


def _field_findings(name: str, numbers: set[int], text: str) -> list[str]:
    rows = text.splitlines()
    dart = name.endswith(".dart")
    field = FLUTTER_FIELD if dart else WEB_FIELD
    found = set()
    for first, last in _item_regions(name, rows):
        lines = set(range(first, last + 1))
        if dart:
            lines -= {
                m
                for n in range(first, last + 1)
                if rows[n - 1].lstrip().startswith(("header:", "footer:"))
                for m in range(n, _block_end(rows, n - 1) + 2)
            }
        fields = [n for n in sorted(lines) if field.search(rows[n - 1])]
        if fields and (numbers & lines):
            found.update(fields)
    return [f"{name}:{n}: {FIELD_STEP}" for n in sorted(found)]


def _flutter_reorder(text: str) -> bool:
    code = "\n".join(row for row in text.splitlines() if not COMMENT_LINE.match(row))
    return ".removeAt(" in code and ".insert(" in code and not SDK_REORDER.search(code)


def _spinner(part: str) -> bool:
    words = set(ANIMATION_WORD.findall(part))
    return "infinite" in words and bool(words & SPINNER_NAMES)


def _animations(value: str) -> list[str]:
    """The animations of one `animation:` value, split at commas outside brackets, empty parts left out."""
    cuts, depth = [-1], 0
    for i, char in enumerate(value):
        depth += (char == "(") - (char == ")")
        if char == "," and depth == 0:
            cuts.append(i)
    cuts.append(len(value))
    parts = (value[a + 1 : b] for a, b in pairwise(cuts))
    return [part for part in parts if part.strip(" '\"`")]


def _without_spinners(line: str) -> str:
    """The line without the `@keyframes` of a loading spinner, or an `animation:` value whose every animation is a looping spinner."""
    before, mark, after = line.partition("@keyframes")
    head = after.split("{", 1)[0]
    name = head.strip()
    parts = name.split("-")
    if mark and (
        name in SPINNER_FRAMES
        or (
            any(part in SPINNER_FRAMES for part in parts)
            and any(part in LOADING_WORDS for part in parts)
        )
    ):
        line = before + after.removeprefix(head)
    found = SHORTHAND.search(line)
    if found and all(map(_spinner, _animations(found[1]))):
        return line[: found.start()] + line[found.end() :]
    return line


def _variable_timed(line: str) -> bool:
    """Whether an `animation` or animation-duration value on the line takes its time from a CSS variable. It reads text, so a Stop check that loads this module builds no extra pattern, and a custom property such as `--toast-animation` is not an animation."""
    if "var(" not in line:
        return False
    for key in TIMED_KEYS:
        at = line.find(key)
        while at >= 0:
            before = line[:at].removesuffix("-webkit-")[-1:]
            value = line[at + len(key) :].lstrip()
            if value.startswith(":") and not (
                before and (before.isalnum() or before in "-_")
            ):
                value = value[1:].lstrip()
                if value[:1] in QUOTES:
                    value = value[1:].split(value[0], 1)[0]
                elif key == "animationDuration":
                    value = value.split(",", 1)[0]
                value = value.split(";", 1)[0].split("{", 1)[0].split("}", 1)[0]
                if "var(--" in value.replace(" ", ""):
                    return True
            at = line.find(key, at + 1)
    return False


def motion_files(changes: Iterable[tuple[str, str | None]]) -> list[str]:
    """The files whose patch adds a drag, swipe or animation line, tests and comments left out."""
    moving = []
    for name, patch in changes:
        if (
            patch is None
            or not name.endswith(UI_SOURCE)
            or is_test_path(PurePosixPath(name))
        ):
            continue
        added = [
            _without_spinners(line[1:])
            for line in patch.splitlines()
            if line.startswith("+")
            and not line.startswith("+++")
            and not COMMENT_LINE.match(line[1:])
        ]
        dragged = any(DRAG_WORD.search(line) for line in added)
        patterns = FLUTTER_MOTION if name.endswith(".dart") else MOTION_LINES
        if any(
            any(pattern.search(line) for pattern in patterns)
            or _variable_timed(line)
            or (
                (dragged or TOUCH_MOVE.search(line))
                and MOVE_HANDLER.search(line)
                and "removeEventListener" not in line
            )
            for line in added
        ):
            moving.append(name)
    return moving


def drag_findings(
    root: Path, candidates: dict[str, list[tuple[int, str]]]
) -> list[str]:
    """Findings for the added lines that a drag mark picked, in UI source outside tests."""
    found: list[str] = []
    for name, all_lines in candidates.items():
        if name.startswith(UNOWNED) or is_test_path(PurePosixPath(name)):
            continue
        lines = [(n, t) for n, t in all_lines if not COMMENT_LINE.match(t)]
        path = root / name
        text = path.read_text(errors="replace") if path.is_file() else None
        found += _scroll_findings(name, lines, text)
        if text is None:
            continue
        found += _field_findings(name, {n for n, _ in lines}, text)
        if "KeyboardSensor" not in text:
            found += [
                f"{name}:{n}: {KEYBOARD_STEP}" for n, t in lines if "useSensors(" in t
            ]
        if name.endswith(WEB_SUFFIXES):
            moves = [
                n
                for n, t in lines
                if MOVE_HANDLER.search(t) and "removeEventListener" not in t
            ]
            if moves and _web_drag(text) and not _has_web_library(root, name):
                found += [f"{name}:{n}: {WEB_STEP}" for n in moves]
        elif name.endswith(".dart"):
            drags = [n for n, t in lines if FLUTTER_DRAG.search(t)]
            if (
                drags
                and _flutter_reorder(text)
                and not _has_flutter_package(root, name)
            ):
                found += [f"{name}:{n}: {FLUTTER_STEP}" for n in drags]
    if not found:
        return found
    from generated_marks import generated_sources

    skipped = generated_sources(root, sorted({item.split(":", 1)[0] for item in found}))
    return [item for item in found if item.split(":", 1)[0] not in skipped]
