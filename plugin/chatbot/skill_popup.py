# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Steerable @skill completion menu attached to the sidebar Ask field.

Mirrors SlashPopupController's overlay lifecycle (lazy floatingwindow
listbox above Ready, fill-before-show, focus back to Ask) for agent-skill
mentions: typing "@name" lists matching skills from ~/.agent/skills and
~/.agents/skills; accepting one completes "@name " in the Ask text, and
the send path expands it to the skill body (see plugin.chatbot.skills).
"""

from __future__ import annotations

import logging
from typing import Any

from plugin.chatbot.dialogs import get_control_text, set_control_text, set_control_visible
from plugin.chatbot.send_state import SendEvent, SendEventKind
from plugin.chatbot.skills import AgentSkill, filter_agent_skills, mention_token_at_end
from plugin.chatbot.slash_commands import classify_slash_key
from plugin.chatbot.slash_popup import (
    _POPUP_MAX_ROWS,
    _POPUP_ROW_PX,
    _above_ready_rect,
    _create_ask_peer_listbox,
    _defer_to_next_turn,
    _dispose,
    _hscroll_height,
    _list_height,
    _make_slash_key_handler,
    _printable_key_char,
    _query_peer,
    _row_index_at_y,
    _status_top,
    _toolkit_for_peer,
)
from plugin.framework.errors import best_effort, suppress_disposed, uno_read
from plugin.framework.uno_listeners import BaseKeyListener, BaseMouseListener

log = logging.getLogger(__name__)


def _format_skill_popup_item(skill: AgentSkill) -> str:
    return f"@{skill.name} — {skill.description}" if skill.description else f"@{skill.name}"


class SkillPopupController:
    """Show, filter, and accept @skill mentions on the Ask-field overlay list."""

    query_control: Any
    send_listener: Any
    _open: bool
    _shows_pending: int
    _selected: int
    _disposed: bool

    def __init__(self, send_listener: Any, query_control: Any) -> None:
        self.query_control = query_control
        self.send_listener = send_listener
        self._popup_floater: Any = None
        self._ask_origin: tuple[int, int] | None = None
        self._row_px: int = _POPUP_ROW_PX
        self.control: Any = None
        self._key_handlers: dict[str, tuple[Any, Any]] = {}
        self._open = False
        self._shows_pending = 0
        self._matches: list[AgentSkill] = []
        self._selected = 0
        self._disposed = False
        # The sidebar FocusManager consumes Esc in panel content (focus
        # moves to the panel title). It is an Application key listener
        # too, so ours must be registered first, at panel creation, and
        # stay registered: re-adding it on each show put it behind.
        self._attach_toolkit_keys()

    def dispose(self) -> None:
        """Panel teardown: close the popup and drop the toolkit key handler."""
        if self._disposed:
            return
        self._disposed = True
        try:
            self._close(restore_send=False)
        finally:
            self._detach_keys("toolkit")

    def _bind_overlay(self) -> None:
        if self._popup_floater is not None:
            return
        created = _create_ask_peer_listbox(self.query_control, None, send_listener=self.send_listener)
        if created is None:
            return
        win, floater, origin = created
        self._popup_floater = floater
        self.control = win
        self._ask_origin = origin

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def visible_names(self) -> list[str]:
        return [skill.name for skill in self._matches]

    @property
    def selected_skill(self) -> AgentSkill | None:
        if not self._matches or not (0 <= self._selected < len(self._matches)):
            return None
        return self._matches[self._selected]

    def hide(self, *, restore_send: bool = True) -> None:
        """Close the popup. Callers inside a key/mouse callback must defer this."""
        if self._disposed:
            return
        self._close(restore_send=restore_send)

    def _close(self, *, restore_send: bool) -> None:
        self._detach_keys("frame")
        self._open = False
        self._matches = []
        self._selected = 0
        if self._popup_floater is not None:
            ctrl = self.control
            floater = self._popup_floater
            set_control_visible(ctrl, False)
            set_control_visible(floater, False)
            _dispose(ctrl, "skill popup: hide dispose failed")
            _dispose(floater, "skill popup: hide dispose floater failed")
            self._popup_floater = None
            self.control = None
            self._ask_origin = None
        if restore_send:
            self._dispatch_query_has_text()

    def _dispatch_query_has_text(self) -> None:
        """Re-enable Send from the text still in Ask (mirrors the slash popup)."""
        text = get_control_text(self.query_control) or ""
        self.send_listener.dispatch(SendEvent(SendEventKind.TEXT_UPDATED, has_text=bool(str(text).strip())))

    def _hide_if_shown(self) -> bool:
        """Queue a deferred hide only when the popup is open, mapped, or about to open."""
        if self._open or self._popup_floater is not None or self._shows_pending:
            _defer_to_next_turn(self.hide)
            return True
        return False

    def on_query_text(self, text: str) -> bool:
        """Open or narrow the popup from the current Ask-box contents. Returns True if TEXT_UPDATED should be skipped."""
        if self._disposed:
            return False
        token = mention_token_at_end(text)
        if token is None:
            self._hide_if_shown()
            return False
        matches = filter_agent_skills(token[1])
        if not matches:
            return self._hide_if_shown()
        if not (self._open and matches == self._matches):
            self._shows_pending += 1
            _defer_to_next_turn(self._show_matches, matches)
        return True

    def _show_matches(self, matches: list[AgentSkill]) -> None:
        self._shows_pending -= 1
        if self._disposed:
            return
        if self._popup_floater is not None:
            # addItems/setPosSize on a mapped TOP window deadlocks; recreate via fill-before-show.
            self.hide(restore_send=False)
        self._bind_overlay()
        if self.control is None:
            log.warning("skill popup: no overlay list; @ prefix ignored")
            return
        self._matches = matches
        self._selected = 0
        self._open = True
        # Fill before reposition: the HScroll check measures the entries.
        self._fill_visible_list()
        self.reposition()
        host = self._popup_floater
        if host is not None:
            set_control_visible(host, True)
        set_control_visible(self.control, True)
        self._bring_overlay_front()
        if self._popup_floater is not None:
            self._attach_click()
            self._attach_keys()
        self._attach_frame_keys()
        self._attach_toolkit_keys()

        def _focus_ask(label: str) -> None:
            if self._disposed:
                return
            with suppress_disposed(f"skill popup {label}", logger=log):
                self.query_control.setFocus()

        _focus_ask("after TOP show")
        _defer_to_next_turn(_focus_ask, "idle refocus")

    def handle_key(
        self,
        key_code: int,
        modifiers: int = 0,
        key_char: Any = None,
        *,
        from_overlay: bool = False,
    ) -> bool:
        """True when the popup consumed the key (do not Send / insert newline)."""
        if self._disposed or not self._open:
            return False
        action = classify_slash_key(key_code, modifiers)
        if action is None:
            ch = _printable_key_char(key_char) if from_overlay else None
            if ch:
                cur = get_control_text(self.query_control) or ""
                set_control_text(self.query_control, cur + ch)
                return True
            return False
        if action == "escape":
            _defer_to_next_turn(self.hide)
            return True
        if action == "up":
            self.move_selection(-1)
            return True
        if action == "down":
            self.move_selection(1)
            return True
        # Tab and Enter both complete the mention; sending stays manual.
        self.accept_selected()
        return True

    def move_selection(self, delta: int) -> None:
        if not self._matches:
            return
        self._selected = (self._selected + delta) % len(self._matches)
        self._select_row(self._selected)

    def accept_selected(self) -> None:
        skill = self.selected_skill
        if skill is None:
            return
        text = get_control_text(self.query_control) or ""
        token = mention_token_at_end(text)
        if token is None:
            return
        start, _prefix = token
        set_control_text(self.query_control, text[:start] + "@" + skill.name + " ")
        _defer_to_next_turn(self.hide)

    def accept_row_at_y(self, y: int) -> bool:
        """Accept the skill under mouse Y. Ignores chrome / off-list clicks."""
        row = _row_index_at_y(y, len(self._matches), self._row_px)
        if row is None or not self._open:
            return False
        self._selected = row
        self._select_row(row)
        self.accept_selected()
        return True

    def _bring_overlay_front(self) -> None:
        floater = self._popup_floater
        if floater is not None:
            best_effort(floater.toFront, "toFront failed skill popup floater")

    def reposition(self) -> None:
        """Size the overlay to the match rows and park it above Ready (or Ask)."""
        query = self.query_control
        ctrl = self.control
        if query is None or ctrl is None:
            return
        with suppress_disposed("skill popup reposition", logger=log):
            qr = query.getPosSize()
            rows = min(len(self._matches) or 1, _POPUP_MAX_ROWS)
            status_top = _status_top(self.send_listener)
            height = _list_height(ctrl, rows)
            one = _list_height(ctrl, 1)
            self._row_px = max(1, (height - one) // (rows - 1)) if rows > 1 else one
            height += _hscroll_height(ctrl, rows, len(self._matches), max(20, int(qr.Width)))
            x, y, w, h = _above_ready_rect(qr, rows, status_top=status_top, height=height)
            floater = self._popup_floater
            if floater is not None and self._ask_origin is not None:
                ox, oy = self._ask_origin
                floater.setPosSize(x + ox, y + oy, w, h, 15)
                ctrl.setPosSize(0, 0, w, h, 15)

    def _fill_visible_list(self) -> None:
        ctrl = self.control
        if ctrl is None:
            return
        labels = tuple(_format_skill_popup_item(skill) for skill in self._matches)
        try:
            ctrl.addItems(labels, 0)
        except Exception:
            log.warning("skill popup: fill addItems failed", exc_info=True)

    def _select_row(self, idx: int) -> None:
        ctrl = self.control
        if ctrl is None or not self._matches:
            return
        idx = max(0, min(idx, len(self._matches) - 1))
        self._selected = idx
        with suppress_disposed("skill popup select", logger=log):
            ctrl.selectItemPos(idx, True)

    def _attach_key_handler(self, target: Any, label: str) -> Any:
        if target is None:
            return None
        handler = _make_slash_key_handler(self)
        try:
            target.addKeyHandler(handler)
            return handler
        except Exception:
            log.warning("skill popup: %s key handler attach failed", label, exc_info=True)
            return None

    def _attach_frame_keys(self) -> None:
        """Catch Esc/Enter even when the TOP overlay or document has focus."""
        if "frame" in self._key_handlers:
            return
        frame = self.send_listener.frame
        if frame is None:
            return
        controller = uno_read(frame.getController, None)
        handler = self._attach_key_handler(controller, "frame")
        if handler is not None:
            self._key_handlers["frame"] = (controller, handler)

    def _attach_toolkit_keys(self) -> None:
        """Esc/Enter/arrows for the open popup, ahead of the sidebar FocusManager."""
        if "toolkit" in self._key_handlers:
            return
        peer = self._popup_floater
        if peer is None:
            peer = _query_peer(self.query_control)
        tk = _toolkit_for_peer(peer)
        if tk is None:
            return
        handler = self._attach_key_handler(tk, "toolkit")
        if handler is not None:
            self._key_handlers["toolkit"] = (tk, handler)

    def _detach_keys(self, kind: str) -> None:
        target, handler = self._key_handlers.pop(kind, (None, None))
        if target is None or handler is None:
            return
        best_effort(lambda: target.removeKeyHandler(handler), f"{kind} key handler remove failed")

    def _attach_click(self) -> None:
        ctrl = self.control
        if ctrl is None:
            return
        host = self

        class _Click(BaseMouseListener):
            def mouseReleased(self, e: Any) -> None:  # noqa: N802 -- UNO signature
                host.accept_row_at_y(e.Y)

        try:
            ctrl.addMouseListener(_Click())
        except Exception:
            log.warning("skill popup: mouse listener attach failed", exc_info=True)

    def _attach_keys(self) -> None:
        """Forward Esc/Enter/arrows when the list stole focus from Ask."""
        host = self

        class _Keys(BaseKeyListener):
            def keyPressed(self, e: Any) -> None:  # noqa: N802 -- UNO signature
                host.handle_key(e.KeyCode, e.Modifiers, e.KeyChar, from_overlay=True)

        ctrl = self.control
        if ctrl is None:
            return
        try:
            ctrl.addKeyListener(_Keys())
        except Exception:
            log.warning("skill popup: key listener attach failed overlay", exc_info=True)
