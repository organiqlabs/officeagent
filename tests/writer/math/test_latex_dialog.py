# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later

from typing import Any
from unittest.mock import MagicMock, patch


from plugin.scripting.editor_ipc import target_from_load, target_identity_key
from plugin.writer.math.latex_dialog import insert_latex_math_dialog, show_latex_input_dialog  # noqa: E402


class _EmptyMessageError(Exception):
    Message = ""

    def __str__(self) -> str:
        return ""


def test_show_latex_input_dialog_failure_disposes_and_reports() -> None:
    dlg = MagicMock()
    dlg.getControl.side_effect = RuntimeError("boom")
    with patch("plugin.writer.math.latex_dialog.load_writeragent_dialog", return_value=dlg), patch("plugin.writer.math.latex_dialog.msgbox") as mock_msgbox:
        res = show_latex_input_dialog(object())
    assert res is None
    dlg.dispose.assert_called_once()
    mock_msgbox.assert_called_once()


class _FakeEdit:
    def __init__(self, text=""):
        self._text = text
        self.cursor = len(text)
        self.focused = 0

    def getText(self):
        return self._text

    def setText(self, text):
        self._text = text

    def getCursorPosition(self):
        return self.cursor

    def setCursorPosition(self, pos):
        self.cursor = pos

    def setFocus(self):
        self.focused += 1

    def getModel(self):
        return MagicMock()


class _FakeListBox:
    def __init__(self):
        self.items: list[str] = []
        self.listener = None
        self.selected = -1

    def addItem(self, item, _pos):
        self.items.append(item)

    def addItemListener(self, listener):
        self.listener = listener

    def getSelectedItemPos(self):
        return self.selected


def test_show_latex_input_dialog_history_and_symbol_picks():
    edit = _FakeEdit("x+")
    history_list = _FakeListBox()
    symbol_list = _FakeListBox()
    insert_listener: dict[str, Any] = {}

    def _button(name):
        btn = MagicMock()

        def _add(listener):
            insert_listener[name] = listener

        btn.addActionListener.side_effect = _add
        return btn

    display_check = MagicMock()
    display_check.getModel.return_value.State = 0
    display_check.getState.return_value = 0
    controls = {
        "LatexEdit": edit,
        "DisplayBlockCheck": display_check,
        "HistoryList": history_list,
        "SymbolList": symbol_list,
        "BtnInsert": _button("insert"),
        "BtnCancel": _button("cancel"),
    }
    dlg = MagicMock()
    dlg.getControl.side_effect = lambda name: controls[name]

    def _execute():
        history_list.selected = 1
        history_list.listener.on_item_state_changed(None)
        assert edit.getText() == "previous latex"
        edit.setText("y+")
        edit.cursor = 2
        symbol_list.selected = 0  # alpha
        symbol_list.listener.on_item_state_changed(None)
        assert edit.getText() == r"y+\alpha"
        insert_listener["insert"].actionPerformed(None)

    dlg.execute.side_effect = _execute
    with patch("plugin.writer.math.latex_dialog.load_writeragent_dialog", return_value=dlg):
        res = show_latex_input_dialog(object(), history=["oldest", "previous latex"])
    assert history_list.items == ["oldest", "previous latex"]
    assert symbol_list.items and symbol_list.items[0].startswith("α")
    assert res == (r"y+\alpha", False)


def test_show_latex_input_dialog_missing_dialog_reports() -> None:
    with patch("plugin.writer.math.latex_dialog.load_writeragent_dialog", return_value=None), patch("plugin.writer.math.latex_dialog.msgbox") as mock_msgbox:
        res = show_latex_input_dialog(object())
    assert res is None
    mock_msgbox.assert_called_once()


def test_selection_latex_prefill_unreadable_formula_reports() -> None:
    from plugin.writer.math.latex_dialog import _selection_latex_prefill

    embed = MagicMock()
    embed.getEmbeddedObject.side_effect = RuntimeError("gone")
    embed.Formula = ""
    doc = MagicMock()
    ctx = MagicMock()

    with patch("plugin.writer.math.math_mml_export.selected_math_embeds", return_value=[embed]), patch("plugin.writer.math.math_mml_export.resolve_math_embed_name", return_value="Object1"), patch("plugin.writer.math.latex_dialog.msgbox") as mock_msgbox:
        res = _selection_latex_prefill(ctx, doc, "last_latex_value")

    assert isinstance(res, tuple)
    name, latex = res
    assert name == "Object1"
    assert latex == ""
    mock_msgbox.assert_called_once()


def test_apply_latex_replace_failure_reports_exception_type() -> None:
    from plugin.writer.math.latex_dialog import _apply_latex_to_writer
    from plugin.writer.math.math_mml_convert import MathConversionResult

    with (
        patch("plugin.writer.math.latex_dialog.convert_latex_to_starmath", return_value=MathConversionResult(True, "x", None)),
        patch("plugin.writer.math.math_mml_export.lookup_math_embed", return_value=object()),
        patch("plugin.writer.math.latex_dialog.replace_writer_math_formula", side_effect=_EmptyMessageError()),
    ):
        ok, message = _apply_latex_to_writer(object(), MagicMock(), "x", False, "Object1")

    assert ok is False
    assert message == "_EmptyMessageError"


def test_apply_latex_records_history_lru_on_insert() -> None:
    from plugin.writer.math.latex_dialog import _apply_latex_to_writer
    from plugin.writer.math.math_mml_convert import MathConversionResult

    saved = {}
    with (
        patch("plugin.writer.math.latex_dialog.convert_latex_to_starmath", return_value=MathConversionResult(True, "x", None)),
        patch("plugin.writer.math.latex_dialog.run_writer_mutation_with_optional_review"),
        patch("plugin.writer.math.latex_dialog.get_config", return_value=["previous"]),
        patch("plugin.writer.math.latex_dialog.save", side_effect=lambda patch_: saved.update(patch_)),
    ):
        ok, _msg = _apply_latex_to_writer(object(), MagicMock(), "x+1", False, None)
    assert ok
    assert saved["latex_history"] == ["x+1", "previous"]
    assert saved["last_latex_input"] == "x+1"


def test_apply_latex_history_no_write_when_already_head() -> None:
    from plugin.writer.math.latex_dialog import _apply_latex_to_writer
    from plugin.writer.math.math_mml_convert import MathConversionResult

    saved = {}
    with (
        patch("plugin.writer.math.latex_dialog.convert_latex_to_starmath", return_value=MathConversionResult(True, "x", None)),
        patch("plugin.writer.math.latex_dialog.run_writer_mutation_with_optional_review"),
        patch("plugin.writer.math.latex_dialog.get_config", return_value=["x+1", "previous"]),
        patch("plugin.writer.math.latex_dialog.save", side_effect=lambda patch_: saved.update(patch_)),
    ):
        ok, _msg = _apply_latex_to_writer(object(), MagicMock(), "x+1", False, None)
    assert ok
    assert "latex_history" not in saved
    assert saved["last_latex_input"] == "x+1"


def test_apply_latex_insert_undo_unavailable_returns_user_message() -> None:
    from plugin.doc.compound_undo import undo_unavailable_error
    from plugin.writer.math.latex_dialog import _apply_latex_to_writer
    from plugin.writer.math.math_mml_convert import MathConversionResult

    with patch("plugin.writer.math.latex_dialog.convert_latex_to_starmath", return_value=MathConversionResult(True, "x", None)), patch("plugin.writer.math.latex_dialog.run_writer_mutation_with_optional_review", side_effect=undo_unavailable_error("this edit")):
        ok, message = _apply_latex_to_writer(object(), MagicMock(), "x", False, None)

    assert ok is False
    assert "not recording undo" in message
    assert "Tell the user" not in message
    assert "Do not repeat the call" not in message


def test_same_formula_name_in_two_documents_gets_different_target_keys() -> None:
    base = "plugin.writer.math.latex_dialog."
    keys = []
    for uid in ("1", "2", "1"):
        doc = MagicMock(RuntimeUID=uid)
        with (
            patch(base + "get_active_document", return_value=doc),
            patch(base + "is_writer", return_value=True),
            patch(base + "get_config", return_value=""),
            patch(base + "_selection_latex_prefill", return_value=("Object1", "x")),
            patch(base + "monaco_editor_available", return_value=("/bin/python", True)),
            patch(base + "launch_monaco_editor") as launch,
        ):
            insert_latex_math_dialog(MagicMock())
        keys.append(target_identity_key("latex", target_from_load(launch.call_args.kwargs["load_message"])))
    assert keys[0] != keys[1]
    assert keys[0] == keys[2]
