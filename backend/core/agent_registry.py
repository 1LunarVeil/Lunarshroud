"""Run registry and background execution for the agent workbench.

The HTTP layer starts a run, subscribes to its event stream and resolves approvals. A
worker thread means a model response or a parked approval cannot block the event loop
serving the rest of the app.

Event delivery is not here: the SSE endpoint polls `RunState.events_after`. One
cursor-based reader serves both live streaming and reconnect, so there is no second
delivery path that could drift from the first.
"""
from __future__ import annotations

import logging
import threading
import uuid
from typing import Any

from core import agent_approvals, agent_progress, agent_state, tool_permissions
from core.agent_transcript import Turn

LOGGER = logging.getLogger("lunarshroud.agent.registry")

AgentRun = agent_progress.AgentRun


class AgentBusyError(agent_progress.AgentLoopError):
    """The process-wide agent concurrency cap is already occupied."""


def _active_run_count_locked() -> int:
    return sum(1 for item in _RUNS.values() if not item.finished()) + _STARTING


def _reserve_run_slot(conversation_id: str) -> None:
    """Atomically enforce one run per conversation and the process-wide cap."""
    global _STARTING
    with _LOCK:
        for run in _RUNS.values():
            if run.state.conversation_id == conversation_id and not run.finished():
                raise agent_progress.AgentLoopError(
                    "this conversation already has a run in flight; stop it first"
                )
        if _active_run_count_locked() >= MAX_CONCURRENT_RUNS:
            raise AgentBusyError(
                f"{MAX_CONCURRENT_RUNS} agent runs are already active; "
                "wait for one to finish before starting another"
            )
        _STARTING += 1


def _release_run_slot() -> None:
    global _STARTING
    with _LOCK:
        _STARTING = max(0, _STARTING - 1)


def _configured_permission_level() -> str:
    """The level from config, or the strict default.

    A broken/unreadable config must not turn into a permissive run: any failure
    here yields `request`, which is the behaviour every earlier version had.

    **Two bugs lived here and both failed safe, which is why nothing caught them.**

    1. The import was `from core import config`. `config` is a *top-level* module
       (`backend/config.py`), so that raised `ImportError` on every call.
    2. The bare `except Exception` swallowed it and returned `DEFAULT_LEVEL`, so
       the function looked like it worked — it always answered `request` while
       `config.json` could say `full`. Every run was gated at `request` no matter
       what the user chose, and the Settings radio group silently did nothing.

    An `ImportError` is a programming error, not a runtime condition, so it is no
    longer caught: a config file that cannot be read is still handled, but a
    missing module must fail loudly rather than disable the feature.
    """
    import config  # top-level module, not `core.config`

    try:
        return tool_permissions.normalize(
            config.get_config().get("agent_tool_permission")
        )
    except tool_permissions.UnknownLevel:
        # A hand-edited file with a bad value: refuse, do not guess. The config
        # validator rejects this at save time, so reaching here means someone
        # edited the file directly.
        LOGGER.warning("ignoring an unknown agent_tool_permission value; using %s",
                       tool_permissions.DEFAULT_LEVEL)
        return tool_permissions.DEFAULT_LEVEL
    except (OSError, ValueError, KeyError, TypeError):
        return tool_permissions.DEFAULT_LEVEL


def _drive(run: AgentRun) -> None:
    """Worker body: advance to completion, then release anything still parked."""
    run.execute()
    registry = agent_approvals.get_registry()
    registry.cancel_run(run.state.id)


def start_run(
    *,
    conversation_id: str,
    instance_id: str = "",
    instance: Any | None = None,
    model_binding: str | None = None,
    model_key: str | None = None,
    root: str,
    transcript: list[Turn],
    params: dict[str, Any],
    system_prompt: str = "",
    client: Any | None = None,
    permission_level: str | None = None,
    mcp_server_ids: list[str] | None = None,
    include_tool_packs: bool = False,
    enabled_tool_packs: list[str] | None = None,
    allowed_tools: list[str] | None = None,
    enabled_tools: list[str] | None = None,
    web_search_enabled: bool = False,
    persist: bool = False,
    parent_run_id: str | None = None,
    restarted_from: str | None = None,
    sub_agent_allowed: bool | None = None,
    context_meta: dict[str, Any] | None = None,
) -> AgentRun:
    """Create a run and start it on a worker thread.

    ``permission_level`` is validated here rather than in the route, so every
    caller (the API, and any future internal trigger) passes through the same
    closed set. `None` means "use the configured level", never "be permissive".

    ``mcp_server_ids`` / ``include_tool_packs`` / ``enabled_tool_packs`` are the
    run's dynamic tool bindings; they default to "off", so existing callers keep
    exactly the pre-MCP declaration set. ``enabled_tool_packs`` (when not None)
    narrows packs to those ids/wire names, and is enforced again at dispatch.

    ``persist`` mirrors the run's transcript into `chats.db` as it goes. Default
    **off**: a caller that has not checked the conversation exists would otherwise
    write into whatever id it was handed, and the unit tests drive this loop with
    throwaway ids on purpose. The HTTP route opts in after validating the row.
    """
    # Rootless chat runs (`root == ""`) are legitimate: tool policy and declaration
    # layers offer only rootless tools there, and the batch dispatcher refuses
    # root-required tools without an authorized folder.
    root = root or ""

    # **One conversation, one run.** See `_running_for_conversation`: two loops on
    # the same conversation interleave their writes and neither can be stopped by the
    # single stop button. Refused rather than queued — the caller asked to start a
    # run, and silently serialising it behind an existing one would make the second
    # send appear to do nothing for up to fifteen minutes.
    # The same critical section also reserves one of the process-wide slots, so
    # two simultaneous route requests cannot both observe a free slot.
    _reserve_run_slot(conversation_id)

    try:
        level = tool_permissions.normalize(
            permission_level if permission_level else _configured_permission_level()
        )

        state = agent_state.RunState(
            id="run_" + uuid.uuid4().hex[:16],
            conversation_id=conversation_id,
            instance_id=instance_id,
            instance=instance,
            root=root,
            transcript=list(transcript),
            params=dict(params),
            system_prompt=system_prompt,
            permission_level=level,
            mcp_server_ids=[str(item) for item in (mcp_server_ids or [])],
            include_tool_packs=bool(include_tool_packs),
            enabled_tool_packs=(
                [str(item) for item in enabled_tool_packs]
                if enabled_tool_packs is not None
                else None
            ),
            allowed_tools=list(allowed_tools) if allowed_tools is not None else None,
            enabled_tools=list(enabled_tools) if enabled_tools is not None else None,
            web_search_enabled=bool(web_search_enabled),
            parent_run_id=parent_run_id,
            sub_agent_allowed=(
                (parent_run_id is None if sub_agent_allowed is None else bool(sub_agent_allowed))
                and bool(root)
            ),
            context_meta=dict(context_meta) if isinstance(context_meta, dict) else {},
            restarted_from=restarted_from,
            model_binding=model_binding,
            model_key=model_key,
            # Off unless the caller says the conversation is real. `api/agent.py`
            # sets it after confirming the row exists; tests and e2e scripts leave it
            # alone so they never write into a user's `chats.db`.
            persist=bool(persist),
        )
        state.deadline = state.started_at + agent_progress.MAX_SECONDS
        run = AgentRun(state, client=client)
        _remember(run)
        # The durable row exists from the first moment the run is visible, so a
        # backend crash leaves an inspectable `running` record instead of nothing.
        state.persist_run_record()
        worker = threading.Thread(target=_drive, args=(run,), name="agent-run", daemon=True)
        worker.start()
        return run
    finally:
        _release_run_slot()


_RUNS: dict[str, AgentRun] = {}
_LOCK = threading.Lock()
_STARTING = 0

# One local model instance should not be flooded with background conversations.
# Two slots are deliberate: enough for the notification acceptance case (one
# run in each of two conversations) while still bounding local resource use; a
# third start is refused readably instead of queued invisibly.
MAX_CONCURRENT_RUNS = 2

# Cap on retained runs.
#
# `forget_run` existed but no product path called it, so every run ever started
# stayed in memory with its transcript and event log (audit finding M6). The cap
# keeps the last few for a reconnect and prunes the oldest **terminal** runs first:
# an in-flight run is never evicted, because its worker still holds a reference and
# dropping the entry would make `/approve` and `/cancel` 404 for a run that is
# visibly still going.
MAX_RETAINED_RUNS = 32


def _running_for_conversation(conversation_id: str) -> AgentRun | None:
    """The live run for this conversation, if any.

    One conversation, one run. Without this guard, two sends while a run is in flight
    start two loops against the same conversation: both write turns to the same
    `chats.db` rows, both stream `assistant_delta` into the same page state, and
    neither can be stopped by the single stop button (which cancels one run id).
    The user sees interleaved text and a transcript that cannot be reconstructed.

    Found by the P5 capability audit (2026-12-06): the UI's send guard tests the
    **chat stream's** `streaming` flag, not `activeRunId`, so a second send during a
    project run really did reach `POST /api/agent/runs`.
    """
    with _LOCK:
        for run in _RUNS.values():
            if run.state.conversation_id == conversation_id and not run.finished():
                return run
    return None


def _remember(run: AgentRun) -> None:
    key = run.state.id
    with _LOCK:
        _RUNS[key] = run
        overflow = len(_RUNS) - MAX_RETAINED_RUNS
        if overflow <= 0:
            return
        # Insertion order is age order, oldest first.
        stale = [
            run_id for run_id, item in _RUNS.items() if item.finished() and run_id != key
        ]
        for run_id in stale[:overflow]:
            _RUNS.pop(run_id, None)


def get_run(run_id: str) -> AgentRun | None:
    with _LOCK:
        return _RUNS.get(run_id)


def list_runs() -> list[AgentRun]:
    with _LOCK:
        return list(_RUNS.values())


def forget_run(run_id: str) -> None:
    with _LOCK:
        _RUNS.pop(run_id, None)


def reset_runs() -> None:
    """Cancel and forget every run. Test seam."""
    with _LOCK:
        runs = list(_RUNS.values())
        _RUNS.clear()
    for run in runs:
        run.cancel()
