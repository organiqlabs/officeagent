"""Tests for plugin.framework.client.api_config and the config-leaf split."""

from __future__ import annotations

import ast
from pathlib import Path

from plugin.framework.client.api_config import fill_api_key, validate_api_config

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONFIG_PY = _REPO_ROOT / "plugin" / "framework" / "config.py"


class TestValidateApiConfigPlaceholders:
    def test_rejects_connection_failed_placeholder(self):
        ok, err = validate_api_config({"endpoint": "https://api.z.ai/api/paas", "model": "(Connection failed)"})
        assert not ok
        assert "valid model" in err.lower()

    def test_accepts_real_model(self):
        ok, err = validate_api_config({"endpoint": "https://api.z.ai/api/paas", "model": "glm-5.2"})
        assert ok
        assert err == ""


def test_fill_api_key_reads_only_a_missing_key(fake_keystore):
    from plugin.framework import keystore
    from plugin.framework.config import save
    from plugin.framework.send_cancellation import SendCancellation

    endpoint = "https://openrouter.ai/api"
    save({"api_keys_by_endpoint": {endpoint: "sk-1"}})
    keystore.reset_for_tests(fake_keystore)

    scope = SendCancellation()
    missing_cfg = {"endpoint": endpoint}
    fill_api_key(missing_cfg, cancel=scope)
    assert missing_cfg["api_key"] == "sk-1"
    assert fake_keystore.get_calls == 1
    assert fake_keystore.last_cancel is scope

    present_cfg = {"endpoint": endpoint, "api_key": ""}
    fill_api_key(present_cfg)
    assert present_cfg["api_key"] == ""
    assert fake_keystore.get_calls == 1


def test_config_module_does_not_import_client_model_modules():
    """plugin.framework.config is a leaf: no import of model_fetcher or model_lru at any scope.

    Both modules import config at module top, so any import in the other
    direction (including function-level ones) is the cycle this split breaks.
    """
    tree = ast.parse(_CONFIG_PY.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    cycle_edges = {"plugin.framework.client.model_fetcher", "plugin.framework.model_lru"}
    assert imported & cycle_edges == set()
