# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""ComputeSettings descriptor coverage: JSON/env maps derive from one table."""

from __future__ import annotations

from dataclasses import fields

from compute_service.config import (
    _ENV_FIELD_MAP,
    _SECTION_FIELDS,
    ComputeSettings,
)


def test_descriptor_maps_cover_every_nonsecret_setting_once() -> None:
    declared = {f.name for f in fields(ComputeSettings)} - {"api_key"}

    env_fields = [field for _env, field in _ENV_FIELD_MAP]
    assert set(env_fields) == declared
    assert len(env_fields) == len(set(env_fields))
    assert all(env == f"PYTHON_COMPUTE_{field.upper()}" for env, field in _ENV_FIELD_MAP)

    section_fields = [dst for _label, pairs in _SECTION_FIELDS for _src, dst in pairs]
    assert set(section_fields) - {"api_key_file"} == declared


def test_logging_alias_order_level_before_log_level() -> None:
    """Explicit log_level wins because the level alias applies first."""
    logging_pairs = dict(_SECTION_FIELDS)["logging"]
    assert [src for src, _dst in logging_pairs] == ["level", "log_level"]
    assert all(dst == "log_level" for _src, dst in logging_pairs)
