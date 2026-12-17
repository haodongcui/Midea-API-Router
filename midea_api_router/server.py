from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .auth import MideaAuth
from .claude_adapter import (
    ClaudeContext,
    ClaudeStreamBuilder,
    build_claude_chat_request,
    chat_completion_to_claude_message,
    completion_to_synthetic_chunks,
)
from .codex_adapter import (
    CodexContext,
    CodexStreamBuilder,
    build_codex_chat_request,
    chat_completion_to_response,
)
from .config import RouterConfig
from .sse import iter_openai_sse_chunks
from .upstream import MideaUpstream, UpstreamError

logger = logging.getLogger(__name__)

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _openai_error(
    status_code: int,
    message: str,
    error_type: str = "api_error",
    code: str | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"message": message, "type": error_type}
    if code is not None:
        error["code"] = code
    return JSONResponse({"error": error}, status_code=status_code)


def _anthropic_error(
    status_code: int,
    message: str,
    error_type: str = "api_error",
) -> JSONResponse:
    return JSONResponse(
        {"type": "error", "error": {"type": error_type, "message": message}},
        status_code=status_code,
    )


def _openai_error_type(status_code: int) -> str:
    if status_code == 401:
        return "authentication_error"
    if status_code == 403:
        return "permission_error"
    if status_code == 429:
        return "rate_limit_error"
    if status_code == 504:
        return "timeout_error"
    return "api_error"


def _anthropic_error_type(status_code: int) -> str:
    if status_code == 401:
        return "authentication_error"
    if status_code == 403:
        return "permission_error"
    if status_code == 429:
        return "rate_limit_error"
    if status_code == 504:
        return "api_error"
    return "api_error"


async def _read_json_body(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("Request body must be valid JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("Request body must be a JSON object")
    return body


def _unexpected_content_type_message(
    response: httpx.Response, body: bytes, auth: MideaAuth
) -> str:
    content_type = response.headers.get("content-type", "unknown")
    text = body.decode("utf-8", errors="replace").strip()
    text = auth.redact(text)[:500]
    return f"Unexpected upstream content-type '{content_type}'. Body: {text}"


async def _stream_codex(
    upstream_response: httpx.Response,
    context: CodexContext,
    auth: MideaAuth,
) -> AsyncIterator[bytes]:
    builder = CodexStreamBuilder(context)
    try:
        for event in builder.start():
            yield event
        async for chunk in iter_openai_sse_chunks(upstream_response):
            for event in builder.feed(chunk):
                yield event
        for event in builder.finish():
            yield event
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        message = auth.redact(str(exc))
        logger.error("Codex stream translation failed: %s", message)
        for event in builder.fail(message):
            yield event
    finally:
        await upstream_response.aclose()


async def _stream_codex_from_completion(
    completion: dict[str, Any], context: CodexContext
) -> AsyncIterator[bytes]:
    builder = CodexStreamBuilder(context)
    for event in builder.start():
        yield event
    for chunk in completion_to_synthetic_chunks(completion):
        for event in builder.feed(chunk):
            yield event
    for event in builder.finish():
        yield event


async def _stream_claude(
    upstream_response: httpx.Response,
    context: ClaudeContext,
    auth: MideaAuth,
) -> AsyncIterator[bytes]:
    builder = ClaudeStreamBuilder(context)
    try:
        for event in builder.start():
            yield event
        async for chunk in iter_openai_sse_chunks(upstream_response):
            for event in builder.feed(chunk):
                yield event
        for event in builder.finish():
            yield event
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        message = auth.redact(str(exc))
        logger.error("Claude stream translation failed: %s", message)
        for event in builder.fail(message):
            yield event
    finally:
        await upstream_response.aclose()


async def _stream_claude_from_completion(
    completion: dict[str, Any], context: ClaudeContext
) -> AsyncIterator[bytes]:
    builder = ClaudeStreamBuilder(context)
    for event in builder.start():
        yield event
    for chunk in completion_to_synthetic_chunks(completion):
        for event in builder.feed(chunk):
            yield event
    for event in builder.finish():
        yield event


def create_app(config: RouterConfig, upstream: MideaUpstream | None = None) -> FastAPI:
    auth = MideaAuth(config)
    upstream_client = upstream or MideaUpstream(config, auth)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            await upstream_client.close()

    app = FastAPI(title="Midea API Router", version="0.1.0", lifespan=lifespan)
    app.state.config = config
    app.state.upstream = upstream_client
    app.state.auth = auth

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "model": config.model,
            "api_key_configured": bool(config.api_key),
        }

    @app.get("/v1/models")
    async def list_models(request: Request) -> JSONResponse:
        if not auth.is_authorized(request.headers):
            return _openai_error(
                401,
                "Invalid local router API key.",
                "authentication_error",
                "invalid_api_key",
            )
        model_ids = [config.model]
        for alias in config.model_map:
            if alias not in model_ids:
                model_ids.append(alias)
        return JSONResponse(
            {
                "object": "list",
                "data": [
                    {
                        "id": model_id,
                        "object": "model",
                        "created": 0,
                        "owned_by": "midea",
                    }
                    for model_id in model_ids
                ],
            }
        )

    @app.post("/v1/responses")
    async def responses(request: Request):
        if not auth.is_authorized(request.headers):
            return _openai_error(
                401,
                "Invalid local router API key.",
                "authentication_error",
                "invalid_api_key",
            )
        try:
            body = await _read_json_body(request)
            chat_payload, context = build_codex_chat_request(body, config)
        except ValueError as exc:
            return _openai_error(400, str(exc), "invalid_request_error")

        if context.stream:
            try:
                upstream_response = await upstream_client.open_chat_stream(chat_payload)
            except UpstreamError as exc:
                return _openai_error(
                    exc.status_code,
                    exc.message,
                    _openai_error_type(exc.status_code),
                )
            content_type = upstream_response.headers.get("content-type", "").lower()
            if "text/event-stream" in content_type:
                return StreamingResponse(
                    _stream_codex(upstream_response, context, auth),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )
            if "application/json" in content_type:
                try:
                    completion = upstream_response.json()
                except ValueError:
                    return _openai_error(502, "Midea upstream returned invalid JSON.")
                finally:
                    await upstream_response.aclose()
                if not isinstance(completion, dict):
                    return _openai_error(
                        502, "Midea upstream returned an unexpected JSON payload."
                    )
                return StreamingResponse(
                    _stream_codex_from_completion(completion, context),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )
            body_bytes = await upstream_response.aread()
            await upstream_response.aclose()
            return _openai_error(
                502,
                _unexpected_content_type_message(upstream_response, body_bytes, auth),
            )

        try:
            completion = await upstream_client.post_chat(chat_payload)
        except UpstreamError as exc:
            return _openai_error(
                exc.status_code,
                exc.message,
                _openai_error_type(exc.status_code),
            )
        return JSONResponse(chat_completion_to_response(completion, context))

    @app.post("/v1/messages")
    async def messages(request: Request):
        if not auth.is_authorized(request.headers):
            return _anthropic_error(
                401, "Invalid local router API key.", "authentication_error"
            )
        try:
            body = await _read_json_body(request)
            chat_payload, context = build_claude_chat_request(body, config)
        except ValueError as exc:
            return _anthropic_error(400, str(exc), "invalid_request_error")

        if context.stream:
            try:
                upstream_response = await upstream_client.open_chat_stream(chat_payload)
            except UpstreamError as exc:
                return _anthropic_error(
                    exc.status_code,
                    exc.message,
                    _anthropic_error_type(exc.status_code),
                )
            content_type = upstream_response.headers.get("content-type", "").lower()
            if "text/event-stream" in content_type:
                return StreamingResponse(
                    _stream_claude(upstream_response, context, auth),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )
            if "application/json" in content_type:
                try:
                    completion = upstream_response.json()
                except ValueError:
                    return _anthropic_error(
                        502, "Midea upstream returned invalid JSON."
                    )
                finally:
                    await upstream_response.aclose()
                if not isinstance(completion, dict):
                    return _anthropic_error(
                        502, "Midea upstream returned an unexpected JSON payload."
                    )
                return StreamingResponse(
                    _stream_claude_from_completion(completion, context),
                    media_type="text/event-stream",
                    headers=SSE_HEADERS,
                )
            body_bytes = await upstream_response.aread()
            await upstream_response.aclose()
            return _anthropic_error(
                502,
                _unexpected_content_type_message(upstream_response, body_bytes, auth),
            )

        try:
            completion = await upstream_client.post_chat(chat_payload)
        except UpstreamError as exc:
            return _anthropic_error(
                exc.status_code,
                exc.message,
                _anthropic_error_type(exc.status_code),
            )
        return JSONResponse(chat_completion_to_claude_message(completion, context))

    @app.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request):
        if not auth.is_authorized(request.headers):
            return _anthropic_error(
                401, "Invalid local router API key.", "authentication_error"
            )
        try:
            body = await _read_json_body(request)
        except ValueError as exc:
            return _anthropic_error(400, str(exc), "invalid_request_error")
        serialized = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        return JSONResponse({"input_tokens": max(1, len(serialized) // 3)})

    return app
