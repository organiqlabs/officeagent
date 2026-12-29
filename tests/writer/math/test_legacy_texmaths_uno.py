# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests for legacy TexMaths/OOoLatex graphic detection in Writer."""

from __future__ import annotations

from typing import Any

from com.sun.star.text.TextContentAnchorType import AS_CHARACTER

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from plugin.writer.math.legacy_texmaths import iter_legacy_tex_graphics


def _insert_graphic(doc: Any, cursor: Any, text: Any, prefix: str, *, title: str = "", description: str = "") -> Any:
    text.insertString(cursor, prefix, False)
    graphic = doc.createInstance("com.sun.star.text.TextGraphicObject")
    graphic.AnchorType = AS_CHARACTER
    if title:
        graphic.Title = title
    if description:
        graphic.Description = description
    text.insertTextContent(cursor, graphic, False)
    return graphic


@native_test
@with_native_doc("writer")
def test_detects_texmaths_title_description_graphic(ctx: Any, doc: Any) -> None:
    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)
    _insert_graphic(doc, cur, text, "before ", title="TexMaths", description=r"12§display§\dfrac{1}{2}§svg§600§FALSE§")
    text.insertString(cur, " after", False)

    hits = iter_legacy_tex_graphics(doc)
    assert len(hits) == 1, hits
    assert hits[0].tex.latex == r"\dfrac{1}{2}"
    assert hits[0].tex.display_block
    assert hits[0].tex.source == "texmaths"
    assert hits[0].name


@native_test
@with_native_doc("writer")
def test_plain_graphics_are_not_legacy_equations(ctx: Any, doc: Any) -> None:
    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)
    _insert_graphic(doc, cur, text, "photo ", title="Holiday", description="a holiday photo")
    _insert_graphic(doc, cur, text, " untitled ")
    assert iter_legacy_tex_graphics(doc) == []


@native_test
@with_native_doc("writer")
def test_legacy_hits_follow_document_order(ctx: Any, doc: Any) -> None:
    text = doc.getText()
    cur = text.createTextCursor()
    cur.gotoEnd(False)
    _insert_graphic(doc, cur, text, "first ", title="TexMaths", description="10§inline§a+1§png§300§TRUE§")
    text.insertString(cur, " middle ", False)
    _insert_graphic(doc, cur, text, "second ", title="TexMaths", description="10§display§b+2§svg§600§FALSE§eq-b")

    hits = iter_legacy_tex_graphics(doc)
    assert [h.tex.latex for h in hits] == ["a+1", "b+2"], hits
    assert hits[1].tex.eq_name == "eq-b"
    assert hits[1].tex.display_block
