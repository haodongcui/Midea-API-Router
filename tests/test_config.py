from __future__ import annotations

import json

import pytest

from midea_api_router.config import ConfigError, load_config


def test_default_loopback_gateway_key(monkeypatch):
    monkeypatch.setenv("MIDEA_API_KEY", "key")
    monkeypatch.setenv("MIDEA_AIGC_USER", "user")
    monkeypatch.delenv("MIDEA_ROUTER_API_KEY", raising=False)
    monkeypatch.delenv("MIDEA_GATEWAY_KEY", raising=False)
    config = load_config()
    assert config.gateway_api_key == "midea-local-router"
    assert config.model == "deepseek_v4"


def test_non_loopback_requires_explicit_gateway_key(monkeypatch):
    monkeypatch.setenv("MIDEA_API_KEY", "key")
    monkeypatch.setenv("MIDEA_AIGC_USER", "user")
    monkeypatch.delenv("MIDEA_ROUTER_API_KEY", raising=False)
    monkeypatch.delenv("MIDEA_GATEWAY_KEY", raising=False)
    with pytest.raises(ConfigError):
        load_config({"host": "0.0.0.0"})


def test_json_api_key_file(monkeypatch, tmp_path):
    monkeypatch.delenv("MIDEA_API_KEY", raising=False)
    monkeypatch.delenv("MIDEA_AIGC_USER", raising=False)
    key_file = tmp_path / "credentials.json"
    key_file.write_text(
        json.dumps({"api_key": "from-file", "aigc_user": "file-user"}),
        encoding="utf-8",
    )
    config = load_config({"api_key_file": str(key_file)})
    assert config.api_key == "from-file"
    assert config.aigc_user == "file-user"
