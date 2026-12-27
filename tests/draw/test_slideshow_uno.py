# WriterAgent - slide show tools against a live Impress document (headless-safe paths).
from __future__ import annotations

import json

from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc
from tests.draw.draw_tool_helpers import exec_tool_json


@native_test
@with_native_doc("impress", reuse=False)
def test_slideshow_status_configure_stop(ctx, doc):
    status = json.loads(exec_tool_json(doc, ctx, "slideshow_status", {}))
    assert status["status"] == "ok", status
    assert status["running"] is False
    assert status["settings"]["IsFullScreen"] is True

    configured = json.loads(exec_tool_json(doc, ctx, "slideshow_configure", {"is_endless": True, "allow_animations": False}))
    assert configured["status"] == "ok", configured
    assert configured["settings"]["IsEndless"] is True
    assert configured["settings"]["AllowAnimations"] is False

    missing = json.loads(exec_tool_json(doc, ctx, "slideshow_configure", {"custom_show": "NoSuchShow"}))
    assert missing["code"] == "CUSTOM_PRESENTATION_NOT_FOUND", missing

    stopped = json.loads(exec_tool_json(doc, ctx, "slideshow_stop", {}))
    assert stopped == {"status": "ok", "was_running": False, "running": False}, stopped


@native_test
@with_native_doc("impress", reuse=False)
def test_slideshow_start_refused_headless(ctx, doc):
    # Headless test LO has no active top window; start must refuse instead
    # of aborting the process (verified live: pres.start() SalAborts).
    res = json.loads(exec_tool_json(doc, ctx, "slideshow_start", {}))
    assert res["code"] == "NO_ACTIVE_WINDOW", res
    status = json.loads(exec_tool_json(doc, ctx, "slideshow_status", {}))
    assert status["running"] is False
