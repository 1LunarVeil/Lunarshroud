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
