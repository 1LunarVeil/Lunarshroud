"""Stage B B2: agent HTTP tool policy, rootless runs, SSE keep-alive and chat delete.

Drives the real FastAPI routes with a temporary chats.db and a fake process manager;
no llama-server is required. `ROOT_REQUIRED_BUILTIN_TOOLS` and the declaration layer
are exercised for real once present.
"""
from __future__ import annotations

import json
import secrets
import sys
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
    agent_declarations,
    agent_registry,
    agent_state,
    chat_store,
    tools_dir,
)

AUTH_TOKEN = f"b2-api-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


class FakeInstance:
    id = "inst"
    model_path = "D:/models/demo.gguf"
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
def api_env(monkeypatch, tmp_path):
    import config
    import main
    from api import agent as agent_api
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
    monkeypatch.setattr(main, "SESSION_ID", "b2-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    pm = FakePM()
    monkeypatch.setattr(process_manager, "get_process_manager", lambda: pm)
    monkeypatch.setattr(main, "get_process_manager", lambda: pm)
    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, agent_api, config

    agent_registry.reset_runs()
    agent_approvals.get_registry().reset()


def _conversation(**overrides) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "conv_test",
        "title": "t",
        "params": {},
        "project_id": None,
        "knowledge_base_ids": [],
        "knowledge_base_id": None,
    }
    base.update(overrides)
    return base


def _policy(conv: dict[str, Any], skill: dict | None = None, root: str = "") -> dict:
    from api import agent as agent_api

    return agent_api._resolved_tool_policy(conv, skill, root=root)


# ---------------------------------------------------------------------------
# _resolved_tool_policy
# ---------------------------------------------------------------------------


def test_default_rootless_policy_is_unrestricted_and_declares_only_rootless_tools():
    policy = _policy(_conversation(), root="")
    # Absent / null `enabled_tools` means "no restriction" (AGENTS §4: builtins are
    # available by default). The declaration layer still removes root-required
    # tools and sub_agent for a rootless run.
    assert policy["enabled_tools"] is None
    assert policy["include_tool_packs"] is False
    assert policy["mcp_server_ids"] == []
    assert policy["web_search_enabled"] is False
    declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=policy["enabled_tools"],
            allowed_tools=policy["allowed_tools"],
            web_search_enabled=policy["web_search_enabled"],
            include_packs=policy["include_tool_packs"],
            sub_agent_allowed=False,
            has_root=False,
        )
    }
    assert {
        "sequential_thinking",
        "plan_write",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
        "kb_list",
        "kb_search",
        "kb_read",
    } == declared


@pytest.mark.parametrize(
    "fields",
    [
        {"knowledge_base_ids": ["kb_a"]},
        {"knowledge_base_ids": '["kb_a", "kb_b"]'},
        {"knowledge_base_id": "kb_a", "knowledge_base_ids": None},
        {"knowledge_base_ids": [], "knowledge_base_id": "kb_a"},
        {"params": {"knowledge_base_ids": ["kb_a"]}},
        {"params": {"knowledge_base_ids": '["kb_a"]'}},
        {"params": {"knowledge_base_id": "kb_a"}},
    ],
)
def test_default_with_bound_kb_includes_kb_read_tools(fields):
    policy = _policy(_conversation(**fields), root="")
    assert policy["enabled_tools"] is None
    declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=policy["enabled_tools"],
            has_root=False,
        )
    }
    for name in ("kb_list", "kb_search", "kb_read"):
        assert name in declared
    assert "kb_manage" not in declared
    forbidden = set(agent_declarations.ROOT_REQUIRED_BUILTIN_TOOLS) | {"sub_agent"}
    assert not forbidden.intersection(declared)


def test_kb_ids_explicit_empty_list_with_stale_mirror_falls_back_per_store_rule():
    # chat_store falls back to knowledge_base_id when list column is empty.
    policy = _policy(_conversation(knowledge_base_ids=[], knowledge_base_id="kb_m"), root="")
    assert policy["enabled_tools"] is None
    unbound = _policy(_conversation(knowledge_base_ids='["kb_x", "kb_x"]'), root="")
    assert unbound["enabled_tools"] is None


def test_default_with_root_has_core_tools_and_kb_addition(api_env):
    _client, _agent_api, config = api_env
    with_root = _policy(_conversation(), root="D:/work/project")
    assert with_root["enabled_tools"] is None
    declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=with_root["enabled_tools"],
            sub_agent_allowed=True,
            has_root=True,
        )
    }
    # All 20 static builtin declarations are offered by default once a folder is
    # authorized; the old minimal set silently disabled sub_agent/plan/memory.
    assert len(declared) == 20
    assert {
        "read_file",
        "write_file",
        "move_path",
        "run_command",
        "sub_agent",
        "plan_write",
        "sequential_thinking",
        "memory_add_note",
        "kb_manage",
        "kb_search",
    } <= declared

    bound_root = _policy(_conversation(knowledge_base_ids=["kb_1"]), root="D:/work")
    assert bound_root["enabled_tools"] is None


def test_web_search_default_requires_global_and_conversation_opt_in(api_env):
    _client, _agent_api, config = api_env
    monkey_cfg = config.get_config()
    original = monkey_cfg.get("web_search_enabled")
    monkey_cfg["web_search_enabled"] = True
    try:
        enabled = _policy(_conversation(params={"web_search": True}), root="")
        assert enabled["web_search_enabled"] is True
        assert enabled["enabled_tools"] is None
        enabled_names = {
            item["function"]["name"]
            for item in agent_declarations.tool_declarations(
                enabled_tools=enabled["enabled_tools"],
                web_search_enabled=enabled["web_search_enabled"],
                has_root=False,
            )
        }
        assert {"web_search", "web_fetch"} <= enabled_names
        disabled_param = _policy(_conversation(params={"web_search": False}), root="")
        assert disabled_param["web_search_enabled"] is False
        disabled_names = {
            item["function"]["name"]
            for item in agent_declarations.tool_declarations(
                enabled_tools=disabled_param["enabled_tools"],
                web_search_enabled=disabled_param["web_search_enabled"],
                has_root=False,
            )
        }
        assert "web_search" not in disabled_names and "web_fetch" not in disabled_names
        monkey_cfg["web_search_enabled"] = False
        global_off = _policy(_conversation(params={"web_search": True}), root="")
        assert global_off["web_search_enabled"] is False
    finally:
        monkey_cfg["web_search_enabled"] = original


def test_explicit_enabled_tools_list_wins_and_rootless_strips_root_tools():
    params = {
        "enabled_tools": [
            "read_file",
            "write_file",
            "run_command",
            "kb_manage",
            "sub_agent",
            "kb_search",
            "sequential_thinking",
        ]
    }
    rootless = _policy(_conversation(params=params), root="")
    assert rootless["enabled_tools"] == ["kb_search", "sequential_thinking"]

    rooted = _policy(_conversation(params=params), root="D:/work")
    assert rooted["enabled_tools"] == params["enabled_tools"]

    empty_list = _policy(_conversation(params={"enabled_tools": []}), root="D:/work")
    assert empty_list["enabled_tools"] == []


def test_skill_allow_list_dominates_when_enabled_tools_unset():
    skill = {"name": "reader", "allowed_tools": ["kb_search", "kb_read"]}
    policy = _policy(_conversation(), skill=skill, root="")
    assert policy["enabled_tools"] is None
    assert policy["allowed_tools"] == ["kb_search", "kb_read"]

    # Even an explicit skill whitelist of [] means skill dominates (enabled_tools None).
    empty_skill = _policy(_conversation(), skill={"allowed_tools": []}, root="D:/x")
    assert empty_skill["enabled_tools"] is None
    assert empty_skill["allowed_tools"] == []

    # Explicit enabled_tools list still narrows on top of the skill whitelist.
    both = _policy(
        _conversation(params={"enabled_tools": ["kb_read"]}),
        skill=skill,
        root="",
    )
    assert both["enabled_tools"] == ["kb_read"]
    assert both["allowed_tools"] == ["kb_search", "kb_read"]


def test_mcp_servers_strict_binding_unchanged():
    assert _policy(_conversation())["mcp_server_ids"] == []
    bound = _policy(_conversation(params={"enabled_mcp_servers": ["srv1"]}))
    assert bound["mcp_server_ids"] == ["srv1"]


def test_include_tool_packs_opt_in_and_never_auto_injected(monkeypatch):
    def _explode(*args, **kwargs):
        raise AssertionError("pack declarations must not be probed for policy default")

    monkeypatch.setattr(tools_dir, "pack_tool_declarations", _explode)
    assert _policy(_conversation())["include_tool_packs"] is False
    assert (
        _policy(_conversation(params={"include_tool_packs": True}))["include_tool_packs"]
        is True
    )
    assert (
        _policy(_conversation(params={"include_tool_packs": False}))[
            "include_tool_packs"
        ]
        is False
    )
    assert (
        _policy(_conversation(params={"enabled_tool_packs": ["p1"]}))[
            "include_tool_packs"
        ]
        is True
    )
    assert (
        _policy(_conversation(params={"enabled_tool_packs": ["p1"]}))[
            "enabled_tool_packs"
        ]
        == ["p1"]
    )
    assert (
        _policy(_conversation(params={"enabled_tool_packs": []}))["include_tool_packs"]
        is False
    )
    assert (
        _policy(_conversation(params={"enabled_tool_packs": []}))[
            "enabled_tool_packs"
        ]
        == []
    )
    assert (
        _policy(_conversation(params={"include_tool_packs": True}))[
            "enabled_tool_packs"
        ]
        is None
    )
    assert (
        _policy(
            _conversation(
                params={"include_tool_packs": True, "enabled_tool_packs": ["p2", "p1"]}
            )
        )["enabled_tool_packs"]
        == ["p2", "p1"]
    )
    empty_with_flag = _policy(
        _conversation(
            params={"include_tool_packs": True, "enabled_tool_packs": []}
        )
    )
    assert empty_with_flag["include_tool_packs"] is True
    assert empty_with_flag["enabled_tool_packs"] == []


def test_stored_enabled_tool_packs_restrict_the_runs_pack_allowlist(
    api_env, captured_runs
):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation(
        "stored pack allowlist",
        instance_id="inst",
        params={"enabled_tool_packs": ["p1", "p2"]},
    )
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "use packs"}],
            "include_tool_packs": False,
        },
    )
    assert response.status_code == 200, response.text
    assert captured_runs[-1]["include_tool_packs"] is True
    assert captured_runs[-1]["enabled_tool_packs"] == ["p1", "p2"]


def test_pack_tool_declarations_optional_pack_ids_filter(monkeypatch):
    packs = [
        {"id": "p1", "name": "Alpha", "description": "first"},
        {"id": "p2", "name": "Beta", "description": "second"},
    ]
    monkeypatch.setattr(tools_dir, "_enabled_packs", lambda: packs)
    all_decls = tools_dir.pack_tool_declarations()
    assert [d["function"]["name"] for d in all_decls] == ["tool_Alpha", "tool_Beta"]
    only_p1 = tools_dir.pack_tool_declarations(pack_ids=["p1"])
    assert [d["function"]["name"] for d in only_p1] == ["tool_Alpha"]
    by_wire = tools_dir.pack_tool_declarations(pack_ids=["tool_Beta"])
    assert [d["function"]["name"] for d in by_wire] == ["tool_Beta"]
    assert tools_dir.pack_tool_declarations(pack_ids=[]) == []


# ---------------------------------------------------------------------------
# POST /api/agent/runs — rootless and KB context
# ---------------------------------------------------------------------------


class _StubRun:
    def __init__(self, state: agent_state.RunState) -> None:
        self.state = state

    def finished(self) -> bool:
        return False

    def cancel(self) -> None:
        return None


@pytest.fixture
def captured_runs(monkeypatch):
    captured: list[dict[str, Any]] = []

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        state_kwargs = {
            key: value
            for key, value in kwargs.items()
            if key in agent_state.RunState.__dataclass_fields__
        }
        state_kwargs["id"] = f"run_fake_{len(captured)}"
        state = agent_state.RunState(**state_kwargs)
        if "sub_agent_allowed" in kwargs:
            state.sub_agent_allowed = kwargs["sub_agent_allowed"]
        run = _StubRun(state)
        agent_registry._remember(run)
        return run

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    return captured


def test_start_run_rootless_variants_succeed_and_build_run_state(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("rootless chat", instance_id="inst")
    assert not conv.get("project_id")

    for extra in ({}, {"root": None}, {"root": ""}):
        response = client.post(
            "/api/agent/runs",
            json={
                "conversation_id": conv["id"],
                "instance_id": "inst",
                "messages": [{"role": "user", "content": "hello there"}],
                **extra,
            },
        )
        assert response.status_code == 200, response.text
        _run_id = response.json()["run_id"]

    assert len(captured_runs) == 3
    for call_kwargs in captured_runs:
        assert call_kwargs["root"] == ""
    runs = [r for r in agent_registry.list_runs() if isinstance(r, _StubRun)]
    assert len(runs) == 3
    state = runs[0].state
    assert state.root == ""
    assert state.enabled_tools is None
    assert isinstance(state.system_prompt, str)
    assert all(not r.finished() for r in runs)
    assert captured_runs[0]["enabled_tools"] is None


def test_start_run_rejects_non_string_root(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("bad root", instance_id="inst")
    for bad_root in (123, ["D:/work"], {"path": "x"}, True):
        response = client.post(
            "/api/agent/runs",
            json={
                "conversation_id": conv["id"],
                "instance_id": "inst",
                "root": bad_root,
                "messages": [{"role": "user", "content": "hi"}],
            },
        )
        assert response.status_code == 400, (bad_root, response.text)
    assert captured_runs == []


def test_run_and_resume_fall_back_to_the_conversations_stored_tool_root(
    api_env, captured_runs, tmp_path
):
    """A project chat's folder survives a client that omits / loses `root`.

    `tool_root` is persisted when the project chat is created (AGENTS §2.56).
    The 2026-12-29 live report had a UI send race start the run with `root: ""`
    while the conversation row still carried the project's folder; the model
    truthfully answered it had no filesystem access. The run route therefore
    treats the stored root as the fallback authority (an explicit non-empty
    request root still wins), for both fresh runs and resumes.
    """
    client, _agent_api, _config = api_env
    folder = tmp_path / "aimisi"
    folder.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    project = chat_store.create_project("aimisi", working_folder=str(folder))
    conv = chat_store.create_conversation(
        "in project",
        instance_id="inst",
        model="D:/models/demo.gguf",
        project_id=project["id"],
    )
    assert conv["project_id"] == project["id"]
    assert conv["tool_root"] == str(folder)

    for extra in ({}, {"root": None}, {"root": ""}, {"root": "   "}):
        response = client.post(
            "/api/agent/runs",
            json={
                "conversation_id": conv["id"],
                "instance_id": "inst",
                "messages": [{"role": "user", "content": "list the files"}],
                **extra,
            },
        )
        assert response.status_code == 200, response.text
        assert captured_runs[-1]["root"] == str(folder)
        assert captured_runs[-1]["enabled_tools"] is None
        declared = {
            item["function"]["name"]
            for item in agent_declarations.tool_declarations(
                enabled_tools=captured_runs[-1]["enabled_tools"],
                web_search_enabled=False,
                has_root=True,
            )
        }
        assert "read_file" in declared
        assert "list_directory" in declared

    # An explicit non-empty root still takes precedence over the stored folder.
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "root": str(other),
            "messages": [{"role": "user", "content": "outside the project"}],
        },
    )
    assert response.status_code == 200, response.text
    assert captured_runs[-1]["root"] == str(other)

    # A failed run recorded with an empty root resumes into the stored folder.
    msg = chat_store.append_message(conv["id"], "user", "earlier question")
    boundary = msg["id"] if isinstance(msg, dict) else int(msg)
    chat_store.upsert_agent_run(
        run_id="run_stored_root_resume",
        conversation_id=conv["id"],
        status="failed",
        started_at=10.0,
        ended_at=11.0,
        error="model boom",
        last_message_id=boundary,
        config={
            "root": "",
            "params": {},
            "enabled_tools": ["read_file"],
        },
    )
    resumed = client.post("/api/agent/runs/run_stored_root_resume/resume", json={})
    assert resumed.status_code == 200, resumed.text
    assert captured_runs[-1]["root"] == str(folder)
    assert captured_runs[-1]["enabled_tools"] is None
    assert captured_runs[-1]["sub_agent_allowed"] is True


def test_start_run_rootless_strips_explicit_root_tools_and_packs_are_stored_policy_only(
    api_env, captured_runs, monkeypatch
):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation(
        "explicit tools",
        instance_id="inst",
        params={
            "enabled_tools": ["read_file", "sub_agent", "kb_search"],
        },
    )
    monkeypatch.setattr(
        tools_dir,
        "pack_tool_declarations",
        lambda *a, **k: [{"type": "function", "function": {"name": "tool_sneak"}}],
    )
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "root": "",
            "messages": [{"role": "user", "content": "hi"}],
            # Body tries to smuggle enabled_tools / mcp_server_ids; stored wins.
            "enabled_tools": ["run_command"],
            "mcp_server_ids": ["evil"],
        },
    )
    assert response.status_code == 200, response.text
    assert captured_runs[0]["enabled_tools"] == ["kb_search"]
    assert captured_runs[0]["mcp_server_ids"] == []
    # Local pack files exist (mocked non-empty) -> still NOT auto-included.
    assert captured_runs[0]["include_tool_packs"] is False

    # A request-body flag cannot widen the conversation's stored pack policy;
    # MCP bindings already take the same store-authoritative rule.
    resp2 = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "root": "   ",
            "messages": [{"role": "user", "content": "hi again"}],
            "include_tool_packs": True,
        },
    )
    assert resp2.status_code == 200, resp2.text
    assert captured_runs[1]["root"] == ""
    assert captured_runs[1]["include_tool_packs"] is False

    # Turning packs on in the conversation's stored params is what enables them.
    stored_on = chat_store.create_conversation(
        "stored packs",
        instance_id="inst",
        params={"include_tool_packs": True},
    )
    resp3 = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": stored_on["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "packs"}],
        },
    )
    assert resp3.status_code == 200, resp3.text
    assert captured_runs[2]["include_tool_packs"] is True


def test_non_project_run_fills_conversation_kb_ids_for_rag_context(
    api_env, captured_runs, monkeypatch
):
    client, _agent_api, _config = api_env
    from api import chat as chat_api

    conv = chat_store.create_conversation(
        "kb bound non-project",
        instance_id="inst",
        knowledge_base_ids=["kb_alpha", "kb_beta"],
    )
    assert conv.get("project_id") is None
    assert conv["knowledge_base_ids"] == ["kb_alpha", "kb_beta"]

    seen_bodies: list[list[str]] = []

    async def fake_inject(payload: dict, body: dict):
        ids = list(body.get("knowledge_base_ids") or [])
        seen_bodies.append(ids)
        # Simulate RAG context injection into the system prompt like the real one.
        marker = "RAG-INJECTED-FOR:" + ",".join(ids)
        system_msg = {"role": "system", "content": marker}
        payload["messages"] = [system_msg] + list(payload.get("messages") or [])
        return {}

    monkeypatch.setattr(chat_api, "_inject_knowledge_context", fake_inject)

    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "what do the docs say?"}],
            # Rootless start: no root key at all.
        },
    )
    assert response.status_code == 200, response.text
    assert seen_bodies[-1] == ["kb_alpha", "kb_beta"]
    # Default enabled_tools is unrestricted; the rootless declaration layer still
    # exposes the KB tools and drops root-required tools.
    state = captured_runs[-1]  # raw kwargs captured
    assert state["enabled_tools"] is None
    declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=state["enabled_tools"],
            has_root=False,
        )
    }
    assert {"kb_search", "kb_list", "kb_read"} <= declared
    assert "read_file" not in declared
    runs = [r for r in agent_registry.list_runs() if isinstance(r, _StubRun)]
    assert len(runs) == 1
    assert "RAG-INJECTED-FOR:kb_alpha,kb_beta" in runs[0].state.system_prompt

    # Explicit non-empty body KB list is respected instead of stored ones.
    response2 = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "knowledge_base_ids": ["kb_other"],
            "messages": [{"role": "user", "content": "and this?"}],
        },
    )
    assert response2.status_code == 200, response2.text
    assert seen_bodies[-1] == ["kb_other"]

    # Unified frontend camelCase alias `knowledgeBaseIds` also reaches RAG context.
    response3 = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "knowledgeBaseIds": ["kb_camel"],
            "messages": [{"role": "user", "content": "camel case kb"}],
        },
    )
    assert response3.status_code == 200, response3.text
    assert seen_bodies[-1] == ["kb_camel"]


def test_policy_flows_into_request_body_declarations_rootless():
    from core import agent_turn

    # Default policy is unrestricted; rootless still removes file/command tools
    # and sub_agent while keeping the rootless builtins.
    policy = _policy(_conversation(), root="")
    body = agent_turn.request_body(
        [],
        {},
        allowed_tools=policy["allowed_tools"],
        enabled_tools=policy["enabled_tools"],
        web_search_enabled=policy["web_search_enabled"],
        include_packs=policy["include_tool_packs"],
        has_root=False,
    )
    declared = {d["function"]["name"] for d in body.get("tools", [])}
    assert declared == {
        "sequential_thinking",
        "plan_write",
        "memory_read_notes",
        "memory_add_note",
        "memory_remove_note",
        "kb_list",
        "kb_search",
        "kb_read",
    }

    # Skill whitelist naming read_file still cannot declare file tools rootless.
    skill_policy = _policy(
        _conversation(),
        skill={"allowed_tools": ["read_file", "write_file", "kb_search"]},
        root="",
    )
    skill_body = agent_turn.request_body(
        [],
        {},
        allowed_tools=skill_policy["allowed_tools"],
        enabled_tools=skill_policy["enabled_tools"],
        web_search_enabled=skill_policy["web_search_enabled"],
        has_root=False,
    )
    declared_names = {
        d["function"]["name"] for d in skill_body.get("tools", [])
    }
    assert declared_names == {"kb_search"}


def test_real_kb_row_roundtrip_via_chat_store(api_env):
    client, _agent_api, _config = api_env
    unbound = client.post("/api/chats", json={"title": "no kb"}).json()
    bound = client.post(
        "/api/chats",
        json={"title": "with kb", "knowledge_base_ids": ["kb_real_1", "kb_real_2"]},
    ).json()
    single = client.post(
        "/api/chats",
        json={"title": "legacy single", "knowledge_base_id": "kb_single"},
    ).json()

    p0 = _policy(chat_store.get_conversation(unbound["id"]), root="")
    assert p0["enabled_tools"] is None
    p1 = _policy(chat_store.get_conversation(bound["id"]), root="")
    assert p1["enabled_tools"] is None
    p2 = _policy(chat_store.get_conversation(single["id"]), root="")
    assert p2["enabled_tools"] is None


def test_resume_allows_rootless_and_recomputes_policy(api_env, monkeypatch):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation(
        "rootless resume",
        instance_id="inst",
        model="D:/models/demo.gguf",
        knowledge_base_ids=["kb_res"],
    )
    msg = chat_store.append_message(conv["id"], "user", "earlier question")
    boundary = msg["id"] if isinstance(msg, dict) else int(msg)

    captured: list[dict[str, Any]] = []

    def fake_start_run(**kwargs):
        captured.append(kwargs)
        return SimpleNamespace(
            state=SimpleNamespace(id="run_resumed_b2", status="running")
        )

    monkeypatch.setattr(agent_registry, "start_run", fake_start_run)
    for idx, saved_root in enumerate(("", None)):
        run_id = f"run_rootless_failed_{idx}"
        chat_store.upsert_agent_run(
            run_id=run_id,
            conversation_id=conv["id"],
            status="failed",
            started_at=100.0 + idx * 10,
            ended_at=105.0 + idx * 10,
            error="model boom",
            last_message_id=boundary,
            config={
                "root": saved_root,
                "params": {"temperature": 0.2},
                "system_prompt": "saved system prompt",
                # Simulate an old config that carried root tools in enabled_tools.
                "enabled_tools": ["read_file", "kb_search"],
                "allowed_tools": ["kb_search"],
            },
        )
        response = client.post(f"/api/agent/runs/{run_id}/resume", json={})
        assert response.status_code == 200, response.text
        assert response.json()["run_id"] == "run_resumed_b2"
        kwargs = captured[-1]
        assert kwargs["root"] == ""
        assert kwargs["enabled_tools"] is None
        declared = {
            item["function"]["name"]
            for item in agent_declarations.tool_declarations(
                enabled_tools=kwargs["enabled_tools"],
                allowed_tools=kwargs["allowed_tools"],
                has_root=False,
            )
        }
        assert "read_file" not in declared
        assert declared == {"kb_search"}
        assert kwargs["allowed_tools"] == ["kb_search"]

    # Non-string saved root is still refused readably.
    bad_id = "run_bad_saved_root"
    chat_store.upsert_agent_run(
        run_id=bad_id,
        conversation_id=conv["id"],
        status="failed",
        started_at=500.0,
        ended_at=505.0,
        error="boom",
        last_message_id=boundary,
        config={"root": 12345, "params": {}},
    )
    assert client.post(f"/api/agent/runs/{bad_id}/resume", json={}).status_code == 409


# ---------------------------------------------------------------------------
# SSE keep-alive heartbeat, idle ceiling and prompt terminal end
# ---------------------------------------------------------------------------


def test_sse_constants_raised():
    from api import agent as agent_api

    assert agent_api.IDLE_TIMEOUT_SECONDS == 1800
    assert agent_api.KEEPALIVE_SECONDS == 15
    assert agent_api.POLL_SECONDS == 0.1


def _fake_stream_run(finish_after_checks: int | None):
    class FakeState:
        trimmed_before = 0
        earliest_seq = 1
        last_seq = 0
        status = "running"

        def gap_after(self, cursor: int) -> bool:
            return False

        def events_after(self, cursor: int):
            return []

    state = FakeState()
    counters = {"checks": 0}

    class FakeRun:
        def __init__(self):
            self.state = state

        def finished(self) -> bool:
            if finish_after_checks is None:
                return False
            counters["checks"] += 1
            if counters["checks"] > finish_after_checks:
                state.status = "done"
                return True
            return False

    return FakeRun()


def test_sse_emits_keepalive_comments_without_breaking_data_stream(
    api_env, monkeypatch
):
    client, agent_api, _config = api_env
    monkeypatch.setattr(agent_api, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent_api, "KEEPALIVE_SECONDS", 0.03)
    monkeypatch.setattr(agent_api, "IDLE_TIMEOUT_SECONDS", 10)

    # Run stays active through several keep-alive intervals, then finishes.
    fake_run = _fake_stream_run(finish_after_checks=12)
    monkeypatch.setattr(agent_registry, "get_run", lambda run_id: fake_run)

    response = client.get("/api/agent/runs/run_hb_test/events?after=0")
    assert response.status_code == 200, response.text
    text = response.text
    assert ": keep-alive\n\n" in text
    keepalive_count = text.count(": keep-alive\n\n")
    assert keepalive_count >= 2, repr(text)

    # Every SSE block is either a comment heartbeat or a valid `data:` JSON frame.
    blocks = [block for block in text.split("\n\n") if block.strip()]
    data_payloads: list[dict] = []
    for block in blocks:
        if block.startswith(":"):
            assert block == ": keep-alive", f"unexpected comment block: {block!r}"
            continue
        assert block.startswith("data: "), f"non-data/non-comment line: {block!r}"
        data_payloads.append(json.loads(block[len("data: "):]))
    # Terminal end frame still arrives and closes the stream cleanly.
    assert data_payloads, repr(text)
    assert data_payloads[-1] == {"type": "end", "status": "done"}


def test_sse_idle_timeout_still_bounded_and_keepalive_before_end_not_delayed(
    api_env, monkeypatch
):
    client, agent_api, _config = api_env
    monkeypatch.setattr(agent_api, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent_api, "KEEPALIVE_SECONDS", 0.01)
    monkeypatch.setattr(agent_api, "IDLE_TIMEOUT_SECONDS", 0.045)
    fake_run = _fake_stream_run(finish_after_checks=None)
    monkeypatch.setattr(agent_registry, "get_run", lambda run_id: fake_run)

    response = client.get("/api/agent/runs/run_idle_cap/events?after=0")
    assert response.status_code == 200
    assert ": keep-alive\n\n" in response.text
    assert "data:" not in response.text


def test_sse_already_finished_run_sends_end_immediately_without_heartbeat(
    api_env, monkeypatch
):
    client, agent_api, _config = api_env
    monkeypatch.setattr(agent_api, "KEEPALIVE_SECONDS", 0.01)
    fake_run = _fake_stream_run(finish_after_checks=0)
    monkeypatch.setattr(agent_registry, "get_run", lambda run_id: fake_run)

    response = client.get("/api/agent/runs/run_done_now/events?after=0")
    assert response.status_code == 200
    assert response.text.count("data: ") == 1
    assert json.loads(response.text.strip()[len("data: "):]) == {
        "type": "end",
        "status": "done",
    }


# ---------------------------------------------------------------------------
# Chat delete revokes conversation write trust
# ---------------------------------------------------------------------------


def test_delete_chat_clears_conversation_write_trust(api_env):
    client, _agent_api, _config = api_env
    created = client.post("/api/chats", json={"title": "to delete"})
    assert created.status_code == 200
    conv_id = created.json()["id"]

    registry = agent_approvals.get_registry()
    # Directly seed the conversation-level trust table (or via public method).
    stored = registry.remember_conversation_allow(
        conv_id, "write_file", {"risk": "write", "path": "D:/work/a.txt"}
    )
    if stored:
        assert registry.conversation_grants(conv_id)

    response = client.delete(f"/api/chats/{conv_id}")
    assert response.status_code == 200
    assert response.json() == {"deleted": True}
    assert registry.conversation_grants(conv_id) == []

    # Deleting a missing conversation returns 404 (and clear is harmless/no-op).
    missing = client.delete(f"/api/chats/{conv_id}")
    assert missing.status_code == 404


def test_registry_start_run_accepts_rootless_and_honors_sub_agent_flag():
    import time

    from core import agent_registry

    class _Client:
        def complete(self, _messages, _params):
            return {"content": "ok", "reasoning": "", "tool_calls": [], "usage": {}}

    run = agent_registry.start_run(
        conversation_id="conv-rootless-registry-test",
        instance_id="",
        instance=None,
        root="",
        transcript=[],
        params={},
        client=_Client(),
        enabled_tools=[],
        sub_agent_allowed=False,
    )
    run.state.instance = None
    deadline = time.time() + 5
    while time.time() < deadline and not run.finished():
        time.sleep(0.05)
    assert run.finished(), f"rootless stub run did not finish: {run.state.status}"
    assert run.state.status == "done", run.state.error
    assert run.state.sub_agent_allowed is False


def test_conversation_params_persist_tool_pack_keys_with_strict_shapes(tmp_path):
    from core import chat_store

    conv = chat_store.create_conversation(
        title="packs",
        params={"include_tool_packs": True, "enabled_tool_packs": ["my_pack"]},
    )
    try:
        loaded = chat_store.get_conversation(conv["id"])
        assert loaded["params"]["include_tool_packs"] is True
        assert loaded["params"]["enabled_tool_packs"] == ["my_pack"]
        import pytest

        with pytest.raises(ValueError):
            chat_store.update_conversation(conv["id"], {"params": {"include_tool_packs": "yes"}})
        with pytest.raises(ValueError):
            chat_store.update_conversation(conv["id"], {"params": {"enabled_tool_packs": [123]}})
    finally:
        chat_store.delete_conversation(conv["id"])


_PNG_DATA_URL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def test_run_messages_turn_attachments_into_multimodal_blocks(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("attachments run", instance_id="inst")

    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "root": "",
            "messages": [
                {
                    "role": "user",
                    "content": "read these notes",
                    "attachments": [{"name": "notes.txt", "content": "alpha-file-body"}],
                },
                {"role": "assistant", "content": "got it"},
                {
                    "role": "user",
                    "content": "what is in the picture",
                    "attachments": [
                        {"name": "pixel.png", "content": _PNG_DATA_URL},
                        {"name": "extra.md", "content": "beta-doc-body"},
                    ],
                },
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert len(captured_runs) == 1
    turns = captured_runs[0]["transcript"]
    users = [t for t in turns if t.role == "user"]
    assert len(users) == 2
    assert isinstance(users[0].content, str)
    assert "--- Attached file: notes.txt ---" in users[0].content
    assert "alpha-file-body" in users[0].content

    last_content = users[1].content
    assert isinstance(last_content, list)
    types = [part["type"] for part in last_content]
    assert types == ["text", "image_url"]
    assert "what is in the picture" in last_content[0]["text"]
    assert "beta-doc-body" in last_content[0]["text"]
    assert last_content[1] == {"type": "image_url", "image_url": {"url": _PNG_DATA_URL}}
    # System prompt assembly still returns a plain string.
    assert isinstance(captured_runs[0]["system_prompt"], str)

    # And the loop's request assembly + proxy normalizer keep the image blocks on the wire.
    from core import agent_turn, chat_proxy

    body = agent_turn.request_body(turns, {}, system_prompt="sys")
    normalized = chat_proxy.normalize_chat_payload(body)
    last_user_msg = [m for m in normalized["messages"] if m["role"] == "user"][-1]
    assert any(part["type"] == "image_url" for part in last_user_msg["content"])


def test_run_attachments_reject_bad_shapes_and_oversize_before_start(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("bad attachments", instance_id="inst")

    bad_payloads = [
        [{"role": "user", "content": "x", "attachments": "not-a-list"}],
        [
            {
                "role": "assistant",
                "content": "x",
                "attachments": [{"name": "a.txt", "content": "body"}],
            }
        ],
        [{"role": "user", "content": "x", "attachments": [{"name": "b.bin", "content": "data:application/octet-stream;base64,AAAA"}]}],
        [{"role": "user", "content": "x", "attachments": [{"name": "big.txt", "content": "a" * 200_001}]}],
    ]
    for messages in bad_payloads:
        response = client.post(
            "/api/agent/runs",
            json={"conversation_id": conv["id"], "instance_id": "inst", "messages": messages},
        )
        assert response.status_code == 400, (messages, response.text)
    assert captured_runs == []


def test_resume_transcript_carries_persisted_attachments(api_env):
    _client, agent_api, _config = api_env
    conv = chat_store.create_conversation("resume with image", instance_id="inst")
    msg = chat_store.append_message(
        conv["id"],
        "user",
        "see image",
        attachments=[{"name": "pixel.png", "content": _PNG_DATA_URL}],
    )
    turns = agent_api._resume_transcript(
        {"conversation_id": conv["id"], "last_message_id": msg["id"]}
    )
    assert len(turns) == 1 and turns[0].role == "user"
    assert isinstance(turns[0].content, list)
    assert any(part.get("type") == "image_url" for part in turns[0].content)


def test_knowledge_context_meta_fits_stats_budget_and_persists(api_env):
    _client, agent_api, _config = api_env
    from api import chat as chat_api

    big_sources = [
        {
            "index": i + 1,
            "title": f"文档{i + 1}",
            "page": i + 1,
            "heading": f"第{i + 1}节",
            "snippet": "长" * 600,
        }
        for i in range(30)
    ]
    kb_headers = {"X-LunarShroud-Sources": chat_api._knowledge_sources_header(big_sources)}
    meta = agent_api._knowledge_context_meta(kb_headers)
    assert "sources" in meta and len(meta["sources"]) <= 8
    assert len(json.dumps(meta, ensure_ascii=False).encode("utf-8")) < chat_store.MAX_STATS_BYTES

    # Real RunState.record persistence of a final assistant turn with context_meta.
    conv = chat_store.create_conversation("citations persist", instance_id="inst")
    state = agent_state.RunState(
        id="run_citations_test",
        conversation_id=conv["id"],
        instance_id="inst",
        root="",
        transcript=[],
        params={},
        persist=True,
        context_meta=meta,
    )

    class _Progress:
        pass

    prog = __import__("core.agent_progress", fromlist=["RunProgress"]).RunProgress(state, client=None)
    reply = {"content": "答案[1]", "dropped_turns": 2}
    stats: dict = {"total_tokens": 10}
    prog._merge_context_stats(stats, reply, final=True)
    state.record(
        __import__("core.agent_transcript", fromlist=["assistant_turn"]).assistant_turn(
            "答案[1]", "", []
        ),
        role="assistant",
        content="答案[1]",
        stats=stats,
    )
    loaded = chat_store.get_conversation(conv["id"])
    assistant_rows = [m for m in loaded["messages"] if m["role"] == "assistant"]
    assert len(assistant_rows) == 1
    saved_stats = assistant_rows[0]["stats"]
    assert saved_stats["sources"][0]["title"] == "文档1"
    assert saved_stats["dropped_turns"] == 2


# ---------------------------------------------------------------------------
# P2-3: backend is the single writer of the user message
# ---------------------------------------------------------------------------


def test_run_persists_user_message_once_and_returns_its_row(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("single writer", instance_id="inst")
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [
                {
                    "role": "user",
                    "content": "persist me once",
                    "attachments": [{"name": "note.txt", "content": "attached body"}],
                }
            ],
            "user_message": {
                "content": "persist me once",
                "attachments": [{"name": "note.txt", "content": "attached body"}],
            },
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body["user_message_id"], int)
    stored = body["user_message"]
    assert stored["id"] == body["user_message_id"]
    assert stored["role"] == "user"
    assert stored["content"] == "persist me once"
    assert [item["name"] for item in stored["attachments"]] == ["note.txt"]

    detail = chat_store.get_conversation(conv["id"])
    assert [row["role"] for row in detail["messages"]] == ["user"]
    assert detail["messages"][0]["id"] == body["user_message_id"]

    run = next(r for r in agent_registry.list_runs() if isinstance(r, _StubRun))
    assert run.state.last_message_id == body["user_message_id"]
    assert run.state.transcript[-1].role == "user"
    record = chat_store.get_agent_run(run.state.id)
    assert record["last_message_id"] == body["user_message_id"]

    # Re-sending the identical explicit user_message with the same trailing
    # turn adopts the persisted row instead of creating a duplicate bubble.
    again = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "persist me once"}],
            "user_message": {"content": "persist me once"},
        },
    )
    assert again.status_code == 200, again.text
    # Attachments differ from the adopted row, so a distinct row is appended.
    assert again.json()["user_message_id"] != body["user_message_id"]
    roles = [row["role"] for row in chat_store.get_conversation(conv["id"])["messages"]]
    assert roles == ["user", "user"]


def test_legacy_client_preappended_user_is_adopted_not_duplicated(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("legacy preappend", instance_id="inst")
    pre = chat_store.append_message(
        conv["id"], "user", "already persisted", attachments=[{"name": "a.txt", "content": "body"}]
    )
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [
                {
                    "role": "user",
                    "content": "already persisted",
                    "attachments": [{"name": "a.txt", "content": "body"}],
                }
            ],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["user_message_id"] == pre["id"]
    rows = chat_store.get_conversation(conv["id"])["messages"]
    assert [row["id"] for row in rows] == [pre["id"]]


def test_direct_api_run_persists_trailing_user_message_without_false_duplicate(
    api_env, captured_runs
):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("direct api", instance_id="inst")
    first = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "direct prompt"}],
        },
    )
    assert first.status_code == 200, first.text
    detail = chat_store.get_conversation(conv["id"])
    assert [row["role"] for row in detail["messages"]] == ["user"]
    assert first.json()["user_message_id"] == detail["messages"][0]["id"]

    # A run whose final message is not a user prompt must not invent a user row.
    assistant_tail = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [
                {"role": "user", "content": "direct prompt"},
                {"role": "assistant", "content": "prior answer"},
            ],
        },
    )
    assert assistant_tail.status_code == 200, assistant_tail.text
    assert assistant_tail.json()["user_message_id"] is None
    assert assistant_tail.json()["user_message"] is None
    assert len(chat_store.get_conversation(conv["id"])["messages"]) == 1


def test_run_rolls_back_appended_user_message_when_start_fails(api_env, monkeypatch):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("rollback", instance_id="inst")

    def busy(**_kwargs):
        raise agent_registry.AgentBusyError("2 agent runs are already active")

    monkeypatch.setattr(agent_registry, "start_run", busy)
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "must not orphan"}],
            "user_message": {"content": "must not orphan"},
        },
    )
    assert response.status_code == 429, response.text
    assert chat_store.get_conversation(conv["id"])["messages"] == []


def test_run_validation_failure_writes_no_user_message(api_env, captured_runs):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("invalid", instance_id="inst")
    bad = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "root": 123,
            "messages": [{"role": "user", "content": "never stored"}],
            "user_message": {"content": "never stored"},
        },
    )
    assert bad.status_code == 400
    assert chat_store.get_conversation(conv["id"])["messages"] == []
    assert captured_runs == []


def test_explicit_user_message_is_appended_to_the_transcript_when_absent(
    api_env, captured_runs
):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation("transcript append", instance_id="inst")
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            # A narrow client can send only prior history; the new prompt is
            # carried once in `user_message`.
            "messages": [{"role": "assistant", "content": "previous answer"}],
            "user_message": {"content": "brand new prompt"},
        },
    )
    assert response.status_code == 200, response.text
    turns = captured_runs[-1]["transcript"]
    assert [turn.role for turn in turns] == ["assistant", "user"]
    assert turns[-1].content == "brand new prompt"
    rows = chat_store.get_conversation(conv["id"])["messages"]
    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "brand new prompt")
    ]
    assert rows[0]["id"] == response.json()["user_message_id"]


# ---------------------------------------------------------------------------
# P2-29: storage failures keep their code + CORS through the global handler
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ("database is locked", "storage_busy"),
        ("attempt to write a readonly database", "storage_readonly"),
    ],
)
def test_agent_routes_preserve_storage_error_codes(api_env, monkeypatch, message, code):
    import sqlite3

    client, _agent_api, _config = api_env
    error = sqlite3.OperationalError(message)
    conv = chat_store.create_conversation("storage errors", instance_id="inst")
    chat_store.append_message(conv["id"], "user", "earlier")
    chat_store.upsert_agent_run(
        run_id="run_storage_resume",
        conversation_id=conv["id"],
        status="failed",
        started_at=1.0,
        ended_at=2.0,
        error="boom",
        last_message_id=None,
        config={"root": "", "params": {}},
    )

    def boom(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(chat_store, "get_conversation", boom)
    headers = {"Origin": "http://tauri.localhost"}
    run_response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "hi"}],
        },
        headers=headers,
    )
    assert run_response.status_code == 503, run_response.text
    assert run_response.json().get("code") == code
    assert run_response.headers.get("access-control-allow-origin")

    plan_response = client.get(
        f"/api/agent/conversations/{conv['id']}/plan", headers=headers
    )
    assert plan_response.status_code == 503, plan_response.text
    assert plan_response.json().get("code") == code
    assert plan_response.headers.get("access-control-allow-origin")

    # Resume reads the conversation before rebuilding its transcript.
    resume_response = client.post(
        "/api/agent/runs/run_storage_resume/resume", json={}, headers=headers
    )
    assert resume_response.status_code == 503, resume_response.text
    assert resume_response.json().get("code") == code
    assert resume_response.headers.get("access-control-allow-origin")


# ---------------------------------------------------------------------------
# P3: narrow clients fall back to stored params / system prompt
# ---------------------------------------------------------------------------


def test_narrow_client_falls_back_to_stored_params_and_system_prompt(
    api_env, captured_runs
):
    client, _agent_api, _config = api_env
    conv = chat_store.create_conversation(
        "narrow client",
        instance_id="inst",
        params={
            "temperature": 0.22,
            "top_p": 0.75,
            "thinking": "off",
            "system": "stored system prompt",
        },
    )
    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200, response.text
    kwargs = captured_runs[-1]
    assert kwargs["params"]["temperature"] == 0.22
    assert kwargs["params"]["top_p"] == 0.75
    assert kwargs["params"]["chat_template_kwargs"]["enable_thinking"] is False
    assert kwargs["system_prompt"] == "stored system prompt"

    # An explicit empty system prompt is still respected (a client may clear it
    # for one run), while explicit params override the stored sampling values.
    override = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conv["id"],
            "instance_id": "inst",
            "params": {"temperature": 0.9},
            "system_prompt": "",
            "messages": [{"role": "user", "content": "override"}],
        },
    )
    assert override.status_code == 200, override.text
    kwargs2 = captured_runs[-1]
    assert kwargs2["params"]["temperature"] == 0.9
    assert kwargs2["system_prompt"] == ""


def test_http_default_tools_absent_vs_empty_vs_explicit_list(
    api_env, captured_runs, tmp_path
):
    """HTTP contract for P1-06: absent means all builtins, [] means none."""
    client, _agent_api, _config = api_env
    root = tmp_path / "project"
    root.mkdir()

    def _start(conversation: dict[str, Any], prompt: str) -> dict[str, Any]:
        response = client.post(
            "/api/agent/runs",
            json={
                "conversation_id": conversation["id"],
                "instance_id": "inst",
                "messages": [{"role": "user", "content": prompt}],
            },
        )
        assert response.status_code == 200, response.text
        return captured_runs[-1]

    # New conversation: params has no enabled_tools -> unrestricted; the model
    # receives all 20 static builtin declarations (web search stays off by its
    # own stored/global gate).
    fresh = chat_store.create_conversation(
        "fresh defaults", instance_id="inst", model="D:/models/demo.gguf"
    )
    chat_store.update_conversation(fresh["id"], {"tool_root": str(root)})
    kwargs = _start(fresh, "hello")
    assert kwargs["enabled_tools"] is None
    declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            web_search_enabled=kwargs["web_search_enabled"],
            allowed_tools=kwargs["allowed_tools"],
            enabled_tools=kwargs["enabled_tools"],
            mcp_server_ids=kwargs["mcp_server_ids"],
            include_packs=kwargs["include_tool_packs"],
            sub_agent_allowed=kwargs["sub_agent_allowed"],
            has_root=True,
        )
    }
    assert len(declared) == 20
    assert {
        "sub_agent",
        "plan_write",
        "sequential_thinking",
        "memory_add_note",
        "kb_manage",
        "run_command",
        "move_path",
    } <= declared

    # Explicit empty stored list keeps meaning "no tools at all".
    no_tools = chat_store.create_conversation(
        "no tools",
        instance_id="inst",
        model="D:/models/demo.gguf",
        params={"enabled_tools": []},
    )
    chat_store.update_conversation(no_tools["id"], {"tool_root": str(root)})
    kwargs_empty = _start(no_tools, "hello")
    assert kwargs_empty["enabled_tools"] == []
    assert (
        agent_declarations.tool_declarations(
            enabled_tools=kwargs_empty["enabled_tools"],
            web_search_enabled=False,
            has_root=True,
        )
        == []
    )

    # An explicit stored list still narrows to exactly that list.
    explicit = chat_store.create_conversation(
        "explicit tools",
        instance_id="inst",
        model="D:/models/demo.gguf",
        params={"enabled_tools": ["read_file", "write_file", "sub_agent"]},
    )
    chat_store.update_conversation(explicit["id"], {"tool_root": str(root)})
    kwargs_list = _start(explicit, "hello")
    assert kwargs_list["enabled_tools"] == ["read_file", "write_file", "sub_agent"]
    explicit_declared = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            enabled_tools=kwargs_list["enabled_tools"],
            sub_agent_allowed=kwargs_list["sub_agent_allowed"],
            has_root=True,
        )
    }
    assert explicit_declared == {"read_file", "write_file", "sub_agent"}
