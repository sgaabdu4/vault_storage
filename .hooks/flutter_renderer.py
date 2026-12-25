"""HE-UI-SOURCE: a Flutter platform setting that turns the Impeller renderer off."""

import re
from collections.abc import Iterable
from pathlib import Path

XML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
C_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)
OPT_OUTS = (
    re.compile(
        r"<meta-data\b"
        r"""(?=[^>]*?(?P<at>android:name\s*=\s*["']io\.flutter\.embedding\.android\.EnableImpeller["']))"""
        r"""(?=[^>]*?android:value\s*=\s*["']false["'])"""
    ),
    re.compile(r"(?P<at><key>\s*FLTEnableImpeller\s*</key>)\s*<false\s*/>"),
    re.compile(
        r"(?P<at>fl_dart_project_set_enable_impeller)\s*\((?:[^,()]|\([^()]*\))+,\s*(?:FALSE|false|0)\s*\)"
    ),
    re.compile(
        r"(?P<at>set_impeller_switch)\s*\(\s*(?:flutter\s*::\s*)?ImpellerSwitch\s*::\s*Disabled\s*\)"
    ),
)


def blank(hit: re.Match[str]) -> str:
    return "\n" * hit[0].count("\n")


def impeller_findings(root: Path, names: Iterable[str]) -> list[str]:
    """Each opt-out in the head text of these changed platform files, outside comments, by line."""
    found: list[str] = []
    for name in names:
        try:
            text = (root / name).read_text(errors="replace")
        except OSError:
            continue
        if "mpeller" not in text:
            continue
        comment = XML_COMMENT if name.endswith((".xml", ".plist")) else C_COMMENT
        code = comment.sub(blank, text)
        found += [
            f"{name}:{code.count(chr(10), 0, hit.start('at')) + 1}: turns the Impeller renderer off"
            for pattern in OPT_OUTS
            for hit in pattern.finditer(code)
        ]
    return found


def impeller_check(root: Path, names: Iterable[str]) -> None:
    if found := impeller_findings(root, names):
        raise ValueError(
            "HE-UI-SOURCE: A Flutter app keeps the Impeller renderer on; "
            "remove the opt-out. " + "; ".join(found)
        )
