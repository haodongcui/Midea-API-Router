from __future__ import annotations

import json

from midea_api_router.claude_adapter import (
    ClaudeStreamBuilder,
    build_claude_chat_request,
    chat_completion_to_claude_message,
)

from conftest import make_config


def parse_events(events: list[bytes]) -> list[dict]:
    parsed = []
    for raw in events:
        for block in raw.decode("utf-8").split("\n\n"):
            line = block.strip()
            if not line:
                continue
            data = [item for item in line.splitlines() if item.startswith("data:")]
            if data:
                parsed.append(json.loads(data[0][5:].strip()))
    return parsed


def test_build_claude_chat_request_maps_tool_use_and_results():
    config = make_config(model="deepseek_v4")
    body = {
        "model": "claude-sonnet-4-5",
        "system": [{"type": "text", "text": "system prompt"}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "read a file"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "I will read it."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "read_file",
                        "input": {"path": "a.txt"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": "hello",
                    },
                    {"type": "text", "text": "continue"},
                ],
            },
        ],
        "tools": [
            {
                "name": "read_file",
                "description": "Read a file",
                "input_schema": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            }
        ],
        "tool_choice": {"type": "auto"},
        "max_tokens": 512,
        "stream": True,
        "thinking": {"type": "enabled", "budget_tokens": 1024},
    }

    payload, context = build_claude_chat_request(body, config)

    assert payload["model"] == "deepseek_v4"
    assert payload["stream"] is True
    assert payload["max_tokens"] == 512
    assert payload["reasoning_effort"] == "low"
    assert payload["tool_choice"] == "auto"
    assert payload["tools"][0]["function"]["name"] == "read_file"
    assert [message["role"] for message in payload["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
        "user",
    ]
    assert payload["messages"][2]["tool_calls"][0]["function"]["name"] == "read_file"
    assert payload["messages"][3]["tool_call_id"] == "toolu_1"
    assert payload["messages"][3]["content"] == "hello"
    assert payload["messages"][4]["content"] == "continue"
    assert context.requested_model == "claude-sonnet-4-5"


def test_claude_stream_text():
    config = make_config()
    _, context = build_claude_chat_request(
        {
            "model": "claude-sonnet-4-5",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 64,
            "stream": True,
        },
        config,
    )
    builder = ClaudeStreamBuilder(context)
    events = builder.start()
    events += builder.feed({"choices": [{"delta": {"content": "Hel"}}]})
    events += builder.feed({"choices": [{"delta": {"content": "lo"}}]})
    events += builder.feed({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    events += builder.feed(
        {
            "choices": [],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        }
    )
    events += builder.finish()
    parsed = parse_events(events)
    types = [event["type"] for event in parsed]
    assert types[0] == "message_start"
    assert "content_block_start" in types
    assert "content_block_delta" in types
    assert types[-2] == "message_delta"
    assert types[-1] == "message_stop"
    text_deltas = [
        event["delta"]["text"]
        for event in parsed
        if event["type"] == "content_block_delta"
        and event["delta"]["type"] == "text_delta"
    ]
    assert "".join(text_deltas) == "Hello"
    assert parsed[-2]["delta"]["stop_reason"] == "end_turn"
    assert parsed[-2]["usage"]["output_tokens"] == 2


def test_claude_stream_tool_use():
    config = make_config()
    _, context = build_claude_chat_request(
        {
            "model": "claude-sonnet-4-5",
            "messages": [{"role": "user", "content": "read"}],
            "tools": [
                {
                    "name": "read_file",
                    "description": "Read a file",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
            "max_tokens": 64,
            "stream": True,
        },
        config,
    )
    builder = ClaudeStreamBuilder(context)
    events = builder.start()
    events += builder.feed(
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
                                    "arguments": '{"path":',
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )
    events += builder.feed(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {"arguments": '"a.txt"}'},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
    )
    events += builder.finish()
    parsed = parse_events(events)
    starts = [event for event in parsed if event["type"] == "content_block_start"]
    assert starts[0]["content_block"]["type"] == "tool_use"
    assert starts[0]["content_block"]["name"] == "read_file"
    deltas = [
        event["delta"]["partial_json"]
        for event in parsed
        if event["type"] == "content_block_delta"
        and event["delta"]["type"] == "input_json_delta"
    ]
    assert "".join(deltas) == '{"path":"a.txt"}'
    message_delta = [event for event in parsed if event["type"] == "message_delta"][0]
    assert message_delta["delta"]["stop_reason"] == "tool_use"


def test_chat_completion_to_claude_message_non_streaming():
    config = make_config()
    _, context = build_claude_chat_request(
        {
            "model": "claude-sonnet-4-5",
            "messages": [{"role": "user", "content": "read"}],
            "max_tokens": 64,
            "stream": False,
        },
        config,
    )
    message = chat_completion_to_claude_message(
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"a.txt"}',
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        },
        context,
    )
    assert message["stop_reason"] == "tool_use"
    assert message["content"][0]["type"] == "tool_use"
    assert message["content"][0]["input"] == {"path": "a.txt"}
    assert message["usage"] == {"input_tokens": 5, "output_tokens": 3}
