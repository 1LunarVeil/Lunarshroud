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
import json

from core import tool_permissions
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

router = APIRouter()

# How often the streaming endpoint checks for new events. Short enough that the UI
# feels live, long enough that an idle run costs almost nothing.
POLL_SECONDS = 0.1
# A run with no events for this long is treated as stalled by the stream reader, which
# then ends the response. The run itself keeps its own wall-clock budget; this only
# stops a hung HTTP connection from pinning a worker.
IDLE_TIMEOUT_SECONDS = 120


def _run_or_404(run_id: str):
    import main
    from core import agent_registry

    run = agent_registry.get_run(run_id)
    if run is None:
        raise HTTPException(404, "agent run not found")
    # `main` is imported so tests can patch it; keep the reference meaningful.
    del main
    return run


async def _with_project_context(
    system_prompt: str,
    body: dict,
    turns: list,
    conversation_id: str,
) -> str:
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

    await chat_api._inject_skill_context(payload, body, payload["messages"])
    await chat_api._inject_memory_context(payload, body)
    await chat_api._inject_knowledge_context(payload, body)
    chat_api._inject_global_system_prompt(payload)

    # Lift the merged system message back out. Injectors guarantee at most one
    # leading system turn, so the first element is it when anything was injected.
    head = payload["messages"][0] if payload["messages"] else None
    if isinstance(head, dict) and head.get("role") == "system":
        return str(head.get("content") or "")
    return system_prompt


@router.post("/api/agent/runs")
async def api_start_agent_run(body: dict):
    """Start a run and return its id immediately.

    Returns 202, not 200: the run has been *accepted*, and its result arrives on the
    event stream. A caller that waits for the body to complete would hold the request
    open for the whole agent loop.
    """
    import main
    from core import agent_registry, agent_transcript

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
        main.chat_store.get_conversation(conversation_id)
    except KeyError:
        raise HTTPException(404, "conversation not found") from None
    except Exception:  # noqa: BLE001 - storage unavailable is a 503, not a 500
        raise HTTPException(503, "the conversation store is unavailable") from None

    # **A run targets a running local llama-server instance.**
    #
    # 2026-12-07 product narrowing: the multi-engine channel is gone. An Agent run
    # could also point at a registered OpenAI-compatible engine (`EngineTarget`), but
    # that meant one streaming path serving two protocols, two failure vocabularies
    # and two sources of truth for the API key. The decision is to make llama.cpp
    # alone solid, so this is the **only** model source again: a running instance.
    if not isinstance(instance_id, str) or not instance_id:
        raise HTTPException(400, "instance_id is required")
    if not isinstance(root, str) or not root.strip():
        raise HTTPException(400, "an authorized folder is required")

    instance = main.get_process_manager().get_instance(instance_id)
    if instance is None:
        raise HTTPException(404, "instance not found")
    if instance.status.value != "running":
        raise HTTPException(409, "the instance is not running")

    raw_messages = body.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raise HTTPException(400, "messages must be a non-empty list")

    turns: list[agent_transcript.Turn] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            raise HTTPException(400, "each message must be an object")
        role = item.get("role")
        content = item.get("content")
        if role not in ("user", "assistant", "system"):
            raise HTTPException(400, "message role must be user, assistant or system")
        if not isinstance(content, str):
            raise HTTPException(400, "message content must be a string")
        turns.append(agent_transcript.Turn(role=role, content=content))

    params = body.get("params")
    params = params if isinstance(params, dict) else {}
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
    system_prompt = await _with_project_context(
        system_prompt, body, turns, conversation_id
    )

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
            instance_id=instance_id,
            instance=instance,
            root=root,
            transcript=turns,
            params=params,
            system_prompt=system_prompt,
            permission_level=requested_level,
            mcp_server_ids=mcp_server_ids,
            include_tool_packs=include_tool_packs,
            persist=True,
        )
    except tool_permissions.UnknownLevel as error:
        raise HTTPException(400, str(error)) from error
    except agent_registry.AgentLoopError as error:
        raise HTTPException(400, str(error)) from error

    return {"run_id": run.state.id, "status": run.state.status}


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
    from core import agent_registry

    runs = agent_registry.list_runs()
    if conversation_id:
        runs = [run for run in runs if run.state.conversation_id == conversation_id]
    if active_only:
        runs = [run for run in runs if not run.finished()]
    return {"runs": [run.state.summary() for run in runs]}


@router.get("/api/agent/runs/{run_id}")
async def api_get_agent_run(run_id: str):
    """Current status plus every event so far. A polling fallback for the stream."""
    return _run_or_404(run_id).state.as_snapshot()


@router.get("/api/agent/runs/{run_id}/events")
async def api_agent_run_events(run_id: str, after: int = 0):
    """Replay from `after`, then follow the run until it ends.

    One code path for live streaming and reconnect: the reader keeps a cursor and only
    ever asks for events with a higher sequence number, so a second connection cannot
    cause duplicates or gaps.
    """
    run = _run_or_404(run_id)

    async def events():
        cursor = max(0, after)
        idle = 0.0
        while True:
            pending = run.state.events_after(cursor)
            if pending:
                idle = 0.0
                for event in pending:
                    cursor = event.seq
                    payload = json.dumps(event.to_dict(), ensure_ascii=False)
                    yield f"data: {payload}\n\n"
            else:
                await asyncio.sleep(POLL_SECONDS)
                idle += POLL_SECONDS
            if run.finished() and not run.state.events_after(cursor):
                # A terminal frame the client can act on without polling again.
                final = json.dumps({"type": "end", "status": run.state.status})
                yield f"data: {final}\n\n"
                return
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


@router.post("/api/agent/runs/{run_id}/approve")
async def api_approve_agent_call(run_id: str, body: dict):
    """Resolve one pending approval: `allow_once`, `allow_session` or `deny`."""
    from core import agent_approvals

    _run_or_404(run_id)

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

    if not registry.resolve(approval_id, decision):
        raise HTTPException(409, "that approval was already resolved")
    return {"resolved": True, "decision": decision}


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
