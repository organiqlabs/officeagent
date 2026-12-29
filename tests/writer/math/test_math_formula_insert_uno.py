# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests for MathML-aware HTML import into Writer."""

from __future__ import annotations

from typing import Any

from plugin.doc.text_helpers import iter_elements
from plugin.framework.uno_context import enum_has_more, uno_same
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from plugin.writer import html_insert, html_replace
from plugin.writer.math.math_mml_convert import MATH_CLSID, convert_mathml_to_starmath, insert_writer_math_formula
from tests.writer.doc_builders import accept_all_changes, body_paragraphs, body_texts, reject_all_changes
from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK


def _merged_portions(para: Any) -> list[str]:
    """Text runs and ``"Frame"`` markers of *para*, skipping redline marks and empty runs.

    Adjacent text runs are joined, because Reject All can leave a paragraph's text split
    across portions at a former redline boundary.
    """
    out: list[str] = []
    for p in iter_elements(para.createEnumeration()):
        ptype = p.getPropertyValue("TextPortionType")
        if ptype == "Redline":
            continue
        if ptype == "Frame":
            out.append("Frame")
        elif s := p.getString():
            if out and out[-1] != "Frame":
                out[-1] += s
            else:
                out.append(s)
    return out


def _embed_count(doc: Any) -> int:
    eo = doc.getEmbeddedObjects()
    return len(eo.getElementNames())


def _first_math_formula(doc: Any) -> str:
    eo = doc.getEmbeddedObjects()
    names = eo.getElementNames()
    for n in names:
        obj = eo.getByName(n)
        try:
            if str(getattr(obj, "CLSID", "")).lower() == MATH_CLSID.lower():
                inner = obj.getEmbeddedObject()
                return str(inner.Formula)
        except Exception:
            continue
    return ""


@native_test
@with_native_doc("writer")
def test_convert_mathml_to_starmath_fraction(ctx: Any, doc: Any) -> None:
    mml = '<math xmlns="http://www.w3.org/1998/Math/MathML"><mrow><mi>x</mi><mo>=</mo><mfrac><mn>1</mn><mn>2</mn></mfrac></mrow></math>'
    res = convert_mathml_to_starmath(ctx, mml)
    assert res.ok, res.error_message
    assert res.starmath.strip() == "{ x = { frac { 1 } { 2 } } }", res.starmath


@native_test
@with_native_doc("writer")
def test_replace_full_document_html_plus_inline_math(ctx: Any, doc: Any) -> None:
    html = '<p>Hello</p><math xmlns="http://www.w3.org/1998/Math/MathML"><mrow><mi>t</mi></mrow></math><p>World</p>'
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) >= 1
    body = doc.getText().getString()
    assert "Hello" in body
    assert "World" in body


@native_test
@with_native_doc("writer")
def test_insert_formula_readable_formula_property(ctx: Any, doc: Any) -> None:
    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)

    insert_writer_math_formula(doc, cur, "a + b", display_block=False)
    assert _embed_count(doc) >= 1
    f = _first_math_formula(doc)
    assert "a" in f and "b" in f


@native_test
@with_native_doc("writer")
def test_display_math_inserts_embed(ctx: Any, doc: Any) -> None:
    m = '<math display="block" xmlns="http://www.w3.org/1998/Math/MathML"><mrow><mi>z</mi></mrow></math>'
    html_replace.replace_full_document(doc, ctx, m)
    assert _embed_count(doc) >= 1


@native_test
@with_native_doc("writer")
def test_apply_document_content_end_with_mathml(ctx: Any, doc: Any) -> None:
    """End-to-end: ``apply_content`` tool on a hidden doc with MathML HTML."""
    from plugin.app import get_services, get_tools
    from plugin.framework.tool import ToolContext

    text = doc.getText()
    text.setString("")
    ctx_tool = ToolContext(doc, ctx, "writer", get_services(), "test")
    content = '<p>Intro</p><math xmlns="http://www.w3.org/1998/Math/MathML"><mrow><mi>q</mi></mrow></math><p>Outro</p>'
    res = get_tools().execute("apply_content", ctx_tool, content=content, target="end")
    assert res.get("status") == "ok", res
    body = doc.getText().getString()
    assert "Intro" in body and "Outro" in body
    assert _embed_count(doc) >= 1


@native_test
@with_native_doc("writer")
def test_replace_full_document_tex_inline(ctx: Any, doc: Any) -> None:
    html = r"<p>Hi</p><p>\(x^2\)</p><p>Bye</p>"
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) >= 1
    body = doc.getText().getString()
    assert "Hi" in body and "Bye" in body


@native_test
@with_native_doc("writer")
def test_replace_full_document_tex_display_dollars(ctx: Any, doc: Any) -> None:
    html = r"<p>Intro</p>$$\frac{1}{2}$$<p>Outro</p>"
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) >= 1
    body = doc.getText().getString()
    assert "Intro" in body and "Outro" in body


@native_test
@with_native_doc("writer")
def test_replace_full_document_chemistry_notation(ctx: Any, doc: Any) -> None:
    """mhchem ``\\ce{...}`` expands to scripted StarMath instead of a literal ``\\ce``."""
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html_replace.replace_full_document(doc, ctx, r"<p>Acid: \(\ce{H2SO4}\) and \(\ce{SO4^{2-}}\)</p>")
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 2, hits
    # StarMath scripts are the _ and ^ operators: { H _ 2 S O _ 4 }.
    assert "_ 2" in hits[0].starmath and "_ 4" in hits[0].starmath and r"\ce" not in hits[0].starmath, hits[0].starmath
    assert "_ 4" in hits[1].starmath and "^" in hits[1].starmath, hits[1].starmath


@native_test
@with_native_doc("writer")
def test_replace_full_document_mathjax_chtml(ctx: Any, doc: Any) -> None:
    """MathJax CHTML (mjx-* DOM, no <math>/TeX markers) imports as an editable formula."""
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html = '<p>Before <mjx-container class="MathJax" jax="CHTML" display="false"><mjx-math><mjx-mrow><mjx-msub><mjx-mi>x</mjx-mi><mjx-mn>1</mjx-mn></mjx-msub><mjx-mo>+</mjx-mo><mjx-mfrac><mjx-mn>1</mjx-mn><mjx-mn>2</mjx-mn></mjx-mfrac></mjx-mrow></mjx-math></mjx-container> after</p>'
    html_replace.replace_full_document(doc, ctx, html)
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1, hits
    assert "_ 1" in hits[0].starmath and "frac" in hits[0].starmath, hits[0].starmath
    assert "Before" in doc.getText().getString() and "after" in doc.getText().getString()


@native_test
@with_native_doc("writer")
def test_replace_full_document_katex_html_only(ctx: Any, doc: Any) -> None:
    """KaTeX HTML-only output (no <math>) reconstructs to an editable formula."""
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html = (
        "<p>Energy "
        '<span class="katex"><span class="katex-html" aria-hidden="true"><span class="base">'
        '<span class="strut" style="height:0.7em"></span>'
        '<span class="mord mathnormal">E</span>'
        '<span class="msupsub"><span class="vlist-t"><span class="vlist-r"><span class="vlist" style="height:0.7em">'
        '<span class="sup2"><span class="mord">2</span></span>'
        "</span></span></span></span>"
        "</span></span></span>"
        " total</p>"
    )
    html_replace.replace_full_document(doc, ctx, html)
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1, hits
    assert "^" in hits[0].starmath and "E" in hits[0].starmath, hits[0].starmath
    assert "Energy" in doc.getText().getString() and "total" in doc.getText().getString()


@native_test
@with_native_doc("writer")
def test_replace_full_document_mixed_mathml_and_tex(ctx: Any, doc: Any) -> None:
    html = (
        r"<p>A</p>"
        r'<math xmlns="http://www.w3.org/1998/Math/MathML"><mrow><mi>t</mi></mrow></math>'
        r"<p>B</p>"
        r"\(y\)"
        r"<p>C</p>"
    )
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) >= 2
    body = doc.getText().getString()
    assert "A" in body and "B" in body and "C" in body


@native_test
@with_native_doc("writer")
def test_insert_formula_display_block_centered_and_keeps_alignment(ctx: Any, doc: Any) -> None:
    for initial_adjust in (None, 1):
        text = doc.getText()
        text.setString("")
        cur = text.createTextCursor()
        cur.gotoEnd(False)

        text.insertString(cur, "Before", False)
        if initial_adjust is not None:
            cur.setPropertyValue("ParaAdjust", initial_adjust)
        insert_writer_math_formula(doc, cur, "x = y", display_block=True)
        text.insertString(cur, "After", False)

        paragraphs = []
        enum = text.createEnumeration()
        while enum_has_more(enum):
            p = enum.nextElement()
            if p.supportsService("com.sun.star.text.Paragraph"):
                paragraphs.append(p)

        assert len(paragraphs) == 3, f"Expected 3 paragraphs, got {len(paragraphs)}"
        assert paragraphs[0].getString() == "Before"
        assert paragraphs[2].getString() == "After"
        assert paragraphs[1].getPropertyValue("ParaAdjust") == 3  # Center
        # Trailing paragraph keeps the alignment it had before the formula.
        assert paragraphs[2].getPropertyValue("ParaAdjust") == paragraphs[0].getPropertyValue("ParaAdjust")
        if initial_adjust is not None:
            assert paragraphs[0].getPropertyValue("ParaAdjust") == initial_adjust
            assert paragraphs[2].getPropertyValue("ParaAdjust") == initial_adjust  # Right (not 0)


@native_test
@with_native_doc("writer")
def test_recorded_formula_inserts_reject_and_accept_uno(ctx: Any, doc: Any) -> None:
    text = doc.getText()
    text.setString("hello")
    doc.setPropertyValue("RecordChanges", True)
    try:
        # Formula-only insert -> Reject removes it.
        cur = text.createTextCursor()
        cur.gotoEnd(False)
        insert_writer_math_formula(doc, cur, "x^2", display_block=False)
        assert _embed_count(doc) == 1
        reject_all_changes(doc, ctx)
        assert _embed_count(doc) == 0
        assert text.getString() == "hello"

        # Inline formula with surrounding text -> Accept keeps "pre" / Frame / "post" order.
        text.setString("")
        cur = text.createTextCursor()
        html_replace.replace_single_range_with_content(doc, cur, "<p>pre \\(a + b\\) post</p>", ctx)
        assert _embed_count(doc) == 1
        accept_all_changes(doc, ctx)
        assert _embed_count(doc) == 1
        para = text.createEnumeration().nextElement()
        portions = []
        pe = para.createEnumeration()
        while enum_has_more(pe):
            p = pe.nextElement()
            ptype = p.getPropertyValue("TextPortionType")
            if ptype == "Frame":
                portions.append("Frame")
            elif p.getString():
                portions.append(p.getString())
        assert [p.strip() for p in portions] == ["pre", "Frame", "post"], portions

        # Display formula -> Reject removes it.
        cur = text.createTextCursor()
        cur.gotoEnd(False)
        insert_writer_math_formula(doc, cur, "c = d", display_block=True)
        assert _embed_count(doc) == 2
        reject_all_changes(doc, ctx)
        assert _embed_count(doc) == 1
    finally:
        doc.setPropertyValue("RecordChanges", False)


@native_test
@with_native_doc("writer")
def test_apply_content_inline_math_keeps_space_after_formula_uno(ctx: Any, doc: Any) -> None:
    from plugin.app import get_services, get_tools
    from plugin.framework.tool import ToolContext

    text = doc.getText()
    ctx_tool = ToolContext(doc, ctx, "writer", get_services(), "test")

    for rec in (False, True):
        text.setString("")
        doc.setPropertyValue("RecordChanges", rec)
        try:
            res = get_tools().execute("apply_content", ctx_tool, content=r"<p>pre \(x\) post</p>", target="end")
            assert res.get("status") == "ok", res
            para_portions = []
            te = text.createEnumeration()
            while enum_has_more(te):
                para = te.nextElement()
                if not para.supportsService("com.sun.star.text.Paragraph"):
                    continue
                portions = []
                pe = para.createEnumeration()
                while enum_has_more(pe):
                    p = pe.nextElement()
                    ptype = p.getPropertyValue("TextPortionType")
                    if ptype == "Frame":
                        portions.append("Frame")
                    elif p.getString():
                        portions.append(p.getString())
                if "Frame" in portions:
                    para_portions = portions
                    break
            assert "Frame" in para_portions, (rec, text.getString())
            frame_idx = para_portions.index("Frame")
            assert para_portions[frame_idx + 1 :] == [" post"], para_portions
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0
                assert text.getString() == ""
        finally:
            doc.setPropertyValue("RecordChanges", False)


@native_test
@with_native_doc("writer")
def test_mathml_without_default_xmlns_converts_uno(ctx: Any, doc: Any) -> None:
    for mml in ("<math><mi>x</mi><mo>+</mo><mi>y</mi></math>", "<math xmlns=''><mi>x</mi><mo>+</mo><mi>y</mi></math>"):
        res = convert_mathml_to_starmath(ctx, mml)
        assert res.ok, res.error_message
        assert res.starmath.strip() == "x + y", res.starmath

    html_replace.replace_full_document(doc, ctx, "<p>a <math><mi>x</mi><mo>+</mo><mi>y</mi></math> b</p>")
    assert _embed_count(doc) == 1
    assert _first_math_formula(doc).strip() == "x + y"
    assert "[Math import failed]" not in doc.getText().getString()


@native_test
@with_native_doc("writer")
def test_failed_mathml_retries_tex_annotation_uno(ctx: Any, doc: Any) -> None:
    """Presentation MathML LibreOffice rejects falls back to its x-tex annotation."""
    annotation = '<annotation encoding="application/x-tex">x+1</annotation>'
    for mml in (
        f"<math>{annotation}</math>",
        f'<math display="block">{annotation}</math>',
        f"<math><foo>x</foo>{annotation}</math>",
        f"<math><mi>x</mo>{annotation}</math>",
        f"<math><semantics>{annotation}</semantics></math>",
    ):
        res = convert_mathml_to_starmath(ctx, mml)
        assert res.ok, (mml, res.error_message)
        assert res.starmath.replace(" ", "").strip("{}") == "x+1", (mml, res.starmath)

    # A non-TeX annotation cannot rescue a failed import.
    res = convert_mathml_to_starmath(ctx, '<math><foo>x</foo><annotation encoding="text/plain">x+1</annotation></math>')
    assert not res.ok, res.starmath

    # Working presentation MathML still wins over the annotation's different TeX.
    res = convert_mathml_to_starmath(ctx, '<math><mrow><mi>x</mi></mrow><annotation encoding="application/x-tex">y+1</annotation></math>')
    assert res.ok, res.error_message
    assert res.starmath.strip() == "x", res.starmath


@native_test
@with_native_doc("writer")
def test_replace_full_document_failed_mathml_uses_tex_annotation_uno(ctx: Any, doc: Any) -> None:
    """A failed MathML segment inserts the annotation TeX as a formula, not fallback text."""
    html = (
        "<p>Before "
        '<math><foo>x</foo><annotation encoding="application/x-tex">\\frac{1}{2}</annotation></math>'
        " after</p>"
    )
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) == 1
    assert "frac" in _first_math_formula(doc), _first_math_formula(doc)
    body = doc.getText().getString()
    assert "[Math import failed]" not in body
    assert "Before" in body and "after" in body


@native_test
@with_native_doc("writer")
def test_mtable_and_multiline_mathml_policy_uno(ctx: Any, doc: Any) -> None:
    """<mtable>/<mstack> become matrix{...}; braced LO lines become stack{...}; fragments flatten."""
    cases = {
        "<math><mtable><mtr><mtd><mi>a</mi></mtd><mtd><mi>b</mi></mtd></mtr><mtr><mtd><mi>c</mi></mtd><mtd><mi>d</mi></mtd></mtr></mtable></math>": "matrix{ a # b ## c # d }",
        "<math><mtable><mtr><mtd><mrow><mi>x</mi><mo>=</mo><mi>a</mi><mo>+</mo><mi>b</mi></mrow></mtd></mtr><mtr><mtd><mrow><mi>y</mi><mo>=</mo><mi>c</mi></mrow></mtd></mtr></mtable></math>": "matrix{ { x = a + b } ## { y = c } }",
        "<math><mrow><mi>x</mi><mo>=</mo><mi>a</mi></mrow><mrow><mi>y</mi><mo>=</mo><mi>c</mi></mrow></math>": "stack { { x = a } # { y = c } }",
        "<math><mstack><msrow><mn>1</mn><mn>2</mn></msrow><msrow><mn>3</mn><mn>4</mn></msrow></mstack></math>": "matrix{ 1 # 2 ## 3 # 4 }",
        "<math><mi>x</mi><mo>=</mo><mi>a</mi><mrow><mi>y</mi></mrow></math>": "x = a y",
    }
    for mml, expected in cases.items():
        res = convert_mathml_to_starmath(ctx, mml)
        assert res.ok, (mml, res.error_message)
        assert res.starmath == expected, (mml, res.starmath)
        assert "newline" not in res.starmath


@native_test
@with_native_doc("writer")
def test_multiline_mathml_renders_multiline_embed_uno(ctx: Any, doc: Any) -> None:
    """A converted multi-row formula embeds multi-line (taller than a flat control)."""
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html = (
        "<p>Before "
        "<math><mrow><mi>x</mi><mo>=</mo><mi>a</mi></mrow><mrow><mi>y</mi><mo>=</mo><mi>c</mi></mrow></math>"
        " after</p>"
    )
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) == 1
    assert _first_math_formula(doc) == "stack { { x = a } # { y = c } }", _first_math_formula(doc)
    body = doc.getText().getString()
    assert "[Math import failed]" not in body
    assert "Before" in body and "after" in body

    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)
    insert_writer_math_formula(doc, cur, "x = a", display_block=False)
    heights = [hit.embed.getSize().Height for hit in iter_writer_math_objects(doc)]
    assert len(heights) == 2, heights
    assert heights[0] > heights[1] * 3 // 2, heights


@native_test
@with_native_doc("writer")
def test_latex_aligned_family_becomes_matrix_uno(ctx: Any, doc: Any) -> None:
    """aligned/align/gathered TeX converts as matrix rows instead of failing."""
    from plugin.writer.math.math_mml_convert import convert_latex_to_starmath

    expected_aligned = "matrix{ x # { = a + b } ## y # { = c } }"
    for tex in (
        r"\begin{aligned} x &= a+b \\ y &= c \end{aligned}",
        r"\begin{align} x &= a+b \\ y &= c \end{align}",
        r"\begin{aligned} x &= a+b \\[4pt] y &= c \end{aligned}",
    ):
        res = convert_latex_to_starmath(ctx, tex)
        assert res.ok, (tex, res.error_message)
        assert res.starmath == expected_aligned, (tex, res.starmath)
        assert "newline" not in res.starmath

    res = convert_latex_to_starmath(ctx, r"\begin{gathered} x = a+b \\ y = c \end{gathered}")
    assert res.ok, res.error_message
    assert res.starmath.startswith("matrix{"), res.starmath
    assert "##" in res.starmath and "newline" not in res.starmath, res.starmath

    # End-to-end: display TeX aligned block in a document.
    html = r"<p>Before \[ \begin{aligned} x &= a+b \\ y &= c \end{aligned} \] after</p>"
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) == 1
    assert _first_math_formula(doc) == expected_aligned, _first_math_formula(doc)
    assert "[Math import failed]" not in doc.getText().getString()


@native_test
@with_native_doc("writer")
def test_failed_mathml_fallback_text_is_readable_uno(ctx: Any, doc: Any) -> None:
    """Failed MathML shows readable source text, not raw markup, in the document."""
    html = '<p>Before <math><annotation encoding="text/plain">x+1</annotation></math> after</p>'
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) == 0
    body = doc.getText().getString()
    assert "[Math import failed] x+1" in body, body
    assert "<math>" not in body and "<annotation" not in body, body
    assert "Before" in body and "after" in body


@native_test
@with_native_doc("writer")
def test_inline_formula_embed_sizes_reflect_content_uno(ctx: Any, doc: Any) -> None:
    """Inline embeds size to content: a fraction paints taller than a flat formula."""
    from plugin.writer.math.math_mml_export import iter_writer_math_objects

    html = (
        "<p>a <math><mi>x</mi><mo>+</mo><mi>y</mi></math> b</p>"
        "<p>a <math><mfrac><mn>1</mn><mn>2</mn></mfrac></math> b</p>"
    )
    html_replace.replace_full_document(doc, ctx, html)
    assert _embed_count(doc) == 2
    assert "[Math import failed]" not in doc.getText().getString()
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 2, hits
    flat_h, frac_h = (hit.embed.getSize().Height for hit in hits)
    assert frac_h > flat_h, (flat_h, frac_h)


@native_test
@with_native_doc("writer")
def test_source_tex_provenance_survives_save_and_export_uno(ctx: Any, doc: Any) -> None:
    """Annotation/TeX source persists on the embed and wins over reconstruction."""
    import os
    import tempfile

    from plugin.framework.uno_context import create_property_value, get_desktop
    from plugin.framework.url_utils import path_to_file_url
    from plugin.writer.math.math_mml_export import inject_math_tex_into_html, iter_writer_math_objects

    annotated = r'<p>Before <math><foo>q</foo><annotation encoding="application/x-tex">\dfrac{1}{2}</annotation></math> after</p>'
    html_replace.replace_full_document(doc, ctx, annotated)
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1, hits
    assert hits[0].source_tex == r"\dfrac{1}{2}", hits[0]

    # TeX-delimiter segments preserve their TeX the same way.
    html_replace.replace_full_document(doc, ctx, r"<p>Before $\dfrac{3}{4}$ after</p>")
    hits = iter_writer_math_objects(doc)
    assert len(hits) == 1 and hits[0].source_tex == r"\dfrac{3}{4}", hits

    html_replace.replace_full_document(doc, ctx, annotated)
    out = inject_math_tex_into_html(doc, ctx, '<p><math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi></math></p>')
    assert r"$\dfrac{1}{2}$" in out, out

    fd, path = tempfile.mkstemp(suffix=".odt", prefix="prov-test-", dir="/tmp/opencode")
    os.close(fd)
    try:
        doc.storeToURL(path_to_file_url(path), (create_property_value("FilterName", "writer8"), create_property_value("Overwrite", True)))
        doc2 = get_desktop(ctx).loadComponentFromURL(path_to_file_url(path), "_blank", 0, (create_property_value("Hidden", True),))
        assert doc2 is not None
        try:
            reloaded = iter_writer_math_objects(doc2)
            assert len(reloaded) == 1, reloaded
            assert reloaded[0].source_tex == r"\dfrac{1}{2}", reloaded[0]
        finally:
            doc2.close(True)
    finally:
        os.unlink(path)


@native_test
@with_native_doc("writer")
def test_math_list_and_replace_use_preserved_source_tex_uno(ctx: Any, doc: Any) -> None:
    from plugin.app import get_services
    from plugin.framework.tool import ToolContext
    from plugin.writer.math.math_mml_export import iter_writer_math_objects
    from plugin.writer.math.tools import MathList, MathReplace

    html_replace.replace_full_document(doc, ctx, r"<p>Before $\dfrac{1}{2}$ after</p>")
    tool_ctx = ToolContext(doc, ctx, "writer", get_services(), "test")
    listed = MathList().execute(tool_ctx)
    assert listed["status"] == "ok", listed
    assert listed["formulas"][0]["latex"] == r"\dfrac{1}{2}", listed

    replaced = MathReplace().execute(tool_ctx, index=0, latex=r"\frac{9}{8}")
    assert replaced["status"] == "ok", replaced
    hits = iter_writer_math_objects(doc)
    assert hits[0].source_tex == r"\frac{9}{8}", hits[0]
    assert "9" in hits[0].starmath, hits[0].starmath


@native_test
@with_native_doc("writer")
def test_mixed_math_import_paragraphs_styles_lists_cells_and_inline_uno(ctx: Any, doc: Any) -> None:
    from unittest.mock import patch

    from plugin.app import get_services, get_tools
    from plugin.framework.tool import ToolContext
    from plugin.writer.math.math_mml_convert import MathConversionResult

    text = doc.getText()
    ctx_tool = ToolContext(doc, ctx, "writer", get_services(), "test")

    def _clear_untracked() -> None:
        doc.setPropertyValue("RecordChanges", False)
        text.setString("")
        for i in range(doc.getTextTables().getCount() - 1, -1, -1):
            text.removeTextContent(doc.getTextTables().getByIndex(i))
        doc.setPropertyValue("RecordChanges", rec)

    for rec in (False, True):
        # Recording opens an absorb break at target='end' so Reject keeps the empty doc's style.
        extra = 1 if rec else 0
        try:
            # 1. Multiple formulas in one paragraph -> 1 paragraph with exact order
            _clear_untracked()
            r1 = get_tools().execute("apply_content", ctx_tool, content=r"<p>pre \(x\) and \(y\) post</p>", target="end")
            assert r1.get("status") == "ok", r1
            assert _embed_count(doc) == 2
            paras1 = body_paragraphs(text)
            assert len(paras1) == 1 + extra
            assert _merged_portions(paras1[extra]) == ["pre ", "Frame", " and ", "Frame", " post"]
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0 and not text.getString().strip()

            # 2. Bare inline math -> 1 paragraph with exact order
            _clear_untracked()
            r2 = get_tools().execute("apply_content", ctx_tool, content=r"pre \(x\) post", target="end")
            assert r2.get("status") == "ok", r2
            assert _embed_count(doc) == 1
            paras2 = body_paragraphs(text)
            assert len(paras2) == 1 + extra
            assert _merged_portions(paras2[extra]) == ["pre ", "Frame", " post"]
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0 and not text.getString().strip()

            # 3. Two paragraphs -> 2 paragraphs with exact text
            _clear_untracked()
            r3 = get_tools().execute("apply_content", ctx_tool, content=r"<p>a \(x\)</p><p>b</p>", target="end")
            assert r3.get("status") == "ok", r3
            paras3 = body_paragraphs(text)
            assert len(paras3) == 2 + extra
            assert _merged_portions(paras3[extra]) == ["a ", "Frame"]
            assert _merged_portions(paras3[extra + 1]) == ["b"]
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0 and not text.getString().strip()

            # 4. Heading style, two-item list, table cell (anchor inside A1), and \theta
            _clear_untracked()
            r4 = get_tools().execute(
                "apply_content",
                ctx_tool,
                content=(
                    r'<h1 data-lo-style="Heading1">Title \(\theta\)</h1>'
                    r"<ul><li>one \(x\)</li><li>two</li></ul>"
                    r"<table><tr><td>cell \(y\)</td><td>right</td></tr></table>"
                ),
                target="end",
            )
            assert r4.get("status") == "ok", r4
            assert doc.getTextTables().getCount() == 1
            tbl = doc.getTextTables().getByIndex(0)
            a1 = tbl.getCellByName("A1")
            assert "cell" in a1.getString()
            paras4 = body_paragraphs(text)
            assert paras4[extra].getPropertyValue("ParaStyleName") == "Heading 1"
            list_paras = [p for p in paras4 if (p.getPropertyValue("NumberingStyleName") or "").strip().lower() not in ("", "outline")]
            assert len(list_paras) == 2
            embeds = doc.getEmbeddedObjects()
            assert any(uno_same(embeds.getByIndex(i).getAnchor().getText(), a1) for i in range(embeds.getCount()))
            formulas = [embeds.getByIndex(i).getEmbeddedObject().Formula or "" for i in range(embeds.getCount())]
            assert any(("theta" in f or "\u03b8" in f) for f in formulas), formulas
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0 and not text.getString().strip()

            # 5. Display math between paragraphs -> no empty neighbours, centered
            _clear_untracked()
            r5 = get_tools().execute("apply_content", ctx_tool, content="a\n\n$$x$$\n\nb", target="end")
            assert r5.get("status") == "ok", r5
            paras5 = body_paragraphs(text)[extra:]
            assert [p.getString().strip() for p in paras5] == ["a", "", "b"]
            assert paras5[1].getPropertyValue("ParaAdjust") == 3
            if rec:
                reject_all_changes(doc, ctx)
                assert _embed_count(doc) == 0 and not text.getString().strip()

            # 6. Inline search replace mid-paragraph (with and without edge whitespace, Accept and Reject)
            for new_c, expected_portions in ((r"\(x\)", ["hello ", "Frame", " world"]), (r" \(x\) ", ["hello  ", "Frame", "  world"])):
                _clear_untracked()
                doc.setPropertyValue("RecordChanges", False)
                text.setString("hello MATCH world")
                doc.setPropertyValue("RecordChanges", rec)
                r6 = get_tools().execute("apply_content", ctx_tool, target="search", old_content="MATCH", content=new_c)
                assert r6.get("status") == "ok", r6
                paras6 = body_paragraphs(text)
                assert len(paras6) == 1
                if rec:
                    accept_all_changes(doc, ctx)
                    paras6 = body_paragraphs(text)
                assert _merged_portions(paras6[0]) == expected_portions, (new_c, _merged_portions(paras6[0]))

                if rec:
                    _clear_untracked()
                    doc.setPropertyValue("RecordChanges", False)
                    text.setString("hello MATCH world")
                    doc.setPropertyValue("RecordChanges", True)
                    r6_rej = get_tools().execute("apply_content", ctx_tool, target="search", old_content="MATCH", content=new_c)
                    assert r6_rej.get("status") == "ok", r6_rej
                    reject_all_changes(doc, ctx)
                    assert text.getString() == "hello MATCH world"
                    assert _embed_count(doc) == 0

            # 6b. Heading inline replace with trailing newline does not add a line break or split
            _clear_untracked()
            doc.setPropertyValue("RecordChanges", False)
            text.setString("Old title")
            cur_h = text.createTextCursor()
            cur_h.gotoStart(False)
            cur_h.gotoEnd(True)
            cur_h.setPropertyValue("ParaStyleName", "Heading 1")
            doc.setPropertyValue("RecordChanges", rec)
            r6h = get_tools().execute("apply_content", ctx_tool, target="search", old_content="Old title", content="<b>New title</b>\n")
            assert r6h.get("status") == "ok", r6h
            if rec:
                accept_all_changes(doc, ctx)
            paras6h = body_paragraphs(text)
            assert len(paras6h) == 1
            assert paras6h[0].getString() == "New title"
            assert paras6h[0].getPropertyValue("ParaStyleName") == "Heading 1"

            # 7. Inline search replace inside a table cell keeps cell paragraph and anchor
            _clear_untracked()
            doc.setPropertyValue("RecordChanges", False)
            tbl7 = doc.createInstance("com.sun.star.text.TextTable")
            tbl7.initialize(1, 2)
            text.insertTextContent(text.getEnd(), tbl7, False)
            tbl7.getCellByName("A1").setString("cell MATCH end")
            doc.setPropertyValue("RecordChanges", rec)
            r7 = get_tools().execute("apply_content", ctx_tool, target="search", old_content="MATCH", content=r"\(x\)")
            assert r7.get("status") == "ok", r7
            a1_7 = tbl7.getCellByName("A1")
            if rec:
                accept_all_changes(doc, ctx)
            a1_paras = body_paragraphs(a1_7)
            assert len(a1_paras) == 1
            assert _merged_portions(a1_paras[0]) == ["cell ", "Frame", " end"]

            # 8. Mid-body failed conversion stays in place and keeps following paragraphs

            _clear_untracked()
            doc.setPropertyValue("RecordChanges", False)
            cur8 = text.createTextCursor()
            text.insertString(cur8, "first", False)
            text.insertControlCharacter(cur8, PARAGRAPH_BREAK, False)
            text.insertString(cur8, "second MATCH third", False)
            text.insertControlCharacter(cur8, PARAGRAPH_BREAK, False)
            text.insertString(cur8, "fourth", False)
            doc.setPropertyValue("RecordChanges", rec)
            failed = MathConversionResult(False, None, "bad tex")
            with patch("plugin.writer.html_import.convert_latex_to_starmath", return_value=failed):
                r8 = get_tools().execute("apply_content", ctx_tool, target="search", old_content="MATCH", content=r"\(bad\)")
            assert r8.get("status") == "ok", r8
            if rec:
                accept_all_changes(doc, ctx)
            paras8 = body_texts(text)
            assert paras8 == ["first", "second [Math import failed] bad third", "fourth"], paras8
        finally:
            doc.setPropertyValue("RecordChanges", False)


@native_test
@with_native_doc("writer")
def test_position_before_after_math_uno(ctx: Any, doc: Any) -> None:
    from plugin.tests.testing_utils import TestingFactory
    from plugin.writer.apply_document_content import ApplyDocumentContent

    apply_tool = ApplyDocumentContent()
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native", doc_type="writer")
    text = doc.getText()

    def _reset(body: str) -> None:
        cur = text.createTextCursor()
        cur.gotoStart(False)
        cur.gotoEnd(True)
        cur.setString(body)

    def _para_portions(para: Any) -> list[str]:
        out: list[str] = []
        pe = para.createEnumeration()
        while enum_has_more(pe):
            p = pe.nextElement()
            ptype = p.getPropertyValue("TextPortionType")
            if ptype == "Redline":
                continue
            out.append("Frame" if ptype == "Frame" else p.getString())
        return out

    for rec in (False, True):
        try:
            for pos in ("before", "after"):
                # 1. Inline math
                doc.setPropertyValue("RecordChanges", False)
                _reset("mid MATCH end")
                base_embeds = _embed_count(doc)
                doc.setPropertyValue("RecordChanges", rec)
                res = apply_tool.execute(tool_ctx, target="search", old_content="MATCH", content=r"\(x^2\)", position=pos)
                assert res.get("status") == "ok", res
                assert res.get("inserted") is True, res
                assert len(res.get("math_objects") or []) == 1, res
                paras = body_paragraphs(text)
                assert len(paras) == 1
                expected_inline = ["mid ", "Frame", "MATCH end"] if pos == "before" else ["mid MATCH", "Frame", " end"]
                assert _para_portions(paras[0]) == expected_inline, (rec, pos, _para_portions(paras[0]))
                assert _embed_count(doc) == base_embeds + 1
                if rec:
                    reject_all_changes(doc, ctx)
                else:
                    doc.getUndoManager().undo()
                assert text.getString() == "mid MATCH end"
                assert body_texts(text) == ["mid MATCH end"]
                assert _embed_count(doc) == base_embeds

                # 2. Block HTML with math
                doc.setPropertyValue("RecordChanges", False)
                _reset("mid MATCH end")
                base_embeds = _embed_count(doc)
                doc.setPropertyValue("RecordChanges", rec)
                res_blk = apply_tool.execute(tool_ctx, target="search", old_content="MATCH", content=r"<p>A \(x\) B</p>", position=pos)
                assert res_blk.get("status") == "ok", res_blk
                assert len(res_blk.get("math_objects") or []) == 1, res_blk
                paras = body_paragraphs(text)
                assert len(paras) == 2
                math_idx, orig_idx = (0, 1) if pos == "before" else (1, 0)
                assert _para_portions(paras[math_idx]) == ["A ", "Frame", " B"]
                assert paras[orig_idx].getString() == "mid MATCH end"
                assert _embed_count(doc) == base_embeds + 1
                if rec:
                    reject_all_changes(doc, ctx)
                else:
                    doc.getUndoManager().undo()
                assert text.getString() == "mid MATCH end"
                assert body_texts(text) == ["mid MATCH end"]
                assert _embed_count(doc) == base_embeds

                # 3. Display math centered paragraph
                doc.setPropertyValue("RecordChanges", False)
                _reset("mid MATCH end")
                base_embeds = _embed_count(doc)
                doc.setPropertyValue("RecordChanges", rec)
                res_disp = apply_tool.execute(tool_ctx, target="search", old_content="MATCH", content="$$y=1$$", position=pos)
                assert res_disp.get("status") == "ok", res_disp
                assert len(res_disp.get("math_objects") or []) == 1, res_disp
                paras = body_paragraphs(text)
                expected_disp = ["mid ", "", "MATCH end"] if pos == "before" else ["mid MATCH", "", " end"]
                assert [p.getString() for p in paras] == expected_disp, (rec, pos, [p.getString() for p in paras])
                assert _para_portions(paras[1]) == ["Frame"]
                assert paras[1].getPropertyValue("ParaAdjust") == 3  # Center
                assert _embed_count(doc) == base_embeds + 1
                if rec:
                    reject_all_changes(doc, ctx)
                else:
                    doc.getUndoManager().undo()
                assert text.getString() == "mid MATCH end"
                assert body_texts(text) == ["mid MATCH end"]
                assert _embed_count(doc) == base_embeds
        finally:
            doc.setPropertyValue("RecordChanges", False)


# Setting CharHeight on Standard/Text body and restoring via setPropertyValue leaves a direct
# 12pt override instead of default state, which leaks into later @roundtrip heading tests if reused.
@native_test
@with_native_doc("writer", reuse=False)
def test_math_tokens_across_soft_page_break_uno(ctx: Any, doc: Any) -> None:
    from plugin.tests.testing_utils import TestingFactory
    from plugin.writer.apply_document_content import ApplyDocumentContent

    page_styles = doc.getStyleFamilies().getByName("PageStyles")
    std_page = page_styles.getByName("Standard")
    page_props = ("Width", "Height", "LeftMargin", "RightMargin", "TopMargin", "BottomMargin")
    saved_page = {k: std_page.getPropertyValue(k) for k in page_props}

    para_styles = doc.getStyleFamilies().getByName("ParagraphStyles")
    para_props = ("CharHeight", "ParaWidows", "ParaOrphans")
    saved_para: list[tuple[Any, dict[str, Any]]] = []
    for style_name in ("Standard", "Text body"):
        if para_styles.hasByName(style_name):
            st = para_styles.getByName(style_name)
            saved_para.append((st, {k: st.getPropertyValue(k) for k in para_props}))

    try:
        std_page.setPropertyValue("Width", 6000)
        std_page.setPropertyValue("Height", 6000)
        for margin in ("LeftMargin", "RightMargin", "TopMargin", "BottomMargin"):
            std_page.setPropertyValue(margin, 500)
        for st, _saved in saved_para:
            st.setPropertyValue("CharHeight", 30.0)
            st.setPropertyValue("ParaWidows", 0)
            st.setPropertyValue("ParaOrphans", 0)

        tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native", doc_type="writer")

        content = " ".join(rf"word\(x_{{{i}}}\)" for i in range(12))
        res = ApplyDocumentContent().execute(tool_ctx, target="end", content=content)
        assert res.get("status") == "ok", res
        math_objs = res.get("math_objects") or []
        assert len(math_objs) == 12, res
        assert all(m.get("ok") for m in math_objs), math_objs
        assert _embed_count(doc) == 12
        assert "[[WA-MATH" not in doc.getText().getString()
    finally:
        for k, v in saved_page.items():
            std_page.setPropertyValue(k, v)
        for st, saved in saved_para:
            for k, v in saved.items():
                st.setPropertyValue(k, v)


@native_test
@with_native_doc("writer")
def test_display_math_in_heading_stays_out_of_outline_uno(ctx: Any, doc: Any) -> None:
    from plugin.tests.testing_utils import TestingFactory
    from plugin.writer.apply_document_content import ApplyDocumentContent

    apply_tool = ApplyDocumentContent()
    tool_ctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native", doc_type="writer")
    text = doc.getText()
    para_styles = doc.getStyleFamilies().getByName("ParagraphStyles")
    custom_style_name = "CustomSelfOutlineHeading"
    if not para_styles.hasByName(custom_style_name):
        st = doc.createInstance("com.sun.star.style.ParagraphStyle")
        para_styles.insertByName(custom_style_name, st)
        st.setParentStyle("Heading 1")
        st.setPropertyValue("OutlineLevel", 1)
        st.setPropertyValue("FollowStyle", custom_style_name)

    def _reset_doc(heading_text: str, heading_style: str = "Heading 1") -> None:
        doc.setPropertyValue("RecordChanges", False)
        cur = text.createTextCursor()
        cur.gotoStart(False)
        cur.gotoEnd(True)
        cur.setString("")
        cur.setPropertyValue("ParaStyleName", "Text body")
        text.insertString(cur, "intro", False)
        text.insertControlCharacter(cur, PARAGRAPH_BREAK, False)
        cur.setPropertyValue("ParaStyleName", heading_style)
        text.insertString(cur, heading_text, False)
        text.insertControlCharacter(cur, PARAGRAPH_BREAK, False)
        cur.setPropertyValue("ParaStyleName", "Text body")
        text.insertString(cur, "tail", False)
        doc.getUndoManager().clear()

    def _snapshot() -> list[tuple[str, int, list[str]]]:
        return [(str(el.getPropertyValue("ParaStyleName")), int(el.getPropertyValue("OutlineLevel")), _merged_portions(el)) for el in body_paragraphs(text)]

    def _assert_redlines_only_insert_delete() -> None:
        re_enum = doc.getRedlines().createEnumeration()
        while enum_has_more(re_enum):
            rl = re_enum.nextElement()
            rl_type = str(rl.getPropertyValue("RedlineType"))
            assert rl_type in {"Insert", "Delete"}, rl_type

    def _restore_and_check(rec: bool, before_snap: list[tuple[str, int, list[str]]], before_adjusts: list[int]) -> None:
        if rec:
            _assert_redlines_only_insert_delete()
            reject_all_changes(doc, ctx)
        else:
            doc.getUndoManager().undo()
        assert _snapshot() == before_snap, (rec, _snapshot(), before_snap)
        assert [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)] == before_adjusts

    def _heading_cursor() -> Any:
        heading = body_paragraphs(text)[1]
        return text.createTextCursorByRange(heading.getStart())

    for rec in (False, True):
        try:
            # 1. Caret at start of Heading 1
            _reset_doc("Alpha Beta")
            before_snap = _snapshot()
            before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
            doc.setPropertyValue("RecordChanges", rec)
            cur = _heading_cursor()
            cur.gotoStartOfParagraph(False)
            um = doc.getUndoManager()
            um.enterUndoContext("caret-start")
            try:
                html_insert.insert_content_at_position(doc, ctx, "$$y=1$$", "selection", selection=cur)
            finally:
                um.leaveUndoContext()
            snap = _snapshot()
            assert snap == [("Text body", 0, ["intro"]), ("Text body", 0, ["Frame"]), ("Heading 1", 1, ["Alpha Beta"]), ("Text body", 0, ["tail"])], (rec, snap)
            assert body_paragraphs(text)[1].getPropertyValue("ParaAdjust") == 3
            _restore_and_check(rec, before_snap, before_adj)

            # 2. Search replace of heading's first word (unrecorded only)
            if not rec:
                _reset_doc("Alpha Beta")
                before_snap = _snapshot()
                before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
                res = apply_tool.execute(tool_ctx, target="search", old_content="Alpha", content="$$y=1$$")
                assert res.get("status") == "ok", res
                snap = _snapshot()
                assert snap == [("Text body", 0, ["intro"]), ("Text body", 0, ["Frame"]), ("Heading 1", 1, [" Beta"]), ("Text body", 0, ["tail"])], snap
                assert body_paragraphs(text)[1].getPropertyValue("ParaAdjust") == 3
                _restore_and_check(False, before_snap, before_adj)

            # 3. Caret at middle and end of self-following custom outline style
            for where in ("middle", "end"):
                _reset_doc("AlphaBeta", heading_style=custom_style_name)
                before_snap = _snapshot()
                before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
                doc.setPropertyValue("RecordChanges", rec)
                cur = _heading_cursor()
                if where == "middle":
                    cur.goRight(5, False)
                else:
                    cur.gotoEndOfParagraph(False)
                um.enterUndoContext(f"caret-{where}")
                try:
                    html_insert.insert_content_at_position(doc, ctx, "$$y=1$$", "selection", selection=cur)
                finally:
                    um.leaveUndoContext()
                snap = _snapshot()
                expected_tail = [(custom_style_name, 1, ["Beta"])] if where == "middle" else []
                assert snap == [("Text body", 0, ["intro"]), (custom_style_name, 1, ["Alpha" if where == "middle" else "AlphaBeta"]), ("Text body", 0, ["Frame"]), *expected_tail, ("Text body", 0, ["tail"])], (rec, where, snap)
                assert body_paragraphs(text)[2].getPropertyValue("ParaAdjust") == 3
                _restore_and_check(rec, before_snap, before_adj)

            # 4. <h1>$$a$$ $$b$$ Title</h1> at end
            _reset_doc("Alpha Beta")
            before_snap = _snapshot()
            before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
            doc.setPropertyValue("RecordChanges", rec)
            res = apply_tool.execute(tool_ctx, target="end", content="<h1>$$a$$ $$b$$ Title</h1>")
            assert res.get("status") == "ok", res
            snap = _snapshot()
            assert snap[-3:] == [("Text body", 0, ["Frame"]), ("Text body", 0, ["Frame"]), ("Heading 1", 1, ["Title"])], (rec, snap)
            paras = body_paragraphs(text)
            assert paras[-3].getPropertyValue("ParaAdjust") == 3
            assert paras[-2].getPropertyValue("ParaAdjust") == 3
            _restore_and_check(rec, before_snap, before_adj)

            # 5. $$a$$ $$b$$ at heading's end
            _reset_doc("Alpha")
            before_snap = _snapshot()
            before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
            doc.setPropertyValue("RecordChanges", rec)
            cur = _heading_cursor()
            cur.gotoEndOfParagraph(False)
            um.enterUndoContext("caret-two-end")
            try:
                html_insert.insert_content_at_position(doc, ctx, "$$a$$ $$b$$", "selection", selection=cur)
            finally:
                um.leaveUndoContext()
            snap = _snapshot()
            assert snap == [("Text body", 0, ["intro"]), ("Heading 1", 1, ["Alpha"]), ("Text body", 0, ["Frame"]), ("Text body", 0, ["Frame"]), ("Text body", 0, ["tail"])], (rec, snap)
            paras = body_paragraphs(text)
            assert paras[2].getPropertyValue("ParaAdjust") == 3
            assert paras[3].getPropertyValue("ParaAdjust") == 3
            _restore_and_check(rec, before_snap, before_adj)

            # 6. <h1>$$y=1$$</h1> at end keeps Heading 1 (deliberate exception)
            _reset_doc("Alpha")
            before_snap = _snapshot()
            before_adj = [int(p.getPropertyValue("ParaAdjust")) for p in body_paragraphs(text)]
            doc.setPropertyValue("RecordChanges", rec)
            res = apply_tool.execute(tool_ctx, target="end", content="<h1>$$y=1$$</h1>")
            assert res.get("status") == "ok", res
            snap = _snapshot()
            assert snap[-1] == ("Heading 1", 1, ["Frame"]), (rec, snap)
            assert body_paragraphs(text)[-1].getPropertyValue("ParaAdjust") == 3
            _restore_and_check(rec, before_snap, before_adj)
        finally:
            doc.setPropertyValue("RecordChanges", False)


@native_test
@with_native_doc("writer", reuse=False)
def test_insert_formula_is_one_undo_step_uno(ctx: Any, doc: Any) -> None:
    """One Undo removes an inline or display formula, with or without the user's recording."""
    text = doc.getText()
    for user_records in (False, True):
        for display_block in (False, True):
            text.setString("AAABBB")
            cur = text.createTextCursor()
            cur.gotoStart(False)
            cur.goRight(3, False)
            doc.setPropertyValue("RecordChanges", user_records)
            try:
                insert_writer_math_formula(doc, cur, "x = y", display_block=display_block)
            finally:
                doc.setPropertyValue("RecordChanges", False)
            assert _embed_count(doc) == 1

            doc.getUndoManager().undo()

            case = (user_records, display_block)
            assert _embed_count(doc) == 0, case
            assert body_texts(text) == ["AAABBB"], case
            assert doc.getRedlines().getCount() == 0, case
