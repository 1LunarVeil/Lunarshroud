"""One model turn for the agent loop.

Split from the loop so its control flow (budgets, approvals, cancellation) can be
tested without a live model, and so the request shape lives in one place.

The chat proxy forces `stream: true` upstream, so the reply is collected from the
SSE body rather than requested as a single JSON object.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from core import agent_declarations
from core.agent_transcript import Turn, with_system_prompt

LOGGER = logging.getLogger("lunarshroud.agent")


class TurnError(Exception):
    """The model turn could not be completed; the message reaches the user."""


def _unavailable_hint(error: BaseException) -> str:
    """A actionable sentence for "the model service is not answering".

    The P5 capability audit (2026-12-06) put it plainly: pi's integration surfaced a
    crashed agent process with `restart_count` and a stderr tail, while the native
    loop reported whatever `httpx` said — usually `[Errno 10061] No connection could
    be made because the target machine actively refused it`. A user cannot act on
    that: it names a socket error, not "your llama-server exited".

    Returns an empty string when the failure is not a connection problem, so a 4xx
    keeps its own message instead of being relabelled.
    """
    import httpx

    connection_failures = (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.ReadError,
        httpx.RemoteProtocolError,
        ConnectionError,
    )
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, connection_failures):
            return (
                "the model service stopped responding mid-run. Start the instance "
                "again (or check the engine's process) and retry: the conversation "
                "up to this turn is saved."
            )
        cause = cause.__cause__
    return ""


#: Attempts per turn, including the first.
#:
#: Two retries is the useful amount: a llama-server that was still loading a model, or
#: a single dropped connection, recovers on the second or third attempt. Beyond that
#: the failure is almost always structural (wrong model, OOM, bad request) and every
#: extra attempt only delays the error the user eventually has to read.
MAX_TURN_ATTEMPTS = 3

#: Backoff between attempts, in seconds. Short on purpose: the loop's own budget is
#: 900 s, and a retry storm is worse than failing fast — a server that rejects the
#: request for a structural reason rejects it just as fast on attempt three.
TURN_RETRY_DELAYS = (1.0, 3.0)


def _is_retryable(error: BaseException) -> bool:
    """Whether another attempt could plausibly succeed.

    The distinction matters more than the retry itself. Retrying a **4xx** wastes the
    run's 900 s budget and turns one readable error into three, while retrying a
    **5xx** / connection error is exactly what recovers from a server that was still
    warming up.

    **`TurnError` is unwrapped first.** `request_reply` wraps every failure in a
    `TurnError` so the loop has one exception type to report, which would otherwise
    hide the HTTP status this function needs: `chat_collect` raises
    `HTTPException(502)` for an upstream error and the wrapper turned it into an
    opaque string. Without the unwrap, "4xx does not retry" was dead code — every
    failure looked retryable, and a bad request really would be sent three times.

    Anything that is not a recognised HTTP status is treated as retryable: the
    transport errors that reach here (`httpx.ConnectError`, a closed pipe) are all
    transient by nature, and refusing to retry an unknown exception makes the feature
    inert on the case it was written for.
    """
    from starlette.exceptions import HTTPException as StarletteHTTPException

    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, StarletteHTTPException):
            # 4xx is "your request is wrong" — including 404 (no such model) and 400
            # (bad payload). Retrying cannot change either.
            return not (400 <= int(cause.status_code) < 500)
        cause = cause.__cause__
    return True


def request_reply_with_retry(
    *args: Any, on_retry: Any | None = None, **kwargs: Any
) -> dict[str, Any]:
    """`request_reply` with bounded retries for transient failures.

    Kept a separate function rather than folded into `request_reply` so the test seam
    (`client=`) stays exactly as it was: a stub client never fails transiently, and
    wrapping it in retry logic would make every existing test exercise a path that
    cannot fire.

    `on_retry(attempt, delay, error)` is called before each retry so the loop can emit
    an event — a retry the user cannot see is indistinguishable from a hang.
    """
    last: BaseException | None = None
    # **No retries when a client is injected.** That is the test seam: a stub raises
    # deterministically to prove a failure path, and retrying it would sleep through
    # the backoff and then fail anyway — turning every such test into a slow one that
    # asserts nothing new.
    if kwargs.get("client") is not None:
        return request_reply(*args, **kwargs)
    for attempt in range(MAX_TURN_ATTEMPTS):
        try:
            return request_reply(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - classified below
            last = error
            if not _is_retryable(error) or attempt == MAX_TURN_ATTEMPTS - 1:
                raise
            delay = TURN_RETRY_DELAYS[min(attempt, len(TURN_RETRY_DELAYS) - 1)]
            if on_retry is not None:
                on_retry(attempt + 1, delay, error)
            time.sleep(delay)
    # Unreachable: the loop either returns or raises.
    raise last  # pragma: no cover


def request_body(
    transcript: list[Turn],
    params: dict[str, Any],
    system_prompt: str = "",
    mcp_server_ids: list[str] | None = None,
    include_packs: bool = False,
    allowed_tools: list[str] | None = None,
    enabled_tools: list[str] | None = None,
    web_search_enabled: bool = False,
    sub_agent_allowed: bool = True,
    has_root: bool = True,
) -> dict[str, Any]:
    """Assemble one chat request body from the transcript.

    `stream` is not set here: the upstream proxy decides and forces streaming for
    the chat path, so nothing in the agent layer needs to know the transport.

    `mcp_server_ids` / `include_packs` are the run's dynamic tool bindings. The
    defaults are the historical behaviour (builtins only): a run started without
    them declares nothing new, so every existing caller and test keeps its exact
    tool set. The global `mcp_enabled` gate is checked inside
    `tool_declarations` — these arguments say "the user bound these servers to
    this run", never "MCP is on".
    """
    body: dict[str, Any] = dict(params or {})
    body["messages"] = with_system_prompt(transcript, system_prompt)
    tools = agent_declarations.tool_declarations(
        mcp_server_ids=list(mcp_server_ids) if mcp_server_ids else None,
        include_packs=include_packs,
        allowed_tools=allowed_tools,
        enabled_tools=enabled_tools,
        web_search_enabled=bool(web_search_enabled),
        sub_agent_allowed=bool(sub_agent_allowed),
        has_root=bool(has_root),
    )
    # llama-server only emits a `usage` chunk when `include_usage` is requested;
    # without it every agent reply had `{}` stats and 0 recorded tokens.
    stream_options = dict(body.get("stream_options")) if isinstance(body.get("stream_options"), dict) else {}
    stream_options["include_usage"] = True
    body["stream_options"] = stream_options
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    return body


def request_reply(
    instance_id: str,
    transcript: list[Turn],
    params: dict[str, Any],
    system_prompt: str = "",
    client: Any | None = None,
    instance: Any | None = None,
    mcp_server_ids: list[str] | None = None,
    include_packs: bool = False,
    allowed_tools: list[str] | None = None,
    enabled_tools: list[str] | None = None,
    web_search_enabled: bool = False,
    sub_agent_allowed: bool = True,
    on_delta: Any | None = None,
    has_root: bool = True,
) -> dict[str, Any]:
    """Ask for one reply: ``{content, reasoning}`` plus ``tool_calls``.

    `tool_calls` is always a list, so a caller never has to test for `None`.

    The transport is the **streamed** chat endpoint (the proxy forces streaming), so
    the reply is collected in `chat_collect`. The agent loop runs on a worker thread
    and has no event loop of its own, hence `asyncio.run` here rather than an async
    signature that would push the obligation onto every caller.
    """
    body = request_body(
        transcript,
        params,
        system_prompt,
        mcp_server_ids=mcp_server_ids,
        include_packs=include_packs,
        allowed_tools=allowed_tools,
        enabled_tools=enabled_tools,
        web_search_enabled=web_search_enabled,
        sub_agent_allowed=sub_agent_allowed,
        has_root=has_root,
    )

    if client is not None:
        return client.complete(body["messages"], params)

    from core import chat_proxy

    try:
        validated = chat_proxy.normalize_chat_payload(body)
    except Exception as error:  # noqa: BLE001 - surfaced to the user
        raise TurnError("invalid request: " + str(error)) from error

    if instance is None:
        raise TurnError("no instance was provided for the model request")

    try:
        reply = asyncio.run(_collect_within_context(instance, validated, on_delta))
    except TurnError:
        raise
    except Exception as error:  # noqa: BLE001
        hint = _unavailable_hint(error)
        if hint:
            raise TurnError(hint) from error
        raise TurnError("model request failed: " + str(error)) from error

    calls = reply.get("tool_calls")
    usage = reply.get("usage")
    return {
        "content": str(reply.get("content") or ""),
        "reasoning": str(reply.get("reasoning") or ""),
        "tool_calls": calls if isinstance(calls, list) else [],
        # Passed through instead of dropped: `chat_collect.collect_reply` already
        # measures it, and `usage_stats.summarize` reads exactly these keys out of
        # `messages.stats_json`. Dropping it here made agent traffic invisible on the
        # usage page while the same tokens counted for chat.
        "usage": usage if isinstance(usage, dict) else {},
        "dropped_turns": (
            int(reply.get("dropped_turns") or 0)
            if isinstance(reply, dict) and isinstance(reply.get("dropped_turns"), (int, float))
            else 0
        ),
    }


async def _collect_within_context(
    instance: Any, validated: dict[str, Any], on_delta: Any | None = None
) -> dict[str, Any]:
    """Fit the conversation into the model's window, then collect one reply.

    **The agent loop used to skip this entirely**, and the omission was invisible
    until a run got long: `chat_collect.collect_reply` sends the payload as-is, so
    24 turns of tool output (each up to `tool_output_max_chars`) grew the request
    without bound until the model rejected it. The chat proxy has trimmed and
    compressed for a long time (`chat_proxy.fit_payload_to_context`); the agent path
    simply never called it.

    Reuse, not a second implementation: `fit_payload_to_context` already encodes the
    three layers (message cap, token budget with `context_truncate_percent`, and
    optional summarisation via `context_compress_model`), and it deliberately does
    nothing when the context size is unknown — guessing a window and dropping the
    user's content on that guess is worse than letting the upstream report the
    overflow.

    A failure inside the fitter is **not** fatal: trimming is an optimisation, and a
    run that dies because the estimator hiccuped would be a regression from "send
    everything and let the model decide".
    """
    from core import chat_collect, chat_proxy

    dropped = 0
    try:
        dropped = await chat_proxy.fit_payload_to_context(instance, validated)
    except Exception:  # noqa: BLE001 - trimming must never fail a run
        LOGGER.warning(
            "agent turn could not fit the payload to the context window; sending as-is",
            exc_info=True,
        )
    reply = await chat_collect.collect_reply(instance, validated, on_delta=on_delta)
    if isinstance(reply, dict):
        reply = {**reply, "dropped_turns": dropped if isinstance(dropped, int) else 0}
    return reply
