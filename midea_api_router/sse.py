from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def encode_sse(event_type: str, payload: dict[str, Any]) -> bytes:
    data = {"type": event_type, **payload}
    serialized = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_type}\ndata: {serialized}\n\n".encode("utf-8")


async def iter_openai_sse_chunks(
    response: httpx.Response,
) -> AsyncIterator[dict[str, Any]]:
    async for raw_line in response.aiter_lines():
        line = raw_line.strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        if data == "[DONE]":
            break
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            logger.warning("Skipping malformed upstream SSE data")
            continue
        if isinstance(payload, dict):
            yield payload
