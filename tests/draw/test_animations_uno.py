# WriterAgent - slide animation tools against a live Impress document.
from __future__ import annotations

from com.sun.star.awt import Point, Size

from plugin.draw.animations import SlideAnimationAdd, SlideAnimationClear, SlideAnimationGet
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_add_get_clear(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(3000, 2000))
    shape.setPropertyValue("Name", "AnimRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")

    added = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="fade_in", duration_s=1.0)
    assert added["status"] == "ok", added

    tree = SlideAnimationGet().execute(tctx, page=0)
    assert tree["status"] == "ok", tree
    animation = tree["animation"]
    assert animation["type"] == "ParallelTimeContainer"
    leaf = animation["children"][0]["children"][0]["children"][0]
    assert leaf["type"] == "AnimateSet"
    assert leaf["attribute_name"] == "Opacity"
    assert leaf["from"] == 0.0 and leaf["to"] == 1.0
    assert leaf["duration"] == 1.0
    assert leaf["target"] == "AnimRect"

    cleared = SlideAnimationClear().execute(tctx, page=0)
    assert cleared["status"] == "ok", cleared
    assert cleared["removed"] == 1
    after = SlideAnimationGet().execute(tctx, page=0)
    assert "children" not in after["animation"]
