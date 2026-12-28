# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for plugin/app.py host bootstrap surface."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def test_out_of_office_host_sample_bootstraps_without_libreoffice() -> None:
    """The shipped sample binds writeragent_finish and bootstraps in a plain process.

    Runs in a subprocess so the test process's own pythonloader bind
    (first-call-wins) cannot mask a missing UNO-free finish hook.
    """
    result = subprocess.run([sys.executable, str(_ROOT / "samples" / "out_of_office_host.py")], cwd=str(_ROOT), capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "bootstrapped out-of-office with" in result.stdout


def test_writeragent_finish_adopts_host_registry_document_service_and_modules() -> None:
    """Host seams: adopted registry, injected document service, extra modules initialized and started."""
    program = """
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, ".")
import plugin.app as app
from plugin.framework.service import ServiceRegistry

registry = ServiceRegistry()
marker = object()
registry.register("host_marker", marker)
fake_document = object()
seen = {}
fake_module = SimpleNamespace(
    name="hostprobe",
    initialize=lambda services: seen.update(init_services=services),
    start_background=lambda services: seen.update(started_services=services),
)

cfg = Path(tempfile.mkdtemp()) / "writeragent.json"
app.writeragent_finish(None, config_path=cfg, service_registry=registry, document_service=fake_document, extra_modules=[fake_module])

assert app.get_services() is registry, "host registry was not adopted"
assert registry.get("host_marker") is marker, "pre-registered host service was lost"
assert registry.get("document") is fake_document, "host document service was not registered"
assert app.get_tools() is registry.get("tools"), "finish-built tools not published on the adopted registry"
assert seen.get("init_services") is registry, "extra module not initialized against the adopted registry"
assert seen.get("started_services") is registry, "extra module not started"
assert any(m.name == "hostprobe" for m in app.loaded_modules()), "extra module not in loaded modules"
print("HOST_SEAMS_OK")
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=str(_ROOT), capture_output=True, text=True, timeout=180, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "HOST_SEAMS_OK" in result.stdout


def test_failed_module_load_clears_published_registries_and_retries() -> None:
    """A load_modules failure leaves no half-built services/tools published.

    With module loading rigged to raise, each bootstrap() must re-run the
    finish hook (load attempted twice) instead of the second call serving the
    registries the failed first attempt published. Also pins that
    bootstrap_complete() stays False while a bootstrap error is recorded,
    even once the lifecycle flag says initialized.
    """
    program = """
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, ".")
import plugin.app as app
from plugin import bootstrap as bootstrap_mod
from plugin.framework.module_base import ModuleLoader

calls = []

def boom(cls, services):
    calls.append(1)
    raise RuntimeError("load boom")

ModuleLoader.load_modules = classmethod(boom)

cfg = Path(tempfile.mkdtemp()) / "writeragent.json"
app.bind_writeragent(finish=app.writeragent_finish)
app.bootstrap(config_path=cfg)
assert app._services is None and app._tools is None, "half-built registries stayed published"
assert app.loaded_modules() == []
assert not app.bootstrap_complete()
app.bootstrap(config_path=cfg)
assert len(calls) == 2, calls
bootstrap_mod.mark_initialized()
assert not app.bootstrap_complete(), "recorded error still reported complete"
bootstrap_mod.clear_bootstrap_error()
assert app.bootstrap_complete()
print("RETRY_OK")
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=str(_ROOT), capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "RETRY_OK" in result.stdout


def test_loaded_modules_returns_copy_not_the_registry() -> None:
    """Mutating the loaded_modules() result must not change command dispatch.

    The getter hands out a snapshot; the registry itself only changes through
    the internal _extend_loaded_modules() path used by bootstrap finish.
    """
    program = """
import sys
from types import SimpleNamespace

sys.path.insert(0, ".")
import plugin.app as app

fake = SimpleNamespace(name="fakeprobe")
app._extend_loaded_modules([fake])
snapshot = app.loaded_modules()
assert snapshot == [fake]
snapshot.append(SimpleNamespace(name="injected"))
snapshot.clear()
assert app.loaded_modules() == [fake], "mutating the returned list changed the registry"
mod, mod_name, action = app._module_for_command("fakeprobe.run")
assert mod is fake and mod_name == "fakeprobe" and action == "run"
print("COPY_OK")
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=str(_ROOT), capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "COPY_OK" in result.stdout


def test_getters_raise_without_bootstrap_and_never_load_modules() -> None:
    """Unbootstrapped get_services()/get_tools() raise BOOTSTRAP_FAILED; menu getters stay static.

    Pins the explicit-bootstrap contract: no getter may start the extension
    (module loading must not even be attempted), and menu label/icon queries
    resolve from the static catalog / None before bootstrap.
    """
    program = """
import sys

sys.path.insert(0, ".")
import plugin.app as app
from plugin.framework.errors import WriterAgentException
from plugin.framework.module_base import ModuleLoader

calls = []

def boom(cls, services):
    calls.append(1)
    raise AssertionError("getters must not bootstrap")

ModuleLoader.load_modules = classmethod(boom)
app.bind_writeragent(finish=app.writeragent_finish)

for getter in (app.get_services, app.get_tools):
    try:
        getter()
    except WriterAgentException as exc:
        assert exc.code == "BOOTSTRAP_FAILED", exc.code
    else:
        raise SystemExit("expected BOOTSTRAP_FAILED")
assert calls == [], calls
assert not app.bootstrap_complete()
assert app.services_or_none() is None
assert "OCR" in (app.get_menu_text("vision.open_settings") or "")
assert app.get_menu_text("unknown.missing_command") is None
assert app.get_menu_icon("mcp.server_status") is None
assert calls == [], calls
print("GETTERS_OK")
"""
    result = subprocess.run([sys.executable, "-c", program], cwd=str(_ROOT), capture_output=True, text=True, timeout=120, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "GETTERS_OK" in result.stdout
