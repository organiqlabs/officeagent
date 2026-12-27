# WriterAgent tests for plugin.doc.element_refs
from __future__ import annotations

from unittest.mock import MagicMock, patch
from typing import Any

from plugin.doc.element_refs import ElementRef, format_element_refs, list_document_elements


def _container(names):
    container = MagicMock()
    container.getElementNames.return_value = names
    return container


def test_writer_elements_headings_bookmarks_tables():
    doc = MagicMock()
    doc.getText.side_effect = RuntimeError("no text walk in this test")
    doc.getBookmarks.return_value = _container(["bm1", "_WriterAgentInternal", "bm2"])
    doc.getTextTables.return_value = _container(["Table1"])
    with patch("plugin.writer.heading_links.document_headings", return_value=[(1, "Chapter 1"), (2, "Section A")]):
        refs = list_document_elements(doc, "writer")
    assert refs == [ElementRef("heading", "Chapter 1", "Heading 1: Chapter 1"), ElementRef("heading", "Section A", "Heading 2: Section A"), ElementRef("bookmark", "bm1", "Bookmark: bm1"), ElementRef("bookmark", "bm2", "Bookmark: bm2"), ElementRef("table", "Table1", "Table: Table1")]
    assert format_element_refs(refs[:2]) == "[heading: Chapter 1] [heading: Section A]"


def test_calc_elements_sheets_and_named_ranges():
    doc = MagicMock()
    doc.getSheets.return_value = _container(["Data", "Calc"])
    doc.getNamedRanges.return_value = _container(["Totals"])
    assert list_document_elements(doc, "calc") == [ElementRef("sheet", "Data", "Sheet: Data"), ElementRef("sheet", "Calc", "Sheet: Calc"), ElementRef("named-range", "Totals", "Named range: Totals")]


def test_draw_elements_are_pages():
    doc = MagicMock()
    doc.getDrawPages.return_value.getCount.return_value = 3
    assert list_document_elements(doc, "draw") == [ElementRef("page", "1", "Page 1"), ElementRef("page", "2", "Page 2"), ElementRef("page", "3", "Page 3")]


def test_unknown_type_and_missing_doc_have_no_elements():
    assert list_document_elements(MagicMock(), "math") == []
    assert list_document_elements(None, "writer") == []
    assert format_element_refs([]) == ""


def test_writer_doc_without_bookmark_or_table_containers():
    doc = MagicMock()
    doc.getText.side_effect = RuntimeError("no text walk in this test")
    doc.getBookmarks.return_value = None
    doc.getTextTables.return_value = None
    with patch("plugin.writer.heading_links.document_headings", return_value=[]):
        assert list_document_elements(doc, "writer") == []


def test_writer_title_subtitle_and_body_text_refs():
    from types import SimpleNamespace

    def _para(style: str, text: str) -> Any:
        return SimpleNamespace(
            _text=text,
            getPropertyValue=lambda name, s=style: s if name == "ParaStyleName" else 0,
        )

    paras = [
        ( _para("Title", "My Title"), object()),
        ( _para("Subtitle", "My Subtitle"), object()),
        ( _para("Heading 1", "Chapter One"), object()),
        ( _para("Text body", "Body paragraph one."), object()),
        ( _para("Body Text", "Body paragraph two."), object()),
        ( _para("Standard", "Plain paragraph."), object()),
    ]
    doc = MagicMock()
    fake_deletions = MagicMock()
    fake_deletions.state_at.return_value = object()
    with (
        patch("plugin.doc.text_helpers.TrackedDeletions", return_value=fake_deletions),
        patch("plugin.doc.text_helpers.iter_xtext_paragraphs", return_value=iter(paras)),
        patch("plugin.doc.text_helpers.get_string_without_tracked_deletions", side_effect=lambda para, _state: para._text),
        patch("plugin.writer.heading_links.document_headings", return_value=[(1, "Chapter One")]),
    ):
        doc.getBookmarks.return_value = _container([])
        doc.getTextTables.return_value = _container([])
        refs = list_document_elements(doc, "writer")
    assert refs == [
        ElementRef("heading", "Chapter One", "Heading 1: Chapter One"),
        ElementRef("heading", "My Title", "Heading 1: My Title"),
        ElementRef("heading", "My Subtitle", "Heading 2: My Subtitle"),
        ElementRef("body", "Body paragraph one.", "Body text: Body paragraph one."),
        ElementRef("body", "Body paragraph two.", "Body text: Body paragraph two."),
    ]


class _FakeCursor:
    """Position cursor for Writer selection resolution (compareRight semantics)."""

    def __init__(self, pos: int, text: str = "", level: int = 0, para: str = "Chapter 1", style: str = "") -> None:
        self.pos = pos
        self._text = text
        self._level = level
        self._para = para
        self._style = style

    def getString(self) -> str:
        return self._text

    def getPropertyValue(self, name: str) -> Any:
        if name == "OutlineLevel":
            return self._level
        if name == "ParaStyleName":
            return self._style
        return 0

    def compareRight(self, other: "_FakeCursor") -> bool:
        return self.pos > other.pos

    def gotoStartOfParagraph(self, _expand: bool) -> bool:
        self._text = self._para
        return True

    def gotoEndOfParagraph(self, _expand: bool) -> bool:
        return True


class _FakeRange:
    def __init__(self, start: int, end: int, text_obj: object) -> None:
        self._start = start
        self._end = end
        self._text_obj = text_obj

    def getStart(self) -> int:
        return self._start

    def getEnd(self) -> int:
        return self._end

    def getText(self) -> object:
        return self._text_obj


def test_writer_selection_heading_text():
    from plugin.doc.element_refs import refs_for_selection

    cursor = _FakeCursor(5, text="Chapter 1", level=1)
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    assert refs_for_selection(MagicMock(), "writer", controller) == [ElementRef("heading", "Chapter 1", "Heading 1: Chapter 1")]


def test_writer_selection_caret_in_heading_reads_paragraph_and_restores():
    from plugin.doc.element_refs import refs_for_selection

    cursor = _FakeCursor(5, text="", level=2)
    saved = object()
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    controller.getSelection.return_value = saved
    refs = refs_for_selection(MagicMock(), "writer", controller)
    assert refs == [ElementRef("heading", "Chapter 1", "Heading 2: Chapter 1")]
    controller.select.assert_called_once_with(saved)


def test_writer_selection_bookmark_and_plain_text():
    from plugin.doc.element_refs import refs_for_selection

    text_obj = MagicMock()
    text_obj.createTextCursorByRange.side_effect = lambda pos: _FakeCursor(pos)

    def _bm_range(start: int, end: int) -> _FakeRange:
        return _FakeRange(start, end, text_obj)

    bookmarks = _container(["bm1"])
    bookmarks.getByName.return_value.getAnchor.return_value = _bm_range(0, 10)
    doc = MagicMock()
    doc.getBookmarks.return_value = bookmarks
    doc.getText.return_value = text_obj
    cursor = _FakeCursor(3, text="hello", level=0)
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    controller.getSelection.return_value = _bm_range(2, 5)
    assert refs_for_selection(doc, "writer", controller) == [ElementRef("bookmark", "bm1", "Bookmark: bm1")]

    doc.getBookmarks.return_value = _container([])
    assert refs_for_selection(doc, "writer", controller) == [ElementRef("text", "hello", "Selected text: hello")]


def test_writer_selection_title_counts_as_heading():
    from plugin.doc.element_refs import refs_for_selection

    cursor = _FakeCursor(3, text="My Title", level=0, style="Title")
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    assert refs_for_selection(MagicMock(), "writer", controller) == [ElementRef("heading", "My Title", "Heading 1: My Title")]


def test_writer_selection_caret_in_normal_paragraph_refs_paragraph():
    from plugin.doc.element_refs import refs_for_selection

    cursor = _FakeCursor(3, text="", level=0, para="Normal body paragraph.")
    saved = object()
    doc = MagicMock()
    doc.getBookmarks.return_value = _container([])
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    controller.getSelection.return_value = saved
    refs = refs_for_selection(doc, "writer", controller)
    assert refs == [ElementRef("para", "Normal body paragraph.", "Paragraph: Normal body paragraph.")]
    controller.select.assert_called_once_with(saved)


def test_writer_selection_long_multiline_text_slug():
    from plugin.doc.element_refs import refs_for_selection

    long_text = "\n".join(f"line {i} " + "x" * 20 for i in range(5))
    cursor = _FakeCursor(3, text=long_text, level=0)
    doc = MagicMock()
    doc.getBookmarks.return_value = _container([])
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    controller.getSelection.return_value = _FakeRange(0, 9, MagicMock())
    assert refs_for_selection(doc, "writer", controller) == [ElementRef("text", "[Pasted ~5 Lines]", "Selected text: [Pasted ~5 Lines]")]


def test_writer_selection_long_single_line_keeps_snippet():
    from plugin.doc.element_refs import refs_for_selection

    cursor = _FakeCursor(3, text="y" * 100, level=0)
    doc = MagicMock()
    doc.getBookmarks.return_value = _container([])
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    controller.getSelection.return_value = _FakeRange(0, 9, MagicMock())
    assert refs_for_selection(doc, "writer", controller) == [ElementRef("text", "y" * 60, f"Selected text: {'y' * 60}")]


def test_selected_text_and_quote_selection():
    from plugin.doc.element_refs import quote_selection, selected_text

    cursor = _FakeCursor(3, text="  hello world  ", level=0)
    controller = MagicMock()
    controller.getViewCursor.return_value = cursor
    assert selected_text(MagicMock(), controller) == "hello world"
    assert selected_text(None, controller) == ""
    assert selected_text(MagicMock(), None) == ""
    assert quote_selection("line one\n\nline two\n") == "> line one\n>\n> line two"


def test_calc_selection_single_range():
    from types import SimpleNamespace

    from plugin.doc.element_refs import refs_for_selection

    addr = SimpleNamespace(Sheet=0, StartColumn=0, StartRow=0, EndColumn=1, EndRow=2)
    selection = SimpleNamespace(getRangeAddress=lambda: addr)
    controller = MagicMock()
    controller.getSelection.return_value = selection
    doc = MagicMock()
    doc.getSheets.return_value.getByIndex.return_value.getName.return_value = "Data"
    assert refs_for_selection(doc, "calc", controller) == [ElementRef("range", "Data!A1:B3", "Range Data!A1:B3")]


def test_draw_selection_single_and_multi_shapes():
    from types import SimpleNamespace

    from plugin.doc.element_refs import refs_for_selection

    controller = MagicMock()
    controller.getSelection.return_value = SimpleNamespace(getName=lambda: "Rect 1")
    assert refs_for_selection(MagicMock(), "draw", controller) == [ElementRef("shape", "Rect 1", "Shape: Rect 1")]
    shapes = [SimpleNamespace(getName=lambda: "A"), SimpleNamespace(getName=lambda: "B")]
    controller.getSelection.return_value = SimpleNamespace(getCount=lambda: 2, getByIndex=lambda i: shapes[i])
    assert refs_for_selection(MagicMock(), "draw", controller) == [ElementRef("shape", "A", "Shape: A"), ElementRef("shape", "B", "Shape: B")]
