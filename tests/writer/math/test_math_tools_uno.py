# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests for math_list / math_replace on a real Writer document."""

from typing import Any

from com.sun.star.text.TextContentAnchorType import AS_CHARACTER

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer import html_replace
from plugin.writer.math.tools import MathLegacyConvert, MathLegacyList, MathList, MathPlot, MathReplace


@native_test
@with_native_doc("writer")
def test_math_list_and_replace_round_trip_uno(ctx: Any, doc: Any) -> None:
    html_replace.replace_full_document(doc, ctx, r"<p>Euler \(\mathrm{e}^{x}\) and half \(\frac{1}{2}\)</p>")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    listed = MathList().execute(tctx)
    assert listed["status"] == "ok" and listed["count"] == 2, listed
    first = listed["formulas"][0]
    assert first["latex"] and "e" in first["latex"], first

    bad = MathReplace().execute(tctx, index=9, latex="y")
    assert bad["status"] == "error", bad

    replaced = MathReplace().execute(tctx, index=0, latex=r"\ce{H2O}")
    assert replaced["status"] == "ok", replaced
    relisted = MathList().execute(tctx)
    assert relisted["count"] == 2, relisted
    assert "_ 2" in relisted["formulas"][0]["starmath"], relisted

    # Replacing once more by name edits the same object in place (still two formulas).
    by_name = MathReplace().execute(tctx, name=relisted["formulas"][0]["name"], latex="y+1")
    assert by_name["status"] == "ok", by_name
    restored = MathList().execute(tctx)
    assert restored["count"] == 2 and "_ 2" not in restored["formulas"][0]["starmath"], restored


@native_test
@with_native_doc("writer")
def test_math_legacy_list_and_convert_uno(ctx: Any, doc: Any) -> None:
    from plugin.writer.math.legacy_texmaths import iter_legacy_tex_graphics
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)
    text.insertString(cur, "before ", False)
    graphic = doc.createInstance("com.sun.star.text.TextGraphicObject")
    graphic.AnchorType = AS_CHARACTER
    graphic.Title = "TexMaths"
    graphic.Description = r"12§inline§\dfrac{1}{2}§svg§600§FALSE§"
    text.insertTextContent(cur, graphic, False)
    text.insertString(cur, " after", False)

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    listed = MathLegacyList().execute(tctx)
    assert listed["status"] == "ok" and listed["count"] == 1, listed
    assert listed["equations"][0]["latex"] == r"\dfrac{1}{2}", listed

    converted = MathLegacyConvert().execute(tctx, all=True)
    assert converted["status"] == "ok" and converted["converted"] == 1 and converted["failed"] == 0, converted
    assert iter_legacy_tex_graphics(doc) == []
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1 and hits[0].source_tex == r"\dfrac{1}{2}", hits


@native_test
@with_native_doc("writer")
def test_math_plot_creates_chart_uno(ctx: Any, doc: Any) -> None:
    from plugin.calc.charts import ChartList

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = MathPlot().execute(tctx, expression="x**2", x_min=-2, x_max=2, points=5)
    assert res["status"] == "ok", res
    assert res["points"] == 5 and res["skipped"] == 0, res
    listed = ChartList().execute(tctx)
    assert listed["status"] == "ok" and listed["count"] == 1, listed

    bad = MathPlot().execute(tctx, expression="__import__('os')", x_min=0, x_max=1)
    assert bad["status"] == "error", bad
