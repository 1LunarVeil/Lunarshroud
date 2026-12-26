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

def _responses_input_text(value: Any) -> str:
    """Flatten a Responses `input` into one user message.

    `input` is either a string or a list of items; only `message` items with text
    content carry anything a chat model can read. Images and files are deliberately
    not converted: `/v1/responses` in upstream does not convert them either, and
    silently dropping picture parts would answer as if the image were seen.
    """
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        raise ProtocolError("input must be a string or an array of message items")
    parts: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            raise ProtocolError("each input item must be an object")
        if item.get("type", "message") != "message":
            # `function_call_output` etc. have no chat equivalent here.
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
            continue
        if isinstance(content, list):
            for piece in content:
                if isinstance(piece, dict) and piece.get("type") in {"input_text", "text"}:
                    text = piece.get("text")
                    if isinstance(text, str):
                        parts.append(text)
    return "\n".join(part for part in parts if part)


def responses_to_chat(body: dict[str, Any]) -> dict[str, Any]:
    """A Responses request, expressed as a chat-completions request.

    `instructions` becomes the system message; `extra_params` is merged so llama.cpp
    options the Responses schema has no field for (`seed`, `min_p`, …) still work —
    upstream documents exactly that merge.
    """
    prompt = _responses_input_text(body.get("input"))
    if not prompt.strip():
        raise ProtocolError("input must not be empty")

    messages: list[dict[str, Any]] = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        messages.append({"role": "system", "content": instructions})
    messages.append({"role": "user", "content": prompt})

    chat: dict[str, Any] = {"messages": messages, "stream": bool(body.get("stream"))}
    for key in ("temperature", "top_p", "max_output_tokens", "tools", "tool_choice"):
        if key in body and body[key] is not None:
            chat["max_tokens" if key == "max_output_tokens" else key] = body[key]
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
    usage = answer.get("usage") if isinstance(answer.get("usage"), dict) else {}
    return {
        "id": f"resp_{uuid.uuid4().hex[:24]}",
        "object": "response",
        "created_at": int(time.time()),
        "model": model,
        "status": "incomplete" if finish == "length" else "completed",
        "output": [
            {
                "type": "message",
                "id": f"msg_{uuid.uuid4().hex[:24]}",
                "role": "assistant",
                "status": "incomplete" if finish == "length" else "completed",
                "content": [
                    {
                        "type": "output_text",
                        "text": visible,
                        "annotations": [],
                        **({"reasoning": True} if not str(text).strip() and reasoning else {}),
                    }
                ],
            }
        ],
        "output_text": visible,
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
        messages.append({"role": role, "content": _anthropic_text(item.get("content"))})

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


def _chat_delta(event: dict[str, Any]) -> tuple[str, str, str | None]:
    """Pull `(text, reasoning, finish_reason)` out of one chat.completion.chunk."""
    for choice in event.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or {}
        text = delta.get("content")
        reasoning = delta.get("reasoning_content")
        return (
            str(text) if isinstance(text, str) else "",
            str(reasoning) if isinstance(reasoning, str) else "",
            choice.get("finish_reason"),
        )
    return "", "", None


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
    response_id = f"resp_{uuid.uuid4().hex[:24]}"
    item_id = f"msg_{uuid.uuid4().hex[:24]}"
    created_at = int(time.time())
    collected: list[str] = []
    finish: str | None = None
    sequence = 0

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

    yield event(
        "response.created",
        response=response_object("in_progress", "", []),
    )
    yield event(
        "response.in_progress",
        response=response_object("in_progress", "", []),
    )
    yield event(
        "response.output_item.added",
        output_index=0,
        item={
            "type": "message",
            "id": item_id,
            "role": "assistant",
            "status": "in_progress",
            "content": [],
        },
    )
    yield event(
        "response.content_part.added",
        item_id=item_id,
        output_index=0,
        content_index=0,
        part={"type": "output_text", "text": "", "annotations": []},
    )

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
        text, reasoning, chunk_finish = _chat_delta(event_body)
        if chunk_finish:
            finish = str(chunk_finish)
        piece = text or reasoning
        if not piece:
            continue
        collected.append(piece)
        yield event(
            "response.output_text.delta",
            item_id=item_id,
            output_index=0,
            content_index=0,
            delta=piece,
            logprobs=[],
            **({"reasoning": True} if not text else {}),
        )

    full_text = "".join(collected)
    usage = usage_holder.get("usage") or {}
    truncated = finish == "length"
    status = "incomplete" if truncated else "completed"
    final_item = {
        "type": "message",
        "id": item_id,
        "role": "assistant",
        "status": status,
        "content": [{"type": "output_text", "text": full_text, "annotations": []}],
    }

    yield event("response.output_text.done", item_id=item_id, output_index=0, content_index=0, text=full_text)
    yield event(
        "response.content_part.done",
        item_id=item_id,
        output_index=0,
        content_index=0,
        part={"type": "output_text", "text": full_text, "annotations": []},
    )
    yield event("response.output_item.done", output_index=0, item=final_item)
    # A truncated answer gets its own terminal event; a client that only watches
    # `response.completed` would otherwise treat `length` as success.
    yield event(
        "response.incomplete" if truncated else "response.completed",
        response={
            **response_object(status, full_text, [final_item]),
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
    message_id = f"msg_{uuid.uuid4().hex[:24]}"
    started = False
    # The closing events are emitted after the stream ends, not when `finish_reason`
    # arrives. Upstream sends its usage chunk *after* the finish chunk (measured), so
    # emitting `message_delta` early guaranteed `usage: {0, 0}` on every request.
    stop_reason = "end_turn"

    def wrap(event_type: str, **extra: Any) -> dict[str, Any]:
        return {"type": event_type, **extra}

    def start_events() -> list[str]:
        return [
            _sse(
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
            ),
            _sse(
                wrap("content_block_start", index=0, content_block={"type": "text", "text": ""}),
                event_name="content_block_start",
            ),
        ]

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
        text, reasoning, finish = _chat_delta(event)
        if finish:
            stop_reason = {
                "stop": "end_turn",
                "length": "max_tokens",
                "tool_calls": "tool_use",
            }.get(str(finish), "end_turn")
        piece = text or reasoning
        if not started:
            for frame in start_events():
                yield frame
            started = True
        if piece:
            yield _sse(
                wrap(
                    "content_block_delta",
                    index=0,
                    delta={"type": "text_delta", "text": piece},
                ),
                event_name="content_block_delta",
            )

    if not started:
        # An empty upstream answer still has to be a well-formed message.
        for frame in start_events():
            yield frame

    usage = usage_holder.get("usage") or {}
    yield _sse(wrap("content_block_stop", index=0), event_name="content_block_stop")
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
