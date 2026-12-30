"""Stage A A2 tests: /api/chat/tools/execute gates, grep preview/exec parity, risk rules."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import config as app_config
import pytest
from api import chat as chat_api
from core import (
    agent_commands,
    agent_preview,
    agent_writes,
    chat_store,
    chat_tools,
    mcp_tools,
    tool_permissions,
    web_fetch,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch, tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    (root / "notes.txt").write_text("hello needle world", encoding="utf-8")

    conversations: dict[str, dict[str, Any]] = {}
    skills: dict[str, dict[str, Any]] = {}

    def fake_meta(cid):
        if cid in conversations:
            return conversations[cid]
        raise KeyError(cid)

    monkeypatch.setattr(chat_store, "get_conversation_meta", fake_meta, raising=False)
    monkeypatch.setattr(chat_store, "get_conversation", fake_meta)
    monkeypatch.setattr(
        chat_store,
        "get_skill",
        lambda sid: skills.get(sid) or (_ for _ in ()).throw(KeyError(sid)),
    )

    cfg = dict(app_config.DEFAULT_CONFIG)
    cfg["mcp_enabled"] = True
    monkeypatch.setattr(app_config, "get_config", lambda *a, **kw: dict(cfg))
    monkeypatch.setattr(web_fetch, "gate_reason", lambda c: "")

    calls: list[dict[str, Any]] = []

    def fake_mcp(name, arguments, bound_server_ids=None):
        calls.append({"tool": name, "arguments": arguments, "bound": bound_server_ids})
        return {"ok": True, "content": [{"type": "text", "text": "mcp-ok"}]}

    monkeypatch.setattr(mcp_tools, "execute_mcp_tool", fake_mcp)
    monkeypatch.setattr(mcp_tools, "server_id_for_wire", lambda w: "srv1" if "__srv1__" in w else "srv2")

    app = FastAPI()
    app.include_router(chat_api.router)
    test_client = TestClient(app)
    test_client.conversations = conversations  # type: ignore[attr-defined]
    test_client.skills = skills  # type: ignore[attr-defined]
    test_client.mcp_calls = calls  # type: ignore[attr-defined]
    test_client.root = root  # type: ignore[attr-defined]
    return test_client


def _bind_conversation(client, cid: str, params: dict[str, Any]) -> None:
    client.conversations[cid] = {"id": cid, "params": params}


def test_skill_empty_list_blocks_web_mcp_and_builtin(client):
    _bind_conversation(client, "c1", {"skill_id": "sk-none"})
    client.skills["sk-none"] = {"id": "sk-none", "allowed_tools": []}

    for name in ("web_search", "mcp__srv1__echo", "read_file"):
        resp = client.post(
            "/api/chat/tools/execute",
            json={"name": name, "arguments": {"query": "x"}, "root": str(client.root), "conversation_id": "c1"},
        )
        assert resp.status_code == 400, resp.text
        assert "active skill" in resp.text
    assert client.mcp_calls == []


def test_skill_and_body_allowed_tools_intersect(client):
    _bind_conversation(client, "c1", {"skill_id": "sk"})
    client.skills["sk"] = {"id": "sk", "allowed_tools": ["read_file", "grep_search"]}

    # In skill, not in body narrowing -> 400
    resp = client.post(
        "/api/chat/tools/execute",
        json={"name": "grep_search", "arguments": {"query": "needle"}, "root": str(client.root), "conversation_id": "c1", "allowed_tools": ["read_file"]},
    )
    assert resp.status_code == 400

    # In both -> 200
    ok = client.post(
        "/api/chat/tools/execute",
        json={"name": "read_file", "arguments": {"path": "notes.txt"}, "root": str(client.root), "conversation_id": "c1", "allowed_tools": ["read_file", "write_file"]},
    )
    assert ok.status_code == 200, ok.text
    assert "needle" in json.dumps(ok.json())

    # Body list alone (no skill) narrows
    _bind_conversation(client, "c2", {})
    body_only = client.post(
        "/api/chat/tools/execute",
        json={"name": "grep_search", "arguments": {"query": "needle"}, "root": str(client.root), "conversation_id": "c2", "allowed_tools": ["read_file"]},
    )
    assert body_only.status_code == 400


def test_enabled_tools_stored_and_body_intersection_applies_to_every_branch(client):
    # Stored list applies even when body omits enabled_tools, for web/MCP/builtin
    _bind_conversation(client, "c3", {"enabled_tools": ["read_file", "web_search"]})
    for name in ("grep_search", "mcp__srv1__echo"):
        resp = client.post(
            "/api/chat/tools/execute",
            json={"name": name, "arguments": {}, "root": str(client.root), "conversation_id": "c3"},
        )
        assert resp.status_code == 400, (name, resp.text)
        assert "not enabled for this conversation" in resp.text

    # Intersection of stored + body: web_search in stored but body [] forbids all
    resp = client.post(
        "/api/chat/tools/execute",
        json={"name": "web_search", "arguments": {"query": "x"}, "root": str(client.root), "conversation_id": "c3", "enabled_tools": []},
    )
    assert resp.status_code == 400
    assert "not enabled for this conversation" in resp.text

    # Stored enabled_tools=[] forbids all when body omits it
    _bind_conversation(client, "c4", {"enabled_tools": []})
    resp = client.post(
        "/api/chat/tools/execute",
        json={"name": "read_file", "arguments": {"path": "notes.txt"}, "root": str(client.root), "conversation_id": "c4"},
    )
    assert resp.status_code == 400

    # Unknown conversation id falls back to body enabled_tools list
    resp = client.post(
        "/api/chat/tools/execute",
        json={"name": "read_file", "arguments": {"path": "notes.txt"}, "root": str(client.root), "conversation_id": "missing-conv", "enabled_tools": ["read_file"]},
    )
    assert resp.status_code == 200, resp.text

    # Legacy body without conversation_id / lists still works
    legacy = client.post(
        "/api/chat/tools/execute",
        json={"name": "read_file", "arguments": {"path": "notes.txt"}, "root": str(client.root)},
    )
    assert legacy.status_code == 200, legacy.text


def test_mcp_binding_strict_empty_and_intersection_and_resource_binding(client):
    # Neither side supplies a list -> legacy None
    r0 = client.post("/api/chat/tools/execute", json={"name": "mcp__srv1__echo", "arguments": {}, "root": str(client.root)})
    assert r0.status_code == 200, r0.text
    assert client.mcp_calls[-1]["bound"] is None

    # Stored [] -> strict: server srv1 rejected before execute_mcp_tool
    _bind_conversation(client, "m1", {"enabled_mcp_servers": []})
    r1 = client.post("/api/chat/tools/execute", json={"name": "mcp__srv1__echo", "arguments": {}, "root": str(client.root), "conversation_id": "m1"})
    assert r1.status_code == 400

    # Resource tools also pass bound_server_ids=[] (not None) to execute_mcp_tool.
    # execute_mcp_tool itself is mocked, so the strict gate result is the recorded [].
    r2 = client.post("/api/chat/tools/execute", json={"name": "mcp_resource_list", "arguments": {}, "root": str(client.root), "conversation_id": "m1"})
    assert r2.status_code == 200, r2.text
    assert client.mcp_calls[-1]["bound"] == []

    # Intersection: stored [srv1, srv2], body [srv2] -> srv1 rejected
    _bind_conversation(client, "m2", {"enabled_mcp_servers": ["srv1", "srv2"]})
    r3 = client.post("/api/chat/tools/execute", json={"name": "mcp__srv1__echo", "arguments": {}, "root": str(client.root), "conversation_id": "m2", "enabled_mcp_servers": ["srv2"]})
    assert r3.status_code == 400
    r4 = client.post("/api/chat/tools/execute", json={"name": "mcp__srv1__echo", "arguments": {}, "root": str(client.root), "conversation_id": "m2", "enabled_mcp_servers": ["srv1"]})
    assert r4.status_code == 200, r4.text
    assert client.mcp_calls[-1]["bound"] == ["srv1"]

    # Body-only [] is also strict for mcp__ and resource tools
    r5 = client.post("/api/chat/tools/execute", json={"name": "mcp__srv1__echo", "arguments": {}, "root": str(client.root), "enabled_mcp_servers": []})
    assert r5.status_code == 400
    r6 = client.post("/api/chat/tools/execute", json={"name": "mcp_resource_read", "arguments": {"uri": "file:///a"}, "root": str(client.root), "enabled_mcp_servers": []})
    assert r6.status_code == 200, r6.text
    assert client.mcp_calls[-1]["bound"] == []


def test_grep_search_preview_matches_execution_for_supported_and_invalid_shapes(client):
    root = str(client.root)
    # Canonical query + pattern glob filter: preview ok and execute ok with same result
    preview = agent_preview.describe("grep_search", {"query": "needle", "pattern": "*.txt"}, root)
    assert preview["ok"] is True, preview
    executed = chat_tools.execute_tool("grep_search", {"query": "needle", "pattern": "*.txt"}, root)
    assert "notes.txt" in json.dumps(executed)

    # Transitional pattern-as-query (no query): preview ok and execution finds the needle
    args = {"pattern": "needle"}
    p2 = agent_preview.describe("grep_search", args, root)
    assert p2["ok"] is True, p2
    r2 = client.post("/api/chat/tools/execute", json={"name": "grep_search", "arguments": args, "root": root})
    assert r2.status_code == 200, r2.text

    # Empty needle: preview refuses, execution refuses (no approve-then-fail mismatch)
    for bad in ({}, {"query": "   "}, {"query": "x" * 501}):
        p = agent_preview.describe("grep_search", bad, root)
        assert p["ok"] is False, bad
        p_root_file = agent_preview.describe("grep_search", bad, str(Path(root) / "notes.txt"))
        assert p_root_file["ok"] is False
    r_empty = client.post("/api/chat/tools/execute", json={"name": "grep_search", "arguments": {"pattern": "   "}, "root": root})
    assert r_empty.status_code == 400


def test_risk_calibration_python_write_routine_tests_and_network_always_ask(tmp_path):
    # Writing Python source is a normal write, double-clickable scripts stay high
    assert agent_writes.target_risk("app.py") == "write"
    assert agent_writes.target_risk("app.pyw") == "write"
    for suffix in ("evil.bat", "run.ps1", "x.exe", "script.js"):
        assert agent_writes.target_risk(suffix) == "high"

    # Routine test commands are normal; interpreters running scripts and npm publish are high
    assert agent_commands.command_risk(["pytest", "tests/"], tmp_path) == "normal"
    assert agent_commands.command_risk(["python", "-m", "pytest", "-q"], tmp_path) == "normal"
    assert agent_commands.command_risk(["py", "-m", "unittest"], tmp_path) == "normal"
    assert agent_commands.command_risk(["npm", "test"], tmp_path) == "normal"
    assert agent_commands.command_risk(["python", "script.py"], tmp_path) == "high"
    assert agent_commands.command_risk(["py", "script.py"], tmp_path) == "high"
    assert agent_commands.command_risk(["npm", "publish"], tmp_path) == "high"
    assert agent_commands.command_risk(["echo", "C:/Windows/System32/cmd.exe"], tmp_path) == "high"

    # Network retrieval is silent by default; strict mode asks at every level.
    for level in ("request", "delegate", "auto", "full"):
        assert tool_permissions.requires_approval(level, tool="web_search", risk="normal", is_write=False) is False
        assert tool_permissions.requires_approval(
            level, tool="web_search", risk="normal", is_write=False, auto_approve_web=False
        ) is True
        assert tool_permissions.requires_approval(
            level, tool="web_fetch", risk="normal", is_write=False, auto_approve_web=False
        ) is True
    assert tool_permissions.requires_approval("request", tool="plan_write", risk="normal", is_write=False) is True
    assert tool_permissions.requires_approval("delegate", tool="plan_write", risk="normal", is_write=False) is False


def test_frontend_has_no_tool_declaration_or_rootless_mirror():
    """Declarations and rootless filtering come only from the backend agent layer.

    `chatTools.ts` keeps only `TOOL_RISK` (display risk mirror) and path/preview
    helpers; its hand-copied schema tables and `ROOTLESS_TOOL_NAMES` selector are
    gone so they cannot declare a tool the backend considers non-rootless.
    """
    from pathlib import Path

    from core import agent_tools

    src = (
        Path(__file__).resolve().parents[2] / "ui" / "src" / "lib" / "ported" / "chatTools.ts"
    ).read_text(encoding="utf-8")
    for dead in ("TOOL_DECLARATIONS", "chatToolDeclarations", "ROOTLESS_TOOL_NAMES"):
        assert dead not in src
    assert "kb_manage" not in agent_tools.ROOTLESS_TOOLS
    assert "kb_search" in agent_tools.ROOTLESS_TOOLS
    assert "read_file" not in agent_tools.ROOTLESS_TOOLS
