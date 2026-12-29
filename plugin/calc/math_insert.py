# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Insert, read, list, and update LibreOffice Math (OLE) shapes anchored to Calc cells."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from com.sun.star.awt import Size

from plugin.calc.base import CALC_SHEET_PREFIX_NOTE, ToolCalcMathBase
from plugin.calc.bridge import CalcBridge
from plugin.calc.calc_utils import anchor_shape_at_cell
from plugin.calc.manipulator import check_editable
from plugin.doc.compound_undo import UndoLock, WriterCompoundUndo
from plugin.draw.shapes import _lookup_ref
from plugin.draw.tree import ensure_shape_name
from plugin.framework.errors import best_effort, is_disposal, make_tool_error, make_tool_ok, uno_read
from plugin.framework.i18n import _
from plugin.framework.uno_context import uno_same
from plugin.writer.math.math_mml_convert import MATH_CLSID, MATH_SHAPE_MIN_H_HMM, MATH_SHAPE_MIN_W_HMM, MathConversionResult, convert_latex_to_starmath, convert_mathml_to_starmath, fit_math_shape_size, is_math_shape, latex_display_block
from plugin.writer.math.math_mml_export import MathExportBatch

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext

_SHEET_PARAM = {"type": "string", "description": "Sheet name; default is the active sheet."}
_SHAPE_PARAM = {"type": ["integer", "string"], "description": "Draw-page index or Name of the Math shape (from math_cell_list)."}


def _convert_math(formula_type: str, formula: str, uno_ctx: Any) -> MathConversionResult | None:
    """Convert *formula* per *formula_type*; None when the type is unknown."""
    if formula_type == "latex":
        return convert_latex_to_starmath(uno_ctx, formula, display_block=latex_display_block(formula))
    if formula_type == "mathml":
        return convert_mathml_to_starmath(uno_ctx, formula)
    if formula_type == "starmath":
        return MathConversionResult(True, formula, None)
    return None


def _sheet_for(ctx: ToolContext, sheet_name: Any) -> Any:
    bridge = CalcBridge(ctx.doc)
    name = str(sheet_name or "").strip()
    return bridge.get_sheet(name) if name else bridge.get_active_sheet()


def _anchor_cell_name(shape: Any) -> str:
    anchor = uno_read(lambda: shape.getPropertyValue("Anchor"), None)
    if anchor is None:
        return ""
    return uno_read(lambda: str(anchor.AbsoluteName or ""), "")


def _resolve_calc_math_shape(sheet: Any, ref: Any) -> tuple[Any | None, Any | None, dict[str, Any] | None]:
    """(shape, index, error) for a Math OLE shape on *sheet* addressed by index or Name."""
    page = sheet.DrawPage
    _addr, shape, _parent, err = _lookup_ref(page, ref)
    if err is not None:
        return None, None, err
    assert shape is not None
    if not is_math_shape(shape):
        return None, None, make_tool_error(_("Shape %r is not a LibreOffice Math formula object.") % (ref,), code="NOT_MATH_SHAPE")
    count = uno_read(lambda: page.getCount(), 0) or 0
    for i in range(count):
        if uno_read(lambda i=i: uno_same(page.getByIndex(i), shape), False):
            return shape, i, None
    return shape, None, None


def _calc_math_entry(sheet: Any, shape: Any, index: Any, batch: MathExportBatch) -> dict[str, Any]:
    """Readback entry for one Math OLE shape: StarMath, LaTeX, anchor cell, position and size."""
    model = getattr(shape, "Model", None)
    starmath = str(getattr(model, "Formula", "") or "")
    converted = batch.convert_starmath_to_latex(starmath) if starmath else None
    pos, size = shape.getPosition(), shape.getSize()
    entry: dict[str, Any] = {
        "index": index,
        "name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), ""),
        "sheet": uno_read(lambda: str(sheet.getName() or ""), ""),
        "cell": _anchor_cell_name(shape),
        "starmath": starmath,
        "latex": converted.latex if converted is not None and converted.ok else None,
        "x": pos.X,
        "y": pos.Y,
        "width": size.Width,
        "height": size.Height,
    }
    if converted is not None and not converted.ok:
        entry["latex_error"] = converted.error_message
    return entry


class CalcMathInsert(ToolCalcMathBase):
    """Insert one editable Math formula on a sheet, anchored to a cell."""

    name: str | None = "math_cell_insert"
    description: str = "Insert an editable LibreOffice Math formula object on a Calc sheet, anchored to a cell (default A1 on the active sheet). Use formula_type 'latex' (default), 'mathml' or 'starmath' (raw StarMath used as-is); size is derived from the formula when possible. The shape floats over the grid; the cell text is unchanged. Use math_cell_list to find inserted formulas."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "formula_type": {"type": "string", "enum": ["latex", "mathml", "starmath"], "default": "latex", "description": "Whether formula is LaTeX (converted via LO), MathML, or raw StarMath (used as-is)."},
            "formula": {"type": "string", "description": "LaTeX, MathML or StarMath formula text, per formula_type."},
            "cell": {"type": "string", "description": "Anchor cell, e.g. B5. " + CALC_SHEET_PREFIX_NOTE},
        },
        "required": ["formula"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        formula = str(kwargs.get("formula") or "").strip()
        if not formula:
            return self._tool_error("formula must be a non-empty string.", code="INVALID_PARAM", parameter="formula")
        formula_type = str(kwargs.get("formula_type") or "latex").strip().lower()
        res = _convert_math(formula_type, formula, getattr(ctx, "ctx", ctx))
        if res is None:
            return self._tool_error("formula_type must be 'latex', 'mathml' or 'starmath'.", code="INVALID_PARAM", parameter="formula_type")
        if not res.ok:
            detail = (res.error_message or "").strip() or "unknown_error"
            return self._tool_error(f"Failed to convert math expression: {detail}", conversion_detail=detail)

        cell_ref = str(kwargs.get("cell") or "A1")
        sheet, col, row = CalcBridge(ctx.doc).resolve_cell(cell_ref)
        cell = sheet.getCellByPosition(col, row)
        check_editable(ctx.doc, cell_range=cell)
        page = sheet.DrawPage

        shape = None
        added = False
        shape_name = ""
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Insert math formula")):
                shape = ctx.doc.createInstance("com.sun.star.drawing.OLE2Shape")
                page.add(shape)
                added = True
                shape.setSize(Size(MATH_SHAPE_MIN_W_HMM, MATH_SHAPE_MIN_H_HMM))
                shape.CLSID = MATH_CLSID
                model = shape.Model
                if model is None or not hasattr(model, "Formula"):
                    raise RuntimeError("Math OLE model is not available on this build.")
                model.Formula = res.starmath
                w, h = fit_math_shape_size(shape, res.starmath or "", formula)
                shape.setSize(Size(w, h))
                anchor_shape_at_cell(sheet, shape, cell)
                # Calc shape naming under UndoLock: a name set inside the undo group can crash LibreOffice on undo (plugin/calc/AGENTS.md).
                with UndoLock(ctx.doc):
                    shape_name = ensure_shape_name(page, shape)
                shape_name = str(shape.Name or shape_name)
        except Exception as exc:
            if added:
                best_effort(lambda: page.remove(shape), "remove partial math shape")
            if is_disposal(exc):
                raise
            return self._tool_error(f"Failed to insert math shape: {exc}")
        return make_tool_ok(message="Math formula inserted successfully", index=page.getCount() - 1, sheet=uno_read(lambda: str(sheet.getName() or ""), ""), cell=cell_ref, name=shape_name)


class CalcMathGet(ToolCalcMathBase):
    """Read one existing Math OLE shape's formula, anchor cell, position and size."""

    name: str | None = "math_cell_get"
    description: str = "Read one LibreOffice Math formula object on a Calc sheet (by draw-page index or Name): its StarMath command string, LaTeX form (latex_error when conversion failed), anchor cell, position and size in 1/100 mm. Use math_cell_update to change the formula."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"shape": _SHAPE_PARAM, "sheet": _SHEET_PARAM}, "required": ["shape"]}
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        sheet = _sheet_for(ctx, kwargs.get("sheet"))
        shape, index, err = _resolve_calc_math_shape(sheet, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            entry = _calc_math_entry(sheet, shape, index, batch)
        return make_tool_ok(**entry)


class CalcMathList(ToolCalcMathBase):
    """List all Math OLE shapes on a sheet with their formulas."""

    name: str | None = "math_cell_list"
    description: str = "List every LibreOffice Math formula object on a Calc sheet: draw-page index, name, anchor cell, StarMath, LaTeX form, position and size (1/100 mm) for each. Defaults to the active sheet."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"sheet": _SHEET_PARAM}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        sheet = _sheet_for(ctx, kwargs.get("sheet"))
        page = sheet.DrawPage
        formulas: list[dict[str, Any]] = []
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            for index in range(page.getCount()):
                shape = page.getByIndex(index)
                if is_math_shape(shape):
                    formulas.append(_calc_math_entry(sheet, shape, index, batch))
        return make_tool_ok(sheet=uno_read(lambda: str(sheet.getName() or ""), ""), count=len(formulas), formulas=formulas)


class CalcMathUpdate(ToolCalcMathBase):
    """Replace one existing Math OLE shape's formula in place and refit its size."""

    name: str | None = "math_cell_update"
    description: str = (
        "Replace the formula of ONE existing LibreOffice Math object on a Calc sheet (by index or Name from math_cell_list): set its Formula from new LaTeX (default), MathML or raw StarMath, then refit the shape size from the new formula's visual area. Anchor cell and position are unchanged."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": _SHAPE_PARAM,
            "sheet": _SHEET_PARAM,
            "formula_type": {"type": "string", "enum": ["latex", "mathml", "starmath"], "default": "latex", "description": "Whether formula is LaTeX (converted via LO), MathML, or raw StarMath (used as-is)."},
            "formula": {"type": "string", "description": "New LaTeX, MathML or StarMath formula text, per formula_type."},
        },
        "required": ["shape", "formula"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        formula = str(kwargs.get("formula") or "").strip()
        if not formula:
            return self._tool_error("formula must be a non-empty string.", code="INVALID_PARAM", parameter="formula")
        formula_type = str(kwargs.get("formula_type") or "latex").strip().lower()
        res = _convert_math(formula_type, formula, getattr(ctx, "ctx", ctx))
        if res is None:
            return self._tool_error("formula_type must be 'latex', 'mathml' or 'starmath'.", code="INVALID_PARAM", parameter="formula_type")
        if not res.ok:
            detail = (res.error_message or "").strip() or "unknown_error"
            return self._tool_error(f"Failed to convert math expression: {detail}", conversion_detail=detail)
        sheet = _sheet_for(ctx, kwargs.get("sheet"))
        shape, index, err = _resolve_calc_math_shape(sheet, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        model = getattr(shape, "Model", None)
        if model is None or not hasattr(model, "Formula"):
            return self._tool_error("Math OLE model is not available on this shape.", code="MATH_MODEL_UNAVAILABLE")
        anchor = uno_read(lambda: shape.getPropertyValue("Anchor"), None)
        if anchor is not None:
            check_editable(ctx.doc, cell_range=anchor)
        else:
            check_editable(ctx.doc)
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update math formula")):
            model.Formula = res.starmath
            w, h = fit_math_shape_size(shape, res.starmath or "", formula)
            shape.setSize(Size(w, h))
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            entry = _calc_math_entry(sheet, shape, index, batch)
        return make_tool_ok(**entry)
