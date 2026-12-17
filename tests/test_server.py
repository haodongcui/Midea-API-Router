from __future__ import annotations

import json
from collections.abc import Iterable

import httpx
from fastapi.testclient import TestClient

from midea_api_router.auth import MideaAuth
from midea_api_router.server import create_app
from midea_api_router.upstream import MideaUpstream

from conftest import make_config


def chat_sse(chunks: Iterable[dict]) -> bytes:
    lines = []
    for chunk in chunks:
        lines.append("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode("utf-8")


def make_upstream(handler):
    config = make_config()
    auth = MideaAuth(config)
    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return config, MideaUpstream(config, auth, client=async_client)


def test_responses_streaming_and_upstream_headers():
    seen_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen_requests.append((request, payload))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=chat_sse(
                [
                    {
                        "choices": [
                            {
                                "delta": {"role": "assistant", "content": "OK"},
                                "finish_reason": None,
                            }
                        ]
                    },
                    {
                        "choices": [{"delta": {}, "finish_reason": "stop"}],
                        "usage": {
                            "prompt_tokens": 4,
                            "completion_tokens": 1,
                            "total_tokens": 5,
                        },
                    },
                ]
            ),
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = make_config()
    upstream = MideaUpstream(config, MideaAuth(config), client=async_client)
    app = create_app(config, upstream)

    with TestClient(app) as client:
        response = client.post(
            "/v1/responses",
            headers={"Authorization": "Bearer local-secret"},
            json={
                "model": "deepseek_v4",
                "input": "say ok",
                "stream": True,
                "tools": [],
            },
        )

    assert response.status_code == 200
    assert "event: response.created" in response.text
    assert "event: response.output_text.delta" in response.text
    assert "event: response.completed" in response.text
    assert "OK" in response.text
    assert seen_requests[0][0].headers["AIGC-USER"] == "tester"
    assert seen_requests[0][0].headers["Authorization"] == "Bearer upstream-secret"
    assert seen_requests[0][1]["messages"] == [{"role": "user", "content": "say ok"}]
    assert seen_requests[0][1]["stream"] is True


def test_responses_non_streaming():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_1",
                "created": 1,
                "model": "deepseek_v4",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 1,
                    "total_tokens": 3,
                },
            },
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = make_config()
    upstream = MideaUpstream(config, MideaAuth(config), client=async_client)
    with TestClient(create_app(config, upstream)) as client:
        response = client.post(
            "/v1/responses",
            headers={"Authorization": "Bearer local-secret"},
            json={"model": "deepseek_v4", "input": "hello", "stream": False},
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["output"][0]["content"][0]["text"] == "Hello"


def test_responses_stream_request_with_json_upstream_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl_1",
                "created": 1,
                "model": "deepseek_v4",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "Hello"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 2,
                    "completion_tokens": 1,
                    "total_tokens": 3,
                },
            },
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = make_config()
    upstream = MideaUpstream(config, MideaAuth(config), client=async_client)
    with TestClient(create_app(config, upstream)) as client:
        response = client.post(
            "/v1/responses",
            headers={"Authorization": "Bearer local-secret"},
            json={"model": "deepseek_v4", "input": "hello", "stream": True},
        )
    assert response.status_code == 200
    assert "event: response.completed" in response.text
    assert "Hello" in response.text


def test_messages_streaming_tool_use():
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == "deepseek_v4"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=chat_sse(
                [
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {
                                                "name": "read_file",
                                                "arguments": '{"path":"a.txt"}',
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                    {
                        "choices": [{"delta": {}, "finish_reason": "tool_calls"}],
                        "usage": {
                            "prompt_tokens": 5,
                            "completion_tokens": 3,
                            "total_tokens": 8,
                        },
                    },
                ]
            ),
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = make_config()
    upstream = MideaUpstream(config, MideaAuth(config), client=async_client)
    with TestClient(create_app(config, upstream)) as client:
        response = client.post(
            "/v1/messages",
            headers={"x-api-key": "local-secret"},
            json={
                "model": "claude-sonnet-4-5",
                "messages": [{"role": "user", "content": "read a.txt"}],
                "tools": [
                    {
                        "name": "read_file",
                        "description": "Read a file",
                        "input_schema": {"type": "object", "properties": {}},
                    }
                ],
                "max_tokens": 128,
                "stream": True,
            },
        )
    assert response.status_code == 200
    assert "event: message_start" in response.text
    assert "event: content_block_start" in response.text
    assert '"type":"tool_use"' in response.text
    assert '"partial_json":"{\\"path\\":\\"a.txt\\"}"' in response.text
    assert "event: message_stop" in response.text


def test_router_authentication_and_upstream_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad upstream key"}})

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    config = make_config()
    upstream = MideaUpstream(config, MideaAuth(config), client=async_client)
    with TestClient(create_app(config, upstream)) as client:
        denied = client.post(
            "/v1/responses",
            headers={"Authorization": "Bearer wrong"},
            json={"model": "deepseek_v4", "input": "hi", "stream": False},
        )
        upstream_failed = client.post(
            "/v1/responses",
            headers={"Authorization": "Bearer local-secret"},
            json={"model": "deepseek_v4", "input": "hi", "stream": False},
        )
    assert denied.status_code == 401
    assert denied.json()["error"]["type"] == "authentication_error"
    assert upstream_failed.status_code == 401
    assert "Midea authentication failed" in upstream_failed.json()["error"]["message"]
