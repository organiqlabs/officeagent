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

Only simple ``AnimateSet`` effects are built here (fade in/out through
the slideshow engine's ``Opacity`` attribute, appear through
``Visibility``); richer presets (motion paths, color, scale) stay
readable through ``slide_animation_get`` but are not authored.
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.uno_context import enum_has_more

log = logging.getLogger(__name__)

_EFFECTS = ("fade_in", "fade_out", "appear")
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
        for field in ("From", "To", "By"):
            value = getattr(node, field, None)
            if value is not None:
                described[field.lower()] = value
        values = getattr(node, "Values", None)
        if values:
            described["values"] = list(values)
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
        "Add an animation effect for a shape to the slide's main sequence: fade_in/fade_out animate the slideshow "
        "engine's Opacity attribute (0->1 / 1->0) over `duration_s` seconds; appear sets Visibility. The effect "
        "plays on the next click step after existing ones. Richer presets (motion, color, scale) are not authored."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the target shape."},
            "page": DRAW_PAGE_PROPERTY,
            "effect": {"type": "string", "enum": list(_EFFECTS), "description": "fade_in, fade_out, or appear."},
            "duration_s": {"type": "number", "default": 0.5, "description": "Effect duration in seconds (fade effects)."},
        },
        "required": ["shape", "effect"],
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
        page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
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
                parallel = _create_node(ctx, "com.sun.star.animations.ParallelTimeContainer")
                sequence.appendChild(parallel)
                leaf = _create_node(ctx, "com.sun.star.animations.AnimateSet")
                setattr(leaf, "Target", shape)
                if effect == "appear":
                    setattr(leaf, "AttributeName", "Visibility")
                    setattr(leaf, "Values", (True,))
                else:
                    setattr(leaf, "AttributeName", "Opacity")
                    setattr(leaf, "From", 0.0 if effect == "fade_in" else 1.0)
                    setattr(leaf, "To", 1.0 if effect == "fade_in" else 0.0)
                setattr(leaf, "Duration", duration)
                parallel.appendChild(leaf)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("slide_animation_add failed")
            return self._tool_error(_("Could not add the animation: %s") % exc, code="ANIMATION_ADD_FAILED")
        shape_name = uno_read(lambda: str(shape.getPropertyValue("Name") or ""), "")
        return {"status": "ok", "page": actual_idx, "effect": effect, "target": shape_name, "duration_s": duration}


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
