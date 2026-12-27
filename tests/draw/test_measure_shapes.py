# WriterAgent - tests for plugin.draw.measure_shapes with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.measure_shapes import MeasureShapeGet, MeasureShapeInsert, MeasureShapeUpdate


class FakeMeasureShape:
    def __init__(self, shape_type: str = "com.sun.star.drawing.MeasureShape") -> None:
        self._type = shape_type
        self.props: dict[str, Any] = {
            "Name": "",
            "MeasureUnit": 0,
            "MeasureKind": SimpleNamespace(value="STANDARD"),
            "MeasureDecimalPlaces": 2,
            "MeasureTextAutoAngle": True,
            "MeasureTextAutoAngleView": 31500,
            "MeasureTextFixedAngle": 0,
            "MeasureTextHorizontalPosition": SimpleNamespace(value="AUTO"),
            "MeasureTextVerticalPosition": SimpleNamespace(value="AUTO"),
            "MeasureTextRotate90": False,
            "MeasureTextUpsideDown": False,
            "MeasureShowUnit": True,
            "MeasureBelowReferenceEdge": False,
            "MeasureHelpLine1Length": 0,
            "MeasureHelpLine2Length": 0,
            "MeasureHelpLineDistance": 100,
            "MeasureHelpLineOverhang": 200,
            "MeasureLineDistance": 800,
            "MeasureOverhang": 600,
        }
        self.String = ""
        self._pos = SimpleNamespace(X=0, Y=0)
        self._size = SimpleNamespace(Width=0, Height=0)

    @property
    def Name(self) -> str:
        return str(self.props.get("Name", ""))

    @Name.setter
    def Name(self, value: str) -> None:
        self.props["Name"] = value

    def getShapeType(self) -> str:
        return self._type

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value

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

    def getCount(self) -> int:
        return len(self.shapes)

    def getByIndex(self, index: int) -> Any:
        return self.shapes[index]


def _setup(page: FakePage) -> tuple[Any, list[FakeMeasureShape]]:
    created: list[FakeMeasureShape] = []

    def create(_service: str) -> FakeMeasureShape:
        shape = FakeMeasureShape()
        created.append(shape)
        return shape

    doc = SimpleNamespace(createInstance=create)
    ctx = SimpleNamespace(doc=doc, active_page_index=0)
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))

    def lookup(_page: Any, ref: Any) -> tuple[Any, Any, Any, Any]:
        if isinstance(ref, int):
            return ref, page.shapes[ref], None, None
        for i, shape in enumerate(page.shapes):
            if shape.props.get("Name") == ref:
                return i, shape, None, None
        return None, None, None, {"status": "error", "message": "not found"}

    patches = (
        patch("plugin.draw.measure_shapes.DrawBridge", return_value=bridge),
        patch("plugin.draw.measure_shapes._lookup_ref", side_effect=lookup),
        patch("plugin.draw.measure_shapes.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.measure_shapes.page_shape_names", return_value=[s.props.get("Name", "") for s in page.shapes]),
        patch("plugin.draw.measure_shapes.uno.Enum", side_effect=lambda _t, member: SimpleNamespace(value=member)),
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


def test_insert_defaults_and_explicit_settings():
    page = FakePage()
    setup = _setup(page)
    result = _run(MeasureShapeInsert(), setup, page=0, x=1000, y=2000, width=8000, height=3000)
    assert result["status"] == "ok", result
    measure = result["measure_shape"]
    assert measure["kind"] == "standard"
    assert measure["unit"] == "locale_default"
    assert measure["decimal_places"] == 2
    assert measure["position"] == [1000, 2000]
    assert measure["size"] == [8000, 3000]
    assert measure["help_line_distance"] == 100

    result = _run(MeasureShapeInsert(), setup, page=0, x=0, y=0, width=5000, height=1000, kind="radius", unit="cm", decimal_places=1, name="Dim", text="custom")
    assert result["status"] == "ok", result
    shape = page.shapes[1]
    assert shape.props["MeasureUnit"] == 2
    assert shape.props["MeasureKind"].value == "RADIUS"
    assert shape.String == "custom"


def test_insert_validation():
    page = FakePage()
    setup = _setup(page)
    base = {"x": 0, "y": 0, "width": 1000, "height": 1000}
    assert _run(MeasureShapeInsert(), setup, **base, unit="furlong")["code"] == "INVALID_PARAM"
    assert _run(MeasureShapeInsert(), setup, **base, kind="diagonal")["code"] == "INVALID_PARAM"
    assert _run(MeasureShapeInsert(), setup, **base, decimal_places=10)["code"] == "INVALID_PARAM"
    assert _run(MeasureShapeInsert(), setup, **base, overhang=-1)["code"] == "INVALID_PARAM"
    assert _run(MeasureShapeInsert(), setup, **{**base, "width": 0})["code"] == "INVALID_PARAM"
    assert page.shapes == []


def test_get_and_update():
    page = FakePage()
    setup = _setup(page)
    _run(MeasureShapeInsert(), setup, page=0, x=0, y=0, width=8000, height=3000, name="Dim")
    got = _run(MeasureShapeGet(), setup, shape="Dim")
    assert got["measure_shape"]["name"] == "Dim"
    updated = _run(MeasureShapeUpdate(), setup, shape="Dim", unit="mm", decimal_places=1, show_unit=False)
    assert updated["status"] == "ok", updated
    assert updated["measure_shape"]["unit"] == "mm"
    assert updated["measure_shape"]["decimal_places"] == 1
    assert updated["measure_shape"]["show_unit"] is False
    assert _run(MeasureShapeUpdate(), setup, shape="Dim")["code"] == "INVALID_PARAM"


def test_get_rejects_non_measure_shape():
    page = FakePage()
    page.shapes.append(FakeMeasureShape("com.sun.star.drawing.RectangleShape"))
    setup = _setup(page)
    result = _run(MeasureShapeGet(), setup, shape=0)
    assert result["code"] == "NOT_MEASURE_SHAPE"
