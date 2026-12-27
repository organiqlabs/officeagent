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
"""Generic embedded OLE objects via ``OLE2Shape`` + ``CLSID``.

The reliable UNO embedding sequence (same as the chart and math paths)
is: create the shape, add it to the page first, then assign ``CLSID`` —
reading ``Model`` afterwards materializes the embedded document
(chart2 ``ChartModel``, Math ``FormulaDocument``, …). A bare shape has
``CLSID=''`` and ``Model=None``; an unknown CLSID raises at assignment
time without harming the document.

Only insertion and inspection are generic here. Embedding *content* is
type-specific — configure charts with the chart tools and formulas
with ``math_insert`` — and resizing/moving/deleting an OLE shape goes
through the ordinary ``shape_upsert`` edit and ``shape_delete`` tools,
which already handle every shape. This module does not fake content
support for arbitrary CLSIDs: the embedded model is whatever the
CLSID's server creates (empty), and servers LibreOffice cannot
instantiate fail at insert.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from com.sun.star.awt import Point, Size

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.doc.visual_helpers import remove_shapes
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.draw.tree import ensure_shape_name, page_shape_names
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

log = logging.getLogger(__name__)

_GUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _resolve_clsid(raw: Any) -> tuple[str | None, dict[str, Any] | None]:
    """CLSID string for the `clsid` param (preset name or GUID), or an error."""
    value = str(raw or "").strip()
    folded = value.lower()
    if folded == "chart":
        from plugin.calc.charts import CHART_CLSID_DRAW_OLE

        return CHART_CLSID_DRAW_OLE, None
    if folded == "math":
        from plugin.writer.math.math_mml_convert import MATH_CLSID

        return MATH_CLSID, None
    if _GUID_RE.match(value):
        return value, None
    return None, _invalid(_("clsid must be 'chart', 'math', or a GUID like 12DCAE26-281F-416F-A234-C3086127382E."))


def _describe_ole(shape: Any) -> dict[str, Any]:
    described: dict[str, Any] = {
        "name": uno_read(lambda: str(shape.Name or ""), ""),
        "clsid": uno_read(lambda: str(shape.CLSID or ""), ""),
    }
    position = uno_read(lambda: shape.getPosition(), None)
    if position is not None:
        described["position"] = [int(position.X), int(position.Y)]
    size = uno_read(lambda: shape.getSize(), None)
    if size is not None:
        described["size"] = [int(size.Width), int(size.Height)]
    model = uno_read(lambda: shape.Model, None)
    if model is not None:
        described["model"] = uno_read(lambda: str(model.getImplementationName() or ""), "")
    return described


class OleShapeInsert(ToolDrawShapeBase):
    """Insert an embedded OLE object by CLSID."""

    name: str | None = "ole_shape_insert"
    description: str = (
        "Insert an embedded OLE object (OLE2Shape) on a Draw/Impress page (x/y/width/height in 1/100 mm), "
        "created empty from the given CLSID: 'chart' or 'math' presets, or any GUID. The embedded model starts "
        "empty — configure charts with the chart tools and formulas with math_insert; move/resize with "
        "shape_upsert(edit) and delete with shape_delete. Unknown CLSIDs fail at assignment."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "clsid": {"type": "string", "description": "'chart', 'math', or a GUID (8-4-4-4-12 hex) naming the embedded-object server."},
            "x": {"type": "integer", "description": "Left position in 1/100 mm."},
            "y": {"type": "integer", "description": "Top position in 1/100 mm."},
            "width": {"type": "integer", "description": "Width in 1/100 mm (positive)."},
            "height": {"type": "integer", "description": "Height in 1/100 mm (positive)."},
            "name": {"type": "string", "description": "Shape name (unique on the page)."},
        },
        "required": ["clsid", "x", "y", "width", "height"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        clsid, err = _resolve_clsid(kwargs.get("clsid"))
        if err is not None:
            return err
        assert clsid is not None
        try:
            x, y, width, height = int(kwargs["x"]), int(kwargs["y"]), int(kwargs["width"]), int(kwargs["height"])
        except (TypeError, ValueError):
            return _invalid(_("x, y, width, and height must be integers (1/100 mm)."))
        if width <= 0 or height <= 0:
            return _invalid(_("width and height must be positive (1/100 mm)."))
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        name = str(kwargs.get("name") or "").strip()
        if name and name in page_shape_names(page):
            return _invalid(_("A shape named %r already exists on this page; choose another name.") % name)
        shape: Any = None
        added = False
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Insert OLE object")):
                shape = ctx.doc.createInstance("com.sun.star.drawing.OLE2Shape")
                if shape is None:
                    return self._tool_error(_("Could not create an OLE shape."), code="OLE_INSERT_FAILED")
                page.add(shape)
                added = True
                shape.setPosition(Point(x, y))
                shape.setSize(Size(width, height))
                shape.CLSID = clsid
                if name:
                    shape.Name = name
                shape_name = ensure_shape_name(page, shape)
                index = page.getCount() - 1
        except Exception as exc:
            if added and shape is not None:
                remove_shapes(page, [shape], doc=ctx.doc)
            reraise_if_disposed(exc)
            log.exception("ole_shape_insert failed")
            return self._tool_error(_("Could not insert the embedded OLE object (unknown or unusable CLSID?): %s") % exc, code="OLE_INSERT_FAILED")
        return {"status": "ok", "page": actual_idx, "index": index, "name": shape_name, "ole_shape": _describe_ole(shape)}


class OleShapeGet(ToolDrawShapeBase):
    """Read an embedded OLE shape's CLSID, model type, position, and size."""

    name: str | None = "ole_shape_get"
    description: str = "Get an OLE shape's CLSID, embedded model implementation name (when one is loaded), name, position, and size."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the OLE shape."},
            "page": DRAW_PAGE_PROPERTY,
        },
        "required": ["shape"],
    }
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        shape_type = uno_read(lambda: str(shape.getShapeType()), "")
        if not shape_type.endswith("OLE2Shape"):
            return make_tool_error(_("Shape %r is not an OLE shape (type %s).") % (kwargs["shape"], shape_type or _("unknown")), code="NOT_OLE_SHAPE")
        return {"status": "ok", "page": actual_idx, "ole_shape": _describe_ole(shape)}
