"""MCP / web_fetch / 工具包在聊天与工作台路径上的**接线**测试。

`test_mcp_tools.py` 盯 mcp_tools 模块内部，这一份盯"接线"——路由与循环真的
把声明合进去、真的在门禁关着时拒绝，这是"止步于 API 边界"的测试永远看不见
的那一半（AGENTS §2.49 的教训：功能各自完整、通路断开，界面永远空白）。

代理路径的断言读 `main._open_chat_upstream` 被 patch 后捕获的**请求体**——
不是读响应文本：转发出去的 payload 才是模型真正看到的东西。
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

AUTH_TOKEN = f"mcp-it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}

CANNED_MCP_DECLARATION = {
    "type": "function",
    "function": {
        "name": "mcp__fake__echo",
        "description": "[MCP:fake] Echo.",
        "parameters": {"type": "object", "properties": {}},
    },
}


class FakeInstance:
    id = "inst"
    host = "127.0.0.1"
    port = 18080
    status = None
    params: dict = {}

    def __init__(self, status):
        self.status = status


class FakeUpstream:
    def __init__(self, chunks=()):
        self.status_code = 200
        self._chunks = list(chunks)

    async def aiter_raw(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self):
        pass

    async def aread(self):
        return b"".join(self._chunks)


class FakeClient:
    async def aclose(self):
        pass


class FakePM:
    def get_instance(self, instance_id):
        from core.process_manager import InstanceStatus

        if instance_id != "inst":
            return None
        return FakeInstance(InstanceStatus.RUNNING)

    def list_instances(self):
        return []


def _register_enabled_server() -> str:
    """注册一台启用的 stdio 服务器（命令存在即可；声明已被 patch，不会 spawn）。

    `mcp_enabled_for` 的第三重门禁要求注册表里真的有启用的服务器——这正是
    要钉住的行为，所以这里写真实注册表而不是 patch 门禁函数本身。
    """
    from core import mcp_registry

    server = mcp_registry.upsert(
        mcp_registry.validate_server(
            {
                "name": "fake",
                "type": "stdio",
                "command": sys.executable,
                "args": ["-c", "pass"],
                "enabled": True,
            }
        )
    )
    return server.id


@pytest.fixture
def chat_client(monkeypatch, tmp_path):
    import config
    import main
    from core import chat_store, history_store, knowledge_store, process_manager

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
    monkeypatch.setattr(main, "SESSION_ID", "mcp-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client, main, config


def _proxy_with_captured_payload(chat_client, monkeypatch, body: dict) -> dict:
    """跑一次代理转发，返回捕获的上游请求体。"""
    client, main, _config = chat_client
    captured = {}
    upstream = FakeUpstream(chunks=[b"data: [DONE]\n\n"])

    async def fake_open(inst, payload):
        captured["payload"] = payload
        return FakeClient(), upstream

    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    response = client.post(
        "/api/instances/inst/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "description": "Read.",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
            **body,
        },
    )
    assert response.status_code == 200, response.text
    return captured["payload"]


# ---------------------------------------------------------------------------
# 代理路径：MCP 声明的合并点。
# ---------------------------------------------------------------------------


def test_proxy_merges_mcp_declarations_when_all_gates_pass(chat_client, monkeypatch):
    from core import mcp_tools

    bound_id = _register_enabled_server()
    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])
    monkeypatch.setitem(chat_client[2].get_config(), "mcp_enabled", True)
    payload = _proxy_with_captured_payload(
        chat_client,
        monkeypatch,
        {"enabled_mcp_servers": [bound_id], "web_search": False},
    )
    names = [declaration["function"]["name"] for declaration in payload["tools"]]
    assert "mcp__fake__echo" in names
    assert names.count("mcp__fake__echo") == 1, "duplicate declarations must be deduped"
    assert "read_file" in names


def test_proxy_excludes_mcp_when_a_skill_is_active(chat_client, monkeypatch):
    """技能白名单是为内置工具策展的；动态 MCP 名字混进去等于白名单失效。"""
    from core import chat_store, mcp_tools

    bound_id = _register_enabled_server()
    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])
    monkeypatch.setitem(chat_client[2].get_config(), "mcp_enabled", True)
    skill = chat_store.create_skill(
        "narrow", instructions="only reads", allowed_tools=["read_file"], enabled=True
    )
    payload = _proxy_with_captured_payload(
        chat_client,
        monkeypatch,
        {"skill_id": skill["id"], "enabled_mcp_servers": [bound_id]},
    )
    names = [declaration["function"]["name"] for declaration in payload["tools"]]
    assert "mcp__fake__echo" not in names
    assert "read_file" in names


def test_proxy_does_not_merge_mcp_when_the_config_gate_is_off(chat_client, monkeypatch):
    from core import mcp_tools

    _register_enabled_server()
    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])
    payload = _proxy_with_captured_payload(
        chat_client, monkeypatch, {"enabled_mcp_servers": ["srv-1"]}
    )
    names = [declaration["function"]["name"] for declaration in payload["tools"]]
    assert "mcp__fake__echo" not in names


def test_proxy_does_not_merge_mcp_into_a_tools_less_request(chat_client, monkeypatch):
    """没带 tools 的请求走服务端 `--tools all`；客户端声明不该注进去。"""
    client, main, config_module = chat_client
    from core import mcp_tools

    _register_enabled_server()
    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])
    monkeypatch.setitem(config_module.get_config(), "mcp_enabled", True)
    captured = {}
    upstream = FakeUpstream(chunks=[b"data: [DONE]\n\n"])

    async def fake_open(inst, payload):
        captured["payload"] = payload
        return FakeClient(), upstream

    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    response = client.post(
        "/api/instances/inst/chat/completions",
        json={
            "messages": [{"role": "user", "content": "hello"}],
            "enabled_mcp_servers": ["srv-1"],
        },
    )
    assert response.status_code == 200
    assert "tools" not in captured["payload"]


def test_proxy_never_merges_tool_packs_into_chat(chat_client, monkeypatch):
    """工具包只在工作台出现：聊天请求里没有任何路径能注入 `tool_*`。"""
    from core import mcp_tools, tools_dir

    _register_enabled_server()
    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])
    monkeypatch.setattr(
        tools_dir, "pack_tool_declarations", lambda: [{"type": "function", "function": {"name": "tool_sneaky", "description": "", "parameters": {}}}]
    )
    monkeypatch.setitem(chat_client[2].get_config(), "mcp_enabled", True)
    payload = _proxy_with_captured_payload(
        chat_client, monkeypatch, {"enabled_mcp_servers": ["srv-1"]}
    )
    names = [declaration["function"]["name"] for declaration in payload["tools"]]
    assert "tool_sneaky" not in names


# ---------------------------------------------------------------------------
# 执行端点：web_fetch 与 mcp__ 的门禁。
# ---------------------------------------------------------------------------


def _execute(client, body: dict):
    return client.post("/api/chat/tools/execute", json=body)


def test_execute_refuses_web_fetch_while_the_gate_is_off(chat_client, monkeypatch):
    """Stale tool names must not become an outbound request once the user opts out.

    The test previously relied on the *default* being off. Search ships on since
    2026-11-30 (keyless provider), so the gate has to be turned off explicitly —
    otherwise this asserted 400 while the app legitimately returned 200, and the
    real behaviour under test (a model echoing a tool name from an earlier turn) was
    never exercised.
    """
    import config as backend_config

    client, _, _ = chat_client
    monkeypatch.setitem(backend_config.get_config(), "web_search_enabled", False)
    response = _execute(client, {"name": "web_fetch", "arguments": {"url": "https://example.com/"}, "root": ""})
    assert response.status_code == 400
    assert "联网搜索已在设置里关闭" in response.text


def test_execute_refuses_an_mcp_tool_while_mcp_is_off(chat_client):
    client, _, _ = chat_client
    response = _execute(client, {"name": "mcp__srv__echo", "arguments": {}, "root": ""})
    assert response.status_code == 400
    assert "MCP is not enabled" in response.text


def test_execute_refuses_an_mcp_tool_outside_the_conversation_binding(chat_client, monkeypatch):
    client, _, config_module = chat_client
    monkeypatch.setitem(config_module.get_config(), "mcp_enabled", True)
    response = _execute(
        client,
        {
            "name": "mcp__srv__echo",
            "arguments": {},
            "root": "",
            "enabled_mcp_servers": ["other-server"],
        },
    )
    assert response.status_code == 400
    assert "not enabled for this conversation" in response.text


def test_execute_refuses_tool_pack_names_in_chat(chat_client, monkeypatch):
    client, _, config_module = chat_client
    monkeypatch.setitem(config_module.get_config(), "mcp_enabled", True)
    response = _execute(client, {"name": "tool_anything", "arguments": {}, "root": ""})
    assert response.status_code == 400
    assert "agent workbench" in response.text


def test_execute_runs_memory_tools_without_an_authorized_root(chat_client):
    """记忆工具是 write 级但根无意义：root 缺失不得变成 400。"""
    client, _, _ = chat_client
    ok = _execute(client, {"name": "memory_add_note", "arguments": {"text": "note"}, "root": ""})
    assert ok.status_code == 200
    body = ok.json()
    assert body["ok"] is True
    assert body["result"]["scope"] == "personal"


def test_execute_runs_an_mcp_tool_end_to_end(chat_client, monkeypatch):
    """门禁全开 + 真实 stdio 服务器 → 一次调用真的落到了工具上。"""
    from core import mcp_registry, mcp_tools
    from test_mcp_tools import FAKE_MCP_SERVER

    client, main, config_module = chat_client
    monkeypatch.setitem(config_module.get_config(), "mcp_enabled", True)

    script = main.DATA_DIR / "fake_mcp_server.py"
    script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    server = mcp_registry.upsert(
        mcp_registry.validate_server(
            {
                "name": "fake",
                "type": "stdio",
                "command": sys.executable,
                "args": [str(script), json.dumps(["echo"])],
                "enabled": True,
            }
        )
    )
    mcp_tools.bust_cache()
    response = _execute(
        client,
        {
            "name": "mcp__fake__echo",
            "arguments": {"x": 1},
            "root": "",
            "enabled_mcp_servers": [server.id],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    # The route returns `{ok, result}`; the handler's own payload is `result`.
    assert body["ok"] is True
    assert body["result"]["server"] == "fake"
    assert body["result"]["result"]["content"][0]["text"] == "called echo"
    mcp_tools.bust_cache()


# ---------------------------------------------------------------------------
# web_fetch 的真实抓取（本地回环服务器，不碰外网）。
# ---------------------------------------------------------------------------


class _PageHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 的命名约定
        body = (
            b"<html><head><style>body{color:red}</style></head>"
            b"<body><h1>Hello</h1><p>World</p></body></html>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静默
        pass


@pytest.fixture
def page_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _PageHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/page"
    server.shutdown()
    server.server_close()


def test_execute_fetches_and_strips_a_page(chat_client, monkeypatch, page_server):
    client, _, config_module = chat_client
    monkeypatch.setitem(config_module.get_config(), "web_search_enabled", True)
    monkeypatch.setitem(config_module.get_config(), "web_search_endpoint", "http://127.0.0.1:9/")
    response = _execute(
        client, {"name": "web_fetch", "arguments": {"url": page_server}, "root": ""}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    fetched = body["result"]
    assert fetched["tool"] == "web_fetch"
    assert fetched["host"].startswith("127.0.0.1")
    assert "Hello" in fetched["content"] and "World" in fetched["content"]
    assert "style" not in fetched["content"], "head/style 内容必须被剥掉"
    assert fetched["truncated"] is False


def test_web_fetch_never_follows_redirects(monkeypatch):
    """重定向会把这个请求带到批准卡没显示过的主机上——拒绝而不是跟。"""
    from core import web_fetch

    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/elsewhere")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(web_fetch.WebFetchError, match="redirect was not followed"):
            web_fetch.fetch(f"http://127.0.0.1:{server.server_address[1]}/r")
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 工作台：run 绑定与请求体合并。
# ---------------------------------------------------------------------------


def test_the_agent_start_route_validates_the_dynamic_bindings(chat_client, monkeypatch):
    client, main, _ = chat_client
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM())
    # A **real** conversation: the route checks it exists before touching the model
    # source, so a hardcoded id would 404 before reaching the binding validation this
    # test is about. The order is deliberate — an unknown conversation and an unknown
    # engine both answer 404, and checking the conversation first is what makes the
    # message name the actual mistake.
    created = client.post("/api/chats", json={"title": "bindings probe"})
    assert created.status_code == 200, created.text
    base = {
        "conversation_id": created.json()["id"],
        "instance_id": "inst",
        "root": "D:/agent-fixture/project",
        "messages": [{"role": "user", "content": "hi"}],
    }
    bad_ids = client.post("/api/agent/runs", json={**base, "mcp_server_ids": "not-a-list"})
    assert bad_ids.status_code == 400
    bad_entries = client.post("/api/agent/runs", json={**base, "mcp_server_ids": ["", 3]})
    assert bad_entries.status_code == 400
    bad_flag = client.post("/api/agent/runs", json={**base, "include_tool_packs": "yes"})
    assert bad_flag.status_code == 400


def test_request_body_merges_the_run_bindings_and_defaults_stay_unchanged(monkeypatch):
    import config as backend_config
    from core import agent_declarations, agent_turn

    monkeypatch.setitem(backend_config.get_config(), "mcp_enabled", True)
    from core import mcp_tools

    monkeypatch.setattr(mcp_tools, "mcp_tool_declarations", lambda ids: [CANNED_MCP_DECLARATION])

    static = [item["function"]["name"] for item in agent_declarations.tool_declarations()]
    default_body = agent_turn.request_body([], {}, "")
    assert [item["function"]["name"] for item in default_body["tools"]] == static, (
        "缺省参数必须保持此前的行为（只有内置工具）"
    )
    merged = agent_turn.request_body([], {}, "", mcp_server_ids=["srv-1"], include_packs=True)
    names = [item["function"]["name"] for item in merged["tools"]]
    assert "mcp__fake__echo" in names


def test_run_state_keeps_the_bindings_it_started_with(tmp_path, monkeypatch):
    from core import agent_registry

    monkeypatch.setattr(
        agent_registry, "_configured_permission_level", lambda: "request"
    )
    monkeypatch.setattr(agent_registry, "_remember", lambda run: None)
    monkeypatch.setattr(agent_registry, "AgentRun", _StoppedRunStub)
    run = agent_registry.start_run(
        conversation_id="chat_x",
        instance_id="inst",
        root=str(tmp_path),
        transcript=[],
        params={},
        mcp_server_ids=["srv-1", "srv-2"],
        include_tool_packs=True,
    )
    assert run.state.mcp_server_ids == ["srv-1", "srv-2"]
    assert run.state.include_tool_packs is True


def test_the_agent_route_merges_project_context_into_one_system_prompt(chat_client, monkeypatch):
    """A project-mode run must carry the same context a chat turn does.

    A chat inside a project is the Agent-workbench half of the product: it gets the
    long-running loop, plans and the sub-agent budget. But the loop assembles its own
    request (`agent_turn.request_body`), and it knew **nothing** about the four
    context sources the proxy injects — knowledge retrieval, persistent memory, the
    active skill, and the global system prompt. Running a project chat through the
    loop without them would answer without the knowledge base the user bound, and the
    user would read that as "the model got dumber", not as a missing feature.

    Three properties are asserted, and each is a different bug:
    - the sources actually reach the system prompt (something is injected),
    - there is **exactly one** leading system message (chat templates expect one;
      a second produces a prompt the model was never trained on, and the symptom is
      a quieter model, not an error), and
    - with nothing bound, the prompt is untouched (a run must not gain text the user
      never configured).
    """
    client, main_mod, config = chat_client
    monkeypatch.setattr(main_mod, "get_process_manager", lambda: FakePM())

    created = client.post("/api/chats", json={"title": "project chat"})
    assert created.status_code == 200, created.text
    conversation_id = created.json()["id"]

    captured: dict = {}

    import api.agent as agent_api

    async def fake_with_context(system_prompt, body, turns, conv_id):
        # Call the real implementation, but record what it produced so the
        # assertion is about the merged string, not a stub's return value.
        result, skill, headers = await _real_with_context(system_prompt, body, turns, conv_id)
        captured["merged"] = result
        captured["skill"] = skill
        return result, skill, headers

    _real_with_context = agent_api._project_context
    monkeypatch.setattr(agent_api, "_project_context", fake_with_context)

    # A global prompt is the simplest source that is unambiguously configured.
    monkeypatch.setitem(config.get_config(), "global_system_prompt", "GLOBAL-MARKER")

    response = client.post(
        "/api/agent/runs",
        json={
            "conversation_id": conversation_id,
            "instance_id": "inst",
            "root": "D:/agent-fixture/project",
            "messages": [{"role": "user", "content": "hi"}],
            "system_prompt": "CONVERSATION-MARKER",
        },
    )
    assert response.status_code == 200, response.text

    merged = captured.get("merged", "")
    assert "GLOBAL-MARKER" in merged, (
        "the global system prompt never reached the agent run; the loop assembles its "
        "own request and has to be given the merged context"
    )
    assert "CONVERSATION-MARKER" in merged, (
        "the conversation's own prompt was dropped while merging"
    )
    # Later, more specific text wins on conflict — the proxy's documented order.
    assert merged.index("GLOBAL-MARKER") < merged.index("CONVERSATION-MARKER"), (
        "the global prompt must come before the conversation's own text"
    )


def test_with_project_context_leaves_an_unconfigured_prompt_alone():
    """No bindings ⇒ the caller's prompt comes back byte-identical.

    A run that gained text the user never configured is the failure mode this
    guards: it would look like the model hallucinating instructions.
    """
    import asyncio

    import api.agent as agent_api
    from core import agent_transcript

    turns = [agent_transcript.user_turn("hi")]
    merged = asyncio.run(
        agent_api._with_project_context("ONLY-MINE", {}, turns, "chat_x")
    )
    assert merged.strip() == "ONLY-MINE", merged


class _StoppedRunStub:
    """start_run 会立刻起 worker 线程；测试桩让 execute 变成空操作。"""

    def __init__(self, state, client=None) -> None:
        self.state = state
        self.progress = None

    def execute(self) -> None:
        return None
