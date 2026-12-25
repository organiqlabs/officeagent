# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""One dispatch table for debug_sidebar operations.

Handlers take ``(listener, op)`` and return True when they handled the op.
Subsystem modules register at import; ``sidebar_test_hooks`` registers the
remaining ops and dispatches every command through :func:`dispatch_debug_op`.
"""

from __future__ import annotations

from typing import Any, Callable

OpHandler = Callable[[Any, str], bool]

_OP_HANDLERS: list[OpHandler] = []


def register_op_handler(fn: OpHandler) -> OpHandler:
    _OP_HANDLERS.append(fn)
    return fn


def dispatch_debug_op(listener: Any, op: str) -> bool:
    for handler in _OP_HANDLERS:
        if handler(listener, op):
            return True
    return False
