from __future__ import annotations

import os

import pytest

from midea_api_router import config as config_module
from midea_api_router.config import RouterConfig


@pytest.fixture(autouse=True)
def isolate_config_environment(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("MIDEA_", "ROUTER_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.chdir(tmp_path)


def make_config(**overrides) -> RouterConfig:
    values = {
        "api_url": "https://upstream.test/v1/chat/completions",
        "model": "deepseek_v4",
        "aigc_user": "tester",
        "api_key": "upstream-secret",
        "gateway_api_key": "local-secret",
        "gateway_key_explicit": True,
        "expose_reasoning": True,
    }
    values.update(overrides)
    return RouterConfig(**values)
