"""The `parts` command: the library parts and templates that fit a job in plain words, best first, with no network and no model."""

import re
from dataclasses import dataclass
from pathlib import Path

from plan_features import words
from ui_atomic import part_layer, part_variants
from ui_library import (
    CONTROL_ROLES,
    INDEX_NAME,
    LAYOUT_ROLES,
    component_files,
    library_entry,
    parts_by_language,
    read_index,
    read_index_layers,
    row_value,
)
from ui_whole import inside, owned_texts

MOST = 8
FIXED, LAST_WORD, IN_NAME, IN_USE, IN_VARIANT = 30, 20, 3, 2, 1
SMALL_WORDS = re.compile(
    r"a|an|and|any|are|as|at|be|before|by|can|each|for|from|has|have|i|if|in|is|it|its|my|of"
    r"|on|one|or|our|so|some|that|the|their|them|then|there|they|this|to|we|when|with|you|your"
)
ENDINGS = (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""))
JOBS: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    (
        "confirm confirmation delete remove discard erase destroy",
        CONTROL_ROLES["destructive confirm"],
        ("Dialog", "Modal"),
    ),
    ("password", CONTROL_ROLES["password field"], ("Field", "Input")),
    ("search find filter", CONTROL_ROLES["search field"], ("Search",)),
    ("empty nothing none", CONTROL_ROLES["empty state"], ("Empty",)),
    (
        "error fail failure wrong invalid",
        CONTROL_ROLES["error message"],
        ("Error", "Alert", "Banner"),
    ),
    (
        "dialog popup pop modal window overlay",
        LAYOUT_ROLES["detail dialog"],
        ("Dialog", "Modal", "Sheet", "Drawer"),
    ),
    ("list row", LAYOUT_ROLES["list card"], ("List", "Table")),
    ("table column compare", (), ("Table",)),
    ("form", LAYOUT_ROLES["form card"], ("Form",)),
    ("panel aside", LAYOUT_ROLES["list with side panel"], ("Panel",)),
    ("page screen", LAYOUT_ROLES["page frame"], ()),
    ("button press click tap submit save send", (), ("Button",)),
    (
        "type enter write input",
        (),
        ("TextField", "TextInput", "Input", "Field", "Textarea"),
    ),
    (
        "choose choice pick select option",
        (),
        ("Select", "Combobox", "RadioGroup", "Dropdown", "Picker"),
    ),
    ("toggle switch enable disable", (), ("Switch", "Toggle", "Checkbox")),
    ("date day calendar", (), ("DatePicker", "DateField", "Calendar")),
    ("load wait busy progress", (), ("Spinner", "Skeleton", "Loader", "Progress")),
    ("notify notification success warn", (), ("Toast", "Snackbar", "Alert", "Banner")),
    ("upload attach file", (), ("Dropzone", "Uploader", "Upload")),
    ("menu navigate navigation tab", (), ("Menu", "Tabs", "Navigation", "Sidebar")),
    ("image photo picture", (), ("Image", "Avatar", "Thumbnail")),
    ("status tag label", (), ("Badge", "Tag", "Chip")),
    ("help hint explain", (), ("Tooltip", "Popover", "Hint")),
)


@dataclass(frozen=True)
class Part:
    name: str
    files: tuple[str, ...]
    layer: str
    use: str
    variants: tuple[str, ...]


def stem(word: str) -> str:
    """A word with no ending, so that `deletes`, `deleted` and `deleting` are one word."""
    for end, kept in ENDINGS:
        if (
            word.endswith(end)
            and len(word) - len(end) > 2
            and not (end == "s" and word.endswith("ss"))
        ):
            word = word.removesuffix(end) + kept
            break
    if word[-1:] == word[-2:-1] and word[-1:] not in "sl":
        word = word[:-1]
    return word.removesuffix("e")


def stems(text: str) -> set[str]:
    return {
        stem(word) for word in words(text).split() if not SMALL_WORDS.fullmatch(word)
    }


def points(part: Part, job: set[str]) -> int:
    """How well a part fits the words of a job; 0 is no fit."""
    tied = [
        FIXED if part.name.endswith(fixed) else LAST_WORD - place
        for told, fixed, last in JOBS
        if job & stems(told)
        for place, word in enumerate((*fixed, *last))
        if part.name.endswith(word)
    ]
    return (
        max(tied, default=0)
        + IN_NAME * len(job & stems(part.name))
        + IN_USE * len(job & stems(part.use))
        + IN_VARIANT * len(job & stems(" ".join(part.variants)))
    )


def library_of(texts: dict[str, str], library: list[str]) -> list[Part]:
    """Each part of the library, read from the code; only the use line and a moved layer come from the list."""
    index = texts.get(INDEX_NAME, "")
    uses, layers = read_index(index), read_index_layers(index)
    held = {name: text for name, text in texts.items() if inside(name, library)}
    found = []
    for (_, part), files in component_files(parts_by_language(held)).items():
        name = files[0]
        entry = library_entry(name, library) or ""
        found.append(
            Part(
                part,
                tuple(files),
                row_value(layers.get(entry, {}), part, name)
                or part_layer(name, part, held[name]),
                row_value(uses.get(entry, {}), part, name),
                tuple(part_variants(held[name])),
            )
        )
    return found


def told(parts: list[Part]) -> list[str]:
    lines: list[str] = []
    for number, part in enumerate(parts[:MOST], 1):
        use = part.use or f"no use line in {INDEX_NAME}"
        variants = f". Variants: {', '.join(part.variants)}" if part.variants else ""
        lines += [
            f"{number}. {part.name} ({part.layer}) — {use}",
            f"   File: {', '.join(part.files)}{variants}",
        ]
    if (left := len(parts) - MOST) > 0:
        lines.append(f"{left} more not shown. Read {INDEX_NAME}.")
    return lines


def parts_text(texts: dict[str, str], library: list[str], job: str) -> tuple[str, int]:
    """The output of the command and its exit code."""
    if not library:
        return "No shared library: hard-eng.gates.json has no `ui_library`.", 1
    every = library_of(texts, library)
    if not every:
        return "No part found in the files of `ui_library`.", 1
    asked = stems(job)
    ranked = sorted(every, key=lambda part: (-points(part, asked), part.name))
    fit = [p for p in ranked if p.layer != "template" and points(p, asked)]
    templates = [part for part in ranked if part.layer == "template"]
    lines = (
        [f'Parts for "{job}", best first:', *told(fit)]
        if fit
        else [f'No part fits the words "{job}". Read {INDEX_NAME} for each part.']
    )
    lines += (
        ["Templates, best first:", *told(templates)]
        if templates
        else ["No template in the library."]
    )
    return "\n".join(lines), 0


def parts_command(root: Path, job: str) -> int:
    from shipping import load_policy
    from whole_project import text_files

    policy = load_policy(root, required=False)
    library = policy["ui_library"] if policy else []
    texts = owned_texts(root, text_files(root)) if library else {}
    text, code = parts_text(texts, library, " ".join(job.split()))
    print(text)
    return code
