# WriterAgent - macro_list/macro_run against a live Calc document with a stored Basic macro.
from __future__ import annotations

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import execute_calc_tool, with_native_doc

_MODULE_SRC = """Function WaAdd(a, b)
    WaAdd = a + b
End Function

Sub WaSetCell(v)
    ThisComponent.Sheets(0).getCellByPosition(0, 0).setString(v)
End Sub
"""


def _ensure_probe_module(doc) -> None:
    libs = doc.BasicLibraries
    if "Standard" not in list(libs.getElementNames()):
        libs.createLibrary("Standard")
    lib = libs.getByName("Standard")
    if not lib.hasByName("WaProbe"):
        lib.insertByName("WaProbe", _MODULE_SRC)


@native_test
@with_native_doc("calc", reuse=False)
def test_macro_list_and_run_with_confirmation(ctx, doc):
    _ensure_probe_module(doc)

    listed = execute_calc_tool(doc, ctx, "document_macro_list", {})
    assert listed["status"] == "ok", listed
    standard = [lib for lib in listed["libraries"] if lib["name"] == "Standard"][0]
    assert "WaProbe" in standard["modules"]

    refused = execute_calc_tool(doc, ctx, "document_macro_run", {"module": "WaProbe", "macro": "WaAdd", "args": [2, 3]})
    assert refused["code"] == "CONFIRMATION_REQUIRED", refused

    added = execute_calc_tool(doc, ctx, "document_macro_run", {"module": "WaProbe", "macro": "WaAdd", "args": [2, 3], "confirm": True})
    assert added["status"] == "ok", added
    assert added["result"] == 5

    ran = execute_calc_tool(doc, ctx, "document_macro_run", {"module": "WaProbe", "macro": "WaSetCell", "args": ["hello"], "confirm": True})
    assert ran["status"] == "ok", ran
    assert doc.getSheets().getByIndex(0).getCellByPosition(0, 0).getString() == "hello"

    missing = execute_calc_tool(doc, ctx, "document_macro_run", {"module": "WaProbe", "macro": "Nope", "confirm": True})
    assert missing["code"] in ("MACRO_NOT_FOUND", "MACRO_EXECUTION_FAILED"), missing


def _scripted_odt(ctx, tmp_dir: str) -> str:
    """A saved Writer .odt package with Scripts/python/probe.py injected (mimetype first, manifest entries added)."""
    import os
    import zipfile

    from plugin.framework.uno_context import create_property_value
    from plugin.framework.url_utils import path_to_file_url
    from plugin.tests.testing_utils import TestingFactory

    desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
    base_path = os.path.join(tmp_dir, "base.odt")
    doc = desktop.loadComponentFromURL("private:factory/swriter", "_blank", 0, (create_property_value("Hidden", True),))
    try:
        doc.getText().setString("CONTENT")
        doc.storeAsURL(path_to_file_url(base_path), (create_property_value("FilterName", "writer8"),))
    finally:
        TestingFactory.close_doc(doc)

    with zipfile.ZipFile(base_path) as zin:
        entries = [(info.filename, zin.read(info.filename)) for info in zin.infolist()]
    out_path = os.path.join(tmp_dir, "scripted.odt")
    with zipfile.ZipFile(out_path, "w") as zout:
        for name, data in entries:
            if name == "mimetype":
                zout.writestr(zipfile.ZipInfo("mimetype"), data, compress_type=zipfile.ZIP_STORED)
                break
        for name, data in entries:
            if name == "mimetype":
                continue
            if name == "META-INF/manifest.xml":
                extra = (
                    '<manifest:file-entry manifest:full-path="Scripts/" manifest:media-type="application/binary"/>'
                    '<manifest:file-entry manifest:full-path="Scripts/python/" manifest:media-type="application/binary"/>'
                    '<manifest:file-entry manifest:full-path="Scripts/python/probe.py" manifest:media-type="text/x-python"/>'
                ).encode()
                data = data.replace(b"</manifest:manifest>", extra + b"</manifest:manifest>")
            zout.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        zout.writestr("Scripts/python/probe.py", b"def hello(a):\n    return 'got:' + str(a)\n", compress_type=zipfile.ZIP_DEFLATED)
    return out_path


@native_test
def test_document_script_list_and_run_uno(ctx):
    """Python document scripts list and invoke through the document script provider (probed LO 26.8.4.1)."""
    import tempfile

    from plugin.tests.testing_utils import TestingFactory

    with tempfile.TemporaryDirectory(prefix="wa-docscript-") as tmp_dir:
        path = _scripted_odt(ctx, tmp_dir)
        desktop = ctx.getServiceManager().createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
        from plugin.framework.uno_context import create_property_value
        from plugin.framework.url_utils import path_to_file_url

        doc = desktop.loadComponentFromURL(path_to_file_url(path), "_blank", 0, (create_property_value("Hidden", True),))
        assert doc is not None
        try:

            def run_tool(name, args):
                return TestingFactory.execute_tool(doc, ctx, name, args, doc_type="writer")

            listed = run_tool("document_script_list", {})
            assert listed["status"] == "ok", listed
            assert listed["scripts"] == [{"script": "probe.py", "functions": ["hello"]}], listed

            refused = run_tool("document_script_run", {"script": "probe.py", "function": "hello", "args": ["world"]})
            assert refused["code"] == "CONFIRMATION_REQUIRED", refused

            ran = run_tool("document_script_run", {"script": "probe.py", "function": "hello", "args": ["world"], "confirm": True})
            assert ran["status"] == "ok" and ran["result"] == "got:world", ran

            missing = run_tool("document_script_run", {"script": "nope.py", "function": "hello", "confirm": True})
            assert missing["code"] == "SCRIPT_NOT_FOUND", missing
        finally:
            TestingFactory.close_doc(doc)
