"""Collect a streamed chat reply into one result.

The chat proxy forces `stream: true` upstream because the chat page needs incremental
deltas. The agent loop is the opposite consumer: it must inspect a **whole** turn —
including any `tool_calls` — before deciding what to run. This module is that adapter,
so `chat_proxy` does not grow a second transport mode.

Kept separate from `agent_turn` so the SSE parsing has its own review surface: it
shares the incremental-merge rule with the frontend parser (see
`ui/src/lib/ported/chatStream.ts`), and a divergence between the two would show up as
tool calls that work in the browser and break in the workbench.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import math
import threading
from typing import Any

from core import chat_proxy


class StreamCancelHandle:
    """Thread-safe cancellation handle for one in-flight upstream SSE stream.

    ``AgentRun.cancel()`` runs on an HTTP request thread, while the agent turn's
    ``asyncio.run`` loop and ``httpx`` read live on a worker thread. Calling
    ``cancel()`` from outside sets the flag and schedules ``task.cancel()`` on
    that loop via ``call_soon_threadsafe``, which interrupts a stalled
    ``aiter_lines()`` read immediately instead of waiting for a timeout.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cancelled = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def cancel(self) -> None:
        """Signal cancellation and wake the worker event loop right now."""
        with self._lock:
            self._cancelled = True
            loop, task = self._loop, self._task
        if loop is not None and task is not None and not task.done():
            try:
                if loop.is_running():
                    loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                # Loop already closed; the worker is finishing on its own.
                pass

    def bind_loop_task(self, loop: asyncio.AbstractEventLoop, task: asyncio.Task | None) -> None:
        with self._lock:
            self._loop = loop
            self._task = task
            already_cancelled = self._cancelled
        if already_cancelled and task is not None and loop.is_running():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def clear(self) -> None:
        with self._lock:
            self._loop = None
            self._task = None


#: Set by `agent_progress` before calling `agent_turn.request_reply_with_retry`.
#: `asyncio.run` copies the caller's contextvars into its loop, so the handle
#: reaches `collect_reply` without changing `agent_turn.request_reply`'s kwargs.
ACTIVE_STREAM_HANDLE: contextvars.ContextVar[StreamCancelHandle | None] = (
    contextvars.ContextVar("lunarshroud_active_stream_handle", default=None)
)


def merge_tool_calls(accumulated: list[dict[str, Any]], deltas: list[Any]) -> None:
    """Merge incremental tool-call fragments by index.

    Servers send the argument string in pieces; overwriting keeps only the last
    character, and pushing creates a dozen broken calls. `id` and `name` appear only
    in the first fragment, so the merge is "write when present", never "overwrite".

    Public because the local API gateway's non-streaming aggregation uses the same
    rule. A tool call must look identical whether it was collected for the agent
    loop or reconstructed from SSE for a plain HTTP client; two copies of this
    merge are how the gateway once dropped `tool_calls` entirely while the agent
    path kept them.
    """
    for delta in deltas:
        if not isinstance(delta, dict):
            continue
        index = delta.get("index")
        position = index if isinstance(index, int) else 0
        while len(accumulated) <= position:
            accumulated.append(
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
            )
        target = accumulated[position]
        function = target.setdefault("function", {"name": "", "arguments": ""})
        if isinstance(delta.get("id"), str) and delta["id"]:
            target["id"] = delta["id"]
        # `type` is normally "function" and only appears with the first fragment,
        # but it is part of the OpenAI wire shape, so keep whatever the upstream
        # sent verbatim rather than forcing a local guess over it.
        if isinstance(delta.get("type"), str) and delta["type"]:
            target["type"] = delta["type"]
        piece = delta.get("function") or {}
        if isinstance(piece.get("name"), str) and piece["name"]:
            function["name"] = piece["name"]
        if isinstance(piece.get("arguments"), str) and piece["arguments"]:
            function["arguments"] += piece["arguments"]


#: Numeric timing fields llama-server puts in the final chunk's top-level
#: ``timings`` object (measured on b13127 and the prism b12232 fork). They are
#: copied flat into the message stats so the UI and the usage page can read
#: prefill/decode speed without knowing the upstream's nested shape.
TIMING_KEYS = (
    "cache_n",
    "prompt_n",
    "prompt_ms",
    "prompt_per_token_ms",
    "prompt_per_second",
    "predicted_n",
    "predicted_ms",
    "predicted_per_token_ms",
    "predicted_per_second",
)


def timing_stats(timings: Any) -> dict[str, Any]:
    """Return only the finite numeric timing keys, or an empty dict.

    The ``timings`` blob comes from upstream JSON; a malformed or non-numeric
    value must never reach ``messages.stats_json`` (where a NaN would make the
    whole row unwritable).
    """
    if not isinstance(timings, dict):
        return {}
    clean: dict[str, Any] = {}
    for key in TIMING_KEYS:
        value = timings.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)):
            clean[key] = value
    return clean


def merge_usage_timings(usage: Any, timings: Any) -> dict[str, Any]:
    """Copy usage and flatten native timing fields into it.

    ``llama-server`` reports speed in a top-level ``timings`` object next to
    ``usage`` only on the final SSE chunk. Keeping the flat keys on the stats
    blob is what ``usage_stats.summarize`` and the UI already read
    (``predicted_per_second``), while ``prompt_per_second`` is the prefill half.
    """
    merged: dict[str, Any] = dict(usage) if isinstance(usage, dict) else {}
    merged.update(timing_stats(timings))
    return merged


async def collect_reply(
    inst: Any,
    payload: dict[str, Any],
    on_delta: Any | None = None,
    *,
    cancel_handle: StreamCancelHandle | None = None,
) -> dict[str, Any]:
    """Send one chat request and collect the streamed reply.

    Returns ``{content, reasoning, tool_calls, usage, timings, finish_reason,
    cancelled}``. Reasoning is collected separately because reasoning models
    interleave it with the answer. ``usage`` carries the flattened timing fields
    (prefill/decode speed) when the upstream sent them; ``timings`` keeps the raw
    numeric blob.

    ``on_delta`` is an optional callable invoked with each text fragment **as it
    arrives**, so a caller that needs to show progress can do so without giving up
    the "inspect the whole turn before acting" contract this module exists for: the
    fragments are still accumulated and the return value is unchanged.

    Cancellation: pass ``cancel_handle`` (or set ``ACTIVE_STREAM_HANDLE`` via
    contextvar). When ``cancel()`` is called from another thread, the stream read
    is interrupted immediately, the upstream response/client are closed, and
    whatever ``content`` / ``reasoning`` was already accumulated is **returned**
    with ``cancelled=True`` instead of being discarded.
    """
    body = dict(payload)
    body["stream"] = True

    handle = cancel_handle if cancel_handle is not None else ACTIVE_STREAM_HANDLE.get()
    content: list[str] = []
    reasoning: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    usage: dict[str, Any] | None = None
    timings: dict[str, Any] = {}
    finish_reason: str | None = None
    cancelled = False
    client: Any = None
    response: Any = None

    if handle is not None:
        handle.bind_loop_task(asyncio.get_running_loop(), asyncio.current_task())

    def result() -> dict[str, Any]:
        return {
            "content": "".join(content),
            "reasoning": "".join(reasoning),
            "tool_calls": tool_calls,
            "usage": merge_usage_timings(usage, timings),
            "timings": dict(timings) if timings else None,
            "finish_reason": finish_reason,
            "cancelled": cancelled or (handle is not None and handle.cancelled),
        }

    try:
        if handle is not None and handle.cancelled:
            cancelled = True
            return result()
        client, response = await chat_proxy.open_chat_upstream(inst, body)
        try:
            if response.status_code >= 400:
                detail = (await response.aread()).decode("utf-8", "replace")[:500]
                if handle is not None and handle.cancelled:
                    cancelled = True
                    return result()
                # Preserve deterministic upstream 4xx (e.g. context overflow)
                # so the Agent retry rule and the chat page do not mistake a
                # bad request for a transient server failure.
                raise chat_proxy.upstream_error(response.status_code, detail)
            async for line in response.aiter_lines():
                if handle is not None and handle.cancelled:
                    cancelled = True
                    break
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if raw == "[DONE]":
                    break
                try:
                    chunk = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(chunk.get("usage"), dict) and chunk["usage"]:
                    usage = chunk["usage"]
                    # Some compatible servers nest timings inside usage; keep
                    # both spellings so a fork's shape does not lose the speed.
                    nested = chunk["usage"].get("timings")
                    if isinstance(nested, dict):
                        timings.update(timing_stats(nested))
                if isinstance(chunk.get("timings"), dict):
                    timings.update(timing_stats(chunk["timings"]))
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.get("delta") or {}
                if isinstance(delta.get("content"), str):
                    content.append(delta["content"])
                    if on_delta is not None and delta["content"]:
                        on_delta("content", delta["content"])
                piece = delta.get("reasoning_content")
                if not isinstance(piece, str):
                    piece = delta.get("reasoning")
                if isinstance(piece, str):
                    reasoning.append(piece)
                    if on_delta is not None and piece:
                        on_delta("reasoning", piece)
                if isinstance(delta.get("tool_calls"), list):
                    merge_tool_calls(tool_calls, delta["tool_calls"])
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
            if handle is not None and handle.cancelled:
                cancelled = True
        except asyncio.CancelledError:
            if handle is not None and handle.cancelled:
                cancelled = True
            else:
                raise
        except Exception:
            if handle is not None and handle.cancelled:
                cancelled = True
            else:
                raise
    except asyncio.CancelledError:
        if handle is not None and handle.cancelled:
            cancelled = True
        else:
            raise
    finally:
        if handle is not None:
            handle.clear()
        if response is not None:
            try:
                await response.aclose()
            except BaseException:
                pass
        if client is not None:
            try:
                await client.aclose()
            except BaseException:
                pass

    return result()
