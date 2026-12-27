# WriterAgent - tests for plugin.draw.shapes3d with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.shapes3d import Shape3DCreate


class FakeStruct:
    def __init__(self, **fields: Any) -> None:
        self.__dict__.update(fields)


class FakeShape:
    def __init__(self, service: str) -> None:
        self.service = service
        self.props: dict[str, Any] = {"Name": ""}
        self.children: list[FakeShape] = []
        if service.endswith(("CubeObject", "SphereObject")):
            self.props["D3DSize"] = FakeStruct(DirectionX=1000.0, DirectionY=1000.0, DirectionZ=1000.0)
            self.props["D3DPosition"] = FakeStruct(PositionX=-500.0, PositionY=-500.0, PositionZ=-500.0)
        if service.endswith(("ExtrudeObject", "LatheObject", "PolygonObject")):
            self.props["D3DPolyPolygon3D"] = FakeStruct(SequenceX=((0.0,),), SequenceY=((0.0,),), SequenceZ=((0.0,),))

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value

    def supportsService(self, name: str) -> bool:
        return name == self.service

    def add(self, shape: FakeShape) -> None:
        self.children.append(shape)

    def getCount(self) -> int:
        return len(self.children)


class FakePage:
    def __init__(self, shapes: list[Any] | None = None) -> None:
        self.shapes: list[Any] = shapes or []

    def add(self, shape: Any) -> None:
        self.shapes.append(shape)

    def getCount(self) -> int:
        return len(self.shapes)

    def getByIndex(self, index: int) -> Any:
        return self.shapes[index]


class FakeDoc:
    def __init__(self) -> None:
        self.created: list[FakeShape] = []

    def createInstance(self, service: str) -> FakeShape:
        shape = FakeShape(service)
        self.created.append(shape)
        return shape


def _run(page: FakePage, doc: FakeDoc, **kwargs: Any) -> dict[str, Any]:
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))
    ctx = SimpleNamespace(doc=doc, active_page_index=0)
    with (
        patch("plugin.draw.shapes3d.DrawBridge", return_value=bridge),
        patch("plugin.draw.shapes3d.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.shapes3d.page_shape_names", return_value=[s.props.get("Name", "") for s in page.shapes if isinstance(s, FakeShape)]),
    ):
        return Shape3DCreate().execute(ctx, **kwargs)


def test_cube_size_and_position_applied_after_insert():
    page, doc = FakePage(), FakeDoc()
    result = _run(page, doc, kind="cube", name="Box", size=[3000, 2000, 1500], position=[100, 200, 0])
    assert result["status"] == "ok", result
    assert result["name"] == "Box"
    assert page.shapes[0] is doc.created[0]
    shape = doc.created[0]
    dim = shape.props["D3DSize"]
    assert (dim.DirectionX, dim.DirectionY, dim.DirectionZ) == (3000.0, 2000.0, 1500.0)
    pos = shape.props["D3DPosition"]
    assert (pos.PositionX, pos.PositionY, pos.PositionZ) == (100.0, 200.0, 0.0)


def test_extrude_polygon_closed_and_depth_set():
    page, doc = FakePage(), FakeDoc()
    result = _run(page, doc, kind="extrude", polygon=[[0, 0], [2000, 0], [2000, 1000], [0, 1000]], depth=500)
    assert result["status"] == "ok", result
    shape = doc.created[0]
    poly = shape.props["D3DPolyPolygon3D"]
    assert poly.SequenceX == ((0.0, 2000.0, 2000.0, 0.0, 0.0),)
    assert poly.SequenceY == ((0.0, 0.0, 1000.0, 1000.0, 0.0),)
    assert shape.props["D3DDepth"] == 500


def test_lathe_end_angle_tenths_of_degree():
    page, doc = FakePage(), FakeDoc()
    result = _run(page, doc, kind="lathe", polygon=[[0, 0], [1000, 500], [0, 1000]], end_angle=180.0, horizontal_segments=12)
    assert result["status"] == "ok", result
    shape = doc.created[0]
    assert shape.props["D3DEndAngle"] == 1800
    assert shape.props["D3DHorizontalSegments"] == 12


def test_into_scene_adds_loose_shape_to_scene():
    scene = FakeShape("com.sun.star.drawing.Shape3DScene")
    scene.props["Name"] = "Stage"
    page, doc = FakePage([scene]), FakeDoc()
    result = _run(page, doc, kind="sphere", into_scene="Stage")
    assert result["status"] == "ok", result
    assert result["scene"] == "Stage"
    assert scene.children == [doc.created[0]]
    assert page.shapes == [scene]


def test_validation_errors():
    page, doc = FakePage(), FakeDoc()
    assert _run(page, doc, kind="extrude", size=[1, 1, 1])["code"] == "INVALID_PARAM"
    assert _run(page, doc, kind="scene", into_scene="X")["code"] == "INVALID_PARAM"
    assert _run(page, doc, kind="bogus")["code"] == "INVALID_PARAM"
    assert _run(page, doc, kind="cube", polygon=[[0, 0], [1, 0], [1, 1]])["code"] == "INVALID_PARAM"
    assert _run(page, doc, kind="extrude", polygon=[[0, 0], [1, 0]])["code"] == "INVALID_PARAM"


def test_duplicate_name_refused():
    taken = FakeShape("com.sun.star.drawing.Shape3DCubeObject")
    taken.props["Name"] = "Box"
    page, doc = FakePage([taken]), FakeDoc()
    result = _run(page, doc, kind="cube", name="Box")
    assert result["code"] == "INVALID_PARAM"
    assert doc.created == []
