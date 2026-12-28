# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Impress slide transition and layout tools."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
import uno

from plugin.doc.visual_helpers import color_param
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawSlideLayoutBase, ToolDrawSlideTransitionsBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.layouts import apply_slide_layout, available_layout_names, layout_id, layout_name, unknown_layout_error
from plugin.framework.color import parse_color_to_uno_int
from plugin.framework.errors import available_miss_details, is_disposal, uno_read

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext


# Named FadeEffect values for agent convenience. The UNO member is key.upper().
_FADE_EFFECTS = frozenset(
    {
        "none",
        "fade_from_left",
        "fade_from_top",
        "fade_from_right",
        "fade_from_bottom",
        "fade_to_center",
        "fade_from_center",
        "move_from_left",
        "move_from_top",
        "move_from_right",
        "move_from_bottom",
        "roll_from_left",
        "roll_from_top",
        "roll_from_right",
        "roll_from_bottom",
        "uncover_to_left",
        "uncover_to_top",
        "uncover_to_right",
        "uncover_to_bottom",
        "open_vertical",
        "open_horizontal",
        "close_vertical",
        "close_horizontal",
        "dissolve",
        "random",
    }
)

_ADVANCE_MODES: dict[int, str] = {0: "on_click", 1: "auto", 2: "semi_auto"}
_ADVANCE_CHANGES: dict[str, int] = {name: change for change, name in _ADVANCE_MODES.items()}
_SPEED_ENUM: tuple[str, ...] = ("slow", "medium", "fast")
# Legacy TransitionType ints (same family as the animation TransitionFilter enum),
# verified by ODF export round-trips: setting the modern Effect syncs this value,
# setting it does not sync back (Effect can read none for types with no FadeEffect).
_TRANSITION_TYPES = {"bar": 1, "box": 2, "four_box": 3, "barn_door": 4, "diagonal": 5, "iris": 12, "ellipse": 17, "clock": 22, "fan": 25, "snake": 30, "spiral": 31, "waterfall": 34, "push": 35, "slide": 36, "fade": 37, "random_bars": 38, "checkerboard": 39, "dissolve": 40, "blinds": 41}


def _pres_enum(type_name: str, member: str) -> Any:
    """One com.sun.star.presentation enum member."""
    # uno.Enum builds the member by name, so no com.sun.star.presentation import is needed.
    return uno.Enum("com.sun.star.presentation.%s" % type_name, member)


def _transition_enum_name(value: Any) -> str:
    """Lowercase a UNO enum `.value`, or `str(value)` when the object has no `.value`."""
    return value.value.lower() if hasattr(value, "value") else str(value).lower()


class GetSlideTransition(ToolDrawSlideTransitionsBase):
    """Read the current transition settings from a slide."""

    name: str | None = "slide_get_transition"
    description: str = "Get the transition effect, speed, duration, and advance mode for an Impress slide, plus the legacy transition fields (transition_type/subtype ints, transition_direction in/out, transition_fade_color when set, high_res_duration)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page, page_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)

        # Missing Effect/Speed/Duration/TransitionDuration/Change properties get per-field
        # defaults via uno_read ("none", "medium", 0, None, on_click). Disposal still propagates.
        effect = uno_read(lambda: _transition_enum_name(page.getPropertyValue("Effect")), "none")
        speed = uno_read(lambda: _transition_enum_name(page.getPropertyValue("Speed")), "medium")
        duration = uno_read(lambda: page.getPropertyValue("Duration"), 0)
        transition_duration = uno_read(lambda: page.getPropertyValue("TransitionDuration"), None)
        change = uno_read(lambda: page.getPropertyValue("Change"), 0)
        # Legacy/alternate fields beside the modern Effect enum (probed defaults:
        # type/subtype/fade 0, direction True=in, high-res 1.0s). Setting the modern
        # Effect syncs TransitionType; setting TransitionType does not sync back.
        fade_color = uno_read(lambda: page.getPropertyValue("TransitionFadeColor"), 0)
        result: dict[str, Any] = {
            "status": "ok",
            "page": page_idx,
            "effect": effect,
            "speed": speed,
            "duration": duration,
            "transition_duration": transition_duration,
            "advance": _ADVANCE_MODES.get(change, "on_click"),
            "transition_type": uno_read(lambda: page.getPropertyValue("TransitionType"), 0),
            "transition_subtype": uno_read(lambda: page.getPropertyValue("TransitionSubtype"), 0),
            "transition_direction": "in" if uno_read(lambda: page.getPropertyValue("TransitionDirection"), True) else "out",
            "high_res_duration": uno_read(lambda: page.getPropertyValue("HighResDuration"), None),
        }
        if isinstance(fade_color, int) and fade_color:
            result["transition_fade_color"] = "#%06X" % fade_color
        return result


class SetSlideTransition(ToolDrawSlideTransitionsBase):
    """Set the transition effect on a slide."""

    name: str | None = "slide_set_transition"
    description: str = (
        "Set the transition effect on an Impress slide. "
        "Effects: none, fade_from_left/top/right/bottom, "
        "move_from_left/top/right/bottom, dissolve, random, "
        "open_vertical/horizontal, close_vertical/horizontal, "
        "roll_from_left/top/right/bottom, "
        "uncover_to_left/top/right/bottom, fade_to_center, fade_from_center. "
        "Speed: slow, medium, fast. "
        "Advance: on_click, auto, semi_auto (set duration for auto-advance). "
        "Legacy/alternate fields can also be set directly: transition_type (integer 0-41 or a word like 'fade'), transition_subtype (integer), transition_direction (in/out), transition_fade_color, high_res_duration. Legacy fields apply after effect; setting transition_type does not update the modern Effect readback."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "effect": {"type": "string", "description": ("Transition effect name (e.g. 'dissolve', 'fade_from_left', 'random', 'none'). Case-insensitive.")},
            "speed": {"type": "string", "enum": list(_SPEED_ENUM), "description": "Transition speed (default: medium)."},
            "duration": {"type": "integer", "description": "Auto-advance duration in seconds (0 = manual advance)."},
            "transition_duration": {"type": "number", "description": "Transition animation time in seconds (e.g. 1.5)."},
            "advance": {"type": "string", "enum": list(_ADVANCE_CHANGES), "description": "How to advance: on_click (default), auto, or semi_auto (object effects run automatically, click still changes the page)."},
            "transition_type": {"type": ["integer", "string"], "description": "Legacy transition type: integer 0-41, or a word (fade, dissolve, blinds, bar, box, iris, ellipse, clock, fan, snake, spiral, waterfall, push, slide, random_bars, checkerboard, diagonal, barn_door, four_box)."},
            "transition_subtype": {"type": "integer", "minimum": 0, "description": "Legacy transition subtype index (>= 0; meaning depends on transition_type)."},
            "transition_direction": {"type": "string", "enum": ["in", "out"], "description": "Legacy transition direction: in (forward) or out (reverse)."},
            "transition_fade_color": color_param("Legacy fade-through color for fade transitions."),
            "high_res_duration": {"type": "number", "description": "High-resolution transition duration in seconds (> 0); independent of transition_duration/speed."},
        },
        "required": [],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page, page_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        # Values are plain data until the write loop. _pres_enum stays inside
        # the try so ImportError is still "Could not update slide transition".
        ops: list[tuple[str, str, Any]] = []

        effect = kwargs.get("effect")
        if effect is not None:
            effect_key = str(effect).strip().lower()
            if effect_key not in _FADE_EFFECTS:
                avail = sorted(_FADE_EFFECTS)
                return self._tool_error("Unknown effect: %s" % effect, available=avail, **available_miss_details(str(effect), avail))
            ops.append(("effect", "Effect", effect_key.upper()))

        # Speed and TransitionDuration are one double in LibreOffice (sd/source/ui/unoidl/unopage.cxx, WID_PAGE_SPEED writes setTransitionDuration: slow 3 s, medium 2 s, fast 1 s), so transition_duration wins when both are passed.
        td = kwargs.get("transition_duration")
        speed = kwargs.get("speed")
        if td is not None:
            ops.append(("transition_duration", "TransitionDuration", float(td)))
        elif speed is not None:
            ops.append(("speed", "Speed", str(speed).upper()))

        duration = kwargs.get("duration")
        if duration is not None:
            ops.append(("duration", "Duration", int(duration)))

        advance = kwargs.get("advance")
        if advance is not None:
            ops.append(("advance", "Change", _ADVANCE_CHANGES[advance]))

        # Legacy/alternate fields apply after the modern Effect/speed writes (probed:
        # setting Effect syncs TransitionType, setting TransitionType does not sync back).
        raw_type = kwargs.get("transition_type")
        if raw_type is not None:
            if isinstance(raw_type, bool):
                return self._tool_error("transition_type must be an integer 0-41 or a transition word.", code="INVALID_PARAM")
            if isinstance(raw_type, int):
                if not 0 <= raw_type <= 41:
                    return self._tool_error("transition_type integer must be from 0 to 41.", code="INVALID_PARAM")
                type_int = raw_type
            elif isinstance(raw_type, str) and raw_type.strip().lower() in _TRANSITION_TYPES:
                type_int = _TRANSITION_TYPES[raw_type.strip().lower()]
            else:
                avail = sorted(_TRANSITION_TYPES)
                return self._tool_error("Unknown transition_type: %s" % (raw_type,), available=avail, **available_miss_details(str(raw_type), avail))
            ops.append(("transition_type", "TransitionType", type_int))

        subtype = kwargs.get("transition_subtype")
        if subtype is not None:
            if isinstance(subtype, bool) or not isinstance(subtype, int) or subtype < 0:
                return self._tool_error("transition_subtype must be a non-negative integer.", code="INVALID_PARAM")
            ops.append(("transition_subtype", "TransitionSubtype", subtype))

        direction = kwargs.get("transition_direction")
        if direction is not None:
            if str(direction).strip().lower() not in ("in", "out"):
                return self._tool_error("transition_direction must be 'in' or 'out'.", code="INVALID_PARAM")
            ops.append(("transition_direction", "TransitionDirection", str(direction).strip().lower() == "in"))

        fade_color = kwargs.get("transition_fade_color")
        if fade_color is not None:
            fade_int = parse_color_to_uno_int(fade_color)
            if fade_int is None:
                return self._tool_error("transition_fade_color is not a color.", code="INVALID_PARAM")
            ops.append(("transition_fade_color", "TransitionFadeColor", fade_int))

        high_res = kwargs.get("high_res_duration")
        if high_res is not None:
            if isinstance(high_res, bool) or not isinstance(high_res, (int, float)) or not high_res > 0:
                return self._tool_error("high_res_duration must be a positive number of seconds.", code="INVALID_PARAM")
            ops.append(("high_res_duration", "HighResDuration", float(high_res)))

        updated: list[str] = []
        try:
            for label, prop, val in ops:
                if prop == "Effect":
                    val = _pres_enum("FadeEffect", val)
                elif prop == "Speed":
                    val = _pres_enum("AnimationSpeed", val)
                page.setPropertyValue(prop, val)
                updated.append(label)
        except Exception as exc:
            if is_disposal(exc):
                raise
            return self._tool_error("Could not update slide transition: %s" % exc)

        return {"status": "ok", "page": page_idx, "updated": updated}


class GetSlideLayout(ToolDrawSlideLayoutBase):
    """Get the layout of an Impress slide."""

    name: str | None = "slide_get_layout"
    description: str = "Get the layout type of an Impress slide. Returns the layout ID and a human-readable name."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page, page_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        current_id = page.Layout
        layout_name_str = layout_name(current_id)
        return {"status": "ok", "page": page_idx, "layout_id": current_id, "layout_name": layout_name_str, "available_layouts": available_layout_names()}


class SetSlideLayout(ToolDrawSlideLayoutBase):
    """Set the layout of an Impress slide."""

    name: str | None = "slide_set_layout"
    description: str = (
        "Set the layout of an Impress slide. Layouts: blank, title, text, title_only, two_column_text, text_and_chart, chart, text_and_object, object, text_and_clipart, large_object, four_objects, vertical_text, two_objects, and more. Use slide_get_layout to see all available layout names."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY, "layout": {"type": "string", "description": "Layout name (e.g. 'blank', 'title', 'text_and_object')."}}, "required": ["layout"]}
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        wanted = kwargs["layout"].strip().lower()
        lid = layout_id(wanted)
        if lid is None:
            return unknown_layout_error(wanted)
        page, page_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        applied = apply_slide_layout(page, lid)
        return {"status": "ok", "page": page_idx, "layout": applied}
