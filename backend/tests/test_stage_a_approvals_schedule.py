"""Stage A A2 tests: approval registry/routes/batch behaviour and Once run_at schedules."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

import pytest
from api import agent as agent_api
from api import scheduled as scheduled_api
from core import agent_approvals, agent_batch, agent_state, chat_store, schedule_rules, task_runner
from fastapi import FastAPI
from fastapi.testclient import TestClient
from storage import scheduled_tasks_db as store


@pytest.fixture()
def registry():
    reg = agent_approvals.ApprovalRegistry(timeout_seconds=1.0)
    agent_approvals.set_registry(reg)
    yield reg
    agent_approvals.set_registry(None)


@pytest.fixture()
def agent_client(registry, monkeypatch):
    known = {"run_1": object(), "run_2": object()}

    from core import agent_registry

    monkeypatch.setattr(agent_registry, "get_run", lambda rid: known.get(rid))
    app = FastAPI()
    app.include_router(agent_api.router)
    return TestClient(app)


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "call_" + uuid.uuid4().hex[:10],
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def test_to_dict_carries_real_arguments_and_preview_risk(registry):
    args = {"path": "a.txt", "content": "real-body"}
    preview = {"ok": True, "risk": "write", "summary": "write a.txt", "path": "D:/x/a.txt"}
    req = registry.register("run_1", "write_file", args, preview, conversation_id="conv1")
    payload = req.to_dict()
    assert payload["approval_id"] == req.id
    assert payload["run_id"] == "run_1"
    assert payload["arguments"] == args
    assert payload["preview"]["risk"] == "write"
    assert "preview" in payload and payload["preview"]["summary"] == "write a.txt"


def test_approval_scope_preserves_argv_case_and_resolve_with_info_downgrade(registry):
    p_upper = {"argv": ["npm", "run", "--Config"]}
    p_lower = {"argv": ["npm", "run", "--config"]}
    assert agent_approvals.approval_scope(p_upper) != agent_approvals.approval_scope(p_lower)

    # web_search has no path/argv -> allow_session degrades to allow_once
    web = registry.register("run_1", "web_search", {"query": "x"}, {"ok": True, "risk": "high", "summary": "search"})
    info = registry.resolve_with_info(web.id, "allow_session")
    assert info == {"applied_decision": "allow_once", "scope_remembered": False}
    assert web.decision == "allow_once"
    assert registry.resolve_with_info(web.id, "deny") is None

    # write_file with path but high risk: exact scope remembered, no conversation trust
    bat = registry.register(
        "run_1",
        "write_file",
        {"path": "x.bat"},
        {"ok": True, "risk": "high", "path": "D:/x/x.bat"},
        conversation_id="conv1",
    )
    info2 = registry.resolve_with_info(bat.id, "allow_session")
    assert info2["applied_decision"] == "allow_session"
    assert info2["scope_remembered"] is True
    assert registry.session_allows("run_1", "write_file", bat.preview) is True
    assert registry.conversation_allows("conv1", "write_file", bat.preview) is False

    # Ordinary write with conversation_id enters conversation trust, cleared per conversation
    doc = registry.register(
        "run_1",
        "edit_file",
        {"path": "a.txt"},
        {"ok": True, "risk": "write", "path": "D:/x/a.txt"},
        conversation_id="conv1",
    )
    registry.resolve_with_info(doc.id, "allow_session")
    assert registry.conversation_allows("conv1", "edit_file", doc.preview) is True
    assert registry.conversation_allows("conv1", "run_command", doc.preview) is False
    assert registry.conversation_grants("conv1") == ["edit_file"]
    registry.clear_conversation("conv1")
    assert registry.conversation_allows("conv1", "edit_file", doc.preview) is False

    # Non-conversation tools never enter conversation trust even with path
    assert registry.remember_conversation_allow("conv1", "run_command", {"path": "D:/x/a.txt", "risk": "normal"}) is False


def test_single_approve_and_batch_routes_contract(agent_client, registry):
    p1 = registry.register("run_1", "write_file", {"path": "a.txt", "content": "1"}, {"risk": "write", "path": "D:/a.txt"})
    # GET pending approvals list
    listed = agent_client.get("/api/agent/runs/run_1/approvals")
    assert listed.status_code == 200
    assert [a["approval_id"] for a in listed.json()["approvals"]] == [p1.id]
    assert listed.json()["approvals"][0]["arguments"] == {"path": "a.txt", "content": "1"}

    # Single approve with allow_session on unrememberable preview -> degraded response fields
    p_web = registry.register("run_1", "web_search", {"query": "x"}, {"risk": "high", "summary": "s"})
    resp = agent_client.post("/api/agent/runs/run_1/approve", json={"approval_id": p_web.id, "decision": "allow_session"})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "resolved": True,
        "decision": "allow_session",
        "applied_decision": "allow_once",
        "scope_remembered": False,
    }
    # Already settled -> 409; other run -> 409/404
    assert agent_client.post("/api/agent/runs/run_1/approve", json={"approval_id": p_web.id, "decision": "deny"}).status_code == 409
    assert agent_client.post("/api/agent/runs/run_missing/approve", json={"approval_id": p1.id, "decision": "deny"}).status_code == 404

    # Batch: 404 unknown run, 400 malformed/empty/bad decision before resolving anything
    assert agent_client.post("/api/agent/runs/run_missing/approve-batch", json={"decisions": [{"approval_id": p1.id, "decision": "deny"}]}).status_code == 404
    for bad_body in ({}, {"decisions": []}, {"decisions": "x"}, {"decisions": [{"approval_id": p1.id, "decision": "nope"}]}, {"decisions": [{"approval_id": ""}]}):
        r_bad = agent_client.post("/api/agent/runs/run_1/approve-batch", json=bad_body)
        assert r_bad.status_code == 400, (bad_body, r_bad.text)
    assert len(registry.pending_for_run("run_1")) == 1  # p1 untouched

    # Partial failure in batch returns 200 with per-item resolved flags
    other_run = registry.register("run_2", "write_file", {"path": "z.txt"}, {"path": "D:/z.txt", "risk": "write"})
    r_batch = agent_client.post(
        "/api/agent/runs/run_1/approve-batch",
        json={
            "decisions": [
                {"approval_id": p1.id, "decision": "allow_once"},
                {"approval_id": "appr_missing", "decision": "allow_once"},
                {"approval_id": other_run.id, "decision": "deny"},
            ]
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    results = r_batch.json()["results"]
    assert results[0] == {"approval_id": p1.id, "resolved": True, "applied_decision": "allow_once", "scope_remembered": False}
    assert results[1]["resolved"] is False and results[1]["error"]
    assert results[2]["resolved"] is False
    assert other_run.decision is None  # untouched in run_2
    assert registry.pending_for_run("run_1") == []


def _make_state(state_id: str, conv_id: str, root: str, **kwargs: Any) -> agent_state.RunState:
    return agent_state.RunState(
        id=state_id,
        conversation_id=conv_id,
        root=root,
        params={},
        instance_id="i",
        permission_level=kwargs.pop("permission_level", "request"),
        **kwargs,
    )


def test_batch_timeout_distinct_from_user_deny_and_network_never_skipped(registry, monkeypatch, tmp_path):
    # Real timeout on a short-timeout registry (no mocked wait)
    fast_registry = agent_approvals.ApprovalRegistry(timeout_seconds=0.05)
    agent_approvals.set_registry(fast_registry)
    state = _make_state("run_to", "conv_to", str(tmp_path))
    executed: list[str] = []
    monkeypatch.setattr(agent_batch.agent_tools, "run", lambda *a, **kw: executed.append(a[0]) or {"ok": True})

    agent_batch.run_batch(state, [_call("write_file", {"path": "never.txt", "content": "x"})])
    agent_approvals.set_registry(registry)
    assert executed == []
    assert not (tmp_path / "never.txt").exists()
    tool_turns = [t for t in state.transcript if t.role == "tool"]
    denied = json.loads(tool_turns[-1].content)
    assert denied["approval_timeout"] is True
    assert denied["denied"] is False
    assert denied["executed"] is False and denied["ok"] is False
    assert denied["reason"] == "approval_timeout"
    events = [e for e in state.events if e.type == "tool_denied"]
    assert events[-1].data.get("reason") == "approval_timeout"

    # Simulate explicit user deny
    state2 = _make_state("run_deny", "conv_to", str(tmp_path))
    monkeypatch.setattr(registry, "wait", lambda aid, timeout=None: "deny")
    agent_batch.run_batch(state2, [_call("write_file", {"path": "never2.txt", "content": "x"})])
    turn2 = [t for t in state2.transcript if t.role == "tool"][-1]
    denied2 = json.loads(turn2.content)
    assert denied2["denied"] is True and denied2.get("approval_timeout") is not True
    assert denied2["executed"] is False and denied2["ok"] is False

    # In strict mode, session trust never skips web_search even with a matching grant.
    import config as backend_config

    monkeypatch.setitem(backend_config.get_config(), "web_tools_auto_approve", False)
    from core import agent_preview as preview_mod

    net_state = _make_state("run_net", "conv_net", str(tmp_path), permission_level="full", web_search_enabled=True)
    web_preview = {"ok": True, "risk": "normal", "summary": "search", "query": "x"}
    registry.mark_session_allowed(net_state.id, "web_search", web_preview)
    assert registry.session_allows(net_state.id, "web_search", web_preview) is True
    called_wait: list[str] = []

    def spy_wait(aid, timeout=None):
        called_wait.append(aid)
        return "deny"

    monkeypatch.setattr(registry, "wait", spy_wait)
    monkeypatch.setattr(preview_mod, "describe", lambda *a, **kw: dict(web_preview))
    agent_batch.run_batch(net_state, [_call("web_search", {"query": "x"})])
    assert called_wait, "strict-mode web_search must wait even with session/conversation grants"
    assert executed == []


def test_batch_conversation_write_trust_skips_repeat_prompts_across_runs(registry, monkeypatch, tmp_path):
    agent_approvals.set_registry(registry)
    state1 = _make_state("run_c1", "conv_trust", str(tmp_path))
    decisions = ["allow_session"]

    def auto_click(aid, timeout=None):
        info = registry.resolve_with_info(aid, decisions.pop(0))
        return info["applied_decision"]

    monkeypatch.setattr(registry, "wait", auto_click)
    agent_batch.run_batch(state1, [_call("write_file", {"path": "a.txt", "content": "one"})])
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "one"
    assert registry.conversation_allows("conv_trust", "write_file", {"path": str(tmp_path / "a.txt"), "risk": "write"}) is True

    # Second run in same conversation: different file write_file skips the approval gate
    state2 = _make_state("run_c2", "conv_trust", str(tmp_path))

    def should_not_wait(aid, timeout=None):
        raise AssertionError("routine write should have been covered by conversation trust")

    monkeypatch.setattr(registry, "wait", should_not_wait)
    agent_batch.run_batch(state2, [_call("write_file", {"path": "b.py", "content": "x = 2"})])
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "x = 2"

    # High-risk write (.bat) and run_command in same conversation still ask
    asked: list[str] = []

    def record_wait(aid, timeout=None):
        asked.append(aid)
        return "deny"

    monkeypatch.setattr(registry, "wait", record_wait)
    state3 = _make_state("run_c3", "conv_trust", str(tmp_path))
    agent_batch.run_batch(
        state3,
        [_call("write_file", {"path": "autoexec.bat", "content": "echo hi"}), _call("run_command", {"argv": ["echo", "hi"]})],
    )
    assert len(asked) == 2
    assert not (tmp_path / "autoexec.bat").exists()


# ---------------------------------------------------------------------------
# Once schedule + strict bool enabled
# ---------------------------------------------------------------------------


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_store, "CHATS_DB", tmp_path / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    monkeypatch.setattr(store, "CHATS_DB", tmp_path / "chats.db")
    chat_store.init_db()
    store.init_db()
    return tmp_path / "chats.db"


def test_once_run_at_parse_next_and_describe():
    bare = schedule_rules.parse_schedule({"kind": "once"})
    assert bare.run_at == 0.0 and schedule_rules.describe(bare) == "once"
    assert schedule_rules.next_run_after(bare, after_ms=1000) is None

    future = time.time() * 1000 + 3600_000
    parsed = schedule_rules.parse_schedule({"kind": "once", "run_at": future})
    assert parsed.run_at == future
    assert schedule_rules.next_run_after(parsed, after_ms=time.time() * 1000) == future
    assert schedule_rules.next_run_after(parsed, after_ms=future) is None
    label = schedule_rules.describe(parsed)
    assert label != "once" and "once at" in label

    for bad in (True, False, 0, -5, float("nan"), float("inf"), "123", None):
        with pytest.raises(schedule_rules.InvalidSchedule):
            schedule_rules.parse_schedule({"kind": "once", "run_at": bad})


def test_run_at_future_validation_and_enabled_strict_bool(db):
    future_ms = time.time() * 1000 + 60_000
    task = task_runner.create_task("once task", "hello", {"kind": "once", "run_at": future_ms})
    assert task["next_run_at"] == future_ms
    assert "once at" in task["schedule_label"]

    # Past run_at rejected on create and update
    with pytest.raises(ValueError, match="run_at must be in the future"):
        task_runner.create_task("past", "hello", {"kind": "once", "run_at": time.time() * 1000 - 10_000})
    with pytest.raises(ValueError, match="run_at must be in the future"):
        task_runner.update_task(task["id"], {"schedule": {"kind": "once", "run_at": time.time() * 1000 - 1000}})

    # Bare once still legal
    bare = task_runner.create_task("bare", "hi", {"kind": "once"})
    assert bare["next_run_at"] is None

    # enabled must be strict bool, and update must not partially apply name
    for bad_enabled in (1, 0, "true", "false", None):
        with pytest.raises(ValueError):
            task_runner.create_task("x", "y", {"kind": "hourly"}, enabled=bad_enabled)
        with pytest.raises(ValueError):
            task_runner.update_task(task["id"], {"name": "mutated-name", "enabled": bad_enabled})
    assert task_runner.get_task(task["id"])["name"] == "once task"

    # HTTP routes return 400 and do not persist
    app = FastAPI()
    app.include_router(scheduled_api.router)
    client = TestClient(app)
    r1 = client.post("/api/scheduled-tasks", json={"name": "r", "prompt": "p", "schedule": {"kind": "once", "run_at": time.time() * 1000 - 5000}})
    assert r1.status_code == 400 and "run_at" in r1.text
    r2 = client.post("/api/scheduled-tasks", json={"name": "r", "prompt": "p", "schedule": {"kind": "hourly"}, "enabled": "yes"})
    assert r2.status_code == 400
    r3 = client.post("/api/scheduled-tasks", json={"name": "r", "prompt": "p", "schedule": {"kind": "once", "run_at": future_ms}, "enabled": True})
    assert r3.status_code == 200, r3.text
    tid = r3.json()["id"]
    assert "once at" in r3.json()["schedule_label"]
    r4 = client.patch(f"/api/scheduled-tasks/{tid}", json={"enabled": 1})
    assert r4.status_code == 400
    r5 = client.patch(f"/api/scheduled-tasks/{tid}", json={"enabled": False})
    assert r5.status_code == 200 and r5.json()["enabled"] is False
