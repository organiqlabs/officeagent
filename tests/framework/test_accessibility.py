# WriterAgent - tests for plugin.framework.accessibility.
from __future__ import annotations

from typing import Any

from plugin.framework.accessibility import (
    accessible_context_of,
    accessible_info,
    accessible_text_of,
    find_accessible_context,
    iter_accessible_contexts,
)


class FakeCtx:
    def __init__(self, role: int = 0, name: str = "", description: str = "", children: list[Any] | None = None, broken_child_indexes: set[int] | None = None) -> None:
        self._role = role
        self._name = name
        self._description = description
        self._children = children or []
        self._broken = broken_child_indexes or set()

    def getAccessibleRole(self) -> int:
        return self._role

    def getAccessibleName(self) -> str:
        return self._name

    def getAccessibleDescription(self) -> str:
        return self._description

    def getAccessibleChildCount(self) -> int:
        return len(self._children)

    def getAccessibleChild(self, index: int) -> Any:
        if index in self._broken:
            raise RuntimeError("dead child")
        return self._children[index]


class FakeControl:
    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def getAccessibleContext(self) -> Any:
        return self._ctx


def _names(root: Any, **kwargs: Any) -> list[str]:
    return [accessible_info(ctx)["name"] for ctx in iter_accessible_contexts(root, **kwargs)]


def test_walk_is_depth_first_and_bounded_by_depth():
    leaf = FakeCtx(name="leaf")
    mid = FakeCtx(name="mid", children=[leaf])
    root_ctx = FakeCtx(name="root", children=[mid, FakeCtx(name="sibling")])
    assert _names(FakeControl(root_ctx)) == ["root", "mid", "leaf", "sibling"]
    assert _names(FakeControl(root_ctx), max_depth=1) == ["root", "mid", "sibling"]
    assert _names(FakeControl(root_ctx), max_nodes=2) == ["root", "mid"]


def test_walk_skips_broken_children():
    root_ctx = FakeCtx(name="root", children=[FakeCtx(name="a"), FakeCtx(name="b")], broken_child_indexes={0})
    assert _names(FakeControl(root_ctx)) == ["root", "b"]


def test_context_root_and_missing_context():
    ctx = FakeCtx(name="root", children=[FakeCtx(name="kid")])
    assert _names(ctx) == ["root", "kid"]
    assert _names(object()) == []
    assert accessible_context_of(object()) is None


def test_accessible_info_defaults_on_raising_context():
    class RaisingCtx:
        def getAccessibleRole(self) -> int:
            raise RuntimeError("gone")

        def getAccessibleName(self) -> str:
            raise RuntimeError("gone")

        def getAccessibleDescription(self) -> str:
            raise RuntimeError("gone")

    assert accessible_info(RaisingCtx()) == {"role": -1, "name": "", "description": ""}


def test_find_by_role_and_name():
    target = FakeCtx(role=50, name="scroll")
    root_ctx = FakeCtx(role=1, name="root", children=[FakeCtx(role=2, name="other"), target])
    control = FakeControl(root_ctx)
    assert find_accessible_context(control, role=50) is target
    assert find_accessible_context(control, name="scroll") is target
    assert find_accessible_context(control, role=50, name="nope") is None


def test_accessible_text_of_text_context():
    class TextCtx(FakeCtx):
        def getText(self) -> str:
            return "hello text"

    ctx = TextCtx(name="t")
    assert accessible_text_of(FakeControl(ctx)) == "hello text"
    assert accessible_text_of(FakeControl(FakeCtx(name="plain"))) is None
    assert accessible_text_of(object()) is None


def test_rich_vscroll_finder_reuses_walk():
    from plugin.chatbot.rich_text_control import _rich_vscroll_accessible

    class ScrollCtx(FakeCtx):
        def setCurrentValue(self, value: float) -> None:
            pass

    scroll = ScrollCtx(role=50, name="scroll")
    root_ctx = FakeCtx(role=1, name="root", children=[FakeCtx(role=50, name="no-value"), scroll])
    assert _rich_vscroll_accessible(FakeControl(root_ctx)) is scroll
    assert _rich_vscroll_accessible(FakeControl(FakeCtx(name="root"))) is None
