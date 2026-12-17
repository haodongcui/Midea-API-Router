from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from .auth import MideaAuth
from .config import RouterConfig

logger = logging.getLogger(__name__)


class UpstreamError(Exception):
    def __init__(
        self, status_code: int, message: str, upstream_status: int | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.upstream_status = upstream_status


def _extract_error_message(response: httpx.Response, body: bytes, redact) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    message: str | None = None
    if text:
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("detail")
            elif isinstance(error, str):
                message = error
            if not message:
                message = payload.get("message") or payload.get("detail")
        if not message:
            message = text
    if not message:
        message = response.reason_phrase or "Upstream request failed"
    message = redact(message)
    if len(message) > 1200:
        message = message[:1200] + "..."
    return message


def _friendly_upstream_message(upstream_status: int, message: str) -> str:
    if upstream_status == 401:
        return f"Midea authentication failed (401). Check MIDEA_API_KEY and MIDEA_AIGC_USER. Upstream: {message}"
    if upstream_status == 403:
        return (
            "Midea denied access (403). The API documentation notes this can happen when a proxy "
            f"is configured. Check MIDEA_TRUST_ENV/no_proxy. Upstream: {message}"
        )
    if upstream_status == 419:
        return f"Midea reported an expired token (419). Renew the API key. Upstream: {message}"
    if upstream_status == 429:
        return f"Midea rate limit exceeded (429). Upstream: {message}"
    if upstream_status == 504:
        return f"Midea upstream timed out (504). Upstream: {message}"
    return message


class MideaUpstream:
    def __init__(
        self,
        config: RouterConfig,
        auth: MideaAuth,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._auth = auth
        self._owns_client = client is None
        if client is None:
            timeout = httpx.Timeout(
                timeout=config.timeout_seconds,
                connect=config.connect_timeout_seconds,
            )
            client = httpx.AsyncClient(
                timeout=timeout,
                trust_env=config.trust_env,
                verify=config.ssl_verify,
                limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
            )
        self._client = client

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = self._auth.upstream_headers(stream=False)
        try:
            response = await self._client.post(
                self._config.api_url,
                headers=headers,
                json=payload,
            )
        except httpx.TimeoutException as exc:
            raise UpstreamError(
                504, "Timed out while connecting to Midea upstream."
            ) from exc
        except httpx.RequestError as exc:
            message = self._auth.redact(f"Unable to reach Midea upstream: {exc}")
            raise UpstreamError(502, message) from exc

        if response.status_code != 200:
            raise self._build_error(response, await response.aread())

        try:
            result = response.json()
        except ValueError as exc:
            raise UpstreamError(
                502,
                "Midea upstream returned a non-JSON response.",
                upstream_status=response.status_code,
            ) from exc
        if not isinstance(result, dict):
            raise UpstreamError(
                502,
                "Midea upstream returned an unexpected JSON payload.",
                upstream_status=response.status_code,
            )
        return result

    async def open_chat_stream(self, payload: dict[str, Any]) -> httpx.Response:
        headers = self._auth.upstream_headers(stream=True)
        request = self._client.build_request(
            "POST",
            self._config.api_url,
            headers=headers,
            json=payload,
        )
        try:
            response = await self._client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise UpstreamError(
                504, "Timed out while connecting to Midea upstream."
            ) from exc
        except httpx.RequestError as exc:
            message = self._auth.redact(f"Unable to reach Midea upstream: {exc}")
            raise UpstreamError(502, message) from exc

        if response.status_code != 200:
            body = await response.aread()
            await response.aclose()
            raise self._build_error(response, body)
        return response

    def _build_error(self, response: httpx.Response, body: bytes) -> UpstreamError:
        message = _extract_error_message(response, body, self._auth.redact)
        message = _friendly_upstream_message(response.status_code, message)
        logger.warning(
            "Midea upstream error status=%s message=%s",
            response.status_code,
            message[:500],
        )
        if response.status_code in {401, 419}:
            client_status = 401
        elif response.status_code == 403:
            client_status = 403
        elif response.status_code == 429:
            client_status = 429
        elif response.status_code in {504, 408}:
            client_status = 504
        else:
            client_status = 502
        return UpstreamError(
            client_status, message, upstream_status=response.status_code
        )
