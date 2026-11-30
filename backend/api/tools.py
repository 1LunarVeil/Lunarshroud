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
   "顺带起了三个 MCP 服务器"的副作用。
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
    "memory_read_notes": "读取跨会话持久记忆",
    "memory_add_note": "把一条笔记写进持久记忆",
    "memory_remove_note": "按序号删除一条持久记忆",
    "web_search": "通过用户配置的端点搜索网页（逐次批准）",
    "web_fetch": "抓取一个 URL 的正文文本（逐次批准）",
}

# 静态目录 = 内置全集 + web_search / web_fetch（后者按门禁标注可用性）。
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
    "run_command": "command",
    "sequential_thinking": "thinking",
    "web_search": "network",
    "web_fetch": "network",
}

# web_fetch 是**每一次调用**都要批准的出站动作（与 write 同档），而 web_search
# 沿用 command 类的 per_dial。MCP 与工具包按 per_dial（request 档逐次问，
# delegate 档因 high 风险也问）。
_EVERY_CALL_APPROVAL = frozenset({
    "write_file",
    "edit_file",
    "create_directory",
    "move_path",
    "memory_add_note",
    "memory_remove_note",
    "web_fetch",
})


def _approval_for(name: str, risk: str) -> str:
    if name in _EVERY_CALL_APPROVAL:
        return "every_call"
    if risk == "command":
        return "per_dial"
    return "never"


def _builtin_entries() -> list[dict[str, object]]:
    from config import get_config
    from core import agent_tools, web_fetch

    cfg = get_config()
    gate_reason = web_fetch.gate_reason(cfg)
    entries: list[dict[str, object]] = []
    for name, summary in _BUILTIN_SUMMARIES.items():
        risk = "command" if name in ("web_search", "web_fetch") else agent_tools.RISK_LEVELS.get(name, "normal")
        available = gate_reason is None if name in ("web_search", "web_fetch") else True
        entries.append(
            {
                "name": name,
                "summary": summary,
                "risk": risk,
                "approval": _approval_for(name, risk),
                "category": _BUILTIN_CATEGORIES.get(name, "read"),
                "available": available,
                "unavailable_reason": None if available else gate_reason,
            }
        )
    return entries


def _mcp_server_entries() -> list[dict[str, object]]:
    """注册表的服务器条目；工具列表**只读缓存**（不变量 2）。"""
    from core import mcp_registry, mcp_tools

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


@router.post("/api/tools/mcp-servers/{server_id}/probe")
async def api_probe_mcp_server(server_id: str):
    """连通性检查；**永不 500**（`probe()` 的契约就是报告而不是抛出）。"""
    from core import mcp_client, mcp_registry

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    result = await asyncio.to_thread(mcp_client.probe, server)
    await asyncio.to_thread(mcp_registry.record_probe, server_id, **result)
    return {"probe": result}


@router.post("/api/tools/mcp-servers/{server_id}/refresh")
async def api_refresh_mcp_server(server_id: str):
    """清缓存并重新列出该服务器的工具。失败是 200 里的可读错误，不是 500。"""
    from core import mcp_registry, mcp_tools

    server = await asyncio.to_thread(mcp_registry.get_server, server_id)
    if server is None:
        raise HTTPException(404, "mcp server not found")
    mcp_tools.bust_cache(server_id)
    try:
        tools = await asyncio.to_thread(mcp_tools._tools_for, server)  # noqa: SLF001 - 刷新语义就是绕过 TTL
    except Exception as error:  # noqa: BLE001 - 失败写探针历史后按 200 报告
        message = str(error)
        try:
            await asyncio.to_thread(
                mcp_registry.record_probe,
                server_id,
                status=mcp_registry.PROBE_STATUS_ERROR,
                tool_count=0,
                error=message,
            )
        except mcp_registry.McpRegistryError:
            pass
        return {"tools": [], "tool_count": 0, "error": message}
    disabled = set(server.disabled_tools or [])
    listed = [
        {
            "name": str(tool.get("name") or ""),
            "description": str(tool.get("description") or "")[:300],
            "disabled": str(tool.get("name") or "") in disabled,
        }
        for tool in tools
        if isinstance(tool, dict) and str(tool.get("name") or "").strip()
    ]
    return {"tools": listed, "tool_count": len(tools)}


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
