from __future__ import annotations

import hmac
from collections.abc import Mapping

from .config import RouterConfig


class MideaAuth:
    def __init__(self, config: RouterConfig) -> None:
        self._config = config

    def upstream_headers(self, *, stream: bool) -> dict[str, str]:
        headers = {
            "AIGC-USER": self._config.aigc_user,
            "Authorization": f"Bearer {self._config.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
        }
        headers.update(self._config.extra_headers)
        return headers

    def is_authorized(self, headers: Mapping[str, str]) -> bool:
        candidates: list[str] = []
        authorization = headers.get("authorization")
        if authorization:
            scheme, _, value = authorization.partition(" ")
            if scheme.lower() == "bearer" and value.strip():
                candidates.append(value.strip())
        api_key = headers.get("x-api-key")
        if api_key:
            candidates.append(api_key.strip())
        expected = self._config.gateway_api_key
        return any(hmac.compare_digest(candidate, expected) for candidate in candidates)

    def redact(self, text: str) -> str:
        if not text:
            return text
        return text.replace(self._config.api_key, "***")
