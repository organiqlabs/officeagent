# WriterAgent - tests for plugin.writer.autocorrect pure helpers and tool guard.
from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from plugin.writer.autocorrect import (
    AutocorrectApply,
    correct_word_span,
    load_autocorrect_replacements,
    parse_autocorrect_dat,
)


def _dat_bytes(blocks: list[tuple[str, str]]) -> bytes:
    entries = "".join(
        f'<block-list:block block-list:abbreviated-name="{abbr}" block-list:name="{name}"/>'
        for abbr, name in blocks
    )
    xml = f'<block-list:block-list xmlns:block-list="http://openoffice.org/2001/block-list">{entries}</block-list:block-list>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("DocumentList.xml", xml)
    return buf.getvalue()


def test_parse_dat_reads_pairs_and_skips_regex_entries():
    pairs = parse_autocorrect_dat(_dat_bytes([("teh", "the"), ("(C)", "©"), (".*->.*", "→"), ("two words", "phrase"), ("abotu", "about")]))
    assert pairs == {"teh": "the", "abotu": "about"}


def test_parse_dat_garbage_returns_empty():
    assert parse_autocorrect_dat(b"not a zip") == {}


def test_correct_word_span_whole_word_and_case():
    pairs = {"teh": "the"}
    assert correct_word_span("teh cat", pairs, 0, 7) == ("the cat", 1)
    assert correct_word_span("Teh cat", pairs, 0, 7) == ("The cat", 1)
    assert correct_word_span("TEH cat", pairs, 0, 7) == ("THE cat", 1)
    assert correct_word_span("tehs cat", pairs, 0, 8) == ("tehs cat", 0)


def test_correct_word_span_only_matches_inside_span():
    pairs = {"teh": "the"}
    text = "teh teh teh"
    assert correct_word_span(text, pairs, 4, 7) == ("teh the teh", 1)
    # A match straddling the span edge is left alone.
    assert correct_word_span(text, pairs, 5, 11) == ("teh teh the", 1)


def test_load_replacements_user_dir_overrides_and_locale_wins(tmp_path: Any):
    share = tmp_path / "share"
    user = tmp_path / "user"
    share.mkdir()
    user.mkdir()
    (share / "acor_en-US.dat").write_bytes(_dat_bytes([("teh", "the"), ("abotu", "about")]))
    (share / "acor_fr-FR.dat").write_bytes(_dat_bytes([("bonjourr", "bonjour")]))
    (user / "acor_en-US.dat").write_bytes(_dat_bytes([("teh", "THE-USER")]))
    pairs = load_autocorrect_replacements([str(share), str(user)], "en-US")
    assert pairs["teh"] == "THE-USER"
    assert pairs["abotu"] == "about"
    assert "bonjourr" not in pairs
    french = load_autocorrect_replacements([str(share)], "fr-FR")
    assert french == {"bonjourr": "bonjour"}


def test_tool_without_selection_errors():
    doc = MagicMock()
    ctx = SimpleNamespace(doc=doc, ctx=MagicMock(), selection_pin=None)
    with patch("plugin.writer.autocorrect.selection_cursor_snapshot", return_value=None):
        result = AutocorrectApply().execute(ctx)  # type: ignore[arg-type]
    assert result["status"] == "error"
    assert result["code"] == "NO_SELECTION"
