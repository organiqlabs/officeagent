# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ratchet guard: no new wall-clock elapsed assertions in tests.

Recurring mistake class: asserting real elapsed time (``time.monotonic() -
started < X`` / ``elapsed < X``) grades scheduler and host load, not the
contract under test, and flakes under CI pressure. Prove the contract
structurally instead: bounded joins, events, or a fake monotonic clock.

Existing occurrences are baselined per file below (counts may only shrink);
fix one and lower its number in the same change.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_TESTS = Path(__file__).resolve().parents[1]

# Wall-clock elapsed asserts per file (AST count at guard introduction).
_BASELINE: dict[str, int] = {
    "tests/acp/test_acp_connection.py": 4,
    "tests/calc/test_spreadsheet_import_ingest.py": 1,
    "tests/chatbot/test_eval_dashboard_ui.py": 1,
    "tests/chatbot/test_mock_llm_sidebar_uno.py": 1,
    "tests/chatbot/test_web_pages.py": 1,
    "tests/compute_service/test_compute_service.py": 4,
    "tests/compute_service/test_formula_pool.py": 3,
    "tests/compute_service/test_keepalive.py": 2,
    "tests/framework/client/test_http_transport.py": 2,
    "tests/framework/client/test_requests.py": 1,
    "tests/framework/test_async_stream_batch.py": 2,
    "tests/framework/test_llm_lanes.py": 1,
    "tests/framework/test_logging.py": 1,
    "tests/framework/test_warm_child.py": 2,
    "tests/scripting/test__gates.py": 2,
    "tests/scripting/test_ipc.py": 10,
    "tests/scripting/test_venv_sandbox.py": 2,
    "tests/scripting/test_venv_worker.py": 14,
    "tests/writer/math/test_html_math_segment.py": 2,
}


def _is_monotonic_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "monotonic"


def _is_elapsed_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        return _is_monotonic_call(node.left) or _is_monotonic_call(node.right)
    return isinstance(node, ast.Name) and "elapsed" in node.id


def _elapsed_asserts(tree: ast.AST) -> int:
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare):
            compared = [node.test.left, *node.test.comparators]
            if any(_is_elapsed_expr(part) for part in compared):
                count += 1
    return count


def test_no_new_wall_clock_elapsed_asserts() -> None:
    failures: list[str] = []
    for path in sorted(_REPO_TESTS.rglob("*.py")):
        rel = path.relative_to(_REPO_TESTS.parent).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        found = _elapsed_asserts(tree)
        baseline = _BASELINE.get(rel, 0)
        if found > baseline:
            failures.append(f"{rel}: {found} wall-clock elapsed asserts (baseline {baseline}); use a fake monotonic clock or a structural proof (bounded join/event) instead")
    assert not failures, "New wall-clock elapsed asserts:\n" + "\n".join(failures)
