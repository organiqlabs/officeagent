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
from plugin.writer.math.tools import (
    GetMathInRange,
    MathConvertSelection,
    MathHintsGet,
    MathHintsSet,
    MathInsertNumbered,
    MathDocumentGet,
    MathDocumentPropertiesGet,
    MathDocumentPropertiesSet,
    MathDocumentSet,
    MathLatexToImage,
    MathLegacyConvert,
    MathLegacyList,
    MathList,
    MathPlot,
    MathRecompileAll,
    MathReplace,
    _page_text_width_hmm,
    _plot_points,
    _sequence_master,
    _MATH_FONT_STYLE_PROPS,
    _MATH_PROPERTY_SPEC,
    _strip_tex_delimiters,
)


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


class _FakeSelCursor:
    def __init__(self):
        self.cleared = 0

    def setString(self, value):
        assert value == ""
        self.cleared += 1


class _FakeSelText:
    def __init__(self, cursor):
        self._cursor = cursor

    def createTextCursorByRange(self, _rng):
        return self._cursor


def _sel_range(text_value, cursor=None):
    cursor = cursor if cursor is not None else _FakeSelCursor()
    fake_text = _FakeSelText(cursor)
    return SimpleNamespace(getString=lambda: text_value, getText=lambda: fake_text), cursor


def test_strip_tex_delimiters():
    assert _strip_tex_delimiters("x+1") == ("x+1", None)
    assert _strip_tex_delimiters("$x+1$") == ("x+1", False)
    assert _strip_tex_delimiters("$$x+1$$") == ("x+1", True)
    assert _strip_tex_delimiters(r"\[x+1\]") == ("x+1", True)
    assert _strip_tex_delimiters(r"\(x+1\)") == ("x+1", False)
    assert _strip_tex_delimiters("  $x+1$  ") == ("x+1", False)


def test_math_convert_selection_inline_and_display():
    for selected, kwargs, exp_display, exp_source in (("x+1", {}, False, "x+1"), ("$$x+1$$", {}, True, "x+1"), ("$$x+1$$", {"display_block": False}, False, "x+1"), (r"\(\frac{1}{2}\)", {"display_block": True}, True, r"\frac{1}{2}")):
        rng, cursor = _sel_range(selected)
        with (
            patch("plugin.writer.target_resolver.require_selection_range", return_value=rng),
            patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(True, "s", None)) as conv,
            patch("plugin.writer.math.tools.insert_writer_math_formula") as mock_insert,
            patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
        ):
            res = MathConvertSelection().execute(_ctx(), **kwargs)
        assert res["status"] == "ok" and res["display_block"] is exp_display, (selected, res)
        assert mock_insert.call_args.kwargs["source_tex"] == exp_source
        assert mock_insert.call_args.kwargs["display_block"] is exp_display
        assert conv.call_args.kwargs["display_block"] is exp_display
        assert cursor.cleared == 1


def test_math_convert_selection_rejections_preserve_selection():
    from plugin.framework.errors import ToolExecutionError

    ok_conv = MathConversionResult(True, "s", None)
    for selected, code in (("", "EMPTY_SELECTION"), ("  ", "EMPTY_SELECTION"), ("a\ufffcb", "SELECTION_HAS_OBJECT")):
        rng, cursor = _sel_range(selected)
        with patch("plugin.writer.target_resolver.require_selection_range", return_value=rng), patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=ok_conv) as conv, patch("plugin.writer.math.tools.insert_writer_math_formula") as mock_insert:
            res = MathConvertSelection().execute(_ctx())
        assert res["code"] == code, res
        assert cursor.cleared == 0
        conv.assert_not_called()
        mock_insert.assert_not_called()

    rng, cursor = _sel_range("x^{")
    with patch("plugin.writer.target_resolver.require_selection_range", return_value=rng), patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(False, None, "bad tex")), patch("plugin.writer.math.tools.insert_writer_math_formula") as mock_insert:
        res = MathConvertSelection().execute(_ctx())
    assert res["code"] == "MATH_CONVERSION_FAILED" and cursor.cleared == 0, res
    mock_insert.assert_not_called()

    with patch("plugin.writer.target_resolver.require_selection_range", side_effect=ToolExecutionError("No text cursor is available")):
        res = MathConvertSelection().execute(_ctx())
    assert res["code"] == "NO_SELECTION", res


_EMBED_DEFAULT = object()


def _recompile_hit(starmath, source_tex, embed=_EMBED_DEFAULT, name="Object1"):
    return WriterMathHit(starmath=starmath, display_block=False, embed_name=name, source_tex=source_tex, embed=SimpleNamespace() if embed is _EMBED_DEFAULT else embed)


def test_math_recompile_all_mixed_outcomes():
    embeds = [SimpleNamespace() for _ in range(4)]
    hits = [_recompile_hit("a", "a", embeds[0], "Object1"), _recompile_hit("b", "b", embeds[1], "Object2"), _recompile_hit("c", None, embeds[2], "Object3"), _recompile_hit("d", "bad", embeds[3], "Object4")]
    conv_calls = []

    def fake_convert(_ctx, tex, *, display_block=False):
        conv_calls.append(tex)
        if tex == "bad":
            return MathConversionResult(False, None, "bad tex")
        return MathConversionResult(True, {"a": "A2", "b": "b"}[tex], None)

    replaced = []
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", side_effect=fake_convert),
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s, source_tex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathRecompileAll().execute(_ctx())
    assert res["status"] == "ok" and res["total"] == 4, res
    assert (res["recompiled"], res["unchanged"], res["skipped_no_provenance"], res["failed"]) == (1, 1, 1, 1), res
    assert replaced == [(embeds[0], "A2", "a")]
    assert conv_calls == ["a", "b", "bad"]
    assert res["results"][0] == {"index": 0, "name": "Object1", "ok": True, "changed": True}
    assert res["results"][1]["changed"] is False
    assert res["results"][3] == {"index": 3, "name": "Object4", "ok": False, "error": "bad tex"}


def test_math_recompile_all_force_rewrites_unchanged_and_skips_missing_embed():
    hits = [_recompile_hit("b", "b", SimpleNamespace(), "Object1"), _recompile_hit("c", "c", None, "Object2")]
    replaced = []
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(True, "b", None)),
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s, source_tex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathRecompileAll().execute(_ctx(), force=True)
    assert (res["recompiled"], res["failed"]) == (1, 1), res
    assert replaced == [(hits[0].embed, "b", "b")]
    assert res["results"][1]["error"] == "missing embedded object"


def test_math_hints_get_and_set():
    ctx = _ctx()
    with patch("plugin.writer.math.tools.read_math_hints", return_value="use \\bm{}") as mock_read:
        got = MathHintsGet().execute(ctx)
    assert got == {"status": "ok", "hints": "use \\bm{}"}
    mock_read.assert_called_once_with(ctx.doc)

    with patch("plugin.writer.math.tools.write_math_hints", return_value="stored") as mock_write:
        set_res = MathHintsSet().execute(ctx, hints="  stored  ")
    assert set_res == {"status": "ok", "hints": "stored"}
    mock_write.assert_called_once_with(ctx.doc, "  stored  ")


def test_math_hints_set_rejects_overlong():
    with patch("plugin.writer.math.tools.write_math_hints") as mock_write:
        res = MathHintsSet().execute(_ctx(), hints="x" * 501)
    assert res["code"] == "INVALID_PARAM"
    mock_write.assert_not_called()


def _image_ctx():
    fake_cursor = SimpleNamespace(gotoEnd=lambda _expand: None)
    fake_text = SimpleNamespace(createTextCursor=lambda: fake_cursor)
    fake_doc = SimpleNamespace(getCurrentController=lambda: None, getText=lambda: fake_text)
    return SimpleNamespace(doc=fake_doc, ctx=object())


def _image_config(enabled=True):
    values = {"latex_image_fallback_enabled": enabled, "latex_image_latex_path": "", "latex_image_dvisvgm_path": "", "latex_image_dvipng_path": ""}
    return lambda key: values.get(key)


def test_math_latex_to_image_disabled_by_default():
    with patch("plugin.writer.math.tools.get_config", return_value=False), patch("plugin.writer.math.tools.subprocess.run") as mock_run:
        res = MathLatexToImage().execute(_image_ctx(), latex="x+1")
    assert res["code"] == "MATH_IMAGE_DISABLED", res
    mock_run.assert_not_called()


def test_math_latex_to_image_missing_binaries():
    with patch("plugin.writer.math.tools.get_config", side_effect=_image_config()), patch("plugin.writer.math.tools.shutil.which", return_value=None):
        res = MathLatexToImage().execute(_image_ctx(), latex="x+1")
    assert res["code"] == "MATH_IMAGE_MISSING_BINARIES" and "latex" in res["message"], res


def test_math_latex_to_image_latex_failure():
    def fake_run(cmd, **_kw):
        return SimpleNamespace(returncode=1, stdout="", stderr="! Undefined control sequence")

    with (
        patch("plugin.writer.math.tools.get_config", side_effect=_image_config()),
        patch("plugin.writer.math.tools.shutil.which", side_effect=lambda name: f"/fake/{name}"),
        patch("plugin.writer.math.tools.subprocess.run", side_effect=fake_run),
        patch("plugin.writer.math.tools._insert_latex_image_graphic") as mock_insert,
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathLatexToImage().execute(_image_ctx(), latex=r"\badcmd")
    assert res["code"] == "MATH_IMAGE_FAILED", res
    mock_insert.assert_not_called()


def test_math_latex_to_image_svg_and_png_success():
    from pathlib import Path as _P

    inserted = []

    def fake_run(cmd, cwd=None, **_kw):
        base = cmd[0].rsplit("/", 1)[-1]
        if base == "latex":
            (_P(cwd) / "doc.dvi").write_bytes(b"dvi")
        elif base == "dvisvgm":
            (_P(cwd) / "doc.svg").write_text("<svg/>", encoding="utf-8")
        elif base == "dvipng":
            (_P(cwd) / "doc.png").write_bytes(b"png")
        elif base == "magick":
            _P(cmd[-1]).write_bytes(b"trimmed")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with (
        patch("plugin.writer.math.tools.get_config", side_effect=_image_config()),
        patch("plugin.writer.math.tools.shutil.which", side_effect=lambda name: f"/fake/{name}"),
        patch("plugin.writer.math.tools.subprocess.run", side_effect=fake_run),
        patch("plugin.writer.math.tools._insert_latex_image_graphic", side_effect=lambda doc, ctx_, cursor, path, latex: inserted.append((path.name, latex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        ctx = _image_ctx()
        svg_res = MathLatexToImage().execute(ctx, latex="x+1")
        png_res = MathLatexToImage().execute(ctx, latex="x+1", format="png", dpi=150)
    assert svg_res["status"] == "ok" and svg_res["format"] == "svg", svg_res
    assert png_res["status"] == "ok" and png_res["format"] == "png", png_res
    assert inserted == [("doc.svg", "x+1"), ("doc_trim.png", "x+1")], inserted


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


def _math_doc_ctx(formula="x + 1", *, readonly=False, math=True):
    from unittest.mock import MagicMock

    doc = MagicMock()
    wanted = "com.sun.star.formula.FormulaProperties" if math else "com.sun.star.text.TextDocument"
    doc.supportsService.side_effect = lambda s: s == wanted
    doc.Formula = formula
    doc.isReadonly.return_value = readonly
    return SimpleNamespace(doc=doc, ctx=object()), doc


def test_math_document_get_returns_formula():
    ctx, _doc = _math_doc_ctx()
    res = MathDocumentGet().execute(ctx)
    assert res["status"] == "ok" and res["formula"] == "x + 1" and res["starmath"] == "x + 1", res


def test_math_document_tools_refuse_writer_documents():
    ctx, doc = _math_doc_ctx(math=False)
    assert MathDocumentGet().execute(ctx)["code"] == "UNSUPPORTED_DOC_TYPE"
    assert MathDocumentSet().execute(ctx, formula="y")["code"] == "UNSUPPORTED_DOC_TYPE"
    assert doc.Formula == "x + 1"


def test_math_document_set_raw_starmath():
    ctx, doc = _math_doc_ctx()
    with patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()):
        res = MathDocumentSet().execute(ctx, formula="{ frac { 1 } { 2 } }")
    assert res["status"] == "ok" and res["starmath"] == "{ frac { 1 } { 2 } }", res
    assert doc.Formula == "{ frac { 1 } { 2 } }"


def test_math_document_set_latex_converts():
    ctx, doc = _math_doc_ctx()
    with patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(True, "frac { 1 } { 2 }", None)) as conv, patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()):
        res = MathDocumentSet().execute(ctx, latex=r"\frac{1}{2}")
    assert res["status"] == "ok" and doc.Formula == "frac { 1 } { 2 }", res
    assert conv.call_args.kwargs.get("display_block") is True


def test_math_document_set_requires_exactly_one_input():
    ctx, doc = _math_doc_ctx()
    assert MathDocumentSet().execute(ctx)["code"] == "INVALID_PARAM"
    assert MathDocumentSet().execute(ctx, formula="y", latex="y")["code"] == "INVALID_PARAM"
    assert MathDocumentSet().execute(ctx, formula="  ")["code"] == "INVALID_PARAM"
    assert doc.Formula == "x + 1"


def test_math_document_set_conversion_failure_keeps_formula():
    ctx, doc = _math_doc_ctx()
    with patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(False, None, "bad tex")):
        res = MathDocumentSet().execute(ctx, latex=r"\bad")
    assert res["code"] == "MATH_CONVERSION_FAILED", res
    assert doc.Formula == "x + 1"


def test_math_document_set_refuses_readonly():
    ctx, doc = _math_doc_ctx(readonly=True)
    res = MathDocumentSet().execute(ctx, formula="y")
    assert res["code"] == "READ_ONLY", res
    assert doc.Formula == "x + 1"


def _math_props_ctx(*, readonly=False):
    from unittest.mock import MagicMock

    defaults = {"bool": False, "short": 10, "positive": 12, "font": "Liberation Serif", "alignment": 1, "greek": 2}
    values = {uno_name: defaults[kind] for uno_name, kind in _MATH_PROPERTY_SPEC.values()}
    values["SyntaxVersion"] = 5
    values.update({uno_name: False for uno_name in _MATH_FONT_STYLE_PROPS.values()})
    doc = MagicMock()
    doc.supportsService.side_effect = lambda s: s == "com.sun.star.formula.FormulaProperties"
    doc.isReadonly.return_value = readonly
    doc.getPropertyValue.side_effect = lambda n: values[n]
    doc.setPropertyValue.side_effect = lambda n, v: values.__setitem__(n, v)
    return SimpleNamespace(doc=doc, ctx=object()), doc, values


def test_math_document_properties_get_labels_enums():
    ctx, _doc, _values = _math_props_ctx()
    res = MathDocumentPropertiesGet().execute(ctx)
    assert res["status"] == "ok", res
    assert res["properties"]["alignment"] == "center"
    assert res["properties"]["greek_char_style"] == "mixed"
    assert res["properties"]["base_font_height"] == 12
    assert res["properties"]["syntax_version"] == 5


def test_math_document_properties_set_maps_and_applies():
    ctx, doc, values = _math_props_ctx()
    with patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()):
        res = MathDocumentPropertiesSet().execute(ctx, properties={"alignment": "left", "greek_char_style": "italic", "base_font_height": 14, "relative_spacing": 25, "is_text_mode": True, "font_name_math": "Liberation Serif"})
    assert res["status"] == "ok", res
    assert res["updated"] == sorted(["alignment", "greek_char_style", "base_font_height", "relative_spacing", "is_text_mode", "font_name_math"])
    assert values["Alignment"] == 0 and values["GreekCharStyle"] == 1 and values["BaseFontHeight"] == 14
    assert values["RelativeSpacing"] == 25 and values["IsTextMode"] is True and values["FontNameMath"] == "Liberation Serif"
    doc.setPropertyValue.assert_called()


def test_math_document_properties_set_validates_all_before_writing():
    ctx, doc, values = _math_props_ctx()
    before = dict(values)
    res = MathDocumentPropertiesSet().execute(ctx, properties={"alignment": "left", "bogus_key": 1})
    assert res["code"] == "INVALID_PARAM", res
    res2 = MathDocumentPropertiesSet().execute(ctx, properties={"alignment": "left", "relative_spacing": -1})
    assert res2["code"] == "INVALID_PARAM", res2
    doc.setPropertyValue.assert_not_called()
    assert values == before


@pytest.mark.parametrize("props", [{"alignment": "diagonal"}, {"greek_char_style": 1}, {"base_font_height": 0}, {"relative_spacing": -1}, {"relative_spacing": True}, {"is_text_mode": "yes"}, {"font_name_math": "  "}, {"syntax_version": 6}])
def test_math_document_properties_set_rejects_bad_values(props):
    ctx, doc, _values = _math_props_ctx()
    res = MathDocumentPropertiesSet().execute(ctx, properties=props)
    assert res["code"] == "INVALID_PARAM", res
    doc.setPropertyValue.assert_not_called()


def test_math_document_properties_set_refuses_readonly_and_writer_docs():
    ctx, doc, _values = _math_props_ctx(readonly=True)
    assert MathDocumentPropertiesSet().execute(ctx, properties={"alignment": "left"})["code"] == "READ_ONLY"
    doc.setPropertyValue.assert_not_called()

    wctx, _wdoc = _math_doc_ctx(math=False)
    assert MathDocumentPropertiesGet().execute(wctx)["code"] == "UNSUPPORTED_DOC_TYPE"
    assert MathDocumentPropertiesSet().execute(wctx, properties={"alignment": "left"})["code"] == "UNSUPPORTED_DOC_TYPE"


def test_math_replace_by_starmath_applies_directly_without_conversion():
    embed = SimpleNamespace()
    hits = [WriterMathHit(starmath="x^2", display_block=True, embed_name="Object1", embed=embed)]
    replaced = []
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", side_effect=AssertionError("convert must not run")),
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s, source_tex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathReplace().execute(_ctx(), index=0, starmath="{ frac { 1 } { 2 } }")
    assert res["status"] == "ok" and res["starmath"] == "{ frac { 1 } { 2 } }", res
    assert replaced == [(embed, "{ frac { 1 } { 2 } }", None)]


def test_math_replace_requires_exactly_one_of_latex_or_starmath():
    hits = [_hit()]
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.replace_writer_math_formula") as replace:
        assert MathReplace().execute(_ctx(), index=0)["code"] == "INVALID_PARAM"
        assert MathReplace().execute(_ctx(), index=0, latex="y", starmath="y")["code"] == "INVALID_PARAM"
    replace.assert_not_called()


class _Pos:
    def __init__(self, pos):
        self.pos = pos


class _FakeRangeText:
    def compareRegionStarts(self, a, b):
        return (b.pos > a.pos) - (b.pos < a.pos)


class _FakeEmbed:
    def __init__(self, pos):
        self._anchor = SimpleNamespace(getStart=lambda: _Pos(pos))

    def getAnchor(self):
        return self._anchor


class _FakeRange:
    def __init__(self, lo, hi):
        self._lo, self._hi = lo, hi

    def getText(self):
        return _FakeRangeText()

    def getStart(self):
        return _Pos(self._lo)

    def getEnd(self):
        return _Pos(self._hi)


def _pos_hits():
    return [
        WriterMathHit(starmath="a", display_block=False, embed_name="Object1", source_tex="a_tex", embed=_FakeEmbed(10)),
        WriterMathHit(starmath="b", display_block=True, embed_name="Object2", source_tex="b_tex", embed=_FakeEmbed(50)),
        WriterMathHit(starmath="c", display_block=False, embed_name="Object3", embed=_FakeEmbed(90)),
    ]


def _range_ctx(rng=None, *, bookmarks=None):
    doc = SimpleNamespace(getBookmarks=lambda: bookmarks)
    return SimpleNamespace(doc=doc, ctx=object())


def _fake_bookmarks(rng):
    return SimpleNamespace(hasByName=lambda n: n == "Eq1", getByName=lambda n: SimpleNamespace(getAnchor=lambda: rng))


def test_get_math_in_range_selection():
    hits = _pos_hits()
    ctx = _range_ctx()
    with patch("plugin.writer.target_resolver.require_selection_range", return_value=_FakeRange(0, 60)), patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.MathExportBatch", return_value=_FakeBatch()):
        res = GetMathInRange().execute(ctx, selection=True)
    assert res["status"] == "ok" and res["count"] == 2, res
    assert [f["index"] for f in res["formulas"]] == [0, 1]
    assert res["formulas"][0]["latex"] == "a_tex"


def test_get_math_in_range_bookmark():
    hits = _pos_hits()
    ctx = _range_ctx(bookmarks=_fake_bookmarks(_FakeRange(40, 100)))
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.MathExportBatch", return_value=_FakeBatch()):
        res = GetMathInRange().execute(ctx, bookmark="bookmark:Eq1")
    assert res["status"] == "ok" and [f["index"] for f in res["formulas"]] == [1, 2], res


def test_get_math_in_range_selector_errors():
    ctx = _range_ctx(bookmarks=_fake_bookmarks(_FakeRange(0, 10)))
    assert GetMathInRange().execute(ctx)["code"] == "INVALID_PARAM"
    assert GetMathInRange().execute(ctx, selection=True, bookmark="Eq1")["code"] == "INVALID_PARAM"
    assert GetMathInRange().execute(ctx, bookmark="Nope")["code"] == "BOOKMARK_NOT_FOUND"


def test_math_replace_by_bookmark_unique():
    hits = _pos_hits()
    replaced = []
    ctx = _range_ctx(bookmarks=_fake_bookmarks(_FakeRange(40, 60)))
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathReplace().execute(ctx, bookmark="Eq1", starmath="z")
    assert res["status"] == "ok" and res["index"] == 1 and res["name"] == "Object2", res
    assert replaced == [(hits[1].embed, "z")]


def test_math_replace_by_bookmark_ambiguous_or_empty():
    hits = _pos_hits()
    ctx = _range_ctx(bookmarks=_fake_bookmarks(_FakeRange(0, 100)))
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits), patch("plugin.writer.math.tools.replace_writer_math_formula") as replace:
        res = MathReplace().execute(ctx, bookmark="Eq1", starmath="z")
    assert res["code"] == "INVALID_PARAM" and "3 formulas" in res["message"], res
    replace.assert_not_called()

    ctx2 = _range_ctx(bookmarks=_fake_bookmarks(_FakeRange(200, 300)))
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits):
        res2 = MathReplace().execute(ctx2, bookmark="Eq1", starmath="z")
    assert res2["code"] == "MATH_NOT_FOUND", res2


def test_math_replace_by_signature():
    hits = _pos_hits()
    replaced = []
    with (
        patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=hits),
        patch("plugin.writer.math.tools.convert_latex_to_starmath", return_value=MathConversionResult(True, "newstar", None)),
        patch("plugin.writer.math.tools.replace_writer_math_formula", side_effect=lambda e, s, *, source_tex=None: replaced.append((e, s, source_tex))),
        patch("plugin.writer.math.tools.WriterCompoundUndo", return_value=contextlib.nullcontext()),
    ):
        res = MathReplace().execute(_ctx(), signature="b_tex", latex="new")
    assert res["status"] == "ok" and res["index"] == 1, res
    assert replaced == [(hits[1].embed, "newstar", "new")]

    dup = [WriterMathHit(starmath="same", display_block=False, embed=SimpleNamespace()), WriterMathHit(starmath="same", display_block=False, embed=SimpleNamespace())]
    with patch("plugin.writer.math.tools.iter_writer_math_objects", return_value=dup):
        assert MathReplace().execute(_ctx(), signature="same", latex="y")["code"] == "INVALID_PARAM"
        assert MathReplace().execute(_ctx(), signature="missing", latex="y")["code"] == "MATH_NOT_FOUND"
