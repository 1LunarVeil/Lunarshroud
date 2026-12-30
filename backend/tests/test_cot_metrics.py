"""Native llama-server speed telemetry must survive the whole stats path.

Measured against the local main build b13127 and prism fork b12232: the final
SSE chunk (after ``finish_reason``) carries ``usage`` and a top-level ``timings``
object. These tests pin the collection, the mapping into message stats, the
tool-call budget fallback, and the gateway's non-streaming aggregation.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import agent_history, agent_progress, agent_transcript, agent_turn, chat_collect  # noqa: E402

NATIVE_TIMINGS = {
    "cache_n": 0,
    "prompt_n": 30,
    "prompt_ms": 4656.588,
    "prompt_per_token_ms": 155.2196,
    "prompt_per_second": 6.442485356230786,
    "predicted_n": 23,
    "predicted_ms": 167.981,
    "predicted_per_token_ms": 7.6355,
    "predicted_per_second": 130.96719271822408,
}
NATIVE_USAGE = {
    "completion_tokens": 23,
    "prompt_tokens": 30,
    "total_tokens": 53,
    "prompt_tokens_details": {"cached_tokens": 0},
}


class FakeResponse:
    status_code = 200

    def __init__(self, lines):
        self._lines = lines

    async def aread(self):
        return b""

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aclose(self):
        pass


class FakeClient:
    async def aclose(self):
        pass


def test_collect_reply_keeps_native_timings_on_the_usage_chunk(monkeypatch):
    final_chunk = {
        "choices": [],
        "usage": NATIVE_USAGE,
        "timings": NATIVE_TIMINGS,
    }
    lines = [
        'data: {"choices":[{"delta":{"reasoning_content":"想"}}]}',
        'data: {"choices":[{"delta":{"content":"答"},"finish_reason":"stop"}]}',
        "data: " + json.dumps(final_chunk, ensure_ascii=False),
        "data: [DONE]",
    ]

    async def fake_open(inst, body):
        return FakeClient(), FakeResponse(lines)

    monkeypatch.setattr(chat_collect.chat_proxy, "open_chat_upstream", fake_open)
    reply = asyncio.run(chat_collect.collect_reply(object(), {"messages": []}))

    assert reply["content"] == "答"
    assert reply["reasoning"] == "想"
    assert reply["timings"]["predicted_n"] == 23
    usage = reply["usage"]
    assert usage["prompt_tokens"] == 30
    assert usage["predicted_per_second"] == NATIVE_TIMINGS["predicted_per_second"]
    assert usage["prompt_per_second"] == NATIVE_TIMINGS["prompt_per_second"]
    assert usage["prompt_n"] == 30 and usage["predicted_n"] == 23
    assert usage["prompt_tokens_details"] == {"cached_tokens": 0}


def test_collect_reply_ignores_non_numeric_timings(monkeypatch):
    lines = [
        'data: {"choices":[],"usage":{"prompt_tokens":5},"timings":{"prompt_per_second":"fast","predicted_n":true,"predicted_per_second":42.5}}',
        "data: [DONE]",
    ]

    async def fake_open(inst, body):
        return FakeClient(), FakeResponse(lines)

    monkeypatch.setattr(chat_collect.chat_proxy, "open_chat_upstream", fake_open)
    reply = asyncio.run(chat_collect.collect_reply(object(), {"messages": []}))

    usage = reply["usage"]
    assert "prompt_per_second" not in usage
    assert "predicted_n" not in usage
    assert usage["predicted_per_second"] == 42.5


def test_request_reply_forwards_timings_and_flattens_them_into_usage(monkeypatch):
    from core import chat_proxy

    monkeypatch.setattr(chat_proxy, "normalize_chat_payload", lambda body: body)

    async def fake_collect(instance, validated, on_delta=None):
        return {
            "content": "x",
            "reasoning": "",
            "tool_calls": [],
            "usage": dict(NATIVE_USAGE),
            "timings": dict(NATIVE_TIMINGS),
            "finish_reason": "stop",
        }

    monkeypatch.setattr(agent_turn, "_collect_within_context", fake_collect)
    out = agent_turn.request_reply(
        "ignored",
        [agent_transcript.user_turn("hi")],
        {},
        instance=object(),
    )

    assert out["usage"]["prompt_per_second"] == NATIVE_TIMINGS["prompt_per_second"]
    assert out["usage"]["predicted_per_second"] == NATIVE_TIMINGS["predicted_per_second"]
    assert out["usage"]["prompt_ms"] == pytest.approx(NATIVE_TIMINGS["prompt_ms"])
    assert out["timings"]["predicted_n"] == 23


def test_assistant_turn_stats_keeps_speed_fields_including_budget_fallback():
    usage = {
        **NATIVE_USAGE,
        "prompt_per_second": NATIVE_TIMINGS["prompt_per_second"],
        "predicted_per_second": NATIVE_TIMINGS["predicted_per_second"],
        "prompt_n": NATIVE_TIMINGS["prompt_n"],
        "predicted_n": NATIVE_TIMINGS["predicted_n"],
    }
    plain = agent_history.assistant_turn_stats(usage, [])
    assert plain is not None
    assert plain["predicted_per_second"] == usage["predicted_per_second"]
    assert plain["prompt_per_second"] == usage["prompt_per_second"]

    huge = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "write_file", "arguments": json.dumps({"content": "x" * 30000})},
        }
    ]
    squeezed = agent_history.assistant_turn_stats(usage, huge)
    assert squeezed is not None
    assert len(json.dumps(squeezed, ensure_ascii=False).encode("utf-8")) <= 16 * 1024
    assert squeezed["predicted_per_second"] == usage["predicted_per_second"]
    assert squeezed["prompt_per_second"] == usage["prompt_per_second"]
    assert "tool_calls" in squeezed


def test_merge_context_stats_preserves_native_speed_on_answer_and_partial_rows():
    class State:
        context_meta = {"sources": [{"index": 1, "title": "t"}], "knowledge_notes": ["note"]}

    progress = agent_progress.RunProgress(State())
    reply = {
        "usage": {
            **NATIVE_USAGE,
            "prompt_per_second": NATIVE_TIMINGS["prompt_per_second"],
            "predicted_per_second": NATIVE_TIMINGS["predicted_per_second"],
        },
        "timings": dict(NATIVE_TIMINGS),
        "dropped_turns": 2,
    }
    stats: dict = {"total_tokens": 53}
    progress._merge_context_stats(stats, reply, final=True)
    assert stats["prompt_per_second"] == NATIVE_TIMINGS["prompt_per_second"]
    assert stats["predicted_per_second"] == NATIVE_TIMINGS["predicted_per_second"]
    assert stats["prompt_n"] == 30 and stats["predicted_n"] == 23
    assert stats["dropped_turns"] == 2
    assert stats["sources"][0]["title"] == "t"

    partial: dict = {"stopped": True, "partial": True}
    progress._merge_context_stats(partial, reply, final=True)
    assert partial["stopped"] is True
    assert partial["predicted_per_second"] == NATIVE_TIMINGS["predicted_per_second"]
    assert partial["prompt_per_second"] == NATIVE_TIMINGS["prompt_per_second"]


def test_gateway_non_streaming_aggregation_keeps_timings():
    from api import gateway

    lines = [
        'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}',
        "data: " + json.dumps(
            {"choices": [], "usage": NATIVE_USAGE, "timings": NATIVE_TIMINGS},
            ensure_ascii=False,
        ),
        "data: [DONE]",
    ]
    upstream = FakeResponse(lines)
    body = asyncio.run(gateway._aggregate(FakeClient(), upstream, 1000.0, "ling"))
    assert body["choices"][0]["message"]["content"] == "hi"
    assert body["usage"]["total_tokens"] == 53
    assert body["timings"]["predicted_per_second"] == NATIVE_TIMINGS["predicted_per_second"]
