# WriterAgent - tests for plugin.draw.custom_presentations with fake UNO objects.
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from plugin.draw.custom_presentations import (
    CustomPresentationAddSlide,
    CustomPresentationCreate,
    CustomPresentationDelete,
    CustomPresentationList,
    CustomPresentationRemoveSlide,
)


class FakePage:
    def __init__(self, name: str) -> None:
        self._name = name

    def getName(self) -> str:
        return self._name

    def __eq__(self, other: Any) -> bool:
        return self is other


class FakePages:
    def __init__(self, names: list[str]) -> None:
        self.pages = [FakePage(n) for n in names]

    def getCount(self) -> int:
        return len(self.pages)

    def getByIndex(self, index: int) -> FakePage:
        return self.pages[index]


class FakeShow:
    def __init__(self) -> None:
        self.pages: list[FakePage] = []

    def getCount(self) -> int:
        return len(self.pages)

    def getByIndex(self, index: int) -> FakePage:
        return self.pages[index]

    def insertByIndex(self, index: int, page: FakePage) -> None:
        self.pages.insert(index, page)

    def removeByIndex(self, index: int) -> None:
        del self.pages[index]


class FakeContainer:
    def __init__(self) -> None:
        self.shows: dict[str, FakeShow] = {}

    def createInstance(self) -> FakeShow:
        return FakeShow()

    def hasByName(self, name: str) -> bool:
        return name in self.shows

    def getByName(self, name: str) -> FakeShow:
        return self.shows[name]

    def getElementNames(self) -> list[str]:
        return list(self.shows)

    def insertByName(self, name: str, show: FakeShow) -> None:
        self.shows[name] = show

    def removeByName(self, name: str) -> None:
        del self.shows[name]


def _ctx() -> tuple[Any, FakeContainer, FakePages]:
    pages = FakePages(["Intro", "Agenda", "End"])
    container = FakeContainer()
    doc = SimpleNamespace(getDrawPages=lambda: pages, getCustomPresentations=lambda: container)
    return SimpleNamespace(doc=doc), container, pages


def test_create_defaults_to_all_slides_and_list_describes():
    ctx, container, _pages = _ctx()
    created = CustomPresentationCreate().execute(ctx, name="Full")
    assert created["status"] == "ok", created
    assert created["slides"] == ["Intro", "Agenda", "End"]
    assert created["slide_indexes"] == [0, 1, 2]
    listed = CustomPresentationList().execute(ctx)
    assert listed["shows"] == [{"name": "Full", "slides": ["Intro", "Agenda", "End"], "slide_indexes": [0, 1, 2]}]
    assert "Full" in container.shows


def test_create_subset_order_and_validation():
    ctx, _container, _pages = _ctx()
    created = CustomPresentationCreate().execute(ctx, name="Short", slides=[2, 0])
    assert created["slides"] == ["End", "Intro"]
    assert created["slide_indexes"] == [2, 0]
    assert CustomPresentationCreate().execute(ctx, name="Short")["code"] == "CUSTOM_PRESENTATION_EXISTS"
    assert CustomPresentationCreate().execute(ctx, name="Bad", slides=[3])["code"] == "SLIDE_INDEX_OUT_OF_RANGE"
    assert CustomPresentationCreate().execute(ctx, name="Bad", slides=[])["code"] == "INVALID_PARAM"


def test_add_and_remove_slide_positions():
    ctx, _container, _pages = _ctx()
    CustomPresentationCreate().execute(ctx, name="Show", slides=[0])
    added = CustomPresentationAddSlide().execute(ctx, name="Show", page=2, position=0)
    assert added["slides"] == ["End", "Intro"], added
    appended = CustomPresentationAddSlide().execute(ctx, name="Show", page=1)
    assert appended["slide_indexes"] == [2, 0, 1]
    assert CustomPresentationAddSlide().execute(ctx, name="Show", page=1, position=9)["code"] == "POSITION_OUT_OF_RANGE"
    removed = CustomPresentationRemoveSlide().execute(ctx, name="Show", position=0)
    assert removed["slides"] == ["Intro", "Agenda"]
    assert CustomPresentationRemoveSlide().execute(ctx, name="Show", position=2)["code"] == "POSITION_OUT_OF_RANGE"


def test_delete_and_missing_show():
    ctx, container, _pages = _ctx()
    CustomPresentationCreate().execute(ctx, name="Gone")
    assert CustomPresentationDelete().execute(ctx, name="Gone")["status"] == "ok"
    assert container.shows == {}
    missing = CustomPresentationDelete().execute(ctx, name="Gone")
    assert missing["code"] == "CUSTOM_PRESENTATION_NOT_FOUND"
    missing_add = CustomPresentationAddSlide().execute(ctx, name="Gone", page=0)
    assert missing_add["code"] == "CUSTOM_PRESENTATION_NOT_FOUND"


def test_unavailable_without_custom_presentations():
    ctx = SimpleNamespace(doc=SimpleNamespace(getDrawPages=lambda: FakePages(["A"])))
    result = CustomPresentationList().execute(ctx)
    assert result["code"] == "CUSTOM_PRESENTATION_UNAVAILABLE"
