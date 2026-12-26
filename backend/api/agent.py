"""Agent workbench routes: start a run, stream its events, approve, cancel.

The management surface lives on the launcher app (session token required, enforced by
the global middleware). Tool execution happens inside the run's worker thread; these
routes never execute anything themselves.

The `pi` integration that used to live here (ten routes under the agent prefix, driving
an external child process over stdio) was removed on 2026-12-08 — see AGENTS §4 for the
three-stage history and why nothing in `ui/src` called it any more.

Event streaming is **cursor-based**: `GET /api/agent/runs/{id}/events?after=<seq>`
replays from the cursor and then follows the run. That single path serves both a live
subscription and a reconnect after a dropped connection, so a client that lost its
socket mid-run still sees every event it missed instead of a gap.

Approval is deliberately its own route rather than a message on the stream: the
decision must be recorded even if the event stream is disconnected, and the run must
learn the answer without waiting for the client to reconnect.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from dataclasses import replace
from typing import Any

from core import tool_permissions
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

router = APIRouter()

# How often the streaming endpoint checks for new events. Short enough that the UI
# feels live, long enough that an idle run costs almost nothing.
POLL_SECONDS = 0.1
# A run with no events for this long is treated as stalled by the stream reader, which
# then ends the response. Raised from 120s to 1800s: long prefill, long commands and
# long tool executions legitimately go minutes without an event, and closing the
# stream at 120s cut them off. The run itself keeps its own wall-clock budget; this
# only stops a hung HTTP connection from pinning a worker. Terminal `end` frames are
# still emitted within one `POLL_SECONDS` tick after `run.finished()`.
IDLE_TIMEOUT_SECONDS = 1800
# Quiet interval before emitting an SSE comment heartbeat (`: keep-alive\n\n`).
# Comment lines have no `data:` field, so SSE clients ignore them.
KEEPALIVE_SECONDS = 15
_IMAGE_DATA_PREFIX_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|webp|gif|bmp);base64,", re.I
)


def _user_payload_content(content: str, attachments: object) -> str | list[dict[str, Any]]:
    """Turn stored user attachments into model content blocks when needed.

    Mirrors `buildMessagePayloadContent` in `ui/src/lib/ported/attachments.ts`:
    kind is derived from the `data:image/...` prefix (the DB stores no `kind`), text
    files are inlined inside explicit delimiters, and images become OpenAI
    `image_url` parts. Validated with `chat_proxy._normalize_content` here so an
    oversize/invalid attachment fails fast with 400 before a run is created.
    """
    if not attachments:
        return content
    if not isinstance(attachments, list):
        raise HTTPException(400, "attachments must be a list")
    if len(attachments) > 5:
        raise HTTPException(400, "too many attachments")
    texts: list[str] = []
    images: list[dict[str, Any]] = []
    for item in attachments:
        if not isinstance(item, dict):
            raise HTTPException(400, "attachment must be an object")
        name = item.get("name")
        raw = item.get("content")
        if not isinstance(name, str) or not isinstance(raw, str):
            raise HTTPException(400, "attachment name and content must be strings")
        if not raw:
            continue
        clean_name = name.replace("\\", "/").split("/")[-1].strip()[:120] or "file"
        if _IMAGE_DATA_PREFIX_RE.match(raw):
            images.append({"type": "image_url", "image_url": {"url": raw}})
        else:
            if raw.startswith("data:"):
                raise HTTPException(400, "unsupported data URL attachment")
            texts.append(f"--- Attached file: {clean_name} ---\n{raw}\n--- End of {clean_name} ---")

    text_part = "\n\n".join(part for part in [content, *texts] if part and part.strip())
    built: str | list[dict[str, Any]]
    if not images:
        built = text_part
    else:
        blocks: list[dict[str, Any]] = []
        if text_part.strip():
            blocks.append({"type": "text", "text": text_part})
        blocks.extend(images)
        built = blocks

    from core import chat_proxy

    clean, _chars = chat_proxy._normalize_content(built, "user", {"image_chars": 0})
    return clean


def _decode_header_json(raw: object):
    if not isinstance(raw, str) or not raw:
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except Exception:  # noqa: BLE001 - a malformed header must never break a turn
        return None


def _knowledge_context_meta(kb_headers: dict[str, str]) -> dict[str, object]:
    """Extract citations and skipped-base notes from `_inject_knowledge_context` headers.

    Unified runs persist these into assistant `stats` (`sources` / `knowledge_notes`)
    rather than HTTP response headers, keeping §2.25's response contract intact.
    """
    meta: dict[str, object] = {}
    sources = _decode_header_json(kb_headers.get("X-LunarShroud-Sources"))
    if isinstance(sources, list):
        # Keep well under `chat_store.MAX_STATS_BYTES` (16 KiB) alongside tool stats:
        # the header itself may carry up to ~18 KiB of JSON.
        clean = [
            {**item, "snippet": str(item.get("snippet") or "")[:200]}
            for item in sources
            if isinstance(item, dict)
        ][:8]
        if clean:
            meta["sources"] = clean
    notes_payload = _decode_header_json(kb_headers.get("X-LunarShroud-Knowledge-Notes"))
    if isinstance(notes_payload, dict) and isinstance(notes_payload.get("notes"), list):
        notes = [n[:300] for n in notes_payload["notes"] if isinstance(n, str)][:16]
        if notes:
            meta["knowledge_notes"] = notes
    return meta


def _run_or_404(run_id: str):
    import main
    from core import agent_registry

    run = agent_registry.get_run(run_id)
    if run is None:
        raise HTTPException(404, "agent run not found")
    # `main` is imported so tests can patch it; keep the reference meaningful.
    del main
    return run


async def _project_context(
    system_prompt: str,
    body: dict,
    turns: list,
    conversation_id: str,
) -> tuple[str, dict | None, dict[str, str]]:
    """Merge knowledge / memory / skill / global prompt into one system string.

    The four injectors live in `api/chat.py` and operate on OpenAI-shaped
    `payload["messages"]`. Rather than copy them (which is how the two paths drift),
    this converts the transcript in, runs them **in the same order the proxy uses**,
    then lifts the single leading system message back out.

    Order matters and is the proxy's: global → skill → memory → knowledge →
    the conversation's own prompt. Later, more specific text wins on conflict.

    A failure to retrieve is **not** swallowed: `_inject_knowledge_context` raises the
    product's documented errors (missing 404 / empty 409 / misconfigured 400 /
    service 502), and answering without the base the user bound would be worse than
    failing. Memory and skill failures are tolerated by their own injectors.
    """
    from api import chat as chat_api

    messages = [turn.to_message() for turn in turns]
    payload: dict = {"messages": messages}

    # The conversation's own prompt travels as `system_prompt` today; put it in the
    # payload so every injector prepends *ahead* of it, which is the proxy's order.
    if system_prompt:
        payload["messages"] = [
            {"role": "system", "content": system_prompt},
            *messages,
        ]

    # The proxy applies them in this order; because ``_merge_system_context``
    # prepends, the resulting string reads global → skill → memory → knowledge
    # → the conversation's own prompt. Keep the calls in proxy order so the
    # two paths cannot disagree on precedence.
    kb_headers = await chat_api._inject_knowledge_context(payload, body)
    await chat_api._inject_memory_context(payload, body)
    skill = await chat_api._inject_skill_context(payload, body, payload["messages"])
    chat_api._inject_global_system_prompt(payload)

    # Lift the merged system message back out. Injectors guarantee at most one
    # leading system turn, so the first element is it when anything was injected.
    head = payload["messages"][0] if payload["messages"] else None
    if isinstance(head, dict) and head.get("role") == "system":
        return str(head.get("content") or ""), skill, kb_headers
    return system_prompt, skill, kb_headers


async def _with_project_context(
    system_prompt: str,
    body: dict,
    turns: list,
    conversation_id: str,
) -> str:
    """Backward-compatible string-only wrapper for tests and internal callers."""
    merged, _skill, _headers = await _project_context(system_prompt, body, turns, conversation_id)
    return merged


def _agent_sampling_params(raw: object, thinking: object) -> dict:
    """Strip UI policy keys and apply the three-state thinking switch.

    The chat page converts ``thinking`` to ``chat_template_kwargs``; the agent
    route receives the same top-level value, so it has to do the same conversion
    before the payload reaches llama-server.
    """
    params = dict(raw) if isinstance(raw, dict) else {}
    for key in (
        "system",
        "system_prompt",
        "thinking",
        "enabled_tools",
        "enabled_mcp_servers",
        "web_search",
        "memory",
        "memory_scope",
        "skill_id",
    ):
        params.pop(key, None)
    if thinking in ("on", "off"):
        existing = params.get("chat_template_kwargs")
        template_args = dict(existing) if isinstance(existing, dict) else {}
        template_args["enable_thinking"] = thinking == "on"
        params["chat_template_kwargs"] = template_args
    return params


def _kb_ids_from_value(raw: object) -> list[str]:
    """Normalize a KB list column (list or JSON-array string) to clean ids."""
    if isinstance(raw, str) and raw.strip().startswith("["):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip() and item.strip() not in result:
            result.append(item.strip())
    return result


def _single_kb_id(raw: object) -> list[str]:
    return [raw.strip()] if isinstance(raw, str) and raw.strip() else []


def _conversation_knowledge_base_ids(conversation: dict, params: dict) -> list[str]:
    """Resolve bound KB ids from list/JSON column, legacy mirror, then params."""
    for ids in (
        _kb_ids_from_value(conversation.get("knowledge_base_ids")),
        _single_kb_id(conversation.get("knowledge_base_id")),
        _kb_ids_from_value(params.get("knowledge_base_ids")),
        _single_kb_id(params.get("knowledge_base_id")),
    ):
        if ids:
            return ids
    return []


def _without_root_required(tools: list[str]) -> list[str]:
    from core import agent_declarations

    forbidden = set(agent_declarations.ROOT_REQUIRED_BUILTIN_TOOLS) | {"sub_agent"}
    return [name for name in tools if name not in forbidden]


def _start_run_extra_kwargs(extra: dict) -> dict:
    """Pass optional kwargs only when `agent_registry.start_run` accepts them."""
    import inspect

    from core import agent_registry

    try:
        parameters = inspect.signature(agent_registry.start_run).parameters
    except (TypeError, ValueError):
        return {}
    accepts_kwargs = any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()
    )
    return {
        key: value
        for key, value in extra.items()
        if accepts_kwargs or key in parameters
    }


def _resolved_tool_policy(
    conversation: dict,
    active_skill: dict | None,
    root: str = "",
) -> dict:
    """Derive the run's tool authority from stored records, never the request.

    ``allowed_tools`` comes from the skill the server itself resolved;
    ``enabled_tools`` / MCP bindings / web-search choice come from the
    conversation row. A client can ask for different values in ``params`` but
    none of them reaches this function.

    ``root`` is the run's authorized folder (``""`` for a rootless chat run):
    explicit ``params.enabled_tools`` lists are narrowed of root-required tools
    and ``sub_agent`` when rootless; otherwise a skill allow-list yields
    ``enabled_tools=None`` (skill whitelist governs) and an unrestricted chat
    gets the scenario's minimal default set via `default_chat_enabled_tools`.
    Tool packs are opt-in only (``params.include_tool_packs is True`` or a
    non-empty ``params.enabled_tool_packs`` list), never auto-injected because
    pack files exist on disk.
    """
    from config import get_config
    from core import agent_declarations
    from core import skills as skills_module

    params = conversation.get("params")
    params = params if isinstance(params, dict) else {}
    has_root = bool(root)
    stored_tools = params.get("enabled_tools")
    allowed_tools = skills_module.allowed_tools(active_skill)
    stored_mcp = params.get("enabled_mcp_servers")
    mcp_server_ids = (
        [str(item) for item in stored_mcp] if isinstance(stored_mcp, list) else []
    )
    try:
        web_search_enabled = bool(get_config().get("web_search_enabled")) and (
            params.get("web_search") is True
        )
    except Exception:  # noqa: BLE001 - a broken config must fail closed
        web_search_enabled = False
    if isinstance(stored_tools, list):
        enabled_tools = [str(item) for item in stored_tools]
        if not has_root:
            enabled_tools = _without_root_required(enabled_tools)
    elif isinstance(allowed_tools, list):
        enabled_tools = None
    else:
        enabled_tools = list(
            agent_declarations.default_chat_enabled_tools(
                has_root=has_root,
                knowledge_base_ids=_conversation_knowledge_base_ids(
                    conversation, params
                ),
                web_search_enabled=web_search_enabled,
            )
        )
        if not has_root:
            enabled_tools = _without_root_required(enabled_tools)
    enabled_packs = params.get("enabled_tool_packs")
    include_tool_packs = params.get("include_tool_packs") is True or (
        isinstance(enabled_packs, list) and bool(enabled_packs)
    )
    return {
        "allowed_tools": allowed_tools,
        "enabled_tools": enabled_tools,
        "web_search_enabled": web_search_enabled,
        "mcp_server_ids": mcp_server_ids,
        "include_tool_packs": include_tool_packs,
    }


def _clean_model_text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _same_model_path(left: str, right: str) -> bool:
    """Compare two model paths without caring about slash style/case on Windows."""
    def norm(value: str) -> str:
        try:
            return os.path.normcase(os.path.abspath(os.path.normpath(value)))
        except (OSError, ValueError):
            return os.path.normcase(value.replace("/", "\\"))

    return bool(left and right and norm(left) == norm(right))


@router.post("/api/agent/runs")
async def api_start_agent_run(body: dict):
    """Start a run and return its id immediately.

    Returns 202, not 200: the run has been *accepted*, and its result arrives on the
    event stream. A caller that waits for the body to complete would hold the request
    open for the whole agent loop.
    """
    import main
    from core import agent_history, agent_registry, agent_transcript

    conversation_id = body.get("conversation_id")
    instance_id = body.get("instance_id")
    root = body.get("root")
    if not isinstance(conversation_id, str) or not conversation_id:
        raise HTTPException(400, "conversation_id is required")

    # **The conversation is checked first, before the model source.**
    #
    # Measured 2026-12-06 on a packaged build: a request with an unknown conversation
    # *and* an unknown engine answered "engine not found". Both are 404, so a client
    # cannot tell which id was wrong, and the user's first instinct (check the engine)
    # is wrong. Ordering the checks so the earliest precondition wins gives the
    # actionable message.
    #
    # It also has to happen before `start_run`: the route persists turns into
    # `chats.db`, and a missing row would make every `append_message` fail (logged, not
    # fatal — the run would finish with no history at all).
    #
    # `get_conversation` raises `KeyError` for a missing id rather than returning None.
    try:
        conversation = await asyncio.to_thread(
            main.chat_store.get_conversation, conversation_id
        )
    except KeyError:
        raise HTTPException(404, "conversation not found") from None
    except Exception:  # noqa: BLE001 - storage unavailable is a 503, not a 500
        raise HTTPException(503, "the conversation store is unavailable") from None

    # **A run targets a running local llama-server instance, or an explicitly
    # bound model that residency may acquire.**
    #
    # 2026-12-07 product narrowing: the multi-engine channel is gone. An Agent run
    # could also point at a registered OpenAI-compatible engine (`EngineTarget`), but
    # that meant one streaming path serving two protocols, two failure vocabularies
    # and two sources of truth for the API key. The decision is to make llama.cpp
    # alone solid, so this is the **only** model source again: a running instance.
    if instance_id is not None and not isinstance(instance_id, str):
        raise HTTPException(400, "instance_id must be a string")
    instance_id = instance_id.strip() if isinstance(instance_id, str) else ""
    if root is not None and not isinstance(root, str):
        raise HTTPException(400, "root must be a string")
    # Empty / omitted / None root is a legal rootless chat run; non-empty roots
    # keep their existing authorized-folder semantics.
    root = root.strip() if isinstance(root, str) else ""

    raw_model = body.get("model")
    raw_model_key = body.get("model_key")
    if raw_model is not None and not isinstance(raw_model, str):
        raise HTTPException(400, "model must be a string")
    if raw_model_key is not None and not isinstance(raw_model_key, str):
        raise HTTPException(400, "model_key must be a string")
    explicit_model = _clean_model_text(raw_model)
    explicit_key = _clean_model_text(raw_model_key)
    conversation_model = _clean_model_text(conversation.get("model"))
    conversation_key = _clean_model_text(conversation.get("model_key"))
    if explicit_model:
        binding_model = explicit_model
        binding_key = explicit_key or conversation_key
    elif explicit_key and explicit_key != conversation_key:
        raise HTTPException(
            400, "a model path is required when binding a different model"
        )
    else:
        binding_model = conversation_model
        binding_key = explicit_key or conversation_key

    instance = None
    if instance_id:
        instance = main.get_process_manager().get_instance(instance_id)
        if instance is None:
            raise HTTPException(404, "instance not found")
        if instance.status.value != "running":
            raise HTTPException(409, "the instance is not running")
        # An explicit model in the body must agree with the named instance: a
        # small local model must not silently answer from a different loaded
        # model than the one the user bound.
        if explicit_model:
            instance_path = getattr(instance, "model_path", "") or ""
            if binding_model and instance_path and not _same_model_path(binding_model, instance_path):
                raise HTTPException(
                    409, "the bound model does not match the running instance"
                )
            instance_key = _clean_model_text(getattr(instance, "model_key", None))
            if explicit_key and instance_key and explicit_key != instance_key:
                raise HTTPException(
                    409, "the bound model does not match the running instance"
                )
    else:
        if not binding_model:
            raise HTTPException(
                400, "instance_id is required unless the conversation binds a model"
            )
        from config import get_config

        resident_max = get_config().get("resident_max", 0)
        if isinstance(resident_max, bool) or not isinstance(resident_max, int) or resident_max <= 0:
            raise HTTPException(
                409,
                "on-demand model loading is off (resident_max is 0); start the model first",
            )
    from core import developer_log

    developer_log.capture_request(
        source="chat",
        method="POST",
        path="/api/agent/runs",
        body=body,
        instance_id=getattr(instance, "id", "") or "",
        instance_name=getattr(instance, "name", None),
    )

    raw_messages = body.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raise HTTPException(400, "messages must be a non-empty list")

    turns: list[agent_transcript.Turn] = []
    attachment_payloads: dict[int, str | list[dict[str, Any]]] = {}
    known_calls: set[str] = set()
    answered_calls: set[str] = set()
    for item in raw_messages:
        if not isinstance(item, dict):
            raise HTTPException(400, "each message must be an object")
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant", "system", "tool"):
            raise HTTPException(
                400, "message role must be user, assistant, system or tool"
            )
        if not isinstance(content, str):
            raise HTTPException(400, "message content must be a string")
        if item.get("attachments") and role != "user":
            raise HTTPException(400, "only user messages can carry attachments")
        if role == "user" and item.get("attachments"):
            attachment_payloads[len(turns)] = _user_payload_content(
                content, item["attachments"]
            )
        if role == "tool":
            call_id = item.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise HTTPException(400, "tool messages require a tool_call_id")
            clean_call_id = call_id.strip()[:128]
            if clean_call_id not in known_calls:
                raise HTTPException(
                    400, "tool message must answer an earlier assistant tool call"
                )
            if clean_call_id in answered_calls:
                raise HTTPException(400, "tool message duplicates a tool_call_id")
            answered_calls.add(clean_call_id)
            turns.append(
                agent_transcript.Turn(
                    role="tool", content=content, tool_call_id=clean_call_id
                )
            )
            continue
        if role == "assistant":
            raw_calls = item.get("tool_calls")
            calls = agent_history.normalize_tool_calls(raw_calls) if raw_calls else []
            for call in calls:
                known_calls.add(str(call["id"]))
            turns.append(
                agent_transcript.Turn(
                    role="assistant", content=content, tool_calls=tuple(calls)
                )
            )
            continue
        turns.append(agent_transcript.Turn(role=role, content=content))

    policy_params = conversation.get("params")
    policy_params = policy_params if isinstance(policy_params, dict) else {}

    # Top-level fields are what the ChatPage sends; fall back to the stored
    # conversation so a reconnecting or narrow client does not silently lose the
    # bindings the user configured. The allow-list is resolved separately below.
    context_body = dict(body)
    # Accept camelCase aliases sent by the unified frontend client for context
    # injection only (never for tool policy, which stays store-authoritative).
    if not context_body.get("knowledge_base_ids") and isinstance(
        body.get("knowledgeBaseIds"), list
    ):
        context_body["knowledge_base_ids"] = body["knowledgeBaseIds"]
    if not context_body.get("memory_scope") and isinstance(
        body.get("memoryScope"), str
    ):
        context_body["memory_scope"] = body["memoryScope"]
    if not context_body.get("skill_id") and isinstance(body.get("skillId"), str):
        context_body["skill_id"] = body["skillId"]
    if not context_body.get("knowledge_base_ids"):
        stored_kb_ids = _conversation_knowledge_base_ids(conversation, policy_params)
        if stored_kb_ids:
            context_body["knowledge_base_ids"] = stored_kb_ids
    if "memory" not in context_body and "memory" in policy_params:
        context_body["memory"] = policy_params.get("memory") is True
    if not context_body.get("memory_scope") and isinstance(
        policy_params.get("memory_scope"), str
    ):
        context_body["memory_scope"] = policy_params["memory_scope"]
    if not context_body.get("skill_id") and policy_params.get("skill_id"):
        context_body["skill_id"] = policy_params["skill_id"]

    thinking = body.get("thinking", policy_params.get("thinking", "auto"))
    if thinking not in ("on", "off", "auto"):
        raise HTTPException(400, "thinking must be 'on', 'off' or 'auto'")
    params = _agent_sampling_params(body.get("params"), thinking)
    system_prompt = body.get("system_prompt")
    system_prompt = system_prompt if isinstance(system_prompt, str) else ""

    # **The project-mode injections run before the loop starts** (2026-12-06).
    #
    # A chat inside a project is the "Agent workbench" half of the product: it gets
    # the long-running loop, the plan, the sub-agent budget. But the loop assembles
    # its own request (`agent_turn.request_body`) and had no knowledge of the four
    # context sources the proxy path injects — knowledge retrieval, persistent
    # memory, the active skill, and the global system prompt. Running a project chat
    # through the loop without them would have silently answered **without the
    # knowledge base the user bound**, which reads as "the model got dumber" rather
    # than as a missing feature.
    #
    # The injectors are `api/chat.py`'s, reused rather than copied: they encode the
    # ordering (global → skill → memory → knowledge → conversation's own prompt) and
    # the "exactly one leading system message" rule that chat templates depend on.
    # A second implementation here is how the two paths would drift.
    #
    # They operate on OpenAI-shaped `payload["messages"]`, so the transcript is
    # converted in and the merged system message is lifted back out: the loop takes
    # `system_prompt` separately and re-attaches it per turn.
    system_prompt, active_skill, kb_headers = await _project_context(
        system_prompt, context_body, turns, conversation_id
    )
    context_meta = _knowledge_context_meta(kb_headers)
    # Multimodal blocks are attached **after** the text injectors have produced the
    # system prompt: memory/knowledge/skill injectors expect string user content.
    for index, payload_content in attachment_payloads.items():
        turns[index] = replace(turns[index], content=payload_content)
    policy = _resolved_tool_policy(conversation, active_skill, root=root)

    # Per-run override of the configured consent level. `normalize` inside
    # `start_run` raises on an unknown value rather than coercing it — a typo must
    # never silently grant a more permissive level than the user asked for.
    requested_level = body.get("permission_level")
    if requested_level is not None and not isinstance(requested_level, str):
        raise HTTPException(400, "permission_level must be a string")

    # 本次运行绑定的动态工具集。缺省 = 与此前完全相同的行为（仅内置工具）。
    # MCP 服务器 id 在这里只验形状；"注册表里真的有且已启用"由
    # `mcp_tools.mcp_tool_declarations` 在声明时过滤——勾了一个已删除的服务器
    # 不该让整次运行 400，只是那个服务器不出现。
    mcp_server_ids = body.get("mcp_server_ids")
    if mcp_server_ids is not None:
        if not isinstance(mcp_server_ids, list) or not all(
            isinstance(item, str) and item.strip() for item in mcp_server_ids
        ):
            raise HTTPException(400, "mcp_server_ids must be a list of non-empty strings")
        if len(mcp_server_ids) > 50:
            raise HTTPException(400, "mcp_server_ids must hold at most 50 entries")
    include_tool_packs = body.get("include_tool_packs", False)
    if include_tool_packs is None:
        include_tool_packs = False
    if not isinstance(include_tool_packs, bool):
        raise HTTPException(400, "include_tool_packs must be a boolean")

    try:
        run = agent_registry.start_run(
            conversation_id=conversation_id,
            instance_id=getattr(instance, "id", "") or "",
            instance=instance,
            model_binding=binding_model or None,
            model_key=binding_key or None,
            root=root,
            transcript=turns,
            params=params,
            system_prompt=system_prompt,
            permission_level=requested_level,
            # Request-level binding fields are validated above for API
            # compatibility, but the run's authority is the stored policy.
            mcp_server_ids=policy["mcp_server_ids"],
            include_tool_packs=policy["include_tool_packs"] or include_tool_packs,
            allowed_tools=policy["allowed_tools"],
            enabled_tools=policy["enabled_tools"],
            web_search_enabled=policy["web_search_enabled"],
            persist=True,
            context_meta=context_meta,
            **_start_run_extra_kwargs({"sub_agent_allowed": bool(root)}),
        )
    except tool_permissions.UnknownLevel as error:
        raise HTTPException(400, str(error)) from error
    except agent_registry.AgentBusyError as error:
        raise HTTPException(429, str(error)) from error
    except agent_registry.AgentLoopError as error:
        raise HTTPException(400, str(error)) from error

    return {"run_id": run.state.id, "status": run.state.status}


@router.get("/api/agent/notifications")
async def api_agent_notifications(
    after: int = 0,
    limit: int = 50,
    unread_only: bool = False,
    conversation_id: str | None = None,
):
    """Unread terminal notifications plus live pending approvals.

    Terminal notifications come from `chats.db` (the in-memory 32-run window is
    not the feed). Pending approvals are live-only and vanish as soon as the
    request is resolved, times out or its run is cancelled.
    """
    from core import agent_approvals, agent_registry, chat_store

    cursor_after = max(0, int(after or 0))
    bound = max(1, min(int(limit or 50), 200))
    conversation_filter = (
        conversation_id.strip()
        if isinstance(conversation_id, str) and conversation_id.strip()
        else None
    )
    notifications = await asyncio.to_thread(
        chat_store.list_agent_notifications,
        unread_only=bool(unread_only),
        conversation_id=conversation_filter,
        after=cursor_after,
        limit=bound,
    )
    unread = await asyncio.to_thread(chat_store.unread_agent_notification_count)
    cursor = await asyncio.to_thread(chat_store.latest_agent_notification_id)
    pending: list[dict] = []
    for request in agent_approvals.get_registry().pending_all():
        run = agent_registry.get_run(request.run_id)
        if run is None or run.finished():
            continue
        pending.append(
            {
                "kind": "approval_pending",
                "approval_id": request.id,
                "run_id": request.run_id,
                "conversation_id": run.state.conversation_id,
                "tool": request.tool,
                "summary": str(request.preview.get("summary") or request.tool),
                "created_at": request.created_at,
            }
        )
    return {
        "notifications": notifications,
        "pending_approvals": pending,
        "unread_count": int(unread) + len(pending),
        "cursor": cursor,
    }


@router.post("/api/agent/notifications/read")
async def api_read_agent_notifications(body: dict):
    """Mark selected terminal notifications read (ids or a whole conversation)."""
    from core import chat_store

    raw_ids = body.get("ids")
    conversation_id = body.get("conversation_id")
    ids: list[int] | None = None
    if raw_ids is not None:
        if not isinstance(raw_ids, list) or not all(
            isinstance(item, int) and not isinstance(item, bool) and item > 0
            for item in raw_ids
        ):
            raise HTTPException(400, "ids must be a list of positive integers")
        ids = list(raw_ids)
    if conversation_id is not None:
        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise HTTPException(400, "conversation_id must be a non-empty string")
        conversation_id = conversation_id.strip()
    if ids is None and not conversation_id:
        raise HTTPException(400, "ids or conversation_id is required")
    marked = await asyncio.to_thread(
        chat_store.mark_agent_notifications_read,
        ids=ids,
        conversation_id=conversation_id,
    )
    return {"marked": int(marked)}


def _resume_transcript(record: dict) -> list:
    """Rebuild the model transcript up to this run's persisted message boundary."""
    from core import agent_history, agent_transcript, chat_store

    boundary = record.get("last_message_id")
    if isinstance(boundary, bool) or not isinstance(boundary, int):
        raise HTTPException(409, "this run has no durable transcript to resume")
    try:
        detail = chat_store.get_conversation(record["conversation_id"])
    except KeyError as error:
        raise HTTPException(409, "the run's conversation no longer exists") from error
    messages = [
        message
        for message in detail.get("messages", [])
        if isinstance(message, dict)
        and isinstance(message.get("id"), int)
        and message["id"] <= boundary
    ]
    if not messages:
        raise HTTPException(409, "this run has no durable transcript to resume")
    turns: list = []
    known_calls: set[str] = set()
    answered_calls: set[str] = set()
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        content = content if isinstance(content, str) else ""
        if role == "assistant":
            stats = message.get("stats")
            stats = stats if isinstance(stats, dict) else {}
            if stats.get("tool_calls_truncated"):
                raise HTTPException(
                    409, "the saved transcript is incomplete because its tool calls were truncated"
                )
            calls = (
                agent_history.normalize_tool_calls(stats.get("tool_calls"))
                if stats.get("tool_calls")
                else []
            )
            for call in calls:
                known_calls.add(str(call["id"]))
            turns.append(
                agent_transcript.Turn(
                    role="assistant", content=content, tool_calls=tuple(calls)
                )
            )
        elif role == "tool":
            call_id = message.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise HTTPException(
                    409, "the saved transcript has a tool result without a call id"
                )
            call_id = call_id.strip()
            if call_id not in known_calls or call_id in answered_calls:
                raise HTTPException(
                    409, "the saved transcript has an unpaired tool result"
                )
            answered_calls.add(call_id)
            turns.append(
                agent_transcript.Turn(
                    role="tool", content=content, tool_call_id=call_id
                )
            )
        elif role in ("user", "system"):
            payload_content: str | list[dict[str, Any]] = content
            if role == "user" and message.get("attachments"):
                payload_content = _user_payload_content(
                    content, message.get("attachments")
                )
            turns.append(agent_transcript.Turn(role=role, content=payload_content))
        else:
            raise HTTPException(
                409, "the saved transcript contains a message role that cannot be resumed"
            )
    if known_calls - answered_calls:
        raise HTTPException(
            409, "the saved transcript has unanswered tool calls and cannot be resumed"
        )
    return turns


def _running_instance_for_model(preferred_id: object, model_path: str):
    from core import process_manager

    manager = process_manager.get_process_manager()
    preferred = str(preferred_id) if isinstance(preferred_id, str) and preferred_id else ""
    if preferred:
        instance = manager.get_instance(preferred)
        if instance is not None and instance.status.value == "running":
            if not model_path or _same_model_path(
                model_path, getattr(instance, "model_path", "") or ""
            ):
                return instance
    if model_path:
        for instance in manager.list_instances():
            if instance.status.value == "running" and _same_model_path(
                model_path, getattr(instance, "model_path", "") or ""
            ):
                return instance
    return None


@router.post("/api/agent/runs/{run_id}/resume")
async def api_resume_agent_run(run_id: str, body: dict | None = None):
    """Resume a failed run as a new run with a fresh budget.

    The old run's row and transcript are never mutated. The new run reads the
    persisted messages only up to the old run's recorded message boundary and
    stores `restarted_from`. A run may be resumed at most once.
    """
    del body  # reserved for future per-resume overrides; today all context is durable
    from config import get_config
    from core import agent_registry, chat_store, tool_permissions

    live = agent_registry.get_run(run_id)
    if live is not None and not live.finished():
        raise HTTPException(409, "the run is still active; wait for it to finish or cancel it")
    record = await asyncio.to_thread(chat_store.get_agent_run, run_id)
    if record is None:
        raise HTTPException(404, "agent run not found")
    status = record.get("status")
    if status == "running":
        raise HTTPException(409, "the run is still marked active; it cannot be resumed")
    if status == "cancelled":
        raise HTTPException(
            409, "a cancelled run is not resumed; send a new message instead"
        )
    if status == "done":
        raise HTTPException(409, "the run already completed; there is nothing to resume")
    if status != "failed":
        raise HTTPException(409, "only failed runs can be resumed")
    if await asyncio.to_thread(chat_store.agent_run_has_successor, run_id):
        raise HTTPException(409, "this run was already resumed by another run")
    config = record.get("config")
    if not isinstance(config, dict):
        raise HTTPException(409, "this run has no saved configuration to resume")
    raw_root = config.get("root")
    if raw_root is not None and not isinstance(raw_root, str):
        raise HTTPException(409, "this run has an invalid saved folder")
    root = raw_root.strip() if isinstance(raw_root, str) else ""
    try:
        conversation = await asyncio.to_thread(
            chat_store.get_conversation, record["conversation_id"]
        )
    except KeyError as error:
        raise HTTPException(409, "the run's conversation no longer exists") from error
    except Exception:  # noqa: BLE001 - storage unavailable is a 503
        raise HTTPException(503, "the conversation store is unavailable") from None
    turns = await asyncio.to_thread(_resume_transcript, record)

    conversation_model = _clean_model_text(conversation.get("model"))
    conversation_key = _clean_model_text(conversation.get("model_key"))
    old_model = _clean_model_text(config.get("model_binding"))
    old_key = _clean_model_text(config.get("model_key"))
    model_path = conversation_model or old_model
    model_key = conversation_key or old_key
    preferred_instance = (
        conversation.get("instance_id") or config.get("instance_id")
    )
    instance = await asyncio.to_thread(
        _running_instance_for_model, preferred_instance, model_path
    )
    if instance is None:
        if not model_path:
            raise HTTPException(
                409,
                "no model is bound to this run; start the model first or bind one to the conversation",
            )
        resident_max = get_config().get("resident_max", 0)
        if (
            isinstance(resident_max, bool)
            or not isinstance(resident_max, int)
            or resident_max <= 0
        ):
            raise HTTPException(
                409,
                "on-demand model loading is off (resident_max is 0); start the model first",
            )

    params = config.get("params") if isinstance(config.get("params"), dict) else {}
    allowed = config.get("allowed_tools")
    policy = _resolved_tool_policy(conversation, None, root=root)
    try:
        run = agent_registry.start_run(
            conversation_id=record["conversation_id"],
            instance_id=getattr(instance, "id", "") or "",
            instance=instance,
            model_binding=model_path or None,
            model_key=model_key or None,
            root=root,
            transcript=turns,
            params=dict(params),
            system_prompt=config.get("system_prompt")
            if isinstance(config.get("system_prompt"), str)
            else "",
            permission_level=config.get("permission_level")
            if isinstance(config.get("permission_level"), str)
            else None,
            mcp_server_ids=policy["mcp_server_ids"],
            include_tool_packs=bool(config.get("include_tool_packs", False))
            or policy["include_tool_packs"],
            allowed_tools=list(allowed) if isinstance(allowed, list) else None,
            enabled_tools=policy["enabled_tools"],
            web_search_enabled=policy["web_search_enabled"],
            persist=True,
            restarted_from=run_id,
            **_start_run_extra_kwargs({"sub_agent_allowed": bool(root)}),
        )
    except tool_permissions.UnknownLevel as error:
        raise HTTPException(400, str(error)) from error
    except agent_registry.AgentBusyError as error:
        raise HTTPException(429, str(error)) from error
    except agent_registry.AgentLoopError as error:
        raise HTTPException(409, str(error)) from error
    return {
        "run_id": run.state.id,
        "status": run.state.status,
        "restarted_from": run_id,
    }


@router.get("/api/agent/runs")
async def api_list_agent_runs(conversation_id: str | None = None, active_only: bool = True):
    """Which runs exist, so a page can **re-attach after a reload**.

    Without this route `activeRunId` lived only in React state, so refreshing the page
    lost every trace of a live run: the loop kept executing, spending the model's time
    and the run's 900 s budget, while the UI showed nothing and offered no way to stop
    it. The P5 audit (2026-12-06) called this the single largest capability gap
    between the native loop and the pi integration it is meant to replace.

    Summaries only — `as_snapshot` carries up to 400 events per run, and shipping that
    to answer "is anything running?" would be megabytes for a five-line answer.

    `active_only` defaults to **true**: the retained-but-finished tail is diagnostic
    history, not something a page attaches to.
    """
    from core import agent_registry, chat_store

    runs = agent_registry.list_runs()
    if conversation_id:
        runs = [run for run in runs if run.state.conversation_id == conversation_id]
    if active_only:
        runs = [run for run in runs if not run.finished()]
        return {"runs": [run.state.summary() for run in runs]}

    summaries = [run.state.summary() for run in runs]
    live_ids = {item["id"] for item in summaries}
    persisted = await asyncio.to_thread(
        chat_store.list_agent_runs, conversation_id, 50
    )
    for record in persisted:
        if record["id"] in live_ids:
            continue
        summaries.append(
            {
                "id": record["id"],
                "conversation_id": record["conversation_id"],
                "status": record["status"],
                "error": record["error"],
                "turns": record["turns"],
                "tool_calls": record["tool_calls"],
                "started_at": record["started_at"],
                "restarted_from": record["restarted_from"],
                "model_binding": (record.get("config") or {}).get("model_binding"),
                "model_key": (record.get("config") or {}).get("model_key"),
                "last_seq": 0,
                "earliest_seq": 1,
                "trimmed_before": 0,
                "plan": record["plan"],
                "persisted": True,
            }
        )
    summaries.sort(key=lambda item: float(item.get("started_at") or 0), reverse=True)
    return {"runs": summaries[:50]}


@router.get("/api/agent/runs/{run_id}")
async def api_get_agent_run(run_id: str):
    """Current status plus every event so far. A polling fallback for the stream."""
    from core import agent_registry, chat_store

    run = agent_registry.get_run(run_id)
    if run is not None:
        return run.state.as_snapshot()
    record = await asyncio.to_thread(chat_store.get_agent_run, run_id)
    if record is None:
        raise HTTPException(404, "agent run not found")
    # The live event log died with the process. The durable identity, terminal
    # status and latest plan remain readable; there is no fake replay of events.
    return {
        "id": record["id"],
        "conversation_id": record["conversation_id"],
        "status": record["status"],
        "error": record["error"],
        "turns": record["turns"],
        "tool_calls": record["tool_calls"],
        "started_at": record["started_at"],
        "ended_at": record["ended_at"],
        "restarted_from": record["restarted_from"],
        "model_binding": (record.get("config") or {}).get("model_binding"),
        "model_key": (record.get("config") or {}).get("model_key"),
        "last_message_id": record.get("last_message_id"),
        "last_seq": 0,
        "earliest_seq": 1,
        "trimmed_before": 0,
        "plan": record["plan"],
        "events": [],
        "persisted": True,
    }


@router.get("/api/agent/runs/{run_id}/events")
async def api_agent_run_events(run_id: str, after: int = 0):
    """Replay from `after`, then follow the run until it ends.

    One code path for live streaming and reconnect: the reader keeps a cursor and only
    ever asks for events with a higher sequence number, so a second connection cannot
    cause duplicates or gaps.
    """
    from core import agent_registry, chat_store

    run = agent_registry.get_run(run_id)
    if run is None:
        record = await asyncio.to_thread(chat_store.get_agent_run, run_id)
        if record is None:
            raise HTTPException(404, "agent run not found")

        async def persisted_end():
            final = json.dumps({"type": "end", "status": record["status"]})
            yield f"data: {final}\n\n"

        return StreamingResponse(
            persisted_end(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    async def events():
        cursor = max(0, after)
        idle = 0.0
        heartbeat_idle = 0.0
        last_gap: tuple[int, int] | None = None
        while True:
            trimmed = run.state.trimmed_before
            if run.state.gap_after(cursor) and last_gap != (cursor, trimmed):
                # The cursor points into a window that was evicted. Say so
                # explicitly; returning only the surviving suffix would make a
                # missing approval look like it never existed.
                idle = 0.0
                heartbeat_idle = 0.0
                gap = {
                    "type": "gap",
                    "requested_after": cursor,
                    "earliest_seq": run.state.earliest_seq,
                    "trimmed_before": trimmed,
                    "last_seq": run.state.last_seq,
                }
                last_gap = (cursor, trimmed)
                yield f"data: {json.dumps(gap, ensure_ascii=False)}\n\n"
            pending = run.state.events_after(cursor)
            if pending:
                idle = 0.0
                heartbeat_idle = 0.0
                for event in pending:
                    cursor = event.seq
                    payload = json.dumps(event.to_dict(), ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            else:
                await asyncio.sleep(POLL_SECONDS)
                idle += POLL_SECONDS
                heartbeat_idle += POLL_SECONDS
            if run.finished() and not run.state.events_after(cursor):
                # A terminal frame the client can act on without polling again.
                # Checked every POLL_SECONDS tick, never delayed by heartbeats.
                final = json.dumps({"type": "end", "status": run.state.status})
                yield f"data: {final}\n\n"
                return
            if heartbeat_idle >= KEEPALIVE_SECONDS:
                yield ": keep-alive\n\n"
                heartbeat_idle = 0.0
            if idle > IDLE_TIMEOUT_SECONDS:
                # Stop holding the connection open; the run keeps its own budget.
                return

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/agent/conversations/{conversation_id}/plan")
async def api_latest_agent_plan(conversation_id: str):
    """The latest durable plan for one conversation, with the run that owns it."""
    import main
    from core import chat_store

    try:
        await asyncio.to_thread(main.chat_store.get_conversation, conversation_id)
    except KeyError:
        raise HTTPException(404, "conversation not found") from None
    except Exception:  # noqa: BLE001 - storage unavailable is a 503
        raise HTTPException(503, "the conversation store is unavailable") from None
    plan = await asyncio.to_thread(chat_store.latest_agent_plan, conversation_id)
    return {"plan": plan}


@router.get("/api/agent/runs/{run_id}/approvals")
async def api_list_agent_approvals(run_id: str):
    """Authoritative REST list of still-pending approvals for one run.

    Complements the SSE stream: a client that reconnects after `last_seq` (or
    reloads the page) can render every parked approval without missing the event
    that fired before it subscribed.
    """
    from core import agent_approvals

    _run_or_404(run_id)
    registry = agent_approvals.get_registry()
    return {
        "approvals": [
            request.to_dict() for request in registry.pending_for_run(run_id)
        ]
    }


@router.post("/api/agent/runs/{run_id}/approve")
async def api_approve_agent_call(run_id: str, body: dict):
    """Resolve one pending approval: `allow_once`, `allow_session` or `deny`."""
    from core import agent_approvals

    _run_or_404(run_id)

    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    approval_id = body.get("approval_id")
    decision = body.get("decision")
    if not isinstance(approval_id, str) or not approval_id:
        raise HTTPException(400, "approval_id is required")
    if decision not in ("allow_once", "allow_session", "deny"):
        raise HTTPException(400, "decision must be allow_once, allow_session or deny")

    registry = agent_approvals.get_registry()
    pending = {request.id for request in registry.pending_for_run(run_id)}
    if approval_id not in pending:
        # Unknown, already answered, or belonging to a different run. 409 rather than
        # 404 because the id may be valid but settled — the UI shows "already handled".
        raise HTTPException(409, "that approval is not pending for this run")

    info = registry.resolve_with_info(approval_id, decision)
    if info is None:
        raise HTTPException(409, "that approval was already resolved")
    return {
        "resolved": True,
        "decision": decision,
        "applied_decision": info["applied_decision"],
        "scope_remembered": info["scope_remembered"],
    }


@router.post("/api/agent/runs/{run_id}/approve-batch")
async def api_approve_agent_call_batch(run_id: str, body: dict):
    """Resolve a batch of pending approvals independently in one round trip.

    Malformed request shape or an invalid decision anywhere is a 400 before any
    item is resolved (no half-applied malformed batches). Validly shaped items
    whose approval id is unknown / belongs to another run / is already settled are
    reported per item with `resolved: false` rather than aborting the batch.
    """
    from core import agent_approvals

    _run_or_404(run_id)

    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    decisions = body.get("decisions")
    if not isinstance(decisions, list) or not decisions:
        raise HTTPException(400, "decisions must be a non-empty list")
    for item in decisions:
        if not isinstance(item, dict):
            raise HTTPException(400, "each decision item must be an object")
        if not isinstance(item.get("approval_id"), str) or not item.get("approval_id"):
            raise HTTPException(400, "approval_id is required for each decision item")
        if item.get("decision") not in ("allow_once", "allow_session", "deny"):
            raise HTTPException(
                400, "decision must be allow_once, allow_session or deny"
            )

    registry = agent_approvals.get_registry()
    results: list[dict] = []
    for item in decisions:
        approval_id = item["approval_id"]
        pending = {request.id for request in registry.pending_for_run(run_id)}
        if approval_id not in pending:
            results.append({
                "approval_id": approval_id,
                "resolved": False,
                "error": "that approval is not pending for this run",
            })
            continue
        info = registry.resolve_with_info(approval_id, item["decision"])
        if info is None:
            results.append({
                "approval_id": approval_id,
                "resolved": False,
                "error": "that approval was already resolved",
            })
        else:
            results.append({
                "approval_id": approval_id,
                "resolved": True,
                "applied_decision": info["applied_decision"],
                "scope_remembered": info["scope_remembered"],
            })
    return {"results": results}


@router.post("/api/agent/runs/{run_id}/cancel")
async def api_cancel_agent_run(run_id: str):
    """Stop a run, releasing any approval it is parked on."""
    run = _run_or_404(run_id)
    run.cancel()
    return {"cancelled": True}


@router.get("/api/agent/tools")
async def api_agent_tools():
    """The tool catalogue the workbench UI renders.

    Returned from the same declaration table the model is offered, so the UI cannot
    list a capability the loop does not have (or omit one it does).

    **`requires_approval` is asked of the authority, not recomputed here.** The
    earlier version derived it as `name in (WRITE_TOOLS | COMMAND_TOOLS)`, which
    silently disagreed with the dial for `plan_write`: that tool is not a write, so
    the catalogue said "no approval", while `tool_permissions.requires_approval`
    rightly stops it at `request` (it is a `CONTRACT_TOOLS` member). A catalogue
    that contradicts the gate it describes is the exact failure the docstring above
    promises cannot happen. The dial is evaluated at `request` because that is the
    strictest level — a consumer asking "could this ever need consent?" gets the
    answer for the level where consent is most likely.
    """
    from core import agent_declarations, agent_tools, tool_permissions

    declarations = agent_declarations.tool_declarations()
    catalogue = []
    for entry in declarations:
        name = entry["function"]["name"]
        risk = agent_tools.RISK_LEVELS.get(name, "normal")
        is_write = name in (agent_tools.WRITE_TOOLS | agent_tools.COMMAND_TOOLS)
        catalogue.append(
            {
                "name": name,
                "description": entry["function"]["description"],
                "parameters": entry["function"]["parameters"],
                "risk": risk,
                "requires_approval": tool_permissions.requires_approval(
                    "request", tool=name, risk=risk, is_write=is_write
                ),
            }
        )
    return {"tools": catalogue}
