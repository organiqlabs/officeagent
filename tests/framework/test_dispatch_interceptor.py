# WriterAgent - tests for plugin.framework.dispatch_interceptor.
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from plugin.framework.dispatch_interceptor import (
    OfficeAgentDispatchInterceptor,
    install_dispatch_interceptor,
    release_dispatch_interceptor,
)


def _url(complete: str) -> SimpleNamespace:
    return SimpleNamespace(Complete=complete)


def test_handler_takes_over_its_exact_url():
    sentinel = object()
    interceptor = OfficeAgentDispatchInterceptor({".uno:Probe": lambda url, _target, _flags: sentinel})
    assert interceptor.queryDispatch(_url(".uno:Probe"), "", 0) is sentinel


def test_unhandled_url_forwards_to_master():
    sentinel = object()
    master = MagicMock()
    master.queryDispatch.return_value = sentinel
    interceptor = OfficeAgentDispatchInterceptor({".uno:Probe": lambda *_a: object()})
    interceptor.setMasterDispatchProvider(master)
    assert interceptor.getMasterDispatchProvider() is master
    assert interceptor.queryDispatch(_url(".uno:Save"), "_blank", 4) is sentinel
    master.queryDispatch.assert_called_once()


def test_handler_returning_none_falls_through_to_master():
    master = MagicMock()
    master.queryDispatch.return_value = "master-dispatch"
    interceptor = OfficeAgentDispatchInterceptor({".uno:Probe": lambda *_a: None})
    interceptor.setMasterDispatchProvider(master)
    assert interceptor.queryDispatch(_url(".uno:Probe"), "", 0) == "master-dispatch"


def test_failing_handler_falls_through_instead_of_breaking_dispatch():
    def boom(*_a: object) -> object:
        raise RuntimeError("handler broke")

    master = MagicMock()
    master.queryDispatch.return_value = "master-dispatch"
    interceptor = OfficeAgentDispatchInterceptor({".uno:Probe": boom})
    interceptor.setMasterDispatchProvider(master)
    assert interceptor.queryDispatch(_url(".uno:Probe"), "", 0) == "master-dispatch"


def test_slave_provider_is_the_forwarding_target():
    # The frame registers the previous chain via setSlaveDispatchProvider.
    master = MagicMock()
    master.queryDispatch.return_value = "slave-dispatch"
    interceptor = OfficeAgentDispatchInterceptor()
    interceptor.setSlaveDispatchProvider(master)
    assert interceptor.getSlaveDispatchProvider() is master
    assert interceptor.queryDispatch(_url(".uno:Save"), "", 0) == "slave-dispatch"


def test_no_master_and_no_handler_returns_none():
    interceptor = OfficeAgentDispatchInterceptor()
    assert interceptor.queryDispatch(_url(".uno:Save"), "", 0) is None
    interceptor.setMasterDispatchProvider(MagicMock())
    interceptor.releaseDispatchProvider()
    assert interceptor.getMasterDispatchProvider() is None


def test_query_dispatches_maps_each_request():
    interceptor = OfficeAgentDispatchInterceptor({".uno:A": lambda *_a: "a-dispatch"})
    master = MagicMock()
    master.queryDispatch.return_value = "master"
    interceptor.setMasterDispatchProvider(master)
    requests = (
        SimpleNamespace(FeatureURL=_url(".uno:A"), FrameName="", SearchFlags=0),
        SimpleNamespace(FeatureURL=_url(".uno:B"), FrameName="", SearchFlags=0),
    )
    assert interceptor.queryDispatches(requests) == ("a-dispatch", "master")


def test_install_and_release_call_frame_registration():
    frame = MagicMock()
    interceptor = install_dispatch_interceptor(frame, {})
    assert interceptor is not None
    frame.registerDispatchProviderInterceptor.assert_called_once_with(interceptor)
    release_dispatch_interceptor(frame, interceptor)
    frame.releaseDispatchProviderInterceptor.assert_called_once_with(interceptor)


def test_install_without_frame_support_returns_none():
    assert install_dispatch_interceptor(None, {}) is None
    assert install_dispatch_interceptor(object(), {}) is None
    release_dispatch_interceptor(None, object())
    release_dispatch_interceptor(object(), None)


def test_frame_session_registers_and_releases_interceptor():
    from unittest.mock import patch

    from plugin.framework.frame_session import FrameSession

    frame = MagicMock()
    frame.getController.return_value = None
    session = FrameSession(frame)
    with patch("plugin.framework.uno_listeners.HAVE_UNO", True):
        session.install()
        interceptor = session.dispatch_interceptor()
        assert interceptor is not None
        frame.registerDispatchProviderInterceptor.assert_called_once_with(interceptor)
        session.install()
        # Second install on the same frame does not register a second interceptor.
        frame.registerDispatchProviderInterceptor.assert_called_once()
        session.release_listeners()
    frame.releaseDispatchProviderInterceptor.assert_called_once_with(interceptor)
    assert session.dispatch_interceptor() is None
