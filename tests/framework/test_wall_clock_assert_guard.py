# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ratchet guard: test assertions must not use wall-clock upper bounds.

Recurring mistake class: tests assert ``time.monotonic() - started < 2.0`` (or an
``elapsed <`` derived from a real clock), so a loaded CI runner fails them even
when no behavior changed. Use a fake monotonic clock (`_FakeClock` patterns in
tests/framework/test_process_worker.py) or an event wait instead.

Existing occurrences are baselined per file below: counts may only shrink.
When you fix a baselined assertion, lower its number in the same change.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_TESTS = Path(__file__).resolve().parents[1]

_CLOCK_ATTRS = {"monotonic", "monotonic_ns", "time", "time_ns", "perf_counter", "perf_counter_ns", "process_time", "process_time_ns", "thread_time", "thread_time_ns"}
_CLOCK_FUNCS = {"monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "process_time", "process_time_ns", "thread_time", "thread_time_ns", "time"}

# Upper-bound comparisons against a real clock in test_* functions, per file
# (AST count at ratchet introduction).
_WALL_CLOCK_BASELINE: dict[str, int] = {
    "tests/acp/test_acp_connection.py": 3,
    "tests/calc/test_spreadsheet_import_ingest.py": 1,
    "tests/calc/test_spreadsheet_import_pretty.py": 1,
    "tests/calc/test_spreadsheet_import_sum.py": 1,
    "tests/chatbot/test_eval_dashboard_ui.py": 1,
    "tests/chatbot/test_mock_llm_sidebar_uno.py": 3,
    "tests/chatbot/test_web_pages.py": 1,
    "tests/compute_service/test_compute_service.py": 4,
    "tests/compute_service/test_formula_pool.py": 4,
    "tests/compute_service/test_keepalive.py": 2,
    "tests/framework/client/test_http_transport.py": 2,
    "tests/framework/client/test_requests.py": 1,
    "tests/framework/test_async_stream_batch.py": 1,
    "tests/framework/test_http_server.py": 3,
    "tests/framework/test_llm_lanes.py": 1,
    "tests/framework/test_logging.py": 1,
    "tests/framework/test_warm_child.py": 2,
    "tests/scripting/test__gates.py": 2,
    "tests/scripting/test_calc_functions.py": 1,
    "tests/scripting/test_ipc.py": 10,
    "tests/scripting/test_venv_sandbox.py": 1,
    "tests/scripting/test_venv_worker.py": 11,
    "tests/scripts/test_eval_scheduler.py": 2,
    "tests/writer/math/test_html_math_segment.py": 2,
}


def _expr_clock_derived(node: ast.AST, clock_names: set[str]) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Attribute) and func.attr in _CLOCK_ATTRS:
                return True
            if isinstance(func, ast.Name) and func.id in _CLOCK_FUNCS:
                return True
        if isinstance(child, ast.Name) and child.id in clock_names:
            return True
    return False


def _collect_clock_names(fn: ast.AST) -> set[str]:
    """Names in *fn* assigned from a real-clock expression (including differences)."""
    names: set[str] = set()
    for _ in range(4):
        before = len(names)
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and _expr_clock_derived(node.value, names):
                for target in node.targets:
                    for child in ast.walk(target):
                        if isinstance(child, ast.Name):
                            names.add(child.id)
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None and isinstance(node.target, ast.Name) and _expr_clock_derived(node.value, names):
                names.add(node.target.id)
        if len(names) == before:
            break
    return names


def _is_upper_bound_compare(compare: ast.Compare, clock_names: set[str]) -> bool:
    operands = [compare.left, *compare.comparators]
    # Bracket asserts (`before <= value <= after`) widen with scheduling delay instead of flaking.
    if len(compare.ops) >= 2 and _expr_clock_derived(operands[0], clock_names) and _expr_clock_derived(operands[-1], clock_names):
        return False
    for i, op in enumerate(compare.ops):
        if isinstance(op, (ast.Lt, ast.LtE)) and _expr_clock_derived(operands[i], clock_names):
            return True
    return False


def _wall_clock_assert_lines(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
            continue
        clock_names = _collect_clock_names(fn)
        for node in ast.walk(fn):
            if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare) and _is_upper_bound_compare(node.test, clock_names):
                lines.append(node.lineno)
    return sorted(lines)


def test_no_new_wall_clock_assertions() -> None:
    failures: list[str] = []
    for path in sorted(_REPO_TESTS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(_REPO_TESTS.parent).as_posix()
        lines = _wall_clock_assert_lines(tree)
        baseline = _WALL_CLOCK_BASELINE.get(rel, 0)
        if len(lines) > baseline:
            failures.append(f"{rel}:{lines[baseline]}: wall-clock upper-bound assertion (count {len(lines)}, baseline {baseline}); use a fake monotonic clock or an event instead")
    assert not failures, "New wall-clock assertions:\n" + "\n".join(failures)


def test_guard_detects_past_wall_clock_assertion_forms() -> None:
    """Regression proof: the elapsed-time assertion shapes from past fixes are flagged."""
    past_mistakes = (
        "import time\ndef test_x():\n    started = time.monotonic()\n    elapsed = time.monotonic() - started\n    assert elapsed < 2.0\n",
        "import time\ndef test_x():\n    start = time.perf_counter()\n    assert time.perf_counter() - start < 5\n",
        "import time\ndef test_x():\n    t0 = time.monotonic()\n    assert 0.5 <= time.monotonic() - t0 < 2.0\n",
    )
    for source in past_mistakes:
        assert _wall_clock_assert_lines(ast.parse(source)), source


def test_guard_ignores_non_clock_math_and_lower_bounds() -> None:
    safe_sources = (
        "def test_x():\n    duration = 3\n    assert duration < 5\n",
        "import time\ndef test_x():\n    started = time.monotonic()\n    assert time.monotonic() - started >= 0.5\n",
        "import time\ndef test_x():\n    started = time.monotonic()\n    assert started > 0\n",
        "import time\ndef test_x():\n    before = time.monotonic()\n    deadline = before + 0.2\n    after = time.monotonic()\n    assert before + 0.2 <= deadline <= after + 0.2\n",
    )
    for source in safe_sources:
        assert _wall_clock_assert_lines(ast.parse(source)) == [], source
