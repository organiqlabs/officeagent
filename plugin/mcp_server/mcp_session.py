# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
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
"""Per-client MCP session management and the process-wide tool-catalog generation.

Each successful initialize mints a fresh session id for that client,
recorded with the protocol version it negotiated. DELETE terminates only
the presented session. Stale or terminated ids return HTTP 404, which
never repeats a live id.
"""

from __future__ import annotations

import logging
import threading
from typing import Any
import uuid

from plugin.mcp_server import wire_types
from plugin.mcp_server.cors import send_cors_headers
from plugin.mcp_server.server import write_http_json_and_close

log = logging.getLogger(__name__)

# Live session id -> protocol version negotiated at its initialize.
_sessions: dict[str, str] = {}
_mcp_session_lock = threading.Lock()
_catalog_generation = 0
_catalog_doc_types: frozenset[str] | None = None
_SESSION_EXPIRED_MSG = "Session expired (server restarted). Call initialize again."


def get_request_session_id(handler: Any) -> str | None:
    value = handler.headers.get("Mcp-Session-Id")
    return value.strip() if value else None


def send_mcp_response_headers(handler: Any, *, session_id: str | None = None) -> None:
    """CORS plus streamable-HTTP MCP headers on every MCP transport response."""
    send_cors_headers(handler, preflight=False)
    handler.send_header("Mcp-Protocol-Version", wire_types.MCP_PROTOCOL_VERSION)
    if session_id:
        handler.send_header("Mcp-Session-Id", session_id)


def is_live_session(session_id: str | None) -> bool:
    """True when *session_id* names a session this process still holds."""
    if not session_id:
        return False
    with _mcp_session_lock:
        return session_id in _sessions


def session_protocol_version(session_id: str | None) -> str | None:
    """Protocol version *session_id* negotiated at initialize, or None when not live."""
    if not session_id:
        return None
    with _mcp_session_lock:
        return _sessions.get(session_id)


def live_session_ids() -> frozenset[str]:
    """Snapshot of live session ids (tests and diagnostics)."""
    with _mcp_session_lock:
        return frozenset(_sessions)


def reset_sessions_for_tests() -> None:
    """Drop every live session (tests simulating LibreOffice restart)."""
    with _mcp_session_lock:
        _sessions.clear()


def set_session_id_for_tests(session_id: str) -> None:
    """Register *session_id* as live at the latest protocol version (tests only)."""
    with _mcp_session_lock:
        _sessions[session_id] = wire_types.MCP_PROTOCOL_VERSION


def mint_session_id(protocol_version: str) -> str:
    """Mint a fresh session id for one successful initialize and record its negotiated version."""
    session_id = str(uuid.uuid4())
    with _mcp_session_lock:
        _sessions[session_id] = protocol_version
    return session_id


def terminate_session(session_id: str | None) -> bool:
    """Drop *session_id* when live. True when a session was actually terminated."""
    if not session_id:
        return False
    with _mcp_session_lock:
        return _sessions.pop(session_id, None) is not None


def tool_catalog_generation() -> int:
    """Counter that advances when tools/list may differ (open document types or tool exposure mode); 0 until the first change."""
    with _mcp_session_lock:
        return _catalog_generation


def advance_tool_catalog() -> None:
    """Advance tool_catalog_generation for a change other than the open document types. Safe from any thread."""
    global _catalog_generation
    with _mcp_session_lock:
        _catalog_generation += 1


def record_open_doc_types(doc_types: frozenset[str]) -> bool:
    """Remember the open document-type set.

    The first record seeds; a later record that differs advances
    tool_catalog_generation and returns True. Safe from any thread.
    """
    global _catalog_doc_types, _catalog_generation
    with _mcp_session_lock:
        if _catalog_doc_types is None:
            # Seed without bumping so enabling MCP with documents already open
            # does not announce a change nobody saw.
            _catalog_doc_types = doc_types
            return False
        if doc_types == _catalog_doc_types:
            return False
        _catalog_doc_types = doc_types
        _catalog_generation += 1
        return True


def reset_tool_catalog_for_tests() -> None:
    """Reset the tool-catalog generation and seeded type set (tests only)."""
    global _catalog_doc_types, _catalog_generation
    with _mcp_session_lock:
        _catalog_doc_types = None
        _catalog_generation = 0


def reject_stale_session(handler: Any, msg: Any = None) -> bool:
    """Write HTTP 404 when Mcp-Session-Id is present but not a live session.

    Spec clients re-initialize on 404, not 409 or silent success. No header is
    allowed (CLI / first contact). A single ``initialize`` is always allowed —
    that is recovery after restart. A stale header on a batch 404s the whole
    request so we never process some items. The 404 says the client's session is
    gone, so it sends Mcp-Protocol-Version and CORS but not Mcp-Session-Id.
    """
    incoming = get_request_session_id(handler)
    if incoming is None or is_live_session(incoming):
        return False
    if isinstance(msg, dict) and msg.get("method") == "initialize":
        return False
    req_id = msg.get("id") if isinstance(msg, dict) else None
    log.info("[MCP] stale session id %r — 404", incoming)
    # Drain any unread body (when msg was not parsed yet) and close cleanly.
    write_http_json_and_close(handler, 404, wire_types.jsonrpc_failure(req_id, wire_types.INVALID_REQUEST, _SESSION_EXPIRED_MSG), extra_headers=send_mcp_response_headers, drain=msg is None)
    return True
