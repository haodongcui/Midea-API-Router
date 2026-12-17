from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from .config import RouterConfig
from .sse import encode_sse
from .tool_names import ToolNameMapper


@dataclass(slots=True)
class CodexContext:
    requested_model: str
    upstream_model: str
    mapper: ToolNameMapper
    stream: bool
    parallel_tool_calls: bool | None
    tool_choice: Any
    expose_reasoning: bool


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _map_reasoning_effort(effort: Any, default: str | None) -> str | None:
    value = effort if effort is not None else default
    if value is None:
        return None
    normalized = str(value).strip().lower()
    mapping = {
        "none": "none",
        "minimal": "low",
        "low": "low",
        "medium": "high",
        "high": "high",
        "xhigh": "xhigh",
        "max": "max",
    }
    return mapping.get(normalized, "high")


def _normalize_arguments(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _content_parts_to_chat(content: Any) -> str | list[dict[str, Any]] | None:
    if content is None:
        return None
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)

    parts: list[dict[str, Any]] = []
    text_buffer: list[str] = []
    has_image = False

    def flush_text() -> None:
        if text_buffer:
            parts.append({"type": "text", "text": "\n".join(text_buffer)})
            text_buffer.clear()

    for part in content:
        if isinstance(part, str):
            text_buffer.append(part)
            continue
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type in {"input_text", "output_text", "text"}:
            text = part.get("text")
            if text is not None:
                text_buffer.append(str(text))
        elif part_type in {"input_image", "image_url"}:
            image_field = part.get("image_url")
            url: str | None = None
            detail: str | None = part.get("detail")
            if isinstance(image_field, str):
                url = image_field
            elif isinstance(image_field, dict):
                url = image_field.get("url")
                detail = detail or image_field.get("detail")
            elif isinstance(part.get("url"), str):
                url = part["url"]
            if url:
                flush_text()
                image_url: dict[str, Any] = {"url": url}
                if detail:
                    image_url["detail"] = detail
                parts.append({"type": "image_url", "image_url": image_url})
                has_image = True

    if has_image:
        flush_text()
        return parts
    if not text_buffer and not parts:
        return ""
    if parts:
        flush_text()
        return parts
    return "\n".join(text_buffer)


def _output_to_text(output: Any) -> str:
    if output is None:
        return ""
    if isinstance(output, str):
        return output
    if isinstance(output, list):
        texts: list[str] = []
        for item in output:
            if isinstance(item, str):
                texts.append(item)
            elif isinstance(item, dict) and item.get("text") is not None:
                texts.append(str(item["text"]))
        if texts:
            return "\n".join(texts)
    return json.dumps(output, ensure_ascii=False, separators=(",", ":"))


def _convert_tools(tools: Any, mapper: ToolNameMapper) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    if not isinstance(tools, list):
        return converted
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        tool_type = tool.get("type")
        if tool_type == "function":
            name = tool.get("name")
            if not name:
                continue
            flat_name = mapper.flatten(str(name))
            function: dict[str, Any] = {
                "name": flat_name,
                "parameters": tool.get("parameters")
                or {"type": "object", "properties": {}},
            }
            if tool.get("description"):
                function["description"] = str(tool["description"])
            converted.append({"type": "function", "function": function})
        elif tool_type == "namespace":
            namespace = str(tool.get("name") or "")
            namespace_description = str(tool.get("description") or "")
            nested_tools = tool.get("tools")
            if not namespace or not isinstance(nested_tools, list):
                continue
            for nested in nested_tools:
                if not isinstance(nested, dict) or nested.get("type") != "function":
                    continue
                name = nested.get("name")
                if not name:
                    continue
                flat_name = mapper.flatten(str(name), namespace)
                function = {
                    "name": flat_name,
                    "parameters": nested.get("parameters")
                    or {"type": "object", "properties": {}},
                }
                descriptions = [
                    value
                    for value in (namespace_description, nested.get("description"))
                    if value
                ]
                if descriptions:
                    function["description"] = "\n\n".join(
                        str(value) for value in descriptions
                    )
                converted.append({"type": "function", "function": function})
    return converted


def _convert_tool_choice(tool_choice: Any, mapper: ToolNameMapper) -> Any:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        return tool_choice if tool_choice in {"auto", "none", "required"} else "auto"
    if isinstance(tool_choice, dict):
        choice_type = tool_choice.get("type")
        if choice_type == "function":
            name = tool_choice.get("name")
            namespace = tool_choice.get("namespace")
            if not name and isinstance(tool_choice.get("function"), dict):
                name = tool_choice["function"].get("name")
            if name:
                return {
                    "type": "function",
                    "function": {
                        "name": mapper.lookup_flat(
                            str(name), str(namespace) if namespace else None
                        )
                    },
                }
        if choice_type == "required":
            return "required"
        if choice_type == "none":
            return "none"
    return "auto"


def _build_messages(
    body: dict[str, Any], mapper: ToolNameMapper
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions:
        messages.append({"role": "system", "content": instructions})

    raw_input = body.get("input")
    if isinstance(raw_input, str):
        messages.append({"role": "user", "content": raw_input})
        return messages
    if not isinstance(raw_input, list):
        return messages

    role_map = {
        "developer": "system",
        "system": "system",
        "user": "user",
        "assistant": "assistant",
        "tool": "tool",
    }

    for item in raw_input:
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type in {"message", None} and item.get("role"):
            role = role_map.get(str(item["role"]), "user")
            content = _content_parts_to_chat(item.get("content"))
            if role == "assistant" and content is None:
                content = None
            messages.append({"role": role, "content": content})
            continue

        if item_type == "function_call":
            name = item.get("name")
            namespace = item.get("namespace")
            if not name:
                continue
            flat_name = mapper.lookup_flat(
                str(name), str(namespace) if namespace else None
            )
            tool_call = {
                "id": str(item.get("call_id") or item.get("id") or _new_id("call")),
                "type": "function",
                "function": {
                    "name": flat_name,
                    "arguments": _normalize_arguments(item.get("arguments")),
                },
            }
            if messages and messages[-1].get("role") == "assistant":
                last = messages[-1]
                if last.get("content") == "":
                    last["content"] = None
                last.setdefault("tool_calls", []).append(tool_call)
            else:
                messages.append(
                    {"role": "assistant", "content": None, "tool_calls": [tool_call]}
                )
            continue

        if item_type in {"function_call_output", "custom_tool_call_output"}:
            call_id = item.get("call_id") or item.get("id")
            if not call_id:
                continue
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call_id),
                    "content": _output_to_text(item.get("output")),
                }
            )
            continue

        if item_type == "custom_tool_call":
            name = item.get("name")
            if not name:
                continue
            flat_name = mapper.lookup_flat(str(name), item.get("namespace"))
            tool_call = {
                "id": str(item.get("call_id") or item.get("id") or _new_id("call")),
                "type": "function",
                "function": {
                    "name": flat_name,
                    "arguments": _normalize_arguments(item.get("input")),
                },
            }
            if messages and messages[-1].get("role") == "assistant":
                messages[-1].setdefault("tool_calls", []).append(tool_call)
            else:
                messages.append(
                    {"role": "assistant", "content": None, "tool_calls": [tool_call]}
                )

    return messages


def build_codex_chat_request(
    body: dict[str, Any], config: RouterConfig
) -> tuple[dict[str, Any], CodexContext]:
    mapper = ToolNameMapper()
    messages = _build_messages(body, mapper)
    if not messages:
        raise ValueError("Responses request did not contain any messages")

    tools = _convert_tools(body.get("tools"), mapper)
    requested_model = str(body.get("model") or config.model)
    upstream_model = config.resolve_model(requested_model)
    stream = bool(body.get("stream", False))

    payload: dict[str, Any] = {
        "model": upstream_model,
        "messages": messages,
        "stream": stream,
    }

    if tools:
        payload["tools"] = tools
        tool_choice = _convert_tool_choice(body.get("tool_choice"), mapper)
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if "parallel_tool_calls" in body and body["parallel_tool_calls"] is not None:
            payload["parallel_tool_calls"] = bool(body["parallel_tool_calls"])

    max_tokens = body.get("max_output_tokens")
    if max_tokens is None:
        max_tokens = config.max_tokens
    if max_tokens is not None:
        payload["max_tokens"] = int(max_tokens)

    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            payload[key] = body[key]
    if body.get("stop") is not None:
        payload["stop"] = body["stop"]

    text_config = body.get("text")
    if isinstance(text_config, dict) and isinstance(text_config.get("format"), dict):
        response_format = text_config["format"]
        format_type = response_format.get("type")
        if format_type == "json_schema" and response_format.get("schema") is not None:
            json_schema = {
                "name": str(response_format.get("name") or "response"),
                "schema": response_format["schema"],
            }
            if response_format.get("strict") is not None:
                json_schema["strict"] = bool(response_format["strict"])
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": json_schema,
            }
        elif format_type == "json_object":
            payload["response_format"] = {"type": "json_object"}

    reasoning = body.get("reasoning")
    effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
    mapped_effort = _map_reasoning_effort(effort, config.reasoning_effort)
    if mapped_effort is not None:
        payload["reasoning_effort"] = mapped_effort

    context = CodexContext(
        requested_model=requested_model,
        upstream_model=upstream_model,
        mapper=mapper,
        stream=stream,
        parallel_tool_calls=body.get("parallel_tool_calls"),
        tool_choice=body.get("tool_choice"),
        expose_reasoning=config.expose_reasoning,
    )
    return payload, context


def map_usage(upstream_usage: Any) -> dict[str, Any] | None:
    if not isinstance(upstream_usage, dict):
        return None
    prompt_tokens = int(upstream_usage.get("prompt_tokens") or 0)
    completion_tokens = int(upstream_usage.get("completion_tokens") or 0)
    total_tokens = int(
        upstream_usage.get("total_tokens") or (prompt_tokens + completion_tokens)
    )
    prompt_details = upstream_usage.get("prompt_tokens_details")
    cached_tokens = 0
    if isinstance(prompt_details, dict):
        cached_tokens = int(prompt_details.get("cached_tokens") or 0)
    reasoning_tokens = upstream_usage.get("reasoning_tokens")
    if reasoning_tokens is None:
        completion_details = upstream_usage.get("completion_tokens_details")
        if isinstance(completion_details, dict):
            reasoning_tokens = completion_details.get("reasoning_tokens")
    return {
        "input_tokens": prompt_tokens,
        "input_tokens_details": {"cached_tokens": cached_tokens},
        "output_tokens": completion_tokens,
        "output_tokens_details": {"reasoning_tokens": int(reasoning_tokens or 0)},
        "total_tokens": total_tokens,
    }


def _response_object(
    *,
    response_id: str,
    created_at: int,
    model: str,
    status: str,
    output: list[dict[str, Any]],
    usage: dict[str, Any] | None,
    error: dict[str, Any] | None = None,
    incomplete_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": response_id,
        "object": "response",
        "created_at": created_at,
        "status": status,
        "error": error,
        "incomplete_details": incomplete_details,
        "instructions": None,
        "max_output_tokens": None,
        "model": model,
        "output": output,
        "parallel_tool_calls": True,
        "previous_response_id": None,
        "reasoning": {"effort": None, "summary": None},
        "store": False,
        "temperature": 1.0,
        "text": {"format": {"type": "text"}},
        "tool_choice": "auto",
        "tools": [],
        "top_p": 1.0,
        "truncation": "disabled",
        "usage": usage,
        "metadata": {},
    }


def _finish_status(finish_reason: str | None) -> tuple[str, dict[str, Any] | None]:
    if finish_reason in {"length", "max_tokens"}:
        return "incomplete", {"reason": "max_output_tokens"}
    return "completed", None


def _completion_tool_items(
    message: dict[str, Any], mapper: ToolNameMapper
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list):
        return items
    for tool_call in tool_calls:
        if not isinstance(tool_call, dict):
            continue
        function = tool_call.get("function")
        if not isinstance(function, dict):
            continue
        upstream_name = str(function.get("name") or "")
        original_name, namespace = mapper.unflatten(upstream_name)
        item: dict[str, Any] = {
            "id": _new_id("fc"),
            "type": "function_call",
            "status": "completed",
            "call_id": str(tool_call.get("id") or _new_id("call")),
            "name": original_name,
            "arguments": _normalize_arguments(function.get("arguments")),
        }
        if namespace:
            item["namespace"] = namespace
        items.append(item)
    return items


def chat_completion_to_response(
    completion: dict[str, Any], context: CodexContext
) -> dict[str, Any]:
    choices = completion.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else {}
    message = choice.get("message") if isinstance(choice, dict) else {}
    if not isinstance(message, dict):
        message = {}

    output: list[dict[str, Any]] = []
    reasoning_content = message.get("reasoning_content") or message.get("reasoning")
    if (
        context.expose_reasoning
        and isinstance(reasoning_content, str)
        and reasoning_content
    ):
        output.append(
            {
                "id": _new_id("rs"),
                "type": "reasoning",
                "summary": [{"type": "summary_text", "text": reasoning_content}],
            }
        )

    content = message.get("content")
    content_text = ""
    if isinstance(content, str):
        content_text = content
    elif isinstance(content, list):
        content_text = "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        )
    if content_text:
        output.append(
            {
                "id": _new_id("msg"),
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [
                    {"type": "output_text", "text": content_text, "annotations": []}
                ],
            }
        )

    output.extend(_completion_tool_items(message, context.mapper))
    if not output:
        output.append(
            {
                "id": _new_id("msg"),
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": "", "annotations": []}],
            }
        )

    finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
    status, incomplete_details = _finish_status(finish_reason)
    return _response_object(
        response_id=_new_id("resp"),
        created_at=int(completion.get("created") or time.time()),
        model=context.requested_model,
        status=status,
        output=output,
        usage=map_usage(completion.get("usage")),
        incomplete_details=incomplete_details,
    )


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


class CodexStreamBuilder:
    def __init__(self, context: CodexContext) -> None:
        self._context = context
        self._response_id = _new_id("resp")
        self._created_at = int(time.time())
        self._sequence = 0
        self._next_output_index = 0
        self._items: dict[int, dict[str, Any]] = {}
        self._message: dict[str, Any] | None = None
        self._reasoning: dict[str, Any] | None = None
        self._tool_calls: dict[int, dict[str, Any]] = {}
        self._usage: dict[str, Any] | None = None
        self._finish_reason: str | None = None
        self._finished = False

    def _event(self, event_type: str, **fields: Any) -> bytes:
        payload = {"sequence_number": self._sequence, **fields}
        self._sequence += 1
        return encode_sse(event_type, payload)

    def _allocate_output_index(self) -> int:
        index = self._next_output_index
        self._next_output_index += 1
        return index

    def _response(
        self,
        *,
        status: str,
        output: list[dict[str, Any]],
        usage: dict[str, Any] | None,
        error: dict[str, Any] | None = None,
        incomplete_details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        response = _response_object(
            response_id=self._response_id,
            created_at=self._created_at,
            model=self._context.requested_model,
            status=status,
            output=output,
            usage=usage,
            error=error,
            incomplete_details=incomplete_details,
        )
        response["parallel_tool_calls"] = (
            self._context.parallel_tool_calls
            if self._context.parallel_tool_calls is not None
            else True
        )
        if self._context.tool_choice is not None:
            response["tool_choice"] = self._context.tool_choice
        return response

    def start(self) -> list[bytes]:
        response = self._response(status="in_progress", output=[], usage=None)
        return [self._event("response.created", response=response)]

    def _close_reasoning(self) -> list[bytes]:
        reasoning = self._reasoning
        if reasoning is None or reasoning.get("closed"):
            return []
        reasoning["closed"] = True
        events: list[bytes] = []
        text = reasoning["text"]
        output_index = reasoning["output_index"]
        item_id = reasoning["item_id"]
        part = {"type": "summary_text", "text": text}
        events.append(
            self._event(
                "response.reasoning_summary_text.done",
                item_id=item_id,
                output_index=output_index,
                summary_index=0,
                text=text,
            )
        )
        events.append(
            self._event(
                "response.reasoning_summary_part.done",
                item_id=item_id,
                output_index=output_index,
                summary_index=0,
                part=part,
            )
        )
        item = {
            "id": item_id,
            "type": "reasoning",
            "summary": [part],
        }
        self._items[output_index] = item
        events.append(
            self._event(
                "response.output_item.done",
                output_index=output_index,
                item=item,
            )
        )
        return events

    def _handle_reasoning(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        events: list[bytes] = []
        if self._reasoning is None:
            output_index = self._allocate_output_index()
            item_id = _new_id("rs")
            protocol_item = {"id": item_id, "type": "reasoning", "summary": []}
            self._reasoning = {
                "item_id": item_id,
                "output_index": output_index,
                "text": "",
                "closed": False,
            }
            events.append(
                self._event(
                    "response.output_item.added",
                    output_index=output_index,
                    item=protocol_item,
                )
            )
            events.append(
                self._event(
                    "response.reasoning_summary_part.added",
                    item_id=item_id,
                    output_index=output_index,
                    summary_index=0,
                    part={"type": "summary_text", "text": ""},
                )
            )
        self._reasoning["text"] += delta
        events.append(
            self._event(
                "response.reasoning_summary_text.delta",
                item_id=self._reasoning["item_id"],
                output_index=self._reasoning["output_index"],
                summary_index=0,
                delta=delta,
            )
        )
        return events

    def _close_message(self) -> list[bytes]:
        message = self._message
        if message is None or message.get("closed"):
            return []
        message["closed"] = True
        events: list[bytes] = []
        text = message["text"]
        output_index = message["output_index"]
        item_id = message["item_id"]
        part = {"type": "output_text", "text": text, "annotations": []}
        events.append(
            self._event(
                "response.output_text.done",
                item_id=item_id,
                output_index=output_index,
                content_index=0,
                text=text,
            )
        )
        events.append(
            self._event(
                "response.content_part.done",
                item_id=item_id,
                output_index=output_index,
                content_index=0,
                part=part,
            )
        )
        item = {
            "id": item_id,
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [part],
        }
        self._items[output_index] = item
        events.append(
            self._event(
                "response.output_item.done",
                output_index=output_index,
                item=item,
            )
        )
        return events

    def _handle_text(self, delta: str) -> list[bytes]:
        if not delta:
            return []
        events = self._close_reasoning()
        if self._message is None or self._message.get("closed"):
            output_index = self._allocate_output_index()
            item_id = _new_id("msg")
            protocol_item = {
                "id": item_id,
                "type": "message",
                "status": "in_progress",
                "role": "assistant",
                "content": [],
            }
            self._message = {
                "item_id": item_id,
                "output_index": output_index,
                "text": "",
                "closed": False,
            }
            events.append(
                self._event(
                    "response.output_item.added",
                    output_index=output_index,
                    item=protocol_item,
                )
            )
            events.append(
                self._event(
                    "response.content_part.added",
                    item_id=item_id,
                    output_index=output_index,
                    content_index=0,
                    part={"type": "output_text", "text": "", "annotations": []},
                )
            )
        self._message["text"] += delta
        events.append(
            self._event(
                "response.output_text.delta",
                item_id=self._message["item_id"],
                output_index=self._message["output_index"],
                content_index=0,
                delta=delta,
            )
        )
        return events

    def _tool_call_item(
        self, state: dict[str, Any], *, status: str, arguments: str
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "id": state["item_id"],
            "type": "function_call",
            "status": status,
            "call_id": state["call_id"],
            "name": state["name"],
            "arguments": arguments,
        }
        if state.get("namespace"):
            item["namespace"] = state["namespace"]
        return item

    def _add_tool_call_item(self, state: dict[str, Any]) -> list[bytes]:
        if state["added"]:
            return []
        state["added"] = True
        output_index = self._allocate_output_index()
        state["output_index"] = output_index
        events: list[bytes] = []
        events.append(
            self._event(
                "response.output_item.added",
                output_index=output_index,
                item=self._tool_call_item(state, status="in_progress", arguments=""),
            )
        )
        if state["arguments"]:
            events.append(
                self._event(
                    "response.function_call_arguments.delta",
                    item_id=state["item_id"],
                    output_index=output_index,
                    delta=state["arguments"],
                )
            )
            state["emitted_arguments_length"] = len(state["arguments"])
        return events

    def _handle_tool_call(self, tool_call: dict[str, Any]) -> list[bytes]:
        if not isinstance(tool_call, dict):
            return []
        index = int(tool_call.get("index") or 0)
        state = self._tool_calls.get(index)
        if state is None:
            state = {
                "upstream_index": index,
                "item_id": _new_id("fc"),
                "call_id": None,
                "upstream_name": "",
                "name": "",
                "namespace": None,
                "arguments": "",
                "emitted_arguments_length": 0,
                "output_index": None,
                "added": False,
                "closed": False,
            }
            self._tool_calls[index] = state

        if tool_call.get("id") and not state["added"]:
            state["call_id"] = str(tool_call["id"])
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
            original_name, namespace = self._context.mapper.unflatten(
                state["upstream_name"]
            )
            state["name"] = original_name
            state["namespace"] = namespace
            if not state["call_id"]:
                state["call_id"] = _new_id("call")

        state["arguments"] += argument_piece
        events: list[bytes] = []
        if not state["added"] and state["name"]:
            events.extend(self._close_reasoning())
            events.extend(self._close_message())
            events.extend(self._add_tool_call_item(state))
        elif state["added"] and argument_piece:
            events.append(
                self._event(
                    "response.function_call_arguments.delta",
                    item_id=state["item_id"],
                    output_index=state["output_index"],
                    delta=argument_piece,
                )
            )
            state["emitted_arguments_length"] += len(argument_piece)
        return events

    def _close_tool_calls(self) -> list[bytes]:
        events: list[bytes] = []
        for _, state in sorted(self._tool_calls.items(), key=lambda pair: pair[0]):
            if state["closed"] or not state["name"]:
                continue
            if not state["added"]:
                events.extend(self._close_reasoning())
                events.extend(self._close_message())
                events.extend(self._add_tool_call_item(state))
            arguments = state["arguments"] or "{}"
            events.append(
                self._event(
                    "response.function_call_arguments.done",
                    item_id=state["item_id"],
                    output_index=state["output_index"],
                    arguments=arguments,
                )
            )
            item = self._tool_call_item(state, status="completed", arguments=arguments)
            self._items[state["output_index"]] = item
            events.append(
                self._event(
                    "response.output_item.done",
                    output_index=state["output_index"],
                    item=item,
                )
            )
            state["closed"] = True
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
        reasoning_delta = delta.get("reasoning_content")
        if reasoning_delta is None:
            reasoning_delta = delta.get("reasoning")
        reasoning_text = _extract_text(reasoning_delta)
        if self._context.expose_reasoning and reasoning_text:
            events.extend(self._handle_reasoning(reasoning_text))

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
        events.extend(self._close_reasoning())
        events.extend(self._close_message())
        events.extend(self._close_tool_calls())

        has_non_reasoning_item = any(
            item.get("type") in {"message", "function_call"}
            for item in self._items.values()
        )
        if not has_non_reasoning_item:
            output_index = self._allocate_output_index()
            item_id = _new_id("msg")
            empty_part = {"type": "output_text", "text": "", "annotations": []}
            events.append(
                self._event(
                    "response.output_item.added",
                    output_index=output_index,
                    item={
                        "id": item_id,
                        "type": "message",
                        "status": "in_progress",
                        "role": "assistant",
                        "content": [],
                    },
                )
            )
            events.append(
                self._event(
                    "response.content_part.added",
                    item_id=item_id,
                    output_index=output_index,
                    content_index=0,
                    part={"type": "output_text", "text": "", "annotations": []},
                )
            )
            final_item = {
                "id": item_id,
                "type": "message",
                "status": "completed",
                "role": "assistant",
                "content": [empty_part],
            }
            self._items[output_index] = final_item
            events.append(
                self._event(
                    "response.output_item.done",
                    output_index=output_index,
                    item=final_item,
                )
            )

        output = [self._items[index] for index in sorted(self._items)]
        status, incomplete_details = _finish_status(self._finish_reason)
        usage = map_usage(self._usage)
        if usage is None:
            usage = {
                "input_tokens": 0,
                "input_tokens_details": {"cached_tokens": 0},
                "output_tokens": 0,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 0,
            }
        response = self._response(
            status=status,
            output=output,
            usage=usage,
            incomplete_details=incomplete_details,
        )
        events.append(self._event("response.completed", response=response))
        return events

    def fail(self, message: str, code: str | None = None) -> list[bytes]:
        if self._finished:
            return []
        self._finished = True
        output = [self._items[index] for index in sorted(self._items)]
        response = self._response(
            status="failed",
            output=output,
            usage=map_usage(self._usage),
            error={"type": "server_error", "message": message, "code": code},
        )
        return [self._event("response.failed", response=response)]
