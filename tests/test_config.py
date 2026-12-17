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


def test_yaml_config_file(tmp_path):
    config_file = tmp_path / "custom.yml"
    config_file.write_text(
        """
server:
  host: 0.0.0.0
  port: 9123
  gateway_key: yaml-gateway-key
midea:
  api_url: https://yaml.test/v1/chat/completions
  model: deepseek-flash
  aigc_user: yaml-user
  api_key: yaml-secret
  reasoning_effort: high
  max_tokens: 2048
  timeout_seconds: 60
  connect_timeout_seconds: 5
  expose_reasoning: false
  trust_env: false
  verify_tls: false
  tls_ca_file: /tmp/ca.pem
  extra_headers:
    X-Team: platform
  model_map:
    deepseek-flash: deepseek_v4
logging:
  level: debug
""",
        encoding="utf-8",
    )

    config = load_config({"config": str(config_file)})

    assert config.config_file == str(config_file)
    assert config.host == "0.0.0.0"
    assert config.port == 9123
    assert config.gateway_api_key == "yaml-gateway-key"
    assert config.gateway_key_explicit is True
    assert config.api_url == "https://yaml.test/v1/chat/completions"
    assert config.model == "deepseek-flash"
    assert config.aigc_user == "yaml-user"
    assert config.api_key == "yaml-secret"
    assert config.reasoning_effort == "high"
    assert config.max_tokens == 2048
    assert config.timeout_seconds == 60.0
    assert config.connect_timeout_seconds == 5.0
    assert config.expose_reasoning is False
    assert config.trust_env is False
    assert config.verify_tls is False
    assert config.tls_ca_file == "/tmp/ca.pem"
    assert config.extra_headers == {"X-Team": "platform"}
    assert config.model_map == {"deepseek-flash": "deepseek_v4"}
    assert config.log_level == "DEBUG"


def test_cli_and_env_override_yaml(monkeypatch, tmp_path):
    config_file = tmp_path / "router-config.yml"
    config_file.write_text(
        """
server:
  host: 127.0.0.1
  port: 8787
midea:
  aigc_user: yaml-user
  api_key: yaml-secret
  model: yaml-model
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("MIDEA_AIGC_USER", "env-user")
    monkeypatch.setenv("MIDEA_MODEL", "env-model")
    monkeypatch.setenv("ROUTER_PORT", "9000")

    config = load_config(
        {"config": str(config_file), "host": "0.0.0.0", "gateway_key": "cli-key"}
    )

    assert config.host == "0.0.0.0"
    assert config.port == 9000
    assert config.aigc_user == "env-user"
    assert config.model == "env-model"
    assert config.api_key == "yaml-secret"
    assert config.gateway_api_key == "cli-key"


def test_default_router_yml_is_loaded(tmp_path):
    config_file = tmp_path / "router-config.yml"
    config_file.write_text(
        """
midea:
  api_key: local-key
  aigc_user: local-user
""",
        encoding="utf-8",
    )

    config = load_config()

    assert config.api_key == "local-key"
    assert config.aigc_user == "local-user"
    assert config.config_file == str(config_file)


def test_unknown_yaml_key_raises(tmp_path):
    config_file = tmp_path / "router-config.yml"
    config_file.write_text("midea:\n  unknown_key: true\n", encoding="utf-8")

    with pytest.raises(ConfigError, match="Unknown key"):
        load_config({"config": str(config_file)})


def test_missing_explicit_config_raises(tmp_path):
    with pytest.raises(ConfigError, match="Config file not found"):
        load_config({"config": str(tmp_path / "missing.yml")})
