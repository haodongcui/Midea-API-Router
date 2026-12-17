from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from .config import RouterConfig
from .sse import encode_sse
from .tool_names import ToolNameMapper


@dataclass(slots=True)
class ClaudeContext:
    requested_model: str
    upstream_model: str
    mapper: ToolNameMapper
    stream: bool


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _normalize_arguments(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parse_tool_input(arguments: str) -> dict[str, Any]:
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _system_to_text(system: Any) -> str:
    if isinstance(system, str):
        return system
    if isinstance(system, list):
        texts = [
            str(part.get("text") or "")
            for part in system
            if isinstance(part, dict) and part.get("type") == "text"
        ]
        return "\n\n".join(text for text in texts if text)
    return ""


def _tool_result_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts: list[str] = []
        for part in content:
            if isinstance(part, str):
                texts.append(part)
            elif isinstance(part, dict):
                if part.get("type") == "text" and part.get("text") is not None:
                    texts.append(str(part["text"]))
                elif part.get("type") == "image":
                    texts.append("[image omitted]")
                elif part.get("type") == "document":
                    texts.append("[document omitted]")
        if texts:
            return "\n".join(texts)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False, separators=(",", ":"))


def _image_url_from_source(source: Any) -> str | None:
    if not isinstance(source, dict):
        return None
    source_type = source.get("type")
    if source_type == "base64":
        media_type = str(source.get("media_type") or "image/jpeg")
        data = source.get("data")
        if data:
            return f"data:{media_type};base64,{data}"
    if source_type == "url" and source.get("url"):
        return str(source["url"])
    return None


def _user_blocks_to_parts(
    blocks: list[Any], parts: list[dict[str, Any]], text_buffer: list[str], flush
) -> None:
    for block in blocks:
        if isinstance(block, str):
            text_buffer.append(block)
            continue
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if text is not None:
                text_buffer.append(str(text))
        elif block_type == "image":
            url = _image_url_from_source(block.get("source"))
            if url:
                flush()
                parts.append({"type": "image_url", "image_url": {"url": url}})


def _convert_messages(
    body: dict[str, Any], mapper: ToolNameMapper
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    system_text = _system_to_text(body.get("system"))
    if system_text:
        messages.append({"role": "system", "content": system_text})

    raw_messages = body.get("messages")
    if not isinstance(raw_messages, list):
        return messages

    for raw_message in raw_messages:
        if not isinstance(raw_message, dict):
            continue
        role = raw_message.get("role")
        content = raw_message.get("content")
        if role == "assistant":
            if isinstance(content, str):
                messages.append({"role": "assistant", "content": content})
                continue
            if not isinstance(content, list):
                messages.append({"role": "assistant", "content": ""})
                continue
            texts: list[str] = []
            tool_calls: list[dict[str, Any]] = []
            for block in content:
                if isinstance(block, str):
                    texts.append(block)
                    continue
                if not isinstance(block, dict):
                    continue
                block_type = block.get("type")
                if block_type == "text":
                    if block.get("text") is not None:
                        texts.append(str(block["text"]))
                elif block_type == "tool_use":
                    name = block.get("name")
                    if not name:
                        continue
                    tool_calls.append(
                        {
                            "id": str(block.get("id") or _new_id("call")),
                            "type": "function",
                            "function": {
                                "name": mapper.lookup_flat(str(name)),
                                "arguments": _normalize_arguments(block.get("input")),
                            },
                        }
                    )
            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": "\n".join(texts) if texts else None,
            }
            if tool_calls:
                assistant_message["tool_calls"] = tool_calls
            messages.append(assistant_message)
            continue

        if role == "user":
            if isinstance(content, str):
                messages.append({"role": "user", "content": content})
                continue
            if not isinstance(content, list):
                messages.append({"role": "user", "content": ""})
                continue

            parts: list[dict[str, Any]] = []
            text_buffer: list[str] = []

            def flush_text() -> None:
                if text_buffer:
                    parts.append({"type": "text", "text": "\n".join(text_buffer)})
                    text_buffer.clear()

            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    flush_text()
                    if parts:
                        if len(parts) == 1 and parts[0].get("type") == "text":
                            messages.append(
                                {"role": "user", "content": parts[0]["text"]}
                            )
                        else:
                            messages.append({"role": "user", "content": list(parts)})
                        parts.clear()
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(
                                block.get("tool_use_id") or _new_id("call")
                            ),
                            "content": _tool_result_to_text(block.get("content")),
                        }
                    )
                    continue
                _user_blocks_to_parts([block], parts, text_buffer, flush_text)

            flush_text()
            if parts:
                if len(parts) == 1 and parts[0].get("type") == "text":
                    messages.append({"role": "user", "content": parts[0]["text"]})
                else:
                    messages.append({"role": "user", "content": parts})

    return messages


def _convert_tools(tools: Any, mapper: ToolNameMapper) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    if not isinstance(tools, list):
        return converted
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = tool.get("name")
        if not name:
            continue
        function: dict[str, Any] = {
            "name": mapper.flatten(str(name)),
            "parameters": tool.get("input_schema")
            or {"type": "object", "properties": {}},
        }
        if tool.get("description"):
            function["description"] = str(tool["description"])
        converted.append({"type": "function", "function": function})
    return converted


def _convert_tool_choice(tool_choice: Any, mapper: ToolNameMapper) -> Any:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        return tool_choice if tool_choice in {"auto", "none", "required"} else "auto"
    if isinstance(tool_choice, dict):
        choice_type = tool_choice.get("type")
        if choice_type == "auto":
            return "auto"
        if choice_type == "any":
            return "required"
        if choice_type == "none":
            return "none"
        if choice_type == "tool" and tool_choice.get("name"):
            return {
                "type": "function",
                "function": {"name": mapper.lookup_flat(str(tool_choice["name"]))},
            }
    return "auto"


def _reasoning_from_thinking(body: dict[str, Any], config: RouterConfig) -> str | None:
    thinking = body.get("thinking")
    if isinstance(thinking, dict) and thinking.get("type") == "enabled":
        budget = thinking.get("budget_tokens")
        if isinstance(budget, int) and budget <= 4000:
            return "low"
        return "high"
    return config.reasoning_effort


def build_claude_chat_request(
    body: dict[str, Any], config: RouterConfig
) -> tuple[dict[str, Any], ClaudeContext]:
    mapper = ToolNameMapper()
    messages = _convert_messages(body, mapper)
    if not messages:
        raise ValueError("Messages request did not contain any messages")

    requested_model = str(body.get("model") or config.model)
    if requested_model in config.model_map:
        upstream_model = config.model_map[requested_model]
    else:
        upstream_model = config.model
    stream = bool(body.get("stream", False))

    payload: dict[str, Any] = {
        "model": upstream_model,
        "messages": messages,
        "stream": stream,
    }

    tools = _convert_tools(body.get("tools"), mapper)
    if tools:
        payload["tools"] = tools
        tool_choice = _convert_tool_choice(body.get("tool_choice"), mapper)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice

    max_tokens = body.get("max_tokens")
    if max_tokens is None:
        max_tokens = config.max_tokens
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)

    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            payload[key] = body[key]
    if body.get("stop_sequences") is not None:
        payload["stop"] = body["stop_sequences"]

    reasoning_effort = _reasoning_from_thinking(body, config)
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort

    context = ClaudeContext(
        requested_model=requested_model,
        upstream_model=upstream_model,
        mapper=mapper,
        stream=stream,
    )
    return payload, context


def _map_stop_reason(finish_reason: str | None, has_tool_use: bool) -> str:
    if has_tool_use:
        return "tool_use"
    if finish_reason in {"length", "max_tokens"}:
        return "max_tokens"
    return "end_turn"


def _completion_content_blocks(
    message: dict[str, Any], mapper: ToolNameMapper
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    content = message.get("content")
    if isinstance(content, str) and content:
        blocks.append({"type": "text", "text": content})
    elif isinstance(content, list):
        text = "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        )
        if text:
            blocks.append({"type": "text", "text": text})

    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for tool_call in tool_calls:
            if not isinstance(tool_call, dict):
                continue
            function = tool_call.get("function")
            if not isinstance(function, dict):
                continue
            upstream_name = str(function.get("name") or "")
            original_name, _ = mapper.unflatten(upstream_name)
            arguments = _normalize_arguments(function.get("arguments"))
            blocks.append(
                {
                    "type": "tool_use",
                    "id": _new_id("toolu"),
                    "name": original_name,
                    "input": _parse_tool_input(arguments),
                }
            )
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return blocks


def chat_completion_to_claude_message(
    completion: dict[str, Any], context: ClaudeContext
) -> dict[str, Any]:
    choices = completion.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else {}
    message = choice.get("message") if isinstance(choice, dict) else {}
    if not isinstance(message, dict):
        message = {}
    content_blocks = _completion_content_blocks(message, context.mapper)
    has_tool_use = any(block.get("type") == "tool_use" for block in content_blocks)
    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    usage = completion.get("usage") if isinstance(completion.get("usage"), dict) else {}
    return {
        "id": _new_id("msg"),
        "type": "message",
        "role": "assistant",
        "model": context.requested_model,
        "content": content_blocks,
        "stop_reason": _map_stop_reason(finish_reason, has_tool_use),
        "stop_sequence": None,
        "usage": {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
        },
    }


def _extract_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks: list[str] = []
        for part in value:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
        return "".join(chunks)
    return ""


class ClaudeStreamBuilder:
    def __init__(self, context: ClaudeContext) -> None:
        self._context = context
        self._message_id = _new_id("msg")
        self._next_block_index = 0
        self._text_block: dict[str, Any] | None = None
        self._tool_blocks: dict[int, dict[str, Any]] = {}
        self._finish_reason: str | None = None
        self._usage: dict[str, Any] = {}
        self._finished = False

    def _event(self, event_type: str, **fields: Any) -> bytes:
        return encode_sse(event_type, fields)

    def _allocate_block_index(self) -> int:
        index = self._next_block_index
        self._next_block_index += 1
        return index

    def start(self) -> list[bytes]:
        message = {
            "id": self._message_id,
            "type": "message",
            "role": "assistant",
            "model": self._context.requested_model,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }
        return [self._event("message_start", message=message)]

    def _close_text_block(self) -> list[bytes]:
        if self._text_block is None or self._text_block.get("closed"):
            return []
        self._text_block["closed"] = True
        return [self._event("content_block_stop", index=self._text_block["index"])]

    def _handle_text(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        events: list[bytes] = []
        if self._text_block is None or self._text_block.get("closed"):
            index = self._allocate_block_index()
            self._text_block = {"index": index, "closed": False}
            events.append(
                self._event(
                    "content_block_start",
                    index=index,
                    content_block={"type": "text", "text": ""},
                )
            )
        events.append(
            self._event(
                "content_block_delta",
                index=self._text_block["index"],
                delta={"type": "text_delta", "text": delta},
            )
        )
        return events

    def _handle_tool_call(self, tool_call: dict[str, Any]) -> list[bytes]:
        if not isinstance(tool_call, dict):
            return []
        upstream_index = int(tool_call.get("index") or 0)
        state = self._tool_blocks.get(upstream_index)
        if state is None:
            state = {
                "upstream_index": upstream_index,
                "block_index": None,
                "tool_id": _new_id("toolu"),
                "upstream_name": "",
                "name": "",
                "arguments": "",
                "added": False,
                "closed": False,
            }
            self._tool_blocks[upstream_index] = state

        function = tool_call.get("function")
        if not isinstance(function, dict):
            function = {}
        name_piece = function.get("name")
        if name_piece and not state["upstream_name"]:
            state["upstream_name"] = str(name_piece)
        argument_piece = function.get("arguments")
        if argument_piece is not None:
            if not isinstance(argument_piece, str):
                argument_piece = _normalize_arguments(argument_piece)
        else:
            argument_piece = ""

        if state["upstream_name"] and not state["name"]:
            original_name, _ = self._context.mapper.unflatten(state["upstream_name"])
            state["name"] = original_name

        state["arguments"] += argument_piece
        events: list[bytes] = []
        if not state["added"] and state["name"]:
            events.extend(self._close_text_block())
            state["block_index"] = self._allocate_block_index()
            state["added"] = True
            events.append(
                self._event(
                    "content_block_start",
                    index=state["block_index"],
                    content_block={
                        "type": "tool_use",
                        "id": state["tool_id"],
                        "name": state["name"],
                        "input": {},
                    },
                )
            )
            if state["arguments"]:
                events.append(
                    self._event(
                        "content_block_delta",
                        index=state["block_index"],
                        delta={
                            "type": "input_json_delta",
                            "partial_json": state["arguments"],
                        },
                    )
                )
        elif state["added"] and argument_piece:
            events.append(
                self._event(
                    "content_block_delta",
                    index=state["block_index"],
                    delta={"type": "input_json_delta", "partial_json": argument_piece},
                )
            )
        return events

    def feed(self, chunk: dict[str, Any]) -> list[bytes]:
        if self._finished:
            return []
        if isinstance(chunk.get("usage"), dict):
            self._usage = chunk["usage"]
        if chunk.get("error") and not chunk.get("choices"):
            error = chunk["error"]
            message = error.get("message") if isinstance(error, dict) else str(error)
            return self.fail(str(message or "Upstream stream error"))

        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            return []
        choice = choices[0]
        if not isinstance(choice, dict):
            return []
        if choice.get("finish_reason") is not None:
            self._finish_reason = str(choice["finish_reason"])
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            return []

        events: list[bytes] = []
        content_text = _extract_text(delta.get("content"))
        if content_text:
            events.extend(self._handle_text(content_text))
        tool_calls = delta.get("tool_calls")
        if isinstance(tool_calls, list):
            for tool_call in tool_calls:
                events.extend(self._handle_tool_call(tool_call))
        return events

    def finish(self) -> list[bytes]:
        if self._finished:
            return []
        self._finished = True
        events: list[bytes] = []
        events.extend(self._close_text_block())
        for _, state in sorted(self._tool_blocks.items(), key=lambda pair: pair[0]):
            if state["added"] and not state["closed"]:
                events.append(
                    self._event("content_block_stop", index=state["block_index"])
                )
                state["closed"] = True

        if self._text_block is None and not self._tool_blocks:
            index = self._allocate_block_index()
            events.append(
                self._event(
                    "content_block_start",
                    index=index,
                    content_block={"type": "text", "text": ""},
                )
            )
            events.append(self._event("content_block_stop", index=index))

        has_tool_use = any(state["added"] for state in self._tool_blocks.values())
        stop_reason = _map_stop_reason(self._finish_reason, has_tool_use)
        output_tokens = int(self._usage.get("completion_tokens") or 0)
        events.append(
            self._event(
                "message_delta",
                delta={"stop_reason": stop_reason, "stop_sequence": None},
                usage={"output_tokens": output_tokens},
            )
        )
        events.append(self._event("message_stop"))
        return events

    def fail(self, message: str, code: str | None = None) -> list[bytes]:
        if self._finished:
            return []
        self._finished = True
        error: dict[str, Any] = {"type": "api_error", "message": message}
        if code:
            error["code"] = code
        return [self._event("error", error=error)]


def completion_to_synthetic_chunks(completion: dict[str, Any]) -> list[dict[str, Any]]:
    choices = completion.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else {}
    message = choice.get("message") if isinstance(choice, dict) else {}
    if not isinstance(message, dict):
        message = {}
    chunk: dict[str, Any] = {
        "choices": [
            {
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "content": message.get("content"),
                    "reasoning_content": message.get("reasoning_content"),
                    "tool_calls": [
                        {
                            "index": index,
                            "id": tool_call.get("id"),
                            "type": "function",
                            "function": tool_call.get("function") or {},
                        }
                        for index, tool_call in enumerate(
                            message.get("tool_calls") or []
                        )
                        if isinstance(tool_call, dict)
                    ],
                },
                "finish_reason": (
                    choice.get("finish_reason") if isinstance(choice, dict) else None
                ),
            }
        ],
        "usage": completion.get("usage"),
    }
    return [chunk]
