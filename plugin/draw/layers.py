# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without leaving the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Draw/Impress layer management via ``XLayerSupplier``.

``doc.getLayerManager()`` returns the document's ``XLayerManager``
(also an ``XNameAccess``): ``insertNewByIndex`` creates a layer at a
position (auto-named ``Layer<n>``), ``remove(layer)`` deletes one by
object, and each layer is a property set with ``Name``, ``IsVisible``,
``IsLocked``, ``IsPrintable``, ``Title`` and ``Description``. A factory
Draw document ships five layers (layout, background,
backgroundobjects, controls, measurelines in current LibreOffice);
shapes carry a ``LayerID`` property copied on clone, so renaming or
deleting layers never rewrites existing shapes' assignments.
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import ToolDrawLayerBase
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

log = logging.getLogger(__name__)


def _manager(doc: Any) -> tuple[Any | None, dict[str, Any] | None]:
    if not hasattr(doc, "getLayerManager"):
        return None, make_tool_error(_("Layer management is not available in this document type."), code="LAYER_UNAVAILABLE")
    manager = uno_read(lambda: doc.getLayerManager(), None)
    if manager is None:
        return None, make_tool_error(_("Layer management is not available in this document type."), code="LAYER_UNAVAILABLE")
    return manager, None


def _describe(index: int, layer: Any) -> dict[str, Any]:
    return {
        "index": index,
        "name": uno_read(lambda: str(layer.getPropertyValue("Name") or ""), ""),
        "is_visible": uno_read(lambda: bool(layer.getPropertyValue("IsVisible")), True),
        "is_locked": uno_read(lambda: bool(layer.getPropertyValue("IsLocked")), False),
        "is_printable": uno_read(lambda: bool(layer.getPropertyValue("IsPrintable")), True),
        "title": uno_read(lambda: str(layer.getPropertyValue("Title") or ""), ""),
        "description": uno_read(lambda: str(layer.getPropertyValue("Description") or ""), ""),
    }


def _find(manager: Any, name: str) -> tuple[int, Any] | dict[str, Any]:
    """(index, layer) for *name*, or a LAYER_NOT_FOUND error dict."""
    for index in range(uno_read(lambda: int(manager.getCount()), 0)):
        layer = uno_read(lambda i=index: manager.getByIndex(i), None)
        if layer is not None and uno_read(lambda lyr=layer: str(lyr.getPropertyValue("Name") or ""), "") == name:
            return index, layer
    names = ", ".join(str(n) for n in uno_read(lambda: list(manager.getElementNames()), []))
    return make_tool_error(_("No layer %r. Available layers: %s") % (name, names or _("(none)")), code="LAYER_NOT_FOUND")


class LayerList(ToolDrawLayerBase):
    """List layers with visibility, locking, and print flags."""

    name: str | None = "layer_list"
    description: str = "List the document's layers in order, with name, visibility (is_visible), locking (is_locked), and printability (is_printable)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        manager, err = _manager(ctx.doc)
        if err is not None:
            return err
        assert manager is not None
        layers = []
        for index in range(uno_read(lambda: int(manager.getCount()), 0)):
            layer = uno_read(lambda i=index: manager.getByIndex(i), None)
            if layer is not None:
                layers.append(_describe(index, layer))
        return {"status": "ok", "layers": layers, "count": len(layers)}


class LayerCreate(ToolDrawLayerBase):
    """Create a layer, optionally at a position and with initial flags."""

    name: str | None = "layer_create"
    description: str = "Create a new layer at `index` (0-based position in the layer order; appends at the end when omitted). Optionally preset is_visible, is_locked, is_printable, title, and description. Fails when a layer with that name already exists."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "New layer name."},
            "index": {"type": "integer", "description": "0-based insertion position; omitted appends at the end."},
            "is_visible": {"type": "boolean", "description": "Initial visibility (default visible)."},
            "is_locked": {"type": "boolean", "description": "Initial lock state (default unlocked)."},
            "is_printable": {"type": "boolean", "description": "Initial printability (default printable)."},
            "title": {"type": "string", "description": "Layer title text."},
            "description": {"type": "string", "description": "Layer description text."},
        },
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        manager, err = _manager(ctx.doc)
        if err is not None:
            return err
        assert manager is not None
        name = str(kwargs["name"]).strip()
        if not name:
            return self._tool_error(_("Layer name is required."), code="INVALID_PARAM")
        count = uno_read(lambda: int(manager.getCount()), 0)
        index = int(kwargs["index"]) if kwargs.get("index") is not None else count
        if not 0 <= index <= count:
            return self._tool_error(_("Index %d is out of range; the document has %d layer(s).") % (index, count), code="INVALID_PARAM")
        if uno_read(lambda: manager.hasByName(name), False):
            return self._tool_error(_("Layer %r already exists.") % name, code="LAYER_EXISTS")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Create layer")):
                layer = manager.insertNewByIndex(index)
                layer.setPropertyValue("Name", name)
                for param, prop in (("is_visible", "IsVisible"), ("is_locked", "IsLocked"), ("is_printable", "IsPrintable"), ("title", "Title"), ("description", "Description")):
                    if kwargs.get(param) is not None:
                        layer.setPropertyValue(prop, kwargs[param])
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("layer_create failed")
            return self._tool_error(_("Could not create layer %r: %s") % (name, exc), code="LAYER_CREATE_FAILED")
        return {"status": "ok", "layer": _describe(index, layer)}


class LayerUpdate(ToolDrawLayerBase):
    """Rename a layer and/or change its flags."""

    name: str | None = "layer_update"
    description: str = (
        "Update a layer identified by its current `name`: rename it (new_name) and/or set is_visible, "
        "is_locked, is_printable, title, or description. At least one change field is required. Renaming a "
        "built-in layer (layout, background, ...) is allowed by UNO but those names are convention-bound; "
        "prefer renaming layers you created."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Current layer name."},
            "new_name": {"type": "string", "description": "New name for the layer."},
            "is_visible": {"type": "boolean", "description": "New visibility."},
            "is_locked": {"type": "boolean", "description": "New lock state."},
            "is_printable": {"type": "boolean", "description": "New printability."},
            "title": {"type": "string", "description": "New title text."},
            "description": {"type": "string", "description": "New description text."},
        },
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        manager, err = _manager(ctx.doc)
        if err is not None:
            return err
        assert manager is not None
        name = str(kwargs["name"])
        found = _find(manager, name)
        if isinstance(found, dict):
            return found
        index, layer = found
        changes: list[tuple[str, Any]] = []
        new_name = kwargs.get("new_name")
        if new_name is not None:
            new_name = str(new_name).strip()
            if not new_name:
                return self._tool_error(_("new_name must not be empty."), code="INVALID_PARAM")
            if new_name != name and uno_read(lambda: manager.hasByName(new_name), False):
                return self._tool_error(_("Layer %r already exists.") % new_name, code="LAYER_EXISTS")
            changes.append(("Name", new_name))
        for param, prop in (("is_visible", "IsVisible"), ("is_locked", "IsLocked"), ("is_printable", "IsPrintable"), ("title", "Title"), ("description", "Description")):
            if kwargs.get(param) is not None:
                changes.append((prop, kwargs[param]))
        if not changes:
            return self._tool_error(_("Nothing to update: pass new_name and/or is_visible, is_locked, is_printable, title, description."), code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update layer")):
                for prop, value in changes:
                    layer.setPropertyValue(prop, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("layer_update failed")
            return self._tool_error(_("Could not update layer %r: %s") % (name, exc), code="LAYER_UPDATE_FAILED")
        return {"status": "ok", "layer": _describe(index, layer)}


class LayerDelete(ToolDrawLayerBase):
    """Delete a layer by name."""

    name: str | None = "layer_delete"
    description: str = "Delete a layer by name. LibreOffice may refuse deleting built-in layers."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"name": {"type": "string", "description": "Layer name to delete."}}, "required": ["name"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        manager, err = _manager(ctx.doc)
        if err is not None:
            return err
        assert manager is not None
        name = str(kwargs["name"])
        found = _find(manager, name)
        if isinstance(found, dict):
            return found
        _index, layer = found
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Delete layer")):
                manager.remove(layer)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("layer_delete failed")
            return self._tool_error(_("Could not delete layer %r: %s") % (name, exc), code="LAYER_DELETE_FAILED")
        return {"status": "ok", "name": name}
