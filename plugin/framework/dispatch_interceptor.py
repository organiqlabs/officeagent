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
"""``XDispatchProviderInterceptor`` registered on a frame.

LibreOffice resolves every ``.uno:`` command through the frame's dispatch
provider chain. Registering an interceptor lets OfficeAgent answer specific
command URLs itself while every other command falls through to the master
provider LibreOffice hands us in ``setMasterDispatchProvider``. A handler
returns a dispatch object to take over the command, or ``None`` to pass the
command on to the master unchanged.

Registration lives on the frame (``registerDispatchProviderInterceptor``,
``com.sun.star.frame.XFrame``), not the controller, so it covers every view
of the document in that window and is removed with
``releaseDispatchProviderInterceptor`` when the owner goes away.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

import unohelper
from com.sun.star.frame import XDispatchProviderInterceptor

log = logging.getLogger(__name__)

# A dispatch handler: (url, target frame name, search flags) -> dispatch or
# None to fall through to the master provider.
DispatchHandler = Callable[[str, str, int], Any]


class OfficeAgentDispatchInterceptor(unohelper.Base, XDispatchProviderInterceptor):  # type: ignore[misc, valid-type]
    """Forwarding interceptor with an exact-URL handler registry."""

    handlers: dict[str, DispatchHandler]
    _master: Any

    def __init__(self, handlers: dict[str, DispatchHandler] | None = None) -> None:
        super().__init__()
        self.handlers = dict(handlers) if handlers else {}
        self._master = None

    def setMasterDispatchProvider(self, NewSupplier: Any) -> None:  # noqa: N802, N803 -- UNO signature
        self._master = NewSupplier

    def getMasterDispatchProvider(self) -> Any:  # noqa: N802 -- UNO signature
        return self._master

    def setSlaveDispatchProvider(self, NewDispatchProvider: Any) -> None:  # noqa: N802, N803 -- UNO signature
        # The frame hands the previous provider chain over under this name;
        # it is the provider unhandled commands forward to.
        self._master = NewDispatchProvider

    def getSlaveDispatchProvider(self) -> Any:  # noqa: N802 -- UNO signature
        return self._master

    def releaseDispatchProvider(self) -> None:  # noqa: N802 -- UNO signature
        self._master = None

    def queryDispatch(self, URL: Any, TargetFrameName: str, SearchFlags: int) -> Any:  # noqa: N802, N803 -- UNO signature
        url = str(getattr(URL, "Complete", "") or "")
        handler = self.handlers.get(url)
        if handler is not None:
            try:
                dispatch = handler(url, TargetFrameName, SearchFlags)
            except Exception:
                log.exception("dispatch interceptor handler failed for %s", url)
                dispatch = None
            if dispatch is not None:
                return dispatch
        if self._master is not None:
            return self._master.queryDispatch(URL, TargetFrameName, SearchFlags)
        return None

    def queryDispatches(self, Requests: Any) -> Any:  # noqa: N802, N803 -- UNO signature
        return tuple(self.queryDispatch(req.FeatureURL, req.FrameName, req.SearchFlags) for req in Requests)


def install_dispatch_interceptor(frame: Any, handlers: dict[str, DispatchHandler] | None = None) -> Any:
    """Register an interceptor on *frame*; returns it, or None when unsupported."""
    if frame is None or not hasattr(frame, "registerDispatchProviderInterceptor"):
        return None
    interceptor = OfficeAgentDispatchInterceptor(handlers)
    frame.registerDispatchProviderInterceptor(interceptor)
    return interceptor


def release_dispatch_interceptor(frame: Any, interceptor: Any) -> None:
    """Remove a previously installed interceptor from *frame*."""
    if frame is None or interceptor is None or not hasattr(frame, "releaseDispatchProviderInterceptor"):
        return
    frame.releaseDispatchProviderInterceptor(interceptor)
