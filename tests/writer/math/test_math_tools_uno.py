# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests for math_list / math_replace on a real Writer document."""

from typing import Any

from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK
from com.sun.star.text.TextContentAnchorType import AS_CHARACTER

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer import html_replace
from plugin.writer.math.tools import (
    MathConvertSelection,
    GetMathInRange,
    MathDocumentGet,
    MathDocumentPropertiesGet,
    MathDocumentPropertiesSet,
    MathDocumentSet,
    MathHintsGet,
    MathHintsSet,
    MathInsertNumbered,
    MathLatexToImage,
    MathLegacyConvert,
    MathLegacyList,
    MathList,
    MathPlot,
    MathRecompileAll,
    MathReplace,
)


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
def test_math_insert_numbered_uno(ctx: Any, doc: Any) -> None:
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    text = doc.getText()
    view_cur = doc.getCurrentController().getViewCursor()
    view_cur.gotoStart(False)

    first = MathInsertNumbered().execute(tctx, latex="x+1")
    assert first["status"] == "ok" and first["number"] == 1 and first["name"] == "Equation", first
    assert "(1)" in text.getString(), text.getString()
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1 and hits[0].source_tex == "x+1", hits

    para = text.createEnumeration().nextElement()
    stops = para.getPropertyValue("ParaTabStops")
    assert len(stops) == 2 and stops[0].Position > 0 and stops[1].Position > stops[0].Position, stops

    # Next paragraph: numbering increments within the same sequence.
    view_cur.gotoEnd(False)
    text.insertControlCharacter(view_cur, PARAGRAPH_BREAK, False)
    second = MathInsertNumbered().execute(tctx, latex="y+2")
    assert second["status"] == "ok" and second["number"] == 2, second
    assert "(2)" in text.getString(), text.getString()

    # A different sequence name numbers independently; left side puts it first.
    view_cur.gotoEnd(False)
    text.insertControlCharacter(view_cur, PARAGRAPH_BREAK, False)
    lemma = MathInsertNumbered().execute(tctx, latex="z_1", name="Lemma", side="left")
    assert lemma["status"] == "ok" and lemma["number"] == 1 and lemma["name"] == "Lemma", lemma
    paras = list(text.createEnumeration())
    assert paras[-1].getString().startswith("(1)"), paras[-1].getString()
    assert doc.getTextFieldMasters().hasByName("com.sun.star.text.fieldmaster.SetExpression.Lemma")

    bad = MathInsertNumbered().execute(tctx, latex="x", name="1bad")
    assert bad["status"] == "error" and bad["code"] == "INVALID_PARAM", bad
    assert len(iter_writer_math_objects(doc)) == 3


@native_test
@with_native_doc("writer")
def test_math_convert_selection_inline_uno(ctx: Any, doc: Any) -> None:
    from plugin.tests.testing_utils import pinned_writer_tool_context
    from plugin.writer.math.math_mml_export import iter_writer_math_objects
    from plugin.writer.selection import SetSelection

    text = doc.getText()
    text.setString(r"before $\dfrac{1}{2}$ after")
    tctx = pinned_writer_tool_context(doc, ctx)
    sel = SetSelection().execute(tctx, search_text=r"$\dfrac{1}{2}$")
    assert sel["status"] == "ok", sel

    res = MathConvertSelection().execute(tctx)
    assert res["status"] == "ok" and res["display_block"] is False, res
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1 and hits[0].source_tex == r"\dfrac{1}{2}", hits
    assert "frac" in hits[0].starmath, hits[0].starmath
    assert text.getString() == "before  after", text.getString()


@native_test
@with_native_doc("writer")
def test_math_convert_selection_display_and_live_selection_uno(ctx: Any, doc: Any) -> None:
    from plugin.writer.math.math_mml_export import iter_writer_math_objects
    from tests.writer.doc_builders import body_paragraphs

    text = doc.getText()
    text.setString("intro\n$$x+1$$\noutro")
    desc = doc.createSearchDescriptor()
    desc.SearchString = "$$x+1$$"
    found = doc.findFirst(desc)
    assert found is not None
    doc.getCurrentController().select(found)

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = MathConvertSelection().execute(tctx)
    assert res["status"] == "ok" and res["display_block"] is True, res
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1 and hits[0].display_block, hits
    assert hits[0].source_tex == "x+1"
    paras = body_paragraphs(text)
    assert len(paras) == 3 and paras[0].getString().startswith("intro") and paras[2].getString().endswith("outro"), [p.getString() for p in paras]


@native_test
@with_native_doc("writer")
def test_math_convert_selection_rejections_uno(ctx: Any, doc: Any) -> None:
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    text = doc.getText()
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    # Collapsed caret: nothing selected.
    vc = doc.getCurrentController().getViewCursor()
    vc.gotoStart(False)
    empty = MathConvertSelection().execute(tctx)
    assert empty["status"] == "error" and empty["code"] == "EMPTY_SELECTION", empty

    # Selection covering an existing formula: refused, formula untouched.
    html_replace.replace_full_document(doc, ctx, r"<p>before \(x+1\) after</p>")
    assert len(iter_writer_math_objects(doc)) == 1
    sel = text.createTextCursor()
    sel.gotoStart(False)
    sel.gotoEndOfParagraph(True)
    doc.getCurrentController().select(sel)
    refused = MathConvertSelection().execute(tctx)
    assert refused["status"] == "error" and refused["code"] == "SELECTION_HAS_OBJECT", refused
    assert len(iter_writer_math_objects(doc)) == 1


@native_test
@with_native_doc("writer")
def test_math_recompile_all_batch_uno(ctx: Any, doc: Any) -> None:
    from unittest.mock import patch

    from plugin.writer.math.math_mml_convert import MathConversionResult
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html_replace.replace_full_document(doc, ctx, r"<p>a \(x+1\) and \(\frac{1}{2}\) and <math><mi>y</mi></math></p>")
    hits_before = iter_writer_math_objects(doc)
    assert [h.source_tex for h in hits_before] == ["x+1", r"\frac{1}{2}", None], hits_before
    current = {h.source_tex: h.starmath for h in hits_before if h.source_tex}
    converted_from = []

    def fake_convert(_ctx, tex, *, display_block=False):
        converted_from.append(tex)
        upgraded = "z = 9" if tex == "x+1" else current[tex]
        return MathConversionResult(True, upgraded, None)

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    with patch("plugin.writer.math.tools.convert_latex_to_starmath", side_effect=fake_convert):
        res = MathRecompileAll().execute(tctx)
    assert res["status"] == "ok", res
    assert (res["recompiled"], res["unchanged"], res["skipped_no_provenance"], res["failed"]) == (1, 1, 1, 0), res
    assert converted_from == ["x+1", r"\frac{1}{2}"], converted_from
    hits_after = iter_writer_math_objects(doc)
    assert hits_after[0].starmath == "z = 9" and hits_after[0].source_tex == "x+1", hits_after[0]
    assert hits_after[1].starmath == current[r"\frac{1}{2}"]
    assert hits_after[2].starmath == hits_before[2].starmath and hits_after[2].source_tex is None

    # Force rewrites even when the reconversion is identical.
    with patch("plugin.writer.math.tools.convert_latex_to_starmath", side_effect=lambda _c, tex, *, display_block=False: MathConversionResult(True, current[tex], None)):
        forced = MathRecompileAll().execute(tctx, force=True)
    assert (forced["recompiled"], forced["unchanged"]) == (2, 0), forced


@native_test
@with_native_doc("writer")
def test_math_hints_persist_and_appear_in_chat_context_uno(ctx: Any, doc: Any) -> None:
    import os
    import tempfile

    from plugin.doc.document_helpers import get_document_context_for_chat
    from plugin.framework.uno_context import create_property_value, get_desktop
    from plugin.framework.url_utils import path_to_file_url

    doc.getText().setString("Body text.")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    assert MathHintsGet().execute(tctx)["hints"] is None

    set_res = MathHintsSet().execute(tctx, hints=r"Use \bm{} for bold vectors")
    assert set_res == {"status": "ok", "hints": r"Use \bm{} for bold vectors"}, set_res
    context = get_document_context_for_chat(doc, 4000, ctx=ctx)
    assert r"Document math hints (apply to formulas in this document): Use \bm{} for bold vectors" in context, context

    fd, path = tempfile.mkstemp(suffix=".odt", prefix="hints-test-", dir="/tmp/opencode")
    os.close(fd)
    try:
        doc.storeToURL(path_to_file_url(path), (create_property_value("FilterName", "writer8"), create_property_value("Overwrite", True)))
        doc2 = get_desktop(ctx).loadComponentFromURL(path_to_file_url(path), "_blank", 0, (create_property_value("Hidden", True),))
        assert doc2 is not None
        try:
            tctx2 = TestingFactory.create_context(doc=doc2, ctx=ctx, env="native")
            assert MathHintsGet().execute(tctx2)["hints"] == r"Use \bm{} for bold vectors"
            cleared = MathHintsSet().execute(tctx2, hints="")
            assert cleared == {"status": "ok", "hints": None}, cleared
            assert MathHintsGet().execute(tctx2)["hints"] is None
        finally:
            TestingFactory.close_doc(doc2)
    finally:
        os.unlink(path)


def _image_config(enabled=True, latex="", dvisvgm="", dvipng=""):
    values = {"latex_image_fallback_enabled": enabled, "latex_image_latex_path": latex, "latex_image_dvisvgm_path": dvisvgm, "latex_image_dvipng_path": dvipng}
    return lambda key: values.get(key)


@native_test
@with_native_doc("writer")
def test_math_latex_to_image_disabled_by_default_uno(ctx: Any, doc: Any) -> None:
    from unittest.mock import patch

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    with patch("plugin.writer.math.tools.get_config", side_effect=_image_config(enabled=False)):
        res = MathLatexToImage().execute(tctx, latex="x+1")
    assert res["status"] == "error" and res["code"] == "MATH_IMAGE_DISABLED", res
    assert doc.getGraphicObjects().getElementNames() == ()


@native_test
@with_native_doc("writer")
def test_math_latex_to_image_png_real_toolchain_uno(ctx: Any, doc: Any) -> None:
    import shutil
    from unittest.mock import patch

    if not (shutil.which("latex") and shutil.which("dvipng")):
        return  # No TeX toolchain on this machine; fake-binary SVG test below covers plumbing.
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    with patch("plugin.writer.math.tools.get_config", side_effect=_image_config()):
        res = MathLatexToImage().execute(tctx, latex=r"\frac{1}{2}", format="png", dpi=150)
    assert res["status"] == "ok" and res["format"] == "png", res
    names = list(doc.getGraphicObjects().getElementNames())
    assert len(names) == 1, names
    graphic = doc.getGraphicObjects().getByName(names[0])
    assert graphic.getPropertyValue("Title").startswith("WA-TeX:")
    from plugin.writer.math.legacy_texmaths import iter_legacy_tex_graphics

    assert iter_legacy_tex_graphics(doc) == []


@native_test
@with_native_doc("writer")
def test_math_latex_to_image_svg_fake_toolchain_uno(ctx: Any, doc: Any) -> None:
    import os
    import tempfile
    from unittest.mock import patch

    tmp = tempfile.mkdtemp(prefix="wa-fake-tex-", dir="/tmp/opencode")
    latex_fake = os.path.join(tmp, "latex")
    dvisvgm_fake = os.path.join(tmp, "dvisvgm")
    with open(latex_fake, "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\nprintf x > doc.dvi\n")
    with open(dvisvgm_fake, "w", encoding="utf-8") as fh:
        fh.write('#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in -o) shift; printf \'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50" viewBox="0 0 100 50"><rect x="5" y="5" width="90" height="40" fill="blue"/></svg>\' > "$1";; esac; shift; done\n')
    os.chmod(latex_fake, 0o755)
    os.chmod(dvisvgm_fake, 0o755)

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    with patch("plugin.writer.math.tools.get_config", side_effect=_image_config(latex=latex_fake, dvisvgm=dvisvgm_fake)):
        res = MathLatexToImage().execute(tctx, latex="x+1", format="svg")
    assert res["status"] == "ok" and res["format"] == "svg", res
    names = list(doc.getGraphicObjects().getElementNames())
    assert len(names) == 1, names
    graphic = doc.getGraphicObjects().getByName(names[0])
    assert graphic.getPropertyValue("Title").startswith("WA-TeX:x+1")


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


@native_test
def test_math_document_get_set_round_trip_uno(ctx: Any) -> None:
    """Standalone Math (.odf) documents: read/set the Formula property through the tools."""
    from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
    from plugin.framework.uno_context import get_desktop

    desktop = get_desktop(ctx)
    assert desktop is not None
    doc = load_scratch_document(desktop, "private:factory/smath")
    assert doc is not None
    try:
        doc.Formula = "x + 1"
        tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native", doc_type="math")

        got = MathDocumentGet().execute(tctx)
        assert got["status"] == "ok" and got["formula"] == "x + 1", got

        set_latex = MathDocumentSet().execute(tctx, latex=r"\frac{1}{2}")
        assert set_latex["status"] == "ok" and "frac" in set_latex["starmath"], set_latex
        reread = MathDocumentGet().execute(tctx)
        assert "frac" in reread["formula"], reread
        assert doc.Formula == reread["formula"]

        set_raw = MathDocumentSet().execute(tctx, formula="a^2 + b^2 = c^2")
        assert set_raw["status"] == "ok" and doc.Formula == "a^2 + b^2 = c^2", set_raw

        both = MathDocumentSet().execute(tctx, formula="y", latex="y")
        assert both["code"] == "INVALID_PARAM" and doc.Formula == "a^2 + b^2 = c^2", both
    finally:
        close_scratch_document(doc)


@native_test
def test_math_document_properties_get_set_uno(ctx: Any) -> None:
    """Standalone Math typography/layout properties round-trip through the tools."""
    from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
    from plugin.framework.uno_context import get_desktop

    desktop = get_desktop(ctx)
    assert desktop is not None
    doc = load_scratch_document(desktop, "private:factory/smath")
    assert doc is not None
    try:
        doc.Formula = "x + 1"
        tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native", doc_type="math")

        got = MathDocumentPropertiesGet().execute(tctx)
        assert got["status"] == "ok", got
        props = got["properties"]
        assert props["alignment"] == "center", props
        assert props["base_font_height"] == 12, props
        assert props["syntax_version"] == 5, props
        assert props["relative_spacing"] == 10, props
        assert isinstance(props["font_name_math"], str) and props["font_name_math"], props

        bad = MathDocumentPropertiesSet().execute(tctx, properties={"base_font_height": 20, "alignment": "diagonal"})
        assert bad["code"] == "INVALID_PARAM", bad
        reread = MathDocumentPropertiesGet().execute(tctx)
        assert reread["properties"]["base_font_height"] == 12, reread

        changed = MathDocumentPropertiesSet().execute(tctx, properties={"alignment": "left", "greek_char_style": "italic", "base_font_height": 14, "relative_spacing": 25, "is_text_mode": True, "left_margin": 250})
        assert changed["status"] == "ok", changed

        after = MathDocumentPropertiesGet().execute(tctx)
        p2 = after["properties"]
        assert p2["alignment"] == "left" and p2["greek_char_style"] == "italic", p2
        assert p2["base_font_height"] == 14 and p2["relative_spacing"] == 25, p2
        assert p2["is_text_mode"] is True and p2["left_margin"] == 250, p2
        assert doc.getPropertyValue("Alignment") == 0
    finally:
        close_scratch_document(doc)


@native_test
@with_native_doc("writer")
def test_math_replace_by_starmath_uno(ctx: Any, doc: Any) -> None:
    html_replace.replace_full_document(doc, ctx, r"<p>half \(\frac{1}{2}\)</p>")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")

    replaced = MathReplace().execute(tctx, index=0, starmath="{ frac { x } { y } }")
    assert replaced["status"] == "ok" and "frac" in replaced["starmath"], replaced

    relisted = MathList().execute(tctx)
    assert relisted["count"] == 1 and "frac" in relisted["formulas"][0]["starmath"], relisted

    both = MathReplace().execute(tctx, index=0, latex="y", starmath="y")
    assert both["code"] == "INVALID_PARAM", both


@native_test
@with_native_doc("writer")
def test_get_math_in_range_and_targeted_replace_uno(ctx: Any, doc: Any) -> None:
    html_replace.replace_full_document(doc, ctx, r"<p>half \(\frac{1}{2}\)</p><p>square \(x^2\)</p>")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    listed = MathList().execute(tctx)
    assert listed["count"] == 2, listed

    # Bookmark over the first paragraph by the production recipe (Name before absorb-insert).
    text = doc.getText()
    para = text.createEnumeration().nextElement()
    rng = text.createTextCursorByRange(para.getStart())
    rng.gotoEndOfParagraph(True)
    bookmark = doc.createInstance("com.sun.star.text.Bookmark")
    bookmark.Name = "Eq1"
    text.insertTextContent(rng, bookmark, True)

    in_range = GetMathInRange().execute(tctx, bookmark="Eq1")
    assert in_range["status"] == "ok" and in_range["count"] == 1 and in_range["formulas"][0]["index"] == 0, in_range

    replaced = MathReplace().execute(tctx, bookmark="Eq1", starmath="{ frac { x } { y } }")
    assert replaced["status"] == "ok" and replaced["index"] == 0 and "frac" in replaced["starmath"], replaced

    # Signature targeting by the second formula's current StarMath.
    current = MathList().execute(tctx)
    signature = current["formulas"][1]["starmath"]
    by_sig = MathReplace().execute(tctx, signature=signature, starmath="a + b")
    assert by_sig["status"] == "ok" and by_sig["index"] == 1, by_sig

    # Selection targeting: select the second paragraph through the view cursor.
    paras = list(text.createEnumeration())
    second = paras[1]
    view_cursor = doc.getCurrentController().getViewCursor()
    view_cursor.gotoRange(second.getEnd(), False)
    view_cursor.gotoRange(second.getStart(), True)
    selected = GetMathInRange().execute(tctx, selection=True)
    assert selected["status"] == "ok" and [f["index"] for f in selected["formulas"]] == [1], selected

    missing = GetMathInRange().execute(tctx, bookmark="NoSuchBookmark")
    assert missing["code"] == "BOOKMARK_NOT_FOUND", missing


@native_test
@with_native_doc("writer")
def test_math_list_and_replace_in_table_cell_uno(ctx: Any, doc: Any) -> None:
    """Formulas inside table cells are listed and replaceable like body formulas."""
    from plugin.writer.math.math_mml_convert import convert_latex_to_starmath, insert_writer_math_formula

    text = doc.getText()
    cursor = text.createTextCursor()
    text.insertString(cursor, "intro ", False)
    conv = convert_latex_to_starmath(ctx, "x + 1", display_block=False)
    assert conv.ok, conv.error_message
    insert_writer_math_formula(doc, cursor, conv.starmath, display_block=False, source_tex="x + 1")

    table = doc.createInstance("com.sun.star.text.TextTable")
    table.initialize(1, 1)
    text.insertTextContent(cursor, table, False)
    cell_text = table.getCellByName("A1").getText()
    cell_cursor = cell_text.createTextCursor()
    cell_text.insertString(cell_cursor, "cell ", False)
    conv2 = convert_latex_to_starmath(ctx, r"\frac{1}{2}", display_block=False)
    assert conv2.ok, conv2.error_message
    insert_writer_math_formula(doc, cell_cursor, conv2.starmath, display_block=False, source_tex=r"\frac{1}{2}")

    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    listed = MathList().execute(tctx)
    assert listed["status"] == "ok" and listed["count"] == 2, listed
    assert "frac" in listed["formulas"][1]["starmath"], listed

    replaced = MathReplace().execute(tctx, index=1, starmath="{ frac { x } { y } }")
    assert replaced["status"] == "ok" and "frac" in replaced["starmath"], replaced
    relisted = MathList().execute(tctx)
    assert "x" in relisted["formulas"][1]["starmath"] and "y" in relisted["formulas"][1]["starmath"], relisted
