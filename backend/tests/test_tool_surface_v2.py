"""Phase 6 契约：内置工具扩容、工具包播种/执行、MCP 生命周期。

这些测试钉住四件事：

1. 新加的内置工具（``kb_*`` 与 ``mcp_resource_*``）**默认可用**：不需要用户
   在目录里勾选，声明与执行器一一对应，风险/批准档位只由后端一张表决定。
2. ``kb_*`` 确实通过现有知识库存储执行（同一个 SQLite，不是第二份索引）。
3. 随产品附带的工具包会被播种进 ``DATA_DIR/tools``，且**不覆盖**用户目录；
   启用后通过既有的固定命令执行路径运行。
4. MCP 生命周期是 sync/unsync 成对的：同步成功写缓存、失败清缓存；传输层
   故障会立即放弃该服务器的工具，声明不再声称它可用。

失败形态优先用真实 stdio 子进程复现（与 ``test_mcp_tools.py`` 同一做法），
知识库与工具包用临时目录，不触碰仓库里的数据。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config as backend_config  # noqa: E402
from core import (  # noqa: E402
    agent_batch,
    agent_declarations,
    agent_preview,
    agent_tools,
    kb_tools,
    knowledge_store,
    mcp_client,
    mcp_registry,
    mcp_tools,
    tools_dir,
)

# ---------------------------------------------------------------------------
# 假 MCP 服务器（tools + resources）。
# ---------------------------------------------------------------------------

FAKE_MCP_SERVER = r'''
import json
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
except (AttributeError, OSError):
    pass

TOOLS = [{"name": "echo", "description": "Echo the call.", "inputSchema": {"type": "object"}}]
RESOURCES = [
    {"uri": "demo://note", "name": "note", "description": "A demo note.", "mimeType": "text/plain"}
]


def send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    try:
        message = json.loads(line)
    except ValueError:
        continue
    method = message.get("method")
    request_id = message.get("id")
    # JSON-RPC notifications (`notifications/initialized`) carry no id and MUST NOT
    # be answered. Replying with `id: null` is a response for no request, and the
    # client correctly refuses to pair it with the request in flight.
    if request_id is None:
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": "2024-11-05", "capabilities": {}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = message.get("params") or {}
        send({"jsonrpc": "2.0", "id": request_id, "result": {"content": [{"type": "text", "text": "called " + str(params.get("name"))}]}})
    elif method == "resources/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"resources": RESOURCES}})
    elif method == "resources/read":
        uri = str((message.get("params") or {}).get("uri") or "")
        send({"jsonrpc": "2.0", "id": request_id, "result": {"contents": [{"uri": uri, "mimeType": "text/plain", "text": "resource body for " + uri}]}})
    else:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "unknown method"}})
'''


@pytest.fixture
def mcp_env(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path)
    monkeypatch.setitem(backend_config.get_config(), "mcp_enabled", True)
    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", tmp_path / "knowledge.db")
    mcp_tools.bust_cache()
    yield tmp_path
    mcp_tools.bust_cache()


def _register_fake(data_dir: Path, *, enabled: bool = True) -> dict[str, Any]:
    script = data_dir / "fake_mcp_server.py"
    script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    server = mcp_registry.upsert(
        mcp_registry.validate_server(
            {
                "name": "fixture",
                "type": mcp_registry.TYPE_STDIO,
                "command": sys.executable,
                "args": [str(script)],
                "enabled": enabled,
                "timeout": 15,
            }
        )
    )
    return server.to_dict()


def _seed_knowledge() -> tuple[str, str]:
    knowledge_store.init_db()
    base = knowledge_store.create_base("Fixture Base")
    document = knowledge_store.upsert_document(
        base["id"],
        path="C:/fixture/notes.txt",
        display_name="notes.txt",
        kind="text",
        size_bytes=64,
        mtime=0.0,
        sha256="a" * 64,
        status="pending",
    )
    text = "alpha beta knowledge chunk"
    knowledge_store.replace_chunks(
        base["id"],
        document["id"],
        [
            {
                "text": text,
                "page": 1,
                "heading": "Intro",
                "char_start": 0,
                "char_end": len(text),
                "token_estimate": 5,
            }
        ],
        None,
    )
    return base["id"], document["id"]


# ---------------------------------------------------------------------------
# 默认可用：声明、风险、批准档位、执行器。
# ---------------------------------------------------------------------------

NEW_STATIC_TOOLS = (
    "kb_list",
    "kb_search",
    "kb_read",
    "kb_manage",
    "mcp_resource_list",
    "mcp_resource_read",
)


def test_every_new_builtin_is_declared_default_available_and_runnable(mcp_env):
    # kb_* 与资源工具都进了风险表；两组的**可用性条件**不同：
    # kb_* 无条件声明，资源工具只在 MCP 打开且本次运行绑定了服务器时才有意义
    # （见 `agent_declarations.tool_declarations` 的文档）。无条件声明它们会给
    # 模型一个永远只能报错的工具，而 UI 的风险镜像里也没有这两个名字。
    #
    # **`kb_manage` 是例外（2026-12-08）。** 它曾在这个"都不需要授权目录"的名单
    # 里，但它把模型给的绝对路径直接交给 `collect_paths`（只要求路径是绝对的），
    # 于是 `auto`/`delegate` 档能在没有批准卡的情况下把任意文件吸进知识库，
    # `kb_read` 再把内容读回来——实测能拿到 `config.json` 里的 `api_server_key`。
    # 它现在需要授权目录，由
    # `test_kb_manage_cannot_read_outside_the_authorized_folder` 单独钉住。
    for name in NEW_STATIC_TOOLS:
        assert name in agent_tools.RISK_LEVELS, f"{name} needs a risk class"
        if name == "kb_manage":
            assert name not in agent_tools.ROOTLESS_TOOLS, (
                "kb_manage reads arbitrary absolute paths; it must require a folder"
            )
            continue
        assert name in agent_tools.ROOTLESS_TOOLS, f"{name} must not require a folder"

    plain = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations()
    }
    for name in ("kb_list", "kb_search", "kb_read", "kb_manage"):
        assert name in plain, f"{name} must be declared with no user opt-in"
        assert name in agent_tools.available_tools(), f"{name} has no executor"

    server = _register_fake(mcp_env)
    with_mcp = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(
            mcp_server_ids=[server["id"]]
        )
    }
    for name in ("mcp_resource_list", "mcp_resource_read"):
        assert name in with_mcp, (
            f"{name} must be declared once MCP is on and a server is bound, "
            "without asking the user to opt in per tool"
        )
    # kb_manage 是唯一的写工具，必须逐次批准；其余是读工具。
    assert agent_batch.needs_approval("kb_manage") is True
    assert agent_batch.needs_approval("kb_list") is False
    # 资源来自第三方服务器，沿用 command 类的强制批准。
    assert agent_tools.RISK_LEVELS["mcp_resource_read"] == "command"
    assert agent_batch.needs_approval("mcp_resource_read") is True

    # 执行器对缺参给出可读的 AgentToolError（不是 KeyError/TypeError）。
    for name in ("kb_search", "kb_read", "kb_manage"):
        with pytest.raises(agent_tools.AgentToolError):
            agent_tools.run(name, {}, None, "request")


def test_declared_arguments_match_what_the_executor_accepts():
    """声明里的必填/枚举必须就是执行器真正检查的那几个。"""
    schemas = {
        item["function"]["name"]: item["function"]["parameters"]
        for item in agent_declarations.tool_declarations()
    }
    assert schemas["kb_search"]["required"] == ["query"]
    assert set(schemas["kb_read"]["properties"]) == {
        "base_id",
        "document_id",
        "path",
        "char_start",
        "char_end",
    }
    assert schemas["kb_read"]["required"] == ["base_id"]
    assert set(schemas["kb_manage"]["properties"]) == {
        "action",
        "base_id",
        "name",
        "paths",
        "document_ids",
        "force",
    }
    assert schemas["kb_manage"]["properties"]["action"]["enum"] == [
        "add",
        "create",
        "delete",
        "refresh",
    ]
    resource = {
        item["function"]["name"]: item["function"]["parameters"]
        for item in mcp_tools.mcp_resource_declarations()
    }
    assert resource["mcp_resource_read"]["required"] == ["server_id", "uri"]


def test_kb_list_search_and_read_use_the_existing_store(mcp_env):
    base_id, document_id = _seed_knowledge()

    listed = agent_tools.run("kb_list", {}, None, "request")
    assert listed["tool"] == "kb_list"
    assert any(item["id"] == base_id for item in listed["bases"])

    outline = agent_tools.run("kb_list", {"base_id": base_id}, None, "request")
    assert outline["documents"][0]["document_id"] == document_id

    found = agent_tools.run("kb_search", {"query": "knowledge", "base_ids": [base_id]}, None, "request")
    assert found["count"] >= 1
    assert "knowledge" in found["hits"][0]["content"]

    read = agent_tools.run(
        "kb_read",
        {"base_id": base_id, "document_id": document_id, "char_start": 0, "char_end": 11},
        None,
        "request",
    )
    assert read["content"] == "alpha beta "
    assert read["next_char_start"] == 11


def test_kb_manage_create_is_real_and_missing_base_is_readable(mcp_env):
    created = kb_tools.manage_knowledge({"action": "create", "name": "New Base"})
    assert created["created"]["name"] == "New Base"
    with pytest.raises(kb_tools.KbToolError):
        kb_tools.manage_knowledge({"action": "add", "base_id": "ghost", "paths": ["C:/x.txt"]})
    with pytest.raises(kb_tools.KbToolError):
        kb_tools.manage_knowledge({"action": "nonsense"})


def test_preview_knows_the_new_tools_without_a_root(mcp_env):
    assert agent_preview.describe("kb_list", {}, None)["risk"] == "normal"
    manage = agent_preview.describe(
        "kb_manage", {"action": "create", "name": "Notes"}, None
    )
    assert manage["ok"] is True and manage["risk"] == "write"
    resource = agent_preview.describe(
        "mcp_resource_read", {"server_id": "srv", "uri": "demo://x"}, None
    )
    assert resource["ok"] is True and resource["risk"] == "high"


def test_the_ui_risk_mirror_cannot_drift_from_the_backend():
    """风险档位只有后端一张表；UI 的镜像必须逐项相等。

    `chatTools.ts` 仍保留一份 `TOOL_RISK` 用于聊天页渲染（历史结构）。这份
    镜像不能独立演化：任何名字的档位不一致、或者后端声明了却没有档位，都在
    这里变红。批准档位本身（never/every_call）只从 `/api/tools/catalog` 读。
    """
    source = (
        BACKEND_DIR.parent / "ui" / "src" / "lib" / "ported" / "chatTools.ts"
    ).read_text(encoding="utf-8")
    block = source.split("export const TOOL_RISK", 1)[1].split("});", 1)[0]
    mirrored = dict(re.findall(r"([a-z_]+):\s*'(normal|write|command|high)'", block))
    assert mirrored, "could not extract TOOL_RISK from chatTools.ts"

    for name, risk in mirrored.items():
        if name in ("web_search", "web_fetch"):
            # Outbound tools: their risk is fixed by `web_fetch.gate_reason`, not
            # by `RISK_LEVELS` (they are not in the local dispatch table).
            assert risk == "command"
            continue
        assert agent_tools.RISK_LEVELS.get(name) == risk, (
            f"{name} is {risk!r} in the UI mirror but "
            f"{agent_tools.RISK_LEVELS.get(name)!r} in the backend table"
        )

    declared = {
        item["function"]["name"] for item in agent_declarations.tool_declarations()
    }
    missing = declared - set(mirrored)
    assert not missing, (
        f"declared in the backend but absent from the UI risk mirror: {sorted(missing)}"
    )
    assert agent_tools.RISK_LEVELS["kb_manage"] == "write"


# ---------------------------------------------------------------------------
# 工具包：播种 + 扫描 + 启用 + 执行。
# ---------------------------------------------------------------------------


def _write_pack(root: Path, pack_id: str, *, stdout: str = "pack-ok") -> None:
    pack_dir = root / pack_id
    pack_dir.mkdir(parents=True)
    (pack_dir / "tool.json").write_text(
        json.dumps(
            {
                "name": pack_id,
                "description": "fixture pack",
                "command": sys.executable,
                "args": ["-c", f"print({stdout!r})"],
            }
        ),
        encoding="utf-8",
    )


def test_shipped_packs_are_seeded_once_without_overwriting_user_files(tmp_path, monkeypatch):
    shipped = tmp_path / "shipped"
    _write_pack(shipped, "demo-pack")
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(tools_dir, "shipped_packs_root", lambda: shipped)

    assert tools_dir.ensure_shipped_packs() == 1
    manifest = tools_dir.packs_root() / "demo-pack" / "tool.json"
    assert manifest.is_file()
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    edited = manifest.read_text(encoding="utf-8")

    # 第二次播种：目录已存在 → 不覆盖用户改过的 manifest。
    assert tools_dir.ensure_shipped_packs() == 0
    assert manifest.read_text(encoding="utf-8") == edited


def test_pack_scan_enable_and_execute_via_the_fixed_command_path(tmp_path, monkeypatch):
    monkeypatch.setattr(backend_config, "DATA_DIR", tmp_path / "data")
    _write_pack(tools_dir.packs_root(), "demo-pack")

    packs = {pack["id"]: pack for pack in tools_dir.list_packs()}
    assert packs["demo-pack"]["error"] is None
    # 未启用 = 未声明。
    assert not any(
        item["function"]["name"] == "tool_demo-pack"
        for item in tools_dir.pack_tool_declarations()
    )

    tools_dir.set_pack_enabled("demo-pack", True)
    assert any(
        item["function"]["name"] == "tool_demo-pack"
        for item in tools_dir.pack_tool_declarations()
    )
    result = tools_dir.execute_pack_tool("tool_demo-pack")
    assert "pack-ok" in str(result.get("stdout") or "")


# ---------------------------------------------------------------------------
# MCP 生命周期：sync / unsync / resources / launch。
# ---------------------------------------------------------------------------


def test_sync_populates_the_cache_and_unsync_drops_it(mcp_env):
    server = _register_fake(mcp_env)
    synced = mcp_tools.sync_server(server["id"])
    assert synced == {"status": "ok", "tool_count": 1, "error": None}
    assert server["id"] in mcp_tools._TOOLS_CACHE
    assert mcp_registry.get_server(server["id"]).last_probe["status"] == "ok"

    dropped = mcp_tools.unsync_server(server["id"], "server died")
    assert dropped["status"] == "error"
    assert server["id"] not in mcp_tools._TOOLS_CACHE
    assert mcp_registry.get_server(server["id"]).last_probe["status"] == "error"


def test_a_transport_failure_unsyncs_the_server(mcp_env, monkeypatch):
    server = _register_fake(mcp_env)
    mcp_tools.sync_server(server["id"])
    assert server["id"] in mcp_tools._TOOLS_CACHE

    def die(*_args, **_kwargs):
        raise mcp_client.McpTransportError("broken pipe")

    monkeypatch.setattr(mcp_client, "call_tool", die)
    with pytest.raises(mcp_tools.McpToolError):
        mcp_tools.execute_mcp_tool("mcp__fixture__echo", {})
    assert server["id"] not in mcp_tools._TOOLS_CACHE


def test_sync_failure_is_a_report_not_a_raise(mcp_env, monkeypatch):
    server = _register_fake(mcp_env)

    def refuse(*_args, **_kwargs):
        raise mcp_client.McpTransportError("cannot start")

    monkeypatch.setattr(mcp_client, "initialize_and_list", refuse)
    result = mcp_tools.sync_server(server["id"])
    assert result["status"] == "error" and result["tool_count"] == 0
    assert server["id"] not in mcp_tools._TOOLS_CACHE


def test_launch_resolution_shows_the_absolute_program_and_cwd(mcp_env):
    server = _register_fake(mcp_env, enabled=True)
    record = mcp_registry.get_server(server["id"])
    plan = mcp_client.resolve_launch(record)
    assert plan["resolved_command"]
    assert Path(plan["resolved_command"]).name == Path(sys.executable).name
    assert plan["cwd"] == str(mcp_env)
    assert plan["args"] == record.args
    assert isinstance(plan["env_keys"], list)


def test_resource_declarations_are_gated_and_execution_reads_real_content(mcp_env):
    server = _register_fake(mcp_env)
    declarations = mcp_tools.mcp_resource_declarations()
    assert [item["function"]["name"] for item in declarations] == [
        "mcp_resource_list",
        "mcp_resource_read",
    ]
    # 声明只在全局门禁打开且有绑定时并入。
    names = {
        item["function"]["name"]
        for item in agent_declarations.tool_declarations(mcp_server_ids=[server["id"]])
    }
    assert {"mcp_resource_list", "mcp_resource_read"} <= names

    listed = mcp_tools.execute_mcp_tool(
        "mcp_resource_list", {}, bound_server_ids=[server["id"]]
    )
    assert listed["total"] == 1 and listed["resources"][0]["uri"] == "demo://note"

    read = mcp_tools.execute_mcp_tool(
        "mcp_resource_read",
        {"server_id": server["id"], "uri": "demo://note"},
        bound_server_ids=[server["id"]],
    )
    assert read["content"] == "resource body for demo://note"
    assert read["next_offset"] is None

    paged = mcp_tools.execute_mcp_tool(
        "mcp_resource_read",
        {"server_id": server["id"], "uri": "demo://note", "offset": 999},
        bound_server_ids=[server["id"]],
    )
    assert paged["content"] == "" and paged["next_offset"] is None

    with pytest.raises(mcp_tools.McpToolError):
        mcp_tools.execute_mcp_tool(
            "mcp_resource_read",
            {"server_id": server["id"], "uri": "demo://note"},
            bound_server_ids=["another-server"],
        )


def test_resources_are_refused_when_the_global_switch_is_off(mcp_env, monkeypatch):
    server = _register_fake(mcp_env)
    monkeypatch.setitem(backend_config.get_config(), "mcp_enabled", False)
    with pytest.raises(mcp_tools.McpToolError):
        mcp_tools.execute_mcp_tool(
            "mcp_resource_list", {}, bound_server_ids=[server["id"]]
        )


def test_kb_manage_cannot_read_outside_the_authorized_folder(tmp_path):
    """`kb_manage` names arbitrary absolute paths, so it must be root-confined.

    It was in `ROOTLESS_TOOLS`, which made the chat route skip its "needs an
    authorized root" test entirely, while `kb_tools.manage_knowledge` forwards
    `paths` to `knowledge_extract.collect_paths` — whose only requirement is that
    a path be absolute. Measured end-to-end through the HTTP route on 2026-12-08:
    adding `<DATA_DIR>/config.json` returned 200 with **no approval card** at
    `delegate` or `auto`, and `kb_read` then echoed `api_server_key`.

    Two properties are asserted, and the second is why the first alone is not
    enough: `full` is *defined* as "anywhere the account can reach", so the
    confinement must be lifted there rather than hardcoded.
    """
    assert "kb_manage" not in agent_tools.ROOTLESS_TOOLS, (
        "kb_manage is rootless again; the route will skip the root requirement and "
        "the model can ingest any absolute path with no approval"
    )

    root = tmp_path / "authorized"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("API_KEY=leak", encoding="utf-8")

    for level in ("auto", "delegate", "request"):
        with pytest.raises(agent_tools.AgentToolError) as caught:
            agent_tools.run(
                "kb_manage",
                {"action": "add", "base_id": "kb_any", "paths": [str(outside)]},
                str(root),
                level,
            )
        assert "outside-root" in str(caught.value), (
            f"at {level} the refusal must name the reason, got: {caught.value}"
        )

    # At `full` the path check is lifted, so the failure must be about the missing
    # knowledge base instead — proving the confinement, not everything, was removed.
    with pytest.raises(agent_tools.AgentToolError) as caught:
        agent_tools.run(
            "kb_manage",
            {"action": "add", "base_id": "kb_any", "paths": [str(outside)]},
            str(root),
            "full",
        )
    assert "outside-root" not in str(caught.value), (
        "full must not confine paths; AGENTS §2.37 says only the root check is lifted"
    )


def test_per_tool_disable_is_filtered_from_declarations_and_execution(mcp_env):
    server = _register_fake(mcp_env)
    payload = {key: value for key, value in server.items() if key != "last_probe"}
    payload["disabled_tools"] = ["echo"]
    mcp_registry.upsert(mcp_registry.validate_server(payload))
    mcp_tools.bust_cache()
    declarations = mcp_tools.mcp_tool_declarations([server["id"]])
    assert declarations == []
    with pytest.raises(mcp_tools.McpToolError):
        mcp_tools.execute_mcp_tool("mcp__fixture__echo", {})
