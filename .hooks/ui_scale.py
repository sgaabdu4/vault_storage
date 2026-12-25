"""The DESIGN.md spacing and rounded scale in px, which a browser capture judges the page against."""

import re
from pathlib import Path

CSS_LENGTH = re.compile(r"(?<![\w.#-])(\d*\.?\d+)(px|rem|em|pt)\b")
PX_PER_UNIT = {"px": 1.0, "rem": 16.0, "em": 16.0, "pt": 4 / 3}
DESIGN_NAME = "DESIGN.md"
MIN_SCALE_STEPS = 4
FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


def length_px(value: str) -> float | None:
    hit = CSS_LENGTH.fullmatch(value.strip().strip("\"'"))
    if hit:
        return float(hit[1]) * PX_PER_UNIT[hit[2]]
    try:
        return float(value)
    except ValueError:
        return None


def leaf_values(value: object) -> list[object]:
    """The values of a component property; a per-side map such as `padding: {x: 8px}` gives each side."""
    if isinstance(value, dict):
        return [leaf for member in value.values() for leaf in leaf_values(member)]
    return [] if value is None else [value]


def scale_lengths(group: object) -> set[float]:
    """Every length of a scale group, breakpoint sub-maps flattened; a unitless number is no scale value."""
    if isinstance(group, dict):
        return set().union(*(scale_lengths(member) for member in group.values()))
    length = length_px(str(group))
    return set() if length is None else {length}


def spacing_steps(group: object) -> dict[str, list[float]]:
    """The page spacing scale: px steps, em steps that each element reads at its own font size, and a declared `unit` whose every whole multiple is a step. With no unit, fewer than MIN_SCALE_STEPS lengths are one-off sizes, not a scale, so no space is judged."""
    members = group if isinstance(group, dict) else {}
    unit = length_px(str(members["unit"])) if "unit" in members else None
    px: set[float] = set()
    em: set[float] = set()
    for leaf in leaf_values({k: v for k, v in members.items() if k != "unit"}):
        text = str(leaf).strip().strip("\"'")
        hit = CSS_LENGTH.fullmatch(text)
        if hit and hit[2] == "em":
            em.add(float(hit[1]))
        elif (length := length_px(text)) is not None:
            px.add(length)
    if not unit and len(px) + len(em) < MIN_SCALE_STEPS:
        px, em = set(), set()
    return {
        "spacing": sorted(px | ({unit} if unit else set())),
        "spacing_em": sorted(em),
        "spacing_unit": [unit] if unit else [],
    }


def design_scale(root: Path) -> dict[str, list[float]]:
    """The spacing and rounded lengths of the DESIGN.md front matter in px, for the page rules, and the movement that the owner approved; a missing or empty group gives an empty list."""
    import yaml

    from ui_motion import approved_motion

    front = None
    try:
        front = FRONT_MATTER.match((root / DESIGN_NAME).read_text())
        data = yaml.safe_load(front[1]) if front else None
    except (OSError, yaml.YAMLError) as error:
        if front and "approved-motion" in front[1]:
            raise ValueError(
                f"DESIGN.md approved-motion is not readable, because the front matter is not valid YAML: {error}"
            ) from error
        data = None
    values = data if isinstance(data, dict) else {}
    spacing = values.get("spacing")
    layout = values.get("layout")
    block = length_px(str(spacing.get("block"))) if isinstance(spacing, dict) else None
    measure = layout.get("measure") if isinstance(layout, dict) else None
    return {
        "rounded": sorted(scale_lengths(values.get("rounded"))),
        **spacing_steps(spacing),
        "block": [block] if block else [],
        "measure": [float(measure)] if isinstance(measure, int) and measure > 0 else [],
        **approved_motion(values.get("approved-motion", {"animations": {}})),
    }
