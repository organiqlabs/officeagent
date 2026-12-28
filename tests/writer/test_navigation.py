# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for navigation tools (nav_get_heading, nav_get_surroundings, nav_list_heading_children)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from plugin.framework.errors import ToolExecutionError
from plugin.tests.testing_utils import FakeUnoEnum
from plugin.writer.navigation import NavHeading, NavHeadingChildren, NavListRevisions, NavSurroundings


def _ctx(prox=None, tree=None):
    return SimpleNamespace(doc=object(), services=SimpleNamespace(writer_proximity=prox, writer_tree=tree))


def test_nav_heading_returns_raised_service_error():
    prox = MagicMock()
    prox.navigate_heading.side_effect = ToolExecutionError("Cannot resolve locator: nope")
    result = NavHeading().execute(_ctx(prox=prox), locator="nope", direction="next")
    assert result["status"] == "error"
    assert "Cannot resolve locator" in result["message"]


def test_nav_surroundings_ok_envelope():
    prox = MagicMock()
    prox.get_surroundings.return_value = {"center_para_index": 2}
    result = NavSurroundings().execute(_ctx(prox=prox), locator="paragraph:2", radius=10)
    assert result == {"status": "ok", "center_para_index": 2}


def test_nav_heading_children_rejects_multiple_selectors():
    tree = MagicMock()
    result = NavHeadingChildren().execute(_ctx(tree=tree), locator="heading:1", bookmark="_mcp_a", strategy="first_lines", depth=1)
    assert result["status"] == "error"
    assert "only one of locator" in result["message"]
    tree.get_heading_children.assert_not_called()


def _fake_redline(props, para_index):
    start = SimpleNamespace(_para=para_index)
    merged = dict(props)
    merged["RedlineStart"] = start
    return SimpleNamespace(getPropertyValue=lambda key: merged[key])


def test_nav_list_revisions_reports_marks_and_change_bars():
    moment = SimpleNamespace(Year=2026, Month=1, Day=2, Hours=3, Minutes=4, Seconds=5)
    items = [
        _fake_redline({"RedlineType": "Insert", "RedlineAuthor": "Alice", "RedlineComment": "", "RedlineDateTime": moment, "RedlineText": "new words"}, 0),
        _fake_redline({"RedlineType": "Delete", "RedlineAuthor": "Bob", "RedlineComment": "check", "RedlineDateTime": moment, "RedlineText": "old"}, 0),
        _fake_redline({"RedlineType": "Format", "RedlineAuthor": "Alice", "RedlineComment": "", "RedlineDateTime": moment, "RedlineText": ""}, 3),
    ]
    container = SimpleNamespace(getCount=lambda: len(items), createEnumeration=lambda: FakeUnoEnum(items))
    doc = SimpleNamespace(getRedlines=lambda: container, getText=lambda: object())
    services = SimpleNamespace(document=SimpleNamespace(get_paragraph_ranges=lambda _doc: [], find_paragraph_for_range=lambda rng, _ranges, _text: rng._para))
    ctx = SimpleNamespace(doc=doc, services=services)

    result = NavListRevisions().execute(ctx)
    assert result["status"] == "ok", result
    assert result["count"] == 3
    assert result["revisions"][0] == {"index": 0, "type": "Insert", "author": "Alice", "paragraph_index": 0, "datetime": "2026-01-02T03:04:05", "text": "new words"}
    assert result["revisions"][1]["comment"] == "check"
    assert result["change_bar_paragraphs"] == [0, 3]


def test_nav_heading_children_passes_a_single_selector():
    tree = MagicMock()
    tree.get_heading_children.return_value = {"parent": {"text": "A"}, "children": []}
    result = NavHeadingChildren().execute(_ctx(tree=tree), locator="heading:1", strategy="first_lines", depth=1)
    assert result["status"] == "ok"
    assert tree.get_heading_children.call_args.kwargs["locator"] == "heading:1"
