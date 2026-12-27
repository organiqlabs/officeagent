# WriterAgent - tests for plugin.draw.ole_shapes with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.ole_shapes import OleShapeGet, OleShapeInsert

_BOGUS_GUID = "11111111-2222-3333-4444-555555555555"


class FakeModel:
    def __init__(self, impl: str) -> None:
        self._impl = impl

    def getImplementationName(self) -> str:
        return self._impl


class FakeOleShape:
    def __init__(self, shape_type: str = "com.sun.star.drawing.OLE2Shape") -> None:
        self._type = shape_type
        self._clsid = ""
        self._name = ""
        self._pos = SimpleNamespace(X=0, Y=0)
        self._size = SimpleNamespace(Width=0, Height=0)

    @property
    def CLSID(self) -> str:
        return self._clsid

    @CLSID.setter
    def CLSID(self, value: str) -> None:
        if value.upper() == _BOGUS_GUID:
            raise RuntimeError("unknown CLSID")
        self._clsid = value

    @property
    def Name(self) -> str:
        return self._name

    @Name.setter
    def Name(self, value: str) -> None:
        self._name = value

    @property
    def Model(self) -> Any:
        if "12DCAE26" in self._clsid.upper():
            return FakeModel("com.sun.star.comp.chart2.ChartModel")
        if "078B7ABA" in self._clsid.upper():
            return FakeModel("com.sun.star.comp.Math.FormulaDocument")
        return None

    def getShapeType(self) -> str:
        return self._type

    def setPosition(self, point: Any) -> None:
        self._pos = point

    def getPosition(self) -> Any:
        return self._pos

    def setSize(self, size: Any) -> None:
        self._size = size

    def getSize(self) -> Any:
        return self._size


class FakePage:
    def __init__(self) -> None:
        self.shapes: list[Any] = []

    def add(self, shape: Any) -> None:
        self.shapes.append(shape)

    def remove(self, shape: Any) -> None:
        self.shapes.remove(shape)

    def getCount(self) -> int:
        return len(self.shapes)

    def getByIndex(self, index: int) -> Any:
        return self.shapes[index]


def _setup(page: FakePage) -> tuple[Any, list[FakeOleShape]]:
    created: list[FakeOleShape] = []

    def create(_service: str) -> FakeOleShape:
        shape = FakeOleShape()
        created.append(shape)
        return shape

    doc = SimpleNamespace(createInstance=create)
    ctx = SimpleNamespace(doc=doc, active_page_index=0)
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))

    def lookup(_page: Any, ref: Any) -> tuple[Any, Any, Any, Any]:
        if isinstance(ref, int):
            return ref, page.shapes[ref], None, None
        for i, shape in enumerate(page.shapes):
            if shape.Name == ref:
                return i, shape, None, None
        return None, None, None, {"status": "error", "message": "not found"}

    patches = (
        patch("plugin.draw.ole_shapes.DrawBridge", return_value=bridge),
        patch("plugin.draw.ole_shapes._lookup_ref", side_effect=lookup),
        patch("plugin.draw.ole_shapes.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.ole_shapes.page_shape_names", return_value=[s.Name for s in page.shapes if hasattr(s, "Name")]),
        patch("plugin.draw.ole_shapes.ensure_shape_name", side_effect=lambda _page, shape: shape.Name or "Shape0"),
    )
    return ctx, created, patches


def _run(tool: Any, setup: tuple[Any, ...], **kwargs: Any) -> dict[str, Any]:
    ctx, _created, patches = setup
    for p in patches:
        p.start()
    try:
        return tool.execute(ctx, **kwargs)
    finally:
        for p in patches:
            p.stop()


def test_insert_chart_preset_creates_model():
    from plugin.calc.charts import CHART_CLSID_DRAW_OLE

    page = FakePage()
    setup = _setup(page)
    result = _run(OleShapeInsert(), setup, page=0, clsid="chart", x=1000, y=1000, width=6000, height=4000, name="Chart1")
    assert result["status"] == "ok", result
    assert result["ole_shape"]["clsid"] == CHART_CLSID_DRAW_OLE
    assert result["ole_shape"]["model"] == "com.sun.star.comp.chart2.ChartModel"
    assert result["ole_shape"]["position"] == [1000, 1000]
    assert len(page.shapes) == 1


def test_insert_math_preset_and_bogus_clsid_cleanup():
    page = FakePage()
    setup = _setup(page)
    result = _run(OleShapeInsert(), setup, page=0, clsid="math", x=0, y=0, width=3000, height=1000)
    assert result["status"] == "ok", result
    assert result["ole_shape"]["model"] == "com.sun.star.comp.Math.FormulaDocument"

    bogus = _run(OleShapeInsert(), setup, page=0, clsid=_BOGUS_GUID, x=0, y=0, width=1000, height=1000)
    assert bogus["code"] == "OLE_INSERT_FAILED", bogus
    # The half-built shape was removed again.
    assert len(page.shapes) == 1


def test_insert_validation():
    page = FakePage()
    setup = _setup(page)
    assert _run(OleShapeInsert(), setup, clsid="banana", x=0, y=0, width=100, height=100)["code"] == "INVALID_PARAM"
    assert _run(OleShapeInsert(), setup, clsid="chart", x=0, y=0, width=0, height=100)["code"] == "INVALID_PARAM"
    assert page.shapes == []


def test_get_rejects_non_ole_shape():
    page = FakePage()
    page.shapes.append(FakeOleShape("com.sun.star.drawing.RectangleShape"))
    setup = _setup(page)
    result = _run(OleShapeGet(), setup, shape=0)
    assert result["code"] == "NOT_OLE_SHAPE"
