# WriterAgent - tests for plugin.draw.media_shapes with fake UNO objects.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.media_shapes import MediaShapeDelete, MediaShapeGet, MediaShapeInsert, MediaShapePlayback, MediaShapeUpdate


class FakeMediaShape:
    def __init__(self, shape_type: str = "com.sun.star.drawing.MediaShape") -> None:
        self._type = shape_type
        self.props: dict[str, Any] = {"Name": "", "MediaURL": "", "MediaMimeType": "", "Loop": False, "Mute": False, "VolumeDB": 0}
        self._pos = SimpleNamespace(X=0, Y=0)
        self._size = SimpleNamespace(Width=0, Height=0)

    @property
    def Name(self) -> str:
        return str(self.props.get("Name", ""))

    @Name.setter
    def Name(self, value: str) -> None:
        self.props["Name"] = value

    def getShapeType(self) -> str:
        return self._type

    def getPropertyValue(self, prop: str) -> Any:
        return self.props[prop]

    def setPropertyValue(self, prop: str, value: Any) -> None:
        self.props[prop] = value

    def setPosition(self, point: Any) -> None:
        self._pos = point

    def getPosition(self) -> Any:
        return self._pos

    def setSize(self, size: Any) -> None:
        self._size = size

    def getSize(self) -> Any:
        return self._size


class FakePage:
    def __init__(self) -> None:
        self.shapes: list[Any] = []

    def add(self, shape: Any) -> None:
        self.shapes.append(shape)

    def remove(self, shape: Any) -> None:
        self.shapes.remove(shape)

    def getCount(self) -> int:
        return len(self.shapes)

    def getByIndex(self, index: int) -> Any:
        return self.shapes[index]


def _setup(page: FakePage) -> tuple[Any, list[FakeMediaShape]]:
    created: list[FakeMediaShape] = []

    def create(_service: str) -> FakeMediaShape:
        shape = FakeMediaShape()
        created.append(shape)
        return shape

    doc = SimpleNamespace(createInstance=create)
    ctx = SimpleNamespace(doc=doc, active_page_index=0)
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))

    def lookup(_page: Any, ref: Any) -> tuple[Any, Any, Any, Any]:
        if isinstance(ref, int):
            return ref, page.shapes[ref], None, None
        for i, shape in enumerate(page.shapes):
            if shape.props.get("Name") == ref:
                return i, shape, None, None
        return None, None, None, {"status": "error", "message": "not found"}

    patches = (
        patch("plugin.draw.media_shapes.DrawBridge", return_value=bridge),
        patch("plugin.draw.media_shapes._lookup_ref", side_effect=lookup),
        patch("plugin.draw.media_shapes.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
        patch("plugin.draw.media_shapes.page_shape_names", return_value=[s.props.get("Name", "") for s in page.shapes if isinstance(s, FakeMediaShape)]),
    )
    return ctx, created, patches


def _run(tool: Any, setup: tuple[Any, ...], **kwargs: Any) -> dict[str, Any]:
    ctx, _created, patches = setup
    for p in patches:
        p.start()
    try:
        return tool.execute(ctx, **kwargs)
    finally:
        for p in patches:
            p.stop()


def _wav(tmp_path: Any, name: str = "tone.wav") -> str:
    path = tmp_path / name
    path.write_bytes(b"RIFF....WAVEfmt ")
    return str(path)


def test_insert_applies_url_and_playback_props(tmp_path: Any):
    page = FakePage()
    path = _wav(tmp_path)
    result = _run(MediaShapeInsert(), _setup(page), page=0, x=1000, y=2000, width=4000, height=3000, media_path=path, loop=True, mute=True, volume_db=-6.5, name="Clip")
    assert result["status"] == "ok", result
    assert result["index"] == 0
    media = result["media_shape"]
    assert media["name"] == "Clip"
    assert media["media_url"].endswith("/tone.wav")
    assert media["loop"] is True and media["mute"] is True
    assert media["volume_db"] == -6
    assert media["position"] == [1000, 2000]
    assert media["size"] == [4000, 3000]
    assert len(page.shapes) == 1


def test_insert_rejects_missing_and_remote_files(tmp_path: Any):
    page = FakePage()
    setup = _setup(page)
    missing = _run(MediaShapeInsert(), setup, x=0, y=0, width=100, height=100, media_path=str(tmp_path / "nope.wav"))
    assert missing["code"] == "MEDIA_FILE_NOT_FOUND"
    remote = _run(MediaShapeInsert(), setup, x=0, y=0, width=100, height=100, media_url="https://example.com/clip.mp4")
    assert remote["code"] == "INVALID_PARAM"
    bad_volume = _run(MediaShapeInsert(), setup, x=0, y=0, width=100, height=100, media_path=_wav(tmp_path), volume_db=5)
    assert bad_volume["code"] == "INVALID_PARAM"
    assert page.shapes == []


def test_get_update_delete(tmp_path: Any):
    page = FakePage()
    setup = _setup(page)
    _run(MediaShapeInsert(), setup, x=0, y=0, width=4000, height=3000, media_path=_wav(tmp_path), name="Clip")
    got = _run(MediaShapeGet(), setup, shape="Clip")
    assert got["media_shape"]["name"] == "Clip"
    updated = _run(MediaShapeUpdate(), setup, shape="Clip", mute=True, volume_db=-12.0)
    assert updated["status"] == "ok", updated
    assert updated["media_shape"]["mute"] is True
    assert updated["media_shape"]["volume_db"] == -12.0
    assert _run(MediaShapeUpdate(), setup, shape="Clip")["code"] == "INVALID_PARAM"
    deleted = _run(MediaShapeDelete(), setup, shape="Clip")
    assert deleted["status"] == "ok" and deleted["name"] == "Clip"
    assert page.shapes == []


def test_media_shape_playback_with_fake_player(tmp_path: Any):
    page = FakePage()
    setup = _setup(page)
    _run(MediaShapeInsert(), setup, x=0, y=0, width=4000, height=3000, media_path=_wav(tmp_path), name="Clip")
    shape = page.shapes[0]
    calls: list[Any] = []
    shape.props["Player"] = SimpleNamespace(
        play=lambda: calls.append("play"),
        pause=lambda: calls.append("pause"),
        stop=lambda: calls.append("stop"),
        setMediaTime=lambda seconds: calls.append(("seek", seconds)),
        getMediaTime=lambda: 2.5,
    )
    got = _run(MediaShapeGet(), setup, shape="Clip")
    assert got["media_shape"]["playback_available"] is True

    played = _run(MediaShapePlayback(), setup, shape="Clip", action="play")
    assert played["status"] == "ok" and played["position_s"] == 2.5, played
    seeked = _run(MediaShapePlayback(), setup, shape="Clip", action="seek", position_s=3)
    assert seeked["status"] == "ok", seeked
    assert calls == ["play", ("seek", 3.0)]


def test_media_shape_playback_unavailable_without_player(tmp_path: Any):
    page = FakePage()
    setup = _setup(page)
    _run(MediaShapeInsert(), setup, x=0, y=0, width=4000, height=3000, media_path=_wav(tmp_path), name="Clip")
    assert _run(MediaShapeGet(), setup, shape="Clip")["media_shape"]["playback_available"] is False
    assert _run(MediaShapePlayback(), setup, shape="Clip", action="play")["code"] == "PLAYBACK_UNAVAILABLE"
    assert _run(MediaShapePlayback(), setup, shape="Clip", action="seek")["code"] == "INVALID_PARAM"
    assert _run(MediaShapePlayback(), setup, shape="Clip", action="rewind")["code"] == "INVALID_PARAM"


def test_get_rejects_non_media_shape(tmp_path: Any):
    page = FakePage()
    page.shapes.append(FakeMediaShape("com.sun.star.drawing.RectangleShape"))
    setup = _setup(page)
    result = _run(MediaShapeGet(), setup, shape=0)
    assert result["code"] == "NOT_MEDIA_SHAPE"
