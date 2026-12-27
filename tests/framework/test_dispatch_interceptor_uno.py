# WriterAgent - XDispatchProviderInterceptor against a live Writer frame.
from __future__ import annotations

from typing import Any

import unohelper
from com.sun.star.frame import XDispatch
from com.sun.star.util import URL

from plugin.framework.dispatch_interceptor import install_dispatch_interceptor, release_dispatch_interceptor
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


class _ProbeDispatch(unohelper.Base, XDispatch):  # type: ignore[misc, valid-type]
    def __init__(self) -> None:
        super().__init__()
        self.dispatched: list[Any] = []

    def dispatch(self, aEvent: Any, aArgs: Any) -> None:
        self.dispatched.append((aEvent, aArgs))

    def addStatusListener(self, aControl: Any, aURL: Any) -> None:
        pass

    def removeStatusListener(self, aControl: Any, aURL: Any) -> None:
        pass


@native_test
@with_native_doc("writer")
def test_dispatch_interceptor_takes_over_and_forwards(ctx, doc):
    frame = doc.getCurrentController().getFrame()
    probe = _ProbeDispatch()
    interceptor = install_dispatch_interceptor(frame, {".uno:WriterAgentProbe": lambda *_a: probe})
    assert interceptor is not None
    try:
        url = URL()
        url.Complete = ".uno:WriterAgentProbe"
        dispatch = frame.queryDispatch(url, "", 0)
        assert dispatch is not None
        dispatch.dispatch(url, ())
        assert len(probe.dispatched) == 1

        # A command with no handler still runs through the previous provider
        # chain: SelectAll via DispatchHelper selects the inserted text.
        text = doc.getText()
        cursor = text.createTextCursor()
        text.insertString(cursor, "probe text", False)
        from plugin.framework.uno_context import execute_dispatch

        execute_dispatch(ctx, doc.getCurrentController(), ".uno:SelectAll")
        view_cursor = doc.getCurrentController().getViewCursor()
        assert view_cursor.getString() == "probe text"
    finally:
        release_dispatch_interceptor(frame, interceptor)
