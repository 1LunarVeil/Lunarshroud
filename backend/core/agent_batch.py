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


def run_batch(state: RunState, calls: list[dict[str, Any]]) -> None:
    """Execute every call in one model turn.

    Raises the budget/repetition/cancel exceptions so the loop owns how each is
    reported; nothing here silently continues past a limit.
    """
    registry = agent_approvals.get_registry()
    seen: dict[CallSignature, int] = {}

    for call in calls:
        if state.cancel.tripped():
            raise ToolRunCancelled

        state.tool_calls += 1
        if state.tool_calls > MAX_TOOL_CALLS:
            raise ToolBudgetExceeded

        function = call.get("function") if isinstance(call, dict) else None
        payload = function if isinstance(function, dict) else {}
        tool = str(payload.get("name") or "")
        arguments = parse_arguments(payload.get("arguments"))
        call_id = str(call.get("id") or ("call_" + uuid.uuid4().hex[:12]))

        if arguments is None:
            invalid = stringify({"error": "arguments are not valid JSON"})
            state.record(
                tool_turn(call_id, invalid),
                role="tool",
                content=invalid,
                tool_call_id=call_id,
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
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > MAX_IDENTICAL_CALLS:
            raise ToolRepetitionDetected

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
        if gate and (forced or not registry.session_allows(state.id, tool, preview)):
            request = registry.register(state.id, tool, arguments, preview)
            state.emit("approval_requested", **request.to_dict())
            decision = registry.wait(request.id)
            registry.discard(request.id)
            if state.cancel.tripped():
                raise ToolRunCancelled
            if decision not in ("allow_once", "allow_session"):
                state.emit("tool_denied", call_id=call_id, tool=tool)
                denied = stringify({"denied": True, "reason": "the user denied this call"})
                state.record(
                    tool_turn(call_id, denied),
                    role="tool",
                    content=denied,
                    tool_call_id=call_id,
                )
                continue

        state.emit("tool_started", call_id=call_id, tool=tool)
        started = time.time()
        try:
            # `bound_mcp_server_ids` closes the gap found by the 2026-11-29 audit:
            # the declaration list is advice to the model, not a capability grant.
            # A run started with no MCP binding must not be able to execute
            # `mcp__B__tool` just because the model said the name — and a run whose
            # `mcp_enabled` was turned off must not execute at all. Both are
            # re-checked per call here, because the registry is a hand-editable file
            # and the settings can change between two tool calls.
            result = agent_tools.run(
                tool,
                arguments,
                state.root,
                permission_level=level,
                bound_mcp_server_ids=list(state.mcp_server_ids),
                # Stop must kill a running command, not just stop waiting for it.
                cancel=state.cancel,
            )
            output = stringify(result)
            ok = True
        except Exception as error:  # noqa: BLE001 - reported, never swallowed
            output = str(error)
            result = {"error": output}
            ok = False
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
        payload = tool_output.truncate(
            chat_tools.sanitize_text(stringify(result)), limit
        )
        state.record(
            tool_turn(call_id, payload),
            role="tool",
            content=payload,
            tool_call_id=call_id,
        )
        state.emit(
            "tool_result",
            call_id=call_id,
            tool=tool,
            ok=ok,
            output=chat_tools.sanitize_text(tool_output.truncate(output, limit)),
            elapsed_ms=elapsed,
        )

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
                state.set_plan(
                    goal=str(result.get("goal") or ""),
                    steps=[str(step) for step in steps],
                )
                state.emit(
                    "plan_proposed",
                    goal=str(result.get("goal") or ""),
                    steps=[str(step) for step in steps],
                )
