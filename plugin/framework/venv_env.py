# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Venv/PATH scrubbing for LibreOffice child processes (stdlib only).

Shared by ``scripts/lo_paths.py``, ``scripts/lo_profile.py``, and the test
runner, so the runtime package never imports dev-only ``scripts/`` modules
to drop the caller's checkout venv from a child soffice environment.
``scripts/lo_paths.sh`` ``lo_scrub_venv_env`` mirrors these rules for the
bash launch scripts.
"""

from __future__ import annotations

import os
from pathlib import Path

# Caller checkout/venv Python env keys dropped before starting LibreOffice or its
# Python (lo_paths, lo_profile, testing_runner). __PYVENV_LAUNCHER__ is the
# Darwin venv leak into a child interpreter.
VENV_ENV_KEYS = ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__")


def path_without_venv_bins(path: str) -> tuple[str, list[str]]:
    """Return (kept PATH, removed entries).

    An entry is removed when its parent directory contains ``pyvenv.cfg``
    (a virtualenv's ``bin`` or ``Scripts`` directory). LibreOffice's
    pythonloader (``pyuno/source/loader/pyuno_loader.cxx`` ``pythonInit``)
    calls ``Py_Initialize()`` with no program name, and distro builds set no
    ``PYUNO_LOADER_PYTHONHOME``. CPython then searches PATH for ``python3``,
    reads ``pyvenv.cfg`` next to that binary or one directory up, and sets
    ``sys.prefix`` to the venv, so ``include-system-site-packages = false``
    leaves out the system site-packages directory that holds ``uno.py``.
    Empty entries stay, so a leading or trailing separator is unchanged.
    """
    kept: list[str] = []
    removed: list[str] = []
    for entry in path.split(os.pathsep):
        if entry and (Path(entry).parent / "pyvenv.cfg").is_file():
            removed.append(entry)
        else:
            kept.append(entry)
    return os.pathsep.join(kept), removed


__all__ = ["VENV_ENV_KEYS", "path_without_venv_bins"]
