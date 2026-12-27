# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License is published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be distributed
# on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the specific
# language governing permissions and limitations under the License.
"""Measure (dimension-line) shapes via ``com.sun.star.drawing.MeasureShape``.

A measure shape renders a dimension line for its own bounding box: the
measured length follows from ``MeasureKind`` (STANDARD horizontal-by-
default, RADIUS for circles) and is formatted with ``MeasureUnit`` and
``MeasureDecimalPlaces`` unless ``String`` holds custom text. The enum
properties accept only their named members — out-of-range integer
values abort LibreOffice instead of raising — so every enum here is
set through ``uno.Enum`` with a tool-side whitelist, and ``MeasureUnit``
(which reads back as a plain short) through the probed int map.
"""

from __future__ import annotations

import logging
from typing import Any

import uno
from com.sun.star.awt import Point, Size

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _enum_member_name, _lookup_ref
from plugin.draw.tree import page_shape_names
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

log = logging.getLogger(__name__)

# MeasureUnit short values as read back from live shapes (the rendered
# suffixes 80.44 mm / 8.04 cm / 3.17" ... identify each value).
_UNITS: dict[str, int] = {
    "locale_default": 0,
    "mm": 1,
    "cm": 2,
    "m": 3,
    "km": 4,
    "twip": 5,
    "pt": 6,
    "pica": 7,
    "inch": 8,
    "ft": 9,
    "mile": 10,
    "unitless": 11,
    "percent": 12,
}
_UNIT_NAMES = {value: name for name, value in _UNITS.items()}

_KINDS = ("standard", "radius")
_HORZ_POSITIONS = ("auto", "left_outside", "inside", "right_outside")
_VERT_POSITIONS = ("auto", "east", "breakedline", "west")

_LENGTH_PARAMS = (
    "help_line_1_length",
    "help_line_2_length",
    "help_line_distance",
    "help_line_overhang",
    "line_distance",
    "overhang",
)
_LENGTH_PROPS = {
    "help_line_1_length": "MeasureHelpLine1Length",
    "help_line_2_length": "MeasureHelpLine2Length",
    "help_line_distance": "MeasureHelpLineDistance",
    "help_line_overhang": "MeasureHelpLineOverhang",
    "line_distance": "MeasureLineDistance",
    "overhang": "MeasureOverhang",
}
_BOOL_PARAMS = {
    "text_auto_angle": "MeasureTextAutoAngle",
    "text_rotate90": "MeasureTextRotate90",
    "text_upside_down": "MeasureTextUpsideDown",
    "show_unit": "MeasureShowUnit",
    "below_reference_edge": "MeasureBelowReferenceEdge",
}


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _measure_changes(kwargs: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Validated (property -> value) measure changes from tool kwargs."""
    changes: dict[str, Any] = {}
    kind = kwargs.get("kind")
    if kind is not None:
        name = str(kind).strip().lower()
        if name not in _KINDS:
            return {}, _invalid(_("kind must be one of: %s.") % ", ".join(_KINDS))
        changes["MeasureKind"] = uno.Enum("com.sun.star.drawing.MeasureKind", name.upper())
    unit = kwargs.get("unit")
    if unit is not None:
        unit_name = str(unit).strip().lower()
        if unit_name not in _UNITS:
            return {}, _invalid(_("unit must be one of: %s.") % ", ".join(_UNITS))
        changes["MeasureUnit"] = _UNITS[unit_name]
    if kwargs.get("decimal_places") is not None:
        places = kwargs["decimal_places"]
        if isinstance(places, bool) or not isinstance(places, int) or not 0 <= places <= 9:
            return {}, _invalid(_("decimal_places must be an integer between 0 and 9."))
        changes["MeasureDecimalPlaces"] = places
    for param, prop in _BOOL_PARAMS.items():
        if kwargs.get(param) is not None:
            changes[prop] = bool(kwargs[param])
    if kwargs.get("text_auto_angle_view") is not None:
        view = kwargs["text_auto_angle_view"]
        if isinstance(view, bool) or not isinstance(view, int) or not 0 <= view <= 35999:
            return {}, _invalid(_("text_auto_angle_view must be an integer between 0 and 35999 (hundredths of a degree)."))
        changes["MeasureTextAutoAngleView"] = view
    if kwargs.get("text_fixed_angle") is not None:
        fixed = kwargs["text_fixed_angle"]
        if isinstance(fixed, bool) or not isinstance(fixed, int) or not 0 <= fixed <= 35999:
            return {}, _invalid(_("text_fixed_angle must be an integer between 0 and 35999 (hundredths of a degree)."))
        changes["MeasureTextFixedAngle"] = fixed
    horz = kwargs.get("text_horizontal_position")
    if horz is not None:
        horz_name = str(horz).strip().lower()
        if horz_name not in _HORZ_POSITIONS:
            return {}, _invalid(_("text_horizontal_position must be one of: %s.") % ", ".join(_HORZ_POSITIONS))
        changes["MeasureTextHorizontalPosition"] = uno.Enum("com.sun.star.drawing.MeasureTextHorzPos", horz_name.upper())
    vert = kwargs.get("text_vertical_position")
    if vert is not None:
        vert_name = str(vert).strip().lower()
        if vert_name not in _VERT_POSITIONS:
            return {}, _invalid(_("text_vertical_position must be one of: %s.") % ", ".join(_VERT_POSITIONS))
        changes["MeasureTextVerticalPosition"] = uno.Enum("com.sun.star.drawing.MeasureTextVertPos", vert_name.upper())
    for param in _LENGTH_PARAMS:
        if kwargs.get(param) is not None:
            length = kwargs[param]
            if isinstance(length, bool) or not isinstance(length, int) or length < 0:
                return {}, _invalid(_("%s must be a non-negative integer (1/100 mm).") % param)
            changes[_LENGTH_PROPS[param]] = length
    return changes, None


def _describe_measure(shape: Any) -> dict[str, Any]:
    unit_value = uno_read(lambda: shape.getPropertyValue("MeasureUnit"), None)
    described: dict[str, Any] = {
        "name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), "") or uno_read(lambda: str(shape.Name or ""), ""),
        "kind": _enum_member_name(uno_read(lambda: shape.getPropertyValue("MeasureKind"), None)).lower(),
        "unit": _UNIT_NAMES.get(unit_value if type(unit_value) is int else -1, "locale_default"),
        "decimal_places": uno_read(lambda: int(shape.getPropertyValue("MeasureDecimalPlaces")), 2),
        "text": uno_read(lambda: str(shape.String or ""), ""),
    }
    position = uno_read(lambda: shape.getPosition(), None)
    if position is not None:
        described["position"] = [int(position.X), int(position.Y)]
    size = uno_read(lambda: shape.getSize(), None)
    if size is not None:
        described["size"] = [int(size.Width), int(size.Height)]
    for prop, key in (
        ("MeasureTextAutoAngle", "text_auto_angle"),
        ("MeasureTextAutoAngleView", "text_auto_angle_view"),
        ("MeasureTextFixedAngle", "text_fixed_angle"),
        ("MeasureTextRotate90", "text_rotate90"),
        ("MeasureTextUpsideDown", "text_upside_down"),
        ("MeasureShowUnit", "show_unit"),
        ("MeasureBelowReferenceEdge", "below_reference_edge"),
    ):
        value = uno_read(lambda p=prop: shape.getPropertyValue(p), None)
        if value is not None:
            described[key] = value
    horz = _enum_member_name(uno_read(lambda: shape.getPropertyValue("MeasureTextHorizontalPosition"), None))
    if horz:
        described["text_horizontal_position"] = horz.lower()
    vert = _enum_member_name(uno_read(lambda: shape.getPropertyValue("MeasureTextVerticalPosition"), None))
    if vert:
        described["text_vertical_position"] = vert.lower()
    for param in _LENGTH_PARAMS:
        value = uno_read(lambda p=_LENGTH_PROPS[param]: shape.getPropertyValue(p), None)
        if type(value) is int:
            described[param] = value
    return described


def _resolve_measure_shape(ctx: Any, kwargs: Any) -> tuple[Any, Any, int, dict[str, Any] | None]:
    page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
    _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
    if err is not None:
        return page, None, actual_idx, err
    assert shape is not None
    shape_type = uno_read(lambda: str(shape.getShapeType()), "")
    if not shape_type.endswith("MeasureShape"):
        return page, None, actual_idx, make_tool_error(_("Shape %r is not a measure shape (type %s).") % (kwargs["shape"], shape_type or _("unknown")), code="NOT_MEASURE_SHAPE")
    return page, shape, actual_idx, None


def _measure_parameters() -> dict[str, Any]:
    return {
        "kind": {"type": "string", "enum": list(_KINDS), "description": "Measurement kind: standard (linear dimension) or radius (circle radius). Default standard."},
        "unit": {"type": "string", "enum": list(_UNITS), "description": "Display unit (default locale_default, the document's measurement unit)."},
        "decimal_places": {"type": "integer", "description": "Decimal places in the measured text (0-9, default 2)."},
        "text_auto_angle": {"type": "boolean", "description": "Rotate the label to stay readable (default true)."},
        "text_auto_angle_view": {"type": "integer", "description": "Auto-angle view threshold in hundredths of a degree."},
        "text_fixed_angle": {"type": "integer", "description": "Fixed label angle in hundredths of a degree (used when text_auto_angle is false)."},
        "text_horizontal_position": {"type": "string", "enum": list(_HORZ_POSITIONS), "description": "Label position along the dimension line."},
        "text_vertical_position": {"type": "string", "enum": list(_VERT_POSITIONS), "description": "Label position perpendicular to the line helper lines."},
        "text_rotate90": {"type": "boolean", "description": "Rotate label by 90 degrees."},
        "text_upside_down": {"type": "boolean", "description": "Allow upside-down labels."},
        "show_unit": {"type": "boolean", "description": "Show the unit suffix (default true)."},
        "below_reference_edge": {"type": "boolean", "description": "Place the dimension line below the reference edge instead of above."},
        "help_line_1_length": {"type": "integer", "description": "First help-line length, 1/100 mm."},
        "help_line_2_length": {"type": "integer", "description": "Second help-line length, 1/100 mm."},
        "help_line_distance": {"type": "integer", "description": "Distance from help lines to the dimension line, 1/100 mm."},
        "help_line_overhang": {"type": "integer", "description": "Help-line overhang past the dimension line, 1/100 mm."},
        "line_distance": {"type": "integer", "description": "Dimension-line distance to the measured edge, 1/100 mm."},
        "overhang": {"type": "integer", "description": "Dimension-line overhang past the help lines, 1/100 mm."},
    }


class MeasureShapeInsert(ToolDrawShapeBase):
    """Insert a dimension-line (measure) shape."""

    name: str | None = "measure_shape_insert"
    description: str = (
        "Insert a measure (dimension-line) shape measuring its own box: x/y/width/height in 1/100 mm, plus optional "
        "kind/unit/decimal_places/label placement and help-line lengths. All measure options default to LibreOffice's "
        "when omitted; the result reports the effective values. Optional text overrides the measured label."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "x": {"type": "integer", "description": "Left position in 1/100 mm."},
            "y": {"type": "integer", "description": "Top position in 1/100 mm."},
            "width": {"type": "integer", "description": "Measured width in 1/100 mm (positive)."},
            "height": {"type": "integer", "description": "Measured height in 1/100 mm (positive)."},
            "name": {"type": "string", "description": "Shape name (unique on the page)."},
            "text": {"type": "string", "description": "Custom label text instead of the measured value."},
            **_measure_parameters(),
        },
        "required": ["x", "y", "width", "height"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        changes, err = _measure_changes(kwargs)
        if err is not None:
            return err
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
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Insert measure shape")):
                shape = ctx.doc.createInstance("com.sun.star.drawing.MeasureShape")
                if shape is None:
                    return self._tool_error(_("Could not create a measure shape."), code="MEASURE_INSERT_FAILED")
                shape.setPosition(Point(x, y))
                shape.setSize(Size(width, height))
                page.add(shape)
                for prop, value in changes.items():
                    shape.setPropertyValue(prop, value)
                if name:
                    shape.Name = name
                if kwargs.get("text") is not None:
                    shape.String = str(kwargs["text"])
                index = page.getCount() - 1
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("measure_shape_insert failed")
            return self._tool_error(_("Could not insert the measure shape: %s") % exc, code="MEASURE_INSERT_FAILED")
        return {"status": "ok", "page": actual_idx, "index": index, "measure_shape": _describe_measure(shape)}


class MeasureShapeGet(ToolDrawShapeBase):
    """Read a measure shape's dimension settings and measured text."""

    name: str | None = "measure_shape_get"
    description: str = "Get a measure shape's kind, unit, decimal places, label placement, help-line lengths, measured text, position, and size."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the measure shape."},
            "page": DRAW_PAGE_PROPERTY,
        },
        "required": ["shape"],
    }
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_measure_shape(ctx, kwargs)
        if err is not None:
            return err
        return {"status": "ok", "page": actual_idx, "measure_shape": _describe_measure(shape)}


class MeasureShapeUpdate(ToolDrawShapeBase):
    """Change a measure shape's dimension settings."""

    name: str | None = "measure_shape_update"
    description: str = "Update a measure shape's kind, unit, decimal places, label placement, help-line lengths, and/or custom text. At least one change field is required. Delete with shape_delete."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the measure shape."},
            "page": DRAW_PAGE_PROPERTY,
            "text": {"type": "string", "description": "Custom label text instead of the measured value."},
            **_measure_parameters(),
        },
        "required": ["shape"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        changes, err = _measure_changes(kwargs)
        if err is not None:
            return err
        if not changes and kwargs.get("text") is None:
            return _invalid(_("Nothing to update: pass at least one measure field or text."))
        _page, shape, actual_idx, err = _resolve_measure_shape(ctx, kwargs)
        if err is not None:
            return err
        assert shape is not None
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update measure shape")):
                for prop, value in changes.items():
                    shape.setPropertyValue(prop, value)
                if kwargs.get("text") is not None:
                    shape.String = str(kwargs["text"])
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("measure_shape_update failed")
            return self._tool_error(_("Could not update the measure shape: %s") % exc, code="MEASURE_UPDATE_FAILED")
        return {"status": "ok", "page": actual_idx, "measure_shape": _describe_measure(shape)}
