import os
import tempfile

import uno
from com.sun.star.beans import PropertyValue

from plugin.framework.uno_context import get_runtime_uid
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc
from plugin.writer.specialized.document_management import DocumentVersionCreate, DocumentVersionList, DocumentVersionOpen


def _pv(name, value):
    return PropertyValue(name, 0, value, 0)


def _close_by_uid(ctx, uid):
    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    for comp in list(desktop.getComponents()):
        try:
            if get_runtime_uid(comp) == uid:
                comp.close(True)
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
        own.close(True)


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
