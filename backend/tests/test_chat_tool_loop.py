"""工具调用闭环的契约测试。

2026-11-02 实机审计发现工具链路**四个断点**，界面上有批准按钮、执行端点也能跑，
但整条链路是不可用的演示态。每条断点单独一个测试，防止它们重新长回来：

1. ``POST /api/chats/{id}/messages`` 漏传 ``tool_call_id`` → tool 消息落库必 400，
   工具已经执行、结果却写不进库。
2. ``_normalize_chat_payload`` 只保留 ``{role, content}`` → assistant 的
   ``tool_calls`` 被剥掉，模型下一轮看不到自己发起过调用。
3. ``conversations`` 没有工具授权目录列 → 刷新后「授权」丢失。
4. tool 结果只活在内存 → 重载后已执行的调用又被当成待批准。
   （第 4 条的前端部分由浏览器验收覆盖；后端这侧的证据是 tool 消息必须带
   ``tool_call_id``，前端才能据此回填。）

会话令牌一律运行时生成：它是本次进程内的临时字符串，不是凭据。写字面量会让
密钥扫描器每轮报一次"硬编码凭据"，而断言语义完全不变（中间件只比字符串）。
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

AUTH_TOKEN = f"tool-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def client(monkeypatch, tmp_path):
    import config
    import main
    from core import chat_store, history_store, process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "tool-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as test_client:
        yield test_client, main


def _new_conversation(client) -> str:
    response = client.post("/api/chats", json={"title": "tools"})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_tool_message_with_call_id_is_persisted(client):
    """断点 1：tool 消息必须能落库。

    后端 ``append_message`` 一直支持 ``tool_call_id``，但路由没把 body 里的值
    传下去 —— 于是任何 tool 消息都返回 400。这条测试直接打路由，因此能抓住
    "参数在半路丢了"这种只在 HTTP 层可见的缺陷。
    """
    test_client, _ = client
    conversation_id = _new_conversation(test_client)

    response = test_client.post(
        f"/api/chats/{conversation_id}/messages",
        json={"role": "tool", "content": "file body", "tool_call_id": "call-1"},
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["role"] == "tool"
    assert saved["tool_call_id"] == "call-1"

    detail = test_client.get(f"/api/chats/{conversation_id}").json()
    tool_messages = [m for m in detail["messages"] if m["role"] == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0]["tool_call_id"] == "call-1"


def test_tool_message_without_call_id_is_rejected(client):
    """没有 id 的 tool 消息必须被拒（否则模型无法把它对回调用）。"""
    test_client, _ = client
    conversation_id = _new_conversation(test_client)
    response = test_client.post(
        f"/api/chats/{conversation_id}/messages",
        json={"role": "tool", "content": "orphan"},
    )
    assert response.status_code == 400
    assert "tool_call_id" in response.text


def test_assistant_tool_calls_survive_payload_normalization():
    """断点 2：assistant 的 tool_calls 必须原样带到上游。

    ``_normalize_chat_payload`` 曾只保留 ``{role, content}``，把 tool_calls
    整段剥掉 —— 模型下一轮看不到自己发起过调用，tool 结果成了无人认领的文本。
    """
    from core import chat_proxy

    payload = chat_proxy.normalize_chat_payload(
        {
            "messages": [
                {"role": "user", "content": "read the file"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-9",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
                        }
                    ],
                },
                {"role": "tool", "content": "hello", "tool_call_id": "call-9"},
            ]
        }
    )
    assistant = payload["messages"][1]
    assert assistant["tool_calls"][0]["id"] == "call-9"
    assert assistant["tool_calls"][0]["function"]["name"] == "read_file"
    # 配对 id 必须逐字保留，截断或改写都会让 tool 消息对不上。
    assert payload["messages"][2]["tool_call_id"] == "call-9"


def test_malformed_history_tool_calls_are_dropped_not_fatal():
    """历史里一条脏 tool_calls 不该让整个会话发不出去。

    与请求侧的 ``_normalize_tools`` 不同：那是"声明"，坏形状该 400；
    这是历史记录，丢弃那一条并让对话继续才是对的。
    """
    from core import chat_proxy

    payload = chat_proxy.normalize_chat_payload(
        {
            "messages": [
                {"role": "user", "content": "hi"},
                {
                    "role": "assistant",
                    "content": "ok",
                    # 缺 id / 缺 function：都必须被安静丢弃
                    "tool_calls": [{"type": "function"}, {"id": "x"}, "not-an-object"],
                },
            ]
        }
    )
    assistant = payload["messages"][1]
    assert "tool_calls" not in assistant
    assert assistant["content"] == "ok"


def test_tool_root_is_persisted_per_conversation(client):
    """断点 3：工具授权目录必须按会话持久化。

    授权范围不能跨会话继承（在 A 会话授权了 D:\\work，B 会话不该因此也能读），
    所以它是一等列而不是全局配置。
    """
    test_client, _ = client
    first = _new_conversation(test_client)
    second = _new_conversation(test_client)

    updated = test_client.patch(
        f"/api/chats/{first}", json={"tool_root": "D:/work/project"}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["tool_root"] == "D:/work/project"

    # 另一个会话不受影响 —— 这条是"不能跨会话继承"的断言。
    other = test_client.get(f"/api/chats/{second}").json()
    assert other.get("tool_root") in (None, "")

    # 重新读取（等价于刷新页面后拉详情）仍然拿得到授权。
    again = test_client.get(f"/api/chats/{first}").json()
    assert again["tool_root"] == "D:/work/project"


def test_tool_root_can_be_cleared(client):
    """空串 = 撤销授权，而不是"授权根目录"。"""
    test_client, _ = client
    conversation_id = _new_conversation(test_client)
    test_client.patch(f"/api/chats/{conversation_id}", json={"tool_root": "D:/work"})
    cleared = test_client.patch(f"/api/chats/{conversation_id}", json={"tool_root": ""})
    assert cleared.status_code == 200
    assert cleared.json().get("tool_root") in (None, "")


def test_the_consent_level_reaches_the_executor(client, tmp_path):
    """The dial has to arrive at `agent_tools.run`, not stop at the settings page.

    Before 2026-11-29 the four levels were read only by `agent_registry` — a surface
    the product does not have — and `/api/chat/tools/execute` always called
    `agent_tools.run` with its default level. Picking `full` in Settings therefore
    changed nothing a user could observe, and `delegate`/`auto` did not exist for
    chat at all.

    This test spies on the executor rather than asserting behaviour twice: what
    matters is that **the body's level is the level the executor receives**, since
    the executor is the one place that both decides path confinement and runs the
    command. `request` stays the default for a body that omits the field, so an old
    client keeps the strict behaviour.
    """
    test_client, main = client
    from core import agent_tools

    seen: list[str] = []
    original = agent_tools.run

    def spy(name, arguments, root, permission_level="request"):
        seen.append(permission_level)
        return {"ok": True, "result": "ok"}

    agent_tools.run = spy  # type: ignore[assignment]
    try:
        for level in ("request", "delegate", "auto", "full"):
            response = test_client.post(
                "/api/chat/tools/execute",
                json={
                    "name": "sequential_thinking",
                    "arguments": {"thought": "x"},
                    "root": "",
                    "permission_level": level,
                },
            )
            assert response.status_code == 200, response.text

        # Omitted → the stricter default, never "whatever was last used".
        response = test_client.post(
            "/api/chat/tools/execute",
            json={"name": "sequential_thinking", "arguments": {"thought": "x"}, "root": ""},
        )
        assert response.status_code == 200, response.text

        # An unknown level is refused, not coerced (a typo must not grant `full`).
        response = test_client.post(
            "/api/chat/tools/execute",
            json={
                "name": "sequential_thinking",
                "arguments": {"thought": "x"},
                "root": "",
                "permission_level": "yolo",
            },
        )
        assert response.status_code == 400, response.text
    finally:
        agent_tools.run = original  # type: ignore[assignment]

    assert seen == ["request", "delegate", "auto", "full", "request"], seen


def test_full_reaches_outside_the_folder_and_the_other_levels_do_not(client, tmp_path):
    """`full` is the only level where a path outside the authorized root is legal.

    Two halves, both required: `request` must refuse the escape (the boundary that
    makes `auto` defensible), and `full` must actually read the file (otherwise
    "full" is a label on a still-confined executor). Only asserting the refusal
    would pass on an implementation that rejects everything.
    """
    test_client, _ = client
    root = tmp_path / "root"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (outside / "secret.txt").write_text("reachable", encoding="utf-8")

    target = str(outside / "secret.txt")

    confined = test_client.post(
        "/api/chat/tools/execute",
        json={
            "name": "read_file",
            "arguments": {"path": target},
            "root": str(root),
            "permission_level": "request",
        },
    )
    assert confined.status_code == 400, confined.text

    unconfined = test_client.post(
        "/api/chat/tools/execute",
        json={
            "name": "read_file",
            "arguments": {"path": target},
            "root": str(root),
            "permission_level": "full",
        },
    )
    assert unconfined.status_code == 200, unconfined.text
    # The route's envelope: `{ok, result}`, and the read handler's payload is `result`.
    envelope = unconfined.json()
    assert envelope["ok"] is True
    assert "reachable" in str(envelope["result"].get("content", ""))


def test_a_skill_allow_list_also_gates_the_network_and_mcp_branches(client):
    """The skill's allow-list must cover **every** tool category, not just built-ins.

    Third-party audit F3 (2026-12-08): the `allowed_tools` check sat *after* the
    `web_search` / `mcp__` / `tool_` fast-return branches, so an active skill that
    forbade `web_fetch` or `mcp__srv__tool` still let those names through when the
    model echoed one from an earlier turn. Declaration filtering is advice to the
    model; the executor is the authorisation.

    Before the fix, `web_search` with a restrictive allow-list executed (or failed
    later on its own config gate) instead of being refused with the skill message.
    """
    test_client, _main = client
    conversation_id = _new_conversation(test_client)

    for tool in ("web_search", "web_fetch", "mcp__any__thing"):
        response = test_client.post(
            "/api/chat/tools/execute",
            json={
                "name": tool,
                "arguments": {"query": "x"} if tool != "mcp__any__thing" else {},
                "root": "",
                "conversation_id": conversation_id,
                # The skill allows exactly one unrelated tool.
                "allowed_tools": ["read_file"],
            },
        )
        assert response.status_code == 400, (
            f"{tool} was not gated by the skill allow-list: "
            f"{response.status_code} {response.text[:160]}"
        )
        assert "not enabled by the active skill" in response.text, (
            f"{tool} was refused for the wrong reason: {response.text[:160]}"
        )


def test_the_skill_allow_list_is_resolved_on_the_server(client):
    """Omitting `allowed_tools` must not widen what a skill permits.

    Merged audit 2.3 (2026-12-08): `executeTool`'s request type in
    `ui/src/lib/api/index.ts` has no `allowed_tools` field and `grep` across
    `ui/src` finds it only in the skill *editor* — so `body.get("allowed_tools")`
    was always `None` and the check was dead. Worse, even if the frontend had sent
    it, that would put the authorisation decision in the client.

    The conversation's pinned skill is now the authority: a tool the skill forbids
    is refused even when the request says nothing about skills.
    """
    test_client, _main = client
    import config
    from core import chat_store

    conversation_id = _new_conversation(test_client)
    skill = chat_store.create_skill(
        "read_only",
        "只读",
        ["read_file"],
    )
    chat_store.update_conversation(
        conversation_id, {"params": {"skill_id": skill["id"]}}
    )

    response = test_client.post(
        "/api/chat/tools/execute",
        json={
            "name": "run_command",
            "arguments": {"argv": ["echo", "x"]},
            "root": str(config.DATA_DIR),
            "conversation_id": conversation_id,
            # Deliberately absent: the server must not need to be told.
        },
    )
    assert response.status_code == 400, (
        f"a skill-limited conversation executed a forbidden tool: "
        f"{response.status_code} {response.text[:160]}"
    )
    assert "not enabled by the active skill" in response.text

