# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2024 John Balis
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3.0 or (at your option) any later version.
#
# This program is distributed under the terms of the GNU General Public License
# as published by the Free Software Foundation, either version 3 of the License,
# or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General
# Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Writer document management: local versions, compare, merge, file insert, master documents.

LibreOffice has no UNO version/compare service on the document model; the
working paths are dispatch commands plus the revision-list persistence
service. See docs/writer/document-management.md for the probed behaviour.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from plugin.doc.document_file_tools import AbortPrompts
from plugin.doc.document_research import document_entry
from plugin.framework.doc_type import is_writer
from plugin.framework.errors import is_disposal, make_tool_error, uno_read
from plugin.framework.uno_context import create_property_value, get_desktop

from ..specialized_base import ToolWriterDocumentManagementBase

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext

log = logging.getLogger("writeragent.document_management")


def _revision_rows(ctx: ToolContext, doc: Any) -> list[dict[str, Any]]:
    """List local document versions through DocumentRevisionListPersistence.

    Rows carry 1-based ``index`` (the value dispatch/load ``Version`` args
    take), identifier, author, comment, and ISO timestamp. An empty list
    means the document stores no versions (never saved, or a format without
    version support); callers bounds-check against it before ever passing a
    ``Version`` value to LibreOffice, which aborts on an out-of-range index.
    """
    svc = ctx.ctx.getServiceManager().createInstanceWithContext("com.sun.star.document.DocumentRevisionListPersistence", ctx.ctx)
    storage = uno_read(lambda: doc.getDocumentStorage(), None)
    if storage is None:
        return []
    rows: list[dict[str, Any]] = []
    for index, tag in enumerate(svc.load(storage), 1):
        dt = tag.TimeStamp
        stamp = ""
        if getattr(dt, "Year", 0):
            stamp = "%04d-%02d-%02dT%02d:%02d:%02d" % (dt.Year, dt.Month, dt.Day, dt.Hours, dt.Minutes, dt.Seconds)
        rows.append(
            {
                "index": index,
                "identifier": str(tag.Identifier or ""),
                "author": str(tag.Author or ""),
                "comment": str(tag.Comment or ""),
                "timestamp": stamp,
            }
        )
    return rows


def _check_writer(tool: ToolWriterDocumentManagementBase, ctx: ToolContext) -> dict[str, Any] | None:
    """Error payload unless the target is a Writer document."""
    if is_writer(ctx.doc):
        return None
    return tool._tool_error("Document management tools need a Writer document.", code="UNSUPPORTED_DOC_TYPE")


def _version_index_error(tool: ToolWriterDocumentManagementBase, index: Any, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Validate a 1-based version index against *rows*; never let LibreOffice see a bad one."""
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        return tool._tool_error("version_index must be a positive integer (1-based, from document_version_list).", code="INVALID_PARAM", parameter="version_index")
    if index > len(rows):
        return make_tool_error(
            "Version %d does not exist: the document has %d version(s). Call document_version_list for the valid indexes." % (index, len(rows)),
            code="VERSION_NOT_FOUND",
            available=[row["index"] for row in rows],
        )
    return None


class DocumentVersionList(ToolWriterDocumentManagementBase):
    """List the document's stored local versions."""

    name: str | None = "document_version_list"
    description: str = (
        "List the current Writer document's local versions (File > Versions snapshots stored in the file): "
        "1-based index, timestamp, author, and comment. A document that was never saved, or saved in a format "
        "without versions, returns an empty list."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        try:
            rows = _revision_rows(ctx, ctx.doc)
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_version_list failed")
            return self._tool_error("Could not list document versions: %s" % exc, code="VERSION_LIST_FAILED")
        return {
            "status": "ok",
            "versions": rows,
            "count": len(rows),
            "has_location": bool(uno_read(lambda: ctx.doc.hasLocation(), False)),
        }


class DocumentVersionCreate(ToolWriterDocumentManagementBase):
    """Save the document and store a local version snapshot."""

    name: str | None = "document_version_create"
    description: str = (
        "Save the current Writer document in place and store a local version snapshot (File > Versions > Save) "
        "with the given comment. The document must already have a file location (save it first with document_save); "
        "versions only exist in LibreOffice's own storage formats. Returns the new version row."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"comment": {"type": "string", "default": "", "description": "Version comment stored with the snapshot."}},
        "required": [],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        comment = kwargs.get("comment") or ""
        if not isinstance(comment, str):
            return self._tool_error("comment must be a string.", code="INVALID_PARAM", parameter="comment")
        doc = ctx.doc
        if not uno_read(lambda: doc.hasLocation(), False):
            return self._tool_error(
                "This document has no file location, so LibreOffice cannot store a version in it. Save it first (document_save with a path), then call document_version_create again.",
                code="NO_LOCATION",
            )
        if uno_read(lambda: doc.isReadonly(), False):
            return self._tool_error("Document is read-only; versions cannot be stored in it.", code="READ_ONLY")
        prompts = AbortPrompts()
        try:
            doc.storeSelf(
                (
                    create_property_value("VersionComment", comment),
                    create_property_value("InteractionHandler", prompts),
                )
            )
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_version_create failed")
            if prompts.aborted:
                return self._tool_error(
                    "LibreOffice refused to save the document (the file changed on disk or is locked by another session), so no version was stored. Resolve that first, then retry.",
                    code="SAVE_REFUSED",
                )
            return self._tool_error("Could not store a document version: %s" % exc, code="VERSION_CREATE_FAILED")
        try:
            rows = _revision_rows(ctx, doc)
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_version_create: could not list versions after storing")
            return {"status": "ok", "version": None, "versions": [], "count": 0}
        latest = rows[-1] if rows else None
        return {"status": "ok", "version": latest, "versions": rows, "count": len(rows)}


class DocumentVersionOpen(ToolWriterDocumentManagementBase):
    """Open a stored local version read-only."""

    name: str | None = "document_version_open"
    description: str = (
        "Open one of the current document's local versions (1-based index from document_version_list) as a new read-only "
        "window. The current document is unchanged. Returns the opened document's url and uid for targeting it by document_url."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"version_index": {"type": "integer", "description": "1-based version index from document_version_list."}},
        "required": ["version_index"],
    }
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        doc = ctx.doc
        try:
            rows = _revision_rows(ctx, doc)
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_version_open: could not list versions")
            return self._tool_error("Could not list document versions: %s" % exc, code="VERSION_LIST_FAILED")
        index = kwargs.get("version_index")
        err = _version_index_error(self, index, rows)
        if err is not None:
            return err
        assert isinstance(index, int) and not isinstance(index, bool)
        url = uno_read(lambda: doc.getURL(), "") or ""
        if not url:
            return self._tool_error("This document has no file location, so it cannot have stored versions to open.", code="NO_LOCATION")
        try:
            model = get_desktop(ctx.ctx).loadComponentFromURL(url, "_blank", 0, (create_property_value("Version", index),))
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_version_open failed")
            return self._tool_error("Could not open version %d: %s" % (index, exc), code="OPEN_FAILED")
        if model is None:
            return self._tool_error("LibreOffice returned no document for version %d." % index, code="OPEN_FAILED")
        return {"status": "ok", "version": rows[index - 1], "document": document_entry(model)}
