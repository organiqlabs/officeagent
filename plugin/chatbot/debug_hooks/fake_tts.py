# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fake TTS backend for debug sidebar tests (runs inside soffice)."""

from __future__ import annotations

import errno
import os
import threading
import time
from typing import TYPE_CHECKING, Any

from plugin.framework.errors import best_effort

if TYPE_CHECKING:
    import subprocess
from plugin.framework.worker_pool import run_in_background
from plugin.chatbot.debug_hooks.common import (
    _fake_child_python,
    _fresh_or_update_fake_state,
    _read_json_dict,
    _remove_quiet,
    _restore_saved_config,
    _tmp_state_path,
    write_json_state,
)

from plugin.chatbot.debug_hooks.registry import register_op_handler

_FAKE_TTS_NAME = "writeragent_fake_tts.json"
_FAKE_TTS_LOCK = threading.Lock()
_FAKE_TTS_MODE = "off"
_FAKE_TTS_SAVED: dict[str, Any] | None = None
_FAKE_TTS_ORIG: dict[str, Any] | None = None
_FAKE_TTS_PROCS: dict[int, subprocess.Popen[Any]] = {}
_FAKE_TTS_STATE: dict[str, Any] = {}

def fake_tts_state_path() -> str:
    return _tmp_state_path(_FAKE_TTS_NAME)


def read_fake_tts_state() -> dict[str, Any]:
    return _read_json_dict(fake_tts_state_path(), retry=True)


def _fake_tts_refresh_locked() -> None:
    alive: list[int] = []
    rcs = _FAKE_TTS_STATE.setdefault("returncodes", {})
    for pid, proc in list(_FAKE_TTS_PROCS.items()):
        rc = proc.poll()
        if rc is None:
            alive.append(pid)
        else:
            rcs[str(pid)] = rc
    _FAKE_TTS_STATE["alive"] = alive
    _FAKE_TTS_STATE["mode"] = _FAKE_TTS_MODE
    _FAKE_TTS_STATE["interpreter"] = _fake_child_python()
    _FAKE_TTS_STATE.setdefault("spawn_count", 0)
    _FAKE_TTS_STATE.setdefault("pids", [])
    _FAKE_TTS_STATE.setdefault("overlap_spawns", 0)
    _FAKE_TTS_STATE.setdefault("max_alive", 0)
    _FAKE_TTS_STATE.setdefault("argv0s", [])
    _FAKE_TTS_STATE.setdefault("requested_basenames", [])
    _FAKE_TTS_STATE.setdefault("speak_calls", 0)
    _FAKE_TTS_STATE["saved"] = dict(_FAKE_TTS_SAVED) if _FAKE_TTS_SAVED is not None else None
    import plugin.audio.tts_service as tts_service

    _FAKE_TTS_STATE["speaking"] = bool(tts_service.is_speaking())

    write_json_state(fake_tts_state_path(), _FAKE_TTS_STATE)


def _fake_tts_note_spawn_locked(requested: list[str], proc: subprocess.Popen[Any]) -> None:
    earlier_alive = any(p.poll() is None for p in _FAKE_TTS_PROCS.values())
    if earlier_alive:
        _FAKE_TTS_STATE["overlap_spawns"] = _FAKE_TTS_STATE.get("overlap_spawns", 0) + 1

    current_alive = sum(1 for p in _FAKE_TTS_PROCS.values() if p.poll() is None) + 1
    _FAKE_TTS_STATE["max_alive"] = max(_FAKE_TTS_STATE.get("max_alive", 0), current_alive)

    pid = proc.pid
    _FAKE_TTS_PROCS[pid] = proc
    _FAKE_TTS_STATE.setdefault("pids", []).append(pid)
    _FAKE_TTS_STATE["spawn_count"] = _FAKE_TTS_STATE.get("spawn_count", 0) + 1
    _FAKE_TTS_STATE.setdefault("argv0s", []).append(_fake_child_python())
    base = os.path.basename(requested[0]) if requested else ""
    _FAKE_TTS_STATE.setdefault("requested_basenames", []).append(base)
    _fake_tts_refresh_locked()


def _clear_fake_tts_in_process() -> None:
    global _FAKE_TTS_MODE, _FAKE_TTS_SAVED, _FAKE_TTS_ORIG, _FAKE_TTS_PROCS, _FAKE_TTS_STATE
    with _FAKE_TTS_LOCK:
        if _FAKE_TTS_ORIG is None and _FAKE_TTS_SAVED is None:
            return

        def _stop() -> None:
            if _FAKE_TTS_ORIG is not None:
                _FAKE_TTS_ORIG["stop_speech"]()
            else:
                import plugin.audio.tts_service as tts_service

                tts_service.stop_speech()

        best_effort(_stop, "clear_fake_tts: stop_speech failed")

        for proc in _FAKE_TTS_PROCS.values():
            if proc.poll() is None:
                proc.kill()

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if all(p.poll() is not None for p in _FAKE_TTS_PROCS.values()):
                break
            time.sleep(0.02)

        if _FAKE_TTS_ORIG is not None:
            import plugin.audio.tts_service as tts_service

            setattr(tts_service, "_popen_for_speech", _FAKE_TTS_ORIG["popen_for_speech"])
            setattr(tts_service.shutil, "which", _FAKE_TTS_ORIG["which"])
            setattr(tts_service, "stop_speech", _FAKE_TTS_ORIG["stop_speech"])
            setattr(tts_service, "_speak_system", _FAKE_TTS_ORIG["speak_system"])
            setattr(tts_service, "_end_utterance", _FAKE_TTS_ORIG["end_utterance"])
            _FAKE_TTS_ORIG = None

        if _FAKE_TTS_SAVED is not None:
            _restore_saved_config(_FAKE_TTS_SAVED)
            _FAKE_TTS_SAVED = None

        _remove_quiet(fake_tts_state_path())

        _FAKE_TTS_MODE = "off"
        _FAKE_TTS_PROCS = {}
        _FAKE_TTS_STATE = {}


def _apply_fake_tts(mode: str) -> None:
    """Apply fake TTS backend.

    The child is a real process so stop_speech's kill is the production kill,
    the argv is rewritten so no player binary and no audio device is opened,
    and the state file exists because a URP SNAPSHOT loop hangs the pipe.
    """
    from plugin.chatbot.sidebar_test_hooks import _require_debug
    _require_debug()
    if mode == "off":
        _clear_fake_tts_in_process()
        return

    from plugin.framework.config import get_config, save
    import plugin.audio.tts_service as tts_service

    global _FAKE_TTS_MODE, _FAKE_TTS_SAVED, _FAKE_TTS_ORIG, _FAKE_TTS_STATE

    with _FAKE_TTS_LOCK:
        if _FAKE_TTS_SAVED is None:
            _FAKE_TTS_SAVED = {
                "audio.tts_enabled": get_config("audio.tts_enabled"),
                "audio.tts_provider": get_config("audio.tts_provider"),
                "audio.tts_sentence_mode": get_config("audio.tts_sentence_mode"),
            }

        save({
            "audio.tts_enabled": True,
            "audio.tts_provider": "system",
            "audio.tts_sentence_mode": False,
        })

        _FAKE_TTS_MODE = mode
        _FAKE_TTS_STATE = _fresh_or_update_fake_state(
            _FAKE_TTS_STATE, mode, _FAKE_TTS_SAVED, speak_calls=0, speaking=False
        )

        if _FAKE_TTS_ORIG is None:
            _FAKE_TTS_ORIG = {
                "popen_for_speech": tts_service._popen_for_speech,
                "which": tts_service.shutil.which,
                "stop_speech": tts_service.stop_speech,
                "speak_system": tts_service._speak_system,
                "end_utterance": tts_service._end_utterance,
            }

        orig_popen_for_speech = _FAKE_TTS_ORIG["popen_for_speech"]
        orig_which = _FAKE_TTS_ORIG["which"]
        orig_stop_speech = _FAKE_TTS_ORIG["stop_speech"]
        orig_speak_system = _FAKE_TTS_ORIG["speak_system"]
        orig_end_utterance = _FAKE_TTS_ORIG["end_utterance"]

        if not getattr(tts_service._popen_for_speech, "_writeragent_fake_tts", False):
            def fake_which(cmd: str, *args: Any, **kwargs: Any) -> str | None:
                if _FAKE_TTS_MODE == "missing":
                    return None
                if _FAKE_TTS_MODE in ("hold", "crash"):
                    if os.path.basename(cmd) == "espeak":
                        return _fake_child_python()
                return orig_which(cmd, *args, **kwargs)

            setattr(fake_which, "_writeragent_fake_tts", True)

            def fake_popen_for_speech(
                cmd: list[str], cancel: Any, **kwargs: Any
            ) -> subprocess.Popen[Any] | None:
                if _FAKE_TTS_MODE == "missing":
                    target_name = str(cmd[0]) if cmd else "tts"
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", target_name)

                if _FAKE_TTS_MODE == "hold":
                    script = "import time; time.sleep(120)"
                elif _FAKE_TTS_MODE == "crash":
                    script = "import sys; sys.exit(2)"
                else:
                    return orig_popen_for_speech(cmd, cancel, **kwargs)

                new_cmd = [_fake_child_python(), "-c", script]
                proc = orig_popen_for_speech(new_cmd, cancel, **kwargs)
                if proc is not None:
                    with _FAKE_TTS_LOCK:
                        _fake_tts_note_spawn_locked(list(cmd), proc)
                return proc

            setattr(fake_popen_for_speech, "_writeragent_fake_tts", True)

            def fake_end_utterance(utt: Any) -> bool:
                # Paired with fake_stop_speech: the check must not run until the scope restore is published.
                with _FAKE_TTS_LOCK:
                    return orig_end_utterance(utt)

            setattr(fake_end_utterance, "_writeragent_fake_tts", True)

            def fake_stop_speech(*args: Any, **kwargs: Any) -> None:
                # Restore Utterance.scope under _FAKE_TTS_LOCK before stop returns so fake_end_utterance
                # still calls on_complete after SIGKILL/cancel.
                with _FAKE_TTS_LOCK:
                    try:
                        cur_utt = getattr(tts_service, "_current", None)
                        orig_stop_speech(*args, **kwargs)
                        if cur_utt is not None:
                            tts_service._current = cur_utt
                    finally:
                        for p in _FAKE_TTS_PROCS.values():
                            if p.poll() is None:
                                p.kill()
                        for _unused in range(50):
                            if all(p.poll() is not None for p in _FAKE_TTS_PROCS.values()):
                                break
                            time.sleep(0.01)
                        _fake_tts_refresh_locked()

            setattr(fake_stop_speech, "_writeragent_fake_tts", True)

            def fake_speak_system(*args: Any, **kwargs: Any) -> None:
                with _FAKE_TTS_LOCK:
                    _FAKE_TTS_STATE["speak_calls"] = _FAKE_TTS_STATE.get("speak_calls", 0) + 1
                    _fake_tts_refresh_locked()
                try:
                    orig_speak_system(*args, **kwargs)
                finally:
                    with _FAKE_TTS_LOCK:
                        _fake_tts_refresh_locked()

                    def _poll_idle() -> None:
                        for _unused in range(100):
                            time.sleep(0.02)
                            with _FAKE_TTS_LOCK:
                                if _FAKE_TTS_MODE == "off":
                                    break
                            if not tts_service.is_speaking():
                                with _FAKE_TTS_LOCK:
                                    if _FAKE_TTS_MODE != "off":
                                        _fake_tts_refresh_locked()
                                break

                    run_in_background(_poll_idle)

            setattr(fake_speak_system, "_writeragent_fake_tts", True)

            setattr(tts_service.shutil, "which", fake_which)
            setattr(tts_service, "_popen_for_speech", fake_popen_for_speech)
            setattr(tts_service, "stop_speech", fake_stop_speech)
            setattr(tts_service, "_speak_system", fake_speak_system)
            setattr(tts_service, "_end_utterance", fake_end_utterance)

        _fake_tts_refresh_locked()


def install_fake_tts(mode: str) -> None:
    from plugin.chatbot.sidebar_test_hooks import _local_or_op, _require_debug
    _require_debug()
    if mode not in ("hold", "crash", "missing"):
        raise ValueError(f"Invalid fake TTS mode: {mode}")
    _local_or_op("FAKE_TTS_" + mode.upper(), lambda: _apply_fake_tts(mode))


def clear_fake_tts() -> None:
    from plugin.chatbot.sidebar_test_hooks import _clear_fake, _require_debug
    _require_debug()
    _clear_fake("FAKE_TTS_OFF", _apply_fake_tts, read_fake_tts_state, fake_tts_state_path())



@register_op_handler
def _fake_tts_op(sl: Any, op: str) -> bool:
    if not op.startswith("FAKE_TTS_"):
        return False
    mode = op.removeprefix("FAKE_TTS_").lower()
    if mode not in ("hold", "crash", "missing", "off"):
        return False
    from plugin.chatbot.sidebar_test_hooks import _write_debug_snapshot

    _apply_fake_tts(mode)
    _write_debug_snapshot(sl)
    return True
