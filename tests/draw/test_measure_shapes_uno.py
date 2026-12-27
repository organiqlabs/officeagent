# WriterAgent - measure shape tools against a live Draw document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("draw", reuse=False)
def test_measure_shape_lifecycle(ctx, doc):
    inserted = _exec(
        doc,
        ctx,
        "measure_shape_insert",
        {"page": 0, "x": 1000, "y": 2000, "width": 8000, "height": 3000, "unit": "mm", "decimal_places": 1, "name": "DimLine"},
    )
    assert inserted["status"] == "ok", inserted
    measure = inserted["measure_shape"]
    assert measure["unit"] == "mm"
    assert measure["decimal_places"] == 1
    assert measure["kind"] == "standard"
    # LibreOffice widens the shape by its help lines on insert, so the
    # measured span is slightly larger than the requested 8000.
    assert measure["text"].startswith("80.") and measure["text"].endswith(" mm"), measure

    got = _exec(doc, ctx, "measure_shape_get", {"shape": "DimLine", "page": 0})
    assert got["measure_shape"]["text"] == measure["text"]

    updated = _exec(doc, ctx, "measure_shape_update", {"shape": "DimLine", "page": 0, "unit": "cm", "kind": "radius"})
    assert updated["status"] == "ok", updated
    assert updated["measure_shape"]["unit"] == "cm"
    assert updated["measure_shape"]["kind"] == "radius"

    bad = _exec(doc, ctx, "measure_shape_insert", {"page": 0, "x": 0, "y": 0, "width": 1000, "height": 1000, "unit": "furlong"})
    assert bad["code"] == "VALIDATION_ERROR", bad
