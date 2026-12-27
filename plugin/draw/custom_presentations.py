# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Impress custom slide shows (``XCustomPresentationSupplier``).

A presentation document exposes its custom shows as an
``XNameContainer`` (``doc.getCustomPresentations()``, service
``com.sun.star.presentation.CustomPresentationAccess``). A new entry
comes from the container's ``XSingleServiceFactory.createInstance()``
(service ``com.sun.star.presentation.CustomPresentation``): an
``XIndexContainer`` whose elements are the show's *page objects*
(not names — name strings are rejected), inserted in show order with
``insertByIndex``, then stored with ``insertByName``. Removing a slide
from the show is ``removeByIndex`` on the entry; deleting the show is
``removeByName`` on the container. The presentation's own "current
show" setting is not touched.
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.draw.base import ToolDrawCustomPresentationBase
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.tool_schema import page_index_param
from plugin.framework.uno_context import uno_same

log = logging.getLogger(__name__)


def _container(doc: Any) -> Any | None:
    """The document's CustomPresentations container, or None off Impress."""
    if not hasattr(doc, "getCustomPresentations"):
        return None
    return uno_read(lambda: doc.getCustomPresentations(), None)


def _unavailable() -> dict[str, Any]:
    return make_tool_error(_("Custom presentations are only available in Impress documents."), code="CUSTOM_PRESENTATION_UNAVAILABLE")


def _show(container: Any, name: str) -> tuple[Any | None, dict[str, Any] | None]:
    if not uno_read(lambda: container.hasByName(name), False):
        available = ", ".join(str(n) for n in uno_read(lambda: list(container.getElementNames()), []))
        return None, make_tool_error(
            _("No custom presentation %r. Available shows: %s") % (name, available or _("(none)")),
            code="CUSTOM_PRESENTATION_NOT_FOUND",
        )
    return uno_read(lambda: container.getByName(name), None), None


def _pages(doc: Any) -> tuple[Any, int]:
    pages = doc.getDrawPages()
    return pages, int(pages.getCount())


def _show_slides(doc: Any, show: Any) -> tuple[list[str], list[int | None]]:
    """(page names, deck indexes) of a show's slides, in show order."""
    pages, count = _pages(doc)
    deck = [uno_read(lambda i=i: pages.getByIndex(i), None) for i in range(count)]
    names: list[str] = []
    indexes: list[int | None] = []
    for pos in range(uno_read(lambda: int(show.getCount()), 0)):
        page = uno_read(lambda p=pos: show.getByIndex(p), None)
        names.append(uno_read(lambda pg=page: str(pg.getName() or ""), "") if page is not None else "")
        found: int | None = None
        for idx, deck_page in enumerate(deck):
            if deck_page is not None and page is not None and uno_read(lambda dp=deck_page, pg=page: uno_same(dp, pg), False):
                found = idx
                break
        indexes.append(found)
    return names, indexes


def _describe(doc: Any, name: str, show: Any) -> dict[str, Any]:
    names, indexes = _show_slides(doc, show)
    return {"name": name, "slides": names, "slide_indexes": indexes}


class CustomPresentationList(ToolDrawCustomPresentationBase):
    """List custom slide shows with their slides."""

    name: str | None = "custom_presentation_list"
    description: str = "List the deck's custom slide shows: each show's name, its slides' names, and their 0-based deck indexes, in show order."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx.doc)
        if container is None:
            return _unavailable()
        shows = []
        for show_name in uno_read(lambda: list(container.getElementNames()), []):
            show = uno_read(lambda n=str(show_name): container.getByName(n), None)
            if show is not None:
                shows.append(_describe(ctx.doc, str(show_name), show))
        return {"status": "ok", "shows": shows}


class CustomPresentationCreate(ToolDrawCustomPresentationBase):
    """Create a custom slide show from deck slides."""

    name: str | None = "custom_presentation_create"
    description: str = (
        "Create a custom slide show: a named subset of the deck's slides in the given order. "
        "`slides` holds 0-based deck indexes (repeat an index to show a slide twice); omit it to "
        "include every slide in deck order. Fails when a show with that name already exists."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Show name, e.g. 'Short version'."},
            "slides": {"type": "array", "items": {"type": "integer"}, "description": "0-based deck indexes in show order. Omit for all slides in deck order."},
        },
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx.doc)
        if container is None:
            return _unavailable()
        show_name = str(kwargs["name"]).strip()
        if not show_name:
            return self._tool_error(_("Show name is required."), code="INVALID_PARAM")
        if uno_read(lambda: container.hasByName(show_name), False):
            return self._tool_error(_("Custom presentation %r already exists; delete it first or add/remove slides.") % show_name, code="CUSTOM_PRESENTATION_EXISTS")
        pages, count = _pages(ctx.doc)
        requested = kwargs.get("slides")
        if requested is None:
            indexes = list(range(count))
        else:
            indexes = [int(i) for i in requested]
            if not indexes:
                return self._tool_error(_("`slides` is empty; pass slide indexes or omit it for all slides."), code="INVALID_PARAM")
            for idx in indexes:
                if not 0 <= idx < count:
                    return self._tool_error(_("Slide index %d is out of range; the deck has %d slide(s) (0-based).") % (idx, count), code="SLIDE_INDEX_OUT_OF_RANGE")
        try:
            show = container.createInstance()
            for pos, idx in enumerate(indexes):
                show.insertByIndex(pos, pages.getByIndex(idx))
            container.insertByName(show_name, show)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("custom presentation create failed")
            return self._tool_error(_("Could not create custom presentation %r: %s") % (show_name, exc), code="CUSTOM_PRESENTATION_CREATE_FAILED")
        return {"status": "ok", **_describe(ctx.doc, show_name, show)}


class CustomPresentationAddSlide(ToolDrawCustomPresentationBase):
    """Insert a deck slide into a custom show."""

    name: str | None = "custom_presentation_add_slide"
    description: str = "Insert a deck slide into a custom show at `position` (0-based within the show; appends at the end when omitted). The same slide may appear more than once."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Custom show name."},
            "page": page_index_param("The deck slide to insert.", name="page"),
            "position": {"type": "integer", "description": "0-based position within the show; omitted appends at the end."},
        },
        "required": ["name", "page"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx.doc)
        if container is None:
            return _unavailable()
        show_name = str(kwargs["name"])
        show, err = _show(container, show_name)
        if err is not None:
            return err
        assert show is not None
        pages, count = _pages(ctx.doc)
        page_idx = int(kwargs["page"])
        if not 0 <= page_idx < count:
            return self._tool_error(_("Slide index %d is out of range; the deck has %d slide(s) (0-based).") % (page_idx, count), code="SLIDE_INDEX_OUT_OF_RANGE")
        show_count = uno_read(lambda: int(show.getCount()), 0)
        position = int(kwargs["position"]) if kwargs.get("position") is not None else show_count
        if not 0 <= position <= show_count:
            return self._tool_error(_("Position %d is out of range; the show has %d slide(s).") % (position, show_count), code="POSITION_OUT_OF_RANGE")
        try:
            show.insertByIndex(position, pages.getByIndex(page_idx))
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("custom presentation add slide failed")
            return self._tool_error(_("Could not add slide to custom presentation %r: %s") % (show_name, exc), code="CUSTOM_PRESENTATION_ADD_FAILED")
        return {"status": "ok", **_describe(ctx.doc, show_name, show)}


class CustomPresentationRemoveSlide(ToolDrawCustomPresentationBase):
    """Remove one position from a custom show."""

    name: str | None = "custom_presentation_remove_slide"
    description: str = "Remove the slide at `position` (0-based within the show) from a custom presentation. Removing the deck slide itself is slide_delete."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Custom show name."},
            "position": {"type": "integer", "description": "0-based position within the show to remove."},
        },
        "required": ["name", "position"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx.doc)
        if container is None:
            return _unavailable()
        show_name = str(kwargs["name"])
        show, err = _show(container, show_name)
        if err is not None:
            return err
        assert show is not None
        position = int(kwargs["position"])
        show_count = uno_read(lambda: int(show.getCount()), 0)
        if not 0 <= position < show_count:
            return self._tool_error(_("Position %d is out of range; the show has %d slide(s).") % (position, show_count), code="POSITION_OUT_OF_RANGE")
        try:
            show.removeByIndex(position)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("custom presentation remove slide failed")
            return self._tool_error(_("Could not remove slide from custom presentation %r: %s") % (show_name, exc), code="CUSTOM_PRESENTATION_REMOVE_FAILED")
        return {"status": "ok", **_describe(ctx.doc, show_name, show)}


class CustomPresentationDelete(ToolDrawCustomPresentationBase):
    """Delete a custom slide show."""

    name: str | None = "custom_presentation_delete"
    description: str = "Delete a custom slide show by name. The deck's slides themselves are not touched."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"name": {"type": "string", "description": "Custom show name to delete."}},
        "required": ["name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx.doc)
        if container is None:
            return _unavailable()
        show_name = str(kwargs["name"])
        _show_obj, err = _show(container, show_name)
        if err is not None:
            return err
        try:
            container.removeByName(show_name)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("custom presentation delete failed")
            return self._tool_error(_("Could not delete custom presentation %r: %s") % (show_name, exc), code="CUSTOM_PRESENTATION_DELETE_FAILED")
        return {"status": "ok", "name": show_name}
