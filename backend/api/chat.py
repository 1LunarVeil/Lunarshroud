"""Chat 的 SSE 代理 + 知识注入 + 引用响应头（``/api/chat/completions`` 路由）。

自 ``main.py`` 原样搬入（函数体未改）。

**为什么这里几乎一切都经 ``main`` 延迟取名**：``test_chat_api.py`` 用
``monkeypatch.setattr(main, "_open_chat_upstream", fake_open)`` 把上游建连换成
假响应，并 patch ``main.get_process_manager``。它们是**端到端**断言（"令牌不外泄"
"裁剪发生在转发前""引用头正确"），只有路由体真的调用被 patch 的那个对象才成立。
本模块若 import 一份 ``_open_chat_upstream`` 快照，patch 打不到它，测试会转而
去连真实上游 —— 表现为 502/超时，或更糟：**假绿**（假响应没被用到，真实路径
恰好也返回 200）。

``main`` 里必须继续存在的名字（既有测试直接引用）：
``_open_chat_upstream`` / ``_instance_api_key`` / ``_normalize_chat_payload`` /
``_fit_chat_payload_to_context`` / ``_knowledge_sources_header``。
"""
from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from core import developer_log, knowledge_retrieval
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

router = APIRouter()


def _knowledge_sources_header(sources: list[dict[str, Any]]) -> str:
    """base64url JSON so citations survive as ASCII-only HTTP header bytes."""
    encoded = ""
    for limit in (400, 240, 160, 96, 48):
        trimmed = [
            {**source, "snippet": str(source.get("snippet") or "")[:limit]}
            for source in sources
        ]
        payload = json.dumps(
            trimmed, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
        if len(encoded) <= 24000:
            break
    return encoded


def _query_text(message: dict[str, Any]) -> str:
    """取一条消息里可用于检索的纯文本。

    多模态消息的 content 是内容块数组。``str(content)`` 会得到
    ``"[{'type': 'text', 'text': '...'}]"`` —— 拿这串字面量去检索知识库，
    既搜不到东西，又把 Python repr 的噪声当成了用户问题。
    """
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ).strip()
    return ""


def _last_user_query(messages: list[dict[str, Any]]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return _query_text(message)
    return ""


async def _inject_knowledge_context(
    payload: dict[str, Any], body: dict[str, Any]
) -> dict[str, str]:
    """Retrieve for the current question and prepend it as a system message.

    The page never assembles or forwards the knowledge text itself: retrieval,
    prompt wording and citation numbering all happen in one place, and a
    failure is returned instead of silently answering without the base the
    user selected.

    **A conversation may bind several bases.** The request carries them in
    ``knowledge_base_ids`` (a list); the 1.0-era ``knowledge_base_id`` string is
    still accepted and means a one-element list. Validation happens **before**
    any retrieval work, so a bad list is a 400 and never a partial turn that
    already paid for an embedding call.

    One base failing does not kill the turn: it is skipped and reported through
    ``X-LunarShroud-Knowledge-Notes``. If **no** passages could be injected
    *and* a bound base is unreadable, the pre-existing error contract wins
    (missing 404 / empty 409 / misconfigured 400 / service 502) — the single
    base path behaved that way, and a bound-but-unreadable base is a
    configuration error the user must see. A readable base that simply matched
    nothing is still a plain ``miss``.
    """
    from core import chat_store

    base_ids: list[str] = []
    if body.get("knowledge_base_ids") is not None:
        try:
            base_ids = chat_store.normalize_knowledge_base_ids(
                body.get("knowledge_base_ids")
            )
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
    else:
        legacy = body.get("knowledge_base_id")
        if legacy is not None and legacy != "":
            try:
                single = chat_store.normalize_knowledge_base_id(legacy)
            except ValueError as error:
                raise HTTPException(400, str(error)) from error
            base_ids = [single] if single else []
    if not base_ids:
        return {}
    locale = body.get("locale")
    locale = locale if isinstance(locale, str) and len(locale) <= 16 else "zh"
    query = body.get("knowledge_query")
    if not isinstance(query, str) or not query.strip():
        query = _last_user_query(payload["messages"])
    query = query.strip()[:2000]
    if not query:
        raise HTTPException(400, "a user message is required to query the knowledge base")

    result = await asyncio.to_thread(
        knowledge_retrieval.search_many, base_ids, query, locale=locale
    )
    headers: dict[str, str] = {}
    if result.failures and len(base_ids) == 1:
        # **单库请求保留旧契约。** "今天的行为就是契约"：单库时代一个选错的库
        # 让这一轮 404、一个空库让这一轮 409，而不是让模型在没有资料的情况下
        # 自由发挥。旧客户端（和旧前端）只发一个 id，它必须继续看到同一组状态码。
        failure = result.failures[0]
        if failure["reason"] == "not_found":
            raise HTTPException(
                404, f"knowledge base not found: {failure['base_id']}"
            )
        if failure["reason"] == "empty":
            raise HTTPException(
                409,
                "the selected knowledge base has no indexed content yet; add and "
                "index documents first",
            )
        if failure["reason"] == "no_embedding_model":
            raise HTTPException(
                400,
                "no embedding model is configured for the selected knowledge base",
            )
        raise HTTPException(
            502,
            "knowledge retrieval failed: "
            f"{failure.get('detail') or failure['reason']}",
        )
    if result.failures:
        # **多库请求不发明新的错误契约。** 只要有一个库产出片段，坏库就是警告
        # （下面的 warnings 分支）；一条片段都没有时，按"无知识可用"作答 ——
        # 与今天的未命中路径同形（`miss`）——并把每个没读成的库写进 Notes。
        # 这条降级是**明示**的：notes 说出库名与原因，不是静默丢资料。
        headers["X-LunarShroud-Knowledge"] = "miss"
        headers["X-LunarShroud-Knowledge-Notes"] = _knowledge_notes_header(
            result.warnings
        )
        return headers
    if result.warnings:
        headers["X-LunarShroud-Knowledge-Notes"] = _knowledge_notes_header(
            result.warnings
        )
    if not result.hit:
        headers["X-LunarShroud-Knowledge"] = "miss"
        return headers
    _merge_system_context(payload, result.context)
    headers["X-LunarShroud-Knowledge"] = "hit"
    headers["X-LunarShroud-Sources"] = _knowledge_sources_header(result.sources)
    return headers


def _knowledge_notes_header(notes: list[str]) -> str:
    """Compact, ASCII-safe statement of which bases were skipped and why.

    Same encoding as the sources header (base64url JSON) because the notes can
    contain base ids and upstream error text. It is a **notice**, not an error:
    the turn still ran on the remaining bases, and the UI should show the answer
    plus this caveat rather than replacing it.
    """
    payload = json.dumps(
        {"notes": [str(note)[:300] for note in notes[:16]]},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _merge_system_context(payload: dict[str, Any], context: str) -> None:
    """Prepend context to the request's system message, merging instead of adding.

    **One system message, never two.** Chat templates (and llama.cpp's prompt
    builder) expect exactly one leading `system` turn; inserting a second one
    produces a prompt the model was never trained on, and the symptom is not an
    error but a quieter model. Every context source therefore goes through this
    function: knowledge retrieval and persistent memory both call it, in a fixed
    order, so the result is deterministic.
    """
    if not context:
        return
    messages = payload["messages"]
    if (
        messages
        and messages[0].get("role") == "system"
        and isinstance(messages[0].get("content"), str)
    ):
        messages[0] = {
            "role": "system",
            "content": f"{context}\n\n{messages[0]['content']}",
        }
    else:
        messages.insert(0, {"role": "system", "content": context})


def _inject_global_system_prompt(payload: dict[str, Any]) -> bool:
    """Prepend the user's global system prompt to **every** turn.

    This is the single authority for the global prompt: the page never sends it,
    so there is no second copy that could drift. It is applied **last** among the
    backend injections because :func:`_merge_system_context` prepends, which
    makes the final order predictable:

    ``global → skill → memory → knowledge → the conversation's own prompt``

    Everything after the global prompt is more specific and therefore wins where
    the two disagree. A conversation prompt still stays last, so it remains the
    most specific instruction. Returns whether anything was injected.
    """
    from config import get_config

    prompt = str(get_config().get("global_system_prompt") or "").strip()
    if not prompt:
        return False
    _merge_system_context(payload, prompt)
    return True


def _context_note_header(dropped: int, cfg: dict[str, Any]) -> dict[str, str]:
    """State **why** history was trimmed, when that reason is actionable.

    Truncation is the floor of context management, not a silent failure. When
    no compression model is configured, the user should be told that the content
    was dropped because compression is off — otherwise "the model forgot our
    earlier conversation" has no visible cause.
    """
    if dropped <= 0:
        return {}
    if str(cfg.get("context_compress_model") or "").strip():
        return {}
    encoded = base64.urlsafe_b64encode(
        json.dumps(
            {"notes": ["no-compression-model"]}, separators=(",", ":")
        ).encode("utf-8")
    ).decode("ascii").rstrip("=")
    return {"X-LunarShroud-Context-Note": encoded}


def _first_token_timeout_ms(cfg: dict[str, Any]) -> int:
    value = cfg.get("first_token_timeout_ms", 0)
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(0, min(600_000, value))


async def _inject_memory_context(payload: dict[str, Any], body: dict[str, Any]) -> bool:
    """Inject remembered notes, if this conversation opted in.

    Opt-in is **per conversation** (`params.memory`), not global, for the same
    reason tool approval is: a user who turned memory on for a project chat should
    not silently get it in every unrelated conversation. Nothing is injected when
    the flag is absent, so existing conversations behave exactly as before.

    Returns whether anything was injected (used by the response header so the UI
    can say what happened).
    """
    from core import chat_store

    if not body.get("memory"):
        return False
    scope = body.get("memory_scope") or chat_store.MEMORY_PERSONAL_SCOPE
    try:
        context = await asyncio.to_thread(chat_store.memory_context, scope)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if not context:
        return False
    _merge_system_context(payload, context)
    return True


async def _resolve_skill(
    body: dict[str, Any], messages: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Which skill applies to this turn, if any.

    Two ways in, in this order:

    1. **An explicit id** (`skill_id`) — a conversation that pinned a skill keeps it
       until the user changes the choice.
    2. **An `@mention` in the latest user message** — resolved against *enabled*
       skills only, so a disabled skill can never be loaded by mentioning it.

    A pinned skill that no longer exists resolves to `None` rather than an error:
    deleting a skill must not break every conversation that referenced it.
    """
    from core import chat_store
    from core import skills as skills_module

    if body.get("skill_id"):
        try:
            pinned = await asyncio.to_thread(chat_store.get_skill, body["skill_id"])
        except ValueError:
            pinned = None
        if pinned and pinned.get("enabled"):
            return pinned
        if pinned is None:
            return None
    available = await asyncio.to_thread(chat_store.list_skills, enabled_only=True)
    if not available:
        return None
    return skills_module.resolve_active_skill(None, messages, available)


async def _inject_skill_context(
    payload: dict[str, Any], body: dict[str, Any], messages: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Inject the active skill's instructions and return the skill (or `None`).

    The instructions go through the same single-system-message merge as knowledge
    and memory. The caller uses the returned skill to narrow the tool declarations:
    declaring tools the skill forbids would produce calls the executor refuses.
    """
    from core import skills as skills_module

    skill = await _resolve_skill(body, messages)
    if skill is None:
        return None
    context = skills_module.skill_context(skill)
    if not context:
        return skill
    _merge_system_context(payload, context)
    return skill


async def _conversation_skill_allow_list(conversation_id: Any) -> list[str] | None:
    """The active skill's tool allow-list for this conversation, or `None`.

    Server-authoritative on purpose (merged audit 2.3): the chat execute endpoint
    used to read `allowed_tools` from the request body, and the frontend never sent
    it, so the check never ran. Deriving it here means the same conversation that
    had its declarations narrowed by a skill also has its *executions* narrowed —
    a client cannot widen that by omitting a field.

    `None` means "no skill, no restriction"; `[]` means "this skill allows no
    tools". Those are different answers and must not be collapsed.
    """
    if not isinstance(conversation_id, str) or not conversation_id:
        return None
    from core import chat_store
    from core import skills as skills_module

    try:
        conversation = await asyncio.to_thread(
            chat_store.get_conversation, conversation_id
        )
    except (KeyError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - a broken store must not change authorisation
        return None
    params = conversation.get("params")
    skill_id = params.get("skill_id") if isinstance(params, dict) else None
    if not isinstance(skill_id, str) or not skill_id:
        return None
    try:
        skill = await asyncio.to_thread(chat_store.get_skill, skill_id)
    except (KeyError, ValueError):
        return None
    except Exception:  # noqa: BLE001 - same reasoning
        return None
    if skill is None:
        return None
    return skills_module.allowed_tools(skill)


async def _conversation_tool_params(conversation_id: Any) -> dict[str, Any] | None:
    """The stored `params` of a conversation, or `None` when it cannot be resolved.

    `None` (missing/unknown id or store error) is deliberately distinct from `{}`:
    only a *resolved* conversation's stored lists narrow execution by themselves.
    """
    if not isinstance(conversation_id, str) or not conversation_id:
        return None
    from core import chat_store

    try:
        if hasattr(chat_store, "get_conversation_meta"):
            conversation = await asyncio.to_thread(
                chat_store.get_conversation_meta, conversation_id
            )
        else:
            conversation = await asyncio.to_thread(
                chat_store.get_conversation, conversation_id
            )
    except Exception:  # noqa: BLE001 - unresolved conversation falls back to body lists
        return None
    if not isinstance(conversation, dict):
        return None
    params = conversation.get("params")
    return dict(params) if isinstance(params, dict) else {}


def _intersect_lists(
    first: list[str] | None, second: list[str] | None
) -> list[str] | None:
    """Narrow two optional allow-lists; `None` means "unrestricted"."""
    if first is not None and second is not None:
        allowed_second = set(second)
        return [item for item in first if item in allowed_second]
    if first is not None:
        return list(first)
    if second is not None:
        return list(second)
    return None


def _permission_level_from(body: dict) -> str:
    """The consent level for one chat tool call, or a 400 for an unknown value.

    Unknown strings are refused rather than coerced, matching
    `tool_permissions.normalize`'s contract: falling back to a *stricter* level
    would hide a broken client, and falling back to a *looser* one is the worst
    possible default.
    """
    from core import tool_permissions

    try:
        return tool_permissions.normalize(body.get("permission_level"))
    except tool_permissions.UnknownLevel as error:
        raise HTTPException(400, str(error)) from error


@router.post("/api/chat/tools/preview")
async def api_preview_chat_tool(body: dict):
    """Describe what an approved call **would** touch, without running it.

    The approval bar already shows the raw arguments; that is not enough to judge
    a write or a command. `agent_preview.describe` resolves the target path or the
    full argv + working directory + risk level, which is the difference between
    "allow write_file" and "allow writing D:/work/report.md (replaces 12 KB)".

    Pure: no execution, no state change. That is why it can be called on every
    render of the approval card without any approval-gate concern.
    """
    from core import agent_preview

    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    name = body.get("name")
    arguments = body.get("arguments")
    root = body.get("root")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except ValueError as error:
            raise HTTPException(400, "arguments is not valid JSON") from error
    if arguments is not None and not isinstance(arguments, dict):
        raise HTTPException(400, "arguments must be an object")
    # The consent dial decides **root confinement**, so the preview has to see the
    # same level the executor will: at `full` a path outside the authorized folder
    # is legal, and a preview that still reported it as an escape would make the
    # card say "refused" for a call the executor would happily run.
    level = _permission_level_from(body)
    return await asyncio.to_thread(
        agent_preview.describe, name, arguments, root, level
    )


def _tool_execution_envelope(payload: Any) -> dict[str, Any]:
    """Wrap one tool result in the shape the client actually reads.

    **The contract is `{ok, result}` / `{ok: false, error}`.** The route used to
    return whatever the handler produced — `{tool, path, content}` for a read,
    `{results: [...]}` for a search, `{tool, server, result}` for MCP — and
    `useChatStream` read `ok` / `result` / `error` off that. Every field was
    `undefined`, so:

    - the transcript marked every successful call as `error` with empty content;
    - the model was handed an empty tool result and could not continue;
    - a write or command that had **actually run** looked failed, which invites the
      user to approve it again ("do it again, it didn't work").

    Normalising here rather than teaching the client five shapes is deliberate: one
    place decides, and a new tool added later cannot invent a sixth shape without
    this function being the thing that changes.
    """
    if isinstance(payload, dict) and isinstance(payload.get("ok"), bool):
        # Already an envelope (e.g. a pack tool that reports its own status).
        # Still cap it: the envelope shape is exactly where a 64 KB command output
        # or an unbounded MCP response would otherwise reach the model.
        from core import tool_output

        limit = tool_output.configured_limit()
        if payload.get("ok"):
            return {
                **payload,
                "result": tool_output.cap_tool_result(payload.get("result"), limit),
            }
        return {
            **payload,
            "error": tool_output.truncate(str(payload.get("error") or ""), limit),
        }
    from core import tool_output

    return {
        "ok": True,
        "result": tool_output.cap_tool_result(payload, tool_output.configured_limit()),
    }


@router.post("/api/chat/tools/execute")
async def api_execute_chat_tool(body: dict):
    """执行一次**用户已批准**的工具调用。

    这个端点的语义是"人已经点了允许"，不是"模型要求就执行"。谁批准、批准了
    什么，由前端在弹条里呈现（参数原文 + `preview` 解析出的绝对目标）；后端
    只负责回答"在这个授权目录内，这个工具最多能做什么"。

    为什么必须显式传 ``root``：授权范围不能是"服务端某个全局配置"，否则同一个
    后端上一次被授权看 ``D:\\work``，下一次任何请求都能看它。根目录是**每次
    调用**的入参，由用户在该次对话里选定。

    工具集合与风险分级来自 ``agent_tools``（read / write / command 三类），
    执行本体复用 Agent 工作台已经审计过的实现：

    * 读：``chat_tools``（只读、路径解析后再比较、硬链接拒绝）
    * 写：``agent_writes``（原子替换，不跟随链接）
    * 命令：``agent_commands``（``shell=False``、argv[0] 经 `which_on_path`
      绝对化、子进程环境清洗、超时与输出上限）

    批准本身**不在后端**：这条路由假定"已经批准"，前端负责在弹条里逐次询问。
    后端的责任是让"批准了"与"能做什么"之间没有第二条路径。
    """
    from core import agent_tools, chat_tools
    from core.agent_writes import AgentToolError

    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    name = body.get("name")
    arguments = body.get("arguments")
    root = body.get("root")
    if isinstance(arguments, str):
        # 允许直接传模型给的 JSON 字符串（省得前端先解析一遍再序列化回去）
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except ValueError as error:
            raise HTTPException(400, "arguments is not valid JSON") from error
    if arguments is not None and not isinstance(arguments, dict):
        raise HTTPException(400, "arguments must be an object")

    tool = str(name or "").strip()

    # **Skill allow-list first, before any category branch.** (Third-party audit F3,
    # 2026-12-08.) This check used to sit after the `web_search` / `mcp__` /
    # `tool_` fast-return branches, so an active skill that forbade `web_fetch` or
    # `mcp__srv__tool` still let those names execute when the model echoed one from
    # an earlier turn.
    #
    # **The allow-list is resolved on the server, from the conversation.** The
    # merged audit (2.3) found that the frontend never sends `allowed_tools` at all
    # (`executeTool`'s body type has no such field, and `grep` for it in `ui/src`
    # only finds the skill *editor*), so `body.get("allowed_tools")` was always
    # `None` and the check below was dead code. Accepting it from the body would also
    # be trusting the client with the authorisation decision. So: if the caller sends
    # `allowed_tools` explicitly, honour it as a **narrowing** request (an external
    # client may want a tighter scope than the conversation's), and otherwise derive
    # it from the conversation's pinned skill.
    body_allowed = body.get("allowed_tools")
    if body_allowed is not None and (
        not isinstance(body_allowed, list)
        or not all(isinstance(item, str) for item in body_allowed)
    ):
        raise HTTPException(400, "allowed_tools must be a list of strings")
    skill_allowed = await _conversation_skill_allow_list(body.get("conversation_id"))
    # Intersect the server-resolved skill allow-list with any client narrowing list.
    # `[]` is a real restriction ("allow nothing"), never "no restriction" (`None`).
    allowed = _intersect_lists(
        skill_allowed if isinstance(skill_allowed, list) else None,
        body_allowed,
    )
    if allowed is not None and tool not in allowed:
        raise HTTPException(
            400, f"tool {tool!r} is not enabled by the active skill"
        )

    # Session `enabled_tools` (stored params intersected with body) applies to
    # **every** category — web, MCP, resources, tool packs and built-ins alike,
    # before any fast-return branch. Only a list (including `[]`) restricts.
    body_enabled = body.get("enabled_tools")
    if body_enabled is not None and (
        not isinstance(body_enabled, list)
        or not all(isinstance(item, str) for item in body_enabled)
    ):
        raise HTTPException(400, "enabled_tools must be a list of strings")
    stored_params = await _conversation_tool_params(body.get("conversation_id"))
    stored_enabled = (
        stored_params.get("enabled_tools")
        if isinstance(stored_params, dict)
        and isinstance(stored_params.get("enabled_tools"), list)
        else None
    )
    enabled_list = _intersect_lists(
        stored_enabled,
        body_enabled if isinstance(body_enabled, list) else None,
    )
    if enabled_list is not None and tool not in enabled_list:
        raise HTTPException(
            400, f"tool {tool!r} is not enabled for this conversation"
        )

    # MCP binding: a stored or body `enabled_mcp_servers` list (including `[]`)
    # narrows strictly. Only when neither side supplies a list do we keep the
    # legacy `None` (no binding list) fallback.
    body_mcp = body.get("enabled_mcp_servers")
    if body_mcp is not None and (
        not isinstance(body_mcp, list)
        or not all(isinstance(item, str) for item in body_mcp)
    ):
        raise HTTPException(400, "enabled_mcp_servers must be a list of strings")
    stored_mcp = (
        stored_params.get("enabled_mcp_servers")
        if isinstance(stored_params, dict)
        and isinstance(stored_params.get("enabled_mcp_servers"), list)
        else None
    )
    mcp_binding = _intersect_lists(
        stored_mcp,
        body_mcp if isinstance(body_mcp, list) else None,
    )

    if tool == "web_search":
        # Search is the one tool whose availability depends on runtime config, not
        # on the dispatch table. It is refused here as well as at declaration time:
        # a model can echo a tool name it saw in an earlier turn, and "the config
        # changed since" must not become an unapproved outbound request.
        from config import get_config
        from core import web_fetch

        cfg = get_config()
        gate = web_fetch.gate_reason(cfg)
        if gate:
            # 与 web_fetch 共用同一句可读原因（两把锁一把钥匙）。
            raise HTTPException(400, gate)
        try:
            from core import web_search_providers

            found = await asyncio.to_thread(
                web_search_providers.search,
                (arguments or {}).get("query"),
                # The **provider the user selected**, not one hard-wired endpoint:
                # the feature ships with a catalogue (DuckDuckGo needs no key), which
                # is what makes it usable out of the box.
                provider=cfg.get("web_search_provider") or "wikipedia",
                endpoint=str(cfg.get("web_search_endpoint") or ""),
                api_key=str(cfg.get("web_search_api_key") or ""),
                limit=int(cfg.get("web_search_max_results") or 5),
                timeout=cfg.get("web_search_timeout_seconds"),
            )
            return _tool_execution_envelope(found)
        except web_search_providers.WebSearchError as error:
            raise HTTPException(400, str(error)) from error

    if tool == "web_fetch":
        # 与 web_search 同一门禁（config enabled + endpoint）。"会话勾选"那一重
        # 在声明路径上由前端镜像把关；这里做的是 stale-name 拒绝：模型可以复读
        # 早前轮次见过的工具名，配置关着时这个名字绝不能变成一次出站请求。
        from config import get_config
        from core import web_fetch

        cfg = get_config()
        gate = web_fetch.gate_reason(cfg)
        if gate:
            raise HTTPException(400, gate)
        try:
            fetched = await asyncio.to_thread(
                web_fetch.fetch,
                (arguments or {}).get("url"),
                timeout=cfg.get("web_search_timeout_seconds"),
            )
            return _tool_execution_envelope(fetched)
        except web_fetch.WebFetchError as error:
            raise HTTPException(400, str(error)) from error

    if tool.startswith("mcp__"):
        # MCP 工具：四道门禁 + 执行时复检。
        # 1) 全局开关；2) 会话绑定（enabled_mcp_servers —— 可选的请求体键，
        #    缺省 = 老客户端，退回"注册表启用即可"；给键时服务器必须绑定在
        #    本次对话上）；3) 服务器仍启用 + 工具未被 disabled_tools 拉黑
        #    （execute_mcp_tool 复检）；4) 批准——本端点的语义就是"人已批准"，
        #    每次调用一张卡、一次点击。disabled_auto_approve_tools 的语义是
        #    "绝不免批准"：UI 不得为这类工具提供会话级放行选项。
        from config import get_config
        from core import mcp_tools

        cfg = get_config()
        if not cfg.get("mcp_enabled"):
            raise HTTPException(400, "MCP is not enabled in settings")
        binding = mcp_binding
        if binding is not None:
            server_id = mcp_tools.server_id_for_wire(tool)
            if server_id is None or server_id not in binding:
                raise HTTPException(
                    400, f"the MCP server behind {tool!r} is not enabled for this conversation"
                )
        try:
            mcp_payload = await asyncio.to_thread(
                mcp_tools.execute_mcp_tool,
                tool,
                arguments or {},
                bound_server_ids=binding if binding is not None else None,
            )
            return _tool_execution_envelope(mcp_payload)
        except mcp_tools.McpToolError as error:
            raise HTTPException(400, str(error)) from error

    from core import mcp_tools

    if mcp_tools.is_resource_tool(tool):
        # MCP 资源：与工具同一全局门禁、同一绑定复检，只是名字固定。
        # `server_id` 由模型在参数里给出（来自 mcp_resource_list），绑定复检在
        # execute_mcp_tool 里按 bound_server_ids 完成。
        from config import get_config

        cfg = get_config()
        if not cfg.get("mcp_enabled"):
            raise HTTPException(400, "MCP is not enabled in settings")
        binding = mcp_binding
        try:
            mcp_payload = await asyncio.to_thread(
                mcp_tools.execute_mcp_tool,
                tool,
                arguments or {},
                bound_server_ids=binding if binding is not None else None,
            )
            return _tool_execution_envelope(mcp_payload)
        except mcp_tools.McpToolError as error:
            raise HTTPException(400, str(error)) from error

    if tool.startswith("tool_"):
        # 工具目录包只在 Agent 工作台可用：工作台的 cwd / 环境 / 输出边界都在
        # run 状态里，聊天执行端点没有这些上下文，拒绝比降级执行诚实。
        raise HTTPException(400, "tool-pack tools are only available in the agent workbench")

    if tool not in agent_tools.ALL_AGENT_TOOLS:
        # 未知工具一律拒绝（不猜、不降级）。这条先于执行，避免把未知名字
        # 传进派发表再由下游抛出不可读的 KeyError。
        raise HTTPException(400, f"tool {tool!r} is not allowed to run")
    # The skill allow-list is enforced at the top of this route (see above), so it
    # covers the static, network, MCP and tool-pack branches alike.
    from core import tool_permissions

    level = _permission_level_from(body)
    if (
        agent_tools.RISK_LEVELS.get(tool) != "normal"
        and tool not in agent_tools.ROOTLESS_TOOLS
        and not str(root or "").strip()
        # `full` is the one level where a folder is not required: it is defined as
        # "anywhere the account can reach", so demanding a root first would make
        # the level unusable through chat (the same defect the workbench had).
        and tool_permissions.confines_to_root(level)
    ):
        # 写与命令必须带授权根：没有根的路径解析无处可依，而"整个磁盘"不是
        # 一个可接受的默认值。记忆工具是 write 级但**不碰文件系统**（它们写
        # 的是 chats.db 的记忆表，受自己的字节预算管），所以在豁免名单里。
        raise HTTPException(400, "this tool needs an authorized root directory")

    # **The consent dial applies to chat too** (2026-11-29). Before this the four
    # levels only reached `agent_batch` (the workbench loop), so picking
    # `delegate`/`auto`/`full` in Settings changed nothing about a chat tool call:
    # it always executed at `request`, with the authorizing folder enforced.
    # The executor is where the level has to arrive, because it is the only place
    # that both decides path confinement and runs the command.
    try:
        result = await asyncio.to_thread(
            agent_tools.run, tool, arguments or {}, root, level
        )
    except (chat_tools.ToolError, AgentToolError) as error:
        # 越界、不存在、二进制文件、命令被拒……都是**可预期**的拒绝，用 400
        # 而不是 500：它们不是服务器故障，是这次请求不成立。
        raise HTTPException(400, str(error)) from error
    return _tool_execution_envelope(result)


@router.post("/api/instances/{instance_id}/chat/completions")
async def api_instance_chat_completions(instance_id: str, body: dict):
    """Proxy one streaming chat completion to the instance.

    Proxying through the loopback management API avoids CORS entirely: the
    webview only talks to the backend, and the backend talks to llama-server.
    The API key is injected server-side and never reaches the page.
    """
    import main

    pm = main.get_process_manager()
    inst = pm.get_instance(instance_id)
    if inst is None:
        raise HTTPException(404, f"instance not found: {instance_id}")
    if inst.status != main.InstanceStatus.RUNNING:
        raise HTTPException(409, "instance is not running")
    # Developer mode keeps a bounded, redacted copy of the request the page sent.
    # Capture the raw incoming body here; knowledge/memory/skill injections below
    # mutate `payload`, not `body`.
    developer_log.capture_request(
        source="chat",
        method="POST",
        path=f"/api/instances/{instance_id}/chat/completions",
        body=body,
        instance_id=inst.id,
        instance_name=getattr(inst, "name", None),
    )
    payload = main._normalize_chat_payload(body)
    knowledge_headers = await _inject_knowledge_context(payload, body)
    # Memory after knowledge, in a fixed order, through the same merge helper:
    # a second `system` message would be a prompt shape the model never saw.
    memory_injected = await _inject_memory_context(payload, body)
    # The skill's instructions follow the same rule, and its allow-list narrows the
    # tools this request declares. Applied **before** the upstream call so the model
    # is never offered a tool the skill forbids.
    active_skill = await _inject_skill_context(payload, body, payload["messages"])
    if active_skill is not None:
        from core import skills as skills_module

        allowed = skills_module.allowed_tools(active_skill)
        if allowed is not None and payload.get("tools"):
            permitted = set(allowed)
            payload["tools"] = [
                declaration
                for declaration in payload["tools"]
                if declaration.get("function", {}).get("name") in permitted
            ]
            if not payload["tools"]:
                # A skill with no tools must not leave `tools: []` behind: llama.cpp
                # treats an empty array as "tools enabled", and the model then tries
                # to call one. Removing the keys entirely is the honest request.
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
    else:
        # MCP 声明的合并点（代理路径），在技能 narrowing 之后：
        #  * 技能激活时 MCP 工具被**排除**——技能的 allowed_tools 是为内置工具
        #    策展的白名单，往里混动态 `mcp__*` 名字等于让白名单失去意义；
        #  * 工具目录包（`tool_*`）不走聊天：工作台的 cwd/环境/输出边界在 run
        #    状态里，聊天请求没有那些上下文；
        #  * 只在请求本来就声明了工具时扩展（前端镜像负责按会话勾选拼声明；
        #    没带 tools 的请求走的是服务端 `--tools all`，往里注入客户端侧
        #    声明反而会让两边各说各话）。按名字去重，前端已经拼进来的不重复。
        from config import get_config
        from core import mcp_tools

        if mcp_tools.mcp_enabled_for(body, get_config()):
            bound = [str(item) for item in (body.get("enabled_mcp_servers") or [])]
            mcp_declarations = await asyncio.to_thread(mcp_tools.mcp_tool_declarations, bound)
            # 资源是 MCP 协议的另一半，与工具同一门禁、同一绑定；名字固定
            # （mcp_resource_list / mcp_resource_read），所以直接并列追加。
            mcp_declarations = list(mcp_declarations) + mcp_tools.mcp_resource_declarations()
            if mcp_declarations and isinstance(payload.get("tools"), list):
                existing_names = {
                    declaration.get("function", {}).get("name")
                    for declaration in payload["tools"]
                    if isinstance(declaration, dict)
                }
                additions = [
                    declaration
                    for declaration in mcp_declarations
                    if declaration["function"]["name"] not in existing_names
                ]
                if additions:
                    payload["tools"] = list(payload["tools"]) + additions
    # 全局系统提示由后端统一并入：前端只发送**会话自己的** system 提示，
    # 全局提示永远不经过页面，因此不存在两份可能漂移的真相。
    _inject_global_system_prompt(payload)
    from config import get_config

    cfg = get_config()
    # 按模型真实上下文窗口（token）准入，必要时丢掉最旧的轮次。裁剪发生在转发
    # 之前，所以请求体自然落回字节上限之内——字节那道墙从此只做传输层护栏，
    # 不再抢先把一条中文长对话用一句 "request body too large" 打发掉。
    dropped_turns = await main._fit_chat_payload_to_context(inst, payload)
    client, upstream = await main._open_chat_upstream(inst, payload)
    if upstream.status_code != 200:
        raw = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        detail = raw.decode("utf-8", "replace")[:500]
        raise HTTPException(
            502, f"llama-server returned HTTP {upstream.status_code}: {detail}"
        )

    # 首个 token 的等待上限。在读第一块之前设界，超时仍能返回可读的 504；
    # 若已在流中途，则由客户端自己的取消/断开处理。
    try:
        stream, first_chunk = await main._read_first_chat_chunk(
            upstream, _first_token_timeout_ms(cfg)
        )
    except BaseException:
        await upstream.aclose()
        await client.aclose()
        raise

    async def relay():
        try:
            if first_chunk:
                yield first_chunk
            async for chunk in stream:
                if chunk:
                    yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    headers.update(knowledge_headers)
    if memory_injected:
        # CORS-exposed (see middleware expose list) so the UI can state that the
        # notes were used instead of leaving it to faith.
        headers["X-LunarShroud-Memory"] = "used"
    if dropped_turns:
        # 前端据此提示"为放进上下文丢了 N 轮最早的消息"。丢了东西必须说出来——
        # 静默丢内容正是这一串问题（413/截断）的共同根。
        headers["X-LunarShroud-Dropped-Turns"] = str(dropped_turns)
        headers.update(_context_note_header(dropped_turns, cfg))
    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers=headers,
    )
