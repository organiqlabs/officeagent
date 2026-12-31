# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-feature debug sidebar hook modules (fake TTS/STT/vision subsystems).

Importing this package registers each subsystem's debug ops in
``debug_hooks.registry``; ``sidebar_test_hooks`` dispatches through that
table. Like ``sidebar_test_hooks`` itself, this package is debug-only and
omitted from release builds (see ``scripts/strip_code.py``).
"""

from plugin.chatbot.debug_hooks import fake_stt as _fake_stt  # noqa: F401  # pyright: ignore[reportUnusedImport]  # registers FAKE_STT ops
from plugin.chatbot.debug_hooks import fake_tts as _fake_tts  # noqa: F401  # pyright: ignore[reportUnusedImport]  # registers FAKE_TTS ops
from plugin.chatbot.debug_hooks import fake_vision as _fake_vision  # noqa: F401  # pyright: ignore[reportUnusedImport]  # registers FAKE_VISION ops
