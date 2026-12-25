# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fake vision OCR backend for debug sidebar tests (runs inside soffice)."""

from __future__ import annotations

import threading
import time
from typing import Any
from plugin.framework.errors import user_stopped_payload
from plugin.chatbot.debug_hooks.common import (
    _read_json_dict,
    _remove_quiet,
    _tmp_state_path,
    write_json_state,
)

from plugin.chatbot.debug_hooks.registry import register_op_handler

# --- Packet O: fake vision OCR backend (runs inside soffice) -----------------
#
# The trusted OCR venv (Docling / PaddleOCR) is not installed in CI. These modes
# replace only the venv boundary -- ``vision_runner.run_vision`` and the venv
# gate ``vision_availability.vision_venv_configured`` -- so the sidebar,
# delegate gateway, per-image discovery, export and insert all run for real.
# Every fake call is logged to a JSON state file the URP test process reads.

_FAKE_VISION_NAME = "writeragent_fake_vision.json"
_FAKE_VISION_LOCK = threading.Lock()
_FAKE_VISION_MODE = "off"
_FAKE_VISION_ORIG: dict[tuple[Any, str], Any] = {}
_FAKE_VISION_STATE: dict[str, Any] = {}
FAKE_VISION_MODES = ("ok", "fail_second", "timeout", "slow", "export_fail", "unavailable", "off")

def read_fake_vision_state() -> dict[str, Any]:
    """URP side: ``{"mode", "calls": [{"image_name", "status"}...]}`` or ``{}``."""
    return _read_json_dict(_tmp_state_path(_FAKE_VISION_NAME))


def _write_fake_vision_state() -> None:
    write_json_state(_tmp_state_path(_FAKE_VISION_NAME), _FAKE_VISION_STATE)


def fake_ocr_text(image_name: str) -> str:
    """The text the fake backend 'reads' from *image_name*."""
    return f"OCR_TEXT_{image_name}"


def _apply_fake_vision(mode: str) -> None:
    from plugin.chatbot.sidebar_test_hooks import _require_debug
    _require_debug()
    if mode not in FAKE_VISION_MODES:
        raise ValueError(f"unknown fake vision mode {mode!r}")
    global _FAKE_VISION_MODE
    _FAKE_VISION_MODE = mode
    import plugin.vision.vision_availability as availability
    import plugin.vision.vision_runner as runner
    import plugin.writer.images.image_tools as image_tools

    with _FAKE_VISION_LOCK:
        for (module, attr), orig in list(_FAKE_VISION_ORIG.items()):
            setattr(module, attr, orig)
        _FAKE_VISION_ORIG.clear()
        _FAKE_VISION_STATE.clear()
        if mode == "off":
            _remove_quiet(_tmp_state_path(_FAKE_VISION_NAME))
            return
        _FAKE_VISION_STATE.update({"mode": mode, "calls": []})
        _write_fake_vision_state()

        def _patch(module: Any, attr: str, value: Any) -> None:
            _FAKE_VISION_ORIG[(module, attr)] = getattr(module, attr)
            setattr(module, attr, value)

        _patch(availability, "vision_venv_configured", lambda: mode != "unavailable")
        if mode == "export_fail":
            # Fail inside the real resolve_vision_image so its own error surfaces.
            def _no_export(*_a: Any, **_k: Any) -> Any:
                raise RuntimeError("fake export failure")

            _patch(runner, "export_graphic_object_to_bytes", _no_export)
            _patch(image_tools, "export_graphic_object_to_bytes", _no_export)

        def _fake_run_vision(ctx: Any, spec: Any, image: Any = None, *, context: dict[str, Any] | None = None,
                             cancel: Any = None) -> dict[str, Any]:
            from plugin.framework.send_cancellation import is_cancelled

            name = str((context or {}).get("image_name") or "")
            with _FAKE_VISION_LOCK:
                index = len(_FAKE_VISION_STATE["calls"])
                result: dict[str, Any]
                if mode == "timeout":
                    result = {"status": "error", "code": "VISION_ERROR", "message": "Vision timed out after 120s"}
                elif mode == "fail_second" and index == 1:
                    result = {"status": "error", "code": "VISION_ERROR", "message": f"fake OCR crash on {name}"}
                else:
                    result = {"status": "ok"}
            if mode == "slow":
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline:
                    if is_cancelled(cancel):
                        result = user_stopped_payload("Cancelled by user.")
                        break
                    time.sleep(0.05)
            if result["status"] == "ok":
                text = fake_ocr_text(name)
                result = {"status": "ok", "helper": "extract_structure", "full_text": text, "html": f"<p>{text}</p>"}
            with _FAKE_VISION_LOCK:
                _FAKE_VISION_STATE["calls"].append({"image_name": name, "status": result["status"],
                                                    "bytes": len(image or b"")})
                _write_fake_vision_state()
            return result

        _patch(runner, "run_vision", _fake_run_vision)


def set_fake_vision(mode: str, *, ctx: Any = None) -> dict[str, Any]:
    """URP client: switch the soffice fake vision backend (``FAKE_VISION_MODES``)."""
    from plugin.chatbot.sidebar_test_hooks import _require_debug, execute_debug_sidebar_op
    _require_debug()
    if mode not in FAKE_VISION_MODES:
        raise ValueError(f"unknown fake vision mode {mode!r}")
    execute_debug_sidebar_op("FAKE_VISION_" + mode.upper(), ctx=ctx)
    state = read_fake_vision_state()
    if mode != "off" and state.get("mode") != mode:
        raise AssertionError(f"fake vision {mode!r} not installed in soffice: {state}")
    return state



@register_op_handler
def _fake_vision_op(sl: Any, op: str) -> bool:
    if not op.startswith("FAKE_VISION_"):
        return False
    from plugin.chatbot.sidebar_test_hooks import _write_debug_snapshot

    _apply_fake_vision(op[len("FAKE_VISION_"):].lower())
    _write_debug_snapshot(sl)
    return True
