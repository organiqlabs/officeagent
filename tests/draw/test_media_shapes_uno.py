# WriterAgent - media shape tools against a live Impress document.
from __future__ import annotations

import json
import struct
import tempfile
from pathlib import Path

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


def _exec(doc, ctx, name, args):
    return json.loads(exec_tool_json(doc, ctx, name, args))


def _write_wav(path: Path) -> None:
    samples = b"\x80" * 800
    fmt = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(samples), b"WAVE", b"fmt ", 16, 1, 1, 8000, 8000, 1, 8, b"data", len(samples))
    path.write_bytes(fmt + samples)


@native_test
@with_native_doc("impress", reuse=False)
def test_media_shape_lifecycle(ctx, doc):
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "tone.wav"
        _write_wav(wav)

        inserted = _exec(doc, ctx, "media_shape_insert", {"page": 0, "x": 1000, "y": 1000, "width": 4000, "height": 3000, "media_path": str(wav), "loop": True, "volume_db": -6.0, "name": "WaTone"})
        assert inserted["status"] == "ok", inserted
        media = inserted["media_shape"]
        assert media["name"] == "WaTone"
        assert media["media_url"].endswith("/tone.wav")
        assert media["media_mime_type"] == "audio/x-wav"
        assert media["loop"] is True
        assert media["volume_db"] == -6.0

        got = _exec(doc, ctx, "media_shape_get", {"shape": "WaTone", "page": 0})
        assert got["media_shape"]["media_url"].endswith("/tone.wav")
        # Edit mode has no player (probed: no Player property, XPlayer query is None).
        assert got["media_shape"]["playback_available"] is False, got
        unavailable = _exec(doc, ctx, "media_shape_playback", {"shape": "WaTone", "page": 0, "action": "play"})
        assert unavailable["status"] == "error" and unavailable["code"] == "PLAYBACK_UNAVAILABLE", unavailable

        updated = _exec(doc, ctx, "media_shape_update", {"shape": "WaTone", "page": 0, "mute": True, "volume_db": -12.0})
        assert updated["status"] == "ok", updated
        assert updated["media_shape"]["mute"] is True
        assert updated["media_shape"]["volume_db"] == -12.0

        missing = _exec(doc, ctx, "media_shape_insert", {"page": 0, "x": 0, "y": 0, "width": 100, "height": 100, "media_path": str(Path(tmp) / "nope.wav")})
        assert missing["code"] == "MEDIA_FILE_NOT_FOUND", missing

        deleted = _exec(doc, ctx, "media_shape_delete", {"shape": "WaTone", "page": 0})
        assert deleted["status"] == "ok", deleted
        assert deleted["name"] == "WaTone"
        gone = _exec(doc, ctx, "media_shape_get", {"shape": "WaTone", "page": 0})
        assert gone["status"] == "error", gone
