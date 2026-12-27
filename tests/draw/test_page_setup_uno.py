# WriterAgent - slide page setup tools against live Draw/Impress documents.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


@native_test
@with_native_doc("draw", reuse=False)
def test_slide_set_page_setup_draw(ctx, doc):
    got = json.loads(exec_tool_json(doc, ctx, "slide_get_page_setup", {"page": 0}))
    assert got["status"] == "ok", got
    assert got["paper"]["width"] > 0

    res = json.loads(exec_tool_json(doc, ctx, "slide_set_page_setup", {"page": 0, "width": 31000, "height": 21000, "border_left": 2000, "border_top": 500}))
    assert res["status"] == "ok", res
    assert res["paper"] == {"width": 31000, "height": 21000}, res
    assert res["margins"]["left"] == 2000 and res["margins"]["top"] == 500

    bad = json.loads(exec_tool_json(doc, ctx, "slide_set_page_setup", {"page": 0, "border_left": -100}))
    assert bad["code"] == "INVALID_PARAM", bad
    page = doc.getDrawPages().getByIndex(0)
    assert page.getPropertyValue("Width") == 31000


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_set_page_setup_impress_master_wide(ctx, doc):
    pages = doc.getDrawPages()
    pages.insertNewByIndex(1)
    res = json.loads(exec_tool_json(doc, ctx, "slide_set_page_setup", {"page": 0, "width": 31000, "height": 21000, "border_left": 1000}))
    assert res["status"] == "ok", res
    other = json.loads(exec_tool_json(doc, ctx, "slide_get_page_setup", {"page": 1}))
    assert other["paper"] == {"width": 31000, "height": 21000}, other
    assert other["margins"]["left"] == 1000
