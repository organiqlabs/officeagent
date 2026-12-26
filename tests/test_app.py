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
