# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Basic tests for the LanceDB side-by-side backend (plugin.embeddings.venv.embeddings_lancedb)."""

from __future__ import annotations

import pytest

from plugin.embeddings.venv import embeddings_lancedb as ld


def test_stable_doc_id_shape():
    """_stable_doc_id produces a non-empty str for a typical row dict."""
    row = {"doc_url": "file:///tmp/Writing/foo.odt", "para_index": 3, "char_start": 10, "char_end": 42, "content_hash": "deadbeef12345678", "text": "hello world", "file_mtime": 1710000000.0}
    doc_id = ld._stable_doc_id(row)
    assert isinstance(doc_id, str) and len(doc_id) > 0
    assert "foo.odt" in doc_id or "deadbeef" in doc_id


def test_hit_shape_helper_does_not_crash_on_minimal_dict():
    """_shape_hit must tolerate a minimal dictionary representing a LanceDB search result."""
    doc = {"doc_url": "file:///tmp/x.odt", "body": "snippet here", "para_index": 2, "content_hash": "abc123hash", "_score": 0.91}
    h = ld._shape_hit(doc)
    assert h["doc_url"] == "file:///tmp/x.odt"
    assert "snippet" in h["snippet"]
    assert h["para_index"] == 2
    assert abs(h["score"] - 0.91) < 1e-6


def test_hit_shape_helper_with_distance():
    """_shape_hit must tolerate _distance and convert it to score."""
    doc = {"doc_url": "file:///tmp/x.odt", "body": "snippet here", "para_index": 2, "content_hash": "abc123hash", "_distance": 0.25}
    h = ld._shape_hit(doc)
    assert h["doc_url"] == "file:///tmp/x.odt"
    assert abs(h["score"] - 0.75) < 1e-6


@pytest.mark.skipif(not ld.HAS_LANCEDB, reason="lancedb not installed")
def test_maintain_lancedb_incremental_does_not_clear(tmp_path):
    from plugin.embeddings.venv.embeddings_lancedb import maintain_folder_lancedb
    import json

    listing_root = str(tmp_path)
    meta_dir = tmp_path / "writeragent_embeddings"
    meta_dir.mkdir()
    meta_path = meta_dir / "corpus_meta.json"

    with open(meta_path, "w") as m:
        json.dump({"schema_version": "v3", "chunk_count": 10, "embedding_model": "test-model"}, m)

    out = maintain_folder_lancedb(listing_root, "test-model", mode="incremental")
    assert out["indexed_paragraphs"] == 0
    assert out["mode"] == "incremental"
    assert out["row_count"] == 10
    assert out["indexed_paragraphs"] == 0


def test_maintain_lancedb_cold_proceeds(tmp_path):
    from plugin.embeddings.venv.embeddings_lancedb import maintain_folder_lancedb

    listing_root = str(tmp_path)
    try:
        out = maintain_folder_lancedb(listing_root, "test-model", mode="cold")
        assert out["mode"] in ["cold", "lancedb"]
    except Exception as e:
        assert "LanceDB backend selected but the 'lancedb' package is not importable" in str(e)


from unittest.mock import Mock, patch


@pytest.mark.skipif(not ld.HAS_LANCEDB, reason="lancedb package not installed in this test python")
def test_lancedb_ingest_bad_dimension_no_overwrite():
    """LanceDB dimension mismatch shouldn't overwrite the whole table on open_table exception."""
    db_mock = Mock()
    # Mock open_table to raise an Exception (like corrupted or missing)
    db_mock.open_table.side_effect = Exception("test exception")

    with patch("plugin.embeddings.venv.embeddings_lancedb.lancedb.connect", return_value=db_mock):
        # Run _get_or_create_table, catching the db creation
        ld._get_or_create_table("dummy_path", 384)

    # Assert create_table was called, but NOT with mode="overwrite"
    db_mock.create_table.assert_called_once()
    kwargs = db_mock.create_table.call_args.kwargs
    assert "mode" not in kwargs or kwargs.get("mode") != "overwrite"


@pytest.mark.skipif(not ld.HAS_LANCEDB, reason="lancedb package not installed in this test python")
def test_lancedb_dimension_read_list_size_typeerror():
    """LanceDB dimension matching should handle TypeError safely and not overwrite table."""
    db_mock = Mock()
    tbl_mock = Mock()
    db_mock.open_table.return_value = tbl_mock

    schema_mock = Mock()
    field_mock = Mock()

    # Using PropertyMock to raise a TypeError when list_size is accessed
    class CustomTypeMock(Mock):
        @property
        def list_size(self):
            raise TypeError("dim error")

    type_mock = CustomTypeMock()

    field_mock.type = type_mock
    schema_mock.field.return_value = field_mock
    tbl_mock.schema = schema_mock

    with patch("plugin.embeddings.venv.embeddings_lancedb.lancedb.connect", return_value=db_mock):
        res = ld._get_or_create_table("dummy_path", 384)

    # Should just return the table and catch the TypeError, NOT recreate table with overwrite
    assert res == tbl_mock
    # create_table should NOT have been called
    db_mock.create_table.assert_not_called()


@pytest.mark.skipif(not ld.HAS_LANCEDB, reason="lancedb package not installed in this test python")
def test_lancedb_dimension_read_list_size():
    """LanceDB dimension matching should read from schema field type.list_size, not value_type."""
    db_mock = Mock()
    tbl_mock = Mock()
    db_mock.open_table.return_value = tbl_mock

    schema_mock = Mock()
    field_mock = Mock()
    type_mock = Mock()

    # Mock list_size = 384
    type_mock.list_size = 384
    field_mock.type = type_mock
    schema_mock.field.return_value = field_mock
    tbl_mock.schema = schema_mock

    with patch("plugin.embeddings.venv.embeddings_lancedb.lancedb.connect", return_value=db_mock):
        res = ld._get_or_create_table("dummy_path", 384)

    # Should just return the table if dimensions match
    assert res == tbl_mock
    # create_table should not be called
    db_mock.create_table.assert_not_called()


def _run_maintain_with_fake_purge(tmp_path, monkeypatch, delete_side_effect=None):
    """Run maintain on an empty folder with one stale indexed URL; return index removals."""
    import json
    from unittest.mock import MagicMock

    import plugin.embeddings.venv.embeddings_sqlite as sqlite_mod

    meta_dir = tmp_path / "writeragent_embeddings"
    meta_dir.mkdir()
    (meta_dir / "corpus_meta.json").write_text(json.dumps({"schema_version": "v3", "chunk_count": 1, "embedding_model": "m"}))

    fake_tbl = MagicMock()
    if delete_side_effect is not None:
        fake_tbl.delete.side_effect = delete_side_effect
    removed: list[str] = []
    fake_conn = MagicMock()

    monkeypatch.setattr(ld, "HAS_LANCEDB", True)
    monkeypatch.setattr(ld, "lancedb", MagicMock())
    monkeypatch.setattr(ld, "_open_for_search", lambda path: fake_tbl)
    monkeypatch.setattr(sqlite_mod, "connect_corpus_db", lambda path: fake_conn)
    monkeypatch.setattr(sqlite_mod, "ensure_schema", lambda conn, **kwargs: None)
    monkeypatch.setattr(sqlite_mod, "get_all_indexed_urls_in_db", lambda conn: ["file:///stale.odt"])
    monkeypatch.setattr(sqlite_mod, "remove_file_from_index_in_db", lambda conn, url: removed.append(url))

    ld.maintain_folder_lancedb(str(tmp_path), "m", mode="cold")
    return removed, fake_tbl


def test_stale_purge_keeps_index_row_when_delete_fails(tmp_path, monkeypatch, caplog):
    """A failed vector-row delete must not mark the SQLite index row purged."""
    import logging

    with caplog.at_level(logging.WARNING, logger=ld.__name__):
        removed, _tbl = _run_maintain_with_fake_purge(tmp_path, monkeypatch, delete_side_effect=RuntimeError("delete failed"))
    assert removed == []
    assert "stale delete failed for file:///stale.odt" in caplog.text


def test_stale_purge_removes_index_row_after_delete_succeeds(tmp_path, monkeypatch):
    removed, fake_tbl = _run_maintain_with_fake_purge(tmp_path, monkeypatch)
    assert removed == ["file:///stale.odt"]
    fake_tbl.delete.assert_called_once_with("doc_url = 'file:///stale.odt'")


def test_ingest_logs_upsert_and_fallback_delete_failures(tmp_path, monkeypatch, caplog):
    """Upsert/fallback-delete failures are logged before the fallback add runs."""
    import logging
    from unittest.mock import MagicMock

    fake_tbl = MagicMock()
    fake_tbl.upsert.side_effect = RuntimeError("upsert boom")
    fake_tbl.delete.side_effect = RuntimeError("delete boom")
    monkeypatch.setattr(ld, "_get_or_create_table", lambda path, dim: fake_tbl)

    rows = [{"doc_url": "file:///x.odt", "para_index": 0, "content_hash": "h", "text": "body", "file_mtime": 1.0}]
    with caplog.at_level(logging.WARNING, logger=ld.__name__):
        ld.lancedb_ingest_rows("db", str(tmp_path / "corpus_meta.json"), "m", rows, build_fts=False, build_vectors=False)

    assert "lancedb upsert failed" in caplog.text
    assert "upsert boom" in caplog.text
    assert "lancedb fallback delete failed" in caplog.text
    assert "delete boom" in caplog.text
    fake_tbl.add.assert_called_once()


def test_lancedb_delete_keys_logs_delete_failure(monkeypatch, caplog):
    """A failed vector-row delete is logged instead of silently returning 0."""
    import logging
    from unittest.mock import MagicMock

    fake_tbl = MagicMock()
    fake_tbl.delete.side_effect = RuntimeError("delete boom")
    monkeypatch.setattr(ld, "HAS_LANCEDB", True)
    monkeypatch.setattr(ld, "_open_for_search", lambda _path: fake_tbl)

    with caplog.at_level(logging.WARNING, logger=ld.__name__):
        deleted = ld.lancedb_delete_keys("db", [{"doc_url": "file:///x.odt", "para_index": 0, "content_hash": "h"}])

    assert deleted == 0
    assert "lancedb delete failed for 1 key(s)" in caplog.text
    assert "delete boom" in caplog.text


def test_maintain_logs_dim_probe_refresh_delete_and_final_count(tmp_path, monkeypatch, caplog):
    """Maintain logs probe, per-file refresh, and final-count failures before falling back."""
    import json
    import logging
    from unittest.mock import MagicMock

    import plugin.embeddings.embeddings_fs as fs
    import plugin.embeddings.venv.embeddings_sqlite as sqlite_mod

    meta_dir = tmp_path / "writeragent_embeddings"
    meta_dir.mkdir()
    (meta_dir / "corpus_meta.json").write_text(json.dumps({"schema_version": "v3", "chunk_count": 0, "embedding_model": "m"}))

    entry = fs.WriterFileEntry(path=str(tmp_path / "x.odt"), url="file:///x.odt", modified=1.0, name="x.odt")
    chunk = fs.ParagraphChunk(doc_url=entry.url, para_index=0, char_start=0, char_end=4, text="body", content_hash="h", file_mtime=1.0)
    calls = {"n": 0}

    def chunks_from_path(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("probe boom")
        return 1, [chunk]

    monkeypatch.setattr(fs, "guess_indexable_paths", lambda _root: [entry])
    monkeypatch.setattr(fs, "indexable_chunks_from_path", chunks_from_path)

    fake_tbl = MagicMock()
    fake_tbl.search.return_value.where.return_value.limit.return_value.to_list.return_value = []
    fake_tbl.delete.side_effect = RuntimeError("refresh delete boom")
    fake_tbl.__len__.side_effect = RuntimeError("count boom")
    monkeypatch.setattr(ld, "HAS_LANCEDB", True)
    monkeypatch.setattr(ld, "lancedb", MagicMock())
    monkeypatch.setattr(ld, "_open_for_search", lambda _path: fake_tbl)
    monkeypatch.setattr(ld, "lancedb_ingest_rows", lambda *_args, **_kwargs: {"upserted": 1})

    fake_conn = MagicMock()
    monkeypatch.setattr(sqlite_mod, "connect_corpus_db", lambda _path: fake_conn)
    monkeypatch.setattr(sqlite_mod, "ensure_schema", lambda _conn, **_kwargs: None)
    monkeypatch.setattr(sqlite_mod, "get_all_indexed_urls_in_db", lambda _conn: [])
    monkeypatch.setattr(sqlite_mod, "remove_file_from_index_in_db", lambda _conn, _url: None)

    with caplog.at_level(logging.WARNING, logger=ld.__name__):
        out = ld.maintain_folder_lancedb(str(tmp_path), "m", mode="cold")

    assert out["mode"] == "lancedb"
    assert "lancedb dimension probe failed" in caplog.text
    assert "probe boom" in caplog.text
    assert "lancedb refresh delete failed for file:///x.odt" in caplog.text
    assert "refresh delete boom" in caplog.text
    assert "lancedb final count failed, publishing indexed count" in caplog.text
    assert "count boom" in caplog.text
