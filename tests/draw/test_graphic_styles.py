# WriterAgent - tests for plugin.draw.graphic_styles with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.graphic_styles import (
    GraphicStyleApply,
    GraphicStyleCreate,
    GraphicStyleDelete,
    GraphicStyleGet,
    GraphicStyleList,
    GraphicStyleUpdate,
)


class FakeStyle:
    def __init__(self) -> None:
        self.props: dict[str, Any] = {
            "DisplayName": "",
            "FillStyle": SimpleNamespace(value="SOLID"),
            "FillColor": 0x112233,
            "LineStyle": SimpleNamespace(value="SOLID"),
            "LineColor": 0x445566,
            "LineWidth": 10,
            "Shadow": False,
        }

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value


class FakeFamily:
    def __init__(self, styles: dict[str, FakeStyle] | None = None) -> None:
        self.styles = dict(styles or {})
        self.created: list[FakeStyle] = []

    def getElementNames(self) -> list[str]:
        return list(self.styles)

    def hasByName(self, name: str) -> bool:
        return name in self.styles

    def getByName(self, name: str) -> FakeStyle:
        return self.styles[name]

    def createInstance(self) -> FakeStyle:
        style = FakeStyle()
        self.created.append(style)
        return style

    def insertByName(self, name: str, style: FakeStyle) -> None:
        self.styles[name] = style

    def removeByName(self, name: str) -> None:
        del self.styles[name]


class FakeShape:
    def __init__(self) -> None:
        self.Name = "Box"
        self.Style: Any = None
        self.props: dict[str, Any] = {"FillColor": 0x999999}

    def getPropertyValue(self, prop: str) -> Any:
        if prop == "FillColor" and self.Style is not None:
            return self.Style.props["FillColor"]
        return self.props[prop]


def _setup(family: FakeFamily, page_shapes: list[Any] | None = None) -> tuple[Any, FakeFamily]:
    families = SimpleNamespace(hasByName=lambda n: n == "graphics", getByName=lambda _n: family)
    doc = SimpleNamespace(getStyleFamilies=lambda: families)
    ctx = SimpleNamespace(doc=doc, active_page_index=0)
    page = SimpleNamespace(shapes=page_shapes or [])
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))

    def lookup(_page: Any, ref: Any) -> tuple[Any, Any, Any, Any]:
        if isinstance(ref, int):
            return ref, page.shapes[ref], None, None
        for i, shape in enumerate(page.shapes):
            if shape.Name == ref:
                return i, shape, None, None
        return None, None, None, {"status": "error", "message": "not found"}

    patches = (
        patch("plugin.draw.graphic_styles.DrawBridge", return_value=bridge),
        patch("plugin.draw.graphic_styles._lookup_ref", side_effect=lookup),
        patch("plugin.draw.graphic_styles.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.graphic_styles.uno.Enum", side_effect=lambda _t, member: SimpleNamespace(value=member)),
    )
    return ctx, patches


def _run(tool: Any, setup: tuple[Any, FakeFamily], **kwargs: Any) -> dict[str, Any]:
    ctx, patches = setup
    for p in patches:
        p.start()
    try:
        return tool.execute(ctx, **kwargs)
    finally:
        for p in patches:
            p.stop()


def test_list_and_get_describe_styles():
    family = FakeFamily({"standard": FakeStyle(), "Filled Red": FakeStyle()})
    setup = _setup(family)
    listed = _run(GraphicStyleList(), setup)
    assert listed["status"] == "ok" and listed["count"] == 2
    assert listed["styles"][0]["fill_style"] == "solid"
    assert listed["styles"][0]["fill_color"] == 0x112233
    got = _run(GraphicStyleGet(), setup, name="Filled Red")
    assert got["style"]["line_color"] == 0x445566
    assert _run(GraphicStyleGet(), setup, name="Nope")["code"] == "GRAPHIC_STYLE_NOT_FOUND"


def test_create_update_apply_delete():
    family = FakeFamily()
    shape = FakeShape()
    setup = _setup(family, [shape])
    created = _run(GraphicStyleCreate(), setup, name="Brand", fill_color="#00FF00", line_width=50, shadow=True)
    assert created["status"] == "ok", created
    assert family.styles["Brand"].props["FillColor"] == 0x00FF00
    assert family.styles["Brand"].props["LineWidth"] == 50
    assert _run(GraphicStyleCreate(), setup, name="Brand")["code"] == "GRAPHIC_STYLE_EXISTS"
    assert _run(GraphicStyleCreate(), setup, name="Bad", fill_style="hatch")["code"] == "INVALID_PARAM"

    updated = _run(GraphicStyleUpdate(), setup, name="Brand", fill_color="#0000FF")
    assert updated["style"]["fill_color"] == 0x0000FF
    assert _run(GraphicStyleUpdate(), setup, name="Brand")["code"] == "INVALID_PARAM"

    applied = _run(GraphicStyleApply(), setup, style="Brand", shape="Box")
    assert applied["status"] == "ok", applied
    assert applied["fill_color"] == 0x0000FF
    assert shape.Style is family.styles["Brand"]

    deleted = _run(GraphicStyleDelete(), setup, name="Brand")
    assert deleted["status"] == "ok"
    assert family.styles == {}
