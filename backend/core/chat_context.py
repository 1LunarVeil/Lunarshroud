"""聊天上下文的 token 准入：按模型真实上下文窗口裁剪历史，而不是按字节拒绝。

为什么不是字节
--------------
这里以前同时存在两道限制，量的还是不同单位：

* ``main.MAX_REQUEST_BYTES``（2 MiB）由中间件按**请求体字节**判定；
* ``main.CHAT_MAX_TOTAL_CHARS``（2,000,000）由校验按**字符**判定。

一个汉字是 3 个 UTF-8 字节，所以中文对话在约 69.9 万字（声明额度的 35%）就会被
前者拒掉，返回一句与聊天无关的 ``413 request body too large``；英文则要一路跑到
200 万字符才撞上后者，并拿到一条说清楚了原因的 ``conversation is too long``。
同一段对话，语言不同，结果和提示都不同——这就是"单位不一致"的代价。

真正决定能不能发出去的，是模型自己的上下文窗口（``-c/--ctx-size``，单位是
**token**）。所以准入按 token 做：装不下就丢掉最旧的非 system 轮次，只保留能
进窗口的最近若干轮。裁剪后请求体自然变小，字节上限也就退回到它本来该扮演的
角色——传输层护栏，而不是事实上的聊天长度策略。

近似与它的失败方向
------------------
逐条消息各自的分词数之和 **小于** 经 chat template 拼接后的真实长度（模板还要
加角色标记、换行与特殊 token）。因此这里留了一笔模板开销余量。近似的误差只会
让裁掉的轮次略多于必需，方向是安全的：宁可少发一轮，也不要发出去被上游拒绝。
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

# 模板开销余量：按窗口比例的 5%，再加 64 个 token 的固定量。没有实测过所有
# chat template，所以取一个偏保守的值——多裁一点不致命，发超了才会报错。
_TEMPLATE_OVERHEAD_TOKENS = 64
_TEMPLATE_OVERHEAD_RATIO = 0.05

# 至少要留给回复的 token 数。上下文只够问不够答是没有意义的。
_MIN_REPLY_RESERVE_TOKENS = 256

# 裁剪时的最大重试次数。按比例一次估不准就二分式收敛，不该在这里无限循环。
_MAX_TRIM_PASSES = 8

# 压缩时原样保留的最近消息条数（通常 = 最近两轮问答）。更早的轮次才会被总结，
# 既保证模型看得到当前问题，也避免"把用户刚问的那句话也摘要掉"。
_COMPRESS_KEEP_RECENT = 4


def _tool_call_ids(calls: Any) -> list[str]:
    """Return the unique non-empty string ids of a ``tool_calls`` list, in order."""
    if not isinstance(calls, list):
        return []
    ids: list[str] = []
    for call in calls:
        if isinstance(call, dict):
            call_id = call.get("id")
            if isinstance(call_id, str) and call_id and call_id not in ids:
                ids.append(call_id)
    return ids


def sanitize_tool_pairing(
    messages: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """清洗历史，使每条 ``tool`` 都有紧邻声明、每个 ``tool_calls`` 都有完整应答。

    OpenAI / llama.cpp 模板的不变量比"出现过同一个 id"严格得多：
    - ``role='tool'`` 必须紧跟在声明了该 ``tool_call_id`` 的 assistant 之后；
    - 该 assistant 声明的**每一个** call 都必须有恰好一条配对的 ``tool`` 行紧跟，
      中间不能插进 user / assistant / system。

    清洗规则（纯函数，不修改入参 dict）：
    - 孤儿 ``tool`` 行直接丢弃；
    - assistant 声明了 ``tool_calls`` 时，只收集紧跟其后的连续 ``tool`` 行；
      有应答的 call 保留并按 ``tool_calls`` 声明顺序排列配对 ``tool`` 行；
      未应答的 call 从 ``tool_calls`` 中剔除（``content`` 保留）；一个都没应答
      （或没有有效 id）则只去掉 ``tool_calls`` 键保留 assistant 正文。
    - user / system / 普通 assistant 消息一律原样保留。
    """
    rows = [message for message in messages if isinstance(message, dict)]
    out: list[dict[str, Any]] = []
    count = len(rows)
    index = 0
    while index < count:
        message = rows[index]
        role = message.get("role")
        if role == "tool":
            # 孤儿 tool（前一组已经闭合，或从来没有 assistant 声明它）。
            index += 1
            continue
        if role == "assistant" and message.get("tool_calls"):
            ids = _tool_call_ids(message.get("tool_calls"))
            cursor = index + 1
            following: list[dict[str, Any]] = []
            while cursor < count and rows[cursor].get("role") == "tool":
                following.append(rows[cursor])
                cursor += 1
            by_id: dict[str, dict[str, Any]] = {}
            for tool_row in following:
                tcid = tool_row.get("tool_call_id")
                if isinstance(tcid, str) and tcid and tcid not in by_id:
                    by_id[tcid] = tool_row
            answered = [call_id for call_id in ids if call_id in by_id]
            entry = dict(message)
            if not answered:
                entry.pop("tool_calls", None)
                out.append(entry)
            else:
                call_by_id: dict[str, dict[str, Any]] = {}
                for call in message["tool_calls"]:
                    if isinstance(call, dict) and isinstance(call.get("id"), str):
                        call_by_id.setdefault(call["id"], call)
                entry["tool_calls"] = [call_by_id[call_id] for call_id in answered]
                out.append(entry)
                for call_id in answered:
                    out.append(by_id[call_id])
            index = cursor
            continue
        out.append(message)
        index += 1
    return out


def _message_groups(
    messages: Sequence[dict[str, Any]],
) -> list[list[dict[str, Any]]]:
    """把**已清洗**的消息序列切成原子组：``assistant(tool_calls)`` + 其全部 tool 行。

    调用前必须先跑 ``sanitize_tool_pairing``，否则组内本身可能带半配对。
    """
    groups: list[list[dict[str, Any]]] = []
    index = 0
    count = len(messages)
    while index < count:
        message = messages[index]
        if message.get("role") == "assistant" and message.get("tool_calls"):
            group = [message]
            cursor = index + 1
            while cursor < count and messages[cursor].get("role") == "tool":
                group.append(messages[cursor])
                cursor += 1
            groups.append(group)
            index = cursor
        elif message.get("role") == "tool":
            index += 1
        else:
            groups.append([message])
            index += 1
    return groups


def _protected_suffix_start(groups: Sequence[list[dict[str, Any]]]) -> int:
    """Return the first group that must survive trimming.

    The latest user question is the one thing a request cannot lose: chat
    templates reject a history without a user turn, and the model would be
    answering a prompt it never saw.  That question is not necessarily the
    final group — a tool round (``assistant(tool_calls)+tool``) or a trailing
    assistant prefill often follows it.  Everything from the latest user group
    to the end is therefore protected; only strictly older groups are
    droppable.  When there is no user message at all, the last group remains
    protected just as before.
    """
    for index in range(len(groups) - 1, -1, -1):
        if any(message.get("role") == "user" for message in groups[index]):
            return index
    return max(0, len(groups) - 1)


def limit_messages(
    messages: Sequence[dict[str, Any]], max_messages: int
) -> tuple[list[dict[str, Any]], int]:
    """按**条数**截断历史，保留开头 system 与最后一个完整工具/消息组。

    条数上限与 token 预算各管一层：这里先做一次廉价裁剪，避免把 500 条历史
    逐条送去 /tokenize 之后才发现大半都要丢。``max_messages <= 0`` = 不限。

    以完整工具轮组（``assistant(tool_calls)`` + 紧跟的 ``tool`` 行）为最小裁剪单位，
    绝不从一轮中间切开。最后一组（含刚发出的问题）整组保留；若它本身就超过
    ``max_messages``，宁可略超条数也不丢半组制造孤儿 tool。
    """
    original_count = len(messages)
    kept_source = sanitize_tool_pairing(messages)
    if max_messages <= 0 or len(kept_source) <= max_messages:
        return kept_source, original_count - len(kept_source)

    leading: list[dict[str, Any]] = []
    body = kept_source
    if body and body[0].get("role") == "system" and max_messages >= 2:
        leading = [body[0]]
        body = body[1:]

    groups = _message_groups(body)
    if not groups:
        result = leading
        return result, original_count - len(result)
    suffix_start = _protected_suffix_start(groups)
    protected_suffix = [
        message for group in groups[suffix_start:] for message in group
    ]
    room = max_messages - len(leading) - len(protected_suffix)
    chosen: list[list[dict[str, Any]]] = []
    used = 0
    for group in reversed(groups[:suffix_start]):
        if used + len(group) > room:
            break
        chosen.append(group)
        used += len(group)
    chosen.reverse()
    result = (
        leading
        + [message for group in chosen for message in group]
        + protected_suffix
    )
    return result, original_count - len(result)


def split_for_compression(
    messages: Sequence[dict[str, Any]], keep_recent: int = _COMPRESS_KEEP_RECENT
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]] | None:
    """拆成 ``(开头 system, 待总结的较早消息, 原样保留的最近消息)``。

    开头 system（全局提示 / 会话提示 / 技能与记忆注入）不参与总结：它是指令，
    不是对话内容，交给摘要模型改写只会丢约束。切点在完整工具轮组边界上对齐，
    保证 ``older`` 与 ``recent`` 各自都不会出现孤儿 ``tool`` 或未应答的
    ``tool_calls``。没有可总结的较早消息时返回 ``None``，调用方据此跳过压缩。
    """
    body = sanitize_tool_pairing(messages)
    leading: list[dict[str, Any]] = []
    if body and body[0].get("role") == "system":
        leading = [body.pop(0)]
    if keep_recent < 1:
        keep_recent = 1
    groups = _message_groups(body)
    recent_groups: list[list[dict[str, Any]]] = []
    recent_count = 0
    for group in reversed(groups):
        if recent_groups and recent_count >= keep_recent:
            break
        recent_groups.append(group)
        recent_count += len(group)
    recent_groups.reverse()
    recent = [message for group in recent_groups for message in group]
    older_count = len(body) - len(recent)
    older = body[:older_count]
    if not older or not recent:
        return None
    return leading, older, recent


async def compress_messages(
    messages: Sequence[dict[str, Any]],
    summarize: Callable[[list[dict[str, Any]]], Awaitable[str]],
    keep_recent: int = _COMPRESS_KEEP_RECENT,
) -> list[dict[str, Any]] | None:
    """把较早的轮次换成一条摘要 system 消息。

    ``summarize`` 是注入的 async 回调（真实实现是同一个 llama-server 的
    ``/v1/chat/completions``）。注入而不是内部直连，理由与
    ``fit_messages_to_context`` 相同：这条策略必须在**发送之前**被单测钉住，
    而真实推理没法放进单测。

    摘要并进已有 system 消息而不是再插一条：chat template 期望一条前导
    system，第二条 system 只会在部分模板里被渲染成普通文本。没有 system 时
    摘要自己成为第一条。``summarize`` 抛错或返回空串都返回 ``None``，由调用方
    降级为普通裁剪。
    """
    split = split_for_compression(messages, keep_recent)
    if split is None:
        return None
    leading, older, recent = split
    summary = await summarize(older)
    if not isinstance(summary, str) or not summary.strip():
        return None
    notice = (
        "Summary of the earlier conversation (compressed to stay within the "
        "context window):\n" + summary.strip()
    )
    if leading and isinstance(leading[0].get("content"), str):
        merged = list(leading)
        merged[0] = {
            "role": "system",
            "content": f"{leading[0]['content']}\n\n{notice}",
        }
        return sanitize_tool_pairing(merged + recent)
    return sanitize_tool_pairing([{"role": "system", "content": notice}, *recent])



def context_size_of(instance: Any) -> int:
    """实例的上下文窗口（token）。取不到或非法时返回 0，表示"不要猜"。

    优先读取进程管理器暴露的**拟合后**有效窗口 ``effective_ctx_size``（``--fit``
    或平台限制可能把用户保存的 ``params.ctx_size`` 调小）。没有该字段时解析
    最终 argv 中最后一个 ``-c`` / ``--ctx-size``（last-wins 与实际启动命令一致），
    最后才回退到用户保存的 ``params.ctx_size``。这样 ``/props`` 不可用时的预算
    不会按一个虚大的窗口放行超窗请求。
    """
    if instance is None:
        return 0
    effective = _positive_int(getattr(instance, "effective_ctx_size", None))
    if effective:
        return effective
    argv = getattr(instance, "argv", None)
    if isinstance(argv, (list, tuple)):
        resolved: int | None = None
        for index, token in enumerate(argv):
            if not isinstance(token, str):
                continue
            candidate: Any = None
            if token in ("-c", "--ctx-size"):
                if index + 1 < len(argv):
                    candidate = argv[index + 1]
            elif token.startswith("--ctx-size="):
                candidate = token.split("=", 1)[1]
            if candidate is not None:
                parsed = _positive_int(candidate)
                if parsed:
                    resolved = parsed
        if resolved is not None:
            return resolved
    params = getattr(instance, "params", None)
    if not isinstance(params, dict):
        return 0
    return _positive_int(params.get("ctx_size"))


def _positive_int(value: Any) -> int:
    """Coerce a context-size-like value to a positive int, else 0."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return number if number > 0 else 0


def _coerce_token_count(value: Any) -> int:
    """把客户端给的 token 数变成 int；非法值一律当"没设"（0）。

    ``int(float('inf'))`` 抛 ``OverflowError``，而裁剪路径只捕获
    ``(TypeError, ValueError)`` —— 一个 ``max_tokens: 1e999`` 的请求（JSON 里
    完全合法，``json.loads`` 解析成 ``inf``）会冒出去变成 500，而它本该是
    400 或"按默认值处理"。布尔值也按"没设"处理：``True`` 在 Python 里等于 1，
    会被读成"只回复 1 个 token"这种看不出来的错。
    """
    if value is None or isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return 0


def reply_reserve(payload: dict[str, Any], context_size: int) -> int:
    """本次生成要预留多少 token 给回复。

    用户显式设了 ``max_tokens`` 就尊重它（但不超过窗口的 80%）；没设就留一个
    适中的量。留太少会让模型"答到一半被截"，那比多裁一轮历史更糟。
    """
    requested = payload.get("max_tokens")
    if requested is None:
        requested = payload.get("max_completion_tokens")
    ceiling = max(1, int(context_size * 0.8))
    value = _coerce_token_count(requested)
    if value > 0:
        return min(value, ceiling)
    return max(_MIN_REPLY_RESERVE_TOKENS, min(1024, context_size // 4))


def token_budget(context_size: int, payload: dict[str, Any]) -> int:
    """可以发给模型的历史 token 上限。"""
    if context_size <= 0:
        return 0
    overhead = int(context_size * _TEMPLATE_OVERHEAD_RATIO) + _TEMPLATE_OVERHEAD_TOKENS
    budget = context_size - reply_reserve(payload, context_size) - overhead
    return budget if budget > 0 else 0


def _content_text(message: dict[str, Any]) -> str:
    """Extract the text part of ``content`` in every supported shape."""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    if content is None:
        return ""
    # Non-standard shape (the normalizer rejects it, but measurement must not
    # silently treat an arbitrary payload as zero tokens).
    return str(content)


def _message_text(message: dict[str, Any]) -> str:
    """抽出消息里**可分词**的文本部分。

    多模态消息的 content 是内容块数组（``[{"type":"text",...},
    {"type":"image_url",...}]``）。直接 ``str(content)`` 会把整段 base64 当成
    文本喂给 ``/tokenize`` —— 既慢又毫无意义（一张 4 MB 图 base64 后 5.3M
    字符，一次分词就能把裁剪循环拖死），算出来的 token 数也和模型实际开销
    无关。所以这里只取 text 块，图片按固定估算单独计（见
    ``_message_image_tokens``）。

    assistant 的 ``tool_calls``（函数名与 arguments JSON）也是模型实际看到的
    模板内容：一个 60k 字符的 ``write_file`` arguments 若不计入，裁剪器会以为
    整条历史只有几十 token，把超窗请求原样发给上游。``name`` 与
    ``tool_call_id`` 同样属于模板会渲染的字段，一并计入。
    """
    parts: list[str] = []
    content_text = _content_text(message)
    if content_text:
        parts.append(content_text)
    tool_calls = message.get("tool_calls")
    if tool_calls:
        try:
            serialized = json.dumps(
                tool_calls, ensure_ascii=False, separators=(",", ":")
            )
        except (TypeError, ValueError, RecursionError):
            serialized = str(tool_calls)
        if serialized:
            parts.append(serialized)
    name = message.get("name")
    if isinstance(name, str) and name:
        parts.append(name)
    tool_call_id = message.get("tool_call_id")
    if isinstance(tool_call_id, str) and tool_call_id:
        parts.append(tool_call_id)
    return "\n".join(parts)


# 工具结果被上下文预算截断时追加的可见说明。它计入截断后的长度；模型和用户
# 都能看出这不是完整结果，而不是把残缺内容当成事实。
_TOOL_TRUNCATION_NOTICE = "\n[tool result truncated to fit the context window]"
_TOOL_TRUNCATION_NOTICE_TEXT = _TOOL_TRUNCATION_NOTICE.lstrip("\n")


def _tool_content_text(message: dict[str, Any]) -> str:
    """The textual body that ``truncate_tool_results_to_budget`` may shorten.

    Must match ``_message_text``'s content extraction so truncation and
    measurement consume the same fields.  For a list content the non-text parts
    are preserved by the caller; only the joined text blocks are shortened.
    """
    return _content_text(message)


def _truncate_tool_text(text: str, chars_to_cut: int) -> str:
    """Shorten a tool text by at least ``chars_to_cut`` chars, appending notice.

    Never returns a string as long as (or longer than) the input: if the text
    is already at/below the standalone notice length there is nothing useful to
    cut, and the caller should skip it.  Any previous trailing notice is
    stripped before slicing so repeated passes do not accumulate notices.
    """
    if len(text) <= len(_TOOL_TRUNCATION_NOTICE_TEXT):
        return text
    base = text
    if base.endswith(_TOOL_TRUNCATION_NOTICE):
        base = base[: -len(_TOOL_TRUNCATION_NOTICE)]
    elif base.endswith(_TOOL_TRUNCATION_NOTICE_TEXT):
        base = base[: -len(_TOOL_TRUNCATION_NOTICE_TEXT)]
    target = max(0, len(base) - max(1, chars_to_cut))
    if target <= 0:
        candidate = _TOOL_TRUNCATION_NOTICE_TEXT
    else:
        candidate = base[:target] + _TOOL_TRUNCATION_NOTICE
    if len(candidate) >= len(text):
        # Keep progress monotone even near the minimum; never loop forever.
        candidate = _TOOL_TRUNCATION_NOTICE_TEXT
    return candidate if len(candidate) < len(text) else text


def _with_truncated_tool_content(
    message: dict[str, Any], new_text: str
) -> dict[str, Any]:
    """Return a copy of ``message`` whose tool content carries ``new_text``.

    String content stays a string; list content stays a list (a single text
    block plus any non-text parts), so the OpenAI wire shape is preserved.
    """
    content = message.get("content")
    replacement = dict(message)
    if isinstance(content, str):
        replacement["content"] = new_text
        return replacement
    if isinstance(content, list):
        parts: list[Any] = [{"type": "text", "text": new_text}]
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                continue
            parts.append(part)
        replacement["content"] = parts
        return replacement
    return replacement


async def truncate_tool_results_to_budget(
    messages: Sequence[dict[str, Any]],
    budget_tokens: int,
    count_tokens: Callable[[str], Awaitable[int]],
    *,
    max_message_chars: int | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """把过大的 ``role="tool"`` 结果正文截短，直到总 token 落进预算。

    ``fit_messages_to_context`` 只能整组丢弃**旧**消息；如果最后一组
    ``assistant(tool_calls)+tool`` 自己就超过预算（例如一次 web_fetch 抓回 60 KB
    正文、上下文的预算只有 4K），它按约定原样返回让调用方报错。但直接报错会让
    一次本来可以"截短后继续"的工具轮次失败，所以这里提供发送前的最后一道
    **硬裁剪**：只改 ``role="tool"`` 的 ``content``，绝不删除消息、不改
    ``tool_call_id``，因此 ``tool_calls`` 与 ``tool`` 的配对始终有效。

    每一轮按各自文本长度比例**同时**截短所有可截的工具结果，并重复到总
    token 落进预算或所有候选都只剩可见 notice 为止。旧实现写死 8 轮、每轮
    只截最长的一条：12 条并行工具结果只截到 8 条就放弃并误报「提示词本身
    装不下」。返回 ``(消息, 最后一次测得的 token 数)``；调用方仍须检查
    返回的 token 数是否 <= 预算。
    """
    current = list(messages)
    if not current:
        return current, 0
    total = await measure_messages(current, count_tokens)
    if budget_tokens <= 0 and max_message_chars is None:
        return current, total

    def over_char_cap(rows: Sequence[dict[str, Any]]) -> bool:
        if max_message_chars is None:
            return False
        return any(
            row.get("role") == "tool"
            and len(_tool_content_text(row)) > max_message_chars
            for row in rows
        )

    if budget_tokens > 0 and total <= budget_tokens and not over_char_cap(current):
        return current, total

    while (budget_tokens > 0 and total > budget_tokens) or over_char_cap(current):
        candidates: list[tuple[int, dict[str, Any], str]] = []
        for index, message in enumerate(current):
            if message.get("role") != "tool":
                continue
            content = message.get("content")
            if not isinstance(content, (str, list)):
                continue
            text = _tool_content_text(message)
            if len(text) <= len(_TOOL_TRUNCATION_NOTICE_TEXT):
                continue
            token_over = budget_tokens > 0 and total > budget_tokens
            char_over = (
                max_message_chars is not None and len(text) > max_message_chars
            )
            if token_over or char_over:
                candidates.append((index, message, text))
        if not candidates:
            break
        overshoot = total - budget_tokens
        total_chars = sum(len(_message_text(row)) for row in current)
        # chars_per_token 把 overshoot 换算成要砍的字符量；按各候选文本占比
        # 分配并略加余量，通常 1–2 轮就收敛，砍完重新 /tokenize 才是准绳。
        chars_per_token = max(1.0, total_chars / max(1, total))
        needed_chars = (
            max(0, int(overshoot * chars_per_token) + len(_TOOL_TRUNCATION_NOTICE) + 16)
            if budget_tokens > 0 and total > budget_tokens
            else 0
        )
        total_tool_chars = sum(len(text) for _, _, text in candidates)
        changed = False
        for index, message, text in candidates:
            chars_to_cut = 0
            if needed_chars:
                share = needed_chars * len(text) / max(1, total_tool_chars)
                chars_to_cut = max(1, int(share))
            if max_message_chars is not None and len(text) > max_message_chars:
                keep_target = max(
                    0, max_message_chars - len(_TOOL_TRUNCATION_NOTICE)
                )
                chars_to_cut = max(chars_to_cut, len(text) - keep_target)
            if chars_to_cut <= 0:
                continue
            new_text = _truncate_tool_text(text, chars_to_cut)
            if new_text == text:
                continue
            replacement = _with_truncated_tool_content(message, new_text)
            current = [*current[:index], replacement, *current[index + 1 :]]
            changed = True
        if not changed:
            break
        total = await measure_messages(current, count_tokens)
    return current, total


# 一张图片的 token 开销估算。
#
# 真实值由视觉编码器与切片策略决定（Qwen3-VL 这类模型一张 1080p 图可达上千
# token），而 ``/tokenize`` 只认文本、给不出这个数。用**偏高**的固定值而不是
# 精确值，是因为这个数只用于"要不要裁历史"：高估的代价是多裁一轮，低估的
# 代价是请求超窗被 llama-server 拒绝 —— 后者对用户是硬失败。
_IMAGE_TOKENS_ESTIMATE = 1200


def _message_image_count(message: dict[str, Any]) -> int:
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(
        1
        for part in content
        if isinstance(part, dict) and part.get("type") == "image_url"
    )


def _measure_rows(rows: Sequence[dict[str, Any]], counted: int) -> int:
    """文本 token（来自 /tokenize）+ 图片估算。

    图片必须计入，否则带图的对话在裁剪眼里"零成本"：一张 1080p 图能吃掉
    上千 token，5 张就会把 4K 窗口塞满，而 ``fit_messages_to_context``
    会认为窗口几乎是空的、一轮都不裁，随后 llama-server 直接拒绝请求。
    """
    return counted + sum(
        _IMAGE_TOKENS_ESTIMATE * _message_image_count(row) for row in rows
    )


async def measure_messages(
    messages: Sequence[dict[str, Any]],
    count_tokens: Callable[[str], Awaitable[int]],
) -> int:
    """一次说清"这组消息占多少 token"，供调用方做准入判断。

    这是**唯一**的整体计量入口。把它抽出来是因为曾经有两套规则：裁剪循环用
    ``_message_text``（只取 text 块 + 图片估算），而转发前的初始计量用
    ``str(content)`` —— 后者会把整段 base64 图片当文本发给 ``/tokenize``。
    实测一张 4 MB 图的初始计量变成 5.6 MB 请求 / 2.65 秒 / 约 280 万 token，
    每轮都白付，4 张图时逼近超时。计量只有一份实现，就不会再漂移。
    """
    counted = await count_tokens("\n".join(_message_text(m) for m in messages))
    return _measure_rows(messages, counted)


async def fit_messages_to_context(
    messages: Sequence[dict[str, Any]],
    budget_tokens: int,
    count_tokens: Callable[[str], Awaitable[int]],
) -> tuple[list[dict[str, Any]], int, int]:
    """裁掉最旧的非 system 轮次，直到总 token 数落进预算。

    ``count_tokens`` 是一个 async 回调（真实实现是 llama-server 的 ``/tokenize``）。
    注入而不是内部直连，是为了让这条策略能被单测钉住——它必须在**发送之前**做
    决定，而"发送前"这个时点没法用真实推理来测。做成 async 是为了和调用方同一套
    执行模型：同步版 + 线程桥接会把同一个决定写成两份，那正是本项目反复出问题的
    形态。

    @returns (保留的消息, 被裁掉的轮数, 最后一次测量的 token 数)

    永不裁掉最近一次用户提问：最新 user 组及其后的 assistant/tool 原子组全部
    受保护，裁剪只从更早的非 system 轮次开始。如果连这个最小保留集合都装不
    下，就原样返回真实 token 数并由调用方给出明确错误——这种时候该改的是
    ``ctx_size``、``max_tokens`` 或这条输入本身，不是悄悄丢掉用户的提问。
    非正预算不再静默跳过测量：仍测出真实 total，让调用方能够拒绝。
    """
    original_count = len(messages)
    kept = sanitize_tool_pairing(messages)
    if not kept:
        return kept, original_count - len(kept), 0

    total = 0
    for _ in range(_MAX_TRIM_PASSES):
        total = await measure_messages(kept, count_tokens)
        if budget_tokens <= 0 or total <= budget_tokens:
            return kept, original_count - len(kept), total
        # 可裁的：只允许最新 user 组**之前**的非 system 原子组；最新提问、
        # 它之后的工具轮与尾部 assistant 都必须保留。
        groups = _message_groups(kept)
        suffix_start = _protected_suffix_start(groups)
        droppable = [
            group
            for group in groups[:suffix_start]
            if group[0].get("role") != "system"
        ]
        if not droppable:
            return kept, original_count - len(kept), total
        # 按比例一次多裁几刀，避免 500 条历史要试 500 次分词
        overshoot = total - budget_tokens
        share = max(1, min(len(droppable), (overshoot * len(groups)) // max(1, total) + 1))
        drop_ids = {id(m) for group in droppable[:share] for m in group}
        trimmed = [message for message in kept if id(message) not in drop_ids]
        if len(trimmed) == len(kept):
            return kept, original_count - len(kept), total
        kept = trimmed
    kept = sanitize_tool_pairing(kept)
    total = await measure_messages(kept, count_tokens)
    return kept, original_count - len(kept), total
