# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO tests for math_run_symbolic Writer recording: pending-review note in Record/Wait."""

from typing import Any
from unittest.mock import patch

from plugin.app import get_tools
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import TestingFactory, with_native_doc


@native_test
@with_native_doc("writer")
def test_symbolic_math_recorded_insert_flags_pending_review_uno(ctx: Any, doc: Any) -> None:
    """A recorded symbolic insert carries tracked/pending_review + the do-not-resolve note (FU-RECORD-STYLE-7)."""
    text = doc.getText()
    cursor = text.createTextCursor()
    text.insertString(cursor, "Result: ", False)
    tctx = TestingFactory.create_context(doc=doc, ctx=ctx, env="native")
    tool = get_tools().get("math_run_symbolic")

    fake_result = {"status": "ok", "helper": "symbolic_simplify", "latex": "2 x", "text": "2 x"}
    with patch("plugin.calc.symbolic_math.run_domain", return_value=dict(fake_result)), patch("plugin.framework.queue_executor.main.call", side_effect=lambda fn, *a, **k: fn(*a, **k)):
        for mode in ("record", "wait"):
            with patch("plugin.writer.recorded_edit.get_agent_edit_review_mode", return_value=mode):
                result = tool.execute_safe(tctx, helper="symbolic_simplify", params={"expression": "2*x"})
            assert result["status"] == "ok", result
            assert result["tracked"] is True and result["pending_review"] is True, result
            assert result["review_mode"] == mode, result
            assert "pending the user's review" in result["message"], result

    assert doc.getRedlines().getCount() == 2
