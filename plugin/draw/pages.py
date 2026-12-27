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
"""Page/slide management tools for Draw/Impress documents."""

import logging
from typing import Any, Literal
from urllib.request import pathname2url

import uno
from com.sun.star.awt import Point, Size

from plugin.framework.doc_type import IMPRESS_DOCUMENT_SERVICE, is_impress
from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.draw.bridge import DrawBridge, PageExchangeRollbackError, SlideMoveUnsupportedError, notes_text, page_box, page_size, shape_text
from plugin.draw.base import DRAW_AND_IMPRESS, DRAW_PAGE_PROPERTY, DRAW_REQUIRED_PAGE_PROPERTY
from plugin.draw.layouts import apply_slide_layout, layout_id, unknown_layout_error
from plugin.draw.masters import iter_masters
from plugin.draw.placeholders import slide_title
from plugin.draw.tables import table_cells_for_shape, table_matrix_to_tsv
from plugin.draw.tree import is_group, iter_shape_addresses, page_shape_names
from plugin.doc.visual_helpers import color_param
from plugin.draw.shape_clone import fill_style_kind
from plugin.framework.color import parse_color_to_uno_int
from plugin.framework.errors import is_disposal, reraise_if_disposed, uno_read
from plugin.framework.tool import ToolBase, ToolContext
from plugin.framework.tool_schema import page_index_param
from plugin.framework.uno_context import uno_same
from plugin.writer.search_options import DEFAULT_SEARCH_RESULTS, MAX_SEARCH_HITS, case_sensitive_param, invalid_regex_tool_message, resolve_case_sensitive, search_results_cap_hint, validate_regex_pattern
from plugin.writer.shape_text_search import shape_text_hits

log = logging.getLogger(__name__)


# Impress Title + Content (title + body). Not "title" (id 0 = title+subtitle).
_DEFAULT_IMPRESS_LAYOUT = "text"
_DEFAULT_ACTIVATE = True


def inherit_master_from_neighbor(pages: Any, new_page: Any, insert_at: int) -> str:
    """Copy MasterPage from a slide that is not the new page.

    ``insertNewByIndex`` can leave a factory Default master even when the deck
    already has an assigned design master. Prefer the previous slide, then the
    following one, so slide_add keeps the deck look.

    ``bridge.create_slide`` exchanges slots when ``page=0`` and ``AddSlide`` passes
    the landed index, so ``insert_at`` matches the new page's slot. Skip the
    new page object (``uno_same(ref, new_page)``) rather than relying on
    ``insert_at`` alone so callers passing a raw ``insertNewByIndex`` index
    never copy the new page's own master.
    """
    # pages.getCount() does not fail on a live deck; a closed document raises here.
    count = int(pages.getCount())
    if count < 2:
        return ""

    # False sorts first: previous, then next, then ascending. Out-of-range neighbors are not in range(count).
    order = sorted(range(count), key=lambda i: (i != insert_at - 1, i != insert_at + 1, i))
    for ref_idx in order:
        try:
            ref = pages.getByIndex(ref_idx)
            if uno_same(ref, new_page):
                continue
            master = ref.MasterPage
            new_page.MasterPage = master
            return master.Name if hasattr(master, "Name") else ""
        except Exception as exc:
            # Only disposal escapes; any other failure tries the next neighbor.
            if is_disposal(exc):
                raise
            log.debug("inherit_master_from_neighbor failed insert_at=%s ref=%s", insert_at, ref_idx, exc_info=True)
    return ""


class AddSlide(ToolBase):
    name: str | None = "slide_add"
    description: str = "Inserts a new slide (page) at the specified index. Impress defaults to the Title + Content ('text') layout. New slides inherit the deck's assigned master."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": page_index_param("The new slide is inserted at this index; it is appended at the end if omitted."),
            "activate": {"type": "boolean", "default": _DEFAULT_ACTIVATE, "description": "Whether to switch the view to the new slide"},
            "layout": {"type": "string", "default": _DEFAULT_IMPRESS_LAYOUT, "description": ("Impress layout name ('text' = Title + Content). Use 'blank' or 'none' for an empty slide. Ignored on Draw documents.")},
        },
        "required": [],
    }
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc, ctx=ctx.ctx)
        page_idx = kwargs.get("page")
        switch_view = kwargs["activate"]

        lid: int | None = None
        if is_impress(ctx.doc):
            raw = kwargs.get("layout")
            layout_name = _DEFAULT_IMPRESS_LAYOUT if raw is None or (isinstance(raw, str) and not raw.strip()) else str(raw).strip().lower()
            # Validate before insert so a bad name does not leave a stray page.
            lid = layout_id(layout_name)
            if lid is None:
                return unknown_layout_error(layout_name)

        # Master and layout run before switching the view; create_slide uses switch=False like
        # insert_slide_from_master. Report the landed index, not get_active_page_index after switch.
        try:
            new_page, landed = bridge.create_slide(page_idx, switch=False)
        except SlideMoveUnsupportedError as exc:
            return self._tool_error(str(exc))

        result: dict[str, Any] = {"status": "ok", "message": "Slide added"}

        try:
            # insertNewByIndex can attach factory Default even when the deck already
            # has a designed master. Copy the neighbor slide's MasterPage.
            # inherit_master_from_neighbor needs the landed index, not the requested insert index.
            if lid is not None:
                inherited = inherit_master_from_neighbor(bridge.get_pages(), new_page, landed)
                if inherited:
                    result["master"] = inherited
                result["placeholders_hint"] = "call placeholder_list on this page"
                # blank/none are AUTOLAYOUT_NONE (20), the id insertNewByIndex already leaves; assigning it keeps the page empty.
                result["layout"] = apply_slide_layout(new_page, lid)
        except Exception as exc:
            # Only disposal escapes; a live-document RuntimeException removes the new page and reports the error.
            if is_disposal(exc):
                raise
            cleanup_failed = False
            try:
                bridge.get_pages().remove(new_page)
            except Exception as rm_exc:
                if is_disposal(rm_exc):
                    raise
                cleanup_failed = True
                log.debug("slide_add cleanup remove failed", exc_info=True)
            return self._tool_error(f"Failed to set layout or master on new slide: {exc}", cleanup_failed=cleanup_failed)

        # A failed view switch is reported as view_switch_failed; active_page_index then comes from the controller.
        switched = bridge.set_current_page_index(landed) if switch_view else False
        if switch_view and not switched:
            result["view_switch_failed"] = True
        result["active_page_index"] = landed if switched else bridge.get_active_page_index()
        return result


class _SlideMutationTool(ToolBase):
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    is_mutation: bool | None = True


class DeleteSlide(_SlideMutationTool):
    name: str | None = "slide_delete"
    description: str = "Deletes the slide (page) at the specified index."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_REQUIRED_PAGE_PROPERTY}, "required": ["page"]}

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        page, _idx = bridge.resolve_page(kwargs["page"])
        # A one-page Draw or Impress document keeps its only slide. An
        # in-range index is not enough to remove the page.
        # SlideCommandEngine._delete_slide already refuses that case
        # before it touches the document. Return the same error and skip
        # the removal when one page remains.
        pages = bridge.get_pages()
        if pages.getCount() <= 1:
            return self._tool_error("Cannot delete the only slide")
        pages.remove(page)

        return {"status": "ok", "message": "Slide deleted", "active_page_index": bridge.get_active_page_index()}


def page_entries(pages: Any) -> list[dict[str, Any]]:
    """Return ``[{index, name, title, ...}, ...]`` for every page in *pages*.

    An unnamed slide reports LibreOffice's default ``pageN``, where ``N`` is
    its 1-based position (``sd/source/ui/unoidl/unopage.cxx:getPageApiName``).
    That default shifts when slides are inserted or moved, so entries with a
    blank name or ``page<index + 1>`` are marked ``default_name: True``.
    """
    entries: list[dict[str, Any]] = []
    for i in range(pages.getCount()):
        page = pages.getByIndex(i)
        name = str(page.Name or "").strip()
        entry: dict[str, Any] = {"index": i, "name": name, "title": slide_title(page)}
        if not name or name == f"page{i + 1}":
            entry["default_name"] = True
        # Impress pages carry a real Visible bool (hidden slides); Draw
        # pages raise UnknownProperty, and test doubles return non-bools.
        visible = uno_read(lambda p=page: p.getPropertyValue("Visible"), None)
        if type(visible) is bool:
            entry["visible"] = visible
        entries.append(entry)
    return entries


class ListPages(ToolBase):
    name: str | None = "slide_list"
    description: str = "Lists pages (slides) in deck order as {index, name, title}; index is 0-based (the user's slide 2 is index 1). Unnamed slides have LibreOffice's positional default 'pageN' (N = 1-based position) and include default_name: true. Impress entries also carry visible: true/false (hidden slides)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    doc_types: list[str] | None = ["draw", "impress"]
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        active_idx = bridge.active_or_ctx_index(None, active_page_index=ctx.active_page_index)
        pages = page_entries(bridge.get_pages())
        return {"status": "ok", "pages": pages, "count": len(pages), "active_page_index": active_idx}


def _shape_tree_address(path: str) -> int | str:
    return int(path) if "." not in path else path


def iter_shape_text_units(page: Any, *, table_mode: Literal["per_cell", "tsv"] = "per_cell"):
    """Yield (address, shape_name, text) for read/search over shape text.

    Skips group containers and shapes without readable text. Tables use
    ``table_mode``: one TSV blob (read) or one yield per non-empty cell
    (search). Disposal propagates as ``DocumentDisposedError``.
    """
    for path, shape, _parent in iter_shape_addresses(page):
        if is_group(shape):
            continue
        addr = _shape_tree_address(path)
        shape_name = shape.Name
        matrix = table_cells_for_shape(shape)
        if matrix is not None:
            if table_mode == "tsv":
                tsv = table_matrix_to_tsv(matrix)
                if tsv:
                    yield addr, shape_name, tsv
            else:
                for row in matrix:
                    for cell in row:
                        text = cell.strip()
                        if text:
                            yield addr, shape_name, text
            continue
        stripped = (shape_text(shape) or "").strip()
        if stripped:
            yield addr, shape_name, stripped


class ReadSlideText(ToolBase):
    """Read all text content from a slide plus speaker notes."""

    name: str | None = "slide_read_text"
    description: str = "Read text from shapes on a slide (including grouped descendants and table cells as TSV) and speaker notes. Returns structured text per shape or table."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)

        texts = [{"index": addr, "text": text, "shape_name": shape_name} for addr, shape_name, text in iter_shape_text_units(page, table_mode="tsv")]

        nt = notes_text(page)
        notes_str = "" if nt is None else nt

        return {"status": "ok", "page": actual_idx, "texts": texts, "notes": notes_str}


class SearchSlides(ToolBase):
    """Search shape text and speaker notes across Draw/Impress slides."""

    name: str | None = "slide_search"
    description: str = "Search text in slide shapes (including grouped descendants and table cells) and speaker notes. Each match reports the page, shape name, matched text, and shape index when available."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Search string or regex pattern."},
            "regex": {"type": "boolean", "default": False, "description": "Use regular expression."},
            "case_sensitive": case_sensitive_param(),
            "max_results": {"type": "integer", "default": DEFAULT_SEARCH_RESULTS, "description": "Maximum results to return. Must be a positive integer."},
        },
        "required": ["pattern"],
    }
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    doc_types: list[str] | None = ["draw", "impress"]
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        max_results = kwargs["max_results"]
        if type(max_results) is not int or max_results < 1:
            return self._tool_error("max_results must be a positive integer.", code="INVALID_PARAM")

        pattern = kwargs["pattern"]
        if not pattern:
            return self._tool_error("pattern is required.")

        use_regex = kwargs["regex"]
        case_sensitive = resolve_case_sensitive(kwargs.get("case_sensitive"))

        if use_regex:
            rex_err = validate_regex_pattern(pattern)
            if rex_err:
                return self._tool_error(invalid_regex_tool_message(rex_err), code="INVALID_REGEX", count=0)

        bridge = DrawBridge(ctx.doc)
        pages = bridge.get_pages()
        matches: list[dict[str, Any]] = []
        total_count = 0

        def append_hit(page_idx: int, shape_name: str, hit_text: str, index: int | str | None) -> None:
            nonlocal total_count
            if total_count >= MAX_SEARCH_HITS:
                return
            total_count += 1
            if len(matches) < max_results:
                entry: dict[str, Any] = {"page": page_idx, "shape_name": shape_name, "text": hit_text}
                if index is not None:
                    entry["index"] = index
                matches.append(entry)

        page_count = pages.getCount()
        for page_idx in range(page_count):
            if total_count >= MAX_SEARCH_HITS:
                break
            page = pages.getByIndex(page_idx)
            for addr, shape_name, unit_text in iter_shape_text_units(page, table_mode="per_cell"):
                if total_count >= MAX_SEARCH_HITS:
                    break
                for hit in shape_text_hits(unit_text, pattern, use_regex, case_sensitive):
                    append_hit(page_idx, shape_name, hit, addr)
                    if total_count >= MAX_SEARCH_HITS or len(matches) >= max_results:
                        break
            notes = notes_text(page)
            if notes and total_count < MAX_SEARCH_HITS:
                for hit in shape_text_hits(notes, pattern, use_regex, case_sensitive):
                    append_hit(page_idx, "Notes", hit, None)
                    if total_count >= MAX_SEARCH_HITS or len(matches) >= max_results:
                        break

        result: dict[str, Any] = {"status": "ok", "matches": matches, "count": total_count, "returned": len(matches), "matched_case_sensitive": case_sensitive}
        if len(matches) < total_count:
            result["hint"] = search_results_cap_hint(len(matches), total_count)
        return result


class GetPresentationInfo(ToolBase):
    """Get presentation metadata."""

    name: str | None = "get_deck_info"
    description: str = "Get presentation metadata: slide count, slide width and height (1/100 mm, the unit shapes use), master slide names, and whether it is an Impress document."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        doc = ctx.doc
        pages = doc.getDrawPages()
        count = pages.getCount()

        width, height = (page_size(pages.getByIndex(0)) or (0, 0)) if count > 0 else (0, 0)

        masters = [name or ("Master_%d" % i) for i, _m, name in iter_masters(doc)]

        bridge = DrawBridge(doc)
        active_idx = bridge.active_or_ctx_index(None, active_page_index=ctx.active_page_index)

        return {"status": "ok", "slide_count": count, "width": width, "height": height, "master_slides": masters, "is_impress": is_impress(doc), "active_page_index": active_idx}


class SetActivePage(ToolBase):
    name: str | None = "slide_set_active"
    description: str = "Changes the currently active slide (page) in Draw/Impress."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_REQUIRED_PAGE_PROPERTY}, "required": ["page"]}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    # View change only. None would still detect a mutation: the name
    # slide_set_active is not a read prefix. read_only_target and the MCP
    # document lock both follow detects_mutation.
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        idx = kwargs["page"]
        # Range check only before switching the controller view.
        bridge.resolve_page(idx)
        # Route through set_current_page_index so disposal propagates as DOCUMENT_DISPOSED.
        if not bridge.set_current_page_index(idx):
            return self._tool_error("Failed to set active page.")
        return {"status": "ok", "message": "Active page changed to %d" % idx, "active_page_index": idx}


class DuplicateSlide(_SlideMutationTool):
    name: str | None = "slide_duplicate"
    description: str = "Duplicates the slide at page. The copy is inserted immediately after the source slide."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_REQUIRED_PAGE_PROPERTY, "activate": {"type": "boolean", "default": _DEFAULT_ACTIVATE, "description": "Whether to switch the view to the new slide"}}, "required": ["page"]}
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page_idx = kwargs["page"]
        bridge = DrawBridge(ctx.doc)
        bridge.resolve_page(page_idx)  # range check only
        switch_view = kwargs["activate"]
        bridge.duplicate_slide(page_idx, switch=switch_view)
        # The copy sits right after the source, so with switch the active index is page_idx + 1; without it, read the controller.
        active_idx = page_idx + 1 if switch_view else bridge.get_active_page_index()
        return {"status": "ok", "message": "Slide duplicated", "source_page": page_idx, "active_page_index": active_idx}


class MoveSlide(_SlideMutationTool):
    name: str | None = "slide_move"
    description: str = "Moves the slide at from_page so it ends at to_page. Returns the final slide order."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"from_page": page_index_param("The slide to move.", name="from_page"), "to_page": page_index_param("The index the slide ends at.", name="to_page")}, "required": ["from_page", "to_page"]}
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        from_page = kwargs["from_page"]
        to_page = kwargs["to_page"]
        bridge = DrawBridge(ctx.doc, ctx=ctx.ctx)
        try:
            ok = bridge.move_slide(from_page, to_page)
        except (PageExchangeRollbackError, SlideMoveUnsupportedError) as exc:
            # Surface rollback and unsupported-fallback messages directly without execute_safe prefixing.
            return self._tool_error(str(exc))
        if not ok:
            return self._tool_error("Could not move slide from %s to %s." % (from_page, to_page))
        return {"status": "ok", "message": "Slide moved", "from_page": from_page, "to_page": to_page, "pages": page_entries(bridge.get_pages()), "active_page_index": bridge.get_active_page_index()}


class RenameSlide(_SlideMutationTool):
    name: str | None = "slide_rename"
    description: str = "Sets the Name of a slide. The name must not already be used by another slide; LibreOffice refuses names that start with its default slide label (e.g. 'Slide 3')."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_REQUIRED_PAGE_PROPERTY, "name": {"type": "string", "description": "New slide name"}}, "required": ["page", "name"]}
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page_idx = kwargs["page"]
        wanted = str(kwargs["name"] or "")
        if not wanted.strip():
            return self._tool_error("name is required.")
        bridge = DrawBridge(ctx.doc)
        page, _idx = bridge.resolve_page(page_idx)
        pages = bridge.get_pages()
        # UNO setName does not check uniqueness (the rename dialog does, via
        # sd/source/ui/docshell/docshel2.cxx:DrawDocShell::IsNewPageNameValid);
        # compare against LibreOffice's API names so another unnamed slide counts as its pageN.
        for i in range(pages.getCount()):
            if i != page_idx and str(pages.getByIndex(i).Name or "").strip() == wanted.strip():
                return self._tool_error("Slide %d is already named %r; slide names must be unique." % (i, wanted.strip()), code="INVALID_PARAM")
        previous = str(page.Name or "")
        if not bridge.rename_slide(page_idx, wanted):
            return self._tool_error("Slide does not support renaming.")
        # sd/source/ui/unoidl/unopage.cxx:SdDrawPage::setName clears names beginning with the
        # localized STR_PAGE + " " and drops the previous name. That label is not exposed over
        # UNO, so read back page.Name to detect refusal; writing back previous is safe because
        # a slide's own default pageN is cleared back to unnamed.
        stored = str(page.Name or "")
        if stored != wanted:
            bridge.rename_slide(page_idx, previous)
            kept = str(page.Name or "")
            return self._tool_error("LibreOffice did not store the name %r (it stores %r instead; names starting with its default slide label such as 'Slide 3', or a slide's own default 'pageN', are not kept). The slide keeps the name %r." % (wanted, stored, kept), code="INVALID_PARAM")
        return {"status": "ok", "message": "Slide renamed", "page": page_idx, "name": wanted, "active_page_index": bridge.get_active_page_index()}


def _setup_problem(effective: dict[str, int]) -> str | None:
    """Validation message for a merged page setup, or None when it is usable.

    LibreOffice accepts any integers for Width/Height/Border*, so the
    tools refuse non-positive sizes, negative borders, and borders that
    cover the whole page before writing anything.
    """
    if effective["Width"] <= 0 or effective["Height"] <= 0:
        return "width and height must be positive (1/100 mm); got width=%d, height=%d." % (effective["Width"], effective["Height"])
    for prop in ("BorderLeft", "BorderRight", "BorderTop", "BorderBottom"):
        if effective[prop] < 0:
            return "%s must not be negative (got %d)." % (prop, effective[prop])
    if effective["BorderLeft"] + effective["BorderRight"] >= effective["Width"]:
        return "border_left + border_right must stay smaller than width (%d + %d >= %d)." % (effective["BorderLeft"], effective["BorderRight"], effective["Width"])
    if effective["BorderTop"] + effective["BorderBottom"] >= effective["Height"]:
        return "border_top + border_bottom must stay smaller than height (%d + %d >= %d)." % (effective["BorderTop"], effective["BorderBottom"], effective["Height"])
    return None


_SETUP_FIELDS = (("width", "Width"), ("height", "Height"), ("border_left", "BorderLeft"), ("border_right", "BorderRight"), ("border_top", "BorderTop"), ("border_bottom", "BorderBottom"))


def _setup_changes(kwargs: Any) -> tuple[dict[str, int], str | None]:
    """(property changes from width/height/border_* kwargs, problem message)."""
    changes: dict[str, int] = {}
    for param, prop in _SETUP_FIELDS:
        if kwargs.get(param) is not None:
            try:
                changes[prop] = int(kwargs[param])
            except (TypeError, ValueError):
                return {}, "%s must be an integer (1/100 mm)." % param
    if not changes:
        return {}, "Nothing to set: pass at least one of width, height, border_left, border_right, border_top, border_bottom."
    return changes, None


class GetSlidePageSetup(ToolBase):
    """Get one slide's paper size and margins."""

    name: str | None = "slide_get_page_setup"
    description: str = "Get a slide's page setup: paper width/height and border margins in 1/100 mm, plus landscape. Defaults to the active slide."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        box = page_box(ctx.doc, page)
        if box is None:
            return self._tool_error("Could not read the page setup of slide %d." % actual_idx)
        return {"status": "ok", "page": actual_idx, **box}


class SetSlidePageSetup(_SlideMutationTool):
    """Set a slide's paper size and/or border margins (all in 1/100 mm)."""

    name: str | None = "slide_set_page_setup"
    description: str = (
        "Set a slide's paper width/height and border margins (all 1/100 mm); omitted fields keep their current values. "
        "LibreOffice accepts any integers, so this tool refuses non-positive sizes, negative borders, and borders that "
        "would cover the whole page. In Impress the setup lives on the master, so one set changes every slide; in Draw "
        "each page is independent unless apply_to_all=true sets every page."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "width": {"type": "integer", "description": "Paper width in 1/100 mm."},
            "height": {"type": "integer", "description": "Paper height in 1/100 mm."},
            "border_left": {"type": "integer", "description": "Left margin in 1/100 mm."},
            "border_right": {"type": "integer", "description": "Right margin in 1/100 mm."},
            "border_top": {"type": "integer", "description": "Top margin in 1/100 mm."},
            "border_bottom": {"type": "integer", "description": "Bottom margin in 1/100 mm."},
            "apply_to_all": {"type": "boolean", "default": False, "description": "Apply the same values to every page (Draw decks with mixed page sizes)."},
        },
        "required": [],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        changes, problem = _setup_changes(kwargs)
        if problem is not None:
            return self._tool_error(problem, code="INVALID_PARAM")
        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        box = page_box(ctx.doc, page)
        if box is None:
            return self._tool_error("Could not read the current page setup of slide %d." % actual_idx)
        effective: dict[str, int] = {"Width": int(box["paper"]["width"]), "Height": int(box["paper"]["height"]), "BorderLeft": int(box["margins"]["left"]), "BorderRight": int(box["margins"]["right"]), "BorderTop": int(box["margins"]["top"]), "BorderBottom": int(box["margins"]["bottom"])}
        effective.update(changes)
        problem = _setup_problem(effective)
        if problem is not None:
            return self._tool_error(problem, code="INVALID_PARAM")

        pages = bridge.get_pages()
        targets = [pages.getByIndex(i) for i in range(pages.getCount())] if kwargs.get("apply_to_all") else [page]
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Set page setup"):
                for target in targets:
                    for prop, value in changes.items():
                        target.setPropertyValue(prop, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not set the page setup: %s" % exc)
        readback = page_box(ctx.doc, page)
        result: dict[str, Any] = {"status": "ok", "message": "Page setup updated", "page": actual_idx, "pages_changed": len(targets)}
        if readback is not None:
            result.update(readback)
        return result


# --- Slide show (XPresentationSupplier) -------------------------------------
# doc.getPresentation() returns the XPresentation2 playback object. Its
# settings are XPropertySet properties; start()/end() drive the show.
# start() aborts headless LibreOffice (no window system peer), so it is
# refused unless the document's frame has an active top window.

_SLIDESHOW_BOOL_SETTINGS = (
    ("is_endless", "IsEndless"),
    ("allow_animations", "AllowAnimations"),
    ("is_full_screen", "IsFullScreen"),
    ("is_mouse_visible", "IsMouseVisible"),
    ("is_always_on_top", "IsAlwaysOnTop"),
    ("is_automatic", "IsAutomatic"),
    ("is_show_all", "IsShowAll"),
    ("is_show_logo", "IsShowLogo"),
    ("is_transition_on_click", "IsTransitionOnClick"),
    ("use_pen", "UsePen"),
    ("start_with_navigator", "StartWithNavigator"),
)


def _presentation(doc: Any) -> Any | None:
    if not hasattr(doc, "getPresentation"):
        return None
    return uno_read(lambda: doc.getPresentation(), None)


def _slideshow_settings(pres: Any) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    for prop in ("CustomShow", "IsEndless", "AllowAnimations", "IsFullScreen", "IsMouseVisible", "IsAlwaysOnTop", "IsAutomatic", "Pause", "IsShowAll", "IsShowLogo", "IsTransitionOnClick", "UsePen", "StartWithNavigator"):
        settings[prop] = uno_read(lambda p=prop: pres.getPropertyValue(p), None)
    return settings


def _has_active_window(doc: Any) -> bool:
    def _check() -> bool:
        controller = doc.getCurrentController()
        if controller is None:
            return False
        frame = controller.getFrame()
        container = frame.getContainerWindow() if frame is not None else None
        if container is None:
            return False
        toolkit = container.getToolkit()
        return toolkit is not None and toolkit.getActiveTopWindow() is not None

    return uno_read(_check, False)


class SlideshowStatus(ToolBase):
    """Report whether a slide show is running and its current settings."""

    name: str | None = "slideshow_status"
    description: str = "Report whether this Impress document's slide show is running, plus its current settings (custom show, endless, animations, fullscreen, mouse visibility, and the other presentation properties)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        pres = _presentation(ctx.doc)
        if pres is None:
            return self._tool_error("This document does not expose a presentation (Impress only).")
        running = bool(uno_read(lambda: pres.isRunning(), False))
        result: dict[str, Any] = {"status": "ok", "running": running, "settings": _slideshow_settings(pres)}
        if running:
            controller = uno_read(lambda: pres.getController(), None)
            result["controller_present"] = controller is not None
            if controller is not None:
                current = uno_read(lambda: controller.getCurrentPage(), None)
                if current is not None:
                    result["current_page"] = uno_read(lambda: str(current.getPropertyValue("Name") or ""), "")
        return result


class SlideshowConfigure(ToolBase):
    """Set slide show settings without starting playback."""

    name: str | None = "slideshow_configure"
    description: str = (
        "Set slide show settings on the document's presentation object: custom_show (name of a custom presentation "
        "from custom_presentation_list), or boolean flags is_endless, allow_animations, is_full_screen, "
        "is_mouse_visible, is_always_on_top, is_automatic, is_show_all, is_show_logo, is_transition_on_click, "
        "use_pen, start_with_navigator. Returns the settings after applying."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "custom_show": {"type": "string", "description": "Name of the custom presentation to play ('' clears it)."},
            "is_endless": {"type": "boolean"},
            "allow_animations": {"type": "boolean"},
            "is_full_screen": {"type": "boolean"},
            "is_mouse_visible": {"type": "boolean"},
            "is_always_on_top": {"type": "boolean"},
            "is_automatic": {"type": "boolean"},
            "is_show_all": {"type": "boolean"},
            "is_show_logo": {"type": "boolean"},
            "is_transition_on_click": {"type": "boolean"},
            "use_pen": {"type": "boolean"},
            "start_with_navigator": {"type": "boolean"},
        },
        "required": [],
    }
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        pres = _presentation(ctx.doc)
        if pres is None:
            return self._tool_error("This document does not expose a presentation (Impress only).")
        changes: dict[str, Any] = {}
        for param, prop in _SLIDESHOW_BOOL_SETTINGS:
            if kwargs.get(param) is not None:
                changes[prop] = bool(kwargs[param])
        if kwargs.get("custom_show") is not None:
            custom_show = str(kwargs["custom_show"])
            if custom_show:
                container = uno_read(lambda: ctx.doc.getCustomPresentations(), None)
                if container is None or not uno_read(lambda: container.hasByName(custom_show), False):
                    available = ", ".join(str(n) for n in uno_read(lambda: list(container.getElementNames()), [])) if container is not None else ""
                    return self._tool_error("No custom presentation %r. Available shows: %s" % (custom_show, available or "(none)"), code="CUSTOM_PRESENTATION_NOT_FOUND")
            changes["CustomShow"] = custom_show
        if not changes:
            return self._tool_error("Nothing to set: pass custom_show and/or at least one boolean setting.", code="INVALID_PARAM")
        try:
            for prop, value in changes.items():
                pres.setPropertyValue(prop, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not set the slide show settings: %s" % exc)
        return {"status": "ok", "settings": _slideshow_settings(pres)}


class SlideshowStart(ToolBase):
    """Start the slide show in the visible Impress window."""

    name: str | None = "slideshow_start"
    description: str = (
        "Start this document's slide show (from the first slide, or `first_page`). Requires a visible Impress window: "
        "headless documents abort LibreOffice on start, so the tool refuses when no top window is active. Configure "
        "playback with slideshow_configure first. Fails when a show is already running."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "first_page": {"type": "integer", "description": "0-based index of the slide to start from; omitted starts at the first slide."},
        },
        "required": [],
    }
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        pres = _presentation(ctx.doc)
        if pres is None:
            return self._tool_error("This document does not expose a presentation (Impress only).")
        if uno_read(lambda: pres.isRunning(), False):
            return self._tool_error("The slide show is already running; stop it with slideshow_stop first.", code="ALREADY_RUNNING")
        if kwargs.get("first_page") is not None:
            bridge = DrawBridge(ctx.doc)
            page, _idx = bridge.resolve_page(int(kwargs["first_page"]), active_page_index=ctx.active_page_index)
            uno_read(lambda: pres.setPropertyValue("FirstPage", page), None)
        if not _has_active_window(ctx.doc):
            return self._tool_error("Starting a slide show needs a visible Impress window, and this document has no active top window (headless documents abort LibreOffice on start).", code="NO_ACTIVE_WINDOW")
        try:
            pres.start()
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not start the slide show: %s" % exc)
        return {"status": "ok", "running": bool(uno_read(lambda: pres.isRunning(), False)), "settings": _slideshow_settings(pres)}


class SlideshowStop(ToolBase):
    """Stop a running slide show."""

    name: str | None = "slideshow_stop"
    description: str = "Stop this document's slide show. Safe to call when no show is running."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        pres = _presentation(ctx.doc)
        if pres is None:
            return self._tool_error("This document does not expose a presentation (Impress only).")
        was_running = bool(uno_read(lambda: pres.isRunning(), False))
        try:
            pres.end()
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not stop the slide show: %s" % exc)
        return {"status": "ok", "was_running": was_running, "running": bool(uno_read(lambda: pres.isRunning(), False))}


# --- Page background (com.sun.star.drawing.Background) ------------------------
# A page's Background is a FillProperties object created via
# doc.createInstance("com.sun.star.drawing.Background") and assigned with
# setPropertyValue("Background", bg). Backgrounds are per-page in both Draw
# and Impress (unlike page setup, which is master-wide in Impress); clearing
# assigns a FillStyle NONE background (assigning None is rejected).
# Gradient/hatch *names* only stick when the name exists in the document
# tables, which are not reachable from here, so gradients are authored as
# FillGradient structs (colors live in ColorStops) and hatches as FillHatch
# structs.

_BG_STYLES = ("none", "solid", "gradient", "hatch", "bitmap")


def _describe_background(page: Any) -> dict[str, Any]:
    bg = uno_read(lambda: page.getPropertyValue("Background"), None)
    if bg is None:
        return {"style": "none", "has_background": False}
    style = fill_style_kind(uno_read(lambda: bg.getPropertyValue("FillStyle"), None))
    described: dict[str, Any] = {"style": style, "has_background": style != "none"}
    if style == "solid":
        described["color"] = uno_read(lambda: int(bg.getPropertyValue("FillColor")), 0)
    elif style == "gradient":
        grad = uno_read(lambda: bg.getPropertyValue("FillGradient"), None)
        if grad is not None:
            described["gradient"] = {
                "angle_deg": uno_read(lambda: int(grad.Angle) / 100, 0),
                "border_pct": uno_read(lambda: int(grad.Border), 0),
                "steps": uno_read(lambda: int(grad.StepCount), 0),
                "stops": [
                    {
                        "offset": uno_read(lambda s=stop: float(s.StopOffset), 0.0),
                        "color": uno_read(lambda s=stop: (int(s.StopColor.Red * 255) << 16) | (int(s.StopColor.Green * 255) << 8) | int(s.StopColor.Blue * 255), 0),
                    }
                    for stop in uno_read(lambda: list(grad.ColorStops), [])
                ],
            }
    elif style == "hatch":
        hatch = uno_read(lambda: bg.getPropertyValue("FillHatch"), None)
        if hatch is not None:
            described["hatch"] = {
                "style": str(getattr(hatch.Style, "value", hatch.Style)),
                "color": uno_read(lambda: int(hatch.Color), 0),
                "distance": uno_read(lambda: int(hatch.Distance), 0),
                "angle_deg": uno_read(lambda: int(hatch.Angle) / 100, 0),
            }
    elif style == "bitmap":
        described["bitmap_name"] = uno_read(lambda: str(bg.getPropertyValue("FillBitmapName") or ""), "")
        described["has_bitmap"] = uno_read(lambda: bg.getPropertyValue("FillBitmapURL") is not None, False)
    return described


def _rgb_stop(offset: float, color_int: int) -> Any:
    rgb = uno.createUnoStruct("com.sun.star.rendering.RGBColor")
    setattr(rgb, "Red", ((color_int >> 16) & 0xFF) / 255.0)
    setattr(rgb, "Green", ((color_int >> 8) & 0xFF) / 255.0)
    setattr(rgb, "Blue", (color_int & 0xFF) / 255.0)
    stop = uno.createUnoStruct("com.sun.star.awt.ColorStop")
    setattr(stop, "StopOffset", offset)
    setattr(stop, "StopColor", rgb)
    return stop


class GetSlideBackground(ToolBase):
    """Get a slide's background fill."""

    name: str | None = "slide_get_background"
    description: str = "Get a slide's background: style (none/solid/gradient/hatch/bitmap) plus its color, gradient stops, hatch, or bitmap name. Defaults to the active slide."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {"page": DRAW_PAGE_PROPERTY}, "required": []}
    uno_services: list[str] | None = DRAW_AND_IMPRESS
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        return {"status": "ok", "page": actual_idx, "background": _describe_background(page)}


class SetSlideBackground(_SlideMutationTool):
    """Set a slide's background fill (solid, gradient, hatch, bitmap, or none)."""

    name: str | None = "slide_set_background"
    description: str = (
        "Set a slide's background. style=solid needs `color`; style=gradient needs gradient_start_color and "
        "gradient_end_color (optional gradient_angle in degrees, gradient_border_pct, gradient_steps); "
        "style=hatch takes hatch_color, hatch_distance (1/100 mm), hatch_angle (degrees), hatch_style "
        "(single/double/triple); style=bitmap needs bitmap_path (local image file) or bitmap_url; style=none "
        "clears the custom background. Backgrounds are per-slide in Draw and Impress; apply_to_all=true sets every slide."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "style": {"type": "string", "enum": list(_BG_STYLES), "description": "Background fill style."},
            "color": color_param("Solid fill color (hex, name, or RGB integer)."),
            "gradient_start_color": color_param("Gradient start color."),
            "gradient_end_color": color_param("Gradient end color."),
            "gradient_angle": {"type": "integer", "description": "Gradient angle in degrees (default 0)."},
            "gradient_border_pct": {"type": "integer", "description": "Gradient border, percent (default 0)."},
            "gradient_steps": {"type": "integer", "description": "Gradient step count (default: LibreOffice default)."},
            "hatch_color": color_param("Hatch line color."),
            "hatch_distance": {"type": "integer", "description": "Hatch line distance in 1/100 mm (default 100)."},
            "hatch_angle": {"type": "integer", "description": "Hatch angle in degrees (default 0)."},
            "hatch_style": {"type": "string", "enum": ["single", "double", "triple"], "description": "Hatch line style (default single)."},
            "bitmap_path": {"type": "string", "description": "Local image file path for a bitmap background."},
            "bitmap_url": {"type": "string", "description": "file:// URL for a bitmap background (alternative to bitmap_path)."},
            "apply_to_all": {"type": "boolean", "default": False, "description": "Apply the same background to every slide."},
        },
        "required": ["style"],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        style = str(kwargs.get("style") or "").strip().lower()
        if style not in _BG_STYLES:
            return self._tool_error("style must be one of: %s." % ", ".join(_BG_STYLES), code="INVALID_PARAM")

        def _color(param: str) -> int | None:
            if kwargs.get(param) is None:
                return None
            parsed = parse_color_to_uno_int(kwargs[param])
            if parsed is None:
                raise ValueError(param)
            return parsed

        try:
            solid_color = _color("color")
            grad_start = _color("gradient_start_color")
            grad_end = _color("gradient_end_color")
            hatch_color = _color("hatch_color")
        except ValueError as exc:
            bad_param = str(exc)
            return self._tool_error("%s is not a recognizable color (hex like #FF0000, a color name, or an RGB integer)." % bad_param, code="INVALID_PARAM")
        if style == "solid" and solid_color is None:
            return self._tool_error("style=solid requires color.", code="INVALID_PARAM")
        if style == "gradient" and (grad_start is None or grad_end is None):
            return self._tool_error("style=gradient requires gradient_start_color and gradient_end_color.", code="INVALID_PARAM")
        if style == "hatch" and hatch_color is None:
            return self._tool_error("style=hatch requires hatch_color.", code="INVALID_PARAM")
        bitmap_url = str(kwargs.get("bitmap_url") or "")
        if kwargs.get("bitmap_path"):
            bitmap_url = "file://" + pathname2url(str(kwargs["bitmap_path"]))
        if style == "bitmap" and not bitmap_url:
            return self._tool_error("style=bitmap requires bitmap_path or bitmap_url.", code="INVALID_PARAM")
        if kwargs.get("hatch_style") is not None and str(kwargs["hatch_style"]).strip().lower() not in ("single", "double", "triple"):
            return self._tool_error("hatch_style must be one of: single, double, triple.", code="INVALID_PARAM")

        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        pages = bridge.get_pages()
        targets = [pages.getByIndex(i) for i in range(pages.getCount())] if kwargs.get("apply_to_all") else [page]
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Set page background"):
                for target in targets:
                    bg = ctx.doc.createInstance("com.sun.star.drawing.Background")
                    if bg is None:
                        return self._tool_error("Could not create a Background object.", code="BACKGROUND_CREATE_FAILED")
                    bg.setPropertyValue("FillStyle", uno.Enum("com.sun.star.drawing.FillStyle", style.upper()))
                    if style == "solid":
                        bg.setPropertyValue("FillColor", solid_color)
                    elif style == "gradient":
                        assert grad_start is not None and grad_end is not None
                        grad = bg.getPropertyValue("FillGradient")
                        setattr(grad, "ColorStops", (_rgb_stop(0.0, grad_start), _rgb_stop(1.0, grad_end)))
                        if kwargs.get("gradient_angle") is not None:
                            grad.Angle = int(kwargs["gradient_angle"]) * 100
                        if kwargs.get("gradient_border_pct") is not None:
                            grad.Border = int(kwargs["gradient_border_pct"])
                        if kwargs.get("gradient_steps") is not None:
                            grad.StepCount = int(kwargs["gradient_steps"])
                        bg.setPropertyValue("FillGradient", grad)
                    elif style == "hatch":
                        hatch = bg.getPropertyValue("FillHatch")
                        hatch.Color = hatch_color
                        hatch.Distance = int(kwargs.get("hatch_distance", 100))
                        hatch.Angle = int(kwargs.get("hatch_angle", 0)) * 100
                        hatch_style = str(kwargs.get("hatch_style") or "single").strip().upper()
                        hatch.Style = uno.Enum("com.sun.star.drawing.HatchStyle", hatch_style)
                        bg.setPropertyValue("FillHatch", hatch)
                    elif style == "bitmap":
                        bg.setPropertyValue("FillBitmapURL", bitmap_url)
                    target.setPropertyValue("Background", bg)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not set the page background: %s" % exc, code="BACKGROUND_SET_FAILED")
        return {"status": "ok", "message": "Background updated", "page": actual_idx, "pages_changed": len(targets), "background": _describe_background(page)}


# --- Handout master (XHandoutMasterSupplier) ----------------------------------
# doc.getHandoutMasterPage() returns the single handout master DrawPage
# (not a container of pages): it carries the HandoutShape placeholders plus
# header/date/footer/page-number shapes, and is edited like any draw page
# (add/move/remove shapes, page setup) without touching the deck's slides.

_HANDOUT_SHAPE_KINDS = {"rectangle": "RectangleShape", "ellipse": "EllipseShape", "text": "TextShape"}


def _handout_page(doc: Any) -> Any | None:
    if not hasattr(doc, "getHandoutMasterPage"):
        return None
    return uno_read(lambda: doc.getHandoutMasterPage(), None)


def _handout_shape_entry(index: int, shape: Any) -> dict[str, Any]:
    shape_type = uno_read(lambda: str(shape.getShapeType()), "")
    entry: dict[str, Any] = {
        "index": index,
        "type": shape_type.rsplit(".", 1)[-1],
        "name": uno_read(lambda: str(shape.getPropertyValue("Name") or ""), ""),
    }
    position = uno_read(lambda: shape.getPosition(), None)
    if position is not None:
        entry["position"] = [int(position.X), int(position.Y)]
    size = uno_read(lambda: shape.getSize(), None)
    if size is not None:
        entry["size"] = [int(size.Width), int(size.Height)]
    text = uno_read(lambda: str(shape.String or ""), "")
    if text:
        entry["text"] = text[:80]
    return entry


class HandoutMasterGet(ToolBase):
    """Describe the handout master page and its shapes."""

    name: str | None = "handout_master_get"
    description: str = "Get the handout master page: name, paper size and margins (1/100 mm), and its shapes (index, type such as HandoutShape/HeaderShape, name, position, size, text)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page = _handout_page(ctx.doc)
        if page is None:
            return self._tool_error("This document does not expose a handout master page (Impress only).")
        box = page_box(ctx.doc, page)
        shapes = [_handout_shape_entry(i, page.getByIndex(i)) for i in range(uno_read(lambda: int(page.getCount()), 0))]
        result: dict[str, Any] = {"status": "ok", "name": uno_read(lambda: str(page.getPropertyValue("Name") or ""), "") or uno_read(lambda: str(page.Name or ""), ""), "shapes": shapes}
        if box is not None:
            result.update(box)
        return result


class HandoutMasterSetSetup(_SlideMutationTool):
    """Set the handout master page's paper size and/or margins."""

    name: str | None = "handout_master_set_setup"
    description: str = "Set the handout master page's paper width/height and border margins (all 1/100 mm); omitted fields keep current values. Same validation as slide_set_page_setup."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "width": {"type": "integer", "description": "Paper width in 1/100 mm."},
            "height": {"type": "integer", "description": "Paper height in 1/100 mm."},
            "border_left": {"type": "integer", "description": "Left margin in 1/100 mm."},
            "border_right": {"type": "integer", "description": "Right margin in 1/100 mm."},
            "border_top": {"type": "integer", "description": "Top margin in 1/100 mm."},
            "border_bottom": {"type": "integer", "description": "Bottom margin in 1/100 mm."},
        },
        "required": [],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page = _handout_page(ctx.doc)
        if page is None:
            return self._tool_error("This document does not expose a handout master page (Impress only).")
        changes, problem = _setup_changes(kwargs)
        if problem is not None:
            return self._tool_error(problem, code="INVALID_PARAM")
        box = page_box(ctx.doc, page)
        if box is None:
            return self._tool_error("Could not read the handout master page setup.")
        effective: dict[str, int] = {
            "Width": int(box["paper"]["width"]),
            "Height": int(box["paper"]["height"]),
            "BorderLeft": int(box["margins"]["left"]),
            "BorderRight": int(box["margins"]["right"]),
            "BorderTop": int(box["margins"]["top"]),
            "BorderBottom": int(box["margins"]["bottom"]),
        }
        effective.update(changes)
        problem = _setup_problem(effective)
        if problem is not None:
            return self._tool_error(problem, code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Set handout master setup"):
                for prop, value in changes.items():
                    page.setPropertyValue(prop, value)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not set the handout master page setup: %s" % exc)
        readback = page_box(ctx.doc, page)
        result: dict[str, Any] = {"status": "ok", "message": "Handout master setup updated"}
        if readback is not None:
            result.update(readback)
        return result


class HandoutMasterAddShape(_SlideMutationTool):
    """Add a rectangle, ellipse, or text shape to the handout master page."""

    name: str | None = "handout_master_add_shape"
    description: str = "Add a rectangle, ellipse, or text shape to the handout master page at x/y/width/height (1/100 mm), optionally named and with text. Returns the new shape's index."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": list(_HANDOUT_SHAPE_KINDS)},
            "x": {"type": "integer", "description": "Left position in 1/100 mm."},
            "y": {"type": "integer", "description": "Top position in 1/100 mm."},
            "width": {"type": "integer", "description": "Width in 1/100 mm (positive)."},
            "height": {"type": "integer", "description": "Height in 1/100 mm (positive)."},
            "name": {"type": "string", "description": "Shape name (unique on the handout page)."},
            "text": {"type": "string", "description": "Initial text content."},
        },
        "required": ["kind", "x", "y", "width", "height"],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        kind = str(kwargs.get("kind") or "").strip().lower()
        service_tail = _HANDOUT_SHAPE_KINDS.get(kind)
        if service_tail is None:
            return self._tool_error("kind must be one of: %s." % ", ".join(_HANDOUT_SHAPE_KINDS), code="INVALID_PARAM")
        page = _handout_page(ctx.doc)
        if page is None:
            return self._tool_error("This document does not expose a handout master page (Impress only).")
        try:
            x, y, width, height = int(kwargs["x"]), int(kwargs["y"]), int(kwargs["width"]), int(kwargs["height"])
        except (TypeError, ValueError):
            return self._tool_error("x, y, width, and height must be integers (1/100 mm).", code="INVALID_PARAM")
        if width <= 0 or height <= 0:
            return self._tool_error("width and height must be positive (1/100 mm).", code="INVALID_PARAM")
        name = str(kwargs.get("name") or "").strip()
        if name and name in page_shape_names(page):
            return self._tool_error("A shape named %r already exists on the handout master page; choose another name." % name, code="INVALID_PARAM")
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Add handout shape"):
                shape = ctx.doc.createInstance(f"com.sun.star.drawing.{service_tail}")
                if shape is None:
                    return self._tool_error("Could not create a %s shape." % kind)
                shape.setPosition(Point(x, y))
                shape.setSize(Size(width, height))
                page.add(shape)
                if name:
                    shape.setPropertyValue("Name", name)
                if kwargs.get("text"):
                    shape.String = str(kwargs["text"])
                index = page.getCount() - 1
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not add the shape to the handout master page: %s" % exc)
        return {"status": "ok", "index": index, "shape": _handout_shape_entry(index, shape)}


class HandoutMasterMoveShape(_SlideMutationTool):
    """Move and/or resize one shape on the handout master page by index."""

    name: str | None = "handout_master_move_shape"
    description: str = "Move and/or resize the handout master shape at `index` (see handout_master_get). Omitted x/y/width/height keep current values; width/height must be positive."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "index": {"type": "integer", "description": "0-based shape index on the handout master page."},
            "x": {"type": "integer", "description": "New left position in 1/100 mm."},
            "y": {"type": "integer", "description": "New top position in 1/100 mm."},
            "width": {"type": "integer", "description": "New width in 1/100 mm (positive)."},
            "height": {"type": "integer", "description": "New height in 1/100 mm (positive)."},
        },
        "required": ["index"],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page = _handout_page(ctx.doc)
        if page is None:
            return self._tool_error("This document does not expose a handout master page (Impress only).")
        index = int(kwargs["index"])
        count = uno_read(lambda: int(page.getCount()), 0)
        if not 0 <= index < count:
            return self._tool_error("Index %d is out of range; the handout master page has %d shape(s)." % (index, count), code="INVALID_PARAM")
        if kwargs.get("width") is not None and int(kwargs["width"]) <= 0:
            return self._tool_error("width must be positive (1/100 mm).", code="INVALID_PARAM")
        if kwargs.get("height") is not None and int(kwargs["height"]) <= 0:
            return self._tool_error("height must be positive (1/100 mm).", code="INVALID_PARAM")
        if all(kwargs.get(p) is None for p in ("x", "y", "width", "height")):
            return self._tool_error("Nothing to change: pass at least one of x, y, width, height.", code="INVALID_PARAM")
        shape = page.getByIndex(index)
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Move handout shape"):
                if kwargs.get("x") is not None or kwargs.get("y") is not None:
                    current = shape.getPosition()
                    shape.setPosition(Point(int(kwargs["x"]) if kwargs.get("x") is not None else int(current.X), int(kwargs["y"]) if kwargs.get("y") is not None else int(current.Y)))
                if kwargs.get("width") is not None or kwargs.get("height") is not None:
                    current_size = shape.getSize()
                    shape.setSize(Size(int(kwargs["width"]) if kwargs.get("width") is not None else int(current_size.Width), int(kwargs["height"]) if kwargs.get("height") is not None else int(current_size.Height)))
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not move the handout master shape: %s" % exc)
        return {"status": "ok", "shape": _handout_shape_entry(index, shape)}


class HandoutMasterRemoveShape(_SlideMutationTool):
    """Remove one shape from the handout master page by index."""

    name: str | None = "handout_master_remove_shape"
    description: str = "Remove the handout master shape at `index` (see handout_master_get). LibreOffice may refuse removing built-in placeholders."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {"index": {"type": "integer", "description": "0-based shape index on the handout master page."}},
        "required": ["index"],
    }
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        page = _handout_page(ctx.doc)
        if page is None:
            return self._tool_error("This document does not expose a handout master page (Impress only).")
        index = int(kwargs["index"])
        count = uno_read(lambda: int(page.getCount()), 0)
        if not 0 <= index < count:
            return self._tool_error("Index %d is out of range; the handout master page has %d shape(s)." % (index, count), code="INVALID_PARAM")
        shape = page.getByIndex(index)
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Remove handout shape"):
                page.remove(shape)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not remove the handout master shape: %s" % exc)
        return {"status": "ok", "removed_index": index, "shape_count": uno_read(lambda: int(page.getCount()), 0)}


class SetSlideVisible(_SlideMutationTool):
    """Hide or show a slide (Impress DrawPage.Visible)."""

    name: str | None = "slide_set_visible"
    description: str = "Hide or show a slide (visible=false hides it from the show and the slide pane normal view). Defaults to the active slide. Impress only: Draw pages have no Visible property."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "page": DRAW_PAGE_PROPERTY,
            "visible": {"type": "boolean", "description": "true shows the slide, false hides it."},
        },
        "required": ["visible"],
    }
    uno_services: list[str] | None = [IMPRESS_DOCUMENT_SERVICE]
    tier: str = "core"

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        bridge = DrawBridge(ctx.doc)
        page, actual_idx = bridge.resolve_page(kwargs.get("page"), active_page_index=ctx.active_page_index)
        visible = bool(kwargs["visible"])
        try:
            with WriterCompoundUndo(ctx.doc, "OfficeAgent: Set slide visibility"):
                page.setPropertyValue("Visible", visible)
        except Exception as exc:
            reraise_if_disposed(exc)
            return self._tool_error("Could not set the slide visibility: %s" % exc)
        stored = uno_read(lambda: page.getPropertyValue("Visible"), None)
        return {"status": "ok", "page": actual_idx, "visible": stored if type(stored) is bool else visible, "name": str(page.Name or "")}
