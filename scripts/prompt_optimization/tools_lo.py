# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu (modifications and relicensing)
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Headless LibreOffice backend for prompt_optimization eval.

One soffice process; all UNO runs on the backend worker thread via ``LOBackend.call``
(``-j`` is ThreadPoolExecutor in this process — do not ProcessPool one soffice).
Eval tools use ``bypass_thread_guard=True`` because the backend worker
thread is not ``threading.main_thread()``. Do not route through ``main.call``
(no VCL pump here → deadlock, same family as issue #402). Do not set
``WRITERAGENT_TESTING=1`` (MainThread would go inline on the wrong thread).

``get_ctx()`` is pinned to the remote office context for the life of the
backend (``set_fallback_ctx``). Each queued ``call`` activates that caller's
document on the backend desktop so ``host_rpc`` / ``get_active_document`` see it.
The warm-child pipe lock (``WarmChild._io_lock``) still serializes a whole script.
"""
from __future__ import annotations

import glob
import json
import os
import queue
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

from oracles import LO_ALT_RENDERING

# Sentinel for "no fallback installed yet" (``None`` is a real previous value).
_FALLBACK_UNSET: Any = object()

FACTORY_URLS = {
    "writer": "private:factory/swriter",
    "draw": "private:factory/sdraw",
    "calc": "private:factory/scalc",
}


def _repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def ensure_plugin_manifest(root: str | None = None) -> None:
    """Generate plugin/_manifest.py if it is missing.

    plugin.framework.config_schema binds MODULES at import. A fresh worktree
    has no _manifest.py (it is gitignored), so that import would leave
    CONFIG_DEFAULTS empty and later get_config calls fail with
    "Missing config key". Call this before any plugin import.
    """
    root = root or _repo_root()
    if os.path.isfile(os.path.join(root, "plugin", "_manifest.py")):
        return
    subprocess.run(
        [sys.executable, os.path.join(root, "scripts", "generate_manifest.py")],
        check=True,
        cwd=root,
    )


def _rebind_config_schema_if_empty() -> None:
    """If config_schema was imported before the manifest existed, reload it."""
    try:
        from plugin.framework import config_schema
    except ImportError:
        return
    if config_schema.MODULES:
        return
    import importlib
    import plugin._manifest as manifest

    importlib.reload(manifest)
    config_schema.set_manifest_modules(manifest.MODULES)



def _ensure_lo_python_path() -> None:
    lo_paths = [
        "/usr/lib/python3.14/site-packages",
        "/usr/lib/libreoffice/program",
    ]
    for base in ("/usr/lib/python3*/dist-packages", "/usr/lib/python3*/site-packages"):
        lo_paths.extend(glob.glob(base))
    for p in lo_paths:
        if p not in sys.path and os.path.exists(p):
            sys.path.append(p)



class LOBackend:
    """One headless soffice, its worker thread, and per-caller documents.

    All state lives on the instance, so tests can drive a fake backend
    without touching module globals. ``default_backend`` below is the shared
    instance the module-level eval helpers use; scripts that need isolation
    can construct their own ``LOBackend()``.
    """

    def __init__(self) -> None:
        self.queue: queue.Queue[Any] = queue.Queue()
        self.thread: threading.Thread | None = None
        self.ctx: Any = None
        self.desktop: Any = None
        # Keyed by caller thread id (stashed in ``call``) so parallel model
        # threads do not share a document. Each example still close+recreates.
        self.docs: dict[int, Any] = {}
        self.kinds: dict[int, str] = {}
        self.proc = None  # headless soffice process, for cleanup
        self.log_path: str | None = None
        self.retained_log = False
        self.user_dir: str | None = None
        # Thread-local on the LO worker: current caller's thread id.
        self._caller_tid_ctx = threading.local()
        # Previous fallback ctx so ``stop`` can put ``get_ctx()`` back.
        self.saved_fallback: Any = _FALLBACK_UNSET

    def caller_tid(self) -> int:
        if self.thread is not None and threading.get_ident() == self.thread.ident:
            return getattr(self._caller_tid_ctx, "tid", None) or threading.get_ident()
        return threading.get_ident()

    def documents(self) -> dict[int, Any]:
        """Snapshot of caller-thread-id -> document for this backend."""
        return dict(self.docs)

    def _install_fallback(self, ctx: Any) -> None:
        """Point ``get_ctx()`` at the remote office context until ``stop``.

        ``plugin.app.bootstrap`` stores the pipe context on the service
        registry and on ``QueueExecutor`` but does not call
        ``set_fallback_ctx``; without this, ``get_ctx()`` returns the local
        pyuno context and shape calls miss the headless desktop. The first
        install captures the previous fallback via ``set_fallback_ctx``'s
        return value so ``stop`` can restore it.
        """
        from plugin.framework.uno_context import set_fallback_ctx

        if self.saved_fallback is _FALLBACK_UNSET:
            self.saved_fallback = set_fallback_ctx(ctx)
        else:
            set_fallback_ctx(ctx)

    def _restore_fallback(self) -> None:
        """Undo ``_install_fallback`` if this backend installed a fallback."""
        if self.saved_fallback is _FALLBACK_UNSET:
            return
        from plugin.framework.uno_context import set_fallback_ctx

        saved = self.saved_fallback
        self.saved_fallback = _FALLBACK_UNSET
        set_fallback_ctx(saved)

    def _pin_caller_component(self) -> None:
        """Make ``Desktop.getCurrentComponent()`` this caller's document.

        ``host_rpc.execute_tool`` with no session id ignores the eval
        ``ToolContext`` and calls ``get_active_document(get_ctx())`` — the
        desktop's current component. The queue has one consumer, so
        activating ``docs[caller_tid]`` before the callable runs keeps that
        component stable until the task returns, including a nested host
        RPC on this thread. Hidden docs often have no container window;
        ``setActiveFrame`` is what updates the current component.
        """
        if self.desktop is None:
            return
        doc = self.docs.get(self.caller_tid())
        if doc is None:
            return
        controller = doc.getCurrentController()
        frame = controller.getFrame() if controller is not None else None
        if frame is None:
            raise RuntimeError("caller document has no frame; cannot pin Desktop current component")
        self.desktop.setActiveFrame(frame)

    def _bootstrap_headless(self):
        """Start LibreOffice in headless mode and return the component context."""
        self.retained_log = False
        base = os.environ.get("UNO_PATH", "")
        soffice = os.path.join(base, "soffice")
        if sys.platform.startswith("win"):
            soffice += ".exe"
        if not os.path.isabs(soffice) and not soffice.startswith(os.sep):
            soffice = shutil.which("soffice") or shutil.which("soffice.exe") or soffice
        random.seed()
        pipe_name = "uno" + str(random.random())[2:]
        accept = f"--accept=pipe,name={pipe_name};urp;"
        self.user_dir = tempfile.mkdtemp(prefix="wa-eval-lo-")
        # file:// URL for a private profile so we do not lock the interactive user profile.
        user_url = "file://" + self.user_dir.replace(os.sep, "/")
        log_file = tempfile.NamedTemporaryFile(prefix="wa-eval-soffice-", suffix=".log", mode="wb", delete=False)
        self.log_path = log_file.name
        try:
            proc = subprocess.Popen(
                [
                    soffice,
                    "--headless",
                    "--nologo",
                    "--nodefault",
                    "--norestore",
                    "--nolockcheck",
                    "--nofirststartwizard",
                    f"-env:UserInstallation={user_url}",
                    accept,
                ],
                stdout=log_file,
                stderr=log_file,
            )
        finally:
            log_file.close()
        print(f"headless soffice log: {self.log_path}", flush=True)
        self.proc = proc
        try:
            import uno
            from com.sun.star.connection import NoConnectException

            local_ctx = uno.getComponentContext()
            resolver = local_ctx.ServiceManager.createInstanceWithContext(
                "com.sun.star.bridge.UnoUrlResolver", local_ctx
            )
            url = f"uno:pipe,name={pipe_name};urp;StarOffice.ComponentContext"
            deadline = time.time() + 20
            while time.time() < deadline:
                try:
                    return resolver.resolve(url)
                except NoConnectException:
                    time.sleep(0.5)
            raise RuntimeError("Cannot connect to soffice server (headless).")
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
            raise

    def start(self):
        if self.thread is not None:
            return

        _ensure_lo_python_path()
        # Headless eval: skip menu-icon preload (no VCL pump). Do not set
        # WRITERAGENT_TESTING=1 — that would inline QueueExecutor on the wrong thread.
        os.environ.setdefault("WRITERAGENT_EVAL_HARNESS", "1")
        # officehelper is optional if uno is already importable (venv + python3-uno).
        try:
            import officehelper  # noqa: F401
        except ImportError:
            try:
                import uno  # noqa: F401
            except ImportError as exc:
                raise ImportError(
                    "Could not find officehelper or uno. Are you sure LibreOffice is installed? "
                    "You may need to run make ensure-uno or install python3-uno."
                ) from exc

        root = _repo_root()
        ensure_plugin_manifest(root)
        _rebind_config_schema_if_empty()

        self.ctx = self._bootstrap_headless()
        smgr = self.ctx.getServiceManager()
        self.desktop = smgr.createInstanceWithContext("com.sun.star.frame.Desktop", self.ctx)
        # After the remote context exists, before plugin bootstrap, so any
        # get_ctx() during startup is the office context rather than local pyuno.
        self._install_fallback(self.ctx)

        try:
            from plugin.main import bind
            from plugin.app import bootstrap

            bind()
            bootstrap(self.ctx)
        except Exception:
            # Bootstrap can fail after soffice is already up.
            try:
                self._cleanup()
            finally:
                self._restore_fallback()
            raise

        self.thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.thread.start()
        # Eval UNO lives on this thread, not threading.main_thread(). Designate it
        # so the thread guard and MainThread treat it as the UNO home thread
        # (inline on this thread — not main.call / VCL, not TESTING=1).
        from plugin.framework.queue_executor import Policy, main

        main.install(Policy.eval_harness, designated=self.thread)

    def stop(self):
        if self.thread is None:
            return
        self.call(self._cleanup, skip_office_check=True)
        self.queue.put(None)
        self.thread.join()
        self.thread = None
        from plugin.framework.queue_executor import Policy, main

        main.install(Policy.production, designated=None)
        # Remote context is gone with the pipe. Put get_ctx() back.
        self._restore_fallback()
        if self.user_dir:
            try:
                shutil.rmtree(self.user_dir, ignore_errors=True)
            except Exception:
                pass
            self.user_dir = None
        if self.log_path:
            if not self.retained_log:
                try:
                    os.remove(self.log_path)
                except OSError:
                    pass
            self.log_path = None

    def call(self, func, *args, skip_office_check: bool = False, **kwargs):
        # Shared bridge across model workers: if soffice already exited, every
        # sibling would see "Binary URP bridge already disposed". Fail clearly.
        # ``stop`` passes skip_office_check so ``_cleanup`` still queues and joins.
        if (
            not skip_office_check
            and self.proc is not None
            and self.proc.poll() is not None
        ):
            self.retained_log = True
            log_detail = ""
            if self.log_path:
                tail = ""
                try:
                    with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                        tail_lines = f.readlines()[-20:]
                        if tail_lines:
                            tail = "\n--- log tail ---\n" + "".join(tail_lines)
                except OSError:
                    pass
                log_detail = f" (log: {self.log_path}){tail}"
            raise RuntimeError(
                f"headless soffice exited (code={self.proc.returncode}){log_detail}; "
                "URP bridge is gone — stop the multi-model run or restart LOBackend"
            )
        if self.thread is not None and threading.get_ident() == self.thread.ident:
            return func(*args, **kwargs)
        caller_tid = threading.get_ident()
        evt = threading.Event()
        result_box = []

        def _task():
            self._caller_tid_ctx.tid = caller_tid
            try:
                # After the caller id is stashed, before the callable, so nested
                # host_rpc on this thread still sees this document.
                self._pin_caller_component()
                result_box.append((True, func(*args, **kwargs)))
            except Exception as e:
                result_box.append((False, e))
            finally:
                self._caller_tid_ctx.tid = None
            evt.set()

        self.queue.put(_task)
        evt.wait()
        success, res = result_box[0]
        if not success:
            raise res
        return res

    def _worker_loop(self):
        while True:
            task = self.queue.get()
            if task is None:
                break
            task()

    def _cleanup(self):
        for doc in list(self.docs.values()):
            try:
                doc.close(True)
            except Exception:
                pass
        self.docs.clear()
        self.kinds.clear()
        try:
            self.desktop.terminate()
        except Exception:
            pass
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                pass
            self.proc = None

    def current_kind(self) -> str:
        return self.kinds.get(self.caller_tid(), "writer")

    def _create_factory(self, kind: str):
        from com.sun.star.beans import PropertyValue

        url = FACTORY_URLS.get(kind) or FACTORY_URLS["writer"]
        hidden = PropertyValue()
        hidden.Name = "Hidden"
        hidden.Value = True
        return self.desktop.loadComponentFromURL(url, "_blank", 0, (hidden,))

    def reset_document(self, kind: str = "writer"):
        """Close the caller's doc and open a fresh factory document of ``kind``.

        Always private:factory — never reuse a dirty leftover or the interactive
        current document. Must run on the worker thread (via ``call``).
        """
        if self.thread is not None and threading.get_ident() != self.thread.ident:
            return self.call(self.reset_document, kind)
        tid = self.caller_tid()
        old = self.docs.pop(tid, None)
        if old is not None:
            try:
                old.close(True)
            except Exception:
                pass
        doc = self._create_factory(kind)
        self.docs[tid] = doc
        self.kinds[tid] = kind
        return doc

    def acquire_document(self, kind: str | None = None):
        if self.thread is not None and threading.get_ident() != self.thread.ident:
            return self.call(self.acquire_document, kind)
        tid = self.caller_tid()
        have = self.docs.get(tid)
        have_kind = self.kinds.get(tid)
        if have is not None and (kind is None or have_kind == kind):
            return have
        return self.reset_document(kind or "writer")


# Shared backend for the module-level eval helpers below and eval scripts.
default_backend = LOBackend()


def _tool_ctx(doc, doc_type: str = "writer"):
    from plugin.framework.tool import ToolContext
    from plugin.app import get_services

    return ToolContext(doc, default_backend.ctx, doc_type, get_services(), "eval")


def _coerce_calc_cell(raw: str) -> Any:
    text = (raw or "").strip()
    if text == "":
        return ""
    try:
        if "." in text:
            return float(text)
        return int(text)
    except ValueError:
        return text


def _parse_tsv_grid(text: str) -> list[list[Any]]:
    """Mirror CalcWorld TSV/CSV parse so string and lo start from the same grid."""
    grid: list[list[Any]] = []
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if "\t" in stripped:
            cells = [cell.strip() for cell in stripped.split("\t")]
        else:
            cells = [cell.strip() for cell in stripped.split(",") if cell.strip()]
        if cells:
            grid.append([_coerce_calc_cell(c) for c in cells])
    return grid


def _set_writer_text(content: str) -> None:
    doc = default_backend.acquire_document("writer")
    text = doc.getText()
    text.setString(content or "")


def _set_calc_tsv(content: str) -> None:
    doc = default_backend.acquire_document("calc")
    grid = _parse_tsv_grid(content)
    if not grid:
        return
    width = max(len(row) for row in grid)
    padded = [list(row) + [""] * (width - len(row)) for row in grid]
    sheet = doc.getSheets().getByIndex(0)
    rng = sheet.getCellRangeByPosition(0, 0, width - 1, len(padded) - 1)
    rng.setDataArray(tuple(tuple(row) for row in padded))


def _build_fixture(fixture: str) -> None:
    from toc_fixture import TOC_FIXTURE_ID, build_toc_fixture

    if fixture == TOC_FIXTURE_ID:
        def _do():
            doc = default_backend.acquire_document("writer")
            build_toc_fixture(doc, lambda name, args: _execute_lo_tool_impl(name, args))

        default_backend.call(_do)
    else:
        raise ValueError(f"Unknown fixture id: {fixture!r}")


def prepare_example(kind: str, initial_content: str, fixture: str = "") -> None:
    """Close leftover doc and create a fresh factory document for this example."""

    def _do():
        default_backend.reset_document(kind)
        if kind == "writer":
            _set_writer_text(initial_content)
        elif kind == "calc":
            _set_calc_tsv(initial_content)
        # draw: empty page from private:factory/sdraw
        if fixture:
            _build_fixture(fixture)

    default_backend.call(_do)


def _compact_writer_html(html: str) -> str:
    """Normalize Writer HTML so dataset substring checks survive LO export.

    LO XHTML pretty-prints (bulk_cleanup reject ``  ``), adds heading anchors
    (``<h1 data-lo-style=...><a id=...><span/></a>Introduction</h1>``), and may
    emit bold as ``<b>`` / font-weight instead of ``<strong>``. The first
    rendering is the document oracles score; the rest serve the dataset
    substring checks.
    """
    compact = re.sub(r">\s+<", "><", html or "")
    stripped = re.sub(r"<(/?)(\w+)(\s[^>]*)>", r"<\1\2>", compact)

    def _heading(match: re.Match[str]) -> str:
        level = match.group(1)
        text = re.sub(r"<[^>]+>", "", match.group(2))
        return f"<h{level}>{text.strip()}</h{level}>"

    headings = re.sub(r"<h([1-6])>(.*?)</h\1>", _heading, stripped, flags=re.IGNORECASE | re.DOTALL)
    parts = [compact, stripped, headings]
    if re.search(r"<b[\s>]|<strong[\s>]|font-weight\s*:\s*bold", compact, re.IGNORECASE):
        parts.append("<strong>")
    return LO_ALT_RENDERING.join(parts)


def get_content_as_html() -> str:
    """Return the Writer document as HTML (for eval judge). Empty string if export fails."""

    def _do():
        try:
            doc = default_backend.acquire_document()
            from plugin.app import get_tools

            ctx = _tool_ctx(doc, "writer")
            res = get_tools().execute_unguarded(
                "get_content",
                ctx,
                scope="full",
            )
            if isinstance(res, dict) and res.get("status") == "ok":
                return _compact_writer_html(res.get("content", "") or "")
            return ""
        except Exception:
            return ""

    return default_backend.call(_do)


def _read_sheet_cells(doc) -> tuple[list[list[Any]], dict[str, str]]:
    """Read grid values and formulas anchored at A1.

    Uses gotoEndOfUsedArea rather than gotoStartOfUsedArea (cursuno.cxx
    ScCellCursorObj::gotoStartOfUsedArea / GetDataStart) because the data-start
    corner drops leading empty rows and columns, breaking A1 indexing.
    The returned ``formulas`` dict matches CalcWorld.snapshot().
    """
    from plugin.calc.address_utils import index_to_column

    sheet = doc.getSheets().getByIndex(0)
    cursor = sheet.createCursor()
    cursor.gotoEndOfUsedArea(False)
    end = cursor.getRangeAddress()
    rng = sheet.getCellRangeByPosition(0, 0, end.EndColumn, end.EndRow)
    raw = rng.getDataArray()
    grid: list[list[Any]] = []
    for row in raw or ():
        out_row = []
        for cell in row:
            if isinstance(cell, (int, float)) and not isinstance(cell, bool):
                out_row.append(float(cell))
            else:
                out_row.append(cell)
        grid.append(out_row)
    formulas: dict[str, str] = {}
    for r, row in enumerate(rng.getFormulaArray() or ()):
        for c, text in enumerate(row):
            if isinstance(text, str) and text.startswith("="):
                formulas[f"{index_to_column(c)}{r + 1}"] = text
    return grid, formulas


def _execute_lo_tool_impl(
    name: str,
    args: dict[str, Any],
    python_tool_domain: str | None = None,
) -> str:
    """Run one production tool on the LO thread. Used by unit tests with mocks.

    ``python_tool_domain`` is the inner ``python_delegate_domains`` allowlist
    (``shapes,core``). ``python_run_script`` forwards it so ``wa.shape``
    is permitted. Leave it unset for ordinary tool calls.
    """
    from plugin.app import get_tools

    kind = default_backend.current_kind()
    doc = default_backend.acquire_document()
    ctx = _tool_ctx(doc, kind)
    if python_tool_domain:
        ctx.python_tool_domain = python_tool_domain
    res = get_tools().execute_unguarded(name, ctx, **args)
    if not isinstance(res, dict):
        res = {"status": "ok", "result": res}
    return json.dumps(res, ensure_ascii=False)


def execute_lo_tool(
    name: str,
    args: dict[str, Any],
    *,
    verbose: bool = False,
    python_tool_domain: str | None = None,
) -> str:
    if verbose:
        print(f"  [Tool] {name} {args}", flush=True)
    out = default_backend.call(_execute_lo_tool_impl, name, args, python_tool_domain)
    if verbose:
        print(f"  [Tool->] {out[:500]!r}{'...' if len(out) > 500 else ''}", flush=True)
    return out


def get_draw_export() -> str:
    def _do():
        from plugin.app import get_tools

        doc = default_backend.acquire_document()
        ctx = _tool_ctx(doc, "draw")
        res = get_tools().execute_unguarded("shape_get_tree", ctx)
        return json.dumps(res, ensure_ascii=False, indent=2)

    return default_backend.call(_do)


def get_calc_export() -> str:
    """Sheet summary + grid snapshot so Tax / 0.8 / snapshot can appear."""

    def _do():
        from plugin.app import get_tools

        doc = default_backend.acquire_document()
        ctx = _tool_ctx(doc, "calc")
        summary = get_tools().execute_unguarded("get_sheet_summary", ctx)
        grid, formulas = _read_sheet_cells(doc)
        headers = grid[0] if grid else []
        payload = {
            "status": "ok",
            "snapshot": True,
            "sheet": "Sheet1",
            "summary": summary,
            "headers": headers,
            "grid": grid,
            "rows": grid,
            "formulas": formulas,
            "row_count": len(grid),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    return default_backend.call(_do)


def export_writer_odt() -> str:
    """Save the caller's Writer document to a temp ``.odt`` and return the path.

    Geometry scoring reads ``content.xml`` (HMM / inch sizes). HTML export
    does not carry draw-page shapes. Caller deletes the file.
    """

    def _do() -> str:
        import uno
        from com.sun.star.beans import PropertyValue

        doc = default_backend.acquire_document("writer")
        fd, path = tempfile.mkstemp(suffix=".odt", prefix="wa-eval-flag-")
        os.close(fd)
        url = uno.systemPathToFileUrl(os.path.abspath(path))
        filt = PropertyValue()
        filt.Name = "FilterName"
        filt.Value = "writer8"
        doc.storeToURL(url, (filt,))
        return path

    return default_backend.call(_do)


def get_eval_export(kind: str) -> str:
    if kind == "draw":
        return get_draw_export()
    if kind == "calc":
        return get_calc_export()
    return get_content_as_html() or ""
