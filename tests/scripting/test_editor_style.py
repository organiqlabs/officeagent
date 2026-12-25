# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Editor stylesheet contrast and validity regressions."""

from __future__ import annotations

import re
from pathlib import Path

STYLE = (
    Path(__file__).resolve().parents[2]
    / "plugin/contrib/scripting/assets/editor/style.css"
)


def _block(css: str, selector: str) -> str:
    match = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match is not None, selector
    return match.group(1)


def _hex(block: str, prop: str) -> str:
    match = re.search(re.escape(prop) + r"\s*:\s*(#[0-9a-fA-F]{3,8})\b", block)
    assert match is not None, prop
    value = match.group(1).lower()
    if len(value) == 4:  # #rgb
        value = "#" + "".join(ch * 2 for ch in value[1:])
    return value[:7]


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(fg: str, bg: str) -> float:
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_dark_delete_script_button_text_meets_aa_contrast():
    css = STYLE.read_text(encoding="utf-8")
    block = _block(css, "body.dark #btn-delete-script")
    # 12px/500 text is normal text, so WCAG AA requires 4.5:1.
    assert contrast_ratio(_hex(block, "color"), _hex(block, "background-color")) >= 4.5
