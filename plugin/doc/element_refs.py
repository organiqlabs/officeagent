# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Document elements the sidebar element selector can insert into the Ask box.

Pure enumeration over a live document model (main thread): headings,
bookmarks, and tables for Writer; sheets and named ranges for Calc; pages
for Draw/Impress. Each element becomes a short bracket reference such as
``[bookmark: foo]`` that the chat model can follow up with its tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plugin.doc.text_helpers import iter_elements
from plugin.framework.errors import uno_read


@dataclass(frozen=True)
class ElementRef:
    """One selectable document element: bracket kind, lookup key, and picker label."""

    kind: str
    key: str
    label: str


def _names(container: Any) -> list[str]:
    names = uno_read(lambda: list(container.getElementNames()), [])
    return [str(n) for n in names if str(n)]


def _writer_title_and_body_refs(doc: Any, heading_texts: set[str]) -> list[ElementRef]:
    """Title/Subtitle headings and body-text paragraphs from the body text walk.

    ``document_headings`` only sees ``OutlineLevel > 0`` paragraphs, which
    misses Title/Subtitle (level 0 in stock styles). Body paragraphs are the
    styles actually named for body copy (“Text body” in current LibreOffice,
    “Body Text” in Word-imported documents), matched case-insensitively.
    """
    from plugin.doc.text_helpers import TrackedDeletions, get_string_without_tracked_deletions, iter_xtext_paragraphs

    text_obj = uno_read(lambda: doc.getText(), None)
    if text_obj is None:
        return []
    deletions = TrackedDeletions(doc)
    refs: list[ElementRef] = []
    for para, state in iter_xtext_paragraphs(text_obj, deletions.state_at(text_obj)):
        style = uno_read(lambda: str(para.getPropertyValue("ParaStyleName") or ""), "")
        folded = style.casefold()
        if folded not in ("title", "subtitle", "body text", "text body"):
            continue
        ptext = uno_read(lambda: get_string_without_tracked_deletions(para, state), "").strip()
        if not ptext:
            continue
        if folded == "title":
            if ptext not in heading_texts:
                refs.append(ElementRef("heading", ptext, f"Heading 1: {ptext}"))
        elif folded == "subtitle":
            if ptext not in heading_texts:
                refs.append(ElementRef("heading", ptext, f"Heading 2: {ptext}"))
        else:
            key = _ref_text_key(ptext, 80)
            refs.append(ElementRef("body", key, f"Body text: {ptext[:80]}"))
    return refs


def list_document_elements(doc: Any, doc_type: str) -> list[ElementRef]:
    """Selectable elements of *doc* for its lowercase type label, in picker order."""
    if doc is None:
        return []
    if doc_type == "writer":
        refs: list[ElementRef] = []
        from plugin.writer.heading_links import document_headings

        for level, text in uno_read(lambda: document_headings(doc), []):
            refs.append(ElementRef("heading", text, f"Heading {min(level, 6)}: {text}"))
        refs.extend(_writer_title_and_body_refs(doc, {r.key for r in refs}))
        bookmarks = uno_read(lambda: doc.getBookmarks(), None)
        if bookmarks is not None:
            for name in _names(bookmarks):
                if not name.startswith("_WriterAgent"):
                    refs.append(ElementRef("bookmark", name, f"Bookmark: {name}"))
        tables = uno_read(lambda: doc.getTextTables(), None)
        if tables is not None:
            for name in _names(tables):
                refs.append(ElementRef("table", name, f"Table: {name}"))
        return refs
    if doc_type == "calc":
        refs = []
        sheets = uno_read(lambda: doc.getSheets(), None)
        if sheets is not None:
            for name in _names(sheets):
                refs.append(ElementRef("sheet", name, f"Sheet: {name}"))
        named = uno_read(lambda: doc.getNamedRanges(), None)
        if named is not None:
            for name in _names(named):
                refs.append(ElementRef("named-range", name, f"Named range: {name}"))
        return refs
    if doc_type in ("draw", "impress"):
        pages = uno_read(lambda: doc.getDrawPages(), None)
        count = uno_read(lambda: pages.getCount(), 0) if pages is not None else 0
        return [ElementRef("page", str(i + 1), f"Page {i + 1}") for i in range(count if isinstance(count, int) and count > 0 else 0)]
    return []


def format_element_refs(refs: list[ElementRef]) -> str:
    """Bracket references joined for appending to the Ask box text."""
    return " ".join(f"[{r.kind}: {r.key}]" for r in refs)


def _right_of(cursor_a: Any, cursor_b: Any) -> bool | None:
    """True when cursor_a sits right of cursor_b (XTextCursor.compareRight); None on failure."""
    return uno_read(lambda: bool(cursor_a.compareRight(cursor_b)), None)


def _bookmark_at(doc: Any, rng: Any) -> str | None:
    """First visible bookmark whose anchor contains range *rng*, else None."""
    bookmarks = uno_read(lambda: doc.getBookmarks(), None)
    if rng is None:
        return None
    text_obj = uno_read(lambda: rng.getText(), None)
    if bookmarks is None or text_obj is None:
        return None

    def _cursor(pos: Any) -> Any:
        return uno_read(lambda: text_obj.createTextCursorByRange(pos), None)

    s_start = _cursor(uno_read(lambda: rng.getStart(), None))
    s_end = _cursor(uno_read(lambda: rng.getEnd(), None))
    if s_start is None or s_end is None:
        return None
    for name in _names(bookmarks):
        if name.startswith("_WriterAgent"):
            continue
        anchor = uno_read(lambda: bookmarks.getByName(name).getAnchor(), None)
        if anchor is None:
            continue
        a_start = _cursor(uno_read(lambda: anchor.getStart(), None))
        a_end = _cursor(uno_read(lambda: anchor.getEnd(), None))
        if a_start is None or a_end is None:
            continue
        # Contained: anchor start is not right of selection start, and
        # selection end is not right of anchor end.
        if _right_of(a_start, s_start) is False and _right_of(s_end, a_end) is False:
            return name
    return None


def _ref_text_key(text: str, limit: int) -> str:
    """Ask-box key for picked text: a pasted-lines slug for long multi-line text."""
    if "\n" in text and len(text) > 80:
        return f"[Pasted ~{text.count(chr(10)) + 1} Lines]"
    return text[:limit]


def _writer_selection_refs(doc: Any, controller: Any) -> list[ElementRef]:
    cursor = uno_read(lambda: controller.getViewCursor(), None)
    if cursor is None:
        return []
    text = uno_read(lambda: str(cursor.getString() or ""), "").strip()
    level = uno_read(lambda: int(cursor.getPropertyValue("OutlineLevel") or 0), 0)
    if level == 0:
        # Title/Subtitle carry OutlineLevel 0 in stock styles but are headings.
        style = uno_read(lambda: str(cursor.getPropertyValue("ParaStyleName") or ""), "").casefold()
        if style == "title":
            level = 1
        elif style == "subtitle":
            level = 2
    if level > 0 and text:
        return [ElementRef("heading", text[:80], f"Heading {min(level, 6)}: {text[:80]}")]
    if level > 0:
        # Bare caret in a heading: read the paragraph, then restore the selection.
        para = _paragraph_text_at_cursor(cursor, controller)
        if para:
            return [ElementRef("heading", para[:80], f"Heading {min(level, 6)}: {para[:80]}")]
        return []
    selection = uno_read(lambda: controller.getSelection(), None)
    bookmark = _bookmark_at(doc, selection if selection is not None else cursor)
    if bookmark:
        return [ElementRef("bookmark", bookmark, f"Bookmark: {bookmark}")]
    if text:
        key = _ref_text_key(text, 60)
        return [ElementRef("text", key, f"Selected text: {key}")]
    # Bare caret in normal text: pick the clicked paragraph.
    para = _paragraph_text_at_cursor(cursor, controller)
    if para:
        key = _ref_text_key(para, 80)
        return [ElementRef("para", key, f"Paragraph: {key}")]
    return []


def _paragraph_text_at_cursor(cursor: Any, controller: Any) -> str:
    """Full paragraph text at a collapsed cursor, restoring the prior selection."""
    saved = uno_read(lambda: controller.getSelection(), None)

    def _para_text() -> str:
        if not cursor.gotoStartOfParagraph(False):
            return ""
        cursor.gotoEndOfParagraph(True)
        return str(cursor.getString() or "").strip()

    para = uno_read(_para_text, "")
    if saved is not None:
        uno_read(lambda: controller.select(saved), None)
    return para


def _calc_selection_refs(doc: Any, controller: Any) -> list[ElementRef]:
    from plugin.calc.address_utils import format_range_address

    selection = uno_read(lambda: controller.getSelection(), None)
    if selection is None:
        return []
    addrs: list[Any] = []
    enum = uno_read(lambda: selection.createEnumeration(), None)
    if enum is not None:
        for rng in iter_elements(enum):
            addr = uno_read(lambda: rng.getRangeAddress(), None)
            if addr is not None:
                addrs.append(addr)
    if not addrs:
        addr = uno_read(lambda: selection.getRangeAddress(), None)
        if addr is not None:
            addrs.append(addr)
    refs: list[ElementRef] = []
    sheets = uno_read(lambda: doc.getSheets(), None)
    for addr in addrs:
        sheet_idx = uno_read(lambda: int(addr.Sheet), -1)
        sheet_name = uno_read(lambda: sheets.getByIndex(sheet_idx).getName(), "") if sheets is not None and sheet_idx >= 0 else ""
        a1 = uno_read(lambda: format_range_address(addr, collapse_single=True), "")
        qualified = f"{sheet_name}!{a1}" if sheet_name and a1 else a1
        if qualified:
            refs.append(ElementRef("range", qualified, f"Range {qualified}"))
    return refs


def _draw_selection_refs(controller: Any) -> list[ElementRef]:
    selection = uno_read(lambda: controller.getSelection(), None)
    if selection is None:
        return []
    count = uno_read(lambda: selection.getCount(), None)
    shapes: list[Any] = [uno_read(lambda i=i: selection.getByIndex(i), None) for i in range(count)] if isinstance(count, int) and count > 0 else [selection]
    refs: list[ElementRef] = []
    for shape in shapes:
        if shape is None:
            continue
        name = uno_read(lambda: str(shape.getName() or "").strip(), "")
        if name:
            refs.append(ElementRef("shape", name, f"Shape: {name}"))
    return refs


def quote_selection(text: str) -> str:
    """Selection text as a Markdown quote block for the Ask box."""
    return "\n".join(f"> {line}" if line else ">" for line in text.rstrip("\n").split("\n"))


def selected_text(doc: Any, controller: Any) -> str:
    """Currently selected Writer text (stripped), or "" when nothing is selected."""
    if doc is None or controller is None:
        return ""
    cursor = uno_read(lambda: controller.getViewCursor(), None)
    if cursor is not None:
        return uno_read(lambda: str(cursor.getString() or ""), "").strip()
    selection = uno_read(lambda: controller.getSelection(), None)
    if selection is None:
        return ""
    return uno_read(lambda: str(selection.getString() or ""), "").strip()


def refs_for_selection(doc: Any, doc_type: str, controller: Any) -> list[ElementRef]:
    """Element references for the controller's current selection (pick mode)."""
    if doc is None or controller is None:
        return []
    if doc_type == "writer":
        return _writer_selection_refs(doc, controller)
    if doc_type == "calc":
        return _calc_selection_refs(doc, controller)
    if doc_type in ("draw", "impress"):
        return _draw_selection_refs(controller)
    return []
