"""Tool batch execution for the agent loop.

This is where approval gating actually happens for each call. Split from the turn
loop because the two have different failure modes:

* the turn loop is about *when to stop* (budgets, cancellation, repetition);
* this module is about *whether a specific call may run at all*.

The rule enforced here: a call requiring approval **parks** until a human answers.
`deny` produces a structured refusal that goes back to the model as the tool
result, so it can pick another approach rather than silently losing a call it is
waiting on.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from core import (
    agent_approvals,
    agent_preview,
    agent_tools,
    chat_tools,
    tool_output,
    tool_permissions,
)
from core.agent_state import RunState
from core.agent_transcript import tool_turn

# Refuse to keep running the same failing call. A model that repeats one call is
# not making progress, and each attempt costs a full round trip.
MAX_IDENTICAL_CALLS = 3
MAX_TOOL_CALLS = 60

# A call is identified by this pair. A tuple rather than a joined string:
# concatenating user-supplied text into one key is ambiguous (a tool name
# containing the separator collides with a different call), and a tuple cannot.
CallSignature = tuple[str, str]


class ToolBudgetExceeded(Exception):
    """The run used more tool calls than allowed."""


class ToolRepetitionDetected(Exception):
    """The model repeated an identical call past the limit."""


class ToolRunCancelled(Exception):
    """The user stopped the run while tools were running or awaiting approval."""


class ToolDeadlineExceeded(Exception):
    """The run's wall-clock budget expired inside a tool batch or approval wait."""


def stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(value)


def parse_arguments(raw: Any) -> dict[str, Any] | None:
    """Parse a call's argument payload. `None` means "not valid JSON"."""
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def signature(tool: str, arguments: dict[str, Any]) -> CallSignature:
    try:
        encoded = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        encoded = repr(arguments)
    return (tool, encoded)


def needs_approval(tool: str) -> bool:
    """Whether this tool is one the permission tiers can gate at all.

    Reads never ask at any level: they cannot change anything, they still pass
    through `agent_preview` (so an escaping path is refused) and they are still
    emitted as events, so the transcript shows every file opened.

    Whether a *write* actually prompts is decided per call by
    `tool_permissions.requires_approval`, which also considers the configured level
    and the call's risk. This function only answers the flat question "is this a
    gated tool", which `state`-independent callers still need.
    """
    return tool in agent_tools.WRITE_TOOLS or tool in agent_tools.COMMAND_TOOLS


def _record_refusal(
    state: RunState,
    call: dict[str, Any],
    reason: str,
) -> None:
    """Write one paired tool error row without executing the call."""
    function = call.get("function") if isinstance(call, dict) else None
    payload = function if isinstance(function, dict) else {}
    tool = str(payload.get("name") or "")
    call_id = str(call.get("id") or ("call_" + uuid.uuid4().hex[:12]))[:128]
    content = stringify({"error": reason})
    state.record(
        tool_turn(call_id, content),
        role="tool",
        content=content,
        tool_call_id=call_id,
        stats={"ok": False},
    )
    state.emit("tool_result", call_id=call_id, tool=tool, ok=False, output=reason)


def _refuse_remaining(state: RunState, calls: list[dict[str, Any]], reason: str) -> None:
    for remaining in calls:
        if isinstance(remaining, dict):
            _record_refusal(state, remaining, reason)


def _tool_policy_refusal(state: RunState, tool: str) -> str | None:
    """The server-resolved allow-list, enforced again at dispatch.

    Declarations narrow what the model is *offered*, which is not a capability
    grant: a model can echo a tool name from an earlier turn or invent one. The
    checks here use the run's start-time policy, never a request body field.
    """
    if tool == "sub_agent" and not state.sub_agent_allowed:
        return "a sub-agent cannot spawn another sub-agent"
    if tool in {"web_search", "web_fetch"} and not state.web_search_enabled:
        return f"tool {tool!r} is not enabled for this run"
    if state.allowed_tools is not None and tool not in state.allowed_tools:
        return f"tool {tool!r} is not enabled by the active skill"
    if state.enabled_tools is not None and tool not in state.enabled_tools:
        return f"tool {tool!r} is not enabled for this conversation"
    return None


def run_batch(
    state: RunState,
    calls: list[dict[str, Any]],
    *,
    client: Any | None = None,
) -> None:
    """Execute every call in one model turn.

    Raises the budget/repetition/cancel exceptions so the loop owns how each is
    reported; nothing here silently continues past a limit.
    """
    registry = agent_approvals.get_registry()
    tool_call_limit = state.tool_call_limit or MAX_TOOL_CALLS

    for index, call in enumerate(calls):
        if state.cancel.tripped():
            _refuse_remaining(state, calls[index:], "the run was cancelled")
            raise ToolRunCancelled

        if state.remaining_seconds() <= 0:
            _refuse_remaining(
                state,
                calls[index:],
                "the run exceeded its wall-clock budget before this tool ran",
            )
            raise ToolDeadlineExceeded

        state.tool_calls += 1
        if state.tool_calls > tool_call_limit:
            _refuse_remaining(
                state,
                calls[index:],
                "the run exceeded " + str(tool_call_limit) + " tool calls",
            )
            raise ToolBudgetExceeded

        function = call.get("function") if isinstance(call, dict) else None
        payload = function if isinstance(function, dict) else {}
        tool = str(payload.get("name") or "")
        arguments = parse_arguments(payload.get("arguments"))
        call_id = str(call.get("id") or ("call_" + uuid.uuid4().hex[:12]))[:128]

        if arguments is None:
            invalid = stringify({"error": "arguments are not valid JSON"})
            state.record(
                tool_turn(call_id, invalid),
                role="tool",
                content=invalid,
                tool_call_id=call_id,
                stats={"ok": False},
            )
            state.emit(
                "tool_result",
                call_id=call_id,
                tool=tool,
                ok=False,
                output="arguments are not valid JSON",
            )
            continue

        key = signature(tool, arguments)
        state.repeated_calls[key] = state.repeated_calls.get(key, 0) + 1
        if state.repeated_calls[key] > MAX_IDENTICAL_CALLS:
            message = (
                "the model repeated the same tool call more than "
                + str(MAX_IDENTICAL_CALLS)
                + " times"
            )
            _refuse_remaining(state, calls[index:], message)
            raise ToolRepetitionDetected

        policy_refusal = _tool_policy_refusal(state, tool)
        if policy_refusal:
            _record_refusal(state, call, policy_refusal)
            continue

        # The preview decides whether the path is legal, so it has to know the level:
        # `full` is the one level at which an absolute path outside the authorized
        # folder is accepted. Everything else the preview checks is level-invariant.
        level = tool_permissions.normalize(state.permission_level)
        preview = agent_preview.describe(tool, arguments, state.root, permission_level=level)
        state.emit("tool_call", call_id=call_id, tool=tool, arguments=arguments, preview=preview)

        if not preview.get("ok"):
            # Invalid or unsafe: report it as the tool result so the model can
            # correct itself rather than retrying blindly.
            reason = str(preview.get("reason") or "the call was rejected")
            rejected = stringify({"error": reason})
            state.record(
                tool_turn(call_id, rejected),
                role="tool",
                content=rejected,
                tool_call_id=call_id,
                stats={"ok": False},
            )
            state.emit("tool_result", call_id=call_id, tool=tool, ok=False, output=reason)
            continue

        # Whether this call stops for consent. Read per call, so changing the level
        # takes effect on the next tool rather than the next run.
        #
        # `session_allows` still short-circuits: a call the user already approved for
        # this run does not ask again even at `request` level.
        gate = tool_permissions.requires_approval(
            level,
            tool=tool,
            risk=str(preview.get("risk") or ""),
            is_write=needs_approval(tool),
        )
        # **A forced-approval MCP tool must ask even when the level says otherwise**
        # (audit 2.1, 2026-12-08). `disabled_auto_approve_tools` means "do not let a
        # session grant skip this tool", and `auto_approve_blocked` is its reader —
        # which had zero production callers, so the setting only affected the UI and
        # its tests. Forcing the gate here is not enough on its own: the
        # `session_allows` short-circuit below would still skip it, so that is bypassed
        # for the same tools.
        forced = False
        if tool.startswith("mcp__"):
            from core import mcp_tools

            forced = mcp_tools.auto_approve_blocked(tool)
        gate = gate or forced
        # Egress (`web_search`/`web_fetch`) always asks at every level and is never
        # skipped by a session or conversation grant (§2.48). Routine directory
        # writes may also be covered by conversation-wide trust (§1.5).
        session_ok = (
            tool not in tool_permissions.NETWORK_TOOLS
            and (
                registry.session_allows(state.id, tool, preview)
                or registry.conversation_allows(
                    getattr(state, "conversation_id", None), tool, preview
                )
            )
        )
        if gate and (forced or not session_ok):
            request = registry.register(
                state.id,
                tool,
                arguments,
                preview,
                conversation_id=getattr(state, "conversation_id", None),
            )
            state.emit("approval_requested", **request.to_dict())
            remaining = max(0.0, state.remaining_seconds())
            try:
                # Call the `wait` seam (kept for tests that monkeypatch it); real
                # waits record timeout-vs-decided on the request itself so a
                # timeout is not confused with a deliberate user refusal.
                decision = registry.wait(request.id, timeout=remaining)
                timed_out = bool(getattr(request, "timed_out", False))
            finally:
                registry.discard(request.id)
            if state.cancel.tripped():
                _refuse_remaining(state, calls[index:], "the run was cancelled")
                raise ToolRunCancelled
            if state.remaining_seconds() <= 0:
                _refuse_remaining(
                    state,
                    calls[index:],
                    "the run exceeded its wall-clock budget while waiting for approval",
                )
                raise ToolDeadlineExceeded
            if decision not in ("allow_once", "allow_session"):
                if timed_out:
                    # Timeout is absence of an answer, NOT a user refusal. Say so
                    # explicitly to the model so it neither blames the user nor
                    # claims the file was written.
                    state.emit(
                        "tool_denied", call_id=call_id, tool=tool, reason="approval_timeout"
                    )
                    denied = stringify({
                        "ok": False,
                        "executed": False,
                        "denied": False,
                        "approval_timeout": True,
                        "reason": "approval_timeout",
                        "message": (
                            "Approval timed out (the user may be away). Nothing was executed. "
                            "Tell the user this action was NOT done because approval timed out; "
                            "do not claim success."
                        ),
                    })
                    deny_stats: dict[str, Any] = {"ok": False, "approval_timeout": True}
                else:
                    state.emit("tool_denied", call_id=call_id, tool=tool)
                    denied = stringify({
                        "ok": False,
                        "executed": False,
                        "denied": True,
                        "denied_by_user": True,
                        "reason": "the user denied this call",
                        "message": (
                            "The user denied this tool call. Nothing was executed and no file "
                            "was created. You MUST tell the user this step was not done; do not "
                            "claim success."
                        ),
                    })
                    deny_stats = {"ok": False, "denied": True}
                state.record(
                    tool_turn(call_id, denied),
                    role="tool",
                    content=denied,
                    tool_call_id=call_id,
                    stats=deny_stats,
                )
                continue

        state.emit("tool_started", call_id=call_id, tool=tool)
        started = time.time()
        result: Any = None
        artifact_writer = None
        artifact_meta: dict[str, Any] | None = None
        try:
            if tool == "run_command":
                try:
                    from core import agent_artifacts

                    artifact_writer = agent_artifacts.create_writer(
                        run_id=state.id,
                        conversation_id=state.conversation_id,
                        call_id=call_id,
                        tool=tool,
                    )
                except Exception:  # noqa: BLE001 - artifacts never break a tool call
                    artifact_writer = None
            # `bound_mcp_server_ids` closes the gap found by the 2026-11-29 audit:
            # the declaration list is advice to the model, not a capability grant.
            # A run started with no MCP binding must not be able to execute
            # `mcp__B__tool` just because the model said the name — and a run whose
            # `mcp_enabled` was turned off must not execute at all. Both are
            # re-checked per call here, because the registry is a hand-editable file
            # and the settings can change between two tool calls.
            if tool == "sub_agent":
                from core import agent_subagent

                result = agent_subagent.run(state, arguments, client=client)
            else:
                result = agent_tools.run(
                    tool,
                    arguments,
                    state.root,
                    permission_level=level,
                    bound_mcp_server_ids=list(state.mcp_server_ids),
                    # Stop must kill a running command, not just stop waiting for it.
                    cancel=state.cancel,
                    # A command that outlives the run budget is killed by the
                    # command loop; the batch then reports the run-level failure.
                    deadline=state.deadline,
                    artifact=artifact_writer,
                )
            output = stringify(result)
            ok = True
        except Exception as error:  # noqa: BLE001 - reported, never swallowed
            output = str(error)
            result = {"error": output}
            ok = False
        finally:
            if artifact_writer is not None:
                try:
                    partial = not ok or (
                        isinstance(result, dict)
                        and bool(result.get("timed_out") or result.get("cancelled"))
                    )
                    artifact_meta = artifact_writer.finish(truncated=partial)
                except Exception:  # noqa: BLE001 - output/result still matters
                    artifact_meta = None
                    try:
                        artifact_writer.discard()
                    except Exception:  # noqa: BLE001
                        pass
        elapsed = round((time.time() - started) * 1000)

        # Everything below leaves this function as a `role: "tool"` row, and SQLite
        # TEXT cannot store U+0000 (nor can UTF-8 encode a lone surrogate). A
        # command that prints a NUL would otherwise turn a successful run into
        # "internal error: the query contains a null character" — after the command
        # had really executed, which is the worst possible moment to lose the
        # result (audit L1).
        #
        # `tool_output_max_chars` is applied here, at the one point where every
        # tool path (command / pack / MCP) becomes model-facing text. The command
        # reader's byte cap stays where it is: that bounds memory, this bounds the
        # prompt.
        limit = tool_output.configured_limit()
        sanitized_full = chat_tools.sanitize_text(stringify(result))
        payload = tool_output.truncate(sanitized_full, limit)
        if (
            artifact_meta is None
            and ok
            and tool != "run_command"
            and limit > 0
            and len(sanitized_full) > limit
        ):
            # Non-command tools assemble their whole result in memory; the
            # command path streams above because its full output never fits there.
            try:
                from core import agent_artifacts

                artifact_meta = agent_artifacts.write_text_artifact(
                    run_id=state.id,
                    conversation_id=state.conversation_id,
                    call_id=call_id,
                    tool=tool,
                    text=sanitized_full,
                )
            except Exception:  # noqa: BLE001
                artifact_meta = None
        stats: dict[str, Any] = {"ok": ok}
        if artifact_meta is not None:
            stats["artifact"] = artifact_meta
        state.record(
            tool_turn(call_id, payload),
            role="tool",
            content=payload,
            tool_call_id=call_id,
            stats=stats,
        )
        tool_result_event: dict[str, Any] = dict(
            call_id=call_id,
            tool=tool,
            ok=ok,
            output=chat_tools.sanitize_text(tool_output.truncate(output, limit)),
            elapsed_ms=elapsed,
        )
        if artifact_meta is not None:
            tool_result_event["artifact"] = artifact_meta
        state.emit("tool_result", **tool_result_event)

        # **A plan is a run-level contract, not just another tool result.**
        #
        # The model calls `plan_write` and the loop records it on the run, so the
        # event stream and any reconnecting client see the same plan the user is
        # approving — and a run that resumes can report what it actually executed
        # against it. Keeping it only in the tool result would mean the page has to
        # scrape JSON out of a transcript row to render a plan card.
        if tool == "plan_write" and ok and isinstance(result, dict):
            steps = result.get("steps")
            if isinstance(steps, list):
                goal = str(result.get("goal") or "")
                previous = state.plan_snapshot()
                same_plan = bool(
                    previous
                    and previous["goal"] == goal
                    and previous["steps"] == [str(step) for step in steps]
                )
                completed = result.get("completed_steps")
                completed_numbers = [
                    int(item)
                    for item in completed
                    if isinstance(item, int) and not isinstance(item, bool)
                ] if isinstance(completed, list) else []
                if same_plan and previous:
                    # Preserve progress already recorded unless the model sends
                    # a genuinely new plan; a repeated `plan_write` with fresh
                    # completed steps unions them with the existing done set.
                    existing = [
                        position
                        for position, status in enumerate(previous["status"])
                        if status == "done"
                    ]
                    completed_numbers = sorted(
                        {item - 1 for item in completed_numbers} | set(existing)
                    )
                    completed_numbers = [item + 1 for item in completed_numbers]
                state.set_plan(
                    goal=goal,
                    steps=[str(step) for step in steps],
                    completed_steps=completed_numbers,
                )
                plan = state.plan_snapshot() or {}
                event_type = "plan_updated" if same_plan else "plan_proposed"
                state.emit(
                    event_type,
                    goal=goal,
                    steps=[str(step) for step in steps],
                    status=list(plan.get("status") or []),
                    done=plan.get("done", 0),
                    total=plan.get("total", len(steps)),
                )

        if ok:
            # A successful *different* call is evidence the model moved on, so
            # old repetition counts no longer describe the current direction.
            # The successful call's own count stays: repeating it is still a loop.
            for other in list(state.repeated_calls):
                if other != key:
                    state.repeated_calls.pop(other, None)

        if state.cancel.tripped():
            _refuse_remaining(state, calls[index + 1 :], "the run was cancelled")
            raise ToolRunCancelled

        if state.remaining_seconds() <= 0:
            _refuse_remaining(
                state,
                calls[index + 1 :],
                "the run exceeded its wall-clock budget after this tool ran",
            )
            raise ToolDeadlineExceeded
