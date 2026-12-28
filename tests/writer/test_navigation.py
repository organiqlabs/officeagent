# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for navigation tools (nav_get_heading, nav_get_surroundings, nav_list_heading_children)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from plugin.framework.errors import ToolExecutionError
from plugin.tests.testing_utils import FakeUnoEnum
from plugin.writer.navigation import NavHeading, NavHeadingChildren, NavListReferences, NavListRevisions, NavSurroundings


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


def _fake_ref_field(services, props, text, para_index):
    anchor = SimpleNamespace(_para=para_index)
    return SimpleNamespace(
        getSupportedServiceNames=lambda: services,
        getPropertyValue=lambda key: props[key],
        getPresentation=lambda _show: text,
        getAnchor=lambda: anchor,
    )


def test_nav_list_references_resolves_bookmark_targets():
    fields = [
        _fake_ref_field(("com.sun.star.text.textfield.GetReference",), {"SourceName": "_Ref1", "ReferenceFieldSource": 2, "ReferenceFieldPart": 2}, "Definitions", 3),
        _fake_ref_field(("com.sun.star.text.textfield.GetReference",), {"SourceName": "_Gone", "ReferenceFieldSource": 2, "ReferenceFieldPart": 0}, "_Gone", 4),
        _fake_ref_field(("com.sun.star.text.textfield.SetReference",), {"SourceName": "important-clause"}, "important", 1),
        _fake_ref_field(("com.sun.star.text.textfield.PageNumber",), {}, "7", 0),
    ]
    bookmarks = SimpleNamespace(hasByName=lambda name: name == "_Ref1", getByName=lambda _name: SimpleNamespace(getAnchor=lambda: SimpleNamespace(_para=1)))
    doc = SimpleNamespace(getTextFields=lambda: SimpleNamespace(createEnumeration=lambda: FakeUnoEnum(fields)), getBookmarks=lambda: bookmarks, getText=lambda: object())
    services = SimpleNamespace(document=SimpleNamespace(get_paragraph_ranges=lambda _doc: [], find_paragraph_for_range=lambda rng, _ranges, _text: rng._para))
    ctx = SimpleNamespace(doc=doc, services=services)

    result = NavListReferences().execute(ctx)
    assert result["status"] == "ok", result
    assert result["count"] == 3
    get_ref, missing_ref, set_ref = result["references"]
    assert get_ref == {"kind": "get", "source_name": "_Ref1", "text": "Definitions", "paragraph_index": 3, "reference_source": 2, "field_part": 2, "target_paragraph_index": 1}
    assert missing_ref["target_paragraph_index"] is None and missing_ref["target_missing"] is True
    assert set_ref["kind"] == "set" and set_ref["source_name"] == "important-clause"
    assert "target_paragraph_index" not in set_ref


def test_nav_heading_children_passes_a_single_selector():
    tree = MagicMock()
    tree.get_heading_children.return_value = {"parent": {"text": "A"}, "children": []}
    result = NavHeadingChildren().execute(_ctx(tree=tree), locator="heading:1", strategy="first_lines", depth=1)
    assert result["status"] == "ok"
    assert tree.get_heading_children.call_args.kwargs["locator"] == "heading:1"
