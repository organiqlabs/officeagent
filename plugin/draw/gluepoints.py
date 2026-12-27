# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be distributed
# on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the specific
# language governing permissions and limitations under the License.
"""Custom glue points (connector attachment points) on Draw shapes.

Shapes implementing ``XGluePointsSupplier`` expose their glue points
through ``shape.getGluePoints()`` — an index container of
``GluePoint2`` structs ``{Position, IsRelative, PositionAlignment,
Escape, IsUserDefined}``. ``Position`` is stored in 1/100 mm relative
to the shape's center (a 4000x3000 rectangle's defaults sit at
``(±2053, 0)`` and ``(0, ∓1553)``, just outside its edges). The
container supports insert/remove by index; ``replaceByIndex`` rejects
every index on current LibreOffice, so an update is remove + insert at
the same position. Built-in points carry ``IsUserDefined=false``;
inserted points come back with it true.
"""

from __future__ import annotations

import logging
from typing import Any

import uno
from com.sun.star.awt import Point

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

log = logging.getLogger(__name__)

_ALIGNMENTS = ("TOP_LEFT", "TOP_RIGHT", "CENTER", "BOTTOM_LEFT", "BOTTOM_RIGHT")
_ESCAPES = ("SMART", "HORIZONTAL", "VERTICAL", "LEFT", "RIGHT")


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _enum_name(value: Any) -> str:
    """Member name of a pyuno enum value (``CENTER`` from ``(…)('CENTER')``)."""
    raw = getattr(value, "value", value)
    if isinstance(raw, str) and raw:
        return raw
    text = str(value)
    start = text.find("('")
    if start >= 0:
        end = text.find("')", start)
        if end > start:
            return text[start + 2 : end]
    return text


def _describe(index: int, gp: Any) -> dict[str, Any]:
    pos = gp.Position
    return {"index": index, "position": [int(pos.X), int(pos.Y)], "is_relative": bool(gp.IsRelative), "alignment": _enum_name(gp.PositionAlignment), "escape": _enum_name(gp.Escape), "is_user_defined": bool(gp.IsUserDefined)}


def _gluepoints_or_error(shape: Any) -> tuple[Any | None, dict[str, Any] | None]:
    if not hasattr(shape, "getGluePoints"):
        return None, make_tool_error(_("This shape does not expose glue points (XGluePointsSupplier)."), code="GLUEPOINTS_UNAVAILABLE")
    glue = uno_read(lambda: shape.getGluePoints(), None)
    if glue is None:
        return None, make_tool_error(_("This shape does not expose glue points (XGluePointsSupplier)."), code="GLUEPOINTS_UNAVAILABLE")
    return glue, None


def _resolve_shape(ctx: Any, kwargs: Any) -> tuple[Any, Any, int, dict[str, Any] | None]:
    """(page, shape, page index, error) for the `shape`/`page` params."""
    page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
    _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
    if err is not None:
        return page, None, actual_idx, err
    return page, shape, actual_idx, None


def _position_pair(value: Any) -> tuple[Point | None, dict[str, Any] | None]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None, _invalid(_("position must be an [x, y] pair of integers (1/100 mm, relative to the shape center)."))
    try:
        return Point(int(value[0]), int(value[1])), None
    except (TypeError, ValueError):
        return None, _invalid(_("position must contain only integers (1/100 mm)."))


def _enum_value(value: Any, members: tuple[str, ...], type_name: str, label: str) -> tuple[Any | None, dict[str, Any] | None]:
    member = str(value).strip().upper()
    if member not in members:
        return None, _invalid(_("%s must be one of: %s.") % (label, ", ".join(m.lower() for m in members)))
    return uno.Enum(type_name, member), None


class ShapeGluepointsList(ToolDrawShapeBase):
    """List a shape's glue points (connector attachment points)."""

    name: str | None = "shape_gluepoints_list"
    description: str = "List a shape's glue points: stored position (1/100 mm relative to the shape center, as [x, y]), alignment, escape direction, relative flag, and whether the point is user-defined."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"shape": {"type": ["integer", "string"], "description": "Index or Name of the shape."}, "page": DRAW_PAGE_PROPERTY}, "required": ["shape"]}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_shape(ctx, kwargs)
        if err is not None:
            return err
        glue, err = _gluepoints_or_error(shape)
        if err is not None:
            return err
        assert glue is not None
        points = [_describe(i, glue.getByIndex(i)) for i in range(uno_read(lambda: int(glue.getCount()), 0))]
        return {"status": "ok", "page": actual_idx, "shape_name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), ""), "glue_points": points}


class ShapeGluepointAdd(ToolDrawShapeBase):
    """Add a custom glue point to a shape."""

    name: str | None = "shape_gluepoint_add"
    description: str = (
        "Add a custom glue point to a shape at `position` [x, y] in 1/100 mm relative to the shape center "
        "(the stored UNO coordinates; a point on the right edge middle of a 4000x3000 shape is near [2000, 0]). "
        "Optional `index` inserts at that position in the glue point list (default: append). Connectors attach "
        "to glue points by position in this list (and by persistent identifier, which this tool does not expose)."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the shape."},
            "page": DRAW_PAGE_PROPERTY,
            "position": {"type": "array", "items": {"type": "integer"}, "description": "[x, y] in 1/100 mm relative to the shape center."},
            "index": {"type": "integer", "description": "Insertion position in the glue point list; omitted appends at the end."},
            "alignment": {"type": "string", "enum": [m.lower() for m in _ALIGNMENTS], "description": "Position alignment (default top_left)."},
            "escape": {"type": "string", "enum": [m.lower() for m in _ESCAPES], "description": "Escape direction for routing connectors away from the point (default smart)."},
            "is_relative": {"type": "boolean", "description": "Treat position as relative (percent of shape size) instead of absolute 1/100 mm."},
        },
        "required": ["shape", "position"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_shape(ctx, kwargs)
        if err is not None:
            return err
        glue, err = _gluepoints_or_error(shape)
        if err is not None:
            return err
        assert glue is not None
        point, err = _position_pair(kwargs["position"])
        if err is not None:
            return err
        alignment: Any = None
        if kwargs.get("alignment") is not None:
            alignment, err = _enum_value(kwargs["alignment"], _ALIGNMENTS, "com.sun.star.drawing.Alignment", "alignment")
            if err is not None:
                return err
        escape: Any = None
        if kwargs.get("escape") is not None:
            escape, err = _enum_value(kwargs["escape"], _ESCAPES, "com.sun.star.drawing.EscapeDirection", "escape")
            if err is not None:
                return err
        count = uno_read(lambda: int(glue.getCount()), 0)
        index = int(kwargs["index"]) if kwargs.get("index") is not None else count
        if not 0 <= index <= count:
            return self._tool_error(_("Index %d is out of range; the shape has %d glue point(s).") % (index, count), code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Add glue point")):
                gp = uno.createUnoStruct("com.sun.star.drawing.GluePoint2")
                setattr(gp, "Position", point)
                if alignment is not None:
                    setattr(gp, "PositionAlignment", alignment)
                if escape is not None:
                    setattr(gp, "Escape", escape)
                if kwargs.get("is_relative") is not None:
                    setattr(gp, "IsRelative", bool(kwargs["is_relative"]))
                glue.insertByIndex(index, gp)
                stored = glue.getByIndex(index)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("shape_gluepoint_add failed")
            return self._tool_error(_("Could not add the glue point: %s") % exc, code="GLUEPOINT_ADD_FAILED")
        return {"status": "ok", "page": actual_idx, "glue_point": _describe(index, stored)}


class ShapeGluepointUpdate(ToolDrawShapeBase):
    """Change one glue point's position/alignment/escape/relative flag."""

    name: str | None = "shape_gluepoint_update"
    description: str = (
        "Change the glue point at `glue_index`: position [x, y] (1/100 mm relative to the shape center), "
        "alignment, escape, and/or is_relative. Unspecified fields keep their current values. Implemented "
        "as remove + insert at the same index because the container rejects replaceByIndex; LibreOffice may "
        "refuse this for built-in points."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the shape."},
            "page": DRAW_PAGE_PROPERTY,
            "glue_index": {"type": "integer", "description": "0-based index of the glue point in the shape's list."},
            "position": {"type": "array", "items": {"type": "integer"}, "description": "New [x, y] in 1/100 mm relative to the shape center."},
            "alignment": {"type": "string", "enum": [m.lower() for m in _ALIGNMENTS]},
            "escape": {"type": "string", "enum": [m.lower() for m in _ESCAPES]},
            "is_relative": {"type": "boolean"},
        },
        "required": ["shape", "glue_index"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_shape(ctx, kwargs)
        if err is not None:
            return err
        glue, err = _gluepoints_or_error(shape)
        if err is not None:
            return err
        assert glue is not None
        index = int(kwargs["glue_index"])
        count = uno_read(lambda: int(glue.getCount()), 0)
        if not 0 <= index < count:
            return self._tool_error(_("Glue index %d is out of range; the shape has %d glue point(s).") % (index, count), code="INVALID_PARAM")
        point: Any = None
        if kwargs.get("position") is not None:
            point, err = _position_pair(kwargs["position"])
            if err is not None:
                return err
        alignment: Any = None
        if kwargs.get("alignment") is not None:
            alignment, err = _enum_value(kwargs["alignment"], _ALIGNMENTS, "com.sun.star.drawing.Alignment", "alignment")
            if err is not None:
                return err
        escape: Any = None
        if kwargs.get("escape") is not None:
            escape, err = _enum_value(kwargs["escape"], _ESCAPES, "com.sun.star.drawing.EscapeDirection", "escape")
            if err is not None:
                return err
        if point is None and alignment is None and escape is None and kwargs.get("is_relative") is None:
            return self._tool_error(_("Nothing to update: pass position and/or alignment, escape, is_relative."), code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update glue point")):
                gp = glue.getByIndex(index)
                if point is not None:
                    setattr(gp, "Position", point)
                if alignment is not None:
                    setattr(gp, "PositionAlignment", alignment)
                if escape is not None:
                    setattr(gp, "Escape", escape)
                if kwargs.get("is_relative") is not None:
                    setattr(gp, "IsRelative", bool(kwargs["is_relative"]))
                glue.removeByIndex(index)
                glue.insertByIndex(index, gp)
                stored = glue.getByIndex(index)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("shape_gluepoint_update failed")
            return self._tool_error(_("Could not update glue point %d: %s") % (index, exc), code="GLUEPOINT_UPDATE_FAILED")
        return {"status": "ok", "page": actual_idx, "glue_point": _describe(index, stored)}


class ShapeGluepointRemove(ToolDrawShapeBase):
    """Remove one glue point by index."""

    name: str | None = "shape_gluepoint_remove"
    description: str = "Remove the glue point at `glue_index` (0-based) from a shape. LibreOffice may refuse removing built-in points."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"shape": {"type": ["integer", "string"], "description": "Index or Name of the shape."}, "page": DRAW_PAGE_PROPERTY, "glue_index": {"type": "integer", "description": "0-based index of the glue point to remove."}},
        "required": ["shape", "glue_index"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_shape(ctx, kwargs)
        if err is not None:
            return err
        glue, err = _gluepoints_or_error(shape)
        if err is not None:
            return err
        assert glue is not None
        index = int(kwargs["glue_index"])
        count = uno_read(lambda: int(glue.getCount()), 0)
        if not 0 <= index < count:
            return self._tool_error(_("Glue index %d is out of range; the shape has %d glue point(s).") % (index, count), code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Remove glue point")):
                glue.removeByIndex(index)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("shape_gluepoint_remove failed")
            return self._tool_error(_("Could not remove glue point %d: %s") % (index, exc), code="GLUEPOINT_REMOVE_FAILED")
        return {"status": "ok", "page": actual_idx, "removed_index": index, "glue_count": uno_read(lambda: int(glue.getCount()), 0)}
