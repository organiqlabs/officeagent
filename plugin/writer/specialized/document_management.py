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
import os
from typing import TYPE_CHECKING, Any

import uno

from plugin.doc.document_file_tools import AbortPrompts
from plugin.doc.document_research import document_entry, resolve_file_target
from plugin.doc.text_helpers import held_redlines, iter_elements, redline_endpoints
from plugin.framework.constants import HTML_WRITER_FILTER
from plugin.framework.doc_type import is_writer
from plugin.framework.errors import is_disposal, make_tool_error, uno_read
from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
from plugin.framework.uno_context import create_property_value, execute_dispatch, get_desktop, resolve_document_by_url, uno_same

from ..specialized_base import ToolWriterDocumentManagementBase, enum_param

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


def _existing_file(tool: ToolWriterDocumentManagementBase, kwargs: dict[str, Any]) -> tuple[str, str] | dict[str, Any]:
    """Resolve file_path/file_url to (path, url), or return an error payload."""
    if kwargs.get("file_path") is not None and kwargs.get("file_url") is not None:
        return tool._tool_error("Pass only one of file_path and file_url.", code="INVALID_PARAM")
    raw = kwargs.get("file_path") or kwargs.get("file_url") or ""
    target = resolve_file_target(str(raw))
    if target is None:
        return tool._tool_error("Path must be an absolute file path or file:// URL.", code="INVALID_PATH")
    path, url = target
    if not os.path.isfile(path):
        return tool._tool_error("File not found: %s" % path, code="FILE_NOT_FOUND")
    return path, url


def _redline_count(doc: Any) -> int:
    return int(uno_read(lambda: doc.getRedlines().getCount(), 0) or 0)


def _run_dispatch(tool: ToolWriterDocumentManagementBase, ctx: ToolContext, command: str, args: tuple[Any, ...]) -> tuple[tuple[Any, Any], None] | tuple[None, dict[str, Any]]:
    """Run a dispatch on the current document's frame; (state, result) or an error payload."""
    controller = uno_read(lambda: ctx.doc.getCurrentController(), None)
    if controller is None:
        return None, tool._tool_error(
            "This document has no visible Writer window to run %s on. Open it in LibreOffice first." % command,
            code="NO_CONTROLLER",
        )
    try:
        res = execute_dispatch(ctx.ctx, controller, command, args)
    except Exception as exc:
        if is_disposal(exc):
            raise
        log.exception("%s dispatch failed", command)
        return None, tool._tool_error("Running %s failed: %s" % (command, exc), code="DISPATCH_FAILED")
    if res is None:
        return None, tool._tool_error("%s was not handled by this document." % command, code="DISPATCH_FAILED")
    return (getattr(res, "State", None), getattr(res, "Result", None)), None


class DocumentCompare(ToolWriterDocumentManagementBase):
    """Compare the current document against a file or a stored version, as tracked changes."""

    name: str | None = "document_compare"
    description: str = (
        "Compare the current Writer document with another Writer file (file_path/file_url) or with one of its own stored "
        "versions (version_index from document_version_list), using LibreOffice's native compare: differences land in the "
        "current document as tracked changes you can review with tracking_list. Comparing with the document's own path "
        "compares against the open document itself; use version_index for a stored snapshot. One undo step removes the "
        "comparison changes. The current document is saved nowhere by this tool."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path of the Writer file to compare against."},
            "file_url": {"type": "string", "description": "file:// URL of the Writer file to compare against (alternative to file_path)."},
            "version_index": {"type": "integer", "description": "1-based stored version of the current document to compare against."},
        },
        "required": [],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        doc = ctx.doc
        if uno_read(lambda: doc.isReadonly(), False):
            return self._tool_error("Document is read-only, and compare would add tracked changes to it.", code="READ_ONLY")
        has_file = kwargs.get("file_path") is not None or kwargs.get("file_url") is not None
        has_version = kwargs.get("version_index") is not None
        if has_file == has_version:
            return self._tool_error("Pass exactly one source: file_path/file_url, or version_index.", code="INVALID_PARAM")
        args: list[Any] = []
        source: dict[str, Any]
        if has_version:
            try:
                rows = _revision_rows(ctx, doc)
            except Exception as exc:
                if is_disposal(exc):
                    raise
                log.exception("document_compare: could not list versions")
                return self._tool_error("Could not list document versions: %s" % exc, code="VERSION_LIST_FAILED")
            err = _version_index_error(self, kwargs.get("version_index"), rows)
            if err is not None:
                return err
            index = int(kwargs["version_index"])
            url = uno_read(lambda: doc.getURL(), "") or ""
            if not url:
                return self._tool_error("This document has no file location, so it cannot have stored versions to compare against.", code="NO_LOCATION")
            args += [create_property_value("URL", url), create_property_value("Version", index)]
            source = {"version_index": index, "version": rows[index - 1]}
        else:
            target = _existing_file(self, kwargs)
            if isinstance(target, dict):
                return target
            path, url = target
            args.append(create_property_value("URL", url))
            source = {"path": path, "url": url}
        # NoAcceptDialog keeps LibreOffice from opening the Manage Changes dialog.
        args.append(create_property_value("NoAcceptDialog", True))
        before = _redline_count(doc)
        outcome, err = _run_dispatch(self, ctx, ".uno:CompareDocuments", tuple(args))
        if err is not None:
            return err
        assert outcome is not None
        state, result = outcome
        after = _redline_count(doc)
        if state != 1:
            return self._tool_error(
                "LibreOffice did not run the comparison (dispatch state %r)." % (state,),
                code="COMPARE_FAILED",
                redlines_before=before,
                redlines_after=after,
            )
        return {
            "status": "ok",
            "source": source,
            "redlines_before": before,
            "redlines_after": after,
            "new_changes": after - before,
            "dispatch_result": result,
        }


def _main_text_without_insertions(doc: Any) -> str | None:
    """Body text with tracked-insertion spans removed (deletions keep their text).

    This is the text LibreOffice's merge compares: the common main text both
    documents must share. Returns None when a redline sits outside the body
    text (table, frame, header), where this guard cannot reason safely.
    """
    text = doc.getText()
    redlines = doc.getRedlines()
    held = held_redlines(redlines, int(redlines.getCount()))
    inserts: list[tuple[Any, Any]] = []
    for redline in held:
        try:
            rtype = redline.getPropertyValue("RedlineType")
            start, end = redline_endpoints(redline)
        except Exception as exc:
            if is_disposal(exc):
                raise
            return None
        if start is None or end is None or not uno_same(start.getText(), text):
            return None
        if rtype == "Insert":
            inserts.append((start, end))
    rendered: list[str] = []
    for para in iter_elements(text.createEnumeration()):
        para_text = para.getString()
        if not inserts:
            rendered.append(para_text)
            continue
        para_start = para.getStart()
        para_end = para.getEnd()

        def offset(rng: Any, _start: Any = para_start) -> int:
            cur = text.createTextCursorByRange(_start)
            cur.gotoRange(rng, True)
            return len(cur.getString())

        # compareRegionStarts(a, b): 1 when a starts before b, 0 when equal, -1 when after.
        cuts: list[tuple[int, int]] = []
        for start, end in inserts:
            if text.compareRegionStarts(end, para_start) >= 0:
                continue
            if text.compareRegionStarts(start, para_end) <= 0:
                continue
            lo = 0 if text.compareRegionStarts(start, para_start) > 0 else offset(start)
            hi = len(para_text) if text.compareRegionStarts(end, para_end) < 0 else offset(end)
            if hi > lo:
                cuts.append((lo, hi))
        if not cuts:
            rendered.append(para_text)
            continue
        cuts.sort()
        pieces: list[str] = []
        pos = 0
        for lo, hi in cuts:
            if lo > pos:
                pieces.append(para_text[pos:lo])
            pos = max(pos, hi)
        pieces.append(para_text[pos:])
        rendered.append("".join(pieces))
    return "\n".join(rendered)


class DocumentMerge(ToolWriterDocumentManagementBase):
    """Merge another document's tracked changes into the current document."""

    name: str | None = "document_merge"
    description: str = (
        "Merge the tracked changes from another Writer file (file_path/file_url) into the current document, using "
        "LibreOffice's Merge Documents: the source's pending insertions and deletions become tracked changes here. "
        "Both documents must share the same main text (ignoring tracked insertions); when they differ, nothing is "
        "merged and document_compare is the tool to use instead. One undo step removes the merged changes."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path of the Writer file whose tracked changes to merge."},
            "file_url": {"type": "string", "description": "file:// URL of the Writer file (alternative to file_path)."},
        },
        "required": [],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        doc = ctx.doc
        if uno_read(lambda: doc.isReadonly(), False):
            return self._tool_error("Document is read-only, and merge would add tracked changes to it.", code="READ_ONLY")
        target = _existing_file(self, kwargs)
        if isinstance(target, dict):
            return target
        path, url = target

        existing, _existing_type = resolve_document_by_url(ctx.ctx, url)
        if existing is not None and uno_same(existing, doc):
            return self._tool_error("The source file is the current document itself; there is nothing to merge.", code="SOURCE_IS_CURRENT")
        source = existing
        opened_here = False
        try:
            if source is None:
                source = load_scratch_document(get_desktop(ctx.ctx), url, props=(create_property_value("ReadOnly", True),))
                opened_here = source is not None
            if source is None:
                return self._tool_error("LibreOffice returned no document for %s." % path, code="OPEN_FAILED")
            if not is_writer(source):
                return self._tool_error("Source %s is not a Writer document, so its tracked changes cannot be merged." % path, code="UNSUPPORTED_DOC_TYPE")
            if _redline_count(source) == 0:
                return self._tool_error(
                    "Source %s has no tracked changes to merge. Use document_compare to diff the texts, or document_insert_file to insert its content." % path,
                    code="NO_MERGEABLE_CHANGES",
                )
            src_main = _main_text_without_insertions(source)
            dst_main = _main_text_without_insertions(doc)
            if src_main is None or dst_main is None:
                return self._tool_error(
                    "A tracked change sits outside the document body (table, frame, or header/footer), so the merge pre-check cannot verify a common main text. Merge in LibreOffice instead (Edit > Track Changes > Merge).",
                    code="UNSUPPORTED_MERGE_LAYOUT",
                )
            if src_main != dst_main:
                return self._tool_error(
                    "The two documents do not share the same main text, so LibreOffice would merge nothing. Use document_compare to see the differences as tracked changes instead.",
                    code="TEXT_DIFFERS",
                )
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_merge pre-check failed")
            return self._tool_error("Could not inspect the source document: %s" % exc, code="MERGE_PRECHECK_FAILED")
        finally:
            if opened_here and source is not None:
                try:
                    close_scratch_document(source)
                except Exception:
                    log.exception("document_merge: could not close the scratch source document")

        before = _redline_count(doc)
        outcome, err = _run_dispatch(self, ctx, ".uno:MergeDocuments", (create_property_value("URL", url),))
        if err is not None:
            return err
        assert outcome is not None
        state, result = outcome
        after = _redline_count(doc)
        if state != 1 or not result:
            return self._tool_error(
                "LibreOffice merged no tracked changes from the source (dispatch result %r)." % (result,),
                code="MERGE_NO_CHANGES",
                redlines_before=before,
                redlines_after=after,
            )
        return {
            "status": "ok",
            "source": {"path": path, "url": url},
            "redlines_before": before,
            "redlines_after": after,
            "new_changes": after - before,
            "merged_entries": result,
        }


class DocumentInsertFile(ToolWriterDocumentManagementBase):
    """Insert another Writer file's content at the end, beginning, or selection."""

    name: str | None = "document_insert_file"
    description: str = (
        "Insert the content of another Writer file into the current document (LibreOffice Insert > Text from File): "
        "at the end by default, at the beginning, or replacing the current selection. The inserted content becomes part "
        "of this document (no link). One undo step removes the insertion."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string", "description": "Absolute path of the Writer file to insert."},
            "file_url": {"type": "string", "description": "file:// URL of the Writer file (alternative to file_path)."},
            "position": enum_param(["end", "beginning", "selection"], "Where to insert: document end (default), beginning, or at the current selection/caret.", default="end"),
        },
        "required": [],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        doc = ctx.doc
        if uno_read(lambda: doc.isReadonly(), False):
            return self._tool_error("Document is read-only, and inserting a file would change it.", code="READ_ONLY")
        target = _existing_file(self, kwargs)
        if isinstance(target, dict):
            return target
        path, url = target
        position = kwargs.get("position") or "end"

        # Type-check the source without disturbing a copy the user already has open.
        existing, _existing_type = resolve_document_by_url(ctx.ctx, url)
        if existing is not None and uno_same(existing, doc):
            return self._tool_error("The source file is the current document itself; inserting it would duplicate its own content.", code="SOURCE_IS_CURRENT")
        source = existing
        opened_here = False
        try:
            if source is None:
                source = load_scratch_document(get_desktop(ctx.ctx), url, props=(create_property_value("ReadOnly", True),))
                opened_here = source is not None
            if source is None:
                return self._tool_error("LibreOffice returned no document for %s." % path, code="OPEN_FAILED")
            if not is_writer(source):
                return self._tool_error("Source %s is not a Writer document, so it cannot be inserted as text." % path, code="UNSUPPORTED_DOC_TYPE")
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_insert_file source check failed")
            return self._tool_error("Could not inspect the source document: %s" % exc, code="OPEN_FAILED")
        finally:
            if opened_here and source is not None:
                try:
                    close_scratch_document(source)
                except Exception:
                    log.exception("document_insert_file: could not close the scratch source document")

        controller = uno_read(lambda: doc.getCurrentController(), None)
        if controller is None:
            return self._tool_error("This document has no visible Writer window to insert into. Open it in LibreOffice first.", code="NO_CONTROLLER")
        try:
            view_cursor = controller.getViewCursor()
            if position == "end":
                view_cursor.gotoEnd(False)
            elif position == "beginning":
                view_cursor.gotoStart(False)
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_insert_file: could not move the view cursor")
            return self._tool_error("Could not position the cursor for insertion: %s" % exc, code="INSERT_FAILED")

        before_len = uno_read(lambda: len(doc.getText().getString()), -1)
        outcome, err = _run_dispatch(self, ctx, ".uno:InsertDoc", (create_property_value("Name", url),))
        if err is not None:
            return err
        assert outcome is not None
        state, result = outcome
        after_len = uno_read(lambda: len(doc.getText().getString()), -1)
        if state != 1 or result is False or (before_len >= 0 and after_len == before_len):
            return self._tool_error(
                "LibreOffice inserted nothing from %s (dispatch state %r, result %r)." % (path, state, result),
                code="INSERT_FAILED",
                text_length_before=before_len,
                text_length_after=after_len,
            )
        return {
            "status": "ok",
            "source": {"path": path, "url": url},
            "position": position,
            "text_length_before": before_len,
            "text_length_after": after_len,
        }


# Import filter for a linked subdocument, by extension. An unknown extension
# leaves the filter empty and LibreOffice guesses from the file on update.
_SUB_FILTERS: dict[str, str] = {
    ".odt": "writer8",
    ".ott": "writer8_template",
    ".docx": "MS Word 2007 XML",
    ".doc": "MS Word 97",
    ".rtf": "Rich Text Format",
    ".txt": "Text",
    ".html": HTML_WRITER_FILTER,
    ".htm": HTML_WRITER_FILTER,
}


class DocumentCreateMaster(ToolWriterDocumentManagementBase):
    """Assemble a new master document (.odm) linking existing subdocuments."""

    name: str | None = "document_create_master"
    description: str = (
        "Create a new master document (.odm) at path that links the given subdocuments as protected sections, in order. "
        "The subdocuments stay separate files; open the .odm in LibreOffice to edit the assembly in the Navigator. "
        "An existing target file is refused unless overwrite=true."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute .odm path (or file:// URL) for the new master document."},
            "subdocuments": {"type": "array", "items": {"type": "string"}, "description": "Existing Writer files to link, in assembly order."},
            "title": {"type": "string", "description": "Optional title paragraph at the start of the master document."},
            "overwrite": {"type": "boolean", "default": False, "description": "Replace an existing file at path."},
        },
        "required": ["path", "subdocuments"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        err = _check_writer(self, ctx)
        if err is not None:
            return err
        subs_raw = kwargs.get("subdocuments")
        if not isinstance(subs_raw, list) or not subs_raw or any(not isinstance(s, str) for s in subs_raw):
            return self._tool_error("subdocuments must be a non-empty array of file paths.", code="INVALID_PARAM", parameter="subdocuments")
        subs: list[tuple[str, str]] = []
        for raw in subs_raw:
            resolved = resolve_file_target(raw)
            if resolved is None:
                return self._tool_error("Subdocument path must be an absolute file path or file:// URL: %r" % raw, code="INVALID_PATH", parameter="subdocuments")
            sub_path, sub_url = resolved
            if not os.path.isfile(sub_path):
                return self._tool_error("Subdocument not found: %s" % sub_path, code="FILE_NOT_FOUND", parameter="subdocuments")
            subs.append((sub_path, sub_url))
        target = resolve_file_target(str(kwargs.get("path") or ""))
        if target is None:
            return self._tool_error("Path must be an absolute file path or file:// URL.", code="INVALID_PATH", parameter="path")
        path, url = target
        if not path.lower().endswith(".odm"):
            return self._tool_error("Master document path must end in .odm: %s" % path, code="INVALID_PARAM", parameter="path")
        parent = os.path.dirname(path)
        if not os.path.isdir(parent):
            return self._tool_error("Target folder does not exist: %s" % parent, code="DIRECTORY_NOT_FOUND")
        if os.path.exists(path) and kwargs.get("overwrite") is not True:
            return self._tool_error("%s already exists; pass overwrite=true to replace it, or pick a new path." % path, code="FILE_EXISTS")
        if resolve_document_by_url(ctx.ctx, url)[0] is not None:
            return self._tool_error("%s is open in LibreOffice; save the master to a different path." % path, code="PATH_IS_OPEN")

        desktop = get_desktop(ctx.ctx)
        master = desktop.loadComponentFromURL(
            "private:factory/swriter/GlobalDocument", "_blank", 0, (create_property_value("Hidden", True),)
        )
        if master is None:
            return self._tool_error("LibreOffice returned no master document.", code="MASTER_CREATE_FAILED")
        made: list[dict[str, Any]] = []
        try:
            text = master.getText()
            cursor = text.createTextCursor()
            title = str(kwargs.get("title") or "")
            if title:
                text.insertString(cursor, title, False)
            sections = master.getTextSections()
            for number, (sub_path, sub_url) in enumerate(subs, 1):
                cursor.gotoEnd(False)
                if number > 1 or title:
                    text.insertControlCharacter(cursor, 0, False)
                section = master.createInstance("com.sun.star.text.TextSection")
                name = "SubDoc%d" % number
                suffix = 2
                while sections.hasByName(name):
                    name = "SubDoc%d_%d" % (number, suffix)
                    suffix += 1
                section.setName(name)
                text.insertTextContent(cursor, section, False)
                link = uno.createUnoStruct("com.sun.star.text.SectionFileLink")
                setattr(link, "FileURL", sub_url)
                setattr(link, "FilterName", _SUB_FILTERS.get(os.path.splitext(sub_path)[1].lower(), ""))
                section.setPropertyValue("FileLink", link)
                section.setPropertyValue("IsProtected", True)
                made.append({"path": sub_path, "url": sub_url, "section_name": name})
            master.storeToURL(
                url,
                (
                    create_property_value("FilterName", "writerglobal8"),
                    create_property_value("InteractionHandler", AbortPrompts()),
                ),
            )
        except Exception as exc:
            if is_disposal(exc):
                raise
            log.exception("document_create_master failed")
            return self._tool_error("Could not create the master document: %s" % exc, code="MASTER_CREATE_FAILED")
        finally:
            try:
                close_scratch_document(master)
            except Exception:
                log.exception("document_create_master: could not close the hidden master document")
        if not os.path.isfile(path):
            return self._tool_error("LibreOffice wrote no file at %s." % path, code="MASTER_CREATE_FAILED")
        return {"status": "ok", "master_path": path, "master_url": url, "subdocuments": made, "sections": len(made)}
