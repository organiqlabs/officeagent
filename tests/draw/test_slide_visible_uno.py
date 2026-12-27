# WriterAgent - slide_set_visible + slide_list visible flag on live Impress.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_hide_and_show(ctx, doc):
    pages = doc.getDrawPages()
    pages.insertNewByIndex(1)

    hidden = _exec(doc, ctx, "slide_set_visible", {"page": 1, "visible": False})
    assert hidden["status"] == "ok", hidden
    assert hidden["visible"] is False
    assert pages.getByIndex(1).getPropertyValue("Visible") is False

    listed = _exec(doc, ctx, "slide_list", {})
    by_index = {entry["index"]: entry for entry in listed["pages"]}
    assert by_index[0]["visible"] is True
    assert by_index[1]["visible"] is False

    shown = _exec(doc, ctx, "slide_set_visible", {"page": 1, "visible": True})
    assert shown["visible"] is True
    assert pages.getByIndex(1).getPropertyValue("Visible") is True
