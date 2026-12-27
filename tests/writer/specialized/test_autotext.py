# WriterAgent - tests for plugin.writer.specialized.autotext with fake UNO services.
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.writer.specialized.autotext import AutoTextCreate, AutoTextGet, AutoTextGroupCreate, AutoTextGroupDelete, AutoTextGroups, AutoTextInsert, AutoTextList


class FakeCursor:
    def __init__(self, text_obj: FakeXText) -> None:
        self._text = text_obj

    def getText(self) -> FakeXText:
        return self._text


class FakeXText:
    def __init__(self, initial: str = "") -> None:
        self.lines: list[str] = initial.split("\n") if initial else [""]

    def getString(self) -> str:
        return "\n".join(self.lines)

    def createTextCursor(self) -> FakeCursor:
        return FakeCursor(self)

    def insertString(self, _cursor: Any, chunk: str, _absorb: bool) -> None:
        self.lines[-1] += chunk

    def insertControlCharacter(self, _cursor: Any, _kind: Any, _absorb: bool) -> None:
        self.lines.append("")


class FakeEntry:
    def __init__(self, text: str = "") -> None:
        self._text = FakeXText(text)

    def getText(self) -> FakeXText:
        return self._text


class FakeGroup:
    def __init__(self, entries: dict[str, str] | None = None) -> None:
        self.entries: dict[str, FakeEntry] = {name.upper(): FakeEntry(text) for name, text in (entries or {}).items()}
        self.created: list[tuple[str, str, Any]] = []

    def hasByName(self, name: str) -> bool:
        return name.upper() in self.entries

    def getByName(self, name: str) -> FakeEntry:
        return self.entries[name.upper()]

    def getElementNames(self) -> list[str]:
        return list(self.entries)

    def getCount(self) -> int:
        return len(self.entries)

    def insertNewByName(self, name: str, title: str, rng: Any) -> FakeEntry:
        self.created.append((name, title, rng))
        entry = FakeEntry(getattr(rng, "text", ""))
        self.entries[name.upper()] = entry
        return entry

    def removeByName(self, name: str) -> None:
        del self.entries[name.upper()]


class FakeContainer:
    def __init__(self, groups: dict[str, FakeGroup] | None = None) -> None:
        self.groups: dict[str, FakeGroup] = groups or {"standard": FakeGroup({"A": "Attention:\n"}), "mytexts": FakeGroup()}

    def hasByName(self, name: str) -> bool:
        return name in self.groups

    def getByName(self, name: str) -> FakeGroup:
        return self.groups[name]

    def getElementNames(self) -> list[str]:
        return list(self.groups)

    def insertNewByName(self, name: str) -> FakeGroup:
        group = FakeGroup()
        self.groups[name] = group
        return group

    def removeByName(self, name: str) -> None:
        del self.groups[name]


class FakeComponentCtx:
    def __init__(self, container: FakeContainer) -> None:
        self._container = container

    def getServiceManager(self) -> Any:
        container = self._container
        return SimpleNamespace(createInstanceWithContext=lambda name, _ctx: container)


def _ctx(container: FakeContainer) -> Any:
    doc_text = FakeXText("doc body")
    doc = SimpleNamespace(getText=lambda: doc_text)
    return SimpleNamespace(ctx=FakeComponentCtx(container), doc=doc)


def test_groups_and_list():
    container = FakeContainer()
    ctx = _ctx(container)
    result = AutoTextGroups().execute(ctx)
    assert result["status"] == "ok"
    assert {"name": "standard", "entries": 1} in result["groups"]
    assert AutoTextList().execute(ctx, group="standard") == {"status": "ok", "group": "standard", "entries": ["A"]}
    missing = AutoTextList().execute(ctx, group="nope")
    assert missing["status"] == "error"
    assert missing["code"] == "AUTOTEXT_GROUP_NOT_FOUND"


def test_get_entry_and_missing_entry():
    ctx = _ctx(FakeContainer())
    assert AutoTextGet().execute(ctx, group="standard", name="a")["text"] == "Attention:\n"
    missing = AutoTextGet().execute(ctx, group="standard", name="ZZZ")
    assert missing["code"] == "AUTOTEXT_ENTRY_NOT_FOUND"


def test_group_create_and_delete():
    container = FakeContainer()
    ctx = _ctx(container)
    assert AutoTextGroupCreate().execute(ctx, name="mine")["status"] == "ok"
    assert "mine" in container.groups
    assert AutoTextGroupCreate().execute(ctx, name="mine")["code"] == "AUTOTEXT_GROUP_EXISTS"
    assert AutoTextGroupDelete().execute(ctx, name="mine")["status"] == "ok"
    assert "mine" not in container.groups
    assert AutoTextGroupDelete().execute(ctx, name="mine")["code"] == "AUTOTEXT_GROUP_NOT_FOUND"


def test_create_from_text_fills_entry_paragraphs():
    container = FakeContainer()
    ctx = _ctx(container)
    result = AutoTextCreate().execute(ctx, group="mytexts", name="Greet", text="line one\nline two")
    assert result["status"] == "ok", result
    assert result["text"] == "line one\nline two"
    group = container.groups["mytexts"]
    _name, _title, rng = group.created[0]
    # Text path starts from a collapsed doc cursor, not a selection range.
    assert not hasattr(rng, "text")
    assert group.getByName("greet").getText().getString() == "line one\nline two"


def test_create_from_selection_uses_range_and_rejects_duplicate():
    container = FakeContainer()
    ctx = _ctx(container)
    selection = SimpleNamespace(text="selected body", getString=lambda: "selected body")
    with patch("plugin.writer.specialized.autotext.require_selection_range", return_value=selection):
        result = AutoTextCreate().execute(ctx, group="mytexts", name="Picked", from_selection=True)
    assert result["status"] == "ok", result
    assert result["text"] == "selected body"
    assert container.groups["mytexts"].created[0][2] is selection
    duplicate = AutoTextCreate().execute(ctx, group="mytexts", name="picked", text="again")
    assert duplicate["code"] == "AUTOTEXT_ENTRY_EXISTS"


def test_create_without_text_or_selection_errors():
    ctx = _ctx(FakeContainer())
    result = AutoTextCreate().execute(ctx, group="mytexts", name="Empty")
    assert result["code"] == "INVALID_PARAM"


def test_insert_writes_entry_paragraphs_at_cursor():
    container = FakeContainer({"mytexts": FakeGroup({"Sig": "regards\nthe team"})})
    ctx = _ctx(container)
    target_text = FakeXText("existing")
    cursor = FakeCursor(target_text)

    def fake_insert_at_target(_ctx: Any, _kwargs: Any, insert: Any, *, what: str) -> tuple[None, bool]:
        insert(cursor)
        return None, False

    with patch("plugin.writer.specialized.autotext.insert_at_target", side_effect=fake_insert_at_target):
        result = AutoTextInsert().execute(ctx, group="mytexts", name="sig", target="end")
    assert result["status"] == "ok", result
    assert result["text"] == "regards\nthe team"
    assert target_text.lines == ["existingregards", "the team"]
