# WriterAgent — unit tests for core slide lifecycle tools
# SPDX-License-Identifier: GPL-3.0-or-later

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from plugin.draw.bridge import DrawBridge
from plugin.draw.pages import AddSlide, DeleteSlide, DuplicateSlide, GetPresentationInfo, ListPages, MoveSlide, ReadSlideText, RenameSlide, SetActivePage
from plugin.framework.doc_type import DRAW_DOCUMENT_SERVICE, IMPRESS_DOCUMENT_SERVICE
from plugin.framework.errors import DocumentDisposedError
from plugin.tests.testing_utils import DisposedException


def _ctx():
    return MagicMock()


# A presentation model supports both services; DrawingDocument alone is Draw.
_IMPRESS_SERVICES = frozenset({IMPRESS_DOCUMENT_SERVICE, DRAW_DOCUMENT_SERVICE})


def _impress_ctx():
    ctx = MagicMock()
    ctx.doc.supportsService.side_effect = lambda name: name in _IMPRESS_SERVICES
    return ctx


def _draw_ctx():
    ctx = MagicMock()
    ctx.doc.supportsService.return_value = False
    return ctx


def _add_slide_bridge(page, active_idx=1, page_count=1, landed=None):
    bridge = MagicMock()
    # create_slide returns the page and the slot it actually occupies.
    if landed is None:
        landed = page_count
    bridge.create_slide.return_value = (page, landed)
    bridge.get_active_page_index.return_value = active_idx
    bridge.get_pages.return_value.getCount.return_value = page_count
    return bridge


def test_add_slide_impress_defaults_to_text_layout():
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value = _add_slide_bridge(page, active_idx=1)
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "ok"
    assert out["layout"] == "text"
    assert out["active_page_index"] == 1
    assert "placeholders_hint" in out
    assert page.Layout == 1


def test_add_slide_blank_and_none_escape():
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value = _add_slide_bridge(page)
        out = AddSlide().execute(ctx, layout="none", activate=True)
    assert out["status"] == "ok"
    assert out["layout"] == "blank"
    assert page.Layout == 20

    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value = _add_slide_bridge(page)
        out = AddSlide().execute(ctx, layout="blank", activate=True)
    assert out["layout"] == "blank"
    assert page.Layout == 20


def test_add_slide_draw_ignores_layout():
    ctx = _draw_ctx()
    page = MagicMock()
    page.Layout = 99
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value = _add_slide_bridge(page, active_idx=0)
        out = AddSlide().execute(ctx, layout="text", activate=True)
    assert out["status"] == "ok"
    assert "layout" not in out
    assert "placeholders_hint" not in out
    assert page.Layout == 99


def test_add_slide_unknown_layout_errors_before_create():
    ctx = _impress_ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        out = AddSlide().execute(ctx, layout="not_a_layout", activate=True)
    assert out["status"] == "error"
    bridge_cls.return_value.create_slide.assert_not_called()


def test_add_slide_reports_inserted_index_not_stale_active():
    """Impress get_active_page_index can stay 0; report the created page."""
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value = _add_slide_bridge(page, active_idx=0, page_count=1)
        out = AddSlide().execute(ctx, activate=True)
    assert out["active_page_index"] == 1
    assert out["layout"] == "text"


def test_add_slide_reports_landed_index_for_page_zero():
    """page=0 must report the slot create_slide actually filled, not a stale active page."""
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", return_value="Designed") as inherit:
        bridge_cls.return_value = _add_slide_bridge(page, active_idx=2, page_count=3, landed=0)
        out = AddSlide().execute(ctx, page=0, activate=True)
    assert out["active_page_index"] == 0
    assert out["master"] == "Designed"
    assert inherit.call_args[0][2] == 0
    assert inherit.call_args[0][1] is page


def test_delete_slide_refuses_only_page():
    ctx = _ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        pages = bridge.get_pages.return_value
        pages.getCount.return_value = 1
        bridge.resolve_page.return_value = (page, 0)
        out = DeleteSlide().execute(ctx, page=0)
    assert out["status"] == "error"
    assert out["message"] == "Cannot delete the only slide"
    pages.remove.assert_not_called()
    bridge.delete_slide.assert_not_called()


def test_delete_slide_removes_page_when_another_remains():
    ctx = _ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        pages = bridge.get_pages.return_value
        pages.getCount.return_value = 2
        bridge.resolve_page.return_value = (page, 1)
        bridge.get_active_page_index.return_value = 0
        out = DeleteSlide().execute(ctx, page=1)
    assert out["status"] == "ok"
    bridge.resolve_page.assert_called_once_with(1)
    pages.remove.assert_called_once_with(page)
    bridge.delete_slide.assert_not_called()
    assert out["active_page_index"] == 0


def test_bridge_duplicate_calls_doc_duplicate():
    source = object()
    copy = object()
    pages = MagicMock()
    pages.getCount.return_value = 2
    pages.getByIndex.return_value = source
    doc = MagicMock()
    doc.getDrawPages.return_value = pages
    doc.duplicate.return_value = copy
    doc.getCurrentController.return_value = None
    bridge = DrawBridge(doc)
    out = bridge.duplicate_slide(0, switch=True)
    doc.duplicate.assert_called_once_with(source)
    assert out is copy


def test_duplicate_slide_ok():
    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value.getCount.return_value = 2
        bridge.get_active_page_index.return_value = 1
        out = DuplicateSlide().execute(ctx, page=0, activate=True)
    assert out["status"] == "ok"
    bridge.duplicate_slide.assert_called_once_with(0, switch=True)
    assert out["active_page_index"] == 1


@pytest.mark.parametrize("tool_cls", [DuplicateSlide, SetActivePage])
def test_page_tools_propagate_out_of_range(tool_cls):
    from plugin.framework.errors import ToolExecutionError

    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.resolve_page.side_effect = ToolExecutionError("Page index 5 out of range.")
        with pytest.raises(ToolExecutionError):
            tool_cls().execute(ctx, page=5)
    bridge.set_current_page_index.assert_not_called()


def test_move_slide_failure():
    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value.move_slide.return_value = False
        out = MoveSlide().execute(ctx, from_page=0, to_page=2)
    assert out["status"] == "error"


class _FakePages:
    def __init__(self, names: list[str]) -> None:
        self._pages = [SimpleNamespace(Name=name, getCount=lambda: 0) for name in names]

    def getCount(self) -> int:
        return len(self._pages)

    def getByIndex(self, idx: int) -> object:
        return self._pages[idx]


def test_move_slide_ok():
    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = _FakePages(["A", "B"])
        bridge.move_slide.return_value = True
        bridge.get_active_page_index.return_value = 1
        out = MoveSlide().execute(ctx, from_page=0, to_page=1)
    assert out["status"] == "ok"
    assert out["to_page"] == 1
    assert out["pages"] == [{"index": 0, "name": "A", "title": ""}, {"index": 1, "name": "B", "title": ""}]
    bridge.move_slide.assert_called_once_with(0, 1)


class _RenameFakePages:
    def __init__(self, pages):
        self._pages = pages

    def getCount(self):
        return len(self._pages)

    def getByIndex(self, idx):
        return self._pages[idx]


def _make_rename_deck(names):
    pages = [SimpleNamespace(Name=n) for n in names]
    fake_pages = _RenameFakePages(pages)

    def _set_name(idx, value):
        pages[idx].Name = f"page{idx + 1}" if value.startswith("Slide ") else value
        return True

    return pages, fake_pages, _set_name


def test_rename_slide_ok():
    ctx = _ctx()
    pages, fake_pages, set_name = _make_rename_deck(["page1", "page2", "page3"])
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = fake_pages
        bridge.resolve_page.side_effect = lambda idx: (pages[idx], idx)
        bridge.rename_slide.side_effect = set_name
        bridge.get_active_page_index.return_value = 0
        out = RenameSlide().execute(ctx, page=2, name="Agenda")
    assert out["status"] == "ok"
    assert out["name"] == "Agenda"
    assert pages[2].Name == "Agenda"


@pytest.mark.parametrize("bad_name", ["", "   "])
def test_rename_slide_missing_name(bad_name):
    out = RenameSlide().execute(_ctx(), page=0, name=bad_name)
    assert out["status"] == "error"


@pytest.mark.parametrize("dup_name", ["Intro", " Intro ", "page3"])
def test_rename_slide_rejects_name_used_by_other_slide(dup_name):
    ctx = _ctx()
    pages, fake_pages, set_name = _make_rename_deck(["Intro", "page2", "page3"])
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = fake_pages
        bridge.resolve_page.side_effect = lambda idx: (pages[idx], idx)
        bridge.rename_slide.side_effect = set_name
        out = RenameSlide().execute(ctx, page=1, name=dup_name)
    assert out["status"] == "error"
    assert out["code"] == "INVALID_PARAM"
    assert [p.Name for p in pages] == ["Intro", "page2", "page3"]
    bridge.rename_slide.assert_not_called()


def test_rename_slide_reserved_label_keeps_previous_name():
    ctx = _ctx()
    pages, fake_pages, set_name = _make_rename_deck(["page1", "Intro", "page3"])
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = fake_pages
        bridge.resolve_page.side_effect = lambda idx: (pages[idx], idx)
        bridge.rename_slide.side_effect = set_name
        out = RenameSlide().execute(ctx, page=1, name="Slide 9")
    assert out["status"] == "error"
    assert out["code"] == "INVALID_PARAM"
    assert pages[1].Name == "Intro"
    assert "Intro" in out["message"]


def test_rename_slide_same_name_ok():
    ctx = _ctx()
    pages, fake_pages, set_name = _make_rename_deck(["page1", "Intro", "page3"])
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = fake_pages
        bridge.resolve_page.side_effect = lambda idx: (pages[idx], idx)
        bridge.rename_slide.side_effect = set_name
        bridge.get_active_page_index.return_value = 1
        out = RenameSlide().execute(ctx, page=1, name="Intro")
    assert out["status"] == "ok"
    assert out["name"] == "Intro"
    assert pages[1].Name == "Intro"


def test_move_slide_reports_rollback_message():
    from plugin.draw.bridge import PageExchangeRollbackError

    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value.move_slide.side_effect = PageExchangeRollbackError("shapes are on the last slide")
        out = MoveSlide().execute(ctx, from_page=0, to_page=1)
    assert out["status"] == "error"
    assert "shapes are on the last slide" in out["message"]
    assert "Could not move slide" not in out["message"]


def test_move_and_add_slide_report_unsupported_fallback_reason():
    from plugin.draw.bridge import SlideMoveUnsupportedError

    ctx = _ctx()
    msg = "slide 0 has a custom background that the fallback cannot carry over."
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value.move_slide.side_effect = SlideMoveUnsupportedError(msg)
        out = MoveSlide().execute(ctx, from_page=0, to_page=1)
    assert out["status"] == "error"
    assert "custom background" in out["message"]

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value.create_slide.side_effect = SlideMoveUnsupportedError(msg)
        out_add = AddSlide().execute(ctx, page=0, activate=True)
    assert out_add["status"] == "error"
    assert "custom background" in out_add["message"]


def test_add_slide_cleanup_reraises_dispose():
    ctx = _impress_ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", side_effect=RuntimeError("no master")):
        bridge = _add_slide_bridge(page)
        bridge.get_pages.return_value.remove.side_effect = DisposedException("doc disposed")
        bridge_cls.return_value = bridge
        with pytest.raises(DisposedException):
            AddSlide().execute(ctx, activate=True)


def test_add_slide_cleanup_still_returns_layout_error_when_remove_fails():
    ctx = _impress_ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", side_effect=RuntimeError("no master")):
        bridge = _add_slide_bridge(page)
        bridge.get_pages.return_value.remove.side_effect = RuntimeError("remove failed")
        bridge_cls.return_value = bridge
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "error"
    assert "Failed to set layout or master" in out["message"]
    assert "no master" in out["message"]


def test_set_active_page_delegates_and_is_not_a_mutation():
    tool = SetActivePage()
    assert tool.is_mutation is False
    assert tool.detects_mutation() is False

    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value.getCount.return_value = 3
        bridge.set_current_page_index.return_value = True
        out = tool.execute(ctx, page=1)
    assert out["status"] == "ok"
    assert out["active_page_index"] == 1
    bridge.set_current_page_index.assert_called_once_with(1)
    ctx.doc.getCurrentController.assert_not_called()


def test_set_active_page_reraises_dispose():
    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value.getCount.return_value = 3
        bridge.set_current_page_index.side_effect = DisposedException("controller disposed")
        with pytest.raises(DisposedException):
            SetActivePage().execute(ctx, page=1)


def test_set_active_page_false_is_tool_error():
    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value.getCount.return_value = 3
        bridge.resolve_page.return_value = (MagicMock(), 1)
        bridge.set_current_page_index.return_value = False
        out = SetActivePage().execute(ctx, page=1)
    assert out["status"] == "error"
    assert out["message"] == "Failed to set active page."
    assert "controller does not support" not in out["message"]


def test_add_slide_switches_only_after_layout():
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.create_slide.return_value = (page, 4)
        bridge.get_pages.return_value.getCount.return_value = 4
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "ok"
    assert out["active_page_index"] == 4
    bridge.create_slide.assert_called_once()
    assert bridge.create_slide.call_args.kwargs.get("switch") is False
    bridge.set_current_page_index.assert_called_once_with(4)
    method_names = [call[0] for call in bridge.method_calls]
    assert method_names.index("create_slide") < method_names.index("set_current_page_index")


def test_add_slide_skips_switch_when_post_insert_fails():
    ctx = _impress_ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", side_effect=RuntimeError("no master")):
        bridge = _add_slide_bridge(page)
        bridge_cls.return_value = bridge
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "error"
    assert "Failed to set layout or master" in out["message"]
    assert "no master" in out["message"]
    assert bridge.create_slide.call_args.kwargs.get("switch") is False
    bridge.set_current_page_index.assert_not_called()


def test_add_slide_activate_false_does_not_switch():
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = _add_slide_bridge(page, active_idx=2)
        bridge_cls.return_value = bridge
        out = AddSlide().execute(ctx, activate=False)
    assert out["status"] == "ok"
    assert out["active_page_index"] == 2
    bridge.set_current_page_index.assert_not_called()


def test_list_pages_returns_index_name_and_title():
    ctx = _ctx()
    title_shape = MagicMock()
    title_shape.Name = ""
    title_shape.getShapeType.return_value = "com.sun.star.presentation.TitleTextShape"
    title_shape.getString.return_value = "Agenda Title"

    p0 = MagicMock()
    p0.Name = "Agenda"
    p0.getCount.return_value = 1
    p0.getByIndex.return_value = title_shape
    p1 = MagicMock()
    p1.Name = ""
    p1.getCount.return_value = 0
    p2 = MagicMock()
    p2.Name = "   "
    p2.getCount.return_value = 0
    p3 = MagicMock()
    p3.Name = "page4"
    p3.getCount.return_value = 0
    pages_mock = MagicMock()
    pages_mock.getCount.return_value = 4
    pages_mock.getByIndex.side_effect = [p0, p1, p2, p3]

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = pages_mock
        bridge.get_active_page_index.return_value = 0
        out = ListPages().execute(ctx)
    assert out["status"] == "ok"
    assert out["count"] == 4
    assert out["pages"] == [{"index": 0, "name": "Agenda", "title": "Agenda Title"}, {"index": 1, "name": "", "title": "", "default_name": True}, {"index": 2, "name": "", "title": "", "default_name": True}, {"index": 3, "name": "page4", "title": "", "default_name": True}]


def test_list_pages_reraises_dispose_from_name():
    class _DisposedPage:
        @property
        def Name(self) -> str:
            raise DisposedException("page disposed")

    ctx = _ctx()
    pages_mock = MagicMock()
    pages_mock.getCount.return_value = 1
    pages_mock.getByIndex.return_value = _DisposedPage()

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_pages.return_value = pages_mock
        with pytest.raises(DisposedException):
            ListPages().execute(ctx)


def test_add_slide_reports_actual_active_page_when_switch_fails():
    ctx = _impress_ctx()
    page = MagicMock()
    page.Layout = 20
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", return_value=""):
        bridge = _add_slide_bridge(page, active_idx=1, page_count=4, landed=3)
        bridge.set_current_page_index.return_value = False
        bridge_cls.return_value = bridge
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "ok"
    assert out["active_page_index"] == 1
    assert out["view_switch_failed"] is True


@pytest.mark.parametrize("remove_fails", [False, True], ids=["cleanup-ok", "cleanup-fails"])
def test_add_slide_live_runtime_error_cleanup(remove_fails):
    class RuntimeException(Exception):
        pass

    ctx = _impress_ctx()
    page = MagicMock()
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.inherit_master_from_neighbor", side_effect=RuntimeException("master write failed")):
        bridge = _add_slide_bridge(page)
        if remove_fails:
            bridge.get_pages.return_value.remove.side_effect = RuntimeException("remove failed")
        bridge_cls.return_value = bridge
        out = AddSlide().execute(ctx, activate=True)
    assert out["status"] == "error"
    bridge.get_pages.return_value.remove.assert_called_once_with(page)
    if remove_fails:
        assert out["details"]["cleanup_failed"] is True


def test_read_slide_text_returns_shape_text_and_notes():
    ctx = MagicMock()
    ctx.doc.supportsService.return_value = True
    ctx.active_page_index = 0

    s1 = MagicMock()
    s1.Name = "Title"
    s1.getString.return_value = "Hello"
    s1.supportsService.return_value = False
    s1.getShapeType.return_value = "com.sun.star.drawing.TextShape"
    s2 = MagicMock()
    s2.Name = "Empty"
    s2.getString.return_value = "   "
    s2.supportsService.return_value = False
    s2.getShapeType.return_value = "com.sun.star.drawing.TextShape"

    page = MagicMock()
    page.getCount.return_value = 2
    page.getByIndex.side_effect = [s1, s2]

    notes_shape = MagicMock()
    notes_shape.getString.return_value = "Note"

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.bridge.find_notes_shape", return_value=notes_shape):
        bridge_cls.return_value.resolve_page.return_value = (page, 0)
        out = ReadSlideText().execute(ctx)

    assert out["status"] == "ok"
    assert out["page"] == 0
    assert out["texts"] == [{"index": 0, "text": "Hello", "shape_name": "Title"}]
    assert out["notes"] == "Note"


def test_read_slide_text_skips_failing_shapes():
    ctx = MagicMock()
    ctx.doc.supportsService.return_value = True
    ctx.active_page_index = 0

    s1 = MagicMock()
    s1.getString.side_effect = ValueError("failing shape")
    s1.supportsService.return_value = False
    s1.getShapeType.return_value = "com.sun.star.drawing.TextShape"
    s2 = MagicMock()
    s2.Name = "GoodShape"
    s2.getString.return_value = "Good"
    s2.supportsService.return_value = False
    s2.getShapeType.return_value = "com.sun.star.drawing.TextShape"

    page = MagicMock()
    page.getCount.return_value = 2
    page.getByIndex.side_effect = [s1, s2]

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.bridge.find_notes_shape", return_value=None):
        bridge_cls.return_value.resolve_page.return_value = (page, 0)
        out = ReadSlideText().execute(ctx)

    assert out["status"] == "ok"
    assert out["texts"] == [{"index": 1, "text": "Good", "shape_name": "GoodShape"}]


def test_read_slide_text_reraises_dispose():
    ctx = MagicMock()
    ctx.doc.supportsService.return_value = True
    ctx.active_page_index = 0

    shape = MagicMock()
    shape.getString.side_effect = DisposedException("shape disposed")
    shape.supportsService.return_value = False
    shape.getShapeType.return_value = "com.sun.star.drawing.TextShape"

    page = MagicMock()
    page.getCount.return_value = 1
    page.getByIndex.return_value = shape

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.bridge.find_notes_shape", return_value=None):
        bridge_cls.return_value.resolve_page.return_value = (page, 0)
        with pytest.raises(DocumentDisposedError):
            ReadSlideText().execute(ctx)


def test_get_presentation_info_reports_deck():
    doc = MagicMock()
    doc.supportsService.side_effect = lambda name: name in _IMPRESS_SERVICES

    first_page = MagicMock()
    first_page.Width = 33867
    first_page.Height = 19050

    draw_pages = MagicMock()
    draw_pages.getCount.return_value = 2
    draw_pages.getByIndex.return_value = first_page
    doc.getDrawPages.return_value = draw_pages

    master_page = MagicMock()
    master_page.Name = "Default"

    master_pages = MagicMock()
    master_pages.getCount.return_value = 1
    master_pages.getByIndex.return_value = master_page
    doc.getMasterPages.return_value = master_pages

    ctx = MagicMock()
    ctx.doc = doc
    ctx.active_page_index = None

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge_cls.return_value.active_or_ctx_index.return_value = 1
        out = GetPresentationInfo().execute(ctx)

    assert out["slide_count"] == 2
    assert out["width"] == 33867
    assert out["height"] == 19050
    assert out["master_slides"] == ["Default"]
    assert out["is_impress"] is True


def _non_table_shape_mock(**kwargs):
    shape = MagicMock(**kwargs)
    shape.supportsService.return_value = False
    shape.getShapeType.return_value = "com.sun.star.drawing.TextShape"
    return shape


def test_read_slide_text_group_child_and_table():
    child = _non_table_shape_mock()
    child.Name = ""
    child.getString.return_value = "Child text"

    group = MagicMock()
    group.getShapeType.return_value = "com.sun.star.drawing.GroupShape"
    group.getString.return_value = "Group container"
    group.getCount.return_value = 1
    group.getByIndex.return_value = child
    group.supportsService.return_value = False

    table = MagicMock()
    table.Name = "DataTable"
    table.getShapeType.return_value = "com.sun.star.drawing.TableShape"
    table.supportsService.return_value = True

    page = MagicMock()
    page.getCount.return_value = 2
    page.getByIndex.side_effect = lambda i: group if i == 0 else table

    ctx = MagicMock()
    ctx.doc = MagicMock()
    ctx.active_page_index = 0

    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.bridge.find_notes_shape", return_value=None), patch("plugin.draw.pages.table_cells_for_shape", side_effect=lambda shape: [["A", "B"], ["1", "2"]] if getattr(shape, "Name", None) == "DataTable" else None):
        bridge_cls.return_value.resolve_page.return_value = (page, 0)
        out = ReadSlideText().execute(ctx)

    assert out["status"] == "ok"
    assert out["texts"] == [{"index": "0.0", "text": "Child text", "shape_name": ""}, {"index": 1, "text": "A\tB\n1\t2", "shape_name": "DataTable"}]


def test_search_slides_page_and_shape_name():
    from plugin.draw.pages import SearchSlides

    page = MagicMock()
    with patch("plugin.draw.pages.iter_shape_text_units", return_value=[(0, "Title", "Hello world")]):
        with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.notes_text", return_value="Note line"):
            pages = MagicMock()
            pages.getCount.return_value = 1
            pages.getByIndex.return_value = page
            bridge_cls.return_value.get_pages.return_value = pages
            ctx = MagicMock()
            ctx.doc = MagicMock()
            out = SearchSlides().execute(ctx, pattern="o", regex=False, max_results=50)
    assert out["status"] == "ok"
    assert out["matched_case_sensitive"] is False
    shape_hits = [m for m in out["matches"] if m.get("shape_name") == "Title"]
    assert shape_hits[0]["page"] == 0
    assert shape_hits[0]["text"] == "o"
    notes_hits = [m for m in out["matches"] if m.get("shape_name") == "Notes"]
    assert notes_hits and notes_hits[0]["text"] == "o"

    # Explicit case_sensitive=True
    with patch("plugin.draw.pages.iter_shape_text_units", return_value=[(0, "Title", "Hello world")]):
        with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.notes_text", return_value="Note line"):
            bridge_cls.return_value.get_pages.return_value = pages
            out_cs = SearchSlides().execute(ctx, pattern="H", case_sensitive=True, regex=False, max_results=50)
    assert out_cs["status"] == "ok"
    assert out_cs["matched_case_sensitive"] is True


def test_search_slides_cap_hint():
    from plugin.draw.pages import SearchSlides

    units = [(0, "S", "hit")] * 5
    with patch("plugin.draw.pages.iter_shape_text_units", return_value=units), patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.notes_text", return_value=None):
        pages = MagicMock()
        pages.getCount.return_value = 1
        pages.getByIndex.return_value = MagicMock()
        bridge_cls.return_value.get_pages.return_value = pages
        ctx = MagicMock()
        ctx.doc = MagicMock()
        out = SearchSlides().execute(ctx, pattern="hit", regex=False, max_results=2)
    assert out["returned"] == 2
    assert out["count"] == 5
    assert out["hint"] == "Showing 2 of 5. Narrow the query. This tool has no offset."


def test_search_slides_rejects_bad_regex_and_empty_pattern():
    from plugin.draw.pages import SearchSlides

    ctx = MagicMock()
    ctx.doc = MagicMock()
    empty = SearchSlides().execute(ctx, pattern="", regex=False, max_results=50)
    assert empty["status"] == "error"
    bad = SearchSlides().execute(ctx, pattern="[", regex=True, max_results=50)
    assert bad["status"] == "error"
    assert bad.get("code") == "INVALID_REGEX"


def test_schema_defaults_match_omitted_behavior():
    from plugin.draw.pages import AddSlide, DuplicateSlide, SearchSlides
    from plugin.framework.tool import prepare_tool_call

    prep_ctx = SimpleNamespace(doc_type="impress", caller=None)

    add_tool = AddSlide()
    assert add_tool.parameters is not None
    add_props = add_tool.parameters["properties"]
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.is_impress", return_value=True), patch("plugin.draw.pages.inherit_master_from_neighbor", return_value=""), patch("plugin.draw.pages.apply_slide_layout", side_effect=lambda _p, layout: layout):
        bridge = bridge_cls.return_value
        bridge.create_slide.return_value = (MagicMock(), 1)
        bridge.set_current_page_index.return_value = True
        bridge.get_active_page_index.return_value = 1
        ctx = MagicMock()
        ctx.doc = MagicMock()
        omitted = add_tool.execute(ctx, activate=add_props["activate"]["default"])
        explicit = add_tool.execute(ctx, activate=add_props["activate"]["default"], layout=add_props["layout"]["default"])
    assert omitted == explicit

    dup_tool = DuplicateSlide()
    assert dup_tool.parameters is not None
    dup_props = dup_tool.parameters["properties"]
    omitted_dup_prep = prepare_tool_call(dup_tool, prep_ctx, "slide_duplicate", {"page": 0})
    assert omitted_dup_prep.error is None
    with patch("plugin.draw.pages.DrawBridge") as bridge_cls:
        bridge = bridge_cls.return_value
        bridge.get_active_page_index.return_value = 0
        ctx = MagicMock()
        ctx.doc = MagicMock()
        omitted_dup = dup_tool.execute(ctx, **omitted_dup_prep.kwargs)
        explicit_dup = dup_tool.execute(ctx, page=0, activate=dup_props["activate"]["default"])
    assert omitted_dup == explicit_dup
    assert explicit_dup["active_page_index"] == 1

    search_tool = SearchSlides()
    assert search_tool.parameters is not None
    search_props = search_tool.parameters["properties"]
    omitted_search_prep = prepare_tool_call(search_tool, prep_ctx, "slide_search", {"pattern": "hit"})
    assert omitted_search_prep.error is None
    units = [(0, "S", "hit")] * 25
    with patch("plugin.draw.pages.iter_shape_text_units", return_value=units), patch("plugin.draw.pages.DrawBridge") as bridge_cls, patch("plugin.draw.pages.notes_text", return_value=None):
        pages = MagicMock()
        pages.getCount.return_value = 1
        pages.getByIndex.return_value = MagicMock()
        bridge_cls.return_value.get_pages.return_value = pages
        ctx = MagicMock()
        ctx.doc = MagicMock()
        omitted_search = search_tool.execute(ctx, **omitted_search_prep.kwargs)
        explicit_search = search_tool.execute(ctx, pattern="hit", regex=search_props["regex"]["default"], case_sensitive=search_props["case_sensitive"]["default"], max_results=search_props["max_results"]["default"])
    assert omitted_search == explicit_search
    assert explicit_search["returned"] == search_props["max_results"]["default"]


def test_add_slide_unknown_layout_matches_set_slide_layout_error():
    from plugin.draw.transitions import SetSlideLayout

    ctx = _ctx()
    with patch("plugin.draw.pages.DrawBridge") as add_bridge, patch("plugin.draw.pages.is_impress", return_value=True), patch("plugin.draw.transitions.DrawBridge"):
        add_out = AddSlide().execute(ctx, activate=True, layout="blnk")
        set_out = SetSlideLayout().execute(ctx, layout="blnk", page=0)
    assert add_out == set_out
    assert add_out["status"] == "error"
    assert add_out["message"] == "Unknown layout: blnk"
    add_bridge.return_value.create_slide.assert_not_called()


class _FakeSetupPage:
    def __init__(self) -> None:
        self.props: dict[str, int] = {}

    def setPropertyValue(self, prop: str, value: int) -> None:
        self.props[prop] = value


def _setup_bridge(pages):
    bridge = MagicMock()
    bridge.resolve_page.return_value = (pages[0], 0)
    bridge.get_pages.return_value.getCount.return_value = len(pages)
    bridge.get_pages.return_value.getByIndex.side_effect = lambda i: pages[i]
    return bridge


def test_slide_get_and_set_page_setup():
    from plugin.draw.pages import GetSlidePageSetup, SetSlidePageSetup

    page = _FakeSetupPage()
    before = {"landscape": True, "paper": {"width": 28000, "height": 15750}, "margins": {"left": 1000, "right": 1000, "top": 500, "bottom": 500}}
    after = {"landscape": True, "paper": {"width": 31000, "height": 15750}, "margins": {"left": 2000, "right": 1000, "top": 500, "bottom": 500}}
    ctx = _ctx()
    ctx.active_page_index = 0
    with patch("plugin.draw.pages.DrawBridge", return_value=_setup_bridge([page])), patch("plugin.draw.pages.page_box", return_value=before):
        got = GetSlidePageSetup().execute(ctx, page=0)
    assert got["status"] == "ok" and got["paper"]["width"] == 28000 and got["margins"]["left"] == 1000
    with patch("plugin.draw.pages.DrawBridge", return_value=_setup_bridge([page])), patch("plugin.draw.pages.page_box", side_effect=[before, after]), patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()):
        out = SetSlidePageSetup().execute(ctx, page=0, width=31000, border_left=2000)
    assert out["status"] == "ok", out
    assert page.props == {"Width": 31000, "BorderLeft": 2000}
    assert out["paper"]["width"] == 31000
    assert out["pages_changed"] == 1


def test_slide_set_page_setup_validation_and_apply_all():
    from plugin.draw.pages import SetSlidePageSetup

    p0, p1 = _FakeSetupPage(), _FakeSetupPage()
    before = {"landscape": True, "paper": {"width": 28000, "height": 15750}, "margins": {"left": 1000, "right": 1000, "top": 500, "bottom": 500}}
    ctx = _ctx()
    ctx.active_page_index = 0

    def run(**kwargs):
        with patch("plugin.draw.pages.DrawBridge", return_value=_setup_bridge([p0, p1])), patch("plugin.draw.pages.page_box", return_value=before), patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()):
            return SetSlidePageSetup().execute(ctx, **kwargs)

    assert run(page=0)["code"] == "INVALID_PARAM"
    assert run(page=0, width=0)["code"] == "INVALID_PARAM"
    assert run(page=0, border_left=-100)["code"] == "INVALID_PARAM"
    assert run(page=0, border_left=27000)["code"] == "INVALID_PARAM"
    assert run(page=0, border_top=15250)["code"] == "INVALID_PARAM"
    assert p0.props == {}
    out = run(page=0, height=21000, apply_to_all=True)
    assert out["status"] == "ok", out
    assert out["pages_changed"] == 2
    assert p0.props == {"Height": 21000} and p1.props == {"Height": 21000}


class _FakePresentation:
    def __init__(self) -> None:
        self.props: dict[str, Any] = {"CustomShow": "", "IsFullScreen": True, "AllowAnimations": True, "IsEndless": False}
        self._running = False
        self.started = False

    def isRunning(self) -> bool:
        return self._running

    def getPropertyValue(self, prop: str) -> Any:
        return self.props.get(prop)

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value

    def getController(self) -> Any:
        return None

    def start(self) -> None:
        self.started = True
        self._running = True

    def end(self) -> None:
        self._running = False


def _slideshow_ctx(pres: _FakePresentation, shows: list[str] | None = None):
    container = MagicMock()
    container.hasByName.side_effect = lambda n: n in (shows or [])
    container.getElementNames.return_value = shows or []
    doc = MagicMock()
    doc.getPresentation.return_value = pres
    doc.getCustomPresentations.return_value = container
    ctx = MagicMock()
    ctx.doc = doc
    ctx.active_page_index = 0
    return ctx


def test_slideshow_status_and_configure():
    from plugin.draw.pages import SlideshowConfigure, SlideshowStatus

    pres = _FakePresentation()
    ctx = _slideshow_ctx(pres, shows=["Short"])
    status = SlideshowStatus().execute(ctx)
    assert status["status"] == "ok" and status["running"] is False
    assert status["settings"]["IsFullScreen"] is True
    out = SlideshowConfigure().execute(ctx, is_endless=True, allow_animations=False, custom_show="Short")
    assert out["status"] == "ok", out
    assert pres.props["IsEndless"] is True and pres.props["AllowAnimations"] is False
    assert pres.props["CustomShow"] == "Short"
    assert SlideshowConfigure().execute(ctx, custom_show="Missing")["code"] == "CUSTOM_PRESENTATION_NOT_FOUND"
    assert SlideshowConfigure().execute(ctx)["code"] == "INVALID_PARAM"


def test_slideshow_settings_reads_back_every_bool_setting():
    """The read-back list derives from _SLIDESHOW_BOOL_SETTINGS, so a new setting appears automatically."""
    from plugin.draw.pages import _slideshow_settings

    pres = _FakePresentation()
    pres.props["BrandNewProp"] = 42
    with patch("plugin.draw.pages._SLIDESHOW_BOOL_SETTINGS", (("is_endless", "IsEndless"), ("brand_new", "BrandNewProp"))):
        settings = _slideshow_settings(pres)
    assert settings["BrandNewProp"] == 42
    assert settings["CustomShow"] == "" and settings["Pause"] is None


def test_slideshow_start_refuses_without_window_and_when_running():
    from plugin.draw.pages import SlideshowStart, SlideshowStop

    pres = _FakePresentation()
    ctx = _slideshow_ctx(pres)
    with patch("plugin.draw.pages._has_active_window", return_value=False):
        refused = SlideshowStart().execute(ctx)
    assert refused["code"] == "NO_ACTIVE_WINDOW"
    assert pres.started is False
    with patch("plugin.draw.pages._has_active_window", return_value=True):
        started = SlideshowStart().execute(ctx)
    assert started["status"] == "ok" and started["running"] is True
    assert SlideshowStart().execute(ctx)["code"] == "ALREADY_RUNNING"
    stopped = SlideshowStop().execute(ctx)
    assert stopped["was_running"] is True and stopped["running"] is False
    assert SlideshowStop().execute(ctx)["was_running"] is False


class _FakeBackground:
    def __init__(self) -> None:
        self.props: dict[str, Any] = {}
        self.gradient = SimpleNamespace(ColorStops=(), Angle=0, Border=0, StepCount=0)
        self.hatch = SimpleNamespace(Color=0, Distance=0, Angle=0, Style="SINGLE")

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value

    def getPropertyValue(self, prop: str) -> Any:
        if prop == "FillGradient":
            return self.gradient
        if prop == "FillHatch":
            return self.hatch
        return self.props.get(prop)


class _FakeBgPage:
    def __init__(self) -> None:
        self.background: Any = None

    def getPropertyValue(self, prop: str) -> Any:
        return self.background if prop == "Background" else None

    def setPropertyValue(self, prop: str, value: Any) -> None:
        assert prop == "Background"
        self.background = value


def _bg_run(page: _FakeBgPage, created: list[_FakeBackground], **kwargs: Any) -> dict[str, Any]:
    from plugin.draw.pages import SetSlideBackground

    doc = MagicMock()
    doc.createInstance.side_effect = lambda _svc: created.append(_FakeBackground()) or created[-1]
    ctx = MagicMock()
    ctx.doc = doc
    ctx.active_page_index = 0
    bridge = MagicMock()
    bridge.resolve_page.return_value = (page, 0)
    bridge.get_pages.return_value.getCount.return_value = 1
    bridge.get_pages.return_value.getByIndex.return_value = page
    with (
        patch("plugin.draw.pages.DrawBridge", return_value=bridge),
        patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()),
        patch("plugin.draw.pages.uno.createUnoStruct", side_effect=lambda _name: SimpleNamespace(StopOffset=0.0, StopColor=SimpleNamespace(Red=0.0, Green=0.0, Blue=0.0), Red=0.0, Green=0.0, Blue=0.0)),
    ):
        return SetSlideBackground().execute(ctx, page=0, **kwargs)


def test_slide_background_solid_and_gradient():
    page = _FakeBgPage()
    created: list[_FakeBackground] = []
    out = _bg_run(page, created, style="solid", color="#336699")
    assert out["status"] == "ok", out
    bg = created[0]
    assert page.background is bg
    assert bg.props["FillColor"] == 0x336699

    created.clear()
    out = _bg_run(page, created, style="gradient", gradient_start_color="#FF0000", gradient_end_color="#0000FF", gradient_angle=45)
    assert out["status"] == "ok", out
    grad = created[0].gradient
    assert grad.Angle == 4500
    assert len(grad.ColorStops) == 2
    assert grad.ColorStops[0].StopColor.Red == 1.0
    assert grad.ColorStops[1].StopColor.Blue == 1.0


def test_slide_background_validation():
    page = _FakeBgPage()
    created: list[_FakeBackground] = []
    assert _bg_run(page, created, style="solid")["code"] == "INVALID_PARAM"
    assert _bg_run(page, created, style="gradient", gradient_start_color="#FF0000")["code"] == "INVALID_PARAM"
    assert _bg_run(page, created, style="bitmap")["code"] == "INVALID_PARAM"
    assert _bg_run(page, created, style="hatch", hatch_color="#00FF00", hatch_style="quad")["code"] == "INVALID_PARAM"
    assert _bg_run(page, created, style="sparkly")["code"] == "INVALID_PARAM"
    assert created == []


def test_slide_background_hatch_and_none():
    page = _FakeBgPage()
    created: list[_FakeBackground] = []
    out = _bg_run(page, created, style="hatch", hatch_color="#00FF00", hatch_distance=200, hatch_angle=90)
    assert out["status"] == "ok", out
    hatch = created[0].hatch
    assert hatch.Color == 0x00FF00 and hatch.Distance == 200 and hatch.Angle == 9000
    out = _bg_run(page, created, style="none")
    assert out["status"] == "ok", out
    assert page.background is created[-1]


class _FakeHandoutShape:
    def __init__(self, type_name: str = "com.sun.star.drawing.RectangleShape", name: str = "") -> None:
        self._type = type_name
        self._name = name
        self.String = ""
        self._pos = SimpleNamespace(X=1000, Y=2000)
        self._size = SimpleNamespace(Width=3000, Height=2000)

    def getShapeType(self) -> str:
        return self._type

    def getPropertyValue(self, prop: str) -> Any:
        if prop == "Name":
            return self._name
        raise KeyError(prop)

    def setPropertyValue(self, prop: str, value: Any) -> None:
        if prop == "Name":
            self._name = value

    def getPosition(self) -> Any:
        return self._pos

    def setPosition(self, point: Any) -> None:
        self._pos = point

    def getSize(self) -> Any:
        return self._size

    def setSize(self, size: Any) -> None:
        self._size = size


class _FakeHandoutPage:
    def __init__(self, shapes: list[_FakeHandoutShape]) -> None:
        self.shapes = list(shapes)
        self.props: dict[str, int] = {"Width": 21590, "Height": 27940, "BorderLeft": 0, "BorderRight": 0, "BorderTop": 0, "BorderBottom": 0}

    def getCount(self) -> int:
        return len(self.shapes)

    def getByIndex(self, index: int) -> _FakeHandoutShape:
        return self.shapes[index]

    def add(self, shape: _FakeHandoutShape) -> None:
        self.shapes.append(shape)

    def remove(self, shape: _FakeHandoutShape) -> None:
        self.shapes.remove(shape)

    def getPropertyValue(self, prop: str) -> Any:
        if prop == "Name":
            return "Default"
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value


def _handout_ctx(page: _FakeHandoutPage, created: list[_FakeHandoutShape]):
    doc = MagicMock()
    doc.getHandoutMasterPage.return_value = page
    doc.createInstance.side_effect = lambda _svc: created.append(_FakeHandoutShape(_svc)) or created[-1]
    ctx = MagicMock()
    ctx.doc = doc
    ctx.active_page_index = 0
    return ctx


def _handout_patches():
    return (patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()), patch("plugin.draw.pages.page_shape_names", return_value=[]))


def test_handout_master_get_describes_shapes():
    from plugin.draw.pages import HandoutMasterGet

    page = _FakeHandoutPage([_FakeHandoutShape("com.sun.star.presentation.HandoutShape"), _FakeHandoutShape("com.sun.star.presentation.HeaderShape")])
    ctx = _handout_ctx(page, [])
    box = {"landscape": False, "paper": {"width": 21590, "height": 27940}, "margins": {"left": 0, "right": 0, "top": 0, "bottom": 0}}
    with patch("plugin.draw.pages.page_box", return_value=box):
        out = HandoutMasterGet().execute(ctx)
    assert out["status"] == "ok" and out["name"] == "Default"
    assert out["shapes"][0]["type"] == "HandoutShape"
    assert out["shapes"][1]["type"] == "HeaderShape"
    assert out["paper"]["width"] == 21590


def test_handout_master_add_move_remove_shape():
    from plugin.draw.pages import HandoutMasterAddShape, HandoutMasterMoveShape, HandoutMasterRemoveShape

    page = _FakeHandoutPage([_FakeHandoutShape("com.sun.star.presentation.HeaderShape")])
    created: list[_FakeHandoutShape] = []
    ctx = _handout_ctx(page, created)
    patches = _handout_patches()
    for p in patches:
        p.start()
    try:
        added = HandoutMasterAddShape().execute(ctx, kind="rectangle", x=1000, y=2000, width=3000, height=2000, name="Box", text="Hi")
        assert added["status"] == "ok", added
        assert added["index"] == 1 and added["shape"]["name"] == "Box"
        assert created[0].String == "Hi"
        moved = HandoutMasterMoveShape().execute(ctx, index=1, x=1500, width=4000)
        assert moved["shape"]["position"] == [1500, 2000]
        assert moved["shape"]["size"] == [4000, 2000]
        assert HandoutMasterMoveShape().execute(ctx, index=9, x=0)["code"] == "INVALID_PARAM"
        removed = HandoutMasterRemoveShape().execute(ctx, index=1)
        assert removed["status"] == "ok" and removed["shape_count"] == 1
    finally:
        for p in patches:
            p.stop()


def test_handout_master_set_setup_validation():
    from plugin.draw.pages import HandoutMasterSetSetup

    page = _FakeHandoutPage([])
    ctx = _handout_ctx(page, [])
    box = {"landscape": False, "paper": {"width": 21590, "height": 27940}, "margins": {"left": 0, "right": 0, "top": 0, "bottom": 0}}
    ctx2 = ctx
    with patch("plugin.draw.pages.page_box", return_value=box), patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()):
        assert HandoutMasterSetSetup().execute(ctx2)["code"] == "INVALID_PARAM"
        assert HandoutMasterSetSetup().execute(ctx2, width=0)["code"] == "INVALID_PARAM"
        assert HandoutMasterSetSetup().execute(ctx2, border_left=21590)["code"] == "INVALID_PARAM"
        out = HandoutMasterSetSetup().execute(ctx2, width=21000, border_top=1000)
    assert out["status"] == "ok", out
    assert page.props["Width"] == 21000 and page.props["BorderTop"] == 1000


class _FakeVisiblePage:
    def __init__(self) -> None:
        self.Name = "Agenda"
        self.props: dict[str, Any] = {"Visible": True}

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value


def test_slide_set_visible_hides_and_shows():
    from plugin.draw.pages import SetSlideVisible

    page = _FakeVisiblePage()
    ctx = _ctx()
    ctx.active_page_index = 0
    bridge = MagicMock()
    bridge.resolve_page.return_value = (page, 0)
    with patch("plugin.draw.pages.DrawBridge", return_value=bridge), patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()):
        hidden = SetSlideVisible().execute(ctx, page=0, visible=False)
        shown = SetSlideVisible().execute(ctx, page=0, visible=True)
    assert hidden["status"] == "ok" and hidden["visible"] is False
    assert shown["visible"] is True
    assert page.props["Visible"] is True


def test_slide_set_visible_surfaces_unknown_property():
    from plugin.draw.pages import SetSlideVisible

    class _DrawPage:
        Name = "P1"

        def setPropertyValue(self, prop: str, value: Any) -> None:
            raise RuntimeError("UnknownProperty Visible")

        def getPropertyValue(self, prop: str) -> Any:
            raise RuntimeError("UnknownProperty Visible")

    ctx = _ctx()
    ctx.active_page_index = 0
    bridge = MagicMock()
    bridge.resolve_page.return_value = (_DrawPage(), 0)
    with patch("plugin.draw.pages.DrawBridge", return_value=bridge), patch("plugin.draw.pages.WriterCompoundUndo", lambda _doc, _title: __import__("contextlib").nullcontext()):
        out = SetSlideVisible().execute(ctx, page=0, visible=False)
    assert out["status"] == "error"
    assert "Could not set the slide visibility" in out["message"]
