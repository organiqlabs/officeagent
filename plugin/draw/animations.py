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
"""Slide/shape animations via ``XAnimationNodeSupplier``.

``page.getAnimationNode()`` returns the page's animation root (a
``ParallelTimeContainer`` whose ``UserData`` carries ``node-type`` 5);
the main click sequence is a ``SequenceTimeContainer`` child, each
click step a parallel container holding leaf effects (``AnimateSet``,
``AnimateMotion``, …). Animation nodes are not property sets in PyUNO:
their fields (``Duration``, ``AttributeName``, ``From``/``To``/``By``,
``Values``, ``Target``) are plain attributes, containers append with
``appendChild`` and enumerate with ``createEnumeration``. The target
attribute is named ``Target``, not ``TargetElement``.

Authored effects: ``AnimateSet`` fade/appear, ``AnimateMotion`` paths,
``AnimateColor`` changes, ``AnimateTransform`` scale/rotate/translate,
``TransitionFilter``, ``Command`` and ``Audio`` leaves — all appended to the
main click sequence. Enum-valued fields (TransformType, Transition, Command)
use the integer mappings verified by ODF export round-trips (LibreOffice
writes the SMIL names back), since PyUNO cannot resolve those enum type
names in this build.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import uno

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.framework.color import parse_color_to_uno_int
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.doc.visual_helpers import color_param
from plugin.framework.i18n import _
from plugin.framework.uno_context import enum_has_more

log = logging.getLogger(__name__)

_EFFECTS = ("fade_in", "fade_out", "appear", "motion", "color", "scale", "rotate", "skew_x", "skew_y", "transition", "command", "audio")
# TransitionFilter Transition ints, verified by ODF export (smil:type) round-trip for 0..41;
# only the common subset gets friendly words here.
_TRANSITIONS = {"bar": 1, "box": 2, "four_box": 3, "barn_door": 4, "diagonal": 5, "iris": 12, "ellipse": 17, "clock": 22, "fan": 25, "snake": 30, "spiral": 31, "waterfall": 34, "push": 35, "slide": 36, "fade": 37, "random_bars": 38, "checkerboard": 39, "dissolve": 40, "blinds": 41}
# Command leaf Command ints, likewise export-verified (anim:command).
_COMMANDS = {"custom": 0, "verb": 1, "play": 2, "toggle-pause": 3, "stop": 4, "stop-audio": 5}
# SMIL/preset attribute words -> the UNO AttributeName the slideshow engine reads.
_COLOR_ATTRIBUTES = {"color": "Color", "fill": "FillColor", "line": "LineColor"}
# AnimateTransform TransformType ints, verified by ODF export (svg:type) round-trip:
# 0=translate, 1=scale, 2=rotate, 3=skewX, 4=skewY.
_TRANSFORM_TYPES = {"scale": 1, "rotate": 2, "skew_x": 3, "skew_y": 4}
_MAX_DEPTH = 12
_MAX_NODES = 200


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _children(node: Any) -> list[Any]:
    if not hasattr(node, "createEnumeration"):
        return []
    enum = uno_read(lambda: node.createEnumeration(), None)
    if enum is None:
        return []
    out: list[Any] = []
    while enum_has_more(enum):
        out.append(enum.nextElement())
    return out


def _service_label(node: Any) -> str:
    services = uno_read(lambda: [str(s) for s in node.getSupportedServiceNames()], [])
    for service in services:
        if service.startswith("com.sun.star.animations."):
            return service.rsplit(".", 1)[-1]
    return ""


def _node_type(node: Any) -> int | None:
    for item in uno_read(lambda: list(node.UserData), []):
        if uno_read(lambda it=item: str(it.Name), "") == "node-type":
            value = uno_read(lambda it=item: it.Value, None)
            if value is None:
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None
    return None


def _target_name(node: Any) -> str:
    target = getattr(node, "Target", None)
    if target is None:
        return ""
    return uno_read(lambda: str(target.getPropertyValue("Name") or ""), "")


def _describe_value(value: Any) -> Any:
    """JSON-safe form of an animation field: awt.Point structs become {x, y} dicts."""
    if hasattr(value, "X") and hasattr(value, "Y"):
        return {"x": value.X, "y": value.Y}
    return value


def _describe(node: Any, depth: int, budget: list[int]) -> dict[str, Any]:
    budget[0] -= 1
    described: dict[str, Any] = {"type": _service_label(node)}
    node_type = _node_type(node)
    if node_type is not None:
        described["node_type"] = node_type
    duration = getattr(node, "Duration", None)
    if duration is not None:
        described["duration"] = duration
    attribute_name = getattr(node, "AttributeName", None)
    if attribute_name:
        described["attribute_name"] = str(attribute_name)
    # From/To/By also occur on nodes without AttributeName (AnimateMotion path offsets).
    for field in ("From", "To", "By"):
        value = getattr(node, field, None)
        if value is not None:
            described[field.lower()] = _describe_value(value)
    values = getattr(node, "Values", None)
    if values:
        described["values"] = [_describe_value(v) for v in values]
    # Effect-specific fields outside AttributeName (motion path, transform/transition/
    # command/audio leaves): include whichever the node carries.
    for field, key in (("Path", "path"), ("TransformType", "transform_type"), ("Transition", "transition"), ("Subtype", "subtype"), ("Mode", "mode"), ("FadeColor", "fade_color"), ("Command", "command"), ("Parameter", "parameter"), ("Source", "source")):
        value = getattr(node, field, None)
        if value is not None:
            described[key] = _describe_value(value)
    begin = getattr(node, "Begin", None)
    if begin is not None:
        described["begin"] = begin
    repeat = getattr(node, "RepeatCount", None)
    if repeat is not None:
        described["repeat_count"] = repeat
    acceleration = getattr(node, "Acceleration", None)
    if acceleration:
        described["acceleration"] = acceleration
    decelerate = getattr(node, "Decelerate", None)
    if decelerate:
        described["decelerate"] = decelerate
    if getattr(node, "AutoReverse", False):
        described["auto_reverse"] = True
    target_name = _target_name(node)
    if target_name:
        described["target"] = target_name
    children = _children(node) if depth < _MAX_DEPTH else []
    if children:
        described["children"] = [_describe(child, depth + 1, budget) for child in children if budget[0] > 0]
    return described


def _animation_root(page: Any) -> tuple[Any | None, dict[str, Any] | None]:
    if not hasattr(page, "getAnimationNode"):
        return None, make_tool_error(_("This page does not expose animation nodes (XAnimationNodeSupplier)."), code="ANIMATION_UNAVAILABLE")
    root = uno_read(lambda: page.getAnimationNode(), None)
    if root is None:
        return None, make_tool_error(_("This page does not expose animation nodes (XAnimationNodeSupplier)."), code="ANIMATION_UNAVAILABLE")
    return root, None


def _create_node(ctx: Any, service: str) -> Any:
    smgr = ctx.ctx.getServiceManager()
    return smgr.createInstanceWithContext(service, ctx.ctx)


def _timing_attrs(kwargs: Any, *, with_duration: bool) -> tuple[dict[str, Any], str | None]:
    """Validate optional timing params; return ({UNO attr: value}, None) or ({}, error)."""
    out: dict[str, Any] = {}
    specs = (("begin_s", "Begin", 0.0, None), ("repeat_count", "RepeatCount", 0.0, None), ("accelerate", "Acceleration", 0.0, 1.0), ("decelerate", "Decelerate", 0.0, 1.0))
    if with_duration:
        specs = (("duration_s", "Duration", 0.0, None),) + specs
    for param, attr, low, high in specs:
        value = kwargs.get(param)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < low or (high is not None and value > high):
            return {}, _("%s must be a number from %s to %s.") % (param, low, high if high is not None else "above")
        if param in ("duration_s", "repeat_count") and value <= 0:
            return {}, _("%s must be positive.") % param
        out[attr] = float(value) if attr != "RepeatCount" else value
    if kwargs.get("auto_reverse") is not None:
        out["AutoReverse"] = bool(kwargs["auto_reverse"])
    return out, None


def _leaf_end(leaf: Any) -> float:
    """Begin + Duration of a leaf (missing values count as 0)."""
    try:
        return float(getattr(leaf, "Begin", None) or 0.0) + float(getattr(leaf, "Duration", None) or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _main_sequence(ctx: Any, root: Any) -> Any:
    """The root's SequenceTimeContainer child, created and appended if absent."""
    for child in _children(root):
        if _service_label(child) == "SequenceTimeContainer":
            return child
    sequence = _create_node(ctx, "com.sun.star.animations.SequenceTimeContainer")
    root.appendChild(sequence)
    return sequence


class SlideAnimationGet(ToolDrawShapeBase):
    """Read a page's animation tree."""

    name: str | None = "slide_animation_get"
    description: str = "Read a slide's animation tree as nested {type, node_type, duration, attribute_name/from/to/values, target, children} entries. Defaults to the active slide."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        root, err = _animation_root(page)
        if err is not None:
            return err
        assert root is not None
        return {"status": "ok", "page": actual_idx, "animation": _describe(root, 0, [_MAX_NODES])}


class SlideAnimationAdd(ToolDrawShapeBase):
    """Add a simple entrance/exit effect to a shape."""

    name: str | None = "slide_animation_add"
    description: str = (
        "Add an animation effect for a shape to the slide's main sequence as a new click step: fade_in/fade_out "
        "animate the slideshow engine's Opacity attribute (0->1 / 1->0); appear sets Visibility; motion follows a "
        "SMIL path (path, e.g. 'M 0 0 L 0.5 0' in slide-relative units, optional by_x/by_y offset in 1/100 mm); "
        "color interpolates an attribute (color_attribute: color/fill/line) from color_from to color_to; "
        "scale grows/shrinks to to_x/to_y factors; rotate spins by rotation_degrees; skew_x/skew_y skew by skew_degrees; "
        "transition plays a TransitionFilter (transition word, subtype, in/out mode, fade_color for fade); "
        "command runs a Command leaf (play/stop/toggle-pause/stop-audio, or custom/verb with parameter); "
        "audio plays a media Source URL (shape optional for audio, ignored as a target). "
        "start selects the trigger (on_click new step (default), with_previous, after_previous); begin_s/repeat_count/accelerate/decelerate/auto_reverse set per-effect timing."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the target shape (not required for effect='audio')."},
            "page": DRAW_PAGE_PROPERTY,
            "effect": {"type": "string", "enum": list(_EFFECTS), "description": "fade_in, fade_out, appear, motion, color, scale, rotate, skew_x, skew_y, transition, command, or audio."},
            "duration_s": {"type": "number", "default": 0.5, "description": "Effect duration in seconds."},
            "start": {"type": "string", "enum": ["on_click", "with_previous", "after_previous"], "default": "on_click", "description": "Trigger: on_click starts a new click step; with_previous joins the last step at its start; after_previous joins the last step right after its current end."},
            "begin_s": {"type": "number", "minimum": 0, "description": "Delay in seconds from the start of its click step before this effect begins (added to the after_previous offset)."},
            "repeat_count": {"type": "number", "description": "How many times the effect repeats (> 0; omit for play once)."},
            "accelerate": {"type": "number", "minimum": 0, "maximum": 1, "description": "Acceleration fraction of the duration (0 = steady)."},
            "decelerate": {"type": "number", "minimum": 0, "maximum": 1, "description": "Deceleration fraction of the duration (0 = steady)."},
            "auto_reverse": {"type": "boolean", "description": "Play backward after finishing (ping-pong)."},
            "path": {"type": "string", "description": "Motion path for effect='motion' (required there), SMIL path syntax in slide-relative units, e.g. 'M 0 0 L 0.5 0 C 0.6 0.1 0.7 0.2 0.8 0.3'."},
            "by_x": {"type": "integer", "description": "Optional motion By offset X in 1/100 mm (with by_y)."},
            "by_y": {"type": "integer", "description": "Optional motion By offset Y in 1/100 mm (with by_x)."},
            "color_from": color_param("Start color for effect='color' (required there)."),
            "color_to": color_param("End color for effect='color' (required there)."),
            "color_attribute": {"type": "string", "enum": ["color", "fill", "line"], "default": "fill", "description": "Which color effect='color' animates: text color, fill color, or line color."},
            "to_x": {"type": "number", "description": "Scale end factor X for effect='scale' (1.5 = 150%)."},
            "to_y": {"type": "number", "description": "Scale end factor Y for effect='scale'."},
            "rotation_degrees": {"type": "number", "description": "Spin amount in degrees for effect='rotate' (360 = one full turn)."},
            "skew_degrees": {"type": "number", "description": "Skew amount in degrees for effect='skew_x'/'skew_y'."},
            "transition": {"type": "string", "enum": sorted(_TRANSITIONS), "description": "Transition kind for effect='transition' (required there)."},
            "subtype": {"type": "integer", "minimum": 0, "default": 0, "description": "Transition subtype index for effect='transition' (0 = preset default variant)."},
            "mode": {"type": "string", "enum": ["in", "out"], "default": "in", "description": "Transition direction for effect='transition'."},
            "fade_color": color_param("Fade color for effect='transition' with transition='fade'."),
            "command": {"type": "string", "enum": sorted(_COMMANDS), "description": "Command for effect='command' (required there): play/stop/toggle-pause/stop-audio media commands, or custom/verb with parameter."},
            "parameter": {"type": "string", "description": "Command parameter for effect='command' with command='custom' (a UNO command URL like 'uno:NextSlide') or 'verb' (OLE verb name)."},
            "source": {"type": "string", "description": "Media URL or absolute file path for effect='audio' (required there)."},
        },
        "required": ["effect"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        effect = str(kwargs.get("effect") or "").strip().lower()
        if effect not in _EFFECTS:
            return _invalid(_("effect must be one of: %s.") % ", ".join(_EFFECTS))
        try:
            duration = float(kwargs.get("duration_s", 0.5))
        except (TypeError, ValueError):
            return _invalid(_("duration_s must be a number of seconds."))
        if duration <= 0:
            return _invalid(_("duration_s must be positive."))
        path = str(kwargs.get("path") or "").strip()
        if effect == "motion" and not path:
            return _invalid(_("effect 'motion' requires path (a SMIL motion path like 'M 0 0 L 0.5 0')."))
        by_x, by_y = kwargs.get("by_x"), kwargs.get("by_y")
        if (by_x is None) != (by_y is None):
            return _invalid(_("by_x and by_y must be passed together."))
        color_from = color_to = None
        color_attribute = str(kwargs.get("color_attribute") or "fill").strip().lower()
        if effect == "color":
            if color_attribute not in _COLOR_ATTRIBUTES:
                return _invalid(_("color_attribute must be one of: %s.") % ", ".join(_COLOR_ATTRIBUTES))
            color_from = parse_color_to_uno_int(kwargs.get("color_from"))
            color_to = parse_color_to_uno_int(kwargs.get("color_to"))
            if color_from is None or color_to is None:
                return _invalid(_("effect 'color' requires color_from and color_to colors."))
        scale_to: tuple[float, float] | None = None
        spin_degrees: float | None = None
        if effect == "scale":
            try:
                scale_to = (float(kwargs["to_x"]), float(kwargs["to_y"]))
            except (KeyError, TypeError, ValueError):
                return _invalid(_("effect 'scale' requires numeric to_x and to_y scale factors."))
            if scale_to[0] <= 0 or scale_to[1] <= 0:
                return _invalid(_("scale factors to_x/to_y must be positive."))
        elif effect in ("rotate", "skew_x", "skew_y"):
            param = "rotation_degrees" if effect == "rotate" else "skew_degrees"
            try:
                spin_degrees = float(kwargs[param])
            except (KeyError, TypeError, ValueError):
                return _invalid(_("effect '%s' requires numeric %s.") % (effect, param))
        transition_int: int | None = None
        fade_color_int: int | None = None
        command_int: int | None = None
        if effect == "transition":
            transition_word = str(kwargs.get("transition") or "").strip().lower()
            if transition_word not in _TRANSITIONS:
                return _invalid(_("effect 'transition' requires transition to be one of: %s.") % ", ".join(sorted(_TRANSITIONS)))
            transition_int = _TRANSITIONS[transition_word]
            subtype = kwargs.get("subtype", 0)
            if isinstance(subtype, bool) or not isinstance(subtype, int) or subtype < 0:
                return _invalid(_("subtype must be a non-negative integer."))
            if str(kwargs.get("mode") or "in").strip().lower() not in ("in", "out"):
                return _invalid(_("mode must be 'in' or 'out'."))
            if kwargs.get("fade_color") is not None:
                fade_color_int = parse_color_to_uno_int(kwargs["fade_color"])
                if fade_color_int is None:
                    return _invalid(_("fade_color is not a color."))
        elif effect == "command":
            command_word = str(kwargs.get("command") or "").strip().lower()
            if command_word not in _COMMANDS:
                return _invalid(_("effect 'command' requires command to be one of: %s.") % ", ".join(sorted(_COMMANDS)))
            command_int = _COMMANDS[command_word]
            if command_word in ("custom", "verb") and not str(kwargs.get("parameter") or "").strip():
                return _invalid(_("command '%s' requires parameter.") % command_word)
        elif effect == "audio":
            if not str(kwargs.get("source") or "").strip():
                return _invalid(_("effect 'audio' requires source (a media URL or absolute file path)."))
        start_mode = str(kwargs.get("start") or "on_click").strip().lower()
        if start_mode not in ("on_click", "with_previous", "after_previous"):
            return _invalid(_("start must be one of: on_click, with_previous, after_previous."))
        timing_attrs, timing_err = _timing_attrs(kwargs, with_duration=False)
        if timing_err is not None:
            return _invalid(timing_err)
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        shape = None
        if kwargs.get("shape") is not None or effect != "audio":
            if kwargs.get("shape") is None:
                return _invalid(_("shape is required for effect '%s'.") % effect)
            _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
            if err is not None:
                return err
            assert shape is not None
        root, err = _animation_root(page)
        if err is not None:
            return err
        assert root is not None
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Add animation")):
                sequence = _main_sequence(ctx, root)
                steps = _children(sequence)
                begin_offset = 0.0
                if start_mode != "on_click" and steps:
                    parallel = steps[-1]
                    if start_mode == "after_previous":
                        begin_offset = max((_leaf_end(leaf) for leaf in _children(parallel)), default=0.0)
                else:
                    parallel = _create_node(ctx, "com.sun.star.animations.ParallelTimeContainer")
                    sequence.appendChild(parallel)
                if effect == "motion":
                    leaf = _create_node(ctx, "com.sun.star.animations.AnimateMotion")
                    setattr(leaf, "Target", shape)
                    setattr(leaf, "Path", path)
                    if by_x is not None and by_y is not None:
                        setattr(leaf, "By", uno.createUnoStruct("com.sun.star.awt.Point", X=int(by_x), Y=int(by_y)))
                elif effect == "color":
                    leaf = _create_node(ctx, "com.sun.star.animations.AnimateColor")
                    setattr(leaf, "Target", shape)
                    setattr(leaf, "AttributeName", _COLOR_ATTRIBUTES[color_attribute])
                    setattr(leaf, "From", color_from)
                    setattr(leaf, "To", color_to)
                elif effect in _TRANSFORM_TYPES:
                    leaf = _create_node(ctx, "com.sun.star.animations.AnimateTransform")
                    setattr(leaf, "Target", shape)
                    setattr(leaf, "TransformType", _TRANSFORM_TYPES[effect])
                    if effect == "scale":
                        # Scale factors export from a float sequence (probed), not a Point.
                        assert scale_to is not None
                        setattr(leaf, "To", scale_to)
                    else:
                        assert spin_degrees is not None
                        setattr(leaf, "By", spin_degrees)
                elif effect == "transition":
                    leaf = _create_node(ctx, "com.sun.star.animations.TransitionFilter")
                    setattr(leaf, "Target", shape)
                    assert transition_int is not None
                    setattr(leaf, "Transition", transition_int)
                    setattr(leaf, "Subtype", int(kwargs.get("subtype", 0)))
                    # Mode True exports as the default fade-in; False exports smil:mode="out" (probed).
                    setattr(leaf, "Mode", str(kwargs.get("mode") or "in").strip().lower() != "out")
                    if fade_color_int is not None:
                        setattr(leaf, "FadeColor", fade_color_int)
                elif effect == "command":
                    leaf = _create_node(ctx, "com.sun.star.animations.Command")
                    setattr(leaf, "Target", shape)
                    assert command_int is not None
                    setattr(leaf, "Command", command_int)
                    if kwargs.get("parameter") is not None:
                        setattr(leaf, "Parameter", str(kwargs["parameter"]))
                elif effect == "audio":
                    leaf = _create_node(ctx, "com.sun.star.animations.Audio")
                    source = str(kwargs["source"]).strip()
                    setattr(leaf, "Source", "file://" + source if source.startswith("/") else source)
                else:
                    leaf = _create_node(ctx, "com.sun.star.animations.AnimateSet")
                    setattr(leaf, "Target", shape)
                    if effect == "appear":
                        setattr(leaf, "AttributeName", "Visibility")
                        setattr(leaf, "Values", (True,))
                    else:
                        setattr(leaf, "AttributeName", "Opacity")
                        setattr(leaf, "From", 0.0 if effect == "fade_in" else 1.0)
                        setattr(leaf, "To", 1.0 if effect == "fade_in" else 0.0)
                if effect != "audio":
                    # Audio length is the media's own; a Duration here would truncate playback.
                    setattr(leaf, "Duration", duration)
                for attr, value in timing_attrs.items():
                    if attr == "Begin":
                        continue  # placed below with the start-mode offset
                    setattr(leaf, attr, value)
                begin_value = begin_offset + float(timing_attrs.get("Begin", 0.0))
                if begin_value or "Begin" in timing_attrs:
                    setattr(leaf, "Begin", begin_value)
                parallel.appendChild(leaf)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("slide_animation_add failed")
            return self._tool_error(_("Could not add the animation: %s") % exc, code="ANIMATION_ADD_FAILED")
        shape_name = uno_read(lambda: str(shape.getPropertyValue("Name") or ""), "") if shape is not None else ""
        return {"status": "ok", "page": actual_idx, "effect": effect, "target": shape_name, "duration_s": duration}


def _existing_sequence(root: Any) -> Any | None:
    """The root's SequenceTimeContainer child, or None when the slide has no steps yet."""
    for child in _children(root):
        if _service_label(child) == "SequenceTimeContainer":
            return child
    return None


class SlideAnimationMove(ToolDrawShapeBase):
    """Reorder click steps in a slide's main animation sequence."""

    name: str | None = "slide_animation_move"
    description: str = "Move one click step (main-sequence parallel container) to a new position: from_index -> to_index, both 0-based among steps from slide_animation_get. Steps between shift by one. One Ctrl+Z undoes it."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "from_index": {"type": "integer", "minimum": 0, "description": "Current 0-based click-step index."},
            "to_index": {"type": "integer", "minimum": 0, "description": "New 0-based click-step index."},
        },
        "required": ["from_index", "to_index"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        from_index, to_index = kwargs.get("from_index"), kwargs.get("to_index")
        if isinstance(from_index, bool) or not isinstance(from_index, int) or isinstance(to_index, bool) or not isinstance(to_index, int):
            return _invalid(_("from_index and to_index must be integers."))
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        root, err = _animation_root(page)
        if err is not None:
            return err
        assert root is not None
        sequence = _existing_sequence(root)
        steps = _children(sequence) if sequence is not None else []
        if not (0 <= from_index < len(steps)) or not (0 <= to_index < len(steps)):
            return _invalid(_("step index out of range: the slide has %d click step(s).") % len(steps))
        assert sequence is not None  # non-empty steps implies the sequence exists
        if from_index == to_index:
            return {"status": "ok", "page": actual_idx, "from_index": from_index, "to_index": to_index, "steps": len(steps)}
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Move animation step")):
                node, target = steps[from_index], steps[to_index]
                sequence.removeChild(node)
                if from_index < to_index:
                    sequence.insertAfter(node, target)
                else:
                    sequence.insertBefore(node, target)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("slide_animation_move failed")
            return self._tool_error(_("Could not move the animation step: %s") % exc, code="ANIMATION_MOVE_FAILED")
        return {"status": "ok", "page": actual_idx, "from_index": from_index, "to_index": to_index, "steps": len(steps)}


class SlideAnimationSetTiming(ToolDrawShapeBase):
    """Set timing attributes on one existing animation effect leaf."""

    name: str | None = "slide_animation_set_timing"
    description: str = "Set timing on ONE existing effect: step = click-step index, effect = leaf index within that step (both from slide_animation_get). Pass any of duration_s, begin_s, repeat_count, accelerate, decelerate, auto_reverse."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "step": {"type": "integer", "minimum": 0, "description": "0-based click-step index."},
            "effect": {"type": "integer", "minimum": 0, "description": "0-based leaf index within the step."},
            "duration_s": {"type": "number", "description": "Effect duration in seconds (> 0)."},
            "begin_s": {"type": "number", "minimum": 0, "description": "Delay in seconds from the step start."},
            "repeat_count": {"type": "number", "description": "Repeat count (> 0)."},
            "accelerate": {"type": "number", "minimum": 0, "maximum": 1, "description": "Acceleration fraction."},
            "decelerate": {"type": "number", "minimum": 0, "maximum": 1, "description": "Deceleration fraction."},
            "auto_reverse": {"type": "boolean", "description": "Play backward after finishing."},
        },
        "required": ["step", "effect"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        step, effect_idx = kwargs.get("step"), kwargs.get("effect")
        if isinstance(step, bool) or not isinstance(step, int) or isinstance(effect_idx, bool) or not isinstance(effect_idx, int):
            return _invalid(_("step and effect must be integers."))
        timing_attrs, timing_err = _timing_attrs(kwargs, with_duration=True)
        if timing_err is not None:
            return _invalid(timing_err)
        if not timing_attrs:
            return _invalid(_("Pass at least one timing value (duration_s, begin_s, repeat_count, accelerate, decelerate, auto_reverse)."))
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        root, err = _animation_root(page)
        if err is not None:
            return err
        assert root is not None
        sequence = _existing_sequence(root)
        steps = _children(sequence) if sequence is not None else []
        if not 0 <= step < len(steps):
            return _invalid(_("step %d out of range: the slide has %d click step(s).") % (step, len(steps)))
        leaves = _children(steps[step])
        if not 0 <= effect_idx < len(leaves):
            return _invalid(_("effect %d out of range: step %d has %d effect(s).") % (effect_idx, step, len(leaves)))
        leaf = leaves[effect_idx]
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Set animation timing")):
                for attr, value in timing_attrs.items():
                    setattr(leaf, attr, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("slide_animation_set_timing failed")
            return self._tool_error(_("Could not set the animation timing: %s") % exc, code="ANIMATION_TIMING_FAILED")
        readback_key = {"Duration": "duration_s", "Begin": "begin_s", "RepeatCount": "repeat_count", "Acceleration": "accelerate", "Decelerate": "decelerate", "AutoReverse": "auto_reverse"}
        timing = {readback_key[attr]: getattr(leaf, attr, None) for attr in timing_attrs}
        return {"status": "ok", "page": actual_idx, "step": step, "effect": effect_idx, "timing": timing}


class SlideAnimationClear(ToolDrawShapeBase):
    """Remove all animations from a slide."""

    name: str | None = "slide_animation_clear"
    description: str = "Remove every animation from a slide (all click steps). Defaults to the active slide."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        root, err = _animation_root(page)
        if err is not None:
            return err
        assert root is not None
        children = _children(root)
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Clear animations")):
                for child in children:
                    root.removeChild(child)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("slide_animation_clear failed")
            return self._tool_error(_("Could not clear the animations: %s") % exc, code="ANIMATION_CLEAR_FAILED")
        return {"status": "ok", "page": actual_idx, "removed": len(children)}
