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
"""3D shape and scene creation tools (``com.sun.star.drawing.Shape3D*``).

Cube and sphere carry ``D3DSize``/``D3DPosition`` (``Direction3D`` /
``Position3D`` structs, readable only once the shape lives in a page or
scene); extrude, lathe, and polygon shapes derive their geometry from
``D3DPolyPolygon3D`` (``PolyPolygonShape3D``: ``SequenceX/Y/Z`` are
sequences of per-polygon double sequences). Extrude adds ``D3DDepth``;
lathe adds ``D3DEndAngle`` (tenths of a degree) and segment counts.
Scenes (``Shape3DSceneObject``) have no size or position properties at
all — ``setSize`` silently does nothing on every 3D shape here — so
placement is expressed only through the D3D properties above.

A scene must already be on the page before children are added, and
``scene.add`` only accepts shapes that are not on any page yet, so the
scene workflow is: create the scene, then create shapes with
``into_scene`` naming it.
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.tree import page_shape_names
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.uno_context import supports_service

log = logging.getLogger(__name__)

_KINDS: dict[str, str] = {
    "cube": "Shape3DCubeObject",
    "sphere": "Shape3DSphereObject",
    "extrude": "Shape3DExtrudeObject",
    "lathe": "Shape3DLatheObject",
    "polygon": "Shape3DPolygonObject",
    "scene": "Shape3DSceneObject",
}

# Creation uses the Shape3DSceneObject service, but a live scene reports
# the Shape3DScene service (verified against getSupportedServiceNames).
_SCENE_SERVICE = "com.sun.star.drawing.Shape3DScene"


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _int_triple(value: Any, label: str) -> tuple[tuple[int, int, int] | None, dict[str, Any] | None]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None, _invalid(_("%s must be a [x, y, z] list of three integers (1/100 mm).") % label)
    try:
        triple = (int(value[0]), int(value[1]), int(value[2]))
    except (TypeError, ValueError):
        return None, _invalid(_("%s must contain only integers (1/100 mm).") % label)
    return triple, None


def _polygon_points(value: Any, *, triples: bool, close_loop: bool) -> tuple[tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]] | None, dict[str, Any] | None]:
    """(SequenceX, SequenceY, SequenceZ) for one polygon from model points."""
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return None, _invalid(_("polygon needs at least 3 points."))
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for point in value:
        if not isinstance(point, (list, tuple)) or len(point) != (3 if triples else 2):
            return None, _invalid(_("Each polygon point must be %s integers (1/100 mm).") % ("[x, y, z]" if triples else "[x, y]"))
        try:
            coords = [float(c) for c in point]
        except (TypeError, ValueError):
            return None, _invalid(_("Polygon points must be numbers (1/100 mm)."))
        xs.append(coords[0])
        ys.append(coords[1])
        zs.append(coords[2] if triples else 0.0)
    if close_loop and (xs[0] != xs[-1] or ys[0] != ys[-1] or zs[0] != zs[-1]):
        xs.append(xs[0])
        ys.append(ys[0])
        zs.append(zs[0])
    return (tuple(xs), tuple(ys), tuple(zs)), None


def _set_polygon(shape: Any, sequences: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]]) -> None:
    poly = shape.getPropertyValue("D3DPolyPolygon3D")
    poly.SequenceX = (sequences[0],)
    poly.SequenceY = (sequences[1],)
    poly.SequenceZ = (sequences[2],)
    shape.setPropertyValue("D3DPolyPolygon3D", poly)


def _find_scene(page: Any, name: str) -> tuple[Any | None, dict[str, Any] | None]:
    for index in range(uno_read(lambda: int(page.getCount()), 0)):
        shape = uno_read(lambda i=index: page.getByIndex(i), None)
        if shape is None:
            continue
        if uno_read(lambda s=shape: str(s.getPropertyValue("Name") or ""), "") != name:
            continue
        if not supports_service(shape, _SCENE_SERVICE):
            return None, _invalid(_("Shape %r on this page is not a 3D scene.") % name)
        return shape, None
    return None, _invalid(_("No shape named %r on this page to use as the scene.") % name)


class Shape3DCreate(ToolDrawShapeBase):
    """Create a 3D shape (cube, sphere, extrude, lathe, polygon, or scene)."""

    name: str | None = "shape3d_create"
    description: str = (
        "Create a 3D shape on a Draw/Impress page (all lengths in 1/100 mm, the unit shapes use). "
        "cube/sphere take size [w, h, d] and position [x, y, z] (the stored minimum-corner vector); "
        "extrude takes a closed `polygon` ([x, y] points) and `depth`; lathe takes a profile `polygon` "
        "plus optional end_angle (degrees) and segment counts; polygon takes 3D points [[x, y, z], ...]; "
        "scene creates an empty scene for later shapes. With `into_scene` naming an existing scene on the "
        "page, the new shape goes into that scene instead of onto the page. Scenes take no size/position."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(_KINDS), "description": "Which 3D shape service to create."},
            "page": DRAW_PAGE_PROPERTY,
            "name": {"type": "string", "description": "Shape name (unique on the page). Auto-named when omitted."},
            "size": {"type": "array", "items": {"type": "integer"}, "description": "cube/sphere only: [width, height, depth] in 1/100 mm (D3DSize)."},
            "position": {"type": "array", "items": {"type": "integer"}, "description": "cube/sphere only: [x, y, z] stored position in 1/100 mm (D3DPosition)."},
            "depth": {"type": "integer", "description": "extrude only: extrusion depth in 1/100 mm (D3DDepth)."},
            "polygon": {"type": "array", "items": {"type": "array", "items": {"type": "integer"}}, "description": "extrude/lathe: [[x, y], ...] profile points in 1/100 mm (closed automatically); polygon: [[x, y, z], ...] points."},
            "end_angle": {"type": "number", "description": "lathe only: sweep angle in degrees (default 360)."},
            "horizontal_segments": {"type": "integer", "description": "sphere/lathe only: horizontal segment count."},
            "vertical_segments": {"type": "integer", "description": "sphere/lathe only: vertical segment count."},
            "into_scene": {"type": "string", "description": "Name of an existing 3D scene on the page: add the new shape into it instead of onto the page."},
        },
        "required": ["kind"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        kind = str(kwargs.get("kind") or "").strip().lower()
        service_tail = _KINDS.get(kind)
        if service_tail is None:
            return _invalid(_("kind must be one of: %s.") % ", ".join(_KINDS))
        doc = ctx.doc
        page, actual_idx = DrawBridge(doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)

        sized = kind in ("cube", "sphere")
        polygonal = kind in ("extrude", "lathe", "polygon")
        if kwargs.get("size") is not None and not sized:
            return _invalid(_("size only applies to cube/sphere, not %s.") % kind)
        if kwargs.get("position") is not None and not sized:
            return _invalid(_("position only applies to cube/sphere, not %s.") % kind)
        if kwargs.get("depth") is not None and kind != "extrude":
            return _invalid(_("depth only applies to extrude."))
        if kwargs.get("polygon") is not None and not polygonal:
            return _invalid(_("polygon only applies to extrude/lathe/polygon, not %s.") % kind)
        if kwargs.get("end_angle") is not None and kind != "lathe":
            return _invalid(_("end_angle only applies to lathe."))
        if (kwargs.get("horizontal_segments") is not None or kwargs.get("vertical_segments") is not None) and kind not in ("sphere", "lathe"):
            return _invalid(_("segment counts only apply to sphere/lathe."))
        into_scene = str(kwargs.get("into_scene") or "").strip()
        if into_scene and kind == "scene":
            return _invalid(_("A scene cannot be placed into another scene."))
        name = str(kwargs.get("name") or "").strip()
        if name and name in page_shape_names(page):
            return make_tool_error("A shape named %r already exists on this page; choose another name or edit that shape." % name, code="INVALID_PARAM")

        size_triple: tuple[int, int, int] | None = None
        pos_triple: tuple[int, int, int] | None = None
        if kwargs.get("size") is not None:
            size_triple, err = _int_triple(kwargs["size"], "size")
            if err is not None:
                return err
            assert size_triple is not None
            if min(size_triple) <= 0:
                return _invalid(_("size components must be positive (1/100 mm)."))
        if kwargs.get("position") is not None:
            pos_triple, err = _int_triple(kwargs["position"], "position")
            if err is not None:
                return err
        sequences: tuple[tuple[float, ...], tuple[float, ...], tuple[float, ...]] | None = None
        if kwargs.get("polygon") is not None:
            sequences, err = _polygon_points(kwargs["polygon"], triples=(kind == "polygon"), close_loop=(kind != "polygon"))
            if err is not None:
                return err

        try:
            with WriterCompoundUndo(doc, _("OfficeAgent: Create 3D shape")):
                shape = doc.createInstance(f"com.sun.star.drawing.{service_tail}")
                if shape is None:
                    return self._tool_error(_("Could not create %s shape.") % kind, code="SHAPE3D_CREATE_FAILED")
                if kind == "scene":
                    page.add(shape)
                elif into_scene:
                    scene, scene_err = _find_scene(page, into_scene)
                    if scene_err is not None:
                        return scene_err
                    assert scene is not None
                    scene.add(shape)
                else:
                    page.add(shape)
                if name:
                    shape.setPropertyValue("Name", name)
                if sized:
                    if size_triple is not None:
                        dim = shape.getPropertyValue("D3DSize")
                        dim.DirectionX, dim.DirectionY, dim.DirectionZ = (float(v) for v in size_triple)
                        shape.setPropertyValue("D3DSize", dim)
                    if pos_triple is not None:
                        pos = shape.getPropertyValue("D3DPosition")
                        pos.PositionX, pos.PositionY, pos.PositionZ = (float(v) for v in pos_triple)
                        shape.setPropertyValue("D3DPosition", pos)
                if sequences is not None:
                    _set_polygon(shape, sequences)
                if kind == "extrude" and kwargs.get("depth") is not None:
                    shape.setPropertyValue("D3DDepth", int(kwargs["depth"]))
                if kind == "lathe" and kwargs.get("end_angle") is not None:
                    shape.setPropertyValue("D3DEndAngle", int(float(kwargs["end_angle"]) * 10))
                if kwargs.get("horizontal_segments") is not None:
                    shape.setPropertyValue("D3DHorizontalSegments", int(kwargs["horizontal_segments"]))
                if kwargs.get("vertical_segments") is not None:
                    shape.setPropertyValue("D3DVerticalSegments", int(kwargs["vertical_segments"]))
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("shape3d_create failed")
            return self._tool_error(_("Could not create 3D %s shape: %s") % (kind, exc), code="SHAPE3D_CREATE_FAILED")
        result: dict[str, Any] = {"status": "ok", "kind": kind, "page": actual_idx, "name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), name)}
        if into_scene:
            result["scene"] = into_scene
        return result
