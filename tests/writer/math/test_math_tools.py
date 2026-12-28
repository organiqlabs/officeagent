# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for math_list / math_replace tool logic (no LibreOffice needed)."""

import contextlib
from types import SimpleNamespace
from unittest.mock import patch

from plugin.writer.math.math_mml_convert import MathConversionResult
from plugin.writer.math.math_mml_export import MathExportResult, WriterMathHit
from plugin.writer.math.tools import MathList, MathReplace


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
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s: replaced.append((e, s))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathReplace().execute(_ctx(), index=0, latex="y^2")
    assert res["status"] == "ok", res
    assert replaced == [(embed, "y^2")]
    assert conv.call_args.kwargs["display_block"] is True
    assert res["index"] == 0 and res["name"] == "Object1" and res["starmath"] == "y^2"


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


def test_math_replace_conversion_failure_leaves_embed_untouched():
    hits = [_hit()]
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(False, None, "bad tex")),
        patch("plugin.writer.math.tools.replace_writer_math_formula") as replace,
    ):
        res = MathReplace().execute(_ctx(), index=0, latex="\\bad")
    assert res["code"] == "MATH_CONVERSION_FAILED"
    replace.assert_not_called()
