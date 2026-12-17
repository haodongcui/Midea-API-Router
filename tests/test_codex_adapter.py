from __future__ import annotations

import json

from midea_api_router.codex_adapter import (
    CodexStreamBuilder,
    build_codex_chat_request,
    chat_completion_to_response,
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


def test_build_codex_chat_request_maps_messages_tools_and_reasoning():
    config = make_config(
        model_map={"deepseek-v4.1-flash": "deepseek_v4"},
        model="deepseek_v4",
    )
    body = {
        "model": "deepseek-v4.1-flash",
        "instructions": "system instructions",
        "input": [
            {
                "type": "message",
                "role": "developer",
                "content": [{"type": "input_text", "text": "developer note"}],
            },
            {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "run pwd"}],
            },
            {
                "type": "function_call",
                "call_id": "call_1",
                "name": "exec_command",
                "arguments": '{"cmd":"pwd"}',
            },
            {
                "type": "function_call_output",
                "call_id": "call_1",
                "output": "/workspace/project",
            },
        ],
        "tools": [
            {
                "type": "function",
                "name": "exec_command",
                "description": "Run shell command",
                "parameters": {
                    "type": "object",
                    "properties": {"cmd": {"type": "string"}},
                },
            },
            {
                "type": "namespace",
                "name": "goals",
                "description": "Goal tools",
                "tools": [
                    {
                        "type": "function",
                        "name": "get_goal",
                        "description": "Get current goal",
                        "parameters": {"type": "object", "properties": {}},
                    }
                ],
            },
            {"type": "web_search", "external_web_access": False},
        ],
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "reasoning": {"effort": "medium", "summary": "auto"},
        "max_output_tokens": 1024,
        "stream": True,
    }

    payload, context = build_codex_chat_request(body, config)

    assert payload["model"] == "deepseek_v4"
    assert payload["stream"] is True
    assert payload["max_tokens"] == 1024
    assert payload["reasoning_effort"] == "high"
    assert payload["tool_choice"] == "auto"
    assert payload["parallel_tool_calls"] is True
    assert [message["role"] for message in payload["messages"]] == [
        "system",
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert payload["messages"][0]["content"] == "system instructions"
    assert payload["messages"][3]["tool_calls"][0]["function"]["name"] == "exec_command"
    assert payload["messages"][4]["tool_call_id"] == "call_1"
    assert payload["messages"][4]["content"] == "/workspace/project"

    tool_names = [tool["function"]["name"] for tool in payload["tools"]]
    assert tool_names == ["exec_command", "goals__get_goal"]
    assert context.mapper.unflatten("goals__get_goal") == ("get_goal", "goals")


def test_codex_stream_text_and_reasoning():
    config = make_config()
    _, context = build_codex_chat_request(
        {
            "model": "deepseek_v4",
            "input": "hello",
            "tools": [],
            "stream": True,
            "reasoning": {"effort": "high"},
        },
        config,
    )
    builder = CodexStreamBuilder(context)
    events = builder.start()
    events += builder.feed(
        {
            "choices": [
                {
                    "delta": {
                        "role": "assistant",
                        "reasoning_content": "thinking",
                        "content": "",
                    }
                }
            ]
        }
    )
    events += builder.feed({"choices": [{"delta": {"content": "OK"}}]})
    events += builder.feed({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    events += builder.feed(
        {
            "choices": [],
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 2,
                "total_tokens": 5,
                "reasoning_tokens": 1,
            },
        }
    )
    events += builder.finish()

    parsed = parse_events(events)
    event_types = [event["type"] for event in parsed]
    assert event_types[0] == "response.created"
    assert "response.reasoning_summary_text.delta" in event_types
    assert "response.output_text.delta" in event_types
    assert event_types[-1] == "response.completed"

    completed = parsed[-1]["response"]
    assert completed["status"] == "completed"
    assert completed["usage"]["input_tokens"] == 3
    assert completed["usage"]["output_tokens"] == 2
    assert completed["usage"]["output_tokens_details"]["reasoning_tokens"] == 1
    output_types = [item["type"] for item in completed["output"]]
    assert output_types == ["reasoning", "message"]
    assert completed["output"][1]["content"][0]["text"] == "OK"


def test_codex_stream_namespace_tool_call():
    config = make_config()
    _, context = build_codex_chat_request(
        {
            "model": "deepseek_v4",
            "input": "check goal",
            "stream": True,
            "tools": [
                {
                    "type": "namespace",
                    "name": "goals",
                    "description": "Goal tools",
                    "tools": [
                        {
                            "type": "function",
                            "name": "get_goal",
                            "parameters": {"type": "object", "properties": {}},
                        }
                    ],
                }
            ],
        },
        config,
    )
    builder = CodexStreamBuilder(context)
    events = builder.start()
    events += builder.feed(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_goal_1",
                                "type": "function",
                                "function": {
                                    "name": "goals__get_goal",
                                    "arguments": "{}",
                                },
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }
    )
    events += builder.finish()
    parsed = parse_events(events)

    added = [event for event in parsed if event["type"] == "response.output_item.added"]
    assert added[0]["item"]["name"] == "get_goal"
    assert added[0]["item"]["namespace"] == "goals"
    assert added[0]["item"]["call_id"] == "call_goal_1"
    completed = parsed[-1]["response"]
    assert completed["output"][0]["name"] == "get_goal"
    assert completed["output"][0]["namespace"] == "goals"
    assert completed["output"][0]["arguments"] == "{}"


def test_chat_completion_to_response_non_streaming():
    config = make_config()
    _, context = build_codex_chat_request(
        {"model": "deepseek_v4", "input": "hello", "stream": False},
        config,
    )
    response = chat_completion_to_response(
        {
            "id": "chatcmpl_1",
            "created": 123,
            "model": "deepseek_v4",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Hello"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        },
        context,
    )
    assert response["status"] == "completed"
    assert response["output"][0]["content"][0]["text"] == "Hello"
    assert response["usage"]["total_tokens"] == 3
