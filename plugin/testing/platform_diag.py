# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Platform diagnostics for the harness office: soffice PIDs, resources, crash events."""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
from ctypes import wintypes
from typing import NamedTuple, final

log = logging.getLogger(__name__)


@final
class _ProcessMemoryCountersEx(ctypes.Structure):
    """Windows PROCESS_MEMORY_COUNTERS_EX layout for K32GetProcessMemoryInfo."""

    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class _ProcessResources(NamedTuple):
    """Per-process GDI, USER, kernel handle, and private memory snapshot."""

    gdi: int
    gdi_peak: int
    user: int
    user_peak: int
    handles: int
    private_mb: int



def _tasklist_soffice_rows() -> list[tuple[str, str]]:
    """Return ``(image_name_lower, pid)`` pairs for running soffice processes.

    ``pgrep`` is absent on GHA windows-latest (33699746211 printed
    ``soffice.bin=-`` while leftover dump still had soffice.exe / soffice.bin).
    """
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            timeout=2,
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return []
    rows: list[tuple[str, str]] = []
    for line in out.splitlines():
        parts = line.split(",")
        if len(parts) < 2:
            continue
        image = parts[0].strip().strip('"').lower()
        if image not in ("soffice.bin", "soffice.exe"):
            continue
        pid = parts[1].strip().strip('"')
        if pid.isdigit():
            rows.append((image, pid))
    return rows


def _soffice_pids_win32() -> str:
    """Parse ``tasklist`` CSV. ``pgrep`` is absent on GHA windows-latest."""
    return ",".join(dict.fromkeys(pid for _image, pid in _tasklist_soffice_rows())) or "-"


def _soffice_pids() -> str:
    """Best-effort soffice PIDs for correlating aborts with this run.

    Linux uses ``soffice.bin``; macOS Homebrew/app bundles name the process
    ``soffice``. ``pgrep -x soffice.bin`` on Darwin is why CI 33453203864
    printed ``soffice.bin=-`` while ``lo-kill`` still found PID 18456.
    Windows GHA has no ``pgrep`` — use ``tasklist``.
    """
    if sys.platform == "win32":
        return _soffice_pids_win32()

    pids: list[str] = []
    for name in ("soffice.bin", "soffice"):
        try:
            out = subprocess.check_output(
                ["pgrep", "-x", name],
                timeout=2,
                text=True,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            log.debug("soffice pid probe %s failed", name, exc_info=True)
            continue
        pids.extend(token for token in out.split() if token)
    return ",".join(dict.fromkeys(pids)) or "-"


def _win32_process_resources(pid: int) -> _ProcessResources:
    """Read GDI/USER counts, handle count, and private bytes for a Win32 PID."""
    if sys.platform != "win32":
        raise OSError("Win32 only")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ProcessMemoryCountersEx),
        wintypes.DWORD,
    ]
    kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    kernel32.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetProcessHandleCount.restype = wintypes.BOOL
    user32.GetGuiResources.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    user32.GetGuiResources.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    # PROCESS_QUERY_INFORMATION (0x0400) | PROCESS_VM_READ (0x0010)
    handle = kernel32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        counters = _ProcessMemoryCountersEx()
        counters.cb = ctypes.sizeof(_ProcessMemoryCountersEx)
        if not kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            raise ctypes.WinError(ctypes.get_last_error())
        handles = wintypes.DWORD(0)
        if not kernel32.GetProcessHandleCount(handle, ctypes.byref(handles)):
            raise ctypes.WinError(ctypes.get_last_error())
        # GetGuiResources flags: 0=GDI, 2=GDI peak, 1=USER, 4=USER peak.
        gdi = user32.GetGuiResources(handle, 0)
        gdi_peak = user32.GetGuiResources(handle, 2)
        user = user32.GetGuiResources(handle, 1)
        user_peak = user32.GetGuiResources(handle, 4)
        return _ProcessResources(
            gdi=int(gdi),
            gdi_peak=int(gdi_peak),
            user=int(user),
            user_peak=int(user_peak),
            handles=int(handles.value),
            private_mb=int(counters.PrivateUsage) // (1024 * 1024),
        )
    finally:
        kernel32.CloseHandle(handle)


def _soffice_resources_note() -> str:
    """Format per-process Win32 resource usage for running ``soffice.bin`` processes."""
    rows = [(image, pid) for image, pid in _tasklist_soffice_rows() if image == "soffice.bin"]
    if not rows:
        return "soffice.bin=-"
    parts: list[str] = []
    for _image, pid_str in rows:
        try:
            r = _win32_process_resources(int(pid_str))
            parts.append(
                "pid=%s gdi=%d/%d user=%d/%d handles=%d private_mb=%d"
                % (pid_str, r.gdi, r.gdi_peak, r.user, r.user_peak, r.handles, r.private_mb)
            )
        except OSError as exc:
            parts.append("pid=%s error=%s" % (pid_str, exc))
    return " ".join(parts)


def _windows_crash_event_lines(max_events: int = 5) -> list[str]:
    """Query recent Windows Application EventID 1000 entries mentioning soffice."""
    try:
        out = subprocess.check_output(
            [
                "wevtutil",
                "qe",
                "Application",
                "/q:*[System[(EventID=1000)]]",
                "/c:%d" % max_events,
                "/rd:true",
                "/f:text",
            ],
            timeout=10,
            text=True,
            errors="replace",
            stderr=subprocess.STDOUT,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return ["unavailable: %s" % exc]
    lines: list[str] = []
    for block in out.split("Event[")[1:]:
        text = "Event[" + block
        if "soffice" not in text.lower():
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if stripped:
                lines.append(stripped)
    return lines


def _format_exit_code(code: int | None, missing: str = "-") -> str:
    """Format an exit code, appending unsigned hex for large Windows status codes."""
    if code is None:
        return missing
    if code <= 255:
        return str(code)
    return "%d (0x%08X)" % (code, code & 0xFFFFFFFF)
