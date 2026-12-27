# WriterAgent - tests for plugin.doc.element_refs against a live Writer document.
from __future__ import annotations

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


@native_test
@with_native_doc("writer")
def test_element_enumeration_covers_title_headings_and_body(ctx, doc):
    """Title (OutlineLevel 0), Heading 1/2, and Text body paragraphs are all listed."""
    from plugin.doc.element_refs import list_document_elements
    from plugin.doc.text_helpers import TrackedDeletions, iter_xtext_paragraphs

    lines = [
        ("Title", "My Title"),
        ("Heading 1", "Chapter One"),
        ("Heading 2", "Section Two"),
        ("Text body", "Body text paragraph one."),
    ]
    text = doc.getText()
    cursor = text.createTextCursor()
    for _style, content in lines:
        text.insertString(cursor, content, False)
        text.insertControlCharacter(cursor, 0, False)
        cursor.gotoEnd(False)

    styles = doc.getStyleFamilies().getByName("ParagraphStyles")
    deletions = TrackedDeletions(doc)
    paras = [para for para, _state in iter_xtext_paragraphs(text, deletions.state_at(text))]
    for para, (style_name, _content) in zip(paras, lines, strict=False):
        if styles.hasByName(style_name):
            para.setPropertyValue("ParaStyleName", style_name)

    keys = {(r.kind, r.key) for r in list_document_elements(doc, "writer")}
    assert ("heading", "My Title") in keys
    assert ("heading", "Chapter One") in keys
    assert ("heading", "Section Two") in keys
    assert ("body", "Body text paragraph one.") in keys
