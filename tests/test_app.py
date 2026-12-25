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
    result = subprocess.run(
        [sys.executable, str(_ROOT / "samples" / "out_of_office_host.py")],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "bootstrapped out-of-office with" in result.stdout
