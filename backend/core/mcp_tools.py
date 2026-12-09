"""把注册表里的 MCP 服务器变成模型可见的工具声明，并执行对它们的调用。

Wave 2 的接入层：`mcp_registry` 存"用户配了什么"，`mcp_client` 会话一次 JSON-RPC
对话；本模块回答两个问题——**模型看到什么**（`mcp_tool_declarations`）与
**调用怎么落到真实服务器**（`execute_mcp_tool`）。

三条刻意的设计决定，每条都有事故背景或审计背景：

1. **MCP 调用永远按最高风险分级（`high`）。** 第三方工具的行为完全不可知：它
   可以在用户机器上写文件、发网络请求。`delegate` 档只对 `high` 询问，所以
   "MCP 一律 high"正是"delegate 档每次 MCP 调用都要问"的实现机制。**已知边界
   （诚实披露）**：`auto` / `full` 档不询问是四档拨盘的定义本身；用户选了
   `auto`，就是"常规调用不再问"。`disabled_auto_approve_tools` 的完整语义
   （连"会话内免批准"也不许）目前只能在聊天执行端点与 UI 契约上强制
   （执行端点天然是人批准的；UI 不得为这类工具提供"本次会话免批准"选项），
   工作台循环里 `allow_session` 对它的短路由 `agent_batch` 的通用逻辑处理，
   那不在本 wave 的可改文件清单里。

2. **wire 名是 ASCII slug，CJK 身份会丢。** `mcp__<server>__<tool>` 里的两段
   都被清洗成 ``[A-Za-z0-9_-]``：不少 provider 对工具名里的非 ASCII 直接拒绝
   整个请求，一个带中文服务器名的 MCP 注册会让**所有**工具调用都失败——这比
   "中文服务器名变成 server-2"严重得多。清洗为空的段落回退到固定词根，同名
   冲突用数字后缀消解。**冲突消解必须全局计算**（对全部启用的服务器算一遍，
   再按会话绑定取子集）：如果按"本次请求里的那几个"算，同一个服务器在不同
   会话里会拿到不同后缀，模型声明时看到的名字在执行时就解析不到了。

3. **工具列表有 60 秒 TTL 缓存。** 每次声明/执行都 initialize 一遍 stdio 服务器
   意味着每轮对话都 spawn 一个进程（还要付 1-3 秒握手）。缓存按服务器 id 记
   ``(tools, 时间戳)``；刷新路由显式清缓存。**列表失败不是静默的**：失败会写进
   `record_probe`（注册表的探针历史），然后该服务器被跳过——跳过是"这个服务
   器此刻不可用"的正确表达，而不是把一次探针失败变成整轮对话的 500。
"""
from __future__ import annotations

import re
import time
from collections.abc import Sequence
from typing import Any

from core import mcp_client, mcp_registry

WIRE_PREFIX = "mcp__"
# 不少 provider 把工具名钉在 64 字符以内；留一位余量。
MAX_WIRE_NAME_CHARS = 63
MAX_DESCRIPTION_CHARS = 300
# 工具列表缓存的存活时间。实测一次 stdio initialize+tools/list 在 0.5-3 秒之间，
# 每轮对话都做一遍不现实；60 秒足够覆盖一次多轮工作台运行，又不会把"用户刚在
# 设置里改了服务器"晾太久——设置页的刷新路由会显式清缓存。
CACHE_TTL_SECONDS = 60.0

#: MCP 工具的风险分级，永远 `high`（见模块 docstring 第 1 条）。
MCP_TOOL_RISK = "high"

# ---------------------------------------------------------------------------
# MCP resources（协议的「资源」半边）
# ---------------------------------------------------------------------------
#
# 与 ``mcp__*`` 工具不同，资源没有「每服务器一个 wire 名」——它是协议级操作，
# 名字固定，服务器范围由请求作用域（会话绑定 / ``server_ids`` 参数）决定。
# 两者共用同一个执行器、同一个全局门禁与同一条绑定复检，不另开执行路径。
RESOURCE_LIST_TOOL = "mcp_resource_list"
RESOURCE_READ_TOOL = "mcp_resource_read"
RESOURCE_TOOLS = frozenset({RESOURCE_LIST_TOOL, RESOURCE_READ_TOOL})

MAX_RESOURCE_SERVERS = 10
MAX_RESOURCE_ENTRIES = 200
MAX_RESOURCE_TEXT_CHARS = 20000

RESOURCE_DECLARATIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": RESOURCE_LIST_TOOL,
            "description": (
                "列出已启用 MCP 服务器发布的资源（uri、名称、MIME 类型）。"
                "资源不属于工具调用，读取时用 mcp_resource_read 传 (server_id, uri)。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选：只列出这些服务器的资源；省略表示本次运行绑定的全部服务器。",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": RESOURCE_READ_TOOL,
            "description": (
                "读取一个 MCP 资源。server_id 与 uri 来自 mcp_resource_list 的输出；"
                "长文本可用 offset 分页，返回的 next_offset 是下一页起点。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "server_id": {"type": "string", "description": "发布该资源的 MCP 服务器 id。"},
                    "uri": {"type": "string", "description": "资源 uri（来自 mcp_resource_list）。"},
                    "offset": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "起始字符偏移（0 起），用于分页读取。",
                    },
                },
                "required": ["server_id", "uri"],
            },
        },
    },
]


def is_resource_tool(name: Any) -> bool:
    """``mcp_resource_list`` / ``mcp_resource_read`` 的静态名字判定。"""
    return str(name or "").strip() in RESOURCE_TOOLS


def mcp_resource_declarations() -> list[dict[str, Any]]:
    """资源工具的声明。**全局 MCP 门禁由调用方检查**（与 `mcp_tool_declarations` 一致）。"""
    return [dict(item) for item in RESOURCE_DECLARATIONS]

# Allowed slug characters. **Underscore is excluded on purpose**: `__` separates the
# fields of a wire name (`mcp__<server>__<tool>`), so a server name containing it would
# let the parser attribute the tool to a different server. See `_slugify`.
_SLUG_OK_RE = re.compile(r"[^A-Za-z0-9-]+")
_SLUG_DASHES_RE = re.compile(r"-{2,}")

#: 全局（进程级）工具列表缓存：server id → (tools, monotonic 读取时间)。
_TOOLS_CACHE: dict[str, tuple[list[dict[str, Any]], float]] = {}


class McpToolError(Exception):
    """一次 MCP 工具声明/执行失败；消息可读、可回到模型或界面。"""


def is_mcp_tool(name: Any) -> bool:
    """前缀判定。动态名字**不进**静态派发表（见 `core/agent_tools` 的注释）。"""
    text = str(name or "")
    return text.startswith(WIRE_PREFIX) and len(text) > len(WIRE_PREFIX)


def _slugify(text: Any) -> str:
    """清洗成 ASCII slug。中文等非 ASCII 一律变 ``-``（docstring 第 2 条）。

    **下划线也归一成 `-`**（审计待验证项，2026-11-30 实测确认）。

    `__` 是 wire 名的字段分隔符：`mcp__<server>__<tool>`。旧正则把 `_` 留在
    允许字符里，于是服务器名 `a__b` 的 slug 仍是 `a__b`，wire 名变成
    `mcp__a__b__echo` —— 而 `server_id_for_wire` 用 `partition("__")` 解析，
    得到服务器 `a`、工具 `b__echo`。实测确认：一台名字里带双下划线的服务器，
    它的工具会被判给**另一台**叫 `a` 的服务器，聊天路径的绑定检查因此检查了
    错误的对象。

    slug 是**我们自己生成的标识符**，不是用户数据的表示，所以把 `_` 归一成 `-`
    不损失可读性：用户看到的服务器/工具原始名称来自注册表，不是这里。
    """
    cleaned = _SLUG_DASHES_RE.sub("-", _SLUG_OK_RE.sub("-", str(text or "").strip()))
    return cleaned.strip("-_")[:40]


def _server_slug(server: mcp_registry.McpServer) -> str:
    return _slugify(server.name) or "server"


def _tool_slug(tool_name: Any) -> str:
    return _slugify(tool_name) or "tool"


def bust_cache(server_id: str | None = None) -> None:
    """清掉缓存（`/refresh` 路由用）。不指定 id 就全清。"""
    if server_id is None:
        _TOOLS_CACHE.clear()
    else:
        _TOOLS_CACHE.pop(server_id, None)


def _tools_for(server: mcp_registry.McpServer, *, cached_only: bool = False) -> list[dict[str, Any]] | None:
    """服务器的工具列表，带 TTL 缓存；失败写探针历史后抛错。

    ``cached_only=True`` 时不发起任何连接（预览路径用）：缓存未命中返回
    ``None``——预览绝不该为了渲染一张批准卡而 spawn 一个 MCP 服务器进程。
    """
    cached = _TOOLS_CACHE.get(server.id)
    now = time.monotonic()
    if cached is not None and now - cached[1] < CACHE_TTL_SECONDS:
        return cached[0]
    if cached_only:
        return None
    try:
        tools = mcp_client.initialize_and_list(server)
    except Exception as error:  # noqa: BLE001 - initialize_and_list 承诺只抛 McpError，
        # 但探针边界（§2.39.2）要求这里对任何异常形态都可读。
        message = str(error)
        try:
            mcp_registry.record_probe(server.id, status=mcp_registry.PROBE_STATUS_ERROR, tool_count=0, error=message)
        except mcp_registry.McpRegistryError:
            pass  # 注册表写不进去不影响"跳过这个服务器"的决定
        raise McpToolError(message) from error
    _TOOLS_CACHE[server.id] = (tools, now)
    return tools


def _enabled_servers() -> list[mcp_registry.McpServer]:
    return [server for server in mcp_registry.list_servers() if server.enabled]


def enabled_server_count() -> int:
    """目录页判断资源工具可用性时用的计数（不探针、不 spawn）。"""
    return len(_enabled_servers())


# ---------------------------------------------------------------------------
# 生命周期：sync / unsync（探针、缓存与声称的工具必须同时成立）
# ---------------------------------------------------------------------------


def sync_server(server_id: str) -> dict[str, Any]:
    """重新连接一台服务器、刷新工具缓存并写入探针历史。

    这是「探针」与「刷新」的共同实现：探针报告的就是同步的结果，刷新做的
    就是重新同步。成功时把工具列表写进缓存，失败时清空缓存并记录错误——
    「缓存里还留着上次的工具，但服务器已经死了」是这里唯一要避免的状态。
    """
    server = mcp_registry.get_server(str(server_id or ""))
    if server is None:
        raise McpToolError("unknown MCP server: " + str(server_id or ""))
    bust_cache(server.id)
    try:
        tools = mcp_client.initialize_and_list(server)
    except Exception as error:  # noqa: BLE001 - probe/refresh 的契约是可读报告
        message = str(error)
        _record_probe_quietly(server.id, message)
        return {"status": mcp_registry.PROBE_STATUS_ERROR, "tool_count": 0, "error": message}
    _TOOLS_CACHE[server.id] = (tools, time.monotonic())
    _record_probe_quietly(server.id, None, tool_count=len(tools))
    return {"status": mcp_registry.PROBE_STATUS_OK, "tool_count": len(tools), "error": None}


def unsync_server(server_id: str, reason: str = "") -> dict[str, Any]:
    """放弃一台服务器的工具缓存（服务器死亡 / 传输层故障）。

    清缓存是**立即**生效的：下一次声明构建缓存未命中，会重新尝试同步；
    如果仍然失败，该服务器被跳过（`_build_index` 的既有行为），于是会话里
    不会继续出现一台已经不可用的服务器的工具。
    """
    text = str(server_id or "").strip()
    if not text:
        raise McpToolError("a server id is required")
    bust_cache(text)
    message = str(reason or "the MCP server is unreachable")
    _record_probe_quietly(text, message)
    return {"status": mcp_registry.PROBE_STATUS_ERROR, "tool_count": 0, "error": message}


def _record_probe_quietly(
    server_id: str, error: str | None, *, tool_count: int = 0
) -> None:
    try:
        mcp_registry.record_probe(
            server_id,
            status=(
                mcp_registry.PROBE_STATUS_OK
                if error is None
                else mcp_registry.PROBE_STATUS_ERROR
            ),
            tool_count=tool_count,
            error=error,
        )
    except mcp_registry.McpRegistryError:
        pass  # 注册表写不进去不影响"这台服务器此刻不可用"的结论


def _build_index(*, cached_only: bool = False) -> dict[str, tuple[mcp_registry.McpServer, dict[str, Any]]]:
    """wire 名 → (服务器, 工具) 的**全局**索引（docstring 第 2 条）。

    两个来源都是稳定序：注册表按文件序、工具列表按服务器声明序，所以同一份
    注册表在两次构建之间产生**同一个**映射——声明路径与执行路径因此永不漂移。
    ``cached_only=True`` 时只统计已有缓存的服务器（映射可能与完整索引不同，
    所以只用于预览展示，不用于执行）。
    """
    index: dict[str, tuple[mcp_registry.McpServer, dict[str, Any]]] = {}
    used: set[str] = set()
    for server in _enabled_servers():
        try:
            tools = _tools_for(server, cached_only=cached_only)
        except McpToolError:
            # 失败已记录进探针历史；这里只影响"哪些工具可用"，不该让其它
            # 服务器一起陪葬。
            continue
        if tools is None:
            continue
        server_part = _server_slug(server)
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            tool_name = str(tool.get("name") or "").strip()
            if not tool_name:
                continue
            # **disabled_tools 的工具也进索引**：这样 (a) 禁用一个工具不会移动
            # 它后面其它工具的数字后缀（wire 名对注册表的 disabled 状态稳定），
            # (b) 执行路径能对 stale 名字报"这个工具已被禁用"，而不是撒谎说
            # "不存在"。声明路径在下游过滤。
            wire = WIRE_PREFIX + server_part + "__" + _tool_slug(tool_name)
            # 超长先截（给数字后缀留 3 位），再消解冲突。
            wire = wire[: MAX_WIRE_NAME_CHARS - 3]
            candidate = wire
            serial = 2
            while candidate in used:
                candidate = f"{wire}-{serial}"
                serial += 1
            used.add(candidate)
            index[candidate] = (server, tool)
    return index


def _normalized_parameters(schema: Any) -> dict[str, Any]:
    """把服务器的 inputSchema 规范成 OpenAI 风格的 object 参数。

    缺失或形状不对时回退到空 object 模式：一个说谎的 schema 不该把整份声明
    弄丢（模型至少还能看见工具名），但也不能把非 object 的 schema 原样交给
    provider——那会让请求被拒。
    """
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return {"type": "object", "properties": {}}
    return schema


def mcp_tool_declarations(server_ids: list[str]) -> list[dict[str, Any]]:
    """把指定服务器（按会话绑定）的工具翻成声明。

    **全局门禁（`mcp_enabled`）由调用方检查**：声明合并点（`agent_declarations`、
    聊天代理）各自已经持有 config，这里再查一次只会让"门禁关着但缓存着一份
    旧列表"这种状态更难排查。服务器级门禁（registry `enabled`）在这里查。
    """
    if not server_ids:
        return []
    wanted = {str(item) for item in server_ids if isinstance(item, str) and item}
    if not wanted:
        return []
    index = _build_index()
    declarations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for wire, (server, tool) in index.items():
        if server.id not in wanted or wire in seen:
            continue
        if str(tool.get("name") or "") in set(server.disabled_tools or []):
            # disabled_tools 在声明处过滤（执行处复检拒绝）。
            continue
        seen.add(wire)
        description = str(tool.get("description") or "").strip()
        declarations.append(
            {
                "type": "function",
                "function": {
                    "name": wire,
                    "description": (
                        f"[MCP:{server.name}] {description[:MAX_DESCRIPTION_CHARS]}"
                    ),
                    "parameters": _normalized_parameters(tool.get("inputSchema")),
                },
            }
        )
    return declarations


def describe_wire(wire_name: str) -> dict[str, Any] | None:
    """只凭**缓存**解析 wire 名，供预览路径使用；绝不起进程。

    返回 ``{"server": 显示名, "tool": 工具名}``，缓存没覆盖到就返回 ``None``
    （预览退回到 wire 名本身，照样能画卡）。这与 ``execute_mcp_tool`` 的完整
    解析是两个函数：执行必须联网复检，预览必须零 I/O——用一个带开关的函数
    会让"这次解析到底连没连"变成读代码才能回答的问题。
    """
    index = _build_index(cached_only=True)
    entry = index.get(str(wire_name or ""))
    if entry is None:
        return None
    server, tool = entry
    return {"server": server.name, "tool": str(tool.get("name") or "")}


def server_id_for_wire(wire_name: str) -> str | None:
    """wire 名里的服务器段 → 注册表 id；**只用注册表，不联网**。

    会话绑定门禁用：执行端点要先回答"这个工具属于哪台服务器"，才能检查它
    是否绑定在本次对话上。这个映射只需要服务器名（注册表就有），不需要工具
    列表（那要 spawn 进程）——所以与 ``_build_index`` 分开，避免门禁检查
    携带网络副作用。

    **两台服务器 slug 相同时必须放弃，不能猜**（2026-11-30）。注册表不禁止
    重名，而 slug 会把不同名字压到一起（`a b`、`a-b`、`a__b` 都是 `a-b`）。
    旧实现返回**第一台**匹配的服务器，于是绑定检查可能检查了另一台：
    "工具 X 是否绑定在本对话上"会对着错误的服务器回答"是"。

    无法唯一确定时返回 `None`，调用方（执行端点）据此拒绝——这与 §2.33
    "翻译不出来或多设备时必须 400 拒绝，不得猜"是同一条纪律。
    """
    name = str(wire_name or "")
    if not is_mcp_tool(name):
        return None
    rest = name[len(WIRE_PREFIX):]
    # `partition` takes the **first** `__`, which is right now that slugs cannot
    # contain one: the server field is everything before the first separator.
    server_slug, separator, _tool_slug = rest.partition("__")
    if not server_slug or not separator:
        return None
    matches = [
        server.id
        for server in mcp_registry.list_servers()
        if server.enabled and _server_slug(server) == server_slug
    ]
    if len(matches) != 1:
        return None
    return matches[0]


def auto_approve_blocked(wire_name: str) -> bool:
    """该工具是否在服务器的 `disabled_auto_approve_tools` 名单里。

    在名单里意味着**任何**免批准通道都不许用：聊天执行端点必须逐次弹卡（它
    本来就是人批准的），UI 不得为它提供"会话内免批准"选项。这是配置的语义，
    不是建议。
    """
    index = _build_index()
    entry = index.get(str(wire_name or ""))
    if entry is None:
        return False
    server, tool = entry
    tool_name = str(tool.get("name") or "")
    return tool_name in set(server.disabled_auto_approve_tools or [])


def execute_mcp_tool(
    wire_name: Any,
    arguments: Any,
    timeout: float | None = None,
    *,
    bound_server_ids: list[str] | None = None,
) -> dict[str, Any]:
    """执行一次 MCP 工具调用，返回包上服务器名与 wire 名的结果。

    边界在这里复检而不是信任声明路径：注册表文件是手编的，从声明到执行之间
    服务器可能已被禁用、工具可能已被拉黑。任何一条不过都是可读错误——调用方
    （聊天执行端点 / 工作台批次）把它作为工具结果回给模型或界面。

    **`bound_server_ids` 是这次运行被授权的服务器集合**（2026-11-29 审计 H3）。
    声明侧过滤只能挡住"模型照声明列表调用"；模型被文件或网页内容诱导时，可以
    直接说出一个**没有绑定到本次运行**的服务器名。派发表按前缀命中，而本函数
    此前只查全局索引与 `disabled_tools`，于是：

    * 运行以 `mcp_server_ids=[]` 启动，仍能执行任意已启用服务器的工具；
    * 全局关掉 `mcp_enabled` 之后，工作台路径照常执行。

    `None` 表示"调用方已经做过绑定校验"（聊天端点会先按会话绑定核对），
    显式列表则表示必须命中其中一台。两者都不放行"服务器不存在"——
    那由索引查找本身拒绝。
    """
    name = str(wire_name or "").strip()
    if not is_mcp_tool(name):
        if is_resource_tool(name):
            return _execute_resource(name, arguments, bound_server_ids)
        raise McpToolError("not an MCP tool name: " + name)
    # **The global switch is re-checked at execution**, not only when declaring.
    # With `mcp_enabled` off, the declaration list is empty and the chat route
    # already refuses — but the workbench dispatch reached `execute_mcp_tool`
    # directly, so turning MCP off left that path running (audit H3, 2026-11-29).
    from config import get_config

    if not get_config().get("mcp_enabled"):
        raise McpToolError("MCP is not enabled in settings")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise McpToolError("tool arguments must be an object")
    index = _build_index()
    entry = index.get(name)
    if entry is None:
        raise McpToolError("unknown MCP tool: " + name)
    server, tool = entry
    if bound_server_ids is not None and str(server.id) not in {
        str(item) for item in bound_server_ids
    }:
        # Refuse with the *bound* set, not a generic "not allowed": the model needs
        # to know the server exists but was not authorized for this run, or it will
        # retry the same name.
        raise McpToolError(
            f"the MCP server {server.name!r} is not bound to this run"
        )
    tool_name = str(tool.get("name") or "")
    if tool_name in set(server.disabled_tools or []):
        # 红-绿守卫的钉子：disabled_tools 里的工具必须拒在这里，而不是靠着
        # "声明时已过滤"侥幸通过——声明与执行之间注册表可能被手改。
        raise McpToolError(f"the tool {tool_name!r} is disabled on server {server.name!r}")
    try:
        result = mcp_client.call_tool(server, tool_name, arguments, timeout)
    except mcp_client.McpError as error:
        # 传输层 / 超时意味着这台服务器已经不在了：清掉它的工具缓存，下一次
        # 声明构建会重新同步；同步仍失败就跳过它（不继续声称它可用）。协议层
        # 错误（服务器答了、但这个工具报错）不触发 unsync——服务器是活的。
        if isinstance(error, (mcp_client.McpTransportError, mcp_client.McpTimeoutError)):
            unsync_server(server.id, str(error))
        raise McpToolError(str(error)) from error
    payload: dict[str, Any] = {
        "tool": name,
        "server": server.name,
        "mcp_tool": tool_name,
        "result": result,
    }
    if isinstance(result, dict) and result.get("isError"):
        payload["is_error"] = True
    return payload


def _resource_servers(
    bound_server_ids: Sequence[str] | None, requested: list[str] | None
) -> list[mcp_registry.McpServer]:
    servers = _enabled_servers()
    if bound_server_ids is not None:
        allowed = {str(item) for item in bound_server_ids}
        servers = [server for server in servers if server.id in allowed]
    if requested:
        wanted = set(requested)
        servers = [server for server in servers if server.id in wanted]
    return servers[:MAX_RESOURCE_SERVERS]


def _execute_resource(
    name: str, arguments: Any, bound_server_ids: Sequence[str] | None
) -> dict[str, Any]:
    """资源工具的共用执行器（与 `mcp__*` 同一门禁、同一绑定复检）。"""
    from config import get_config

    if not get_config().get("mcp_enabled"):
        raise McpToolError(
            "MCP is disabled. Enable it in Settings → Tools before using MCP resources."
        )
    args = arguments if isinstance(arguments, dict) else {}

    if name == RESOURCE_LIST_TOOL:
        requested: list[str] | None = None
        raw_ids = args.get("server_ids")
        if raw_ids is not None:
            if not isinstance(raw_ids, list) or not all(
                isinstance(item, str) and item.strip() for item in raw_ids
            ):
                raise McpToolError("server_ids must be a list of non-empty server ids")
            requested = [item.strip() for item in raw_ids]
        servers = _resource_servers(bound_server_ids, requested)
        if not servers:
            raise McpToolError(
                "no enabled MCP server is bound to this run, so there are no resources to list"
            )
        resources: list[dict[str, Any]] = []
        warnings: list[str] = []
        total = 0
        for server in servers:
            try:
                listed = mcp_client.list_resources(server)
            except mcp_client.McpError as error:
                warnings.append(server.name + ": " + str(error))
                continue
            for item in listed:
                total += 1
                if len(resources) >= MAX_RESOURCE_ENTRIES:
                    continue
                resources.append(
                    {
                        "server_id": server.id,
                        "server_name": server.name,
                        "uri": str(item.get("uri") or ""),
                        "name": str(item.get("name") or ""),
                        "description": str(item.get("description") or ""),
                        "mime_type": str(item.get("mimeType") or ""),
                    }
                )
        return {
            "tool": RESOURCE_LIST_TOOL,
            "resources": resources,
            "total": total,
            "truncated": total > len(resources),
            "warnings": warnings,
        }

    server_id = str(args.get("server_id") or "").strip()
    uri = str(args.get("uri") or "").strip()
    if not server_id:
        raise McpToolError("server_id is required")
    if not uri:
        raise McpToolError("uri is required")
    servers = _resource_servers(bound_server_ids, [server_id])
    if not servers:
        raise McpToolError(
            "MCP server "
            + server_id
            + " is not enabled and bound to this run"
        )
    server = servers[0]
    try:
        payload = mcp_client.read_resource(server, uri)
    except mcp_client.McpError as error:
        if isinstance(error, (mcp_client.McpTransportError, mcp_client.McpTimeoutError)):
            unsync_server(server.id, str(error))
        raise McpToolError(str(error)) from error

    text = str(payload.get("text") or "")
    total_chars = len(text)
    try:
        offset = int(args.get("offset") or 0)
    except (TypeError, ValueError) as error:
        raise McpToolError("offset must be an integer") from error
    offset = max(0, min(total_chars, offset))
    content = text[offset : offset + MAX_RESOURCE_TEXT_CHARS]
    end = offset + len(content)
    return {
        "tool": RESOURCE_READ_TOOL,
        "server_id": server.id,
        "server_name": server.name,
        "uri": str(payload.get("uri") or uri),
        "mime_type": str(payload.get("mime_type") or ""),
        "binary": bool(payload.get("binary")),
        "binary_bytes": int(payload.get("binary_bytes") or 0),
        "total_chars": total_chars,
        "offset": offset,
        "next_offset": end if end < total_chars else None,
        "content": content,
    }


def mcp_enabled_for(params: dict[str, Any] | None, config: Any) -> bool:
    """聊天路径的三重门禁：全局开关 + 会话绑定 + 注册表里真的有启用的服务器。

    三条各自能独立漂移：设置页开了总开关但没绑定任何服务器、会话里勾了服务器
    但总开关关着、勾的服务器已被删除或禁用——任何一条单独成立都不该出现
    MCP 工具。三条同时成立才算开。
    """
    try:
        if not config.get("mcp_enabled"):
            return False
    except (AttributeError, KeyError, TypeError):
        return False
    if not isinstance(params, dict):
        return False
    bound = params.get("enabled_mcp_servers")
    if not isinstance(bound, list) or not bound:
        return False
    known = {server.id for server in _enabled_servers()}
    return any(isinstance(item, str) and item in known for item in bound)
