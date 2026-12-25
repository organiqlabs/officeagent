#!/usr/bin/env python3
# WriterAgent - AI Writing Assistant for LibreOffice
# Mini in-process test runner (no pytest dependency).
#
# This module can be called from:
# - Inside LibreOffice (given a UNO ComponentContext)
# - Outside LibreOffice via headless/user-profile Popen + UNO pipe (not
#   officehelper.bootstrap(soffice=<cmd string>) — current LO treats soffice=
#   as a single executable path)
#
# It aggregates existing in-LO tests (Writer/Calc, etc.) and returns
# a JSON summary that external tools or agents can consume.
#
# URP DisposedException on the next factory open: FAIL lines include
# previous=<last TEST end> (see format_lifecycle_breadcrumb). Soak:
# --repeat N / make test-uno-soak. SalAbort empty-text
# ("Unspecified Application Error") fail-closes the OK test.
# After a clean summary, ``-m`` uses os._exit(0) so pyuno GC SIGABRT
# cannot fail make test-uno (GHA 35527291175).
# docs/framework/uno-test-lifecycle.md

import inspect
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

from plugin.framework.managed_subprocess import kill_process_tree
from plugin.framework.worker_pool import run_in_background
from plugin.testing.cli_parse import (
    RunOptions,
    _dotted_functions_for,
    _expand_bare_test_filters,
    _function_name_matches,
    _module_matches_filters,
    _parse_cli_args,
    _test_function_filters,
)
from plugin.testing.platform_diag import (
    _format_exit_code,
    _soffice_pids,
    _soffice_resources_note,
    _windows_crash_event_lines,
)
from plugin.testing.shards import _uno_shards_for

log = logging.getLogger(__name__)

_LC_INITIAL = {
    "last_qual": "",
    "last_result": "",
    "last_end_pids": "",
    "last_ok_qual": "",
    "last_end_mono": 0.0,
    "current_qual": "",
    "current_start_pids": "",
    "current_start_mono": 0.0,
    "current_bridge": "",
}
_APPLICATION_ERROR_MARKER = "Unspecified Application Error"
_OFFICE_STDERR_TAIL = 30
_OFFICE_EXIT_WAIT_SEC = 10

# Only these modules run under ``--user-profile`` (and they are skipped otherwise).
_USER_PROFILE_ONLY_UNO = frozenset(
    {
        "test_mock_llm_sidebar_uno.py",
        "test_mock_llm_peer_sidebar_uno.py",
    }
)

# Product-video scenes (make demo-video). Never load under make test / test-uno /
# test-mock-sidebar: setup raises SkipTest without WRITERAGENT_DEMO=1, and the
# Demo UNO modules skip without WRITERAGENT_DEMO=1—that skip must not count as failure.
_DEMO_ONLY_UNO = frozenset({"test_demo_video_uno.py"})

# uno-probe.sh copies throwaway probes into tests/_wa_probe_<tag>/ during a run
# and refuses to run them directly (uno-probe.sh:71-72). Shared with
# scripts/test_incremental.py so neither test-bot nor full-suite discovery sweeps
# up a sibling probe's temporary copy unless a CLI filter explicitly names it.
PROBE_DIR_PREFIX = "_wa_probe_"







class HarnessOffice:
    """One soffice child, stderr tail, lifecycle breadcrumb, and recycle flags."""

    def __init__(self, options: RunOptions | None = None) -> None:
        self.options: RunOptions = options or RunOptions()
        self.soffice_proc: Any = None
        self.stderr_lock: threading.Lock = threading.Lock()
        self.stderr_application_error: bool = False
        self.stderr_tail: list[str] = []
        self.recycle_reasons: list[str] = []
        self.lc: SimpleNamespace = SimpleNamespace(**_LC_INITIAL)
        self.urp_bridge_dead: bool = False
        self.throwaway_profile_dirs: list[Path] = []

    @property
    def throwaway_profile_dir(self) -> Path | None:
        """Profile of the live headless soffice: the last one created. None under --user-profile."""
        return self.throwaway_profile_dirs[-1] if self.throwaway_profile_dirs else None

    def reset_death_signals(self, *, clear_proc: bool = False) -> None:
        with self.stderr_lock:
            self.stderr_application_error = False
            self.stderr_tail = []
        if clear_proc:
            self.soffice_proc = None

    def reset_lifecycle_breadcrumb(self) -> None:
        """Reset lifecycle breadcrumbs once per run, not per suite.

        A DisposedException on the next factory open can come from the previous
        suite's final close tearing down URP, so resetting per suite would hide
        cross-suite URP deaths.
        """
        self.lc = SimpleNamespace(**_LC_INITIAL)
        self.reset_death_signals()

    def note_stderr_line(self, line: str, *, echo: bool = False) -> None:
        text = line.rstrip("\r\n")
        if not text:
            return
        if echo:
            print(text, file=sys.__stderr__, flush=True)
        with self.stderr_lock:
            self.stderr_tail.append(text)
            if len(self.stderr_tail) > _OFFICE_STDERR_TAIL:
                del self.stderr_tail[0 : len(self.stderr_tail) - _OFFICE_STDERR_TAIL]
            if _APPLICATION_ERROR_MARKER in text:
                self.stderr_application_error = True

    def consume_application_error(self) -> bool:
        with self.stderr_lock:
            seen = self.stderr_application_error
            self.stderr_application_error = False
            return seen

    def office_stderr_tail(self) -> list[str]:
        with self.stderr_lock:
            return list(self.stderr_tail)

    def soffice_exit_code(self) -> int | None:
        proc = self.soffice_proc
        if proc is None:
            return None
        return proc.poll()

    def request_recycle(self, reason: str) -> None:
        reason = reason or "unspecified"
        if reason not in self.recycle_reasons:
            self.recycle_reasons.append(reason)

    def consume_recycle_request(self) -> str:
        reasons = ", ".join(self.recycle_reasons)
        self.recycle_reasons.clear()
        return reasons


# The single HarnessOffice holds the process-wide office lifecycle and options.
_office = HarnessOffice()


def current_office() -> HarnessOffice:
    """The active harness office instance."""
    return _office


def _progress(msg: str) -> None:
    """Print a line immediately so soffice aborts still name the last test.

    Always on: which test (``TEST call`` / ``TEST returned``), FAIL / SKIP /
    end, and death attribution for the current test. Bootstrap, pid dumps,
    soak iters, and other non-test chatter go through ``_progress_verbose``.
    """
    print(msg, file=sys.stderr, flush=True)


def _progress_verbose(msg: str) -> None:
    """Bootstrap, recycle, soak, and pid dumps. Hidden unless ``WRITERAGENT_CI_DEBUG=1``."""
    if os.environ.get("WRITERAGENT_CI_DEBUG") == "1":
        _progress(msg)


# Every native test fails the test, stops soffice and recycles it after this many
# seconds (override with WRITERAGENT_UNO_TEST_TIMEOUT). Silent — do not print
# arm/disarm lines.
_NATIVE_TEST_TIMEOUT_SEC = 30
# Hard-exit grace after stopping soffice: pure-Python hangs are not unblocked by killing it.
_NATIVE_TEST_KILL_GRACE_SEC = 30
_OFFICE_ABORT_RECYCLE = "office abort"


class _NativeTestTimeout(Exception):
    """Raised when the per-test watchdog stopped soffice (or expired) on a hung test."""

    killed: bool

    def __init__(self, message: str, *, killed: bool) -> None:
        super().__init__(message)
        self.killed = killed


def _native_test_timeout_sec(min_timeout_sec: int | None = None) -> int:
    base = _NATIVE_TEST_TIMEOUT_SEC
    raw = os.environ.get("WRITERAGENT_UNO_TEST_TIMEOUT")
    if raw:
        try:
            base = max(5, int(raw))
        except ValueError:
            pass
    if isinstance(min_timeout_sec, int) and min_timeout_sec > 0:
        return max(base, min_timeout_sec)
    return base


class _NativeTestWatchdog:
    """Per-test deadline that stops soffice on expiry so the runner can recycle and continue."""

    _qual: str
    seconds: float
    _lock: threading.Lock
    _done: threading.Event
    _fired: bool
    _disarmed: bool
    _killed: bool
    _job: Any

    def __init__(self, qual: str, seconds: float) -> None:
        self._qual = qual
        self.seconds = seconds
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._fired = False
        self._disarmed = False
        self._killed = False
        try:
            import faulthandler

            faulthandler.enable(file=sys.stderr, all_threads=True)
            faulthandler.dump_traceback_later(
                seconds + _NATIVE_TEST_KILL_GRACE_SEC,
                repeat=False,
                exit=True,
                file=sys.stderr,
            )
        except Exception:
            log.debug("native test watchdog arm failed", exc_info=True)
        self._job = run_in_background(self._watch, name="native-test-watchdog", dedicated=True)

    def _watch(self) -> None:
        if self._done.wait(self.seconds):
            return
        with self._lock:
            if self._disarmed:
                return
            self._fired = True
        proc = _office.soffice_proc
        if proc is not None:
            _progress("TIMEOUT %s after %ss: stopping soffice" % (self._qual, self.seconds))
        else:
            _progress(
                "TIMEOUT %s after %ss: soffice not managed by this runner; no kill"
                % (self._qual, self.seconds)
            )
        try:
            import faulthandler

            err_file = sys.__stderr__
            if err_file is not None:
                faulthandler.dump_traceback(file=err_file, all_threads=True)
        except Exception:
            log.debug("native test watchdog traceback dump failed", exc_info=True)
        if proc is not None:
            self._killed = True
            kill_process_tree(proc)

    @property
    def killed(self) -> bool:
        return self._killed

    def timeout_message(self) -> str:
        if self._killed:
            return f"Timeout ({self.seconds}s): soffice stopped; office recycled"
        return f"Timeout ({self.seconds}s): soffice not managed by this runner; no kill"

    def disarm(self) -> bool:
        """Stop the watchdog and return True when it fired (test timed out)."""
        with self._lock:
            self._disarmed = True
            fired = self._fired
        self._done.set()
        self._job.join()
        try:
            import faulthandler

            faulthandler.cancel_dump_traceback_later()
        except Exception:
            log.debug("native test watchdog cancel failed", exc_info=True)
        return fired


def _arm_native_test_watchdog(qual: str, min_timeout_sec: int | None = None) -> _NativeTestWatchdog:
    """Arm a per-test watchdog that stops soffice on expiry."""
    return _NativeTestWatchdog(qual, _native_test_timeout_sec(min_timeout_sec))


def _report_office_exit() -> None:
    """Wait briefly for the dead office launcher and report its exit code and crash events.

    On Windows, ``desktop/win32/source/loader.cxx:officeloader_impl`` forwards
    ``GetExitCodeProcess`` from ``soffice.bin`` as ``soffice.exe``'s exit code:
    255 when ``sal/osl/w32/signal.cxx:signalHandlerFunction`` selects
    ``osl_Signal_ActKillApp``, raw NTSTATUS (e.g. ``0xC0000005``) when it
    passes the exception on, ``0x40000015`` (expected, unconfirmed) from
    ``vcl/source/app/salplug.cxx:SalAbort`` (``RaiseException`` + ``FatalAppExitW``),
    or ``0`` (clean exit, or ``SalAbort``'s ``RaiseException(0)`` when sal returns
    ``EXCEPTION_EXECUTE_HANDLER`` — check the crash-event lines).
    """
    proc = _office.soffice_proc
    if proc is None:
        return
    try:
        code: int | None = proc.wait(timeout=_OFFICE_EXIT_WAIT_SEC)
    except subprocess.TimeoutExpired:
        code = None
    _progress(
        "OFFICE EXIT soffice_exit=%s pids=%s"
        % (_format_exit_code(code, "running"), _soffice_pids())
    )
    if sys.platform == "win32":
        for line in _windows_crash_event_lines():
            _progress("OFFICE CRASH EVENT | %s" % line)


def _fail_reason(exc: BaseException) -> str:
    """One-line FAIL reason for GHA. suite_log JSON is lost if a later test hangs."""
    text = "%s: %s" % (type(exc).__name__, exc)
    text = text.replace("\n", " ")
    if len(text) > 400:
        return text[:397] + "..."
    return text




def _drain_soffice_stderr(stream: Any) -> None:
    try:
        for line in stream:
            _office.note_stderr_line(line, echo=True)
    except Exception:
        log.debug("soffice stderr drain failed", exc_info=True)
    finally:
        try:
            stream.close()
        except Exception:
            log.debug("soffice stderr drain close failed", exc_info=True)


class _StderrMarkerTee:
    """Wrap ``sys.stderr`` during a TEST call so in-process SalAbort text is flagged."""

    _inner: Any

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def write(self, data: Any) -> int:
        if isinstance(data, bytes):
            text = data.decode("utf-8", "replace")
        else:
            text = data if isinstance(data, str) else str(data)
        if text and _APPLICATION_ERROR_MARKER in text:
            _office.note_stderr_line(text, echo=False)
        return self._inner.write(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def collect_post_test_death(ctx: Any = None) -> str | None:
    """Fail-closed reason if the office aborted during this TEST, else None.

    QA: killer printed Unspecified Application Error and still returned OK;
    the next open saw Binary URP already disposed. getServiceManager can lag
    SalAbort. Treat the stderr marker or a child exit as URP death.
    """
    app_err = _office.consume_application_error()
    exit_code = _office.soffice_exit_code()
    bridge = probe_uno_bridge(ctx)
    if not app_err and exit_code is None and bridge != "disposed":
        return None
    pids = _soffice_pids()
    crumb = format_lifecycle_breadcrumb()
    tail = _office.office_stderr_tail()
    tail_note = ""
    if tail:
        tail_note = " stderr_tail=%s" % " | ".join(tail[-5:])
    if app_err:
        return (
            "Binary URP bridge disposed during call; Unspecified Application Error "
            "on office stderr (VCL SalAbort) soffice_exit=%s pids=%s bridge=%s %s%s"
            % (
                _format_exit_code(exit_code),
                pids,
                bridge,
                crumb,
                tail_note,
            )
        )
    if exit_code is not None:
        return (
            "Binary URP bridge disposed during call; soffice exited %s during TEST "
            "pids=%s bridge=%s %s%s"
            % (_format_exit_code(exit_code), pids, bridge, crumb, tail_note)
        )
    return (
        "Binary URP bridge disposed during call; office dead after "
        "TEST returned (teardown likely killed URP) %s"
        % crumb
    )


def probe_uno_bridge(ctx: Any = None) -> str:
    """Cheap URP liveness: ``alive``, ``disposed``, ``no_probe``, or ``error:Type``.

    Uses ``ctx.getServiceManager()`` only (same check as ``run_all_tests`` makes before each suite).
    Unit-test ctx objects without that method are ``no_probe`` — not a fail.
    """
    if ctx is None:
        return "no_probe"
    getter = getattr(ctx, "getServiceManager", None)
    if not callable(getter):
        return "no_probe"
    try:
        getter()
    except Exception as exc:
        if _is_uno_bridge_disposed(exc):
            return "disposed"
        return "error:%s" % type(exc).__name__
    return "alive"


def record_test_start(qual: str, ctx: Any = None) -> None:
    """Remember the test about to run, soffice PIDs, and a cheap bridge probe."""
    _office.lc.current_qual = qual
    _office.lc.current_start_pids = _office.lc.last_end_pids or _soffice_pids()
    _office.lc.current_start_mono = time.monotonic()
    _office.lc.current_bridge = probe_uno_bridge(ctx)


def record_test_end(qual: str, result: str) -> None:
    """Promote the current test to 'previous' after TEST end (OK / FAIL / SKIP)."""
    _office.lc.last_qual = qual
    _office.lc.last_result = result
    _office.lc.last_end_pids = _office.lc.current_start_pids or _soffice_pids()
    _office.lc.last_end_mono = time.monotonic()
    if result == "OK":
        _office.lc.last_ok_qual = qual
    _office.lc.current_qual = ""
    _office.lc.current_start_pids = ""
    _office.lc.current_start_mono = 0.0
    _office.lc.current_bridge = ""


def format_lifecycle_breadcrumb() -> str:
    """One line naming the previous TEST end, last OK, current test, PIDs, bridge.

    Intermittent URP ``DisposedException`` on ``loadComponentFromURL`` usually
    names the *victim* (next ``@with_native_doc`` open). This string names the
    last test that finished — the likely killer — plus last successful TEST end,
    elapsed ms since that end, whether soffice PIDs changed, and a cheap
    getServiceManager probe.
    """
    prev = _office.lc.last_qual or "-"
    prev_result = _office.lc.last_result or "-"
    prev_pids = _office.lc.last_end_pids or "-"
    last_ok = _office.lc.last_ok_qual or "-"
    current = _office.lc.current_qual or "-"
    start_pids = _office.lc.current_start_pids or "-"
    now_pids = _soffice_pids()
    dt_ms = "-"
    if _office.lc.last_end_mono and _office.lc.current_start_mono:
        dt_ms = str(int(round((_office.lc.current_start_mono - _office.lc.last_end_mono) * 1000)))
    pids_changed = "0"
    if start_pids not in ("", "-") and now_pids != start_pids:
        pids_changed = "1"
    elif prev_pids not in ("", "-") and now_pids != prev_pids:
        pids_changed = "1"
    bridge = _office.lc.current_bridge or "no_probe"
    return (
        "previous=%s result=%s end_pids=%s last_ok=%s dt_ms=%s "
        "current=%s start_pids=%s now_pids=%s pids_changed=%s bridge=%s"
        % (
            prev,
            prev_result,
            prev_pids,
            last_ok,
            dt_ms,
            current,
            start_pids,
            now_pids,
            pids_changed,
            bridge,
        )
    )



def _fail_reason_with_lifecycle(exc: BaseException) -> str:
    """FAIL reason plus previous-test breadcrumb (never truncated off the crumb)."""
    return "%s | %s" % (_fail_reason(exc), format_lifecycle_breadcrumb())




def on_github_actions() -> bool:
    """True inside GitHub Actions (``GITHUB_ACTIONS=true``)."""
    return os.environ.get("GITHUB_ACTIONS") == "true"


def throwaway_writeragent_json() -> Path | None:
    """``user/config/writeragent.json`` under the headless throwaway profile, if any.

    Matches the UserInstallation created by ``_soffice_bootstrap_command`` so
    soffice ``get_config`` and the URP client read the same config file.
    """
    if _office.throwaway_profile_dir is None:
        return None
    return _office.throwaway_profile_dir / "user" / "config" / "writeragent.json"


def worktree_root() -> Path | None:
    """Return the repo root when running inside a linked git worktree, else None."""
    root = Path(__file__).resolve().parents[1]
    # Linked worktrees have a .git file; main checkouts and CI have a .git directory.
    return root if (root / ".git").is_file() else None


def _worktree_uno_packages(tree: Path) -> Path:
    """Build the worktree OXT once per run and return its ``uno_packages`` dir.

    Seeds into ``throwaway_profile_dirs[0] / "worktree-seed"`` so
    ``_remove_throwaway_profiles`` cleans it up with the run; checking
    ``seed.exists()`` assumes a failed build ends the run without retries.
    Uses ``tree/.venv`` because ``build_oxt`` needs PyYAML and polib, which
    LibreOffice's Python lacks.
    """
    seed = _office.throwaway_profile_dirs[0] / "worktree-seed"
    if not seed.exists():
        py = tree / (".venv/Scripts/python.exe" if sys.platform.startswith("win") else ".venv/bin/python")
        child_env, _removed = _child_env_without_runner_python()
        proc = subprocess.run(
            [str(py), str(tree / "scripts" / "lo_profile.py"), "seed-tree", "--tree", str(tree), "--profile", str(seed)],
            env=child_env,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            # Never fall back to the user OXT: soffice would run code that is not the branch.
            output = (proc.stdout + proc.stderr).strip()
            raise RuntimeError("building the worktree extension failed (%s):\n%s" % (tree, output))
        _progress("BOOTSTRAP extension built from %s" % tree)
    return seed / "user" / "uno_packages"


def _seed_throwaway_profile(profile_dir: Path) -> None:
    """Seed a throwaway profile's ``user/uno_packages`` and ``writeragent.json``.

    In a linked git worktree, builds a fresh OXT from the files on disk
    (uncommitted and untracked included) once per run and seeds from that;
    otherwise copies the user-level installed OXT.
    ``-env:UserInstallation=<tmp>`` does not inherit ``unopkg add`` on the real
    profile, so copying ``user/uno_packages`` is what registers the components.
    """
    tree = worktree_root()
    if tree is not None:
        root = _worktree_uno_packages(tree)
    else:
        root = _libreoffice_user_lock_path().parent / "user" / "uno_packages"
        packages = root / "cache" / "uno_packages"
        found = False
        if packages.is_dir():
            try:
                for child in packages.iterdir():
                    if child.name.endswith(".tmp_") and (child / "WriterAgent.oxt").exists():
                        found = True
                        break
            except OSError:
                pass
        if not found:
            _progress_verbose(
                "BOOTSTRAP throwaway seed skip — no user-level WriterAgent.oxt under %s "
                "(user unopkg is invisible to throwaway UserInstallation; "
                "sheet =PY() will be #NAME? 504/525) GITHUB_ACTIONS=%s"
                % (root, on_github_actions())
            )
            if on_github_actions():
                raise RuntimeError(
                    "GitHub Actions must seed the UNO throwaway profile from the "
                    "user-level WriterAgent install (make register-built-oxt). "
                    "Missing %s" % root
                )
            return
    dest = profile_dir / "user" / "uno_packages"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(root, dest)
    _progress_verbose(
        "BOOTSTRAP throwaway seeded uno_packages from %s -> %s GITHUB_ACTIONS=%s"
        % (root, dest, on_github_actions())
    )
    # Shared-kernel leftover UNO needs soffice ``get_config`` to see ``shared``
    # on first read (2s mtime cache + Isolated OnNew otherwise). Isolated
    # tests that care must write Isolated after bootstrap.
    # Checkout ``.venv`` as scripting.python_venv_path made leftover Shared look
    # Isolated (x_geo_live undefined) on Linux and macOS. Sheet =PY() is
    # off-main; workers keep the office interpreter via resolve_libreoffice_python.
    cfg = profile_dir / "user" / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    seeded: dict[str, str] = {"scripting.python_session_mode": "shared"}
    cfg_path = cfg / "writeragent.json"
    cfg_path.write_text(json.dumps(seeded, indent=2) + "\n", encoding="utf-8")
    _progress_verbose(
        "BOOTSTRAP throwaway writeragent.json session_mode=shared venv=(not set) path=%s"
        % cfg_path
    )


def _soffice_bootstrap_command() -> tuple[list[str], str]:
    """Headless soffice argv. ``argv[0]`` is the executable path, not a shell string.

    Do not pass this to ``officehelper.bootstrap(soffice=...)``: current
    LibreOffice treats ``soffice=`` as one path and ``Popen``s it with no
    shell. Resolve the binary with ``_resolve_soffice_bin`` (macOS keeps
    ``officehelper.py`` in ``Contents/Resources`` and ``soffice`` in
    ``Contents/MacOS``). Windows must find ``soffice.exe``.
    ``--user-profile`` uses ``_user_profile_soffice_argv`` instead.
    """
    soffice = _resolve_soffice_bin()
    profile_dir = Path(tempfile.mkdtemp(prefix="writeragent-lo-test-profile-"))
    # Append before seeding: _worktree_uno_packages stores the seed under
    # throwaway_profile_dirs[0], and a missing user OXT on GitHub Actions raises.
    _office.throwaway_profile_dirs.append(profile_dir)
    _seed_throwaway_profile(profile_dir)
    profile_url = profile_dir.as_uri()
    # Same pipe name shape as officehelper / tools_lo; we own --accept now.
    pipe_name = "uno" + secrets.token_hex(8)
    accept = "pipe,name=%s;urp;" % pipe_name
    return [
        str(soffice),
        "--headless",
        "--nologo",
        "--nodefault",
        "--norestore",
        "--nofirststartwizard",
        "--nocrashreport",
        "-env:UserInstallation=%s" % profile_url,
        "--accept=%s" % accept,
    ], accept


def _child_env_without_runner_python(*, uno_thread_guard: bool | None = None) -> tuple[dict[str, str], list[str]]:
    """Env for a LibreOffice child, plus venv bin dirs removed from PATH."""
    # In-function import: plugin.main._run_test_suite loads this module inside
    # soffice, where scripts/ is not shipped. Release verify puts a staged copy
    # of lo_paths.py on the runner's PYTHONPATH so the import resolves there.
    from scripts.lo_paths import VENV_ENV_KEYS, path_without_venv_bins

    # Inherited checkout/venv Python env makes soffice load mixed plugin sources;
    # URP then reports the bridge disposed (_bootstrap_office).
    env = dict(os.environ)
    for key in VENV_ENV_KEYS:
        env.pop(key, None)
    # Why a venv bin is removed: path_without_venv_bins.
    kept, removed = path_without_venv_bins(env.get("PATH", ""))
    if removed:
        env["PATH"] = kept
    # URP dispatch of WriterAgentDeck runs getRealInterface off the VCL thread.
    # Product ChatPanel hops path init / get_extension_url via main.call.
    # WRITERAGENT_TESTING=1 still inlines that hop, so this child keeps the official
    # opt-out: Dummy-N create would otherwise abort under @main_thread_only.
    if uno_thread_guard is False:
        env["WRITERAGENT_UNO_THREAD_GUARD"] = "0"
    return env, removed


def _progress_stripped_venv_path(removed: list[str]) -> None:
    """One line when this soffice child lost a venv bin directory on PATH."""
    if not removed:
        return
    _progress(
        "BOOTSTRAP stripped venv dir from PATH: %s (system LibreOffice python would fail to import uno)"
        % ", ".join(removed)
    )


def _user_profile_soffice_argv(soffice: Path, accept: str) -> list[str]:
    """Visible Writer on the real user profile. No ``--nodefault`` (officehelper crash).

    ``--norestore`` skips the crash-recovery dialog that otherwise blocks the UNO pipe.
    Tests then show ``WriterAgentDeck`` over UNO (View → Sidebar may be off).
    """
    return [
        str(soffice),
        "--norestore",
        "--nofirststartwizard",
        "--nocrashreport",
        "--nologo",
        "--writer",
        "--accept=%s" % accept,
    ]


def _libreoffice_user_lock_path() -> Path:
    if sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", "")) / "LibreOffice" / "4"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "LibreOffice" / "4"
    else:
        base = Path.home() / ".config" / "libreoffice" / "4"
    return base / ".lock"


def _soffice_bin_running() -> bool:
    return _soffice_pids() != "-"


def _clear_stale_user_profile_ipc() -> None:
    """Drop leftover SingleOfficeIPC pipes and ``.lock`` when soffice is not running.

    A stale UserInstallation ``.lock`` with ``IPCServer=false`` makes the next
    soffice skip ``--accept``, so Packet F cannot connect.
    """
    if _soffice_bin_running():
        return
    lock = _libreoffice_user_lock_path()
    try:
        if lock.is_file():
            lock.unlink()
    except OSError:
        pass
    if not hasattr(os, "getuid"):
        return
    import glob

    tmp = tempfile.gettempdir()
    for path in glob.glob(os.path.join(tmp, "OSL_PIPE_%s_*" % os.getuid())):
        try:
            os.unlink(path)
        except OSError:
            pass


def _unused_tcp_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _resolve_soffice_bin() -> Path:
    _ensure_libreoffice_python_path()
    import officehelper

    name = "soffice.exe" if sys.platform.startswith("win") else "soffice"
    helper_file = officehelper.__file__
    assert helper_file is not None
    next_to_helper = Path(helper_file).resolve().parent / name
    if next_to_helper.exists():
        return next_to_helper
    which = shutil.which(name)
    if which:
        return Path(which)
    for candidate in (
        Path("/usr/lib/libreoffice/program") / name,
        Path("/snap/libreoffice/current/lib/libreoffice/program") / name,
        Path("/Applications/LibreOffice.app/Contents/MacOS") / name,
    ):
        if candidate.exists():
            return candidate
    raise RuntimeError(
        "soffice not found (PATH, officehelper dir, or common install paths)"
    )


def _uno_resolver_for_local_ctx() -> Any:
    import uno

    local = uno.getComponentContext()
    getter = getattr(local, "getServiceManager", None)
    smgr: Any = getter() if callable(getter) else None
    if smgr is None:
        smgr = getattr(local, "ServiceManager", None)
    if smgr is None:
        raise RuntimeError("no ServiceManager on local UNO context")
    return smgr.createInstanceWithContext(
        "com.sun.star.bridge.UnoUrlResolver", local
    )


def _headless_connect_delays() -> tuple[float, ...]:
    """Connect poll budget for headless ``make test-uno``.

    Windows GHA sometimes needs longer than the Linux ~21.5s budget before the
    named pipe accepts (same SHA: connected in ~5s vs miss at ~22s).
    """
    if sys.platform.startswith("win"):
        # ~44.5s — enough for the slow-accept twin of the intermittent flake.
        return (0.5, 1, 1, 2, 2, 3, 5, 8, 10, 12)
    return (0.5, 1, 1, 2, 2, 3, 5, 7)


def _connect_uno_accept(
    proc: Any,
    accept: str,
    *,
    path_label: str,
    delays: tuple[float, ...] = (0.5, 1, 1, 2, 2, 3, 5, 8, 8),
) -> Any:
    """Resolve ``uno:<accept>StarOffice.ComponentContext`` while soffice stays up."""
    # This URP client imports uno lazily; NoConnectException resolves only after that.
    from com.sun.star.connection import NoConnectException

    resolver = _uno_resolver_for_local_ctx()
    url = "uno:%sStarOffice.ComponentContext" % accept
    last_exc: BaseException | None = None
    t0 = time.monotonic()
    n = len(delays)
    for i, delay in enumerate(delays, start=1):
        time.sleep(delay)
        elapsed = time.monotonic() - t0
        code = proc.poll()
        if code is not None:
            raise RuntimeError(
                "%s soffice exited %s before UNO connect (crash recovery or mixed PYTHONPATH?)"
                % (path_label, code)
            )
        try:
            ctx = resolver.resolve(url)
            _progress_verbose(
                "BOOTSTRAP path=%s connected=True attempt=%s/%s elapsed=%.1fs soffice_exit=%s pids=%s"
                % (path_label, i, n, elapsed, proc.poll(), _soffice_pids())
            )
            return ctx
        except NoConnectException as exc:
            last_exc = exc
            _progress_verbose(
                "BOOTSTRAP path=%s attempt=%s/%s elapsed=%.1fs no_connect=%s pids=%s"
                % (path_label, i, n, elapsed, exc, _soffice_pids())
            )
    tail = _office.office_stderr_tail()
    _progress_verbose(
        "BOOTSTRAP path=%s connected=False soffice_exit=%s pids=%s last=%s stderr_tail=%r"
        % (path_label, proc.poll(), _soffice_pids(), last_exc, tail[-30:])
    )
    raise RuntimeError("could not connect to %s soffice: %s" % (path_label, last_exc))


def _spawn_soffice(cmd: list[str], env: dict[str, str]) -> Any:
    proc = subprocess.Popen(
        cmd,
        env=env,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    _office.soffice_proc = proc
    run_in_background(
        _drain_soffice_stderr, proc.stderr, name="soffice-stderr-drain", dedicated=True
    )
    return proc


def _bootstrap_user_profile_gui() -> Any:
    """Visible soffice like ``make lo-start``: user profile, ``--norestore --writer``, UNO pipe.

    ``officehelper.bootstrap`` always appends ``--nodefault --nologo --accept=pipe``.
    That path opened a window and then crashed (URP disposed). This start matches
    ``scripts/launch-lo-debug.sh`` plus an accept string so tests can attach.
    """
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
        raise RuntimeError("user-profile sidebar tests need DISPLAY (visible Writer)")
    soffice = _resolve_soffice_bin()
    _clear_stale_user_profile_ipc()
    port = _unused_tcp_port()
    accept = "socket,host=127.0.0.1,port=%s;urp;" % port
    cmd = _user_profile_soffice_argv(soffice, accept)
    import officehelper

    child_env, removed_venv = _child_env_without_runner_python(uno_thread_guard=False)
    _progress_stripped_venv_path(removed_venv)
    _progress_verbose(
        "BOOTSTRAP path=user-profile stripped=%s officehelper=%s soffice_cmd=%r"
        % (
            sorted(key for key in os.environ if key not in child_env),
            getattr(officehelper, "__file__", "?"),
            cmd,
        )
    )
    proc = _spawn_soffice(cmd, child_env)
    # GUI + extension OnStartApp is slower than headless.
    return _connect_uno_accept(proc, accept, path_label="user-profile")



def _terminate_bootstrap_soffice() -> None:
    """Best-effort stop of the harness soffice (bootstrap retry, recycle, clean exit)."""
    proc = _office.soffice_proc
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    # On Linux proc is the oosplash launcher, and killing only that leaves soffice.bin
    # running (desktop/unx/source/start.c). Both are in the group _spawn_soffice created.
    kill_process_tree(proc)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _progress("OFFICE still running after kill pid=%s" % proc.pid)


def _remove_throwaway_profiles() -> None:
    """Stop the headless soffice and delete every profile this run created.

    A ``--user-profile`` run created none, so its office is left alone. Windows
    may keep some files: soffice.bin ends itself just after soffice.exe
    (sal/osl/w32/dllentry.cxx, ParentMonitorThreadProc).
    """
    if not _office.throwaway_profile_dirs:
        return
    _terminate_bootstrap_soffice()
    for profile in _office.throwaway_profile_dirs:
        shutil.rmtree(profile, ignore_errors=True)
    _office.throwaway_profile_dirs.clear()


# Windows: must run on the original soffice, before any suite-end recycle.
_WINDOWS_FIRST_IN_DIR = frozenset({"test_designs_uno.py"})


def _native_suite_sort_key(module_path: str) -> tuple[int, str]:
    """Windows-only order. POSIX returns ``(0, path)`` and stays path-sorted.

    Leftover docs must not sit in front of a later Hidden open. Band 2
    ``test_peer_message_uno.py`` is last. Band 1 is ``test_draw_uno.py``,
    ``test_formulas_uno.py``, and ``test_rich_html_uno.py``.
    ``test_designs_uno.py`` sorts first inside its directory so it runs on
    the original office, before any suite whose teardown asks for a recycle.
    History: ``docs/framework/uno-test-lifecycle.md``.
    """
    name = os.path.basename(module_path)
    if sys.platform != "win32":
        return (0, module_path)
    if name in _WINDOWS_FIRST_IN_DIR:
        # "\0" sorts before every sibling; the path prefix keeps the
        # suite inside its own directory's slot in band 0.
        return (0, module_path[: -len(name)] + "\0" + name)
    if name == "test_peer_message_uno.py":
        return (2, module_path)
    if name in (
        "test_draw_uno.py",
        "test_formulas_uno.py",
        "test_rich_html_uno.py",
    ):
        return (1, module_path)
    return (0, module_path)


def _ensure_writeragent_bind() -> None:
    """Bind WriterAgent finish hooks when tests import ``plugin.app`` without the loader exec."""
    import plugin.app as app

    # Inside LibreOffice, importing plugin.main again would create a second module object.
    if app.is_bound():
        return
    from plugin.main import bind

    bind()


def _rebootstrap_ctx(ctx: Any) -> None:
    """Bind config and the extension to a live UNO context.

    Recycle and the initial run_all_tests bootstrap both do this.
    Each caller keeps its own try/except.
    """
    from plugin.framework.uno_context import set_fallback_ctx
    from plugin.framework.config import init_config, reset_config_for_tests

    set_fallback_ctx(ctx)
    # Each headless office has its own profile, and init_config keeps the first
    # path it resolved; without this reset a client save() after a recycle
    # would not reach the live soffice.
    reset_config_for_tests()
    init_config(ctx)
    _ensure_writeragent_bind()
    if not _office.options.use_user_profile:
        from plugin.app import bootstrap
        from tests.testing_utils import reinstall_office_hooks_for_tests

        bootstrap(ctx=ctx)
        # bootstrap() is one-shot per process, so after _recycle_harness_office clears dead-office
        # listeners, re-install every office-scoped hook against the new office context.
        reinstall_office_hooks_for_tests(ctx)


def _open_keeper(ctx: Any) -> Any:
    """Hidden Writer so the last closed test doc does not shut down soffice."""
    import uno
    from plugin.framework.uno_context import get_desktop
    from tests.testing_utils import set_harness_keeper_uid

    hidden_prop = uno.createUnoStruct(
        "com.sun.star.beans.PropertyValue",
        Name="Hidden",
        Value=True,
    )
    doc = get_desktop(ctx).loadComponentFromURL(
        "private:factory/swriter", "_blank", 0, (hidden_prop,)
    )
    set_harness_keeper_uid(str(getattr(doc, "RuntimeUID", None) or ""), doc)
    return doc


def _recycle_harness_office(old_ctx: Any, reason: str) -> tuple[Any, Any]:
    """Kill the current soffice and bootstrap a fresh one.

    Do **not** ``close`` leftover docs first — that is the hung path.
    Do **not** mark URP dead unless the new bootstrap fails.
    """
    _progress_verbose("LIFECYCLE recycle office start reason=%s" % reason)
    _terminate_bootstrap_soffice()
    time.sleep(0.5)
    _office.reset_death_signals(clear_proc=True)
    _office.lc.last_end_pids = ""
    from tests.testing_utils import forget_office_documents

    forget_office_documents()
    try:
        new_ctx = _bootstrap_office()
        _rebootstrap_ctx(new_ctx)
        new_keeper = None
        if not _office.options.use_user_profile:
            new_keeper = _open_keeper(new_ctx)
        _progress_verbose(
            "LIFECYCLE recycle office done reason=%s pids=%s"
            % (reason, _soffice_pids())
        )
        return new_ctx, new_keeper
    except Exception as exc:
        _progress(
            "LIFECYCLE recycle office failed reason=%s err=%s:%s"
            % (reason, type(exc).__name__, exc)
        )
        _mark_urp_dead(exc, "recycle office (%s)" % reason)
        return old_ctx, None


def _bootstrap_office() -> Any:
    """Start soffice without the test runner's Python env in the child.

    A checkout ``PYTHONPATH`` makes the extension import mixed sources and
    the URP bridge comes up disposed. Headless uses argv ``Popen``. Do not
    call ``officehelper.bootstrap(soffice=<command string>)``: current
    LibreOffice treats ``soffice=`` as a path only.
    """
    if _office.options.use_user_profile:
        return _bootstrap_user_profile_gui()
    import officehelper

    child_env, removed_venv = _child_env_without_runner_python()
    # Windows GHA: intermittent pipe miss while soffice stays alive — longer
    # budget plus one full restart. Linux keeps the shorter single attempt.
    attempts = 2 if sys.platform.startswith("win") else 1
    for attempt in range(1, attempts + 1):
        cmd, accept = _soffice_bootstrap_command()
        if attempt == 1:
            _progress_stripped_venv_path(removed_venv)
            _progress_verbose(
                "BOOTSTRAP path=headless stripped=%s officehelper=%s soffice_cmd=%r resolved_soffice=%s"
                % (
                    sorted(key for key in os.environ if key not in child_env),
                    getattr(officehelper, "__file__", "?"),
                    cmd,
                    cmd[0],
                )
            )
        else:
            _progress_verbose(
                "BOOTSTRAP path=headless retry=%s/%s after pipe miss; new profile"
                % (attempt, attempts)
            )
        try:
            proc = _spawn_soffice(cmd, child_env)
            ctx = _connect_uno_accept(
                proc,
                accept,
                path_label="headless",
                delays=_headless_connect_delays(),
            )
            _progress_verbose(
                "BOOTSTRAP path=headless returned=%s attempt=%s/%s pids=%s leftover_PYTHONPATH=%s"
                % (
                    ctx is not None,
                    attempt,
                    attempts,
                    _soffice_pids(),
                    os.environ.get("PYTHONPATH"),
                )
            )
            return ctx
        except Exception as exc:
            _progress_verbose(
                "BOOTSTRAP path=headless error=%s:%s attempt=%s/%s pids=%s stderr_tail=%r"
                % (
                    type(exc).__name__,
                    exc,
                    attempt,
                    attempts,
                    _soffice_pids(),
                    _office.office_stderr_tail()[-30:],
                )
            )
            _terminate_bootstrap_soffice()
            if attempt >= attempts:
                raise
            # Brief pause so Windows releases the named pipe / process handles.
            time.sleep(2.0)



def native_test(func: Any = None, *, timeout: int | None = None) -> Any:
    """Decorator to mark a function as a test in the native test runner.

    Note: pytest-based runs will automatically skip/ignore these via a hook
    in conftest.py to keep the 'skipped' count meaningful.
    """
    def _mark(target: Any) -> Any:
        target._is_test = True
        if timeout is not None:
            target._timeout_sec = timeout
        return target

    if func is not None:
        return _mark(func)
    return _mark


def setup(func: Any) -> Any:
    """Decorator to mark a function as the setup routine for a test module."""
    func._is_setup = True
    return func


def teardown(func: Any) -> Any:
    """Decorator to mark a function as the teardown routine for a test module."""
    func._is_teardown = True
    return func


def _is_uno_bridge_disposed(exc: BaseException) -> bool:
    # A closed document raises the same DisposedException class on a healthy office, so only
    # the bridge's own message (binaryurp/source/bridge.cxx makeCall and checkDisposed) means URP is dead.
    return "Binary URP bridge" in str(exc)


def _mark_urp_dead(exc: BaseException, where: str) -> None:
    """Record a dead URP bridge and stop scheduling more native suites."""
    _office.urp_bridge_dead = True
    _progress("ABORT: URP bridge disposed at %s: %s; remaining suites skipped" % (where, exc))
    _print_office_log_tail()


def _handle_office_abort(exc: BaseException, where: str) -> None:
    """Record an office that died during a native suite (setup, a test, or between suites).

    When this runner started soffice, ask run_all_tests to recycle it before the next suite,
    so one crash fails one test, suite, or `office` entry and later suites still run. An
    office the runner did not start (the in-LibreOffice menu run) cannot be restarted, so the
    run stops.
    """
    if _office.soffice_proc is None:
        _mark_urp_dead(exc, where)
        return
    _progress("ABORT: URP bridge disposed at %s: %s; office recycled for the remaining suites" % (where, exc))
    # Run before the recycle replaces throwaway_profile_dir with the new office's profile.
    _print_office_log_tail()
    _office.request_recycle(_OFFICE_ABORT_RECYCLE)


def _print_office_log_tail(max_lines: int = 40) -> None:
    """Echo the end of the throwaway profile's writeragent_debug.log.

    Tip: Windows soffice has no usable stderr, so this log is the only trace
    of what the extension was doing when the bridge died.
    """
    if _office.throwaway_profile_dir is None:
        return
    path = _office.throwaway_profile_dir / "user" / "config" / "writeragent_debug.log"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        _progress("OFFICE LOG none at %s" % path)
        return
    _progress("OFFICE LOG tail %s (%d of %d lines)" % (path, min(max_lines, len(lines)), len(lines)))
    for line in lines[-max_lines:]:
        _progress("OFFICE LOG | %s" % line)


def _call_with_ctx(fn: Any, ctx: Any) -> None:
    """Pass ctx only when that parameter exists. No-arg teardowns stay no-arg."""
    if "ctx" in inspect.signature(fn).parameters:
        fn(ctx=ctx)
    else:
        fn()


def run_module_suite(
    ctx: Any,
    module: Any,
    name: str,
) -> tuple[int, int, list[str]]:
    """Monolithic entry point for running a test module (legacy/menu support).
    Returns (passed, failed, log).
    """
    log.info(f"run_module_suite start: {name}")
    options = _office.options
    total_passed = 0
    total_failed = 0
    suite_log = []

    setup_func = None
    teardown_func = None
    test_funcs = []

    # Discover decorators, iterating over module dict to preserve insertion (definition) order
    for attr in module.__dict__.values():
        if callable(attr):
            # `MagicMock` returns truthy values for any attribute access, so we must
            # check for an explicit boolean marker set by our decorators.
            if getattr(attr, "_is_setup", False) is True:
                setup_func = attr
            elif getattr(attr, "_is_teardown", False) is True:
                teardown_func = attr
            elif getattr(attr, "_is_test", False) is True:
                test_funcs.append(attr)

    # Discovery fallback: if no @test functions, check for old run_*_tests approach
    if not test_funcs:
        fallback_func_name = f"run_{name.split('.')[-1].replace('_tests', '').replace('test_', '')}_tests"
        # calc.tests must map to run_calc_tests—the generic suffix rule yields run_tests_tests.
        if name == "calc.tests":
            fallback_func_name = "run_calc_tests"
        fallback_func = getattr(module, fallback_func_name, None)
        if fallback_func:
            try:
                p, f, lines = fallback_func(ctx)
                return int(p or 0), int(f or 0), list(lines or [])
            except Exception as e:
                return 0, 1, [f"EXCEPTION in {fallback_func_name}: {e}", traceback.format_exc()]

    # Do not reset the lifecycle trail here: the first test of this suite may
    # fail on factory open because the *previous suite's last test* killed URP.
    _progress(f"SUITE start {name}")
    _progress_verbose(
        "SUITE pids %s python_pid=%s soffice.bin=%s" % (name, os.getpid(), _soffice_pids())
    )
    # Isolate notebook suites in their own soffice pool.
    from tests.testing_utils import set_windows_notebook_host

    set_windows_notebook_host(
        name.endswith("test_notebook_runner_uno")
        or name.endswith("test_writer_importer_uno")
    )
    name_filters = _test_function_filters(options.filters)
    dotted_funcs = _dotted_functions_for(str(getattr(module, "__file__", "") or ""), options.filters)
    if dotted_funcs is not None:
        exact_dotted = set(dotted_funcs)
        selected = [tf for tf in test_funcs if tf.__name__ in exact_dotted]
    elif options.exact_function_names:
        exact = set(options.exact_function_names)
        selected = [tf for tf in test_funcs if tf.__name__ in exact]
    elif name_filters:
        selected = [tf for tf in test_funcs if _function_name_matches(tf.__name__, name_filters)]
    else:
        selected = list(test_funcs)
    if (dotted_funcs is not None or name_filters or options.exact_function_names) and not selected:
        msg = f"No tests matched filters {(dotted_funcs or name_filters)!r} in {name}"
        _progress(f"SUITE filter miss {name}: {name_filters}")
        set_windows_notebook_host(False)
        _progress(f"SUITE end {name} passed=0 failed=1")
        return 0, 1, [msg]
    if name_filters:
        _progress_verbose(f"SUITE selected {name}: {', '.join(tf.__name__ for tf in selected)}")

    def _note_not_run(idx: int, why: str) -> None:
        remaining = [tf.__name__ for tf in selected[idx + 1 :]]
        if remaining:
            suite_log.append(f"NOT RUN after {why}: {', '.join(remaining)}")

    def _fail_dead_office(idx: int, qual: str, test_line: str, dead_exc: BaseException, lifecycle_msg: str) -> None:
        nonlocal total_failed
        total_failed += 1
        suite_log.append(f"{test_line} — FAIL ({dead_exc})")
        suite_log.append("LIFECYCLE %s" % format_lifecycle_breadcrumb())
        _progress(lifecycle_msg)
        _progress(f"TEST end {qual} FAIL {_fail_reason_with_lifecycle(dead_exc)}")
        _handle_office_abort(dead_exc, qual)
        _note_not_run(idx, _OFFICE_ABORT_RECYCLE)
        record_test_end(qual, "FAIL")

    try:
        if setup_func:
            try:
                _call_with_ctx(setup_func, ctx)
            except unittest.SkipTest as e:
                # Same as a per-test SkipTest: suite is intentionally offline
                # (demo video, mock-sidebar without --user-profile, etc.).
                suite_log.append(f"SUITE SKIPPED: {e}")
                _progress(f"SUITE end {name} passed=0 failed=0 skipped=1")
                set_windows_notebook_host(False)
                return 0, 0, suite_log

        for idx, test_func in enumerate(selected):
            test_line = f"Running test: {test_func.__name__}"
            qual = f"{name}.{test_func.__name__}"
            record_test_start(qual, ctx)
            _progress_verbose(
                "TEST start %s soffice=%s bridge=%s"
                % (qual, _office.lc.current_start_pids, _office.lc.current_bridge or "-")
            )
            watchdog = _arm_native_test_watchdog(qual, getattr(test_func, "_timeout_sec", None))
            try:
                try:
                    # SalAbort can print after the previous TEST end OK. Fail-closed
                    # here so we do not open another Draw factory on a dying office.
                    gap_death = collect_post_test_death(ctx)
                    if gap_death:
                        dead_exc = RuntimeError(gap_death)
                        msg = (
                            "LIFECYCLE office death before TEST call %s soffice_exit=%s %s"
                            % (
                                qual,
                                _format_exit_code(_office.soffice_exit_code(), "None"),
                                format_lifecycle_breadcrumb(),
                            )
                        )
                        _fail_dead_office(idx, qual, test_line, dead_exc, msg)
                        break
                    # GHA 33703959362: execute-done then 20min silence, no TEST end.
                    # call vs returned splits body hang from post-return bookkeeping.
                    _progress(f"TEST call {qual}")
                    # In-process SalAbort text hits Python stderr; soffice PIPE drain
                    # catches the same marker from the child.
                    old_err = sys.stderr
                    sys.stderr = _StderrMarkerTee(old_err)
                    try:
                        _call_with_ctx(test_func, ctx)
                    finally:
                        sys.stderr = old_err
                    _progress(f"TEST returned {qual}")
                    # Harness attribution (not a product fix): body + @with_native_doc
                    # teardown returned, but SalAbort already printed, soffice exited,
                    # or getServiceManager is disposed. Name *this* test as the killer.
                    death = collect_post_test_death(ctx)
                    if death:
                        dead_exc = RuntimeError(death)
                        if _APPLICATION_ERROR_MARKER in death:
                            msg = (
                                "LIFECYCLE application error after TEST returned %s soffice_exit=%s %s"
                                % (
                                    qual,
                                    _format_exit_code(_office.soffice_exit_code(), "None"),
                                    format_lifecycle_breadcrumb(),
                                )
                            )
                        else:
                            msg = (
                                "LIFECYCLE office dead after TEST returned %s %s"
                                % (qual, format_lifecycle_breadcrumb())
                            )
                        _fail_dead_office(idx, qual, test_line, dead_exc, msg)
                        break
                finally:
                    if watchdog.disarm():
                        raise _NativeTestTimeout(
                            watchdog.timeout_message(),
                            killed=watchdog.killed,
                        )
                total_passed += 1
                suite_log.append(f"{test_line} — OK")
                record_test_end(qual, "OK")
                exit_code = _office.soffice_exit_code()
                _progress(f"TEST end {qual} OK")
                _progress_verbose(
                    "TEST end detail %s soffice=%s exit=%s"
                    % (qual, _office.lc.last_end_pids, "-" if exit_code is None else exit_code)
                )
            except _NativeTestTimeout as e:
                total_failed += 1
                crumb = format_lifecycle_breadcrumb()
                suite_log.append(f"{test_line} — FAIL ({e})")
                suite_log.append(f"LIFECYCLE {crumb}")
                _note_not_run(idx, "timeout")
                _progress(f"TEST end {qual} FAIL {e}")
                record_test_end(qual, "FAIL")
                if e.killed:
                    _office.request_recycle("timeout")
                break
            except unittest.SkipTest as e:
                total_passed += 1
                suite_log.append(f"{test_line} — OK (skipped) ({e})")
                record_test_end(qual, "SKIP")
                _progress(f"TEST end {qual} SKIP")
            except Exception as e:
                total_failed += 1
                crumb = format_lifecycle_breadcrumb()
                suite_log.append(f"{test_line} — FAIL ({type(e).__name__}: {e})")
                suite_log.append(f"LIFECYCLE {crumb}")
                suite_log.append(traceback.format_exc())
                _progress(f"TEST end {qual} FAIL {_fail_reason_with_lifecycle(e)}")
                record_test_end(qual, "FAIL")
                if _is_uno_bridge_disposed(e):
                    _progress("LIFECYCLE URP dispose at %s %s" % (qual, crumb))
                    _handle_office_abort(e, qual)
                    _note_not_run(idx, _OFFICE_ABORT_RECYCLE)
                    break
            finally:
                watchdog.disarm()

    except Exception as e:
        total_failed += 1
        suite_log.append(f"SUITE ABORTED EXCEPTION: {e}")
        suite_log.append(traceback.format_exc())
        if _is_uno_bridge_disposed(e):
            # The office died in @setup: recycle it like a death inside a test, and list every selected test as not run.
            _handle_office_abort(e, "%s setup" % name)
            _note_not_run(-1, _OFFICE_ABORT_RECYCLE)
    finally:
        if teardown_func:
            try:
                _call_with_ctx(teardown_func, ctx)
            except Exception as e:
                if _is_uno_bridge_disposed(e):
                    suite_log.append(f"TEARDOWN SKIPPED: UNO bridge disposed ({e})")
                else:
                    total_failed += 1
                    suite_log.append(f"TEARDOWN EXCEPTION: {e}")
                    suite_log.append(traceback.format_exc())

    set_windows_notebook_host(False)
    _progress(f"SUITE end {name} passed={total_passed} failed={total_failed}")
    return total_passed, total_failed, suite_log


def run_all_tests(ctx: Any) -> str:
    """Run all in-process WriterAgent tests and return a JSON summary string.

    The JSON structure is:
        {
          "total_passed": int,
          "total_failed": int,  # omitted when zero
          "suites": [
            {
              "name": "writer.format_tests",
              "failed": int,  # omitted when zero
              "log": ["Running test: foo — OK", "Running test: bar — FAIL (...)", ...]
            },
            ...
          ]
        }

    This is intentionally minimal and self-contained so we don't need pytest
    inside LibreOffice. External callers can parse this JSON, print a report,
    and use total_failed as an exit code condition.
    """
    office = _office
    options = office.options
    office.urp_bridge_dead = False
    office.reset_lifecycle_breadcrumb()
    # Stage doc.agent_edit_review_mode in memory ("off" unless a suite sets
    # it) for the whole run; scoped_config_overrides owns the save routing.
    from plugin.framework.config import scoped_config_overrides

    config_override = scoped_config_overrides({"doc.agent_edit_review_mode": "off"})
    config_override.__enter__()
    try:
        suites: List[Dict[str, Any]] = []
        total_passed = 0
        total_failed = 0
        keeper_doc = None

        if not options.use_user_profile:
            try:
                _progress_verbose(
                    "KEEPER load start target=_blank hidden=True "
                    "python_pid=%s soffice=%s" % (os.getpid(), _soffice_pids())
                )
                keeper_doc = _open_keeper(ctx)
                keeper_uid = str(getattr(keeper_doc, "RuntimeUID", None) or "-")
                _progress_verbose(
                    "KEEPER load done ok=%s uid=%s python_pid=%s soffice=%s"
                    % (keeper_doc is not None, keeper_uid, os.getpid(), _soffice_pids())
                )
            except Exception as e:
                log.warning("run_all_tests: could not create keeper document: %s", e)
                if _is_uno_bridge_disposed(e):
                    _mark_urp_dead(e, "keeper document")
                    return json.dumps(
                        {
                            "total_passed": 0,
                            "total_failed": 1,
                            "suites": [
                                {
                                    "name": "bootstrap",
                                    "failed": 1,
                                    "log": [
                                        "could not create keeper document: %s" % e,
                                        "ABORT: URP disposed; not running remaining UNO suites",
                                    ],
                                }
                            ],
                        },
                        ensure_ascii=False,
                        indent=2,
                    )

        # Initialize the tool registry (Writer/Calc/Draw modules) before loading any
        # UNO test file, so every suite's get_tools() sees the full registry.
        # Extension startup already calls mark_initialized; this is a no-op then.
        try:
            _rebootstrap_ctx(ctx)
        except Exception as e:
            log.warning("run_all_tests: bootstrap failed (in-LO tool tests may fail): %s", e)

        from plugin.framework.constants import get_plugin_dir
        import importlib.util

        repo_root = os.path.dirname(get_plugin_dir())
        tests_root = os.path.join(repo_root, "tests")

        if os.path.isdir(tests_root):
            # Discover ``*_uno.py`` recursively under tests/ (collocated with the module).
            # Gather all candidates
            test_candidates = []
            has_scripts = os.path.isdir(os.path.join(repo_root, "scripts"))

            for root, dirs, files in os.walk(tests_root):
                if root == tests_root:
                    if not has_scripts and "scripts" in dirs:
                        dirs.remove("scripts")
                    # Skip sibling uno-probe.sh throwaway copies unless explicitly targeted by filter.
                    dirs[:] = [
                        d
                        for d in dirs
                        if not d.startswith(PROBE_DIR_PREFIX)
                        or any(d in token.replace("\\", "/") for token in options.filters)
                    ]
                for filename in files:
                    if not (filename.startswith("test_") and filename.endswith("_uno.py")):
                        continue
                    # Demo scenes drive the user's real profile, so they are user-profile-only too.
                    user_only = filename in _USER_PROFILE_ONLY_UNO or filename in _DEMO_ONLY_UNO
                    if user_only != options.use_user_profile:
                        continue
                    # Demo scenes only via make demo-video (WRITERAGENT_DEMO=1).
                    if filename in _DEMO_ONLY_UNO and os.environ.get("WRITERAGENT_DEMO") != "1":
                        continue
                    full_path = os.path.join(root, filename)
                    test_candidates.append(full_path)

            bare_err: str | None = None
            if options.filters:
                expanded, bare_err = _expand_bare_test_filters(
                    options.filters, test_candidates, repo_root
                )
                if bare_err:
                    test_candidates = []
                else:
                    options.filters = expanded

            if options.shard and test_candidates:
                # Pack the full discovered set first so ``--shard N`` plus a name
                # filter matches the CI assignment, then apply filters.
                shard_of = _uno_shards_for(
                    [os.path.relpath(path, repo_root).replace(os.sep, "/") for path in test_candidates]
                )
                test_candidates = [
                    path
                    for path in test_candidates
                    if shard_of[os.path.relpath(path, repo_root).replace(os.sep, "/")] == options.shard
                ]
            test_candidates = [
                path for path in test_candidates if _module_matches_filters(path, options.filters)
            ]

            if not test_candidates:
                reason = bare_err or (
                    "No native test suites matched filters %r" % (options.filters,)
                    if options.filters
                    else "No native test suites found under %s" % tests_root
                )
                _progress("SUITE discovery miss: %s" % reason)
                suites.append({"name": "discovery", "failed": 1, "log": [reason]})
                total_failed += 1

            skip_keeper_close = False
            if options.soak_repeat > 1:
                _progress_verbose(
                    "SOAK start rounds=%s suites=%s filter=%s"
                    % (options.soak_repeat, len(test_candidates), options.filters or "-")
                )
            for soak_i in range(options.soak_repeat):
                if options.soak_repeat > 1:
                    _progress_verbose("SOAK iter %s/%s" % (soak_i + 1, options.soak_repeat))
                if office.urp_bridge_dead:
                    _progress("SOAK stop: URP already disposed")
                    break
                ordered_candidates = sorted(test_candidates, key=_native_suite_sort_key)
                skip_keeper_close = False
                for i, module_path in enumerate(ordered_candidates):
                    filename = os.path.basename(module_path)
                    if not office.urp_bridge_dead:
                        # Nothing closes the component context except office shutdown, so any
                        # failure here means the office died in the previous suite's teardown or
                        # before the first suite. A runner-started office is recycled and the
                        # death is recorded as one `office` failure. An office the runner did
                        # not start stops the run (_handle_office_abort marks it dead).
                        try:
                            ctx.getServiceManager()
                        except Exception as exc:
                            _handle_office_abort(exc, "start of %s" % filename)
                            if not office.urp_bridge_dead:
                                # Report the crashed office's exit code before _recycle_harness_office replaces soffice_proc.
                                _report_office_exit()
                                ctx, keeper_doc = _recycle_harness_office(
                                    ctx, office.consume_recycle_request()
                                )
                                office_msg = (
                                    "office died before %s; office recycle failed; remaining suites did not run"
                                    if office.urp_bridge_dead
                                    else "office died before %s; office recycled"
                                ) % filename
                                suites.append({"name": "office", "failed": 1, "log": [office_msg]})
                                total_failed += 1
                    if office.urp_bridge_dead:
                        _progress("SUITE skip remaining: URP already disposed")
                        break

                    # Construct a unique module name for sys.modules to avoid collisions
                    # during the recursive walk.
                    rel_path = os.path.relpath(module_path, tests_root)
                    sys_module_name = "plugin.tests." + rel_path[:-3].replace(os.sep, ".")

                    try:
                        spec = importlib.util.spec_from_file_location(sys_module_name, module_path)
                        assert spec is not None and spec.loader is not None
                        test_module = importlib.util.module_from_spec(spec)
                        sys.modules[sys_module_name] = test_module
                        spec.loader.exec_module(test_module)

                        # Menu-only facade (e.g. calc ``test_calc_uno``): aggregates other UNO
                        # modules via ``run_calc_tests`` / ``run_integration_tests`` and must not
                        # run here — ``'_uno.py' in filename`` matches it, but it has no
                        # ``@native_test`` and the generic fallback name would not map to those runners.
                        if getattr(test_module, "SKIP_NATIVE_RUN_ALL", False):
                            continue

                        suite_name = sys_module_name.replace("plugin.tests.", "")
                        p, f, suite_log = run_module_suite(ctx, test_module, suite_name)
                        entry: Dict[str, Any] = {"name": suite_name, "log": suite_log}
                        if f:
                            entry["failed"] = f
                        suites.append(entry)
                        total_passed += p
                        total_failed += f
                        # Windows headless uses the "win" VCL plugin (real HWND/GDI quotas);
                        # sample before consume_recycle_request so this describes the office that ran the suite.
                        if sys.platform == "win32" and not office.urp_bridge_dead:
                            _progress(
                                "OFFICE RESOURCES after %s %s"
                                % (suite_name, _soffice_resources_note())
                            )
                        aborted = _OFFICE_ABORT_RECYCLE in office.recycle_reasons
                        reason = office.consume_recycle_request()
                        if reason:
                            if aborted:
                                # Report the crashed office's exit code before it is replaced or stopped;
                                # no test watchdog is armed between suites.
                                _report_office_exit()
                            more = i + 1 < len(ordered_candidates) or soak_i + 1 < options.soak_repeat
                            if more:
                                ctx, keeper_doc = _recycle_harness_office(ctx, reason)
                            else:
                                # GHA 34551644954: rebootstrap then hung the next
                                # scalc load. No remaining suites — just kill.
                                _progress_verbose(
                                    "LIFECYCLE recycle office skipped reason=%s; no remaining suites"
                                    % reason
                                )
                                skip_keeper_close = True
                    except Exception as e:
                        # A *_uno.py that fails to import or has a syntax error counts as one failed suite. SKIP_NATIVE_RUN_ALL above is the only skip.
                        load_name = sys_module_name.replace("plugin.tests.", "")
                        message = "%s: %s" % (type(e).__name__, e)
                        print("Error loading %s: %s" % (filename, message), flush=True)
                        suites.append(
                            {
                                "name": load_name,
                                "failed": 1,
                                "log": [
                                    "Error loading %s: %s" % (load_name, message),
                                    traceback.format_exc(),
                                ],
                            }
                        )
                        total_failed += 1

            # A death in the last suite's teardown otherwise exits 0; after a skipped recycle
            # the office may be wedged and is terminated below, so it is not probed.
            if not skip_keeper_close and not office.urp_bridge_dead:
                try:
                    ctx.getServiceManager()
                except Exception as exc:
                    _mark_urp_dead(exc, "after last suite")

            # Report once after every watchdog is disarmed and joined; running the 10 s
            # wait inside _mark_urp_dead could fire an armed watchdog and double-count a timeout.
            if office.urp_bridge_dead:
                _report_office_exit()

            if skip_keeper_close:
                # Leftover peer docs / Impress: do not close(True). Kill soffice.
                _progress_verbose("LIFECYCLE terminate office start")
                _terminate_bootstrap_soffice()
                _progress_verbose("LIFECYCLE terminate office done")
                keeper_doc = None
        else:
            reason = "Tests directory not found: %s (tests not bundled?)" % tests_root
            _progress("SUITE discovery miss: %s" % reason)
            suites.append({"name": "discovery", "failed": 1, "log": [reason]})
            total_failed += 1

        if keeper_doc is not None:
            try:
                _progress_verbose("KEEPER close start")
                keeper_doc.close(True)
                _progress_verbose("KEEPER close done")
            except Exception:
                _progress("KEEPER close failed")

        if office.urp_bridge_dead and not total_failed:
            # The office died outside any test (suite teardown, failed recycle), so no test
            # failed, but the remaining suites did not run.
            suites.append(
                {
                    "name": "office",
                    "failed": 1,
                    "log": ["office died; remaining suites did not run"],
                }
            )
            total_failed += 1

        summary: Dict[str, Any] = {"total_passed": total_passed, "suites": suites}
        if total_failed:
            summary["total_failed"] = total_failed
        return json.dumps(summary, ensure_ascii=False, indent=2)
    finally:
        config_override.__exit__(None, None, None)


def _ensure_libreoffice_python_path() -> None:
    """Add standard LibreOffice installation directories to sys.path if not present.

    On macOS, ``officehelper.py`` / ``uno.py`` live in ``Contents/Resources``
    (LibreOffice ``LIBO_LIB_PYUNO_FOLDER``), not next to the framework
    ``python3`` symlink (not LO's bundled interpreter on macOS). Homebrew Caskroom
    copies of the same app bundle are included so a non-``/Applications``
    install still resolves.
    """
    candidates = [
        # Linux standard paths
        Path("/usr/lib/libreoffice/program"),
        Path("/usr/lib/python3/dist-packages"),
        Path("/usr/lib64/libreoffice/program"),
        Path("/opt/libreoffice/program"),
        # macOS standard paths (officehelper.py is here, not in the framework)
        Path("/Applications/LibreOffice.app/Contents/Resources"),
        Path("/Applications/LibreOffice.app/Contents/Frameworks"),
        Path("/Applications/LibreOffice.app/Contents/MacOS"),
        # Windows standard paths
        Path(os.environ.get("PROGRAMFILES", "C:\\Program Files") + "\\LibreOffice\\program"),
    ]
    for cask_root in (
        Path("/opt/homebrew/Caskroom/libreoffice"),
        Path("/usr/local/Caskroom/libreoffice"),
    ):
        if cask_root.is_dir():
            candidates.extend(cask_root.glob("*/LibreOffice.app/Contents/Resources"))
            candidates.extend(cask_root.glob("*/LibreOffice.app/Contents/Frameworks"))
            candidates.extend(cask_root.glob("*/LibreOffice.app/Contents/MacOS"))
    for p in candidates:
        if p.is_dir() and str(p) not in sys.path:
            sys.path.append(str(p))


def _alias_runner_module() -> None:
    """``python -m`` executes this file as ``__main__``; tests import the package name."""
    sys.modules["plugin.testing_runner"] = sys.modules[__name__]


def main() -> int:
    """Command-line entrypoint: bootstrap LO and run tests.

    This lets you run tests from a normal shell without clicking menus::

        python -m plugin.testing_runner
        python -m plugin.testing_runner tests/chatbot/test_mock_llm_sidebar_uno.py E
        python -m plugin.testing_runner --user-profile …/test_mock_llm_sidebar_uno.py f3a
        python -m plugin.testing_runner --repeat 20 test_draw_uno
        python -m plugin.testing_runner --repeat 50 --pair tree-math
        python -m plugin.testing_runner --shard 2

    Extra tokens select tests: packet letter (``B``/``C``/``D``/``E``/``F``/``G``/``P``/``K``/``T``/``R``), case id
    (``f3a`` / ``p1`` / ``k1``), or full ``test_*`` name. Prefer ``make test-mock-sidebar FILTER=P``
    for the dual-sidebar peer Packet.

    ``--repeat N`` (or ``WRITERAGENT_UNO_SOAK=N``) re-runs selected suites in the
    same soffice process to stress native-doc open/close. Draw subset::

        make test-uno-soak
        make test-uno-soak PAIR=tree-math REPEAT=50
        make test-uno-soak FILTER="test_get_draw_tree test_insert_math_draw" REPEAT=50

    ``--shard N`` runs only the suite files packed into shard N of
    ``UNO_SHARD_COUNT`` (PR CI runs each shard as its own job). It combines
    with other filters.

    See ``docs/framework/uno-test-lifecycle.md``.

    The import of officehelper/uno is done lazily so that this module
    can still be imported inside LibreOffice without pulling them in.
    """
    _ensure_libreoffice_python_path()
    try:
        import officehelper  # noqa: F401  # pyright: ignore[reportUnusedImport]
    except ImportError as exc:
        # ImportError is also raised when officehelper.py is found but its
        # ``import uno`` fails (missing PYTHONPATH / URE_BOOTSTRAP on Darwin).
        print("ERROR: officehelper module is not available; run with LibreOffice's Python.", flush=True)
        print("  (%s: %s)" % (type(exc).__name__, exc), flush=True)
        return 1

    _office.options.filters = _parse_cli_args(sys.argv[1:], _office.options)

    # WRITERAGENT_TESTING only short-circuits MainThread inline execution; it does
    # NOT disable Layer A (WRITERAGENT_UNO_THREAD_GUARD). Use make lo-test-threadguard
    # to run this suite with the viral UNO proxy so worker-thread violations fail loudly.
    os.environ["WRITERAGENT_TESTING"] = "1"
    from plugin.framework.queue_executor import install_from_environ

    install_from_environ()

    try:
        ctx = _bootstrap_office()
    except Exception as e:
        # Hard fail: silent SKIP hid broken officehelper soffice= command strings
        # on rolling LO (CachyOS) while Ubuntu CI still used shell=True.
        print(
            "ERROR: LibreOffice UNO bootstrap failed; cannot run in-LO tests.\n"
            "  (%s: %s)" % (type(e).__name__, e),
            flush=True,
        )
        return 1

    summary_json = run_all_tests(ctx)
    print(summary_json, flush=True)

    summary = json.loads(summary_json)

    # _exit_after_summary stops a headless office after a clean pass; the caller reaps the rest.

    # Print a compact "tail" summary so callers can scan results quickly
    # even when the output above includes verbose tracebacks/log spam.
    total_passed = summary["total_passed"]
    total_failed = summary.get("total_failed", 0)
    print(f'"total_passed": {total_passed},', flush=True)
    if total_failed:
        print(f'"total_failed": {total_failed},', flush=True)

    return 0 if total_failed == 0 else 1


def _exit_after_summary(code: int) -> None:
    """End ``python -m plugin.testing_runner`` after the suite summary.

    After a clean pass, normal interpreter shutdown runs pyuno / LibreOffice
    destructors, which can SIGABRT (``FATAL: exception not rethrown`` /
    ``Fatal Python error: Aborted``) after every suite has printed
    ``total_passed`` with zero failures, failing ``test-uno`` with exit 134.
    A clean pass stops the headless office and deletes its profiles before
    ``os._exit(0)`` skips atexit and GC of UNO proxies. A failure keeps both
    so diagnostics remain available; the Makefile ``lo-kill`` still reaps
    anything left.

    A non-zero *code* still raises ``SystemExit`` so real test / bootstrap
    failures stay visible. Do not hard-exit 0 when the summary failed.
    """
    if code == 0:
        _remove_throwaway_profiles()
        os._exit(0)
    for profile in _office.throwaway_profile_dirs:
        _progress("OFFICE PROFILE kept for debugging: %s" % profile)
    raise SystemExit(code)


if __name__ == "__main__":
    _alias_runner_module()
    _exit_after_summary(main())
