import os
import tempfile

import uno
from com.sun.star.beans import PropertyValue

from plugin.framework.uno_context import get_runtime_uid
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer.specialized.document_management import DocumentCompare, DocumentCreateMaster, DocumentInsertFile, DocumentMerge, DocumentVersionCreate, DocumentVersionList, DocumentVersionOpen


def _pv(name, value):
    return PropertyValue(name, 0, value, 0)


def _close_by_uid(ctx, uid):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    for comp in list(desktop.getComponents()):
        try:
            if get_runtime_uid(comp) == uid:
                TestingFactory.close_doc(comp)
                return True
        except Exception:
            continue
    return False


@native_test
@with_native_doc("writer", reuse=False)
def test_version_create_list_open_uno(ctx, doc):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_versions_")
    path = os.path.join(tmp, "book.odt")
    url = uno.systemPathToFileUrl(path)
    own = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (_pv("Hidden", True),))
    opened_uid = None
    try:
        own.getText().setString("CONTENT ONE")
        own.storeAsURL(url, (_pv("FilterName", "writer8"),))
        tctx = TestingFactory.create_context(doc=own, ctx=ctx, env="native")

        empty = DocumentVersionList().execute(tctx)
        assert empty["status"] == "ok" and empty["count"] == 0

        created = DocumentVersionCreate().execute(tctx, comment="first snapshot")
        assert created["status"] == "ok", created
        assert created["version"]["comment"] == "first snapshot"
        assert created["version"]["index"] == 1

        own.getText().setString("CONTENT TWO")
        created2 = DocumentVersionCreate().execute(tctx, comment="second snapshot")
        assert created2["status"] == "ok", created2
        assert created2["count"] == 2

        listed = DocumentVersionList().execute(tctx)
        assert [v["comment"] for v in listed["versions"]] == ["first snapshot", "second snapshot"]
        assert [v["identifier"] for v in listed["versions"]] == ["Version1", "Version2"]
        assert all(v["timestamp"] for v in listed["versions"])

        # Out-of-range indexes are refused by the tool, never passed to LibreOffice.
        bad = DocumentVersionOpen().execute(tctx, version_index=999)
        assert bad["status"] == "error" and bad["code"] == "VERSION_NOT_FOUND"
        assert own.getText().getString() == "CONTENT TWO"

        opened = DocumentVersionOpen().execute(tctx, version_index=1)
        assert opened["status"] == "ok", opened
        assert opened["version"]["comment"] == "first snapshot"
        opened_uid = opened["document"]["uid"]
        assert opened_uid
        version_doc = None
        for comp in list(desktop.getComponents()):
            if get_runtime_uid(comp) == opened_uid:
                version_doc = comp
                break
        assert version_doc is not None
        assert version_doc.getText().getString() == "CONTENT ONE"
        assert version_doc.isReadonly() is True
    finally:
        if opened_uid:
            _close_by_uid(ctx, opened_uid)
        TestingFactory.close_doc(own)


@native_test
def test_version_create_list_open_impress_uno(ctx):
    """Storage versions work on Impress identically (probed LO 26.8.4.1); the XVersioningSupplier interface is absent on the model."""
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_impress_versions_")
    path = os.path.join(tmp, "deck.odp")
    url = uno.systemPathToFileUrl(path)
    own = desktop.loadComponentFromURL("private:factory/simpress", "_blank", 0, (_pv("Hidden", True),))
    opened_uid = None
    try:
        own.storeAsURL(url, (_pv("FilterName", "impress8"),))
        tctx = TestingFactory.create_context(doc=own, ctx=ctx, env="native", doc_type="impress")

        empty = DocumentVersionList().execute(tctx)
        assert empty["status"] == "ok" and empty["count"] == 0, empty

        created = DocumentVersionCreate().execute(tctx, comment="first snapshot")
        assert created["status"] == "ok", created
        assert created["version"]["comment"] == "first snapshot"

        own.getDrawPages().insertNewByIndex(1)
        created2 = DocumentVersionCreate().execute(tctx, comment="second snapshot")
        assert created2["status"] == "ok" and created2["count"] == 2, created2

        listed = DocumentVersionList().execute(tctx)
        assert [v["comment"] for v in listed["versions"]] == ["first snapshot", "second snapshot"], listed

        opened = DocumentVersionOpen().execute(tctx, version_index=1)
        assert opened["status"] == "ok", opened
        assert opened["version"]["comment"] == "first snapshot"
        opened_uid = opened["document"]["uid"]
        assert opened_uid
        version_doc = None
        for comp in list(desktop.getComponents()):
            if get_runtime_uid(comp) == opened_uid:
                version_doc = comp
                break
        assert version_doc is not None
        assert version_doc.getDrawPages().getCount() == 1
        assert version_doc.isReadonly() is True
    finally:
        if opened_uid:
            _close_by_uid(ctx, opened_uid)
        TestingFactory.close_doc(own)


def _save_hidden(desktop, tmp, name, text):
    doc = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (_pv("Hidden", True),))
    try:
        doc.getText().setString(text)
        path = os.path.join(tmp, name)
        doc.storeAsURL(uno.systemPathToFileUrl(path), (_pv("FilterName", "writer8"),))
        return path
    finally:
        TestingFactory.close_doc(doc)


def _tracked_source(desktop, tmp):
    """A saved Writer file with main text alpha/beta/gamma plus tracked changes."""
    doc = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (_pv("Hidden", True),))
    try:
        text = doc.getText()
        cur = text.createTextCursor()
        text.insertString(cur, "alpha", False)
        for para in ("beta", "gamma"):
            text.insertControlCharacter(cur, 0, False)
            text.insertString(cur, para, False)
        doc.setPropertyValue("RecordChanges", True)
        cur2 = text.createTextCursor()
        cur2.gotoEnd(False)
        text.insertString(cur2, "\ntracked-add", False)
        cur3 = text.createTextCursor()
        cur3.gotoStart(False)
        cur3.goRight(6, False)
        cur3.goRight(4, True)
        cur3.setString("")
        doc.setPropertyValue("RecordChanges", False)
        path = os.path.join(tmp, "tracked.odt")
        doc.storeAsURL(uno.systemPathToFileUrl(path), (_pv("FilterName", "writer8"),))
        assert doc.getRedlines().getCount() == 2
        return path
    finally:
        TestingFactory.close_doc(doc)


def _three_paras(doc, paras):
    text = doc.getText()
    text.setString("")
    cur = text.createTextCursor()
    text.insertString(cur, paras[0], False)
    for para in paras[1:]:
        text.insertControlCharacter(cur, 0, False)
        text.insertString(cur, para, False)


@native_test
@with_native_doc("writer", reuse=False)
def test_compare_file_and_version_uno(ctx, doc):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_compare_")
    path = os.path.join(tmp, "book.odt")
    url = uno.systemPathToFileUrl(path)
    own = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (_pv("Hidden", True),))
    try:
        own.getText().setString("alpha beta gamma")
        own.storeAsURL(url, (_pv("FilterName", "writer8"),))
        tctx = TestingFactory.create_context(doc=own, ctx=ctx, env="native")
        assert DocumentVersionCreate().execute(tctx, comment="v1")["status"] == "ok"

        other_path = _save_hidden(desktop, tmp, "other.odt", "alpha BETA gamma delta")
        own.getText().setString("alpha beta gamma")

        by_file = DocumentCompare().execute(tctx, file_path=other_path)
        assert by_file["status"] == "ok", by_file
        assert by_file["new_changes"] > 0
        assert by_file["redlines_after"] == own.getRedlines().getCount()
        own.getUndoManager().undo()
        assert own.getRedlines().getCount() == 0

        own.getText().setString("alpha BETA gamma delta")
        by_version = DocumentCompare().execute(tctx, version_index=1)
        assert by_version["status"] == "ok", by_version
        assert by_version["source"]["version"]["comment"] == "v1"
        assert by_version["new_changes"] > 0
        own.getUndoManager().undo()
        assert own.getRedlines().getCount() == 0

        missing = DocumentCompare().execute(tctx, file_path=os.path.join(tmp, "nope.odt"))
        assert missing["status"] == "error" and missing["code"] == "FILE_NOT_FOUND"
    finally:
        TestingFactory.close_doc(own)


@native_test
@with_native_doc("writer", reuse=False)
def test_merge_tracked_source_uno(ctx, doc):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_merge_")
    tracked_path = _tracked_source(desktop, tmp)
    untracked_path = _save_hidden(desktop, tmp, "plain.odt", "alpha\nbeta\ngamma")
    own = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (_pv("Hidden", True),))
    try:
        _three_paras(own, ["alpha", "beta", "gamma"])
        tctx = TestingFactory.create_context(doc=own, ctx=ctx, env="native")

        refused = DocumentMerge().execute(tctx, file_path=untracked_path)
        assert refused["status"] == "error" and refused["code"] == "NO_MERGEABLE_CHANGES"
        assert own.getRedlines().getCount() == 0

        merged = DocumentMerge().execute(tctx, file_path=tracked_path)
        assert merged["status"] == "ok", merged
        assert merged["redlines_after"] >= 1
        assert "tracked-add" in own.getText().getString()
    finally:
        TestingFactory.close_doc(own)


@native_test
@with_native_doc("writer", reuse=False)
def test_insert_file_at_end_uno(ctx, doc):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_insert_")
    sub_path = _save_hidden(desktop, tmp, "inner.odt", "INNER TEXT")
    doc.getText().setString("START")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = DocumentInsertFile().execute(tctx, file_path=sub_path)
    assert res["status"] == "ok", res
    assert doc.getText().getString() == "STARTINNER TEXT"

    missing = DocumentInsertFile().execute(tctx, file_path=os.path.join(tmp, "nope.odt"))
    assert missing["status"] == "error" and missing["code"] == "FILE_NOT_FOUND"
    assert doc.getText().getString() == "STARTINNER TEXT"


@native_test
@with_native_doc("writer", reuse=False)
def test_create_master_uno(ctx, doc):
    import zipfile

    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    tmp = tempfile.mkdtemp(prefix="wa_master_")
    sub1 = _save_hidden(desktop, tmp, "subone.odt", "SUB ONE")
    sub2 = _save_hidden(desktop, tmp, "subtwo.odt", "SUB TWO")
    master_path = os.path.join(tmp, "book.odm")
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = DocumentCreateMaster().execute(tctx, path=master_path, subdocuments=[sub1, sub2], title="MASTER TITLE")
    assert res["status"] == "ok", res
    assert [s["section_name"] for s in res["subdocuments"]] == ["SubDoc1", "SubDoc2"]
    assert os.path.isfile(master_path)
    with zipfile.ZipFile(master_path) as zf:
        assert zf.read("mimetype") == b"application/vnd.oasis.opendocument.text-master"

    again = DocumentCreateMaster().execute(tctx, path=master_path, subdocuments=[sub1])
    assert again["status"] == "error" and again["code"] == "FILE_EXISTS"

    master_url = uno.systemPathToFileUrl(master_path)
    reloaded = desktop.loadComponentFromURL(master_url, "_blank", 0, (_pv("Hidden", True),))
    try:
        assert "com.sun.star.text.GlobalDocument" in reloaded.getSupportedServiceNames()
        sections = reloaded.getTextSections()
        assert list(sections.getElementNames()) == ["SubDoc1", "SubDoc2"]
        first = sections.getByName("SubDoc1")
        assert first.getPropertyValue("FileLink").FileURL.endswith("subone.odt")
        assert first.getPropertyValue("IsProtected") is True
        second = sections.getByName("SubDoc2")
        assert second.getPropertyValue("FileLink").FileURL.endswith("subtwo.odt")
    finally:
        TestingFactory.close_doc(reloaded)


@native_test
@with_native_doc("writer", reuse=False)
def test_version_create_refuses_untitled_uno(ctx, doc):
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    res = DocumentVersionCreate().execute(tctx, comment="too early")
    assert res["status"] == "error"
    assert res["code"] == "NO_LOCATION"
    listed = DocumentVersionList().execute(tctx)
    assert listed["status"] == "ok"
    assert listed["count"] == 0
