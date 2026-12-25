# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for the Ask-box @skill overlay controller (no soffice)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from plugin.chatbot.skill_popup import SkillPopupController
from plugin.chatbot.skills import AgentSkill
from plugin.chatbot.slash_commands import KEY_ESCAPE, KEY_RETURN
from tests.chatbot.test_slash_popup import _Query, _StubBoxProxy, _stub_create_ask_peer_listbox


@pytest.fixture(autouse=True)
def _skill_popup_unit_test_env(monkeypatch):
    def _run(fn, *args, **kwargs):
        fn(*args, **kwargs)

    monkeypatch.setattr("plugin.chatbot.skill_popup._create_ask_peer_listbox", _stub_create_ask_peer_listbox)
    with patch("plugin.framework.queue_executor.main.post", side_effect=_run):
        yield


def _controller() -> tuple[SkillPopupController, _Query, _StubBoxProxy]:
    query = _Query()
    query._stub_overlay = True
    query._stub_boxes = []
    send = SimpleNamespace(
        query_control=query,
        skill_popup=None,
        dispatch=MagicMock(),
        frame=None,
        status_control=None,
        ctx=None,
    )
    popup = SkillPopupController(send, query)
    query._on_text = popup.on_query_text
    send.skill_popup = popup
    return popup, query, _StubBoxProxy(query)


def _skill(name: str = "tdd-workflow", description: str = "TDD principles") -> AgentSkill:
    return AgentSkill(name=name, description=description, path=Path("/skills") / name / "SKILL.md")


def test_skill_popup_opens_and_enter_completes_mention():
    popup, query, box = _controller()
    with patch("plugin.chatbot.skill_popup.filter_agent_skills", return_value=[_skill()]):
        query.setText("please @td")
    assert popup.is_open is True
    assert box.visible is True
    assert popup.visible_names == ["tdd-workflow"]
    assert box.items[0].startswith("@tdd-workflow")

    assert popup.handle_key(KEY_RETURN, 0) is True
    assert query.text == "please @tdd-workflow "
    assert popup.is_open is False


def test_skill_popup_no_match_stays_closed():
    popup, _query, _box = _controller()
    with patch("plugin.chatbot.skill_popup.filter_agent_skills", return_value=[]):
        _query.setText("@zzz")
    assert popup.is_open is False


def test_skill_popup_escape_closes_without_completing():
    popup, query, _box = _controller()
    with patch("plugin.chatbot.skill_popup.filter_agent_skills", return_value=[_skill()]):
        query.setText("@td")
    assert popup.is_open is True
    assert popup.handle_key(KEY_ESCAPE, 0) is True
    assert popup.is_open is False
    assert query.text == "@td"
