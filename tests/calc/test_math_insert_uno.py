# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Calc Math OLE shapes: insert anchored to a cell, then get/list/update in place."""

from __future__ import annotations

from typing import Any

from com.sun.star.awt import Point, Size

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import execute_calc_tool, mark_windows_math_ole_doc, with_native_doc
from tests.draw.draw_tool_helpers import settled_shape


@native_test
@with_native_doc("calc")
def test_math_cell_insert_get_list_update_uno(ctx: Any, doc: Any) -> None:
    sheet = doc.Sheets.getByIndex(0)
    sheet_name = sheet.getName()
    page = sheet.DrawPage

    inserted = execute_calc_tool(doc, ctx, "math_cell_insert", {"formula": r"\frac{1}{2}", "cell": "B5"})
    assert inserted["status"] == "ok", inserted
    assert inserted["sheet"] == sheet_name and inserted["cell"] == "B5", inserted
    name = inserted["name"]
    assert name, inserted

    shape = settled_shape(page, inserted["index"])
    assert "frac" in str(shape.Model.Formula or ""), shape.Model.Formula
    anchor = shape.getPropertyValue("Anchor")
    assert anchor is not None and "B$5" in str(anchor.AbsoluteName), anchor.AbsoluteName

    got = execute_calc_tool(doc, ctx, "math_cell_get", {"shape": name})
    assert got["status"] == "ok" and got["name"] == name and got["index"] == inserted["index"], got
    assert got["sheet"] == sheet_name and "B$5" in got["cell"], got
    assert "frac" in got["starmath"], got
    assert got["latex"] and "frac" in got["latex"], got
    assert got["width"] > 0 and got["height"] > 0, got

    by_index = execute_calc_tool(doc, ctx, "math_cell_get", {"shape": got["index"]})
    assert by_index["name"] == name, by_index

    listed = execute_calc_tool(doc, ctx, "math_cell_list", {})
    assert listed["status"] == "ok" and listed["count"] == 1 and listed["formulas"][0]["name"] == name, listed

    rect = doc.createInstance("com.sun.star.drawing.RectangleShape")
    rect.setPosition(Point(9000, 1500))
    rect.setSize(Size(2000, 1000))
    rect.setPropertyValue("Name", "PlainRect")
    page.add(rect)

    refused = execute_calc_tool(doc, ctx, "math_cell_get", {"shape": "PlainRect"})
    assert refused["status"] == "error" and refused["code"] == "NOT_MATH_SHAPE", refused

    bad_update = execute_calc_tool(doc, ctx, "math_cell_update", {"shape": "PlainRect", "formula": "x+1"})
    assert bad_update["status"] == "error" and bad_update["code"] == "NOT_MATH_SHAPE", bad_update

    old_height = got["height"]
    updated = execute_calc_tool(doc, ctx, "math_cell_update", {"shape": name, "formula": r"\frac{a}{\frac{b}{\frac{c}{d}}}"})
    assert updated["status"] == "ok", updated
    assert "frac" in updated["starmath"], updated
    assert updated["height"] > old_height, (old_height, updated)
    assert "B$5" in updated["cell"], updated

    second = execute_calc_tool(doc, ctx, "math_cell_insert", {"formula": "x + 1", "cell": "A1", "sheet": sheet_name})
    assert second["status"] == "ok" and second["name"] != name, second

    listed = execute_calc_tool(doc, ctx, "math_cell_list", {"sheet": sheet_name})
    assert listed["count"] == 2, listed

    mark_windows_math_ole_doc(doc)
    shape = None
    rect = None


@native_test
@with_native_doc("calc")
def test_math_cell_insert_bad_cell_inserts_nothing_uno(ctx: Any, doc: Any) -> None:
    sheet = doc.Sheets.getByIndex(0)
    res = execute_calc_tool(doc, ctx, "math_cell_insert", {"formula": "x+1", "cell": "1B5"})
    assert res["status"] == "error", res
    assert sheet.DrawPage.getCount() == 0


@native_test
@with_native_doc("calc")
def test_calc_math_starmath_insert_update_uno(ctx: Any, doc: Any) -> None:
    """Raw StarMath inserts and updates a Calc Math shape without conversion."""
    sheet = doc.Sheets.getByIndex(0)
    inserted = execute_calc_tool(doc, ctx, "math_cell_insert", {"formula_type": "starmath", "formula": "{ frac { 1 } { 2 } }", "cell": "C3"})
    assert inserted["status"] == "ok", inserted

    got = execute_calc_tool(doc, ctx, "math_cell_get", {"shape": inserted["name"]})
    assert got["status"] == "ok" and "frac" in got["starmath"], got

    updated = execute_calc_tool(doc, ctx, "math_cell_update", {"shape": inserted["name"], "formula_type": "starmath", "formula": "x + y"})
    assert updated["status"] == "ok" and "x" in updated["starmath"], updated
    assert "B$5" not in updated["cell"] and "C$3" in updated["cell"], updated

    mark_windows_math_ole_doc(doc)
