"""模型可见的工具结果上限——**一处定义，三处使用**。

命令工具、工具包与 MCP 都会把结果交给模型，三者的体积来源不同（子进程 stdout、
包脚本输出、远端服务器响应），但"模型能看到多少"是同一个产品决定：
``tool_output_max_chars``。集中在这里而不是各模块各写一个常量，是因为仓库里
曾经有过两份同类实现（pi 服务自带一份 ``MAX_TOOL_OUTPUT_CHARS``，随该集成在
2026-12-08 一起删除）——两份上限会各自漂移，最终用户看到的截断阈值取决于
"走的是哪条工具路径"。

**与 ``agent_commands.MAX_COMMAND_OUTPUT_BYTES`` 的分工**：那个字节上限约束的
是"读子进程管道时最多留在内存里多少"，属于进程边界；这里的字符上限约束的是
"序列化后交给模型的文本有多长"，属于模型边界。两者可以不同，且都不应被对方
替换：把字节上限改小会丢掉用户可能需要的进程输出，把字符上限改成字节会让
多字节文本的截断位置取决于编码。

``0`` 表示不限制（与 ``context_max_messages`` 同一约定）。默认 20,000 字符：
约等于 5k token，足够一次搜索结果或一段命令输出，同时远小于单条消息上限。
"""
from __future__ import annotations

import json
from typing import Any

DEFAULT_MAX_CHARS = 20_000


def configured_limit() -> int:
    """The effective ``tool_output_max_chars``; a damaged value falls back."""
    from config import get_config

    value = get_config().get("tool_output_max_chars", DEFAULT_MAX_CHARS)
    if isinstance(value, bool) or not isinstance(value, int):
        return DEFAULT_MAX_CHARS
    return max(0, min(200_000, value))


def truncate(text: str, max_chars: int, *, label: str = "tool output") -> str:
    """Cut ``text`` to ``max_chars`` characters, appending a visible notice.

    The notice is counted **inside** the budget: callers compare the returned
    length against the configured cap, and a notice that pushed the result past
    it would make the limit a lie by a fixed amount on every large result.
    """
    if max_chars <= 0 or not isinstance(text, str) or len(text) <= max_chars:
        return text
    notice = f"\n[{label} truncated at {max_chars} characters]"
    keep = max(0, max_chars - len(notice))
    return text[:keep] + notice


def cap_tool_result(value: Any, max_chars: int) -> Any:
    """Bound one tool result for the model, preserving its shape when it fits.

    Under the cap this returns the original object **unchanged** — the route's
    envelope contract (and the tests reading ``result["content"]``) stays intact.
    Over the cap it returns a truncated JSON *string*: a structured value can be
    arbitrarily deep, and truncating inside it would return invalid JSON that the
    model then fails to parse. A text blob with an explicit notice is the honest
    degraded shape.
    """
    if max_chars <= 0:
        return value
    if isinstance(value, str):
        return truncate(value, max_chars)
    try:
        encoded = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        encoded = str(value)
    if len(encoded) <= max_chars:
        return value
    return truncate(encoded, max_chars)
