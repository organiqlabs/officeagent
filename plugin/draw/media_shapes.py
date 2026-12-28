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
"""Media shapes (audio/video) via ``com.sun.star.drawing.MediaShape``.

A media shape carries ``MediaURL`` plus ``Loop``, ``Mute``, and
``VolumeDB`` playback properties. LibreOffice accepts any URL string
at set time and only rejects invalid media when the shape is inserted,
so the tools validate local files themselves (``media_path`` must
exist; only ``file://`` URLs are accepted) and apply the URL before
the other properties — ``VolumeDB`` is rejected while no media is
loaded. Inserting with a valid media file works headless; playback
itself needs a visible window and a working avmedia backend.
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import pathname2url

import uno
from com.sun.star.awt import Point, Size

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.base import DRAW_PAGE_PROPERTY, ToolDrawShapeBase
from plugin.draw.bridge import DrawBridge
from plugin.draw.shapes import _lookup_ref
from plugin.draw.tree import page_shape_names
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _

log = logging.getLogger(__name__)


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _media_url(kwargs: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Validated ``file://`` URL from media_path/media_url, or an error dict."""
    path = str(kwargs.get("media_path") or "").strip()
    url = str(kwargs.get("media_url") or "").strip()
    if path and url:
        return None, _invalid(_("Pass only one of media_path and media_url."))
    if path:
        if not os.path.isfile(path):
            return None, make_tool_error(_("Media file not found: %s") % path, code="MEDIA_FILE_NOT_FOUND")
        return "file://" + pathname2url(os.path.abspath(path)), None
    if url:
        parsed = urlparse(url)
        if parsed.scheme != "file":
            return None, _invalid(_("Only local files are supported: media_url must be a file:// URL (or use media_path); got scheme %r.") % (parsed.scheme or _("(none)")))
        local_path = unquote(parsed.path)
        if not os.path.isfile(local_path):
            return None, make_tool_error(_("Media file not found: %s") % local_path, code="MEDIA_FILE_NOT_FOUND")
        return url, None
    return None, None


def _volume_db(kwargs: Any) -> tuple[int | None, dict[str, Any] | None]:
    if kwargs.get("volume_db") is None:
        return None, None
    try:
        volume = float(kwargs["volume_db"])
    except (TypeError, ValueError):
        return None, _invalid(_("volume_db must be a number."))
    if not -100.0 <= volume <= 0.0:
        return None, _invalid(_("volume_db must be between -100 and 0 (decibels)."))
    # LibreOffice's VolumeDB property is integral: floats are rejected
    # with IllegalArgumentException once the shape is inserted.
    return int(round(volume)), None


def _shape_name(shape: Any) -> str:
    """Shape name via the Name property, falling back to the XNamed attribute.

    MediaShape has no Name *property* (getPropertyValue raises
    UnknownProperty), but the XNamed attribute works both ways.
    """
    name = uno_read(lambda: str(shape.getPropertyValue("Name") or ""), "")
    if name:
        return name
    return uno_read(lambda: str(shape.Name or ""), "")


def _media_player(shape: Any) -> Any | None:
    """Live playback player for *shape*, or None when playback is not available here.

    A MediaShape exposes neither a ``Player`` property nor ``XPlayer`` in edit mode
    (probed on 26.8.4.1: the property is unknown and ``queryInterface`` returns None);
    the player exists only while the presentation runs in a visible window.
    """
    player = uno_read(lambda: shape.getPropertyValue("Player"), None)
    if player is not None:
        return player
    query = getattr(shape, "queryInterface", None)
    if not callable(query):
        return None
    try:
        return query(uno.getTypeByName("com.sun.star.media.XPlayer"))
    except Exception as exc:
        reraise_if_disposed(exc)
        return None


def _describe_media(shape: Any) -> dict[str, Any]:
    described: dict[str, Any] = {
        "name": _shape_name(shape),
        "media_url": uno_read(lambda: str(shape.getPropertyValue("MediaURL") or ""), ""),
        "media_mime_type": uno_read(lambda: str(shape.getPropertyValue("MediaMimeType") or ""), ""),
        "loop": uno_read(lambda: bool(shape.getPropertyValue("Loop")), False),
        "mute": uno_read(lambda: bool(shape.getPropertyValue("Mute")), False),
        "volume_db": uno_read(lambda: float(shape.getPropertyValue("VolumeDB")), 0.0),
        "playback_available": _media_player(shape) is not None,
    }
    position = uno_read(lambda: shape.getPosition(), None)
    if position is not None:
        described["position"] = [int(position.X), int(position.Y)]
    size = uno_read(lambda: shape.getSize(), None)
    if size is not None:
        described["size"] = [int(size.Width), int(size.Height)]
    return described


def _resolve_media_shape(ctx: Any, kwargs: Any) -> tuple[Any, Any, int, dict[str, Any] | None]:
    """(page, shape, page index, error) for a shape reference on a page."""
    page, actual_idx = DrawBridge(ctx.doc).resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
    _addr, shape, _parent, err = _lookup_ref(page, kwargs["shape"])
    if err is not None:
        return page, None, actual_idx, err
    assert shape is not None
    shape_type = uno_read(lambda: str(shape.getShapeType()), "")
    if not shape_type.endswith("MediaShape"):
        return page, None, actual_idx, make_tool_error(_("Shape %r is not a media shape (type %s).") % (kwargs["shape"], shape_type or _("unknown")), code="NOT_MEDIA_SHAPE")
    return page, shape, actual_idx, None


class MediaShapeInsert(ToolDrawShapeBase):
    """Insert a media (audio/video) shape linked to a local media file."""

    name: str | None = "media_shape_insert"
    description: str = "Insert a media shape on a Draw/Impress page (x/y/width/height in 1/100 mm) linked to a local media file: pass media_path (must exist) or a file:// media_url. Optional loop, mute, and volume_db (-100..0). Creation does not play the media; playback needs a visible window."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "x": {"type": "integer", "description": "Left position in 1/100 mm."},
            "y": {"type": "integer", "description": "Top position in 1/100 mm."},
            "width": {"type": "integer", "description": "Width in 1/100 mm (positive)."},
            "height": {"type": "integer", "description": "Height in 1/100 mm (positive)."},
            "media_path": {"type": "string", "description": "Local media file path (must exist)."},
            "media_url": {"type": "string", "description": "file:// URL of the media file (alternative to media_path)."},
            "loop": {"type": "boolean", "description": "Loop playback."},
            "mute": {"type": "boolean", "description": "Start muted."},
            "volume_db": {"type": "number", "description": "Playback volume in decibels, -100 (silent) to 0 (full)."},
            "name": {"type": "string", "description": "Shape name (unique on the page)."},
        },
        "required": ["x", "y", "width", "height"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        url, err = _media_url(kwargs)
        if err is not None:
            return err
        if url is None:
            return _invalid(_("Pass media_path or media_url for the media file."))
        volume, err = _volume_db(kwargs)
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
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Insert media shape")):
                shape = ctx.doc.createInstance("com.sun.star.drawing.MediaShape")
                if shape is None:
                    return self._tool_error(_("Could not create a media shape."), code="MEDIA_INSERT_FAILED")
                shape.setPropertyValue("MediaURL", url)
                if kwargs.get("loop") is not None:
                    shape.setPropertyValue("Loop", bool(kwargs["loop"]))
                if kwargs.get("mute") is not None:
                    shape.setPropertyValue("Mute", bool(kwargs["mute"]))
                shape.setPosition(Point(x, y))
                shape.setSize(Size(width, height))
                page.add(shape)
                # VolumeDB only takes once the media is loaded by the
                # insert; setting it before add() makes add() raise.
                if volume is not None:
                    shape.setPropertyValue("VolumeDB", volume)
                if name:
                    shape.Name = name
                index = page.getCount() - 1
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("media_shape_insert failed")
            return self._tool_error(_("Could not insert the media shape (is the file a supported audio/video format?): %s") % exc, code="MEDIA_INSERT_FAILED")
        return {"status": "ok", "page": actual_idx, "index": index, "media_shape": _describe_media(shape)}


class MediaShapeGet(ToolDrawShapeBase):
    """Read a media shape's URL and playback properties."""

    name: str | None = "media_shape_get"
    description: str = "Get a media shape's name, media URL and MIME type, loop/mute/volume_db, playback_available (whether a live player backs the shape), position, and size."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"shape": {"type": ["integer", "string"], "description": "Index or Name of the media shape."}, "page": DRAW_PAGE_PROPERTY}, "required": ["shape"]}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        _page, shape, actual_idx, err = _resolve_media_shape(ctx, kwargs)
        if err is not None:
            return err
        return {"status": "ok", "page": actual_idx, "media_shape": _describe_media(shape)}


class MediaShapeUpdate(ToolDrawShapeBase):
    """Change a media shape's file or playback properties."""

    name: str | None = "media_shape_update"
    description: str = "Update a media shape: replace the media file (media_path or file:// media_url, must exist) and/or set loop, mute, volume_db (-100..0). The URL is applied before volume, which LibreOffice only accepts once media is loaded."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the media shape."},
            "page": DRAW_PAGE_PROPERTY,
            "media_path": {"type": "string", "description": "New local media file path (must exist)."},
            "media_url": {"type": "string", "description": "New file:// media URL (alternative to media_path)."},
            "loop": {"type": "boolean"},
            "mute": {"type": "boolean"},
            "volume_db": {"type": "number", "description": "Playback volume in decibels, -100 to 0."},
        },
        "required": ["shape"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        url, err = _media_url(kwargs)
        if err is not None:
            return err
        volume, err = _volume_db(kwargs)
        if err is not None:
            return err
        if url is None and kwargs.get("loop") is None and kwargs.get("mute") is None and volume is None:
            return _invalid(_("Nothing to update: pass media_path/media_url and/or loop, mute, volume_db."))
        _page, shape, actual_idx, err = _resolve_media_shape(ctx, kwargs)
        if err is not None:
            return err
        assert shape is not None
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Update media shape")):
                if url is not None:
                    shape.setPropertyValue("MediaURL", url)
                if kwargs.get("loop") is not None:
                    shape.setPropertyValue("Loop", bool(kwargs["loop"]))
                if kwargs.get("mute") is not None:
                    shape.setPropertyValue("Mute", bool(kwargs["mute"]))
                if volume is not None:
                    shape.setPropertyValue("VolumeDB", volume)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("media_shape_update failed")
            return self._tool_error(_("Could not update the media shape: %s") % exc, code="MEDIA_UPDATE_FAILED")
        return {"status": "ok", "page": actual_idx, "media_shape": _describe_media(shape)}


class MediaShapeDelete(ToolDrawShapeBase):
    """Delete a media shape from its page."""

    name: str | None = "media_shape_delete"
    description: str = "Delete a media shape from its page. The linked media file is not touched."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"shape": {"type": ["integer", "string"], "description": "Index or Name of the media shape."}, "page": DRAW_PAGE_PROPERTY}, "required": ["shape"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        page, shape, _actual_idx, err = _resolve_media_shape(ctx, kwargs)
        if err is not None:
            return err
        assert shape is not None
        name = _shape_name(shape)
        try:
            with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Delete media shape")):
                page.remove(shape)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("media_shape_delete failed")
            return self._tool_error(_("Could not delete the media shape: %s") % exc, code="MEDIA_DELETE_FAILED")
        return {"status": "ok", "name": name}


class MediaShapePlayback(ToolDrawShapeBase):
    """Play, pause, stop, or seek a media shape when a live player backs it."""

    name: str | None = "media_shape_playback"
    description: str = "Control playback of a media shape: play, pause, stop, or seek (position_s in seconds, required for seek). Playback needs the presentation running in a visible window — in edit mode or headless there is no player (probed: MediaShape exposes neither a Player property nor XPlayer then), and the tool returns PLAYBACK_UNAVAILABLE instead of pretending to play."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "shape": {"type": ["integer", "string"], "description": "Index or Name of the media shape."},
            "page": DRAW_PAGE_PROPERTY,
            "action": {"type": "string", "enum": ["play", "pause", "stop", "seek"], "description": "Playback action to perform."},
            "position_s": {"type": "number", "minimum": 0, "description": "Seek target in seconds (required for action='seek')."},
        },
        "required": ["shape", "action"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        action = str(kwargs.get("action") or "").strip().lower()
        if action not in ("play", "pause", "stop", "seek"):
            return _invalid(_("action must be one of: play, pause, stop, seek."))
        position_s = kwargs.get("position_s")
        if action == "seek" and (isinstance(position_s, bool) or not isinstance(position_s, (int, float)) or position_s < 0):
            return _invalid(_("seek requires position_s >= 0 (seconds)."))
        _page, shape, actual_idx, err = _resolve_media_shape(ctx, kwargs)
        if err is not None:
            return err
        assert shape is not None
        player = _media_player(shape)
        if player is None:
            return self._tool_error(_("Playback is not available for this media shape here: no player exists in edit mode or headless; start the presentation in a visible window first."), code="PLAYBACK_UNAVAILABLE")
        try:
            if action == "seek":
                seek = getattr(player, "setMediaTime", None)
                if not callable(seek):
                    return self._tool_error(_("This player does not support seeking."), code="PLAYBACK_UNSUPPORTED")
                assert isinstance(position_s, (int, float))
                seek(float(position_s))
            else:
                method = getattr(player, action, None)
                if not callable(method):
                    return self._tool_error(_("This player does not support %s.") % action, code="PLAYBACK_UNSUPPORTED")
                method()
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("media_shape_playback failed")
            return self._tool_error(_("Could not %s the media shape: %s") % (action, exc), code="PLAYBACK_FAILED")
        result: dict[str, Any] = {"status": "ok", "page": actual_idx, "action": action, "name": _shape_name(shape)}
        get_time = getattr(player, "getMediaTime", None)
        if callable(get_time):
            try:
                current = get_time()
                if isinstance(current, (int, float)) and not isinstance(current, bool):
                    result["position_s"] = float(current)
            except Exception as exc:
                reraise_if_disposed(exc)
        return result
