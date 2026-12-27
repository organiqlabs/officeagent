# WriterAgent - slide background tools against live Draw/Impress documents.
from __future__ import annotations

import base64
import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json

_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_slide_background_styles(ctx, doc):
    got = _exec(doc, ctx, "slide_get_background", {"page": 0})
    assert got["background"]["style"] == "none", got

    res = _exec(doc, ctx, "slide_set_background", {"page": 0, "style": "solid", "color": "#336699"})
    assert res["status"] == "ok", res
    assert res["background"]["style"] == "solid"
    assert res["background"]["color"] == 0x336699

    res = _exec(
        doc,
        ctx,
        "slide_set_background",
        {"page": 0, "style": "gradient", "gradient_start_color": "#FF0000", "gradient_end_color": "#0000FF", "gradient_angle": 45},
    )
    assert res["status"] == "ok", res
    grad = res["background"]["gradient"]
    assert grad["angle_deg"] == 45.0
    assert [s["color"] for s in grad["stops"]] == [0xFF0000, 0x0000FF]

    res = _exec(
        doc,
        ctx,
        "slide_set_background",
        {"page": 0, "style": "hatch", "hatch_color": "#00FF00", "hatch_distance": 200, "hatch_angle": 90},
    )
    assert res["status"] == "ok", res
    assert res["background"]["hatch"]["color"] == 0x00FF00
    assert res["background"]["hatch"]["distance"] == 200

    path = "/tmp/opencode/test_bg.png"
    with open(path, "wb") as fh:
        fh.write(_PNG)
    res = _exec(doc, ctx, "slide_set_background", {"page": 0, "style": "bitmap", "bitmap_path": path})
    assert res["status"] == "ok", res
    assert res["background"]["style"] == "bitmap"
    assert res["background"]["has_bitmap"] is True

    res = _exec(doc, ctx, "slide_set_background", {"page": 0, "style": "none"})
    assert res["background"]["style"] == "none"


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_background_impress_per_page(ctx, doc):
    pages = doc.getDrawPages()
    pages.insertNewByIndex(1)
    res = _exec(doc, ctx, "slide_set_background", {"page": 0, "style": "solid", "color": "#AA5500"})
    assert res["status"] == "ok", res
    other = _exec(doc, ctx, "slide_get_background", {"page": 1})
    assert other["background"]["style"] == "none", other

    res = _exec(doc, ctx, "slide_set_background", {"page": 0, "style": "solid", "color": "#AA5500", "apply_to_all": True})
    assert res["pages_changed"] == 2, res
    other = _exec(doc, ctx, "slide_get_background", {"page": 1})
    assert other["background"]["color"] == 0xAA5500
