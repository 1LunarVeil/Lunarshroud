"""Agent/chat context hard-budget and dead-instance regression tests.

These pin the two boundaries that turned the Bonsai OOM crash into a confusing
"temporarily unavailable, retrying" loop:

* the prompt is fitted against the **live** ``/props`` context and tool
  declarations, and can never be sent over budget ("sending as-is" is gone);
* a dead llama-server fails fast with its exit code / CUDA OOM cause instead of
  being retried as if it were a transient network hiccup.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from core import agent_turn, chat_context, chat_proxy  # noqa: E402


def run(coro):
    return asyncio.run(coro)


class Inst:
    def __init__(self, ctx_size=0, host="127.0.0.1", port=1):
        self.params = {"ctx_size": ctx_size}
        self.host = host
        self.port = port
        self.argv = []


def _patch_config(monkeypatch, **overrides):
    cfg = {
        "context_max_messages": 0,
        "context_truncate_percent": 0,
        "context_compress_model": "",
        "context_compress_threshold": 80,
        **overrides,
    }
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    return cfg


def _fake_counter(chars_per_token=4):
    async def count(client, base, inst, text):
        return max(1, len(text) // chars_per_token) if text else 0

    return count


def _measure_sync(messages, chars_per_token=4):
    text = "\n".join(chat_context._message_text(message) for message in messages)
    counted = max(1, len(text) // chars_per_token) if text else 0
    return chat_context._measure_rows(messages, counted)


def test_context_size_prefers_live_props_over_launcher_param():
    """``--fit`` can shrink the real window; params keep what the user asked for."""

    class GoodClient:
        async def get(self, url, headers=None, timeout=None):  # noqa: ARG002
            assert url.endswith("/props")
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"default_generation_settings": {"n_ctx": 7936}},
            )

    class BadClient:
        async def get(self, url, headers=None, timeout=None):  # noqa: ARG002
            raise RuntimeError("connection refused")

    inst = Inst(ctx_size=32768)
    assert run(
        chat_proxy.read_instance_context_size(GoodClient(), "http://127.0.0.1:1", inst, fallback=32768)
    ) == 7936
    assert run(
        chat_proxy.read_instance_context_size(BadClient(), "http://127.0.0.1:1", inst, fallback=32768)
    ) == 32768


def test_fit_uses_the_live_window_not_the_larger_param(monkeypatch):
    _patch_config(monkeypatch)
    monkeypatch.setattr(chat_proxy, "count_chat_tokens", _fake_counter())
    async def live(client, base, inst, *, fallback=0):  # noqa: ARG001
        return 4096
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", live)

    inst = Inst(ctx_size=32768)
    messages = [{"role": "user", "content": "x" * 4000} for _ in range(10)]
    payload = {"messages": list(messages)}
    dropped = run(chat_proxy.fit_payload_to_context(inst, payload))
    assert dropped > 0, "a 4096 live window must trim a 10k-token history even if params say 32768"
    budget = chat_context.token_budget(4096, payload)
    assert _measure_sync(payload["messages"]) <= budget


def test_tool_declarations_are_counted_against_the_context_budget(monkeypatch):
    _patch_config(monkeypatch)
    monkeypatch.setattr(chat_proxy, "count_chat_tokens", _fake_counter())

    async def live(client, base, inst, *, fallback=0):  # noqa: ARG001
        return 4096
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", live)

    inst = Inst(ctx_size=4096)
    messages = [{"role": "user", "content": "x" * 400} for _ in range(20)]
    plain = {"messages": list(messages)}
    assert run(chat_proxy.fit_payload_to_context(inst, plain)) == 0

    tools = [{"type": "function", "function": {"name": "web_fetch", "description": "d" * 4000}}]
    with_tools = {"messages": list(messages), "tools": tools}
    dropped = run(chat_proxy.fit_payload_to_context(inst, with_tools))
    assert dropped > 0, "tool declarations occupy the same window and must shrink the message budget"


def test_a_huge_last_tool_result_is_truncated_instead_of_sent_or_rejected(monkeypatch):
    _patch_config(monkeypatch)
    monkeypatch.setattr(chat_proxy, "count_chat_tokens", _fake_counter())

    async def live(client, base, inst, *, fallback=0):  # noqa: ARG001
        return 4096
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", live)

    inst = Inst(ctx_size=4096)
    payload = {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "fetch this page"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "web_fetch", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "A" * 20000},
        ]
    }
    run(chat_proxy.fit_payload_to_context(inst, payload))
    tool_rows = [m for m in payload["messages"] if m.get("role") == "tool"]
    assert len(tool_rows) == 1
    assert tool_rows[0]["tool_call_id"] == "call_1"
    assert len(tool_rows[0]["content"]) < 20000
    assert "truncated" in tool_rows[0]["content"]
    # The assistant tool_call and its result stay paired.
    call_ids = {c["id"] for m in payload["messages"] if m.get("role") == "assistant"
                for c in (m.get("tool_calls") or [])}
    assert "call_1" in call_ids
    budget = chat_context.token_budget(4096, payload)
    assert _measure_sync(payload["messages"]) <= budget


def test_an_unfittable_prompt_raises_a_readable_400_instead_of_overflowing(monkeypatch):
    _patch_config(monkeypatch)
    monkeypatch.setattr(chat_proxy, "count_chat_tokens", _fake_counter())

    async def live(client, base, inst, *, fallback=0):  # noqa: ARG001
        return 4096
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", live)

    inst = Inst(ctx_size=4096)
    # Three messages: >2, so the old len(kept) <= 2 guard would let it through.
    payload = {
        "messages": [
            {"role": "system", "content": "S" * 20000},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "small"},
        ]
    }
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.fit_payload_to_context(inst, payload))
    assert excinfo.value.status_code == 400
    assert "context window" in str(excinfo.value.detail)


def test_fit_failure_is_not_swallowed_and_never_sends_as_is(monkeypatch):
    from core import chat_collect

    async def boom(inst, payload):  # noqa: ARG001
        raise HTTPException(400, "this prompt alone needs about 999 tokens but the context window is 512")

    async def must_not_send(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("collect_reply was called after fit failed")

    monkeypatch.setattr(chat_proxy, "fit_payload_to_context", boom)
    monkeypatch.setattr(chat_collect, "collect_reply", must_not_send)

    with pytest.raises(agent_turn.TurnError) as excinfo:
        run(agent_turn._collect_within_context(Inst(ctx_size=512), {"messages": []}))
    assert "could not be fitted" in str(excinfo.value)
    assert "context window" in str(excinfo.value)


def _dead_instance(*, status="failed", exit_code=3221226505, log="CUDA error: out of memory"):
    logs = [SimpleNamespace(source="stdout", line=log)] if log else []
    return SimpleNamespace(
        status=status,
        exit_code=exit_code,
        error_message="process exited unexpectedly",
        logs=logs,
        process=SimpleNamespace(poll=lambda: exit_code),
    )


def test_dead_instance_fails_fast_without_retry(monkeypatch):
    calls = []
    retries = []

    def request_reply(*args, **kwargs):  # noqa: ARG001
        calls.append(1)
        raise AssertionError("a dead instance must not be asked for a reply")

    monkeypatch.setattr(agent_turn, "request_reply", request_reply)
    with pytest.raises(agent_turn.InstanceDeadError) as excinfo:
        agent_turn.request_reply_with_retry(
            "iid", [], {}, instance=_dead_instance(), on_retry=lambda *a: retries.append(a)
        )
    message = str(excinfo.value)
    assert "out of GPU memory" in message
    assert "ctx_size" in message and "GPU layers" in message
    assert "saved" in message
    assert calls == []
    assert retries == []


def test_instance_that_dies_mid_request_is_not_retried(monkeypatch):
    instance = SimpleNamespace(
        status="running",
        exit_code=None,
        error_message="",
        logs=[SimpleNamespace(source="stdout", line="CUDA error: out of memory")],
        process=SimpleNamespace(poll=lambda: None),
    )
    calls = []
    retries = []

    def request_reply(*args, **kwargs):  # noqa: ARG001
        calls.append(1)
        instance.status = "failed"
        instance.exit_code = 3221226505
        instance.process = SimpleNamespace(poll=lambda: 3221226505)
        raise HTTPException(502, "llama-server returned 500")

    monkeypatch.setattr(agent_turn, "request_reply", request_reply)
    monkeypatch.setattr(agent_turn.time, "sleep", lambda seconds: None)
    with pytest.raises(agent_turn.InstanceDeadError) as excinfo:
        agent_turn.request_reply_with_retry(
            "iid", [], {}, instance=instance, on_retry=lambda *a: retries.append(a)
        )
    assert "out of GPU memory" in str(excinfo.value)
    assert calls == [1]
    assert retries == []


def test_starting_instance_still_retries_transient_failures(monkeypatch):
    instance = SimpleNamespace(
        status="starting",
        exit_code=None,
        error_message="",
        logs=[],
        process=SimpleNamespace(poll=lambda: None),
    )
    calls = []
    retries = []

    def request_reply(*args, **kwargs):  # noqa: ARG001
        calls.append(1)
        if len(calls) < 3:
            raise HTTPException(503, "still loading")
        return {"content": "ok", "tool_calls": []}

    monkeypatch.setattr(agent_turn, "request_reply", request_reply)
    monkeypatch.setattr(agent_turn.time, "sleep", lambda seconds: None)
    reply = agent_turn.request_reply_with_retry(
        "iid", [], {}, instance=instance, on_retry=lambda *a: retries.append(a)
    )
    assert reply["content"] == "ok"
    assert len(calls) == 3
    assert len(retries) == 2
