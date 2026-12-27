from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from plugin.tests.testing_utils import TestingFactory
from plugin.writer.specialized.document_management import DocumentCompare, DocumentMerge, DocumentVersionCreate, DocumentVersionList, DocumentVersionOpen, _main_text_without_insertions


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


def _writer_ctx(counts=(0, 0)):
    doc = MagicMock()
    doc.supportsService.return_value = True
    doc.isReadonly.return_value = False
    doc.hasLocation.return_value = True
    doc.getURL.return_value = "file:///tmp/book.odt"
    doc.getRedlines.return_value.getCount.side_effect = list(counts)
    doc.getCurrentController.return_value.getFrame.return_value = MagicMock(name="frame")
    tctx = TestingFactory.create_context(doc=doc, doc_type="writer")
    return tctx, doc


def test_compare_file_dispatches_and_counts_new_redlines(tmp_path):
    other = tmp_path / "other.odt"
    other.write_bytes(b"x")
    ctx, doc = _writer_ctx(counts=(1, 4))
    fake_res = SimpleNamespace(State=1, Result=1)
    with patch("plugin.writer.specialized.document_management.execute_dispatch", return_value=fake_res) as disp:
        res = DocumentCompare().execute(ctx, file_path=str(other))
    assert res["status"] == "ok"
    assert res["new_changes"] == 3
    assert res["source"]["path"] == str(other)
    args = disp.call_args.args[3]
    by_name = {pv.Name: pv.Value for pv in args}
    assert str(other) in by_name["URL"]
    assert by_name["NoAcceptDialog"] is True


def test_compare_requires_exactly_one_source(tmp_path):
    other = tmp_path / "other.odt"
    other.write_bytes(b"x")
    ctx, _doc = _writer_ctx()
    with patch("plugin.writer.specialized.document_management.execute_dispatch") as disp:
        both = DocumentCompare().execute(ctx, file_path=str(other), version_index=1)
        neither = DocumentCompare().execute(ctx)
    assert both["code"] == "INVALID_PARAM"
    assert neither["code"] == "INVALID_PARAM"
    disp.assert_not_called()


def test_compare_version_out_of_range_never_dispatches():
    ctx, _doc, _svc = _ctx_with_versions([_tag()])
    ctx.doc.isReadonly.return_value = False
    ctx.doc.getRedlines.return_value.getCount.return_value = 0
    with patch("plugin.writer.specialized.document_management.execute_dispatch") as disp:
        res = DocumentCompare().execute(ctx, version_index=999)
    assert res["status"] == "error"
    assert res["code"] == "VERSION_NOT_FOUND"
    disp.assert_not_called()


def test_compare_missing_file_never_dispatches(tmp_path):
    ctx, _doc = _writer_ctx()
    with patch("plugin.writer.specialized.document_management.execute_dispatch") as disp:
        res = DocumentCompare().execute(ctx, file_path=str(tmp_path / "nope.odt"))
    assert res["code"] == "FILE_NOT_FOUND"
    disp.assert_not_called()


class _FakeRange:
    def __init__(self, text_obj, start, end):
        self._text = text_obj
        self.start = start
        self.end = end

    def getText(self):
        return self._text

    def getString(self):
        return self._text._full[self.start:self.end]

    def getStart(self):
        return _FakeRange(self._text, self.start, self.start)

    def getEnd(self):
        return _FakeRange(self._text, self.end, self.end)


class _FakeCursor:
    def __init__(self, text_obj, pos):
        self._text = text_obj
        self.pos = pos

    def gotoRange(self, rng, expand):
        self.pos = rng.start

    def getString(self):
        # Cursor was created at a paragraph start stored on the text object by the test.
        base = self._text._cursor_base
        lo, hi = min(base, self.pos), max(base, self.pos)
        return self._text._full[lo:hi]


class _FakeText:
    def __init__(self, full, paras):
        self._full = full
        self._paras = paras
        self._cursor_base = 0

    def createEnumeration(self):
        items = list(self._paras)

        class _Enum:
            def __init__(self):
                self._index = 0

            def hasMoreElements(self):
                return self._index < len(items)

            def nextElement(self):
                item = items[self._index]
                self._index += 1
                return item

        return _Enum()

    def createTextCursorByRange(self, rng):
        self._cursor_base = rng.start
        return _FakeCursor(self, rng.start)

    def compareRegionStarts(self, a, b):
        # UNO convention: 1 when a starts before b, 0 when equal, -1 when after.
        return (a.start < b.start) - (a.start > b.start)


def test_main_text_without_insertions_strips_insert_spans():
    text = _FakeText("alpha delta beta", [_FakeRange(None, 0, 16)])
    text._paras = [_FakeRange(text, 0, 16)]
    for p in text._paras:
        p._text = text
    redline = MagicMock()
    redline.getPropertyValue.return_value = "Insert"
    start = _FakeRange(text, 5, 5)
    end = _FakeRange(text, 11, 11)
    redline.getPropertyValue.side_effect = lambda name: {"RedlineType": "Insert", "RedlineStart": start, "RedlineEnd": end}[name]
    doc = MagicMock()
    doc.getText.return_value = text
    doc.getRedlines.return_value.getCount.return_value = 1
    with patch("plugin.writer.specialized.document_management.held_redlines", return_value=[redline]):
        assert _main_text_without_insertions(doc) == "alpha beta"


def test_merge_refuses_source_without_tracked_changes(tmp_path):
    other = tmp_path / "other.odt"
    other.write_bytes(b"x")
    ctx, _doc = _writer_ctx()
    source = MagicMock()
    source.supportsService.return_value = True
    source.getRedlines.return_value.getCount.return_value = 0
    with patch("plugin.writer.specialized.document_management.resolve_document_by_url", return_value=(source, "writer")), patch(
        "plugin.writer.specialized.document_management.execute_dispatch"
    ) as disp:
        res = DocumentMerge().execute(ctx, file_path=str(other))
    assert res["status"] == "error"
    assert res["code"] == "NO_MERGEABLE_CHANGES"
    disp.assert_not_called()


def test_merge_refuses_different_main_text(tmp_path):
    other = tmp_path / "other.odt"
    other.write_bytes(b"x")
    ctx, _doc = _writer_ctx()
    source = MagicMock()
    source.supportsService.return_value = True
    source.getRedlines.return_value.getCount.return_value = 2
    with patch("plugin.writer.specialized.document_management.resolve_document_by_url", return_value=(source, "writer")), patch(
        "plugin.writer.specialized.document_management._main_text_without_insertions", side_effect=["source text", "dest text"]
    ), patch("plugin.writer.specialized.document_management.execute_dispatch") as disp:
        res = DocumentMerge().execute(ctx, file_path=str(other))
    assert res["status"] == "error"
    assert res["code"] == "TEXT_DIFFERS"
    disp.assert_not_called()
