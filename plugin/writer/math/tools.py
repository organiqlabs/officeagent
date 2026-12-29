# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Math tools: list Writer formula objects and replace one in place (math domain).

Listing reuses the export walker (``iter_writer_math_objects``) so indexes here
match ``document_to_content`` order; replacement sets ``Formula`` on the existing
embedded object via ``replace_writer_math_formula`` — never a second embed.
"""

from __future__ import annotations

import ast
import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import uno

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.doc.math_hints import MAX_MATH_HINTS_CHARS, read_math_hints, write_math_hints
from plugin.framework.config import get_config
from plugin.framework.doc_type import MATH_DOCUMENT_SERVICE, TEXT_DOCUMENT_SERVICE, is_math
from plugin.framework.errors import ToolExecutionError, is_disposal, uno_read
from plugin.framework.i18n import _
from plugin.framework.uno_context import create_property_value, get_service_manager
from plugin.framework.url_utils import path_to_file_url
from plugin.writer.host_para_props import set_para_props
from plugin.writer.specialized_base import ToolWriterMathBase, enum_param

from .legacy_texmaths import convert_legacy_graphic, iter_legacy_tex_graphics
from .math_mml_convert import AS_CHARACTER, convert_latex_to_starmath, insert_writer_math_formula, replace_writer_math_formula, set_math_source_tex
from .math_mml_export import OBJECT_REPLACEMENT, MathExportBatch, MathExportResult, WriterMathHit, iter_writer_math_objects, lookup_math_embed

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext


def _uno_ctx(ctx: Any) -> Any:
    """Component context for the conversion helpers (they take the raw UNO ctx, not ToolContext)."""
    return getattr(ctx, "ctx", ctx)


class MathList(ToolWriterMathBase):
    """List Writer Math formula objects with their StarMath and TeX forms."""

    name: str | None = "math_list"
    is_mutation: bool | None = False
    description: str = "List every LibreOffice Math formula object in the document, in document order: index (for math_replace), embed name, display_block, the authoritative StarMath command string, and its LaTeX form (latex_error when conversion failed). Read-only."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        hits = iter_writer_math_objects(ctx.doc)
        formulas: list[dict[str, Any]] = []
        with MathExportBatch(_uno_ctx(ctx)) as batch:
            for index, hit in enumerate(hits):
                # Preserved original TeX wins over reconstructing from StarMath.
                converted = MathExportResult(True, hit.source_tex, None) if hit.source_tex else batch.convert_starmath_to_latex(hit.starmath)
                entry: dict[str, Any] = {"index": index, "name": hit.embed_name, "display_block": hit.display_block, "starmath": hit.starmath, "latex": converted.latex if converted.ok else None}
                if not converted.ok:
                    entry["latex_error"] = converted.error_message
                formulas.append(entry)
        return {"status": "ok", "count": len(formulas), "formulas": formulas}


class MathReplace(ToolWriterMathBase):
    """Replace one Writer formula object's content in place from new LaTeX."""

    name: str | None = "math_replace"
    is_mutation: bool | None = True
    description: str = "Replace the content of ONE existing Math formula object in place. Identify it by exactly one of: index (from math_list), embed name, bookmark (range must contain exactly one formula), or signature (exact StarMath or preserved TeX of exactly one formula). Pass exactly one of latex (new TeX, delimiters optional; mhchem \\ce{...} expands automatically) or starmath (raw StarMath command string used as-is, e.g. a value returned by math_list). The object, its paragraph and inline/display placement stay; only its Formula changes."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "index": {"type": "integer", "minimum": 0, "description": "0-based formula index from math_list."},
            "name": {"type": "string", "description": "Embedded-object name from math_list (alternative to index)."},
            "bookmark": {"type": "string", "description": "Bookmark whose range contains exactly one formula (alternative to index/name)."},
            "signature": {"type": "string", "description": "Exact StarMath or preserved TeX matching exactly one formula (alternative to index/name)."},
            "latex": {"type": "string", "description": "New formula as LaTeX, e.g. 'x^2 + y^2' or '\\ce{H2O}'. No $ delimiters needed. Exactly one of latex/starmath."},
            "starmath": {"type": "string", "description": "New formula as raw StarMath command string, e.g. '{ frac { 1 } { 2 } }' (a value returned by math_list). Exactly one of latex/starmath."},
        },
        "required": [],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        latex = str(kwargs.get("latex") or "").strip()
        starmath_in = str(kwargs.get("starmath") or "").strip()
        if bool(latex) == bool(starmath_in):
            return self._tool_error("Pass exactly one of latex or starmath.", code="INVALID_PARAM", parameter="latex")
        index = kwargs.get("index")
        name = kwargs.get("name")
        bookmark = kwargs.get("bookmark")
        signature = kwargs.get("signature")
        if sum(x is not None for x in (index, name, bookmark, signature)) != 1:
            return self._tool_error("Pass exactly one of index, name, bookmark or signature (from math_list / get_math_in_range).", code="INVALID_PARAM")
        hits = iter_writer_math_objects(ctx.doc)
        display_block = False
        embed_name: str | None = None
        embed: Any = None
        if name is not None:
            embed = lookup_math_embed(ctx.doc, str(name))
            if embed is None:
                return self._tool_error("No Math formula named '%s'. Use math_list to see names and indexes." % name, code="MATH_NOT_FOUND")
            index = next((i for i, hit in enumerate(hits) if hit.embed_name == str(name)), None)
            if index is not None:
                display_block = hits[index].display_block
            embed_name = str(name)
        elif bookmark is not None:
            rng, range_err = _resolve_math_range(self, ctx, selection=False, bookmark=bookmark)
            if range_err is not None:
                return range_err
            assert rng is not None
            found = _math_hit_indexes_in_range(ctx.doc, rng, hits)
            if not found:
                return self._tool_error("No Math formula inside bookmark '%s'." % str(bookmark).removeprefix("bookmark:"), code="MATH_NOT_FOUND")
            if len(found) > 1:
                return self._tool_error("Bookmark '%s' contains %d formulas (indexes %s); target one by index or name instead." % (str(bookmark).removeprefix("bookmark:"), len(found), ", ".join(str(i) for i, _h in found)), code="INVALID_PARAM", parameter="bookmark")
            index, hit = found[0]
            embed = hit.embed
            display_block = hit.display_block
            embed_name = hit.embed_name
            if embed is None:
                return self._tool_error("Formula %d has no embedded object to replace." % index, code="MATH_NOT_FOUND")
        elif signature is not None:
            sig = str(signature).strip()
            if not sig:
                return self._tool_error("signature is required.", code="INVALID_PARAM", parameter="signature")
            matches = [(i, h) for i, h in enumerate(hits) if h.starmath == sig or h.source_tex == sig]
            if not matches:
                return self._tool_error("No formula whose StarMath or preserved TeX equals the signature. Use math_list to see signatures.", code="MATH_NOT_FOUND")
            if len(matches) > 1:
                return self._tool_error("Signature matches %d formulas (indexes %s); target one by index or name instead." % (len(matches), ", ".join(str(i) for i, _h in matches)), code="INVALID_PARAM", parameter="signature")
            index, hit = matches[0]
            embed = hit.embed
            display_block = hit.display_block
            embed_name = hit.embed_name
            if embed is None:
                return self._tool_error("Formula %d has no embedded object to replace." % index, code="MATH_NOT_FOUND")
        else:
            if isinstance(index, bool) or not isinstance(index, int):
                return self._tool_error("index must be an integer.", code="INVALID_PARAM", parameter="index")
            if not 0 <= index < len(hits):
                return self._tool_error("index %d out of range: the document holds %d formula(s). Use math_list." % (index, len(hits)), code="INVALID_PARAM", parameter="index")
            embed = hits[index].embed
            display_block = hits[index].display_block
            embed_name = hits[index].embed_name
            if embed is None:
                return self._tool_error("Formula %d has no embedded object to replace." % index, code="MATH_NOT_FOUND")
        if starmath_in:
            starmath = starmath_in
            source_tex = None
        else:
            converted = convert_latex_to_starmath(_uno_ctx(ctx), latex, display_block=display_block)
            if not converted.ok or not converted.starmath:
                return self._tool_error("Could not convert LaTeX to a Writer formula: %s" % (converted.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
            starmath = converted.starmath
            source_tex = latex
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Replace formula")):
            replace_writer_math_formula(embed, starmath, source_tex=source_tex)
        return {"status": "ok", "index": index, "name": embed_name, "starmath": starmath}


def _check_math_document(tool: Any, ctx: ToolContext) -> dict[str, Any] | None:
    """Error payload unless the target is a standalone Math (.odf) document."""
    if is_math(ctx.doc):
        return None
    return tool._tool_error("Math document tools need a standalone Math document.", code="UNSUPPORTED_DOC_TYPE")


class MathDocumentGet(ToolWriterMathBase):
    """Read the StarMath source of a standalone Math document."""

    name: str | None = "math_document_get"
    is_mutation: bool | None = False
    description: str = "Read the current standalone Math document's Formula: the authoritative StarMath command string stored in the .odf formula document (the same source chat context shows). Read-only; use math_document_set to change it."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [MATH_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_math_document(self, ctx)
        if err is not None:
            return err
        formula = uno_read(lambda: str(ctx.doc.Formula or ""), "")
        return {"status": "ok", "formula": formula, "starmath": formula}


class MathDocumentSet(ToolWriterMathBase):
    """Set a standalone Math document's Formula from StarMath or LaTeX."""

    name: str | None = "math_document_set"
    is_mutation: bool | None = True
    description: str = "Set the current standalone Math document's formula: pass exactly one of formula (StarMath command string, e.g. from math_document_get) or latex (TeX converted here, delimiters optional). Only the Formula changes; save with document_save to persist it."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"formula": {"type": "string", "description": "New StarMath command string, e.g. '{ frac { 1 } { 2 } }'."}, "latex": {"type": "string", "description": "New formula as LaTeX, e.g. '\\\\frac{1}{2}'. No $ delimiters needed."}},
        "required": [],
    }
    uno_services: list[str] | None = [MATH_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_math_document(self, ctx)
        if err is not None:
            return err
        formula_in = kwargs.get("formula")
        latex_in = kwargs.get("latex")
        if (formula_in is None) == (latex_in is None):
            return self._tool_error("Pass exactly one of formula (StarMath) or latex.", code="INVALID_PARAM")
        if uno_read(lambda: ctx.doc.isReadonly(), False):
            return self._tool_error("This Math document is read-only; its formula cannot be changed.", code="READ_ONLY")
        if formula_in is not None:
            starmath = str(formula_in).strip()
            if not starmath:
                return self._tool_error("formula is required.", code="INVALID_PARAM", parameter="formula")
        else:
            latex = str(latex_in or "").strip()
            if not latex:
                return self._tool_error("latex is required.", code="INVALID_PARAM", parameter="latex")
            converted = convert_latex_to_starmath(_uno_ctx(ctx), latex, display_block=True)
            if not converted.ok or not converted.starmath:
                return self._tool_error("Could not convert LaTeX to a Math formula: %s" % (converted.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
            starmath = converted.starmath
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Set Math formula")):
            ctx.doc.Formula = starmath
        return {"status": "ok", "starmath": starmath}


# Standalone Math document properties (com.sun.star.formula.FormulaProperties, probed on
# LibreOffice 26.8.4.1: 73 model properties; the scalar typography/layout subset below is
# get/set here). Snake-case keys are the tool-facing names; values map to the UNO names.
_MATH_PROP_ALIGNMENT = {"left": 0, "center": 1, "right": 2}
_MATH_PROP_GREEK = {"literal": 0, "italic": 1, "mixed": 2}
_MATH_PROP_BOOL: dict[str, str] = {"is_text_mode": "IsTextMode", "is_right_to_left": "IsRightToLeft", "is_scale_all_brackets": "IsScaleAllBrackets"}
# Font bold/italic flags are reported by get but are NOT settable: on LibreOffice 26.8.4.1
# their setters accept the value yet readback never changes (probed for all 16), so offering
# them in the set tool would claim success for a no-op.
_MATH_FONT_STYLE_PROPS: dict[str, str] = {}
for _cat, _uno_cat in (("text", "Text"), ("variables", "Variables"), ("numbers", "Numbers"), ("functions", "Functions"), ("math", "Math"), ("serif", "Serif"), ("sans", "Sans"), ("fixed", "Fixed")):
    _MATH_FONT_STYLE_PROPS[f"font_{_cat}_is_bold"] = f"Font{_uno_cat}IsBold"
    _MATH_FONT_STYLE_PROPS[f"font_{_cat}_is_italic"] = f"Font{_uno_cat}IsItalic"
_MATH_PROP_SHORT: dict[str, str] = {
    "left_margin": "LeftMargin",
    "right_margin": "RightMargin",
    "top_margin": "TopMargin",
    "bottom_margin": "BottomMargin",
    "relative_spacing": "RelativeSpacing",
    "relative_line_spacing": "RelativeLineSpacing",
    "relative_operator_spacing": "RelativeOperatorSpacing",
    "relative_operator_excess_size": "RelativeOperatorExcessSize",
    "relative_index_superscript": "RelativeIndexSuperscript",
    "relative_index_subscript": "RelativeIndexSubscript",
    "relative_fraction_bar_excess_length": "RelativeFractionBarExcessLength",
    "relative_fraction_bar_line_weight": "RelativeFractionBarLineWeight",
    "relative_fraction_numerator_height": "RelativeFractionNumeratorHeight",
    "relative_fraction_denominator_depth": "RelativeFractionDenominatorDepth",
    "relative_bracket_excess_size": "RelativeBracketExcessSize",
    "relative_bracket_distance": "RelativeBracketDistance",
    "relative_scale_bracket_excess_size": "RelativeScaleBracketExcessSize",
    "relative_matrix_line_spacing": "RelativeMatrixLineSpacing",
    "relative_matrix_column_spacing": "RelativeMatrixColumnSpacing",
    "relative_root_spacing": "RelativeRootSpacing",
    "relative_symbol_minimum_height": "RelativeSymbolMinimumHeight",
    "relative_symbol_primary_height": "RelativeSymbolPrimaryHeight",
    "relative_lower_limit_distance": "RelativeLowerLimitDistance",
    "relative_upper_limit_distance": "RelativeUpperLimitDistance",
    "relative_font_height_text": "RelativeFontHeightText",
    "relative_font_height_functions": "RelativeFontHeightFunctions",
    "relative_font_height_operators": "RelativeFontHeightOperators",
    "relative_font_height_limits": "RelativeFontHeightLimits",
    "relative_font_height_indices": "RelativeFontHeightIndices",
}
_MATH_PROP_FONT: dict[str, str] = {
    "font_name_text": "FontNameText",
    "font_name_variables": "FontNameVariables",
    "font_name_numbers": "FontNameNumbers",
    "font_name_functions": "FontNameFunctions",
    "font_name_math": "FontNameMath",
    "custom_font_name_serif": "CustomFontNameSerif",
    "custom_font_name_sans": "CustomFontNameSans",
    "custom_font_name_fixed": "CustomFontNameFixed",
}
# snake key -> (UNO property name, kind); kind drives validation/conversion in _math_property_value.
_MATH_PROPERTY_SPEC: dict[str, tuple[str, str]] = {
    "alignment": ("Alignment", "alignment"),
    "greek_char_style": ("GreekCharStyle", "greek"),
    "base_font_height": ("BaseFontHeight", "positive"),
    **{k: (v, "bool") for k, v in _MATH_PROP_BOOL.items()},
    **{k: (v, "short") for k, v in _MATH_PROP_SHORT.items()},
    **{k: (v, "font") for k, v in _MATH_PROP_FONT.items()},
}
_MATH_ALIGNMENT_LABELS = {v: k for k, v in _MATH_PROP_ALIGNMENT.items()}
_MATH_GREEK_LABELS = {v: k for k, v in _MATH_PROP_GREEK.items()}


def _math_property_value(key: str, value: Any) -> int | bool | str:
    """Validate/convert one tool-facing property value to its UNO value; raise ValueError with the reason."""
    _uno_name, kind = _MATH_PROPERTY_SPEC[key]
    if kind == "alignment":
        if isinstance(value, str) and value in _MATH_PROP_ALIGNMENT:
            return _MATH_PROP_ALIGNMENT[value]
        raise ValueError("%s must be one of %s." % (key, sorted(_MATH_PROP_ALIGNMENT)))
    if kind == "greek":
        if isinstance(value, str) and value in _MATH_PROP_GREEK:
            return _MATH_PROP_GREEK[value]
        raise ValueError("%s must be one of %s." % (key, sorted(_MATH_PROP_GREEK)))
    if kind == "bool":
        if isinstance(value, bool):
            return value
        raise ValueError("%s must be true or false." % key)
    if kind == "font":
        if isinstance(value, str) and value.strip():
            return value.strip()
        raise ValueError("%s must be a non-empty font name." % key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer." % key)
    if kind == "positive" and value <= 0:
        raise ValueError("%s must be > 0." % key)
    if kind == "short" and value < 0:
        raise ValueError("%s must be >= 0." % key)
    if not -32768 <= value <= 32767:
        raise ValueError("%s is out of range." % key)
    return value


def _math_properties_snapshot(doc: Any) -> dict[str, Any]:
    """Current values of every supported property, tool labels for the two enums."""
    out: dict[str, Any] = {}
    for key, (uno_name, kind) in _MATH_PROPERTY_SPEC.items():
        value = doc.getPropertyValue(uno_name)
        if kind == "alignment":
            value = _MATH_ALIGNMENT_LABELS.get(value, value)
        elif kind == "greek":
            value = _MATH_GREEK_LABELS.get(value, value)
        out[key] = value
    for key, uno_name in _MATH_FONT_STYLE_PROPS.items():
        out[key] = doc.getPropertyValue(uno_name)
    out["syntax_version"] = doc.getPropertyValue("SyntaxVersion")
    return out


class MathDocumentPropertiesGet(ToolWriterMathBase):
    """Read a standalone Math document's typography/layout properties."""

    name: str | None = "math_document_properties_get"
    is_mutation: bool | None = False
    description: str = "Read the current standalone Math document's FormulaProperties: alignment, Greek char style, base font height, text/RTL/bracket modes, margins, the relative spacing/height/matrix/bracket values, font names and per-category bold/italic flags, plus the read-only syntax_version. The bold/italic flags are read-only on this build (their setters do not stick, probed LO 26.8.4.1). Read-only; use math_document_properties_set to change values."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [MATH_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_math_document(self, ctx)
        if err is not None:
            return err
        return {"status": "ok", "properties": uno_read(lambda: _math_properties_snapshot(ctx.doc), {})}


class MathDocumentPropertiesSet(ToolWriterMathBase):
    """Set a subset of a standalone Math document's typography/layout properties."""

    name: str | None = "math_document_properties_set"
    is_mutation: bool | None = True
    description: str = (
        "Set properties of the current standalone Math document from a properties object (snake_case keys from math_document_properties_get): "
        "alignment (left/center/right), greek_char_style (literal/italic/mixed), base_font_height (points, > 0), is_text_mode, is_right_to_left, is_scale_all_brackets, "
        "font_name_text/variables/numbers/functions/math and custom_font_name_serif/sans/fixed (font name strings), "
        "left/right/top/bottom_margin and the relative_* spacing, fraction, bracket, matrix, root, symbol, limit and font-height values (integers >= 0). "
        "All values validate before anything is written; save with document_save to persist."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"properties": {"type": "object", "description": "Property subset to set, snake_case keys as returned by math_document_properties_get (syntax_version is read-only)."}}, "required": ["properties"]}
    uno_services: list[str] | None = [MATH_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_math_document(self, ctx)
        if err is not None:
            return err
        props = kwargs.get("properties")
        if not isinstance(props, dict) or not props:
            return self._tool_error("properties must be a non-empty object.", code="INVALID_PARAM", parameter="properties")
        unknown = sorted(set(props) - set(_MATH_PROPERTY_SPEC))
        if unknown:
            return self._tool_error("Unknown Math document properties: %s. Use math_document_properties_get for the supported keys." % ", ".join(unknown), code="INVALID_PARAM", parameter="properties")
        converted: dict[str, int | bool | str] = {}
        for key, value in props.items():
            try:
                converted[key] = _math_property_value(key, value)
            except ValueError as exc:
                return self._tool_error(str(exc), code="INVALID_PARAM", parameter="properties")
        if uno_read(lambda: ctx.doc.isReadonly(), False):
            return self._tool_error("This Math document is read-only; its properties cannot be changed.", code="READ_ONLY")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Set Math properties")):
                for key, value in converted.items():
                    ctx.doc.setPropertyValue(_MATH_PROPERTY_SPEC[key][0], value)
        except Exception as exc:
            if is_disposal(exc):
                raise
            return self._tool_error("Could not set Math document properties: %s" % exc, code="MATH_PROPERTY_FAILED")
        return {"status": "ok", "updated": sorted(converted), "properties": {k: props[k] for k in converted}}


class MathLegacyList(ToolWriterMathBase):
    """List legacy TexMaths/OOoLatex equation graphics with their recovered LaTeX."""

    name: str | None = "math_legacy_list"
    is_mutation: bool | None = False
    description: str = "List every legacy TexMaths/OOoLatex equation graphic in the document, in document order: index (for math_legacy_convert), graphic name, source extension, the recovered LaTeX, and display_block. Read-only; conversion to native editable formulas is math_legacy_convert."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        equations: list[dict[str, Any]] = []
        for index, hit in enumerate(iter_legacy_tex_graphics(ctx.doc)):
            equations.append({"index": index, "name": hit.name, "source": hit.tex.source, "latex": hit.tex.latex, "display_block": hit.tex.display_block, "eq_name": hit.tex.eq_name, "graphic_format": hit.tex.graphic_format})
        return {"status": "ok", "count": len(equations), "equations": equations}


class MathLegacyConvert(ToolWriterMathBase):
    """Convert legacy TexMaths/OOoLatex graphics to native editable Math formulas."""

    name: str | None = "math_legacy_convert"
    is_mutation: bool | None = True
    description: str = "Convert legacy TexMaths/OOoLatex equation graphics to native editable LibreOffice Math formulas in place: the recovered LaTeX becomes a real formula object at the graphic's anchor (its paragraph placement is kept) and the graphic is removed. Pick one equation by index or graphic name (from math_legacy_list), or set all=true to convert every legacy graphic; per-equation failures leave that graphic untouched and are reported in results."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "index": {"type": "integer", "minimum": 0, "description": "0-based legacy equation index from math_legacy_list."},
            "name": {"type": "string", "description": "Graphic object name from math_legacy_list (alternative to index)."},
            "all": {"type": "boolean", "description": "Convert every legacy equation graphic in the document (alternative to index/name)."},
        },
        "required": [],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        index = kwargs.get("index")
        name = kwargs.get("name")
        convert_all = kwargs.get("all") is True
        if (index is not None) + (name is not None) + convert_all != 1:
            return self._tool_error("Pass exactly one of index, name (from math_legacy_list), or all=true.", code="INVALID_PARAM")
        hits = iter_legacy_tex_graphics(ctx.doc)
        if convert_all:
            results: list[dict[str, Any]] = []
            converted = 0
            for hit_index, hit in enumerate(hits):
                res = convert_legacy_graphic(ctx.doc, _uno_ctx(ctx), hit)
                entry: dict[str, Any] = {"index": hit_index, "name": hit.name, "ok": bool(res.ok and res.starmath)}
                if entry["ok"]:
                    converted += 1
                    entry["starmath"] = res.starmath
                else:
                    entry["error"] = res.error_message or "conversion_failed"
                results.append(entry)
            return {"status": "ok", "converted": converted, "failed": len(results) - converted, "results": results}
        if name is not None:
            hit_index = next((i for i, hit in enumerate(hits) if hit.name == str(name)), None)
            if hit_index is None:
                return self._tool_error("No legacy equation graphic named '%s'. Use math_legacy_list to see names and indexes." % name, code="MATH_NOT_FOUND")
        else:
            if isinstance(index, bool) or not isinstance(index, int):
                return self._tool_error("index must be an integer.", code="INVALID_PARAM", parameter="index")
            if not 0 <= index < len(hits):
                return self._tool_error("index %d out of range: the document holds %d legacy equation(s). Use math_legacy_list." % (index, len(hits)), code="INVALID_PARAM", parameter="index")
            hit_index = index
        hit = hits[hit_index]
        res = convert_legacy_graphic(ctx.doc, _uno_ctx(ctx), hit)
        if not res.ok or not res.starmath:
            return self._tool_error("Could not convert legacy equation to a Writer formula: %s" % (res.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
        return {"status": "ok", "index": hit_index, "name": hit.name, "starmath": res.starmath}


_SEQUENCE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _sequence_master(doc: Any, name: str) -> Any:
    """Existing or newly created number-range field master for *name* (created once per document)."""
    masters = doc.getTextFieldMasters()
    key = f"com.sun.star.text.fieldmaster.SetExpression.{name}"
    if uno_read(lambda: masters.hasByName(key), False):
        return masters.getByName(key)
    master = doc.createInstance("com.sun.star.text.fieldmaster.SetExpression")
    master.Name = name
    master.SubType = 1  # com.sun.star.text.SetVariableType.SEQUENCE
    return master


def _insert_sequence_field(doc: Any, cursor: Any, name: str) -> Any:
    """Insert one auto-numbering field (1, 2, 3, ... per name) at *cursor*; returns the field."""
    field = doc.createInstance("com.sun.star.text.textfield.SetExpression")
    field.NumberingType = 4  # com.sun.star.style.NumberingType.ARABIC
    field.attachTextFieldMaster(_sequence_master(doc, name))
    field.Content = f"{name} + 1"
    cursor.getText().insertTextContent(cursor, field, False)
    uno_read(lambda: field.update(), None)  # SequenceValue is current only after an update
    return field


def _page_text_width_hmm(doc: Any, cursor: Any) -> int | None:
    """Text-column width (1/100 mm) of the page style at *cursor*, or None if undeterminable."""
    styles = uno_read(lambda: doc.getStyleFamilies().getByName("PageStyles"), None)
    if styles is None:
        return None
    style = None
    style_name = uno_read(lambda: str(cursor.getPropertyValue("PageStyleName") or ""), "")
    if style_name and uno_read(lambda: styles.hasByName(style_name), False):
        style = styles.getByName(style_name)
    else:
        for i in range(uno_read(lambda: styles.getCount(), 0)):
            candidate = uno_read(lambda i=i: styles.getByIndex(i), None)
            if candidate is not None and uno_read(lambda c=candidate: c.isInUse(), False):
                style = candidate
                break
    if style is None:
        return None
    width = uno_read(lambda: int(style.getPropertyValue("Width")), 0)
    margins = uno_read(lambda: int(style.getPropertyValue("LeftMargin")) + int(style.getPropertyValue("RightMargin")), 0)
    return width - margins if width > margins > 0 else None


# com.sun.star.style.TabAlign values (LEFT=0, RIGHT=1, CENTER=2); imported as
# ints because the enum submodule is not importable outside a LibreOffice runtime.
_TAB_RIGHT = 1
_TAB_CENTER = 2


def _tab_stop(position: int, alignment: int) -> Any:
    return uno.createUnoStruct("com.sun.star.style.TabStop", Position=position, Alignment=alignment, DecimalChar=",", FillChar=" ")


class MathInsertNumbered(ToolWriterMathBase):
    """Insert a display formula at the cursor with an auto-numbered caption."""

    name: str | None = "math_insert_numbered"
    is_mutation: bool | None = True
    description: str = "Insert a display equation at the cursor with automatic sequence numbering, TexMaths-style: the formula sits at a centered tab stop and its number appears in parentheses at the right margin (or left with side='left'), renumbering automatically as equations are added or removed. The cursor's paragraph gets center/right tab stops at the page text width."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "latex": {"type": "string", "description": "Equation as LaTeX, e.g. 'E = mc^2' or '\\frac{1}{2}'. No $ delimiters needed."},
            "name": {"type": "string", "description": "Number-range variable name shared by a series (default 'Equation'); each name numbers independently."},
            "side": enum_param(["right", "left"], "Which margin the parenthesized number sits at (default 'right')."),
        },
        "required": ["latex"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        from plugin.framework.errors import reraise_if_disposed

        latex = str(kwargs.get("latex") or "").strip()
        if not latex:
            return self._tool_error("latex is required.", code="INVALID_PARAM", parameter="latex")
        seq_name = str(kwargs.get("name") or "Equation").strip()
        if not _SEQUENCE_NAME_RE.match(seq_name):
            return self._tool_error("name must be a variable name (letters, digits, underscore; not starting with a digit).", code="INVALID_PARAM", parameter="name")
        side = str(kwargs.get("side") or "right").strip().lower()
        doc = ctx.doc
        controller = uno_read(lambda: doc.getCurrentController(), None)
        cursor = uno_read(lambda: controller.getViewCursor(), None) if controller is not None else None
        if cursor is None:
            return self._tool_error("No active view cursor; click in the document first, then insert the numbered equation.", code="NO_CONTROLLER")
        text_width = _page_text_width_hmm(doc, cursor)
        if not text_width:
            return self._tool_error("Could not determine the page text width for the tab stops.", code="PAGE_STYLE_NOT_FOUND")
        converted = convert_latex_to_starmath(_uno_ctx(ctx), latex, display_block=True)
        if not converted.ok or not converted.starmath:
            return self._tool_error("Could not convert LaTeX to a Writer formula: %s" % (converted.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
        text = cursor.getText()
        stops = [_tab_stop(text_width // 2, _TAB_CENTER)]
        if side == "right":
            stops.append(_tab_stop(text_width, _TAB_RIGHT))
        field: Any = None
        try:
            with WriterCompoundUndo(doc, _("OfficeAgent: Insert numbered equation")):
                # set_para_props uses setPropertyValues, which view cursors lack; a plain
                # text cursor on the same paragraph carries the tab stops.
                para_cursor = text.createTextCursorByRange(cursor.getStart())
                para_cursor.gotoStartOfParagraph(False)
                set_para_props(para_cursor, {"ParaTabStops": tuple(stops)})
                if side == "left":
                    text.insertString(cursor, "(", False)
                    field = _insert_sequence_field(doc, cursor, seq_name)
                    text.insertString(cursor, ")\t", False)
                else:
                    text.insertString(cursor, "\t", False)
                insert_writer_math_formula(doc, cursor, converted.starmath, display_block=False, source_tex=latex)
                if side == "right":
                    text.insertString(cursor, "\t(", False)
                    field = _insert_sequence_field(doc, cursor, seq_name)
                    text.insertString(cursor, ")", False)
        except Exception as exc:
            reraise_if_disposed(exc)
            detail = getattr(exc, "Message", None) or str(exc)
            return self._tool_error("Could not insert the numbered equation: %s" % detail, code="MATH_INSERT_FAILED")
        presented = uno_read(lambda: str(field.CurrentPresentation or "").strip(), "") if field is not None else ""
        number = int(presented) if presented.isdigit() else None
        return {"status": "ok", "name": seq_name, "number": number, "starmath": converted.starmath}


def _anchor_start_inside(obj: Any, text: Any, sel_start: Any, sel_end: Any) -> bool:
    """True when *obj*'s anchor starts inside [sel_start, sel_end] (range strings omit embeds, so anchors decide)."""
    anchor_start = uno_read(lambda: obj.getAnchor().getStart(), None)
    if anchor_start is None:
        return False
    return uno_read(lambda: text.compareRegionStarts(sel_start, anchor_start) >= 0 and text.compareRegionStarts(anchor_start, sel_end) >= 0, False)


def _range_bounds(rng: Any) -> tuple[Any, Any, Any] | None:
    """(text, start, end) of *rng*, or None when any part is unreadable."""
    text = uno_read(lambda: rng.getText(), None)
    sel_start = uno_read(lambda: rng.getStart(), None)
    sel_end = uno_read(lambda: rng.getEnd(), None)
    if text is None or sel_start is None or sel_end is None:
        return None
    return text, sel_start, sel_end


def _math_hit_indexes_in_range(doc: Any, rng: Any, hits: list[WriterMathHit]) -> list[tuple[int, WriterMathHit]]:
    """(document-global index, hit) pairs whose embed anchor starts inside *rng*."""
    bounds = _range_bounds(rng)
    if bounds is None:
        return []
    text, sel_start, sel_end = bounds
    return [(i, hit) for i, hit in enumerate(hits) if hit.embed is not None and _anchor_start_inside(hit.embed, text, sel_start, sel_end)]


def _resolve_math_range(tool: Any, ctx: ToolContext, *, selection: Any, bookmark: Any) -> tuple[Any | None, dict[str, Any] | None]:
    """(range, error) for get_math_in_range / math_replace range targeting: selection or bookmark, not both."""
    if selection and bookmark:
        return None, tool._tool_error("Pass either selection or bookmark, not both.", code="INVALID_PARAM")
    if bookmark:
        name = str(bookmark).strip()
        if name.startswith("bookmark:"):
            name = name[len("bookmark:") :].strip()
        if not name:
            return None, tool._tool_error("bookmark is required.", code="INVALID_PARAM", parameter="bookmark")
        bookmarks = uno_read(lambda: ctx.doc.getBookmarks(), None)
        if bookmarks is None or not uno_read(lambda: bookmarks.hasByName(name), False):
            return None, tool._tool_error("Bookmark '%s' not found. Use bookmark_list to see bookmark names." % name, code="BOOKMARK_NOT_FOUND", parameter="bookmark")
        rng = uno_read(lambda: bookmarks.getByName(name).getAnchor(), None)
        if rng is None:
            return None, tool._tool_error("Bookmark '%s' has no anchor range." % name, code="BOOKMARK_NOT_FOUND", parameter="bookmark")
        return rng, None
    if selection:
        from plugin.writer.target_resolver import require_selection_range

        try:
            return require_selection_range(ctx), None
        except ToolExecutionError as exc:
            return None, tool._tool_error(str(exc), code="NO_SELECTION")
    return None, tool._tool_error("Pass selection=true or bookmark=<name>.", code="INVALID_PARAM", parameter="bookmark")


def _range_has_embedded_object(doc: Any, rng: Any) -> bool:
    """True when a math embed or graphic is anchored inside *rng* (range strings omit them)."""
    bounds = _range_bounds(rng)
    if bounds is None:
        return False
    text, sel_start, sel_end = bounds
    if _math_hit_indexes_in_range(doc, rng, iter_writer_math_objects(doc)):
        return True
    container = uno_read(lambda: doc.getGraphicObjects(), None)
    if container is None:
        return False
    for name in uno_read(lambda: list(container.getElementNames()), []):
        graphic = uno_read(lambda n=name: container.getByName(n), None)
        if graphic is not None and _anchor_start_inside(graphic, text, sel_start, sel_end):
            return True
    return False


def _strip_tex_delimiters(text: str) -> tuple[str, bool | None]:
    """Strip one surrounding TeX delimiter pair; return ``(inner, display)`` with display None if bare."""
    stripped = text.strip()
    for opener, closer, display in (("$$", "$$", True), (r"\[", r"\]", True), ("$", "$", False), (r"\(", r"\)", False)):
        if stripped.startswith(opener) and stripped.endswith(closer) and len(stripped) > len(opener) + len(closer):
            return stripped[len(opener) : len(stripped) - len(closer)].strip(), display
    return stripped, None


class GetMathInRange(ToolWriterMathBase):
    """List the Math formulas inside a Writer selection or bookmark range."""

    name: str | None = "get_math_in_range"
    is_mutation: bool | None = False
    description: str = "List the LibreOffice Math formula objects inside a Writer range: the current selection (selection=true) or a named bookmark (bookmark=<name>, optionally 'bookmark:<name>'). Entries match math_list (document-global index, name, display_block, StarMath, LaTeX form or latex_error) so an index can feed math_replace. Read-only."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"selection": {"type": "boolean", "description": "Target the current selection (pinned at Send in the sidebar, live otherwise)."}, "bookmark": {"type": "string", "description": "Target a named bookmark's range (alternative to selection)."}},
        "required": [],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        rng, err = _resolve_math_range(self, ctx, selection=kwargs.get("selection"), bookmark=kwargs.get("bookmark"))
        if err is not None:
            return err
        assert rng is not None
        hits = iter_writer_math_objects(ctx.doc)
        found = _math_hit_indexes_in_range(ctx.doc, rng, hits)
        formulas: list[dict[str, Any]] = []
        with MathExportBatch(_uno_ctx(ctx)) as batch:
            for index, hit in found:
                converted = MathExportResult(True, hit.source_tex, None) if hit.source_tex else batch.convert_starmath_to_latex(hit.starmath)
                entry: dict[str, Any] = {"index": index, "name": hit.embed_name, "display_block": hit.display_block, "starmath": hit.starmath, "latex": converted.latex if converted.ok else None}
                if not converted.ok:
                    entry["latex_error"] = converted.error_message
                formulas.append(entry)
        return {"status": "ok", "count": len(formulas), "formulas": formulas}


class MathConvertSelection(ToolWriterMathBase):
    """Convert the current Writer text selection containing LaTeX into a native formula."""

    name: str | None = "math_convert_selection"
    is_mutation: bool | None = True
    description: str = "Convert the currently selected plain LaTeX text into a native editable formula in place, replacing the selection (TexMaths 'Text to LaTeX'). Surrounding $...$ / $$...$$ / \\(...\\) / \\[...\\] delimiters are optional and decide inline vs display unless display_block is passed. The selection must be plain text (a selection containing an embedded object is refused)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"display_block": {"type": "boolean", "description": "Force display (own centered paragraph) or inline placement; omitted follows the delimiter style, defaulting to inline."}}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        from plugin.writer.target_resolver import require_selection_range

        try:
            rng = require_selection_range(ctx)
        except ToolExecutionError as exc:
            return self._tool_error(str(exc), code="NO_SELECTION")
        selected = uno_read(lambda: str(rng.getString() or ""), "")
        # Range strings drop embedded objects entirely, so check anchors: any
        # math embed or graphic anchored inside the selection would be deleted
        # by the conversion and must refuse instead.
        if OBJECT_REPLACEMENT in selected or _range_has_embedded_object(ctx.doc, rng):
            return self._tool_error("The selection contains an embedded object; select plain LaTeX text only.", code="SELECTION_HAS_OBJECT")
        latex, delim_display = _strip_tex_delimiters(selected)
        if not latex:
            return self._tool_error("The selection is empty; select LaTeX text first, then convert it.", code="EMPTY_SELECTION")
        display_block = kwargs.get("display_block")
        if display_block is None:
            display_block = bool(delim_display)
        converted = convert_latex_to_starmath(_uno_ctx(ctx), latex, display_block=bool(display_block))
        if not converted.ok or not converted.starmath:
            return self._tool_error("Could not convert the selected LaTeX to a Writer formula: %s" % (converted.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
        text = rng.getText()
        cursor = text.createTextCursorByRange(rng)
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Convert selected LaTeX to formula")):
            cursor.setString("")
            insert_writer_math_formula(ctx.doc, cursor, converted.starmath, display_block=bool(display_block), source_tex=latex)
        return {"status": "ok", "display_block": bool(display_block), "starmath": converted.starmath, "replaced_chars": len(selected)}


class MathRecompileAll(ToolWriterMathBase):
    """Re-convert every formula with preserved source TeX through the current converter."""

    name: str | None = "math_recompile_all"
    is_mutation: bool | None = True
    description: str = "Batch re-convert all Writer formulas that carry preserved source TeX (see math_list) through the current LaTeX converter, refreshing their StarMath after a converter upgrade. Formulas without preserved TeX are skipped, per-formula failures leave that formula untouched, and unchanged results are not rewritten unless force=true. Body formulas only (headers/footers are not walked); the whole batch is one undo step."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"force": {"type": "boolean", "description": "Rewrite even when the reconverted StarMath is identical (default false: only changed formulas are written)."}}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        force = kwargs.get("force") is True
        hits = iter_writer_math_objects(ctx.doc)
        results: list[dict[str, Any]] = []
        recompiled = unchanged = skipped = failed = 0
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Recompile formulas")):
            for index, hit in enumerate(hits):
                if not hit.source_tex:
                    skipped += 1
                    results.append({"index": index, "name": hit.embed_name, "skipped": True})
                    continue
                entry: dict[str, Any] = {"index": index, "name": hit.embed_name}
                if hit.embed is None:
                    failed += 1
                    entry.update(ok=False, error="missing embedded object")
                    results.append(entry)
                    continue
                converted = convert_latex_to_starmath(_uno_ctx(ctx), hit.source_tex, display_block=hit.display_block)
                if not converted.ok or not converted.starmath:
                    failed += 1
                    entry.update(ok=False, error=converted.error_message or "conversion_failed")
                    results.append(entry)
                    continue
                changed = converted.starmath != hit.starmath
                if changed or force:
                    replace_writer_math_formula(hit.embed, converted.starmath, source_tex=hit.source_tex)
                    recompiled += 1
                else:
                    unchanged += 1
                entry.update(ok=True, changed=changed)
                results.append(entry)
        return {"status": "ok", "total": len(hits), "recompiled": recompiled, "unchanged": unchanged, "skipped_no_provenance": skipped, "failed": failed, "results": results}


class MathHintsGet(ToolWriterMathBase):
    """Read the document's stored math hints."""

    name: str | None = "math_hints_get"
    is_mutation: bool | None = False
    description: str = "Read this document's stored math hints (per-document formula guidance such as notation conventions, included in the chat document context). Returns hints=null when none are set. Read-only."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "hints": read_math_hints(ctx.doc)}


class MathHintsSet(ToolWriterMathBase):
    """Store (or clear) the document's math hints."""

    name: str | None = "math_hints_set"
    is_mutation: bool | None = True
    description: str = (
        "Store per-document math hints in document properties (persisted in the file, included in the chat document context for later turns). Hints are guidance for formula authoring in this document, e.g. notation conventions; they are not executed as a LaTeX preamble. Pass empty hints to clear."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"hints": {"type": "string", "description": f"Math hints text (max {MAX_MATH_HINTS_CHARS} characters); empty string clears stored hints."}}, "required": ["hints"]}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        hints = str(kwargs.get("hints") or "")
        if len(hints.strip()) > MAX_MATH_HINTS_CHARS:
            return self._tool_error("hints exceeds %d characters." % MAX_MATH_HINTS_CHARS, code="INVALID_PARAM", parameter="hints")
        return {"status": "ok", "hints": write_math_hints(ctx.doc, hints)}


def _latex_image_document(latex: str, *, display_block: bool, for_svg: bool) -> str:
    """Minimal standalone document wrapping *latex* for the external toolchain."""
    preview = "\\usepackage[active,tightpage]{preview}\n" if for_svg else ""
    body = f"\\[{latex}\\]" if display_block else f"${latex}$"
    return f"\\documentclass[12pt]{{article}}\n{preview}\\usepackage{{amsmath,amssymb}}\n\\pagestyle{{empty}}\n\\begin{{document}}\n{body}\n\\end{{document}}\n"


def _run_toolchain(cmd: list[str], workdir: Path) -> tuple[bool, str]:
    """Run one external binary; return (ok, stderr tail) with a 60s ceiling."""
    try:
        proc = subprocess.run(cmd, cwd=str(workdir), capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    tail = (proc.stderr or proc.stdout or "").strip()[-400:]
    return proc.returncode == 0, tail


def _insert_latex_image_graphic(doc: Any, ctx: Any, cursor: Any, image_path: Path, latex: str) -> None:
    """Insert the rendered image as an as-character graphic at *cursor*, tagged with its source TeX."""
    graphic = doc.createInstance("com.sun.star.text.TextGraphicObject")
    graphic.AnchorType = AS_CHARACTER
    set_math_source_tex(graphic, latex)
    smgr = get_service_manager(_uno_ctx(ctx))
    if smgr is None:
        raise RuntimeError("GraphicProvider unavailable")
    provider = smgr.createInstanceWithContext("com.sun.star.graphic.GraphicProvider", _uno_ctx(ctx))
    graphic.Graphic = provider.queryGraphic((create_property_value("URL", path_to_file_url(str(image_path))),))
    cursor.getText().insertTextContent(cursor, graphic, False)


class MathLatexToImage(ToolWriterMathBase):
    """Render LaTeX to an SVG/PNG image via an external TeX toolchain and insert it."""

    name: str | None = "math_latex_to_image"
    is_mutation: bool | None = True
    description: str = "Fallback only: render LaTeX to an SVG or PNG image with an external TeX toolchain (latex + dvisvgm/dvipng) and insert the image at the cursor, for documents the native converter cannot handle. Disabled by default: enable latex_image_fallback_enabled in config and install/configure the binaries first (latex_image_latex_path, latex_image_dvisvgm_path, latex_image_dvipng_path, or PATH lookup)."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "latex": {"type": "string", "description": "LaTeX to render, e.g. '\\frac{1}{2}'. Surrounding $ delimiters are stripped."},
            "format": enum_param(["svg", "png"], "Output image format (default 'svg'; png needs dvipng)."),
            "dpi": {"type": "integer", "description": "Rasterization DPI for png format (default 300, range 72-600)."},
            "display_block": {"type": "boolean", "description": "Wrap as display math \\[...\\] instead of inline $...$ (default true)."},
        },
        "required": ["latex"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        if not get_config("latex_image_fallback_enabled"):
            return self._tool_error("LaTeX-to-image fallback is disabled. Enable latex_image_fallback_enabled and install a TeX toolchain (latex + dvisvgm or dvipng), or set latex_image_*_path config keys.", code="MATH_IMAGE_DISABLED")
        latex, _delim_display = _strip_tex_delimiters(str(kwargs.get("latex") or ""))
        if not latex:
            return self._tool_error("latex is required.", code="INVALID_PARAM", parameter="latex")
        fmt = str(kwargs.get("format") or "svg").strip().lower()
        if fmt not in ("svg", "png"):
            return self._tool_error("format must be 'svg' or 'png'.", code="INVALID_PARAM", parameter="format")
        dpi = kwargs.get("dpi") or 300
        if isinstance(dpi, bool) or not isinstance(dpi, int) or not 72 <= dpi <= 600:
            return self._tool_error("dpi must be an integer in 72..600.", code="INVALID_PARAM", parameter="dpi")
        display_block = kwargs.get("display_block") is not False
        latex_bin = str(get_config("latex_image_latex_path") or "") or shutil.which("latex") or ""
        conv_name = "dvisvgm" if fmt == "svg" else "dvipng"
        conv_bin = str(get_config(f"latex_image_{conv_name}_path") or "") or shutil.which(conv_name) or ""
        missing = [name for name, path in (("latex", latex_bin), (conv_name, conv_bin)) if not path]
        if missing:
            return self._tool_error("Missing external TeX binaries: %s. Install them or set the latex_image_*_path config keys." % ", ".join(missing), code="MATH_IMAGE_MISSING_BINARIES")
        doc = ctx.doc
        with tempfile.TemporaryDirectory(prefix="wa-latex-image-") as td:
            workdir = Path(td)
            tex_path = workdir / "doc.tex"
            tex_path.write_text(_latex_image_document(latex, display_block=display_block, for_svg=fmt == "svg"), encoding="utf-8")
            ok, tail = _run_toolchain([latex_bin, "-interaction=nonstopmode", "-halt-on-error", "doc.tex"], workdir)
            if not ok or not (workdir / "doc.dvi").exists():
                return self._tool_error("LaTeX compilation failed: %s" % tail, code="MATH_IMAGE_FAILED")
            if fmt == "svg":
                ok, tail = _run_toolchain([conv_bin, "-o", "doc.svg", "doc.dvi"], workdir)
                image_path = workdir / "doc.svg"
            else:
                ok, tail = _run_toolchain([conv_bin, "-D", str(dpi), "-bg", "Transparent", "-o", "doc.png", "doc.dvi"], workdir)
                image_path = workdir / "doc.png"
                if ok and image_path.exists():
                    trimmed = workdir / "doc_trim.png"
                    proc = subprocess.run(["magick", "-background", "none", "-depth", "8", str(image_path), "-trim", "+repage", "-define", "png:exclude-chunk=time,date", str(trimmed)], capture_output=True, text=True, timeout=60, check=False)
                    if proc.returncode == 0 and trimmed.exists():
                        image_path = trimmed
                    else:
                        tail = (proc.stderr or tail).strip()[-400:]
            if not ok or not image_path.exists():
                return self._tool_error("%s conversion failed: %s" % (conv_name, tail), code="MATH_IMAGE_FAILED")
            controller = uno_read(lambda: doc.getCurrentController(), None)
            cursor = uno_read(lambda: controller.getViewCursor(), None) if controller is not None else None
            if cursor is None:
                text = doc.getText()
                cursor = text.createTextCursor()
                cursor.gotoEnd(False)
            with WriterCompoundUndo(doc, _("OfficeAgent: Insert LaTeX image")):
                _insert_latex_image_graphic(doc, ctx, cursor, image_path, latex)
        return {"status": "ok", "format": fmt, "display_block": display_block}


_PLOT_FUNCS: dict[str, Any] = {"sqrt": math.sqrt, "abs": abs, "exp": math.exp, "log": math.log, "sin": math.sin, "cos": math.cos, "tan": math.tan}
_PLOT_NAMES = {"x", "pi", "e"}


def _validate_plot_ast(tree: ast.Expression) -> None:
    """Reject every AST node outside the arithmetic whitelist (no attribute/name escapes)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod, ast.UAdd, ast.USub)):
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod)):
            continue
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            continue
        if isinstance(node, ast.Name) and (node.id in _PLOT_NAMES or node.id in _PLOT_FUNCS):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _PLOT_FUNCS and len(node.args) == 1 and not node.keywords:
            continue
        raise ValueError("unsupported expression element: %s" % type(node).__name__)


def _eval_plot_node(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Expression):
        return _eval_plot_node(node.body, x)
    if isinstance(node, ast.Constant):
        assert isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id == "x":
            return x
        if node.id == "pi":
            return math.pi
        if node.id == "e":
            return math.e
        raise ValueError("unsupported name: %s" % node.id)
    if isinstance(node, ast.BinOp):
        left, right = _eval_plot_node(node.left, x), _eval_plot_node(node.right, x)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            return left**right
        return left % right
    if isinstance(node, ast.UnaryOp):
        value = _eval_plot_node(node.operand, x)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Call):
        # _validate_plot_ast already ensured func is a whitelisted Name with one arg.
        func_name = node.func.id if isinstance(node.func, ast.Name) else ""
        return float(_PLOT_FUNCS[func_name](_eval_plot_node(node.args[0], x)))
    raise ValueError("unsupported expression element: %s" % type(node).__name__)


def _plot_points(expression: str, x_min: float, x_max: float, points: int) -> tuple[list[list[float]], int]:
    """Sample *expression* at *points* evenly spaced x values; return (rows, skipped_undefined)."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("could not parse expression: %s" % exc) from exc
    _validate_plot_ast(tree)
    rows: list[list[float]] = []
    skipped = 0
    for i in range(points):
        x = x_min if points == 1 else x_min + (x_max - x_min) * i / (points - 1)
        try:
            y = _eval_plot_node(tree, x)
        except (ArithmeticError, ValueError, OverflowError):
            skipped += 1
            continue
        if not math.isfinite(y):
            skipped += 1
            continue
        rows.append([x, y])
    return rows, skipped


class MathPlot(ToolWriterMathBase):
    """Plot y = expression(x) as a Writer chart from sampled points."""

    name: str | None = "math_plot"
    is_mutation: bool | None = True
    description: str = "Plot a function as a chart in Writer: samples expression at evenly spaced x points between x_min and x_max and creates a line (default) or scatter chart from the samples. Expression syntax is Python arithmetic over x (+ - * / ** %, parentheses, unary -) with sqrt/abs/exp/log/sin/cos/tan and the constants pi and e; anything else is refused. Points where the expression is undefined (division by zero, sqrt of a negative, overflow) are skipped and counted in the result."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "Function of x, e.g. 'x**2' or 'sin(x) / x'."},
            "x_min": {"type": "number", "description": "Left end of the x range."},
            "x_max": {"type": "number", "description": "Right end of the x range (must exceed x_min)."},
            "points": {"type": "integer", "minimum": 2, "maximum": 200, "default": 25, "description": "Number of evenly spaced sample points."},
            "chart_type": enum_param(["line", "scatter"], "Chart type for the plot.", default="line"),
            "title": {"type": "string", "description": "Chart title (default: 'y = <expression>')."},
            "name": {"type": "string", "description": "Chart name (default: generated)."},
        },
        "required": ["expression", "x_min", "x_max"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        expression = str(kwargs.get("expression") or "").strip()
        if not expression:
            return self._tool_error("expression is required.", code="INVALID_PARAM", parameter="expression")
        try:
            x_min, x_max = float(kwargs["x_min"]), float(kwargs["x_max"])
        except (KeyError, TypeError, ValueError):
            return self._tool_error("x_min and x_max must be numbers.", code="INVALID_PARAM")
        if not (math.isfinite(x_min) and math.isfinite(x_max)) or x_max <= x_min:
            return self._tool_error("x_max must be finite and greater than x_min.", code="INVALID_PARAM")
        points = kwargs.get("points", 25)
        if isinstance(points, bool) or not isinstance(points, int) or not 2 <= points <= 200:
            return self._tool_error("points must be an integer from 2 to 200.", code="INVALID_PARAM", parameter="points")
        try:
            rows, skipped = _plot_points(expression, x_min, x_max, points)
        except ValueError as exc:
            return self._tool_error(str(exc), code="INVALID_PARAM", parameter="expression")
        if not rows:
            return self._tool_error("Expression is undefined at every sampled point in [%s, %s]." % (x_min, x_max), code="INVALID_PARAM", parameter="expression")
        label = str(kwargs.get("title") or "y = %s" % expression)
        # Lazy: cross-app charts helper; a top-level import cycles through plugin.writer __init__.
        from plugin.calc.charts import upsert_chart

        chart_kwargs: dict[str, Any] = {"chart_type": str(kwargs.get("chart_type") or "line"), "headers": ["x", label], "rows": rows, "title": label}
        if kwargs.get("name"):
            chart_kwargs["name"] = kwargs["name"]
        created = upsert_chart(ctx, **chart_kwargs)
        return {**created, "expression": expression, "points": len(rows), "skipped": skipped}
