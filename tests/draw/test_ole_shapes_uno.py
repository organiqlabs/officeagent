# WriterAgent - ole_shape tools against a live Impress document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("impress", reuse=False)
def test_ole_shape_insert_get_delete(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    before = page.getCount()

    chart = _exec(doc, ctx, "ole_shape_insert", {"page": 0, "clsid": "chart", "x": 1000, "y": 1000, "width": 6000, "height": 4000, "name": "WaChart"})
    assert chart["status"] == "ok", chart
    assert "ChartModel" in chart["ole_shape"]["model"]

    math = _exec(doc, ctx, "ole_shape_insert", {"page": 0, "clsid": "math", "x": 1000, "y": 6000, "width": 4000, "height": 1500, "name": "WaMath"})
    assert math["status"] == "ok", math
    assert "FormulaDocument" in math["ole_shape"]["model"]

    assert page.getCount() == before + 2

    bogus = _exec(doc, ctx, "ole_shape_insert", {"page": 0, "clsid": "11111111-2222-3333-4444-555555555555", "x": 0, "y": 0, "width": 1000, "height": 1000})
    assert bogus["code"] == "OLE_INSERT_FAILED", bogus
    assert page.getCount() == before + 2

    got = _exec(doc, ctx, "ole_shape_get", {"shape": "WaChart", "page": 0})
    assert got["status"] == "ok", got
    assert got["ole_shape"]["clsid"].upper() == "12DCAE26-281F-416F-A234-C3086127382E"
    assert got["ole_shape"]["position"] == [1000, 1000]

    deleted = _exec(doc, ctx, "shape_delete", {"index": "WaChart", "page": 0})
    assert deleted["status"] == "ok", deleted
    assert page.getCount() == before + 1
