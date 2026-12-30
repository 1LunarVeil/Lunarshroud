"""Step-by-step advance of one agent run.

This is the state machine with no threading and no I/O of its own: it asks
`agent_turn` for a model reply, hands any tool calls to `agent_batch`, and decides
when to stop.

Budgets exist because a model can loop. Turn count is the primary guard; the wall
clock catches a slow model; the tool budget (inside `agent_batch`) catches a loop
that only calls tools. Every limit produces a reported failure, never a hang.
"""
from __future__ import annotations

import logging
from typing import Any

from core import (
    agent_approvals,
    agent_batch,
    agent_history,
    agent_state,
    agent_turn,
    chat_collect,
)
from core.agent_transcript import assistant_turn

LOGGER = logging.getLogger("lunarshroud.agent")

MAX_TURNS = 24
MAX_SECONDS = 900
INTERNAL_ERROR = "internal error: {0}"


class AgentLoopError(Exception):
    """A run could not start for a reason the user must see."""


class RunProgress:
    """Advances a run one step at a time."""

    def __init__(self, state: agent_state.RunState, client: Any | None = None) -> None:
        self.state = state
        # Injectable for tests: budgets and cancellation are what matters, and a
        # real llama-server is not needed to prove them.
        self.client = client

    def allowed(self) -> bool:
        """Whether another turn is allowed, reporting a wall-clock overrun."""
        if self.state.cancel.tripped():
            return False
        if self.state.remaining_seconds() <= 0:
            self.fail(
                "the run exceeded " + str(self.state.wall_clock_limit) + " seconds"
            )
            return False
        return True

    def _merge_context_stats(
        self, stats: dict[str, Any], reply: dict[str, Any], *, final: bool
    ) -> None:
        """Attach run-level RAG citations/notes, dropped-turn count and native speed.

        Citations/notes go on the answer row (`final=True`) so intermediate
        tool-calling rows do not repeat the same citation block.

        ``llama-server`` reports prompt/decode speed in a top-level ``timings``
        chunk next to ``usage``. They are flattened into the stats here as well
        as in ``assistant_turn_stats``, because the cancelled/partial path
        starts from a fresh stats dict and would otherwise lose anything the
        usage blob had picked up.
        """
        meta = self.state.context_meta if isinstance(self.state.context_meta, dict) else {}
        if final:
            if meta.get("sources"):
                stats["sources"] = list(meta["sources"])
            if meta.get("knowledge_notes"):
                stats["knowledge_notes"] = list(meta["knowledge_notes"])
        dropped = reply.get("dropped_turns")
        if isinstance(dropped, (int, float)) and dropped > 0:
            stats["dropped_turns"] = int(dropped)
        timings = chat_collect.timing_stats(reply.get("timings"))
        if timings:
            stats.update(timings)
        usage = reply.get("usage")
        if isinstance(usage, dict):
            for key in chat_collect.TIMING_KEYS:
                value = usage.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if value == value and value not in (float("inf"), float("-inf")):
                    stats[key] = value

    def take_turn(self) -> bool:
        """One model turn plus its tool batch. False means the run is over."""
        self.state.turns = self.state.turns + 1
        turn_limit = self.state.turn_limit or MAX_TURNS
        if self.state.turns > turn_limit:
            self.fail("the run exceeded " + str(turn_limit) + " turns")
            return False

        self.state.emit("turn_started", turn=self.state.turns)

        # Publish text as it arrives, so a consumer of this event stream renders
        # the same thing the browser's SSE parser does. Without it the loop could
        # only offer "one complete message per turn", and moving the chat page onto
        # this loop would have traded streaming for a stall-then-dump.
        #
        # The callback runs on this worker thread, and `emit` takes the state lock,
        # so an event cannot be published after a terminal one from another thread.
        def on_delta(kind: str, text: str) -> None:
            self.state.emit("assistant_delta", kind=kind, text=text)

        # A retry the user cannot see is indistinguishable from a hang, so each one
        # is an event. Only the real transport retries: with the test seam (`client=`)
        # `request_reply` returns directly and this wrapper never loops.
        def on_retry(attempt: int, delay: float, error: BaseException) -> None:
            self.state.emit(
                "turn_retry",
                attempt=attempt,
                delay_seconds=delay,
                reason=str(error)[:300],
            )

        # One handle per model turn, shared with `chat_collect.collect_reply` via
        # a ContextVar (no extra kwargs on `agent_turn.request_reply`). `cancel()`
        # from the HTTP thread aborts this handle's asyncio task in place.
        has_root = bool(str(self.state.root or "").strip())
        stream_handle = chat_collect.StreamCancelHandle()
        self.state.set_stream_handle(stream_handle)
        handle_token = chat_collect.ACTIVE_STREAM_HANDLE.set(stream_handle)
        try:
            reply = agent_turn.request_reply_with_retry(
                self.state.instance_id,
                self.state.transcript,
                self.state.params,
                self.state.system_prompt,
                client=self.client,
                instance=self.state.instance,
                # 本次运行绑定的动态工具集。run 开局定死（agent_state 的注释），
                # 中途改设置不会把用户开局没看到的服务器注入声明表。
                mcp_server_ids=self.state.mcp_server_ids,
                include_packs=self.state.include_tool_packs,
                enabled_tool_packs=getattr(self.state, "enabled_tool_packs", None),
                allowed_tools=self.state.allowed_tools,
                enabled_tools=self.state.enabled_tools,
                web_search_enabled=self.state.web_search_enabled,
                sub_agent_allowed=has_root and bool(self.state.sub_agent_allowed),
                has_root=has_root,
                # `client` (the test seam) returns a whole reply and never streams,
                # so the callback simply never fires there.
                on_delta=on_delta,
                on_retry=on_retry,
            )
        except agent_turn.TurnError as error:
            if self.state.cancel.tripped():
                return False
            self.fail(str(error))
            return False
        finally:
            chat_collect.ACTIVE_STREAM_HANDLE.reset(handle_token)
            self.state.clear_stream_handle(stream_handle)

        if self.state.cancel.tripped() or reply.get("cancelled"):
            # Partial assistant text must survive Stop: persist what arrived with
            # `stats.stopped`, and do NOT record unexecuted `tool_calls` without
            # matching `role:'tool'` rows (contract §4).
            partial_content = str(reply.get("content") or "")
            partial_reasoning = str(reply.get("reasoning") or "")
            if partial_content or partial_reasoning:
                partial_stats: dict[str, Any] = {"stopped": True, "partial": True}
                self._merge_context_stats(partial_stats, reply, final=True)
                try:
                    self.state.record(
                        assistant_turn(partial_content, partial_reasoning, []),
                        role="assistant",
                        content=partial_content,
                        reasoning=partial_reasoning,
                        stats=partial_stats,
                    )
                except agent_state.RunPersistError as error:
                    self.fail(str(error))
                    return False
                self.state.emit(
                    "assistant_message",
                    content=partial_content,
                    reasoning=partial_reasoning,
                    tool_calls=[],
                    stopped=True,
                )
            return False
        if self.state.remaining_seconds() <= 0:
            self.fail(
                "the run exceeded " + str(self.state.wall_clock_limit) + " seconds"
            )
            return False

        # Persist and execute the same call objects. The batch may fill in a
        # missing id, but it must use the id already written with the assistant
        # turn — otherwise every tool result would point at a call the history
        # never contained.
        reply["tool_calls"] = agent_history.normalize_tool_calls(
            reply["tool_calls"]
        )[: agent_batch.MAX_TOOL_CALLS]
        self.state.emit(
            "assistant_message",
            content=reply["content"],
            reasoning=reply["reasoning"],
            tool_calls=reply["tool_calls"],
        )
        # `record` writes both halves in one place: the transcript the model sees
        # next turn, and (when `state.persist`) the row the user sees in the
        # conversation. Splitting them is how a run becomes invisible after it ends.
        #
        # `stats` carries the turn's usage: `usage_stats.summarize` reads
        # `prompt_tokens` / `completion_tokens` / `total_tokens` /
        # `predicted_per_second` from `messages.stats_json`, so without this a run's
        # tokens never reached the usage page even though the same request counted
        # for chat.
        usage = reply.get("usage") if isinstance(reply.get("usage"), dict) else {}
        stats = agent_history.assistant_turn_stats(usage, reply["tool_calls"])
        self._merge_context_stats(stats, reply, final=not reply["tool_calls"])
        try:
            self.state.record(
                assistant_turn(reply["content"], reply["reasoning"], reply["tool_calls"]),
                role="assistant",
                content=reply["content"] or "",
                reasoning=reply["reasoning"] or "",
                stats=stats,
            )
        except agent_state.RunPersistError as error:
            self.fail(str(error))
            return False

        if not reply["tool_calls"]:
            return False
        return self.tools(reply["tool_calls"])

    def tools(self, calls: list[dict[str, Any]]) -> bool:
        """Run one batch, translating a limit into a reported failure."""
        try:
            agent_batch.run_batch(self.state, calls, client=self.client)
            return True
        except agent_batch.ToolBudgetExceeded:
            limit = self.state.tool_call_limit or agent_batch.MAX_TOOL_CALLS
            self.fail("the run exceeded " + str(limit) + " tool calls")
            return False
        except agent_batch.ToolRepetitionDetected:
            self.fail(
                "the model repeated the same tool call more than "
                + str(agent_batch.MAX_IDENTICAL_CALLS)
                + " times"
            )
            return False
        except agent_batch.ToolFailureStreak as error:
            self.fail(
                str(error) or "too many consecutive tool failures"
            )
            return False
        except agent_batch.ToolRunCancelled:
            return False
        except agent_batch.ToolDeadlineExceeded:
            self.fail(
                "the run exceeded " + str(self.state.wall_clock_limit) + " seconds"
            )
            return False
        except agent_state.RunPersistError as error:
            self.fail(str(error))
            return False

    def fail(self, message: str) -> None:
        if self.state.finish("failed", message):
            self.state.emit("error", message=message)

    def settle(self) -> None:
        """Publish exactly one terminal event.

        `finish` is idempotent, so a run that already failed does not also report
        `done` — that would show a completed run the user explicitly stopped.
        """
        if self.state.status != "running":
            return
        if self.state.cancel.tripped():
            if self.state.finish("cancelled"):
                self.state.emit("cancelled")
            return
        if self.state.finish("done"):
            self.state.emit("done")


class AgentRun:
    """One run plus the worker thread driving it.

    Thin on purpose: the stepping logic is `RunProgress`, the event schema is
    `agent_state`, and `agent_registry` starts the thread. This class binds them so
    the HTTP layer has a single handle.
    """

    def __init__(self, state, client=None) -> None:
        self.state = state
        self.progress = RunProgress(state, client)

    def cancel(self) -> None:
        """Stop the run: trip the flag, close the live upstream stream, release approvals."""
        self.state.cancel.trip()
        self.state.cancel_stream()
        agent_approvals.get_registry().cancel_run(self.state.id)

    def finished(self) -> bool:
        return self.state.status in agent_state.TERMINAL_STATUSES

    def execute(self) -> None:
        """Drive to completion. Called on a worker thread.

        The `finally` publishes the terminal event and releases pending approvals, so
        an exception cannot leave the run looking alive while its thread is gone.
        """
        held_instance: str | None = None
        try:
            if self.state.instance is None and self.state.model_binding:
                from core import model_residency, process_manager

                self.state.emit("model_loading", model=self.state.model_binding)
                handle = model_residency.acquire(self.state.model_binding)
                instance = process_manager.get_process_manager().get_instance(
                    handle.instance_id
                )
                if instance is None:
                    from core.model_residency import ResidencyError

                    raise ResidencyError(
                        "the bound model instance disappeared while it was loading"
                    )
                model_residency.begin_use(handle.instance_id)
                held_instance = handle.instance_id
                with self.state.lock:
                    self.state.instance = instance
                    self.state.instance_id = handle.instance_id
                self.state.emit(
                    "model_loaded",
                    instance_id=handle.instance_id,
                    model=getattr(instance, "model_path", "") or handle.model_path,
                )
            elif self.state.instance is not None:
                from core import model_residency

                instance_id = (
                    getattr(self.state.instance, "id", None) or self.state.instance_id
                )
                if isinstance(instance_id, str) and instance_id:
                    model_residency.begin_use(instance_id)
                    held_instance = instance_id
            if not self.state.cancel.tripped():
                while self.progress.allowed():
                    if not self.progress.take_turn():
                        break
        except Exception as error:  # noqa: BLE001 - reported, never swallowed
            from core.model_residency import ResidencyError

            if isinstance(error, (ResidencyError, agent_state.RunPersistError)):
                self.progress.fail(str(error))
            else:
                self.progress.fail(INTERNAL_ERROR.format(error))
        finally:
            if held_instance is not None:
                try:
                    from core import model_residency

                    model_residency.end_use(held_instance)
                except Exception:  # noqa: BLE001 - never leak a hold
                    LOGGER.debug("failed to release model residency hold", exc_info=True)
            self.progress.settle()
            agent_approvals.get_registry().cancel_run(self.state.id)
