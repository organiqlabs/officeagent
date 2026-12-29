# WriterAgent — Draw math_insert sizes the OLE from the formula, not text length.
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json

from com.sun.star.awt import Point, Size

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import settled_shape


@native_test
@with_native_doc("draw")
def test_insert_math_sizes_from_visual_area(ctx, doc):
    """A stacked fraction must use the OLE visual area, not the length box.

    ``getEmbeddedObject()`` is absent on Draw ``OLE2Shape``, so the old
    helper always returned None and ``math_insert`` used ``heuristic_size_hmm``.
    """
    from plugin.writer.math.math_mml_convert import heuristic_size_hmm, try_ole_shape_content_size_hmm
    from plugin.app import get_tools
    from plugin.framework.tool import ToolContext
    from plugin.tests.testing_utils import mark_windows_math_ole_doc

    formula = r"\frac{a}{\frac{b}{\frac{c}{d}}}"
    tctx = ToolContext(doc, ctx, "draw", get_tools().services, "test", active_page_index=0)
    res = get_tools().execute("math_insert", tctx, formula_type="latex", formula=formula, page=0, x=1500, y=1500)
    data = res if isinstance(res, dict) else json.loads(res)
    assert data.get("status") == "ok", data

    shape = settled_shape(doc.getDrawPages().getByIndex(0), data["index"])
    measured = try_ole_shape_content_size_hmm(shape)
    size = shape.getSize()
    starmath = str(shape.Model.Formula or "")
    heuristic = heuristic_size_hmm(starmath or formula)
    # Drop the OLE proxy before the document closes (Windows soffice abort).
    mark_windows_math_ole_doc(doc)
    shape = None

    detail = "size=%sx%s measured=%s heuristic=%s" % (size.Width, size.Height, measured, heuristic)
    assert measured is not None, detail
    # Width may be raised to the minimum box; height must follow the formula.
    assert size.Height == max(400, min(80_000, measured[1])), detail
    assert size.Width == max(500, min(120_000, measured[0])), detail
    # Length heuristic is wide and short; a stacked fraction is the opposite.
    assert size.Height > heuristic[1], detail
    assert size.Width < heuristic[0], detail


@native_test
@with_native_doc("draw")
def test_insert_math_names_shape(ctx, doc):
    from plugin.app import get_tools
    from plugin.framework.tool import ToolContext
    from plugin.tests.testing_utils import mark_windows_math_ole_doc

    tctx = ToolContext(doc, ctx, "draw", get_tools().services, "test", active_page_index=0)
    page = doc.getDrawPages().getByIndex(0)
    res1 = get_tools().execute("math_insert", tctx, formula_type="latex", formula="x + 1", page=0, x=1500, y=1500)
    data1 = res1 if isinstance(res1, dict) else json.loads(res1)
    assert data1.get("status") == "ok", f"insert first math formula: {data1!r}"
    # Keep shape1 alive across the second insert (ensure_shape_name scans the page).
    shape1 = settled_shape(page, data1["index"])

    res2 = get_tools().execute("math_insert", tctx, formula_type="latex", formula="y + 2", page=0, x=4500, y=1500)
    data2 = res2 if isinstance(res2, dict) else json.loads(res2)
    assert data2.get("status") == "ok", f"insert second math formula: {data2!r}"
    shape2 = settled_shape(page, data2["index"])

    name1 = data1.get("name", "")
    name2 = data2.get("name", "")
    actual1 = shape1.Name
    actual2 = shape2.Name

    mark_windows_math_ole_doc(doc)
    shape1 = None
    shape2 = None
    page = None

    assert name1 and name2 and name1 != name2, f"math shape names: data1={data1!r} data2={data2!r}"
    assert actual1 == name1, f"first math shape name: actual={actual1!r} expected={name1!r}"
    assert actual2 == name2, f"second math shape name: actual={actual2!r} expected={name2!r}"


@native_test
@with_native_doc("draw", reuse=False)
def test_math_shape_get_and_list_uno(ctx, doc):
    from plugin.app import get_tools
    from plugin.framework.tool import ToolContext
    from plugin.tests.testing_utils import mark_windows_math_ole_doc

    tctx = ToolContext(doc, ctx, "draw", get_tools().services, "test", active_page_index=0)
    res = get_tools().execute("math_insert", tctx, formula_type="latex", formula="E = mc^2", page=0, x=1500, y=1500)
    data = res if isinstance(res, dict) else json.loads(res)
    assert data.get("status") == "ok", data
    page = doc.getDrawPages().getByIndex(0)
    rect = doc.createInstance("com.sun.star.drawing.RectangleShape")
    rect.setPosition(Point(9000, 1500))
    rect.setSize(Size(2000, 1000))
    rect.setPropertyValue("Name", "PlainRect")
    page.add(rect)

    got = get_tools().execute("math_shape_get", tctx, shape=data["name"], page=0)
    got = got if isinstance(got, dict) else json.loads(got)
    assert got["status"] == "ok", got
    assert got["name"] == data["name"] and got["x"] == 1500 and got["width"] > 0, got
    assert got["starmath"] and "mc" not in got["starmath"] or "E" in got["starmath"], got
    assert got["latex"] and "E" in got["latex"], got

    by_index = get_tools().execute("math_shape_get", tctx, shape=got["index"], page=0)
    by_index = by_index if isinstance(by_index, dict) else json.loads(by_index)
    assert by_index["name"] == data["name"], by_index

    listed = get_tools().execute("math_shape_list", tctx, page=0)
    listed = listed if isinstance(listed, dict) else json.loads(listed)
    assert listed["count"] == 1 and listed["formulas"][0]["name"] == data["name"], listed

    refused = get_tools().execute("math_shape_get", tctx, shape="PlainRect", page=0)
    refused = refused if isinstance(refused, dict) else json.loads(refused)
    assert refused["status"] == "error" and refused["code"] == "NOT_MATH_SHAPE", refused

    old_height = got["height"]
    updated = get_tools().execute("math_shape_update", tctx, shape=data["name"], page=0, formula_type="latex", formula=r"\frac{a}{\frac{b}{\frac{c}{d}}}")
    updated = updated if isinstance(updated, dict) else json.loads(updated)
    assert updated["status"] == "ok", updated
    assert "frac" in updated["starmath"], updated
    assert updated["height"] > old_height, (old_height, updated)

    bad_update = get_tools().execute("math_shape_update", tctx, shape="PlainRect", page=0, formula="x+1")
    bad_update = bad_update if isinstance(bad_update, dict) else json.loads(bad_update)
    assert bad_update["status"] == "error" and bad_update["code"] == "NOT_MATH_SHAPE", bad_update

    mark_windows_math_ole_doc(doc)


@native_test
@with_native_doc("draw")
def test_insert_math_starmath_uno(ctx, doc):
    """Raw StarMath inserts and updates without LaTeX/MathML conversion."""
    from plugin.app import get_tools
    from plugin.framework.tool import ToolContext
    from plugin.tests.testing_utils import mark_windows_math_ole_doc

    tctx = ToolContext(doc, ctx, "draw", get_tools().services, "test", active_page_index=0)
    res = get_tools().execute("math_insert", tctx, formula_type="starmath", formula="{ frac { 1 } { 2 } }", page=0, x=1500, y=1500)
    data = res if isinstance(res, dict) else json.loads(res)
    assert data.get("status") == "ok", data
    shape = settled_shape(doc.getDrawPages().getByIndex(0), data["index"])
    assert "frac" in str(shape.Model.Formula or ""), shape.Model.Formula

    updated = get_tools().execute("math_shape_update", tctx, shape=data["name"], page=0, formula_type="starmath", formula="x + y")
    updated = updated if isinstance(updated, dict) else json.loads(updated)
    assert updated["status"] == "ok" and "x" in updated["starmath"], updated

    mark_windows_math_ole_doc(doc)
    shape = None
