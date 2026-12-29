# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for per-document math-hints storage (plugin/doc/math_hints.py)."""

from types import SimpleNamespace

from plugin.doc.math_hints import MATH_HINTS_PROPERTY, read_math_hints, write_math_hints


class _FakeUdp:
    def __init__(self):
        self.props: dict[str, object] = {}
        self.removed: list[str] = []

    def getPropertySetInfo(self):
        return SimpleNamespace(hasPropertyByName=lambda name: name in self.props)

    def addProperty(self, name, _attrs, initial):
        self.props[name] = initial

    def setPropertyValue(self, name, value):
        assert name in self.props
        self.props[name] = value

    def getPropertyValue(self, name):
        return self.props[name]

    def removeProperty(self, name):
        self.removed.append(name)
        del self.props[name]


def _doc(udp):
    props = SimpleNamespace(UserDefinedProperties=udp)
    return SimpleNamespace(getDocumentProperties=lambda: props)


def test_read_unset_hints_is_none():
    assert read_math_hints(_doc(_FakeUdp())) is None


def test_write_then_read_round_trips_stripped():
    udp = _FakeUdp()
    stored = write_math_hints(_doc(udp), "  use \\bm{} for bold vectors  ")
    assert stored == r"use \bm{} for bold vectors"
    assert read_math_hints(_doc(udp)) == r"use \bm{} for bold vectors"
    assert udp.props[MATH_HINTS_PROPERTY] == r"use \bm{} for bold vectors"


def test_write_empty_removes_property():
    udp = _FakeUdp()
    doc = _doc(udp)
    write_math_hints(doc, "x+1")
    assert write_math_hints(doc, "   ") is None
    assert udp.removed == [MATH_HINTS_PROPERTY]
    assert read_math_hints(doc) is None


def test_write_empty_when_unset_is_noop():
    udp = _FakeUdp()
    assert write_math_hints(_doc(udp), "") is None
    assert udp.removed == []
