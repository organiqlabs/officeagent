# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Ratchet guard: broad ``except`` handlers must not swallow errors silently.

Recurring mistake class: a broad ``except Exception`` (bare or
``BaseException``) falls back to a default, ``pass``, ``continue``, or a
silent assignment with no logging call and no re-raise. Those sites hide
probe, fallback, and read failures from tests and diagnostics; unattended
agents copied the nearest silent handler.

Existing occurrences are baselined per file below: counts may only shrink.
When you fix a baselined handler, lower its number in the same change.
A handler that logs (``log.*``) or raises is not counted; narrow handlers
(catching a specific exception type) are outside this rule.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_ROOTS = (_REPO / "plugin", _REPO / "compute_service")
_SKIP_DIRS = {"contrib", "lib"}

# Broad except handlers whose body has no logging/raising call and no calls at
# all (pure fallback/continuation), per file (AST count at ratchet introduction).
_SILENT_EXCEPT_BASELINE: dict[str, int] = {
    "compute_service/worker_stdio.py": 2,
    "plugin/audio/kokoro_worker.py": 4,
    "plugin/audio/silence_detector.py": 1,
    "plugin/calc/charts.py": 1,
    "plugin/calc/navigation.py": 1,
    "plugin/calc/python/editor_context_menu.py": 1,
    "plugin/calc/python/formula_edit.py": 1,
    "plugin/calc/python/image_egress.py": 2,
    "plugin/calc/python/spill.py": 1,
    "plugin/calc/python/workbook_lifecycle.py": 3,
    "plugin/chatbot/audio_recorder.py": 1,
    "plugin/chatbot/config_ui_helpers.py": 1,
    "plugin/chatbot/dialogs.py": 2,
    "plugin/chatbot/panel.py": 1,
    "plugin/chatbot/panel_voice.py": 1,
    "plugin/chatbot/rich_text_paste.py": 1,
    "plugin/chatbot/settings_fields.py": 1,
    "plugin/chatbot/sidebar_test_hooks.py": 1,
    "plugin/chatbot/web_research.py": 1,
    "plugin/doc/compound_undo.py": 1,
    "plugin/doc/document_file_tools.py": 1,
    "plugin/doc/document_helpers.py": 1,
    "plugin/doc/paragraph_search.py": 1,
    "plugin/doc/peer_message.py": 1,
    "plugin/doc/text_helpers.py": 3,
    "plugin/draw/bridge.py": 1,
    "plugin/draw/designs.py": 1,
    "plugin/embeddings/venv/embeddings_sqlite.py": 1,
    "plugin/embeddings/venv/embeddings_zvec.py": 1,
    "plugin/framework/client/base_provider_shim.py": 1,
    "plugin/framework/client/http_transport.py": 1,
    "plugin/framework/client/llm_client.py": 1,
    "plugin/framework/client/response_normalizers.py": 1,
    "plugin/framework/frame_session.py": 2,
    "plugin/framework/gc_policy.py": 1,
    "plugin/framework/ipc.py": 2,
    "plugin/framework/logging.py": 12,
    "plugin/framework/menu_icon_dpi.py": 1,
    "plugin/framework/stream_batch.py": 1,
    "plugin/framework/thread_guard.py": 2,
    "plugin/framework/uno_context.py": 1,
    "plugin/framework/uno_listeners.py": 1,
    "plugin/framework/warm_child.py": 1,
    "plugin/notebook/writer_importer.py": 1,
    "plugin/scripting/calc_range.py": 1,
    "plugin/scripting/venv/calc_functions_a_c.py": 1,
    "plugin/scripting/venv/calc_functions_i_m.py": 2,
    "plugin/scripting/venv/duckdb_sql.py": 1,
    "plugin/scripting/venv/forecast.py": 1,
    "plugin/scripting/venv/optional_import.py": 1,
    "plugin/scripting/venv/text_analytics.py": 4,
    "plugin/scripting/venv/to_wire.py": 1,
    "plugin/scripting/venv/units.py": 1,
    "plugin/scripting/venv/venv_sandbox.py": 2,
    "plugin/scripting/venv/worker_harness.py": 1,
    "plugin/testing/platform_diag.py": 1,
    "plugin/vision/venv/vision_paddle.py": 1,
    "plugin/writer/edit_review.py": 2,
    "plugin/writer/inline_review.py": 8,
    "plugin/writer/locale/ai_grammar_proofreader.py": 1,
    "plugin/writer/locale/grammar_obs.py": 2,
    "plugin/writer/locale/harper.py": 1,
    "plugin/writer/range_copy.py": 3,
    "plugin/writer/review_click_popup.py": 3,
    "plugin/writer/review_scan.py": 8,
    "plugin/writer/shape_text_search.py": 1,
    "plugin/writer/specialized/bookmarks.py": 1,
    "plugin/writer/specialized/comments.py": 2,
    "plugin/writer/specialized/fields.py": 1,
    "plugin/writer/specialized/indexes.py": 1,
    "plugin/writer/style_values.py": 1,
}


def _is_broad_handler(node: ast.ExceptHandler) -> bool:
    """True for bare except, Exception, BaseException, or a tuple containing either."""
    handler_type = node.type
    if handler_type is None:
        return True
    if isinstance(handler_type, ast.Name):
        names = [handler_type.id]
    elif isinstance(handler_type, ast.Tuple):
        names = [elt.id for elt in handler_type.elts if isinstance(elt, ast.Name)]
    else:
        return False
    return any(name in ("Exception", "BaseException") for name in names)


def _is_silent_handler_body(body: list[ast.stmt]) -> bool:
    """True when the handler neither logs/raises nor calls any helper."""
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, (ast.Call, ast.Raise)):
                return False
    return True


def _silent_broad_handler_lines(tree: ast.AST) -> list[int]:
    lines: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and _is_broad_handler(node) and _is_silent_handler_body(node.body):
            lines.append(node.lineno)
    return sorted(lines)


def _silent_handler_counts(path: Path) -> int:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return 0
    return len(_silent_broad_handler_lines(tree))


def test_no_new_silent_broad_exception_handlers() -> None:
    failures: list[str] = []
    for root in _ROOTS:
        for path in sorted(root.rglob("*.py")):
            if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
                continue
            rel = path.relative_to(_REPO).as_posix()
            count = _silent_handler_counts(path)
            baseline = _SILENT_EXCEPT_BASELINE.get(rel, 0)
            if count > baseline:
                failures.append(f"{rel}: {count} silent broad except handler(s) (baseline {baseline}); call log.exception/log.warning with the exception, or raise instead")
    assert not failures, "New silent exception swallowing:\n" + "\n".join(failures)


def test_guard_detects_past_silent_fallback_forms() -> None:
    """Regression proof: the handler shapes from past fixes are flagged."""
    past_mistakes = (
        # lancedb final-count fallback and zvec dimension probe before logging was added.
        "try:\n    final_count = len(tbl)\nexcept Exception:\n    final_count = indexed\n",
        # lancedb fallback delete before log.warning was added.
        "try:\n    tbl.delete(filter_expr)\nexcept Exception:\n    pass\n",
        "try:\n    probe_dim()\nexcept Exception:\n    continue\n",
        "try:\n    read()\nexcept BaseException:\n    value = None\n",
        "try:\n    read()\nexcept:\n    return None\n",
    )
    for source in past_mistakes:
        assert _silent_broad_handler_lines(ast.parse(source)), source


def test_guard_ignores_logged_raised_and_narrow_handlers() -> None:
    safe_sources = ('try:\n    read()\nexcept Exception as exc:\n    log.warning("failed: %s", exc)\n    return None\n', 'try:\n    read()\nexcept Exception as exc:\n    raise RuntimeError("no page") from exc\n', "try:\n    read()\nexcept ValueError:\n    return None\n")
    for source in safe_sources:
        assert _silent_broad_handler_lines(ast.parse(source)) == [], source
