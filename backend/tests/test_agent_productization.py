"""P4 Phase 0 and Phase 1: context/tool parity, durable tool history, event gaps,
real budgets, and persisted run/plan records.

These tests deliberately drive the seams that used to be dead: the route's
server-resolved policy, the loop's transcript, the event cursor, and the SQLite
read path after the in-memory registry is gone. They use a fake model and fake
process manager; a real llama-server is not required.
"""
from __future__ import annotations

import json
import secrets
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import (  # noqa: E402
    agent_approvals,
    agent_batch,
    agent_commands,
    agent_progress,
    agent_registry,
    agent_state,
    agent_transcript,
    agent_turn,
    chat_store,
)

AUTH_TOKEN = f"p4-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


class FakeInstance:
    id = "inst"
    host = "127.0.0.1"
    port = 18080
    params: dict[str, Any] = {}
    argv: list[str] = []
    name = "fake"

    def __init__(self) -> None:
        from core.process_manager import InstanceStatus

        self.status = InstanceStatus.RUNNING


class FakePM:
    def get_instance(self, instance_id: str):
        return FakeInstance() if instance_id == "inst" else None

    def list_instances(self):
        return []


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    import config
    import main
    from core import history_store, knowledge_store, process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", data_dir / "knowledge.db")
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "p4-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()
    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, main, config
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()


@pytest.fixture(autouse=True)
def clean_agent_state():
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()
    yield
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()


def call(name: str, arguments: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    return {
        "id": call_id or "call_" + uuid.uuid4().hex[:10],
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def reply(
    content: str = "",
    calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {"content": content, "reasoning": "", "tool_calls": calls or []}


class FakeModel:
    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []
        self.params: list[dict[str, Any]] = []

    def complete(self, history: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
        self.seen.append([dict(message) for message in history])
        self.params.append(dict(params))
        if self.replies:
            return self.replies.pop(0)
        return reply(content="done")


def run_to_completion(run, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and not run.finished():
        time.sleep(0.02)
    assert run.finished(), "agent run did not finish before the test deadline"


def _sse_payloads(text: str) -> list[dict[str, Any]]:
    payloads = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        for line in block.split("\n"):
            if line.startswith("data:"):
                payloads.append(json.loads(line[5:].strip()))
    return payloads


# ---------------------------------------------------------------------------
# Phase 0A — server-resolved context and tool policy
# ---------------------------------------------------------------------------


def test_project_context_uses_skill_memory_knowledge_and_thinking(api_client, monkeypatch):
    client, main, config = api_client
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())

    from core import knowledge_retrieval
    from core import skills as skills_module

    skill = chat_store.create_skill(
        "reviewer",
        instructions="SKILL-INSTRUCTION",
        allowed_tools=["read_file", "plan_write"],
    )
    conversation = chat_store.create_conversation("context parity")
    chat_store.replace_memory(chat_store.MEMORY_PERSONAL_SCOPE, ["MEMORY-NOTE"])
    monkeypatch.setitem(config.get_config(), "global_system_prompt", "GLOBAL-PROMPT")
    chat_store.update_conversation(
        conversation["id"],
        {
            "knowledge_base_ids": ["kb_fixture"],
            "params": {
                "skill_id": skill["id"],
                "memory": True,
                "web_search": True,
                "enabled_tools": ["read_file", "write_file"],
                "enabled_mcp_servers": ["mcp_fixture"],
            },
        },
    )
    seen_queries: list[dict[str, Any]] = []

    def fake_search_many(base_ids, query, locale="zh", **kwargs):
        seen_queries.append({"base_ids": list(base_ids), "query": query, "locale": locale})
        return knowledge_retrieval.MultiRetrievalResult(
            context="KNOWLEDGE-PASSAGE",
            sources=[],
            hit=True,
            warnings=[],
            failures=[],
            used=list(base_ids),
        )

    monkeypatch.setattr(main.knowledge_retrieval, "search_many", fake_search_many)
    assert skills_module.allowed_tools(skill) == ["read_file", "plan_write"]

    class DummyRun:
        state = SimpleNamespace(id="run_context", status="running")

    captured: dict[str, Any] = {}

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst",
            "root": "D:/agent-fixture/project",
            "messages": [{"role": "user", "content": "what is in the notes?"}],
            "system_prompt": "CONVERSATION-PROMPT",
            "knowledge_base_ids": ["kb_fixture"],
            "memory": True,
            "memory_scope": "personal",
            "skill_id": skill["id"],
            "thinking": "off",
            # Client-supplied policy is deliberately contradictory: the server
            # must resolve the allow-list from the stored conversation.
            "params": {
                "temperature": 0.2,
                "enabled_tools": ["write_file"],
                "web_search": False,
                "memory": False,
            },
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == "run_context"
    assert seen_queries == [
        {"base_ids": ["kb_fixture"], "query": "what is in the notes?", "locale": "zh"}
    ]

    prompt = captured["system_prompt"]
    for marker in (
        "GLOBAL-PROMPT",
        "SKILL-INSTRUCTION",
        "MEMORY-NOTE",
        "KNOWLEDGE-PASSAGE",
        "CONVERSATION-PROMPT",
    ):
        assert marker in prompt, f"{marker} never reached the agent run"
    # Same precedence as chat: global → skill → memory → knowledge → conversation.
    assert (
        prompt.index("GLOBAL-PROMPT")
        < prompt.index("SKILL-INSTRUCTION")
        < prompt.index("MEMORY-NOTE")
        < prompt.index("KNOWLEDGE-PASSAGE")
        < prompt.index("CONVERSATION-PROMPT")
    )

    assert captured["allowed_tools"] == ["read_file", "plan_write"]
    assert captured["enabled_tools"] == ["read_file", "write_file"]
    assert captured["web_search_enabled"] is True
    assert captured["mcp_server_ids"] == ["mcp_fixture"]
    assert captured["params"]["temperature"] == 0.2
    assert captured["params"]["chat_template_kwargs"]["enable_thinking"] is False
    assert "enabled_tools" not in captured["params"]
    assert "web_search" not in captured["params"]


def test_request_body_applies_skill_and_conversation_tool_filters():
    body = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {"temperature": 0.1},
        "",
        allowed_tools=["read_file", "plan_write"],
        enabled_tools=["read_file", "write_file"],
        web_search_enabled=False,
    )
    assert [item["function"]["name"] for item in body["tools"]] == ["read_file"]

    empty = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {},
        "",
        enabled_tools=[],
        web_search_enabled=True,
    )
    assert "tools" not in empty and "tool_choice" not in empty

    network = agent_turn.request_body(
        [agent_transcript.user_turn("hi")],
        {},
        "",
        web_search_enabled=True,
    )
    names = {item["function"]["name"] for item in network["tools"]}
    assert {"web_search", "web_fetch"} <= names


def test_the_loop_forwards_the_runs_tool_policy_to_the_request(monkeypatch):
    state = agent_state.RunState(
        id="run_forward",
        conversation_id="c",
        root="D:/agent-fixture/project",
        params={"temperature": 0.1},
        instance_id="i",
        allowed_tools=["read_file"],
        enabled_tools=["read_file", "write_file"],
        web_search_enabled=False,
    )
    captured: dict[str, Any] = {}

    def fake_request(*args, **kwargs):
        captured.update(kwargs)
        return reply(content="ok")

    monkeypatch.setattr(agent_turn, "request_reply_with_retry", fake_request)
    progress = agent_progress.RunProgress(state)
    assert progress.take_turn() is False
    assert state.status == "running"
    assert captured["allowed_tools"] == ["read_file"]
    assert captured["enabled_tools"] == ["read_file", "write_file"]
    assert captured["web_search_enabled"] is False


def test_agent_batch_refuses_a_tool_the_skill_did_not_allow(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    state = agent_state.RunState(
        id="run_policy",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="auto",
        allowed_tools=["read_file"],
        enabled_tools=["read_file", "write_file"],
    )
    executed: list[str] = []
    original = agent_batch.agent_tools.run

    def spy(tool, arguments, root_arg, **kwargs):
        executed.append(tool)
        return original(tool, arguments, root_arg, **kwargs)

    monkeypatch.setattr(agent_batch.agent_tools, "run", spy)
    agent_batch.run_batch(
        state, [call("write_file", {"path": "forbidden.txt", "content": "x"})]
    )
    assert not (root / "forbidden.txt").exists()
    assert executed == []
    tool_turns = [turn for turn in state.transcript if turn.role == "tool"]
    assert tool_turns and "not" in tool_turns[-1].content.lower()

    empty_selection = agent_state.RunState(
        id="run_empty_selection",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="auto",
        enabled_tools=[],
    )
    agent_batch.run_batch(empty_selection, [call("read_file", {"path": "data.txt"})])
    assert executed == [], "a disabled conversation tool was still dispatched"
    disabled_turns = [turn for turn in empty_selection.transcript if turn.role == "tool"]
    assert disabled_turns and "not" in disabled_turns[-1].content.lower()

    network = agent_state.RunState(
        id="run_no_network",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="auto",
        web_search_enabled=False,
    )
    agent_batch.run_batch(network, [call("web_search", {"query": "x"})])
    assert executed == [], "web_search ran with no server-side egress grant"
    network_turns = [turn for turn in network.transcript if turn.role == "tool"]
    assert network_turns and "not" in network_turns[-1].content.lower()


def test_enabled_web_search_still_requires_per_call_approval(tmp_path, monkeypatch):
    """Strict mode (`web_tools_auto_approve=false`) still parks every web call."""
    import config as backend_config

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", False)
    root = tmp_path / "project"
    root.mkdir()
    state = agent_state.RunState(
        id="run_network_approval",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="auto",
        web_search_enabled=True,
    )
    registry = agent_approvals.get_registry()

    def deny_wait(approval_id, timeout=None):
        return "deny"

    monkeypatch.setattr(registry, "wait", deny_wait)
    agent_batch.run_batch(state, [call("web_search", {"query": "test"})])
    types = [event.type for event in state.events]
    assert "approval_requested" in types, "strict mode skipped web approval at auto"
    assert "tool_started" not in types
    tool_turns = [turn for turn in state.transcript if turn.role == "tool"]
    assert tool_turns and "denied" in tool_turns[-1].content


def test_enabled_web_search_runs_silently_and_is_recorded_by_default(tmp_path, monkeypatch):
    """Default mode: no approval card, but a normal tool_call/tool_result trace."""
    import config as backend_config

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", True)
    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", True)
    from core import web_search_providers

    monkeypatch.setattr(
        web_search_providers,
        "search",
        lambda query, **kwargs: {
            "tool": "web_search",
            "query": query,
            "provider": kwargs.get("provider"),
            "results": [{"title": "R", "url": "https://example.com/", "snippet": "s"}],
        },
    )
    root = tmp_path / "project"
    root.mkdir()
    state = agent_state.RunState(
        id="run_network_silent",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="auto",
        web_search_enabled=True,
    )
    agent_batch.run_batch(state, [call("web_search", {"query": "test"})])
    types = [event.type for event in state.events]
    assert "approval_requested" not in types
    assert "tool_call" in types and "tool_result" in types
    assert any(turn.role == "tool" and "example.com" in turn.content for turn in state.transcript)


# ---------------------------------------------------------------------------
# Phase 0B — durable tool history and next-turn transcript
# ---------------------------------------------------------------------------


def test_persisted_tool_history_reaches_the_next_model_request(tmp_path):
    conversation = chat_store.create_conversation("durable tools")
    chat_store.append_message(conversation["id"], "user", "read the note")
    project = tmp_path / "project"
    project.mkdir()
    (project / "note.txt").write_text("hello tool history", encoding="utf-8")

    first_model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "note.txt"}, "call_read_1")]),
            reply(content="done"),
        ]
    )
    first = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("read the note")],
        params={},
        client=first_model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(first)
    assert first.state.status == "done"

    stored = chat_store.get_conversation(conversation["id"])["messages"]
    assistant_calls = [
        message
        for message in stored
        if message["role"] == "assistant" and message["stats"].get("tool_calls")
    ]
    tool_rows = [message for message in stored if message["role"] == "tool"]
    assert assistant_calls, "assistant tool_calls were not persisted in stats"
    assert tool_rows, "tool result row was not persisted"
    assert tool_rows[0]["tool_call_id"] == "call_read_1"
    assert tool_rows[0]["stats"]["ok"] is True
    assert "hello tool history" in tool_rows[0]["content"]

    turns: list[agent_transcript.Turn] = []
    for message in stored:
        stats = message.get("stats") if isinstance(message.get("stats"), dict) else {}
        calls = stats.get("tool_calls") if message["role"] == "assistant" else None
        turns.append(
            agent_transcript.Turn(
                role=message["role"],
                content=message["content"],
                tool_call_id=message.get("tool_call_id"),
                tool_calls=tuple(calls or []),
            )
        )
    second_model = FakeModel([reply(content="second answer")])
    second = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="i",
        root=str(project),
        transcript=turns,
        params={},
        client=second_model,
        permission_level="auto",
    )
    run_to_completion(second)
    assert second.state.status == "done"

    first_request = second_model.seen[0]
    assistant_message = next(
        message for message in first_request if message.get("role") == "assistant" and message.get("tool_calls")
    )
    assert assistant_message["tool_calls"][0]["id"] == "call_read_1"
    result_message = next(message for message in first_request if message.get("role") == "tool")
    assert result_message["tool_call_id"] == "call_read_1"
    assert "hello tool history" in result_message["content"]


def test_tool_history_parsing_accepts_paired_tool_messages(api_client, monkeypatch):
    client, main, _config = api_client
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    conversation = chat_store.create_conversation("history api")
    captured: dict[str, Any] = {}

    class DummyRun:
        state = SimpleNamespace(id="run_history", status="running")

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst",
            "root": "D:/agent-fixture/project",
            "messages": [
                {"role": "user", "content": "read it"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "content": "contents",
                    "tool_call_id": "call_1",
                },
            ],
        },
    )
    assert response.status_code == 200, response.text
    transcript = captured["transcript"]
    assert [turn.role for turn in transcript] == ["user", "assistant", "tool"]
    assert transcript[1].tool_calls[0]["id"] == "call_1"
    assert transcript[2].tool_call_id == "call_1"


def test_oversized_tool_output_keeps_call_and_result_paired(tmp_path, monkeypatch):
    import config

    monkeypatch.setitem(config.get_config(), "tool_output_max_chars", 80)
    conversation = chat_store.create_conversation("truncated tool")
    chat_store.append_message(conversation["id"], "user", "read the big file")
    project = tmp_path / "project"
    project.mkdir()
    (project / "big.txt").write_text("0123456789" * 500, encoding="utf-8")
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "big.txt"}, "call_big")]),
            reply(content="done"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="i",
        root=str(project),
        transcript=[agent_transcript.user_turn("read the big file")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    stored = chat_store.get_conversation(conversation["id"])["messages"]
    tool_row = next(message for message in stored if message["role"] == "tool")
    assistant_row = next(
        message
        for message in stored
        if message["role"] == "assistant" and message["stats"].get("tool_calls")
    )
    assert tool_row["tool_call_id"] == "call_big"
    assert len(tool_row["content"]) <= 80
    assert "truncated" in tool_row["content"]
    assert assistant_row["stats"]["tool_calls"][0]["id"] == "call_big"


# ---------------------------------------------------------------------------
# Phase 0C — event retention, gap protocol, SSE
# ---------------------------------------------------------------------------


def test_control_events_survive_a_delta_flood_and_expose_a_gap():
    state = agent_state.RunState(
        id="run_gap",
        conversation_id="c",
        root="D:/agent-fixture/project",
        params={},
        instance_id="i",
    )
    state.emit("plan_proposed", goal="g", steps=["a"])
    state.emit("approval_requested", approval_id="a1", tool="write_file", arguments={}, preview={})
    for index in range(agent_state.MAX_RUN_EVENTS + 100):
        state.emit("assistant_delta", kind="content", text=str(index))

    types = [event.type for event in state.events]
    assert "plan_proposed" in types
    assert "approval_requested" in types
    assert len(state.events) <= agent_state.MAX_RUN_EVENTS
    assert state.last_seq == agent_state.MAX_RUN_EVENTS + 102
    assert state.trimmed_before > 0
    # Pinned control events remain at the front of the retained window, so
    # earliest_seq can still be 1 even though middle deltas were evicted. The
    # watermark, not earliest_seq alone, is what detects that loss.
    assert state.earliest_seq == 1
    assert state.gap_after(0) is True
    assert state.gap_after(state.trimmed_before) is False
    assert state.trimmed_before >= state.earliest_seq - 1


def test_summary_exposes_inflight_partial_text_for_a_reloaded_page():
    """Audit D9-4: a reattach at last_seq must still show the streamed prefix.

    The summary and snapshot carry the current unfinished turn's text; the final
    `assistant_message` (or the next `turn_started`) clears it so a reloaded page
    does not duplicate a transcript row that is already persisted.
    """
    state = agent_state.RunState(
        id="run_partial",
        conversation_id="c",
        root="",
        params={},
        instance_id="i",
    )
    state.emit("turn_started", turn=1)
    state.emit("assistant_delta", kind="reasoning", text="先想")
    state.emit("assistant_delta", kind="content", text="已写")
    state.emit("assistant_delta", kind="content", text="一半")
    for view in (state.summary(), state.as_snapshot()):
        assert view["partial_content"] == "已写一半"
        assert view["partial_reasoning"] == "先想"

    # The complete message is published: the transcript now owns the text, so the
    # partial buffer must not be attached again.
    state.emit("assistant_message", content="已写一半再加", reasoning="先想", tool_calls=[])
    assert state.summary()["partial_content"] == ""
    assert state.summary()["partial_reasoning"] == ""

    # A new turn's deltas start from empty, never from the previous turn's text.
    state.emit("turn_started", turn=2)
    state.emit("assistant_delta", kind="content", text="第二轮")
    assert state.summary()["partial_content"] == "第二轮"
    state.emit("assistant_delta", kind="content", text="")
    assert state.as_snapshot()["partial_content"] == "第二轮"


def test_sse_replay_emits_explicit_gap_and_still_replays_approval(api_client, monkeypatch):
    client, _main, _config = api_client
    state = agent_state.RunState(
        id="run_gap_sse",
        conversation_id="c",
        root="D:/agent-fixture/project",
        params={},
        instance_id="i",
    )
    state.emit("plan_proposed", goal="g", steps=["a"])
    state.emit("approval_requested", approval_id="a1", tool="write_file", arguments={}, preview={})
    for index in range(agent_state.MAX_RUN_EVENTS + 10):
        state.emit("assistant_delta", kind="content", text=str(index))
    state.finish("done")
    state.emit("done")

    class DummyRun:
        def __init__(self, run_state):
            self.state = run_state

        def finished(self):
            return self.state.status in agent_state.TERMINAL_STATUSES

    monkeypatch.setattr(agent_registry, "get_run", lambda run_id: DummyRun(state))
    response = client.get("/api/agent/runs/run_gap_sse/events?after=0")
    assert response.status_code == 200, response.text
    payloads = _sse_payloads(response.text)
    assert payloads[0]["type"] == "gap", payloads[:2]
    types = [payload["type"] for payload in payloads]
    assert "plan_proposed" in types
    assert "approval_requested" in types
    assert types[-1] == "end"


# ---------------------------------------------------------------------------
# Phase 0D — budgets that really bound waits and repeat detection across turns
# ---------------------------------------------------------------------------


def test_run_deadline_is_checked_against_a_real_deadline():
    state = agent_state.RunState(
        id="run_deadline",
        conversation_id="c",
        root="D:/agent-fixture/project",
        params={},
        instance_id="i",
    )
    state.deadline = time.time() - 1
    progress = agent_progress.RunProgress(state)
    assert progress.allowed() is False
    assert state.status == "failed"
    assert "exceeded 900 seconds" in (state.error or "")


def test_approval_wait_is_bounded_by_the_run_deadline(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    state = agent_state.RunState(
        id="run_wait_deadline",
        conversation_id="c",
        root=str(root),
        params={},
        instance_id="i",
        permission_level="request",
    )
    state.deadline = time.time() + 0.25
    registry = agent_approvals.get_registry()
    seen_timeouts: list[float | None] = []

    def fake_wait(approval_id, timeout=None):
        seen_timeouts.append(timeout)
        time.sleep(0.06 if timeout is None else min(0.3, timeout))
        return "deny"

    monkeypatch.setattr(registry, "wait", fake_wait)
    progress = agent_progress.RunProgress(state)
    started = time.monotonic()
    ok = progress.tools([call("write_file", {"path": "w.txt", "content": "x"})])
    elapsed = time.monotonic() - started
    assert ok is False
    assert elapsed < 2.0
    assert seen_timeouts and seen_timeouts[0] is not None
    assert 0 < seen_timeouts[0] <= 0.3
    assert state.status == "failed"
    assert "exceeded 900 seconds" in (state.error or "")
    assert not (root / "w.txt").exists()


def test_command_budget_cannot_outlive_the_run_deadline(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    started = time.monotonic()
    result = agent_commands.run_command(
        root,
        [sys.executable, "-c", "import time; time.sleep(10)"],
        deadline=time.time() + 0.35,
    )
    elapsed = time.monotonic() - started
    assert elapsed < 5.0
    assert result["timed_out"] is True
    assert result["deadline_exceeded"] is True
    assert result["exit_code"] is None


def test_identical_calls_are_counted_across_turns(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "data.txt").write_text("hi", encoding="utf-8")
    same = call("read_file", {"path": "data.txt"}, "call_same")
    model = FakeModel(
        [
            reply(calls=[same]),
            reply(calls=[same, same, same]),
            reply(content="should not get here"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id="c",
        instance_id="i",
        root=str(root),
        transcript=[agent_transcript.user_turn("loop across turns")],
        params={},
        client=model,
        permission_level="auto",
    )
    run_to_completion(run)
    assert run.state.status == "failed"
    assert "repeated" in (run.state.error or "")
    assistant_ids = {
        item["id"]
        for turn in run.state.transcript
        if turn.role == "assistant"
        for item in turn.tool_calls
    }
    tool_ids = {turn.tool_call_id for turn in run.state.transcript if turn.role == "tool"}
    assert assistant_ids <= tool_ids, "a repeated-call failure orphaned an assistant tool call"


# ---------------------------------------------------------------------------
# Phase 1 — persisted run record, plans and read path after restart
# ---------------------------------------------------------------------------


def test_run_and_plan_survive_registry_loss_and_are_readable_after_restart(api_client):
    client, _main, _config = api_client
    conversation = chat_store.create_conversation("persisted plan")
    chat_store.append_message(conversation["id"], "user", "plan and do it")
    model = FakeModel(
        [
            reply(calls=[call("plan_write", {"goal": "ship", "steps": ["read", "answer"]}, "call_plan")]),
            reply(
                calls=[
                    call(
                        "plan_write",
                        {
                            "goal": "ship",
                            "steps": ["read", "answer"],
                            "completed_steps": [1],
                        },
                        "call_plan_done",
                    )
                ]
            ),
            reply(content="finished"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="i",
        root="D:/agent-fixture/project",
        transcript=[agent_transcript.user_turn("plan and do it")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    event_types = [event.type for event in run.state.events]
    assert "plan_proposed" in event_types
    assert "plan_updated" in event_types

    run_id = run.state.id
    persisted = chat_store.get_agent_run(run_id)
    assert persisted is not None
    assert persisted["status"] == "done"
    assert persisted["ended_at"] is not None
    assert persisted["plan"]["goal"] == "ship"
    assert persisted["plan"]["status"] == ["done", "pending"]

    agent_registry.reset_runs()  # simulate a backend restart: live cache is gone
    assert agent_registry.get_run(run_id) is None
    response = client.get(f"/api/agent/runs/{run_id}")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["status"] == "done"
    assert payload["plan"]["goal"] == "ship"
    assert payload["plan"]["status"] == ["done", "pending"]

    listed = client.get(
        f"/api/agent/runs?conversation_id={conversation['id']}&active_only=false"
    )
    assert listed.status_code == 200, listed.text
    listed_ids = {item["id"] for item in listed.json()["runs"]}
    assert run_id in listed_ids, "a finished persisted run vanished from the history list"

    plan_response = client.get(f"/api/agent/conversations/{conversation['id']}/plan")
    assert plan_response.status_code == 200, plan_response.text
    latest = plan_response.json()["plan"]
    assert latest["run_id"] == run_id
    assert latest["steps"] == ["read", "answer"]
    assert latest["done"] == 1 and latest["total"] == 2

    assert chat_store.delete_conversation(conversation["id"]) is True
    assert chat_store.get_agent_run(run_id) is None, "deleting a chat must cascade its runs"
    missing_plan = client.get(f"/api/agent/conversations/{conversation['id']}/plan")
    assert missing_plan.status_code == 404


def test_plan_write_without_persist_never_touches_the_database(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    conversation_id = "chat_" + uuid.uuid4().hex[:12]
    model = FakeModel(
        [
            reply(calls=[call("plan_write", {"goal": "g", "steps": ["a"]}, "call_plan")]),
            reply(content="done"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation_id,
        instance_id="i",
        root=str(root),
        transcript=[agent_transcript.user_turn("plan")],
        params={},
        client=model,
        permission_level="auto",
        persist=False,
    )
    run_to_completion(run)
    assert run.state.plan_snapshot()["total"] == 1
    assert chat_store.get_agent_run(run.state.id) is None


def test_a_new_plan_replaces_the_current_one_without_erasing_event_history(
    tmp_path,
):
    root = tmp_path / "project"
    root.mkdir()
    conversation = chat_store.create_conversation("plan replacement")
    chat_store.append_message(conversation["id"], "user", "replan")
    model = FakeModel(
        [
            reply(calls=[call("plan_write", {"goal": "old", "steps": ["a", "b"]}, "call_p1")]),
            reply(calls=[call("plan_write", {"goal": "new", "steps": ["c"]}, "call_p2")]),
            reply(content="done"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="i",
        root=str(root),
        transcript=[agent_transcript.user_turn("replan")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done"
    assert run.state.plan_snapshot()["goal"] == "new"
    assert run.state.plan_snapshot()["total"] == 1
    event_types = [event.type for event in run.state.events]
    assert event_types.count("plan_proposed") == 2
    assert "plan_updated" not in event_types
    persisted = chat_store.get_agent_run(run.state.id)
    assert persisted is not None and persisted["plan"]["goal"] == "new"


def test_plan_progress_comes_from_the_plan_tool_payload():
    from core import agent_preview, agent_tools

    args = {"goal": "g", "steps": ["one", "two"], "completed_steps": [1]}
    result = agent_tools.run("plan_write", args, "", permission_level="auto")
    preview = agent_preview.describe("plan_write", args, "", "auto")
    assert result["completed_steps"] == [1]
    assert preview["completed_steps"] == [1]
    for bad in (
        {"steps": ["one", "two"], "completed_steps": [0]},
        {"steps": ["one", "two"], "completed_steps": [3]},
        {"steps": ["one", "two"], "completed_steps": ["1"]},
        {"steps": ["one", "two"], "completed_steps": "1"},
    ):
        with pytest.raises(agent_tools.AgentToolError):
            agent_tools.run("plan_write", bad, "", permission_level="auto")
        assert not agent_preview.describe("plan_write", bad, "", "auto")["ok"]


def test_agent_runs_table_is_created_in_an_existing_chat_database(api_client):
    import sqlite3

    _client, _main, _config = api_client
    conversation = chat_store.create_conversation("old database")
    with sqlite3.connect(str(chat_store._db_path())) as conn:  # noqa: SLF001
        conn.execute("DROP TABLE agent_runs")
    # Simulate a process that already initialised the old schema: the next
    # init_db() must add the additive table without touching messages/plans.
    chat_store._initialized_paths.clear()  # noqa: SLF001
    chat_store.init_db()
    assert chat_store.upsert_agent_run(
        run_id="run_old_db",
        conversation_id=conversation["id"],
        status="done",
        started_at=1.0,
        ended_at=2.0,
    ) is True
    record = chat_store.get_agent_run("run_old_db")
    assert record is not None and record["status"] == "done"
