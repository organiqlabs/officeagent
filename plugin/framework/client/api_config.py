# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Bundled API config helpers for LlmClient.

``get_api_config`` builds the dict ``LlmClient`` takes from the stored settings,
``fill_api_key`` reads a missing key on the worker that sends the request, and
``validate_api_config`` checks the dict before a send. They live in the client
layer so ``plugin.framework.config`` stays a leaf that ``model_fetcher`` and
``model_lru`` import without a cycle.

Config and model lookups go through their modules at call time, so tests that
patch ``plugin.framework.config.get_config`` or
``plugin.framework.client.model_fetcher.get_text_model`` keep working.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plugin.framework import config as fw_config
from plugin.framework import config_schema
from plugin.framework import model_lru
from plugin.framework.client import model_fetcher
from plugin.framework.client.provider_detection import is_openrouter_endpoint, is_openwebui_endpoint
from plugin.framework.i18n import _

if TYPE_CHECKING:
    from plugin.framework.send_cancellation import SendCancellation


def get_api_config(*, with_api_key: bool = True) -> dict[str, Any]:
    """Build API config dict for LlmClient. Pass to LlmClient(config, ctx).

    ``with_api_key=False`` is for UI-thread callers. Reading a locked keyring
    opens an unlock prompt and blocks until the user answers, and on the UI
    thread LibreOffice stops repainting. The worker that sends the request
    calls ``fill_api_key``.
    """
    endpoint = fw_config.get_current_endpoint().rstrip("/")

    is_openwebui = is_openwebui_endpoint(endpoint, explicit_is_openwebui=fw_config.get_config("is_openwebui"))
    is_openrouter = is_openrouter_endpoint(endpoint, explicit_is_openrouter=fw_config.get_config("is_openrouter"))

    api_config: dict[str, Any] = {
        "endpoint": endpoint,
        "model": model_fetcher.get_text_model(),
        "is_openwebui": is_openwebui,
        "is_openrouter": is_openrouter,
        "seed": fw_config.get_config("seed"),
        "request_timeout": fw_config.get_config("request_timeout"),
        "chat_max_tool_rounds": fw_config.get_config("chatbot.max_tool_rounds"),
        "parallel_tool_calls": fw_config.get_config("parallel_tool_calls"),
    }
    if with_api_key:
        api_config["api_key"] = fw_config.get_api_key_for_endpoint(endpoint)
    # Per-endpoint text slots ride along under their registry keys when set
    # for this endpoint; a new registry slot is included with no edit here.
    for slot_key in config_schema.ENDPOINT_TEXT_SLOT_KEYS:
        slot_value = fw_config.get_endpoint_text_slot(slot_key, endpoint)
        if slot_value:
            api_config[slot_key] = slot_value

    temp = float(fw_config.get_config("temperature"))
    if temp >= 0:
        api_config["temperature"] = temp

    if is_openrouter:
        ore = fw_config.get_config("openrouter_chat_extra")
        if isinstance(ore, dict) and ore:
            api_config["openrouter_chat_extra"] = ore

    return api_config


def fill_api_key(api_config: dict[str, Any], cancel: SendCancellation | None = None) -> None:
    """Read the key that ``get_api_config(with_api_key=False)`` left out; a key already present is kept.

    Call on the worker that sends the request: reading a locked keyring blocks
    until the user answers its unlock prompt. Takes the dict, not the client,
    because a shared client's ``config`` can be replaced while the prompt is open.
    """
    if "api_key" not in api_config:
        api_config["api_key"] = fw_config.get_api_key_for_endpoint(api_config.get("endpoint"), cancel=cancel)


def validate_api_config(api_config: dict[str, Any]) -> tuple[bool, str]:
    """Validate API config dict (from get_api_config). Returns (ok: bool, error_message: str)."""
    endpoint = (api_config.get("endpoint") or "").strip()
    if not endpoint:
        return (False, _("Please set Endpoint in Settings."))
    model = (api_config.get("model") or "").strip()
    if not model:
        return (False, _("Please set Model in Settings."))
    if model_lru.is_model_combobox_placeholder(model):
        return (False, _("Please select a valid model in Settings (not a placeholder)."))
    return (True, "")
