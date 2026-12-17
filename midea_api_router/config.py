from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

DEFAULT_API_URL = (
    "https://aimpapi.midea.com/t-aigc/" "aimp-deepseek-v4-flash/v1/chat/completions"
)
DEFAULT_MODEL = "deepseek_v4"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
DEFAULT_LOCAL_KEY = "midea-local-router"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
ALLOWED_REASONING_EFFORTS = {"none", "low", "high", "xhigh", "max"}
PROJECT_ROOT = Path(__file__).resolve().parent.parent
YAML_CONFIG_FILENAME = "router-config.yml"
CONFIG_ENV_NAME = "MIDEA_ROUTER_CONFIG"
SECTION_KEYS = {
    "server": {
        "host": "host",
        "port": "port",
        "gateway_key": "gateway_key",
    },
    "midea": {
        "api_url": "api_url",
        "model": "model",
        "aigc_user": "aigc_user",
        "api_key": "api_key",
        "api_key_file": "api_key_file",
        "reasoning_effort": "reasoning_effort",
        "max_tokens": "max_tokens",
        "timeout_seconds": "timeout",
        "connect_timeout_seconds": "connect_timeout",
        "expose_reasoning": "expose_reasoning",
        "trust_env": "trust_env",
        "verify_tls": "verify_tls",
        "tls_ca_file": "tls_ca_file",
        "extra_headers": "extra_headers",
        "model_map": "model_map",
    },
    "logging": {
        "level": "log_level",
    },
}


class ConfigError(ValueError):
    pass


def _get_value(
    values: dict[str, Any] | None,
    file_values: dict[str, Any],
    key: str,
    env_name: str,
    default: Any = None,
) -> Any:
    if values and values.get(key) is not None:
        return values[key]
    env_value = os.environ.get(env_name)
    if env_value is not None and env_value.strip() != "":
        return env_value.strip()
    if file_values.get(key) is not None:
        return file_values[key]
    return default


def _parse_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"Invalid boolean value: {value!r}")


def _parse_int(value: Any, name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be an integer") from exc
    if parsed <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return parsed


def _parse_float(value: Any, name: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if parsed <= 0:
        raise ConfigError(f"{name} must be greater than zero")
    return parsed


def _parse_json_object(value: Any, name: str) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{name} must be a valid JSON object") from exc
    if not isinstance(parsed, dict):
        raise ConfigError(f"{name} must be a JSON object")
    return parsed


def _load_yaml_config(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"Unable to read config file: {path}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML config file {path}: {exc}") from exc

    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"Config file must contain a YAML mapping: {path}")

    result: dict[str, Any] = {}
    for section_name, raw_section in raw.items():
        if section_name not in SECTION_KEYS:
            raise ConfigError(f"Unknown top-level key in {path}: {section_name}")
        if raw_section is None:
            continue
        if not isinstance(raw_section, dict):
            raise ConfigError(
                f"Section '{section_name}' must be a mapping in {path}"
            )

        field_map = SECTION_KEYS[section_name]
        for raw_key, raw_value in raw_section.items():
            if raw_key not in field_map:
                raise ConfigError(
                    f"Unknown key in {path}: {section_name}.{raw_key}"
                )
            if raw_value is None:
                continue
            if isinstance(raw_value, str):
                raw_value = raw_value.strip()
                if raw_value == "":
                    continue

            target_key = field_map[raw_key]
            if target_key in {"extra_headers", "model_map"} and not isinstance(
                raw_value, dict
            ):
                raise ConfigError(
                    f"{section_name}.{raw_key} must be a mapping in {path}"
                )
            result[target_key] = raw_value
    return result


def _resolve_config_path(explicit: str | None) -> Path | None:
    configured_path = explicit or os.environ.get(CONFIG_ENV_NAME)
    if configured_path and str(configured_path).strip():
        path = Path(str(configured_path).strip()).expanduser()
        if not path.is_absolute():
            path = Path.cwd() / path
        if not path.is_file():
            raise ConfigError(f"Config file not found: {path}")
        return path

    candidates = [PROJECT_ROOT / YAML_CONFIG_FILENAME]
    cwd_candidate = Path.cwd() / YAML_CONFIG_FILENAME
    if cwd_candidate != candidates[0]:
        candidates.append(cwd_candidate)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _parse_cli_headers(headers: list[str] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for header in headers or []:
        if ":" not in header:
            raise ConfigError(f"Header must use 'Name: Value' format: {header!r}")
        name, value = header.split(":", 1)
        name = name.strip()
        value = value.strip()
        if not name:
            raise ConfigError("Header name cannot be empty")
        if "\r" in name or "\n" in name or "\r" in value or "\n" in value:
            raise ConfigError("Header values cannot contain line breaks")
        result[name] = value
    return result


def _validate_headers(headers: dict[str, Any]) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in headers.items():
        header_name = str(name).strip()
        header_value = str(value).strip()
        if not header_name:
            raise ConfigError("Extra header name cannot be empty")
        if "\r" in header_name or "\n" in header_name:
            raise ConfigError("Extra header names cannot contain line breaks")
        if "\r" in header_value or "\n" in header_value:
            raise ConfigError("Extra header values cannot contain line breaks")
        result[header_name] = header_value
    return result


def _read_key_file(path: str) -> tuple[str, str | None]:
    key_path = Path(path).expanduser()
    try:
        content = key_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(f"Unable to read API key file: {key_path}") from exc
    if not content:
        raise ConfigError(f"API key file is empty: {key_path}")
    if content.startswith("{"):
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ConfigError("JSON API key file is invalid") from exc
        api_key = payload.get("api_key") or payload.get("MIDEA_API_KEY")
        aigc_user = payload.get("aigc_user") or payload.get("MIDEA_AIGC_USER")
        if not api_key:
            raise ConfigError("JSON API key file does not contain 'api_key'")
        return str(api_key).strip(), str(aigc_user).strip() if aigc_user else None
    return content.splitlines()[0].strip(), None


@dataclass(slots=True)
class RouterConfig:
    api_url: str
    model: str
    aigc_user: str
    api_key: str = field(repr=False)
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    gateway_api_key: str = field(default=DEFAULT_LOCAL_KEY, repr=False)
    gateway_key_explicit: bool = False
    model_map: dict[str, str] = field(default_factory=dict)
    extra_headers: dict[str, str] = field(default_factory=dict)
    reasoning_effort: str | None = None
    max_tokens: int | None = None
    expose_reasoning: bool = True
    timeout_seconds: float = 300.0
    connect_timeout_seconds: float = 15.0
    trust_env: bool = True
    verify_tls: bool = True
    tls_ca_file: str | None = None
    log_level: str = "INFO"
    api_key_file: str | None = None
    config_file: str | None = None

    @property
    def ssl_verify(self) -> bool | str:
        if not self.verify_tls:
            return False
        if self.tls_ca_file:
            return str(Path(self.tls_ca_file).expanduser())
        return True

    def resolve_model(
        self, requested_model: str | None, *, force_default: bool = False
    ) -> str:
        if requested_model and requested_model in self.model_map:
            return self.model_map[requested_model]
        if force_default:
            return self.model
        return requested_model or self.model

    def safe_summary(self) -> dict[str, Any]:
        return {
            "api_url": self.api_url,
            "model": self.model,
            "aigc_user": self.aigc_user,
            "api_key_configured": bool(self.api_key),
            "host": self.host,
            "port": self.port,
            "gateway_key_explicit": self.gateway_key_explicit,
            "reasoning_effort": self.reasoning_effort,
            "expose_reasoning": self.expose_reasoning,
            "trust_env": self.trust_env,
            "verify_tls": self.verify_tls,
            "config_file": self.config_file,
        }


def load_config(values: dict[str, Any] | None = None) -> RouterConfig:
    config_path = _resolve_config_path(values.get("config") if values else None)
    file_values = _load_yaml_config(config_path) if config_path else {}

    api_url = str(
        _get_value(values, file_values, "api_url", "MIDEA_API_URL", DEFAULT_API_URL)
    )
    parsed_url = urlparse(api_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise ConfigError("MIDEA_API_URL must be a valid http(s) URL")

    model = str(_get_value(values, file_values, "model", "MIDEA_MODEL", DEFAULT_MODEL))
    api_key_value = _get_value(values, file_values, "api_key", "MIDEA_API_KEY")
    api_key_file = _get_value(
        values, file_values, "api_key_file", "MIDEA_API_KEY_FILE"
    )
    file_aigc_user = None
    if not api_key_value and api_key_file:
        api_key_value, file_aigc_user = _read_key_file(str(api_key_file))
    if not api_key_value:
        raise ConfigError(
            "Missing Midea API key. Set midea.api_key or midea.api_key_file in "
            "router-config.yml, MIDEA_API_KEY, or --api-key."
        )

    aigc_user = _get_value(
        values, file_values, "aigc_user", "MIDEA_AIGC_USER", file_aigc_user
    )
    if not aigc_user:
        raise ConfigError(
            "Missing Midea account. Set midea.aigc_user in router-config.yml, "
            "MIDEA_AIGC_USER, or --aigc-user."
        )

    host = str(_get_value(values, file_values, "host", "ROUTER_HOST", DEFAULT_HOST))
    port = _parse_int(
        _get_value(values, file_values, "port", "ROUTER_PORT", DEFAULT_PORT),
        "ROUTER_PORT",
    )

    env_gateway_key = (
        os.environ.get("MIDEA_ROUTER_API_KEY")
        or os.environ.get("MIDEA_GATEWAY_KEY")
        or ""
    ).strip()
    file_gateway_key = file_values.get("gateway_key")
    cli_gateway_key = values.get("gateway_key") if values else None
    gateway_key_value = cli_gateway_key or env_gateway_key or file_gateway_key
    gateway_key_explicit = bool(gateway_key_value)
    gateway_api_key = str(gateway_key_value or DEFAULT_LOCAL_KEY)
    if host not in LOOPBACK_HOSTS and not gateway_key_explicit:
        raise ConfigError(
            "Set server.gateway_key in router-config.yml, MIDEA_ROUTER_API_KEY, "
            "or --gateway-key when listening beyond loopback."
        )

    model_map_raw = _parse_json_object(
        _get_value(
            values, file_values, "model_map", "MIDEA_MODEL_MAP"
        ),
        "MIDEA_MODEL_MAP",
    )
    model_map = {str(key): str(value) for key, value in model_map_raw.items()}

    env_headers = _parse_json_object(
        _get_value(
            values, file_values, "extra_headers", "MIDEA_EXTRA_HEADERS"
        ),
        "MIDEA_EXTRA_HEADERS",
    )
    extra_headers = _validate_headers(env_headers)
    extra_headers.update(_parse_cli_headers(values.get("headers") if values else None))

    reasoning_effort = _get_value(
        values, file_values, "reasoning_effort", "MIDEA_REASONING_EFFORT"
    )
    if reasoning_effort is not None:
        reasoning_effort = str(reasoning_effort).lower()
        if reasoning_effort not in ALLOWED_REASONING_EFFORTS:
            raise ConfigError(
                "MIDEA_REASONING_EFFORT must be one of: "
                + ", ".join(sorted(ALLOWED_REASONING_EFFORTS))
            )

    max_tokens_raw = _get_value(
        values, file_values, "max_tokens", "MIDEA_MAX_TOKENS"
    )
    max_tokens = (
        _parse_int(max_tokens_raw, "MIDEA_MAX_TOKENS")
        if max_tokens_raw is not None
        else None
    )

    return RouterConfig(
        api_url=api_url,
        model=model,
        aigc_user=str(aigc_user),
        api_key=str(api_key_value),
        host=host,
        port=port,
        gateway_api_key=gateway_api_key,
        gateway_key_explicit=gateway_key_explicit,
        model_map=model_map,
        extra_headers=extra_headers,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        expose_reasoning=_parse_bool(
            _get_value(
                values,
                file_values,
                "expose_reasoning",
                "MIDEA_EXPOSE_REASONING",
                True,
            ),
            True,
        ),
        timeout_seconds=_parse_float(
            _get_value(
                values,
                file_values,
                "timeout",
                "MIDEA_TIMEOUT_SECONDS",
                300.0,
            ),
            "MIDEA_TIMEOUT_SECONDS",
        ),
        connect_timeout_seconds=_parse_float(
            _get_value(
                values,
                file_values,
                "connect_timeout",
                "MIDEA_CONNECT_TIMEOUT_SECONDS",
                15.0,
            ),
            "MIDEA_CONNECT_TIMEOUT_SECONDS",
        ),
        trust_env=_parse_bool(
            _get_value(
                values, file_values, "trust_env", "MIDEA_TRUST_ENV", True
            ),
            True,
        ),
        verify_tls=_parse_bool(
            _get_value(
                values, file_values, "verify_tls", "MIDEA_VERIFY_TLS", True
            ),
            True,
        ),
        tls_ca_file=_get_value(
            values, file_values, "tls_ca_file", "MIDEA_TLS_CA"
        ),
        log_level=str(
            _get_value(
                values, file_values, "log_level", "ROUTER_LOG_LEVEL", "INFO"
            )
        ).upper(),
        api_key_file=str(api_key_file) if api_key_file else None,
        config_file=str(config_path) if config_path else None,
    )
