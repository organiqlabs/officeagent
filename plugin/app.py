"""OfficeAgent extension state and bootstrap entry (import-only; no plugin.main).

``bind_writeragent`` stores the finish hook from the pythonloader exec module.
``plugin.main.bind()`` runs at pythonloader import and from the pytest autouse
fixture in ``tests/conftest.py``. ``bootstrap()`` raises
``WriterAgentException`` with code ``BOOTSTRAP_FAILED`` until that bind, and
``get_services()``/``get_tools()`` raise the same code until ``bootstrap()``
has run: bootstrapping is explicit at entry points (Jobs.xcu, dispatch,
panel/test hosts), never a getter side effect.

Out-of-office hosts that run outside LibreOffice bind ``writeragent_finish``
instead: it builds the same services, tools and modules with no UNO-only
pieces, which the pythonloader entry passes in as optional hooks. See
``samples/out_of_office_host.py``.
"""

from __future__ import annotations

import importlib.util
import logging
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from plugin.framework.module_base import ModuleBase
    from plugin.framework.service import ServiceRegistry
    from plugin.framework.tool import ToolRegistry

from plugin.bootstrap import bootstrap_extension
from plugin.framework import i18n
from plugin.framework.constants import EXTENSION_ID_WRITERAGENT
from plugin.framework.errors import WriterAgentException
from plugin.framework.main_shared import get_action_handler, get_static_menu_text, report_action_failure

log = logging.getLogger(__name__)

_services: Any = None
_tools: ToolRegistry | None = None
_modules: list[ModuleBase] = []
_terminate_listener: Any | None = None
_finish: Callable[[Any], None] | None = None
_prompt_hooks: Callable[[], None] | None = None

_TESTS_AVAILABLE: bool | None = None


def bind_writeragent(*, finish: Callable[[Any], None], register_prompt_hooks: Callable[[], None] | None = None) -> None:
    """Register OfficeAgent finish hooks from the pythonloader module (first call wins)."""
    global _finish, _prompt_hooks
    if _finish is not None:
        return
    _finish = finish
    _prompt_hooks = register_prompt_hooks


def is_bound() -> bool:
    """True when a finish handler was registered via bind_writeragent."""
    return _finish is not None


def writeragent_finish(
    ctx: Any = None,
    *,
    install_terminate_listener: Callable[[Any], None] | None = None,
    subscribe_menu_updates: Callable[[Any], None] | None = None,
    post_apply_menu_icons: Callable[[], None] | None = None,
    register_core_handlers: Callable[[], None] | None = None,
    arm_webview_probe: Callable[[], None] | None = None,
    config_path: str | Path | None = None,
    service_registry: ServiceRegistry | None = None,
    document_service: Any | None = None,
    extra_modules: Iterable[ModuleBase] | None = None,
) -> None:
    """UNO-free bootstrap finish: services, tools and modules, no LibreOffice hooks.

    Bind it directly for an out-of-office host:
    ``bind_writeragent(finish=writeragent_finish)``. The pythonloader entry
    (``plugin.main``) passes its UNO pieces as the optional hooks above;
    each hook is skipped when not supplied. Deferred imports keep this
    module's import-only surface free of bootstrap weight until called.

    Hosts with their own infrastructure pass ``service_registry`` (adopted
    as-is instead of a fresh registry; names the host already registered
    win over the finish defaults below), ``document_service`` (the instance
    registered as ``"document"`` instead of the in-tree ``DocumentService``),
    and/or ``extra_modules`` (host ``ModuleBase`` instances initialized
    against the adopted registry after the in-tree modules load, then
    started like them) — typically via ``functools.partial``:
    ``bind_writeragent(finish=partial(writeragent_finish, service_registry=…))``.
    """
    from plugin import bootstrap as bootstrap_mod
    from plugin.framework.event_bus import get_event_bus
    from plugin.framework.module_base import ModuleLoader
    from plugin.framework.queue_executor import Policy, main
    from plugin.framework.service import ServiceRegistry
    from plugin.framework.tool import ToolRegistry
    from plugin.writeragent_hooks import register_writeragent_tool_filters

    services = service_registry if service_registry is not None else ServiceRegistry()
    set_services(services)
    if ctx is not None and "uno" not in services:
        services.register("uno", ctx)

    # Out-of-office hosts pass their writeragent.json location here (or via
    # bootstrap(config_path=...), which inits config before this finish runs);
    # modules loaded below may read config during load.
    if config_path is not None:
        from plugin.framework.config import init_config

        init_config(config_path=config_path)

    # Skip terminate listener when running under the eval harness.
    # The eval client already has a remote Desktop; this listener would
    # shut down client subprocesses on office teardown.
    if install_terminate_listener is not None and main.policy is not Policy.eval_harness:
        install_terminate_listener(ctx)

    if "document" not in services:
        if document_service is None:
            from plugin.doc.document_helpers import DocumentService

            document_service = DocumentService()
        services.register("document", document_service)
    if "events" not in services:
        services.register("events", get_event_bus())

    tools = ToolRegistry(services)
    set_tools(tools)
    register_writeragent_tool_filters(tools)
    if "tools" not in services:
        services.register("tools", tools)
    if "main_thread" not in services:
        services.register("main_thread", main)

    bootstrap_mod.mark_initialized()

    module_phase_failed = False
    try:
        new_modules = ModuleLoader.load_modules(services)
    except Exception as exc:
        module_phase_failed = True
        log.exception("bootstrap failed while loading modules")
        bootstrap_mod.set_bootstrap_error(exc)
        # Module load failure marks uninitialized when no module loaded, so bootstrap can retry.
        # Drop the half-built registries too: get_services()/get_tools() only retry
        # bootstrap while the globals are None, so publishing them here would
        # serve the half-built pair instead of the retry this branch promises.
        if not loaded_modules():
            _clear_published()
            bootstrap_mod.mark_uninitialized()
            return
    else:
        _extend_loaded_modules(new_modules)
        # Host modules initialize against the adopted registry after the
        # in-tree set, then join the same start_background pass below. A
        # failed host module is omitted like a failed in-tree one.
        for mod in extra_modules or ():
            try:
                mod.initialize(services)
            except Exception as exc:
                module_phase_failed = True
                log.exception("host module %s failed to initialize", getattr(mod, "name", "?"))
                if bootstrap_mod.bootstrap_error() is None:
                    bootstrap_mod.set_bootstrap_error(exc)
                continue
            _extend_loaded_modules([mod])

    for mod in loaded_modules():
        try:
            mod.start_background(services)
        except Exception as exc:
            module_phase_failed = True
            log.exception("start_background failed for module %s", getattr(mod, "name", "?"))
            if bootstrap_mod.bootstrap_error() is None:
                bootstrap_mod.set_bootstrap_error(exc)

    try:
        if subscribe_menu_updates is not None:
            subscribe_menu_updates(services)

        # Pre-load icons into ImageManager so first menu display has them.
        # Eval harness is headless with no VCL pump — posting icons to "main"
        # trips the UNO thread guard and can segfault soffice (issue #402 family).
        if post_apply_menu_icons is not None and main.policy is Policy.production:
            from plugin.framework.worker_pool import run_in_background

            run_in_background(post_apply_menu_icons)

        # Headless eval connects via UNO pipe; menu/context-menu install
        # calls get_desktop() in this process and can segfault soffice.
        if main.policy is not Policy.eval_harness:
            if register_core_handlers is not None:
                register_core_handlers()

            # Pre-arm webview probe for Monaco only outside headless eval harness.
            if arm_webview_probe is not None:
                try:
                    arm_webview_probe()
                except Exception:
                    log.exception("bootstrap: failed to arm webview probe at startup")
    except Exception as exc:
        log.exception("bootstrap failed after the init flag was set")
        if bootstrap_mod.bootstrap_error() is None:
            bootstrap_mod.set_bootstrap_error(exc)
        return

    if not module_phase_failed:
        bootstrap_mod.clear_bootstrap_error()


def bootstrap(ctx: Any | None = None, *, config_path: str | Path | None = None) -> None:
    """Build the service container and modules.

    Jobs.xcu triggers this on OnStartApp so the MCP server starts in headless mode.
    Out-of-office hosts pass ``config_path`` (their writeragent.json) when no
    UNO context can resolve the LibreOffice user profile path.
    """
    if _finish is None:
        raise WriterAgentException("OfficeAgent bootstrap is not bound to a finish handler.", code="BOOTSTRAP_FAILED")
    bootstrap_extension(ctx, extension_id=EXTENSION_ID_WRITERAGENT, register_prompt_hooks=_prompt_hooks, finish=_finish, config_path=config_path)


def bootstrap_complete() -> bool:
    """Return True if bootstrap has fully completed and initialized without recorded failure."""
    from plugin import bootstrap as bootstrap_mod

    return bootstrap_mod.bootstrap_initialized() and bootstrap_mod.bootstrap_error() is None


def get_services() -> Any:
    """Return the published service registry.

    Raises ``BOOTSTRAP_FAILED`` when ``bootstrap()`` has not run yet; this
    getter never bootstraps on the caller's behalf.
    """
    if _services is None:
        raise WriterAgentException("Service registry is unavailable because bootstrap has not run. Call bootstrap() first.", code="BOOTSTRAP_FAILED")
    return _services


def services_or_none() -> ServiceRegistry | None:
    """Return the service registry if bootstrap has already built it, else None.

    Unlike get_services(), this never raises. Use it from code that has
    its own answer for "not bootstrapped yet" (pytest, or a module that loads
    before the writer module), so a lookup does not start the whole extension.
    """
    return _services


def get_tools() -> ToolRegistry:
    """Return the published tool registry.

    Raises ``BOOTSTRAP_FAILED`` when ``bootstrap()`` has not run yet; this
    getter never bootstraps on the caller's behalf.
    """
    if _tools is None:
        raise WriterAgentException("Tool registry is unavailable because bootstrap has not run. Call bootstrap() first.", code="BOOTSTRAP_FAILED")
    return _tools


def set_services(services: ServiceRegistry) -> None:
    """Publish the service registry that ``plugin.main`` bootstrap finish builds."""
    global _services
    _services = services


def _clear_published() -> None:
    """Drop the published registries and loaded-module list after a failed load.

    Nothing has started when module loading fails outright, so clearing is
    safe: the next lookup sees None globals and retries bootstrap instead of
    serving the half-built services/tools pair.
    """
    global _services, _tools
    _services = None
    _tools = None
    _modules.clear()


def set_tools(tools: ToolRegistry) -> None:
    """Publish the tool registry that ``plugin.main`` bootstrap finish builds."""
    global _tools
    _tools = tools


def _extend_loaded_modules(new_modules: list[ModuleBase]) -> None:
    """Append freshly loaded modules to the registry that bootstrap finish publishes."""
    _modules.extend(new_modules)


def loaded_modules() -> list[ModuleBase]:
    """A copy of the loaded-module registry.

    Callers get a snapshot they may freely mutate; command dispatch reads the
    registry itself, so only bootstrap finish changes it, through
    _extend_loaded_modules().
    """
    return list(_modules)


def terminate_listener() -> Any | None:
    """The desktop XTerminateListener installed at bootstrap, or None before it is installed."""
    return _terminate_listener


def set_terminate_listener(listener: Any) -> None:
    """Record the installed desktop XTerminateListener; it is never removed for the process lifetime."""
    global _terminate_listener
    _terminate_listener = listener


def tests_bundled() -> bool:
    """True when `plugin.tests` test modules are included in this build."""
    global _TESTS_AVAILABLE
    if _TESTS_AVAILABLE is None:
        try:
            _TESTS_AVAILABLE = importlib.util.find_spec("plugin.tests.conftest") is not None
        except ModuleNotFoundError:
            _TESTS_AVAILABLE = False
    return bool(_TESTS_AVAILABLE)


def _module_for_command(command: str) -> tuple[ModuleBase | None, str, str]:
    dot = command.find(".")
    if dot <= 0:
        return None, "", ""
    mod_name, action = command[:dot], command[dot + 1 :]
    for mod in _modules:
        if mod.name == mod_name:
            return mod, mod_name, action
    return None, mod_name, action


def dispatch_command(command: str) -> None:
    """Dispatch command using handler registry, falling back to module actions."""
    from plugin import bootstrap as bootstrap_mod

    bootstrap()
    handler = get_action_handler(command)
    if handler:
        try:
            handler()
        except Exception as e:
            report_action_failure(command, e)
        return

    mod, _mod_name, action = _module_for_command(command)
    if mod is not None:
        mod.on_action(action)
        return

    bootstrap_error = bootstrap_mod.bootstrap_error()
    if bootstrap_error is not None:
        raise WriterAgentException(f"OfficeAgent did not finish starting: {bootstrap_error}", code="BOOTSTRAP_FAILED") from bootstrap_error

    log.warning("Unhandled command: %s", command)


def get_menu_text(command: str) -> str | None:
    """Get dynamic menu text for a command, or None for default.

    Never bootstraps: before bootstrap no modules are loaded, so this
    resolves to the static label (or None) immediately.
    """
    mod, mod_name, action = _module_for_command(command)
    if not mod_name:
        return None

    text = mod.get_menu_text(action) if mod is not None else None
    if text is not None:
        return i18n._(text)
    return get_static_menu_text(command)


def get_menu_icon(command: str) -> str | None:
    """Get dynamic icon prefix for a command, or None. Never bootstraps (see get_menu_text)."""
    mod, _mod_name, action = _module_for_command(command)
    if mod is None:
        return None
    return mod.get_menu_icon(action)
