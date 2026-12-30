"""Protocol conversion: Responses / Anthropic ↔ chat, and back.

The conversion is the whole point of these routes — the transport is shared with
`/v1/chat/completions` — so the tests are on the shapes. Recorded request/response
examples follow upstream's own documentation (`tools/server/README.md`), not guesses.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import gateway_protocols as proto  # noqa: E402

# ========== Responses → chat ==========


def test_a_string_input_becomes_one_user_message():
    chat = proto.responses_to_chat({"input": "Write a limerick", "instructions": "Be brief"})

    assert chat["messages"] == [
        {"role": "system", "content": "Be brief"},
        {"role": "user", "content": "Write a limerick"},
    ]


def test_structured_input_is_flattened_in_order():
    chat = proto.responses_to_chat(
        {
            "input": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": "first"},
                        {"type": "input_text", "text": "second"},
                    ],
                }
            ]
        }
    )

    assert chat["messages"] == [{"role": "user", "content": "first\nsecond"}]


def test_max_output_tokens_becomes_max_tokens():
    chat = proto.responses_to_chat({"input": "hi", "max_output_tokens": 256})

    assert chat["max_tokens"] == 256
    assert "max_output_tokens" not in chat


def test_responses_flat_function_tools_are_wrapped_for_chat():
    """OpenAI's Responses schema declares function tools flat; chat nests them.

    Passing the flat declaration through made `chat_proxy._normalize_tools` reject
    every real Responses client with `tool.function must be an object`.
    """
    parameters = {"type": "object", "properties": {"city": {"type": "string"}}}
    chat = proto.responses_to_chat(
        {
            "input": "weather?",
            "tools": [
                {
                    "type": "function",
                    "name": "get_weather",
                    "description": "weather",
                    "parameters": parameters,
                },
                {"type": "function", "name": "ping"},
            ],
        }
    )

    assert chat["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "weather",
                "parameters": parameters,
            },
        },
        {"type": "function", "function": {"name": "ping"}},
    ]


def test_responses_flat_tool_choice_is_wrapped_for_chat():
    chat = proto.responses_to_chat(
        {"input": "weather?", "tool_choice": {"type": "function", "name": "get_weather"}}
    )

    assert chat["tool_choice"] == {
        "type": "function",
        "function": {"name": "get_weather"},
    }


def test_responses_function_call_history_becomes_chat_tool_messages():
    """`function_call` / `function_call_output` items must survive multi-turn use.

    Flattening the input into one user string threw both away, so the model never
    saw the call it made or the result it got and kept calling the tool in a loop.
    """
    chat = proto.responses_to_chat(
        {
            "input": [
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "weather?"}],
                },
                {
                    "type": "function_call",
                    "id": "fc_1",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": '{"city":"Beijing"}',
                },
                {"type": "function_call_output", "call_id": "call_1", "output": "sunny"},
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "thanks"}],
                },
            ]
        }
    )

    assert chat["messages"] == [
        {"role": "user", "content": "weather?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city":"Beijing"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "sunny"},
        {"role": "user", "content": "thanks"},
    ]


def test_responses_parallel_function_calls_share_one_assistant_turn():
    chat = proto.responses_to_chat(
        {
            "input": [
                {"type": "message", "role": "user", "content": "weather and time?"},
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": "{}",
                },
                {
                    "type": "function_call",
                    "call_id": "call_2",
                    "name": "get_time",
                    "arguments": "{}",
                },
                {"type": "function_call_output", "call_id": "call_1", "output": "sunny"},
                {"type": "function_call_output", "call_id": "call_2", "output": "noon"},
            ]
        }
    )

    assert [message["role"] for message in chat["messages"]] == [
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    calls = chat["messages"][1]["tool_calls"]
    assert [call["id"] for call in calls] == ["call_1", "call_2"]
    assert [call["function"]["name"] for call in calls] == ["get_weather", "get_time"]


def test_extra_params_are_merged_as_documented():
    """Upstream: llama.cpp options with no Responses field go through `extra_params`."""
    chat = proto.responses_to_chat({"input": "hi", "extra_params": {"seed": 42, "min_p": 0.05}})

    assert chat["seed"] == 42
    assert chat["min_p"] == 0.05


def test_an_empty_responses_input_is_refused():
    with pytest.raises(proto.ProtocolError):
        proto.responses_to_chat({"input": "   "})
    with pytest.raises(proto.ProtocolError):
        proto.responses_to_chat({})


def test_image_content_is_not_silently_dropped_into_a_text_answer():
    """A picture part has no chat equivalent here, so only text is carried.

    This is a documented limit rather than a bug: answering as if the image were seen
    is worse than answering the text alone, and upstream's conversion does the same.
    """
    chat = proto.responses_to_chat(
        {
            "input": [
                {
                    "type": "message",
                    "content": [
                        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                        {"type": "input_text", "text": "describe it"},
                    ],
                }
            ]
        }
    )

    assert chat["messages"] == [{"role": "user", "content": "describe it"}]


def test_a_chat_reply_is_reshaped_as_a_response_object():
    shaped = proto.chat_to_responses(
        {
            "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
        },
        model="m",
    )

    assert shaped["object"] == "response"
    assert shaped["output_text"] == "hello"
    assert shaped["output"][0]["content"][0]["text"] == "hello"
    assert shaped["usage"] == {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}


def test_responses_reply_includes_function_call_items():
    shaped = proto.chat_to_responses(
        {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "get_weather",
                                    "arguments": '{"city":"Paris"}',
                                },
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
        model="m",
    )

    assert [item["type"] for item in shaped["output"]] == ["function_call"]
    item = shaped["output"][0]
    assert item["id"].startswith("fc_")
    assert item["call_id"] == "call_1"
    assert item["name"] == "get_weather"
    assert item["arguments"] == '{"city":"Paris"}'
    assert item["status"] == "completed"
    assert shaped["output_text"] == ""


def test_responses_reply_keeps_text_and_function_call_items():
    shaped = proto.chat_to_responses(
        {
            "choices": [
                {
                    "message": {
                        "content": "checking",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {"name": "get_weather", "arguments": "{}"},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
        model="m",
    )

    assert [item["type"] for item in shaped["output"]] == ["message", "function_call"]
    assert shaped["output_text"] == "checking"


# ========== Anthropic → chat ==========


def test_system_as_blocks_is_joined():
    chat = proto.anthropic_to_chat(
        {
            "system": [{"type": "text", "text": "line one"}, {"type": "text", "text": "line two"}],
            "messages": [{"role": "user", "content": "hi"}],
        }
    )

    assert chat["messages"][0] == {"role": "system", "content": "line one\nline two"}


def test_stop_sequences_become_stop():
    chat = proto.anthropic_to_chat(
        {"messages": [{"role": "user", "content": "hi"}], "stop_sequences": ["\n\n", "END"]}
    )

    assert chat["stop"] == ["\n\n", "END"]


def test_anthropic_tools_are_wrapped_for_chat():
    chat = proto.anthropic_to_chat(
        {
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [
                {
                    "name": "get_weather",
                    "description": "weather",
                    "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
                }
            ],
        }
    )

    assert chat["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
    ]


def test_anthropic_tool_use_and_tool_result_become_chat_tool_messages():
    """Tool history is real content, not text to be stripped.

    `tool_use` and `tool_result` blocks were filtered out by `_anthropic_text`,
    forwarding empty assistant/user messages and disconnecting the tool loop.
    """
    chat = proto.anthropic_to_chat(
        {
            "messages": [
                {"role": "user", "content": "weather?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "checking"},
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "get_weather",
                            "input": {"city": "Beijing"},
                        },
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "content": [
                                {"type": "text", "text": "sunny"},
                                {"type": "text", "text": "25C"},
                            ],
                        }
                    ],
                },
            ]
        }
    )

    assert [message["role"] for message in chat["messages"]] == [
        "user",
        "assistant",
        "tool",
    ]
    assistant = chat["messages"][1]
    assert assistant["content"] == "checking"
    call = assistant["tool_calls"][0]
    assert call["id"] == "toolu_1"
    assert call["type"] == "function"
    assert call["function"]["name"] == "get_weather"
    assert json.loads(call["function"]["arguments"]) == {"city": "Beijing"}
    assert chat["messages"][2] == {
        "role": "tool",
        "tool_call_id": "toolu_1",
        "content": "sunny\n25C",
    }


def test_anthropic_string_tool_result_is_kept_verbatim():
    chat = proto.anthropic_to_chat(
        {
            "messages": [
                {
                    "role": "assistant",
                    "content": [
                        {"type": "tool_use", "id": "toolu_1", "name": "f", "input": {}}
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "toolu_1", "content": "ok"}
                    ],
                },
            ]
        }
    )

    assert chat["messages"][1] == {
        "role": "tool",
        "tool_call_id": "toolu_1",
        "content": "ok",
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"type": "auto"}, "auto"),
        ({"type": "none"}, "none"),
        ({"type": "any"}, "required"),
        ({"type": "tool", "name": "get_weather"}, {"type": "function", "function": {"name": "get_weather"}}),
        ({"type": "unknown"}, None),
        ("nope", None),
    ],
)
def test_tool_choice_is_translated(value, expected):
    chat = proto.anthropic_to_chat(
        {"messages": [{"role": "user", "content": "hi"}], "tool_choice": value}
    )
    if expected is None:
        assert "tool_choice" not in chat
    else:
        assert chat["tool_choice"] == expected


def test_a_chat_reply_is_reshaped_as_an_anthropic_message():
    shaped = proto.chat_to_anthropic(
        {
            "choices": [{"message": {"content": "hello"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        },
        model="m",
    )

    assert shaped["type"] == "message"
    assert shaped["content"] == [{"type": "text", "text": "hello"}]
    assert shaped["stop_reason"] == "max_tokens"
    assert shaped["usage"] == {"input_tokens": 3, "output_tokens": 2}


def test_tool_calls_become_tool_use_blocks():
    shaped = proto.chat_to_anthropic(
        {
            "choices": [
                {
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {"name": "get_weather", "arguments": json.dumps({"city": "x"})},
                            }
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
        model="m",
    )

    assert shaped["stop_reason"] == "tool_use"
    block = shaped["content"][0]
    assert block["type"] == "tool_use"
    assert block["name"] == "get_weather"
    assert block["input"] == {"city": "x"}


def test_malformed_tool_arguments_do_not_crash_the_reply():
    shaped = proto.chat_to_anthropic(
        {
            "choices": [
                {
                    "message": {
                        "tool_calls": [{"id": "c", "function": {"name": "f", "arguments": "not json"}}]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        },
        model="m",
    )

    assert shaped["content"][0]["input"] == {}


def test_an_empty_anthropic_message_list_is_refused():
    with pytest.raises(proto.ProtocolError):
        proto.anthropic_to_chat({"messages": []})
    with pytest.raises(proto.ProtocolError):
        proto.anthropic_to_chat({})


# ========== reasoning fallback ==========
# Measured against a real model: a 24-token cap was spent entirely on
# `reasoning_content`, `content` came back empty, and `finish_reason` was `length`.
# Both shapers must hand back that text rather than an empty answer — otherwise a
# reasoning model looks "broken" through these two protocols while chat works.


def test_responses_use_reasoning_when_content_is_empty():
    shaped = proto.chat_to_responses(
        {
            "choices": [
                {"message": {"content": "", "reasoning_content": "PONG"}, "finish_reason": "length"}
            ]
        },
        model="m",
    )

    assert shaped["output_text"] == "PONG"
    assert shaped["output"][0]["content"][0]["text"] == "PONG"
    # Flagged so a client can tell it apart from real answer text.
    assert shaped["output"][0]["content"][0]["reasoning"] is True
    assert shaped["status"] == "incomplete"
    assert shaped["output"][0]["status"] == "incomplete"


def test_responses_prefer_content_over_reasoning_when_both_exist():
    shaped = proto.chat_to_responses(
        {
            "choices": [
                {"message": {"content": "answer", "reasoning_content": "thinking"}, "finish_reason": "stop"}
            ]
        },
        model="m",
    )

    assert shaped["output_text"] == "answer"
    assert "reasoning" not in shaped["output"][0]["content"][0]


def test_anthropic_use_reasoning_when_content_is_empty():
    shaped = proto.chat_to_anthropic(
        {
            "choices": [
                {"message": {"content": "", "reasoning_content": "PONG"}, "finish_reason": "length"}
            ]
        },
        model="m",
    )

    assert shaped["content"][0]["type"] == "text"
    assert shaped["content"][0]["text"] == "PONG"
    assert shaped["content"][0]["reasoning"] is True
    assert shaped["stop_reason"] == "max_tokens"


# ========== streaming: chat chunks → protocol events ==========
# Measured against the real gateway: `stream: true` used to pass chat.completion.chunk
# frames straight through, and both official SDKs failed on the first event because
# they dispatch on `object: "response.*"` / `type: "message_start"`. These tests pin
# the event vocabulary, not just "some bytes arrive".


async def _lines(*events: dict):
    for event in events:
        yield f"data: {json.dumps(event)}"


async def _collect(agen) -> list[dict]:
    """Parse our own SSE frames back into `{event, data}` pairs."""
    frames: list[dict] = []
    buffer = ""
    async for chunk in agen:
        buffer += chunk
        while "\n\n" in buffer:
            raw, buffer = buffer.split("\n\n", 1)
            event_name = None
            payload = ""
            for line in raw.splitlines():
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    payload += line[5:].strip()
            frames.append({"event": event_name, "data": json.loads(payload)})
    return frames


def test_responses_stream_emits_the_sdk_state_machine():
    """The SDK requires this exact event order — pinned, not "some bytes arrive".

    openai-python 3.x raises `Expected to have received response.created before None`
    when `response.created` is not wrapped in a `response` object, and needs
    `output_item.added` / `content_part.added` before any delta is applied.
    """
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "Hel"}}]},
        {"choices": [{"delta": {"content": "lo"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4}},
    ]
    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_responses(_lines(*chunks), model="m", usage_holder=holder)))

    assert [f["event"] for f in frames if f["event"] != "response.output_text.delta"] == [
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert frames[0]["data"]["response"]["object"] == "response"
    assert frames[0]["data"]["type"] == "response.created"
    deltas = [f for f in frames if f["event"] == "response.output_text.delta"]
    assert "".join(f["data"]["delta"] for f in deltas) == "Hello"
    final = frames[-1]["data"]["response"]
    assert final["output_text"] == "Hello"
    assert final["usage"] == {"input_tokens": 2, "output_tokens": 2, "total_tokens": 4}
    assert final["output"][0]["content"][0]["text"] == "Hello"


def test_responses_stream_sends_reasoning_as_text_deltas():
    import asyncio

    chunks = [{"choices": [{"delta": {"reasoning_content": "PONG"}}]}]
    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_responses(_lines(*chunks), model="m", usage_holder=holder)))

    deltas = [f for f in frames if f["event"] == "response.output_text.delta"]
    assert [f["data"]["delta"] for f in deltas] == ["PONG"]
    assert deltas[0]["data"]["reasoning"] is True
    assert frames[-1]["data"]["response"]["output_text"] == "PONG"


def test_responses_stream_emits_function_call_events_with_output_indices():
    import asyncio

    chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": ""},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '{"city":'}}
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"Paris"}'}}
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    holder: dict = {}

    frames = asyncio.run(
        _collect(proto.chat_stream_to_responses(_lines(*chunks), model="m", usage_holder=holder))
    )

    names = [frame["event"] for frame in frames]
    assert "response.output_text.delta" not in names
    added = [frame for frame in frames if frame["event"] == "response.output_item.added"]
    assert len(added) == 1
    assert added[0]["data"]["output_index"] == 0
    item = added[0]["data"]["item"]
    assert item["type"] == "function_call"
    assert item["call_id"] == "call_1"
    assert item["name"] == "get_weather"
    assert item["status"] == "in_progress"

    deltas = [frame for frame in frames if frame["event"] == "response.function_call_arguments.delta"]
    assert [frame["data"]["output_index"] for frame in deltas] == [0, 0]
    assert "".join(frame["data"]["delta"] for frame in deltas) == '{"city":"Paris"}'

    arg_done = [frame for frame in frames if frame["event"] == "response.function_call_arguments.done"]
    assert len(arg_done) == 1
    assert arg_done[0]["data"]["output_index"] == 0
    assert arg_done[0]["data"]["arguments"] == '{"city":"Paris"}'

    item_done = [frame for frame in frames if frame["event"] == "response.output_item.done"]
    assert len(item_done) == 1
    assert item_done[0]["data"]["item"]["type"] == "function_call"
    assert item_done[0]["data"]["item"]["arguments"] == '{"city":"Paris"}'

    assert frames[-1]["event"] == "response.completed"
    final = frames[-1]["data"]["response"]
    assert [output["type"] for output in final["output"]] == ["function_call"]
    assert final["output"][0]["call_id"] == "call_1"


def test_responses_stream_text_precedes_function_call_and_advances_output_index():
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "checking"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    holder: dict = {}

    frames = asyncio.run(
        _collect(proto.chat_stream_to_responses(_lines(*chunks), model="m", usage_holder=holder))
    )

    added = [frame for frame in frames if frame["event"] == "response.output_item.added"]
    assert [(frame["data"]["output_index"], frame["data"]["item"]["type"]) for frame in added] == [
        (0, "message"),
        (1, "function_call"),
    ]
    assert [frame["data"]["output_index"] for frame in frames if frame["event"] == "response.output_text.delta"] == [0]
    assert [frame["data"]["output_index"] for frame in frames if frame["event"] == "response.function_call_arguments.delta"] == [1]
    assert frames[-1]["event"] == "response.completed"
    final = frames[-1]["data"]["response"]
    assert [output["type"] for output in final["output"]] == ["message", "function_call"]
    assert final["output_text"] == "checking"


def test_responses_stream_reports_a_truncated_answer_as_incomplete():
    """`finish_reason: length` must not look like success on the streaming path.

    The non-streaming shaper already returned `status: incomplete`; the stream used to
    emit `response.completed` for the same answer, so the two disagreed.
    """
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "partial"}}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]},
    ]
    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_responses(_lines(*chunks), model="m", usage_holder=holder)))

    assert frames[-1]["event"] == "response.incomplete"
    assert frames[-1]["data"]["response"]["status"] == "incomplete"
    assert frames[-1]["data"]["response"]["incomplete_details"] == {"reason": "max_output_tokens"}
    assert frames[-1]["data"]["response"]["output"][0]["status"] == "incomplete"


def test_anthropic_stream_emits_the_full_message_lifecycle():
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "Hi"}}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}},
    ]
    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_anthropic(_lines(*chunks), model="m", usage_holder=holder)))

    assert [f["event"] for f in frames] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert frames[2]["data"]["delta"] == {"type": "text_delta", "text": "Hi"}
    assert frames[4]["data"]["delta"]["stop_reason"] == "max_tokens"
    assert frames[4]["data"]["usage"] == {"input_tokens": 1, "output_tokens": 1}


def test_anthropic_stream_reports_usage_sent_after_finish():
    """Upstream sends `usage` **after** the finish chunk (measured on a real model).

    Closing the message on the finish chunk therefore always produced
    `usage: {0, 0}`; the transport has to wait for the stream to end.
    """
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "Hi"}}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
    ]
    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_anthropic(_lines(*chunks), model="m", usage_holder=holder)))

    assert frames[-2]["event"] == "message_delta"
    assert frames[-2]["data"]["delta"]["stop_reason"] == "end_turn"
    assert frames[-2]["data"]["usage"] == {"input_tokens": 7, "output_tokens": 3}


def test_anthropic_stream_emits_tool_use_block_for_tool_calls():
    import asyncio

    chunks = [
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": ""},
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '{"city":"Paris"}'}}
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    holder: dict = {}

    frames = asyncio.run(
        _collect(proto.chat_stream_to_anthropic(_lines(*chunks), model="m", usage_holder=holder))
    )

    names = [frame["event"] for frame in frames]
    assert names == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    start = frames[1]["data"]
    assert start["index"] == 0
    assert start["content_block"] == {
        "type": "tool_use",
        "id": "call_1",
        "name": "get_weather",
        "input": {},
    }
    assert frames[2]["data"]["index"] == 0
    assert frames[2]["data"]["delta"] == {
        "type": "input_json_delta",
        "partial_json": '{"city":"Paris"}',
    }
    assert frames[3]["data"] == {"type": "content_block_stop", "index": 0}
    assert frames[4]["data"]["delta"]["stop_reason"] == "tool_use"


def test_anthropic_stream_text_and_tool_use_get_distinct_block_indices():
    import asyncio

    chunks = [
        {"choices": [{"delta": {"content": "checking"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "get_weather", "arguments": "{}"},
                            }
                        ]
                    }
                }
            ]
        },
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ]
    holder: dict = {}

    frames = asyncio.run(
        _collect(proto.chat_stream_to_anthropic(_lines(*chunks), model="m", usage_holder=holder))
    )

    starts = [frame["data"] for frame in frames if frame["event"] == "content_block_start"]
    assert [(start["index"], start["content_block"]["type"]) for start in starts] == [
        (0, "text"),
        (1, "tool_use"),
    ]
    stops = [frame["data"]["index"] for frame in frames if frame["event"] == "content_block_stop"]
    assert stops == [0, 1]
    deltas = [frame["data"] for frame in frames if frame["event"] == "content_block_delta"]
    assert deltas[0] == {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "checking"}}
    assert deltas[1]["index"] == 1
    assert deltas[1]["delta"] == {"type": "input_json_delta", "partial_json": "{}"}
    assert frames[-2]["data"]["delta"]["stop_reason"] == "tool_use"


def test_anthropic_stream_is_well_formed_when_upstream_is_empty():
    """An empty answer must still be a complete message, not a bare `message_stop`."""
    import asyncio

    holder: dict = {}

    frames = asyncio.run(_collect(proto.chat_stream_to_anthropic(_lines(), model="m", usage_holder=holder)))

    names = [f["event"] for f in frames]
    assert names[0] == "message_start"
    assert "content_block_start" in names
    assert names[-2:] == ["message_delta", "message_stop"]
