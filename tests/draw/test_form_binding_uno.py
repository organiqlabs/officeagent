# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests: database binding on Draw/Impress/Calc form controls (not Writer-only)."""

from typing import Any

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer.specialized.forms import FormCreateControl, FormEditControl, FormListControls

_BINDING = {"data_source_name": "Bibliography", "command": "biblio", "command_type": "query", "data_field": "Identifier"}


def _round_trip(ctx: Any, doc: Any) -> None:
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    created = FormCreateControl().execute(tctx, control="text", name="BoundField", **_BINDING)
    assert created["status"] == "ok", created
    assert created.get("binding") == _BINDING, created

    listed = FormListControls().execute(tctx)
    assert listed["status"] == "ok" and listed["count"] == 1, listed
    assert listed["controls"][0]["binding"] == _BINDING, listed

    edited = FormEditControl().execute(tctx, name="BoundField", data_field="Title")
    assert edited["status"] == "ok" and edited["binding"]["data_field"] == "Title", edited

    cleared = FormEditControl().execute(tctx, name="BoundField", data_source_name="")
    assert cleared["status"] == "ok" and "binding" not in cleared, cleared
    relisted = FormListControls().execute(tctx)
    assert "binding" not in relisted["controls"][0], relisted


@native_test
@with_native_doc("impress", reuse=False)
def test_form_database_binding_on_impress_uno(ctx: Any, doc: Any) -> None:
    _round_trip(ctx, doc)


@native_test
@with_native_doc("draw", reuse=False)
def test_form_database_binding_on_draw_uno(ctx: Any, doc: Any) -> None:
    _round_trip(ctx, doc)


@native_test
@with_native_doc("calc", reuse=False)
def test_form_database_binding_on_calc_uno(ctx: Any, doc: Any) -> None:
    _round_trip(ctx, doc)
