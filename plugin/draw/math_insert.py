# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Insert, read, list, and update LibreOffice Math (OLE) on Draw/Impress pages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from com.sun.star.awt import Point, Size

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, DRAW_REQUIRED_PAGE_PROPERTY, ToolDrawMathBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.draw.tree import ensure_shape_name
from plugin.framework.errors import best_effort, is_disposal, uno_read
from plugin.framework.i18n import _
from plugin.framework.uno_context import uno_same
from plugin.writer.math.math_mml_convert import MATH_CLSID, MATH_SHAPE_MIN_H_HMM, MATH_SHAPE_MIN_W_HMM, MathConversionResult, convert_latex_to_starmath, convert_mathml_to_starmath, fit_math_shape_size, is_math_shape, latex_display_block
from plugin.writer.math.math_mml_export import MathExportBatch

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext


def _resolve_math_shape(page: Any, ref: Any) -> tuple[Any | None, Any | None, dict[str, Any] | None]:
    """(shape, index, error) for a Math OLE shape addressed by index or Name."""
    _addr, shape, _parent, err = _lookup_ref(page, ref)
    if err is not None:
        return None, None, err
    assert shape is not None
    if not is_math_shape(shape):
        return None, None, {"status": "error", "code": "NOT_MATH_SHAPE", "message": _("Shape %r is not a LibreOffice Math formula object.") % (ref,)}
    count = uno_read(lambda: page.getCount(), 0) or 0
    for i in range(count):
        if uno_read(lambda i=i: uno_same(page.getByIndex(i), shape), False):
            return shape, i, None
    return shape, None, None


def _math_shape_entry(page: Any, shape: Any, index: Any, batch: MathExportBatch) -> dict[str, Any]:
    """Readback entry for one Math OLE shape: StarMath, LaTeX, position and size."""
    model = getattr(shape, "Model", None)
    starmath = str(getattr(model, "Formula", "") or "")
    converted = batch.convert_starmath_to_latex(starmath) if starmath else None
    pos, size = shape.getPosition(), shape.getSize()
    entry: dict[str, Any] = {"index": index, "name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), ""), "starmath": starmath, "latex": converted.latex if converted is not None and converted.ok else None, "x": pos.X, "y": pos.Y, "width": size.Width, "height": size.Height}
    if converted is not None and not converted.ok:
        entry["latex_error"] = converted.error_message
    return entry


class InsertMathDraw(ToolDrawMathBase):
    name: str | None = "math_insert"
    description: str = "Inserts an editable LibreOffice Math formula on a Draw or Impress page. Use formula_type 'latex', 'mathml' or 'starmath' (raw StarMath used as-is) with the corresponding formula string; position with page, x and y. Size is derived from the formula when possible."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "formula_type": {"type": "string", "enum": ["latex", "mathml", "starmath"], "description": "Whether formula is LaTeX (converted via LO), MathML, or raw StarMath (used as-is)."},
            "formula": {"type": "string", "description": "LaTeX, MathML or StarMath formula text, per formula_type."},
            "page": DRAW_REQUIRED_PAGE_PROPERTY,
            "x": {"type": "integer", "description": "X position, 1/100 mm."},
            "y": {"type": "integer", "description": "Y position, 1/100 mm."},
        },
        "required": ["formula_type", "formula", "page", "x", "y"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        formula_type = kwargs["formula_type"]
        formula: str = kwargs["formula"].strip()
        if not formula:
            return self._tool_error("formula must be a non-empty string.")

        uno_ctx = ctx.ctx

        if formula_type == "latex":
            res = convert_latex_to_starmath(uno_ctx, formula, display_block=latex_display_block(formula))
        elif formula_type == "mathml":
            res = convert_mathml_to_starmath(uno_ctx, formula)
        elif formula_type == "starmath":
            res = MathConversionResult(True, formula, None)
        else:
            return self._tool_error("formula_type must be 'latex', 'mathml' or 'starmath'.")

        if not res.ok:
            detail = (res.error_message or "").strip() or "unknown_error"
            return self._tool_error(f"Failed to convert math expression: {detail}", conversion_detail=detail)

        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs["page"], active_page_index=ctx.active_page_index)

        shape = None
        added = False
        try:
            shape = ctx.doc.createInstance("com.sun.star.drawing.OLE2Shape")
            # Draw/Impress OLE: add to page first, then CLSID (see charts OLE path).
            page.add(shape)
            added = True
            shape.setPosition(Point(kwargs["x"], kwargs["y"]))
            shape.setSize(Size(MATH_SHAPE_MIN_W_HMM, MATH_SHAPE_MIN_H_HMM))
            shape.CLSID = MATH_CLSID

            model = shape.Model
            if model is None or not hasattr(model, "Formula"):
                raise RuntimeError("Math OLE model is not available on this build.")
            model.Formula = res.starmath

            w, h = fit_math_shape_size(shape, res.starmath or "", formula)
            shape.setSize(Size(w, h))
            shape_name = ensure_shape_name(page, shape)
        except Exception as exc:
            # Remove the half-built shape before re-raising disposal: the page can outlive a disposed embedded object, and on a closed document page.remove fails inside best_effort.
            if added:
                best_effort(lambda: page.remove(shape), "remove partial math shape")
            if is_disposal(exc):
                raise
            return self._tool_error(f"Failed to insert math shape: {exc}")

        return {"status": "ok", "message": "Math formula inserted successfully", "index": page.getCount() - 1, "page": actual_idx, "name": shape_name}


class MathShapeGet(ToolDrawMathBase):
    """Read one existing Math OLE shape's formula, LaTeX form, position and size."""

    name: str | None = "math_shape_get"
    description: str = "Read one LibreOffice Math formula object on a Draw/Impress page (by shape index or Name): its StarMath command string, LaTeX form (latex_error when conversion failed), position and size in 1/100 mm. Use math_shape_update to change the formula."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"shape": {"type": ["integer", "string"], "description": "Index or Name of the Math shape."}, "page": DRAW_PAGE_PROPERTY}, "required": ["shape"]}
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        shape, index, err = _resolve_math_shape(page, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            entry = _math_shape_entry(page, shape, index, batch)
        return {"status": "ok", "page": actual_idx, **entry}


class MathShapeList(ToolDrawMathBase):
    """List all Math OLE shapes on a page with their formulas."""

    name: str | None = "math_shape_list"
    description: str = "List every LibreOffice Math formula object on a Draw/Impress page: index, name, StarMath, LaTeX form, position and size (1/100 mm) for each. Defaults to the active page."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        formulas: list[dict[str, Any]] = []
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            for index in range(page.getCount()):
                shape = page.getByIndex(index)
                if is_math_shape(shape):
                    formulas.append(_math_shape_entry(page, shape, index, batch))
        return {"status": "ok", "page": actual_idx, "count": len(formulas), "formulas": formulas}


class MathShapeUpdate(ToolDrawMathBase):
    """Replace one existing Math OLE shape's formula in place and refit its size."""

    name: str | None = "math_shape_update"
    description: str = (
        "Replace the formula of ONE existing LibreOffice Math object on a Draw/Impress page (by shape index or Name from math_shape_list): set its Formula from new LaTeX (default), MathML or raw StarMath, then refit the shape size from the new formula's visual area. Position is unchanged."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the Math shape."},
            "page": DRAW_PAGE_PROPERTY,
            "formula_type": {"type": "string", "enum": ["latex", "mathml", "starmath"], "default": "latex", "description": "Whether formula is LaTeX (converted via LO), MathML, or raw StarMath (used as-is)."},
            "formula": {"type": "string", "description": "New LaTeX, MathML or StarMath formula text, per formula_type."},
        },
        "required": ["shape", "formula"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        formula: str = str(kwargs.get("formula") or "").strip()
        if not formula:
            return self._tool_error("formula must be a non-empty string.")
        formula_type = str(kwargs.get("formula_type") or "latex").strip().lower()
        uno_ctx = getattr(ctx, "ctx", ctx)
        if formula_type == "latex":
            res = convert_latex_to_starmath(uno_ctx, formula, display_block=latex_display_block(formula))
        elif formula_type == "mathml":
            res = convert_mathml_to_starmath(uno_ctx, formula)
        elif formula_type == "starmath":
            res = MathConversionResult(True, formula, None)
        else:
            return self._tool_error("formula_type must be 'latex', 'mathml' or 'starmath'.")
        if not res.ok:
            detail = (res.error_message or "").strip() or "unknown_error"
            return self._tool_error(f"Failed to convert math expression: {detail}", conversion_detail=detail)
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        shape, index, err = _resolve_math_shape(page, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        model = getattr(shape, "Model", None)
        if model is None or not hasattr(model, "Formula"):
            return self._tool_error("Math OLE model is not available on this shape.", code="MATH_MODEL_UNAVAILABLE")
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update math formula")):
            model.Formula = res.starmath
            w, h = fit_math_shape_size(shape, res.starmath or "", formula)
            shape.setSize(Size(w, h))
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            entry = _math_shape_entry(page, shape, index, batch)
        return {"status": "ok", "page": actual_idx, **entry}
