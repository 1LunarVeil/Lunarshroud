"""Durable tool-history helpers for the agent loop.

The model-facing transcript lives in memory while a run is alive; the visible
transcript lives in ``chats.db``. Tool calls are the one part that cannot be
reconstructed from plain text, so they have to survive both reload and the next
run. This module owns the two transformations that make that safe:

* **Stable call ids.** An assistant turn is persisted before its tools run. If
  the batch invented the missing id later, the assistant's ``tool_calls`` and the
  ``role="tool"`` result would carry different keys and the template would reject
  the history. Ids are therefore normalised once, before either side is written.
* **Bounded stats.** ``messages.stats_json`` has a 16 KiB budget. Oversized
  arguments are shrunk (arguments first, then the optional ``type`` shorthand)
  before the assistant row is written; the call ids stay intact so a call can
  never be orphaned from its result.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

from core.chat_store import MAX_STATS_BYTES

MAX_CALL_ID_CHARS = 128
MAX_TOOL_NAME_CHARS = 64

#: Small numeric fields that describe the turn's speed/token use. They survive
#: the tool-call budget fallback below: a long call list must not make the
#: assistant row lose its native prefill/decode telemetry, and they cost only
#: a few dozen bytes. llama-server's `timings` keys are flattened here by
#: `chat_collect.merge_usage_timings`.
_CARRY_KEYS = (
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cache_n",
    "prompt_n",
    "predicted_n",
    "prompt_ms",
    "predicted_ms",
    "prompt_per_second",
    "predicted_per_second",
    "prompt_per_token_ms",
    "predicted_per_token_ms",
    "elapsed_ms",
    "reasoning_ms",
)


def _json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _carry_metrics(base: dict[str, Any]) -> dict[str, Any]:
    """Numeric telemetry worth keeping even when tool calls need the budget."""
    carried: dict[str, Any] = {}
    for key in _CARRY_KEYS:
        value = base.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value == value and value not in (float("inf"), float("-inf")):
            carried[key] = value
    return carried


def normalize_tool_calls(value: Any, *, limit: int | None = None) -> list[dict[str, Any]]:
    """Return the list the loop will execute and persist.

    Preserves the order and every usable id; only synthesises an id when the
    model omitted one (or repeated one) and serialises non-string arguments.
    Invalid entries are dropped rather than crashing the turn.
    """
    if not isinstance(value, list):
        return []
    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in value[:limit] if limit is not None else value:
        if not isinstance(entry, dict):
            continue
        function = entry.get("function")
        if not isinstance(function, dict):
            continue
        name = str(function.get("name") or "").strip()[:MAX_TOOL_NAME_CHARS]
        if not name:
            continue
        raw_id = entry.get("id")
        call_id = str(raw_id).strip()[:MAX_CALL_ID_CHARS] if raw_id else ""
        if not call_id or call_id in seen:
            call_id = "call_" + uuid.uuid4().hex[:12]
            while call_id in seen:
                call_id = "call_" + uuid.uuid4().hex[:12]
        seen.add(call_id)
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            encoded = arguments
        elif isinstance(arguments, dict):
            try:
                encoded = json.dumps(arguments, ensure_ascii=False)
            except (TypeError, ValueError):
                encoded = "{}"
        else:
            encoded = "{}"
        clean.append(
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": encoded},
            }
        )
    return clean


def assistant_turn_stats(
    usage: dict[str, Any] | None,
    tool_calls: Any,
) -> dict[str, Any] | None:
    """Build the stats blob for one assistant row without exceeding its budget.

    Usage includes the flattened native timing fields (`predicted_per_second`,
    `prompt_per_second`, ...). The tool-call fallbacks below keep a compact
    numeric copy so a huge argument list never strips the speed telemetry.
    """
    base = dict(usage) if isinstance(usage, dict) else {}
    carried = _carry_metrics(base)
    calls = normalize_tool_calls(tool_calls)
    if not calls:
        return base or None

    compact = [
        {
            "id": item["id"],
            "type": "function",
            "function": {
                "name": item["function"]["name"],
                "arguments": item["function"]["arguments"],
            },
        }
        for item in calls
    ]
    stats: dict[str, Any] = {**base, "tool_calls": compact}
    if _json_size(stats) <= MAX_STATS_BYTES:
        return stats

    # The arguments are already the largest part of a call. They are useful for
    # the model's memory of the call, but not worth losing the whole assistant
    # row (and with it the call/result pairing) over.
    for item in compact:
        item["function"]["arguments"] = "{}"
    stats = {**carried, "tool_calls": compact}
    if _json_size(stats) <= MAX_STATS_BYTES:
        return stats

    # `type="function"` is implicit in this product's history and is restored by
    # `chat_proxy._normalize_tool_calls_for_history` before the model sees it.
    for item in compact:
        item.pop("type", None)
    stats = {**carried, "tool_calls": compact}
    if _json_size(stats) <= MAX_STATS_BYTES:
        return stats

    # Usage is nice-to-have; tool pairing is not. Keep the compact numeric
    # telemetry plus calls before ever considering dropping a call.
    stats = {**carried, "tool_calls": compact}
    if _json_size(stats) <= MAX_STATS_BYTES:
        return stats

    # The call ids are retained even in the extreme case; only the tail is
    # dropped and marked, so a reader can tell the plan is incomplete rather
    # than silently mistaking the remaining calls for the whole turn.
    kept: list[dict[str, Any]] = []
    for item in compact:
        candidate = {
            **carried,
            "tool_calls": [*kept, item],
            "tool_calls_truncated": True,
        }
        if _json_size(candidate) > MAX_STATS_BYTES:
            break
        kept.append(item)
    return {**carried, "tool_calls": kept, "tool_calls_truncated": True}
