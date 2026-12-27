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
