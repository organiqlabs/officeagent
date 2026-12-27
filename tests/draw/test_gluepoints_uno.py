# WriterAgent - glue point tools against a live Draw rectangle.
from __future__ import annotations

from com.sun.star.awt import Point, Size

from plugin.draw.gluepoints import ShapeGluepointAdd, ShapeGluepointRemove, ShapeGluepointUpdate, ShapeGluepointsList
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


@native_test
@with_native_doc("draw", reuse=False)
def test_gluepoint_lifecycle(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(4000, 3000))
    shape.setPropertyValue("Name", "WaRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="draw", services=None, caller="test")

    listed = ShapeGluepointsList().execute(tctx, shape="WaRect", page=0)
    assert listed["status"] == "ok", listed
    assert len(listed["glue_points"]) == 4
    assert listed["glue_points"][0]["alignment"] == "CENTER"
    assert listed["glue_points"][0]["is_user_defined"] is False

    added = ShapeGluepointAdd().execute(tctx, shape="WaRect", page=0, position=[2000, 500])
    assert added["status"] == "ok", added
    assert added["glue_point"]["index"] == 4
    assert added["glue_point"]["position"] == [2000, 500]
    assert added["glue_point"]["is_user_defined"] is True

    updated = ShapeGluepointUpdate().execute(tctx, shape="WaRect", page=0, glue_index=4, position=[2100, 600])
    assert updated["status"] == "ok", updated
    assert updated["glue_point"]["position"] == [2100, 600]

    removed = ShapeGluepointRemove().execute(tctx, shape="WaRect", page=0, glue_index=4)
    assert removed["status"] == "ok", removed
    assert removed["glue_count"] == 4
