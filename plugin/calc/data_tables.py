# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Calc data tables (multiple operations) via ``XMultipleOperation``.

A data table substitutes input-cell values through a corner formula:
the range's top-left cell holds the formula, the first column (and/or
row) beside it lists input values, and every remaining cell receives a
``TABLE(...)`` formula computing the corner formula with the input
cell(s) replaced by that row/column's value. LibreOffice applies it
through ``SheetCellRange.setTableOperation`` whose confirmed argument
order is ``(CellRangeAddress, TableOperationMode, CellAddress,
CellAddress)``: in BOTH mode the addresses are (column input cell, row
input cell); COLUMN mode substitutes through the first address, ROW
mode through the second, and the unused slot takes the corner address.
"""

from __future__ import annotations

import logging
from typing import Any

import uno

from plugin.calc.address_utils import format_address, format_range_address, parse_address, split_sheet_prefix
from plugin.calc.base import ToolCalcDataTableBase
from plugin.calc.bridge import CalcBridge
from plugin.calc.formula_dialect import make_cell_address
from plugin.calc.manipulator import check_editable
from plugin.doc.compound_undo import UndoStepOrRollback
from plugin.framework.errors import ToolExecutionError, make_tool_error, make_tool_ok, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.writer.specialized_base import enum_param

log = logging.getLogger(__name__)

_MODES = ("column", "row", "both")


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _sheet_index(doc: Any, sheet_name: str | None, fallback: int) -> tuple[int | None, str | None]:
    """Sheet index for *sheet_name* (exact, then casefold), or the fallback."""
    if sheet_name is None:
        return fallback, None
    sheets = uno_read(lambda: doc.getSheets(), None)
    if sheets is None:
        return None, _("No sheet named %r exists in this workbook.") % sheet_name
    names = [str(n) for n in uno_read(lambda: list(sheets.getElementNames()), [])]
    if sheet_name in names:
        return names.index(sheet_name), None
    folded = sheet_name.casefold()
    for idx, name in enumerate(names):
        if name.casefold() == folded:
            return idx, None
    return None, _("No sheet named %r. Available sheets: %s") % (sheet_name, ", ".join(names) or _("(none)"))


def _input_cell_address(doc: Any, ref: str, *, default_sheet: int, label: str) -> tuple[Any | None, dict[str, Any] | None]:
    """CellAddress for an input-cell reference like ``B1`` or ``Data.B1``."""
    sheet_name, token = split_sheet_prefix(ref.strip())
    token = token.strip().upper()
    try:
        col, row = parse_address(token)
    except Exception:
        return None, _invalid(_("%s %r is not a cell reference like B1.") % (label, ref))
    sheet_idx, err = _sheet_index(doc, sheet_name, default_sheet)
    if err is not None:
        return None, _invalid(err)
    assert sheet_idx is not None
    return make_cell_address(sheet_idx, col, row), None


def _cell_string(rng: Any, col: int, row: int) -> str:
    cell = uno_read(lambda: rng.getCellByPosition(col, row), None)
    return uno_read(lambda: str(cell.getString() or ""), "") if cell is not None else ""


class DataTableCreate(ToolCalcDataTableBase):
    """Create a data table (multiple operations) in a Calc range."""

    name: str | None = "data_table_create"
    description: str = (
        "Create a data table (multiple operations): substitute input-cell values through the formula in the "
        "range's top-left cell into the result grid. Layout examples — column: A1 holds the formula, A2:A4 the "
        "input values, results land in B2:B4 with column_input_cell naming the cell the formula references; row "
        "mirrors that across the top row; both combines a row and a column of inputs. Result cells must be empty "
        "unless overwrite=true. Undo (Ctrl+Z) removes the TABLE formulas."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "range": {"type": "string", "description": "Table range including the formula corner cell, e.g. 'A1:B3' or 'Data.A1:C3'. The first row/column hold input values; the rest is the result grid."},
            "mode": enum_param(["column", "row", "both"], "column: values down the first column; row: values across the first row; both: row and column inputs."),
            "column_input_cell": {"type": "string", "description": "Cell the corner formula references, substituted by the first-column values (mode column/both), e.g. 'B1'."},
            "row_input_cell": {"type": "string", "description": "Cell the corner formula references, substituted by the first-row values (mode row/both), e.g. 'B5'."},
            "overwrite": {"type": "boolean", "default": False, "description": "Replace non-empty result cells instead of refusing with SPILL_BLOCKED."},
        },
        "required": ["range", "mode"],
    }
    is_mutation: bool | None = True

    def execute(self, ctx: Any, **kwargs: Any) -> dict[str, Any]:
        doc = ctx.doc
        mode = str(kwargs.get("mode") or "").strip().lower()
        if mode not in _MODES:
            return _invalid(_("mode must be one of: column, row, both."))
        bridge = CalcBridge(doc)
        rng = bridge.resolve_range_or_address(str(kwargs["range"]))
        range_addr = rng.getRangeAddress()
        sc, sr, ec, er = int(range_addr.StartColumn), int(range_addr.StartRow), int(range_addr.EndColumn), int(range_addr.EndRow)
        range_text = format_range_address(range_addr)
        corner_text = format_address(sc, sr)
        if ec <= sc or er <= sr:
            return _invalid(_("Data table range %s needs at least 2 rows and 2 columns (formula corner, inputs, and a result cell).") % range_text)

        corner_addr = make_cell_address(int(range_addr.Sheet), sc, sr)
        column_addr: Any = None
        row_addr: Any = None
        if mode in ("column", "both"):
            ref = kwargs.get("column_input_cell")
            if not ref:
                return _invalid(_("column_input_cell is required for mode=%s.") % mode)
            column_addr, err = _input_cell_address(doc, str(ref), default_sheet=int(range_addr.Sheet), label="column_input_cell")
            if err is not None:
                return err
            if not any(_cell_string(rng, 0, r) for r in range(1, er - sr + 1)):
                return _invalid(_("The first column of %s has no input values below the formula corner %s.") % (range_text, corner_text))
        if mode in ("row", "both"):
            ref = kwargs.get("row_input_cell")
            if not ref:
                return _invalid(_("row_input_cell is required for mode=%s.") % mode)
            row_addr, err = _input_cell_address(doc, str(ref), default_sheet=int(range_addr.Sheet), label="row_input_cell")
            if err is not None:
                return err
            if not any(_cell_string(rng, c, 0) for c in range(1, ec - sc + 1)):
                return _invalid(_("The first row of %s has no input values right of the formula corner %s.") % (range_text, corner_text))

        corner_formula = uno_read(lambda: str(rng.getCellByPosition(0, 0).getFormula() or ""), "")
        if not corner_formula.startswith("="):
            return _invalid(_("The top-left cell %s of %s must contain the formula to substitute through; it holds %r.") % (corner_text, range_text, corner_formula))

        blocking: list[str] = []
        for rel_row in range(1, er - sr + 1):
            for rel_col in range(1, ec - sc + 1):
                if _cell_string(rng, rel_col, rel_row):
                    blocking.append(format_address(sc + rel_col, sr + rel_row))
        if blocking and not kwargs.get("overwrite"):
            return make_tool_error(
                _("The result area of %s is not empty (%d cell(s)); pass overwrite=true to replace it.") % (range_text, len(blocking)),
                code="SPILL_BLOCKED",
                needed_range=range_text,
                blocking_cells=blocking[:20],
                blocking_count=len(blocking),
            )

        check_editable(doc, cell_range=rng)
        addr_a = column_addr if column_addr is not None else corner_addr
        addr_b = row_addr if row_addr is not None else corner_addr
        try:
            with UndoStepOrRollback(doc, _("OfficeAgent: Create data table")):
                rng.setTableOperation(range_addr, uno.Enum("com.sun.star.sheet.TableOperationMode", mode.upper()), addr_a, addr_b)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("data_table_create failed")
            raise ToolExecutionError(_("Could not create the data table in %s: %s") % (range_text, exc)) from exc

        rel_end_col, rel_end_row = ec - sc, er - sr
        results_range = rng.getCellRangeByPosition(1, 1, rel_end_col, rel_end_row)
        data = uno_read(lambda: [list(row) for row in results_range.getDataArray()], [])
        fields: dict[str, Any] = {
            "message": _("Data table created in %s (mode %s).") % (range_text, mode),
            "range": range_text,
            "mode": mode,
            "formula_cell": corner_text,
            "results": data,
        }
        if column_addr is not None:
            fields["column_input_cell"] = format_address(int(column_addr.Column), int(column_addr.Row))
        if row_addr is not None:
            fields["row_input_cell"] = format_address(int(row_addr.Column), int(row_addr.Row))
        return make_tool_ok(**fields)
