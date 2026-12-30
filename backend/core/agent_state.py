"""Run state and the event schema for the agent workbench.

Two deliberate choices:

**Events are appended through one method.** `RunState.emit` assigns sequence numbers
under a lock, so the stream the UI renders and the stream a test asserts on are the
same objects — there is no second rendering path that could disagree.

**The terminal status moves once.** `finish()` is idempotent; without that, a
cancelled run can also report `done` from its `finally`, and the UI shows a completed
run the user explicitly stopped.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from core.agent_cancel import CancelFlag
from core.agent_transcript import Turn, extend

LOGGER = logging.getLogger("lunarshroud.agent")


class RunPersistError(RuntimeError):
    """A transcript row could not be persisted; continuing would tear DB/memory."""

# Every event type the UI renders. Adding one requires updating the workbench view
# too; `tests/test_agent_loop.py` asserts this set matches what the loop emits.
EVENT_TYPES = frozenset({
    "turn_started",
    # Incremental text, emitted while a turn is being generated.
    #
    # Why this exists: without it the loop only published one complete
    # `assistant_message` per turn. Any consumer that replaced the browser's SSE
    # parser with this event stream would show "nothing, then the whole answer" —
    # a visible regression, which is why the frontend could not be moved onto this
    # loop before the deltas were available.
    #
    # `kind` is "content" or "reasoning"; tool-call fragments are deliberately not
    # published (a partial `arguments` string renders as broken JSON, and nothing
    # can act on a half-reassembled call).
    "assistant_delta",
    "assistant_message",
    # A plan the model wants the user to approve before it executes.
    #
    # Its own event rather than a tool result the page has to parse: the plan is the
    # artifact a human reads, and burying it in a transcript row is how "I approved
    # a plan" and "the agent did seven things" drift apart.
    "plan_proposed",
    # Progress on the same plan: the model reported completed steps without
    # replacing the goal/steps. The UI upserts the same plan card by run id.
    "plan_updated",
    # A transient failure is being retried. Emitted so the wait is visible: a silent
    # retry is indistinguishable from a hang, and the loop can sit here for seconds.
    "turn_retry",
    # Explicit model binding: the worker is asking residency to load/reuse the
    # bound model, then reporting which instance it may talk to.
    "model_loading",
    "model_loaded",
    "tool_call",
    "approval_requested",
    "tool_started",
    "tool_result",
    "tool_denied",
    "error",
    "done",
    "cancelled",
})

TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled"})

# Event log budget per run.
#
# The UI polls and reconnects through this list, so it cannot be dropped early —
# but it must not be unbounded either. A 24-turn run with 60 tool calls, each
# carrying a 64 KB command output in its `tool_result` event, is ~4 MB of Python
# objects held for the life of the process; several abandoned runs add up. 400
# events is far above the worst legitimate run (24 turns × (1 + 1 + a few tool
# events) ≈ 150) and the oldest entries only matter to a client that has been
# disconnected for a very long time.
MAX_RUN_EVENTS = 400

#: Upper bound for the in-flight assistant text exposed in a re-attach snapshot.
#: The final persisted assistant row is capped at `chat_store.MAX_CONTENT_CHARS`;
#: this only needs to bridge a page refresh until that row arrives.
MAX_PARTIAL_CHARS = 200_000

#: Control events a reconnecting client must never lose while the run is alive.
#: They are pinned against eviction until a terminal status is recorded.
PINNED_RUNNING_EVENTS = frozenset({
    "plan_proposed",
    "plan_updated",
    "approval_requested",
})


@dataclass
class RunEvent:
    """One item in the run's event stream."""

    type: str
    data: dict[str, Any]
    seq: int = 0
    at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        payload = {"seq": self.seq, "at": self.at, "type": self.type}
        payload.update(self.data)
        return payload


@dataclass
class RunState:
    """Mutable state of one run. Event access goes through `emit`."""

    id: str
    conversation_id: str
    root: str
    params: dict[str, Any]
    instance_id: str
    instance: Any = None
    transcript: list[Turn] = field(default_factory=list)
    system_prompt: str = ""
    status: str = "running"
    error: str | None = None
    turns: int = 0
    tool_calls: int = 0
    #: Consent level for tool calls; see `core/tool_permissions.py`.
    #:
    #: Stored on the run rather than read from config per call, so a run keeps the
    #: level it was started with. Gating a call the agent already planned because
    #: the user lowered the level mid-run would be surprising in the harmless
    #: direction, but raising it mid-run and re-gating is only ever a request for
    #: more consent — that is what this field makes possible.
    permission_level: str = "request"
    #: MCP servers bound to this run (registry ids), whether tool-directory packs
    #: are merged into the declaration table, and the pack ids/wire names allowed
    #: for this run (`None` = all enabled packs when `include_tool_packs` is on;
    #: [] = none). Stored on the run for the same reason `permission_level` is: a
    #: run keeps the tool set it started with, and a settings change mid-run
    #: cannot inject a server/pack the user never saw at start. Absent/empty means
    #: exactly the pre-MCP behaviour (builtins only).
    mcp_server_ids: list[str] = field(default_factory=list)
    include_tool_packs: bool = False
    enabled_tool_packs: list[str] | None = None
    #: Server-resolved tool policy for this run. `allowed_tools` is the active
    #: skill's allow-list (`None` = unrestricted, `[]` = no tools); `enabled_tools`
    #: is the conversation's selection with the same two-state meaning.
    allowed_tools: list[str] | None = None
    enabled_tools: list[str] | None = None
    web_search_enabled: bool = False
    #: Whether assistant/tool turns are written to `chats.db` as they happen.
    #:
    #: **Off by default, and that default is load-bearing.** The run loop is also
    #: driven by unit tests and e2e scripts with an injected stub client and a
    #: throwaway conversation id; persisting from there would either fail on a
    #: missing row or, worse, append rows to a real user's conversation. Callers
    #: that own a real conversation (`api/agent.py` after validating it exists)
    #: opt in explicitly.
    #:
    #: Why this matters at all: before this field the loop's whole transcript lived
    #: in memory and was thrown away when the run ended, so "Agent ran, user came
    #: back later" showed nothing — the history existed only in the event log, which
    #: is trimmed at 400 entries and dies with the process.
    persist: bool = False
    #: The plan this run is executing, once the model has proposed one.
    #:
    #: Held on the run rather than only in the transcript because it is a **contract**:
    #: the user approved these steps, and a resumed or reconnecting client must be able
    #: to say how many of them actually ran. `None` means no plan was proposed, which
    #: is the normal case for a short task.
    plan_goal: str = ""
    plan_steps: list[str] = field(default_factory=list)
    plan_step_status: list[str] = field(default_factory=list)
    plan_updated_at: float | None = None
    #: The run that spawned this one, or None for a user-initiated run. Sub-agents
    #: are serial and in-memory: the child is never registered as a second
    #: conversation transcript and only its final answer is returned to the parent.
    parent_run_id: str | None = None
    #: Whether this run may call the sub-agent tool. False for sub-runs and rootless runs.
    sub_agent_allowed: bool = True
    #: Pre-run context metadata (knowledge citations / skipped-base notes) merged
    #: into assistant message `stats` so unified runs keep §2.25 citations.
    context_meta: dict[str, Any] = field(default_factory=dict)
    started_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    #: Absolute wall-clock deadline. The registry sets this from `MAX_SECONDS`;
    #: tests may move it without waiting for 900 real seconds.
    deadline: float | None = None
    restarted_from: str | None = None
    #: Explicit model path this run must use through `model_residency.acquire`.
    #: Empty/None means an already-running `instance` was supplied by the caller.
    model_binding: str | None = None
    #: Opaque model identity stored alongside the path for display/provenance.
    model_key: str | None = None
    #: Highest persisted message id this run appended. Resume reads the durable
    #: transcript only up to this boundary, so later messages cannot leak in.
    last_message_id: int | None = None
    #: Optional per-run limits (sub-agents use a smaller own budget). None falls
    #: back to the loop's module constants.
    turn_limit: int | None = None
    tool_call_limit: int | None = None
    wall_clock_limit: int = 900
    #: Identical-call counts for the whole run, not one batch. The batch module
    #: owns the signature and updates this map; keeping it here is what makes a
    #: repeated call in turn two visible to the same guard.
    repeated_calls: dict[tuple[str, str], int] = field(default_factory=dict)
    #: Consecutive tool results with `ok=False` (arguments/preview/policy/exec
    #: errors; user denials do not count). Reset to 0 on any `ok=True` result;
    #: `agent_batch` trips `ToolFailureStreak` at its limit. In-memory only.
    consecutive_tool_errors: int = 0
    cancel: CancelFlag = field(default_factory=CancelFlag)
    events: list[RunEvent] = field(default_factory=list)
    seq: int = 0
    #: Text streamed in the **current, unfinished** assistant turn. A page that
    #: reconnects with `after=last_seq` has missed the earlier `assistant_delta`
    #: frames; without these fields the prefix stays invisible until the final
    #: `assistant_message` arrives (audit D9-4). Cleared when the turn's message is
    #: published and when a new turn starts, so a snapshot never duplicates a row
    #: the reloaded transcript already has.
    partial_content: str = ""
    partial_reasoning: str = ""
    #: Highest sequence number evicted from the retained window. A cursor behind
    #: this watermark missed at least one event; the SSE route sends an explicit
    #: `gap` frame instead of silently returning a suffix.
    trimmed_before: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: Storage failures recorded by `record`; exposed in summary/snapshot so a
    #: failed run never claims durable success while `chats.db` is missing rows.
    persist_errors: list[str] = field(default_factory=list)
    _stream_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _active_stream_handle: Any = field(default=None, repr=False)

    def set_stream_handle(self, handle: Any) -> None:
        """Register the current in-flight model stream handle (or None to clear)."""
        with self._stream_lock:
            self._active_stream_handle = handle
        if handle is not None and self.cancel.tripped():
            handle.cancel()

    def clear_stream_handle(self, handle: Any) -> None:
        """Clear the active stream handle only if it is still the given one."""
        with self._stream_lock:
            if self._active_stream_handle is handle:
                self._active_stream_handle = None

    def cancel_stream(self) -> None:
        """Abort the in-flight upstream HTTP stream immediately, if any."""
        with self._stream_lock:
            handle = self._active_stream_handle
        if handle is not None:
            handle.cancel()

    def emit(self, event_type: str, **data: Any) -> RunEvent:
        """Append an event and return it. Sequence numbers are assigned here.

        Why sequence numbers are not the list index: the log is trimmed from the
        front (see `MAX_RUN_EVENTS`), so `seq` must stay a monotonic cursor that a
        reconnecting client can send as `after=`. Deriving it from `len(events)`
        would make the cursor go **backwards** after a trim and silently replay
        the wrong window.
        """
        with self.lock:
            if event_type == "turn_started":
                self.partial_content = ""
                self.partial_reasoning = ""
            elif event_type == "assistant_delta":
                kind = str(data.get("kind") or "")
                text = str(data.get("text") or "")
                if kind == "reasoning":
                    self.partial_reasoning = (self.partial_reasoning + text)[
                        :MAX_PARTIAL_CHARS
                    ]
                elif kind == "content":
                    self.partial_content = (self.partial_content + text)[
                        :MAX_PARTIAL_CHARS
                    ]
            elif event_type == "assistant_message":
                self.partial_content = ""
                self.partial_reasoning = ""
            self.seq += 1
            event = RunEvent(type=event_type, data=data, seq=self.seq)
            self.events.append(event)
            overflow = len(self.events) - MAX_RUN_EVENTS
            # Deltas are the only high-volume event and are reproducible from
            # the final `assistant_message`; evict them first, then the oldest
            # ordinary control event. Plan and approval events stay pinned while
            # the run is alive, which is what a reconnecting client needs to
            # render an actionable card. The cursor never moves backwards:
            # `trimmed_before` records how far the dropped window reached.
            while overflow > 0:
                pinned = self.status not in TERMINAL_STATUSES
                candidate = next(
                    (
                        index
                        for index, item in enumerate(self.events)
                        if item.type == "assistant_delta"
                    ),
                    None,
                )
                if candidate is None:
                    candidate = next(
                        (
                            index
                            for index, item in enumerate(self.events)
                            if not (pinned and item.type in PINNED_RUNNING_EVENTS)
                        ),
                        None,
                    )
                if candidate is None:
                    break
                dropped = self.events.pop(candidate)
                self.trimmed_before = max(self.trimmed_before, dropped.seq)
                overflow -= 1
        return event

    def events_after(self, seq: int) -> list[RunEvent]:
        with self.lock:
            return [event for event in self.events if event.seq > seq]

    @property
    def last_seq(self) -> int:
        with self.lock:
            return self.seq

    @property
    def earliest_seq(self) -> int:
        with self.lock:
            if not self.events:
                return self.seq + 1
            return min(event.seq for event in self.events)

    def gap_after(self, cursor: int) -> bool:
        """Whether `cursor` is behind at least one evicted event."""
        with self.lock:
            return cursor < self.trimmed_before

    def remaining_seconds(self) -> float:
        """Seconds left in this run's wall-clock budget."""
        deadline = self.deadline
        if deadline is None:
            deadline = self.started_at + self.wall_clock_limit
        return deadline - time.time()

    def add_turns(self, *turns: Turn) -> None:
        """Record one or more transcript entries, producing a new list."""
        self.transcript = extend(self.transcript, *turns)

    def set_plan(
        self,
        *,
        goal: str,
        steps: list[str],
        completed_steps: list[int] | None = None,
    ) -> None:
        """Record the plan this run will be held to.

        Every step starts `pending`; `mark_step_done` advances them. Stored as three
        parallel lists rather than objects so the snapshot stays JSON-shaped without a
        second serialisation pass.
        """
        with self.lock:
            self.plan_goal = goal
            self.plan_steps = list(steps)
            self.plan_step_status = ["pending"] * len(steps)
            for number in completed_steps or []:
                if isinstance(number, int) and not isinstance(number, bool):
                    if 1 <= number <= len(steps):
                        self.plan_step_status[number - 1] = "done"
            self.plan_updated_at = time.time()
        self.persist_run_record()

    def mark_step_done(self, index: int) -> bool:
        """Flip one step to `done`. Returns False for an out-of-range index.

        Deliberately tolerant of a step being marked twice: the loop may retry a
        tool, and a plan that reported an error because "step 3 was already done"
        would halt a run that was working correctly.
        """
        with self.lock:
            if not (0 <= index < len(self.plan_step_status)):
                return False
            self.plan_step_status[index] = "done"
            self.plan_updated_at = time.time()
        self.persist_run_record()
        return True

    def plan_snapshot(self) -> dict[str, Any] | None:
        """The plan as the event stream and the UI see it, or None."""
        with self.lock:
            return self.plan_snapshot_locked()

    def plan_snapshot_locked(self) -> dict[str, Any] | None:
        """`plan_snapshot` for a caller that **already holds the lock**.

        `self.lock` is a plain `threading.Lock`, not an RLock, so calling
        `plan_snapshot()` from inside a `with self.lock` block deadlocks the worker
        thread. `summary()` needs the plan while holding the lock for the rest of the
        snapshot, hence this split rather than a second acquisition.
        """
        if not self.plan_steps:
            return None
        return {
            "goal": self.plan_goal,
            "steps": list(self.plan_steps),
            "status": list(self.plan_step_status),
            "done": sum(1 for item in self.plan_step_status if item == "done"),
            "total": len(self.plan_steps),
        }

    def record(
        self,
        *turns: Turn,
        role: str,
        content: str,
        reasoning: str = "",
        tool_call_id: str | None = None,
        stats: dict[str, Any] | None = None,
    ) -> None:
        """Append to the in-memory transcript **and**, when enabled, to `chats.db`.

        One call site for both halves so they cannot drift. When ``persist`` is
        on, the row is written to `chats.db` **before** it is added to the in-memory
        transcript: a turn the model sees but the user cannot (or the reverse) is
        the defect this method exists to prevent. `add_turns` stays for the paths
        that must not persist.

        A storage failure is never swallowed as "best effort": it is recorded in
        ``persist_errors``, logged, and raised as :class:`RunPersistError` so the
        run terminates ``failed`` with a readable storage error instead of running
        on with an in-memory-only history that diverges from the database.
        """
        if not self.persist:
            self.add_turns(*turns)
            return
        with self.lock:
            previous_errors = len(self.persist_errors)
            last_error = self.persist_errors[-1] if previous_errors else ""
        if previous_errors:
            raise RunPersistError(
                "conversation storage is unavailable after an earlier persistence "
                f"failure; refusing to diverge memory from database: {last_error}"
            )
        try:
            from core import chat_store

            row = chat_store.append_message(
                self.conversation_id,
                role,
                content,
                stats=stats,
                reasoning=reasoning,
                tool_call_id=tool_call_id,
            )
        except Exception as error:  # noqa: BLE001 - surfaced as RunPersistError
            message = (
                f"could not persist {role} message to conversation "
                f"{self.conversation_id}: {error}"
            )
            with self.lock:
                self.persist_errors.append(message)
            LOGGER.warning(
                "agent run %s could not persist a %s message to %s: %s",
                self.id,
                role,
                self.conversation_id,
                error,
            )
            raise RunPersistError(message) from error

        message_id = row.get("id") if isinstance(row, dict) else None
        self.add_turns(*turns)
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            with self.lock:
                self.last_message_id = message_id

    def persist_run_record(self) -> None:
        """Upsert this run's small durable record, when persistence is enabled.

        Best-effort like message recording: a storage failure is logged and
        never kills the loop. The plan and terminal status are still visible on
        the live object; they just will not survive a restart, and the log names
        that fact instead of pretending the write succeeded.
        """
        if not self.persist:
            return
        with self.lock:
            status = self.status
            error = self.error
            turns = self.turns
            tool_calls = self.tool_calls
            started_at = self.started_at
            ended_at = self.ended_at
            restarted_from = self.restarted_from
            model_binding = self.model_binding
            model_key = self.model_key
            last_message_id = self.last_message_id
            plan = self.plan_snapshot_locked()
            plan_updated_at = self.plan_updated_at
            plan_record = None
            if plan is not None:
                plan_record = {
                    "schema": 1,
                    "run_id": self.id,
                    "goal": plan["goal"],
                    "steps": list(plan["steps"]),
                    "status": list(plan["status"]),
                    "done": plan["done"],
                    "total": plan["total"],
                    "updated_at": plan_updated_at or time.time(),
                }
            config = {
                "root": self.root,
                "params": dict(self.params),
                "system_prompt": self.system_prompt,
                "permission_level": self.permission_level,
                "allowed_tools": (
                    list(self.allowed_tools) if self.allowed_tools is not None else None
                ),
                "enabled_tools": (
                    list(self.enabled_tools) if self.enabled_tools is not None else None
                ),
                "web_search_enabled": self.web_search_enabled,
                "mcp_server_ids": list(self.mcp_server_ids),
                "include_tool_packs": self.include_tool_packs,
                "enabled_tool_packs": (
                    list(self.enabled_tool_packs)
                    if self.enabled_tool_packs is not None
                    else None
                ),
                "model_binding": model_binding,
                "model_key": model_key,
                "instance_id": self.instance_id,
            }
        try:
            from core import chat_store

            chat_store.upsert_agent_run(
                run_id=self.id,
                conversation_id=self.conversation_id,
                status=status,
                error=error,
                turns=turns,
                tool_calls=tool_calls,
                started_at=started_at,
                ended_at=ended_at,
                restarted_from=restarted_from,
                plan=plan_record,
                plan_updated_at=plan_updated_at,
                last_message_id=last_message_id,
                config=config,
            )
        except Exception as error:  # noqa: BLE001 - storage must not kill the run
            LOGGER.warning(
                "agent run %s could not persist its durable record: %s",
                self.id,
                error,
            )

    def finish(self, status: str, error: str | None = None) -> bool:
        """Move to a terminal status exactly once.

        Returns True when this call performed the transition. The loop's `finally`
        and `cancel()` both call it; only the first one wins.
        """
        with self.lock:
            if self.status in TERMINAL_STATUSES:
                return False
            self.status = status
            if error is not None:
                self.error = error
            self.ended_at = time.time()
        self.persist_run_record()
        if self.persist and status in TERMINAL_STATUSES:
            try:
                from core import chat_store

                chat_store.record_agent_notification(
                    self.id, self.conversation_id, status, error
                )
            except Exception as notification_error:  # noqa: BLE001
                LOGGER.warning(
                    "agent run %s could not persist its terminal notification: %s",
                    self.id,
                    notification_error,
                )
        return True

    def _pending_approvals_snapshot(self) -> list[dict[str, Any]]:
        """Pending approval cards for this run, **computed outside** ``self.lock``.

        Calling the approval registry while holding ``self.lock`` risks lock-order
        inversion if registry paths ever acquire run state. Read the registry
        snapshot first, then take ``self.lock`` to assemble the rest of summary.
        """
        from core import agent_approvals

        try:
            requests = agent_approvals.get_registry().pending_for_run(self.id)
        except Exception:  # noqa: BLE001 - summary must never 500 on approvals
            return []
        items: list[dict[str, Any]] = []
        for request in requests:
            preview = request.preview if isinstance(request.preview, dict) else {}
            try:
                json.dumps(preview)
            except (TypeError, ValueError):
                preview = {}
            summary_text = preview.get("summary")
            risk = preview.get("risk")
            items.append(
                {
                    "approval_id": request.id,
                    "run_id": request.run_id,
                    "tool": request.tool,
                    "summary": (
                        summary_text
                        if isinstance(summary_text, str) and summary_text.strip()
                        else str(request.tool)
                    ),
                    "arguments": (
                        request.arguments if isinstance(request.arguments, dict) else {}
                    ),
                    "risk": risk if isinstance(risk, str) else None,
                    "preview": preview,
                    "created_at": request.created_at,
                }
            )
        return items

    def summary(self) -> dict[str, Any]:
        """Identity and progress, **without the event log**.

        What a "which runs are live?" listing needs. `as_snapshot` returns up to 400
        events per run, so listing a handful of runs with it would ship megabytes to
        answer a question whose answer is five lines each.
        """
        pending_list = self._pending_approvals_snapshot()
        with self.lock:
            return {
                "id": self.id,
                "conversation_id": self.conversation_id,
                "status": self.status,
                "error": self.error,
                "turns": self.turns,
                "tool_calls": self.tool_calls,
                "started_at": self.started_at,
                "restarted_from": self.restarted_from,
                "model_binding": self.model_binding,
                "model_key": self.model_key,
                "last_message_id": self.last_message_id,
                "last_seq": self.seq,
                "earliest_seq": self.earliest_seq_locked(),
                "trimmed_before": self.trimmed_before,
                "partial_content": self.partial_content,
                "partial_reasoning": self.partial_reasoning,
                "plan": self.plan_snapshot_locked(),
                "pending_approvals": pending_list,
                "persist_errors": list(self.persist_errors),
            }

    def as_snapshot(self) -> dict[str, Any]:
        """Current state plus the events so far, for a polling client."""
        pending_list = self._pending_approvals_snapshot()
        with self.lock:
            events = [event.to_dict() for event in self.events]
            return {
                "id": self.id,
                "conversation_id": self.conversation_id,
                "status": self.status,
                "error": self.error,
                "turns": self.turns,
                "tool_calls": self.tool_calls,
                "started_at": self.started_at,
                "ended_at": self.ended_at,
                "restarted_from": self.restarted_from,
                "model_binding": self.model_binding,
                "model_key": self.model_key,
                "last_message_id": self.last_message_id,
                "last_seq": self.seq,
                "earliest_seq": self.earliest_seq_locked(),
                "trimmed_before": self.trimmed_before,
                "partial_content": self.partial_content,
                "partial_reasoning": self.partial_reasoning,
                "plan": self.plan_snapshot_locked(),
                "events": events,
                "pending_approvals": pending_list,
                "persist_errors": list(self.persist_errors),
            }

    def earliest_seq_locked(self) -> int:
        """`earliest_seq` for a caller holding the state lock."""
        if not self.events:
            return self.seq + 1
        return min(event.seq for event in self.events)
