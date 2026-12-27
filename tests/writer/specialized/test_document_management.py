from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from plugin.tests.testing_utils import TestingFactory
from plugin.writer.specialized.document_management import DocumentVersionCreate, DocumentVersionList, DocumentVersionOpen


def _tag(identifier="Version1", author="Alice", comment="first", stamp=(2026, 12, 27, 20, 17, 45)):
    year, month, day, hour, minute, second = stamp
    return SimpleNamespace(
        Identifier=identifier,
        Author=author,
        Comment=comment,
        TimeStamp=SimpleNamespace(Year=year, Month=month, Day=day, Hours=hour, Minutes=minute, Seconds=second),
    )


def _ctx_with_versions(tags, *, has_location=True, readonly=False):
    doc = MagicMock()
    doc.supportsService.return_value = True
    doc.hasLocation.return_value = has_location
    doc.isReadonly.return_value = readonly
    doc.getURL.return_value = "file:///tmp/book.odt" if has_location else ""
    doc.getDocumentStorage.return_value = object()
    svc = MagicMock()
    svc.load.return_value = list(tags)
    smgr = MagicMock()
    smgr.createInstanceWithContext.return_value = svc
    tctx = TestingFactory.create_context(doc=doc, doc_type="writer")
    tctx.ctx = SimpleNamespace(getServiceManager=lambda: smgr)
    return tctx, doc, svc


def test_version_list_rows():
    ctx, _doc, _svc = _ctx_with_versions([_tag(), _tag("Version2", "Bob", "second", (2026, 12, 27, 21, 0, 5))])
    res = DocumentVersionList().execute(ctx)
    assert res["status"] == "ok"
    assert res["count"] == 2
    assert res["versions"][0] == {
        "index": 1,
        "identifier": "Version1",
        "author": "Alice",
        "comment": "first",
        "timestamp": "2026-12-27T20:17:45",
    }
    assert res["versions"][1]["index"] == 2
    assert res["has_location"] is True


def test_version_list_empty_and_no_location():
    ctx, _doc, _svc = _ctx_with_versions([], has_location=False)
    res = DocumentVersionList().execute(ctx)
    assert res["status"] == "ok"
    assert res["versions"] == []
    assert res["has_location"] is False


def test_version_create_stores_comment_and_rereads():
    created = _tag("Version1", author="", comment="checkpoint")
    ctx, doc, svc = _ctx_with_versions([created])
    res = DocumentVersionCreate().execute(ctx, comment="checkpoint")
    assert res["status"] == "ok"
    assert res["version"]["comment"] == "checkpoint"
    assert res["count"] == 1
    args = doc.storeSelf.call_args.args[0]
    by_name = {pv.Name: pv.Value for pv in args}
    assert by_name["VersionComment"] == "checkpoint"
    assert "InteractionHandler" in by_name
    svc.load.assert_called()


def test_version_create_refuses_untitled_without_saving():
    ctx, doc, _svc = _ctx_with_versions([], has_location=False)
    res = DocumentVersionCreate().execute(ctx, comment="x")
    assert res["status"] == "error"
    assert res["code"] == "NO_LOCATION"
    doc.storeSelf.assert_not_called()


def test_version_create_refuses_readonly_without_saving():
    ctx, doc, _svc = _ctx_with_versions([], readonly=True)
    res = DocumentVersionCreate().execute(ctx, comment="x")
    assert res["status"] == "error"
    assert res["code"] == "READ_ONLY"
    doc.storeSelf.assert_not_called()


def test_version_open_rejects_out_of_range_before_loading():
    ctx, _doc, _svc = _ctx_with_versions([_tag()])
    desktop = MagicMock()
    with patch("plugin.writer.specialized.document_management.get_desktop", return_value=desktop):
        res = DocumentVersionOpen().execute(ctx, version_index=999)
    assert res["status"] == "error"
    assert res["code"] == "VERSION_NOT_FOUND"
    desktop.loadComponentFromURL.assert_not_called()


@pytest.mark.parametrize("bad", [0, -1, True, "1", 1.5])
def test_version_open_rejects_bad_index_types(bad):
    ctx, _doc, _svc = _ctx_with_versions([_tag()])
    desktop = MagicMock()
    with patch("plugin.writer.specialized.document_management.get_desktop", return_value=desktop):
        res = DocumentVersionOpen().execute(ctx, version_index=bad)
    assert res["status"] == "error"
    assert res["code"] == "INVALID_PARAM"
    desktop.loadComponentFromURL.assert_not_called()


def test_version_open_loads_the_validated_index():
    ctx, _doc, _svc = _ctx_with_versions([_tag(), _tag("Version2", "Bob", "second")])
    model = MagicMock()
    model.getURL.return_value = "file:///tmp/book.odt"
    model.getRuntimeUID.return_value = "uid-2"
    model.isModified.return_value = False
    model.isReadonly.return_value = True
    desktop = MagicMock()
    desktop.loadComponentFromURL.return_value = model
    with patch("plugin.writer.specialized.document_management.get_desktop", return_value=desktop):
        res = DocumentVersionOpen().execute(ctx, version_index=2)
    assert res["status"] == "ok"
    assert res["version"]["identifier"] == "Version2"
    assert res["document"]["uid"] == "uid-2"
    url, target, _flags, props = desktop.loadComponentFromURL.call_args.args
    assert url == "file:///tmp/book.odt"
    assert target == "_blank"
    by_name = {pv.Name: pv.Value for pv in props}
    assert by_name["Version"] == 2
