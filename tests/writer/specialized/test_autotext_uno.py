# WriterAgent - AutoText tools against the live container service.
from __future__ import annotations

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import native_writer_tool_context, with_native_doc
from plugin.writer.specialized.autotext import AutoTextCreate, AutoTextDelete, AutoTextGet, AutoTextGroups, AutoTextInsert, AutoTextList

_ENTRY = "WaProbeEntry"


def _cleanup(ctx) -> None:
    smgr = ctx.getServiceManager()
    container = smgr.createInstanceWithContext("com.sun.star.text.AutoTextContainer", ctx)
    mine = container.getByName("mytexts")
    if mine.hasByName(_ENTRY):
        mine.removeByName(_ENTRY)


@native_test
@with_native_doc("writer", reuse=False)
def test_autotext_crud_and_insert(ctx, doc):
    tool_ctx = native_writer_tool_context(doc, ctx)
    _cleanup(ctx)
    try:
        groups = AutoTextGroups().execute(tool_ctx)
        assert groups["status"] == "ok", groups
        names = [g["name"] for g in groups["groups"]]
        assert "standard" in names and "mytexts" in names

        created = AutoTextCreate().execute(tool_ctx, group="mytexts", name=_ENTRY, text="probe line one\nprobe line two")
        assert created["status"] == "ok", created
        assert created["text"] == "probe line one\nprobe line two"

        listed = AutoTextList().execute(tool_ctx, group="mytexts")
        assert listed["entries"] == [_ENTRY.upper()]

        fetched = AutoTextGet().execute(tool_ctx, group="mytexts", name=_ENTRY.lower())
        assert fetched["text"] == "probe line one\nprobe line two"

        inserted = AutoTextInsert().execute(tool_ctx, group="mytexts", name=_ENTRY, target="end")
        assert inserted["status"] == "ok", inserted
        body = doc.getText().getString()
        assert "probe line one" in body and "probe line two" in body

        deleted = AutoTextDelete().execute(tool_ctx, group="mytexts", name=_ENTRY)
        assert deleted["status"] == "ok", deleted
        assert AutoTextGet().execute(tool_ctx, group="mytexts", name=_ENTRY)["code"] == "AUTOTEXT_ENTRY_NOT_FOUND"
    finally:
        _cleanup(ctx)
