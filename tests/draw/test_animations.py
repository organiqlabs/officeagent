# WriterAgent - tests for plugin.draw.animations with fake animation nodes.
from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from plugin.draw.animations import SlideAnimationAdd, SlideAnimationClear, SlideAnimationGet


class FakeEnum:
    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)

    def hasMoreElements(self) -> bool:
        return bool(self._items)

    def nextElement(self) -> Any:
        return self._items.pop(0)


class FakeNode:
    def __init__(self, service: str) -> None:
        self._service = service
        self.children: list[FakeNode] = []
        self.UserData: tuple[Any, ...] = ()
        self.Duration: Any = None
        self.Target: Any = None

    def getSupportedServiceNames(self) -> tuple[str, ...]:
        return (self._service,)

    def createEnumeration(self) -> FakeEnum:
        return FakeEnum(self.children)

    def appendChild(self, node: FakeNode) -> None:
        self.children.append(node)

    def removeChild(self, node: FakeNode) -> None:
        self.children.remove(node)


class FakeShape:
    def getPropertyValue(self, prop: str) -> str:
        return "Rect" if prop == "Name" else ""


class FakePage:
    def __init__(self, root: FakeNode) -> None:
        self._root = root

    def getAnimationNode(self) -> FakeNode:
        return self._root


def _setup() -> tuple[Any, FakeNode, FakeShape, list[FakeNode]]:
    root = FakeNode("com.sun.star.animations.ParallelTimeContainer")
    root.UserData = (SimpleNamespace(Name="node-type", Value=5),)
    page = FakePage(root)
    shape = FakeShape()
    created: list[FakeNode] = []

    def create_node(_service: str, _ctx: Any) -> FakeNode:
        node = FakeNode(_service)
        created.append(node)
        return node

    smgr = SimpleNamespace(createInstanceWithContext=create_node)
    component_ctx = SimpleNamespace(getServiceManager=lambda: smgr)
    ctx = SimpleNamespace(doc=object(), ctx=component_ctx, active_page_index=0)
    bridge = SimpleNamespace(resolve_page=lambda _page, active_page_index=None: (page, 0))
    patches = (
        patch("plugin.draw.animations.DrawBridge", return_value=bridge),
        patch("plugin.draw.animations._lookup_ref", return_value=(0, shape, None, None)),
        patch("plugin.draw.animations.WriterCompoundUndo", lambda _doc, _title: nullcontext()),
    )
    return ctx, root, shape, created, patches


def _run(tool: Any, setup: tuple[Any, ...], **kwargs: Any) -> dict[str, Any]:
    ctx, _root, _shape, _created, patches = setup
    for p in patches:
        p.start()
    try:
        return tool.execute(ctx, **kwargs)
    finally:
        for p in patches:
            p.stop()


def test_get_empty_tree_reports_root():
    setup = _setup()
    result = _run(SlideAnimationGet(), setup, page=0)
    assert result["status"] == "ok", result
    assert result["animation"]["type"] == "ParallelTimeContainer"
    assert result["animation"]["node_type"] == 5
    assert "children" not in result["animation"]


def test_add_fade_in_builds_sequence_parallel_leaf():
    setup = _setup()
    _ctx, root, shape, created, _patches = setup
    result = _run(SlideAnimationAdd(), setup, shape="Rect", page=0, effect="fade_in", duration_s=1.25)
    assert result["status"] == "ok", result
    assert result["target"] == "Rect"
    seq = root.children[0]
    assert seq._service.endswith("SequenceTimeContainer")
    leaf = seq.children[0].children[0]
    assert leaf._service.endswith("AnimateSet")
    assert leaf.Target is shape
    assert leaf.AttributeName == "Opacity"
    assert leaf.From == 0.0 and leaf.To == 1.0
    assert leaf.Duration == 1.25

    # Second add reuses the same main sequence.
    _run(SlideAnimationAdd(), setup, shape="Rect", page=0, effect="appear")
    assert len(root.children) == 1
    assert len(seq.children) == 2
    appear_leaf = seq.children[1].children[0]
    assert appear_leaf.AttributeName == "Visibility"
    assert appear_leaf.Values == (True,)


def test_get_describes_built_tree_with_target():
    setup = _setup()
    _run(SlideAnimationAdd(), setup, shape="Rect", page=0, effect="fade_out", duration_s=0.5)
    result = _run(SlideAnimationGet(), setup, page=0)
    leaf = result["animation"]["children"][0]["children"][0]["children"][0]
    assert leaf["type"] == "AnimateSet"
    assert leaf["attribute_name"] == "Opacity"
    assert leaf["from"] == 1.0 and leaf["to"] == 0.0
    assert leaf["duration"] == 0.5
    assert leaf["target"] == "Rect"


def test_clear_removes_root_children():
    setup = _setup()
    _run(SlideAnimationAdd(), setup, shape="Rect", page=0, effect="fade_in")
    result = _run(SlideAnimationClear(), setup, page=0)
    assert result["status"] == "ok", result
    assert result["removed"] == 1
    after = _run(SlideAnimationGet(), setup, page=0)
    assert "children" not in after["animation"]


def test_add_validation():
    setup = _setup()
    assert _run(SlideAnimationAdd(), setup, shape="Rect", effect="spin")["code"] == "INVALID_PARAM"
    assert _run(SlideAnimationAdd(), setup, shape="Rect", effect="fade_in", duration_s=0)["code"] == "INVALID_PARAM"
    assert _run(SlideAnimationAdd(), setup, shape="Rect", effect="fade_in", duration_s="slow")["code"] == "INVALID_PARAM"
