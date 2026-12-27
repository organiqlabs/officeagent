# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Bounded walks of UNO accessibility trees (``XAccessibleContext``).

Toolkit controls expose their widget tree as accessible contexts:
``getAccessibleContext()`` on the control, then ``getAccessibleChild`` /
``getAccessibleChildCount`` down the tree, with role/name/description per
node and text through ``XAccessibleText``. Tree sizes vary wildly (a
table cell forest vs a scroll bar), so every walk here is depth- and
node-bounded, and a child that throws is skipped instead of aborting
the walk: these lookups are best-effort UI probes, and one broken peer
must not lose the rest of the tree.
"""

from __future__ import annotations

from typing import Any, Iterator

from plugin.framework.errors import uno_read

DEFAULT_MAX_DEPTH = 6
DEFAULT_MAX_NODES = 512


def accessible_context_of(obj: Any) -> Any | None:
    """The ``XAccessibleContext`` for *obj*, or None when it has none."""
    if obj is None or not hasattr(obj, "getAccessibleContext"):
        return None
    return uno_read(lambda: obj.getAccessibleContext(), None)


def accessible_info(ctx: Any) -> dict[str, Any]:
    """Role/name/description of one context; unreadable fields keep defaults."""
    return {
        "role": uno_read(lambda: int(ctx.getAccessibleRole()), -1),
        "name": uno_read(lambda: str(ctx.getAccessibleName() or ""), ""),
        "description": uno_read(lambda: str(ctx.getAccessibleDescription() or ""), ""),
    }


def iter_accessible_contexts(root: Any, *, max_depth: int = DEFAULT_MAX_DEPTH, max_nodes: int = DEFAULT_MAX_NODES) -> Iterator[Any]:
    """Yield accessible contexts under *root* depth-first, bounded.

    *root* may be a control (its context is the first yield) or a context
    itself. Nodes at *max_depth* are yielded but not descended into, and
    at most *max_nodes* contexts are yielded in total.
    """
    start = accessible_context_of(root)
    if start is None and root is not None and hasattr(root, "getAccessibleRole"):
        start = root
    if start is None:
        return
    stack: list[tuple[Any, int]] = [(start, 0)]
    yielded = 0
    while stack and yielded < max_nodes:
        ctx, depth = stack.pop()
        if ctx is None:
            continue
        yielded += 1
        yield ctx
        if depth >= max_depth:
            continue
        count = uno_read(lambda: int(ctx.getAccessibleChildCount()), 0)
        children: list[Any] = []
        for index in range(count):
            child = uno_read(lambda i=index: ctx.getAccessibleChild(i), None)
            if child is not None:
                children.append(child)
        stack.extend((child, depth + 1) for child in reversed(children))


def find_accessible_context(root: Any, *, role: int | None = None, name: str | None = None, max_depth: int = DEFAULT_MAX_DEPTH, max_nodes: int = DEFAULT_MAX_NODES) -> Any | None:
    """First context under *root* matching the given role and/or name."""
    for ctx in iter_accessible_contexts(root, max_depth=max_depth, max_nodes=max_nodes):
        info = accessible_info(ctx)
        if role is not None and info["role"] != role:
            continue
        if name is not None and info["name"] != name:
            continue
        return ctx
    return None


def accessible_text_of(obj: Any) -> str | None:
    """Text of an ``XAccessibleText`` object/context, or None when unsupported."""
    ctx = accessible_context_of(obj)
    if ctx is None and obj is not None and hasattr(obj, "getText"):
        ctx = obj
    if ctx is None or not hasattr(ctx, "getText"):
        return None
    return uno_read(lambda: str(ctx.getText()), None)
