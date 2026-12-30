"""Regression tests for third-party audit defects in context fitting/proxying.

Covers P1-01/P1-02 (latest user protection, tool_call arguments counted),
G7 (upstream 4xx passthrough), G8 (non-positive budget rejection),
G9 (all tool results truncated, list text blocks), G10 (send-time caps after
fitting), P3 (malformed /tokenize, non-finite max_tokens) and P2-G6/P2-7
(fitted context size / API key and on-demand residency hold on the chat route).
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from core import agent_turn, chat_collect, chat_context, chat_proxy  # noqa: E402


def run(coro):
    return asyncio.run(coro)


async def fake_count_text(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def patch_config(monkeypatch, **overrides):
    cfg = {
        "context_max_messages": 0,
        "context_truncate_percent": 0,
        "context_compress_model": "",
        "context_compress_threshold": 80,
        **overrides,
    }
    monkeypatch.setattr(config, "get_config", lambda: cfg)
    return cfg


def patch_fit_transport(monkeypatch, context_size=4096):
    async def count_chat_tokens(client, base, inst, text):  # noqa: ARG001
        return await fake_count_text(text)

    async def live(client, base, inst, *, fallback=0):  # noqa: ARG001
        return context_size

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", count_chat_tokens)
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", live)


def make_inst(**overrides):
    attrs = {
        "params": {"ctx_size": 4096},
        "host": "127.0.0.1",
        "port": 1,
        "argv": [],
    }
    attrs.update(overrides)
    return SimpleNamespace(**attrs)


def assistant_tool_call(call_id: str, name: str, arguments: str) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


# ---------------------------------------------------------------------------
# P1-01: latest user question and its atomic suffix always survive
# ---------------------------------------------------------------------------


def test_latest_user_survives_when_the_tail_is_a_tool_round():
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "the actual question"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [assistant_tool_call("c1", "read_file", "{}")],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 2000},
    ]
    kept, dropped, total = run(
        chat_context.fit_messages_to_context(messages, 60, fake_count_text)
    )
    assert dropped == 0
    assert any(m.get("role") == "user" and m["content"] == "the actual question" for m in kept)
    assert kept[0]["role"] == "system"
    assert total > 60  # caller sees the overflow and truncates tools / raises 400
    roles = [m["role"] for m in kept]
    assert roles == ["system", "user", "assistant", "tool"]


def test_proportional_trim_never_drops_latest_user_behind_trailing_assistant():
    messages = [
        {"role": "user", "content": "OLD_BIG " + "x" * 4000},
        {"role": "user", "content": "LATEST_SMALL_QUESTION"},
        {"role": "assistant", "content": "Okay:"},
    ]
    kept, dropped, total = run(
        chat_context.fit_messages_to_context(messages, 200, fake_count_text)
    )
    assert dropped == 1
    assert kept == messages[1:]
    assert kept[0]["content"] == "LATEST_SMALL_QUESTION"
    assert total <= 200


def test_an_extremely_short_user_message_is_still_kept():
    messages = [
        {"role": "user", "content": "?"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [assistant_tool_call("c1", "f", "{}")],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "y" * 8000},
    ]
    kept, dropped, _ = run(
        chat_context.fit_messages_to_context(messages, 1, fake_count_text)
    )
    assert dropped == 0
    assert kept[0] == {"role": "user", "content": "?"}
    assert all(m.get("content") != "y" * 8000 for m in kept if m.get("role") != "tool")


def test_fit_payload_keeps_user_and_truncates_tool_instead_of_dropping_question(monkeypatch):
    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    inst = make_inst()
    payload = {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "fetch this page"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [assistant_tool_call("c1", "web_fetch", "{}")],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "A" * 20000},
        ]
    }
    run(chat_proxy.fit_payload_to_context(inst, payload))
    roles = [m["role"] for m in payload["messages"]]
    assert roles == ["system", "user", "assistant", "tool"]
    tool = next(m for m in payload["messages"] if m["role"] == "tool")
    assert tool["tool_call_id"] == "c1"
    assert len(tool["content"]) < 20000
    assert "truncated" in tool["content"]


# ---------------------------------------------------------------------------
# P1-02: tool_calls arguments are part of the measurement
# ---------------------------------------------------------------------------


def test_message_text_includes_tool_call_name_and_arguments():
    arguments = json.dumps({"path": "src/module.py", "content": "X" * 6000})
    message = {
        "role": "assistant",
        "content": "",
        "tool_calls": [assistant_tool_call("c1", "write_file", arguments)],
    }
    text = chat_context._message_text(message)
    assert "write_file" in text
    assert "src/module.py" in text
    assert "X" * 100 in text
    # 6k chars of arguments must dominate the 25-token blind spot of the old code.
    assert run(chat_context.measure_messages([message], fake_count_text)) > 1000


def test_fit_drops_old_history_using_tool_call_arguments_measurement():
    arguments = json.dumps({"path": "a.py", "content": "Z" * 6000})
    old_tool_round = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [assistant_tool_call("old_call", "write_file", arguments)],
        },
        {"role": "tool", "tool_call_id": "old_call", "content": "saved"},
    ]
    latest_user = {"role": "user", "content": "continue"}
    messages = [
        {"role": "user", "content": "old question"},
        *old_tool_round,
        latest_user,
    ]
    kept, dropped, total = run(
        chat_context.fit_messages_to_context(messages, 50, fake_count_text)
    )
    assert dropped >= 1
    assert kept == [latest_user]
    assert total <= 50
    assert not any(m.get("tool_calls") for m in kept)


# ---------------------------------------------------------------------------
# G8: non-positive token budget must measure and reject, never silently pass
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("content", ["x" * 1860, "hi"])
def test_fit_payload_non_positive_budget_rejects_with_readable_400(monkeypatch, content):
    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=256)
    calls: list[str] = []

    async def counting(client, base, inst, text):  # noqa: ARG001
        calls.append(text)
        return await fake_count_text(text)

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", counting)
    payload = {
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 1000,
    }
    assert chat_context.token_budget(256, payload) == 0
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert excinfo.value.status_code == 400
    detail = str(excinfo.value.detail)
    assert "context window" in detail
    assert "tokens" in detail
    assert calls, "the prompt must actually be measured before rejecting"


def test_fit_messages_zero_budget_still_measures_instead_of_reporting_zero():
    messages = [{"role": "user", "content": "x" * 10_000}]
    kept, dropped, total = run(
        chat_context.fit_messages_to_context(messages, 0, fake_count_text)
    )
    assert kept == messages
    assert dropped == 0
    assert total > 0


# ---------------------------------------------------------------------------
# G9: truncate all tool results (not just 8) and support list text blocks
# ---------------------------------------------------------------------------


def test_truncate_tool_results_handles_twelve_parallel_results():
    tool_calls = [
        assistant_tool_call(f"call_{i}", "read_file", json.dumps({"path": f"f{i}.log"}))
        for i in range(12)
    ]
    messages = [
        {"role": "assistant", "content": "", "tool_calls": tool_calls},
        *[
            {"role": "tool", "tool_call_id": f"call_{i}", "content": "A" * 40_000}
            for i in range(12)
        ],
    ]
    budget = 1000
    kept, total = run(
        chat_context.truncate_tool_results_to_budget(messages, budget, fake_count_text)
    )
    assert total <= budget
    tool_rows = [m for m in kept if m.get("role") == "tool"]
    assert len(tool_rows) == 12
    assert all(len(m["content"]) < 40_000 for m in tool_rows)
    assert all("truncated" in m["content"] for m in tool_rows)
    assert [m["tool_call_id"] for m in tool_rows] == [f"call_{i}" for i in range(12)]
    assert kept[0]["tool_calls"] == tool_calls


@pytest.mark.parametrize("as_list", [False, True])
def test_truncate_tool_results_supports_list_text_blocks(as_list):
    long_text = "B" * 12_000
    content = [{"type": "text", "text": long_text}] if as_list else long_text
    messages = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [assistant_tool_call("c1", "read_file", "{}")],
        },
        {"role": "tool", "tool_call_id": "c1", "content": content},
    ]
    budget = 500
    kept, total = run(
        chat_context.truncate_tool_results_to_budget(messages, budget, fake_count_text)
    )
    assert total <= budget
    tool = next(m for m in kept if m.get("role") == "tool")
    assert tool["tool_call_id"] == "c1"
    if as_list:
        assert isinstance(tool["content"], list)
        assert tool["content"][0]["type"] == "text"
        truncated = tool["content"][0]["text"]
    else:
        assert isinstance(tool["content"], str)
        truncated = tool["content"]
    assert len(truncated) < len(long_text)
    assert "truncated" in truncated


# ---------------------------------------------------------------------------
# G10: send-time caps run after fitting; trimmable history is not rejected early
# ---------------------------------------------------------------------------


def test_normalize_defers_total_char_wall_so_fit_can_trim_477_messages(monkeypatch):
    messages = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"{i} " + "q" * 4198}
        for i in range(477)
    ]
    assert sum(len(m["content"]) for m in messages) > chat_proxy.CHAT_MAX_TOTAL_CHARS
    payload = chat_proxy.normalize_chat_payload({"messages": messages})
    assert len(payload["messages"]) == 477

    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    dropped = run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert dropped > 0
    assert len(payload["messages"]) < 477
    assert payload["messages"][-1]["content"] == messages[-1]["content"]
    total = run(chat_context.measure_messages(payload["messages"], fake_count_text))
    assert total <= chat_context.token_budget(4096, payload)


def test_agent_250k_tool_output_is_truncated_after_fit_not_rejected_first(monkeypatch):
    body = {
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "read the big log"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [assistant_tool_call("c1", "read_file", "{}")],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "L" * 250_000},
        ]
    }
    payload = chat_proxy.normalize_chat_payload(body)  # must not 400 pre-fit
    assert len(payload["messages"][3]["content"]) == 250_000

    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert [m["role"] for m in payload["messages"]] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    tool = payload["messages"][3]
    assert tool["tool_call_id"] == "c1"
    assert len(tool["content"]) < 250_000
    assert "truncated" in tool["content"]
    total = run(chat_context.measure_messages(payload["messages"], fake_count_text))
    assert total <= chat_context.token_budget(4096, payload)


def test_250k_tool_output_is_capped_even_when_the_context_window_is_large(monkeypatch):
    body = {
        "messages": [
            {"role": "user", "content": "read the big log"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [assistant_tool_call("c1", "read_file", "{}")],
            },
            {"role": "tool", "tool_call_id": "c1", "content": "L" * 250_000},
        ]
    }
    payload = chat_proxy.normalize_chat_payload(body)
    assert len(payload["messages"][2]["content"]) == 250_000
    patch_config(monkeypatch)
    # A window large enough that the token budget alone would not trim it.
    patch_fit_transport(monkeypatch, context_size=200_000)
    run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    tool = payload["messages"][2]
    assert tool["tool_call_id"] == "c1"
    assert len(tool["content"]) <= chat_proxy.CHAT_MAX_MESSAGE_CHARS
    assert "truncated" in tool["content"]


def test_agent_sixty_40k_tool_results_fit_after_normalize(monkeypatch):
    messages: list[dict] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "work"},
    ]
    for round_index in range(10):
        calls = [
            assistant_tool_call(
                f"r{round_index}_c{i}", "read_file", json.dumps({"path": f"f{i}"})
            )
            for i in range(6)
        ]
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        messages.extend(
            {
                "role": "tool",
                "tool_call_id": f"r{round_index}_c{i}",
                "content": "T" * 40_000,
            }
            for i in range(6)
        )
    messages.append({"role": "user", "content": "summarize"})
    assert sum(len(m.get("content") or "") for m in messages) > 2_000_000

    payload = chat_proxy.normalize_chat_payload({"messages": messages})
    assert len(payload["messages"]) == 73
    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert payload["messages"][-1] == {"role": "user", "content": "summarize"}
    assert len(payload["messages"]) <= chat_proxy.CHAT_MAX_MESSAGES
    chars = sum(len(m.get("content") or "") for m in payload["messages"])
    assert chars <= chat_proxy.CHAT_MAX_TOTAL_CHARS
    total = run(chat_context.measure_messages(payload["messages"], fake_count_text))
    assert total <= chat_context.token_budget(4096, payload)


@pytest.mark.parametrize("role", ["user", "system"])
def test_oversized_user_or_system_content_is_still_rejected_at_normalize(role):
    body = {"messages": [{"role": role, "content": "x" * 200_001}]}
    with pytest.raises(HTTPException) as excinfo:
        chat_proxy.normalize_chat_payload(body)
    assert excinfo.value.status_code == 400
    assert "message content is too long" in str(excinfo.value.detail)


def test_send_time_caps_still_reject_after_fit(monkeypatch):
    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    payload = {
        "messages": [{"role": "user", "content": "x"} for _ in range(501)]
    }
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert excinfo.value.status_code == 400
    assert "too many messages" in str(excinfo.value.detail)


def test_open_chat_upstream_enforces_caps_even_when_fit_was_skipped():
    inst = make_inst(params={})
    with pytest.raises(HTTPException) as excinfo:
        run(
            chat_proxy.open_chat_upstream(
                inst,
                {"messages": [{"role": "user", "content": "x" * 200_001}]},
            )
        )
    assert excinfo.value.status_code == 400
    assert "message content is too long" in str(excinfo.value.detail)

    many = [{"role": "user", "content": "x" * 30_000} for _ in range(100)]
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.open_chat_upstream(inst, {"messages": many}))
    assert excinfo.value.status_code == 400
    assert "conversation is too long" in str(excinfo.value.detail)


# ---------------------------------------------------------------------------
# G7: upstream deterministic 4xx is preserved (and not blindly retried)
# ---------------------------------------------------------------------------


class _FakeClient:
    async def aclose(self):
        pass


class _FakeResponse:
    def __init__(self, status_code=200, body=b"", chunks=()):
        self.status_code = status_code
        self._body = body
        self._chunks = list(chunks)
        self.closed = False

    async def aread(self):
        return self._body

    async def aiter_lines(self):
        for chunk in self._chunks:
            yield chunk

    async def aiter_raw(self):
        for chunk in self._chunks:
            yield chunk.encode("utf-8") if isinstance(chunk, str) else chunk

    async def aclose(self):
        self.closed = True


def test_collect_reply_preserves_upstream_400_context_overflow(monkeypatch):
    body = (
        b'{"error":{"code":400,"message":"request (36278 tokens) exceeds the '
        b'available context size (4096 tokens)","type":"exceed_context_size_error"}}'
    )

    async def fake_open(inst, payload):  # noqa: ARG001
        return _FakeClient(), _FakeResponse(status_code=400, body=body)

    monkeypatch.setattr(chat_collect.chat_proxy, "open_chat_upstream", fake_open)
    with pytest.raises(HTTPException) as excinfo:
        run(chat_collect.collect_reply(object(), {"messages": []}))
    assert excinfo.value.status_code == 400
    detail = str(excinfo.value.detail)
    assert "context window" in detail
    assert "exceed_context_size_error" in detail
    assert agent_turn._is_retryable(excinfo.value) is False


def test_collect_reply_keeps_upstream_5xx_as_502(monkeypatch):
    async def fake_open(inst, payload):  # noqa: ARG001
        return _FakeClient(), _FakeResponse(status_code=500, body=b"boom")

    monkeypatch.setattr(chat_collect.chat_proxy, "open_chat_upstream", fake_open)
    with pytest.raises(HTTPException) as excinfo:
        run(chat_collect.collect_reply(object(), {"messages": []}))
    assert excinfo.value.status_code == 502
    assert "boom" in str(excinfo.value.detail)


def test_agent_retry_wrapper_does_not_retry_a_deterministic_400(monkeypatch):
    calls = []
    sleeps = []

    async def fake_open(inst, payload):  # noqa: ARG001
        return _FakeClient(), _FakeResponse(
            status_code=400,
            body=b'{"error":{"type":"exceed_context_size_error","message":"too long"}}',
        )

    monkeypatch.setattr(chat_collect.chat_proxy, "open_chat_upstream", fake_open)

    def request_reply(*args, **kwargs):  # noqa: ARG001
        calls.append(1)
        try:
            run(chat_collect.collect_reply(object(), {"messages": []}))
        except HTTPException as error:
            raise agent_turn.TurnError("model request failed: " + str(error)) from error
        raise AssertionError("the 400 upstream response should have raised")

    monkeypatch.setattr(agent_turn, "request_reply", request_reply)
    monkeypatch.setattr(agent_turn.time, "sleep", lambda seconds: sleeps.append(seconds))
    instance = SimpleNamespace(status="running", process=None)
    with pytest.raises(agent_turn.TurnError):
        agent_turn.request_reply_with_retry("iid", [], {}, instance=instance)
    assert len(calls) == 1
    assert sleeps == []


def _minimal_chat_client(monkeypatch, *, upstream, fit=None):
    import main
    from api import chat as chat_api
    from core.process_manager import InstanceStatus

    class FakeInstance:
        id = "inst"
        host = "127.0.0.1"
        port = 1
        status = InstanceStatus.RUNNING
        params: dict = {}

    class FakePM:
        def get_instance(self, instance_id):
            return FakeInstance() if instance_id == "inst" else None

    async def fake_open(inst, payload):  # noqa: ARG001
        return _FakeClient(), upstream

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def no_knowledge(payload, body):  # noqa: ARG001
        return {}

    async def no_memory(payload, body):  # noqa: ARG001
        return False

    async def no_skill(payload, body, messages):  # noqa: ARG001
        return None

    monkeypatch.setattr(chat_api.developer_log, "capture_request", lambda **kwargs: None)
    monkeypatch.setattr(chat_api, "_inject_knowledge_context", no_knowledge)
    monkeypatch.setattr(chat_api, "_inject_memory_context", no_memory)
    monkeypatch.setattr(chat_api, "_inject_skill_context", no_skill)
    monkeypatch.setattr(chat_api, "_inject_global_system_prompt", lambda payload: False)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    monkeypatch.setattr(main, "_normalize_chat_payload", chat_proxy.normalize_chat_payload)
    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fit or fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    app = FastAPI()
    app.include_router(chat_api.router)
    return TestClient(app)


def test_chat_route_preserves_upstream_400_instead_of_502(monkeypatch):
    upstream = _FakeResponse(
        status_code=400,
        body=b'{"error":{"type":"exceed_context_size_error","message":"too long"}}',
    )
    client = _minimal_chat_client(monkeypatch, upstream=upstream)
    response = client.post(
        "/api/instances/inst/chat/completions",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "context window" in detail
    assert "exceed_context_size_error" in detail


# ---------------------------------------------------------------------------
# P2-7: chat route holds the residency lease for the whole streamed request
# ---------------------------------------------------------------------------


def test_chat_route_holds_residency_lease_during_stream_and_releases(monkeypatch):
    from core import model_residency

    starts: list[str] = []
    ends: list[str] = []
    monkeypatch.setattr(model_residency, "touch", lambda instance_id: None)
    monkeypatch.setattr(model_residency, "begin_use", lambda instance_id: starts.append(instance_id))
    monkeypatch.setattr(model_residency, "end_use", lambda instance_id: ends.append(instance_id))
    upstream = _FakeResponse(
        status_code=200,
        chunks=[
            'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n',
            "data: [DONE]\n\n",
        ],
    )
    client = _minimal_chat_client(monkeypatch, upstream=upstream)
    response = client.post(
        "/api/instances/inst/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert "hi" in response.text
    assert starts == ["inst"]
    assert ends == ["inst"]
    assert upstream.closed is True


def test_chat_route_releases_residency_lease_on_fit_error(monkeypatch):
    from core import model_residency

    starts: list[str] = []
    ends: list[str] = []
    monkeypatch.setattr(model_residency, "touch", lambda instance_id: None)
    monkeypatch.setattr(model_residency, "begin_use", lambda instance_id: starts.append(instance_id))
    monkeypatch.setattr(model_residency, "end_use", lambda instance_id: ends.append(instance_id))

    async def failing_fit(inst, payload):  # noqa: ARG001
        raise HTTPException(400, "does not fit")

    client = _minimal_chat_client(
        monkeypatch, upstream=_FakeResponse(status_code=200), fit=failing_fit
    )
    response = client.post(
        "/api/instances/inst/chat/completions",
        json={"messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 400
    assert starts == ["inst"]
    assert ends == ["inst"]


# ---------------------------------------------------------------------------
# P3: malformed /tokenize responses, non-finite max_tokens, max_tokens clamp
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        ("bad_json", None),
        ("json", ["not", "an", "object"]),
        ("json", {"tokens": "not-a-list"}),
    ],
)
def test_count_chat_tokens_malformed_200_responses_are_readable_502(response):
    mode, payload = response

    class Response:
        status_code = 200

        def json(self):
            if mode == "bad_json":
                raise ValueError("Expecting value: line 1 column 1")
            return payload

    class Client:
        async def post(self, url, json=None, headers=None):  # noqa: ARG002
            return Response()

    inst = SimpleNamespace(params={}, argv=[])
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.count_chat_tokens(Client(), "http://127.0.0.1:1", inst, "hi"))
    assert excinfo.value.status_code == 502
    assert "tokenize" in str(excinfo.value.detail)


@pytest.mark.parametrize(
    "value",
    [float("inf"), float("-inf"), float("nan"), 10**400, True, "not-a-number"],
)
def test_non_finite_or_invalid_max_tokens_is_a_readable_400(value):
    body = {
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": value,
    }
    with pytest.raises(HTTPException) as excinfo:
        chat_proxy.normalize_chat_payload(body)
    assert excinfo.value.status_code == 400
    assert "max_tokens" in str(excinfo.value.detail)


def test_fit_rejects_non_finite_max_tokens_when_called_directly():
    payload = {
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": float("inf"),
    }
    with pytest.raises(HTTPException) as excinfo:
        run(chat_proxy.fit_payload_to_context(make_inst(), payload))
    assert excinfo.value.status_code == 400
    assert "finite" in str(excinfo.value.detail)


def test_fit_clamps_max_tokens_above_the_window_ceiling(monkeypatch):
    patch_config(monkeypatch)
    patch_fit_transport(monkeypatch, context_size=4096)
    payload = {
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 8192,
    }
    assert run(chat_proxy.fit_payload_to_context(make_inst(), payload)) == 0
    assert payload["max_tokens"] == int(4096 * 0.8)

    small = {
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 2000,
    }
    assert run(chat_proxy.fit_payload_to_context(make_inst(), small)) == 0
    assert small["max_tokens"] == 2000


# ---------------------------------------------------------------------------
# P2-G6 / effective API key: prefer fields exposed by process_manager
# ---------------------------------------------------------------------------


def test_context_size_of_prefers_effective_attr_then_last_argv_flag_then_params():
    assert (
        chat_context.context_size_of(
            SimpleNamespace(
                params={"ctx_size": 32768},
                argv=["-c", "28672"],
                effective_ctx_size=18944,
            )
        )
        == 18944
    )
    assert (
        chat_context.context_size_of(
            SimpleNamespace(
                params={"ctx_size": 32768},
                argv=["-c", "28672", "--ctx-size", "18944"],
            )
        )
        == 18944
    )
    assert (
        chat_context.context_size_of(
            SimpleNamespace(params={"ctx_size": 32768}, argv=["-c", "18944", "-c", "8192"])
        )
        == 8192
    )
    assert (
        chat_context.context_size_of(
            SimpleNamespace(params={"ctx_size": 32768}, argv=["--ctx-size=16384"])
        )
        == 16384
    )
    assert (
        chat_context.context_size_of(SimpleNamespace(params={"ctx_size": 32768}, argv=[]))
        == 32768
    )
    assert (
        chat_context.context_size_of(
            SimpleNamespace(
                params={"ctx_size": 32768},
                argv=[],
                effective_ctx_size=0,
            )
        )
        == 32768
    )


def test_instance_api_key_prefers_effective_api_key_when_present():
    assert (
        chat_proxy.instance_api_key(
            SimpleNamespace(
                params={"api_key": "panel-key"},
                argv=[],
                effective_api_key="resolved-key",
            )
        )
        == "resolved-key"
    )
    assert (
        chat_proxy.instance_api_key(
            SimpleNamespace(
                params={"api_key": "panel-key"},
                argv=[],
                effective_api_key="",
            )
        )
        == "panel-key"
    )
    assert (
        chat_proxy.instance_api_key(
            SimpleNamespace(params={"api_key": "panel-key"}, argv=[])
        )
        == "panel-key"
    )


def test_instance_api_key_fallback_reads_api_key_file(tmp_path):
    key_file = tmp_path / "key.txt"
    key_file.write_text("file-key\n", encoding="utf-8")
    inst = SimpleNamespace(
        params={"api_key": "panel-key"},
        argv=["--api-key", "arg-key", "--api-key-file", str(key_file)],
    )
    assert chat_proxy.instance_api_key(inst) == "file-key"
