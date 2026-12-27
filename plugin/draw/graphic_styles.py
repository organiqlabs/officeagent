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
"""Named graphic styles (StyleFamilies ``graphics``) for Draw/Impress.

The document's StyleFamilies container holds a ``graphics`` family
(27 shipped styles in current LibreOffice: standard, Filled Red, …).
A new style comes from the family's ``createInstance()`` (it is an
``XSingleServiceFactory``; there is no ``createStyle`` in PyUNO),
optionally preset with fill/line/shadow properties, then stored with
``insertByName``. Applying a style assigns the shape's ``Style``
attribute (``setStyle`` does not exist in PyUNO); shapes then follow
the style, so editing a style restyles every shape using it.
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.doc.visual_helpers import color_param
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawGraphicStyleBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shape_clone import fill_style_kind
from plugin.draw.shapes import _enum_member_name, _lookup_ref
from plugin.framework.color import parse_color_to_uno_int
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

import uno

log = logging.getLogger(__name__)


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _family(doc: Any) -> tuple[Any | None, dict[str, Any] | None]:
    families = uno_read(lambda: doc.getStyleFamilies(), None)
    if families is None or not uno_read(lambda: families.hasByName("graphics"), False):
        return None, make_tool_error(_("This document has no 'graphics' style family."), code="GRAPHIC_STYLES_UNAVAILABLE")
    return uno_read(lambda: families.getByName("graphics"), None), None


def _describe_style(style: Any) -> dict[str, Any]:
    described: dict[str, Any] = {
        "display_name": uno_read(lambda: str(style.getPropertyValue("DisplayName") or ""), ""),
        "fill_style": fill_style_kind(uno_read(lambda: style.getPropertyValue("FillStyle"), None)),
    }
    fill_color = uno_read(lambda: style.getPropertyValue("FillColor"), None)
    if type(fill_color) is int:
        described["fill_color"] = fill_color
    line_style = _enum_member_name(uno_read(lambda: style.getPropertyValue("LineStyle"), None))
    if line_style:
        described["line_style"] = line_style.lower()
    line_color = uno_read(lambda: style.getPropertyValue("LineColor"), None)
    if type(line_color) is int:
        described["line_color"] = line_color
    line_width = uno_read(lambda: style.getPropertyValue("LineWidth"), None)
    if type(line_width) is int:
        described["line_width"] = line_width
    shadow = uno_read(lambda: style.getPropertyValue("Shadow"), None)
    if type(shadow) is bool:
        described["shadow"] = shadow
    return described


def _style_changes(kwargs: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validated (property -> value) style changes from tool kwargs."""
    changes: dict[str, Any] = {}
    fill_style = kwargs.get("fill_style")
    if fill_style is not None:
        name = str(fill_style).strip().lower()
        if name not in ("solid", "none"):
            return {}, _invalid(_("fill_style must be 'solid' or 'none' for graphic styles (hatch/bitmap/gradient fills stay per-shape)."))
        changes["FillStyle"] = uno.Enum("com.sun.star.drawing.FillStyle", name.upper())
    for param, prop in (("fill_color", "FillColor"), ("line_color", "LineColor")):
        if kwargs.get(param) is not None:
            color = parse_color_to_uno_int(kwargs[param])
            if color is None:
                return {}, _invalid(_("%s is not a recognizable color (hex, name, or RGB integer).") % param)
            changes[prop] = color
    if kwargs.get("line_width") is not None:
        width = kwargs["line_width"]
        if isinstance(width, bool) or not isinstance(width, int) or width < 0:
            return {}, _invalid(_("line_width must be a non-negative integer (1/100 mm)."))
        changes["LineWidth"] = width
    if kwargs.get("shadow") is not None:
        changes["Shadow"] = bool(kwargs["shadow"])
    return changes, None


def _named_style(family: Any, name: str) -> tuple[Any | None, dict[str, Any] | None]:
    if not uno_read(lambda: family.hasByName(name), False):
        available = ", ".join(str(n) for n in uno_read(lambda: list(family.getElementNames()), []))
        return None, make_tool_error(
            _("No graphic style %r. Available styles: %s") % (name, available or _("(none)")),
            code="GRAPHIC_STYLE_NOT_FOUND",
        )
    return uno_read(lambda: family.getByName(name), None), None


class GraphicStyleList(ToolDrawGraphicStyleBase):
    """List named graphic styles with their core fill/line properties."""

    name: str | None = "graphic_style_list"
    description: str = "List the document's named graphic styles (StyleFamilies 'graphics') with display name, fill style/color, and line style/color/width."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        styles = []
        for style_name in uno_read(lambda: list(family.getElementNames()), []):
            style = uno_read(lambda n=str(style_name): family.getByName(n), None)
            if style is not None:
                styles.append({"name": str(style_name), **_describe_style(style)})
        return {"status": "ok", "styles": styles, "count": len(styles)}


class GraphicStyleGet(ToolDrawGraphicStyleBase):
    """Read one named graphic style."""

    name: str | None = "graphic_style_get"
    description: str = "Get one named graphic style's display name, fill style/color, line style/color/width, and shadow flag."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Graphic style name (see graphic_style_list)."}},
        "required": ["name"],
    }
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        style_name = str(kwargs["name"])
        style, err = _named_style(family, style_name)
        if err is not None:
            return err
        return {"status": "ok", "name": style_name, "style": _describe_style(style)}


class GraphicStyleCreate(ToolDrawGraphicStyleBase):
    """Create a named graphic style."""

    name: str | None = "graphic_style_create"
    description: str = (
        "Create a named graphic style, optionally preset with fill_style (solid/none), fill_color, line_color, "
        "line_width (1/100 mm), and shadow. Fails when the name already exists. Apply it with graphic_style_apply."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "New style name."},
            "fill_style": {"type": "string", "enum": ["solid", "none"]},
            "fill_color": color_param("Fill color."),
            "line_color": color_param("Line color."),
            "line_width": {"type": "integer", "description": "Line width in 1/100 mm."},
            "shadow": {"type": "boolean", "description": "Drop shadow on/off."},
        },
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        name = str(kwargs["name"]).strip()
        if not name:
            return _invalid(_("Style name is required."))
        changes, err = _style_changes(kwargs)
        if err is not None:
            return err
        if uno_read(lambda: family.hasByName(name), False):
            return make_tool_error(_("Graphic style %r already exists.") % name, code="GRAPHIC_STYLE_EXISTS")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Create graphic style")):
                style = family.createInstance()
                if style is None:
                    return self._tool_error(_("Could not create a graphic style."), code="GRAPHIC_STYLE_CREATE_FAILED")
                for prop, value in changes.items():
                    style.setPropertyValue(prop, value)
                family.insertByName(name, style)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("graphic_style_create failed")
            return self._tool_error(_("Could not create graphic style %r: %s") % (name, exc), code="GRAPHIC_STYLE_CREATE_FAILED")
        return {"status": "ok", "name": name, "style": _describe_style(style)}


class GraphicStyleUpdate(ToolDrawGraphicStyleBase):
    """Change a named graphic style's fill/line/shadow properties."""

    name: str | None = "graphic_style_update"
    description: str = "Change a named graphic style's fill_style, fill_color, line_color, line_width, and/or shadow. Every shape using the style restyles immediately. At least one change field is required."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Graphic style name."},
            "fill_style": {"type": "string", "enum": ["solid", "none"]},
            "fill_color": color_param("Fill color."),
            "line_color": color_param("Line color."),
            "line_width": {"type": "integer", "description": "Line width in 1/100 mm."},
            "shadow": {"type": "boolean", "description": "Drop shadow on/off."},
        },
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        style_name = str(kwargs["name"])
        style, err = _named_style(family, style_name)
        if err is not None:
            return err
        assert style is not None
        changes, err = _style_changes(kwargs)
        if err is not None:
            return err
        if not changes:
            return _invalid(_("Nothing to update: pass fill_style, fill_color, line_color, line_width, and/or shadow."))
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update graphic style")):
                for prop, value in changes.items():
                    style.setPropertyValue(prop, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("graphic_style_update failed")
            return self._tool_error(_("Could not update graphic style %r: %s") % (style_name, exc), code="GRAPHIC_STYLE_UPDATE_FAILED")
        return {"status": "ok", "name": style_name, "style": _describe_style(style)}


class GraphicStyleApply(ToolDrawGraphicStyleBase):
    """Apply a named graphic style to a shape."""

    name: str | None = "graphic_style_apply"
    description: str = "Apply a named graphic style to a shape (the shape then follows the style). Returns the style and the shape's resulting fill color."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "style": {"type": "string", "description": "Graphic style name."},
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the target shape."},
            "page": DRAW_PAGE_PROPERTY,
        },
        "required": ["style", "shape"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        style_name = str(kwargs["style"])
        style, err = _named_style(family, style_name)
        if err is not None:
            return err
        assert style is not None
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
        if err is not None:
            return err
        assert shape is not None
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Apply graphic style")):
                shape.Style = style
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("graphic_style_apply failed")
            return self._tool_error(_("Could not apply graphic style %r: %s") % (style_name, exc), code="GRAPHIC_STYLE_APPLY_FAILED")
        return {
            "status": "ok",
            "page": actual_idx,
            "style_name": style_name,
            "shape_name": uno_read(lambda: str(shape.Name or ""), ""),
            "fill_color": uno_read(lambda: shape.getPropertyValue("FillColor"), None),
        }


class GraphicStyleDelete(ToolDrawGraphicStyleBase):
    """Delete a named graphic style."""

    name: str | None = "graphic_style_delete"
    description: str = "Delete a named graphic style. LibreOffice may refuse deleting built-in styles or styles still in use."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Graphic style name to delete."}},
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        family, err = _family(ctx.doc)
        if err is not None:
            return err
        assert family is not None
        style_name = str(kwargs["name"])
        _style, err = _named_style(family, style_name)
        if err is not None:
            return err
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Delete graphic style")):
                family.removeByName(style_name)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("graphic_style_delete failed")
            return self._tool_error(_("Could not delete graphic style %r: %s") % (style_name, exc), code="GRAPHIC_STYLE_DELETE_FAILED")
        return {"status": "ok", "name": style_name}
