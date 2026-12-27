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
"""AutoText groups and entries via ``com.sun.star.text.AutoTextContainer``.

AutoText is user-profile storage, not document content: the container
(``XAutoTextContainer``) holds groups (``XAutoTextGroup``), each holding
entries (``XAutoTextEntry``, an ``XText``). Creation is
``group.insertNewByName(name, title, range)`` — the range's content
becomes the entry — so a text entry starts from a collapsed range and
is then filled through the entry's own text. Entry names are stored
uppercased by LibreOffice and looked up case-insensitively.

Inserting uses the shared target resolver (undo group, tracked-change
recording, protection locks) with the entry's paragraphs as plain text:
UNO exposes no way to transplant an entry's formatting into the
document, so ``autotext_insert`` carries the words and paragraph breaks
only. That limitation is stated in the tool description, not hidden.
"""

from __future__ import annotations

import logging
from typing import Any

from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK  # type: ignore

from plugin.doc.text_helpers import normalize_linebreaks
from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.writer.recorded_edit import flag_tracked
from plugin.writer.specialized_base import ToolWriterAutoTextBase, target_params
from plugin.writer.target_resolver import insert_at_target, require_selection_range

log = logging.getLogger(__name__)


def _container(ctx: Any) -> Any | None:
    """The AutoTextContainer service from the tool context, or None."""
    component_ctx = ctx.ctx
    smgr = uno_read(lambda: component_ctx.getServiceManager(), None)
    if smgr is None:
        return None
    return uno_read(lambda: smgr.createInstanceWithContext("com.sun.star.text.AutoTextContainer", component_ctx), None)


def _unavailable() -> dict[str, Any]:
    return make_tool_error(_("The AutoText container is not available in this LibreOffice."), code="AUTOTEXT_UNAVAILABLE")


def _group(container: Any, group_name: str) -> tuple[Any | None, dict[str, Any] | None]:
    if not uno_read(lambda: container.hasByName(group_name), False):
        available = ", ".join(str(n) for n in uno_read(lambda: list(container.getElementNames()), []))
        return None, make_tool_error(_("No AutoText group %r. Available groups: %s") % (group_name, available or _("(none)")), code="AUTOTEXT_GROUP_NOT_FOUND")
    return uno_read(lambda: container.getByName(group_name), None), None


def _entry(group: Any, entry_name: str) -> tuple[Any | None, dict[str, Any] | None]:
    if not uno_read(lambda: group.hasByName(entry_name), False):
        return None, make_tool_error(_("No AutoText entry %r in this group.") % entry_name, code="AUTOTEXT_ENTRY_NOT_FOUND")
    return uno_read(lambda: group.getByName(entry_name), None), None


def _entry_text(entry: Any) -> str:
    return uno_read(lambda: str(entry.getText().getString() or ""), "")


def _insert_paragraphs(text_obj: Any, cursor: Any, text: str) -> None:
    # XText.insertString(range, string, absorb) — the cursor form takes
    # only (string, absorb); the text-object form works for both callers.
    for index, line in enumerate(normalize_linebreaks(text).split("\n")):
        if index:
            text_obj.insertControlCharacter(cursor, PARAGRAPH_BREAK, False)
        if line:
            text_obj.insertString(cursor, line, False)


class AutoTextGroups(ToolWriterAutoTextBase):
    """List AutoText groups with entry counts."""

    name: str | None = "autotext_groups"
    description: str = "List AutoText groups (standard, template, mytexts, and any user groups) with their entry counts."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        groups = []
        for group_name in uno_read(lambda: list(container.getElementNames()), []):
            group = uno_read(lambda n=str(group_name): container.getByName(n), None)
            count = uno_read(lambda g=group: int(g.getCount()), 0) if group is not None else 0
            groups.append({"name": str(group_name), "entries": count})
        return {"status": "ok", "groups": groups}


class AutoTextList(ToolWriterAutoTextBase):
    """List entry names in one AutoText group."""

    name: str | None = "autotext_list"
    description: str = "List the entry names in one AutoText group (see autotext_groups for group names)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"group": {"type": "string", "description": "AutoText group name, e.g. 'standard' or 'mytexts'."}}, "required": ["group"]}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group, err = _group(container, str(kwargs["group"]))
        if err is not None:
            return err
        assert group is not None
        names = [str(n) for n in uno_read(lambda: list(group.getElementNames()), [])]
        return {"status": "ok", "group": str(kwargs["group"]), "entries": names}


class AutoTextGet(ToolWriterAutoTextBase):
    """Read one AutoText entry's plain text."""

    name: str | None = "autotext_get"
    description: str = "Read one AutoText entry: its name and plain text (paragraphs separated by newlines)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"group": {"type": "string", "description": "AutoText group name."}, "name": {"type": "string", "description": "Entry name (case-insensitive; LibreOffice stores names uppercased)."}}, "required": ["group", "name"]}
    is_mutation: bool | None = False

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group, err = _group(container, str(kwargs["group"]))
        if err is not None:
            return err
        entry, err = _entry(group, str(kwargs["name"]))
        if err is not None:
            return err
        return {"status": "ok", "group": str(kwargs["group"]), "name": str(kwargs["name"]), "text": _entry_text(entry)}


class AutoTextGroupCreate(ToolWriterAutoTextBase):
    """Create a new (empty) AutoText group."""

    name: str | None = "autotext_group_create"
    description: str = "Create a new empty AutoText group in the user profile. Fails when a group with that name already exists."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"name": {"type": "string", "description": "New group name."}}, "required": ["name"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group_name = str(kwargs["name"]).strip()
        if not group_name:
            return self._tool_error(_("Group name is required."), code="INVALID_PARAM")
        if uno_read(lambda: container.hasByName(group_name), False):
            return self._tool_error(_("AutoText group %r already exists.") % group_name, code="AUTOTEXT_GROUP_EXISTS")
        try:
            container.insertNewByName(group_name)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("autotext group create failed")
            return self._tool_error(_("Could not create AutoText group %r: %s") % (group_name, exc), code="AUTOTEXT_GROUP_CREATE_FAILED")
        return {"status": "ok", "group": group_name}


class AutoTextGroupDelete(ToolWriterAutoTextBase):
    """Delete an AutoText group and all its entries."""

    name: str | None = "autotext_group_delete"
    description: str = "Delete an AutoText group with all its entries. LibreOffice refuses this for shipped groups."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"name": {"type": "string", "description": "Group name to delete."}}, "required": ["name"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group_name = str(kwargs["name"]).strip()
        _group_obj, err = _group(container, group_name)
        if err is not None:
            return err
        try:
            container.removeByName(group_name)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("autotext group delete failed")
            return self._tool_error(_("Could not delete AutoText group %r: %s") % (group_name, exc), code="AUTOTEXT_GROUP_DELETE_FAILED")
        return {"status": "ok", "group": group_name}


class AutoTextCreate(ToolWriterAutoTextBase):
    """Create an AutoText entry from text or from the current selection."""

    name: str | None = "autotext_create"
    description: str = (
        "Create an AutoText entry in a group, from `text` or from the current selection "
        "(from_selection=true; the pinned Send-time selection when sent from the sidebar). "
        "Entries live in the user profile, not the document, and cannot be undone with Ctrl+Z. "
        "Fails when the group or an entry with that name already exists (delete it first)."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "group": {"type": "string", "description": "AutoText group name (must exist; see autotext_groups / autotext_group_create)."},
            "name": {"type": "string", "description": "Entry name (stored uppercased by LibreOffice)."},
            "title": {"type": "string", "description": "Entry title; defaults to the name. Write-only through UNO."},
            "text": {"type": "string", "description": "Entry text (newlines become paragraphs). Omit when from_selection=true."},
            "from_selection": {"type": "boolean", "default": False, "description": "Take the entry content from the current Writer selection instead of `text`."},
        },
        "required": ["group", "name"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group_name = str(kwargs["group"])
        entry_name = str(kwargs["name"]).strip()
        if not entry_name:
            return self._tool_error(_("Entry name is required."), code="INVALID_PARAM")
        group, err = _group(container, group_name)
        if err is not None:
            return err
        assert group is not None
        if uno_read(lambda: group.hasByName(entry_name), False):
            return self._tool_error(_("AutoText entry %r already exists in group %r; delete it first.") % (entry_name, group_name), code="AUTOTEXT_ENTRY_EXISTS")
        title = str(kwargs.get("title") or entry_name)
        from_selection = bool(kwargs.get("from_selection"))
        text_value = kwargs.get("text")
        try:
            if from_selection:
                rng = require_selection_range(ctx)
                if not uno_read(lambda: bool(rng.getString()), False):
                    return self._tool_error(_("The current selection is empty; nothing to store as AutoText."), code="AUTOTEXT_EMPTY_SELECTION")
                entry = group.insertNewByName(entry_name, title, rng)
            elif text_value:
                collapsed = uno_read(lambda: ctx.doc.getText().createTextCursor(), None)
                entry = group.insertNewByName(entry_name, title, collapsed)
                entry_text = entry.getText()
                cursor = entry_text.createTextCursor()
                _insert_paragraphs(entry_text, cursor, str(text_value))
            else:
                return self._tool_error(_("Pass `text` or set from_selection=true."), code="INVALID_PARAM")
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("autotext create failed")
            return self._tool_error(_("Could not create AutoText entry %r: %s") % (entry_name, exc), code="AUTOTEXT_CREATE_FAILED")
        return {"status": "ok", "group": group_name, "name": entry_name, "text": _entry_text(entry)}


class AutoTextDelete(ToolWriterAutoTextBase):
    """Delete one AutoText entry."""

    name: str | None = "autotext_delete"
    description: str = "Delete one AutoText entry from a group. LibreOffice refuses this for entries in shipped read-only groups."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"group": {"type": "string", "description": "AutoText group name."}, "name": {"type": "string", "description": "Entry name to delete (case-insensitive)."}}, "required": ["group", "name"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group_name = str(kwargs["group"])
        entry_name = str(kwargs["name"])
        group, err = _group(container, group_name)
        if err is not None:
            return err
        assert group is not None
        _entry_obj, err = _entry(group, entry_name)
        if err is not None:
            return err
        try:
            group.removeByName(entry_name)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("autotext delete failed")
            return self._tool_error(_("Could not delete AutoText entry %r: %s") % (entry_name, exc), code="AUTOTEXT_DELETE_FAILED")
        return {"status": "ok", "group": group_name, "name": entry_name}


class AutoTextInsert(ToolWriterAutoTextBase):
    """Insert an AutoText entry's paragraphs at a document target."""

    name: str | None = "autotext_insert"
    description: str = "Insert an AutoText entry into the document at `target` (selection/beginning/end, or search-replace with old_content). The entry's paragraphs are inserted as plain text: UNO cannot transplant entry formatting, so character/paragraph formatting is not carried."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"group": {"type": "string", "description": "AutoText group name."}, "name": {"type": "string", "description": "Entry name to insert (case-insensitive)."}, **target_params("the AutoText entry")}, "required": ["group", "name"]}
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        container = _container(ctx)
        if container is None:
            return _unavailable()
        group_name = str(kwargs["group"])
        entry_name = str(kwargs["name"])
        group, err = _group(container, group_name)
        if err is not None:
            return err
        entry, err = _entry(group, entry_name)
        if err is not None:
            return err
        entry_text = _entry_text(entry)
        if not entry_text.strip():
            return self._tool_error(_("AutoText entry %r is empty.") % entry_name, code="AUTOTEXT_ENTRY_EMPTY")

        def insert(cursor: Any) -> None:
            _insert_paragraphs(cursor.getText(), cursor, entry_text)

        err, recorded = insert_at_target(ctx, kwargs, insert, what="the AutoText entry")
        if err is not None:
            return err
        result: dict[str, Any] = {"status": "ok", "group": group_name, "name": entry_name, "text": entry_text}
        if recorded:
            flag_tracked(result)
        return result
