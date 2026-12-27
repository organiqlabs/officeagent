# WriterAgent - layer tools against a live Draw document.
from __future__ import annotations

from plugin.draw.layers import LayerCreate, LayerDelete, LayerList, LayerUpdate
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc

_NAME = "WaProbeLayer"
_RENAMED = "WaProbeLayer2"


def _cleanup(doc) -> None:
    manager = doc.getLayerManager()
    for name in (_RENAMED, _NAME):
        if manager.hasByName(name):
            manager.remove(manager.getByName(name))


@native_test
@with_native_doc("draw", reuse=False)
def test_layer_lifecycle(ctx, doc):
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="draw", services=None, caller="test")
    _cleanup(doc)
    try:
        listed = LayerList().execute(tctx)
        assert listed["status"] == "ok", listed
        names = [lyr["name"] for lyr in listed["layers"]]
        assert "layout" in names and "background" in names

        created = LayerCreate().execute(tctx, name=_NAME, is_visible=False, is_locked=True)
        assert created["status"] == "ok", created
        assert created["layer"]["is_visible"] is False
        assert created["layer"]["is_locked"] is True

        updated = LayerUpdate().execute(tctx, name=_NAME, new_name=_RENAMED, is_visible=True)
        assert updated["status"] == "ok", updated
        assert updated["layer"]["name"] == _RENAMED
        assert updated["layer"]["is_visible"] is True

        deleted = LayerDelete().execute(tctx, name=_RENAMED)
        assert deleted["status"] == "ok", deleted
        assert LayerUpdate().execute(tctx, name=_RENAMED, is_visible=False)["code"] == "LAYER_NOT_FOUND"
    finally:
        _cleanup(doc)
