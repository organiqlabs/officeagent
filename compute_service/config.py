# WriterAgent - Python Compute Service Configuration
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Standalone settings for the Python compute service.

No UNO / writeragent.json dependency. Layered sources (later wins):

1. Secure defaults
2. Optional ``--config`` / ``PYTHON_COMPUTE_CONFIG`` JSON file
3. ``PYTHON_COMPUTE_*`` environment
4. Explicit CLI overrides (``--host``, ``--port``, ``--api-key-file``)

Secrets come from ``PYTHON_COMPUTE_API_KEY`` or a key file — never from argv.
"""

from __future__ import annotations

import json
import logging
import math
import os
import stat
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping

log = logging.getLogger("compute_service.config")

MIN_MAX_CODE_CHARS = 64
# Default HTTP body cap. VisionProcessPool sends settings.max_body_bytes to the
# worker so a file_path read cannot accept a file the HTTP layer would reject.
MAX_BODY_BYTES = 32 * 1024 * 1024
# StdIO pickle-frame cap for formula and vision children. The frame carries
# a body of up to MAX_BODY_BYTES plus envelope overhead, so validate() keeps
# max_body_bytes at least 1 KiB below this ceiling.
COMPUTE_MAX_PAYLOAD_BYTES = 33 * 1024 * 1024
VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "WARN", "ERROR", "CRITICAL"})
LOOPBACK_HOSTS = frozenset({"", "127.0.0.1", "::1", "localhost"})
# matplotlib savefig writes these itself. gif and bmp are not accepted.
# svg is left out of the default list because Collabora's add-in refuses it;
# webp is in the default list but never first, because the add-in refuses it
# too (engine/scaddins/source/pythoncompute/anyjson.cxx isAcceptedFormat).
_IMAGE_FORMATS = frozenset({"png", "jpeg", "webp", "svg"})


def normalize_log_level(level: str) -> str:
    """Normalize log level strings (e.g. WARN -> WARNING)."""
    norm = (level or "").strip().upper()
    return "WARNING" if norm == "WARN" else norm


class ConfigError(ValueError):
    """Invalid compute-service configuration."""


def _as_str_tuple(value: Any, sep: str, field: str) -> tuple[str, ...]:
    """A list, or a string split on *sep*, as a stripped tuple.

    Empty pieces are dropped. ``None`` is an empty tuple so an unset path
    list stays empty. Membership checks stay with the caller.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        parts: tuple[Any, ...] | list[Any] = value.split(sep)
    elif isinstance(value, (list, tuple)):
        parts = value
    else:
        shown = "comma" if sep == "," else sep
        raise ConfigError(f"{field} must be a list or {shown}-separated string")
    return tuple(piece for piece in (str(part).strip() for part in parts) if piece)


@dataclass(frozen=True)
class ComputeSettings:
    """Immutable process settings for one compute-service instance."""

    host: str = "127.0.0.1"
    port: int = 8000
    api_key: str = field(default="", repr=False)
    max_body_bytes: int = MAX_BODY_BYTES
    default_timeout_sec: int = 30
    max_timeout_sec: int = 600
    workers: int = 2
    worker_max_tasks: int = 500
    idle_worker_ttl_sec: float = 3600.0
    ocr_workers: int = 0
    ocr_timeout_sec: int = 60
    ocr_max_tasks: int = 100
    max_code_chars: int = 262144
    max_mirror_cells: int = 20_000
    max_mirror_bytes: int = 256 * 1024 * 1024  # stored code and data, per session
    cell_wait_sec: float = 5.0
    results_poll_sec: float = 25.0
    mirror_idle_sec: float = 3600.0
    ocr_allow_paths: tuple[str, ...] = ()
    # First entry is the format of a matplotlib plot; see _IMAGE_FORMATS above
    # for which formats Collabora's add-in accepts.
    image_formats: tuple[str, ...] = ("png", "jpeg", "webp")
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ocr_allow_paths", _as_str_tuple(self.ocr_allow_paths, os.pathsep, "ocr_allow_paths"))
        object.__setattr__(self, "image_formats", tuple(fmt.lower() for fmt in _as_str_tuple(self.image_formats, ",", "image_formats")))
        object.__setattr__(self, "idle_worker_ttl_sec", float(self.idle_worker_ttl_sec))
        object.__setattr__(self, "cell_wait_sec", float(self.cell_wait_sec))
        object.__setattr__(self, "results_poll_sec", float(self.results_poll_sec))
        object.__setattr__(self, "mirror_idle_sec", float(self.mirror_idle_sec))
        object.__setattr__(self, "log_level", normalize_log_level(self.log_level))
        self.validate()

    @property
    def threads(self) -> int:
        return self.workers + self.ocr_workers

    @property
    def auth_required(self) -> bool:
        return bool(self.api_key)

    def validate(self) -> None:
        if not (1 <= self.port <= 65535):
            raise ConfigError(f"Invalid port: {self.port}")

        if self.max_body_bytes < 1024 or self.max_body_bytes > COMPUTE_MAX_PAYLOAD_BYTES - 1024:
            raise ConfigError(f"max_body_bytes must be between 1024 and {COMPUTE_MAX_PAYLOAD_BYTES - 1024}")
        if self.default_timeout_sec < 1 or self.max_timeout_sec < 1:
            raise ConfigError("timeout bounds must be >= 1")
        if self.default_timeout_sec > self.max_timeout_sec:
            raise ConfigError("default_timeout_sec cannot exceed max_timeout_sec")
        # Formula execution is core to the compute service and requires at least
        # one worker process. Vision/OCR is optional and can be disabled (ocr_workers=0).
        if self.workers < 1:
            raise ConfigError("workers must be >= 1")
        if self.worker_max_tasks < 1:
            raise ConfigError("worker_max_tasks must be >= 1")
        if self.ocr_workers < 0:
            raise ConfigError("ocr_workers must be >= 0")
        if self.ocr_timeout_sec < 1:
            raise ConfigError("ocr_timeout_sec must be >= 1")
        # OCR uses the same ceiling as the other timeouts.
        if self.ocr_timeout_sec > self.max_timeout_sec:
            raise ConfigError("ocr_timeout_sec cannot exceed max_timeout_sec")
        if self.ocr_max_tasks < 1:
            raise ConfigError("ocr_max_tasks must be >= 1")
        if self.max_code_chars < MIN_MAX_CODE_CHARS:
            raise ConfigError(f"max_code_chars must be >= {MIN_MAX_CODE_CHARS}")
        if self.max_mirror_cells < 1:
            raise ConfigError("max_mirror_cells must be >= 1")
        if self.max_mirror_bytes < 1:
            raise ConfigError("max_mirror_bytes must be >= 1")
        for field_name, sec in (("cell_wait_sec", self.cell_wait_sec), ("results_poll_sec", self.results_poll_sec), ("mirror_idle_sec", self.mirror_idle_sec)):
            if not math.isfinite(sec) or sec <= 0:
                raise ConfigError(f"{field_name} must be a finite number > 0")
        if not math.isfinite(self.idle_worker_ttl_sec) or self.idle_worker_ttl_sec < 0:
            raise ConfigError("idle_worker_ttl_sec must be a finite number >= 0")
        if self.log_level not in VALID_LOG_LEVELS:
            raise ConfigError(f"Invalid log_level: {self.log_level!r} (must be one of {sorted(VALID_LOG_LEVELS)})")
        if not self.image_formats:
            raise ConfigError("image_formats must not be empty")
        seen_formats: set[str] = set()
        for fmt in self.image_formats:
            if fmt not in _IMAGE_FORMATS:
                raise ConfigError(f"Invalid image format {fmt!r} (must be one of {', '.join(sorted(_IMAGE_FORMATS))})")
            if fmt in seen_formats:
                raise ConfigError(f"Duplicate image format {fmt!r}")
            seen_formats.add(fmt)
        # Loopback with no key stays open for local dev. Any other bind
        # must have a key, or the process listens with auth off.
        if self.host not in LOOPBACK_HOSTS and not self.api_key:
            raise ConfigError("Refusing to listen on a non-loopback address without an API key. Set PYTHON_COMPUTE_API_KEY or an api_key_file.")


DEFAULT_SETTINGS = ComputeSettings()


def clamp_timeout_ms(timeout_ms: int | float | None, *, default: int, maximum: int) -> int:
    """Whole seconds for a request's ``timeout_ms``: at least 1, at most *maximum*.

    ``None`` or a value <= 0 means *default*. The request parsers
    (``json_forward._parse_meta_object``, ``json_peel``) already reject bools,
    non-numbers and non-finite numbers, so only numbers and ``None`` arrive.
    """
    if timeout_ms is None or timeout_ms <= 0:
        return default
    # Whole milliseconds rounded up to seconds: 1500 ms is 2 s, 1000 ms is 1 s.
    return min(maximum, max(1, (int(timeout_ms) + 999) // 1000))


def _as_int(value: Any, *, field: str) -> int:
    # JSON true/false is a bool, and bool is an int. int() also truncates.
    if isinstance(value, bool) or (isinstance(value, float) and math.isfinite(value) and value != int(value)):
        raise ConfigError(f"Invalid integer for {field}: {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        # json.loads accepts Infinity and 1e9999 (they become inf). int(inf)
        # and int() of an out-of-range float raise OverflowError, which is
        # not a ValueError. main() only catches ConfigError, so this must
        # be a ConfigError or startup dies with a traceback.
        raise ConfigError(f"Invalid integer for {field}: {value!r}") from exc


def _as_float(value: Any, *, field: str) -> float:
    # JSON true/false is a bool, and float(True) is 1.0.
    if isinstance(value, bool):
        raise ConfigError(f"{field} must be a number: {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        # A JSON number with no decimal point arrives as a Python int.
        # float() of an int bigger than the float range raises OverflowError,
        # not ValueError, so both become ConfigError.
        raise ConfigError(f"{field} must be a number: {value!r}") from exc
    if not math.isfinite(number):
        # JSON Infinity/NaN and 1e9999 become inf/nan without raising.
        # inf would make `now - last >= ttl` never true, so no idle worker or stale session would be reaped.
        raise ConfigError(f"{field} must be a finite number >= 0: {value!r}")
    return number


def _key_file_access_detail(key_path: Path) -> str:
    """Process uid/gid and file mode/owner, so a PermissionError shows a uid mismatch (empty on Windows)."""
    geteuid = getattr(os, "geteuid", None)
    getegid = getattr(os, "getegid", None)
    if geteuid is None or getegid is None:
        return ""
    try:
        st = key_path.stat()
    except OSError:
        return ""
    mode = stat.S_IMODE(st.st_mode)
    return f" (process uid={geteuid()} gid={getegid()}, file mode={mode:o} owner={st.st_uid})"


def _read_key_file(path: str | Path) -> str:
    key_path = Path(path).expanduser()
    try:
        text = key_path.read_text(encoding="utf-8")
    except PermissionError as exc:
        detail = _key_file_access_detail(key_path)
        raise ConfigError(f"Cannot read api_key_file {key_path}: {exc}{detail}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        # UnicodeDecodeError subclasses ValueError, not OSError. A binary
        # or non-UTF-8 key file is a config error, not a traceback.
        raise ConfigError(f"Cannot read api_key_file {key_path}: {exc}") from exc
    # Strip one trailing newline only if present; keep interior whitespace.
    if text.endswith("\r\n"):
        text = text[:-2]
    elif text.endswith("\n") or text.endswith("\r"):
        text = text[:-1]
    # Do NOT call text.strip() — that would silently mangle keys with leading/trailing spaces.
    if not text:
        raise ConfigError(f"api_key_file {key_path} is empty")
    return text


def _load_json_file(path: str | Path) -> dict[str, Any]:
    cfg_path = Path(path).expanduser()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        # UnicodeDecodeError subclasses ValueError, not OSError. A binary
        # or non-UTF-8 config file is a config error, not a traceback.
        raise ConfigError(f"Cannot read config file {cfg_path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in config file {cfg_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError(f"Config file {cfg_path} must contain a JSON object")
    return raw


# One descriptor per JSON/env setting: (section, JSON key, ComputeSettings field).
# Order is the ConfigError priority. logging applies "level" before "log_level"
# so an explicit log_level wins when both are set. api_key is secret and
# handled separately; api_key_file is a JSON-only pseudo-field, not a setting.
_SETTING_DESCRIPTORS: tuple[tuple[str, str, str], ...] = (
    ("listen", "host", "host"),
    ("listen", "port", "port"),
    ("auth", "api_key_file", "api_key_file"),
    ("limits", "max_body_bytes", "max_body_bytes"),
    ("limits", "default_timeout_sec", "default_timeout_sec"),
    ("limits", "max_timeout_sec", "max_timeout_sec"),
    ("limits", "workers", "workers"),
    ("limits", "worker_max_tasks", "worker_max_tasks"),
    ("limits", "idle_worker_ttl_sec", "idle_worker_ttl_sec"),
    ("limits", "max_code_chars", "max_code_chars"),
    ("limits", "max_mirror_cells", "max_mirror_cells"),
    ("limits", "max_mirror_bytes", "max_mirror_bytes"),
    ("limits", "cell_wait_sec", "cell_wait_sec"),
    ("limits", "results_poll_sec", "results_poll_sec"),
    ("limits", "mirror_idle_sec", "mirror_idle_sec"),
    ("ocr", "workers", "ocr_workers"),
    ("ocr", "timeout_sec", "ocr_timeout_sec"),
    ("ocr", "max_tasks", "ocr_max_tasks"),
    ("ocr", "allow_paths", "ocr_allow_paths"),
    ("images", "formats", "image_formats"),
    ("logging", "level", "log_level"),
    ("logging", "log_level", "log_level"),
)


def _section_fields_from_descriptors() -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    sections: dict[str, list[tuple[str, str]]] = {}
    for section, json_key, field_name in _SETTING_DESCRIPTORS:
        sections.setdefault(section, []).append((json_key, field_name))
    return tuple((label, tuple(pairs)) for label, pairs in sections.items())


def _env_field_map_from_descriptors() -> tuple[tuple[str, str], ...]:
    fields_in_order = dict.fromkeys(field for _section, _json_key, field in _SETTING_DESCRIPTORS if field != "api_key_file")
    return tuple((f"PYTHON_COMPUTE_{field_name.upper()}", field_name) for field_name in fields_in_order)


def _assert_descriptor_coverage() -> None:
    declared = {f.name for f in fields(ComputeSettings)} - {"api_key"}
    described = {field for _section, _json_key, field in _SETTING_DESCRIPTORS} - {"api_key_file"}
    if described != declared:
        raise RuntimeError(f"ComputeSettings descriptors out of sync: missing={sorted(declared - described)} unknown={sorted(described - declared)}")


_assert_descriptor_coverage()
_SECTION_FIELDS = _section_fields_from_descriptors()

_INT_FIELDS = frozenset(f.name for f in fields(ComputeSettings) if f.type == "int")
_FLOAT_FIELDS = frozenset(f.name for f in fields(ComputeSettings) if f.type == "float")

_ENV_FIELD_MAP = _env_field_map_from_descriptors()


def _reject_unknown_keys(section: Mapping[str, Any], allowed: frozenset[str], label: str) -> None:
    unknown = sorted(str(key) for key in section if key not in allowed)
    if unknown:
        raise ConfigError(f"Unknown {label} key {unknown[0]!r}")


def _flatten_config_json(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Map the nested ``listen`` / ``auth`` / ``limits`` / ``ocr`` / ``images`` / ``logging`` sections onto settings fields; any other top-level key is an error."""
    auth = raw.get("auth")
    if "api_key" in raw or (isinstance(auth, Mapping) and "api_key" in auth):
        raise ConfigError("Do not put api_key in the JSON config. Set PYTHON_COMPUTE_API_KEY or auth.api_key_file.")
    _reject_unknown_keys(raw, frozenset(label for label, _pairs in _SECTION_FIELDS), "config")
    out: dict[str, Any] = {}
    for label, pairs in _SECTION_FIELDS:
        section = raw.get(label)
        if section is None:
            continue
        if not isinstance(section, Mapping):
            raise ConfigError(f"{label} must be a JSON object")
        _reject_unknown_keys(section, frozenset(src for src, _dst in pairs), label)
        for src, dst in pairs:
            if src in section:
                out[dst] = section[src]
    return out


def load_settings(overrides: Mapping[str, Any] | None = None, *, config_path: str | Path | None = None, environ: Mapping[str, str] | None = None) -> ComputeSettings:
    """Resolve settings from defaults → JSON → env → explicit CLI overrides."""
    env = os.environ if environ is None else environ

    # Warn when known env vars from the map (or PYTHON_COMPUTE_API_KEY) are present but empty
    known_empty_check = {env_name for env_name, _unused in _ENV_FIELD_MAP} | {"PYTHON_COMPUTE_API_KEY"}
    for var_name in sorted(known_empty_check):
        if var_name in env and not env[var_name]:
            log.warning("Environment variable %s is empty; ignoring", var_name)

    values: dict[str, Any] = {}

    resolved_config = config_path or env.get("PYTHON_COMPUTE_CONFIG") or ""
    if resolved_config:
        values.update(_flatten_config_json(_load_json_file(resolved_config)))

    # Environment overrides JSON. Order is defaults, then JSON, then env, then CLI.
    for env_name, field_name in _ENV_FIELD_MAP:
        val = env.get(env_name)
        if val:
            values[field_name] = val

    # Do not strip. _read_key_file keeps leading and trailing spaces (it
    # removes one trailing newline only), so a stripped environment key would
    # not equal the same bytes read from a key file.
    env_key = env.get("PYTHON_COMPUTE_API_KEY") or ""
    env_key_file = (env.get("PYTHON_COMPUTE_API_KEY_FILE") or "").strip()
    json_key_file = str(values.pop("api_key_file", "") or "").strip()

    # Explicit overrides last.
    api_key_file = None
    if overrides:
        overrides_map = dict(overrides)
        api_key_file = overrides_map.pop("api_key_file", None)
        for key, val in overrides_map.items():
            if val is not None:
                values[key] = val

    # Secret resolution: CLI key-file > env key > env key-file > JSON key-file.
    if api_key_file:
        values["api_key"] = _read_key_file(api_key_file)
    elif env_key:
        values["api_key"] = env_key
    elif env_key_file or json_key_file:
        values["api_key"] = _read_key_file(env_key_file or json_key_file)

    for int_field in _INT_FIELDS:
        if int_field in values:
            values[int_field] = _as_int(values[int_field], field=int_field)

    for float_field in _FLOAT_FIELDS:
        if float_field in values:
            values[float_field] = _as_float(values[float_field], field=float_field)

    if "host" in values:
        if not values["host"]:
            values.pop("host")
        else:
            values["host"] = str(values["host"])

    if "log_level" in values and not values["log_level"]:
        values.pop("log_level")

    return ComputeSettings(**values)
