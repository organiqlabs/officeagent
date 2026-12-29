# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the Calc Math-object tools (real UNO behavior is in test_math_insert_uno.py)."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from plugin.calc.math_insert import CalcMathGet, CalcMathInsert, CalcMathList, CalcMathUpdate, _convert_math
from plugin.framework.errors import CalcError
from plugin.writer.math.math_mml_convert import MathConversionResult


def _ctx(doc: Any = None) -> Any:
    return SimpleNamespace(doc=doc if doc is not None else SimpleNamespace(), ctx=None)


def test_calc_math_tools_register_in_math_domain() -> None:
    from plugin.app import get_tools

    reg = get_tools()
    for name in ("math_cell_insert", "math_cell_get", "math_cell_list", "math_cell_update"):
        tool = reg.get(name)
        assert tool.specialized_domain == "math", name
        assert any("SpreadsheetDocument" in str(s) for s in (tool.uno_services or [])), name


def test_math_cell_insert_rejects_empty_formula() -> None:
    res = CalcMathInsert().execute(_ctx(), formula="  ")
    assert res["status"] == "error" and res["code"] == "INVALID_PARAM", res


def test_math_cell_insert_rejects_unknown_formula_type() -> None:
    res = CalcMathInsert().execute(_ctx(), formula="x+1", formula_type="tex")
    assert res["status"] == "error" and res["code"] == "INVALID_PARAM", res


def test_math_cell_insert_conversion_failure_inserts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("plugin.calc.math_insert.convert_latex_to_starmath", lambda *a, **k: MathConversionResult(False, None, "bad latex"))
    created: list[Any] = []
    doc = SimpleNamespace(createInstance=lambda *a: created.append(a))
    res = CalcMathInsert().execute(_ctx(doc), formula=r"\bad")
    assert res["status"] == "error" and "bad latex" in res["message"], res
    assert created == []


def test_math_cell_insert_bad_cell_refuses_before_create(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unresolvable anchor cell raises before any shape exists (CalcError reaches execute_safe)."""
    monkeypatch.setattr("plugin.calc.math_insert.convert_latex_to_starmath", lambda *a, **k: MathConversionResult(True, "x", None))

    def bad_resolve(_ref: str) -> Any:
        raise CalcError("bad cell", code="INVALID_PARAM")

    monkeypatch.setattr("plugin.calc.math_insert.CalcBridge", lambda doc: SimpleNamespace(resolve_cell=bad_resolve))
    created: list[Any] = []
    doc = SimpleNamespace(createInstance=lambda *a: created.append(a))
    with pytest.raises(CalcError):
        CalcMathInsert().execute(_ctx(doc), formula="x+1", cell="nope")
    assert created == []


class _FakePage:
    def __init__(self, shapes: list[Any]) -> None:
        self._shapes = shapes

    def getCount(self) -> int:
        return len(self._shapes)

    def getByIndex(self, idx: int) -> Any:
        return self._shapes[idx]


def _rect_shape() -> Any:
    return SimpleNamespace(Name="PlainRect", Model=None)


def _fake_sheet(shapes: list[Any]) -> Any:
    return SimpleNamespace(DrawPage=_FakePage(shapes), getName=lambda: "Sheet1")


def _patch_bridge(monkeypatch: pytest.MonkeyPatch, sheet: Any) -> None:
    monkeypatch.setattr("plugin.calc.math_insert.CalcBridge", lambda doc: SimpleNamespace(get_active_sheet=lambda: sheet, get_sheet=lambda name: sheet))


def test_math_cell_get_refuses_non_math_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_bridge(monkeypatch, _fake_sheet([_rect_shape()]))
    res = CalcMathGet().execute(_ctx(), shape=0)
    assert res["status"] == "error" and res["code"] == "NOT_MATH_SHAPE", res


def test_math_cell_get_missing_index_is_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_bridge(monkeypatch, _fake_sheet([_rect_shape()]))
    res = CalcMathGet().execute(_ctx(), shape=5)
    assert res["status"] == "error", res


def test_math_cell_list_skips_non_math_shapes(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_bridge(monkeypatch, _fake_sheet([_rect_shape()]))
    res = CalcMathList().execute(_ctx())
    assert res["status"] == "ok" and res["count"] == 0 and res["formulas"] == [], res


def test_math_cell_update_refuses_non_math_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("plugin.calc.math_insert.convert_latex_to_starmath", lambda *a, **k: MathConversionResult(True, "x", None))
    _patch_bridge(monkeypatch, _fake_sheet([_rect_shape()]))
    res = CalcMathUpdate().execute(_ctx(), shape="PlainRect", formula="x+1")
    assert res["status"] == "error" and res["code"] == "NOT_MATH_SHAPE", res


def test_math_cell_insert_success_wiring(monkeypatch: pytest.MonkeyPatch) -> None:
    """Insert converts, anchors at the resolved cell, names the shape, and reports index/name."""
    monkeypatch.setattr("plugin.calc.math_insert.convert_latex_to_starmath", lambda *a, **k: MathConversionResult(True, "frac { 1 } { 2 }", None))
    monkeypatch.setattr("plugin.calc.math_insert.check_editable", lambda *a, **k: None)
    monkeypatch.setattr("plugin.calc.math_insert.WriterCompoundUndo", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr("plugin.calc.math_insert.UndoLock", lambda *a, **k: contextlib.nullcontext())

    anchored: list[Any] = []

    class _FakeShape:
        def __init__(self) -> None:
            self.Name = ""
            self.Model = SimpleNamespace(Formula="")
            self.size: tuple[int, int] | None = None

        def setSize(self, sz: Any) -> None:
            self.size = (sz.Width, sz.Height)

    shape = _FakeShape()

    class _FakeDrawPage:
        def __init__(self) -> None:
            self.shapes: list[Any] = []

        def add(self, s: Any) -> None:
            self.shapes.append(s)

        def remove(self, s: Any) -> None:
            self.shapes.remove(s)

        def getCount(self) -> int:
            return len(self.shapes)

    page = _FakeDrawPage()
    cell = SimpleNamespace(AbsoluteName="$Sheet1.$B$5")
    sheet = SimpleNamespace(DrawPage=page, getCellByPosition=lambda c, r: cell, getName=lambda: "Sheet1")
    monkeypatch.setattr("plugin.calc.math_insert.CalcBridge", lambda doc: SimpleNamespace(resolve_cell=lambda ref: (sheet, 1, 4)))
    monkeypatch.setattr("plugin.calc.math_insert.anchor_shape_at_cell", lambda sh, sp, cl: anchored.append(cl))
    monkeypatch.setattr("plugin.calc.math_insert.ensure_shape_name", lambda pg, sp: "Shape1")

    doc = SimpleNamespace(createInstance=lambda service: shape)
    res = CalcMathInsert().execute(_ctx(doc), formula=r"\frac{1}{2}", cell="B5")
    assert res["status"] == "ok" and res["index"] == 0 and res["name"] == "Shape1" and res["cell"] == "B5", res
    assert page.shapes == [shape]
    assert shape.CLSID  # set from MATH_CLSID
    assert shape.Model.Formula == "frac { 1 } { 2 }"
    assert anchored == [cell]


def test_convert_math_starmath_passthrough():
    res = _convert_math("starmath", "{ frac { 1 } { 2 } }", None)
    assert res is not None and res.ok and res.starmath == "{ frac { 1 } { 2 } }"
    assert _convert_math("tex", "x", None) is None
