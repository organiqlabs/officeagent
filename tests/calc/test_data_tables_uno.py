# WriterAgent - data_table_create against a live Calc document.
from __future__ import annotations

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import execute_calc_tool, with_native_doc


@native_test
@with_native_doc("calc", reuse=False)
def test_data_table_column_create(ctx, doc):
    sheet = doc.getSheets().getByIndex(0)
    # B1 input cell, A1 corner formula, A2:A3 column inputs, B2:B3 results.
    sheet.getCellByPosition(1, 0).setValue(0.10)
    sheet.getCellByPosition(0, 0).setFormula("=B1*1000")
    sheet.getCellByPosition(0, 1).setValue(0.01)
    sheet.getCellByPosition(0, 2).setValue(0.02)

    res = execute_calc_tool(doc, ctx, "data_table_create", {"range": "A1:B3", "mode": "column", "column_input_cell": "B1"})
    assert res.get("status") == "ok", res
    assert res.get("results") == [[10.0], [20.0]], res
    b2 = sheet.getCellByPosition(1, 1)
    b3 = sheet.getCellByPosition(1, 2)
    assert b2.getValue() == 10.0 and b3.getValue() == 20.0
    assert "TABLE" in b2.getFormula()

    # Occupied result area refuses without overwrite.
    again = execute_calc_tool(doc, ctx, "data_table_create", {"range": "A1:B3", "mode": "column", "column_input_cell": "B1"})
    assert again.get("code") == "SPILL_BLOCKED", again


@native_test
@with_native_doc("calc", reuse=False)
def test_data_table_both_create(ctx, doc):
    sheet = doc.getSheets().getByIndex(0)
    sheet.getCellByPosition(4, 0).setValue(10)  # E1 column-input cell
    sheet.getCellByPosition(4, 1).setValue(100)  # E2 row-input cell
    sheet.getCellByPosition(0, 0).setFormula("=$E$1+$E$2")
    sheet.getCellByPosition(0, 1).setValue(1)
    sheet.getCellByPosition(0, 2).setValue(2)
    sheet.getCellByPosition(1, 0).setValue(1000)
    sheet.getCellByPosition(2, 0).setValue(2000)

    res = execute_calc_tool(
        doc,
        ctx,
        "data_table_create",
        {"range": "A1:C3", "mode": "both", "column_input_cell": "E1", "row_input_cell": "E2"},
    )
    assert res.get("status") == "ok", res
    assert res.get("results") == [[1001.0, 2001.0], [1002.0, 2002.0]], res
