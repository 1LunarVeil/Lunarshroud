"""Chat 代理的请求整形与上游连接（与路由层解耦）。

从 ``main.py`` 抽出的原因：这几块逻辑是**纯函数 + 一次 HTTP 建连**，不依赖
FastAPI 的 app/router，也不依赖任何模块级全局（会话令牌、端口、DATA_DIR）。
把它们留在 2532 行的 main.py 里，任何一次改动都要在大文件里定位；抽出来之后
``main.py`` 只保留路由声明，逻辑可以单独测试。

边界（刻意不搬）：
- 路由函数（``@app.post(...)``）留在 ``main.py``：它们是 API 面，搬走会让
  ``test_auth_coverage.py`` 的穷举失去意义，也让"哪些端点暴露"不再一处可见。
- 知识库检索注入（``_inject_knowledge_context``）留在 main：它依赖
  ``knowledge_store``/``knowledge_retrieval`` 两个 store 的装配顺序。
"""
from __future__ import annotations

import asyncio
import json
import math
import re
from typing import Any

import httpx
from fastapi import HTTPException

# 单次对话的形状上限。这些是**传输层/内存**护栏，与模型的上下文窗口无关
# （后者由 chat_context 按 token 计量并在转发前裁剪）。
CHAT_MAX_MESSAGES = 500
CHAT_MAX_MESSAGE_CHARS = 200_000
CHAT_MAX_TOTAL_CHARS = 2_000_000
# 一条消息最多带几张图、单张 data URL 多大。与 chat_store 的附件额度同量级，
# 但这里更紧：代理路径的每一字节都会进内存并转发给 llama-server，而存储路径
# 只是落盘。4 张 × 8 MB 是"能看图"与"不把后端撑爆"之间的折中。
CHAT_MAX_IMAGES_PER_MESSAGE = 4
CHAT_MAX_IMAGE_CHARS = 8 * 1024 * 1024
CHAT_MAX_TOTAL_IMAGE_CHARS = 32 * 1024 * 1024

# 只接受这几种图片 data URL。不信任客户端声明 —— 这里拦的是"把任意
# ``data:text/html`` 塞进请求体再原样转发给 llama-server"。
_CHAT_IMAGE_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|webp|gif|bmp);base64,[A-Za-z0-9+/=\s]+$"
)

# 允许透传给 llama-server 的 OpenAI 兼容字段白名单。
#
# ``tools`` / ``tool_choice`` 在这里，但**执行**不在这里：代理只负责把工具声明
# 交给模型、把模型返回的 ``tool_calls`` 交回界面。真正的"允许执行"由人在界面上
# 决定（见 frontend/js/chat.js 的批准流程）。这条边界是刻意的：
#
#   llama-server 自己的 ``--tools read_file,grep_search`` 是在**宿主机上直接
#   执行**内置工具、没有批准环节（实测 b11929 的 --help 只有 ``--tools`` 与
#   ``--tools-runtime``，没有"先问用户"的开关）。把它照搬进启动器等于给模型
#   一个静默读了 %USERPROFILE% 就能把内容发出去的能力 —— 那与本项目"能力不是
#   越权入口"（AGENTS §2.3）的基调相反。
#
# ``image_url`` 是消息**内容块**的一种、不是顶层字段，它的放行在
# ``_normalize_content`` 里。
CHAT_ALLOWED_FIELDS = frozenset({
    "model",
    "messages",
    "temperature",
    "top_p",
    "top_k",
    "max_tokens",
    "max_completion_tokens",
    "stop",
    "seed",
    "stream",
    "stream_options",
    "presence_penalty",
    "frequency_penalty",
    "repeat_penalty",
    "chat_template_kwargs",
    "response_format",
    "reasoning_effort",
    "timings_per_token",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
})

# 一条工具声明的上限。工具是**声明**不是数据，正常也就几 KB；给到 256 KB 是
# 为了让"带完整 JSON Schema 的复杂工具"能用，同时挡住"把整个知识库塞进
# 工具描述"这种玩法（那会把每次请求都撑成 MB 级，且 token 预算无从预估）。
CHAT_MAX_TOOLS = 64
CHAT_MAX_TOOLS_BYTES = 256 * 1024
# 历史消息里单条工具调用 arguments 的**合法 JSON** 字符预算。
#
# 注意这里只作用于转发给模型的历史消息，不是 ``stats.tool_calls`` 落库预算
# （后者由 ``agent_history.assistant_turn_stats`` 在 16 KiB 内自行收缩）。
# 底线：绝不按字符硬切 JSON 字符串 —— 超预算时保留结构与短标量（如 path），
# 把超长文本字段换成带省略说明的占位，保证 ``json.loads`` 100% 可解析。
CHAT_MAX_TOOL_ARGS_CHARS = 32 * 1024
# 触发结构化收缩后，单个字符串字段最多保留的字符数（write_file content 等）。
CHAT_TOOL_ARG_FIELD_CHARS = 4 * 1024
# tool_choice 的合法形状。
_TOOL_CHOICE_MODES = frozenset({"auto", "none", "required"})

# 采样数值字段的类型/有限性守卫。这些键以前只是被白名单"放行"，值本身不做
# 任何检查 —— 于是 `{"temperature": "hot"}`、`{"max_tokens": 1e999}`、
# `{"seed": {}}` 会一路走到 `int()` 或上游请求构造，在那里抛
# `OverflowError` / `TypeError`，表现成 500。注意 JSON 里的 `1e999` 会被
# `json.loads` 解析成 `inf`，所以这不需要构造畸形字节就能触发。
_NUMERIC_FIELDS = frozenset({
    "temperature",
    "top_p",
    "top_k",
    "max_tokens",
    "max_completion_tokens",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "repeat_penalty",
})

# 工具调用结果的回填消息的角色。OpenAI 里是 "tool"，模型据此知道"这是我刚才
# 那次调用的结果"。它不在原本的 user/assistant/system 三元组里 —— 支持它是因为
# 回填结果没有别的合法通道。
_TOOL_ROLES = frozenset({"tool"})


def _normalize_content(
    content: Any,
    role: str,
    budget: dict[str, int],
) -> tuple[Any, int]:
    """校验一条消息的 content，返回 ``(归一化后的 content, 计入的字符数)``。

    支持两种形状：

    * **字符串** —— 纯文本，历史行为。
    * **内容块数组** —— ``[{"type":"text","text":...}, {"type":"image_url",...}]``。
      这是 OpenAI 的多模态形状，前端 ``buildMessagePayloadContent`` 在有图片
      附件时产出的就是它。

    以前这里只接受字符串，于是**带图片的对话一发就 400**（"message content
    must be a string"）。这个缺陷长期被"缺少视觉模型所以没法验证"掩盖：
    没有带 mmproj 的模型时前端根本不会构造数组，测试也就碰不到。

    图片走**独立预算**：一张 4 MB 的图 base64 后约 5.3M 字符，用文本额度
    （200k）衡量会直接把合法请求拒掉；反过来把文本额度放宽到图片量级，又会
    让一个巨大日志附件挤爆内存。两条通道量级差一个数量级，必须分开。
    """
    if isinstance(content, str):
        if len(content) > CHAT_MAX_MESSAGE_CHARS:
            raise HTTPException(400, "message content is too long")
        return content, len(content)
    if not isinstance(content, list):
        raise HTTPException(400, "message content must be a string or a list of parts")

    parts: list[dict[str, Any]] = []
    text_chars = 0
    images = 0
    for part in content:
        if not isinstance(part, dict):
            raise HTTPException(400, "each content part must be an object")
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str):
                raise HTTPException(400, "text part must carry a string 'text'")
            text_chars += len(text)
            if text_chars > CHAT_MAX_MESSAGE_CHARS:
                raise HTTPException(400, "message content is too long")
            parts.append({"type": "text", "text": text})
            continue
        if kind == "image_url":
            # 只有用户消息能带图。让 assistant 也能带图既没有语义，也给了
            # 一条"回填任意 data URL"的通道。
            if role != "user":
                raise HTTPException(400, "only user messages can carry images")
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else None
            if not isinstance(url, str):
                raise HTTPException(400, "image_url part must carry a url string")
            if not _CHAT_IMAGE_RE.match(url):
                raise HTTPException(400, "image_url must be a data:image URL")
            if len(url) > CHAT_MAX_IMAGE_CHARS:
                raise HTTPException(400, "image is too large")
            images += 1
            if images > CHAT_MAX_IMAGES_PER_MESSAGE:
                raise HTTPException(400, "too many images in one message")
            budget["image_chars"] += len(url)
            if budget["image_chars"] > CHAT_MAX_TOTAL_IMAGE_CHARS:
                raise HTTPException(400, "images in this conversation are too large")
            parts.append({"type": "image_url", "image_url": {"url": url}})
            continue
        raise HTTPException(400, f"unsupported content part type: {kind!r}")

    if not parts:
        raise HTTPException(400, "message content must not be empty")
    return parts, text_chars


def _normalize_tools(value: Any) -> list[dict[str, Any]]:
    """校验工具声明。只做形状与体积约束，不理解具体工具。

    工具是通过 chat template 交给模型的**声明**，执行在客户端（人批准之后）。
    所以这里既不能放行任意 blob（会让请求体无限膨胀、token 预算失控），也不该
    试图判断"这个工具安全不安全" —— 那是批准环节的事，不是整形层的事。
    """
    if not isinstance(value, list):
        raise HTTPException(400, "tools must be a list")
    if len(value) > CHAT_MAX_TOOLS:
        raise HTTPException(400, f"too many tools (limit {CHAT_MAX_TOOLS})")
    clean: list[dict[str, Any]] = []
    for tool in value:
        if not isinstance(tool, dict):
            raise HTTPException(400, "each tool must be an object")
        if tool.get("type") != "function":
            raise HTTPException(400, "only type='function' tools are supported")
        function = tool.get("function")
        if not isinstance(function, dict):
            raise HTTPException(400, "tool.function must be an object")
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(400, "tool.function.name must be a non-empty string")
        if len(name) > 64:
            raise HTTPException(400, "tool.function.name is too long")
        # 只保留 OpenAI 已定义的字段：多出来的键会被 llama-server 的模板原样
        # 序列化进 prompt，等于一条把任意文本塞进系统提示的通道。
        entry: dict[str, Any] = {"type": "function", "function": {"name": name}}
        description = function.get("description")
        if isinstance(description, str) and description:
            entry["function"]["description"] = description[:4096]
        parameters = function.get("parameters")
        if isinstance(parameters, dict):
            entry["function"]["parameters"] = parameters
        clean.append(entry)
    encoded = json.dumps(clean, ensure_ascii=False)
    if len(encoded.encode("utf-8")) > CHAT_MAX_TOOLS_BYTES:
        raise HTTPException(400, "tool definitions are too large")
    return clean


def _shrink_large_fields(data: dict[str, Any], field_limit: int) -> dict[str, Any]:
    shrunk: dict[str, Any] = {}
    for key, value in data.items():
        if isinstance(value, str) and len(value) > field_limit:
            omitted = len(value) - field_limit
            label = str(key)[:40]
            shrunk[key] = (
                f"{value[:field_limit]}\n...[omitted {omitted} chars of '{label}' "
                "for history size budget; original call already completed]"
            )
        elif isinstance(value, (dict, list)):
            try:
                sub = json.dumps(value, ensure_ascii=False)
            except (TypeError, ValueError):
                shrunk[key] = "[value omitted for history budget]"
                continue
            if len(sub) > field_limit * 2:
                shrunk[key] = (
                    f"[{type(value).__name__} omitted: {len(sub)} chars "
                    "exceeded history budget]"
                )
            else:
                shrunk[key] = value
        else:
            shrunk[key] = value
    return shrunk


def _fit_tool_arguments_json(arguments: Any) -> str:
    """Return a **valid JSON string** for a historical tool call's arguments.

    Never slices raw JSON text: oversized arguments are shrunk structurally so
    paths and small parameters survive and ``json.loads`` always succeeds.
    """
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except (ValueError, RecursionError):
            if len(arguments) <= CHAT_MAX_TOOL_ARGS_CHARS:
                return json.dumps(arguments, ensure_ascii=False)
            return json.dumps(
                {
                    "_truncated": True,
                    "_note": "non-JSON arguments abbreviated for history budget",
                    "_preview": arguments[:1024],
                },
                ensure_ascii=False,
            )
    elif isinstance(arguments, dict):
        parsed = arguments
    else:
        return "{}"

    try:
        encoded = json.dumps(parsed, ensure_ascii=False)
    except (TypeError, ValueError):
        return "{}"
    if len(encoded) <= CHAT_MAX_TOOL_ARGS_CHARS:
        return encoded

    if isinstance(parsed, dict):
        for field_limit in (CHAT_TOOL_ARG_FIELD_CHARS, 512, 64):
            out = json.dumps(
                _shrink_large_fields(parsed, field_limit), ensure_ascii=False
            )
            if len(out) <= CHAT_MAX_TOOL_ARGS_CHARS:
                return out
        minimal: dict[str, Any] = {
            "_truncated": True,
            "_note": "arguments omitted for history budget",
        }
        for key in ("path", "file_path"):
            value = parsed.get(key)
            if isinstance(value, str) and len(value) <= 1024:
                minimal[key] = value
        return json.dumps(minimal, ensure_ascii=False)

    return json.dumps(
        {
            "_truncated": True,
            "_note": f"{type(parsed).__name__} arguments omitted for history budget",
        },
        ensure_ascii=False,
    )


def normalize_tool_calls_history(value: Any) -> list[dict[str, Any]]:
    """校验并裁剪历史消息里 assistant 的 tool_calls（保证合法 JSON）。

    与请求侧的 ``_normalize_tools`` 不是一回事：那里是**工具声明**，这里是
    **已经发生过的调用**。id 原样保留以便模板把随后的 tool 结果配对回来；
    arguments 超预算时做结构化收缩，绝不产出非法 JSON；总字节超
    ``CHAT_MAX_TOOLS_BYTES`` 时按完整 call 粒度从尾部缩减（配对的 ``tool``
    行由 ``normalize_chat_payload`` / ``strip_unpaired_tool_messages`` 同步清理，
    绝不留下孤儿 tool 行）。

    刻意**不抛 400**：这是历史记录，一条脏数据不该让用户整个会话都发不出去。
    """
    if not isinstance(value, list):
        return []
    clean: list[dict[str, Any]] = []
    for call in value[:CHAT_MAX_TOOLS]:
        if not isinstance(call, dict):
            continue
        call_id = call.get("id")
        if not isinstance(call_id, str) or not call_id.strip():
            continue
        function = call.get("function")
        if not isinstance(function, dict):
            continue
        name = function.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        clean.append(
            {
                "id": call_id.strip()[:128],
                "type": "function",
                "function": {
                    "name": name.strip()[:64],
                    "arguments": _fit_tool_arguments_json(function.get("arguments")),
                },
            }
        )
    while clean:
        encoded = json.dumps(clean, ensure_ascii=False)
        if len(encoded.encode("utf-8")) <= CHAT_MAX_TOOLS_BYTES:
            break
        clean.pop()
    return clean


def _normalize_tool_calls_for_history(value: Any) -> list[dict[str, Any]]:
    """Backward-compatible alias for ``normalize_tool_calls_history``."""
    return normalize_tool_calls_history(value)


def strip_unpaired_tool_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """纯函数：剔除孤儿 ``tool`` 行并修复半配对的 ``tool_calls``。

    与 ``chat_context.sanitize_tool_pairing`` 同一实现：任何输出的 ``tool`` 行
    都紧跟在声明了它的 assistant ``tool_calls`` 之后，且该 assistant 的每个
    call 都有配对结果（未应答的 call 从 ``tool_calls`` 中剔除）。
    """
    from core import chat_context

    return chat_context.sanitize_tool_pairing(messages)


# 让调用方也能直接从 chat_proxy 拿到同一个清洗函数。
sanitize_tool_pairing = strip_unpaired_tool_messages


def _normalize_tool_choice(value: Any) -> Any:
    if isinstance(value, str):
        mode = value.strip().lower()
        if mode not in _TOOL_CHOICE_MODES:
            raise HTTPException(
                400, "tool_choice must be 'auto', 'none', 'required' or an object"
            )
        return mode
    if isinstance(value, dict):
        # {"type":"function","function":{"name":"x"}} —— 强制调某个工具
        if value.get("type") != "function" or not isinstance(value.get("function"), dict):
            raise HTTPException(400, "tool_choice object must name a function")
        name = value["function"].get("name")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(400, "tool_choice.function.name must be a non-empty string")
        return {"type": "function", "function": {"name": name}}
    raise HTTPException(400, "tool_choice must be a string or an object")


def _validate_numeric_fields(payload: dict[str, Any]) -> None:
    """拒绝类型错误或非有限的采样参数（400，而不是等下游 500）。

    ``json.loads`` 接受 ``Infinity`` / ``NaN`` / ``1e999``，所以"客户端发来
    一个非有限数"根本不需要异常构造。这些值一旦进入
    ``chat_context.reply_reserve`` 的 ``int()`` 就抛 ``OverflowError``，
    而那条路径只捕获 ``(TypeError, ValueError)``。
    """
    for key in _NUMERIC_FIELDS:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise HTTPException(400, f"{key} must be a number")
        try:
            finite = math.isfinite(value) if isinstance(value, float) else True
        except (OverflowError, ValueError):
            # 超大整数（10**400）连 float 都转不过去。
            finite = False
        if not finite:
            raise HTTPException(400, f"{key} must be a finite number")


def normalize_chat_payload(body: Any) -> dict[str, Any]:
    """Validate and normalize the chat subset we forward to llama-server.

    Text is the default shape; multimodal content blocks and ``tools`` are
    accepted when the request actually carries them. Every path keeps a
    byte/char budget — the point of the whitelist is that an arbitrary client
    blob can never become an arbitrary upstream request.
    """
    if not isinstance(body, dict):
        raise HTTPException(400, "chat body must be an object")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise HTTPException(400, "messages must be a non-empty list")
    if len(messages) > CHAT_MAX_MESSAGES:
        raise HTTPException(400, "too many messages")
    normalized: list[dict[str, Any]] = []
    total = 0
    budget = {"image_chars": 0}
    dropped_call_ids: set[str] = set()
    for item in messages:
        if not isinstance(item, dict):
            raise HTTPException(400, "each message must be an object")
        role = item.get("role")
        if role not in {"system", "user", "assistant", "tool"}:
            raise HTTPException(400, "unsupported message role")
        # tool 角色必须带 tool_call_id：模型靠它把结果对回自己发起的调用。
        # 缺了它，llama-server 的模板会把这条当成一段匿名文本混进上下文。
        if role in _TOOL_ROLES:
            call_id = item.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise HTTPException(400, "tool messages require a tool_call_id")
            clean_id = call_id[:128]
            if clean_id in dropped_call_ids:
                # 这条结果回答的是上一条 assistant 刚被丢弃的超限/畸形 call；
                # 同步丢弃，绝不制造孤儿 tool 行。
                continue
        content = item.get("content")
        if content is None:
            content = ""
        clean, chars = _normalize_content(content, role, budget)
        total += chars
        if total > CHAT_MAX_TOTAL_CHARS:
            raise HTTPException(400, "conversation is too long")
        message: dict[str, Any] = {"role": role, "content": clean}
        if role in _TOOL_ROLES:
            message["tool_call_id"] = clean_id
        # assistant 的 tool_calls 必须原样带回去。模型在下一轮靠它认出
        # "我刚才请求过哪个调用"，tool 结果也是按 call id 配对的；把这一段
        # 丢掉，工具结果就变成"一条没人认领的 tool 消息"，多轮工具链直接断。
        # 这里仍走与请求侧相同的形状校验（只认 function 调用、限制条数与字节），
        # 避免历史里的一条脏记录把整个请求打成 400。
        if role == "assistant" and item.get("tool_calls"):
            raw_ids = {
                str(call["id"]).strip()[:128]
                for call in item["tool_calls"]
                if isinstance(call, dict)
                and isinstance(call.get("id"), str)
                and call["id"].strip()
            } if isinstance(item["tool_calls"], list) else set()
            calls = _normalize_tool_calls_for_history(item.get("tool_calls"))
            kept_ids = {call["id"] for call in calls}
            dropped_call_ids.update(raw_ids - kept_ids)
            if calls:
                message["tool_calls"] = calls
        normalized.append(message)
    payload = {
        key: value for key, value in body.items() if key in CHAT_ALLOWED_FIELDS
    }
    _validate_numeric_fields(payload)
    payload["messages"] = normalized
    payload["stream"] = True
    if "tools" in payload:
        payload["tools"] = _normalize_tools(payload["tools"])
    if "tool_choice" in payload:
        payload["tool_choice"] = _normalize_tool_choice(payload["tool_choice"])
    if "parallel_tool_calls" in payload:
        if not isinstance(payload["parallel_tool_calls"], bool):
            raise HTTPException(400, "parallel_tool_calls must be a boolean")
    if "chat_template_kwargs" in payload:
        payload["chat_template_kwargs"] = _normalize_template_kwargs(
            payload["chat_template_kwargs"]
        )
    return payload


# 允许透传给对话模板的键。模板是第三方 GGUF 自带的 Jinja 源码，`chat_template_kwargs`
# 里的每个键都会变成模板变量 —— 一个未经约束的对象等于让客户端向模板注入任意变量。
# 这里只放行"控制思考"这一族（它们正是本项目的用途），外加少量已知安全的开关。
#
# 值的类型也限制成 bool / 有限的 str / int：模板会对它们做 `is true`、`is defined`
# 之类的判断，塞进嵌套对象或超长字符串只会让渲染行为不可预测。
_TEMPLATE_KWARG_KEYS = frozenset({
    "enable_thinking",
    "thinking_budget",
    "reasoning_effort",
    "add_generation_prompt",
    "continue_final_message",
})
_TEMPLATE_KWARG_MAX_STR = 64


def _normalize_template_kwargs(value: Any) -> dict[str, Any]:
    """校验 `chat_template_kwargs`：只留已知键 + 简单标量值。

    没有这层校验时，客户端可以把**任意**变量塞进 Jinja 模板。模板里只要有
    `{{ some_var }}` 之类的插值，就等于一条把用户可控文本注入 prompt 的通道
    （prompt 注入），而且不同模型的模板各不相同，无法一概而论。
    """
    if not isinstance(value, dict):
        raise HTTPException(400, "chat_template_kwargs must be an object")
    clean: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str) or key not in _TEMPLATE_KWARG_KEYS:
            raise HTTPException(
                400, f"unsupported chat_template_kwargs key: {key!r}"
            )
        if isinstance(item, bool):
            clean[key] = item
        elif isinstance(item, int):
            clean[key] = item
        elif isinstance(item, str) and len(item) <= _TEMPLATE_KWARG_MAX_STR:
            clean[key] = item
        else:
            raise HTTPException(
                400, f"chat_template_kwargs[{key!r}] must be a boolean, integer or short string"
            )
    return clean


def instance_api_key(inst: Any) -> str:
    """Read the effective API key from params, then from the final argv.

    ``extra_args`` can append ``--api-key`` after the panel parameters; the
    instance's argv is the authoritative command line, so the proxy must use the
    same last-wins value llama-server received.

    2026-12-07：多引擎通道移除后这里只剩本机实例一种来源。`EngineTarget` 与
    `engine_registry.api_key_for` 一并删除——同一个密钥不再有两个权威。
    """
    key = str(((inst.params if inst is not None else None) or {}).get("api_key") or "").strip()
    argv = getattr(inst, "argv", None) or []
    for index, token in enumerate(argv):
        if token == "--api-key" and index + 1 < len(argv):
            key = str(argv[index + 1]).strip()
        elif isinstance(token, str) and token.startswith("--api-key="):
            key = token.split("=", 1)[1].strip()
    return key


def upstream_base(inst: Any) -> str:
    """实例的 HTTP 基址；通配监听地址统一翻译成回环。"""
    host = inst.host
    if host in {"0.0.0.0", "::", "[::]", ""}:
        host = "127.0.0.1"
    # IPv6 字面量必须加方括号，否则 urlsplit/h11 拿到的是 `http://::1:8080`，
    # hostname 解析成 None、端口串变成 ":1:8080" —— 请求直接失败。
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{inst.port}"


async def open_chat_upstream(inst: Any, payload: dict[str, Any]):
    """Open a streaming request to the instance's OpenAI-compatible endpoint.

    返回 ``(client, response)``；调用方负责关闭两者。``trust_env=False``：
    回环流量不得经过用户配置的 HTTP 代理（Clash/V2Ray 未启动时会超时）。

    建连前最后跑一次 ``sanitize_tool_pairing``：即使上游裁剪/摘要路径中途
    抛错或被调用方跳过，真正发上网络的 ``messages`` 也绝不含孤儿 tool 或未应答
    的 tool_calls。
    """
    from core import chat_context

    if isinstance(payload.get("messages"), list):
        payload["messages"] = chat_context.sanitize_tool_pairing(payload["messages"])
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Accept-Encoding": "identity",
    }
    key = instance_api_key(inst)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    client = httpx.AsyncClient(
        trust_env=False,
        timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
    )
    try:
        request = client.build_request(
            "POST", f"{upstream_base(inst)}/v1/chat/completions", json=payload, headers=headers
        )
        response = await client.send(request, stream=True)
    except httpx.HTTPError as error:
        await client.aclose()
        raise HTTPException(502, f"llama-server unreachable: {error}") from error
    except BaseException:
        # CancelledError / 取消任务时也释放连接池与 socket。
        await client.aclose()
        raise
    return client, response


async def tokenize_text(base: str, text: str, *, inst: Any = None) -> int:
    """Count one text's tokens against the instance at ``base``.

    Thin owner of the client's lifetime, so callers that only need a count (the
    gateway's token-count routes) do not have to open and close one themselves.
    """
    async with httpx.AsyncClient(
        trust_env=False,
        timeout=httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0),
    ) as client:
        return await count_chat_tokens(client, base, inst, text)


async def count_chat_tokens(client: Any, base: str, inst: Any, text: str) -> int:
    """用 llama-server 自己的分词器数 token，而不是按字符猜。

    失败时抛错，由调用方决定降级方式。**刻意不返回估算值**：一个静默的估算会把
    "按 token 准入"重新变成按别的什么准入，而这条路径存在的理由正是单位要统一。
    """
    headers = {"Content-Type": "application/json"}
    key = instance_api_key(inst)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    response = await client.post(f"{base}/tokenize", json={"content": text}, headers=headers)
    if response.status_code != 200:
        raise HTTPException(
            502, f"llama-server /tokenize returned HTTP {response.status_code}"
        )
    tokens = response.json().get("tokens")
    if not isinstance(tokens, list):
        raise HTTPException(502, "llama-server /tokenize returned no token list")
    return len(tokens)


async def fit_payload_to_context(inst: Any, payload: dict[str, Any]) -> int:
    """把历史裁进模型的真实上下文窗口；返回被裁掉的条数。

    两层边界按顺序生效，且都作用在**同一份** ``payload["messages"]`` 上：

    1. ``context_max_messages`` 先按条数截断（0 = 不限），保留开头 system 与最后
       一条消息；
    2. 再按 token 预算裁剪。``context_truncate_percent`` 把可用预算缩到
       ``(100 - percent)%``，即"最多允许丢掉预算里的这么多"；
    3. 预算仍不够且配置了 ``context_compress_model`` 时，用同一个本地实例把较早
       的轮次总结成一条 system 消息（``context_compress_threshold`` 控制触发点）。

    压缩不可用或失败时静默降级为裁剪——**这一轮必须继续**，但调用方（路由）会
    在裁剪发生且没有压缩模型时把原因写进响应头，用户看得到"为什么丢了内容"。

    上下文未知（``ctx_size`` 拿不到）时**不裁**：宁可按原样发出去让上游报错，
    也不要凭一个猜的窗口丢用户的内容。``/tokenize`` 失败会直接抛出——静默降级
    成估算值就等于悄悄放弃"按 token 计量"这个前提。
    """
    from config import get_config

    from core import chat_context

    cfg = get_config()
    original_messages = payload["messages"]
    messages = chat_context.sanitize_tool_pairing(original_messages)
    pairing_dropped = len(original_messages) - len(messages)
    max_messages = _config_int(cfg, "context_max_messages", 0, 0, CHAT_MAX_MESSAGES)
    messages, limit_dropped = chat_context.limit_messages(messages, max_messages)
    dropped_messages = pairing_dropped + limit_dropped
    payload["messages"] = messages

    context_size = chat_context.context_size_of(inst)
    if context_size <= 0:
        return dropped_messages
    budget = chat_context.token_budget(context_size, payload)
    if budget <= 0:
        return dropped_messages
    truncate_percent = _config_int(cfg, "context_truncate_percent", 0, 0, 90)
    effective_budget = max(1, budget * (100 - truncate_percent) // 100)

    base = upstream_base(inst)
    client = httpx.AsyncClient(trust_env=False, timeout=15.0)
    try:
        async def count_text(text: str) -> int:
            try:
                return await count_chat_tokens(client, base, inst, text)
            except httpx.HTTPError as error:
                # 预检是"转发前的一次额外往返"，它失败不该变成裸 500：用户会看到
                # 一句与聊天无关的 "Internal Server Error"，而真正原因是本地
                # tokenizer 端点超时/断开。翻译成 502 并说清是哪一步。
                raise HTTPException(
                    502, f"could not measure the prompt against the model context: {error}"
                ) from error

        # 先量一次整体；只有可能超了才进入逐步裁剪，短对话不多花往返。
        #
        # **必须用 chat_context 的文本抽取**，不能用 `str(content)`：多模态消息
        # 的 content 是内容块数组，`str()` 会得到含完整 base64 data URL 的
        # Python repr。实测一张 4 MB 图 = 5.6 MB 的 /tokenize 请求、2.65 秒、
        # 返回约 280 万 token —— 每一轮都白付这笔钱，4 张图时逼近 15 秒超时。
        # chat_context._message_text 只取 text 块，图片由固定估算计入
        # （fit_messages_to_context 内部已经这么做）。同仓库里两套计量规则
        # 不一致，错的曾是入口这一处。
        original = await chat_context.measure_messages(
            payload["messages"], count_text
        )
        if original <= effective_budget:
            return dropped_messages

        compress_model = _resolve_compress_model(
            str(cfg.get("context_compress_model") or "").strip(),
            payload,
            inst,
        )
        threshold = _config_int(cfg, "context_compress_threshold", 80, 1, 100)
        if compress_model and original * 100 >= effective_budget * threshold:
            compressed = await _try_compress(
                inst, base, compress_model, payload["messages"]
            )
            if compressed is not None:
                payload["messages"] = chat_context.sanitize_tool_pairing(compressed)
                original = await chat_context.measure_messages(compressed, count_text)
                if original <= effective_budget:
                    return dropped_messages

        kept, dropped, final = await chat_context.fit_messages_to_context(
            payload["messages"], effective_budget, count_text
        )
        # 裁到只剩"system + 当前问题"还装不下：这不是历史太长，是窗口或这条
        # 输入本身的问题。必须说清楚，而不是继续丢内容或让上游回一句看不懂的话。
        if final > effective_budget and len(kept) <= 2:
            raise HTTPException(
                400,
                f"this prompt alone needs about {final} tokens but the context window is "
                f"{context_size}; raise ctx_size or shorten the message",
            )
        payload["messages"] = chat_context.sanitize_tool_pairing(kept)
        return max(dropped_messages + dropped, len(original_messages) - len(payload["messages"]))
    finally:
        await client.aclose()


# 压缩摘要的提示词。只要求保留可继续推理的事实，不要求文风：摘要会进入下一轮
# prompt，模型需要的是名字、数字、决定和未完成事项，而不是一段漂亮的复述。
_COMPRESS_SYSTEM_PROMPT = (
    "Summarise the conversation below for another model that will continue it. "
    "Keep names, numbers, file paths, decisions, constraints and unfinished tasks. "
    "Drop greetings and small talk. Reply with the summary only."
)


def _resolve_compress_model(configured: str, payload: dict[str, Any], inst: Any) -> str:
    """Turn the `context_compress_model` setting into a model name the instance knows.

    Three cases, and the default one is the reason this function exists:

    - **`"auto"`** (the shipped default): use whatever model this instance is
      already serving. Compression runs as a normal completion against the *same*
      `llama-server`, so "which model" has exactly one correct answer — the one that
      server has loaded. Requiring the user to type a second name made a working
      feature never fire in its default state.
    - **A concrete name**: honoured as-is (a server may expose several aliases).
    - **Empty**: compression off, truncation only.

    Resolution reads three signals in order, because none is always present:
    the request payload's own `model` (what the client asked for), the instance's
    configured model, and finally `""`. An empty result means "do not compress" —
    guessing a name would send a 404 to the upstream and log it on every turn.
    """
    if configured != "auto":
        return configured
    requested = payload.get("model")
    if isinstance(requested, str) and requested.strip():
        return requested.strip()
    instance_model = getattr(inst, "model", None)
    if isinstance(instance_model, str) and instance_model.strip():
        return instance_model.strip()
    params = getattr(inst, "params", None)
    if isinstance(params, dict):
        from_params = params.get("model")
        if isinstance(from_params, str) and from_params.strip():
            return from_params.strip()
    return ""


def _config_int(cfg: dict[str, Any], key: str, default: int, low: int, high: int) -> int:
    """Read one integer setting, clamped; a damaged value falls back to the default."""
    value = cfg.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(high, max(low, value))


async def _try_compress(
    inst: Any,
    base: str,
    model: str,
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]] | None:
    """Summarise older turns through the **same local instance**; never raise.

    A compression failure must not fail the turn: the caller falls back to plain
    truncation. Returning ``None`` (rather than an exception) is what makes that
    the only possible behaviour here.
    """
    from core import chat_context

    headers = {"Content-Type": "application/json"}
    key = instance_api_key(inst)
    if key:
        headers["Authorization"] = f"Bearer {key}"

    async def summarize(older: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        for message in older:
            text = chat_context._message_text(message)  # noqa: SLF001 - same package
            if text.strip():
                lines.append(f"{message.get('role', 'user')}: {text.strip()}")
        if not lines:
            return ""
        client = httpx.AsyncClient(trust_env=False, timeout=120.0)
        try:
            response = await client.post(
                f"{base}/v1/chat/completions",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _COMPRESS_SYSTEM_PROMPT},
                        {"role": "user", "content": "\n\n".join(lines)},
                    ],
                    "stream": False,
                    "temperature": 0.2,
                    # 摘要不是答案：给它足够写清事实的额度，但别让它吃掉整段预算。
                    "max_tokens": 1024,
                },
                headers=headers,
            )
        except httpx.HTTPError:
            return ""
        finally:
            await client.aclose()
        if response.status_code != 200:
            return ""
        try:
            data = response.json()
            content = data["choices"][0]["message"].get("content")
        except (ValueError, KeyError, IndexError, TypeError):
            return ""
        return content if isinstance(content, str) else ""

    try:
        return await chat_context.compress_messages(messages, summarize)
    except Exception:  # noqa: BLE001 - compression is best-effort, truncation is the floor
        return None


async def read_first_stream_chunk(
    upstream: Any, timeout_ms: int
) -> tuple[Any, bytes | None]:
    """Read the first raw SSE chunk, bounded by ``first_token_timeout_ms``.

    A local model that never produces a token used to leave the UI in
    "generating" forever: ``read=None`` on the upstream client is deliberate (a
    generation may run for minutes), so *nothing* bounded the wait for the first
    byte. ``timeout_ms <= 0`` disables the bound.

    The chunk is read **before** the ``StreamingResponse`` is constructed so a
    timeout can still be a readable 504 instead of a 200 whose body never starts.
    The caller relays ``first_chunk`` before the rest of ``iterator`` so no token
    is lost.
    """
    iterator = upstream.aiter_raw()
    try:
        if timeout_ms > 0:
            first = await asyncio.wait_for(
                iterator.__anext__(), timeout=timeout_ms / 1000
            )
        else:
            first = await iterator.__anext__()
    except TimeoutError:
        close = getattr(iterator, "aclose", None)
        if close is not None:
            try:
                await close()
            except (RuntimeError, StopAsyncIteration):
                pass
        raise HTTPException(
            504,
            f"llama-server did not send the first token within {timeout_ms} ms; "
            "raise first_token_timeout_ms in Settings if the model is slow to start",
        ) from None
    except StopAsyncIteration:
        return iterator, None
    return iterator, first

