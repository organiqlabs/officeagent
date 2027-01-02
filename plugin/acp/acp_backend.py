# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2024 John Balis
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Base class for ACP (Agent Communication Protocol) backends.

Extracts common ACP logic: connection management, session handling,
notification processing, and prompt formatting.
"""

from __future__ import annotations

from dataclasses import dataclass
import glob
import logging
import os
import shlex
import shutil
import threading
from pathlib import Path
from typing import Any, Optional, List, Tuple, Mapping

from plugin.acp.base import AgentBackend
from plugin.acp.acp_connection import ACPConnection, ACPTimeoutError, cancelled_permission
from plugin.framework.client.shim_helpers import snapshot_text
from plugin.framework.client.provider_detection import get_provider_from_endpoint
from plugin.framework import config as _config
from plugin.framework.config import get_api_key_for_endpoint, get_current_endpoint
from plugin.framework.stream_batch import StreamQueueKind
from plugin.framework.errors import format_error_payload
from plugin.framework.send_cancellation import SendCancellation, is_cancelled
from plugin.framework.worker_pool import run_in_background
from plugin.version import EXTENSION_VERSION

log = logging.getLogger(__name__)

# ACP protocol version (integer per SDK)
_ACP_PROTOCOL_VERSION = 1

# PermissionOption.kind values from the ACP schema. Prefer the "_once"
# choice so Approve does not permanently allow later tool calls.
_ALLOW_KINDS = ("allow_once", "allow_always")
_REJECT_KINDS = ("reject_once", "reject_always")
_SESSION_UPDATES = ("notifications/session", "session/update")
_AGENT_UPDATES = ("notifications/agent", "agent/update")
# shutil.which on Windows returns the PATHEXT hit (hermes.exe, hermes.cmd,
# hermes.bat). Those stems are the same CLI as the POSIX basename.
_WINDOWS_CLI_SUFFIXES = frozenset({".exe", ".cmd", ".bat"})


def _split_cli_args(args_str: str, *, posix: bool) -> list[str]:
    """Split settings args. Windows keeps backslashes, then drops wrapping quotes.

    ``posix=True`` treats ``\\`` as an escape, so ``C:\\new\\tmp`` becomes
    ``C:newtmp``. ``posix=False`` keeps the backslashes and scans Windows-style
    tokens without shlex.
    """
    if posix:
        return shlex.split(args_str, posix=True)

    tokens: list[str] = []
    token_chars: list[str] = []
    has_token = False
    in_quotes = False
    i = 0
    n = len(args_str)

    def flush() -> None:
        nonlocal has_token
        if not has_token:
            return
        tok = "".join(token_chars)
        if tok == "''":
            tok = ""
        tokens.append(tok)
        token_chars.clear()
        has_token = False

    while i < n:
        c = args_str[i]
        if c == "\\" and i + 1 < n and args_str[i + 1] == '"':
            token_chars.append('"')
            has_token = True
            i += 2
        elif c == '"':
            in_quotes = not in_quotes
            has_token = True
            i += 1
        elif c.isspace() and not in_quotes:
            flush()
            i += 1
        else:
            token_chars.append(c)
            has_token = True
            i += 1

    if in_quotes:
        raise ValueError("No closing quotation")

    flush()

    return tokens


def _directory_from_document_url(document_url: str | None) -> str | None:
    """Parent directory of a local ``file://`` document, or None when it is not a local file.

    A Windows UNC host becomes ``\\\\host\\...``; any other non-localhost host returns None.
    """
    from urllib.parse import unquote, urlparse

    text = str(document_url or "").strip()
    if text.startswith("file:/") and not text.startswith("file://"):
        text = "file://" + text[len("file:") :]
    if not text.startswith("file://"):
        return None
    parsed = urlparse(text)
    if parsed.scheme != "file":
        return None
    path = unquote(parsed.path)
    # A non-localhost host is UNC only on Windows; localhost stays on the drive-letter branch.
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        if os.name != "nt":
            return None
        path = "\\\\" + parsed.netloc + path.replace("/", "\\")
    elif os.name == "nt" and len(path) >= 3 and path[0] == "/" and path[2] == ":":
        path = path[1:].replace("/", "\\")
    if not path:
        return None
    if os.path.isdir(path):
        return path
    parent = os.path.dirname(path)
    if parent and os.path.isdir(parent):
        return parent
    return None


def _session_cwd(document_url: str | None) -> str:
    """Directory the agent should treat as the project root.

    ``os.getcwd()`` is LibreOffice's launch directory. A saved document's
    folder is the root. An unsaved document has no folder, so use home.
    """
    found = _directory_from_document_url(document_url)
    if found:
        return found
    return os.path.expanduser("~")


_LIMIT_STOP_STATUS = {"max_tokens": "Stopped: maximum tokens", "max_turn_requests": "Stopped: turn request limit"}
# session/prompt dies after this long with no accepted stdout line.
_PROMPT_IDLE_SEC = 600
_INITIALIZE_TIMEOUT_SEC = 15
_SESSION_NEW_TIMEOUT_SEC = 30
# Stop sends session/cancel and keeps the CLI. If the prompt has not
# returned by then, the agent ignored cancel and the tree is killed.
_CANCEL_GRACE_SEC = 3.0

# agy returns only this text for some Gemini schema failures; the executor log line is the real error.
_AGENT_TERMINATED = "⚠ Agent execution terminated due to error."
_AGENT_EXECUTOR_MARKER = "agent executor error:"
_AGY_LOG_TAIL_MAX = 256 * 1024


def _last_agent_executor_error(path: str | None, offset: int = 0) -> str | None:
    """Last ``agent executor error:`` suffix from log bytes appended since ``offset``."""
    if not path:
        return None
    try:
        with open(path, "rb") as log_file:
            log_file.seek(0, os.SEEK_END)
            size = log_file.tell()
            start = max(0, offset)
            if start >= size:
                return None
            log_file.seek(start)
            data = log_file.read(min(size - start, _AGY_LOG_TAIL_MAX)).decode("utf-8", errors="replace")
    except OSError:
        log.warning("Could not read Antigravity log at %s", path)
        return None
    marker_at = data.rfind(_AGENT_EXECUTOR_MARKER)
    if marker_at < 0:
        return None
    return data[marker_at + len(_AGENT_EXECUTOR_MARKER) :].strip()


def _is_terminated_banner(buffered: str, blocks_text: str) -> bool:
    pending = buffered.strip()
    if pending == _AGENT_TERMINATED:
        return True
    return not pending and blocks_text.strip() == _AGENT_TERMINATED


def _text_from_content_blocks(content: Any) -> str:
    items = _content_blocks(content) or []
    parts: list[str] = []
    for item in items:
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text", "")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


class _TurnStopped(Exception):
    """This turn was stopped before its JSON-RPC request was sent."""


def _cli_basename_matches(path: str, binary_name: str) -> bool:
    """True when ``path`` is this CLI, including Windows launcher suffixes.

    ``shutil.which`` on Windows returns ``hermes.exe``, ``hermes.cmd``, or
    ``hermes.bat``. Comparing that basename to ``binary_name``
    (``hermes``) fails, so ``default_extra_args`` (``("acp",)``) is never
    appended and the CLI starts interactive instead of ACP stdio. Match the
    stem when the suffix is one of those three, case-insensitively. Any other
    suffix stays an exact basename compare so a wrapper is not treated as
    the official binary.
    """
    name = os.path.basename(path).lower()
    expected = binary_name.lower()
    if name == expected:
        return True
    stem, ext = os.path.splitext(name)
    return stem == expected and ext in _WINDOWS_CLI_SUFFIXES


def _binary_candidates(binary_name: str) -> list[str]:
    """Executable paths outside a short desktop PATH, in search order."""
    home = os.path.expanduser("~")
    names: tuple[str, ...] = (binary_name,)
    if os.name == "nt":
        names = (binary_name, f"{binary_name}.cmd", f"{binary_name}.exe", f"{binary_name}.bat")
    directories = ["/usr/local/bin", "/opt/homebrew/bin", os.path.join(home, ".local", "bin"), os.path.join(home, ".cargo", "bin"), os.path.join(home, ".npm-global", "bin"), os.path.join(home, ".opencode", "bin")]
    # Any nvm install is enough. Sorted so the choice does not depend on glob order.
    nvm_bins = os.path.join(home, ".nvm", "versions", "node", "*", "bin")
    directories.extend(sorted(glob.glob(nvm_bins)))
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            directories.append(os.path.join(appdata, "npm"))
    return [os.path.join(directory, name) for directory in directories for name in names]


def _permission_description(params: dict[str, Any]) -> str:
    """Dialog text from the ACP fields that actually carry it.

    ACP puts the human text on ``toolCall.title`` and ``options[].name``.
    ``params["description"]`` is a private key that a conformant request
    does not send, so the dialog text is built from those two fields.
    """
    tool_call = params.get("toolCall")
    title = ""
    if isinstance(tool_call, dict):
        title = str(tool_call.get("title") or "").strip()
    names: list[str] = []
    options = params.get("options")
    if isinstance(options, list):
        for opt in options:
            if not isinstance(opt, dict):
                continue
            name = str(opt.get("name") or "").strip()
            if name:
                names.append(name)
    parts = [part for part in (title, *names) if part]
    if parts:
        return "\n".join(parts)
    return "Agent requests permission"


def _permission_tool_name(tool_call: dict[str, Any]) -> str:
    kind = str(tool_call.get("kind") or "").strip()
    if kind and kind != "other":
        return kind
    return str(tool_call.get("toolCallId") or "").strip()


def _option_id_for_decision(options: list[Any], approved: bool) -> str | None:
    """Echo an ``optionId`` the agent offered for this Approve/Reject click.

    Approve must not echo a ``reject_*`` id: the agent would treat that as a
    denial. An unlabeled option is only used for Approve. Reject with no
    ``reject_*`` option returns None so the caller sends ``cancelled``.
    """
    preferred = _ALLOW_KINDS if approved else _REJECT_KINDS
    by_kind: dict[str, str] = {}
    unlabeled: str | None = None
    for opt in options:
        if not isinstance(opt, dict):
            continue
        option_id = opt.get("optionId")
        if not isinstance(option_id, str) or not option_id:
            continue
        kind = opt.get("kind")
        if isinstance(kind, str) and kind:
            if kind not in by_kind:
                by_kind[kind] = option_id
        elif unlabeled is None:
            unlabeled = option_id
    for kind in preferred:
        found = by_kind.get(kind)
        if found:
            return found
    if approved:
        return unlabeled
    return None


def _permission_result(options: list[Any], approved: bool) -> dict[str, Any]:
    """ACP ``session/request_permission`` result (``selected`` or ``cancelled``)."""
    option_id = _option_id_for_decision(options, approved)
    if option_id is None:
        if approved:
            log.warning("ACP permission approve had no optionId; sending cancelled")
        return cancelled_permission()
    return {"outcome": {"outcome": "selected", "optionId": option_id}}


def _content_blocks(content: Any) -> list[Any] | None:
    if isinstance(content, dict):
        return [content]
    if isinstance(content, list):
        return content
    return None


def _queue_text_blocks(content: Any, queue: Any, kind: StreamQueueKind) -> None:
    blocks = _content_blocks(content)
    if blocks is None:
        return
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        text = block.get("text", "")
        if isinstance(text, str):
            queue.put((kind, text))


def _tool_activity_payload(update: dict[str, Any]) -> dict[str, Any]:
    session_update = update.get("sessionUpdate")
    payload: dict[str, Any] = {"type": "tool_call" if session_update == "tool_call" else "tool_call_update"}
    for src, dest in (("toolCallId", "id"), ("title", "title"), ("kind", "kind"), ("status", "status"), ("rawInput", "rawInput"), ("rawOutput", "rawOutput"), ("content", "content"), ("locations", "locations")):
        if src in update and update[src] is not None:
            payload[dest] = update[src]
    return payload


def _tool_stream_kind(update: dict[str, Any]) -> StreamQueueKind:
    """``TOOL_RESULT`` only for a finished call.

    Pending and in_progress stay activity; terminal status or content with no status is the result.
    """
    if update.get("sessionUpdate") != "tool_call_update":
        return StreamQueueKind.TOOL_CALL
    status = update.get("status")
    if status in ("pending", "in_progress"):
        return StreamQueueKind.TOOL_CALL
    if status is not None:
        return StreamQueueKind.TOOL_RESULT
    if "content" in update or "rawOutput" in update:
        return StreamQueueKind.TOOL_RESULT
    return StreamQueueKind.TOOL_CALL


def _agent_backend_settings() -> tuple[str, str]:
    from plugin.framework.config import get_config

    path = str(get_config("agent_backend.path") or "").strip()
    args_str = str(get_config("agent_backend.args") or "").strip()
    return path, args_str


@dataclass(frozen=True)
class _ModelChoices:
    """Model and agent-mode choices one session/new reply advertised. Empty when it advertised none."""

    model_ids: tuple[tuple[str, str], ...] = ()
    current_model_id: str | None = None
    config_id: str | None = None
    config_values: tuple[tuple[str, str], ...] = ()
    current_config_value: str | None = None
    modes: tuple[tuple[str, str], ...] = ()
    current_mode_id: str | None = None
    mode_config_id: str | None = None
    mode_config_values: tuple[tuple[str, str], ...] = ()
    current_mode_config_value: str | None = None


# Last model choices each backend advertised in a session/new reply, by backend id.
# The Settings and sidebar Model selectors list these; an agent with no session yet offers none.
_KNOWN_SESSION_MODEL_CHOICES: dict[str, tuple[tuple[str, str], ...]] = {}


def known_session_models(backend_id: str) -> tuple[str, ...]:
    """Model ids *backend_id* last advertised to a session in this process (empty before its first turn)."""
    return tuple(mid for mid, _name in known_session_model_choices(backend_id))


def known_session_model_choices(backend_id: str) -> tuple[tuple[str, str], ...]:
    """(model id, label) pairs *backend_id* last advertised (empty before its first turn)."""
    return _KNOWN_SESSION_MODEL_CHOICES.get((backend_id or "").strip().lower(), ())


def _choice_pairs(items: Any, id_key: str, *, _recurse: bool = True) -> tuple[tuple[str, str], ...]:
    """Extract ``(id, name)`` pairs from an ACP model or option list, flattening one group level."""
    if not isinstance(items, list):
        return ()
    pairs: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        sub = item.get("options")
        if _recurse and isinstance(sub, list):
            pairs.extend(_choice_pairs(sub, id_key, _recurse=False))
            continue
        val = item.get(id_key)
        if isinstance(val, str) and val:
            name = item.get("name")
            pairs.append((val, name if isinstance(name, str) else ""))
    return tuple(pairs)


def _config_option(options: Any, category: str) -> dict[str, Any] | None:
    """The ``configOptions`` entry for *category* (by category, else by id)."""
    if not isinstance(options, list):
        return None
    return next((e for e in options if isinstance(e, dict) and e.get("category") == category), None) or next((e for e in options if isinstance(e, dict) and e.get("id") == category), None)


def _option_fields(opt: dict[str, Any] | None) -> tuple[str | None, tuple[tuple[str, str], ...], str | None]:
    """(config id, (value, name) pairs, current value) from one configOptions entry."""
    if opt is None:
        return None, (), None
    cid = opt.get("id")
    cur_val = opt.get("currentValue")
    return (cid if isinstance(cid, str) and cid else None, _choice_pairs(opt.get("options"), "value"), cur_val if isinstance(cur_val, str) else None)


def _model_choices(result: Any) -> _ModelChoices:
    """Parse ``models``, ``modes``, and model/mode ``configOptions`` from a ``session/new`` reply."""
    if not isinstance(result, dict):
        return _ModelChoices()

    model_ids: tuple[tuple[str, str], ...] = ()
    current_model_id: str | None = None
    models = result.get("models")
    if isinstance(models, dict):
        model_ids = _choice_pairs(models.get("availableModels"), "modelId")
        current = models.get("currentModelId")
        if isinstance(current, str):
            current_model_id = current

    modes: tuple[tuple[str, str], ...] = ()
    current_mode_id: str | None = None
    modes_raw = result.get("modes")
    if isinstance(modes_raw, dict):
        modes = _choice_pairs(modes_raw.get("availableModes"), "id")
        current_mode = modes_raw.get("currentModeId")
        if isinstance(current_mode, str):
            current_mode_id = current_mode

    config_options = result.get("configOptions")
    config_id, config_values, current_config_value = _option_fields(_config_option(config_options, "model"))
    mode_config_id, mode_config_values, current_mode_config_value = _option_fields(_config_option(config_options, "mode"))

    return _ModelChoices(
        model_ids=model_ids,
        current_model_id=current_model_id,
        config_id=config_id,
        config_values=config_values,
        current_config_value=current_config_value,
        modes=modes,
        current_mode_id=current_mode_id,
        mode_config_id=mode_config_id,
        mode_config_values=mode_config_values,
        current_mode_config_value=current_mode_config_value,
    )


def _merge_reported_choices(current: _ModelChoices, parsed: _ModelChoices) -> _ModelChoices:
    """Overlay *parsed* (a set_* response or config_option_update) onto *current*.

    Only fields the agent actually reported replace the stored ones, so a
    partial response keeps the session/new lists it omits.
    """
    if not (parsed.model_ids or parsed.config_values or parsed.modes or parsed.mode_config_values or parsed.config_id or parsed.mode_config_id):
        return current
    return _ModelChoices(
        model_ids=parsed.model_ids or current.model_ids,
        current_model_id=parsed.current_model_id or current.current_model_id,
        config_id=parsed.config_id or current.config_id,
        config_values=parsed.config_values or current.config_values,
        current_config_value=parsed.current_config_value or current.current_config_value,
        modes=parsed.modes or current.modes,
        current_mode_id=parsed.current_mode_id or current.current_mode_id,
        mode_config_id=parsed.mode_config_id or current.mode_config_id,
        mode_config_values=parsed.mode_config_values or current.mode_config_values,
        current_mode_config_value=parsed.current_mode_config_value or current.current_mode_config_value,
    )


def _match_choice(wanted: str, choices: tuple[tuple[str, str], ...]) -> str | None:
    """Exact id first; else the single id whose id or name equals wanted ignoring case; ambiguous -> None."""
    for cid, _name in choices:
        if cid == wanted:
            return cid
    wanted_cf = wanted.casefold()
    matches: list[str] = []
    for cid, name in choices:
        if cid.casefold() == wanted_cf or (name and name.casefold() == wanted_cf):
            if cid not in matches:
                matches.append(cid)
    if len(matches) == 1:
        return matches[0]
    return None


def _model_selection(choices: _ModelChoices, wanted: str) -> tuple[str, dict[str, str], str] | None:
    """Return ``(method, params without sessionId, chosen value)``.

    The ``model`` config option wins when the agent advertises one offering
    the pick (current ACP: config options supersede the legacy models
    surface); the legacy ``session/set_model`` path is the fallback for
    agents that only advertise ``models``.
    """
    if choices.config_id:
        config_val = _match_choice(wanted, choices.config_values)
        if config_val is not None:
            return ("session/set_config_option", {"configId": choices.config_id, "value": config_val}, config_val)
    model_id = _match_choice(wanted, choices.model_ids)
    if model_id is not None:
        return ("session/set_model", {"modelId": model_id}, model_id)
    return None


def _opencode_agents_dir() -> Path:
    """User-level OpenCode agent definitions directory."""
    return Path.home() / ".config" / "opencode" / "agents"


def _agent_file_parts(path: Path) -> tuple[str, str, str] | None:
    """(stem, display name, prompt body) for one agent .md file, or None when unreadable.

    Display name is the frontmatter ``name``, else a short ``description``,
    else the file stem. The body is the file minus its frontmatter block
    (the whole file when it has none) — OpenCode uses it as the agent's
    system prompt, and so do we for agents the server does not advertise.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    name = ""
    description = ""
    body = text
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        for idx in range(1, len(lines)):
            if lines[idx].strip() == "---":
                body = "\n".join(lines[idx + 1 :]).strip()
                break
            key, sep, value = lines[idx].partition(":")
            if not sep:
                continue
            value = value.strip().strip('"').strip("'")
            if key.strip() == "name":
                name = value
            elif key.strip() == "description":
                description = value
    display = name or (description if len(description) <= 80 else "") or path.stem
    return path.stem, display, body


def _named_agent_file_parts() -> tuple[tuple[str, str, str], ...]:
    """(stem, display name, prompt body) for every agent file in the user OpenCode agents dir."""
    agents_dir = _opencode_agents_dir()
    if not agents_dir.is_dir():
        return ()
    parts: list[tuple[str, str, str]] = []
    for path in sorted(agents_dir.glob("*.md")):
        parsed = _agent_file_parts(path)
        if parsed is not None:
            parts.append(parsed)
    return tuple(parts)


def named_opencode_agents() -> tuple[tuple[str, str], ...]:
    """(stem, display name) for ``~/.config/opencode/agents/*.md`` — pure filesystem, no session needed."""
    return tuple((stem, display) for stem, display, _body in _named_agent_file_parts())


def _mode_selection(choices: _ModelChoices, wanted: str) -> tuple[str, dict[str, str], str] | None:
    """Agent-mode pick like ``_model_selection``: ``mode`` config option first, else ``session/set_mode``.

    OpenCode advertises primary agents (build/plan/custom) as the ``mode``
    config option; older ACP servers advertise ``modes`` instead. The config
    option is preferred because ACP is folding dedicated mode methods into it.
    """
    if choices.mode_config_id:
        config_val = _match_choice(wanted, choices.mode_config_values)
        if config_val is not None:
            return ("session/set_config_option", {"configId": choices.mode_config_id, "value": config_val}, config_val)
    mode_id = _match_choice(wanted, choices.modes)
    if mode_id is not None:
        return ("session/set_mode", {"modeId": mode_id}, mode_id)
    return None


class ACPBackend(AgentBackend):
    """Base class for ACP-based agent backends. Subclasses in `plugin.acp.registry` set these attributes."""

    binary_name: str = ""
    binary_prefixes: tuple[str, ...] = ()
    api_key_env_by_provider: Mapping[str, str] = {}
    default_extra_args: Tuple[str, ...] = ()
    _binary_cache_key: tuple[str, str, str] | None = None
    _binary_cache_val: str | None = None

    def __init__(self) -> None:
        self._conn: ACPConnection | None = None
        self._session_id: str | None = None
        self._session_url: str | None = None
        self._session_mcp_url: str | None = None
        self._session_prompted: bool = False
        self._ready: bool = False
        self._closed: bool = False
        self._active_cancel: SendCancellation | None = None
        self._inflight_token: Any | None = None
        self._prompt_done: threading.Event = threading.Event()
        self._prompt_done.set()
        self._binary_path: Optional[str] = None
        self._extra_args: List[str] = []
        # request id -> options from session/request_permission. The same
        # lock guards the stop latch so send() cannot clear a Stop that
        # landed as this turn began.
        self._state_lock: threading.Lock = threading.Lock()
        self._send_lock: threading.Lock = threading.Lock()
        self._pending_permissions: dict[Any, tuple[ACPConnection, list[Any]]] = {}
        # Set when ``session/cancel`` is queued for the current inflight turn.
        self._session_cancel_notified: bool = False
        self._answer_buf: list[str] = []
        self._agent_log_path: str | None = None
        self._agent_log_offset: int = 0
        self._model_choices: _ModelChoices = _ModelChoices()
        # agentCapabilities from the initialize reply for the current
        # connection; empty before the handshake and after the slot clears.
        self._agent_capabilities: dict[str, Any] = {}
        self._session_model: str | None = None
        self._model_warn_key: tuple[str, str] | None = None
        self._session_mode: str | None = None
        self._mode_warn_key: tuple[str, str] | None = None
        self._load_config()

    def _resolve_binary(self, path_setting: str, args_str: str) -> str | None:
        """Resolve binary path with in-instance cache for PATH hits."""
        if path_setting and os.path.isfile(path_setting):
            return path_setting
        if path_setting:
            log.warning("ACP agent_backend.path is not a file (%s); searching PATH", path_setting)

        key = (self.binary_name, path_setting, args_str)
        if self._binary_cache_key == key and self._binary_cache_val is not None:
            if os.path.isfile(self._binary_cache_val) and os.access(self._binary_cache_val, os.X_OK):
                return self._binary_cache_val

        found = self._find_binary()
        if found is not None:
            self._binary_cache_key = key
            self._binary_cache_val = found
        return found

    def _launch_extra_args(self, binary: str | None, args_str: str) -> list[str]:
        # str.split() breaks a quoted path into several argv entries.
        # posix=False on Windows so backslashes in paths stay literal.
        try:
            extra = _split_cli_args(args_str, posix=(os.name != "nt")) if args_str else []
        except ValueError as e:
            raise ValueError(f"unbalanced quote: {e}") from e
        if not extra and binary and self._binary_matches(binary):
            return list(self.default_extra_args)
        return extra

    def _load_config(self) -> None:
        """Load configuration from OfficeAgent settings."""
        path, args_str = _agent_backend_settings()
        self._binary_path = self._resolve_binary(path, args_str)
        self._extra_args = self._launch_extra_args(self._binary_path, args_str)

    def _resolve_agy_log_path(self) -> tuple[str | None, bool]:
        """Return ``(path, already_in_argv)`` for Antigravity logging, or ``(None, False)``."""
        if self.backend_id != "antigravity":
            return None, False
        log_flags = ("--log-file", "--cli_log_file")
        for idx, arg in enumerate(self._extra_args):
            if arg in log_flags:
                if idx + 1 < len(self._extra_args):
                    return self._extra_args[idx + 1], True
                log.warning("Antigravity --log-file has no path; executor errors will use the banner only")
                return None, True
        cfg_dir = _config.user_config_dir()
        return os.path.join(cfg_dir, "agy-acp.log"), False

    def _managed_log_args(self) -> list[str]:
        """Antigravity-only ``--log-file`` when settings did not already pass one."""
        path, already_in_argv = self._resolve_agy_log_path()
        self._agent_log_path = path
        if path is None or already_in_argv:
            return []
        return ["--log-file", path]

    def _record_agent_log_offset(self) -> None:
        """Byte offset in ``agy-acp.log`` at the start of the current ``session/prompt`` turn."""
        path = self._agent_log_path
        if not path:
            self._agent_log_offset = 0
            return
        try:
            with open(path, "rb") as log_file:
                log_file.seek(0, os.SEEK_END)
                self._agent_log_offset = log_file.tell()
        except OSError:
            self._agent_log_offset = 0

    def _binary_matches(self, path: str) -> bool:
        """True when ``path`` is this backend's CLI, including Windows launcher suffixes."""
        if _cli_basename_matches(path, self.binary_name):
            return True
        name = os.path.basename(path).lower()
        return any(name.startswith(prefix) for prefix in self.binary_prefixes)

    def _find_binary(self) -> str | None:
        """Find the binary in PATH or install dirs a short desktop PATH misses.

        A GUI-launched LibreOffice often has ``/usr/bin:/bin`` only. npm,
        nvm, Homebrew, and OpenCode installs live outside that. One list
        serves every backend: the file name is the discriminant.
        """
        binary_name = self.binary_name
        found = shutil.which(binary_name)
        if found:
            return found
        for candidate in _binary_candidates(binary_name):
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def get_env_vars(self) -> dict[str, str]:
        """Return environment variables to pass to subprocess."""
        if not self.api_key_env_by_provider:
            return {}
        endpoint = get_current_endpoint()
        provider = get_provider_from_endpoint(endpoint)
        if not provider:
            return {}
        env_name = self.api_key_env_by_provider.get(provider)
        if not env_name:
            return {}
        key = get_api_key_for_endpoint(endpoint)
        if not key:
            return {}
        log.info("Using %s from general settings", env_name)
        return {env_name: key}

    def is_available(self, ctx: Any) -> bool:
        """Check if binary is installed."""
        path, args_str = _agent_backend_settings()
        binary = self._resolve_binary(path, args_str)
        extra = self._launch_extra_args(binary, args_str)

        if self._send_lock.acquire(blocking=False):
            try:
                self._binary_path = binary
                self._extra_args = extra
            finally:
                self._send_lock.release()

        if binary:
            log.info("%s binary found: %s", self.display_name, binary)
            return True
        log.info("%s binary not found", self.display_name)
        return False

    def _user_stopped(self) -> bool:
        """True when this send was cancelled or the adapter was shut down."""
        return is_cancelled(self._active_cancel) or self._closed

    def _slot_lost_locked(self, conn: ACPConnection | None = None) -> bool:
        """Caller holds ``_state_lock``. True when this conn is no longer the slot."""
        return self._closed or (conn is not None and self._conn is not conn)

    def _ensure_connection(self) -> None:
        """Start the ACP subprocess, or keep the one this sidebar already has.

        A live initialized child is the slot. A live child that never
        finished ``initialize`` (Stop during the startup wait) is reused
        for the handshake. A dead child is dropped here, not left on the slot.
        """
        with self._state_lock:
            if self._slot_lost_locked():
                return
        existing = self._conn
        if existing is not None and existing.is_healthy and self._ready:
            return
        if existing is not None and existing.is_healthy:
            conn = existing
        else:
            if existing is not None:
                self._drop_connection()
            if self._user_stopped():
                return
            if not self._binary_path:
                raise RuntimeError(f"{self.display_name} binary not found. Install {self.binary_name} and ensure it's in PATH.")

            cmd_line = [self._binary_path]
            cmd_line.extend(self._extra_args)
            cmd_line.extend(self._managed_log_args())

            # Pass only the extra variables. ManagedSubprocess (via ACPConnection)
            # merges them over os.environ; see merge order in managed_subprocess.py.
            conn = ACPConnection(cmd_line=cmd_line, env=self.get_env_vars() or None)
            with self._state_lock:
                self._conn = conn
                self._ready = False
            conn.start()

            with self._state_lock:
                lost_slot = self._slot_lost_locked(conn)
            if lost_slot:
                conn.stop()
                return

            # Honor Stop before sending initialize; fail fast if child died during spawn.
            if self._user_stopped():
                return
            if not conn.is_alive:
                detail = conn.stderr_text().strip()
                message = f"{self.display_name} ACP process failed to start."
                if detail:
                    message = f"{message} {detail[:500]}"
                raise RuntimeError(message)

        # Initialize handshake. ACP fs capability names are camelCase;
        # snake_case keys are ignored and do not turn the features off.
        try:
            result = self._request(conn, "initialize", {"protocolVersion": _ACP_PROTOCOL_VERSION, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}, "clientInfo": {"name": "OfficeAgent", "version": EXTENSION_VERSION}}, _INITIALIZE_TIMEOUT_SEC)
            if isinstance(result, dict) and "protocolVersion" in result and result["protocolVersion"] != _ACP_PROTOCOL_VERSION:
                log.warning("ACP protocolVersion mismatch: server reported %s, expected %s", result["protocolVersion"], _ACP_PROTOCOL_VERSION)
            with self._state_lock:
                lost_slot = self._slot_lost_locked(conn)
                if not lost_slot:
                    caps = result.get("agentCapabilities") if isinstance(result, dict) else None
                    self._agent_capabilities = caps if isinstance(caps, dict) else {}
                    self._ready = True
            if lost_slot:
                conn.stop()
                return
            log.info("ACP initialized: %s", result)
        except _TurnStopped:
            # Stop won before initialize was sent. Leave the child so the
            # next message can finish the handshake. _ready stays false.
            return
        except Exception as exc:
            with self._state_lock:
                if self._slot_lost_locked(conn):
                    return
            log.exception("ACP initialize failed")
            # Handshake failures include stderr tail from the CLI when the process is already dead.
            detail = conn.stderr_text().strip() if not conn.is_alive else ""
            self._release_connection(conn)
            if detail:
                raise RuntimeError(f"{self.display_name} ACP process failed to start. {detail[:500]}") from exc
            raise

    def connect(self) -> bool:
        """Start the ACP subprocess, finish the initialize handshake, and open a session.

        The settings test-connect action uses this on a throwaway backend.
        Opening the session is load-bearing beyond the handshake report:
        ``session/new`` is where the backend advertises its models, and
        remembering them is what fills the Settings Model selector — without
        it the selector lists only the saved text until a chat turn happens
        to run in this process. The sidebar's first send reaches the same
        state via send(). Returns True when the child is initialized, ready,
        and has a session.
        """
        self._ensure_connection()
        if self._ready:
            self._ensure_session()
        return self._ready

    def _ensure_session(self, mcp_url: str | None = None, document_url: str | None = None) -> None:
        """Open an ACP session for this document, or keep the one it already has.

        The same document URL reuses ``sessionId``. A different URL, including
        the first save, starts another session on this process.
        """
        from plugin.framework.config import get_config
        from plugin.framework.config_schema import as_bool

        url_key = document_url or ""
        effective_mcp = mcp_url if mcp_url and as_bool(get_config("mcp.mcp_enabled")) else None
        if effective_mcp is not None:
            # ACP requires verifying mcpCapabilities.http from initialize
            # before handing an agent an HTTP MCP server; absent/false
            # means the transport is unsupported, so send none.
            with self._state_lock:
                mcp_caps = self._agent_capabilities.get("mcpCapabilities")
            if not (isinstance(mcp_caps, dict) and mcp_caps.get("http") is True):
                log.warning("%s does not advertise mcpCapabilities.http; not handing it the HTTP MCP server", self.display_name)
                effective_mcp = None

        with self._state_lock:
            if self._slot_lost_locked():
                return
            # The session keeps the mcpServers from session/new, so a new MCP URL is a new session.
            reuse_session = bool(self._session_id and self._session_url == url_key and self._session_mcp_url == effective_mcp)
            conn = self._conn
            if conn is None:
                raise RuntimeError(f"{self.display_name} ACP process is not running.")

        if reuse_session:
            self._select_session_mode(conn)
            self._select_session_model(conn)
            return

        # mcp_servers is required by the ACP schema. A disabled MCP server
        # must not be handed to session/new (effective_mcp is None then).
        mcp_servers = []
        if effective_mcp is not None:
            mcp_servers.append({"url": effective_mcp, "name": "writeragent", "type": "http", "headers": []})

        params = {"cwd": _session_cwd(document_url), "mcpServers": mcp_servers}

        try:
            result = self._request(conn, "session/new", params, _SESSION_NEW_TIMEOUT_SEC)
            session_id = result.get("sessionId") if isinstance(result, dict) else None
            # session/new must return a non-empty sessionId before session/prompt.
            if not isinstance(session_id, str) or not session_id.strip():
                raise RuntimeError(f"{self.display_name} ACP session/new returned no sessionId.")
            choices = _model_choices(result)
            with self._state_lock:
                if self._slot_lost_locked(conn):
                    return
                self._session_id = session_id
                self._session_url = url_key
                self._session_mcp_url = effective_mcp
                self._session_prompted = False
                self._model_choices = choices
                offered = choices.model_ids or choices.config_values
                if offered:
                    _KNOWN_SESSION_MODEL_CHOICES[self.backend_id] = tuple((mid, name) for mid, name in offered if mid)
                self._session_model = None
                self._model_warn_key = None
                self._session_mode = None
                self._mode_warn_key = None
            log.debug("ACP session created: %s", self._session_id)
            self._select_session_mode(conn)
            self._select_session_model(conn)
        except _TurnStopped:
            # Stop won before session/new was sent. Not a session failure,
            # and the process is still the one the next message should use.
            raise
        except Exception:
            with self._state_lock:
                if self._slot_lost_locked(conn):
                    return
            log.exception("ACP session creation failed")
            # The process can retry session/new. Drop it only when it has died.
            if self._conn is conn and not conn.is_healthy:
                self._drop_connection()
            raise

    def _select_session_model(self, conn: ACPConnection) -> None:
        """Apply ``agent_backend.model`` after ``session/new`` and before each prompt.

        Running on reused sessions too ensures a Settings change reaches the next message.
        """
        from plugin.framework.config import get_config

        wanted = str(get_config("agent_backend.model") or "").strip()
        if not wanted:
            return
        with self._state_lock:
            if self._slot_lost_locked(conn):
                return
            session_id = self._session_id or ""
            choices = self._model_choices
            applied = self._session_model
            if self._model_warn_key == (session_id, wanted):
                return

        pick = _model_selection(choices, wanted)
        if pick is None:
            log.warning("agent_backend.model %r is not offered by %s in this session; keeping its current model", wanted, self.display_name)
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    # Warn once per (session_id, wanted) rather than repeating on every send.
                    self._model_warn_key = (session_id, wanted)
            return

        method, params, chosen = pick
        current = applied if applied is not None else (choices.current_model_id if method == "session/set_model" else choices.current_config_value)
        if chosen == current:
            return

        reported = self._send_choice_request(conn, session_id, method, params)
        if reported is None:
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    # Remember the failure for this session so a rejected or
                    # timed-out switch does not stall every subsequent send.
                    self._model_warn_key = (session_id, wanted)
            return

        with self._state_lock:
            if not self._slot_lost_locked(conn):
                self._model_choices = _merge_reported_choices(self._model_choices, reported)
                # The reply carries the complete state; prefer what the
                # agent reports (a dependent option may have moved).
                self._session_model = reported.current_config_value or reported.current_model_id or chosen

    def _send_choice_request(self, conn: ACPConnection, session_id: str, method: str, params: dict[str, str]) -> _ModelChoices | None:
        """Send one model/mode switch request.

        Returns the choices parsed from the reply (empty when the agent
        answered without state), or None (already logged) on rejection or
        timeout.
        """
        try:
            result = self._request(conn, method, {"sessionId": session_id, **params}, _SESSION_NEW_TIMEOUT_SEC)
        except _TurnStopped:
            raise
        except Exception as exc:
            if self._user_stopped():
                raise _TurnStopped() from exc
            log.warning("%s %s failed: %s", self.display_name, method, exc, exc_info=True)
            return None
        return _model_choices(result)

    def _select_session_mode(self, conn: ACPConnection) -> None:
        """Apply ``agent_backend.mode`` after ``session/new`` and before each prompt, like the model.

        Runs before the model pick: switching agents may reset the model to
        that agent's configured one, so the configured model still wins.
        """
        from plugin.framework.config import get_config

        wanted = str(get_config("agent_backend.mode") or "").strip()
        if not wanted:
            return
        with self._state_lock:
            if self._slot_lost_locked(conn):
                return
            session_id = self._session_id or ""
            choices = self._model_choices
            applied = self._session_mode
            if self._mode_warn_key == (session_id, wanted):
                return

        pick = _mode_selection(choices, wanted)
        if pick is None:
            log.warning("agent_backend.mode %r is not offered by %s in this session; keeping its current agent", wanted, self.display_name)
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    self._mode_warn_key = (session_id, wanted)
            return

        method, params, chosen = pick
        current = applied if applied is not None else (choices.current_mode_config_value if method == "session/set_config_option" else choices.current_mode_id)
        if chosen == current:
            return

        reported = self._send_choice_request(conn, session_id, method, params)
        if reported is None:
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    self._mode_warn_key = (session_id, wanted)
            return

        with self._state_lock:
            if not self._slot_lost_locked(conn):
                self._model_choices = _merge_reported_choices(self._model_choices, reported)
                self._session_mode = reported.current_mode_config_value or reported.current_mode_id or chosen

    def named_agents(self) -> tuple[tuple[str, str], ...]:
        """(stem, display name) for agents in ``~/.config/opencode/agents`` (OpenCode backend only)."""
        if self.backend_id != "opencode":
            return ()
        return named_opencode_agents()

    def _named_agent_prompt(self, wanted: str) -> str:
        """Prompt body of the named agent matching *wanted* (stem, name, or label), else ""."""
        if self.backend_id != "opencode" or not wanted:
            return ""
        folded = wanted.casefold()
        for stem, display, body in _named_agent_file_parts():
            if folded in {stem.casefold(), display.casefold()}:
                return body
        return ""

    def session_models(self) -> tuple[tuple[str, str], ...]:
        """(model id, label) pairs the current session advertised; empty before ``session/new``."""
        with self._state_lock:
            choices = self._model_choices
        offered = choices.model_ids or choices.config_values
        return tuple((mid, name or mid) for mid, name in offered)

    def current_session_model(self) -> str | None:
        """Model id this session is on: the configured pick when offered, else the last applied/advertised one."""
        with self._state_lock:
            if self._session_model is not None:
                applied = self._session_model
            else:
                applied = None
            choices = self._model_choices
        from plugin.framework.config import get_config

        configured = str(get_config("agent_backend.model") or "").strip()
        offered = choices.model_ids or choices.config_values
        if configured and offered:
            chosen = _match_choice(configured, offered)
            if chosen is not None:
                return chosen
        if applied is not None:
            return applied
        return choices.current_model_id or choices.current_config_value

    def set_session_model(self, wanted: str) -> bool:
        """Switch the live session's model now.

        Non-blocking: returns False without waiting when a turn is in flight
        (the persisted ``agent_backend.model`` then applies on the next send
        via ``_select_session_model``) or when there is no live session.
        Callers persist the choice first, so the next prompt is the backstop.
        """
        wanted = (wanted or "").strip()
        if not wanted or not self._send_lock.acquire(blocking=False):
            return False
        try:
            with self._state_lock:
                if self._slot_lost_locked():
                    return False
                conn = self._conn
                session_id = self._session_id or ""
                choices = self._model_choices
                applied = self._session_model
            if conn is None or not session_id:
                return False
            pick = _model_selection(choices, wanted)
            if pick is None:
                log.warning("model %r is not offered by %s in this session", wanted, self.display_name)
                return False
            method, params, chosen = pick
            current = applied if applied is not None else (choices.current_model_id if method == "session/set_model" else choices.current_config_value)
            if chosen == current:
                with self._state_lock:
                    if not self._slot_lost_locked(conn):
                        self._session_model = chosen
                return True
            try:
                reported = self._send_choice_request(conn, session_id, method, params)
            except _TurnStopped:
                return False
            if reported is None:
                return False
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    self._model_choices = _merge_reported_choices(self._model_choices, reported)
                    self._session_model = reported.current_config_value or reported.current_model_id or chosen
            return True
        finally:
            self._send_lock.release()

    def agent_modes(self) -> tuple[tuple[str, str], ...]:
        """(mode id, label) pairs the current session advertised; empty before ``session/new``."""
        with self._state_lock:
            choices = self._model_choices
        offered = choices.mode_config_values or choices.modes
        return tuple((mode_id, name or mode_id) for mode_id, name in offered)

    def current_agent_mode(self) -> str | None:
        """Mode id this session is on: the last applied pick, else the advertised current one.

        A configured named agent the server does not advertise still counts as
        current — its file body rides along as system prompt (see
        ``_build_prompt_blocks``), so the UI should show it selected.
        """
        with self._state_lock:
            if self._session_mode is not None:
                return self._session_mode
            choices = self._model_choices
        from plugin.framework.config import get_config

        configured = str(get_config("agent_backend.mode") or "").strip()
        if configured and self._named_agent_prompt(configured):
            return configured
        return choices.current_mode_config_value or choices.current_mode_id

    def set_agent_mode(self, wanted: str) -> bool:
        """Switch the live session's agent (mode) now, like OpenCode's Tab cycle.

        Non-blocking: returns False without waiting when a turn is in flight
        (the persisted ``agent_backend.mode`` then applies on the next send)
        or when there is no live session to switch. Callers persist the
        choice first, so the next prompt is the backstop.
        """
        wanted = (wanted or "").strip()
        if not wanted or not self._send_lock.acquire(blocking=False):
            return False
        try:
            with self._state_lock:
                if self._slot_lost_locked():
                    return False
                conn = self._conn
                session_id = self._session_id or ""
                choices = self._model_choices
                applied = self._session_mode
            if conn is None or not session_id:
                return False
            pick = _mode_selection(choices, wanted)
            if pick is None:
                log.warning("agent mode %r is not offered by %s in this session", wanted, self.display_name)
                return False
            method, params, chosen = pick
            current = applied if applied is not None else (choices.current_mode_config_value if method == "session/set_config_option" else choices.current_mode_id)
            if chosen == current:
                with self._state_lock:
                    if not self._slot_lost_locked(conn):
                        self._session_mode = chosen
                return True
            try:
                reported = self._send_choice_request(conn, session_id, method, params)
            except _TurnStopped:
                return False
            if reported is None:
                return False
            with self._state_lock:
                if not self._slot_lost_locked(conn):
                    self._model_choices = _merge_reported_choices(self._model_choices, reported)
                    self._session_mode = reported.current_mode_config_value or reported.current_mode_id or chosen
            return True
        finally:
            self._send_lock.release()

    def reset_session(self, *, blocking: bool = True) -> bool:
        """Drop the current ACP session so the next send starts a fresh, empty one.

        The CLI process stays up; only the session (and its advertised
        model/mode choices) is discarded, so the next prompt goes through
        ``session/new`` again and re-applies the configured model and mode.
        Returns False without waiting when a turn holds the send lock and
        ``blocking`` is False.
        """
        if not self._send_lock.acquire(blocking=blocking):
            return False
        try:
            with self._state_lock:
                if self._closed:
                    return False
                self._session_id = None
                self._session_url = None
                self._session_mcp_url = None
                self._session_prompted = False
                self._model_choices = _ModelChoices()
                self._session_model = None
                self._model_warn_key = None
                self._session_mode = None
                self._mode_warn_key = None
            return True
        finally:
            self._send_lock.release()

    def _build_prompt_blocks(self, user_message: str, document_context: Optional[str] = None, system_prompt: Optional[str] = None, document_url: Optional[str] = None, *, include_system: bool = True) -> tuple[list[dict[str, Any]], bool]:
        """Build ACP prompt content blocks.

        The first prompt of a session carries the manual. Later prompts do
        not: the CLI already has it. The document snapshot is sent every
        time, because the file changes between messages.
        """
        prompt_blocks = []
        is_slash_command = user_message.strip().startswith("/")
        included_manual = False

        if is_slash_command:
            # For slash commands, only send the command itself
            prompt_blocks.append({"type": "text", "text": user_message})
        else:
            # Some agents concatenate text blocks with no separator, so our own blocks carry
            # the blank line and the user's text is sent unchanged.
            if include_system and system_prompt:
                effective_system = system_prompt
                # Named OpenCode agents the server does not advertise as a
                # switchable mode (e.g. subagent-mode files) still take effect:
                # their file body becomes the system prompt prefix. Advertised
                # modes skip this — the server applies that agent itself.
                from plugin.framework.config import get_config

                wanted_mode = str(get_config("agent_backend.mode") or "").strip()
                if wanted_mode:
                    with self._state_lock:
                        choices = self._model_choices
                    advertised = {value.casefold() for value, _name in (choices.mode_config_values or choices.modes)} | {name.casefold() for _value, name in (choices.mode_config_values or choices.modes)}
                    if wanted_mode.casefold() not in advertised:
                        agent_prompt = self._named_agent_prompt(wanted_mode)
                        if agent_prompt:
                            effective_system = f"{agent_prompt}\n\n{system_prompt}"
                prompt_blocks.append({"type": "text", "text": f"{effective_system}\n\n"})
                included_manual = True
            if document_url:
                prompt_blocks.append({"type": "text", "text": f"Document URL: {document_url}\n\n"})
            prompt_blocks.append({"type": "text", "text": user_message})
            if document_context:
                snap = snapshot_text(document_context)
                if snap:
                    prompt_blocks.append({"type": "text", "text": f"\n\n{snap}"})

        return prompt_blocks, included_manual

    def _handle_acp_update(self, update: Any, queue: Any) -> None:
        """Queue transcript events from an ACP ``session/update`` or a legacy content list.

        Spec payloads set ``sessionUpdate``. ``agent_message_chunk`` is the
        answer (CHUNK). ``agent_thought_chunk`` is reasoning (THINKING): the
        send drain persists only non-thinking chunks, so thoughts must not
        use CHUNK or they are saved as the assistant answer. ``tool_call`` /
        ``tool_call_update`` are the update object itself; they are not
        ``content`` blocks with ``type: tool_call``.

        Prompt results (Vibe ``contentBlocks``) and older private notifications
        still pass a ``content`` list of ``text`` / ``tool_call`` / ``tool_result``
        blocks. That path stays for those producers.
        """
        if not isinstance(update, dict):
            return
        session_update = update.get("sessionUpdate")
        if isinstance(session_update, str) and session_update:
            if session_update == "agent_message_chunk":
                if self.backend_id == "antigravity":
                    self._agy_buffered_chunk(update, queue)
                else:
                    _queue_text_blocks(update.get("content"), queue, StreamQueueKind.CHUNK)
            elif session_update == "agent_thought_chunk":
                # Thought text is a ``content`` block with ``type: text``. It is queued as THINKING
                # because the agent drain appends every CHUNK to the saved assistant row; THINKING
                # is shown when thinking is on and is left out of that row.
                _queue_text_blocks(update.get("content"), queue, StreamQueueKind.THINKING)
            elif session_update in ("tool_call", "tool_call_update"):
                # The update object itself is the tool event; it has no ``content`` list of
                # ``type: tool_call`` blocks, so it is queued directly.
                queue.put((_tool_stream_kind(update), _tool_activity_payload(update)))
            elif session_update == "current_mode_update":
                mode_id = update.get("currentModeId")
                if isinstance(mode_id, str) and mode_id:
                    with self._state_lock:
                        self._session_mode = mode_id
            elif session_update == "config_option_update":
                # The notification carries the complete configuration state
                # (another client changed it, or the agent fell back): adopt
                # the reported model/mode currents and option lists so the
                # selectors and next-send picks start from the live state.
                parsed = _model_choices(update)
                with self._state_lock:
                    current = self._model_choices
                    mode_id = parsed.current_mode_config_value or parsed.current_mode_id
                    if mode_id:
                        self._session_mode = mode_id
                    model_id = parsed.current_config_value or parsed.current_model_id
                    if model_id:
                        self._session_model = model_id
                    self._model_choices = _merge_reported_choices(current, parsed)
            # user_message_chunk is already the user turn. plan / usage updates
            # are not the assistant answer, so they are not queued.
            return
        self._handle_legacy_content(update, queue)

    def _agy_buffered_chunk(self, update: dict[str, Any], queue: Any) -> None:
        """Hold banner-prefix chunks; quota and normal answers flush as soon as they diverge.

        ``agent_message_chunk`` notifications for one prompt are delivered before
        ``session/prompt`` returns, so ``_answer_buf`` needs no lock between reader
        and prompt threads.
        """
        blocks = _content_blocks(update.get("content"))
        if blocks is None:
            return
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            text = block.get("text", "")
            if isinstance(text, str):
                self._answer_buf.append(text)
        joined = "".join(self._answer_buf)
        stripped = joined.strip()
        if not stripped:
            return
        if _AGENT_TERMINATED.startswith(stripped):
            return
        queue.put((StreamQueueKind.CHUNK, joined))
        self._answer_buf.clear()

    def _finish_antigravity_prompt(self, result: dict[str, Any], queue: Any) -> bool:
        """Queue Antigravity terminal events. True when the turn is fully handled."""
        blocks_text = _text_from_content_blocks(result.get("contentBlocks") or [])
        buffered = "".join(self._answer_buf)
        if _is_terminated_banner(buffered, blocks_text):
            if not self._user_stopped():
                message = _last_agent_executor_error(self._agent_log_path, self._agent_log_offset) or _AGENT_TERMINATED
                self._report_failure(queue, format_error_payload(RuntimeError(message)))
            self._answer_buf.clear()
            return True
        if self._answer_buf:
            if buffered.strip():
                queue.put((StreamQueueKind.CHUNK, buffered))
            self._answer_buf.clear()
        return False

    def _handle_legacy_content(self, update: dict[str, Any], queue: Any) -> None:
        """Private ``content`` blocks: text / tool_call / tool_result.

        Used for prompt-result ``contentBlocks`` and pre-spec notifications.
        A dict without ``content`` is ignored so a bare key set is a no-op.
        """
        if "content" not in update:
            return
        content = update["content"]
        items = _content_blocks(content)
        if items is None:
            log.debug("ACP update content is neither list nor dict: %s", type(content))
            return
        for item in items:
            if not isinstance(item, dict):
                continue
            item_type = item.get("type")
            if item_type == "text":
                _queue_text_blocks(item, queue, StreamQueueKind.CHUNK)
            elif item_type == "tool_call":
                queue.put((StreamQueueKind.TOOL_CALL, item))
            elif item_type == "tool_result":
                queue.put((StreamQueueKind.TOOL_RESULT, item))

    def _dispatch_notification(self, conn: ACPConnection, method: str, params: Any, msg_id: Any, queue: Any) -> None:
        if not isinstance(params, dict):
            params = {}
        # Permission is answered even after Stop. Dropping it would leave the
        # agent blocked in session/request_permission; the queue helper sends
        # cancelled and does not open the dialog.
        if method == "session/request_permission":
            self._queue_permission_request(conn, params, msg_id, queue)
            return
        if method in _SESSION_UPDATES or method in _AGENT_UPDATES:
            if not self._user_stopped():
                default: Any = {} if method in _SESSION_UPDATES else params
                self._handle_acp_update(params.get("update", default), queue)
            if msg_id is not None:
                conn.send_response(msg_id, result={})
            return
        if msg_id is not None:
            conn.send_response(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})

    def _queue_permission_request(self, conn: ACPConnection, params: dict[str, Any], msg_id: Any, queue: Any) -> None:
        tool_call = params.get("toolCall")
        if not isinstance(tool_call, dict):
            tool_call = {}
        options = params.get("options")
        stored = [opt for opt in options if isinstance(opt, dict)] if isinstance(options, list) else []
        # Permission request requires a valid id to answer.
        if msg_id is None:
            log.warning("ACP permission request missing id; cannot answer it")
            return
        # Unhashable request ids cannot be stored in _pending_permissions; cancel immediately.
        try:
            hash(msg_id)
        except TypeError:
            log.warning("ACP permission request id is unhashable; cancelling without storing it")
            conn.send_response(msg_id, result=cancelled_permission())
            return
        # Keep the options so Approve/Reject can echo optionId. The HITL
        # dialog only returns a bool; the id has to live with the request.
        # The stop flag is read under the same lock stop() clears, so a
        # request that arrives as Stop runs is cancelled instead of stored
        # after the pending map was already swept.
        with self._state_lock:
            reply_cancelled = self._user_stopped()
            if not reply_cancelled:
                self._pending_permissions[msg_id] = (conn, stored)
        if reply_cancelled:
            conn.send_response(msg_id, result=cancelled_permission())
            return
        description = _permission_description(params)
        tool_name = _permission_tool_name(tool_call)
        queue.put((StreamQueueKind.APPROVAL_REQUIRED, description, tool_name, tool_call, msg_id))

    def _pop_pending_permission_ids(self) -> list[tuple[Any, ACPConnection]]:
        """Drop the pending map. Caller holds ``_state_lock``."""
        pending = [(req_id, conn) for req_id, (conn, _options) in self._pending_permissions.items()]
        self._pending_permissions.clear()
        return pending

    def _clear_slot_locked(self, conn: ACPConnection | None) -> None:
        """Forget ``conn`` and its session. Caller holds ``_state_lock``.

        A different connection already in the slot is left alone, including
        its session. ``conn`` None clears whatever the slot holds.
        """
        if conn is not None and self._conn is not conn:
            return
        self._conn = None
        self._ready = False
        self._session_id = None
        self._session_url = None
        self._session_mcp_url = None
        self._session_prompted = False
        self._model_choices = _ModelChoices()
        self._agent_capabilities = {}
        self._session_model = None
        self._model_warn_key = None
        self._session_mode = None
        self._mode_warn_key = None

    def _cancel_pending_permissions(self) -> None:
        """Answer every outstanding permission with the ACP ``cancelled`` outcome.

        Stop must reply, or the agent blocks inside
        ``session/request_permission`` and keeps the turn alive. The spec
        requires ``cancelled`` when the client sends ``session/cancel``.
        Pop under the lock so a concurrent Approve cannot answer twice.
        """
        with self._state_lock:
            pending_permissions = self._pop_pending_permission_ids()
        for request_id, conn in pending_permissions:
            conn.send_response(request_id, result=cancelled_permission())

    def _finish_stopped(self, queue: Any) -> None:
        queue.put((StreamQueueKind.STOPPED, None))

    def _report_failure(self, queue: Any, payload: Any) -> None:
        """Stopped when this turn was cancelled. Otherwise queue ``payload``."""
        if self._user_stopped():
            self._finish_stopped(queue)
            return
        queue.put((StreamQueueKind.ERROR, payload))

    def _request(self, conn: ACPConnection, method: str, params: Any, timeout: float) -> Any:
        """send_request marked in flight so Stop can bound it."""
        token = object()
        # Hold _state_lock across begin_request so session/cancel cannot be queued before the JSON-RPC line is enqueued.
        with self._state_lock:
            if self._user_stopped():
                raise _TurnStopped()
            self._prompt_done.clear()
            self._inflight_token = token
            try:
                handle = conn.begin_request(method, params)
            except Exception:
                if self._inflight_token is token:
                    self._inflight_token = None
                self._prompt_done.set()
                raise
        cancelled_before_await = False
        try:
            # Record cancel-before-await so session/cancel is not sent twice after begin_request lock contention.
            cancelled_before_await = is_cancelled(self._active_cancel)
            return conn.await_response(handle, timeout)
        finally:
            if is_cancelled(self._active_cancel):
                with self._state_lock:
                    still_inflight = self._inflight_token is token
                    notified = self._session_cancel_notified
                if still_inflight and not notified and cancelled_before_await:
                    self._cancel_wire()
            with self._state_lock:
                if self._inflight_token is token:
                    self._inflight_token = None
            self._prompt_done.set()

    def _arm_cancel_grace(self, token: Any, conn: ACPConnection | None) -> None:
        """Kill the CLI if this turn's request is still waiting after the grace."""

        def _watch() -> None:
            # Activity after Stop does not extend this. The idle prompt
            # clock would, and a wedged agent would keep editing.
            if self._prompt_done.wait(_CANCEL_GRACE_SEC):
                return
            self._kill_turn_if_still_inflight(token, conn)

        run_in_background(_watch, name="acp-cancel-grace", dedicated=True)

    def _kill_turn_if_still_inflight(self, token: Any, conn: ACPConnection | None) -> None:
        """Stop the CLI captured for ``token`` when that request is still in flight."""
        # Check token and clear slot under _state_lock so a subsequent send does not adopt a killed connection.
        with self._state_lock:
            if self._inflight_token is not token or self._conn is not conn:
                return
            pending_permissions = self._pop_pending_permission_ids()
            self._clear_slot_locked(conn)
        log.info("ACP cancel was not answered within %ss; killing the CLI", _CANCEL_GRACE_SEC)
        for request_id, req_conn in pending_permissions:
            req_conn.send_response(request_id, result=cancelled_permission())
        if conn is None:
            return
        conn.set_notification_callback(None)
        try:
            conn.stop()
        except Exception:
            log.exception("ACP shutdown failed")

    def send(self, queue: Any, user_message: str, document_context: str | None, document_url: str | None, system_prompt: str | None = None, mcp_url: str | None = None, cancel: SendCancellation | None = None) -> None:
        """Send one prompt. The CLI stays up for the next message on this sidebar."""
        # Serialize send() calls on the retained CLI. stop() and shutdown() do not take this lock, so session/cancel still runs.
        with self._send_lock:
            if cancel is None:
                cancel = SendCancellation()
            with self._state_lock:
                if self._closed:
                    self._finish_stopped(queue)
                    return
                self._active_cancel = cancel
                # One session/cancel per send; reset at each send start (_cancel_wire may run after scope clears).
                self._session_cancel_notified = False
            cancel.register_on_cancel(self._cancel_wire)
            try:
                if self._user_stopped():
                    self._finish_stopped(queue)
                    return

                queue.put((StreamQueueKind.STATUS, f"Starting {self.display_name}..."))

                try:
                    self._ensure_connection()
                except Exception as e:
                    self._report_failure(queue, format_error_payload(RuntimeError(f"Cannot start {self.display_name} ACP. Is {self.binary_name} installed? Error: {e}")))
                    return

                if self._user_stopped():
                    self._finish_stopped(queue)
                    return

                # Agents emit session/update and session/request_permission while
                # session/new is in flight. Installing this callback afterwards
                # leaves _notify_callback None, and the reader drops them.
                # Register as soon as the process is up, before session/new.
                conn = self._conn
                if conn is not None:
                    # Bind connection as default arg so callbacks use this exact connection.
                    def on_notification(method: str, params: Any, msg_id: Any = None, bound_conn: ACPConnection = conn) -> None:
                        self._dispatch_notification(bound_conn, method, params, msg_id, queue)

                    conn.set_notification_callback(on_notification)

                try:
                    self._ensure_session(mcp_url=mcp_url, document_url=document_url)
                except Exception as e:
                    self._report_failure(queue, format_error_payload(RuntimeError(f"Session creation failed: {e}")))
                    return

                if self._user_stopped():
                    self._finish_stopped(queue)
                    return

                queue.put((StreamQueueKind.STATUS, f"Sending to {self.display_name}..."))

                prompt_blocks, included_manual = self._build_prompt_blocks(user_message=user_message, document_context=document_context, system_prompt=system_prompt, document_url=document_url, include_system=not self._session_prompted)

                try:
                    # Single local read of self._conn; check stop and none.
                    conn = self._conn
                    if self._user_stopped():
                        self._finish_stopped(queue)
                        return
                    if conn is None:
                        self._report_failure(queue, format_error_payload(RuntimeError(f"{self.display_name} ACP process is not running.")))
                        return

                    self._answer_buf.clear()
                    self._record_agent_log_offset()
                    result = self._request(conn, "session/prompt", {"sessionId": self._session_id, "prompt": prompt_blocks}, _PROMPT_IDLE_SEC)
                    # The session now has the manual; later prompts leave it out.
                    if included_manual:
                        self._session_prompted = True

                    if self._user_stopped():
                        self._finish_stopped(queue)
                        return

                    self._finish_prompt_result(result, queue)

                except _TurnStopped:
                    self._finish_stopped(queue)
                except ACPTimeoutError:
                    # No accepted stdout for the idle window. The CLI is wedged.
                    self._report_failure(queue, format_error_payload(RuntimeError(f"{self.display_name} prompt timed out")))
                    if not self._user_stopped():
                        self._drop_connection()
                except Exception as e:
                    # When cancel grace killed this conn, the slot was cleared (self._conn is not conn).
                    # A new send may have already prepared or started. Calling shutdown() or reporting
                    # error here would break that next send or emit Error after Stop. If self._conn
                    # is not conn and the child is dead, finish stopped without dropping the new connection.
                    if self._user_stopped() or (conn is not None and not conn.is_healthy and self._conn is not conn):
                        self._finish_stopped(queue)
                    else:
                        log.exception("Prompt execution failed")
                        self._report_failure(queue, format_error_payload(e))
                        # The exception can land before ``conn`` is known to be
                        # live. A dead child is dropped. A JSON-RPC error on a
                        # live child keeps the process for the next message.
                        if conn is not None and not conn.is_healthy:
                            self._drop_connection()
            finally:
                with self._state_lock:
                    self._active_cancel = None
                cancel.unregister_on_cancel(self._cancel_wire)
                # The process stays. Drop the callback so a late notification
                # does not write into this turn's queue. The next send installs
                # its own. shutdown() may already have cleared the connection.
                conn = self._conn
                if conn is not None:
                    conn.set_notification_callback(None)
                self._cancel_pending_permissions()

    def _finish_prompt_result(self, result: Any, queue: Any) -> None:
        """Queue the terminal event for a ``session/prompt`` result."""
        # ACP refusal should be surfaced as an error; partial answers are kept.
        if not isinstance(result, dict):
            if result:
                queue.put((StreamQueueKind.ERROR, format_error_payload(RuntimeError(f"{self.display_name} returned an unexpected prompt result."))))
            else:
                queue.put((StreamQueueKind.STREAM_DONE, None))
            return
        stop_reason = str(result.get("stopReason") or result.get("stop_reason") or "")
        log.info("Prompt completed: stop_reason=%s", stop_reason)
        content_blocks = result.get("contentBlocks") or []

        if self.backend_id == "antigravity" and self._finish_antigravity_prompt(result, queue):
            return

        # Some ACP agents (Vibe) put final text in the prompt result.
        # Same block types as the legacy content path; drain if present.
        if content_blocks:
            self._handle_acp_update({"content": content_blocks}, queue)
        if stop_reason == "cancelled" or self._user_stopped():
            self._finish_stopped(queue)
            return
        if stop_reason == "refusal":
            queue.put((StreamQueueKind.ERROR, format_error_payload(RuntimeError(f"{self.display_name} refused the prompt."))))
            return
        limit = _LIMIT_STOP_STATUS.get(stop_reason)
        if limit:
            queue.put((StreamQueueKind.STATUS, limit))
        queue.put((StreamQueueKind.STREAM_DONE, None))

    def stop(self) -> None:
        """User Stop: cancel this send's scope; the hook runs session/cancel and permission replies."""
        # Latch SendCancellation without _state_lock so Stop is not blocked on that lock
        # before cancel() runs. cancel() still invokes _cancel_wire on this thread, and
        # _cancel_wire takes _state_lock (held across begin_request), so Stop can still
        # block until the prompt line is enqueued. _request finally delivers session/cancel
        # when cancel was latched before await_response returned and the hook did not.
        active = self._active_cancel
        if active is not None and not active.is_cancelled():
            active.cancel()
            return
        self._cancel_wire()

    def _cancel_wire(self) -> None:
        """ACP wire cancellation: ``session/cancel``, permission replies, optional grace kill.

        ACP does not define ``session/interrupt``. Cancellation is the
        ``session/cancel`` notification, and every outstanding permission
        must be ``cancelled``. Stop does not kill the process, because that would
        discard the session. The process dies only if the request is still in flight
        after ``_CANCEL_GRACE_SEC``, or when the sidebar calls ``shutdown``.

        The cancel bytes are queued ahead of any later kill. This does not
        wait on the success path. Stop waits up to the grace for the prompt
        result. Activity after Stop does not extend that wait.
        """
        with self._state_lock:
            inflight = self._inflight_token is not None
            token = self._inflight_token
            # Read _conn and _session_id under _state_lock to avoid sending cancel to a swapped connection.
            conn = self._conn
            session_id = self._session_id
            send_cancel = bool(inflight and not self._session_cancel_notified and conn is not None and conn.is_alive and session_id)
            if send_cancel:
                self._session_cancel_notified = True
        if send_cancel and conn is not None and session_id:
            conn.send_notification("session/cancel", {"sessionId": session_id})
        # Reply while stdin is still open. A later shutdown closes it.
        self._cancel_pending_permissions()
        if inflight:
            self._arm_cancel_grace(token, conn)

    def submit_approval(self, request_id: Any, approved: bool) -> None:
        """Submit a schema-valid permission result for one HITL dialog choice."""
        # Pop under _state_lock first; reply on stored connection rather than re-reading self._conn.
        with self._state_lock:
            pending = self._pending_permissions.pop(request_id, None)
        if pending is None:
            # Stop already answered with cancelled, or the id is unknown.
            log.warning("No pending ACP permission for id=%s", request_id)
            return

        conn, options = pending
        if not conn.is_alive:
            log.warning("Cannot submit approval, ACP connection is dead")
            return

        conn.send_response(request_id, result=_permission_result(options, approved))

    def shutdown(self) -> None:
        """Kill the CLI and drop the session.

        The panel drops this object; a shut-down adapter is not reused.
        Internal CLI drops go through _drop_connection.
        """
        with self._state_lock:
            self._closed = True
            conn = self._conn
            self._clear_slot_locked(conn)
        self._cancel_pending_permissions()
        self._release_connection(conn)

    def _drop_connection(self) -> None:
        """Drop the current connection so a replacement can be spawned."""
        with self._state_lock:
            conn = self._conn
            self._clear_slot_locked(conn)
        self._cancel_pending_permissions()
        self._release_connection(conn)

    def _release_connection(self, conn: ACPConnection | None) -> None:
        """Reap ``conn`` and forget its session when it is still the slot."""
        # Stop captured process and drop the slot under _state_lock only if it is still this connection.
        if conn is not None:
            conn.set_notification_callback(None)
            try:
                conn.stop()
            except Exception:
                log.exception("ACP shutdown failed")
        with self._state_lock:
            self._clear_slot_locked(conn)
