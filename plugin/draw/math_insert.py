# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Insert, read, list, and update LibreOffice Math (OLE) on Draw/Impress pages."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any
import uno
from com.sun.star.awt import Point, Size

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, DRAW_REQUIRED_PAGE_PROPERTY, ToolDrawMathBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.draw.tree import ensure_shape_name
from plugin.framework.errors import best_effort, is_disposal, reraise_if_disposed, uno_read
from plugin.framework.uno_context import uno_same
from plugin.framework.i18n import _
from plugin.writer.math.math_mml_convert import MATH_CLSID, convert_latex_to_starmath, convert_mathml_to_starmath
from plugin.writer.math.math_mml_export import MathExportBatch

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext

log = logging.getLogger(__name__)

_MIN_W_HMM, _MIN_H_HMM = 500, 400
_MAX_W_HMM, _MAX_H_HMM = 120_000, 80_000

_DISPLAY_BLOCK_RE = re.compile(r"\\(?:displaystyle|int|iint|iiint|oint)(?![A-Za-z])")


# com.sun.star.embed.EmbedMapUnits (offapi/.../embed/EmbedMapUnits.idl).
# StarMath stores its vis-area in twips (SmMapUnit). Shape units are 1/100 mm.
_MAP_ONE_100TH_MM = 0
_MAP_ONE_10TH_MM = 1
_MAP_ONE_MM = 2
_MAP_ONE_CM = 3
_MAP_ONE_10TH_INCH = 4
_MAP_ONE_100TH_INCH = 5
_MAP_ONE_1000TH_INCH = 6
_MAP_ONE_PICA = 7
_MAP_POINT = 8
_MAP_TWIP = 9
# com.sun.star.embed.Aspects.MSOLE_CONTENT
_ASPECT_CONTENT = 1

_HMM_SCALE = {_MAP_ONE_100TH_MM: (1, 1), _MAP_ONE_10TH_MM: (10, 1), _MAP_ONE_MM: (100, 1), _MAP_ONE_CM: (1000, 1), _MAP_ONE_10TH_INCH: (254, 1), _MAP_ONE_100TH_INCH: (254, 10), _MAP_ONE_1000TH_INCH: (127, 50), _MAP_ONE_PICA: (1270, 3), _MAP_POINT: (2540, 72), _MAP_TWIP: (2540, 1440)}


def _content_size_hmm(sz: Any, map_unit: int = _MAP_ONE_100TH_MM) -> tuple[int, int] | None:
    if sz is None:
        return None
    w, h = int(sz.Width), int(sz.Height)
    if w <= 0 or h <= 0:
        return None
    spec = _HMM_SCALE.get(int(map_unit))
    if spec is None:
        return None
    num, den = spec
    return round(w * num / den), round(h * num / den)


def _read_shape_property(shape: Any, name: str) -> Any:
    # Property reads on a closed document raise disposal; re-raise instead of returning None.
    try:
        return getattr(shape, name)
    except Exception as exc:
        if is_disposal(exc):
            raise
        log.debug("read shape property %s via getattr failed", name, exc_info=True)
    getter = getattr(shape, "getPropertyValue", None)
    if callable(getter):
        try:
            return getter(name)
        except Exception as exc:
            if is_disposal(exc):
                raise
            return None
    return None


def _try_ole_shape_content_size_hmm(shape: Any) -> tuple[int, int] | None:
    """Formula box in 1/100 mm, or None when UNO has no positive size.

    Reads ``VisibleArea`` (already 1/100 mm, ``svx/source/unodraw/unoshap4.cxx``,
    ``OWN_ATTR_OLE_VISAREA`` / ``Map100thMM``) or the ``EmbeddedObject`` property
    (``svx/source/unodraw/unoprov.cxx``, ``OWN_ATTR_OLE_EMBEDDED_OBJECT``); Draw
    ``OLE2Shape`` has no ``getEmbeddedObject()`` method (unlike Writer
    ``TextEmbeddedObject``). Setting ``Formula`` stores ``SmDocShell::GetSize()``
    as that vis-area (``SmModel::_setPropertyValues``).
    """
    wh = _content_size_hmm(_read_shape_property(shape, "VisibleArea"))
    if wh is not None:
        return wh
    try:
        emb = _read_shape_property(shape, "EmbeddedObject")
        if emb is None:
            return None
        if not hasattr(emb, "getVisualAreaSize"):
            emb = emb.queryInterface(uno.getTypeByName("com.sun.star.embed.XVisualObject"))
            if emb is None or not hasattr(emb, "getVisualAreaSize"):
                return None
        sz = emb.getVisualAreaSize(_ASPECT_CONTENT)
        map_unit = emb.getMapUnit(_ASPECT_CONTENT)
        return _content_size_hmm(sz, map_unit)
    except Exception as exc:
        if is_disposal(exc):
            raise
        log.debug("math_insert: getVisualAreaSize path failed", exc_info=True)
    return None


def _fit_math_shape_size(shape: Any, starmath: str, formula: str) -> tuple[int, int]:
    """Clamped (width, height) in 1/100 mm for a Math shape after its Formula was set."""
    # A real formula can be narrower than the minimum box (a stacked fraction is about
    # 499 x 2069 hmm), so keep the measured pair and clamp each side.
    w, h = _try_ole_shape_content_size_hmm(shape) or _heuristic_size_hmm(starmath or formula)
    return max(_MIN_W_HMM, min(_MAX_W_HMM, w)), max(_MIN_H_HMM, min(_MAX_H_HMM, h))


def _heuristic_size_hmm(formula: str) -> tuple[int, int]:
    """Rough box from formula length when UNO sizing is unavailable."""
    n = max(8, len(formula.strip()))
    # ~550 hmm per 10 chars width, height grows slowly with line breaks
    lines = max(1, formula.count("newline") + formula.count("\n") + 1)
    return n * 55, 800 + lines * 450


def _is_math_shape(shape: Any) -> bool:
    """True when *shape* is a Math OLE2Shape (its model carries a ``Formula``)."""
    try:
        model = getattr(shape, "Model", None)
    except Exception as exc:
        reraise_if_disposed(exc)
        return False
    return model is not None and hasattr(model, "Formula")


def _resolve_math_shape(page: Any, ref: Any) -> tuple[Any | None, Any | None, dict[str, Any] | None]:
    """(shape, index, error) for a Math OLE shape addressed by index or Name."""
    _addr, shape, _parent, err = _lookup_ref(page, ref)
    if err is not None:
        return None, None, err
    assert shape is not None
    if not _is_math_shape(shape):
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
    description: str = "Inserts an editable LibreOffice Math formula on a Draw or Impress page. Use formula_type 'latex' or 'mathml' with the corresponding formula string; position with page, x and y. Size is derived from the formula when possible."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "formula_type": {"type": "string", "enum": ["latex", "mathml"], "description": "Whether formula is LaTeX (converted via LO) or MathML."},
            "formula": {"type": "string", "description": "LaTeX or MathML formula text, per formula_type."},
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
            res = convert_latex_to_starmath(uno_ctx, formula, display_block=bool(_DISPLAY_BLOCK_RE.search(formula)))
        elif formula_type == "mathml":
            res = convert_mathml_to_starmath(uno_ctx, formula)
        else:
            return self._tool_error("formula_type must be 'latex' or 'mathml'.")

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
            shape.setSize(Size(_MIN_W_HMM, _MIN_H_HMM))
            shape.CLSID = MATH_CLSID

            model = shape.Model
            if model is None or not hasattr(model, "Formula"):
                raise RuntimeError("Math OLE model is not available on this build.")
            model.Formula = res.starmath

            w, h = _fit_math_shape_size(shape, res.starmath or "", formula)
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
                if _is_math_shape(shape):
                    formulas.append(_math_shape_entry(page, shape, index, batch))
        return {"status": "ok", "page": actual_idx, "count": len(formulas), "formulas": formulas}


class MathShapeUpdate(ToolDrawMathBase):
    """Replace one existing Math OLE shape's formula in place and refit its size."""

    name: str | None = "math_shape_update"
    description: str = "Replace the formula of ONE existing LibreOffice Math object on a Draw/Impress page (by shape index or Name from math_shape_list): set its Formula from new LaTeX (default) or MathML, then refit the shape size from the new formula's visual area. Position is unchanged."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the Math shape."},
            "page": DRAW_PAGE_PROPERTY,
            "formula_type": {"type": "string", "enum": ["latex", "mathml"], "default": "latex", "description": "Whether formula is LaTeX (converted via LO) or MathML."},
            "formula": {"type": "string", "description": "New LaTeX or MathML formula text, per formula_type."},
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
            res = convert_latex_to_starmath(uno_ctx, formula, display_block=bool(_DISPLAY_BLOCK_RE.search(formula)))
        elif formula_type == "mathml":
            res = convert_mathml_to_starmath(uno_ctx, formula)
        else:
            return self._tool_error("formula_type must be 'latex' or 'mathml'.")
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
            w, h = _fit_math_shape_size(shape, res.starmath or "", formula)
            shape.setSize(Size(w, h))
        with MathExportBatch(getattr(ctx, "ctx", ctx)) as batch:
            entry = _math_shape_entry(page, shape, index, batch)
        return {"status": "ok", "page": actual_idx, **entry}
