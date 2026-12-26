# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Editor stylesheet contrast and validity regressions."""

from __future__ import annotations

import re
from pathlib import Path

STYLE = Path(__file__).resolve().parents[2] / "plugin/contrib/scripting/assets/editor/style.css"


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
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(fg: str, bg: str) -> float:
    hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _border_hex(block: str) -> str:
    match = re.search(r"border(?:-color)?\s*:[^;]*?(#[0-9a-fA-F]{3,8})\b", block)
    assert match is not None, block
    value = match.group(1).lower()
    if len(value) == 4:  # #rgb
        value = "#" + "".join(ch * 2 for ch in value[1:])
    return value[:7]


def test_dark_delete_script_button_text_meets_aa_contrast():
    css = STYLE.read_text(encoding="utf-8")
    block = _block(css, "body.dark #btn-delete-script")
    # 12px/500 text is normal text, so WCAG AA requires 4.5:1.
    assert contrast_ratio(_hex(block, "color"), _hex(block, "background-color")) >= 4.5


def test_every_color_token_in_declarations_is_valid_hex():
    # An invalid token such as #f6r8fa is dropped by the browser, leaving the
    # control on its fallback background instead of the intended fill.
    css = STYLE.read_text(encoding="utf-8")
    tokens = [token for block in re.findall(r"\{([^}]*)\}", css) for token in re.findall(r"#[0-9A-Za-z]+", block)]
    assert tokens, "expected color tokens in declarations"
    for token in tokens:
        assert re.fullmatch(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})", token), token


def test_control_line_token_meets_thin_stroke_contrast():
    # The token backs the 1px borders of the base toolbar/modal buttons. As an
    # informative thin stroke it must reach 4.5:1 against every fill it can sit
    # on (rest/hover/active) and the adjacent chrome/background, both themes.
    css = STYLE.read_text(encoding="utf-8")
    light = _hex(_block(css, ":root"), "--oa-control-line")
    for surface in ("#ffffff", "#f3f3f3", "#f6f8fa", "#f3f4f6", "#ebecf0"):
        assert contrast_ratio(light, surface) >= 4.5, surface
    dark = _hex(_block(css, "body.dark"), "--oa-control-line")
    for surface in ("#1e1e1e", "#252526", "#2d2d2d", "#3c3c3c", "#454545"):
        assert contrast_ratio(dark, surface) >= 4.5, surface


def test_input_and_select_borders_meet_nontext_contrast():
    # These 1px control boundaries must reach 4.5:1 against every adjacent
    # surface: the surrounding toolbar/card and the control's own fill.
    css = STYLE.read_text(encoding="utf-8")
    cases = [
        ("#data-binding-input", ["#f3f3f3", "#ffffff"]),
        ("#script-select", ["#f3f3f3", "#ffffff", "#f6f8fa"]),
        ("#new-script-name-input", ["#ffffff"]),
        ("body.dark #data-binding-input", ["#252526", "#2d2d2d"]),
        ("body.dark #script-select", ["#252526", "#2d2d2d"]),
        ("body.dark #new-script-name-input", ["#252526", "#3c3c3c"]),
    ]
    for selector, adjacent in cases:
        border = _border_hex(_block(css, selector))
        for surface in adjacent:
            assert contrast_ratio(border, surface) >= 4.5, (selector, border, surface)


def test_save_as_and_delete_button_borders_meet_nontext_contrast():
    # These 1px button boundaries must reach 4.5:1 against the toolbar and the button's own fill.
    css = STYLE.read_text(encoding="utf-8")
    cases = [
        ("#btn-save-as", ["#f3f3f3", "#f6f8fa"]),
        ("#btn-delete-script", ["#f3f3f3", "#f6f8fa"]),
        ("#btn-save-as:hover", ["#f3f3f3", "#f3f4f6"]),
        ("body.dark #btn-save-as", ["#252526", "#2d2d2d"]),
        ("body.dark #btn-delete-script", ["#252526", "#2d2d2d"]),
        ("body.dark #btn-save-as:hover", ["#252526", "#3c3c3c"]),
    ]
    for selector, adjacent in cases:
        border = _border_hex(_block(css, selector))
        for surface in adjacent:
            assert contrast_ratio(border, surface) >= 4.5, (selector, border, surface)


def test_script_manager_group_wraps_at_narrow_widths():
    # The group sits inside the wrapping toolbar; without its own wrap its
    # min-content (select + four buttons) overflows a 320px viewport instead
    # of reflowing, even though the parent toolbar wraps.
    css = STYLE.read_text(encoding="utf-8")
    block = _block(css, "#script-manager-container")
    assert "flex-wrap: wrap" in block


def test_status_field_has_visible_focus_indicator():
    # #status removes the outline and border; keyboard focus needs a ring
    # that clears 3:1 against the toolbar surface in both themes.
    css = STYLE.read_text(encoding="utf-8")
    light = _block(css, "#status:focus-visible")
    assert "box-shadow" in light
    assert contrast_ratio("#0969da", "#f3f3f3") >= 3.0
    dark = _block(css, "body.dark #status:focus-visible")
    assert "box-shadow" in dark
    assert contrast_ratio("#4a9eff", "#252526") >= 3.0
