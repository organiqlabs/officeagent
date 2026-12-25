# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared helpers for the debug sidebar hook subsystems (fake TTS/STT/vision).

State-file and saved-config helpers used by the per-feature hook modules in
this package and by sidebar_test_hooks itself. Kept free of sidebar imports
so subsystems can load without the dispatcher module.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
from typing import Any


def _tmp_state_path(name: str) -> str:
    return os.path.join(tempfile.gettempdir(), name)


def _read_json_dict(path: str, *, retry: bool = False) -> dict[str, Any]:
    attempts = 2 if retry else 1
    for attempt in range(attempts):
        if not os.path.isfile(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                return data
            return {}
        except (ValueError, OSError):
            if retry and attempt == 0:
                time.sleep(0.01)
                continue
            return {}
    return {}


def write_json_state(path: str, data: Any) -> None:
    """Atomically write JSON data to *path* via temp file."""
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
        handle.flush()
    for attempt in range(20):
        try:
            os.replace(tmp_path, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.01)


def _remove_quiet(path: str) -> None:
    with contextlib.suppress(OSError):
        os.remove(path)


def _fake_child_python() -> str:
    """Python that the fake recorder / TTS children run under.

    Tip: inside LibreOffice on macOS, sys.executable is soffice, not Python, so
    "soffice -c script" just exits 1. Use the office's real bundled Python.
    """
    from plugin.scripting.sandbox import resolve_libreoffice_python

    return resolve_libreoffice_python() or sys.executable


def _fresh_or_update_fake_state(
    state: dict[str, Any], mode: str, saved: dict[str, Any] | None, **extra: Any
) -> dict[str, Any]:
    saved_copy = dict(saved) if saved is not None else None
    if not state or state.get("mode") != mode:
        new_state: dict[str, Any] = {
            "mode": mode,
            "interpreter": _fake_child_python(),
            "spawn_count": 0,
            "pids": [],
            "alive": [],
            "returncodes": {},
            "overlap_spawns": 0,
            "max_alive": 0,
            "argv0s": [],
            "requested_basenames": [],
            "saved": saved_copy,
        }
        new_state.update(extra)
        return new_state
    state["saved"] = saved_copy
    return state


def _restore_saved_config(saved: dict[str, Any]) -> None:
    from plugin.framework.config import save

    if saved:
        save(saved)
