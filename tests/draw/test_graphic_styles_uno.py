# WriterAgent - graphic_style tools against a live Draw document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_graphic_style_lifecycle(ctx, doc):
    listed = _exec(doc, ctx, "graphic_style_list", {})
    assert listed["status"] == "ok", listed
    names = [s["name"] for s in listed["styles"]]
    assert "standard" in names and "Filled Red" in names

    created = _exec(doc, ctx, "graphic_style_create", {"name": "WaBrand", "fill_color": "#00FF00", "line_color": "#0000FF", "line_width": 50})
    assert created["status"] == "ok", created
    assert created["style"]["fill_color"] == 0x00FF00

    shape_res = _exec(
        doc,
        ctx,
        "shape_upsert",
        {"action": "create", "shape_type": "rectangle", "x": 1000, "y": 1000, "width": 3000, "height": 2000, "name": "StyledBox"},
    )
    assert shape_res["status"] == "ok", shape_res

    applied = _exec(doc, ctx, "graphic_style_apply", {"style": "WaBrand", "shape": "StyledBox", "page": 0})
    assert applied["status"] == "ok", applied
    assert applied["fill_color"] == 0x00FF00

    updated = _exec(doc, ctx, "graphic_style_update", {"name": "WaBrand", "fill_color": "#0000FF"})
    assert updated["status"] == "ok", updated
    page = doc.getDrawPages().getByIndex(0)
    shape = page.getByIndex(0)
    assert shape.getPropertyValue("FillColor") == 0x0000FF

    deleted = _exec(doc, ctx, "graphic_style_delete", {"name": "WaBrand"})
    assert deleted["status"] == "ok", deleted
    missing = _exec(doc, ctx, "graphic_style_get", {"name": "WaBrand"})
    assert missing["code"] == "GRAPHIC_STYLE_NOT_FOUND", missing
