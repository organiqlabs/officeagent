# WriterAgent - tests for plugin.draw.gluepoints with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.gluepoints import ShapeGluepointAdd, ShapeGluepointRemove, ShapeGluepointUpdate, ShapeGluepointsList


class FakeGP:
    def __init__(self, x: int = 0, y: int = 0, alignment: Any = "CENTER", escape: Any = "SMART", user: bool = False) -> None:
        self.Position = SimpleNamespace(X=x, Y=y)
        self.PositionAlignment = alignment
        self.Escape = escape
        self.IsRelative = False
        self.IsUserDefined = user


class FakeGlue:
    def __init__(self, points: list[FakeGP]) -> None:
        self.points = list(points)

    def getCount(self) -> int:
        return len(self.points)

    def getByIndex(self, index: int) -> FakeGP:
        return self.points[index]

    def insertByIndex(self, index: int, gp: FakeGP) -> None:
        gp.IsUserDefined = True
        self.points.insert(index, gp)

    def removeByIndex(self, index: int) -> None:
        del self.points[index]


class FakeShape:
    def __init__(self, glue: FakeGlue) -> None:
        self._glue = glue

    def getGluePoints(self) -> FakeGlue:
        return self._glue

    def getPropertyValue(self, prop: str) -> Any:
        return "Rect" if prop == "Name" else None


def _run(tool: Any, shape_obj: Any, **kwargs: Any) -> dict[str, Any]:
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (object(), 0))
    fake_uno = SimpleNamespace(createUnoStruct=lambda _name: FakeGP(), Enum=lambda _type, member: member)
    ctx = SimpleNamespace(doc=object(), active_page_index=0)
    with (
        patch("plugin.draw.gluepoints.DrawBridge", return_value=bridge),
        patch("plugin.draw.gluepoints._lookup_ref", return_value=(0, shape_obj, None, None)),
        patch("plugin.draw.gluepoints.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.gluepoints.uno", fake_uno),
        patch("plugin.draw.gluepoints.Point", lambda x, y: SimpleNamespace(X=x, Y=y)),
    ):
        return tool.execute(ctx, **kwargs)


def _rect() -> tuple[FakeShape, FakeGlue]:
    glue = FakeGlue([FakeGP(0, -1553, alignment=SimpleNamespace(value="CENTER")), FakeGP(2053, 0, alignment="CENTER"), FakeGP(0, 1553), FakeGP(-2053, 0)])
    return FakeShape(glue), glue


def test_list_describes_defaults():
    shape, _glue = _rect()
    result = _run(ShapeGluepointsList(), shape, shape="Rect")
    assert result["status"] == "ok", result
    assert result["shape_name"] == "Rect"
    assert result["glue_points"][0]["position"] == [0, -1553]
    assert result["glue_points"][0]["alignment"] == "CENTER"
    assert result["glue_points"][0]["is_user_defined"] is False
    assert len(result["glue_points"]) == 4


def test_add_appends_custom_point():
    shape, glue = _rect()
    result = _run(ShapeGluepointAdd(), shape, shape="Rect", position=[2000, 500], alignment="top_right", escape="left")
    assert result["status"] == "ok", result
    assert glue.getCount() == 5
    gp = result["glue_point"]
    assert gp["index"] == 4
    assert gp["position"] == [2000, 500]
    assert gp["alignment"] == "TOP_RIGHT"
    assert gp["escape"] == "LEFT"
    assert gp["is_user_defined"] is True


def test_add_validation():
    shape, _glue = _rect()
    assert _run(ShapeGluepointAdd(), shape, shape="Rect", position=[1])["code"] == "INVALID_PARAM"
    assert _run(ShapeGluepointAdd(), shape, shape="Rect", position=[0, 0], alignment="middle")["code"] == "INVALID_PARAM"
    assert _run(ShapeGluepointAdd(), shape, shape="Rect", position=[0, 0], index=9)["code"] == "INVALID_PARAM"


def test_update_custom_point_keeps_order():
    shape, glue = _rect()
    _run(ShapeGluepointAdd(), shape, shape="Rect", position=[2000, 500])
    result = _run(ShapeGluepointUpdate(), shape, shape="Rect", glue_index=4, position=[2100, 600], is_relative=True)
    assert result["status"] == "ok", result
    assert result["glue_point"]["position"] == [2100, 600]
    assert result["glue_point"]["is_relative"] is True
    assert glue.getCount() == 5
    assert _run(ShapeGluepointUpdate(), shape, shape="Rect", glue_index=4)["code"] == "INVALID_PARAM"
    assert _run(ShapeGluepointUpdate(), shape, shape="Rect", glue_index=9, position=[0, 0])["code"] == "INVALID_PARAM"


def test_remove_and_unavailable():
    shape, glue = _rect()
    assert _run(ShapeGluepointRemove(), shape, shape="Rect", glue_index=9)["code"] == "INVALID_PARAM"
    result = _run(ShapeGluepointRemove(), shape, shape="Rect", glue_index=0)
    assert result["status"] == "ok", result
    assert glue.getCount() == 3
    bare = SimpleNamespace()
    assert _run(ShapeGluepointsList(), bare, shape="Rect")["code"] == "GLUEPOINTS_UNAVAILABLE"
