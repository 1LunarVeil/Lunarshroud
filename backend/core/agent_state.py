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

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from core.agent_cancel import CancelFlag
from core.agent_transcript import Turn, extend

LOGGER = logging.getLogger("lunarshroud.agent")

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
    # A transient failure is being retried. Emitted so the wait is visible: a silent
    # retry is indistinguishable from a hang, and the loop can sit here for seconds.
    "turn_retry",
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
    #: MCP servers bound to this run (registry ids), and whether tool-directory
    #: packs are merged into the declaration table. Stored on the run for the same
    #: reason `permission_level` is: a run keeps the tool set it started with, and
    #: a settings change mid-run cannot inject a server the user never saw at
    #: start. Absent/empty means exactly the pre-MCP behaviour (builtins only).
    mcp_server_ids: list[str] = field(default_factory=list)
    include_tool_packs: bool = False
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
    #: The run that spawned this one, or None for a user-initiated run.
    #:
    #: **Reserved, not used.** Sub-agents were evaluated on 2026-12-06 and declined
    #: at this stage: the only model instance a run can talk to is the one bound to
    #: the conversation, so a sub-run would execute **serially** on the same server —
    #: no parallelism, no isolation — while adding a blocking wait inside a worker
    #: thread, a second transcript to merge, and a recursion surface. The 24-turn
    #: budget already covers "do several things"; a tree of runs adds cost without a
    #: capability the product lacks.
    #:
    #: The field and `sub_agent_allowed` exist anyway so the recursion constraint is
    #: expressible and testable *before* any caller could violate it.
    parent_run_id: str | None = None
    #: Whether this run may call the sub-agent tool. False for sub-runs by design.
    sub_agent_allowed: bool = True
    started_at: float = field(default_factory=time.time)
    cancel: CancelFlag = field(default_factory=CancelFlag)
    events: list[RunEvent] = field(default_factory=list)
    seq: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def emit(self, event_type: str, **data: Any) -> RunEvent:
        """Append an event and return it. Sequence numbers are assigned here.

        Why sequence numbers are not the list index: the log is trimmed from the
        front (see `MAX_RUN_EVENTS`), so `seq` must stay a monotonic cursor that a
        reconnecting client can send as `after=`. Deriving it from `len(events)`
        would make the cursor go **backwards** after a trim and silently replay
        the wrong window.
        """
        with self.lock:
            self.seq += 1
            event = RunEvent(type=event_type, data=data, seq=self.seq)
            self.events.append(event)
            overflow = len(self.events) - MAX_RUN_EVENTS
            if overflow > 0:
                del self.events[:overflow]
        return event

    def events_after(self, seq: int) -> list[RunEvent]:
        with self.lock:
            return [event for event in self.events if event.seq > seq]

    def add_turns(self, *turns: Turn) -> None:
        """Record one or more transcript entries, producing a new list."""
        self.transcript = extend(self.transcript, *turns)

    def set_plan(self, *, goal: str, steps: list[str]) -> None:
        """Record the plan this run will be held to.

        Every step starts `pending`; `mark_step_done` advances them. Stored as three
        parallel lists rather than objects so the snapshot stays JSON-shaped without a
        second serialisation pass.
        """
        with self.lock:
            self.plan_goal = goal
            self.plan_steps = list(steps)
            self.plan_step_status = ["pending"] * len(steps)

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
    ) -> None:
        """Append to the in-memory transcript **and**, when enabled, to `chats.db`.

        One call site for both halves so they cannot drift: a turn the model sees
        but the user cannot (or the reverse) is the defect this method exists to
        prevent. `add_turns` stays for the paths that must not persist.

        Persistence is best-effort in the sense that a storage failure is logged and
        does **not** fail the run — the model can still finish, and losing a row is
        better than turning a working reply into an error. It is *not* silent: the
        message goes to the logger with the run id, so "why is this conversation
        missing a turn" is answerable.
        """
        self.add_turns(*turns)
        if not self.persist:
            return
        try:
            from core import chat_store

            chat_store.append_message(
                self.conversation_id,
                role,
                content,
                reasoning=reasoning,
                tool_call_id=tool_call_id,
            )
        except Exception as error:  # noqa: BLE001 - storage must not kill the run
            LOGGER.warning(
                "agent run %s could not persist a %s message to %s: %s",
                self.id,
                role,
                self.conversation_id,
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
            return True

    def summary(self) -> dict[str, Any]:
        """Identity and progress, **without the event log**.

        What a "which runs are live?" listing needs. `as_snapshot` returns up to 400
        events per run, so listing a handful of runs with it would ship megabytes to
        answer a question whose answer is five lines each.
        """
        with self.lock:
            return {
                "id": self.id,
                "conversation_id": self.conversation_id,
                "status": self.status,
                "error": self.error,
                "turns": self.turns,
                "tool_calls": self.tool_calls,
                "started_at": self.started_at,
                "last_seq": self.seq,
                "plan": self.plan_snapshot_locked(),
            }

    def as_snapshot(self) -> dict[str, Any]:
        """Current state plus the events so far, for a polling client."""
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
                "events": events,
            }
