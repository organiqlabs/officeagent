# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for math_list / math_replace tool logic (no LibreOffice needed)."""

import contextlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from plugin.writer.math.legacy_texmaths import LegacyGraphicHit, LegacyTexMath
from plugin.writer.math.math_mml_convert import MathConversionResult
from plugin.writer.math.math_mml_export import MathExportResult, WriterMathHit
from plugin.writer.math.tools import MathInsertNumbered, MathLegacyConvert, MathLegacyList, MathList, MathPlot, MathReplace, _page_text_width_hmm, _plot_points, _sequence_master


def _ctx():
    return SimpleNamespace(doc=object())


def _hit(starmath="x^2", name="Object1"):
    return WriterMathHit(starmath=starmath, display_block=False, embed_name=name, embed=SimpleNamespace())


class _FakeBatch:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def convert_starmath_to_latex(self, starmath):
        return MathExportResult(True, "LATEX:" + starmath, None)


def test_math_list_reports_hits_with_latex():
    hits = [_hit("x^2", "Object1"), _hit("{1} over {2}", None)]
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.MathExportBatch", return_value=_FakeBatch()):
        res = MathList().execute(_ctx())
    assert res["status"] == "ok" and res["count"] == 2
    assert res["formulas"][0] == {"index": 0, "name": "Object1", "display_block": False, "starmath": "x^2", "latex": "LATEX:x^2"}
    assert res["formulas"][1]["name"] is None


def test_math_replace_by_index_applies_converted_starmath():
    embed = SimpleNamespace()
    hits = [WriterMathHit(starmath="x^2", display_block=True, embed_name="Object1", embed=embed)]
    replaced = []
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(True, "y^2", None)) as conv,
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s, source_tex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathReplace().execute(_ctx(), index=0, latex="y^2")
    assert res["status"] == "ok", res
    assert replaced == [(embed, "y^2", "y^2")]
    assert conv.call_args.kwargs["display_block"] is True
    assert res["index"] == 0 and res["name"] == "Object1" and res["starmath"] == "y^2"


def _legacy_hit(latex="x+1", name="Image1", graphic=None):
    return LegacyGraphicHit(name=name, graphic=graphic if graphic is not None else SimpleNamespace(), tex=LegacyTexMath(latex=latex, display_block=True, source="texmaths", eq_name="eq-1", graphic_format="svg"))


def test_math_legacy_list_reports_recovered_latex():
    hits = [_legacy_hit(), _legacy_hit(latex="y=2", name="Image2")]
    with patch("plugin.writer.math.tools.iter_legacy_tex_graphics", return_value=hits):
        res = MathLegacyList().execute(_ctx())
    assert res["status"] == "ok" and res["count"] == 2
    assert res["equations"][0] == {"index": 0, "name": "Image1", "source": "texmaths", "latex": "x+1", "display_block": True, "eq_name": "eq-1", "graphic_format": "svg"}


def test_math_legacy_convert_by_index_and_name():
    hits = [_legacy_hit(), _legacy_hit(latex="y=2", name="Image2")]
    for kwargs in ({"index": 1}, {"name": "Image2"}):
        converted = []
        with patch("plugin.writer.math.tools.iter_legacy_tex_graphics", return_value=hits), patch("plugin.writer.math.tools.convert_legacy_graphic", side_effect=lambda doc, ctx_, hit: converted.append(hit) or MathConversionResult(True, "y = 2", None)):
            res = MathLegacyConvert().execute(_ctx(), **kwargs)
        assert res["status"] == "ok" and res["index"] == 1 and res["name"] == "Image2" and res["starmath"] == "y = 2", res
        assert converted == [hits[1]]


def test_math_legacy_convert_requires_exactly_one_selector():
    with patch("plugin.writer.math.tools.iter_legacy_tex_graphics", return_value=[_legacy_hit()]) as walk:
        none = MathLegacyConvert().execute(_ctx())
        both = MathLegacyConvert().execute(_ctx(), index=0, all=True)
    assert none["code"] == "INVALID_PARAM" and both["code"] == "INVALID_PARAM"
    walk.assert_not_called()


def test_math_legacy_convert_all_continues_after_failure():
    hits = [_legacy_hit(), _legacy_hit(latex="bad^{", name="Image2")]
    outcomes = iter([MathConversionResult(True, "x + 1", None), MathConversionResult(False, None, "bad tex")])
    with patch("plugin.writer.math.tools.iter_legacy_tex_graphics", return_value=hits), patch("plugin.writer.math.tools.convert_legacy_graphic", side_effect=lambda doc, ctx_, hit: next(outcomes)):
        res = MathLegacyConvert().execute(_ctx(), all=True)
    assert res["status"] == "ok" and res["converted"] == 1 and res["failed"] == 1, res
    assert res["results"][0] == {"index": 0, "name": "Image1", "ok": True, "starmath": "x + 1"}
    assert res["results"][1]["ok"] is False and res["results"][1]["error"] == "bad tex"


def test_math_insert_numbered_rejects_bad_params():
    assert MathInsertNumbered().execute(_ctx())["code"] == "INVALID_PARAM"
    assert MathInsertNumbered().execute(_ctx(), latex="x+1", name="1bad")["code"] == "INVALID_PARAM"
    assert MathInsertNumbered().execute(_ctx(), latex="x+1", name="has space")["code"] == "INVALID_PARAM"


def test_sequence_master_reuses_existing_master():
    existing = object()
    masters = SimpleNamespace(hasByName=lambda key: True, getByName=lambda key: existing)
    created = []

    def _create(_svc):
        created.append(_svc)
        return SimpleNamespace()

    doc = SimpleNamespace(getTextFieldMasters=lambda: masters, createInstance=_create)
    assert _sequence_master(doc, "Equation") is existing
    assert created == []


def test_page_text_width_from_cursor_page_style():
    style = SimpleNamespace(getPropertyValue=lambda key: {"Width": 21590, "LeftMargin": 2000, "RightMargin": 2000}[key], isInUse=lambda: True)
    styles = SimpleNamespace(hasByName=lambda name: True, getByName=lambda name: style, getCount=lambda: 1, getByIndex=lambda i: style)
    doc = SimpleNamespace(getStyleFamilies=lambda: SimpleNamespace(getByName=lambda name: styles))
    cursor = SimpleNamespace(getPropertyValue=lambda key: "Standard")
    assert _page_text_width_hmm(doc, cursor) == 17590


def test_math_replace_requires_exactly_one_selector():
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=[_hit()]) as walk:
        both = MathReplace().execute(_ctx(), index=0, name="Object1", latex="y")
        neither = MathReplace().execute(_ctx(), latex="y")
    assert both["code"] == "INVALID_PARAM" and neither["code"] == "INVALID_PARAM"
    walk.assert_not_called()


def test_math_replace_index_out_of_range_and_bad_name():
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=[_hit()]), patch("plugin.writer.math.tools.lookup_math_embed", return_value=None):
        oob = MathReplace().execute(_ctx(), index=5, latex="y")
        missing = MathReplace().execute(_ctx(), name="Nope", latex="y")
    assert oob["code"] == "INVALID_PARAM" and "out of range" in oob["message"]
    assert missing["code"] == "MATH_NOT_FOUND"


def test_plot_points_samples_and_skips_undefined():
    rows, skipped = _plot_points("x**2", -1.0, 1.0, 3)
    assert rows == [[-1.0, 1.0], [0.0, 0.0], [1.0, 1.0]] and skipped == 0
    rows, skipped = _plot_points("sqrt(x)", -1.0, 1.0, 3)
    assert rows == [[0.0, 0.0], [1.0, 1.0]] and skipped == 1
    rows, skipped = _plot_points("1/x", -1.0, 1.0, 3)
    assert rows == [[-1.0, -1.0], [1.0, 1.0]] and skipped == 1
    rows, skipped = _plot_points("sin(x) + pi", 0.0, 0.0, 2)
    assert skipped == 2 or rows  # degenerate range still samples endpoints


@pytest.mark.parametrize("expression", ["__import__('os')", "x.__class__", "foo(x)", "x; 1", "open('f')", "x if x else 1"])
def test_plot_points_rejects_unsafe_expressions(expression):
    with pytest.raises(ValueError):
        _plot_points(expression, -1.0, 1.0, 3)


def test_math_plot_creates_chart_from_samples():
    with patch("plugin.calc.charts.upsert_chart", return_value={"status": "ok", "name": "Chart_0"}) as upsert:
        res = MathPlot().execute(_ctx(), expression="x**2", x_min=-2, x_max=2, points=5)
    assert res["status"] == "ok" and res["points"] == 5 and res["skipped"] == 0
    kwargs = upsert.call_args.kwargs
    assert kwargs["chart_type"] == "line" and kwargs["title"] == "y = x**2"
    assert kwargs["headers"] == ["x", "y = x**2"]
    assert kwargs["rows"][0] == [-2.0, 4.0] and kwargs["rows"][-1] == [2.0, 4.0]


def test_math_plot_rejects_bad_range_and_undefined_everywhere():
    bad_range = MathPlot().execute(_ctx(), expression="x", x_min=2, x_max=2)
    assert bad_range["code"] == "INVALID_PARAM"
    with patch("plugin.calc.charts.upsert_chart") as upsert:
        undefined = MathPlot().execute(_ctx(), expression="sqrt(x)", x_min=-2, x_max=-1, points=3)
    assert undefined["code"] == "INVALID_PARAM"
    upsert.assert_not_called()


def test_math_replace_conversion_failure_leaves_embed_untouched():
    hits = [_hit()]
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(False, None, "bad tex")), patch("plugin.writer.math.tools.replace_writer_math_formula") as replace:
        res = MathReplace().execute(_ctx(), index=0, latex="\\bad")
    assert res["code"] == "MATH_CONVERSION_FAILED"
    replace.assert_not_called()
