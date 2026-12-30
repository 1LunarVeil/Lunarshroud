"""P4 Phase 2–6 backend tests: notifications/concurrency, resume,
explicit model binding through residency, and the serial read-only sub-agent.

All model behaviour comes from FakeModel; no llama-server is needed. The tests
use temporary DATA_DIR/CHATS_DB roots and never touch repository data/.
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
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
    agent_progress,
    agent_registry,
    agent_transcript,
    chat_store,
    model_residency,
)

AUTH_TOKEN = f"p4b-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}
ROOT = "D:/agent-fixture/project"


class FakeInstance:
    def __init__(self, instance_id: str = "inst", model_path: str = "D:/models/demo.gguf"):
        from core.process_manager import InstanceStatus

        self.id = instance_id
        self.host = "127.0.0.1"
        self.port = 18080
        self.status = InstanceStatus.RUNNING
        self.params: dict[str, Any] = {"model": model_path}
        self.argv = ["llama-server", "-m", model_path]
        self.name = "fake"
        self.model_path = model_path
        self.model_key = "demo"
        self.runtime_id = "runtime"
        self.server_path = "D:/llama/llama-server.exe"
        self.started_at = 1.0
        self.pid = 1234
        self.is_serving_model = True


class FakePM:
    def __init__(self, instances: list[FakeInstance] | None = None):
        self.instances = list(instances or [])

    def get_instance(self, instance_id: str):
        return next((item for item in self.instances if item.id == instance_id), None)

    def list_instances(self):
        return list(self.instances)


@pytest.fixture
def env(monkeypatch, tmp_path):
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
    monkeypatch.setattr(main, "SESSION_ID", "p4b-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    work_root = tmp_path / "work"
    work_root.mkdir()
    monkeypatch.setattr(sys.modules[__name__], "ROOT", str(work_root))
    pm = FakePM()
    monkeypatch.setattr(process_manager, "get_process_manager", lambda: pm)
    monkeypatch.setattr(main, "get_process_manager", lambda: pm)
    monkeypatch.setitem(config.get_config(), "resident_max", 2)
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()
    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, main, config, pm
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()


def call(name: str, arguments: dict[str, Any], call_id: str | None = None) -> dict[str, Any]:
    return {
        "id": call_id or "call_" + uuid.uuid4().hex[:10],
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def reply(content: str = "", calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"content": content, "reasoning": "", "tool_calls": calls or []}


class FakeModel:
    def __init__(self, replies: list[dict[str, Any]]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict[str, Any]]] = []

    def complete(self, history: list[dict[str, Any]], params: dict[str, Any]) -> dict[str, Any]:
        self.seen.append([dict(message) for message in history])
        if self.replies:
            return self.replies.pop(0)
        return reply(content="done")


def run_to_completion(run, timeout: float = 10.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline and not run.finished():
        time.sleep(0.02)
    assert run.finished(), "agent run did not finish before the test deadline"


def wait_for(predicate, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition did not become true before the test deadline")


# ---------------------------------------------------------------------------
# Phase 2 — persisted terminal notifications, pending approvals, unread state
# ---------------------------------------------------------------------------


def test_finished_run_writes_one_persisted_notification(env):
    client, _main, _config, _pm = env
    conversation = chat_store.create_conversation("notify me")
    chat_store.append_message(conversation["id"], "user", "finish the task")
    model = FakeModel([reply(content="all done")])
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=ROOT,
        transcript=[agent_transcript.user_turn("finish the task")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done"

    payload = client.get("/api/agent/notifications")
    assert payload.status_code == 200, payload.text
    body = payload.json()
    assert body["unread_count"] == 1
    assert len(body["notifications"]) == 1
    note = body["notifications"][0]
    assert note["run_id"] == run.state.id
    assert note["conversation_id"] == conversation["id"]
    assert note["kind"] == "done"
    assert note["read_at"] is None
    cursor = body["cursor"]
    # Re-polling the same persisted record does not duplicate the notification.
    again = client.get(f"/api/agent/notifications?after={cursor - 1}").json()
    assert [item["id"] for item in again["notifications"]] == [note["id"]]

    # A process restart (live registry gone) still has the unread notification.
    agent_registry.reset_runs()
    restored = client.get("/api/agent/notifications").json()
    assert restored["unread_count"] == 1
    assert restored["notifications"][0]["id"] == note["id"]

    marked = client.post(
        "/api/agent/notifications/read",
        json={"conversation_id": conversation["id"]},
    )
    assert marked.status_code == 200, marked.text
    assert marked.json()["marked"] == 1
    after_read = client.get("/api/agent/notifications").json()
    assert after_read["unread_count"] == 0
    assert after_read["notifications"][0]["read_at"] is not None


def test_pending_approval_is_visible_and_disappears_when_cancelled(env):
    client, _main, _config, _pm = env
    conversation = chat_store.create_conversation("pending approval")
    model = FakeModel([reply(calls=[call("write_file", {"path": "x.txt", "content": "x"})])])
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=ROOT,
        transcript=[agent_transcript.user_turn("write")],
        params={},
        client=model,
        permission_level="request",
    )
    wait_for(lambda: bool(agent_approvals.get_registry().pending_for_run(run.state.id)))
    first = client.get("/api/agent/notifications")
    assert first.status_code == 200, first.text
    pending = first.json()["pending_approvals"]
    assert len(pending) == 1
    assert pending[0]["run_id"] == run.state.id
    assert pending[0]["conversation_id"] == conversation["id"]
    assert pending[0]["kind"] == "approval_pending"
    assert pending[0]["tool"] == "write_file"

    cancelled = client.post(f"/api/agent/runs/{run.state.id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    run_to_completion(run)
    after = client.get("/api/agent/notifications").json()
    assert after["pending_approvals"] == []


class BlockingModel:
    def __init__(self) -> None:
        self.release = threading.Event()

    def complete(self, history, params):
        self.release.wait(timeout=5)
        return reply(content="released")


def test_global_concurrency_cap_refuses_a_third_run_and_recovers(env):
    _client, _main, _config, _pm = env
    limit = agent_registry.MAX_CONCURRENT_RUNS
    assert limit >= 2, "two conversations must be able to run one each"
    models: list[BlockingModel] = []
    runs = []
    try:
        for index in range(limit):
            conversation = chat_store.create_conversation(f"slot {index}")
            model = BlockingModel()
            models.append(model)
            runs.append(
                agent_registry.start_run(
                    conversation_id=conversation["id"],
                    instance_id="inst",
                    instance=FakeInstance(),
                    root=ROOT,
                    transcript=[agent_transcript.user_turn("wait")],
                    params={},
                    client=model,
                    permission_level="auto",
                )
            )
        third_conversation = chat_store.create_conversation("overflow")
        with pytest.raises(agent_registry.AgentBusyError) as error:
            agent_registry.start_run(
                conversation_id=third_conversation["id"],
                instance_id="inst",
                instance=FakeInstance(),
                root=ROOT,
                transcript=[agent_transcript.user_turn("too many")],
                params={},
                client=FakeModel([reply(content="no")]),
                permission_level="auto",
            )
        assert "active" in str(error.value)
    finally:
        for model in models:
            model.release.set()
        for run in runs:
            run.cancel()
        for run in runs:
            run_to_completion(run)

    # A slot is free once a run settles.
    next_conversation = chat_store.create_conversation("slot free")
    recovered = agent_registry.start_run(
        conversation_id=next_conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=ROOT,
        transcript=[agent_transcript.user_turn("go")],
        params={},
        client=FakeModel([reply(content="ok")]),
        permission_level="auto",
    )
    run_to_completion(recovered)
    assert recovered.state.status == "done"


# ---------------------------------------------------------------------------
# Phase 3 — resume from persisted transcript
# ---------------------------------------------------------------------------


def _make_failed_run_with_history(env, monkeypatch) -> tuple[dict[str, Any], Any]:
    _client, _main, _config, _pm = env

    conversation = chat_store.create_conversation(
        "resume source",
        instance_id="inst",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    chat_store.append_message(conversation["id"], "user", "read and finish")
    monkeypatch.setattr(agent_progress, "MAX_TURNS", 2)
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "a.txt"}, "call_a")]),
            reply(calls=[call("read_file", {"path": "b.txt"}, "call_b")]),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(Path(env[1].DATA_DIR) / "work"),
        transcript=[agent_transcript.user_turn("read and finish")],
        params={"temperature": 0.1},
        system_prompt="resume system prompt",
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "failed"
    assert "exceeded 2 turns" in (run.state.error or "")
    record = chat_store.get_agent_run(run.state.id)
    return record, run


def test_resume_route_builds_new_run_from_persisted_history(env, monkeypatch):
    client, _main, _config, pm = env
    pm.instances.append(FakeInstance(model_path="D:/models/demo.gguf"))
    record, old_run = _make_failed_run_with_history(env, monkeypatch)
    from core import agent_registry as registry

    captured: dict[str, Any] = {}

    class DummyRun:
        state = SimpleNamespace(id="run_resumed", status="running")

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(registry, "start_run", fake_start_run)
    response = client.post(f"/api/agent/runs/{record['id']}/resume", json={})
    assert response.status_code == 200, response.text
    assert response.json()["run_id"] == "run_resumed"
    assert captured["restarted_from"] == record["id"]
    assert captured["persist"] is True
    assert captured["conversation_id"] == record["conversation_id"]
    transcript = captured["transcript"]
    assert [turn.role for turn in transcript] == ["user", "assistant", "tool", "assistant", "tool"]
    assert transcript[-1].tool_call_id == "call_b"
    assert captured["root"] == record["config"]["root"]
    assert captured["params"] == {"temperature": 0.1}
    assert captured["system_prompt"] == "resume system prompt"

    # The old run and its transcript are not mutated by preparing the new run.
    after = chat_store.get_agent_run(record["id"])
    assert after["status"] == "failed"
    assert after["restarted_from"] is None
    assert after["ended_at"] == record["ended_at"]
    assert old_run.finished()

    # A second resume is refused because the first new run now references it.
    chat_store.upsert_agent_run(
        run_id="run_resumed",
        conversation_id=record["conversation_id"],
        status="running",
        started_at=time.time(),
        restarted_from=record["id"],
    )
    monkeypatch.setattr(registry, "start_run", fake_start_run)
    # DummyRun is not enough for the concurrency/superseded check; use persisted record check.
    second = client.post(f"/api/agent/runs/{record['id']}/resume", json={})
    assert second.status_code == 409, second.text


def test_resume_uses_the_conversations_rebound_model_not_the_old_runs_key(env, monkeypatch):
    """Resuming after a model switch must not carry the failed run's old key."""
    client, _main, _config, _pm = env
    record, _old_run = _make_failed_run_with_history(env, monkeypatch)
    conversation_id = record["conversation_id"]
    # The user rebinds the conversation to a manifest-less model (no key).
    switched = client.patch(
        f"/api/chats/{conversation_id}",
        json={"instance_id": None, "model": "D:/models/mimo.gguf", "model_key": None},
    )
    assert switched.status_code == 200, switched.text

    captured: dict[str, Any] = {}

    class DummyRun:
        state = SimpleNamespace(id="run_resumed_switch", status="running")

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    response = client.post(f"/api/agent/runs/{record['id']}/resume", json={})
    assert response.status_code == 200, response.text
    assert captured["instance"] is None
    assert captured["model_binding"] == "D:/models/mimo.gguf"
    assert captured["model_key"] is None


def test_resume_rejects_active_cancelled_and_missing_model_cases(env, monkeypatch):
    client, _main, config, _pm = env
    from core import agent_progress

    conversation = chat_store.create_conversation("resume reject")
    chat_store.append_message(conversation["id"], "user", "hello")
    # Superseded/done: directly persisted terminal record with no model source.
    chat_store.upsert_agent_run(
        run_id="run_done",
        conversation_id=conversation["id"],
        status="done",
        started_at=1.0,
        ended_at=2.0,
        error=None,
    )
    assert client.post("/api/agent/runs/run_done/resume", json={}).status_code == 409
    chat_store.upsert_agent_run(
        run_id="run_cancelled",
        conversation_id=conversation["id"],
        status="cancelled",
        started_at=2.0,
        ended_at=3.0,
        error=None,
    )
    assert client.post("/api/agent/runs/run_cancelled/resume", json={}).status_code == 409

    # Failed but no persisted transcript/message boundary: refused readably.
    chat_store.upsert_agent_run(
        run_id="run_empty_failed",
        conversation_id=conversation["id"],
        status="failed",
        started_at=3.0,
        ended_at=4.0,
        error="boom",
        config={"root": ROOT, "params": {}},
    )
    empty = client.post("/api/agent/runs/run_empty_failed/resume", json={})
    assert empty.status_code == 409
    assert "transcript" in empty.text.lower()

    # Failed with history but on-demand loading is disabled and no instance runs.
    monkeypatch.setitem(config.get_config(), "resident_max", 0)
    monkeypatch.setattr(agent_progress, "MAX_TURNS", 1)
    model = FakeModel([reply(calls=[call("read_file", {"path": "a.txt"})])])
    source = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=ROOT,
        transcript=[agent_transcript.user_turn("hello")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(source)
    assert source.state.status == "failed"
    refused = client.post(f"/api/agent/runs/{source.state.id}/resume", json={})
    assert refused.status_code == 409, refused.text
    assert "start the model" in refused.text.lower() or "on-demand" in refused.text.lower()


def test_resumed_run_continues_with_the_old_tool_turn_and_a_fresh_budget(env, monkeypatch):
    client, _main, _config, _pm = env
    _record, old_run = _make_failed_run_with_history(env, monkeypatch)
    # Build the transcript from the persisted rows, as the route does.
    monkeypatch.setattr(agent_progress, "MAX_TURNS", 24)
    record = chat_store.get_agent_run(old_run.state.id)
    detail = chat_store.get_conversation(record["conversation_id"])
    turns = []
    for message in detail["messages"]:
        if message["id"] > record["last_message_id"]:
            break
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
    model = FakeModel([reply(content="resumed and finished")])
    resumed = agent_registry.start_run(
        conversation_id=record["conversation_id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=record["config"]["root"],
        transcript=turns,
        params=record["config"]["params"],
        system_prompt=record["config"]["system_prompt"],
        client=model,
        permission_level="auto",
        persist=True,
        restarted_from=record["id"],
    )
    run_to_completion(resumed)
    assert resumed.state.status == "done"
    assert resumed.state.restarted_from == record["id"]
    first_request = model.seen[0]
    roles = [message["role"] for message in first_request]
    assert roles.count("tool") == 2
    assert roles[-1] == "tool"
    assert resumed.state.turns == 1  # fresh budget, not the old run's 2 used turns
    assert chat_store.get_agent_run(record["id"])["status"] == "failed"


# ---------------------------------------------------------------------------
# Phase 4 — one serial, read-only sub-agent, no second persisted transcript
# ---------------------------------------------------------------------------


def test_declared_tools_include_sub_agent_but_children_cannot_redeclare_it():
    from core import agent_declarations, agent_turn

    parent = agent_declarations.tool_declarations()
    names = [item["function"]["name"] for item in parent]
    assert "sub_agent" in names
    child_body = agent_turn.request_body(
        [agent_transcript.user_turn("hi")], {}, "", sub_agent_allowed=False
    )
    child_names = [item["function"]["name"] for item in child_body.get("tools", [])]
    assert "sub_agent" not in child_names


def test_parent_gets_only_the_childs_final_answer_in_its_log(env, tmp_path):
    _client, _main, _config, _pm = env
    root = tmp_path / "work"
    root.mkdir(exist_ok=True)
    (root / "data.txt").write_text("hello subagent", encoding="utf-8")
    conversation = chat_store.create_conversation("subagent demo")
    chat_store.append_message(conversation["id"], "user", "delegate reading")
    model = FakeModel(
        [
            reply(calls=[call("sub_agent", {"task": "read data.txt and report"}, "call_sub")]),
            reply(calls=[call("read_file", {"path": "data.txt"}, "child_read")]),
            reply(content="CHILD-FOUND: hello subagent"),
            reply(content="PARENT-SUMMARY: hello subagent"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(root),
        transcript=[agent_transcript.user_turn("delegate reading")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    assert len(model.seen) == 4

    # Parent log carries the sub-agent call and its final answer, then parent summary.
    parent_roles = [turn.role for turn in run.state.transcript]
    assert parent_roles == ["user", "assistant", "tool", "assistant"]
    tool_result = next(turn for turn in run.state.transcript if turn.role == "tool")
    assert "CHILD-FOUND: hello subagent" in tool_result.content
    assert "PARENT-SUMMARY" in run.state.transcript[-1].content
    # Child request starts with a compact task, not the parent's full history.
    child_request = model.seen[1]
    assert any("read data.txt and report" in str(msg.get("content", "")) for msg in child_request)
    assert not any("PARENT-SUMMARY" in str(msg.get("content", "")) for msg in child_request)
    # Only the parent's rows are persisted; child_read never enters chats.db.
    stored = chat_store.get_conversation(conversation["id"])["messages"]
    assert [row["role"] for row in stored] == ["user", "assistant", "tool", "assistant"]
    assert all("child_read" not in str(row.get("stats", "")) for row in stored)


def test_sub_agent_is_read_only_and_cannot_spawn_a_grandchild(env, tmp_path):
    _client, _main, _config, _pm = env
    root = tmp_path / "work"
    root.mkdir(exist_ok=True)
    conversation = chat_store.create_conversation("subagent safety")
    model = FakeModel(
        [
            reply(calls=[call("sub_agent", {"task": "do damage"}, "call_sub")]),
            # Child tries both a write and recursion; both must be refused.
            reply(
                calls=[
                    call("write_file", {"path": "owned.txt", "content": "bad"}, "child_write"),
                    call("sub_agent", {"task": "grandchild"}, "child_grandchild"),
                ]
            ),
            reply(content="CHILD: refused both"),
            reply(content="PARENT: nothing changed"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(root),
        transcript=[agent_transcript.user_turn("try")],
        params={},
        client=model,
        permission_level="auto",
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    assert not (root / "owned.txt").exists(), "read-only child wrote a file"
    assert len(model.seen) == 4, "a grandchild was started despite depth limit"
    # Both child calls got paired refusals in the child's (non-persisted) transcript.
    child_history = model.seen[2]
    tool_messages = [message for message in child_history if message["role"] == "tool"]
    assert len(tool_messages) == 2
    assert all("not" in str(message["content"]).lower() or "refus" in str(message["content"]).lower() for message in tool_messages)


def test_sub_agent_tool_requires_parent_approval_when_the_dial_asks(env, tmp_path, monkeypatch):
    from core import agent_preview, tool_permissions

    preview = agent_preview.describe("sub_agent", {"task": "x"}, str(tmp_path), "request")
    assert preview["ok"] is True
    assert preview["risk"] == "high"
    assert agent_batch.needs_approval("sub_agent") is True
    assert tool_permissions.requires_approval(
        "request", tool="sub_agent", risk="high", is_write=True
    ) is True

    # With a denied approval the parent never starts a child model call.
    conversation = chat_store.create_conversation("subagent approval")
    model = FakeModel(
        [
            reply(calls=[call("sub_agent", {"task": "read"}, "call_sub")]),
            reply(content="parent saw denial"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(tmp_path),
        transcript=[agent_transcript.user_turn("delegate")],
        params={},
        client=model,
        permission_level="request",
    )
    wait_for(lambda: bool(agent_approvals.get_registry().pending_for_run(run.state.id)))
    request = agent_approvals.get_registry().pending_for_run(run.state.id)[0]
    assert agent_approvals.get_registry().resolve(request.id, "deny") is True
    run_to_completion(run)
    assert run.state.status == "done"
    assert len(model.seen) == 2, "a child model request ran after the approval was denied"


# ---------------------------------------------------------------------------
# Phase 6 — explicit model binding through residency, no ghost running run
# ---------------------------------------------------------------------------


def test_worker_acquires_an_explicit_model_through_residency(env, monkeypatch):
    _client, _main, _config, _pm = env
    from core import process_manager

    loaded = FakeInstance(instance_id="inst_loaded", model_path="D:/models/demo.gguf")
    pm = FakePM([loaded])
    monkeypatch.setattr(process_manager, "get_process_manager", lambda: pm)
    monkeypatch.setattr(
        model_residency,
        "acquire",
        lambda hint: model_residency.ResidencyHandle(
            instance_id="inst_loaded", model_path=hint, owned=True, name="demo"
        ),
    )
    starts: list[str] = []
    ends: list[str] = []
    monkeypatch.setattr(model_residency, "begin_use", lambda instance_id: starts.append(instance_id))
    monkeypatch.setattr(model_residency, "end_use", lambda instance_id: ends.append(instance_id))

    conversation = chat_store.create_conversation("bound model")
    model = FakeModel([reply(content="loaded and ran")])
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="",
        instance=None,
        model_binding="D:/models/demo.gguf",
        model_key="demo",
        root=ROOT,
        transcript=[agent_transcript.user_turn("go")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    assert run.state.instance_id == "inst_loaded"
    assert run.state.instance is loaded
    assert starts == ["inst_loaded"]
    assert ends == ["inst_loaded"]
    record = chat_store.get_agent_run(run.state.id)
    assert record["status"] == "done"
    assert record["config"]["model_binding"] == "D:/models/demo.gguf"
    assert record["config"]["model_key"] == "demo"


def test_failed_residency_acquire_leaves_no_ghost_running_run(env, monkeypatch):
    _client, _main, _config, _pm = env
    monkeypatch.setattr(
        model_residency,
        "acquire",
        lambda hint: (_ for _ in ()).throw(model_residency.ResidencyError("model file was not found: D:/missing.gguf")),
    )
    starts: list[str] = []
    ends: list[str] = []
    monkeypatch.setattr(model_residency, "begin_use", lambda instance_id: starts.append(instance_id))
    monkeypatch.setattr(model_residency, "end_use", lambda instance_id: ends.append(instance_id))
    conversation = chat_store.create_conversation("missing model")
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="",
        instance=None,
        model_binding="D:/missing.gguf",
        root=ROOT,
        transcript=[agent_transcript.user_turn("go")],
        params={},
        client=FakeModel([]),
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "failed"
    assert "not found" in (run.state.error or "")
    record = chat_store.get_agent_run(run.state.id)
    assert record["status"] == "failed", "failed acquire left a ghost running record"
    assert record["ended_at"] is not None
    assert starts == [] and ends == []


def test_start_route_accepts_conversation_model_binding_without_instance(env, monkeypatch):
    client, _main, config, _pm = env
    conversation = chat_store.create_conversation(
        "bound route",
        instance_id=None,
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    captured: dict[str, Any] = {}

    class DummyRun:
        state = SimpleNamespace(id="run_bound", status="running")

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "root": ROOT,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200, response.text
    assert captured["instance"] is None
    assert captured["model_binding"] == "D:/models/demo.gguf"
    assert captured["model_key"] == "demo"

    # No instance and no bound model is still a clear 400.
    unbound = chat_store.create_conversation("unbound")
    missing = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": unbound["id"],
            "root": ROOT,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert missing.status_code == 400
    assert "instance_id is required" in missing.text

    # Bound model with on-demand loading disabled is refused before a run starts.
    monkeypatch.setitem(config.get_config(), "resident_max", 0)
    refused = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "root": ROOT,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert refused.status_code == 409
    assert "start the model" in refused.text.lower() or "on-demand" in refused.text.lower()


def test_switching_a_conversation_model_binding_drives_the_next_run(env, monkeypatch):
    """The persisted conversation row is the authority for the next run.

    Reproduces the user's report: conversation A was created while Ling was
    running and kept that instance/model forever. After the user starts MiMo and
    switches the conversation's binding, a stale page (old instance/model in its
    request) must not get the old model back: naming the old instance is refused,
    and a binding-only request resolves to the newly stored model.
    """
    client, _main, _config, pm = env

    ling = FakeInstance("inst_ling", "D:/models/ling.gguf")
    ling.model_key = "ling"
    mimo = FakeInstance("inst_mimo", "D:/models/mimo.gguf")
    mimo.model_key = "mimo"
    pm.instances = [ling, mimo]
    conversation = chat_store.create_conversation(
        "switch models",
        instance_id="inst_ling",
        model="D:/models/ling.gguf",
        model_key="ling",
    )

    switched = client.patch(
        f"/api/chats/{conversation['id']}",
        json={
            "instance_id": "inst_mimo",
            "model": "D:/models/mimo.gguf",
            "model_key": "mimo",
        },
    )
    assert switched.status_code == 200, switched.text
    body = switched.json()
    assert (body["instance_id"], body["model"], body["model_key"]) == (
        "inst_mimo",
        "D:/models/mimo.gguf",
        "mimo",
    )

    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_switch", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)

    # 1. A stale tab that still names Ling's instance is refused readably instead
    #    of silently running the previous model in the rebound conversation.
    stale_instance = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst_ling",
            "model": "D:/models/ling.gguf",
            "model_key": "ling",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert stale_instance.status_code == 409, stale_instance.text
    assert "the bound model does not match the running instance" in stale_instance.text
    assert captured == []

    # 2. A stale binding-only request (old model, no instance) resolves to the
    #    conversation's newly stored model rather than the old one from the body.
    stale_binding = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "model": "D:/models/ling.gguf",
            "model_key": "ling",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert stale_binding.status_code == 200, stale_binding.text
    # P2-4: an already-running chat instance for the bound model is reused
    # directly (without waiting on residency/on-demand gating).
    assert captured[-1]["instance"] is mimo
    assert captured[-1]["model_binding"] == "D:/models/mimo.gguf"
    assert captured[-1]["model_key"] == "mimo"

    # 3. The new target the page sends after the switch is accepted and named.
    fresh = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst_mimo",
            "model": "D:/models/mimo.gguf",
            "model_key": "mimo",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert fresh.status_code == 200, fresh.text
    assert captured[-1]["instance"] is mimo
    assert captured[-1]["model_binding"] == "D:/models/mimo.gguf"
    assert captured[-1]["model_key"] == "mimo"

    # Old instance was not killed by a switch: only the user's stop does that.
    assert ling in pm.instances
    pm.instances = []


def test_switching_to_an_on_demand_model_clears_old_instance_and_runs_by_binding(env, monkeypatch):
    client, _main, _config, pm = env

    ling = FakeInstance("inst_ling", "D:/models/ling.gguf")
    ling.model_key = "ling"
    pm.instances = [ling]
    conversation = chat_store.create_conversation(
        "on demand switch",
        instance_id="inst_ling",
        model="D:/models/ling.gguf",
        model_key="ling",
    )
    # The library model is not running: the switch clears the instance id and
    # leaves only the model binding for residency to acquire.
    switched = client.patch(
        f"/api/chats/{conversation['id']}",
        json={"instance_id": None, "model": "D:/models/mimo.gguf", "model_key": "mimo"},
    )
    assert switched.status_code == 200, switched.text
    stored = switched.json()
    assert stored["instance_id"] is None
    assert (stored["model"], stored["model_key"]) == ("D:/models/mimo.gguf", "mimo")
    # Nothing in the PATCH stops the old instance.
    assert pm.instances == [ling]

    captured: dict[str, Any] = {}

    class DummyRun:
        state = SimpleNamespace(id="run_resident", status="running")

    def fake_start_run(**kwargs):
        captured.update(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            # A stale page may still send the old instance; it must not win over
            # the stored binding.
            "instance_id": "inst_ling",
            "model": "D:/models/ling.gguf",
            "model_key": "ling",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    # The old instance does not match the stored model, so the request is refused
    # rather than answered by Ling.
    assert response.status_code == 409, response.text
    # The page's real post-switch target carries no instance at all.
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200, response.text
    assert captured["instance"] is None
    assert captured["model_binding"] == "D:/models/mimo.gguf"
    assert captured["model_key"] == "mimo"
    pm.instances = []


def test_run_binding_prefers_stored_key_and_never_imports_another_models_key(env, monkeypatch):
    client, _main, _config, _pm = env
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_key", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    # Legacy row: path stored without a key. A matching request may supply it.
    no_key = chat_store.create_conversation("no key", model="D:/models/ling.gguf")
    client.post(
        "/api/agent/runs",
        json={
            "conversation_id": no_key["id"],
            "model": "D:/models/ling.gguf",
            "model_key": "ling-key",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert captured[-1]["model_binding"] == "D:/models/ling.gguf"
    assert captured[-1]["model_key"] == "ling-key"
    # A request naming a *different* model's key must not attach that key to the
    # stored path.
    other = chat_store.create_conversation("no key other", model="D:/models/ling.gguf")
    client.post(
        "/api/agent/runs",
        json={
            "conversation_id": other["id"],
            "model": "D:/models/mimo.gguf",
            "model_key": "mimo-key",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert captured[-1]["model_binding"] == "D:/models/ling.gguf"
    assert captured[-1]["model_key"] is None


def test_resume_instance_lookup_rejects_a_different_manifest_key(env):
    _client, _main, _config, pm = env
    from api import agent as agent_api

    ling = FakeInstance("inst_ling", "D:/models/ling.gguf")
    ling.model_key = "ling-key"
    pm.instances = [ling]
    assert agent_api._running_instance_for_model("inst_ling", "D:/models/ling.gguf", "ling-key") is ling
    assert agent_api._running_instance_for_model("inst_ling", "D:/models/ling.gguf", "variant-key") is None
    assert agent_api._running_instance_for_model(None, "D:/models/ling.gguf", "ling-key") is ling
    assert agent_api._running_instance_for_model("inst_ling", "D:/models/mimo.gguf", "ling-key") is None
    pm.instances = []


# ---------------------------------------------------------------------------
# Phase 5 wiring — artifact metadata reaches tool rows, events, and HTTP read
# ---------------------------------------------------------------------------


def test_run_command_artifact_is_wired_into_tool_result_and_cache_status(env, tmp_path):
    client, _main, _config, _pm = env
    root = tmp_path / "work"
    root.mkdir(exist_ok=True)
    script = "print(''.join('line-%05d-' % i + 'x'*48 + '\\n' for i in range(2000)))"
    conversation = chat_store.create_conversation("artifact command")
    model = FakeModel(
        [
            reply(
                calls=[
                    call(
                        "run_command",
                        {"argv": [sys.executable, "-c", script], "timeout_seconds": 30},
                        "call_artifact",
                    )
                ]
            ),
            reply(content="artifact done"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(root),
        transcript=[agent_transcript.user_turn("produce lines")],
        params={},
        client=model,
        # `sys.executable` is outside the temporary project root; the full level
        # is the explicit product path for running an absolute external program
        # without an approval card in this offline test.
        permission_level="full",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    assert len(model.seen) == 2
    messages = chat_store.get_conversation(conversation["id"])["messages"]
    tool_row = next(message for message in messages if message["role"] == "tool")
    artifact = tool_row["stats"]["artifact"]
    assert artifact["tool"] == "run_command"
    assert artifact["call_id"] == "call_artifact"
    assert artifact["truncated"] is False
    assert artifact["bytes"] >= 2000 * 55
    # The model-facing row remains bounded, while the artifact has the full log.
    assert len(tool_row["content"]) <= 20000
    response = client.get(f"/api/agent/artifacts/{artifact['id']}")
    assert response.status_code == 200, response.text
    body = response.content
    assert len(body) == artifact["bytes"]
    import hashlib

    assert hashlib.sha256(body).hexdigest() == artifact["sha256"]
    assert body.count(b"\n") >= 1999
    assert b"line-00000-" in body and b"line-01999-" in body
    status = client.get("/api/agent/cache/status")
    assert status.status_code == 200
    assert status.json()["artifact_count"] >= 1
    assert status.json()["used_bytes"] >= artifact["bytes"]


def test_previous_round_agent_tables_are_migrated_additively(env):
    """A chats.db created by the previous round must gain the new columns/table
    without dropping existing run rows or conversation history."""
    import sqlite3

    _client, _main, _config, _pm = env
    conversation = chat_store.create_conversation("legacy agent db")
    chat_store.append_message(conversation["id"], "user", "keep me")
    chat_store.upsert_agent_run(
        run_id="run_legacy",
        conversation_id=conversation["id"],
        status="done",
        started_at=1.0,
        ended_at=2.0,
    )
    chat_store.init_db()
    with sqlite3.connect(str(chat_store._db_path())) as conn:
        conn.execute("DROP TABLE agent_notifications")
        conn.execute("DROP TABLE agent_runs")
        conn.execute(
            """
            CREATE TABLE agent_runs (
                id TEXT PRIMARY KEY,
                conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                error TEXT,
                turns INTEGER NOT NULL DEFAULT 0,
                tool_calls INTEGER NOT NULL DEFAULT 0,
                started_at REAL NOT NULL,
                ended_at REAL,
                restarted_from TEXT,
                plan_json TEXT,
                plan_updated_at REAL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO agent_runs (id, conversation_id, status, started_at, ended_at, updated_at) "
            "VALUES (?, ?, 'done', 1.0, 2.0, 2.0)",
            ("run_legacy", conversation["id"]),
        )
    chat_store._initialized_paths.discard(str(chat_store._db_path()))
    chat_store.init_db()
    migrated = chat_store.get_agent_run("run_legacy")
    assert migrated is not None and migrated["status"] == "done"
    assert migrated["last_message_id"] is None and migrated["config"] is None
    notes = chat_store.list_agent_notifications()
    assert any(note["run_id"] == "run_legacy" and note["kind"] == "done" for note in notes)
    messages = chat_store.get_conversation(conversation["id"])["messages"]
    assert any(message["content"] == "keep me" for message in messages)


def test_truncated_text_tool_result_is_retained_as_an_artifact(env, tmp_path):
    _client, _main, _config, _pm = env
    root = tmp_path / "work"
    root.mkdir(exist_ok=True)
    (root / "long.txt").write_text("alpha-beta-" * 4000, encoding="utf-8")
    conversation = chat_store.create_conversation("artifact text")
    model = FakeModel(
        [
            reply(calls=[call("read_file", {"path": "long.txt"}, "call_text")]),
            reply(content="read summary"),
        ]
    )
    run = agent_registry.start_run(
        conversation_id=conversation["id"],
        instance_id="inst",
        instance=FakeInstance(),
        root=str(root),
        transcript=[agent_transcript.user_turn("read it")],
        params={},
        client=model,
        permission_level="auto",
        persist=True,
    )
    run_to_completion(run)
    assert run.state.status == "done", run.state.error
    messages = chat_store.get_conversation(conversation["id"])["messages"]
    tool_row = next(message for message in messages if message["role"] == "tool")
    artifact = tool_row["stats"]["artifact"]
    assert artifact["tool"] == "read_file"
    assert artifact["call_id"] == "call_text"
    assert len(tool_row["content"]) <= 20000
    from core import agent_artifacts

    stored = agent_artifacts.read_artifact(artifact["id"])
    assert stored is not None
    # Non-command tools retain the full serialized tool result (here the
    # read_file object), not just the raw file body the model sees after
    # truncation. The complete long value is present in that result.
    assert b"alpha-beta-" * 4000 in stored["content"]


# ---------------------------------------------------------------------------
# Audit P1-04: resumable contract for failed runs without a durable boundary
# ---------------------------------------------------------------------------


def test_resumable_flag_and_retry_contract_for_null_boundary_runs(env, monkeypatch):
    client, _main, _config, pm = env
    pm.instances.append(FakeInstance("inst", "D:/models/demo.gguf"))
    conversation = chat_store.create_conversation(
        "first turn failed",
        instance_id="inst",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    chat_store.upsert_agent_run(
        run_id="run_first_turn_null_boundary",
        conversation_id=conversation["id"],
        status="failed",
        started_at=100.0,
        ended_at=101.0,
        error="model returned 400",
        last_message_id=None,
        config={"root": "", "params": {}},
    )
    listed = client.get(
        "/api/agent/runs",
        params={"conversation_id": conversation["id"], "active_only": "false"},
    )
    assert listed.status_code == 200, listed.text
    summary = next(
        item for item in listed.json()["runs"] if item["id"] == "run_first_turn_null_boundary"
    )
    assert summary["last_message_id"] is None
    assert summary["resumable"] is False

    detail = client.get("/api/agent/runs/run_first_turn_null_boundary")
    assert detail.status_code == 200, detail.text
    assert detail.json()["last_message_id"] is None
    assert detail.json()["resumable"] is False

    refused = client.post("/api/agent/runs/run_first_turn_null_boundary/resume", json={})
    assert refused.status_code == 409
    assert "transcript" in refused.text.lower()

    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_retry", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    retried = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "please answer this now"}],
        },
    )
    assert retried.status_code == 200, retried.text
    assert retried.json()["run_id"] == "run_retry"
    assert isinstance(retried.json()["user_message_id"], int)
    assert captured[-1]["conversation_id"] == conversation["id"]

    # A failed run that does have a durable boundary stays resumable.
    boundary = retried.json()["user_message_id"]
    chat_store.upsert_agent_run(
        run_id="run_failed_with_boundary",
        conversation_id=conversation["id"],
        status="failed",
        started_at=200.0,
        ended_at=201.0,
        error="model boom",
        last_message_id=boundary,
        config={"root": "", "params": {}},
    )
    listed2 = client.get(
        "/api/agent/runs",
        params={"conversation_id": conversation["id"], "active_only": "false"},
    ).json()["runs"]
    summary2 = next(item for item in listed2 if item["id"] == "run_failed_with_boundary")
    assert summary2["last_message_id"] == boundary
    assert summary2["resumable"] is True
    resumed = client.post("/api/agent/runs/run_failed_with_boundary/resume", json={})
    assert resumed.status_code == 200, resumed.text

    # A successor run makes the old failed run non-resumable (already resumed).
    chat_store.upsert_agent_run(
        run_id="run_successor",
        conversation_id=conversation["id"],
        status="running",
        started_at=300.0,
        restarted_from="run_failed_with_boundary",
    )
    listed3 = client.get(
        "/api/agent/runs",
        params={"conversation_id": conversation["id"], "active_only": "false"},
    ).json()["runs"]
    summary3 = next(item for item in listed3 if item["id"] == "run_failed_with_boundary")
    assert summary3["resumable"] is False


def _unanswered_tool_call_messages(conversation_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    user = chat_store.append_message(conversation_id, "user", "read this")
    assistant = chat_store.append_message(
        conversation_id,
        "assistant",
        "checking the file",
        stats={
            "tool_calls": [
                {
                    "id": "call_unanswered",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path": "a.txt"}',
                    },
                }
            ]
        },
    )
    return user, assistant


def test_resumable_reflects_transcript_recoverability_not_only_boundary(env):
    client, _main, _config, _pm = env
    conversation = chat_store.create_conversation(
        "resumable transcript",
        instance_id="inst",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    user, assistant = _unanswered_tool_call_messages(conversation["id"])

    # Failed run whose boundary is an assistant row with an unanswered tool
    # call: /resume refuses it, so the summary/detail must not offer resume.
    chat_store.upsert_agent_run(
        run_id="run_unanswered",
        conversation_id=conversation["id"],
        status="failed",
        started_at=100.0,
        ended_at=101.0,
        error="boom",
        last_message_id=assistant["id"],
        config={"root": "", "params": {}},
    )
    listed = client.get(
        "/api/agent/runs",
        params={"conversation_id": conversation["id"], "active_only": "false"},
    )
    assert listed.status_code == 200, listed.text
    summary = next(
        item for item in listed.json()["runs"] if item["id"] == "run_unanswered"
    )
    assert summary["resumable"] is False
    detail = client.get("/api/agent/runs/run_unanswered")
    assert detail.status_code == 200, detail.text
    assert detail.json()["resumable"] is False
    refused = client.post("/api/agent/runs/run_unanswered/resume", json={})
    assert refused.status_code == 409
    assert "unanswered tool calls" in refused.text.lower()

    # A valid prefix ending at the user row is still resumable.
    chat_store.upsert_agent_run(
        run_id="run_valid_prefix",
        conversation_id=conversation["id"],
        status="failed",
        started_at=110.0,
        ended_at=111.0,
        error="boom",
        last_message_id=user["id"],
        config={"root": "", "params": {}},
    )
    valid = client.get("/api/agent/runs/run_valid_prefix")
    assert valid.status_code == 200, valid.text
    assert valid.json()["resumable"] is True

    # An integer boundary that covers no persisted message is also unresumable.
    chat_store.upsert_agent_run(
        run_id="run_bad_boundary",
        conversation_id=conversation["id"],
        status="failed",
        started_at=120.0,
        ended_at=121.0,
        error="boom",
        last_message_id=0,
        config={"root": "", "params": {}},
    )
    bad = client.get("/api/agent/runs/run_bad_boundary")
    assert bad.status_code == 200, bad.text
    assert bad.json()["resumable"] is False
    bad_resume = client.post("/api/agent/runs/run_bad_boundary/resume", json={})
    assert bad_resume.status_code == 409


def test_live_snapshot_resumable_uses_transcript_validation(env, monkeypatch):
    client, _main, _config, _pm = env

    conversation = chat_store.create_conversation(
        "live resumable",
        instance_id="inst",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    user, assistant = _unanswered_tool_call_messages(conversation["id"])
    current: dict[str, Any] = {
        "id": "run_live",
        "conversation_id": conversation["id"],
        "status": "failed",
        "last_message_id": assistant["id"],
        "events": [],
    }

    def fake_get_run(run_id: str):
        if run_id != "run_live":
            return None
        snapshot = dict(current)
        state = SimpleNamespace(as_snapshot=lambda: dict(snapshot))
        return SimpleNamespace(state=state)

    monkeypatch.setattr(agent_registry, "get_run", fake_get_run)
    bad = client.get("/api/agent/runs/run_live")
    assert bad.status_code == 200, bad.text
    assert bad.json()["resumable"] is False

    current["last_message_id"] = user["id"]
    good = client.get("/api/agent/runs/run_live")
    assert good.status_code == 200, good.text
    assert good.json()["resumable"] is True


# ---------------------------------------------------------------------------
# Audit P1-03: replaced_by chain resolution in the agent API
# ---------------------------------------------------------------------------


def _set_status(instance: FakeInstance, status_value: str) -> None:
    from core.process_manager import InstanceStatus

    instance.status = getattr(InstanceStatus, status_value.upper())


def test_run_and_resume_resolve_replaced_by_chain_to_the_running_tail(env, monkeypatch):
    client, _main, _config, pm = env
    old = FakeInstance("old", "D:/models/demo.gguf")
    old.model_key = "demo"
    _set_status(old, "stopped")
    new = FakeInstance("new", "D:/models/demo.gguf")
    new.model_key = "demo"
    new.started_at = 2.0
    old.replaced_by = "new"
    pm.instances = [old, new]
    conversation = chat_store.create_conversation(
        "chain follow",
        instance_id="old",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_chain", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    started = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "old",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert started.status_code == 200, started.text
    assert captured[-1]["instance"] is new
    assert captured[-1]["instance_id"] == "new"

    # If the replacement tail is not running, the old id fails with a clear 409.
    _set_status(new, "stopped")
    stopped = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "old",
            "messages": [{"role": "user", "content": "again"}],
        },
    )
    assert stopped.status_code == 409, stopped.text
    assert "not running" in stopped.text.lower()

    # Resume resolves the same chain for the conversation's preferred instance.
    _set_status(new, "running")
    msg = chat_store.append_message(conversation["id"], "user", "resume me")
    chat_store.upsert_agent_run(
        run_id="run_chain_failed",
        conversation_id=conversation["id"],
        status="failed",
        started_at=10.0,
        ended_at=11.0,
        error="boom",
        last_message_id=msg["id"],
        config={"root": "", "params": {}},
    )
    resumed = client.post("/api/agent/runs/run_chain_failed/resume", json={})
    assert resumed.status_code == 200, resumed.text
    assert captured[-1]["instance"] is new


def test_run_rejects_a_replaced_chain_that_changed_model(env, monkeypatch):
    client, _main, _config, pm = env
    old = FakeInstance("old", "D:/models/model_a.gguf")
    old.model_key = "a"
    _set_status(old, "stopped")
    new = FakeInstance("new", "D:/models/model_b.gguf")
    new.model_key = "b"
    old.replaced_by = "new"
    pm.instances = [old, new]
    conversation = chat_store.create_conversation(
        "chain model mismatch",
        instance_id="old",
        model="D:/models/model_a.gguf",
        model_key="a",
    )
    monkeypatch.setattr(
        agent_registry,
        "start_run",
        lambda **kwargs: SimpleNamespace(
            state=SimpleNamespace(id="run_unused", status="running")
        ),
    )
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "old",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# Audit P2-1 / P2-4 / P2-5 / P2-2: chat-capable instances, residency order,
# local model keys, legacy bindings
# ---------------------------------------------------------------------------


def test_run_rejects_a_non_chat_instance_and_resume_skips_embedding_instances(
    env, monkeypatch
):
    client, _main, _config, pm = env
    embedding = FakeInstance("emb", "D:/models/demo.gguf")
    embedding.model_key = "demo"
    embedding.is_serving_model = False
    chat = FakeInstance("chat", "D:/models/demo.gguf")
    chat.model_key = "demo"
    pm.instances = [embedding, chat]  # embedding sorts first, as in the audit
    conversation = chat_store.create_conversation(
        "chat capable",
        instance_id="chat",
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_capable", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    refused = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "emb",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert refused.status_code == 409, refused.text
    assert "chat-capable" in refused.text.lower()

    accepted = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "chat",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert captured[-1]["instance"] is chat

    # Resume's preferred lookup must skip the embedding instance and pick chat.
    msg = chat_store.append_message(conversation["id"], "user", "resume")
    chat_store.upsert_agent_run(
        run_id="run_resume_embedding",
        conversation_id=conversation["id"],
        status="failed",
        started_at=20.0,
        ended_at=21.0,
        error="boom",
        last_message_id=msg["id"],
        config={
            "root": "",
            "params": {},
            "instance_id": "emb",
            "model_binding": "D:/models/demo.gguf",
            "model_key": "demo",
        },
    )
    resumed = client.post("/api/agent/runs/run_resume_embedding/resume", json={})
    assert resumed.status_code == 200, resumed.text
    assert captured[-1]["instance"] is chat


def test_run_reuses_a_running_chat_instance_even_when_resident_max_is_zero(
    env, monkeypatch
):
    client, _main, config, pm = env
    running = FakeInstance("inst_running", "D:/models/demo.gguf")
    running.model_key = "demo"
    pm.instances = [running]
    conversation = chat_store.create_conversation(
        "resident zero reuse",
        instance_id=None,
        model="D:/models/demo.gguf",
        model_key="demo",
    )
    monkeypatch.setitem(config.get_config(), "resident_max", 0)
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_reuse", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    reused = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert reused.status_code == 200, reused.text
    assert captured[-1]["instance"] is running
    assert captured[-1]["instance_id"] == "inst_running"

    # With no running instance at all the disabled on-demand path still 409s.
    pm.instances = []
    refused = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "messages": [{"role": "user", "content": "again"}],
        },
    )
    assert refused.status_code == 409, refused.text
    assert "on-demand" in refused.text.lower() or "start the model" in refused.text.lower()


def test_local_model_keys_compare_case_and_slash_insensitively_but_manifest_keys_are_exact(
    env, monkeypatch
):
    from api import agent as agent_api

    client, _main, _config, pm = env
    instance = FakeInstance("inst_local", "D:/models/demo.gguf")
    instance.model_key = "local:D:\\models\\demo.gguf"
    pm.instances = [instance]
    conversation = chat_store.create_conversation(
        "local key",
        instance_id="inst_local",
        model="d:/models/demo.gguf",
        model_key="local:d:/models/demo.gguf",
    )
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_local_key", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    accepted = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst_local",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert captured[-1]["instance"] is instance

    # Manifest (non-local) keys still distinguish two variants of the same file.
    chat_store.update_conversation(
        conversation["id"],
        {
            "model": "D:/models/demo.gguf",
            "model_key": "variant-a",
        },
    )
    instance.model_key = "variant-b"
    refused = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "inst_local",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert refused.status_code == 409, refused.text
    assert "does not match" in refused.text.lower()

    # Resume/model lookup compares local keys through the same canonical path.
    instance.model_key = "local:D:\\models\\demo.gguf"
    assert (
        agent_api._running_instance_for_model(
            None, "d:/models/demo.gguf", "local:d:/models/demo.gguf"
        )
        is instance
    )
    assert (
        agent_api._running_instance_for_model(
            None, "D:/models/demo.gguf", "local:d:\\models\\demo.gguf"
        )
        is instance
    )
    assert (
        agent_api._model_keys_conflict(
            "local:d:/models/demo.gguf/",
            "local:D:\\models\\demo.gguf",
            path_matched=True,
        )
        is False
    )


def test_legacy_empty_model_conversation_derives_validates_and_persists_binding(
    env, monkeypatch
):
    client, _main, _config, pm = env
    old_b = FakeInstance("b1", "D:/models/model_b.gguf")
    old_b.model_key = "key_b"
    _set_status(old_b, "stopped")
    old_b.replaced_by = "b2"
    a2 = FakeInstance("a2", "D:/models/model_a.gguf")
    a2.model_key = "key_a"
    b2 = FakeInstance("b2", "D:/models/model_b.gguf")
    b2.model_key = "key_b"
    pm.instances = [old_b, a2, b2]
    conversation = chat_store.create_conversation(
        "legacy empty model",
        instance_id="b1",
        model=None,
        model_key=None,
    )
    assert not conversation.get("model")
    captured: list[dict[str, Any]] = []

    class DummyRun:
        state = SimpleNamespace(id="run_legacy", status="running")

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return DummyRun()

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    # A blind pick from another model must not answer in this legacy conversation.
    wrong = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "a2",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert wrong.status_code == 409, wrong.text
    assert "does not match" in wrong.text.lower()
    assert not chat_store.get_conversation(conversation["id"]).get("model")

    # The stored legacy instance's model (model_b) is derived and persisted.
    accepted = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "b1",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert captured[-1]["instance"] is b2  # b1 stopped -> replaced_by b2
    stored = chat_store.get_conversation(conversation["id"])
    assert stored["model"] == "D:/models/model_b.gguf"
    assert stored["model_key"] == "key_b"

    # A later run no longer silently accepts another model's running instance.
    polite = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation["id"],
            "instance_id": "a2",
            "messages": [{"role": "user", "content": "again"}],
        },
    )
    assert polite.status_code == 409, polite.text
