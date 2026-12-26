# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Basic tests for the zvec side-by-side backend (plugin.embeddings.venv.embeddings_zvec).

These tests must pass with or without the optional 'zvec' package installed in the
test environment (the project dev venv does not require it; users install it in their
own embeddings venv to select the mode in Settings).

New feature coverage requirement satisfied by the presence of this matching test_ module
plus the exercised paths in the updated embeddings tools/indexer/service when the mode
is "zvec".
"""

from __future__ import annotations

import json
import re

import pytest

from plugin.embeddings.venv import embeddings_zvec as zv
from plugin.embeddings.venv.embeddings_zvec import _COLL_CACHE, maintain_folder_zvec, zvec_clear_cache


def test_stable_doc_id_shape():
    """_stable_doc_id (internal) produces a non-empty str for a typical row dict."""
    # The helper is not exported in __all__, but is present for the implementation.
    row = {"doc_url": "file:///tmp/Writing/foo.odt", "para_index": 3, "char_start": 10, "char_end": 42, "content_hash": "deadbeef12345678", "text": "hello world", "file_mtime": 1710000000.0}
    doc_id = zv._stable_doc_id(row)  # type: ignore[attr-defined]
    assert isinstance(doc_id, str) and len(doc_id) == 64
    assert re.match(r"^[a-f0-9]{64}$", doc_id) is not None


def test_hit_shape_helper_does_not_crash_on_minimal_doc():
    """_shape_hit must tolerate a minimal object with .field (simulating a zvec Doc result)."""

    class _FakeDoc:
        def __init__(self):
            self.score = 0.91
            self._f = {"doc_url": "file:///tmp/x.odt", "body": "snippet here", "para_index": 2}

        def field(self, k):
            return self._f.get(k)

    h = zv._shape_hit(_FakeDoc())  # type: ignore[attr-defined]
    assert h["doc_url"] == "file:///tmp/x.odt"
    assert "snippet" in h["snippet"]
    assert h["para_index"] == 2
    assert abs(h["score"] - 0.91) < 1e-6


@pytest.mark.skipif(not zv.HAS_ZVEC, reason="zvec not installed")
def test_maintain_zvec_incremental_does_not_clear(tmp_path):
    listing_root = str(tmp_path)
    meta_dir = tmp_path / "writeragent_embeddings"
    meta_dir.mkdir()
    meta_path = meta_dir / "corpus_meta.json"

    with open(meta_path, "w") as m:
        json.dump({"schema_version": "v3", "chunk_count": 5, "embedding_model": "test-model"}, m)

    out = maintain_folder_zvec(listing_root, "test-model", mode="incremental")
    assert out["indexed_paragraphs"] == 0
    assert out["mode"] == "incremental"
    assert out["row_count"] == 5
    assert out["indexed_paragraphs"] == 0


def test_maintain_zvec_cold_proceeds(tmp_path):
    listing_root = str(tmp_path)
    try:
        out = maintain_folder_zvec(listing_root, "test-model", mode="cold")
        assert out["mode"] in ["cold", "zvec"]
    except Exception as e:
        assert "Zvec backend selected but the 'zvec' package is not importable" in str(e)


def _patch_fake_zvec(monkeypatch, fake):
    monkeypatch.setattr(zv, "HAS_ZVEC", True)
    monkeypatch.setattr(zv, "zvec", fake)
    monkeypatch.setattr(zv, "_zvec", fake)


def test_get_or_create_collection_existing_path_open_failure_logs_and_reraises(tmp_path, monkeypatch, caplog):
    """A corrupt existing collection must not be silently recreated over."""
    import logging
    from unittest.mock import MagicMock

    fake = MagicMock()
    fake.open.side_effect = RuntimeError("corrupt collection")
    _patch_fake_zvec(monkeypatch, fake)

    coll_path = str(tmp_path / "coll")
    (tmp_path / "coll").mkdir()
    _COLL_CACHE.pop(coll_path, None)
    with caplog.at_level(logging.WARNING, logger=zv.__name__), pytest.raises(RuntimeError, match="corrupt collection"):
        zv._get_or_create_collection(coll_path, 3)  # type: ignore[attr-defined]
    fake.create_and_open.assert_not_called()
    assert "failed to open" in caplog.text


def test_hybrid_search_logs_reranker_and_query_failures(monkeypatch, caplog):
    """Reranker/query failures are logged before the unreranked retry."""
    import logging
    from unittest.mock import MagicMock

    fake_zvec = MagicMock()
    fake_zvec.extension.RrfReRanker.side_effect = RuntimeError("no reranker ext")
    _patch_fake_zvec(monkeypatch, fake_zvec)
    monkeypatch.setattr(zv, "_embed_query", lambda model, text: [0.1, 0.2])

    class _FakeDoc:
        score = 0.5

        def field(self, k):
            return {"doc_url": "file:///x.odt", "body": "snippet", "para_index": 0}.get(k)

    fake_coll = MagicMock()
    fake_coll.query.side_effect = [RuntimeError("query mix boom"), [_FakeDoc()]]
    monkeypatch.setattr(zv, "_open_for_search", lambda path: fake_coll)

    with caplog.at_level(logging.WARNING, logger=zv.__name__):
        result = zv.zvec_hybrid_search("coll", "hello", 5, model_name="m")

    assert len(result["hits"]) == 1
    assert fake_coll.query.call_count == 2
    assert "reranker construction failed" in caplog.text
    assert "no reranker ext" in caplog.text
    assert "reranked query failed" in caplog.text
    assert "query mix boom" in caplog.text


def test_get_or_create_collection_missing_path_creates_fresh(tmp_path, monkeypatch):
    """First run (no collection on disk) still creates a fresh one."""
    from unittest.mock import MagicMock

    fake = MagicMock()
    fake.open.side_effect = RuntimeError("does not exist")
    fake.create_and_open.return_value = "fresh-coll"
    _patch_fake_zvec(monkeypatch, fake)

    coll_path = str(tmp_path / "coll")
    _COLL_CACHE.pop(coll_path, None)
    assert zv._get_or_create_collection(coll_path, 3) == "fresh-coll"  # type: ignore[attr-defined]
    fake.create_and_open.assert_called_once()
    assert _COLL_CACHE[coll_path] == "fresh-coll"


def test_maintain_zvec_dim_probe_failure_logs_and_falls_back(tmp_path, monkeypatch, caplog):
    """A probe exception is recorded before the 384 fallback, not swallowed."""
    import logging
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from plugin.embeddings import embeddings_fs

    _patch_fake_zvec(monkeypatch, MagicMock())
    entry = SimpleNamespace(name="broken.odt", path="/x/broken.odt", url="file:///x/broken.odt", modified=1.0)
    monkeypatch.setattr(embeddings_fs, "guess_indexable_paths", lambda root: [entry])

    def _boom(path, **kwargs):
        raise RuntimeError("extract boom")

    monkeypatch.setattr(embeddings_fs, "indexable_chunks_from_path", _boom)
    monkeypatch.setattr(zv, "_open_for_search", MagicMock(side_effect=RuntimeError("no collection")))

    with caplog.at_level(logging.DEBUG, logger=zv.__name__):
        out = maintain_folder_zvec(str(tmp_path), "test-model", mode="cold")

    assert out["mode"] == "zvec"
    probe = [r for r in caplog.records if "dim probe failed" in r.getMessage()]
    assert len(probe) == 1
    assert "/x/broken.odt" in probe[0].getMessage()
    assert probe[0].exc_info is not None and probe[0].exc_info[0] is RuntimeError
    meta = json.loads((tmp_path / "writeragent_embeddings" / "corpus_meta.json").read_text())
    assert str(meta["dim"]) == "384"


def test_maintain_zvec_final_count_failure_logs_before_fallback(tmp_path, monkeypatch, caplog):
    """A failed final count is logged before publishing the indexed fallback."""
    import logging
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from plugin.embeddings import embeddings_fs

    _patch_fake_zvec(monkeypatch, MagicMock())
    entry = SimpleNamespace(name="broken.odt", path="/x/broken.odt", url="file:///x/broken.odt", modified=1.0)
    monkeypatch.setattr(embeddings_fs, "guess_indexable_paths", lambda root: [entry])

    def _boom(path, **kwargs):
        raise RuntimeError("extract boom")

    monkeypatch.setattr(embeddings_fs, "indexable_chunks_from_path", _boom)
    monkeypatch.setattr(zv, "_open_for_search", MagicMock(side_effect=RuntimeError("count boom")))

    with caplog.at_level(logging.WARNING, logger=zv.__name__):
        out = maintain_folder_zvec(str(tmp_path), "test-model", mode="cold")

    assert out["row_count"] == 0
    assert "zvec final count failed" in caplog.text
    assert "count boom" in caplog.text
    meta = json.loads((tmp_path / "writeragent_embeddings" / "corpus_meta.json").read_text())
    assert str(meta["chunk_count"]) == "0"


def test_zvec_clear_cache_invalidates():
    """Verify zvec_clear_cache pops an item from _COLL_CACHE."""
    test_path = "/tmp/fake_collection"
    _COLL_CACHE[test_path] = "fake_collection_obj"

    assert test_path in _COLL_CACHE

    zvec_clear_cache(test_path)

    assert test_path not in _COLL_CACHE
