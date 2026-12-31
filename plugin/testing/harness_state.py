# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Process-wide native-test harness state and its recycle/hook helpers.

This state lives in the plugin package (shipped only with tests) so
``plugin/testing_runner.py`` never imports ``tests/testing_utils``: the
runner records the keeper document, drops per-office document pools on
recycle, reinstalls office hooks on the fresh office, and flags notebook
suites here, while ``tests/testing_utils`` reads and writes the same
``STATE``/``NATIVE_DOC_POOL`` objects through local aliases.
"""

from __future__ import annotations

from typing import Any


class NativeDocPool(dict[Any, Any]):
    """Pool for native LibreOffice documents, tracking clean state across tests."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.clean_doc_ids: set[int] = set()

    def clear(self) -> None:
        super().clear()
        self.clean_doc_ids.clear()

    def mark_clean(self, doc: Any, clean: bool = True) -> None:
        if clean:
            self.clean_doc_ids.add(id(doc))
        else:
            self.clean_doc_ids.discard(id(doc))

    def is_clean(self, doc: Any) -> bool:
        return id(doc) in self.clean_doc_ids


NATIVE_DOC_POOL: NativeDocPool = NativeDocPool()


class HarnessState:
    """Process-wide leftover / keeper flags shared across both runner aliases.

    Leftover paste Writers are never closed because ``close(True)`` hangs 30s on Windows.
    """

    keeper_uid: str
    keeper_doc: Any
    leftover_open: int
    hidden_open_bitmap: bool
    notebook_host: bool
    math_ole_uids: set[str]
    __slots__: tuple[str, ...] = ("keeper_uid", "keeper_doc", "leftover_open", "hidden_open_bitmap", "notebook_host", "math_ole_uids")

    def __init__(self) -> None:
        self.keeper_uid = ""
        self.keeper_doc = None
        self.leftover_open = 0
        self.hidden_open_bitmap = False
        self.notebook_host = False
        self.math_ole_uids = set()


STATE = HarnessState()


def set_harness_keeper_uid(uid: str, doc: Any = None) -> None:
    """Record the hidden keeper Writer (uid + doc) for later setActiveFrame."""
    uid_s = str(uid or "")
    if uid_s == "-":
        uid_s = ""
    STATE.keeper_uid = uid_s
    STATE.keeper_doc = doc if uid_s else None


def forget_office_documents() -> None:
    """Clear pooled documents, cached leftover count, per-office Windows flags, and dead-office registries after office recycle.

    The runner calls this when it replaces soffice, because the new office holds none of the
    old documents, restarts RuntimeUID numbering (so stale Math-OLE uids would skip unrelated
    closes), has not hit the system-bitmap error (so Hidden opens should run again), and needs
    fresh GlobalEventBroadcaster listeners.
    """
    NATIVE_DOC_POOL.clear()
    STATE.leftover_open = 0
    STATE.hidden_open_bitmap = False
    STATE.math_ole_uids.clear()
    # Lazy imports: this module is loaded by lightweight unit tests that never import Calc.
    from plugin.calc.python import editor_context_menu, workbook_lifecycle
    from plugin.calc.python.workbook_state import WorkbookState
    from plugin.doc import document_helpers
    from plugin.framework import scratch_writer
    from plugin.notebook import notebook_controls
    from plugin.writer import review_view_attachment

    workbook_lifecycle.reset_for_tests()
    editor_context_menu.reset_for_tests()
    notebook_controls.reset_for_tests()
    document_helpers.reset_for_tests()
    review_view_attachment.reset_for_tests()
    WorkbookState.reset_for_tests()
    scratch_writer.reset_for_tests()


def reinstall_office_hooks_for_tests(ctx: Any) -> None:
    """Re-install every office-scoped UNO hook after ``forget_office_documents()``."""
    from plugin.doc.document_helpers import reinstall_open_doc_types_listener
    from plugin.menu_handlers import install_office_hooks
    from plugin.writer.review_view_attachment import install as install_review_view_attachment

    install_office_hooks(ctx)
    reinstall_open_doc_types_listener()
    install_review_view_attachment(ctx)


def set_windows_notebook_host(on: bool) -> None:
    """Use a separate pooled Writer for notebook UNO suites so form-run state does not leak."""
    STATE.notebook_host = bool(on)


__all__ = ["NATIVE_DOC_POOL", "STATE", "HarnessState", "NativeDocPool", "forget_office_documents", "reinstall_office_hooks_for_tests", "set_harness_keeper_uid", "set_windows_notebook_host"]
