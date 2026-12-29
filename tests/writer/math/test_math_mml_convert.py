# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later

from unittest.mock import MagicMock, patch

import pytest

from plugin.writer.math.math_mml_convert import (
    MathConversionResult,
    _mstack_tags_as_mtable,
    _tex_aligned_envs_to_matrix,
    _with_mathml_namespace,
    adapt_starmath_for_writer_embed,
    convert_latex_to_starmath,
    convert_mathml_to_starmath,
    expand_chemistry_notation,
    extract_tex_annotation,
    insert_writer_math_formula,
    read_math_source_tex,
    set_math_source_tex,
)
from tests.uno_fakes import PyUnoSimulatedException


class _QuietExc(Exception):
    def __str__(self) -> str:
        return ""


def test_exception_message_non_empty_for_empty_str_uno_style() -> None:
    from plugin.writer.math import math_mml_convert as mmc

    assert mmc.exception_message(_QuietExc()) == "_QuietExc"
    assert mmc.exception_message(ValueError("bad")) == "ValueError: bad"
    assert mmc.exception_message(ValueError()) == "ValueError"

    class _Uno(Exception):
        def __init__(self) -> None:
            super().__init__("")
            self.Message = "filter failed"

    assert mmc.exception_message(_Uno()) == "_Uno: filter failed"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (r"\ce{H2O}", r"H_{2}O"),
        (r"\ce{H2SO4}", r"H_{2}SO_{4}"),
        (r"\ce{SO4^{2-}}", r"SO_{4}^{2-}"),
        (r"\ce{Fe^{3+}}", r"\mathrm{Fe}^{3+}"),
        (r"\ce{Fe^3+}", r"\mathrm{Fe}^{3+}"),
        (r"\ce{Ca(OH)2}", r"Ca(OH)_{2}"),
        (r"\ce{2H2 + O2 -> 2H2O}", r"2H_{2} + O_{2} \rightarrow 2H_{2}O"),
        (r"\ce{H+ + OH- -> H2O}", r"H+ + OH- \rightarrow H_{2}O"),
        (r"x + \ce{CuSO4.5H2O} + y", r"x + CuSO_{4}.5H_{2}O + y"),
        (r"\ce{(OH)-}", r"(OH)-"),
        ("no chem here", "no chem here"),
        (r"\ce{H2O", r"\ce{H2O"),
    ],
)
def test_expand_chemistry_notation(given, expected):
    assert expand_chemistry_notation(given) == expected


def test_math_root_extraction() -> None:
    from plugin.writer.math.math_mml_convert import math_root

    assert math_root('<?xml version="1.0"?><math><mi>x</mi></math>') == "<math><mi>x</mi></math>"
    assert math_root('prefix <math display="block"><mi>y</mi></math> suffix') == '<math display="block"><mi>y</mi></math>'
    assert math_root("not a math root") is None
    assert math_root("") is None


@pytest.mark.parametrize(
    "raw",
    [
        "<math><mi>x</mi></math>",
        "<math xmlns=''><mi>x</mi></math>",
        '<math xmlns="https://www.w3.org/1998/Math/MathML"><mi>x</mi></math>',
        '<math xmlns="http://www.w3.org/1998/Math/MathML"><mi>x</mi></math>',
        '<math xmlns:xlink="http://www.w3.org/1999/xlink"><mi>x</mi></math>',
        '<math alttext="a>b"><mi>x</mi></math>',
        '<math\n display="block"><mi>x</mi></math>',
    ],
)
def test_with_mathml_namespace(raw: str) -> None:
    out = _with_mathml_namespace(raw)
    assert out.count('xmlns="http://www.w3.org/1998/Math/MathML"') == 1
    assert "https://" not in out
    assert "xmlns=''" not in out
    if "xmlns:xlink" in raw:
        assert 'xmlns:xlink="http://www.w3.org/1999/xlink"' in out
    if 'alttext="a>b"' in raw:
        assert 'alttext="a>b"' in out
    if 'display="block"' in raw:
        assert 'display="block"' in out


def test_mstack_tags_become_mtable_tags() -> None:
    raw = '<math><mstack><msrow side="right"><mn>1</mn><mn>2</mn></msrow><msrow><mn>3</mn></msrow></mstack><mspace/></math>'
    assert _mstack_tags_as_mtable(raw) == '<math><mtable><mtr side="right"><mn>1</mn><mn>2</mn></mtr><mtr><mn>3</mn></mtr></mtable><mspace/></math>'


class TestExtractTexAnnotation:
    def test_katex_semantics_annotation(self):
        fragment = '<math xmlns="http://www.w3.org/1998/Math/MathML"><semantics><mrow><mi>x</mi></mrow><annotation encoding="application/x-tex">x+1</annotation></semantics></math>'
        assert extract_tex_annotation(fragment) == "x+1"

    def test_single_quotes_other_attributes_and_whitespace(self):
        assert extract_tex_annotation("<annotation data-x='1' encoding='application/x-tex'>  \\frac{1}{2}\n</annotation>") == r"\frac{1}{2}"

    def test_entities_are_decoded(self):
        assert extract_tex_annotation('<annotation encoding="application/x-tex">a &gt; b</annotation>') == "a > b"
        assert extract_tex_annotation('<annotation encoding="application/x-tex">&#92;alpha</annotation>') == r"\alpha"

    def test_case_insensitive(self):
        assert extract_tex_annotation('<ANNOTATION ENCODING="APPLICATION/X-TEX">x</ANNOTATION>') == "x"

    def test_non_tex_annotation_is_not_extracted(self):
        assert extract_tex_annotation('<math><annotation encoding="text/plain">x+1</annotation></math>') is None
        assert extract_tex_annotation('<math><annotation encoding="application/mathml-presentation+xml">x+1</annotation></math>') is None

    def test_tex_annotation_after_other_annotation_wins(self):
        fragment = '<annotation encoding="text/plain">ignore</annotation><annotation encoding="application/x-tex">x+1</annotation>'
        assert extract_tex_annotation(fragment) == "x+1"

    def test_missing_or_empty_annotation(self):
        assert extract_tex_annotation("<math><mi>x</mi></math>") is None
        assert extract_tex_annotation('<annotation encoding="application/x-tex">  </annotation>') is None


class TestTexAnnotationRetry:
    _FAILED = MathConversionResult(False, None, "bad_mathml")
    _ANNOTATED = '<math display="block"><foo>x</foo><annotation encoding="application/x-tex">x+1</annotation></math>'

    def test_failed_mathml_retries_with_annotation_tex(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=self._FAILED), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath", return_value=MathConversionResult(True, "x + 1", None)) as mock_latex:
            res = convert_mathml_to_starmath(object(), self._ANNOTATED)
        assert res.ok and res.starmath == "x + 1"
        mock_latex.assert_called_once()
        _ctx, tex = mock_latex.call_args[0]
        assert tex == "x+1"
        assert mock_latex.call_args[1] == {"display_block": True}

    def test_successful_mathml_never_retries(self):
        ok = MathConversionResult(True, "x", None)
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=ok), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath") as mock_latex:
            res = convert_mathml_to_starmath(object(), '<math><semantics><mrow><mi>x</mi></mrow><annotation encoding="application/x-tex">y+1</annotation></semantics></math>')
        assert res is ok
        mock_latex.assert_not_called()

    def test_no_annotation_returns_original_error(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=self._FAILED), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath") as mock_latex:
            res = convert_mathml_to_starmath(object(), "<math><foo>x</foo></math>")
        assert res is self._FAILED
        mock_latex.assert_not_called()

    def test_non_tex_annotation_returns_original_error(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=self._FAILED), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath") as mock_latex:
            res = convert_mathml_to_starmath(object(), '<math><foo>x</foo><annotation encoding="text/plain">x+1</annotation></math>')
        assert res is self._FAILED
        mock_latex.assert_not_called()

    def test_failed_retry_reports_both_errors(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=self._FAILED), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath", return_value=MathConversionResult(False, None, "bad_tex")):
            res = convert_mathml_to_starmath(object(), self._ANNOTATED)
        assert not res.ok
        assert res.error_message == "bad_mathml; annotation_x_tex_retry_failed: bad_tex"

    def test_retry_disabled_by_flag(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=self._FAILED), patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath") as mock_latex:
            res = convert_mathml_to_starmath(object(), self._ANNOTATED, _allow_tex_annotation_retry=False)
        assert res is self._FAILED
        mock_latex.assert_not_called()


def test_convert_mathml_to_starmath_rejects_non_math_root() -> None:
    from plugin.writer.math.math_mml_convert import convert_mathml_to_starmath

    res = convert_mathml_to_starmath(object(), "<html><body>not math</body></html>")
    assert res.ok is False
    assert res.error_message == "not_math_root"


def test_convert_mathml_to_starmath_closes_doc_on_property_error() -> None:
    from plugin.writer.math.math_mml_convert import convert_mathml_to_starmath

    mock_doc = MagicMock()
    mock_doc.getPropertyValue.side_effect = PyUnoSimulatedException("UnknownPropertyException: Formula")
    mock_desktop = MagicMock()
    mock_desktop.loadComponentFromURL.return_value = mock_doc

    with patch("plugin.writer.math.math_mml_convert.get_desktop", return_value=mock_desktop):
        res = convert_mathml_to_starmath(object(), "<math><mi>x</mi></math>")

    assert res.ok is False
    error_message = res.error_message or ""
    assert "Formula" in error_message
    assert "traceback" not in error_message
    mock_doc.close.assert_called_once_with(True)


class TestAdaptStarmathForWriterEmbed:
    def test_bare_token_rows_collapse_to_one_line(self):
        # Fragments of one flat expression, split per direct <math> child.
        raw = "a newline x ^ 2 newline + newline b"
        assert adapt_starmath_for_writer_embed(raw) == "a x ^ 2 + b"

    def test_formula_like_lo_quadratic(self):
        raw = "x newline = newline { frac { { - b +- sqrt { b ^ 2 - 4 a c } } } { { 2 a } } }"
        out = adapt_starmath_for_writer_embed(raw)
        assert out == "x = { frac { { - b +- sqrt { b ^ 2 - 4 a c } } } { { 2 a } } }"
        assert "newline" not in out

    def test_bare_rows_inside_braces_collapse_inside_braces(self):
        assert adapt_starmath_for_writer_embed("{ x = a + b newline y = c }") == "{x = a + b y = c}"

    def test_braced_row_groups_become_stack_rows(self):
        # The shape LO emits for several direct <mrow> children: real lines.
        assert adapt_starmath_for_writer_embed("{ x = a } newline { y = c }") == "stack { { x = a } # { y = c } }"

    def test_braced_rows_inside_group_stack_within_group(self):
        assert adapt_starmath_for_writer_embed("{ frac { { a } newline { b } } { 2 } }") == "{ frac {stack { { a } # { b } }} { 2 } }"
        assert adapt_starmath_for_writer_embed("{ frac { a newline b } { 2 } }") == "{ frac {a b} { 2 } }"

    def test_matrix_passes_through_unchanged(self):
        s = "matrix{ a # b ## c # d }"
        assert adapt_starmath_for_writer_embed(s) == s

    def test_empty_rows_are_dropped(self):
        assert adapt_starmath_for_writer_embed("newline a newline newline b newline") == "a b"
        assert adapt_starmath_for_writer_embed("a newline") == "a"

    def test_newline_as_substring_is_not_a_separator(self):
        assert adapt_starmath_for_writer_embed("newlines + a") == "newlines + a"
        assert adapt_starmath_for_writer_embed("a + newlinex") == "a + newlinex"

    def test_unbalanced_brace_does_not_crash(self):
        assert adapt_starmath_for_writer_embed("{ a newline b") == "{ a b"

    def test_idempotent(self):
        s = "a + b"
        assert adapt_starmath_for_writer_embed(s) == s


class TestTexAlignedEnvsToMatrix:
    def test_aligned_becomes_matrix(self):
        tex = r"\begin{aligned} x &= a+b \\ y &= c \end{aligned}"
        assert _tex_aligned_envs_to_matrix(tex) == r"\begin{matrix} x &= a+b \\ y &= c \end{matrix}"

    def test_align_gather_and_starred_variants(self):
        for env in ("align", "align*", "gather", "gathered", "gathered*"):
            tex = rf"\begin{{{env}}} x \end{{{env}}}"
            assert _tex_aligned_envs_to_matrix(tex) == r"\begin{matrix} x \end{matrix}", env

    def test_row_gap_is_dropped(self):
        tex = r"\begin{aligned} x &= a \\[4pt] y &= c \end{aligned}"
        assert _tex_aligned_envs_to_matrix(tex) == r"\begin{matrix} x &= a \\ y &= c \end{matrix}"

    def test_matrix_env_row_gap_is_dropped(self):
        tex = r"\begin{pmatrix} a \\[2pt] b \end{pmatrix}"
        assert _tex_aligned_envs_to_matrix(tex) == r"\begin{pmatrix} a \\ b \end{pmatrix}"

    def test_no_environment_unchanged(self):
        assert _tex_aligned_envs_to_matrix(r"x \\[2pt] y") == r"x \\[2pt] y"
        assert _tex_aligned_envs_to_matrix(r"\frac{1}{2}") == r"\frac{1}{2}"

    def test_other_environments_unchanged(self):
        tex = r"\begin{cases} a \\ b \end{cases}"
        assert _tex_aligned_envs_to_matrix(tex) == tex


class TestConvertLatexToStarmath:
    def test_delegates_to_mathml_path(self):
        fake_ctx = object()
        with patch("plugin.writer.math.math_mml_convert.convert_mathml_to_starmath") as mock_mml:
            mock_mml.return_value = MathConversionResult(True, "a + b", None)
            res = convert_latex_to_starmath(fake_ctx, "a+b", display_block=False)
            assert res.ok
            assert res.starmath == "a + b"
            mock_mml.assert_called_once()
            call_ctx, mathml_arg = mock_mml.call_args[0]
            assert call_ctx is fake_ctx
            assert "<math" in mathml_arg.lower()
            assert "http://www.w3.org/1998/Math/MathML" in mathml_arg


class _FakeMathText:
    def __init__(self) -> None:
        self.control_chars: list[tuple[object, int, bool]] = []
        self.contents: list[object] = []

    def insertControlCharacter(self, cursor: object, char: int, absorb: bool) -> None:
        self.control_chars.append((cursor, char, absorb))

    def insertTextContent(self, cursor: object, content: object, absorb: bool) -> None:
        self.contents.append(content)


class _FakeMathCursor:
    def __init__(self, text: _FakeMathText, initial_adjust: int) -> None:
        self._text = text
        self.initial_adjust = initial_adjust
        self.adjust_writes: list[object] = []

    def getText(self) -> _FakeMathText:
        return self._text

    def getPropertyValue(self, prop: str) -> object:
        if prop == "ParaAdjust":
            return self.initial_adjust
        return None

    def setPropertyValue(self, prop: str, val: object) -> None:
        if prop == "ParaAdjust":
            self.adjust_writes.append(val)


def test_display_math_restores_paragraph_alignment() -> None:
    text = _FakeMathText()
    cur = _FakeMathCursor(text, initial_adjust=1)
    model = MagicMock()
    model.getPropertyValue.return_value = False

    insert_writer_math_formula(model, cur, "x = y", display_block=True)

    assert len(text.control_chars) == 2
    assert cur.adjust_writes == [3, 1]


class _FakeTitleEmbed:
    def __init__(self, title: str = "") -> None:
        self.title = title

    def getPropertyValue(self, name: str) -> object:
        assert name == "Title"
        return self.title

    def setPropertyValue(self, name: str, value: object) -> None:
        assert name == "Title"
        self.title = str(value)


class TestMathSourceTexProvenance:
    def test_store_and_read_round_trip(self):
        emb = _FakeTitleEmbed()
        set_math_source_tex(emb, r"\dfrac{1}{2}")
        assert emb.title.startswith("WA-TeX:")
        assert read_math_source_tex(emb) == r"\dfrac{1}{2}"

    def test_clear_removes_provenance(self):
        emb = _FakeTitleEmbed()
        set_math_source_tex(emb, "x+1")
        set_math_source_tex(emb, None)
        assert emb.title == ""
        assert read_math_source_tex(emb) is None

    def test_user_title_is_never_touched(self):
        emb = _FakeTitleEmbed("Figure 1: energy")
        set_math_source_tex(emb, "x+1")
        assert emb.title == "Figure 1: energy"
        set_math_source_tex(emb, None)
        assert emb.title == "Figure 1: energy"
        assert read_math_source_tex(emb) is None

    def test_read_ignores_missing_title_property(self):
        class _NoTitle:
            def getPropertyValue(self, name: str) -> object:
                raise RuntimeError("UnknownPropertyException: Title")

        assert read_math_source_tex(_NoTitle()) is None


def test_inline_math_leaves_paragraph_alignment_alone() -> None:
    text = _FakeMathText()
    cur = _FakeMathCursor(text, initial_adjust=2)
    model = MagicMock()
    model.getPropertyValue.return_value = False

    insert_writer_math_formula(model, cur, "x = y", display_block=False)

    assert len(text.control_chars) == 0
    assert cur.adjust_writes == []


class TestMalformedMathML:
    """Malformed fragments fail gracefully (ok=False), never raise out of the converter."""

    @pytest.mark.parametrize("fragment", ["", "not xml at all", "<math><mi>x</mi>", "<math><mi>x</mrow></math>", "<math></math>", "<math><unknowntag>zzz</unknowntag></math>", "<math><semantics><mrow><mi>x</mi></mrow></semantics>"])
    def test_malformed_fragments_do_not_raise(self, fragment):
        res = convert_mathml_to_starmath(object(), fragment)
        assert not res.ok
        assert res.starmath is None

    def test_malformed_with_tex_annotation_still_recovers(self):
        with patch("plugin.writer.math.math_mml_convert._convert_mathml_via_libreoffice", return_value=MathConversionResult(False, None, "broken")) as _via, patch("plugin.writer.math.math_mml_convert.convert_latex_to_starmath", return_value=MathConversionResult(True, "y+1", None)):
            res = convert_mathml_to_starmath(object(), '<math><broken><annotation encoding="application/x-tex">y+1</annotation></math>')
        assert res.ok and res.starmath == "y+1"
