# WriterAgent - tests for plugin.calc.data_tables with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.calc.data_tables import DataTableCreate


class FakeCell:
    def __init__(self, formula: str = "", string: str = "") -> None:
        self._formula = formula
        self._string = string

    def getFormula(self) -> str:
        return self._formula

    def getString(self) -> str:
        return self._string


class FakeRange:
    def __init__(self, cells: dict[tuple[int, int], FakeCell], end_col: int = 1, end_row: int = 2) -> None:
        self._cells = cells
        self._end_col = end_col
        self._end_row = end_row
        self.table_calls: list[tuple[Any, Any, Any, Any]] = []

    def getRangeAddress(self) -> Any:
        return SimpleNamespace(Sheet=0, StartColumn=0, StartRow=0, EndColumn=self._end_col, EndRow=self._end_row)

    def getCellByPosition(self, col: int, row: int) -> FakeCell:
        return self._cells.get((col, row), FakeCell())

    def getCellRangeByPosition(self, c1: int, r1: int, c2: int, r2: int) -> Any:
        data = tuple(tuple(10.0 * r for _c in range(c1, c2 + 1)) for r in range(r1, r2 + 1))
        return SimpleNamespace(getDataArray=lambda: data)

    def setTableOperation(self, range_addr: Any, mode: Any, addr_a: Any, addr_b: Any) -> None:
        self.table_calls.append((range_addr, mode, addr_a, addr_b))


class FakeSheets:
    def getElementNames(self) -> list[str]:
        return ["Sheet1"]

    def getByIndex(self, index: int) -> Any:
        return SimpleNamespace(getName=lambda: "Sheet1")


def _setup(cells: dict[tuple[int, int], FakeCell], **range_kwargs: Any) -> tuple[Any, FakeRange, Any]:
    rng = FakeRange(cells, **range_kwargs)
    doc = SimpleNamespace(getSheets=lambda: FakeSheets())
    bridge = SimpleNamespace(resolve_range_or_address=lambda _ref, sheet_name=None: rng)
    ctx = SimpleNamespace(doc=doc)
    patches = (
        patch("plugin.calc.data_tables.CalcBridge", return_value=bridge),
        patch("plugin.calc.data_tables.check_editable", return_value=None),
        patch("plugin.calc.data_tables.UndoStepOrRollback", lambda doc_, _title: nullcontext()),
        patch("plugin.calc.data_tables.make_cell_address", side_effect=lambda sheet, col, row: SimpleNamespace(Sheet=sheet, Column=col, Row=row)),
    )
    return ctx, rng, patches


def _execute(ctx: Any, rng: FakeRange, patches: tuple[Any, ...], **kwargs: Any) -> dict[str, Any]:
    for p in patches:
        p.start()
    try:
        return DataTableCreate().execute(ctx, **kwargs)
    finally:
        for p in patches:
            p.stop()


def _column_cells() -> dict[tuple[int, int], FakeCell]:
    return {
        (0, 0): FakeCell("=B1*1000", "100"),
        (0, 1): FakeCell("0.01", "0.01"),
        (0, 2): FakeCell("0.02", "0.02"),
    }


def test_column_create_substitutes_and_reports_results():
    ctx, rng, patches = _setup(_column_cells())
    result = _execute(ctx, rng, patches, range="A1:B3", mode="column", column_input_cell="B1")
    assert result["status"] == "ok", result
    assert result["range"] == "A1:B3"
    assert result["formula_cell"] == "A1"
    assert result["column_input_cell"] == "B1"
    assert result["results"] == [[10.0], [20.0]]
    _range_addr, _mode, addr_a, addr_b = rng.table_calls[0]
    # COLUMN mode: first address is the input cell, second the corner.
    assert (addr_a.Column, addr_a.Row) == (1, 0)
    assert (addr_b.Column, addr_b.Row) == (0, 0)


def test_row_create_uses_second_address_for_input():
    cells = {
        (0, 0): FakeCell("=B5*1000", "100"),
        (1, 0): FakeCell("0.01", "0.01"),
        (2, 0): FakeCell("0.02", "0.02"),
    }
    ctx, rng, patches = _setup(cells, end_col=2, end_row=1)
    result = _execute(ctx, rng, patches, range="A1:C2", mode="row", row_input_cell="$B$5")
    assert result["status"] == "ok", result
    assert result["row_input_cell"] == "B5"
    _range_addr, _mode, addr_a, addr_b = rng.table_calls[0]
    assert (addr_b.Column, addr_b.Row) == (1, 4)


def test_blocked_result_area_needs_overwrite():
    cells = _column_cells()
    cells[(1, 1)] = FakeCell("7", "7")
    ctx, rng, patches = _setup(cells)
    blocked = _execute(ctx, rng, patches, range="A1:B3", mode="column", column_input_cell="B1")
    assert blocked["code"] == "SPILL_BLOCKED", blocked
    assert blocked["details"]["blocking_cells"] == ["B2"]
    assert blocked["details"]["blocking_count"] == 1
    assert blocked["details"]["needed_range"] == "A1:B3"
    assert rng.table_calls == []
    allowed = _execute(ctx, rng, patches, range="A1:B3", mode="column", column_input_cell="B1", overwrite=True)
    assert allowed["status"] == "ok", allowed


def test_validation_errors():
    # Corner without a formula.
    cells = _column_cells()
    cells[(0, 0)] = FakeCell("100", "100")
    ctx, rng, patches = _setup(cells)
    assert _execute(ctx, rng, patches, range="A1:B3", mode="column", column_input_cell="B1")["code"] == "INVALID_PARAM"
    # Missing input values in the first column.
    ctx, rng, patches = _setup({(0, 0): FakeCell("=B1*1000", "100")})
    assert _execute(ctx, rng, patches, range="A1:B3", mode="column", column_input_cell="B1")["code"] == "INVALID_PARAM"
    # Missing required input cell / bad mode.
    ctx, rng, patches = _setup(_column_cells())
    assert _execute(ctx, rng, patches, range="A1:B3", mode="column")["code"] == "INVALID_PARAM"
    assert _execute(ctx, rng, patches, range="A1:B3", mode="diagonal", column_input_cell="B1")["code"] == "INVALID_PARAM"
    assert _execute(ctx, rng, patches, range="A1:B3", mode="both", column_input_cell="B1")["code"] == "INVALID_PARAM"
