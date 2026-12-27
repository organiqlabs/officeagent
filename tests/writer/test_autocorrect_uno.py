# WriterAgent - autocorrect_apply against a live Writer document.
from __future__ import annotations

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


@native_test
@with_native_doc("writer", reuse=False)
def test_autocorrect_apply_fixes_selected_text(ctx, doc):
    from plugin.writer.autocorrect import apply_autocorrect

    text = doc.getText()
    cursor = text.createTextCursor()
    text.insertString(cursor, "teh cat sat. teh dog ran.", False)
    ctrl = doc.getCurrentController()

    rng = text.createTextCursor()
    rng.gotoStart(False)
    rng.gotoEnd(True)
    result = apply_autocorrect(ctx, doc, ctrl, rng)
    assert result["after"] == "the cat sat. the dog ran."
    assert result["replacements"] == 2
    assert text.getString() == "the cat sat. the dog ran."


@native_test
@with_native_doc("writer", reuse=False)
def test_autocorrect_apply_collapsed_caret_uses_paragraph(ctx, doc):
    from plugin.writer.autocorrect import apply_autocorrect

    text = doc.getText()
    cursor = text.createTextCursor()
    text.insertString(cursor, "abotu the teh thing", False)
    ctrl = doc.getCurrentController()

    caret = text.createTextCursor()
    caret.gotoStart(False)
    result = apply_autocorrect(ctx, doc, ctrl, caret)
    assert result["after"] == "about the the thing"
    assert text.getString() == "about the the thing"
