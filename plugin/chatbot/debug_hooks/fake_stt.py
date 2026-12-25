# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fake STT/recorder backend for debug sidebar tests (runs inside soffice)."""

from __future__ import annotations

import errno
import os
import subprocess
import tempfile
import threading
import time
from typing import Any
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

_FAKE_STT_NAME = "writeragent_fake_stt.json"
_FAKE_STT_LOCK = threading.Lock()
_FAKE_STT_MODE = "off"
_FAKE_STT_SAVED: dict[str, Any] | None = None
_FAKE_STT_ORIG: dict[str, Any] | None = None
_FAKE_STT_PROCS: dict[int, subprocess.Popen[Any]] = {}
_FAKE_STT_STATE: dict[str, Any] = {}
_FAKE_STT_DELAY = 0.0

def set_fake_stt_delay(delay: float) -> None:
    global _FAKE_STT_DELAY
    with _FAKE_STT_LOCK:
        _FAKE_STT_DELAY = delay


def read_fake_stt_delay() -> float:
    return _FAKE_STT_DELAY
def read_fake_stt_state() -> dict[str, Any]:
    return _read_json_dict(_tmp_state_path(_FAKE_STT_NAME), retry=True)


def _fake_stt_note_spawn_locked(cmd: list[str], proc: subprocess.Popen[Any]) -> None:
    _FAKE_STT_STATE["spawn_count"] = _FAKE_STT_STATE.get("spawn_count", 0) + 1
    _FAKE_STT_PROCS[proc.pid] = proc
    _FAKE_STT_STATE["pids"] = list(_FAKE_STT_PROCS.keys())
    _FAKE_STT_STATE["argv0s"] = _FAKE_STT_STATE.get("argv0s", []) + [cmd[0]]
    _FAKE_STT_STATE["requested_basenames"] = _FAKE_STT_STATE.get("requested_basenames", []) + [os.path.basename(cmd[0])]
    _FAKE_STT_STATE["alive"] = [p for p, pr in _FAKE_STT_PROCS.items() if pr.poll() is None]

    current_alive = len(_FAKE_STT_STATE["alive"])
    if current_alive > 1:
        _FAKE_STT_STATE["overlap_spawns"] = _FAKE_STT_STATE.get("overlap_spawns", 0) + 1
    if current_alive > _FAKE_STT_STATE.get("max_alive", 0):
        _FAKE_STT_STATE["max_alive"] = current_alive

    write_json_state(_tmp_state_path(_FAKE_STT_NAME), _FAKE_STT_STATE)

    # The URP test process polls this file for reaping (S5/S6), so publish
    # the exit when the child goes, not only on the next spawn.
    run_in_background(_fake_stt_watch_exit, proc, name="fake-stt-exit-watch", dedicated=True)


def _fake_stt_watch_exit(proc: subprocess.Popen[Any]) -> None:
    returncode = proc.wait()
    with _FAKE_STT_LOCK:
        if _FAKE_STT_PROCS.get(proc.pid) is not proc:
            return
        _FAKE_STT_STATE["alive"] = [p for p, pr in _FAKE_STT_PROCS.items() if pr.poll() is None]
        _FAKE_STT_STATE.setdefault("returncodes", {})[str(proc.pid)] = returncode
        write_json_state(_tmp_state_path(_FAKE_STT_NAME), _FAKE_STT_STATE)


def _clear_fake_stt_in_process() -> None:
    global _FAKE_STT_MODE, _FAKE_STT_SAVED, _FAKE_STT_ORIG, _FAKE_STT_PROCS, _FAKE_STT_STATE

    with _FAKE_STT_LOCK:
        if _FAKE_STT_ORIG is None and _FAKE_STT_SAVED is None:
            return

        import plugin.audio.stt_service as stt_service

        for proc in _FAKE_STT_PROCS.values():
            if proc.poll() is None:
                proc.kill()

        if _FAKE_STT_ORIG is not None:
            setattr(subprocess, "Popen", _FAKE_STT_ORIG["Popen"])
            setattr(stt_service, "_run_cmd", _FAKE_STT_ORIG["_run_cmd"])
            import plugin.chatbot.audio_recorder as audio_recorder

            setattr(audio_recorder, "resolve_recording_python", _FAKE_STT_ORIG["resolve_recording_python"])
            setattr(stt_service, "transcribe", _FAKE_STT_ORIG["transcribe"])
            _FAKE_STT_ORIG = None

        if _FAKE_STT_SAVED is not None:
            _restore_saved_config(_FAKE_STT_SAVED)
            _FAKE_STT_SAVED = None

        _remove_quiet(_tmp_state_path(_FAKE_STT_NAME))

        _FAKE_STT_MODE = "off"
        _FAKE_STT_PROCS = {}
        _FAKE_STT_STATE = {}


_FAKE_RECORDER_SCRIPT = """
import json, sys, threading, wave

mode, out = sys.argv[1], sys.argv[2]


def emit(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


def write_wav():
    # One second of 16 kHz mono: zeros for silence, a loud square wave otherwise.
    frames = bytearray()
    for i in range(16000):
        value = 0 if mode == "silence" else (12000 if (i // 40) % 2 else -12000)
        frames += int(value).to_bytes(2, "little", signed=True)
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(bytes(frames))


stopped = threading.Event()


def read_stdin():
    for line in sys.stdin:
        if "stop" in line:
            break
    stopped.set()


threading.Thread(target=read_stdin, daemon=True).start()
emit({"status": "ready"})
auto = mode in ("silence", "noisy") and not stopped.wait(0.5)
if not auto:
    stopped.wait(120)
write_wav()
if auto:
    emit({"status": "auto_stopped", "path": out})
emit({"status": "ok", "path": out, "auto_stopped": auto})
"""


def _fake_recorder_output(cmd: list[Any]) -> str:
    """The ``--output`` WAV path the plugin passed to record_main.py."""
    args = [str(part) for part in cmd]
    if "--output" in args and args.index("--output") + 1 < len(args):
        return args[args.index("--output") + 1]
    return os.path.join(tempfile.gettempdir(), "writeragent_fake_recorder.wav")


def _fake_recorder_script(mode: str, output_path: str) -> str:
    """Child source that speaks the record_main.py stdout/stdin protocol."""
    return "import sys; sys.argv = %r\n%s" % (["fake_recorder", mode, output_path], _FAKE_RECORDER_SCRIPT)


def _apply_fake_stt(mode: str) -> None:
    from plugin.chatbot.sidebar_test_hooks import (
        _STUB_RECORDER_FLAGS,
        _is_recorder_cmd,
        _live_audio_recorder,
        _popen_requested_cmd,
        _require_debug,
        clear_stub_recorder_control,
    )
    _require_debug()
    if mode == "off":
        _clear_fake_stt_in_process()
        return

    from plugin.framework.config import get_config
    import plugin.audio.stt_service as stt_service
    import plugin.chatbot.audio_recorder as audio_recorder

    global _FAKE_STT_MODE, _FAKE_STT_SAVED, _FAKE_STT_ORIG, _FAKE_STT_STATE

    # The fake hooks the real recorder spawn. A Packet G stub (control file
    # skip=True, or the flags stub_recorder_child / inject_wav set on the live
    # recorder) never spawns, and the flags outlive the file, so drop both.
    clear_stub_recorder_control()
    rec = _live_audio_recorder()
    if rec is not None:
        _STUB_RECORDER_FLAGS.pop(rec, None)

    with _FAKE_STT_LOCK:
        if _FAKE_STT_SAVED is None:
            _FAKE_STT_SAVED = {
                "audio.stt_provider": get_config("audio.stt_provider"),
            }

        # Keep existing config for STT provider to allow testing both local and endpoint.

        _FAKE_STT_MODE = mode
        _FAKE_STT_STATE = _fresh_or_update_fake_state(_FAKE_STT_STATE, mode, _FAKE_STT_SAVED)

        if _FAKE_STT_ORIG is None:
            _FAKE_STT_ORIG = {
                "Popen": subprocess.Popen,
                "_run_cmd": stt_service._run_cmd,
                "resolve_recording_python": audio_recorder.resolve_recording_python,
                "transcribe": stt_service.transcribe,
            }

        orig_popen = _FAKE_STT_ORIG["Popen"]
        orig_run_cmd = _FAKE_STT_ORIG["_run_cmd"]

        if not getattr(subprocess.Popen, "_writeragent_fake_stt", False):

            def fake_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[Any]:
                requested_cmd = _popen_requested_cmd(args, kwargs)
                if requested_cmd is None or not _is_recorder_cmd(requested_cmd):
                    return orig_popen(*args, **kwargs)

                if _FAKE_STT_MODE == "missing":
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", "recorder")

                script = "import time; time.sleep(120)"
                if _FAKE_STT_MODE == "crash":
                    script = "import sys; sys.exit(2)"
                elif _FAKE_STT_MODE in ("silence", "noisy", "hold"):
                    script = _fake_recorder_script(_FAKE_STT_MODE, _fake_recorder_output(requested_cmd))

                new_cmd = [_fake_child_python(), "-c", script]
                new_args = list(args)
                if new_args:
                    new_args[0] = new_cmd
                else:
                    kwargs["args"] = new_cmd

                # Provide a pipe to the fake recorder so it doesn't block
                kwargs["stdin"] = subprocess.PIPE
                kwargs["stdout"] = subprocess.PIPE
                kwargs["stderr"] = subprocess.PIPE

                proc = orig_popen(*new_args, **kwargs)
                with _FAKE_STT_LOCK:
                    _fake_stt_note_spawn_locked(requested_cmd, proc)
                return proc

            setattr(fake_popen, "_writeragent_fake_stt", True)

            def fake_run_cmd(*args: Any, **kwargs: Any) -> stt_service.SttCommandResult:
                cmd = args[0]
                if "whisper_transcribe.py" in str(cmd):
                    if _FAKE_STT_DELAY > 0:
                        time.sleep(_FAKE_STT_DELAY)
                    if _FAKE_STT_MODE == "silence":
                        return stt_service.SttCommandResult(0, '{"status": "ok", "text": ""}\n', "")
                    return stt_service.SttCommandResult(0, '{"status": "ok", "text": "Fake STT transcript."}\n', "")
                return orig_run_cmd(*args, **kwargs)

            setattr(subprocess, "Popen", fake_popen)
            setattr(stt_service, "_run_cmd", fake_run_cmd)

            # Record only spawns the venv recorder when a venv python resolves.
            # The fake replaces the child command anyway, so hand back the
            # interpreter the fake children run under.
            def fake_resolve_recording_python() -> tuple[str | None, str]:
                return _fake_child_python(), ""

            setattr(audio_recorder, "resolve_recording_python", fake_resolve_recording_python)

            orig_transcribe = _FAKE_STT_ORIG["transcribe"]

            # Late-transcript cases (S9/S10/R10) also hold the endpoint STT
            # call; fake_run_cmd only covers local Whisper.
            def fake_transcribe(*args: Any, **kwargs: Any) -> str:
                if _FAKE_STT_DELAY > 0 and not stt_service.uses_local_stt():
                    time.sleep(_FAKE_STT_DELAY)
                return orig_transcribe(*args, **kwargs)

            setattr(stt_service, "transcribe", fake_transcribe)

        write_json_state(_tmp_state_path(_FAKE_STT_NAME), _FAKE_STT_STATE)


def install_fake_stt(mode: str) -> None:
    from plugin.chatbot.sidebar_test_hooks import _local_or_op, _require_debug
    _require_debug()
    if mode not in ("hold", "crash", "missing", "silence", "noisy"):
        raise ValueError(f"Invalid fake STT mode: {mode}")
    _local_or_op("FAKE_STT_" + mode.upper(), lambda: _apply_fake_stt(mode))


def clear_fake_stt() -> None:
    from plugin.chatbot.sidebar_test_hooks import _clear_fake, _require_debug
    _require_debug()
    _clear_fake("FAKE_STT_OFF", _apply_fake_stt, read_fake_stt_state, _tmp_state_path(_FAKE_STT_NAME))



@register_op_handler
def _fake_stt_delay_op(sl: Any, op: str) -> bool:
    if not op.startswith("FAKE_STT_DELAY_"):
        return False
    from plugin.chatbot.sidebar_test_hooks import _write_debug_snapshot

    set_fake_stt_delay(float(op.removeprefix("FAKE_STT_DELAY_")))
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _fake_stt_op(sl: Any, op: str) -> bool:
    if not op.startswith("FAKE_STT_"):
        return False
    mode = op.removeprefix("FAKE_STT_").lower()
    if mode not in ("hold", "crash", "missing", "silence", "noisy", "off"):
        return False
    from plugin.chatbot.sidebar_test_hooks import _write_debug_snapshot

    _apply_fake_stt(mode)
    _write_debug_snapshot(sl)
    return True
