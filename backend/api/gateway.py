"""本地 API 服务的对外应用（OpenAI 兼容网关）。

**为什么是独立应用而不是挂在启动器 app 上**
----------------------------------------
启动器的每一条路由都在 ``session_auth_middleware`` 后面（``test_auth_coverage``
穷举验证：无令牌必须 401）。外部工具（脚本、编辑器插件、另一个程序）不可能
持有启动器令牌 —— 那正是"本地 API 服务"要解决的问题本身。所以网关必须是
**另一个 FastAPI 应用、另一个端口、另一套鉴权（Bearer key）**：

    启动器 app  :127.0.0.1:<launcher_port>  ← 管理面，会话令牌
    网关 app    :127.0.0.1:<api_server_port> ← 数据面，Bearer key

把 ``/v1/*`` 挂到启动器 app 上会同时破坏两件事：外部客户端拿不到会话令牌
（功能不可用），而为了让它能用就必须把路由加进豁免名单（安全面变大）。

这个应用**不注册任何静态文件与 SPA 回退**：它只有模型接口，未知路径就是 404。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

# 请求日志容量。200 条足够回答"刚才那个 4xx 是哪来的"，又不会让一份 JSON
# 响应撑到几 MB（这个接口会被页面轮询）。
LOG_CAPACITY = 200

HOST = "127.0.0.1"

# Request-body ceiling for the local API **data plane**.
#
# The management API has a size middleware (AGENTS §2.4's neighbour); the gateway
# had none, so a 10 MB body was fully parsed and a 10-million-character `model`
# string was stored verbatim in `REQUEST_LOG` and served back by
# `GET /api/api-server/logs` (audit F6). With the documented empty-key mode any
# local process can reach this port, which makes an unbounded body a memory and
# log-amplification lever rather than a theoretical concern.
#
# 16 MiB matches the launcher's own chat allowance and is far above any legitimate
# OpenAI request (a full multimodal turn with several images is a few MiB).
GATEWAY_MAX_BODY_BYTES = 16 * 1024 * 1024

# Logged strings are bounded independently of the body: the log is a 200-entry ring
# shipped to the UI on every poll.
LOG_FIELD_CHARS = 200


def create_gateway_app() -> FastAPI:
    app = FastAPI(
        title="LunarShroud Local API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def body_size_middleware(request: Request, call_next):
        """Refuse an oversized body before it is read.

        `Content-Length` is advisory, so a chunked request without it is also
        checked: the declared length is the fast path, and the read below enforces
        the real cap.
        """
        declared = request.headers.get("content-length")
        if declared is not None:
            try:
                if int(declared) > GATEWAY_MAX_BODY_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={"error": "request body is too large"},
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400, content={"error": "invalid Content-Length"}
                )
        # A chunked request has no declared length, and `await request.body()`
        # buffers all of it *before* the size check — so a local process could make
        # the gateway allocate without bound. Measured 2026-11-27: a 24 MiB chunked
        # body was read in full and only then answered 413.
        #
        # Stream instead and stop at the limit, **then write the bytes back into
        # `request._body`**: consuming `request.stream()` drains the receive channel,
        # so without this the downstream route sees an empty body and every POST
        # answers 400 (caught immediately by
        # `test_chat_completions_normalizes_through_the_shared_chat_pipeline`). The
        # launcher app's middleware does exactly the same for the same reason.
        received = bytearray()
        async for chunk in request.stream():
            received.extend(chunk)
            if len(received) > GATEWAY_MAX_BODY_BYTES:
                return JSONResponse(
                    status_code=413,
                    content={"error": "request body is too large"},
                )
        request._body = bytes(received)
        started = time.perf_counter()
        response = await call_next(request)
        try:
            from core import developer_log

            if developer_log.developer_capture_enabled():
                payload = None
                if received:
                    try:
                        payload = json.loads(received.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        payload = {
                            "_raw": received.decode("utf-8", "replace")[
                                : developer_log.DEBUG_BODY_CHARS
                            ]
                        }
                developer_log.capture_request(
                    source="gateway",
                    method=request.method,
                    path=request.url.path,
                    body=payload,
                    status=response.status_code,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
        except Exception:  # noqa: BLE001 - debug capture must never break a request
            pass
        return response

    app.include_router(_router())

    @app.exception_handler(StarletteHTTPException)
    async def http_error_with_cors(request: Request, exc: StarletteHTTPException):
        """Answer **every** HTTP error with the CORS header the request earned.

        Measured defect (2026-12-13): a cross-origin request with a wrong key got a
        bare 401 — no `Access-Control-Allow-Origin` — so the browser surfaced
        `TypeError: Failed to fetch` and the page reported "the server is unreachable"
        when the real answer was "wrong key". The main app has had
        `test_error_responses_carry_cors_headers` for this exact class; the gateway
        did not, and this handler plus `test_gateway_separation.py` close that gap.

        The body carries **both** shapes: `error.message` is what OpenAI-compatible
        clients parse, and `detail` is what FastAPI's own clients (and this repo's
        older tests) read. Emitting one of them would break the other side.
        """
        message = str(exc.detail)
        response = JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": message,
                "error": {"message": message, "type": "invalid_request_error"},
            },
        )
        origin = _allowed_origin(request)
        if origin:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error_with_cors(request: Request, exc: RequestValidationError):
        response = JSONResponse(
            status_code=422,
            content={
                "detail": "invalid request body",
                "error": {"message": "invalid request body", "type": "invalid_request_error"},
            },
        )
        origin = _allowed_origin(request)
        if origin:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    return app


# ---------- 请求日志 ----------


class RequestLog:
    """有界的请求日志环形缓冲（线程安全）。

    用 deque(maxlen) 而不是 list + 手动裁剪：并发写入时长度天然有界，
    不会出现"裁剪与追加交错"导致越界。
    """

    def __init__(self, capacity: int = LOG_CAPACITY) -> None:
        import threading
        from collections import deque

        self._entries = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def append(self, entry: dict[str, Any]) -> None:
        with self._lock:
            self._entries.append(entry)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


# 进程级单例：它记录的是"这份进程转发过什么"，与 app 实例无关。
REQUEST_LOG = RequestLog()


def record_request(
    started: float,
    *,
    method: str,
    path: str,
    status: int,
    model: str,
    stream: bool,
    error: str = "",
) -> None:
    from config import get_config

    if not get_config().get("api_server_log_requests", True):
        return
    # Bound the attacker-controlled strings. `model` is echoed from the request body,
    # and this log is serialised into every `GET /api/api-server/logs` poll — a
    # 10-million-character value made each poll tens of megabytes (audit F6).
    REQUEST_LOG.append(
        {
            "at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
            "method": method,
            "path": path[:LOG_FIELD_CHARS],
            "status": status,
            "model": str(model)[:LOG_FIELD_CHARS],
            "stream": bool(stream),
            "ms": int((time.time() - started) * 1000),
            "error": str(error)[:LOG_FIELD_CHARS],
        }
    )


# ---------- 鉴权 ----------


def parse_origins(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def _request_key(request: Request) -> str:
    """从 Bearer 头或 x-api-key 取钥匙（两种写法都常见）。"""
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (request.headers.get("x-api-key") or "").strip()


# 空密钥不再意味着"仅本机、不校验"。网关把用户的对话数据交出去；Windows 的
# 回环端口不按用户隔离，同机任意进程都能访问，所以"空密钥放行"等于把网关
# 变成无鉴权数据面（2026-12-04 审计 finding 1）。产品硬约束是：默认开启的
# 网关必须有非空密钥；空密钥既不能放行请求，也不能让服务启动。
KEY_REQUIRED_MESSAGE = (
    "the local API server requires a non-empty api_server_key; "
    "generate or set one in Settings > Local API"
)


def require_configured_key(cfg: dict[str, Any]) -> str:
    """返回已配置的网关密钥；为空时以 503 拒绝服务。

    用 503 而不是 401：这不是"你带错了钥匙"，而是"服务在当前配置下根本
    不提供"。客户端据此能提示用户去设置里生成密钥，而不是反复重试凭据。
    """
    expected = str(cfg.get("api_server_key") or "")
    if not expected:
        raise HTTPException(503, KEY_REQUIRED_MESSAGE)
    return expected


def check_key(request: Request, cfg: dict[str, Any]) -> None:
    """校验网关钥匙。

    密钥为空时**拒绝服务**（503），绝不放行。非空时用 ``compare_digest``
    常数时间比较 —— 这是一个会被本机程序反复猜的字符串。

    **必须比较 bytes，不能比较 str。** ``hmac.compare_digest`` 对含非 ASCII
    字符的 ``str`` 抛 ``TypeError``（不是返回 False），于是
    ``Authorization: Bearer ü`` 会变成 500 而不是 401；更糟的是配置里可以存
    一个非 ASCII 密钥（``config.validate_config`` 只查类型/长度/控制字符），
    那种配置下**每一个**请求都 500，用户被锁在自己的网关外面且看不到原因。
    ``main._constant_time_str_eq`` 出于同一原因也先编码成字节。
    """
    import hmac

    expected = require_configured_key(cfg)
    provided = _request_key(request)
    try:
        allowed = hmac.compare_digest(
            provided.encode("utf-8"), expected.encode("utf-8")
        )
    except (AttributeError, TypeError, UnicodeError):
        # 编码失败（例如请求头里是孤立代理对）等价于"钥匙不对"。
        allowed = False
    if not allowed:
        raise HTTPException(401, "invalid API key")


def check_origin(request: Request, cfg: dict[str, Any]) -> None:
    """来源白名单。

    清单为空 = 只允许不带 Origin 的本机调用（CLI / 脚本都不发 Origin）。
    这比"空清单 = 放行所有网站"更接近实际意图：网关把用户的对话数据交出去，
    一个随便什么网页都不该能读它。
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = parse_origins(cfg.get("api_server_cors_origins", ""))
    if not allowed:
        raise HTTPException(
            403, "cross-origin requests are disabled; add the origin in Settings"
        )
    if origin not in allowed:
        raise HTTPException(403, f"origin not allowed: {origin}")


def _guard(request: Request) -> dict[str, Any]:
    from config import get_config

    cfg = get_config()
    if not cfg.get("api_server_enabled"):
        raise HTTPException(503, "local API server is disabled; enable it in Settings")
    check_key(request, cfg)
    check_origin(request, cfg)
    return cfg


def _allowed_origin(request: Request) -> str | None:
    """The Origin to echo back, or `None` when this request carries none / is not listed.

    Deliberately does **not** raise: it is used from the exception handler, where the
    only job is to make the error readable. `check_origin` remains the gate.

    A rejected origin gets no header — echoing it would tell the page "allowed" about
    a request that was refused on exactly that ground.
    """
    origin = request.headers.get("origin")
    if not origin:
        return None
    try:
        from config import get_config

        allowed = parse_origins(get_config().get("api_server_cors_origins", ""))
    except Exception:  # noqa: BLE001 - an error response must not fail on config read
        return None
    return origin if origin in allowed else None


def _add_cors_headers(response, request: Request, cfg: dict[str, Any]):
    """按来源回写 CORS 头（只有真的命中白名单才回写）。"""
    origin = request.headers.get("origin")
    if not origin:
        return response
    if origin in parse_origins(cfg.get("api_server_cors_origins", "")):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, x-api-key"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return response


# ---------- 实例选择 ----------


def _prompt_text(body: dict[str, Any], path: str) -> str:
    """Where each protocol family keeps the text a token count is asked about.

    All three put it in different places, which is the only real difference between the
    routes; the count itself is the same measurement against the same tokenizer.
    """
    if path.endswith("/responses/input_tokens"):
        # Responses: `input` is a string or message items, same as the generation route.
        from core import gateway_protocols

        try:
            return gateway_protocols._responses_input_text(body.get("input"))
        except gateway_protocols.ProtocolError:
            return ""
    if path.endswith("/messages/count_tokens"):
        # Anthropic: system blocks + message content blocks.
        from core import gateway_protocols

        parts = [gateway_protocols._anthropic_system(body.get("system"))]
        for item in body.get("messages") or []:
            if isinstance(item, dict):
                parts.append(gateway_protocols._anthropic_text(item.get("content")))
        return "\n".join(part for part in parts if part)
    # OpenAI chat: messages[].content, which may itself be a parts array.
    parts = []
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        content = item.get("content")
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            parts.extend(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in {"text", "input_text"}
            )
    return "\n".join(parts)


def _force_stream(payload: dict[str, Any], *, want_stream: bool) -> None:
    """The gateway always streams upstream, and asks for usage when it will aggregate.

    Upstream reports `usage` only when `stream_options.include_usage` is set (measured:
    without it every non-streaming reply carried `usage: {}`, so the launcher's own cost
    figures were always zero). A streaming **client** gets the bytes unchanged, and
    `include_usage` would add a final chunk its parser may not expect — so this is asked
    for only when the reply will be aggregated here.
    """
    payload["stream"] = True
    if not want_stream:
        payload["stream_options"] = {"include_usage": True}


def _instance_base(instance) -> str:
    """Loopback base URL for one instance, wildcard/IPv6 handled in one place."""
    from core.chat_proxy import upstream_base

    return upstream_base(instance)


def _pick_embedding_instance():
    """The newest running instance started with the embedding switch.

    Deliberately not `pick_instance`: that one filters **out** embedding profiles so they
    never appear as chat models. `/v1/embeddings` wants exactly the opposite, and mixing
    the two predicates is how the wrong model ends up answering.
    """
    import main

    manager = main.get_process_manager()
    candidates = [
        inst
        for inst in manager.list_instances()
        if inst.status == main.InstanceStatus.RUNNING and inst.params.get("embeddings")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda i: getattr(i, "started_at", "") or "")


def pick_instance(model_hint: str | None):
    """按 ``model`` 字段挑一个运行中的实例；没有就按需加载。

    匹配顺序（每一步只在"唯一命中"时成立）：路径相同 → 文件名/名称相同 →
    路径后缀相同。都没命中且只有一个运行中实例时用它；有多个又无法区分时
    报 400 —— 静默挑错模型比报错更难查。

    **按需加载**（P3）：运行中没有这个模型时，交给
    ``core.model_residency.acquire`` 从配置的模型目录解析路径并启动，
    再按同一套匹配挑回实例。它负责 LRU 淘汰、空闲卸载与显存拒绝；这里只把
    拒绝原因翻译成可读的 HTTP 错误。``resident_max=0`` 时行为与以前一致
    （503 "start a model first"），因为 ``acquire`` 会直接拒绝。
    """
    import main

    pm = main.get_process_manager()
    # 只挑"能对话"的实例：embedding / rerank 服务被选中后上游会 400，
    # 而 400 来自 llama-server，用户看不出是自己选错了模型服务。
    instances = [
        i
        for i in pm.list_instances()
        if i.status == main.InstanceStatus.RUNNING and getattr(i, "is_serving_model", True)
    ]

    hint = str(model_hint or "").strip()
    if not instances and not hint:
        raise HTTPException(503, "no running instance; start a model first")

    if hint:
        hint = hint.strip().strip('"')
        normalized_hint = _normalize_model_path(hint)
        for inst in instances:
            raw_path = str(getattr(inst, "model_path", "") or "")
            if raw_path and _normalize_model_path(raw_path) == normalized_hint:
                _touch_resident(inst)
                return inst
            inst_key = getattr(inst, "model_key", None)
            if isinstance(inst_key, str) and inst_key and inst_key == hint:
                _touch_resident(inst)
                return inst
        matches = []
        hint_is_absolute = os.path.isabs(hint)
        low = hint.casefold()
        for inst in instances:
            path = str(getattr(inst, "model_path", "") or "")
            name = str(getattr(inst, "name", "") or "")
            if low == name.casefold():
                matches.append(inst)
                continue
            if hint_is_absolute or not path:
                continue
            path_key = _model_match_key(path)
            hint_key = _model_match_key(hint)
            if path_key == hint_key or path_key.endswith("/" + hint_key):
                matches.append(inst)
        if len(matches) == 1:
            _touch_resident(matches[0])
            return matches[0]
        if len(matches) > 1:
            raise HTTPException(400, f"model is ambiguous: {hint}")

        # Not running: load it on demand. This is the whole point of the residency
        # manager — a client configured with a model path should not have to go open
        # the launcher and press start first.
        try:
            from core import model_residency

            handle = model_residency.acquire(hint)
        except Exception as error:  # noqa: BLE001 - every cause is user-facing here
            detail = str(error) or error.__class__.__name__
            status = 503
            raise HTTPException(
                status,
                f"no running instance serves model: {hint}; loading it on demand failed: {detail}",
            ) from error

        inst = pm.get_instance(handle.instance_id)
        if inst is None:
            raise HTTPException(
                503,
                f"model {hint} was loaded but its instance disappeared; try again",
            )
        return inst

    if not instances:
        raise HTTPException(503, "no running instance; start a model first")
    # 多个实例且没指定 model：取最近启动的那个（LM Studio 的"最近加载"语义）。
    return max(instances, key=lambda i: getattr(i, "started_at", "") or "")


def _touch_resident(inst) -> None:
    """Refresh the last-used stamp for an on-demand-loaded instance.

    Called on every pick: the idle reaper must see "this model is being used" even
    when the request chose it through the plain running-instance match.
    """
    try:
        from core import model_residency

        model_residency.touch(inst.id)
    except Exception:  # noqa: BLE001 - bookkeeping must not fail a request
        pass


def _normalize_model_path(value: Any) -> str:
    """Same normalization as `api.agent._same_model_path` / residency keys."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return os.path.normcase(os.path.abspath(os.path.normpath(text)))
    except (OSError, ValueError):
        return os.path.normcase(text.replace("/", "\\"))


def _model_match_key(value: Any) -> str:
    """Comparable path/filename text: case-folded, one slash style, no `..`."""
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        text = os.path.normpath(text)
    except (OSError, ValueError):
        pass
    return text.replace("\\", "/").casefold()


def _hold_resident(inst):
    """Keep an on-demand instance out of the idle reaper for this request.

    Returns an idempotent release callable. Routes have several exit paths (upstream
    error, non-streaming aggregate, streaming generator ``finally``), and a double
    release would decrement another request's hold.
    """
    try:
        from core import model_residency

        model_residency.begin_use(inst.id)
    except Exception:  # noqa: BLE001
        return lambda: None

    done = False

    def release() -> None:
        nonlocal done
        if done:
            return
        done = True
        try:
            model_residency.end_use(inst.id)
        except Exception:  # noqa: BLE001 - must not mask the response path
            pass

    return release


_PRECHECK_MEASUREMENT_PREFIXES = (
    # `chat_proxy.fit_payload_to_context.count_text` wraps a transport failure.
    "could not measure the prompt against the model context:",
    # ...and wraps a malformed /tokenize response shape.
    "could not parse the prompt measurement from llama-server /tokenize:",
    # `chat_proxy.count_chat_tokens` reports non-200/malformed /tokenize itself.
    "llama-server /tokenize ",
)


def _is_precheck_measurement_error(error: HTTPException) -> bool:
    """True only for the fit pre-check's tokenizer-measurement 502.

    `fit_payload_to_context` deliberately surfaces tokenizer failures as 502
    (`could not measure…` / `llama-server /tokenize …`) while deterministic
    over-window failures are 400. The gateway treats only those named pre-check
    measurement failures as best-effort; every other HTTPException — including
    400 over-window, 502 from an unknown source, and real upstream failures —
    propagates unchanged.
    """
    if error.status_code != 502:
        return False
    return str(error.detail).startswith(_PRECHECK_MEASUREMENT_PREFIXES)


async def _fit_payload_before_send(inst, payload: dict[str, Any]) -> None:
    """Fit history to the live context window before any upstream request.

    Only the pre-check's own tokenizer-measurement failure is best-effort: a
    tokenizer that cannot be reached or measured must not abort the request; the
    upstream call itself still reports whether the instance is reachable.
    Deterministic errors (notably the 400 when trimming still cannot fit the
    prompt) and every other `HTTPException` must propagate — swallowing them sends
    an over-window payload and returns 200 (AGENTS §2.79).
    """
    import main

    try:
        await main._fit_chat_payload_to_context(inst, payload)
    except HTTPException as error:
        if _is_precheck_measurement_error(error):
            return
        raise
    except httpx.HTTPError:
        # Defensive: a future fit implementation may let the transport error
        # escape directly instead of wrapping it as the pre-check 502.
        pass


def _upstream_closer(client, upstream, release_hold):
    """Idempotently close upstream/client and release the residency lease."""
    done = False

    async def close() -> None:
        nonlocal done
        if done:
            return
        done = True
        try:
            await upstream.aclose()
        except Exception:  # noqa: BLE001 - cleanup must not mask the response
            pass
        finally:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass
            finally:
                release_hold()

    return close


class _LeaseStreamingResponse(StreamingResponse):
    """StreamingResponse that releases its lease even if streaming never starts."""

    def __init__(self, content, *, on_close, **kwargs):
        super().__init__(content, **kwargs)
        self._on_close = on_close

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._on_close()


async def _forward_embeddings(instance, body: dict[str, Any]) -> dict[str, Any]:
    """POST `/v1/embeddings` to the instance, carrying its API key like chat does."""
    from core import llama_services
    from core.chat_proxy import instance_api_key

    input_value = body.get("input")
    if input_value in (None, "", []):
        raise llama_services.LlamaServiceError("input is required")
    base = _instance_base(instance)
    api_key = instance_api_key(instance)
    if not api_key:
        # No key configured: keep using the shared forwarder and its error wording.
        return await asyncio.to_thread(
            llama_services.forward_embeddings, base, body, timeout=120.0
        )
    payload: dict[str, Any] = {"input": input_value}
    for key in ("model", "encoding_format", "dimensions"):
        if body.get(key) is not None:
            payload[key] = body[key]
    url = llama_services._base_url(base) + "/v1/embeddings"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        async with httpx.AsyncClient(
            trust_env=False,
            timeout=httpx.Timeout(connect=10.0, read=120.0, write=120.0, pool=10.0),
        ) as client:
            response = await client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as error:
        raise llama_services.LlamaServiceError(
            f"service unreachable at {url}: {error}"
        ) from error
    if response.status_code != 200:
        raise llama_services.LlamaServiceError(
            f"/v1/embeddings returned HTTP {response.status_code}: "
            f"{llama_services._detail(response)}"
        )
    try:
        data = response.json()
    except ValueError as error:
        raise llama_services.LlamaServiceError("/v1/embeddings returned invalid JSON") from error
    if not isinstance(data, dict):
        raise llama_services.LlamaServiceError("/v1/embeddings returned an unexpected payload")
    return data


async def pick_instance_async(model_hint: str | None):
    """`pick_instance` off the event loop.

    A residency load can block for minutes (`START_TIMEOUT_SECONDS`). Calling the
    synchronous picker from a route would freeze the whole loop — including the
    management API the UI is polling, which would look like a hung launcher while a
    model loads. Every route uses this; only tests call the sync one directly.
    """
    import asyncio

    return await asyncio.to_thread(pick_instance, model_hint)


def _router():
    from fastapi import APIRouter

    router = APIRouter()

    @router.options("/{path:path}")
    async def preflight(path: str, request: Request):
        """CORS 预检。浏览器在带 Authorization 头的跨域请求前会先问这一下。"""
        from config import get_config

        cfg = get_config()
        if not cfg.get("api_server_enabled"):
            raise HTTPException(503, "local API server is disabled")
        # 预检也走同一道密钥门槛：空密钥时网关不提供服务，预检不该暗示可用。
        require_configured_key(cfg)
        response = JSONResponse({"ok": True})
        return _add_cors_headers(response, request, cfg)

    @router.get("/v1/models")
    async def list_models(request: Request):
        """列出可供外部调用的模型（= 当前运行中的实例）。"""
        started = time.time()
        cfg = _guard(request)
        import main

        pm = main.get_process_manager()
        data = []
        for inst in pm.list_instances():
            if inst.status != main.InstanceStatus.RUNNING:
                continue
            # embedding / rerank 实例不能出现在"可对话模型"清单里：
            # 它们也是 llama-server，但选了只会收到 400。
            if not getattr(inst, "is_serving_model", True):
                continue
            model_path = str(getattr(inst, "model_path", "") or "")
            data.append(
                {
                    "id": model_path or inst.name,
                    "object": "model",
                    "created": 0,
                    "owned_by": "lunarshroud",
                    "lunar": {
                        "instance_id": inst.id,
                        "name": inst.name,
                        "port": getattr(inst, "port", None),
                    },
                }
            )
        # 列表请求也要记：客户端接入时第一个问题几乎总是"为什么 /v1/models
        # 是空的"，日志里能看到它其实调通了、只是当时没有运行中的实例。
        record_request(started, method="GET", path="/v1/models", status=200,
                       model="", stream=False)
        response = JSONResponse({"object": "list", "data": data})
        return _add_cors_headers(response, request, cfg)

    @router.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        """OpenAI 兼容的对话转发。

        对上游**永远**用 stream：这样流式与非流式走同一条上游路径，两种响应
        的形状一致。非流式请求在这里把 SSE 聚合成一个 JSON。
        """
        started = time.time()
        cfg = _guard(request)
        import main

        try:
            body = await request.json()
        except Exception as error:  # noqa: BLE001 - 客户端可能发任何东西
            record_request(started, method="POST", path="/v1/chat/completions",
                           status=400, model="", stream=False, error="invalid JSON")
            raise HTTPException(400, "request body must be JSON") from error
        if not isinstance(body, dict):
            raise HTTPException(400, "request body must be an object")

        model_hint = body.get("model")
        hint = model_hint if isinstance(model_hint, str) else None
        want_stream = bool(body.get("stream"))
        try:
            inst = await pick_instance_async(hint)
        except HTTPException as error:
            record_request(started, method="POST", path="/v1/chat/completions",
                           status=error.status_code, model=str(hint or ""),
                           stream=want_stream, error=str(error.detail))
            raise

        # 复用原生 Chat 的同一条整形链路：字段白名单、图片 data URL 校验、
        # 上下文裁剪都在那里，网关不该有第二份实现。
        payload = main._normalize_chat_payload(body)
        payload["model"] = str(getattr(inst, "model_path", "") or inst.name)
        _force_stream(payload, want_stream=want_stream)
        await _fit_payload_before_send(inst, payload)

        # Keep an on-demand resident out of the idle reaper until this request ends.
        release_hold = _hold_resident(inst)
        try:
            client, upstream = await main._open_chat_upstream(inst, payload)
        except BaseException:
            release_hold()
            raise
        close_upstream = _upstream_closer(client, upstream, release_hold)
        model_label = payload["model"]

        if upstream.status_code >= 400:
            try:
                detail = (await upstream.aread()).decode("utf-8", "replace")
            finally:
                await close_upstream()
            record_request(started, method="POST", path="/v1/chat/completions",
                           status=upstream.status_code, model=model_label,
                           stream=want_stream, error=detail[:200])
            return JSONResponse(
                status_code=upstream.status_code,
                content={"error": {"message": detail}},
                headers=_cors_header_dict(request, cfg),
            )

        if want_stream:
            async def passthrough():
                try:
                    async for chunk in upstream.aiter_bytes():
                        yield chunk
                finally:
                    await close_upstream()

            try:
                record_request(started, method="POST", path="/v1/chat/completions",
                               status=200, model=model_label, stream=True)
                return _LeaseStreamingResponse(
                    passthrough(),
                    on_close=close_upstream,
                    media_type="text/event-stream",
                    headers=_cors_header_dict(request, cfg),
                )
            except BaseException:
                await close_upstream()
                raise

        try:
            payload_out = await _aggregate(
                client, upstream, started, model_label, on_close=close_upstream
            )
        except BaseException:
            await close_upstream()
            raise
        return JSONResponse(payload_out, headers=_cors_header_dict(request, cfg))

    @router.post("/v1/responses")
    async def responses(request: Request):
        """OpenAI **Responses** API, converted to a chat completion.

        Upstream does the same (`tools/server/README.md`: "works by converting Responses
        request into Chat Completions request"). Keeping the conversion on our side means
        the request inherits the gateway's field whitelist, context fitting and tool-call
        aggregation instead of a second, subtly different data plane.

        Streaming is accepted and converted into **Responses** SSE events
        (`response.created` / `response.output_text.delta` / `response.completed`).
        Passing the chat chunks through was measured to break every official SDK: they
        dispatch on `object: "response.*"`, so the first `chat.completion.chunk` frame
        raised instead of streaming text.
        """
        started = time.time()
        cfg = _guard(request)
        import main
        from core import gateway_protocols

        try:
            body = await request.json()
        except Exception as error:  # noqa: BLE001 - clients may send anything
            raise HTTPException(400, "request body must be JSON") from error
        if not isinstance(body, dict):
            raise HTTPException(400, "request body must be an object")

        hint = body.get("model") if isinstance(body.get("model"), str) else None
        try:
            chat_body = gateway_protocols.responses_to_chat(body)
        except gateway_protocols.ProtocolError as error:
            raise HTTPException(400, str(error)) from error
        want_stream = bool(chat_body.pop("stream", False))
        chat_body["model"] = hint or ""

        inst = await pick_instance_async(hint)
        payload = main._normalize_chat_payload(chat_body)
        payload["model"] = str(getattr(inst, "model_path", "") or inst.name)
        # Always ask for usage: both streaming and non-streaming replies are parsed here
        # (`chat_stream_to_responses` / `_aggregate`), so the client's `stream` flag must
        # not decide whether upstream includes it. With the flag wired through, every
        # streamed Responses reply reported `usage: 0`.
        _force_stream(payload, want_stream=False)
        await _fit_payload_before_send(inst, payload)

        release_hold = _hold_resident(inst)
        try:
            client, upstream = await main._open_chat_upstream(inst, payload)
        except BaseException:
            release_hold()
            raise
        close_upstream = _upstream_closer(client, upstream, release_hold)
        model_label = payload["model"]
        if upstream.status_code >= 400:
            try:
                detail = (await upstream.aread()).decode("utf-8", "replace")
            finally:
                await close_upstream()
            return JSONResponse(
                status_code=upstream.status_code,
                content={"error": {"message": detail}},
                headers=_cors_header_dict(request, cfg),
            )

        if want_stream:
            usage_holder: dict[str, Any] = {}

            async def passthrough_responses():
                try:
                    async for chunk in gateway_protocols.chat_stream_to_responses(
                        upstream.aiter_lines(),
                        model=model_label,
                        usage_holder=usage_holder,
                    ):
                        yield chunk
                finally:
                    await close_upstream()

            try:
                record_request(started, method="POST", path="/v1/responses",
                               status=200, model=model_label, stream=True)
                return _LeaseStreamingResponse(
                    passthrough_responses(),
                    on_close=close_upstream,
                    media_type="text/event-stream",
                    headers=_cors_header_dict(request, cfg),
                )
            except BaseException:
                await close_upstream()
                raise

        try:
            answer = await _aggregate(
                client, upstream, started, model_label, on_close=close_upstream
            )
        except BaseException:
            await close_upstream()
            raise
        record_request(started, method="POST", path="/v1/responses",
                       status=200, model=model_label, stream=False)
        return JSONResponse(
            gateway_protocols.chat_to_responses(answer, model=model_label),
            headers=_cors_header_dict(request, cfg),
        )

    @router.post("/v1/messages")
    async def anthropic_messages(request: Request):
        """Anthropic **Messages** API, converted to a chat completion.

        Same reasoning as `/v1/responses`: upstream converts it too, and reusing the one
        data plane is what keeps tools, context fitting and error handling identical
        across protocols. Anthropic clients (Claude Code included) can then point at the
        local model.
        """
        started = time.time()
        cfg = _guard(request)
        import main
        from core import gateway_protocols

        try:
            body = await request.json()
        except Exception as error:  # noqa: BLE001
            raise HTTPException(400, "request body must be JSON") from error
        if not isinstance(body, dict):
            raise HTTPException(400, "request body must be an object")

        hint = body.get("model") if isinstance(body.get("model"), str) else None
        try:
            chat_body = gateway_protocols.anthropic_to_chat(body)
        except gateway_protocols.ProtocolError as error:
            raise HTTPException(400, str(error)) from error
        want_stream = bool(chat_body.pop("stream", False))
        chat_body["model"] = hint or ""

        inst = await pick_instance_async(hint)
        payload = main._normalize_chat_payload(chat_body)
        payload["model"] = str(getattr(inst, "model_path", "") or inst.name)
        # Same reason as `/v1/responses`: the stream converter needs the usage chunk.
        _force_stream(payload, want_stream=False)
        await _fit_payload_before_send(inst, payload)

        release_hold = _hold_resident(inst)
        try:
            client, upstream = await main._open_chat_upstream(inst, payload)
        except BaseException:
            release_hold()
            raise
        close_upstream = _upstream_closer(client, upstream, release_hold)
        model_label = payload["model"]
        if upstream.status_code >= 400:
            try:
                detail = (await upstream.aread()).decode("utf-8", "replace")
            finally:
                await close_upstream()
            return JSONResponse(
                status_code=upstream.status_code,
                content={"type": "error", "error": {"type": "api_error", "message": detail}},
                headers=_cors_header_dict(request, cfg),
            )

        if want_stream:
            usage_holder: dict[str, Any] = {}

            async def passthrough_messages():
                try:
                    async for chunk in gateway_protocols.chat_stream_to_anthropic(
                        upstream.aiter_lines(),
                        model=model_label,
                        usage_holder=usage_holder,
                    ):
                        yield chunk
                finally:
                    await close_upstream()

            try:
                record_request(started, method="POST", path="/v1/messages",
                               status=200, model=model_label, stream=True)
                return _LeaseStreamingResponse(
                    passthrough_messages(),
                    on_close=close_upstream,
                    media_type="text/event-stream",
                    headers=_cors_header_dict(request, cfg),
                )
            except BaseException:
                await close_upstream()
                raise

        try:
            answer = await _aggregate(
                client, upstream, started, model_label, on_close=close_upstream
            )
        except BaseException:
            await close_upstream()
            raise
        record_request(started, method="POST", path="/v1/messages",
                       status=200, model=model_label, stream=False)
        return JSONResponse(
            gateway_protocols.chat_to_anthropic(answer, model=model_label),
            headers=_cors_header_dict(request, cfg),
        )

    @router.post("/v1/embeddings")
    async def embeddings(request: Request):
        """OpenAI **embeddings**, forwarded to an embedding-capable instance.

        `pick_instance` excludes embedding profiles on purpose (they must not appear as
        chat models), so this route resolves its own instance: a profile whose params ask
        for `embeddings`. The reply is passed through unchanged — the shape is already
        OpenAI's.
        """
        started = time.time()
        cfg = _guard(request)

        try:
            body = await request.json()
        except Exception as error:  # noqa: BLE001
            raise HTTPException(400, "request body must be JSON") from error
        if not isinstance(body, dict) or body.get("input") in (None, "", []):
            raise HTTPException(400, "input is required")

        instance = _pick_embedding_instance()
        if instance is None:
            raise HTTPException(
                503,
                "no embedding instance is running; start one with the embedding endpoint enabled",
            )

        from core import llama_services

        try:
            data = await _forward_embeddings(instance, body)
        except llama_services.LlamaServiceError as error:
            record_request(started, method="POST", path="/v1/embeddings",
                           status=503, model=str(body.get("model") or ""), stream=False,
                           error=str(error)[:200])
            raise HTTPException(503, str(error)) from error
        record_request(started, method="POST", path="/v1/embeddings",
                       status=200, model=str(body.get("model") or ""), stream=False)
        return JSONResponse(data, headers=_cors_header_dict(request, cfg))

    @router.post("/v1/chat/completions/input_tokens")
    @router.post("/v1/responses/input_tokens")
    @router.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request):
        """Token counting for the three protocol families, via the instance's `/tokenize`.

        One handler for all three: the count is a property of the text, not of the
        protocol, and each family only differs in where the text lives and what the
        field is called. `chat_proxy` already tokenises this way for context fitting, so
        this is the same measurement the launcher uses to trim history.
        """
        started = time.time()
        cfg = _guard(request)
        from core.chat_proxy import tokenize_text

        path = request.url.path
        try:
            body = await request.json()
        except Exception as error:  # noqa: BLE001
            raise HTTPException(400, "request body must be JSON") from error
        if not isinstance(body, dict):
            raise HTTPException(400, "request body must be an object")

        text = _prompt_text(body, path)
        if not text.strip():
            raise HTTPException(400, "the request carries no text to count")

        hint = body.get("model") if isinstance(body.get("model"), str) else None
        inst = await pick_instance_async(hint)
        total = await tokenize_text(_instance_base(inst), text, inst=inst)
        model_label = str(getattr(inst, "model_path", "") or inst.name)
        record_request(started, method="POST", path=path,
                       status=200, model=model_label, stream=False)
        # Each family names the number differently; sending all three keys keeps every
        # client happy without a per-path response builder.
        return JSONResponse(
            {"input_tokens": total, "total_tokens": total, "tokens": total},
            headers=_cors_header_dict(request, cfg),
        )

    @router.post("/v1/completions")
    async def completions(request: Request):
        """补齐接口：明确告知这是聊天模型网关，不做 legacy 文本补全。"""
        _guard(request)
        raise HTTPException(
            400,
            "this gateway exposes /v1/chat/completions only; "
            "use chat messages instead of a raw prompt",
        )

    return router


def _cors_header_dict(request: Request, cfg: dict[str, Any]) -> dict[str, str]:
    origin = request.headers.get("origin")
    if not origin:
        return {}
    if origin in parse_origins(cfg.get("api_server_cors_origins", "")):
        return {
            "Access-Control-Allow-Origin": origin,
            "Vary": "Origin",
        }
    return {}


async def _aggregate(
    client, upstream, started: float, model_label: str, *, on_close=None
) -> dict[str, Any]:
    """把上游 SSE 聚合成一个非流式 JSON 响应。

    ``tool_calls`` 必须在这里合并而不是丢弃：上游（llama-server）永远以流式
    回答，函数调用的 ``id`` / ``name`` 只出现在第一片 delta 里，参数则被拆成
    多片。非流式客户端（任何标准 OpenAI SDK）只看这一个 JSON，丢掉
    ``tool_calls`` 会让 ``finish_reason: "tool_calls"`` 变成一条没有任何调用
    可执行的空回复。合并规则与 agent 循环共用
    :func:`core.chat_collect.merge_tool_calls`，避免两份实现各自腐化。
    """
    from core.chat_collect import merge_tool_calls

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    finish_reason = None
    usage: dict[str, Any] = {}
    timings: dict[str, Any] = {}
    model_echo = model_label
    try:
        async for line in upstream.aiter_lines():
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                event = json.loads(data)
            except ValueError:
                continue
            if event.get("model"):
                model_echo = event["model"]
            if event.get("usage"):
                usage = event["usage"]
            if isinstance(event.get("timings"), dict):
                # llama-server reports native prefill/decode speed next to
                # usage on the final chunk. A non-streaming OpenAI client
                # never sees SSE, so preserve it at the top level here.
                timings = event["timings"]
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content"):
                    content_parts.append(str(delta["content"]))
                if delta.get("reasoning_content"):
                    reasoning_parts.append(str(delta["reasoning_content"]))
                if isinstance(delta.get("tool_calls"), list):
                    merge_tool_calls(tool_calls, delta["tool_calls"])
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
    finally:
        if on_close is not None:
            await on_close()
        else:
            await upstream.aclose()
            await client.aclose()

    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    if tool_calls:
        message["tool_calls"] = tool_calls
    record_request(started, method="POST", path="/v1/chat/completions",
                   status=200, model=model_echo, stream=False)
    response_body = {
        "id": f"lunarshroud-{int(started * 1000)}",
        "object": "chat.completion",
        "created": int(started),
        "model": model_echo,
        "choices": [
            {"index": 0, "message": message, "finish_reason": finish_reason or "stop"}
        ],
        "usage": usage or {},
    }
    if timings:
        response_body["timings"] = timings
    return response_body


# ---------- 服务生命周期 ----------


class GatewayManager:
    """在启动器的事件循环里托管第二个 uvicorn 服务。

    为什么同一进程内起第二个 uvicorn 而不是另起一个子进程：
    网关要直接调用 ``_open_chat_upstream`` / ``_fit_chat_payload_to_context``
    与进程管理器，跨进程就得再编一套 IPC 把实例状态送过去 —— 那等于把
    "网关看到的是不是真的那份实例列表"变成一个需要同步的新问题。
    """

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._server = None
        self._port: int | None = None
        self.error: str = ""

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, port: int) -> None:
        import uvicorn
        from config import get_config

        await self.stop()
        self.error = ""
        # 空密钥不启动。`apply()` 已经拦过一次，这里再拦一次是因为 `start()`
        # 也可能被直接调用（包括测试），而"服务真的在监听"必须同样受约束：
        # 一个无鉴权的数据面不能因为调用路径不同而出现。
        if not str(get_config().get("api_server_key") or ""):
            self.error = KEY_REQUIRED_MESSAGE
            return
        # **Bind the socket ourselves.** `uvicorn.Server.serve()` calls
        # `sys.exit(3)` from `startup()` when `create_server` fails, and `SystemExit`
        # is a `BaseException` — neither the `except Exception` in the lifespan nor a
        # route-level handler catches it, so a local process holding the configured
        # port took the **whole backend down** (reproduced twice in the 2026-11-23
        # audit: on startup, and via `POST /api/api-server/restart`).
        #
        # Pre-binding turns "port in use" into an `OSError` we can report, which is
        # what the UI already knows how to display.
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((HOST, port))
            sock.listen(128)
            sock.set_inheritable(True)
        except OSError as error:
            self.error = f"could not bind {HOST}:{port} ({error.strerror or error})"
            return

        config = uvicorn.Config(
            create_gateway_app(),
            host=HOST,
            port=port,
            log_level="warning",
            access_log=False,
            use_colors=False,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        self._server = server
        self._port = port
        self._task = asyncio.create_task(
            server.serve(sockets=[sock]), name="lunarshroud-api-server"
        )
        for _ in range(50):
            if server.started:
                return
            if self._task.done():
                break
            await asyncio.sleep(0.04)
        if not server.started:
            self.error = f"could not bind {HOST}:{port} (port in use?)"
            await self.stop()

    async def stop(self) -> None:
        server = self._server
        task = self._task
        self._server = None
        self._task = None
        self._port = None
        if server is None:
            return
        server.should_exit = True
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5)
            except (TimeoutError, asyncio.CancelledError):
                task.cancel()
            except Exception:  # noqa: BLE001 - 关闭路径不抛
                pass

    async def apply(self, cfg: dict[str, Any]) -> None:
        """按当前配置对齐一次（启动/关闭/换端口）。"""
        import main

        if not cfg.get("api_server_enabled"):
            await self.stop()
            return
        # 配置了"开启"但密钥为空：拒绝启动并给出可读原因，而不是退回无鉴权
        # 模式。必须先于"已在运行就跳过"的判断，否则清空密钥后旧服务会继续
        # 监听到下一次重启。
        if not str(cfg.get("api_server_key") or ""):
            self.error = KEY_REQUIRED_MESSAGE
            await self.stop()
            return
        port = int(cfg.get("api_server_port") or 0)
        if port <= 0:
            self.error = "api_server_port is invalid"
            await self.stop()
            return
        if getattr(main, "INSECURE_DEV_MODE", False) and port == getattr(
            main, "LISTENING_PORT", None
        ):
            self.error = "api_server_port must differ from launcher_port"
            await self.stop()
            return
        if self.running and self._port == port:
            return
        await self.start(port)

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "port": self._port,
            "error": self.error,
        }


_manager: GatewayManager | None = None


def gateway_manager() -> GatewayManager:
    global _manager
    if _manager is None:
        _manager = GatewayManager()
    return _manager
