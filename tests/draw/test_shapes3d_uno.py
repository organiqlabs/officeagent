# WriterAgent - shape3d_create against a live Draw document.
from __future__ import annotations

from plugin.draw.shapes3d import Shape3DCreate
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


def _tool(doc, ctx):
    return ToolContext(doc=doc, ctx=ctx, doc_type="draw", services=None, caller="test")


def _by_name(page, name):
    for i in range(page.getCount()):
        shape = page.getByIndex(i)
        if shape.Name == name:
            return shape
    return None


@native_test
@with_native_doc("draw", reuse=False)
def test_shape3d_cube_size_position(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    res = Shape3DCreate().execute(
        _tool(doc, ctx), kind="cube", name="WaCube", size=[3000, 2000, 1500], position=[100, 200, 0], page=0
    )
    assert res["status"] == "ok", res
    cube = _by_name(page, "WaCube")
    assert cube is not None
    dim = cube.getPropertyValue("D3DSize")
    assert (dim.DirectionX, dim.DirectionY, dim.DirectionZ) == (3000.0, 2000.0, 1500.0)
    pos = cube.getPropertyValue("D3DPosition")
    assert (pos.PositionX, pos.PositionY, pos.PositionZ) == (100.0, 200.0, 0.0)


@native_test
@with_native_doc("draw", reuse=False)
def test_shape3d_extrude_polygon_and_depth(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    res = Shape3DCreate().execute(
        _tool(doc, ctx),
        kind="extrude",
        name="WaExtrude",
        polygon=[[0, 0], [2000, 0], [2000, 1000], [0, 1000]],
        depth=500,
        page=0,
    )
    assert res["status"] == "ok", res
    shape = _by_name(page, "WaExtrude")
    assert shape is not None
    assert shape.getPropertyValue("D3DDepth") == 500
    poly = shape.getPropertyValue("D3DPolyPolygon3D")
    assert poly.SequenceX == ((0.0, 2000.0, 2000.0, 0.0, 0.0),)
    assert poly.SequenceY == ((0.0, 0.0, 1000.0, 1000.0, 0.0),)


@native_test
@with_native_doc("draw", reuse=False)
def test_shape3d_scene_workflow(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    tctx = _tool(doc, ctx)
    scene_res = Shape3DCreate().execute(tctx, kind="scene", name="WaStage", page=0)
    assert scene_res["status"] == "ok", scene_res
    sphere_res = Shape3DCreate().execute(tctx, kind="sphere", name="WaBall", into_scene="WaStage", page=0)
    assert sphere_res["status"] == "ok", sphere_res
    scene = _by_name(page, "WaStage")
    assert scene is not None
    assert scene.getCount() == 1
    assert scene.getByIndex(0).Name == "WaBall"
    # The sphere lives in the scene, not directly on the page.
    assert _by_name(page, "WaBall") is None
