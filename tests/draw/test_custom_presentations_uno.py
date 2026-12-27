# WriterAgent - custom presentation tools against a live Impress document.
from __future__ import annotations

from plugin.draw.custom_presentations import (
    CustomPresentationAddSlide,
    CustomPresentationCreate,
    CustomPresentationDelete,
    CustomPresentationList,
    CustomPresentationRemoveSlide,
)
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc

_SHOW = "WaProbeShow"


def _cleanup(doc) -> None:
    container = doc.getCustomPresentations()
    if container.hasByName(_SHOW):
        container.removeByName(_SHOW)


@native_test
@with_native_doc("impress", reuse=False)
def test_custom_presentation_lifecycle(ctx, doc):
    pages = doc.getDrawPages()
    pages.insertNewByIndex(1)
    pages.getByIndex(0).setName("Intro")
    pages.getByIndex(1).setName("Closing")
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")
    _cleanup(doc)
    try:
        created = CustomPresentationCreate().execute(tctx, name=_SHOW, slides=[1, 0])
        assert created["status"] == "ok", created
        assert created["slides"] == ["Closing", "Intro"]
        assert created["slide_indexes"] == [1, 0]

        listed = CustomPresentationList().execute(tctx)
        assert {"name": _SHOW, "slides": ["Closing", "Intro"], "slide_indexes": [1, 0]} in listed["shows"]

        added = CustomPresentationAddSlide().execute(tctx, name=_SHOW, page=0)
        assert added["slide_indexes"] == [1, 0, 0], added

        removed = CustomPresentationRemoveSlide().execute(tctx, name=_SHOW, position=1)
        assert removed["slides"] == ["Closing", "Intro"]

        deleted = CustomPresentationDelete().execute(tctx, name=_SHOW)
        assert deleted["status"] == "ok", deleted
        assert CustomPresentationList().execute(tctx)["shows"] == []
    finally:
        _cleanup(doc)
