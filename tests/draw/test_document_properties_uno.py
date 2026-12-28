# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests: document properties reach Impress/Draw (document domain, not Writer-only fields)."""

from typing import Any

from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from plugin.writer.specialized.fields import DocumentFontEmbeddingGet, DocumentFontEmbeddingSet, DocumentPropertiesGet, DocumentPropertiesSet


def _round_trip(ctx: Any, doc: Any, doc_type: str) -> None:
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type=doc_type, services=None, caller="test")
    set_res = DocumentPropertiesSet().execute(tctx, title="Quarterly Deck", user_defined={"Client": "Acme"})
    assert set_res["status"] == "ok", set_res
    got = DocumentPropertiesGet().execute(tctx)
    assert got["status"] == "ok", got
    assert got["title"] == "Quarterly Deck" and got["user_defined"] == {"Client": "Acme"}, got

    embedding = DocumentFontEmbeddingGet().execute(tctx)
    assert embedding["status"] == "ok", embedding
    assert "embed_fonts" in embedding["font_embedding"], embedding
    set_embed = DocumentFontEmbeddingSet().execute(tctx, embed_fonts=True)
    assert set_embed["status"] == "ok", set_embed
    reread = DocumentFontEmbeddingGet().execute(tctx)
    assert reread["font_embedding"]["embed_fonts"] is True, reread


@native_test
@with_native_doc("impress", reuse=False)
def test_document_properties_on_impress_uno(ctx: Any, doc: Any) -> None:
    _round_trip(ctx, doc, "impress")


@native_test
@with_native_doc("draw", reuse=False)
def test_document_properties_on_draw_uno(ctx: Any, doc: Any) -> None:
    _round_trip(ctx, doc, "draw")
