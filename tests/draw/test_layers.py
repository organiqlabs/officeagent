# WriterAgent - tests for plugin.draw.layers with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.layers import LayerCreate, LayerDelete, LayerList, LayerUpdate


class FakeLayer:
    def __init__(self, name: str) -> None:
        self.props: dict[str, Any] = {"Name": name, "IsVisible": True, "IsLocked": False, "IsPrintable": True, "Title": "", "Description": ""}

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value


class FakeManager:
    def __init__(self, names: list[str]) -> None:
        self.layers = [FakeLayer(n) for n in names]
        self._auto = 0

    def getCount(self) -> int:
        return len(self.layers)

    def getByIndex(self, index: int) -> FakeLayer:
        return self.layers[index]

    def getByName(self, name: str) -> FakeLayer:
        return next(lyr for lyr in self.layers if lyr.props["Name"] == name)

    def hasByName(self, name: str) -> bool:
        return any(lyr.props["Name"] == name for lyr in self.layers)

    def getElementNames(self) -> list[str]:
        return [lyr.props["Name"] for lyr in self.layers]

    def insertNewByIndex(self, index: int) -> FakeLayer:
        layer = FakeLayer(f"Layer{self._auto}")
        self._auto += 1
        self.layers.insert(index, layer)
        return layer

    def remove(self, layer: FakeLayer) -> None:
        self.layers.remove(layer)


def _ctx(names: list[str] | None = None) -> tuple[Any, FakeManager]:
    manager = FakeManager(names or ["layout", "background"])
    doc = SimpleNamespace(getLayerManager=lambda: manager)
    return SimpleNamespace(doc=doc), manager


def _patched() -> Any:
    return patch("plugin.draw.layers.WriterCompoundUndo", lambda _doc, _title: nullcontext())


def test_list_describes_layers():
    ctx, _manager = _ctx()
    result = LayerList().execute(ctx)
    assert result["status"] == "ok"
    assert result["count"] == 2
    assert result["layers"][0] == {"index": 0, "name": "layout", "is_visible": True, "is_locked": False, "is_printable": True, "title": "", "description": ""}


def test_create_appends_with_flags_and_inserts_at_index():
    ctx, manager = _ctx()
    with _patched():
        created = LayerCreate().execute(ctx, name="Notes", is_visible=False, is_locked=True, title="Speaker notes")
    assert created["status"] == "ok", created
    assert created["layer"]["name"] == "Notes"
    assert created["layer"]["is_visible"] is False
    assert created["layer"]["is_locked"] is True
    assert created["layer"]["title"] == "Speaker notes"
    assert manager.getElementNames() == ["layout", "background", "Notes"]
    with _patched():
        first = LayerCreate().execute(ctx, name="Front", index=0)
    assert first["layer"]["index"] == 0
    assert manager.getElementNames()[0] == "Front"


def test_create_validation():
    ctx, _manager = _ctx()
    assert LayerCreate().execute(ctx, name="layout")["code"] == "LAYER_EXISTS"
    assert LayerCreate().execute(ctx, name="X", index=9)["code"] == "INVALID_PARAM"
    assert LayerCreate().execute(ctx, name="  ")["code"] == "INVALID_PARAM"


def test_update_rename_and_flags():
    ctx, manager = _ctx(["layout", "Scratch"])
    with _patched():
        updated = LayerUpdate().execute(ctx, name="Scratch", new_name="Draft", is_printable=False)
    assert updated["status"] == "ok", updated
    assert updated["layer"]["name"] == "Draft"
    assert updated["layer"]["is_printable"] is False
    assert manager.hasByName("Draft")
    with _patched():
        assert LayerUpdate().execute(ctx, name="Draft", new_name="layout")["code"] == "LAYER_EXISTS"
    assert LayerUpdate().execute(ctx, name="Draft")["code"] == "INVALID_PARAM"
    assert LayerUpdate().execute(ctx, name="Missing", is_visible=False)["code"] == "LAYER_NOT_FOUND"


def test_delete_and_unavailable():
    ctx, manager = _ctx(["layout", "Scratch"])
    with _patched():
        assert LayerDelete().execute(ctx, name="Scratch")["status"] == "ok"
    assert manager.getElementNames() == ["layout"]
    assert LayerDelete().execute(ctx, name="Scratch")["code"] == "LAYER_NOT_FOUND"
    bare_ctx = SimpleNamespace(doc=SimpleNamespace())
    assert LayerList().execute(bare_ctx)["code"] == "LAYER_UNAVAILABLE"
