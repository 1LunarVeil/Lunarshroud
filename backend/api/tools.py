"""工具目录路由：内置工具、MCP 服务器与工具目录（``DATA_DIR/tools``）的统一只读面。

**为什么要有这条路由**：设置页/工具页要渲染"这个产品有哪些工具、各自要不要
批准、现在可不可用"，而这些事实分散在 `agent_tools`（静态表）、`mcp_registry`
（服务器注册表）与 `tools_dir`（磁盘扫描）里。前端逐个拼装就会复制出第二份
判定——所以这里一个目录端点给全，**所有分类/批准档位/可用性判断都由后端给**
（与 ``/api/agent/tools`` 同一条纪律：UI 不能列出一个后端不会执行的能力）。

三条不变量：

1. **环境变量的值永远不出后端。** MCP 服务器的 `env` 是密钥级的用户输入
   （AGENTS §2.40），响应里只出现键名（`env_keys`）或掩码（`to_public()`）。
2. **目录 GET 不 spawn 进程、不发网络请求。** 服务器工具列表读的是缓存；
   探测/刷新才有 I/O，并且是显式的 POST 动作。渲染一张目录页不能有
   "顺带起了三个 MCP 服务器"的副作用。唯一的写副作用是首次读取时把随产品
   附带的工具包**复制**进 ``DATA_DIR/tools``（本地文件复制，只补缺失目录）。
3. **校验错误是 400 的可读句子**（§2.39），注册表未知 id 是 404；probe 永不
   raise——失败是 200 里带 ``status: error`` 的探针结果，不是 500。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

router = APIRouter()

# ---------------------------------------------------------------------------
# 内置工具目录。
# ---------------------------------------------------------------------------

# UI 面向的一句话摘要（中文）。声明文本给模型看（`agent_declarations`），
# 这份摘要给人看——两者受众不同，不共用文案。
_BUILTIN_SUMMARIES: dict[str, str] = {
    "read_file": "读取授权目录内的文本文件",
    "file_glob_search": "按通配符模式列出授权目录内的文件",
    "grep_search": "在授权目录内的文本文件中搜索字符串",
    "list_directory": "列出授权目录内一个子目录的直接子项",
    "get_file_info": "查看文件或目录的大小、修改时间与类型",
    "write_file": "在授权目录内创建或覆盖一个文本文件（原子写入）",
    "edit_file": "在授权目录内精确替换文件中的一段文本",
    "create_directory": "在授权目录内创建目录（含父目录）",
    "move_path": "在授权目录内移动或重命名文件/目录",
    "run_command": "在授权目录内运行一个程序（无 shell，逐次批准）",
    "sequential_thinking": "把复杂推理拆成带编号的步骤并自我校对（无副作用）",
    # Missing until 2026-12-08 (third-party audit F2): the tool was declared,
    # previewable and executable, yet invisible in the catalogue the user reads.
    # A capability the model can use and the UI cannot list is a product-level
    # documentation defect.
    "plan_write": "发布执行计划作为契约，批准后按步骤执行（request 档需批准）",
    "sub_agent": "把自包含的只读调查交给串行子代理并取回结论（只读、不可再派生）",
    "memory_read_notes": "读取跨会话持久记忆",
    "memory_add_note": "把一条笔记写进持久记忆",
    "memory_remove_note": "按序号删除一条持久记忆",
    "kb_list": "列出本地知识库，或展开一个库的文档清单",
    "kb_search": "在本地知识库中检索（默认关键词，可选语义）",
    "kb_read": "读取知识库中一篇文档的正文（支持分页）",
    "kb_manage": "管理本地知识库：新建库、导入文件、删除文档、重建索引（逐次批准）",
    "mcp_resource_list": "列出已启用 MCP 服务器发布的资源",
    "mcp_resource_read": "读取一个 MCP 资源（逐次批准）",
    "web_search": "通过所选搜索服务商搜索网页（默认静默执行并留痕）",
    "web_fetch": "抓取一个 URL 的正文文本（默认静默执行并留痕）",
}

# 静态目录 = 全部内置工具 + web_search / web_fetch（按门禁标注可用性）+
# mcp_resource_list / mcp_resource_read（静态名字，按 MCP 门禁标注可用性）。
# **动态名字（mcp__* / tool_*）不进这份列表**：它们是数据驱动的，出现在
# static 目录里会让前端镜像追逐一个移动的集合（test_frontend_contracts 对
# 非 mcp__/tool_ 前缀的名字断言集合相等）。
_BUILTIN_CATEGORIES: dict[str, str] = {
    "read_file": "read",
    "file_glob_search": "read",
    "grep_search": "read",
    "list_directory": "read",
    "get_file_info": "read",
    "memory_read_notes": "read",
    "write_file": "write",
    "edit_file": "write",
    "create_directory": "write",
    "move_path": "write",
    "memory_add_note": "write",
    "memory_remove_note": "write",
    "kb_list": "read",
    "kb_search": "read",
    "kb_read": "read",
    "kb_manage": "write",
    "mcp_resource_list": "command",
    "mcp_resource_read": "command",
    "run_command": "command",
    "sequential_thinking": "thinking",
    "plan_write": "thinking",
    "sub_agent": "thinking",
    "web_search": "network",
    "web_fetch": "network",
}

# 写完即落盘的工具每次调用都必须让用户确认。联网检索默认静默
# （`web_tools_auto_approve`），关闭该设置后 web_search/web_fetch 也按
# every_call 报告。MCP 与工具包按 per_dial。
_EVERY_CALL_APPROVAL = frozenset({
    "write_file",
    "edit_file",
    "create_directory",
    "move_path",
    "memory_add_note",
    "memory_remove_note",
    "kb_manage",
    "mcp_resource_list",
    "mcp_resource_read",
})


def _approval_for(name: str, risk: str, *, auto_approve_web: bool = True) -> str:
    """How often this tool asks, derived from the dial instead of a second table.

    The earlier version was `every_call` membership + `risk == "command"` →
    `per_dial` + everything else `never`, which silently said `never` for
    `plan_write`: it is not a write and its risk is `normal`, yet
    `tool_permissions.requires_approval("request", ...)` stops it (it is a
    `CONTRACT_TOOLS` member). Third-party audit F2 caught the mismatch.

    Asking the authority keeps one implementation. Three readable answers:
    ``every_call`` — asks at every level; ``per_dial`` — asks at `request` (and at
    `delegate` for high risk); ``never`` — reads never ask.
    """
    from core import agent_tools, tool_permissions

    if name in tool_permissions.NETWORK_TOOLS and not auto_approve_web:
        return "every_call"
    if name in _EVERY_CALL_APPROVAL:
        return "every_call"
    asks_at_request = tool_permissions.requires_approval(
        "request",
        tool=name,
        risk=risk,
        is_write=(name in agent_tools.WRITE_TOOLS or name in agent_tools.COMMAND_TOOLS),
        auto_approve_web=auto_approve_web,
    )
    if not asks_at_request:
        return "never"
    return "per_dial"


def _builtin_entries() -> list[dict[str, object]]:
    from config import get_config
    from core import agent_tools, mcp_tools, web_fetch

    cfg = get_config()
    auto_approve_web = bool(cfg.get("web_tools_auto_approve", True))
    gate_reason = web_fetch.gate_reason(cfg)
    resource_reason: str | None = None
    if not cfg.get("mcp_enabled"):
        resource_reason = "MCP 未启用"
    elif mcp_tools.enabled_server_count() == 0:
        resource_reason = "没有启用的 MCP 服务器"
    entries: list[dict[str, object]] = []
    for name, summary in _BUILTIN_SUMMARIES.items():
        if name in ("web_search", "web_fetch"):
            risk = "command"
            available = gate_reason is None
            reason = gate_reason
        elif mcp_tools.is_resource_tool(name):
            risk = "command"
            available = resource_reason is None
            reason = resource_reason
        else:
            risk = agent_tools.RISK_LEVELS.get(name, "normal")
            available = True
            reason = None
        entries.append(
            {
                "name": name,
                "summary": summary,
                "risk": risk,
                "approval": _approval_for(name, risk, auto_approve_web=auto_approve_web),
                "category": _BUILTIN_CATEGORIES.get(name, "read"),
                "available": available,
                "unavailable_reason": None if available else reason,
            }
        )
    return entries


def _mcp_server_entries() -> list[dict[str, object]]:
    """注册表的服务器条目；工具列表**只读缓存**（不变量 2）。

    `launch` 是**推导出来的启动计划**（绝对程序、完整 argv、工作目录、env
    键名），与参考产品的 `mcpLaunch` 对齐：页面能显示"到底会执行什么"，
    而不是一行裸 `npx`。它只读 PATH / 文件是否存在，不 spawn、不发网络请求。
    """
    from core import mcp_client, mcp_registry, mcp_tools

    entries: list[dict[str, object]] = []
    for server in mcp_registry.list_servers():
        probe = server.last_probe if isinstance(server.last_probe, dict) else None
        status = str(probe.get("status")) if probe and probe.get("status") in ("ok", "error") else "unprobed"
        cached = mcp_tools._TOOLS_CACHE.get(server.id)  # noqa: SLF001 - 目录只读缓存
        cached_tools = cached[0] if cached else []
        disabled = set(server.disabled_tools or [])
        endpoint = server.url if server.type in mcp_registry.HTTP_TYPES else server.command
        entries.append(
            {
                "id": server.id,
                "name": server.name,
                "type": server.type,
                "endpoint": endpoint,
                "enabled": server.enabled,
                "status": status,
                "tool_count": int(probe.get("tool_count") or 0) if probe else 0,
                "last_probe": probe,
                "launch": mcp_client.resolve_launch(server),
                # 只有键名，永远没有值（不变量 1）。
                "env_keys": [str(key) for key in (server.env or {})],
                "tools": [
                    {
                        "name": str(tool.get("name") or ""),
                        "description": str(tool.get("description") or "")[:300],
                        "disabled": str(tool.get("name") or "") in disabled,
                    }
                    for tool in cached_tools
                    if isinstance(tool, dict) and str(tool.get("name") or "").strip()
                ],
            }
        )
    return entries


# ---------------------------------------------------------------------------
# 内置工具目录端点。
# ---------------------------------------------------------------------------


@router.get("/api/tools/catalog")
async def api_tools_catalog():
    """内置工具 + MCP 服务器 + 工具目录包，一页给全。"""
    from config import get_config
    from core import tools_dir

    # 首次打开工具页时把随产品附带的工具包播种进 DATA_DIR/tools（只补缺失的
    # 目录，绝不覆盖用户改过的 manifest）。这是本地文件复制：不 spawn、不联网。
    await asyncio.to_thread(tools_dir.ensure_shipped_packs)
    packs = tools_dir.list_packs()
    catalog_packs = [
        {
            "id": pack["id"],
            "name": pack["name"],
            "description": pack["description"],
            "enabled": pack["enabled"],
            "error": pack["error"],
            "command_display": pack["command_display"],
        }
        for pack in packs
    ]
    return {
        "builtins": await asyncio.to_thread(_builtin_entries),
        "mcp_enabled": bool(get_config().get("mcp_enabled")),
        "mcp_servers": await asyncio.to_thread(_mcp_server_entries),
        "tool_dir": {
            "path": tools_dir.dir_path(),
            "packs": catalog_packs,
        },
        "dir_path": tools_dir.dir_path(),
    }


# ---------------------------------------------------------------------------
# MCP 服务器管理端点。
# ---------------------------------------------------------------------------


@router.post("/api/tools/mcp-servers", status_code=201)
async def api_create_mcp_server(body: dict):
    """注册一个 MCP 服务器（默认 ``enabled: false``——注册不等于启用）。"""
    from core import mcp_registry

    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    try:
        server = await asyncio.to_thread(mcp_registry.validate_server, body)
        server = await asyncio.to_thread(mcp_registry.upsert, server)
    except (mcp_registry.McpRegistryError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    return {"server": server.to_public()}


@router.put("/api/tools/mcp-servers/{server_id}")
async def api_update_mcp_server(server_id: str, body: dict):
    from core import mcp_registry, mcp_tools

    existing = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if existing is None:
        raise HTTPException(404, "mcp server not found")
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    # 合并：PUT 是"整份提交"，但 id 与探针历史是调用方不该碰的字段——保留
    # 旧值（upsert 也会保，先在这里并进去让 validate 拿到正确的 id）。
    payload = {**existing.to_dict(), **body, "id": server_id}
    payload.pop("last_probe", None)
    try:
        server = await asyncio.to_thread(mcp_registry.validate_server, payload)
        server = await asyncio.to_thread(mcp_registry.upsert, server)
    except (mcp_registry.McpRegistryError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    # 配置变了（命令/URL/参数），缓存的工具列表可能已经不是这台服务器的了。
    mcp_tools.bust_cache(server_id)
    return {"server": server.to_public()}


@router.delete("/api/tools/mcp-servers/{server_id}")
async def api_delete_mcp_server(server_id: str):
    from core import mcp_registry, mcp_tools

    removed = await asyncio.to_thread(mcp_registry.delete_server, server_id)
    if not removed:
        raise HTTPException(404, "mcp server not found")
    mcp_tools.bust_cache(server_id)
    return {"deleted": server_id}


@router.post("/api/tools/mcp-servers/{server_id}/tools")
async def api_set_mcp_tool_disabled(server_id: str, body: dict):
    """逐个工具启用/停用（``disabled_tools`` 的原子开关）。

    单独一个端点而不是"把整份 disabled_tools 再 PUT 回来"：目录里只缓存
    当前工具列表，用缓存重建整张名单会把**本轮没列出来**的旧条目悄悄丢掉。
    这里只增删一个名字。停用不改变服务器配置，所以工具缓存保持有效。
    """
    from core import mcp_registry

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    name = str(body.get("name") or "").strip()
    disabled = body.get("disabled")
    if not name:
        raise HTTPException(400, "name must be a non-empty string")
    if not isinstance(disabled, bool):
        raise HTTPException(400, "disabled must be true|false")
    current = [item for item in (server.disabled_tools or []) if item != name]
    if disabled:
        current.append(name)
    payload = {**server.to_dict(), "id": server_id, "disabled_tools": current}
    try:
        updated = await asyncio.to_thread(mcp_registry.validate_server, payload)
        updated = await asyncio.to_thread(mcp_registry.upsert, updated)
    except (mcp_registry.McpRegistryError, ValueError) as error:
        raise HTTPException(400, str(error)) from error
    return {"server": updated.to_public()}


@router.post("/api/tools/mcp-servers/{server_id}/probe")
async def api_probe_mcp_server(server_id: str):
    """连通性检查；**永不 500**（`probe()` 的契约就是报告而不是抛出）。

    探针与「同步」是同一件事：连上、初始化、列出工具。因此这里直接走
    `sync_server`，成功时会顺带把工具列表写进缓存——探针报告 "ok" 而目录里
    工具列表仍是空的，是自相矛盾的状态。
    """
    from core import mcp_registry, mcp_tools

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    result = await asyncio.to_thread(mcp_tools.sync_server, server_id)
    return {"probe": result}


@router.post("/api/tools/mcp-servers/{server_id}/sync")
async def api_sync_mcp_server(server_id: str):
    """重新同步一台服务器的工具列表。失败是 200 里的可读错误，不是 500。"""
    from core import mcp_registry, mcp_tools

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    result = await asyncio.to_thread(mcp_tools.sync_server, server_id)
    return {"sync": result, "tools": _cached_mcp_tools(server_id)}


@router.post("/api/tools/mcp-servers/{server_id}/unsync")
async def api_unsync_mcp_server(server_id: str):
    """放弃该服务器的工具缓存（服务器死亡 / 传输层故障时的显式动作）。"""
    from core import mcp_registry, mcp_tools

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    result = await asyncio.to_thread(
        mcp_tools.unsync_server, server_id, "unsynchronised by request"
    )
    return {"unsync": result, "tools": []}


@router.post("/api/tools/mcp-servers/{server_id}/refresh")
async def api_refresh_mcp_server(server_id: str):
    """清缓存并重新列出该服务器的工具。失败是 200 里的可读错误，不是 500。"""
    from core import mcp_registry, mcp_tools

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    result = await asyncio.to_thread(mcp_tools.sync_server, server_id)
    disabled = set(server.disabled_tools or [])
    listed = [
        {**tool, "disabled": tool["name"] in disabled}
        for tool in _cached_mcp_tools(server_id)
    ]
    return {"tools": listed, "tool_count": len(listed), "error": result["error"]}


def _cached_mcp_tools(server_id: str) -> list[dict[str, object]]:
    """缓存里的工具（已裁剪 description）。**不触发同步**。"""
    from core import mcp_tools

    cached = mcp_tools._TOOLS_CACHE.get(server_id)  # noqa: SLF001 - 目录/刷新只读缓存
    tools = cached[0] if cached else []
    return [
        {
            "name": str(tool.get("name") or ""),
            "description": str(tool.get("description") or "")[:300],
        }
        for tool in tools
        if isinstance(tool, dict) and str(tool.get("name") or "").strip()
    ]


# ---------------------------------------------------------------------------
# 工具目录（磁盘包）端点。
# ---------------------------------------------------------------------------


def _pack_public(pack: dict) -> dict:
    return {
        "id": pack["id"],
        "name": pack["name"],
        "description": pack["description"],
        "enabled": pack["enabled"],
        "error": pack["error"],
        "command_display": pack["command_display"],
    }


@router.post("/api/tools/dir-packs/scan")
async def api_scan_dir_packs():
    """重新扫描工具目录。错误包以 ``error`` 字段呈现，绝不让一次坏 manifest 500。"""
    from core import tools_dir

    await asyncio.to_thread(tools_dir.ensure_shipped_packs)
    packs = await asyncio.to_thread(tools_dir.list_packs)
    return {"path": tools_dir.dir_path(), "packs": [_pack_public(pack) for pack in packs]}


@router.put("/api/tools/dir-packs/{pack_id}")
async def api_set_dir_pack_enabled(pack_id: str, body: dict):
    from core import tools_dir

    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(400, "body must carry enabled: true|false")
    try:
        pack = await asyncio.to_thread(tools_dir.set_pack_enabled, pack_id, body["enabled"])
    except ValueError as error:
        # 未知包与"错误包拒绝启用"都是用户可见的拒绝，400 而不是 500。
        raise HTTPException(400, str(error)) from error
    return {"pack": _pack_public(pack)}


@router.get("/api/tools/dir-packs/path")
async def api_dir_packs_path():
    """产品工具目录路径（UI 的"打开目录"按钮）。"""
    from core import tools_dir

    return {"path": tools_dir.dir_path()}
