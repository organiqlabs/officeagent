# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Debug-only sidebar hooks for mock-LLM native tests.

Release OXTs omit this module completely (see ``omit_debug_only_modules`` in
``scripts/strip_code.py`` and ``scripts/build_oxt.py``).
Do not synthesize clicks: drive the same listeners as the widgets.

See docs/chat/rich-text-control-sidebar.md (Hooks).
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, TYPE_CHECKING
from weakref import WeakKeyDictionary
import uno

from plugin.chatbot import tool_loop as _tool_loop
from plugin.chatbot.panel import (
    StopButtonListener,
    notify_record_mouse_pressed,
    notify_record_mouse_released,
    notify_stop_mouse_pressed,
)
from plugin.chatbot.rich_text_control import debug_env_active
from plugin.chatbot.send_state import SendEvent, SendEventKind
from plugin.doc.live_panels import open_writeragent_deck
from plugin.doc.text_helpers import held_redlines, redline_endpoints
from plugin.framework.constants import EXTENSION_ID_WRITERAGENT
from plugin.framework.doc_type import CALC_DOCUMENT_SERVICE
from plugin.framework.errors import best_effort, uno_read
from plugin.framework.uno_context import get_runtime_uid
from plugin.framework.vcl_pumping import process_events_to_idle
from plugin.framework.worker_pool import run_in_background
from plugin.chatbot.debug_hooks import fake_stt as _fake_stt_hooks
from plugin.chatbot.debug_hooks import fake_tts as _fake_tts_hooks
from plugin.chatbot.debug_hooks import fake_vision as _fake_vision_hooks  # noqa: F401  # registers FAKE_VISION ops
from plugin.chatbot.debug_hooks.common import (
    _tmp_state_path,
    _read_json_dict,
    write_json_state,
    _remove_quiet,
    _restore_saved_config,
)
from plugin.chatbot.debug_hooks.registry import dispatch_debug_op, register_op_handler

if TYPE_CHECKING:
    from plugin.framework.send_cancellation import SendCancellation

log = logging.getLogger(__name__)

_HOOKS_UNAVAILABLE = "sidebar test hooks are not in release builds"
_DEBUG_SIDEBAR_PREFIX = "chatbot.debug_sidebar"
_DEBUG_SNAPSHOT_NAME = "writeragent_debug_sidebar.json"
# Packet K: URP tests cannot stream 24k HTML through the rich control and
# still land those bytes on ChatSession.messages. Inflate in soffice so
# estimate crosses the mock 32768×75% gate (and force-compact can cut).
_INFLATE_TARGET_TOKENS = 28000
_INFLATE_PAIR_TOKENS = 4000
_INFLATE_MAX_PAIRS = 16

# Listeners created by the installed OXT factory may not share this list.
_LIVE_SEND_LISTENERS: list[Any] = []
# Last native-test ctx so URP fallbacks can executeDispatch without get_ctx().
_HOOK_CTX: Any = None
# Last doc whose deck wait_for_chat_dialog_controls was asked for.
_HOOK_DOC: Any = None
# Out-of-process mock-sidebar: controller bound to the live XDL ListBox over URP.
_URP_SLASH_POPUP: Any = None
# Cached URP sidebar controls keyed by document RuntimeUID: uid -> (ctx, controls).
# Entries for closed docs are evicted on lookup when disposed, or on a new ctx.
_URP_CONTROLS_CACHE: dict[str, tuple[Any, dict[str, Any]]] = {}

# Packet G recorder stub flags table
_STUB_RECORDER_FLAGS: WeakKeyDictionary[Any, dict[str, Any]] = WeakKeyDictionary()


def iter_live_chat_panels() -> list[Any]:
    _require_debug()
    from plugin.chatbot.panel_factory import iter_debug_live_chat_panels

    return list(iter_debug_live_chat_panels())


def _require_debug() -> None:
    if not debug_env_active():
        raise RuntimeError(_HOOKS_UNAVAILABLE)


def debug_sidebar_snapshot_path() -> str:
    return _tmp_state_path(_DEBUG_SNAPSHOT_NAME)


def _history_user_tail(sl: Any) -> str:
    session = getattr(sl, "session", None)
    if session is None:
        return ""
    db = getattr(session, "db", None)
    rows = db.get_messages() if db is not None else list(getattr(session, "messages", None) or [])
    from plugin.chatbot.history_db import message_to_dict

    for msg in reversed(list(rows)):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, list):
            return str(message_to_dict("user", content).get("content") or "")
        return str(content or "")
    return ""


def _session_snapshot_fields(sl: Any) -> dict[str, Any]:
    """Packet K: URP cannot read ``session.messages``; snapshot from soffice."""
    session = getattr(sl, "session", None)
    messages = list(getattr(session, "messages", None) or [])
    compaction = getattr(session, "compaction", None)
    return {
        "session_n_messages": len(messages),
        "session_roles": [str(m.get("role") or "") for m in messages if isinstance(m, dict)],
        "session_content_chars": [
            len(str(m.get("content") or "")) for m in messages if isinstance(m, dict)
        ],
        "has_compaction": compaction is not None,
        # Per-turn (TurnController); None once the drain dropped the turn.
        "last_compact_reason": getattr(getattr(sl, "_turn", None), "last_compact_reason", None),
    }


def _inflate_session_history(session: Any) -> int:
    """Append large user/assistant pads onto ``session.messages`` (no UI, no DB).

    Streaming ``flood history`` through the rich control completed HTTP 200
    but did not grow the model-facing list enough for proactive compact or
    overflow retry (``nothing_to_compact`` / ``below_threshold``). Direct
    append is the URP-safe grow path.
    """
    if session is None:
        return 0
    messages = getattr(session, "messages", None)
    if not isinstance(messages, list):
        return 0
    from plugin.chatbot.compaction import estimate_tokens, messages_for_llm

    if not messages:
        messages.append({"role": "system", "content": "Packet K inflate"})
    added = 0
    while estimate_tokens(messages_for_llm(session)) < _INFLATE_TARGET_TOKENS and added < _INFLATE_MAX_PAIRS:
        added += 1
        messages.append({"role": "user", "content": "inflate history %d" % added})
        messages.append({"role": "assistant", "content": "x" * (_INFLATE_PAIR_TOKENS * 4)})
    return added



def _all_live_panels() -> list[Any]:
    from plugin.doc.live_panels import get_live_panel, iter_live_panel_uids

    panels = list(iter_live_chat_panels())
    for uid in iter_live_panel_uids():
        panel = get_live_panel(uid)
        if panel is not None and panel not in panels:
            panels.append(panel)
    return panels


def _voice_checkboxes(panels: list[Any]) -> list[Any]:
    chks: list[Any] = []
    for panel in panels:
        root = getattr(panel, "m_panelRootWindow", None)
        if root is None or not hasattr(root, "getControl"):
            continue
        chk = root.getControl("chk_voice")
        if chk is not None:
            chks.append(chk)
    return chks


def _tts_snapshot_fields() -> dict[str, Any]:
    """Sidebar Voice checkbox vs config (Settings → Speech audio.tts_enabled)."""
    from plugin.framework.config import get_config

    enabled = bool(get_config("audio.tts_enabled"))
    chk_state: int | None = None
    panels = _all_live_panels()
    for chk in _voice_checkboxes(panels):
        if hasattr(chk, "getState"):
            chk_state = int(chk.getState())
            break
    fake_st = _fake_tts_hooks.read_fake_tts_state()
    import plugin.audio.tts_service as tts_service

    is_speaking = bool(tts_service.is_speaking())
    return {
        "tts_enabled": enabled,
        "chk_voice_state": chk_state,
        "tts_sidebar_in_sync": (chk_state is None) or (bool(chk_state) == enabled),
        "tts_live_panels": len(panels),
        "tts_fake_mode": fake_st.get("mode", "off"),
        "tts_fake_spawn_count": int(fake_st.get("spawn_count", 0) or 0),
        "tts_fake_alive": list(fake_st.get("alive", []) or []),
        "tts_speaking": is_speaking,
        "stt_delay": _fake_stt_hooks.read_fake_stt_delay(),
    }


def _popen_requested_cmd(args: tuple[Any, ...], kwargs: dict[str, Any]) -> list[str] | None:
    cmd_arg = args[0] if args else kwargs.get("args")
    if isinstance(cmd_arg, (list, tuple)):
        return [str(part) for part in cmd_arg]
    if isinstance(cmd_arg, str):
        return [cmd_arg]
    return None


def _is_recorder_cmd(requested_cmd: list[str]) -> bool:
    return "record_main.py" in str(requested_cmd)


def stub_recorder_control_path() -> str:
    """Cross-process Packet G control file (URP tests vs soffice OXT)."""
    return _tmp_state_path("writeragent_stub_recorder.json")


def read_stub_recorder_control() -> dict[str, Any]:
    return _read_json_dict(stub_recorder_control_path())


def write_stub_recorder_control(**fields: Any) -> None:
    path = stub_recorder_control_path()
    data = read_stub_recorder_control()
    data.update(fields)
    try:
        write_json_state(path, data)
    except OSError as exc:
        log.debug("write_stub_recorder_control failed: %s", exc)


def clear_stub_recorder_control() -> None:
    _remove_quiet(stub_recorder_control_path())


def _write_stub_injected_wav(recorder: Any, inject: str | None) -> None:
    dest = getattr(recorder, "temp_filename", None)
    if inject and dest and os.path.isfile(inject):
        import shutil

        shutil.copyfile(inject, dest)
        return
    if not dest:
        return
    import wave

    try:
        with wave.open(dest, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00" * 3200)
    except OSError as exc:
        log.debug("write injected wav failed: %s", exc)


def try_stub_initialize(recorder: Any) -> bool:
    # Stub recorder control under /tmp is honored only when WRITERAGENT_TESTING is set,
    # so untrusted skip/wav injection cannot affect production.
    ctrl = read_stub_recorder_control()
    if not ctrl.get("skip"):
        # This take spawns a real child, so try_stub_stop must reap it.
        # Stale G flags would make Stop drop _proc and leak the child (S6).
        _STUB_RECORDER_FLAGS.pop(recorder, None)
        return False
    # Always apply JSON (including null/false) so G12 fail_start / G14
    # missing_wav cannot stick on the live recorder for later cases.
    flags = _STUB_RECORDER_FLAGS.setdefault(recorder, {})
    flags["skip"] = True
    fail = ctrl.get("fail_start")
    flags["fail_start"] = str(fail) if fail else None
    flags["missing_wav"] = bool(ctrl.get("missing_wav"))
    flags["hang_ready"] = bool(ctrl.get("hang_ready"))
    flags["inject_wav"] = ctrl.get("wav")
    flags["start_count"] = flags.get("start_count", 0) + 1

    recorder._auto_stopped_path = None
    if flags["fail_start"] or flags["hang_ready"]:
        from plugin.chatbot.audio_recorder_state import ErrorOccurredEvent

        if flags["fail_start"]:
            err_msg = flags["fail_start"]
        else:
            # G21: child never emits ready. Do not wait the real 30s spawn timeout.
            timeout = ctrl.get("ready_timeout_sec")
            try:
                timeout_s = float(timeout) if timeout is not None else 0.0
            except (TypeError, ValueError):
                timeout_s = 0.0
            if timeout_s > 0:
                time.sleep(timeout_s)
            shown = timeout_s if timeout_s > 0 else 30
            # Same wording as Recording.wait_ready TimeoutExpired.
            err_msg = f"Recording subprocess timed out after {shown:g} seconds."
        recorder._apply_event(ErrorOccurredEvent(err_msg))
        return True

    # Packet G: pretend the capture child said {"status":"ready"} without a mic.
    recorder._take_new_temp_wav(recorder._epoch)
    recorder._recording = None
    from plugin.chatbot.audio_recorder_state import DeviceReadyEvent

    recorder._apply_event(DeviceReadyEvent())
    if ctrl.get("auto_stop"):
        _write_stub_injected_wav(recorder, flags.get("inject_wav"))
        # One-shot: G4 must not leave auto_stop for G5–G15.
        write_stub_recorder_control(auto_stop=False)
        # Report auto-stop from a worker, matching the real silence
        # detector's stdout monitor thread. Firing it inside Record's
        # start transition posts STOP_REC_CLICKED inline under
        # WRITERAGENT_TESTING, so the send drain re-enters this
        # recorder mid-start on the URP Record click and wedges
        # soffice. The worker post lands on a later VCL tick after
        # Record has returned.
        run_in_background(
            recorder._notify_auto_stop,
            recorder.temp_filename,
            name="audio-rec-stub-auto-stop",
            dedicated=True,
        )
    return True


def try_stub_stop(recorder: Any) -> bool:
    flags = _STUB_RECORDER_FLAGS.get(recorder)
    if not flags or not flags.get("skip"):
        return False
    if flags.get("missing_wav"):
        if recorder.temp_filename:
            with contextlib.suppress(OSError):
                os.remove(recorder.temp_filename)
        recorder.temp_filename = None
    else:
        # Packet G native tests: skip venv/PortAudio spawn and use inject_wav.
        _write_stub_injected_wav(recorder, flags.get("inject_wav"))
    recorder._recording = None
    recorder.stream = None
    recorder.wav_file = None
    recorder._silence_detector = None
    return True


def get_stub_start_count(recorder: Any) -> int:
    flags = _STUB_RECORDER_FLAGS.get(recorder)
    return int(flags.get("start_count", 0)) if flags else 0


def _local_or_op(op: str, local: Callable[[], Any]) -> None:
    sl = send_listener()
    if sl is None:
        execute_debug_sidebar_op(op)
        return
    local()


def set_late_transcript_delay(delay: float) -> None:
    _require_debug()

    def _apply() -> None:
        _fake_stt_hooks.set_fake_stt_delay(delay)

    _local_or_op("FAKE_STT_DELAY_" + str(delay), _apply)


def _clear_fake_out_of_process(op: str, read_state: Callable[[], dict[str, Any]], path: str) -> None:
    execute_debug_sidebar_op(op)
    st = read_state()
    if st.get("mode") != "off":
        pids = st.get("pids", [])
        for pid in pids:
            if sys.platform != "win32":
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        saved = st.get("saved")
        if isinstance(saved, dict):
            _restore_saved_config(saved)
        _remove_quiet(path)


def _clear_fake(
    op: str,
    apply: Callable[[str], None],
    read_state: Callable[[], dict[str, Any]],
    path: str,
) -> None:
    sl = send_listener()
    if sl is None:
        _clear_fake_out_of_process(op, read_state, path)
    else:
        apply("off")


def _write_debug_snapshot(sl: Any) -> dict[str, Any]:
    send = sl.sidebar_state.send if sl is not None else None
    rec = getattr(sl, "audio_recorder", None)
    audio = rec.state if rec is not None else None
    # The paint counters live on RichTextChatWidget, not on the raw response control.
    rich_widget = getattr(sl, "rich_text_widget", None)
    data: dict[str, Any] = {
        "is_busy": bool(getattr(send, "is_busy", False)),
        "is_recording": bool(getattr(send, "is_recording", False)),
        "has_text": bool(getattr(send, "has_text", False)),
        "has_audio": bool(getattr(send, "has_audio", False)),
        "audio_supported": bool(getattr(send, "audio_supported", False)),
        "send_label": _control_label(getattr(sl, "send_control", None)),
        "stop_label": _control_label(getattr(sl, "stop_control", None)),
        "status": getattr(audio, "status", "idle") if audio is not None else "idle",
        "error_message": getattr(audio, "error_message", None) if audio is not None else None,
        "stub_start_count": get_stub_start_count(rec),
        "history_user_tail": _history_user_tail(sl),
        "approval_active": bool(getattr(sl, "_approval_event", None)),
        **_slash_snapshot_fields(sl),
        **_session_snapshot_fields(sl),
        **_tts_snapshot_fields(),
        "slash_lru": _slash_lru_names(),
        "paint_session_count": int(getattr(rich_widget, "_debug_paint_session_count", 0) or 0),
        "stream_session_count": int(getattr(rich_widget, "_debug_stream_session_count", 0) or 0),
        "venv_worker_kills": _VENV_WORKER_KILLS,
        "terminate_listener_installed": _terminate_listener_installed(),
    }
    write_json_state(debug_sidebar_snapshot_path(), data)
    return data


def _terminate_listener_installed() -> bool:
    import plugin.app as app

    return app.terminate_listener() is not None


def _read_debug_snapshot() -> dict[str, Any]:
    return _read_json_dict(debug_sidebar_snapshot_path(), retry=True)


def _parse_debug_sidebar_command(command: str) -> tuple[str, str]:
    """Split ``chatbot.debug_sidebar.<OP>`` / ``?OP&uid=`` into ``(op, uid)``.

    ``DispatchHandler`` joins Path+Query with ``.``. LO often leaves the op
    in Path as ``chatbot.debug_sidebar?INFLATE_HISTORY`` (Query empty). The
    URP client may append ``&uid=<RuntimeUID>`` so soffice inflate/snapshot
    bind that deck — not leftover Calc from ``getCurrentComponent()``.
    Parse *before* ``upper()`` so a hyphenated uid is not rewritten.
    """
    rest = command
    if command.startswith(_DEBUG_SIDEBAR_PREFIX):
        rest = command[len(_DEBUG_SIDEBAR_PREFIX) :]
    rest = rest.lstrip(".?")
    op_part, _unused, extra = rest.partition("&")
    op = (op_part or "SNAPSHOT").upper().replace("-", "_")
    uid = ""
    for part in extra.split("&"):
        key, sep, val = part.partition("=")
        if sep and key.lower() == "uid":
            uid = val
    return op, uid


_SAVED_REQUEST_TIMEOUT: Any = None
_SAVED_RESEARCH_GROUP_CAP: Any = None
# KILL_VENV_WORKER count, reported in the snapshot so the URP test knows a kill landed.
_VENV_WORKER_KILLS = 0


def _warn_missing_listener(op: str) -> None:
    log.warning("debug_sidebar %s: no SendButtonListener", op)
    _write_debug_snapshot(None)


_KEY_RETURN = 1280
_KEY_ESCAPE = 1281


# ── Debug op registry ──────────────────────────────────────────────
# One table for every debug_sidebar op: handlers return True when handled.
# Fake-subsystem ops (FAKE_TTS_*/FAKE_STT_*/FAKE_VISION_*) register from
# plugin.chatbot.debug_hooks submodules; the rest register here in the
# order the old if-chain ran them.


@register_op_handler
def _op_snapshot(sl: Any, op: str) -> bool:
    if op != "SNAPSHOT":
        return False
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_inflate_history(sl: Any, op: str) -> bool:
    if op != "INFLATE_HISTORY":
        return False
    # Packet K: mutate ChatSession in soffice (URP cannot touch .messages).
    if sl is None:
        _warn_missing_listener(op)
        return True
    _inflate_session_history(getattr(sl, "session", None))
    ms = getattr(sl, "model_selector", None)
    if ms is not None:
        from plugin.chatbot.dialogs import set_control_text
        from plugin.framework.client.model_fetcher import set_text_model

        set_control_text(ms, "writeragent-mock")
        set_text_model("writeragent-mock", update_lru=False)
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_calc_lifecycle(sl: Any, op: str) -> bool:
    # Factory scalc over URP after a Writer deck never returns (Dummy-thread
    # load vs VCL). Post the load onto soffice VCL; the URP client polls.
    if op == "OPEN_CALC":
        log.info("debug_sidebar OPEN_CALC posting factory/scalc to VCL sl=%s", sl is not None)
        _post_to_soffice_vcl(_load_visible_calc_factory, sl=sl)
    elif op == "CLOSE_CALC":
        _post_to_soffice_vcl(_close_visible_calc, sl=sl)
    else:
        return False
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_kick_peers(sl: Any, op: str) -> bool:
    if op != "KICK_PEERS":
        return False
    # Packet P URP: queues live in soffice; the test-process kick is a no-op.
    # Post to VCL via _post_to_soffice_vcl so peer sends drain on the
    # main UI thread. handle_debug_sidebar_command runs on a URP bridge
    # thread; calling kick_pending_peer_starts() there runs
    # start_extracted_peer_send and the stream drain without a working
    # VCL event pump and deadlocks URP.
    from plugin.doc.peer_message import kick_pending_peer_starts

    _post_to_soffice_vcl(kick_pending_peer_starts, sl=sl)
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_request_timeout(sl: Any, op: str) -> bool:
    # Packet I5: a short request_timeout read by the soffice sidebar (URP save is
    # not seen there); RESTORE puts back the value SHORT replaced.
    if op not in ("REQUEST_TIMEOUT_SHORT", "REQUEST_TIMEOUT_RESTORE"):
        return False
    global _SAVED_REQUEST_TIMEOUT
    from plugin.framework.config import get_config, save

    if op == "REQUEST_TIMEOUT_SHORT":
        if _SAVED_REQUEST_TIMEOUT is None:
            _SAVED_REQUEST_TIMEOUT = get_config("request_timeout")
        save({"request_timeout": 5})
    elif _SAVED_REQUEST_TIMEOUT is not None:
        save({"request_timeout": _SAVED_REQUEST_TIMEOUT})
        _SAVED_REQUEST_TIMEOUT = None
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_research_group_cap(sl: Any, op: str) -> bool:
    # Packet E25: the mock server binds 127.0.0.1, which research_group_cap caps at 1.
    # Patch soffice-side research_group_cap so the URP overlap test can run two researches at once.
    if op not in ("RESEARCH_GROUP_CAP_2", "RESEARCH_GROUP_CAP_RESTORE"):
        return False
    global _SAVED_RESEARCH_GROUP_CAP
    if op == "RESEARCH_GROUP_CAP_2":
        if _SAVED_RESEARCH_GROUP_CAP is None:
            _SAVED_RESEARCH_GROUP_CAP = _tool_loop.research_group_cap

        def _cap_two(endpoint: str) -> int:
            return 2

        setattr(_tool_loop, "research_group_cap", _cap_two)
    elif _SAVED_RESEARCH_GROUP_CAP is not None:
        setattr(_tool_loop, "research_group_cap", _SAVED_RESEARCH_GROUP_CAP)
        _SAVED_RESEARCH_GROUP_CAP = None
    _write_debug_snapshot(sl)
    return True


_DEBUG_CONFIG_OPS: dict[str, tuple[str, Any]] = {
    "AGENT_REVIEW_RECORD": ("doc.agent_edit_review_mode", "record"),
    "AGENT_REVIEW_OFF": ("doc.agent_edit_review_mode", "off"),
    "WEB_RESEARCH_PROMPT_ON": ("chatbot.prompt_for_web_research", True),
    "WEB_RESEARCH_PROMPT_OFF": ("chatbot.prompt_for_web_research", False),
}


@register_op_handler
def _op_config_ops(sl: Any, op: str) -> bool:
    if op not in _DEBUG_CONFIG_OPS:
        return False
    from plugin.framework.config import save

    key, val = _DEBUG_CONFIG_OPS[op]
    save({key: val})
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_kill_venv_worker(sl: Any, op: str) -> bool:
    # Packet E24: SIGKILL the live venv worker the way an OOM kill or crash would.
    # Only the child dies; the host side has to notice on its own.
    if op != "KILL_VENV_WORKER":
        return False
    global _VENV_WORKER_KILLS
    from plugin.scripting import venv_worker

    with venv_worker._registry_lock:
        managers = list(venv_worker._instances.values())
    for mgr in managers:
        warm = mgr._warm
        if warm is not None and warm.is_alive():
            warm.kill()
            _VENV_WORKER_KILLS += 1
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_simulate_termination(sl: Any, op: str) -> bool:
    # Packet M8: run the real XTerminateListener.notifyTermination that File > Exit
    # triggers, without quitting soffice (that would end the whole test run).
    if op != "SIMULATE_TERMINATION":
        return False
    import plugin.app as app

    listener = app.terminate_listener()
    if listener is None:
        log.warning("debug_sidebar SIMULATE_TERMINATION: no terminate listener installed")
    else:
        listener.notifyTermination(None)
    _write_debug_snapshot(sl)
    return True


@register_op_handler
def _op_slash(sl: Any, op: str) -> bool:
    # Slash ops only touch the Ask ListBox. Run inline like SNAPSHOT —
    # queue_executor.post is not drained on this URP path (no AsyncCallback).
    if op not in ("SLASH_REFRESH", "SLASH_ENTER", "SLASH_ESC"):
        return False
    from plugin.chatbot.slash_commands import enable_mock_slash_commands

    enable_mock_slash_commands()  # harness-only [mock] rows
    if sl is None:
        _warn_missing_listener(op)
        return True
    if op == "SLASH_REFRESH":
        _slash_refresh_in_soffice(sl)
    elif op == "SLASH_ENTER":
        _slash_key_in_soffice(sl, _KEY_RETURN, 0)
    else:
        _slash_key_in_soffice(sl, _KEY_ESCAPE, 0)
    _write_debug_snapshot(sl)
    return True


def _apply_panel_op(sl: Any, op: str) -> None:
    if op in ("RECORD_CLICKED", "STOP_REC_CLICKED", "SEND_CLICKED", "STOP_CLICKED"):
        sl.dispatch(SendEvent(SendEventKind[op]))
    elif op == "STOP_ACTION":
        # The Stop button's own ActionEvent path. During a take it steps
        # the take down (cancel a one-shot take) instead of STOP_CLICKED,
        # which the FSM ignores while not busy.
        StopButtonListener(sl).on_action_performed(None)
    elif op == "SET_AUDIO_0":
        set_audio_supported(False, listener=sl)
    elif op == "SET_AUDIO_1":
        set_audio_supported(True, listener=sl)
    elif op == "SET_TEXT_EMPTY":
        from plugin.chatbot.dialogs import set_control_text

        query = getattr(sl, "query_control", None)
        if query is not None:
            set_control_text(query, "")
        ss = sl.sidebar_state
        send = dataclasses.replace(ss.send, has_audio=False, has_text=False)
        sl.sidebar_state = dataclasses.replace(ss, send=send)
        sl.dispatch(SendEvent(SendEventKind.TEXT_UPDATED, has_text=False))
    elif op == "SET_TEXT_NONEMPTY":
        sl.dispatch(SendEvent(SendEventKind.TEXT_UPDATED, has_text=True))
    elif op == "SET_CHAT_MODE":
        from plugin.chatbot.chat_sidebar_mode import CHAT_MODE_CHAT

        sl.apply_sidebar_mode(CHAT_MODE_CHAT)
    else:
        log.warning("debug_sidebar unknown op %s", op)
    _write_debug_snapshot(sl)


@register_op_handler
def _op_panel_ops(sl: Any, op: str) -> bool:
    # Last in the table: every op no earlier handler claimed lands here, so a
    # missing listener warns exactly as the old fallthrough did.
    if sl is None:
        _warn_missing_listener(op)
        return True
    if getattr(sl, "queue_executor", None) is None:
        _apply_panel_op(sl, op)
        return True
    # Post, do not execute(): URP executeDispatch + blocking VCL wait deadlocks
    # (office sits idle, tests wait forever). AsyncCallback runs the apply on VCL.
    # _post_to_soffice_vcl initializes AsyncCallback before the post.
    # Force-marshal straight to the listener's executor skips that init, so
    # on a fresh panel the poke is a no-op and the op sits queued. Packet P's
    # opening STOP_CLICKED then runs seconds later, when KICK_PEERS first
    # pokes that executor, and cancels Calc's peer turn mid-flight (P1 never
    # sees write_range).
    _post_to_soffice_vcl(lambda: _apply_panel_op(sl, op), sl=sl)
    return True


def handle_debug_sidebar_command(command: str) -> None:
    """Run inside soffice (protocol handler). Packet G URP FSM ops + OPEN_CALC.

    ``DispatchHandler`` runs on the URP thread, and ``WRITERAGENT_TESTING=1``
    makes ``MainThread.post`` inline. Marshal FSM work onto the VCL executor
    before StartSendEffect so Stop Rec does not run _do_send off-thread.
    ``OPEN_CALC`` uses the same post-to-VCL rule: factory ``scalc`` over URP
    after a Writer deck never returns.
    """
    _require_debug()
    adopt_runtime_send_listeners()
    op, target_uid = _parse_debug_sidebar_command(command)
    # Prefer the URP client's document uid (executeDispatch frame). #802 bound
    # INFLATE to soffice getCurrentComponent(); leftover Calc after Packet P /
    # E12 is often still current there, so pads missed the Writer Send deck.
    sl = send_listener_for_uid(target_uid) if target_uid else None
    if sl is None:
        sl = (
            _listener_for_current_doc()
            if op == "INFLATE_HISTORY"
            else _listener_with_slash_popup(send_listener())
        )
    dispatch_debug_op(sl, op)


def _debug_sidebar_query(op: str, uid: str = "") -> str:
    """``INFLATE_HISTORY`` or ``INFLATE_HISTORY&uid=34`` for executeDispatch."""
    token = (op or "SNAPSHOT").strip()
    uid = str(uid or "").strip()
    if uid:
        return "%s&uid=%s" % (token, uid)
    return token


def _doc_frame(doc: Any) -> Any:
    if doc is None:
        return None
    return uno_read(lambda: doc.getCurrentController().getFrame() if doc.getCurrentController() is not None else None, None)


def execute_debug_sidebar_op(op: str, *, ctx: Any = None, doc: Any = None) -> dict[str, Any]:
    """URP client: dispatch ``org.extension.writeragent:chatbot.debug_sidebar.<OP>`` in soffice.

    Tip: pass *doc* to aim at that document's deck. On macOS the desktop's current
    component does not always follow the window brought to front.
    """
    _require_debug()
    uno_ctx = ctx if ctx is not None else _HOOK_CTX
    if uno_ctx is None:
        from plugin.framework.uno_context import get_ctx

        uno_ctx = get_ctx()
    if doc is None:
        doc = _urp_target_doc(uno_ctx)
    frame = _doc_frame(doc)
    if frame is None:
        raise RuntimeError("debug_sidebar: no frame for executeDispatch")
    uid = get_runtime_uid(doc) or ""
    smgr = uno_ctx.getServiceManager()
    helper = smgr.createInstanceWithContext("com.sun.star.frame.DispatchHelper", uno_ctx)

    def _dispatch(token: str) -> None:
        url = "%s:%s?%s" % (
            EXTENSION_ID_WRITERAGENT,
            _DEBUG_SIDEBAR_PREFIX,
            _debug_sidebar_query(token, uid),
        )
        helper.executeDispatch(frame, url, "", 0, ())

    _dispatch(op)
    if op.upper() != "SNAPSHOT":
        time.sleep(0.25)
        _dispatch("SNAPSHOT")
    return _read_debug_snapshot()


def _control_live(control: Any) -> bool:
    """True when a URP control still has its model and VCL peer (not disposed).

    ``UnoControl::dispose`` (toolkit/source/controls/unocontrol.cxx) clears both
    the peer and the model; checking both drops stale handles after a deck closes.
    """
    if control is None:
        return False
    return bool(
        uno_read(
            lambda: control.getModel() is not None and control.getPeer() is not None,
            False,
        )
    )


def _cache_urp_controls(ctx: Any, doc: Any, controls: dict[str, Any] | None) -> None:
    """Store *controls* under *doc*'s RuntimeUID only when ``send`` is live."""
    if not controls or doc is None or not _control_live(controls.get("send")):
        return
    uid = get_runtime_uid(doc)
    if uid:
        _URP_CONTROLS_CACHE[uid] = (ctx, controls)


def _live_urp_controls(ctx: Any, doc: Any) -> dict[str, Any] | None:
    """Cached controls for *doc* when ``send`` is still live, else None.

    A recycled soffice hands out a new ctx; those proxies are dropped.
    """
    if doc is None:
        return None
    uid = get_runtime_uid(doc)
    if not uid:
        return None
    entry = _URP_CONTROLS_CACHE.get(uid)
    if entry is None:
        return None
    cached_ctx, cached_controls = entry
    if cached_ctx is ctx and _control_live(cached_controls.get("send")):
        return cached_controls
    _URP_CONTROLS_CACHE.pop(uid, None)
    return None


def _urp_controls_for_doc(ctx: Any, doc: Any) -> dict[str, Any] | None:
    """Return cached sidebar controls for *doc*, walking the deck only on miss or disposal.

    Walking ``XSidebarProvider -> getDecks -> getPanels -> getDialog`` runs
    ``SidebarController::CreateDeck``, ``Deck::ResetPanels``, ``getHeightForWidth``,
    and ``SfxUnoPanel::getDialog`` under SolarMutex on the URP thread. Reusing the
    live controls avoids racing the VCL main thread during Stop Rec and streaming.
    """
    cached = _live_urp_controls(ctx, doc)
    if cached is not None:
        return cached
    controls = chat_dialog_controls(ctx, doc)
    _cache_urp_controls(ctx, doc, controls)
    return controls


def _urp_target_controls() -> dict[str, Any]:
    """Chat controls of the current doc, else of the last doc a test focused.

    Tip: on macOS, after a Calc window closes, the desktop's current component
    can stay on a doc with no chat deck even though Writer is in front.
    """
    ctx = _HOOK_CTX
    if ctx is None:
        return {}
    controls = _urp_controls_for_doc(ctx, current_component(ctx))
    if controls:
        return controls
    doc = _HOOK_DOC
    if doc is not None:
        return _urp_controls_for_doc(ctx, doc) or {}
    return {}


def _urp_target_doc(ctx: Any) -> Any:
    doc = current_component(ctx)
    if _HOOK_DOC is not None and not _urp_controls_for_doc(ctx, doc) and _urp_controls_for_doc(ctx, _HOOK_DOC):
        return _HOOK_DOC
    return doc


def _urp_send_control() -> Any:
    return _urp_target_controls().get("send")


def _try_click_send_for_kind(kind: SendEventKind) -> bool:
    """G1 path: Record / Stop Rec are the same widget. Click when the label matches."""
    send = _urp_send_control()
    if send is None:
        return False
    label = _control_label(send).lower()
    if kind == SendEventKind.RECORD_CLICKED and "record" in label and "stop rec" not in label:
        uno_click(send)
        return True
    if kind == SendEventKind.STOP_REC_CLICKED and "stop rec" in label:
        uno_click(send)
        return True
    return False


def _send_label_lower() -> str:
    return _control_label(_urp_send_control()).lower()


def _urp_record_click_took() -> bool:
    """True once a URP Record click left the idle Record state.

    Stop Rec is the usual sign. A stub silence auto-stop can flip the label
    straight on to Send (busy, Stop enabled) between two polls.
    """
    label = _send_label_lower()
    if "stop rec" in label or (label and "record" not in label):
        return True
    return control_enabled(_urp_target_controls().get("stop")) is True


def _wait_for(timeout: float, pred: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _sl(listener: Any = None) -> Any:
    return listener if listener is not None else send_listener()


def _require_listener(listener: Any = None) -> Any:
    sl = _sl(listener)
    if sl is None:
        raise RuntimeError("no live SendButtonListener")
    return sl


def _send_event_or_urp(kind: SendEventKind, *, listener: Any = None) -> None:
    sl = _sl(listener)
    if sl is not None:
        sl.dispatch(SendEvent(kind))
        return
    took = False
    if kind == SendEventKind.RECORD_CLICKED:
        _wait_for(1.5, lambda: "record" in _send_label_lower() and "stop rec" not in _send_label_lower())
        spawns_before = _fake_stt_hooks.read_fake_stt_state().get("spawn_count", 0)
        took = _try_click_send_for_kind(kind) and _wait_for(
            2.0,
            lambda: _urp_record_click_took() or _fake_stt_hooks.read_fake_stt_state().get("spawn_count", 0) > spawns_before,
        )
    elif kind == SendEventKind.STOP_REC_CLICKED:
        _wait_for(2.0, lambda: "stop rec" in _send_label_lower())
        took = _try_click_send_for_kind(kind) and _wait_for(
            1.5, lambda: "stop rec" not in _send_label_lower()
        )
    else:
        took = _try_click_send_for_kind(kind)
    if not took:
        execute_debug_sidebar_op(kind.name)


def _panel_frame(panel: Any) -> Any:
    return getattr(panel, "xFrame", None) or getattr(panel, "Frame", None)


def _frames_match(left: Any, right: Any) -> bool:
    """True when *left* and *right* are the same frame.

    PyUNO hands out distinct wrappers; bare ``is`` misses after Packet P / E12
    reopen the Writer deck. ``uno_same`` is the product identity test.

    Off the main thread, identity is ``is`` only. ``uno_same`` is
    main-thread-only. ``handle_debug_sidebar_command`` runs on the URP
    thread, the guard raises, and this ``except`` turns that into a miss.
    ``sidebar_panel`` then returns ``panels[0]``.
    """
    if left is None or right is None:
        return False
    if left is right:
        return True
    from plugin.framework.queue_executor import main

    if not main.is_current():
        return False
    from plugin.framework.uno_context import uno_same

    return uno_read(lambda: bool(uno_same(left, right)), False)


def _listener_torn_down(listener: Any) -> bool:
    """True when deck close already set ``_panel_teardown`` on the listener."""
    return bool(getattr(listener, "_panel_teardown", False))


def _panel_send_listener(panel: Any) -> Any:
    if panel is None:
        return None
    listener = getattr(panel, "send_listener", None)
    if listener is None or _listener_torn_down(listener):
        return None
    return listener


def _prune_teardown_listeners() -> None:
    """Drop closed decks from the strong adopt list so they can be collected."""
    if not _LIVE_SEND_LISTENERS:
        return
    kept = [obj for obj in _LIVE_SEND_LISTENERS if not _listener_torn_down(obj)]
    if len(kept) != len(_LIVE_SEND_LISTENERS):
        _LIVE_SEND_LISTENERS[:] = kept


def _current_frame() -> Any:
    """Frame of ``desktop.getCurrentComponent()``, or None.

    Packet K inflate / URP debug ops must bind this frame. WeakSet[0] is
    leftover Calc after Packet P / E12 (those panels stay alive because
    ``_LIVE_SEND_LISTENERS`` holds a strong ref).
    """
    from plugin.framework.uno_context import get_ctx

    return uno_read(lambda: _doc_frame(current_component(_HOOK_CTX or get_ctx())), None)


def sidebar_panel(frame: Any = None, *, uid: str = "") -> Any:
    """Return the live ``ChatPanelElement`` for *uid* or *frame*.

    When *frame* is omitted and several decks are live, prefer the current
    component. A single live panel is still returned when nothing was named.

    A named frame that does not match returns None. ``panels[0]`` is
    only the no-frame, one-deck debug fallback. A frame miss (including
    ``uno_same`` raising off the URP thread) that falls through to
    ``panels[0]`` is the leftover-Calc pad from Packet K.
    """
    _require_debug()
    panels = iter_live_chat_panels()
    if not panels:
        return None
    token = str(uid or "").strip()
    if token:
        for panel in panels:
            if str(getattr(panel, "_live_panel_uid", "") or "") == token:
                return panel
        return None
    if frame is not None:
        for panel in panels:
            if _frames_match(_panel_frame(panel), frame):
                return panel
        return None
    target = _current_frame()
    if target is not None:
        for panel in panels:
            if _frames_match(_panel_frame(panel), target):
                return panel
    if len(panels) == 1:
        return panels[0]
    return None


def desktop_from_ctx(ctx: Any) -> Any:
    """Desktop from the remote ``ctx`` without ``get_ctx()`` (avoids disposed fallbacks)."""
    _require_debug()
    smgr = ctx.getServiceManager()
    return smgr.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)


def current_component(ctx: Any) -> Any:
    _require_debug()
    return desktop_from_ctx(ctx).getCurrentComponent()


def component_is_calc(doc: Any) -> bool:
    """``supportsService`` over URP. Do not use ``is_calc`` (``@main_thread_only``)."""
    _require_debug()
    if doc is None:
        return False
    return uno_read(lambda: bool(doc.supportsService(CALC_DOCUMENT_SERVICE)), False)


def iter_desktop_components(ctx: Any) -> list[Any]:
    """Open models from ``XDesktop.getComponents()`` (URP-safe enumeration)."""
    _require_debug()
    desktop = desktop_from_ctx(ctx)
    comps = getattr(desktop, "getComponents", lambda: None)()
    if comps is None or not hasattr(comps, "createEnumeration"):
        return []
    from plugin.framework.uno_context import enum_has_more

    enum = comps.createEnumeration()
    out: list[Any] = []
    while True:
        try:
            if not enum_has_more(enum):
                break
            out.append(enum.nextElement())
        except Exception:
            break
    return out


def find_calc_component(ctx: Any) -> Any:
    """First open Calc model, or None. Does not load a document."""
    _require_debug()
    for doc in iter_desktop_components(ctx):
        if component_is_calc(doc):
            return doc
    return None


def close_component(doc: Any) -> None:
    """Close *doc* if it is still alive. Swallows dispose-after-close."""
    _require_debug()
    if doc is None:
        return
    if hasattr(doc, "close"):
        best_effort(lambda: doc.close(True), "close component")
    elif hasattr(doc, "dispose"):
        best_effort(doc.dispose, "dispose component")


def _close_visible_calc() -> None:
    """Close every open Calc on soffice VCL (run via :func:`_post_to_soffice_vcl`)."""
    from plugin.framework.uno_context import get_ctx

    for doc in list(iter_desktop_components(get_ctx())):
        if component_is_calc(doc):
            close_component(doc)


def close_calc_document(ctx: Any, doc: Any, *, timeout: float = 10.0) -> None:
    """Close the visible Calc on soffice's main thread and wait until it is gone.

    Tip: a URP doc.close() runs on a soffice URP thread. On macOS that thread's
    autoreleased AppKit menus are freed when it exits, off the main thread, and
    LibreOffice aborts (NSMenu dealloc, R5). On Linux it raced VCL idle tasks (E23).
    """
    _require_debug()
    if doc is None:
        return
    try:
        execute_debug_sidebar_op("CLOSE_CALC", ctx=ctx)
    except Exception:
        log.debug("CLOSE_CALC dispatch failed", exc_info=True)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline and find_calc_component(ctx) is not None:
        time.sleep(0.1)
    if find_calc_component(ctx) is not None:
        close_component(doc)


def _load_visible_calc_factory() -> None:
    """Create a visible Calc on soffice VCL. ``_blank`` keeps the Writer window.

    URP ``loadComponentFromURL('private:factory/scalc')`` after a Writer deck
    never returns (120s watchdog; File→New Spreadsheet on VCL is fine). This
    job must run via :func:`_post_to_soffice_vcl`, not on the Dummy URP thread.
    """
    from plugin.framework.uno_context import get_ctx, get_desktop

    try:
        desktop = get_desktop(get_ctx())
        desktop.loadComponentFromURL("private:factory/scalc", "_blank", 0, ())
        log.info("OPEN_CALC: loaded factory/scalc _blank on VCL")
    except Exception:
        log.exception("OPEN_CALC: factory/scalc _blank failed")
        raise


def _post_to_soffice_vcl(fn: Callable[[], None], *, sl: Any = None) -> None:
    """Enqueue *fn* on soffice VCL. Do not run it inline on the URP Dummy thread.

    ``WRITERAGENT_TESTING=1`` makes ``MainThread.post`` inline. Force-marshal
    so AsyncCallback runs the work on VCL. ``execute()`` from URP dispatch
    deadlocks (office idle, tests wait forever) — same as Packet G FSM ops.
    """
    qe = getattr(sl, "queue_executor", None) if sl is not None else None
    if qe is None:
        from plugin.framework.queue_executor import main

        qe = main
    # force marshal skips _get_async_callback inside post(); without a prior
    # init, _poke_main_thread is a no-op and the factory load never runs
    # (E12 2026-09-08: "poke skipped (no AsyncCallback)" after OPEN_CALC).
    init_cb = getattr(qe, "_get_async_callback", None)
    if callable(init_cb):
        try:
            init_cb()
        except Exception:
            log.exception("debug_sidebar: AsyncCallback init failed")
    qe.post(fn, force_queue=True)


def open_calc_document(ctx: Any, *, timeout: float = 30.0) -> Any:
    """Open a visible Calc after a Writer deck without blocking URP on factory/scalc.

    Dual-peer / E12 / G17 recipe: keep Writer open, call this, then
    :func:`adopt_chat_sidebar` on the returned model. Never call
    ``desktop.loadComponentFromURL('private:factory/scalc', …)`` from the
    URP test process after ``show_writeragent_chat_deck``.
    """
    _require_debug()
    existing = find_calc_component(ctx)
    if existing is not None:
        return existing
    execute_debug_sidebar_op("OPEN_CALC", ctx=ctx)
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() <= deadline:
        found = find_calc_component(ctx)
        if found is not None:
            return found
        time.sleep(0.25)
    raise RuntimeError(
        "Calc did not appear after OPEN_CALC (factory/scalc was posted to VCL; "
        "do not loadComponentFromURL factory/scalc over URP after a Writer deck)"
    )


def adopt_chat_sidebar(ctx: Any, doc: Any, *, timeout: float = 20.0) -> tuple[Any, Any]:
    """Show WriterAgentDeck on *doc* and return ``(controls, send_listener)``."""
    _require_debug()
    controls = wait_for_chat_dialog_controls(ctx, timeout=timeout, doc=doc)
    adopt_runtime_send_listeners()
    return controls, send_listener(_doc_frame(doc))


def uno_click(control: Any) -> None:
    """Fire the control's default accessible action (button click) over URP."""
    _require_debug()
    acc = control.getAccessibleContext()
    if acc is not None and hasattr(acc, "doAccessibleAction"):
        acc.doAccessibleAction(0)
        return
    raise RuntimeError("control has no accessible click")


def _query_uno_interface(obj: Any, typename: str) -> Any:
    """PyUNO ``queryInterface`` needs ``uno.getTypeByName``, not the IDL class."""
    if obj is None or not hasattr(obj, "queryInterface"):
        return None
    return obj.queryInterface(uno.getTypeByName(typename))


def sidebar_provider(controller: Any) -> Any:
    """Return ``XSidebarProvider`` (decks / setVisible), or None.

    On ``SwXTextView``, ``getDecks`` is ``controller.Sidebar`` (the property),
    not a method on the controller. ``queryInterface(XSidebarProvider)`` on
    the controller is None. Prefer the property, then a controller that
    already has ``getDecks``.
    """
    _require_debug()
    if controller is None:
        return None
    sidebar = getattr(controller, "Sidebar", None)
    if sidebar is not None and callable(getattr(sidebar, "getDecks", None)):
        return sidebar
    if callable(getattr(controller, "getDecks", None)):
        return controller
    return _query_uno_interface(controller, "com.sun.star.ui.XSidebarProvider")


def sidebar_deck_names(doc: Any) -> list[str]:
    """Deck ids from XSidebarProvider, or empty if the API is unavailable."""
    _require_debug()
    if doc is None:
        return []

    def _read() -> list[str]:
        provider = sidebar_provider(doc.getCurrentController())
        if provider is not None:
            decks = provider.getDecks()
            if hasattr(decks, "getElementNames"):
                return [str(n) for n in decks.getElementNames()]
        return []

    return uno_read(_read, [])


def _panel_root_window(panel: Any) -> Any:
    if panel is None:
        return None
    for attr in ("getDialog", "getWindow"):
        getter = getattr(panel, attr, None)
        if callable(getter):
            win = uno_read(getter, None)
            if win is not None:
                return win
    return getattr(panel, "Window", None) or getattr(panel, "PanelWindow", None)


def _control_container(window: Any) -> Any:
    if window is None:
        return None
    if hasattr(window, "getControl"):
        return window
    return _query_uno_interface(window, "com.sun.star.awt.XControlContainer") or window


_CHAT_CONTROL_NAMES = (
    "query",
    "send",
    "stop",
    "clear",
    "response",
    "response_rich",
    "status",
    "model_selector",
    "reasoning_effort_selector",
    "chat_mode_selector",
    "slash_popup",
)


def _controls_from_window(window: Any) -> dict[str, Any] | None:
    root = _control_container(window)
    if root is None or not hasattr(root, "getControl"):
        return None
    out: dict[str, Any] = {}
    for name in _CHAT_CONTROL_NAMES:
        ctrl = root.getControl(name)
        if ctrl is not None:
            out[name] = ctrl
    if "query" in out and "send" in out:
        return out
    return None


def chat_dialog_controls(ctx: Any, doc: Any, *, fallback_index: bool = True) -> dict[str, Any] | None:
    """Controls on the live WriterAgent chat panel dialog (out-of-process URP).

    ``fallback_index`` false skips ``XPanels.getByIndex`` when ``ChatPanel``
    is not a current name. ``wait_for_chat_dialog_controls`` passes false so a
    flicker after the stable polls cannot construct ``SfxUnoPanel``.
    """
    _require_debug()
    if doc is None:
        return None
    try:
        controller = doc.getCurrentController()
        provider = sidebar_provider(controller)
        if provider is None:
            return None
        decks = provider.getDecks()
        deck = None
        if hasattr(decks, "hasByName") and decks.hasByName("WriterAgentDeck"):
            deck = decks.getByName("WriterAgentDeck")
        if deck is None:
            return None
        panels = deck.getPanels()
        panel = None
        if hasattr(panels, "hasByName") and panels.hasByName("ChatPanel"):
            panel = panels.getByName("ChatPanel")
        elif fallback_index and hasattr(panels, "getByIndex"):
            panel = panels.getByIndex(0)
        return _controls_from_window(_panel_root_window(panel))
    except Exception:
        log.debug("chat_dialog_controls failed", exc_info=True)
    return None


def send_listener(frame: Any = None, *, uid: str = "") -> Any:
    _require_debug()
    _prune_teardown_listeners()
    panels = iter_live_chat_panels()
    panel = sidebar_panel(frame, uid=uid)
    sl = _panel_send_listener(panel)
    if sl is not None:
        # Do not steal a leftover slash-popup listener from another deck.
        # Packet K inflate + URP Send must share this panel's ChatSession.
        return sl
    # A named frame or uid already picked a deck. Do not substitute another
    # window's listener when that deck missed (uno_same off the URP thread
    # must not fall through to panels[0] or another deck's listener).
    if frame is not None or panel is not None or uid or len(panels) > 1:
        return None
    with_popup = [
        obj for obj in _LIVE_SEND_LISTENERS if getattr(obj, "slash_popup", None) is not None and not _listener_torn_down(obj)
    ]
    if with_popup:
        return with_popup[-1]
    if _LIVE_SEND_LISTENERS:
        return _LIVE_SEND_LISTENERS[-1]
    return None


def _listener_for_current_doc() -> Any:
    """SendButtonListener for the current component (Packet K inflate)."""
    from plugin.framework.uno_context import get_ctx

    sl = uno_read(lambda: send_listener_for_doc(current_component(_HOOK_CTX or get_ctx())), None)
    return sl if sl is not None else send_listener()


def _listener_with_slash_popup(sl: Any) -> Any:
    """Prefer a SendButtonListener that already has the Ask-box controller."""
    if sl is not None and not _listener_torn_down(sl) and getattr(sl, "slash_popup", None) is not None:
        return sl
    for obj in list(_LIVE_SEND_LISTENERS):
        if _listener_torn_down(obj):
            continue
        if getattr(obj, "slash_popup", None) is not None:
            return obj
    for panel in iter_live_chat_panels():
        cand = _panel_send_listener(panel)
        if cand is not None and getattr(cand, "slash_popup", None) is not None:
            return cand
    if _listener_torn_down(sl):
        return None
    return sl


def adopt_runtime_send_listeners() -> int:
    """Find ``SendButtonListener`` instances already wired by the installed factory."""
    _require_debug()
    from plugin.chatbot.panel_factory import iter_debug_live_chat_panels

    found = 0
    for panel in iter_debug_live_chat_panels():
        obj = getattr(panel, "send_listener", None)
        if obj is None:
            continue
        try:
            if getattr(obj, "dispatch", None) is None:
                continue
            if getattr(obj, "query_control", None) is None:
                continue
        except Exception:
            log.debug("skipping send listener whose attributes raised", exc_info=True)
            continue
        if _listener_torn_down(obj):
            continue
        if obj not in _LIVE_SEND_LISTENERS:
            _LIVE_SEND_LISTENERS.append(obj)
            found += 1
    _prune_teardown_listeners()
    return found


def _writeragent_deck(provider: Any) -> Any:
    """Return the WriterAgent XDeck from *provider*, or None."""
    if provider is None:
        return None

    def _find():
        decks = provider.getDecks()
        if decks is None:
            return None
        name = "WriterAgentDeck"
        if hasattr(decks, "hasByName") and decks.hasByName(name):
            return decks.getByName(name)
        names = list(decks.getElementNames()) if hasattr(decks, "getElementNames") else []
        for deck_name in names:
            if "WriterAgent" in str(deck_name):
                return decks.getByName(deck_name)
        return None

    return uno_read(_find, None)


def _uno_user_profile() -> bool:
    """True under ``make test-mock-sidebar`` (visible soffice on the user profile)."""
    return os.environ.get("WRITERAGENT_UNO_USER_PROFILE") == "1"


def _vcl_idle_once(ctx: Any) -> None:
    """One VCL idle pump, or a short sleep when that pump would hang the URP pipe.

    A visible user-profile soffice or a missing ctx sleeps 0.05 s instead of
    calling ``processEventsToIdle``, which can hang the URP pipe.
    """
    # Visible user-profile soffice: processEventsToIdle over URP can hang the pipe.
    if _uno_user_profile() or ctx is None:
        time.sleep(0.05)
        return
    process_events_to_idle(ctx, rounds=1, force=True)


def _writeragent_panel_named(doc: Any) -> tuple[bool, bool]:
    """Return ``(named, deck_ready)`` without constructing ``SfxUnoPanel``.

    ``named`` is true when WriterAgentDeck is active and ``ChatPanel`` is one
    of its names. ``deck_ready`` is false when that deck is missing or inactive,
    so the caller may show it again. An active deck whose
    ``hasByName("ChatPanel")`` is false is a name flicker: ``named`` is false
    and ``deck_ready`` stays true.

    ``XDeck.isActive`` and ``XPanels.hasByName`` do not construct ``SfxUnoPanel``.
    ``getByName`` and ``getByIndex`` do (sfx2/source/sidebar/UnoPanels.cxx:53
    and :134). An inactive deck returns before ``getPanels``.
    """
    if doc is None:
        return False, False
    provider = sidebar_provider(doc.getCurrentController())
    deck = _writeragent_deck(provider)
    if deck is None or not deck.isActive():
        return False, False
    # SfxUnoDeck::getPanels always returns a new SfxUnoPanels
    # (sfx2/source/sidebar/UnoDeck.cxx:109-115), which implements hasByName.
    return bool(deck.getPanels().hasByName("ChatPanel")), True


def show_writeragent_chat_deck(ctx: Any, doc: Any) -> None:
    """Make the WriterAgent sidebar deck visible on *doc* (debug tests).

    Does nothing when WriterAgentDeck is already showing, so a poll does not
    take the focus again. Otherwise ``open_writeragent_deck`` opens the sidebar
    or switches it to that deck; see its docstring for which call toggles. Do
    not dispatch ``.uno:Sidebar``, which toggles. ``--norestore`` skips
    crash-recovery so this path is what reopens the deck for mock-sidebar tests.
    """
    _require_debug()
    if doc is None:
        return
    controller = doc.getCurrentController()
    if controller is None:
        return
    provider = sidebar_provider(controller)
    if provider is not None and provider.isVisible():
        deck = _writeragent_deck(provider)
        if deck is not None and deck.isActive():
            return
    best_effort(lambda: open_writeragent_deck(ctx, controller), "show_writeragent_chat_deck dispatch failed")


def wait_for_chat_dialog_controls(
    ctx: Any, timeout: float = 20.0, *, doc: Any = None
) -> dict[str, Any] | None:
    """Show WriterAgentDeck and return query+send from one panel lookup.

    Pass *doc* to target a specific model (Calc after :func:`open_calc_document`,
    Packet P dual Writer+Calc). Default is ``current_component``. A live cached
    send control is shown again and returned without a panel lookup. Otherwise
    this polls ``XDeck.isActive`` and ``XPanels.hasByName`` until ``ChatPanel``
    has been named on two polls in a row or *timeout* elapses, then looks the
    panel up once with ``fallback_index=False``. A missing or inactive deck is
    shown again at most every 0.4 s. An active deck whose panel name flickers
    is not shown again. Between polls, :func:`_vcl_idle_once` pumps VCL, or
    sleeps 0.05 s when ``WRITERAGENT_UNO_USER_PROFILE=1``; that mode also
    sleeps 0.25 s so the poll does not re-walk the deck on every tick.
    """
    global _HOOK_CTX, _HOOK_DOC
    _HOOK_CTX = ctx
    if doc is not None:
        _HOOK_DOC = doc
    _require_debug()
    try:
        target = doc if doc is not None else current_component(ctx)
    except Exception:
        log.debug("wait_for_chat_dialog_controls target failed", exc_info=True)
        return None
    cached = _live_urp_controls(ctx, target)
    try:
        show_writeragent_chat_deck(ctx, target)
    except Exception:
        log.debug("wait_for_chat_dialog_controls show failed", exc_info=True)
    if cached is not None:
        return cached
    # isActive / hasByName do not construct SfxUnoPanel. Two named polls in a
    # row, with an idle between them, then one constructing lookup. A re-show
    # only dispatches the deck command; it never calls XPanels.getByName/getByIndex.
    now = time.monotonic()
    deadline = now + max(0.0, timeout)
    last_show = now
    stable = 0
    while stable < 2 and time.monotonic() <= deadline:
        try:
            named, deck_ready = _writeragent_panel_named(target)
        except Exception:
            log.debug("wait_for_chat_dialog_controls panel poll failed", exc_info=True)
            named, deck_ready = False, False
        # A dropped dispatch (Calc's frame can exist before its sidebar) is
        # retried while the deck is missing or inactive, and not more often
        # than every 0.4 s. A hasByName flicker on an active deck is left alone.
        if not deck_ready and time.monotonic() - last_show >= 0.4:
            try:
                show_writeragent_chat_deck(ctx, target)
            except Exception:
                log.debug("wait_for_chat_dialog_controls show failed", exc_info=True)
            last_show = time.monotonic()
            stable = 0
        else:
            stable = stable + 1 if named else 0
        if stable >= 2 or time.monotonic() > deadline:
            break
        _vcl_idle_once(ctx)
        # This loop only. _vcl_idle_once stays a 0.05 s sleep so pump_until
        # keeps its pace; user-profile polls here also wait 0.25 s.
        if _uno_user_profile():
            time.sleep(0.25)
    if stable < 2:
        return None
    # LO 26.2: SfxUnoPanel's constructor dereferences a null deck
    # descriptor (sfx2/source/sidebar/UnoPanel.cxx:36) right after a switch.
    last = chat_dialog_controls(ctx, target, fallback_index=False)
    _cache_urp_controls(ctx, target, last)
    return last


def control_enabled(control: Any) -> bool | None:
    """``model.Enabled`` over URP, or None if unreadable."""
    _require_debug()
    if control is None:
        return None
    return uno_read(lambda: bool(getattr(control.getModel(), "Enabled", None)), None)


def send_listener_for_doc(doc: Any) -> Any:
    """``send_listener`` bound to *doc*'s frame (dual-deck Packet P)."""
    _require_debug()
    frame = _doc_frame(doc)
    if frame is None:
        # A closing doc has no frame. send_listener(None) would fall back to
        # another window's listener.
        return None
    return send_listener(frame)


def send_listener_for_uid(uid: str) -> Any:
    """``SendButtonListener`` for *uid* (production live-panel map, then debug walk).

    Packet K inflate must not use soffice ``getCurrentComponent()`` when the
    URP client already named the Writer RuntimeUID. Resolve by uid: a leftover
    Calc can still be ``getCurrentComponent()`` in soffice, and inflate must
    not bind to that deck.
    """
    _require_debug()
    token = str(uid or "").strip()
    if not token:
        return None
    from plugin.doc.live_panels import get_live_panel

    panel = get_live_panel(token)
    sl = _panel_send_listener(panel)
    if sl is not None:
        return sl
    # Debug WeakSet panels store the uid at register. Match that before
    # get_runtime_uid, which is main-thread-only and raises on the URP thread.
    sl = _panel_send_listener(sidebar_panel(uid=token))
    if sl is not None:
        return sl
    from plugin.framework.queue_executor import main

    if not main.is_current():
        return None

    for sl in iter_send_listeners():
        frame = getattr(sl, "frame", None)
        if frame is None:
            continue

        def _model(f: Any = frame) -> Any:
            return f.getController().getModel()

        model = uno_read(_model, None)
        if model is not None and str(get_runtime_uid(model) or "") == token:
            return sl
    return None


def iter_send_listeners() -> list[Any]:
    """All live SendButtonListeners (panels first, then adopted OXT copies)."""
    _require_debug()
    adopt_runtime_send_listeners()
    _prune_teardown_listeners()
    candidates = [_panel_send_listener(p) for p in iter_live_chat_panels()] + [
        sl for sl in list(_LIVE_SEND_LISTENERS) if not _listener_torn_down(sl)
    ]
    out: list[Any] = []
    seen: set[int] = set()
    for sl in candidates:
        if sl is None:
            continue
        ident = id(sl)
        if ident not in seen:
            seen.add(ident)
            out.append(sl)
    return out


def ensure_sidebar_chat_mode(
    controls: dict[str, Any] | None,
    *,
    doc_type: str = "writer",
    listener: Any = None,
) -> None:
    """Select main Chat (not Librarian) so Packet F hits the chat completions path."""
    _require_debug()
    if not controls:
        return
    sel = controls.get("chat_mode_selector")
    if sel is not None:
        from plugin.chatbot.chat_sidebar_mode import (
            CHAT_MODE_CHAT,
            set_selector_mode_with_flags,
            sidebar_mode_flags_for_doc_type,
        )

        set_selector_mode_with_flags(sel, CHAT_MODE_CHAT, sidebar_mode_flags_for_doc_type(doc_type))
    sl = _sl(listener)
    if sl is not None:
        from plugin.chatbot.chat_sidebar_mode import CHAT_MODE_CHAT

        sl.apply_sidebar_mode(CHAT_MODE_CHAT)
    else:
        execute_debug_sidebar_op("SET_CHAT_MODE")


def set_query_text_via_controls(controls: dict[str, Any], text: str, *, listener: Any = None) -> None:
    """Set the query box over URP so QueryTextListener can enable Send."""
    _require_debug()
    from plugin.chatbot.dialogs import set_control_text

    if "query" in controls:
        set_control_text(controls["query"], text)
    sl = _sl(listener)
    if sl is not None:
        sl.dispatch(SendEvent(SendEventKind.TEXT_UPDATED, has_text=bool(text.strip())))
    else:
        execute_debug_sidebar_op("SET_TEXT_NONEMPTY" if text.strip() else "SET_TEXT_EMPTY")


def wait_controls_send_finished(
    controls: dict[str, Any],
    timeout: float = 60.0,
    *,
    transcript_fn: Callable[[], str] | None = None,
    wait_for: str | None = None,
    before: str = "",
) -> bool:
    """Wait until Stop is idle and optional new transcript text appeared.

    Out-of-process tests cannot read ``SendButtonListener.is_busy``. Stop is
    enabled while a send is in flight (Packet F HTTP errors included).
    """
    _require_debug()
    deadline = time.monotonic() + max(0.0, timeout)
    stop = controls.get("stop")
    # Let the click start; HTTP 500 can finish before the first poll.
    time.sleep(0.25)
    saw_busy = False

    def _needle(text: str, *, strict: bool) -> bool:
        assert wait_for is not None
        n, low = wait_for.lower(), text.lower()
        a = low.rfind("assistant:")
        if a >= 0:
            if n in low[a:]:
                return True
            if strict:
                return False
        return ("[" in text) and (n in low)

    while time.monotonic() <= deadline:
        en = control_enabled(stop) if stop is not None else None
        busy = en is True
        if busy:
            saw_busy = True
        body = transcript_fn() if transcript_fn is not None else ""
        suffix = body[len(before) :] if before and body.startswith(before) else body
        fake_st = _fake_tts_hooks.read_fake_tts_state()
        speech_busy = bool(fake_st.get("speaking") or fake_st.get("alive"))
        if wait_for:
            found = _needle(suffix, strict=True)
            # Only search the whole control when a rich rerender dropped the prefix.
            # ``body != before`` is too weak: any new character plus a needle already
            # in earlier turns (Packet C truncated banner) would look finished.
            if not found and before and body and not body.startswith(before):
                found = _needle(body, strict=True)
            if found and (not busy or speech_busy):
                return True
        else:
            found = bool(suffix.strip()) or (not before and bool(body.strip()))
            if (saw_busy or found) and (not busy or (found and speech_busy)):
                return True
        time.sleep(0.15)
    if wait_for and transcript_fn is not None:
        body = transcript_fn()
        suffix = body[len(before) :] if before and body.startswith(before) else body
        if _needle(suffix, strict=False):
            return True
        if before and body and not body.startswith(before) and _needle(body, strict=False):
            return True
        return False
    en = control_enabled(stop) if stop is not None else None
    return en is not True


def _control_label(control: Any) -> str:
    if control is None:
        return ""
    return best_effort(lambda: str(getattr(control.getModel(), "Label", "") or ""), "control label read failed", default="") or ""


def _on_query_text(popup: Any, text: str) -> bool:
    on_text = getattr(popup, "on_query_text", None) if popup is not None else None
    if callable(on_text):
        on_text(text or "")
        return True
    return False


def set_query_text(text: str, *, listener: Any = None) -> None:
    """Set the query box and dispatch ``TEXT_UPDATED`` (same as ``QueryTextListener``)."""
    _require_debug()
    sl = _sl(listener)
    if sl is not None:
        query = getattr(sl, "query_control", None)
        set_query_text_via_controls({"query": query}, text, listener=sl)
        _on_query_text(getattr(sl, "slash_popup", None), text)
        return
    ctx = _HOOK_CTX
    if ctx is not None:
        controls = _urp_target_controls()
        set_query_text_via_controls(controls, text)
        # QueryTextListener may not fire over URP setText; refresh inside soffice.
        if not _on_query_text(ensure_slash_popup(), text):
            if (text or "").lstrip().startswith("/") or not (text or "").strip():
                execute_debug_sidebar_op("SLASH_REFRESH")


def query_text(*, listener: Any = None) -> str:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        return ""
    from plugin.chatbot.dialogs import get_control_text

    return get_control_text(getattr(sl, "query_control", None), default="")


def _slash_control_near_query(query: Any) -> Any:
    if query is None:
        return None
    for getter_name in ("getContext", "getPeer"):
        getter = getattr(query, getter_name, None)
        if not callable(getter):
            continue
        cur = uno_read(getter, None)
        hops = 0
        while cur is not None and hops < 6:
            hops += 1
            get_control = getattr(cur, "getControl", None)
            if callable(get_control):

                def _slash_ctrl(gc: Any = get_control) -> Any:
                    return gc("slash_popup")

                ctrl = uno_read(_slash_ctrl, None)
                if ctrl is not None:
                    return ctrl
            parent = getattr(cur, "getParent", None)
            cur = parent() if callable(parent) else None
    return None


def _attach_slash_popup_on_listener(sl: Any) -> Any:
    if sl is None:
        return None
    popup = getattr(sl, "slash_popup", None)
    if popup is not None:
        return popup
    query = getattr(sl, "query_control", None)
    ctrl = _slash_control_near_query(query)
    if ctrl is None:
        return None
    from plugin.chatbot.slash_popup import SlashPopupController

    popup = SlashPopupController(ctrl, sl, query)
    sl.slash_popup = popup
    return popup


def _slash_lru_names() -> list[str]:
    from plugin.chatbot.slash_commands import load_slash_lru

    return best_effort(lambda: list(load_slash_lru()), "load slash lru", default=[]) or []


def _slash_snapshot_fields(sl: Any) -> dict[str, Any]:
    popup = _attach_slash_popup_on_listener(sl)
    if popup is None:
        return {"slash_available": False, "slash_visible": False, "slash_items": [], "slash_selected": None}
    return {
        "slash_available": True,
        "slash_visible": bool(getattr(popup, "is_open", False)),
        "slash_items": list(getattr(popup, "visible_names", None) or []),
        "slash_selected": getattr(popup, "selected_name", None),
    }


def _slash_refresh_in_soffice(sl: Any) -> None:
    from plugin.chatbot.dialogs import get_control_text

    popup = _attach_slash_popup_on_listener(sl)
    if popup is None:
        return
    popup.on_query_text(get_control_text(getattr(sl, "query_control", None), default=""))


def _slash_key_in_soffice(sl: Any, key_code: int, modifiers: int) -> None:
    popup = _attach_slash_popup_on_listener(sl)
    if popup is None:
        return
    popup.handle_key(int(key_code), int(modifiers))


class _UrpSlashHost:
    """Stand-in SendButtonListener so the popup can run over URP without gc."""

    query_control: Any
    response_control: Any
    status_control: Any
    frame: Any
    clear_listener: Any
    _stop: Any
    ctx: Any
    cached_doc_type: str
    cached_uno_services: Any

    def __init__(self, query: Any, response: Any, clear: Any, stop: Any, ctx: Any = None) -> None:
        self.ctx = ctx  # overlay position probe (SlashPopupController)
        self.query_control = query
        self.response_control = response
        # No status row or document frame over URP: the overlay sits above Ask
        # and no frame key handler is attached.
        self.status_control = None
        self.frame = None
        self.slash_popup: Any = None
        self._send_cancellation: SendCancellation | None = None
        self.cached_doc_type = "writer"
        self.cached_uno_services = None
        self.sidebar_state: Any = SimpleNamespace(
            tool_loop=None,
            send=SimpleNamespace(is_busy=False),
        )
        self.session: Any = None
        self.clear_listener = type(
            "ClearProxy",
            (),
            {"on_action_performed": staticmethod(lambda _ev: uno_click(clear) if clear is not None else None)},
        )()
        self._stop = stop

    def sync_has_text_from_query(self) -> None:
        return

    def dispatch(self, event: Any) -> None:
        return

    def _set_status(self, text: str) -> None:
        return

    def hide_popup(self) -> None:
        popup = getattr(self, "slash_popup", None)
        hide = getattr(popup, "hide", None)
        if callable(hide):
            hide()

    def clear_ask(self) -> None:
        from plugin.chatbot.dialogs import set_control_text
        set_control_text(self.query_control, "")
        self.dispatch(SendEvent(SendEventKind.TEXT_UPDATED, has_text=False))

    def append_output(self, text: str) -> None:
        from plugin.chatbot.dialogs import get_control_text, set_control_text

        current = get_control_text(self.response_control, default="")
        set_control_text(self.response_control, current + text)

    def clear_chat(self) -> None:
        if self.clear_listener is not None:
            action = getattr(self.clear_listener, "on_action_performed", None)
            if callable(action):
                action(None)

    def stop_in_flight(self) -> None:
        if self._stop is not None:
            uno_click(self._stop)

    def slash_document_model(self) -> Any:
        return None

    def slash_run_rewrite(self, instruction: str) -> None:
        self.append_output("\n" + instruction + "\n")

    def slash_agent_edit_in_flight(self) -> bool:
        return False

    def run_slash_formula(self, description: str) -> None:
        from plugin.chatbot.slash_undo_formula import run_slash_formula_worker

        model = self.slash_document_model()
        if model is None:
            self.append_output("\n" + "No document\n")
            return
        run_slash_formula_worker(self, ctx=self.ctx, model=model, description=description)


def _urp_slash_controller() -> Any:
    """Bind ``SlashPopupController`` to the live sidebar ListBox over URP."""
    global _URP_SLASH_POPUP
    controls = _urp_target_controls()
    ctrl = controls.get("slash_popup")
    query = controls.get("query")
    if ctrl is None or query is None:
        return None
    # URP getControl returns a new proxy each time; do not compare with ``is``.
    if _URP_SLASH_POPUP is not None:
        return _URP_SLASH_POPUP
    from plugin.chatbot.slash_popup import SlashPopupController

    response = controls.get("response_rich") or controls.get("response")
    host = _UrpSlashHost(query, response, controls.get("clear"), controls.get("stop"), _HOOK_CTX)
    popup = SlashPopupController(ctrl, host, query)
    host.slash_popup = popup
    _URP_SLASH_POPUP = popup
    return popup


def ensure_slash_popup(*, listener: Any = None) -> Any:
    """Return the Ask-box slash controller, attaching it if the XDL ListBox exists.

    OXT factory and checkout tests can see different ``SendButtonListener``
    objects. Re-bind from the live ``slash_popup`` control so hooks can drive
    the menu even when the listener we found was not the one wiring attached.
    Out-of-process mock-sidebar has no in-process listener; bind over URP.
    Registers the ``[mock]`` slash stubs: only this harness should see them.
    """
    _require_debug()
    from plugin.chatbot.slash_commands import enable_mock_slash_commands

    enable_mock_slash_commands()
    sl = _sl(listener)
    if sl is not None:
        popup = getattr(sl, "slash_popup", None)
        if popup is not None:
            return popup
        controls = _urp_target_controls()
        ctrl = controls.get("slash_popup")
        if ctrl is None:
            return _urp_slash_controller()
        from plugin.chatbot.slash_popup import SlashPopupController

        popup = SlashPopupController(ctrl, sl, getattr(sl, "query_control", None) or ctrl)
        sl.slash_popup = popup
        return popup
    return _urp_slash_controller()


def slash_popup_state(*, listener: Any = None) -> dict[str, Any]:
    """Visible names and selection for the Ask-box slash completion menu."""
    _require_debug()
    sl = _sl(listener)
    popup = getattr(sl, "slash_popup", None) if sl is not None else None
    if popup is None:
        popup = ensure_slash_popup(listener=sl)
    if popup is None:
        # Last resort: in-soffice snapshot (listener lives only in soffice).
        data = execute_debug_sidebar_op("SNAPSHOT")
        return {
            "visible": bool(data.get("slash_visible")),
            "items": list(data.get("slash_items") or []),
            "selected": data.get("slash_selected"),
            "available": bool(data.get("slash_available")),
            "lru": list(data.get("slash_lru") or []),
        }
    visible = bool(getattr(popup, "is_open", False))
    items = list(getattr(popup, "visible_names", None) or [])
    selected = getattr(popup, "selected_name", None)
    if not items:
        ctrl = getattr(popup, "control", None)
        if ctrl is not None and hasattr(ctrl, "getItemCount"):
            count = int(ctrl.getItemCount() or 0)
            items = [str(ctrl.getItem(i)) for i in range(count)]
    return {
        "visible": visible,
        "items": items,
        "selected": selected,
        "available": True,
        "lru": _slash_lru_names(),
    }


def press_query_key(key_code: int, modifiers: int = 0, *, listener: Any = None) -> None:
    """Drive ``QueryKeyListener`` (Enter / Esc / arrows / Tab) on the Ask field."""
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        popup = ensure_slash_popup()
        handle = getattr(popup, "handle_key", None) if popup is not None else None
        if callable(handle) and handle(int(key_code), int(modifiers)) is True:
            return
        if int(key_code) == _KEY_RETURN and int(modifiers) == 0:
            execute_debug_sidebar_op("SLASH_ENTER")
            return
        if int(key_code) == _KEY_ESCAPE:
            execute_debug_sidebar_op("SLASH_ESC")
            return
        raise RuntimeError("no live SendButtonListener")
    from plugin.chatbot.panel import QueryKeyListener

    event = type("KeyEvent", (), {"KeyCode": int(key_code), "Modifiers": int(modifiers)})()
    QueryKeyListener(sl).on_key_pressed(event)


def transcript_text(*, listener: Any = None) -> str:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        return ""
    from plugin.chatbot.dialogs import get_control_text

    widget = getattr(sl, "rich_text_widget", None)
    control = getattr(widget, "control", None) if widget is not None else None
    if control is None:
        control = getattr(sl, "response_control", None)
    return get_control_text(control, default="")


def transcript_contains(needle: str, *, listener: Any = None) -> bool:
    _require_debug()
    return needle in transcript_text(listener=listener)


def inflate_sidebar_history(*, ctx: Any = None) -> dict[str, Any]:
    """Grow ChatSession.messages in soffice past the mock compaction gate."""
    _require_debug()
    sl = None
    if ctx is not None:
        sl = send_listener_for_doc(current_component(ctx))
    if sl is None:
        sl = send_listener()
    session = getattr(sl, "session", None) if sl is not None else None
    messages = getattr(session, "messages", None)
    # In-process listener only. A URP proxy has no ChatSession.messages list.
    if isinstance(messages, list):
        added = _inflate_session_history(session)
        data = _write_debug_snapshot(sl)
        data["inflate_pairs"] = added
        return data
    return execute_debug_sidebar_op("INFLATE_HISTORY", ctx=ctx)


def clear_sidebar_chat(*, listener: Any = None) -> None:
    """New-chat: same path as the Clear button.

    Packet G canned-string asserts must not see leftover Packet E/F body
    (``hello``, ``look up cats``, ``document_research``). URP clicks the
    Clear control. In-process, ``clear_listener.on_action_performed`` stops
    speech, drops hands-free, releases the mic, and latches Stop when busy.

    ``ClearButtonListener`` is the path that latches Stop first.
    ``session.clear`` and ``clear_and_greeting("")`` let a drain still
    paint the reply onto the wiped transcript.
    """
    _require_debug()
    sl = _sl(listener)
    if sl is not None:
        clear_listener = getattr(sl, "clear_listener", None)
        action = getattr(clear_listener, "on_action_performed", None)
        if callable(action):
            action(None)
            return
        session = getattr(sl, "session", None)
        clearer = getattr(session, "clear", None) if session is not None else None
        if callable(clearer):
            clearer()
        widget = getattr(sl, "rich_text_widget", None)
        greet = getattr(widget, "clear_and_greeting", None) if widget is not None else None
        if callable(greet):
            greet("")
            return
        from plugin.chatbot.dialogs import set_control_text

        response = getattr(sl, "response_control", None)
        if response is not None:
            set_control_text(response, "")
        return
    controls = _urp_target_controls()
    clear_btn = controls.get("clear")
    if clear_btn is not None:
        try:
            uno_click(clear_btn)
            return
        except Exception:
            log.debug("clear_sidebar_chat URP Clear click failed", exc_info=True)
    from plugin.chatbot.dialogs import set_control_text

    response = controls.get("response_rich") or controls.get("response")
    if response is not None:
        set_control_text(response, "")


def press_send(*, listener: Any = None) -> None:
    """Primary Send button path (also Accept when HITL owns the label)."""
    _require_debug()
    sl = _require_listener(listener)
    sl.on_action_performed(None)


def press_stop(*, listener: Any = None) -> None:
    """Windows / ActionEvent Stop path (``StopButtonListener.on_action_performed``)."""
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        label = _send_label_lower()
        # Stop during a recording take (S6): same listener as in-process. The
        # Stop Rec label can lag is_recording by a tick, so ask the state while
        # it still reads Record. A busy reply (Send label) skips the snapshot.
        if "stop rec" in label or ("record" in label and send_state().is_recording):
            execute_debug_sidebar_op("STOP_ACTION")
            return
        _send_event_or_urp(SendEventKind.STOP_CLICKED, listener=None)
        return
    StopButtonListener(sl).on_action_performed(None)


def press_stop_mouse(*, listener: Any = None) -> None:
    """GTK Stop ``mousePressed`` path. No-op while web-search approval is active."""
    _require_debug()
    sl = _sl(listener)
    notify_stop_mouse_pressed(sl)


def press_accept(*, listener: Any = None) -> None:
    _require_debug()
    press_send(listener=listener)


def press_change(query_override: str | None = None, *, listener: Any = None) -> None:
    """HITL Change without the modal edit dialog. Not ``STOP_CLICKED``."""
    _require_debug()
    sl = _require_listener(listener)
    if query_override is None:
        query_override = getattr(sl, "_approval_query_for_engine", None) or ""
    sl._events.finish_inline_web_approval(True, query_override=query_override)


def press_reject(*, listener: Any = None) -> None:
    """HITL Reject (Clear-button overlay). Not ``STOP_CLICKED``."""
    _require_debug()
    sl = _require_listener(listener)
    sl._events.finish_inline_web_approval(False)


def approval_active(*, listener: Any = None) -> bool:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        return False
    return getattr(sl, "_approval_event", None) is not None


def press_record(*, listener: Any = None) -> None:
    """Short Record click. No-op unless the Send button label is Record.

    Dispatching ``RECORD_CLICKED`` when the label is Send does not match the
    URP click, which already requires the Record label. A real short click is
    mouse press then release (``actionPerformed`` is swallowed when that release
    already dispatched).
    """
    _require_debug()
    sl = _sl(listener)
    if sl is not None:
        notify_record_mouse_pressed(sl)
        notify_record_mouse_released(sl)
        return
    _send_event_or_urp(SendEventKind.RECORD_CLICKED, listener=None)


def press_stop_rec(*, listener: Any = None) -> None:
    """Stop Rec click. Dispatches only when the label is Stop Rec.

    Mouse press/release owns the Record hold. On a Stop Rec label those
    notifies do not dispatch; ``actionPerformed`` does, and it refuses Send
    and Record labels. The URP branch clicks only when the label matches.
    """
    _require_debug()
    sl = _sl(listener)
    if sl is not None:
        from plugin.framework.i18n import _

        notify_record_mouse_pressed(sl)
        notify_record_mouse_released(sl)
        if _control_label(getattr(sl, "send_control", None)) == _("Stop Rec"):
            action = getattr(sl, "on_action_performed", None)
            if callable(action):
                action(None)
        return
    _send_event_or_urp(SendEventKind.STOP_REC_CLICKED, listener=None)


def press_send_clicked(*, listener: Any = None) -> None:
    """Always ``SEND_CLICKED`` (ignore Record / Stop Rec / Accept labels). Packet G15."""
    _require_debug()
    _send_event_or_urp(SendEventKind.SEND_CLICKED, listener=listener)


def set_audio_supported(supported: bool, *, listener: Any = None) -> None:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        execute_debug_sidebar_op("SET_AUDIO_1" if supported else "SET_AUDIO_0")
        return
    ss = sl.sidebar_state
    send = dataclasses.replace(ss.send, audio_supported=bool(supported), has_audio=False)
    sl.sidebar_state = dataclasses.replace(ss, send=send)
    sl.dispatch(
        SendEvent(
            SendEventKind.TEXT_UPDATED,
            has_text=bool(send.has_text),
        )
    )


def audio_status(*, listener: Any = None) -> dict[str, Any]:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        data = execute_debug_sidebar_op("SNAPSHOT")
        return {
            "status": data.get("status", "idle"),
            "has_audio": bool(data.get("has_audio")),
            "is_recording": bool(data.get("is_recording")),
            "error_message": data.get("error_message"),
            "stub_start_count": int(data.get("stub_start_count") or 0),
            "history_user_tail": str(data.get("history_user_tail") or ""),
        }
    send = sl.sidebar_state.send
    rec = getattr(sl, "audio_recorder", None)
    audio = rec.state if rec is not None else None
    return {
        "status": getattr(audio, "status", "idle"),
        "has_audio": bool(send.has_audio),
        "is_recording": bool(send.is_recording),
        "error_message": getattr(audio, "error_message", None),
        "stub_start_count": get_stub_start_count(rec),
        "history_user_tail": _history_user_tail(sl),
    }


def _live_audio_recorder(*, listener: Any = None) -> Any:
    return getattr(_sl(listener), "audio_recorder", None)


def inject_wav(path_or_bytes: Any, *, listener: Any = None) -> None:
    """Point the stub capture child at a finished WAV (path or bytes). No mic."""
    _require_debug()

    wav_path = path_or_bytes
    if isinstance(path_or_bytes, (bytes, bytearray)):
        dest = _tmp_state_path("writeragent_stub_inject.wav")
        with open(dest, "wb") as handle:
            handle.write(path_or_bytes)
        wav_path = dest
    write_stub_recorder_control(wav=wav_path, skip=True)
    rec = _live_audio_recorder(listener=listener)
    if rec is None:
        return
    flags = _STUB_RECORDER_FLAGS.setdefault(rec, {})
    flags["skip"] = True
    flags["inject_wav"] = wav_path
    if rec.temp_filename and wav_path is not None:
        _write_stub_injected_wav(rec, wav_path)


def stub_recorder_child(
    *,
    listener: Any = None,
    fail_start: str | None = None,
    missing_wav: bool = False,
    hang_ready: bool = False,
) -> None:
    """Skip venv/PortAudio spawn; InitializeDeviceEffect fakes a ready child."""
    _require_debug()

    # Replace the control file so G4 auto_stop / G12 fail_start / G21 hang_ready cannot leak.
    clear_stub_recorder_control()
    write_stub_recorder_control(
        skip=True,
        fail_start=fail_start,
        missing_wav=bool(missing_wav),
        hang_ready=bool(hang_ready),
    )
    rec = _live_audio_recorder(listener=listener)
    if rec is None:
        return
    flags = _STUB_RECORDER_FLAGS.setdefault(rec, {})
    flags["skip"] = True
    flags["fail_start"] = fail_start
    flags["missing_wav"] = bool(missing_wav)
    flags["hang_ready"] = bool(hang_ready)
    flags["start_count"] = 0


def fire_audio_auto_stop(*, listener: Any = None) -> None:
    """Same host path as IPC auto_stopped (silence detector), no wall-clock wait."""
    _require_debug()

    write_stub_recorder_control(auto_stop=True, skip=True)
    rec = _live_audio_recorder(listener=listener)
    if rec is None:
        return
    rec._notify_auto_stop(rec.temp_filename)


@dataclass(frozen=True)
class SidebarHookSendView:
    is_busy: bool
    is_recording: bool
    has_text: bool
    has_audio: bool
    audio_supported: bool
    send_label: str
    stop_label: str


def send_state(*, listener: Any = None) -> SidebarHookSendView:
    _require_debug()
    sl = _sl(listener)
    if sl is None:
        data = execute_debug_sidebar_op("SNAPSHOT")
        return SidebarHookSendView(
            is_busy=bool(data.get("is_busy")),
            is_recording=bool(data.get("is_recording")),
            has_text=bool(data.get("has_text")),
            has_audio=bool(data.get("has_audio")),
            audio_supported=bool(data.get("audio_supported")),
            send_label=str(data.get("send_label") or ""),
            stop_label=str(data.get("stop_label") or ""),
        )
    send = sl.sidebar_state.send
    return SidebarHookSendView(
        is_busy=bool(send.is_busy),
        is_recording=bool(send.is_recording),
        has_text=bool(send.has_text),
        has_audio=bool(send.has_audio),
        audio_supported=bool(send.audio_supported),
        send_label=_control_label(getattr(sl, "send_control", None)),
        stop_label=_control_label(getattr(sl, "stop_control", None)),
    )


def pump_until(pred: Callable[[], bool], timeout: float = 30.0, *, ctx: Any = None) -> bool:
    """Idle-pump until *pred* is true. Uses ``force=True`` so native tests still pump VCL."""
    _require_debug()
    from plugin.framework.uno_context import get_ctx

    deadline = time.monotonic() + max(0.0, timeout)
    uno_ctx = ctx
    if uno_ctx is None:
        sl = send_listener()
        uno_ctx = getattr(sl, "ctx", None) if sl is not None else None
        if uno_ctx is None:
            uno_ctx = uno_read(get_ctx, None)
    while time.monotonic() <= deadline:
        if pred():
            return True
        _vcl_idle_once(uno_ctx)
    return pred()


def wait_idle(*, listener: Any = None, timeout: float = 30.0) -> bool:
    _require_debug()
    sl0 = _sl(listener)
    if sl0 is None:
        # Let Stop Rec / Send enable Stop before the first idle poll (else we
        # return immediately and Packet G never waits for the mock reply).
        time.sleep(0.35)

    def _idle() -> bool:
        sl = _sl(listener)
        if sl is None:
            # Do not executeDispatch SNAPSHOT in a loop — that hangs the URP pipe.
            controls = _urp_target_controls()
            stop = controls.get("stop")
            send = controls.get("send")
            if control_enabled(stop) is True:
                return False
            return control_enabled(send) is True
        send = sl.sidebar_state.send
        return (not send.is_busy) and (not send.is_recording)

    ctx = getattr(listener, "ctx", None) if listener is not None else None
    return pump_until(_idle, timeout, ctx=ctx)




_THREAD_VIOLATION_COUNT = 0
_THREAD_VIOLATION_ORIG: Any = None


def get_thread_guard_violations() -> int:
    """Count thread-guard violations reported since the first call (Packet R7).

    Wraps ``thread_guard._notify_thread_violation`` (looked up at call time by the
    guard) so every violation in this soffice process is counted, not log-scraped.
    """
    _require_debug()
    global _THREAD_VIOLATION_ORIG
    import plugin.framework.thread_guard as tg

    if _THREAD_VIOLATION_ORIG is None:
        _THREAD_VIOLATION_ORIG = tg._notify_thread_violation

        def _counting_notify(msg: str) -> None:
            global _THREAD_VIOLATION_COUNT
            _THREAD_VIOLATION_COUNT += 1
            _THREAD_VIOLATION_ORIG(msg)

        setattr(tg, "_notify_thread_violation", _counting_notify)
    return _THREAD_VIOLATION_COUNT


def list_redlines(doc: Any) -> list[dict[str, Any]]:
    """Return a list of redlines in the document as dictionaries."""
    redlines: list[dict[str, Any]] = []
    if not hasattr(doc, "getRedlines"):
        return redlines
    for rl in held_redlines(doc.getRedlines()):
        entry: dict[str, Any] = {}
        for prop in ("RedlineAuthor", "RedlineComment", "RedlineType", "RedlineIdentifier"):
            entry[prop] = rl.getPropertyValue(prop)
        entry["token"] = entry.get("RedlineIdentifier", "")
        start, end = redline_endpoints(rl)
        txt = ""
        if start is not None and end is not None:
            def _get_range_text() -> str:
                stext = start.getText()
                cur = stext.createTextCursorByRange(start)
                cur.gotoRange(end, True)
                return cur.getString() or ""

            txt = uno_read(_get_range_text, "")
        if not txt:
            def _get_rt_text() -> str:
                rt = rl.getPropertyValue("RedlineText")
                return (rt.getString() if hasattr(rt, "getString") else str(rt)) if rt is not None else ""

            txt = uno_read(_get_rt_text, "")
        entry["text"] = txt
        redlines.append(entry)
    return redlines


def toggle_record_changes(doc: Any, enable: bool) -> None:
    doc.setPropertyValue("RecordChanges", enable)


def insert_user_redline(doc: Any, ctx: Any, text: str, start_idx: int, end_idx: int) -> None:
    was_recording = bool(doc.getPropertyValue("RecordChanges"))
    doc.setPropertyValue("RecordChanges", True)

    from plugin.writer import review_authors
    prior = review_authors.begin(ctx)
    review_authors.set_office_author(ctx, "Test User")

    try:
        body = doc.getText()
        cursor = body.createTextCursor()
        cursor.gotoStart(False)
        cursor.goRight(start_idx, False)
        cursor.goRight(end_idx - start_idx, True)
        cursor.setString(text)
    finally:
        review_authors.end(ctx, prior)
        doc.setPropertyValue("RecordChanges", was_recording)


def undo(frame: Any, ctx: Any) -> None:
    smgr = ctx.getServiceManager()
    dispatcher = smgr.createInstanceWithContext("com.sun.star.frame.DispatchHelper", ctx)
    dispatcher.executeDispatch(frame, ".uno:Undo", "", 0, ())


def next_hello_ok(*, listener: Any = None, timeout: float = 60.0) -> bool:
    """Send ``hello``, wait until idle, require assistant HTML or hello text in the transcript."""
    _require_debug()
    sl = _sl(listener)
    set_query_text("hello", listener=sl)
    press_send(listener=sl)
    if not wait_idle(listener=sl, timeout=timeout):
        return False
    text = transcript_text(listener=sl).lower()
    if "hello" in text or "<p" in text or "<ul" in text or "<ol" in text:
        return True
    log.warning("next_hello_ok: idle but transcript did not look like a hello reply")
    return False


def get_writer_graphics_count(*, ctx: Any = None) -> int:
    """Return the number of Writer TextGraphicObjects."""
    doc = current_component(ctx)
    if doc is None or not hasattr(doc, "getGraphicObjects"):
        return 0
    return len(doc.getGraphicObjects().getElementNames())


def get_draw_graphics_count(*, ctx: Any = None, doc: Any = None) -> int:
    """Return the number of shapes on the first draw page of *doc* (default: current component).

    Tip: pass *doc* when several documents are open. On macOS the desktop's current
    component can stay on Writer after Calc opens, which would count the wrong document.
    """
    if doc is None:
        doc = current_component(ctx)
    if doc is None or not hasattr(doc, "getDrawPages"):
        return 0
    return doc.getDrawPages().getByIndex(0).getCount()


def assert_no_empty_graphics(*, ctx: Any = None) -> None:
    """Assert no empty/partial graphics exist in Writer."""
    doc = current_component(ctx)
    if doc is None or not hasattr(doc, "getGraphicObjects"):
        return
    for name in doc.getGraphicObjects().getElementNames():
        g = doc.getGraphicObjects().getByName(name)
        if hasattr(g, "GraphicURL"):
            assert g.GraphicURL, f"Found graphic {name} with empty GraphicURL"


def dispatch_undo(*, ctx: Any = None) -> None:
    """Dispatch .uno:Undo on the current document frame."""
    doc = current_component(ctx)
    if doc is None or not hasattr(doc, "getCurrentController"):
        return
    frame = doc.getCurrentController().getFrame()
    if frame is None:
        return
    uno_ctx = ctx if ctx is not None else _HOOK_CTX
    if uno_ctx is None:
        from plugin.framework.uno_context import get_ctx

        uno_ctx = get_ctx()
    undo(frame, uno_ctx)
