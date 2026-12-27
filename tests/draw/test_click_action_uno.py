# WriterAgent - click-action properties against a live Draw document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_shape_click_action_lifecycle(ctx, doc):
    pages = doc.getDrawPages()
    pages.insertNewByIndex(1)
    pages.getByIndex(1).Name = "TargetSlide"
    created = _exec(
        doc,
        ctx,
        "shape_upsert",
        {
            "action": "create",
            "shape_type": "rectangle",
            "x": 1000,
            "y": 1000,
            "width": 3000,
            "height": 2000,
            "name": "ClickBox",
            "click_action": "bookmark",
            "click_target": "TargetSlide",
        },
    )
    assert created["status"] == "ok", created

    page = pages.getByIndex(0)
    shape = page.getByIndex(page.getCount() - 1)
    assert str(shape.getPropertyValue("OnClick").value) == "BOOKMARK"
    assert shape.getPropertyValue("Bookmark") == "TargetSlide"

    summary = _exec(doc, ctx, "shape_get_summary", {"page": 0, "match": "ClickBox"})
    row = summary["shapes"][0]
    assert row["click_action"] == "bookmark"
    assert row["click_target"] == "TargetSlide"

    tree = _exec(doc, ctx, "shape_get_tree", {"page": 0})
    node = tree["tree"][0]
    assert node["style"]["OnClick"] == "BOOKMARK"
    assert node["style"]["Bookmark"] == "TargetSlide"

    edited = _exec(doc, ctx, "shape_upsert", {"action": "edit", "name": "ClickBox", "click_action": "document", "click_target": "https://example.com/page"})
    assert edited["status"] == "ok", edited
    assert str(shape.getPropertyValue("OnClick").value) == "DOCUMENT"
    assert shape.getPropertyValue("Hyperlink") == "https://example.com/page"

    cleared = _exec(doc, ctx, "shape_upsert", {"action": "edit", "name": "ClickBox", "click_action": "none"})
    assert cleared["status"] == "ok", cleared
    assert str(shape.getPropertyValue("OnClick").value) == "NONE"
