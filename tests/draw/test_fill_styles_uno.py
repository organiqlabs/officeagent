# WriterAgent - hatch/bitmap fills via shape_upsert against a live Draw document.
from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json

_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_shape_hatch_and_bitmap_fills(ctx, doc):
    hatched = _exec(
        doc,
        ctx,
        "shape_upsert",
        {
            "action": "create",
            "shape_type": "rectangle",
            "x": 1000,
            "y": 1000,
            "width": 3000,
            "height": 2000,
            "name": "HatchBox",
            "fill_style": "hatch",
            "hatch_color": "#00FF00",
            "hatch_distance": 150,
            "hatch_angle": 45,
            "hatch_style": "double",
        },
    )
    assert hatched["status"] == "ok", hatched
    page = doc.getDrawPages().getByIndex(0)
    shape = page.getByIndex(0)
    assert str(shape.getPropertyValue("FillStyle").value) == "HATCH"
    hatch = shape.getPropertyValue("FillHatch")
    assert hatch.Color == 0x00FF00 and hatch.Distance == 150 and hatch.Angle == 4500
    assert str(hatch.Style.value) == "DOUBLE"

    summary = _exec(doc, ctx, "shape_get_summary", {"page": 0, "match": "HatchBox"})
    row = summary["shapes"][0]
    assert row["hatch"] == {"style": "double", "color": 0x00FF00, "distance": 150, "angle_deg": 45}

    with tempfile.TemporaryDirectory() as tmp:
        image = Path(tmp) / "fill.png"
        image.write_bytes(_PNG)
        bitmap = _exec(
            doc,
            ctx,
            "shape_upsert",
            {
                "action": "create",
                "shape_type": "rectangle",
                "x": 1000,
                "y": 4000,
                "width": 3000,
                "height": 2000,
                "name": "BitmapBox",
                "fill_style": "bitmap",
                "bitmap_path": str(image),
            },
        )
        assert bitmap["status"] == "ok", bitmap
        bshape = page.getByIndex(1)
        assert str(bshape.getPropertyValue("FillStyle").value) == "BITMAP"
        assert bshape.getPropertyValue("FillBitmapName") == "Bitmap 1"

        summary = _exec(doc, ctx, "shape_get_summary", {"page": 0, "match": "BitmapBox"})
        assert summary["shapes"][0]["bitmap_name"] == "Bitmap 1"

        tree = _exec(doc, ctx, "shape_get_tree", {"page": 0})
        bmp_node = [n for n in tree["tree"] if n.get("name") == "BitmapBox"][0]
        assert bmp_node["style"]["FillStyle"] == "BITMAP"
        assert bmp_node["style"]["FillBitmapName"] == "Bitmap 1"

    cleared = _exec(doc, ctx, "shape_upsert", {"action": "edit", "name": "HatchBox", "fill_style": "solid", "fill_color": "#FF0000"})
    assert cleared["status"] == "ok", cleared
    assert str(shape.getPropertyValue("FillStyle").value) == "SOLID"
    assert shape.getPropertyValue("FillColor") == 0xFF0000
