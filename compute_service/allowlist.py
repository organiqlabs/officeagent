# WriterAgent - Python Compute Service OCR allowlist
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Allowlisted single-file reads for OCR ``file_path`` inputs.

Security-sensitive file I/O kept out of ``compute_service.config`` so
settings load stays import-light: the path-string check here and the
opened-fd recheck in ``read_allowlisted_file`` are the only doors from
a caller-supplied path to file bytes, and both apply the same
realpath-prefix rule from ``ComputeSettings.ocr_allow_paths``.
"""

from __future__ import annotations

import os
import stat
import sys
from typing import Any

from compute_service import error_codes as ec
from plugin.framework.child_runtime import error_dict


FILE_PATH_DENIED_MESSAGE = "file_path is not under ocr.allow_paths (default deny)."
_FILE_PATH_DENIED: dict[str, Any] = error_dict(ec.FILE_PATH_DENIED, FILE_PATH_DENIED_MESSAGE)


def _resolved_under_prefixes(resolved: str, prefixes: tuple[str, ...] | list[str]) -> bool:
    """True when *resolved* is *prefixes* or a file underneath one of them.

    HTTP path checks and the opened-fd check both use this so a prefix rule
    cannot accept a path on one of them and reject it on the other.
    """
    for raw in prefixes:
        try:
            base = os.path.realpath(os.path.expanduser(raw))
        except (OSError, ValueError):
            continue
        # Avoid double slash if base is root ("/") which already ends with os.sep
        prefix = base if base.endswith(os.sep) else base + os.sep
        if resolved == base or resolved.startswith(prefix):
            return True
    return False


def ocr_path_is_allowed(file_path: str, allow_prefixes: tuple[str, ...] | list[str]) -> bool:
    """True if *file_path* resolves to a file under one allowlisted prefix.

    Empty *allow_prefixes* denies every path (callers should send the image part).
    This looks at the path string only. ``read_allowlisted_file`` is what
    opens, and it checks the file descriptor again: a symlink can be
    retargeted after this returns.
    """
    if not allow_prefixes:
        return False
    try:
        resolved = os.path.realpath(os.path.expanduser(file_path.strip()))
    except (OSError, ValueError, TypeError):
        return False
    # The prefix check also runs for a missing file, so a denied path and a missing path cannot be told apart by the error.
    return _resolved_under_prefixes(resolved, allow_prefixes)


def _post_open_realpath(fd: int, file_path: str) -> str:
    """Path to compare with the allowlist after ``open`` returns.

    Linux ``/proc/self/fd/<fd>`` is the inode ``open`` returned, so a symlink
    swapped in between the name check and ``open`` is still outside the
    prefix even if the directory entry is restored afterward. macOS and
    Windows have no ``/proc`` (``realpath`` of that string would not be under
    ``ocr.allow_paths``, denying every ``file_path``), so those platforms
    realpath the path that was opened. A swap that landed before ``open``
    returned is still outside the prefix.
    """
    if sys.platform.startswith("linux"):
        return os.path.realpath(f"/proc/self/fd/{fd}")
    return os.path.realpath(os.path.expanduser(file_path.strip()))


def read_allowlisted_file(file_path: str, allow_prefixes: tuple[str, ...] | list[str], *, max_bytes: int) -> tuple[bytes | None, dict[str, Any] | None]:
    """Return ``(bytes, None)`` or ``(None, error)`` for one allowlisted file.

    The path check and ``open`` are not the same moment. A name inside an
    allowed directory can be replaced with a symlink to somewhere else after
    ``ocr_path_is_allowed`` returns and before ``open`` of that string. Opening
    the saved realpath has the same hole. The bytes come from the descriptor.
    ``_post_open_realpath`` applies the allowlist to that opened path.
    """
    if not isinstance(file_path, str) or not file_path.strip():
        return None, error_dict(ec.INVALID_FILE_PATH, "file_path must be a non-empty string path")
    if not ocr_path_is_allowed(file_path, allow_prefixes):
        return None, dict(_FILE_PATH_DENIED)
    # O_BINARY prevents Windows text-mode CRLF/0x1A truncation when reading binary files.
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(os.path.expanduser(file_path.strip()), flags)
    except FileNotFoundError:
        return None, error_dict(ec.FILE_NOT_FOUND, f"Image file not found: {file_path}")
    except OSError as exc:
        return None, error_dict(ec.FILE_READ_ERROR, f"Failed to read image file {file_path}: {exc}")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            return None, error_dict(ec.NOT_A_FILE, f"Path is not a regular file: {file_path}")
        try:
            opened = _post_open_realpath(fd, file_path)
        except (OSError, ValueError):
            return None, dict(_FILE_PATH_DENIED)
        if not _resolved_under_prefixes(opened, allow_prefixes):
            # The name was allowlisted, then replaced with a symlink that
            # leaves the prefix. The earlier check cannot see the opened path.
            return None, dict(_FILE_PATH_DENIED)
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            blob = os.read(fd, min(remaining, 1024 * 1024))
            if not blob:
                break
            chunks.append(blob)
            remaining -= len(blob)
        data = b"".join(chunks)
    except OSError as exc:
        return None, error_dict(ec.FILE_READ_ERROR, f"Failed to read image file {file_path}: {exc}")
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        return None, error_dict(ec.FILE_TOO_LARGE, f"Image file exceeds {max_bytes} bytes: {file_path}")
    return data, None
