# WriterAgent - shadow/soft-edge shape properties against a live Draw document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_shape_shadow_create_edit_and_report(ctx, doc):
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
            "name": "ShadowBox",
            "shadow": True,
            "shadow_color": "#123456",
            "shadow_blur": 500,
            "shadow_transparence": 40,
            "soft_edge_radius": 300,
        },
    )
    assert created["status"] == "ok", created
    assert "shadow" not in str(created.get("warnings", "")), created

    page = doc.getDrawPages().getByIndex(0)
    shape = page.getByIndex(page.getCount() - 1)
    assert shape.getPropertyValue("Shadow") is True
    assert shape.getPropertyValue("ShadowColor") == 0x123456
    assert shape.getPropertyValue("ShadowBlur") == 500
    assert shape.getPropertyValue("ShadowTransparence") == 40
    assert shape.getPropertyValue("SoftEdgeRadius") == 300

    summary = _exec(doc, ctx, "shape_get_summary", {"page": 0, "match": "ShadowBox"})
    row = summary["shapes"][0]
    assert row["shadow"] is True
    assert row["shadow_color"] == 0x123456
    assert row["shadow_blur"] == 500
    assert row["soft_edge_radius"] == 300

    tree = _exec(doc, ctx, "shape_get_tree", {"page": 0})
    node = tree["tree"][0]
    assert node["style"]["Shadow"] is True
    assert node["style"]["ShadowColor"] == "#123456"
    assert node["style"]["SoftEdgeRadius"] == 300

    edited = _exec(doc, ctx, "shape_upsert", {"action": "edit", "name": "ShadowBox", "shadow": False, "shadow_blur": 900})
    assert edited["status"] == "ok", edited
    assert shape.getPropertyValue("Shadow") is False
    # Stored-but-inactive values survive turning the shadow off.
    assert shape.getPropertyValue("ShadowBlur") == 900
    assert shape.getPropertyValue("ShadowColor") == 0x123456
