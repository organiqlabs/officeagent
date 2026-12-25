# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO shard packing by recorded suite durations (shared by PR CI and local runs)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


# PR CI and local parallel UNO runs share this worker count and duration table.
# Every file listed in ``uno_shard_durations.json`` is packed by longest-
# processing-time, ties by path, so full-suite shard assignments depend only on
# that file: adding or deleting a test file never moves the others. A file the
# JSON does not list gets the median recorded duration and joins the lightest
# shard. The ``shard`` matrix of ``test-uno-shard`` in
# ``.github/workflows/pr-ci.yml`` must list 1 .. UNO_SHARD_COUNT. Three workers
# matches CI and fits memory under uno-probe's 4G MemoryMax per worker.
UNO_SHARD_COUNT = 3
_UNO_SHARD_DURATIONS_NAME = "uno_shard_durations.json"
_uno_shard_durations_cache: dict[str, float] | None = None


def _load_uno_shard_durations() -> dict[str, float]:
    """Repo-relative suite path -> seconds. Keys starting with ``_`` are ignored."""
    global _uno_shard_durations_cache
    if _uno_shard_durations_cache is not None:
        return _uno_shard_durations_cache
    path = Path(__file__).resolve().parent.parent / _UNO_SHARD_DURATIONS_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        _uno_shard_durations_cache = {}
        return _uno_shard_durations_cache
    out: dict[str, float] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if not isinstance(key, str) or key.startswith("_"):
                continue
            try:
                out[key] = float(value)
            except (TypeError, ValueError):
                continue
    _uno_shard_durations_cache = out
    return out


def _uno_shard_default_seconds(durations: dict[str, float]) -> float:
    values = sorted(durations.values())
    if not values:
        return 3.0
    mid = len(values) // 2
    if len(values) % 2:
        return values[mid]
    return (values[mid - 1] + values[mid]) / 2.0


def _uno_shards_for(rel_paths: list[str]) -> dict[str, int]:
    """Map repo-relative suite paths (``/`` separators) to a 1-based shard."""
    durations = _load_uno_shard_durations()
    totals = [0.0] * UNO_SHARD_COUNT
    known: dict[str, int] = {}
    for path in sorted(durations, key=lambda name: (-durations[name], name)):
        index = min(range(UNO_SHARD_COUNT), key=lambda i: (totals[i], i))
        known[path] = index + 1
        totals[index] += durations[path]
    default = _uno_shard_default_seconds(durations)
    assigned: dict[str, int] = {}
    for path in sorted(rel_paths):
        if path not in known:
            index = min(range(UNO_SHARD_COUNT), key=lambda i: (totals[i], i))
            known[path] = index + 1
            totals[index] += default
        assigned[path] = known[path]
    return assigned


def pack_uno_subset(rel_paths: Sequence[str], workers: int = UNO_SHARD_COUNT) -> list[list[str]]:
    """Pack a selected subset of UNO paths into *workers* duration-balanced groups.

    Uses the checked-in ``uno_shard_durations.json`` weights with longest-first
    greedy packing; paths absent from the JSON take the median recorded
    duration. Packs only *rel_paths* so every worker gets at least one file
    when ``len(rel_paths) >= workers``.
    """
    if workers < 1:
        raise ValueError("workers must be >= 1")
    items = list(rel_paths)
    if not items:
        return []
    count = min(workers, len(items))
    durations = _load_uno_shard_durations()
    default = _uno_shard_default_seconds(durations)
    norm = {path: path.replace("\\", "/") for path in items}
    weighted = sorted(
        items,
        key=lambda path: (-durations.get(norm[path], default), norm[path]),
    )
    totals = [0.0] * count
    groups: list[list[str]] = [[] for _idx in range(count)]
    for path in weighted:
        index = min(range(count), key=lambda i: (len(groups[i]) > 0, totals[i], len(groups[i]), i))
        groups[index].append(path)
        totals[index] += durations.get(norm[path], default)
    return [sorted(group) for group in groups]


__all__ = ["UNO_SHARD_COUNT", "pack_uno_subset"]
