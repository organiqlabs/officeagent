# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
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

"""AST guards for documented scripting invariants (plugin/scripting/AGENTS.md).

Three one-copy-away invariants, each with a single correct instance today and
no test pinning it:

- Host values a script must not read/set (active sandbox policy, SandboxRun,
  named-scripts executor) live in ``context_store`` closures whose ContextVar
  holds only an opaque key (``policy.py:398``). A direct
  ``ContextVar[SandboxPolicy]`` (or assignment to a module attribute) would be
  script-readable — the sandbox audit hook decides by who asks, not by a flag a
  script can flip.
- ``DANGEROUS_MODULES`` has one owner (``_modules.py``); ``import_policy.py``
  imports it. A second copy in ``sandbox.py`` (or anywhere) would diverge
  silently from the engine's blocklist.
- Worker/editor pickle reads must pass ``ipc.DEFAULT_MAX_PAYLOAD_BYTES``
  explicitly; ``read_frame_payload`` defaults to the cap, but the explicit
  pass is the documented contract for worker, harness, generated RPC,
  ppt-master child IPC, and the compute-service stdio loop.
"""

from __future__ import annotations

import ast
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_EXECUTOR = _REPO / "plugin" / "contrib" / "compiled_python_executor"
_SCRIPTING = _REPO / "plugin" / "scripting"

# Host-value types that must never sit directly in a ContextVar or module attribute.
_HOST_VALUE_TYPES = frozenset({"SandboxPolicy", "Policy", "SandboxRun", "Executor"})


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (SyntaxError, UnicodeDecodeError):
        return None


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _type_names(node: ast.AST | None) -> set[str]:
    """Bare names appearing in a subscript/annotation expression."""
    names: set[str] = set()
    if node is None:
        return names
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            names.add(sub.id)
        elif isinstance(sub, ast.Attribute):
            names.add(sub.attr)
        elif isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            names.update(part.strip() for part in sub.value.replace("[", " ").replace("]", " ").replace(",", " ").split())
    return names


def test_host_values_never_in_direct_contextvars() -> None:
    failures: list[str] = []
    for pkg in (_EXECUTOR, _SCRIPTING):
        for path in sorted(pkg.rglob("*.py")):
            tree = _parse(path)
            if tree is None:
                continue
            rel = path.relative_to(_REPO).as_posix()
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or _call_name(node) != "ContextVar":
                    continue
                # context_store's own holder must hold object/None, never a host value.
                type_names = set()
                for kw in node.keywords:
                    if kw.arg == "default":
                        type_names.update(_type_names(kw.value))
                # Subscript annotation on the enclosing AnnAssign is checked below;
                # a bare ContextVar(...) call without host types is fine.
                if type_names & _HOST_VALUE_TYPES:
                    failures.append(f"{rel}:{node.lineno}: ContextVar default holds a host value {sorted(type_names & _HOST_VALUE_TYPES)}; use context_store() so scripts cannot read/set it")
            for node in ast.walk(tree):
                if isinstance(node, ast.AnnAssign) and isinstance(node.value, ast.Call) and _call_name(node.value) == "ContextVar":
                    ann_names = _type_names(node.annotation)
                    if ann_names & _HOST_VALUE_TYPES:
                        rel2 = rel
                        failures.append(f"{rel2}:{node.lineno}: ContextVar annotated with host value type {sorted(ann_names & _HOST_VALUE_TYPES)}; use context_store() so scripts cannot read/set it")
    assert not failures, "Host values in direct ContextVars:\n" + "\n".join(failures)


def test_dangerous_modules_single_owner() -> None:
    failures: list[str] = []
    owner = _EXECUTOR / "_modules.py"
    for path in sorted(_SCRIPTING.rglob("*.py")):
        if path == owner:
            continue
        tree = _parse(path)
        if tree is None:
            continue
        rel = path.relative_to(_REPO).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "DANGEROUS_MODULES":
                        failures.append(f"{rel}:{node.lineno}: second DANGEROUS_MODULES definition; the single owner is plugin/contrib/compiled_python_executor/_modules.py (import it, do not copy it)")
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "DANGEROUS_MODULES":
                failures.append(f"{rel}:{node.lineno}: second DANGEROUS_MODULES definition; the single owner is plugin/contrib/compiled_python_executor/_modules.py (import it, do not copy it)")
    # sandbox.py is Flatpak wrapping only: it must not define or import the blocklist.
    sandbox = _parse(_SCRIPTING / "sandbox.py")
    assert sandbox is not None
    for node in ast.walk(sandbox):
        if isinstance(node, ast.ImportFrom) and node.module and "compiled_python_executor" in node.module:
            failures.append(f"plugin/scripting/sandbox.py:{node.lineno}: sandbox.py imports the executor package; it is Flatpak wrapping only (LibreHarper ships it without the executor)")
        if isinstance(node, ast.Import):
            for alias in node.names:
                if "compiled_python_executor" in alias.name:
                    failures.append(f"plugin/scripting/sandbox.py:{node.lineno}: sandbox.py imports the executor package; it is Flatpak wrapping only (LibreHarper ships it without the executor)")
    assert not failures, "DANGEROUS_MODULES ownership:\n" + "\n".join(failures)


def test_pickle_reads_pass_explicit_payload_cap() -> None:
    failures: list[str] = []
    for path in sorted(_SCRIPTING.rglob("*.py")):
        tree = _parse(path)
        if tree is None:
            continue
        rel = path.relative_to(_REPO).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _call_name(node) != "read_frame_payload":
                continue
            has_cap = any(kw.arg == "max_payload_bytes" for kw in node.keywords)
            if not has_cap:
                failures.append(f"{rel}:{node.lineno}: read_frame_payload without max_payload_bytes; worker/harness/RPC reads must pass ipc.DEFAULT_MAX_PAYLOAD_BYTES explicitly")
    assert not failures, "Uncapped pickle reads:\n" + "\n".join(failures)
