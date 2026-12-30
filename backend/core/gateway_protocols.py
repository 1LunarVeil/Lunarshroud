"""Request/response shape conversion for the gateway's extra protocols.

Upstream's own `/v1/responses` and `/v1/messages` work by **converting into a
chat-completions request** (`tools/server/README.md`: "This endpoint works by
converting Responses request into Chat Completions request"). The launcher's gateway
does the same here, and for the same reason: there is exactly one data plane
(`chat_proxy.open_chat_upstream`), so every protocol inherits its field whitelist,
context fitting, token trimming and tool-call handling instead of getting a second,
subtly different copy.

Pure functions only — no HTTP, no state. The gateway owns the transport; this module
owns "what does this request mean in chat terms" and "what does the chat answer look
like in that protocol's terms", which is exactly the part worth testing directly.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any


class ProtocolError(ValueError):
    """The request cannot be expressed as a chat completion."""


# ---------------------------------------------------------------------------
# OpenAI Responses API → chat/completions
# ---------------------------------------------------------------------------

_RESPONSES_TEXT_BLOCKS = frozenset({"input_text", "output_text", "text"})


def _responses_content_text(content: Any) -> str:
    """Text content of one Responses message (string or content-part list).

    Images and files are deliberately not converted: upstream's own conversion does
    not convert them either, and silently dropping picture parts would answer as if
    the image were seen.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for piece in content:
        if isinstance(piece, dict) and piece.get("type") in _RESPONSES_TEXT_BLOCKS:
            text = piece.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _responses_output_text(value: Any) -> str:
    """Text carried by a `function_call_output.output` value."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for piece in value:
            if isinstance(piece, str):
                parts.append(piece)
            elif isinstance(piece, dict):
                text = _responses_content_text([piece])
                if text:
                    parts.append(text)
        return "\n".join(parts)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _responses_input_text(value: Any) -> str:
    """Flatten a Responses `input` into text for token counting.

    The generation path preserves the item structure via `_responses_messages`; this
    helper is only the textual view used to ask the tokenizer how long the input is.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise ProtocolError("input must be a string or an array of message items")
    parts: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            raise ProtocolError("each input item must be an object")
        kind = item.get("type", "message")
        if kind == "message":
            text = _responses_content_text(item.get("content"))
            if text:
                parts.append(text)
        elif kind == "function_call":
            name = item.get("name")
            arguments = item.get("arguments")
            if isinstance(name, str) and name:
                parts.append(name)
            if isinstance(arguments, str) and arguments:
                parts.append(arguments)
        elif kind == "function_call_output":
            text = _responses_output_text(item.get("output"))
            if text:
                parts.append(text)
    return "\n".join(part for part in parts if part)


def _responses_function_call(item: dict[str, Any]) -> dict[str, Any]:
    """One `function_call` input item as a chat assistant tool call."""
    call_id = item.get("call_id") or item.get("id") or f"call_{uuid.uuid4().hex[:24]}"
    arguments = item.get("arguments")
    if arguments is None:
        arguments = "{}"
    elif not isinstance(arguments, str):
        try:
            arguments = json.dumps(arguments, ensure_ascii=False)
        except (TypeError, ValueError):
            arguments = "{}"
    name = item.get("name")
    return {
        "id": str(call_id),
        "type": "function",
        "function": {
            "name": str(name) if isinstance(name, str) else "",
            "arguments": arguments,
        },
    }


def _append_responses_tool_call(
    messages: list[dict[str, Any]], call: dict[str, Any]
) -> None:
    """Attach a function call to the current assistant turn.

    Consecutive `function_call` items belong to one assistant message in chat, and a
    preceding assistant text item from the same turn is folded into that message.
    After a `function_call_output` (role `tool`) the next call starts a new turn.
    """
    if messages and messages[-1].get("role") == "assistant":
        last = messages[-1]
        if not last.get("tool_calls"):
            last["tool_calls"] = []
        last["tool_calls"].append(call)
        return
    messages.append({"role": "assistant", "content": "", "tool_calls": [call]})


def _responses_messages(value: Any) -> list[dict[str, Any]]:
    """Responses `input` items as chat messages, preserving tool history."""
    if isinstance(value, str):
        return [{"role": "user", "content": value}] if value else []
    if not isinstance(value, list):
        raise ProtocolError("input must be a string or an array of message items")
    messages: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ProtocolError("each input item must be an object")
        kind = item.get("type", "message")
        if kind == "message":
            role = item.get("role") or "user"
            if role == "developer":
                role = "system"
            if role not in {"system", "user", "assistant"}:
                raise ProtocolError("message role must be user, assistant, system or developer")
            messages.append(
                {"role": role, "content": _responses_content_text(item.get("content"))}
            )
        elif kind == "function_call":
            _append_responses_tool_call(messages, _responses_function_call(item))
        elif kind == "function_call_output":
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(item.get("call_id") or item.get("id") or ""),
                    "content": _responses_output_text(item.get("output")),
                }
            )
        else:
            # `reasoning`, item references and built-in tool calls have no chat
            # equivalent; skipping them keeps ordinary message history usable.
            continue
    return messages


def _responses_tools_to_chat(value: Any) -> Any:
    """Convert flat Responses function tools to chat's nested tool shape."""
    if not isinstance(value, list):
        return value
    converted: list[Any] = []
    for tool in value:
        if (
            isinstance(tool, dict)
            and tool.get("type") == "function"
            and not isinstance(tool.get("function"), dict)
        ):
            function: dict[str, Any] = {}
            if "name" in tool:
                function["name"] = tool["name"]
            if "description" in tool:
                function["description"] = tool["description"]
            if "parameters" in tool:
                function["parameters"] = tool["parameters"]
            converted.append({"type": "function", "function": function})
        else:
            converted.append(tool)
    return converted


def _responses_tool_choice_to_chat(value: Any) -> Any:
    """Convert `{"type":"function","name":...}` to chat's nested tool choice."""
    if (
        isinstance(value, dict)
        and value.get("type") == "function"
        and not isinstance(value.get("function"), dict)
        and isinstance(value.get("name"), str)
    ):
        return {"type": "function", "function": {"name": value["name"]}}
    return value


def responses_to_chat(body: dict[str, Any]) -> dict[str, Any]:
    """A Responses request, expressed as a chat-completions request.

    `instructions` becomes the system message; `extra_params` is merged so llama.cpp
    options the Responses schema has no field for (`seed`, `min_p`, …) still work —
    upstream documents exactly that merge.
    """
    messages = _responses_messages(body.get("input"))
    prompt_text = _responses_input_text(body.get("input"))
    if not prompt_text.strip() and not any(message.get("tool_calls") for message in messages):
        raise ProtocolError("input must not be empty")

    if (
        isinstance(body.get("instructions"), str)
        and body["instructions"].strip()
    ):
        messages.insert(0, {"role": "system", "content": body["instructions"]})

    chat: dict[str, Any] = {"messages": messages, "stream": bool(body.get("stream"))}
    for key in ("temperature", "top_p", "max_output_tokens"):
        if key in body and body[key] is not None:
            chat["max_tokens" if key == "max_output_tokens" else key] = body[key]
    if "tools" in body and body["tools"] is not None:
        chat["tools"] = _responses_tools_to_chat(body["tools"])
    if "tool_choice" in body and body["tool_choice"] is not None:
        chat["tool_choice"] = _responses_tool_choice_to_chat(body["tool_choice"])
    # `extra_params` is documented by upstream as "merged into the converted request".
    extra = body.get("extra_params")
    if isinstance(extra, dict):
        chat.update(extra)
    return chat


def chat_to_responses(answer: dict[str, Any], *, model: str) -> dict[str, Any]:
    """A chat-completion reply, shaped like a Responses object.

    Only the fields a client actually reads are produced: `output_text` is the
    convenience string the official SDKs expose, and `output` keeps the message
    structure so tools/annotations have somewhere to live later.

    **A reasoning model can answer with `content` empty** and the text in
    `reasoning_content` (measured: a 24-token cap was spent entirely on thinking and
    `finish_reason` was `length`). Returning the empty string there loses the whole
    answer, so the reasoning is used when there is no content — with upstream's own
    field name preserved on the message so a client can tell the two apart.
    """
    choices = answer.get("choices")
    message = {}
    finish = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        finish = choices[0].get("finish_reason")
    text = message.get("content") or ""
    reasoning = message.get("reasoning_content") or ""
    visible = text if str(text).strip() else reasoning
    status = "incomplete" if finish == "length" else "completed"
    tool_calls = message.get("tool_calls") or []
    output: list[dict[str, Any]] = []
    if str(text).strip() or str(reasoning).strip() or not tool_calls:
        output.append(
            {
                "type": "message",
                "id": f"msg_{uuid.uuid4().hex[:24]}",
                "role": "assistant",
                "status": status,
                "content": [
                    {
                        "type": "output_text",
                        "text": visible,
                        "annotations": [],
                        **({"reasoning": True} if not str(text).strip() and reasoning else {}),
                    }
                ],
            }
        )
    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        arguments = function.get("arguments")
        if not isinstance(arguments, str) or not arguments:
            arguments = "{}"
        call_id = call.get("id") if isinstance(call.get("id"), str) and call.get("id") else None
        output.append(
            {
                "type": "function_call",
                "id": f"fc_{uuid.uuid4().hex[:24]}",
                "call_id": call_id or f"call_{uuid.uuid4().hex[:24]}",
                "name": function.get("name") if isinstance(function.get("name"), str) else "",
                "arguments": arguments,
                "status": status,
            }
        )
    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    return {
        "id": f"resp_{uuid.uuid4().hex[:24]}",
        "object": "response",
        "created_at": int(time.time()),
        "model": model,
        "status": status,
        "output": output,
        "output_text": visible if str(visible) else "",
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "total_tokens": usage.get("total_tokens", 0),
        },
    }


# ---------------------------------------------------------------------------
# Anthropic Messages API → chat/completions
# ---------------------------------------------------------------------------

def _anthropic_text(content: Any) -> str:
    """Flatten Anthropic message content (string or block list) into text."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _anthropic_system(value: Any) -> str:
    """`system` is either a string or an array of content blocks (both documented)."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            block.get("text", "")
            for block in value
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


def _anthropic_tool_choice(value: Any) -> Any:
    """`{"type": "any"}` is OpenAI's `required`; `{"type": "auto"}` is `auto`."""
    if not isinstance(value, dict):
        return None
    kind = value.get("type")
    if kind == "auto":
        return "auto"
    if kind == "any":
        return "required"
    if kind == "none":
        return "none"
    if kind == "tool" and isinstance(value.get("name"), str):
        return {"type": "function", "function": {"name": value["name"]}}
    return None


def _anthropic_tool_result_text(value: Any) -> str:
    """Text carried by an Anthropic `tool_result.content` value."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for block in value:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _anthropic_assistant_content(items: Any) -> dict[str, Any]:
    """Convert one Anthropic assistant content value into a chat message."""
    text_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    if isinstance(items, str):
        blocks = [{"type": "text", "text": items}]
    elif isinstance(items, list):
        blocks = items
    else:
        blocks = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            text = block.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        elif kind == "tool_use":
            raw_id = block.get("id")
            call_id = (
                raw_id
                if isinstance(raw_id, str) and raw_id.strip()
                else f"toolu_{uuid.uuid4().hex[:24]}"
            )
            arguments = block.get("input")
            if arguments is None:
                arguments = {}
            try:
                argument_text = json.dumps(arguments, ensure_ascii=False)
            except (TypeError, ValueError):
                argument_text = "{}"
            name = block.get("name")
            tool_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": str(name) if isinstance(name, str) else "",
                        "arguments": argument_text,
                    },
                }
            )
    message: dict[str, Any] = {"role": "assistant", "content": "\n".join(text_parts)}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return message


def _anthropic_user_messages(content: Any) -> list[dict[str, Any]]:
    """Convert one Anthropic user content value into chat user/tool messages."""
    if isinstance(content, str):
        return [{"role": "user", "content": content}]
    if not isinstance(content, list):
        return [{"role": "user", "content": ""}]
    text_parts: list[str] = []
    has_text = False
    tool_messages: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            has_text = True
            text = block.get("text")
            if isinstance(text, str):
                text_parts.append(text)
        elif kind == "tool_result":
            tool_id = block.get("tool_use_id") or block.get("id") or ""
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(tool_id),
                    "content": _anthropic_tool_result_text(block.get("content")),
                }
            )
    messages = list(tool_messages)
    if has_text or not tool_messages:
        messages.append({"role": "user", "content": "\n".join(text_parts)})
    return messages


def anthropic_to_chat(body: dict[str, Any]) -> dict[str, Any]:
    """A Messages request, expressed as a chat-completions request."""
    raw = body.get("messages")
    if not isinstance(raw, list) or not raw:
        raise ProtocolError("messages must be a non-empty array")

    messages: list[dict[str, Any]] = []
    system = _anthropic_system(body.get("system"))
    if system.strip():
        messages.append({"role": "system", "content": system})
    for item in raw:
        if not isinstance(item, dict):
            raise ProtocolError("each message must be an object")
        role = item.get("role")
        if role not in {"user", "assistant"}:
            raise ProtocolError("message role must be user or assistant")
        if role == "assistant":
            messages.append(_anthropic_assistant_content(item.get("content")))
        else:
            messages.extend(_anthropic_user_messages(item.get("content")))

    chat: dict[str, Any] = {"messages": messages, "stream": bool(body.get("stream"))}
    if isinstance(body.get("max_tokens"), int):
        chat["max_tokens"] = body["max_tokens"]
    for key in ("temperature", "top_p", "top_k"):
        if body.get(key) is not None:
            chat[key] = body[key]
    if isinstance(body.get("stop_sequences"), list):
        chat["stop"] = [str(item) for item in body["stop_sequences"]]
    if isinstance(body.get("tools"), list):
        # Anthropic tool declarations already carry `name/description/input_schema`;
        # chat wants them wrapped in `type: function, function: {...}`.
        chat["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.get("name"),
                    "description": tool.get("description", ""),
                    "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
            for tool in body["tools"]
            if isinstance(tool, dict) and isinstance(tool.get("name"), str)
        ]
    choice = _anthropic_tool_choice(body.get("tool_choice"))
    if choice is not None:
        chat["tool_choice"] = choice
    extra = body.get("extra_params")
    if isinstance(extra, dict):
        chat.update(extra)
    return chat


def chat_to_anthropic(answer: dict[str, Any], *, model: str) -> dict[str, Any]:
    """A chat-completion reply, shaped like an Anthropic Messages response."""
    choices = answer.get("choices")
    message = {}
    finish = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message") or {}
        finish = choices[0].get("finish_reason")

    content: list[dict[str, Any]] = []
    text = message.get("content")
    if isinstance(text, str) and text:
        content.append({"type": "text", "text": text})
    elif isinstance(message.get("reasoning_content"), str) and message["reasoning_content"]:
        # A reasoning model with an empty `content` (the budget was spent thinking).
        # Anthropic has no separate reasoning block here, so it goes out as text with a
        # flag — visibly an answer instead of an empty message.
        content.append(
            {"type": "text", "text": message["reasoning_content"], "reasoning": True}
        )
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except ValueError:
            arguments = {}
        content.append(
            {
                "type": "tool_use",
                "id": call.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
                "name": function.get("name"),
                "input": arguments,
            }
        )

    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    stop_reason = {
        "stop": "end_turn",
        "length": "max_tokens",
        "tool_calls": "tool_use",
    }.get(str(finish), "end_turn")
    return {
        "id": f"msg_{uuid.uuid4().hex[:24]}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content or [{"type": "text", "text": ""}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
        },
    }


# ---------------------------------------------------------------------------
# Streaming: chat chunks → protocol-native SSE events
# ---------------------------------------------------------------------------
#
# Passing chat chunks through to a Responses or Anthropic client looks like it works
# (bytes arrive, the connection stays open) but no official SDK can parse it: they
# dispatch on `object: "response.*"` / `type: "message_start"` events. Measured against
# the real gateway: `stream: true` returned `chat.completion.chunk` frames on both
# routes, so `client.responses.create(..., stream=True)` and the Anthropic SDK both
# failed on the first event.
#
# The conversion is deliberately lossy in one direction only: chat `reasoning_content`
# has no streamed reasoning channel in either target protocol, so it is emitted as
# ordinary text deltas (flagged in the non-streaming shapes too). That keeps a reasoning
# model's output visible instead of producing a stream of empty deltas.

def _sse(event: dict[str, Any], *, event_name: str | None = None) -> str:
    """One SSE frame. `event:` line is what the Anthropic SDK dispatches on."""
    prefix = f"event: {event_name}\n" if event_name else ""
    return f"{prefix}data: {json.dumps(event, ensure_ascii=False)}\n\n"


def _chat_delta(event: dict[str, Any]) -> tuple[str, str, str | None, list[Any]]:
    """Pull `(text, reasoning, finish_reason, tool_call_deltas)` from one chunk."""
    for choice in event.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or {}
        text = delta.get("content")
        reasoning = delta.get("reasoning_content")
        tool_calls = delta.get("tool_calls")
        return (
            str(text) if isinstance(text, str) else "",
            str(reasoning) if isinstance(reasoning, str) else "",
            choice.get("finish_reason"),
            tool_calls if isinstance(tool_calls, list) else [],
        )
    return "", "", None, []


async def chat_stream_to_responses(
    lines: AsyncIterator[str], *, model: str, usage_holder: dict[str, Any]
) -> AsyncIterator[str]:
    """Chat SSE lines → OpenAI Responses streaming events.

    The official SDK does not just read `response.output_text.delta`: its state machine
    requires `response.created` **wrapped in `response`**, then `output_item.added` →
    `content_part.added` → deltas → `output_item.done` → `response.completed`, each event
    carrying its own `type` field. Emitting a flat envelope was measured to raise
    `RuntimeError: Expected to have received response.created before None` in
    openai-python 3.x, so the sequence below mirrors the SDK's state machine rather than
    a plausible-looking subset.
    """
    from core.chat_collect import merge_tool_calls

    response_id = f"resp_{uuid.uuid4().hex[:24]}"
    message_item_id = f"msg_{uuid.uuid4().hex[:24]}"
    created_at = int(time.time())
    collected: list[str] = []
    finish: str | None = None
    sequence = 0
    message_output_index: int | None = None
    next_output_index = 0
    tool_calls: list[dict[str, Any]] = []
    # Upstream `tool_calls[].index` → per-call streaming state. Anthropic/Responses
    # output indices are assigned in the order items are actually emitted.
    tool_state: dict[int, dict[str, Any]] = {}

    def response_object(status: str, text: str, output: list[dict] | None) -> dict[str, Any]:
        return {
            "id": response_id,
            "object": "response",
            "created_at": created_at,
            "model": model,
            "status": status,
            "output": output if output is not None else [],
            "output_text": text,
        }

    def event(event_type: str, **extra: Any) -> str:
        nonlocal sequence
        sequence += 1
        return _sse(
            {"type": event_type, "sequence_number": sequence, **extra},
            event_name=event_type,
        )

    yield event("response.created", response=response_object("in_progress", "", []))
    yield event("response.in_progress", response=response_object("in_progress", "", []))

    async for line in lines:
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            event_body = json.loads(data)
        except ValueError:
            continue
        if isinstance(event_body.get("usage"), dict) and event_body["usage"]:
            usage_holder["usage"] = event_body["usage"]
        text, reasoning, chunk_finish, tool_deltas = _chat_delta(event_body)
        if chunk_finish:
            finish = str(chunk_finish)

        piece = text or reasoning
        if piece:
            if message_output_index is None:
                message_output_index = next_output_index
                next_output_index += 1
                yield event(
                    "response.output_item.added",
                    output_index=message_output_index,
                    item={
                        "type": "message",
                        "id": message_item_id,
                        "role": "assistant",
                        "status": "in_progress",
                        "content": [],
                    },
                )
                yield event(
                    "response.content_part.added",
                    item_id=message_item_id,
                    output_index=message_output_index,
                    content_index=0,
                    part={"type": "output_text", "text": "", "annotations": []},
                )
            collected.append(piece)
            yield event(
                "response.output_text.delta",
                item_id=message_item_id,
                output_index=message_output_index,
                content_index=0,
                delta=piece,
                logprobs=[],
                **({"reasoning": True} if not text else {}),
            )

        if tool_deltas:
            new_positions: list[int] = []
            for delta in tool_deltas:
                if not isinstance(delta, dict):
                    continue
                position = delta.get("index")
                if not isinstance(position, int):
                    position = 0
                if position not in tool_state:
                    new_positions.append(position)
            merge_tool_calls(tool_calls, tool_deltas)
            for position in sorted(set(new_positions)):
                merged = tool_calls[position] if position < len(tool_calls) else {}
                function = merged.get("function") or {}
                call_id = merged.get("id")
                if not isinstance(call_id, str) or not call_id:
                    call_id = f"call_{uuid.uuid4().hex[:24]}"
                output_index = next_output_index
                next_output_index += 1
                state = {
                    "output_index": output_index,
                    "item_id": f"fc_{uuid.uuid4().hex[:24]}",
                    "call_id": call_id,
                    "name": function.get("name") if isinstance(function.get("name"), str) else "",
                    "arguments_started": False,
                }
                tool_state[position] = state
                yield event(
                    "response.output_item.added",
                    output_index=output_index,
                    item={
                        "type": "function_call",
                        "id": state["item_id"],
                        "call_id": state["call_id"],
                        "name": state["name"],
                        "arguments": "",
                        "status": "in_progress",
                    },
                )
            for delta in tool_deltas:
                if not isinstance(delta, dict):
                    continue
                position = delta.get("index")
                if not isinstance(position, int):
                    position = 0
                state = tool_state.get(position)
                if state is None:
                    continue
                function = delta.get("function") or {}
                piece_arguments = function.get("arguments")
                if isinstance(piece_arguments, str) and piece_arguments:
                    state["arguments_started"] = True
                    yield event(
                        "response.function_call_arguments.delta",
                        item_id=state["item_id"],
                        output_index=state["output_index"],
                        delta=piece_arguments,
                    )

    status = "incomplete" if finish == "length" else "completed"
    final_items: dict[int, dict[str, Any]] = {}
    tool_finals: dict[int, dict[str, Any]] = {}
    if message_output_index is None and not tool_state:
        # An empty upstream answer still needs a well-formed message item.
        message_output_index = next_output_index
        next_output_index += 1
        yield event(
            "response.output_item.added",
            output_index=message_output_index,
            item={
                "type": "message",
                "id": message_item_id,
                "role": "assistant",
                "status": "in_progress",
                "content": [],
            },
        )
        yield event(
            "response.content_part.added",
            item_id=message_item_id,
            output_index=message_output_index,
            content_index=0,
            part={"type": "output_text", "text": "", "annotations": []},
        )

    full_text = "".join(collected)
    if message_output_index is not None:
        final_items[message_output_index] = {
            "type": "message",
            "id": message_item_id,
            "role": "assistant",
            "status": status,
            "content": [{"type": "output_text", "text": full_text, "annotations": []}],
        }

    for position, state in tool_state.items():
        merged = tool_calls[position] if position < len(tool_calls) else {}
        function = merged.get("function") or {}
        arguments = function.get("arguments")
        if not isinstance(arguments, str) or not arguments:
            arguments = "{}"
        name = function.get("name")
        call_id = merged.get("id")
        tool_finals[state["output_index"]] = {
            "item_id": state["item_id"],
            "call_id": call_id if isinstance(call_id, str) and call_id else state["call_id"],
            "name": name if isinstance(name, str) and name else state["name"],
            "arguments": arguments,
            "arguments_started": state["arguments_started"],
        }
        final_items[state["output_index"]] = {
            "type": "function_call",
            "id": state["item_id"],
            "call_id": tool_finals[state["output_index"]]["call_id"],
            "name": tool_finals[state["output_index"]]["name"],
            "arguments": arguments,
            "status": status,
        }

    for output_index in sorted(final_items):
        final_item = final_items[output_index]
        if final_item["type"] == "message":
            yield event(
                "response.output_text.done",
                item_id=message_item_id,
                output_index=output_index,
                content_index=0,
                text=full_text,
            )
            yield event(
                "response.content_part.done",
                item_id=message_item_id,
                output_index=output_index,
                content_index=0,
                part={"type": "output_text", "text": full_text, "annotations": []},
            )
            yield event("response.output_item.done", output_index=output_index, item=final_item)
            continue
        tool = tool_finals[output_index]
        if not tool["arguments_started"]:
            yield event(
                "response.function_call_arguments.delta",
                item_id=tool["item_id"],
                output_index=output_index,
                delta=tool["arguments"],
            )
        yield event(
            "response.function_call_arguments.done",
            item_id=tool["item_id"],
            output_index=output_index,
            arguments=tool["arguments"],
        )
        yield event("response.output_item.done", output_index=output_index, item=final_item)

    usage = usage_holder.get("usage") or {}
    truncated = finish == "length"
    output = [final_items[index] for index in sorted(final_items)]
    # A truncated answer gets its own terminal event; a client that only watches
    # `response.completed` would otherwise treat `length` as success.
    yield event(
        "response.incomplete" if truncated else "response.completed",
        response={
            **response_object(status, full_text, output),
            "incomplete_details": {"reason": "max_output_tokens"} if truncated else None,
            "usage": {
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
                "total_tokens": usage.get("total_tokens", 0),
            },
        },
    )


async def chat_stream_to_anthropic(
    lines: AsyncIterator[str], *, model: str, usage_holder: dict[str, Any]
) -> AsyncIterator[str]:
    """Chat SSE lines → Anthropic Messages streaming events.

    The Anthropic SDK requires the full lifecycle: `message_start` → `content_block_start`
    → `content_block_delta`* → `content_block_stop` → `message_delta` → `message_stop`.
    A missing `content_block_start` makes it raise rather than yield text.
    """
    from core.chat_collect import merge_tool_calls

    message_id = f"msg_{uuid.uuid4().hex[:24]}"
    # The closing events are emitted after the stream ends, not when `finish_reason`
    # arrives. Upstream sends its usage chunk *after* the finish chunk (measured), so
    # emitting `message_delta` early guaranteed `usage: {0, 0}` on every request.
    stop_reason = "end_turn"
    text_started = False
    text_block_index = 0
    next_block_index = 0
    tool_calls: list[dict[str, Any]] = []

    def wrap(event_type: str, **extra: Any) -> dict[str, Any]:
        return {"type": event_type, **extra}

    yield _sse(
        wrap(
            "message_start",
            message={
                "id": message_id,
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        ),
        event_name="message_start",
    )

    async for line in lines:
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            event = json.loads(data)
        except ValueError:
            continue
        if isinstance(event.get("usage"), dict) and event["usage"]:
            usage_holder["usage"] = event["usage"]
        text, reasoning, finish, tool_deltas = _chat_delta(event)
        if finish:
            stop_reason = {
                "stop": "end_turn",
                "length": "max_tokens",
                "tool_calls": "tool_use",
            }.get(str(finish), "end_turn")
        if tool_deltas:
            merge_tool_calls(tool_calls, tool_deltas)
        piece = text or reasoning
        if piece:
            if not text_started:
                text_block_index = next_block_index
                next_block_index += 1
                yield _sse(
                    wrap(
                        "content_block_start",
                        index=text_block_index,
                        content_block={"type": "text", "text": ""},
                    ),
                    event_name="content_block_start",
                )
                text_started = True
            yield _sse(
                wrap(
                    "content_block_delta",
                    index=text_block_index,
                    delta={"type": "text_delta", "text": piece},
                ),
                event_name="content_block_delta",
            )

    if tool_calls and stop_reason == "end_turn":
        stop_reason = "tool_use"

    if text_started:
        yield _sse(
            wrap("content_block_stop", index=text_block_index),
            event_name="content_block_stop",
        )
    elif not tool_calls:
        # An empty upstream answer still has to be a well-formed message.
        empty_index = next_block_index
        next_block_index += 1
        yield _sse(
            wrap(
                "content_block_start",
                index=empty_index,
                content_block={"type": "text", "text": ""},
            ),
            event_name="content_block_start",
        )
        yield _sse(
            wrap("content_block_stop", index=empty_index),
            event_name="content_block_stop",
        )

    for call in tool_calls:
        if not isinstance(call, dict):
            continue
        function = call.get("function") or {}
        name = function.get("name") if isinstance(function.get("name"), str) else ""
        raw_id = call.get("id")
        if not name and not (isinstance(raw_id, str) and raw_id):
            continue
        call_id = (
            raw_id
            if isinstance(raw_id, str) and raw_id
            else f"toolu_{uuid.uuid4().hex[:24]}"
        )
        arguments = function.get("arguments")
        if not isinstance(arguments, str) or not arguments:
            arguments = "{}"
        block_index = next_block_index
        next_block_index += 1
        yield _sse(
            wrap(
                "content_block_start",
                index=block_index,
                content_block={
                    "type": "tool_use",
                    "id": call_id,
                    "name": name,
                    "input": {},
                },
            ),
            event_name="content_block_start",
        )
        yield _sse(
            wrap(
                "content_block_delta",
                index=block_index,
                delta={"type": "input_json_delta", "partial_json": arguments},
            ),
            event_name="content_block_delta",
        )
        yield _sse(
            wrap("content_block_stop", index=block_index),
            event_name="content_block_stop",
        )

    usage = usage_holder.get("usage") or {}
    yield _sse(
        wrap(
            "message_delta",
            delta={"stop_reason": stop_reason, "stop_sequence": None},
            usage={
                "input_tokens": usage.get("prompt_tokens", 0),
                "output_tokens": usage.get("completion_tokens", 0),
            },
        ),
        event_name="message_delta",
    )
    yield _sse(wrap("message_stop"), event_name="message_stop")
