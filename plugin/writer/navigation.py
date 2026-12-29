# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2024 John Balis
# Copyright (c) 2026 KeithCu (modifications and relicensing)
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
"""Navigation tools: nav_get_heading, nav_get_surroundings, nav_list_heading_children,
nav_list_revisions, nav_list_references."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from plugin.doc.text_helpers import held_redlines, iter_elements, redline_endpoints
from plugin.framework.doc_type import TEXT_DOCUMENT_SERVICE
from plugin.framework.errors import ToolExecutionError, make_tool_error, reraise_if_disposed, uno_read

from .specialized_base import ToolWriterStructuralBase, enum_param

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext


def _nav_result(call: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Map one navigation service call to the tool envelope.

    The service raises on failure; this maps ValueError / ToolExecutionError to
    a tool error without the traceback execute_safe would log for a routine
    "no next heading".
    """
    try:
        result = call()
    except (ValueError, ToolExecutionError) as e:
        return make_tool_error(str(e))
    return {"status": "ok", **result}


class NavHeading(ToolWriterStructuralBase):
    name: str | None = "nav_get_heading"
    is_mutation: bool | None = False
    description: str = "Navigate from a locator to a related heading. Directions: next, previous, parent, first_child, next_sibling, previous_sibling. Returns the target heading with bookmark for stable addressing."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"locator": {"type": "string", "description": ("Starting position (e.g. 'bookmark:_mcp_xxx', 'paragraph:42', 'heading_text:Introduction')")}, "direction": enum_param(["next", "previous", "parent", "first_child", "next_sibling", "previous_sibling"], "Navigation direction")},
        "required": ["locator", "direction"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        prox_svc = ctx.services.writer_proximity
        return _nav_result(lambda: prox_svc.navigate_heading(ctx.doc, kwargs["locator"], kwargs["direction"]))


class NavSurroundings(ToolWriterStructuralBase):
    name: str | None = "nav_get_surroundings"
    is_mutation: bool | None = False
    description: str = "Discover objects within a radius of paragraphs around a locator. Returns nearby paragraphs, heading chain, images, tables, frames, and comments."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "locator": {"type": "string", "description": "Center position (e.g. 'bookmark:_mcp_xxx', 'paragraph:42')"},
            "radius": {"type": "integer", "default": 10, "description": "Number of paragraphs in each direction (max: 50)"},
            "include": {"type": "array", "items": {"type": "string"}, "description": ("Object types to include: paragraphs, images, tables, frames, comments, headings (default: all)")},
        },
        "required": ["locator"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        prox_svc = ctx.services.writer_proximity
        return _nav_result(lambda: prox_svc.get_surroundings(ctx.doc, kwargs["locator"], radius=kwargs["radius"], include=kwargs.get("include")))


def _redline_datetime(value: Any) -> str | None:
    """ISO-like timestamp from a com.sun.star.util.DateTime struct, or None when unreadable."""
    try:
        return "%04d-%02d-%02dT%02d:%02d:%02d" % (value.Year, value.Month, value.Day, value.Hours, value.Minutes, value.Seconds)
    except Exception as exc:
        reraise_if_disposed(exc)
        return None


class NavListRevisions(ToolWriterStructuralBase):
    """List tracked changes (revision marks) and the paragraphs carrying change bars."""

    name: str | None = "nav_list_revisions"
    is_mutation: bool | None = False
    description: str = "List every tracked change (revision mark) in the document: type (Insert/Delete/Format/Table), author, comment, date/time, affected text, and the paragraph where it starts. change_bar_paragraphs lists the paragraphs carrying a margin change bar (the distinct start paragraphs). Read-only: accepting or rejecting changes stays with the user."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        def _list() -> dict[str, Any]:
            doc = ctx.doc
            ranges = ctx.services.document.get_paragraph_ranges(doc)
            text_obj = doc.getText()
            revisions: list[dict[str, Any]] = []
            for redline in held_redlines(doc.getRedlines()):
                start, _end = redline_endpoints(redline)
                entry: dict[str, Any] = {
                    "index": len(revisions),
                    "type": str(uno_read(lambda: redline.getPropertyValue("RedlineType"), "") or ""),
                    "author": str(uno_read(lambda: redline.getPropertyValue("RedlineAuthor"), "") or ""),
                    "paragraph_index": ctx.services.document.find_paragraph_for_range(start, ranges, text_obj) if start is not None else None,
                }
                comment = uno_read(lambda: redline.getPropertyValue("RedlineComment"), "")
                if comment:
                    entry["comment"] = str(comment)
                moment = _redline_datetime(uno_read(lambda: redline.getPropertyValue("RedlineDateTime"), None))
                if moment is not None:
                    entry["datetime"] = moment
                affected = uno_read(lambda: redline.getPropertyValue("RedlineText"), "")
                if affected:
                    entry["text"] = str(affected)[:200]
                revisions.append(entry)
            change_bars = sorted({entry["paragraph_index"] for entry in revisions if entry["paragraph_index"] is not None})
            return {"count": len(revisions), "revisions": revisions, "change_bar_paragraphs": change_bars}

        return _nav_result(_list)


class NavListReferences(ToolWriterStructuralBase):
    """List cross-reference fields (GetReference/SetReference) and where their targets sit."""

    name: str | None = "nav_list_references"
    is_mutation: bool | None = False
    description: str = "List the document's cross-references: every GetReference and SetReference text field with its source name, displayed text, reference_source/field_part codes, and the paragraph it sits in. For a bookmark-sourced GetReference, target_paragraph_index is the paragraph holding the target bookmark (target_missing when the bookmark is gone). Read-only; refresh fields with the field-update tool and insert references with the field-insert tool."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        def _list() -> dict[str, Any]:
            doc = ctx.doc
            ranges = ctx.services.document.get_paragraph_ranges(doc)
            text_obj = doc.getText()
            bookmarks = doc.getBookmarks()
            references: list[dict[str, Any]] = []
            for field in iter_elements(doc.getTextFields().createEnumeration()):
                services = uno_read(lambda: tuple(field.getSupportedServiceNames()), ())
                kind = None
                for service in services:
                    if str(service).endswith("GetReference"):
                        kind = "get"
                        break
                    if str(service).endswith("SetReference"):
                        kind = "set"
                if kind is None:
                    continue
                anchor = uno_read(lambda: field.getAnchor(), None)
                source_name = str(uno_read(lambda: field.getPropertyValue("SourceName"), "") or "")
                entry: dict[str, Any] = {
                    "kind": kind,
                    "source_name": source_name,
                    "text": str(uno_read(lambda: field.getPresentation(False), "") or uno_read(lambda: field.getPresentation(True), "") or ""),
                    "paragraph_index": ctx.services.document.find_paragraph_for_range(anchor, ranges, text_obj) if anchor is not None else None,
                }
                if kind == "get":
                    source_kind = uno_read(lambda: field.getPropertyValue("ReferenceFieldSource"), None)
                    if isinstance(source_kind, int) and not isinstance(source_kind, bool):
                        entry["reference_source"] = source_kind
                    part = uno_read(lambda: field.getPropertyValue("ReferenceFieldPart"), None)
                    if isinstance(part, int) and not isinstance(part, bool):
                        entry["field_part"] = part
                    # ReferenceFieldSource 2 is BOOKMARK (probed: GetReference to a heading bookmark).
                    if source_kind == 2:
                        if bookmarks is not None and uno_read(lambda: bookmarks.hasByName(source_name), False):
                            target_anchor = uno_read(lambda: bookmarks.getByName(source_name).getAnchor(), None)
                            entry["target_paragraph_index"] = ctx.services.document.find_paragraph_for_range(target_anchor, ranges, text_obj) if target_anchor is not None else None
                        else:
                            entry["target_paragraph_index"] = None
                            entry["target_missing"] = True
                references.append(entry)
            return {"count": len(references), "references": references}

        return _nav_result(_list)


class NavHeadingChildren(ToolWriterStructuralBase):
    name: str | None = "nav_list_heading_children"
    is_mutation: bool | None = False
    description: str = "Drill into a heading's children — body paragraphs and sub-headings. Identify the heading by locator (e.g. 'bookmark:_mcp_xxx', sibling-ordinal 'heading:1.2', or chapter-label 'chapter_number:3.1' when present), para_index, or bookmark (exactly one). heading: is ordinal path among siblings, not Writer's chapter number."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "locator": {"type": "string", "description": "Locator string (e.g. 'bookmark:_mcp_xxx', ordinal 'heading:1.2', or 'chapter_number:3.1' when Chapter Numbering is on)"},
            "para_index": {"type": "integer", "description": "Paragraph index of the heading"},
            "bookmark": {"type": "string", "description": "Bookmark name of the heading"},
            "strategy": enum_param(["heading_only", "first_lines", "full"], "Content strategy", default="first_lines"),
            "depth": {"type": "integer", "default": 1, "description": "Max sub-heading depth"},
        },
        "required": [],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        tree_svc = ctx.services.writer_tree
        para_index = kwargs.get("para_index")
        bookmark = kwargs.get("bookmark")
        strategy = kwargs["strategy"]
        provided = [name for name, value in (("locator", kwargs.get("locator")), ("para_index", para_index), ("bookmark", bookmark)) if value is not None]
        if len(provided) > 1:
            return self._tool_error("Provide only one of locator, para_index, bookmark (got: %s)" % ", ".join(provided))
        locator = ("bookmark:" + bookmark) if bookmark is not None else kwargs.get("locator")
        return _nav_result(lambda: tree_svc.get_heading_children(ctx.doc, heading_para_index=para_index, locator=locator, content_strategy=strategy, depth=kwargs["depth"]))
