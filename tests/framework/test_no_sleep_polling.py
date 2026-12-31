# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ratchet guard: no new sleep-polling loops or ImportError-to-skip catches in tests.

Recurring mistake class (multiple Pomona maintenance batches): synchronization by
``time.sleep`` polling and by catching ``ImportError`` around production calls to
turn regressions into skips. Both patterns are invisible to the tests that use
them yet make suites load-sensitive and unable to fail. Legitimate polling of
external subprocess/socket output cannot always use an event on this build, so
existing occurrences are baselined per file below: counts may only shrink.
When you fix a baselined occurrence, lower its number in the same change.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO_TESTS = Path(__file__).resolve().parents[1]

# While-loops containing a .sleep() call, per file (AST count at ratchet introduction).
_SLEEP_POLL_BASELINE: dict[str, int] = {
    "tests/acp/test_acp_backend.py": 1,
    "tests/acp/test_acp_connection.py": 10,
    "tests/audio/test_kokoro_pool.py": 3,
    "tests/audio/test_recorder_service.py": 1,
    "tests/audio/test_stt_service.py": 4,
    "tests/audio/test_tts_models.py": 1,
    "tests/audio/test_tts_service.py": 4,
    "tests/calc/python/test_function_uno.py": 2,
    "tests/calc/python/test_geometric_recalc_uno.py": 2,
    "tests/calc/python/test_py_dag_chain_uno.py": 1,
    "tests/chatbot/test_audio_recorder.py": 1,
    "tests/chatbot/test_mock_llm_peer_sidebar_uno.py": 8,
    "tests/chatbot/test_mock_llm_sidebar_uno.py": 31,
    "tests/chatbot/test_panel_voice.py": 1,
    "tests/chatbot/test_peer_message_uno.py": 1,
    "tests/chatbot/test_web_research_deep.py": 1,
    "tests/compute_service/test_compute_service.py": 4,
    "tests/compute_service/test_formula_mirror.py": 1,
    "tests/compute_service/test_formula_pool.py": 2,
    "tests/compute_service/test_keepalive.py": 2,
    "tests/demo/test_demo_video_uno.py": 3,
    "tests/framework/test_async_stream.py": 1,
    "tests/framework/test_http_server.py": 7,
    "tests/framework/test_llm_lanes.py": 1,
    "tests/framework/test_managed_subprocess.py": 2,
    "tests/framework/test_warm_child.py": 4,
    "tests/framework/test_worker_pool.py": 5,
    "tests/mcp_server/test_long_running_concurrency.py": 1,
    "tests/mcp_server/test_mcp_protocol.py": 1,
    "tests/mcp_server/test_tunnel.py": 2,
    "tests/ppt_master/test_ppt_master_pptx_build.py": 3,
    "tests/scripting/test_venv_worker.py": 8,
    "tests/scripts/test_lo_kill.py": 1,
    "tests/scripts/test_lo_paths.py": 1,
    "tests/scripts/test_lo_profile.py": 1,
    "tests/scripts/test_uno_parallel.py": 1,
    "tests/writer/locale/test_harper.py": 2,
    "tests/writer/test_editselection.py": 1,
}

# `except ImportError:` handlers that call pytest.skip, per file.
_IMPORT_SKIP_BASELINE: dict[str, int] = {"tests/calc/test_navigation.py": 3, "tests/scripting/test_generate_tool_proxies.py": 1, "tests/scripts/test_benchmark_compute_service.py": 1}


def _is_sleep_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "sleep"


def _is_skip_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "skip"


def _is_import_error_type(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "ImportError"
    if isinstance(node, ast.Tuple):
        return any(isinstance(e, ast.Name) and e.id == "ImportError" for e in node.elts)
    return False


def _counts_for(path: Path) -> tuple[int, int]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return 0, 0
    sleeps = skips = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.While) and any(_is_sleep_call(s) for s in ast.walk(node)):
            sleeps += 1
        elif isinstance(node, ast.ExceptHandler) and _is_import_error_type(node.type) and any(_is_skip_call(s) for s in ast.walk(node)):
            skips += 1
    return sleeps, skips


def test_no_new_sleep_polling_or_import_error_skips() -> None:
    failures: list[str] = []
    for path in sorted(_REPO_TESTS.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(_REPO_TESTS.parent).as_posix()
        sleeps, skips = _counts_for(path)
        if sleeps > _SLEEP_POLL_BASELINE.get(rel, 0):
            failures.append(f"{rel}: {sleeps} sleep-polling loops (baseline {_SLEEP_POLL_BASELINE.get(rel, 0)}); use threading.Event/Condition synchronization instead of time.sleep polling")
        if skips > _IMPORT_SKIP_BASELINE.get(rel, 0):
            failures.append(f"{rel}: {skips} except-ImportError-to-skip catches (baseline {_IMPORT_SKIP_BASELINE.get(rel, 0)}); use pytest.importorskip at the test boundary instead")
    assert not failures, "New timing/skip anti-patterns:\n" + "\n".join(failures)
