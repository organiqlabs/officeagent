# WriterAgent - handout master tools against a live Impress document.
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


@native_test
@with_native_doc("impress", reuse=False)
def test_handout_master_lifecycle(ctx, doc):
    got = _exec(doc, ctx, "handout_master_get", {})
    assert got["status"] == "ok", got
    assert got["name"] == "Default"
    types = [s["type"] for s in got["shapes"]]
    assert "HandoutShape" in types and "HeaderShape" in types

    setup = _exec(doc, ctx, "handout_master_set_setup", {"width": 21000, "height": 29700, "border_top": 1000})
    assert setup["status"] == "ok", setup
    assert setup["paper"] == {"width": 21000, "height": 29700}
    assert setup["margins"]["top"] == 1000

    added = _exec(
        doc,
        ctx,
        "handout_master_add_shape",
        {"kind": "rectangle", "x": 1000, "y": 2000, "width": 3000, "height": 2000, "name": "WaHandoutBox"},
    )
    assert added["status"] == "ok", added
    index = added["index"]

    moved = _exec(doc, ctx, "handout_master_move_shape", {"index": index, "x": 1500, "width": 4000})
    assert moved["shape"]["position"] == [1500, 2000]
    assert moved["shape"]["size"] == [4000, 2000]

    removed = _exec(doc, ctx, "handout_master_remove_shape", {"index": index})
    assert removed["status"] == "ok", removed
    assert removed["shape_count"] == len(got["shapes"])
