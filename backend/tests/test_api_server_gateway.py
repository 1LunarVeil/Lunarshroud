"""本地 API 服务（OpenAI 兼容网关）的契约测试。

这些断言钉住的是"网关对外承诺的形状"，而不是实现细节：

* 关掉时必须 503（不是 404）—— 客户端据此能给出"去设置里打开"的提示；
* 密钥为空时不校验、非空时必须 401 —— 这是网关唯一的鉴权面；
* 跨域来源必须显式配置，空清单只放行不带 Origin 的本机调用；
* ``/v1/models`` 只列运行中的实例（不是全部历史实例）；
* 转发必须复用原生 Chat 的整形链路，而不是另写一份；
* 请求日志不含任何密钥材料，且管理接口不回传密钥本身。

测试里出现的"密钥"全部用 ``secrets.token_hex`` 运行时生成：它们是本次进程内
的临时字符串，不是凭据。写成字面量会让密钥扫描器每轮都报一次"硬编码凭据"，
而断言的语义完全不变（网关只比字符串）。
"""
from __future__ import annotations

import asyncio
import json
import secrets
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from api import gateway  # noqa: E402
from core.process_manager import AUXILIARY_INSTANCE_PREFIXES  # noqa: E402

# 运行期生成，仅存在于本测试进程。
TEST_KEY = "k-" + secrets.token_hex(12)
OTHER_KEY = "k-" + secrets.token_hex(12)


class FakeInstance:
    """与真实 ``Instance`` **同形**的替身。

    早先这里手动设了 `self.model_path = model`，而真实 dataclass 只有
    `params["model"]`（`model_path` 是从它派生的属性）。于是网关里
    `getattr(inst, "model_path", "")` 在真实对象上永远拿到空串，测试却全绿
    —— 典型的假绿。现在替身只保留真实字段，并按同样的方式派生属性。
    """

    def __init__(self, inst_id="i1", name="demo", model="D:/models/demo.gguf", port=8080, status="running"):
        self.id = inst_id
        self.name = name
        self.port = port
        self.status = status
        self.params = {"model": model}
        self.argv = []
        self.started_at = "2026-11-02T00:00:00"
        # The real `Instance` exposes the listener address as an attribute; the
        # embedding forwarder reads it through `chat_proxy.upstream_base`.
        self.host = "127.0.0.1"

    @property
    def model_path(self) -> str:
        """与 `process_manager.Instance.model_path` 同一份派生逻辑。"""
        return str(self.params.get("model") or "")

    @property
    def is_serving_model(self) -> bool:
        # The real prefix list, not a copy of it. A hard-coded "[KB] " here let a
        # `[TTS] ` speech service into this gateway's model list as soon as that
        # prefix was added — the drift the real property's docstring warns about.
        return (
            not (self.params.get("embeddings") or self.params.get("rerank"))
            and not str(self.name or "").startswith(AUXILIARY_INSTANCE_PREFIXES)
        )


class FakePM:
    def __init__(self, instances):
        self._instances = instances

    def list_instances(self):
        return list(self._instances)


def _use_config(monkeypatch, tmp_path, **overrides):
    """把配置指向临时文件，并叠加本轮需要的键。

    ``config.get_config()`` 返回的是模块级单例（``config._config``），所以只
    patch ``load_config`` 是不够的 —— 单例一旦在别的测试里建好，这里读到的
    还是上一轮的字典。直接替换单例才能让每条测试彼此隔离。
    """
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    merged = {**config.DEFAULT_CONFIG, **overrides}
    monkeypatch.setattr(config, "DEFAULT_CONFIG", merged)
    monkeypatch.setattr(config, "load_config", lambda *a, **k: dict(merged))
    monkeypatch.setattr(config, "_config", dict(merged), raising=False)
    return merged


@pytest.fixture(autouse=True)
def _reset_log():
    gateway.REQUEST_LOG.clear()
    yield
    gateway.REQUEST_LOG.clear()


def _patch_pm(monkeypatch, instances):
    import main

    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM(instances))


def _client():
    return TestClient(gateway.create_gateway_app())


def test_disabled_gateway_answers_503_not_404(monkeypatch, tmp_path):
    """关掉时必须是 503：路由存在、服务没开。404 会让客户端以为地址写错。"""
    _use_config(monkeypatch, tmp_path, api_server_enabled=False)
    response = _client().get("/v1/models")
    assert response.status_code == 503
    assert "disabled" in response.json()["detail"].lower()


def test_empty_key_refuses_to_serve(monkeypatch, tmp_path):
    """空密钥 = 拒绝服务，**不是**"仅本机、不校验"。

    这条断言在 2026-12 被有意反转：旧测试钉住的是"空密钥放行"，而那正是
    审计 finding 1。网关把用户的对话数据交给调用方，Windows 回环端口又不按
    用户隔离，所以空密钥只能意味着"服务不可用"。改成 503 也保证客户端能
    区分"配置缺失"与"凭据错误"。
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key="")
    _patch_pm(monkeypatch, [FakeInstance()])
    response = _client().get("/v1/models")
    assert response.status_code == 503
    assert "api_server_key" in response.json()["detail"]


def test_non_empty_key_rejects_missing_or_wrong_bearer(monkeypatch, tmp_path):
    """密钥非空时：无头 401、错头 401、对头 200。

    三条都要断言：只验"无头 401"的话，把校验写成"永远 401"也能过。
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])
    client = _client()

    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/models", headers={"Authorization": "Bearer nope"}).status_code == 401
    ok = client.get("/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"})
    assert ok.status_code == 200


def test_x_api_key_header_is_also_accepted(monkeypatch, tmp_path):
    """``x-api-key`` 是另一种常见写法，必须同样生效。"""
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])
    response = _client().get("/v1/models", headers={"x-api-key": TEST_KEY})
    assert response.status_code == 200


def test_an_empty_key_cannot_be_bypassed_with_any_bearer(monkeypatch, tmp_path):
    """带着任意 Bearer 也不能绕过"空密钥 = 不服务"。

    旧版本把空密钥当成不校验，于是任何头都能通过；现在先看配置是否可用，
    再看头。两条断言都要在，否则"永远 401/503"也能让第一条测试变绿。
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key="")
    _patch_pm(monkeypatch, [FakeInstance()])
    for headers in ({}, {"Authorization": "Bearer anything"}, {"x-api-key": "anything"}):
        assert _client().get("/v1/models", headers=headers).status_code == 503


def test_cross_origin_without_allowlist_is_refused(monkeypatch, tmp_path):
    """空清单只放行不带 Origin 的本机调用。

    网关把用户的对话数据交出去，一个随便的网页不该能读它。这条与
    "空清单 = 放行所有"是两个相反的默认，所以必须有测试钉住选的是哪个。
    """
    _use_config(
        monkeypatch,
        tmp_path,
        api_server_enabled=True,
        api_server_key=TEST_KEY,
        api_server_cors_origins="",
    )
    _patch_pm(monkeypatch, [FakeInstance()])
    response = _client().get(
        "/v1/models",
        headers={"Origin": "https://evil.example", "Authorization": f"Bearer {TEST_KEY}"},
    )
    assert response.status_code == 403
    assert "cross-origin" in response.json()["detail"].lower()


def test_listed_origin_is_echoed_back(monkeypatch, tmp_path):
    _use_config(
        monkeypatch,
        tmp_path,
        api_server_enabled=True,
        api_server_key=TEST_KEY,
        api_server_cors_origins="https://app.local, http://localhost:3000",
    )
    _patch_pm(monkeypatch, [FakeInstance()])
    response = _client().get(
        "/v1/models",
        headers={"Origin": "http://localhost:3000", "Authorization": f"Bearer {TEST_KEY}"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_models_lists_only_running_instances(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(
        monkeypatch,
        [
            FakeInstance(inst_id="run", model="D:/m/a.gguf", status="running"),
            FakeInstance(inst_id="dead", model="D:/m/b.gguf", status="stopped"),
        ],
    )
    data = _client().get(
        "/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"}
    ).json()["data"]
    assert [item["id"] for item in data] == ["D:/m/a.gguf"]


def test_the_admin_model_list_uses_the_same_filter_as_v1_models(monkeypatch, tmp_path):
    """`/api/api-server/status` 的 models 必须与 `/v1/models` 同一口径。

    实测不一致：admin 只按 `RUNNING` 过滤，于是 `[TTS]`/`[KB]`/embedding 实例出现在
    ServingPage 的"可调用模型"里，而网关的 `/v1/models` 排除它们——页面承诺了一个
    真正调用时会 404 的模型。
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    tts = FakeInstance(inst_id="tts", name="[TTS] tts", model="D:/m/tts.gguf", status="running")
    emb = FakeInstance(inst_id="emb", model="D:/m/emb.gguf", status="running")
    # The marking the real instance carries, so `is_serving_model` excludes it.
    emb.params["embeddings"] = True
    _patch_pm(
        monkeypatch,
        [FakeInstance(inst_id="chat", model="D:/m/chat.gguf", status="running"), tts, emb],
    )

    from api import api_server_admin

    status = asyncio.run(api_server_admin.api_api_server_status())
    admin_ids = {row["instance_id"] for row in status["models"]}
    gateway_ids = {
        item.get("lunar", {}).get("instance_id")
        for item in _client()
        .get("/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"})
        .json()["data"]
    }

    assert admin_ids == gateway_ids == {"chat"}


def test_pick_instance_reports_ambiguity_instead_of_guessing(monkeypatch):
    """两个同名运行实例 + 能命中两者的 hint → 400，而不是随便挑一个。

    静默挑错模型比报错更难查：调用方会拿到另一份模型的回答却完全不知道。
    """
    _patch_pm(
        monkeypatch,
        [
            FakeInstance(inst_id="a", model="D:/m/same.gguf", port=8081),
            FakeInstance(inst_id="b", model="E:/m/same.gguf", port=8082),
        ],
    )
    with pytest.raises(Exception) as error:
        gateway.pick_instance("same.gguf")
    assert "ambiguous" in str(getattr(error.value, "detail", ""))


def test_pick_instance_without_hint_uses_the_only_running_instance(monkeypatch):
    _patch_pm(monkeypatch, [FakeInstance(inst_id="only")])
    assert gateway.pick_instance(None).id == "only"


def test_chat_completions_normalizes_through_the_shared_chat_pipeline(monkeypatch, tmp_path):
    """转发必须走 ``_normalize_chat_payload`` / ``_fit_chat_payload_to_context``。

    网关若自己拼 payload，就会绕过字段白名单、图片 data URL 校验与上下文裁剪
    —— 那是三份各自会腐化的实现。这里用 monkeypatch 观测真实调用。
    """
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])
    seen: dict = {}

    def fake_normalize(body):
        seen["normalized"] = body
        return {"model": "placeholder", "messages": body.get("messages", []), "stream": False}

    async def fake_fit(inst, payload):
        seen["fitted"] = True
        return 0

    class FakeUpstream:
        status_code = 200

        async def aiter_lines(self):
            for chunk in (
                'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":null}]}',
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ):
                yield chunk

        async def aclose(self):
            return None

    class FakeClient:
        async def aclose(self):
            return None

    async def fake_open(inst, payload):
        seen["payload"] = payload
        return FakeClient(), FakeUpstream()

    monkeypatch.setattr(main, "_normalize_chat_payload", fake_normalize)
    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
    )
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "hi"
    assert seen["fitted"] is True
    assert seen["payload"]["stream"] is True, "上游必须永远用流式（聚合在网关侧）"
    assert seen["payload"]["model"] == "D:/models/demo.gguf"


def test_request_log_records_calls_but_never_the_key(monkeypatch, tmp_path):
    """请求日志是诊断视图：记形状，不记凭据。"""
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])
    _client().get("/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"})
    entries = gateway.REQUEST_LOG.snapshot()
    assert entries, "a gateway call should be recorded"
    text = repr(entries)
    assert TEST_KEY not in text
    assert "api_server_key" not in text
    assert all(set(entry) >= {"at", "method", "path", "status", "ms"} for entry in entries)


def test_admin_status_never_returns_the_key(monkeypatch, tmp_path):
    """管理接口只报"是否已设置"，不回传密钥本身。"""
    from api import api_server_admin

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=OTHER_KEY)
    _patch_pm(monkeypatch, [])
    payload = asyncio.run(api_server_admin.api_api_server_status())
    assert payload["key_configured"] is True
    assert OTHER_KEY not in repr(payload)


def test_model_routing_works_on_a_real_instance_shape(monkeypatch):
    """网关必须能在**真实 Instance 形状**上按模型名路由。

    2026-11-02 实测缺陷：`Instance` 没有 `model_path` 属性（只有
    `params["model"]` + `to_dict()` 派生键），网关的
    `getattr(inst, "model_path", "")` 永远拿到空串 ——
    `/v1/models` 返回空 id、按模型名 `pick_instance` 一律 404。
    当时的测试没抓到，是因为 FakeInstance 手动设了 `model_path`
    （替身形状 ≠ 真实对象）。这条测试用真实 `Instance` 构造，堵住那个缺口。
    """
    import main
    from core.process_manager import Instance, InstanceStatus

    real = Instance(
        id="real-1",
        name="Qwen3.5-4B",
        preset_id=None,
        preset_name=None,
        params={"model": "D:/models/Qwen3.5-4B-Q4_K_M.gguf", "port": 8080},
        argv=[],
        command_string="",
    )
    real.status = InstanceStatus.RUNNING
    real.port = 8080
    real.host = "127.0.0.1"
    monkeypatch.setattr(main, "get_process_manager", lambda: FakePM([real]))

    # 属性本身必须存在且等于 params["model"]。
    assert real.model_path == "D:/models/Qwen3.5-4B-Q4_K_M.gguf"

    # 精确路径能命中
    assert gateway.pick_instance("D:/models/Qwen3.5-4B-Q4_K_M.gguf").id == "real-1"
    # 只给文件名也能命中
    assert gateway.pick_instance("Qwen3.5-4B-Q4_K_M.gguf").id == "real-1"


def test_embedding_instances_are_not_offered_as_chat_models(monkeypatch, tmp_path):
    """embedding / rerank 实例不得出现在 /v1/models，也不得被路由选中。

    它们也是 llama-server，但 `/v1/chat/completions` 会 400；把它们当可对话
    模型暴露出去，用户只会看到一个无法解释的失败。
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    embedding = FakeInstance(inst_id="emb", model="D:/m/embed.gguf", status="running")
    embedding.params["embeddings"] = True
    _patch_pm(
        monkeypatch,
        [
            FakeInstance(inst_id="chat", model="D:/m/chat.gguf", status="running"),
            embedding,
            # 托管前缀标记的服务：知识库，以及 2.3.1 加入的语音
            FakeInstance(
                inst_id="kb", name="[KB] Embedding", model="D:/m/kb.gguf", status="running"
            ),
            FakeInstance(
                inst_id="tts", name="[TTS] tts.gguf", model="D:/m/tts.gguf", status="running"
            ),
        ],
    )
    data = _client().get(
        "/v1/models", headers={"Authorization": f"Bearer {TEST_KEY}"}
    ).json()["data"]
    ids = [item["id"] for item in data]
    assert ids == ["D:/m/chat.gguf"], f"non-chat instances leaked into /v1/models: {ids}"

    # 按 embedding 的名字去请求，必须 404 而不是路由过去
    with pytest.raises(Exception) as error:
        gateway.pick_instance("embed.gguf")
    assert "no running instance" in str(getattr(error.value, "detail", ""))


def test_recipes_never_embed_a_key_literal(monkeypatch, tmp_path):
    """接入片段会被贴进聊天与 issue：它们只能引用环境变量。"""
    from api import api_server_admin

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=OTHER_KEY)
    payload = asyncio.run(api_server_admin.api_api_server_recipes())
    text = repr(payload)
    assert OTHER_KEY not in text
    assert api_server_admin.KEY_ENV_VAR in text


# ---------------------------------------------------------------------------
# 2026-11-23 engine audit: gateway lifecycle and body budget.
# ---------------------------------------------------------------------------


def test_a_busy_port_is_reported_instead_of_killing_the_process(monkeypatch, tmp_path):
    """H1: uvicorn's `serve()` calls `sys.exit(3)` on a bind failure.

    `SystemExit` is a `BaseException`, so neither the lifespan's `except Exception`
    nor a route handler caught it: holding the configured port took the **whole
    backend down**, both at startup and via `POST /api/api-server/restart`. The
    manager now pre-binds the socket, turning the failure into a reportable `error`.
    """
    import socket

    from api import gateway

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)

    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    holder.listen(1)
    port = holder.getsockname()[1]
    try:
        manager = gateway.GatewayManager()
        # Reaching the assertion at all is the point: before the fix this raised
        # SystemExit(3) and took the test process with it.
        asyncio.run(manager.start(port))
        assert manager.running is False
        assert "could not bind" in manager.error
        asyncio.run(manager.stop())
    finally:
        holder.close()


def test_the_gateway_refuses_an_oversized_body(monkeypatch, tmp_path):
    """F6: the data plane had no body limit at all.

    A 10 MB body was fully parsed, and a 10-million-character `model` string was
    stored verbatim in the 200-entry request log and served by every
    `GET /api/api-server/logs` poll.
    """
    from api import gateway

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    client = TestClient(gateway.create_gateway_app())

    oversized = {
        "model": "m",
        "messages": [
            {"role": "user", "content": "x" * (gateway.GATEWAY_MAX_BODY_BYTES + 1024)}
        ],
    }
    response = client.post("/v1/chat/completions", json=oversized)
    assert response.status_code == 413
    assert "too large" in response.text


def test_gateway_manager_refuses_to_start_when_the_key_is_empty(monkeypatch, tmp_path):
    """配置了"开启"但密钥为空时，服务不能启动（审计 finding 1）。

    只把数据面请求改成 503 还不够：端口若照常监听，状态页会显示"运行中"，
    用户看不到真正原因。`apply()` 与 `start()` 两层都必须拒绝，因为
    `start()` 也可能被直接调用。
    """
    import socket

    from api import gateway

    cfg = _use_config(
        monkeypatch, tmp_path, api_server_enabled=True, api_server_key=""
    )
    manager = gateway.GatewayManager()
    asyncio.run(manager.apply(cfg))
    assert manager.running is False
    assert "api_server_key" in manager.error

    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    direct = gateway.GatewayManager()
    asyncio.run(direct.start(port))
    try:
        assert direct.running is False
        assert "api_server_key" in direct.error
    finally:
        asyncio.run(direct.stop())


def test_the_request_log_bounds_attacker_controlled_fields(monkeypatch, tmp_path):
    """F6: `model` is echoed from the request body into a polled log."""
    from api import gateway

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    gateway.record_request(
        time.time(),
        method="POST",
        path="/v1/chat/completions",
        status=200,
        model="m" * 1_000_000,
        stream=False,
        error="e" * 1_000_000,
    )
    entry = gateway.REQUEST_LOG.snapshot()[-1]
    assert len(entry["model"]) <= gateway.LOG_FIELD_CHARS
    assert len(entry["error"]) <= gateway.LOG_FIELD_CHARS
    assert len(entry["path"]) <= gateway.LOG_FIELD_CHARS


# ---------------------------------------------------------------------------
# Tool calls on the non-streaming path.
# ---------------------------------------------------------------------------

# The exact chunks llama-server sends for one function call: `id`/`name` arrive
# once, `arguments` is split in the middle of the JSON string. This is the shape
# a standard OpenAI SDK posts `stream: false` for.
_TOOL_CALL_EVENTS = [
    {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_abc123",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": ""},
                        }
                    ]
                },
                "finish_reason": None,
            }
        ]
    },
    {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {"index": 0, "function": {"arguments": '{"city":'}}
                    ]
                },
                "finish_reason": None,
            }
        ]
    },
    {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {"index": 0, "function": {"arguments": '"Paris"}'}}
                    ]
                },
                "finish_reason": None,
            }
        ]
    },
    {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
]


def _sse_lines(events):
    return ["data: " + json.dumps(event) for event in events] + ["data: [DONE]"]


def _open_fake_upstream(monkeypatch, upstream):
    import main

    async def fake_open(inst, payload):
        return _FakeClient(), upstream

    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)


class _FakeClient:
    async def aclose(self):
        return None


def test_non_streaming_response_preserves_tool_calls(monkeypatch, tmp_path):
    """Regression: the SSE aggregation dropped `tool_calls` entirely.

    The gateway always talks to llama-server over SSE and re-assembles a JSON
    response when the client asked for ``stream: false``. The old aggregation
    only copied ``content``/``reasoning_content``, so a function-calling reply
    came back with ``finish_reason: "tool_calls"`` and **no calls to execute** —
    every non-streaming OpenAI client was broken while streaming (pi) worked.
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])

    class FakeUpstream:
        status_code = 200

        async def aiter_lines(self):
            for line in _sse_lines(_TOOL_CALL_EVENTS):
                yield line

        async def aclose(self):
            return None

    _open_fake_upstream(monkeypatch, FakeUpstream())

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={
            "model": "demo.gguf",
            "messages": [{"role": "user", "content": "weather in Paris?"}],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "parameters": {"type": "object", "properties": {}},
                    },
                }
            ],
        },
    )

    assert response.status_code == 200
    choice = response.json()["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    # Verbatim: id, type and the reassembled function name/arguments must match
    # what the upstream streamed, split fragments joined back together.
    assert choice["message"] == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_abc123",
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"city":"Paris"}',
                },
            }
        ],
    }


def test_streaming_response_is_still_an_unmodified_passthrough(monkeypatch, tmp_path):
    """The streaming path must stay byte-for-byte: pi depends on it.

    Fixing the aggregation must not route streaming through the new merge code —
    that would re-serialise SSE and change ids/timestamps clients already parse.
    """
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])

    raw = ("\n\n".join(_sse_lines(_TOOL_CALL_EVENTS)) + "\n\n").encode("utf-8")

    class FakeUpstream:
        status_code = 200

        async def aiter_bytes(self):
            yield raw

        async def aclose(self):
            return None

    _open_fake_upstream(monkeypatch, FakeUpstream())

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={
            "model": "demo.gguf",
            "messages": [{"role": "user", "content": "weather in Paris?"}],
            "stream": True,
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.content == raw


# ========== 追加协议：Responses / Anthropic / embeddings ==========
#
# 每条都走**真实网关 app**，只替换上游响应，所以它验证的是"转换接进了路由"，
# 不是"转换函数自己算得对"（后者在 test_gateway_protocols.py）。


def _aggregate_upstream(*, content="hello", finish="stop", tool_calls=None):
    """An upstream that streams a single chat chunk, so `_aggregate` yields a reply."""

    class FakeUpstream:
        status_code = 200

        async def aiter_lines(self):
            delta = {"content": content} if content else {}
            if tool_calls:
                delta["tool_calls"] = tool_calls
            yield "data: " + json.dumps(
                {"choices": [{"delta": delta, "finish_reason": None}]}
            )
            yield "data: " + json.dumps(
                {"choices": [{"delta": {}, "finish_reason": finish}]}
            )
            yield "data: [DONE]"

        async def aclose(self):
            return None

    return FakeUpstream()


def _patch_chat_pipeline(monkeypatch, upstream):
    """Everything the new routes reuse from the chat path, stubbed at the seam."""
    import main

    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    monkeypatch.setattr(
        main,
        "_normalize_chat_payload",
        lambda body: {**body, "stream": False},
    )

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    _open_fake_upstream(monkeypatch, upstream)


def test_responses_route_converts_and_shapes_the_reply(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    seen: dict = {}

    def capture(body):
        seen["body"] = body
        return {**body, "stream": False}

    import main

    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    monkeypatch.setattr(main, "_normalize_chat_payload", capture)
    _open_fake_upstream(monkeypatch, _aggregate_upstream(content="okk"))

    response = _client().post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"input": "say ok", "instructions": "be terse"},
    )

    assert response.status_code == 200, response.text
    # The conversion reached the shared pipeline with the instruction as a system turn.
    assert seen["body"]["messages"] == [
        {"role": "system", "content": "be terse"},
        {"role": "user", "content": "say ok"},
    ]
    shaped = response.json()
    assert shaped["object"] == "response"
    assert shaped["output_text"] == "okk"


def test_the_anthropic_route_returns_an_anthropic_shaped_message(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    seen: dict = {}

    def capture(body):
        seen["body"] = body
        return {**body, "stream": False}

    import main

    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    monkeypatch.setattr(main, "_normalize_chat_payload", capture)
    _open_fake_upstream(monkeypatch, _aggregate_upstream(content="bonjour"))

    response = _client().post(
        "/v1/messages",
        headers={"x-api-key": TEST_KEY},
        json={
            "model": "demo.gguf",
            "max_tokens": 64,
            "system": "be terse",
            "messages": [{"role": "user", "content": "salut"}],
        },
    )

    assert response.status_code == 200, response.text
    assert seen["body"]["messages"][0] == {"role": "system", "content": "be terse"}
    assert seen["body"]["max_tokens"] == 64
    shaped = response.json()
    assert shaped["type"] == "message"
    assert shaped["content"] == [{"type": "text", "text": "bonjour"}]


def test_an_empty_responses_input_is_a_400_with_the_openai_error_shape(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])

    response = _client().post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"input": ""},
    )

    assert response.status_code == 400
    body = response.json()
    # Both shapes: `error.message` for OpenAI clients, `detail` for everything else.
    assert "input" in body["error"]["message"]
    assert body["detail"] == body["error"]["message"]


def test_embeddings_needs_an_embedding_instance(monkeypatch, tmp_path):
    """没有 embedding 实例时是 503 且说明原因，不是 404 也不是空数组。"""
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/chat.gguf")])

    response = _client().post(
        "/v1/embeddings",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"input": "hello"},
    )

    assert response.status_code == 503
    assert "embedding instance" in response.json()["detail"]


def test_embeddings_forwards_to_the_embedding_instance(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    embedding = FakeInstance(inst_id="emb", model="D:/m/emb.gguf")
    embedding.params["embeddings"] = True
    _patch_pm(monkeypatch, [embedding])
    seen: dict = {}

    async def fake_forward(instance, body):
        seen.update(instance=instance, body=body)
        return {"data": [{"index": 0, "embedding": [0.1]}], "model": "emb"}

    monkeypatch.setattr(gateway, "_forward_embeddings", fake_forward)

    response = _client().post(
        "/v1/embeddings",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"input": "hello", "model": "emb"},
    )

    assert response.status_code == 200, response.text
    assert seen["instance"].id == "emb"
    assert seen["body"]["input"] == "hello"
    assert response.json()["data"][0]["embedding"] == [0.1]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/chat/completions/input_tokens", {"messages": [{"role": "user", "content": "hello"}]}),
        ("/v1/responses/input_tokens", {"input": "hello"}),
        ("/v1/messages/count_tokens", {"messages": [{"role": "user", "content": "hello"}]}),
    ],
)
def test_each_protocol_family_has_a_token_count_route(monkeypatch, tmp_path, path, body):
    """三条路径都读同一个分词器；字段位置不同是唯一差别。"""
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    seen: dict = {}

    from core import chat_proxy

    async def fake_tokenize(base, text, *, inst=None):  # noqa: ARG001
        seen["text"] = text
        seen["inst"] = inst
        return 7

    monkeypatch.setattr(chat_proxy, "tokenize_text", fake_tokenize)

    response = _client().post(
        path, headers={"Authorization": f"Bearer {TEST_KEY}"}, json=body
    )

    assert response.status_code == 200, response.text
    assert seen["text"] == "hello"
    assert seen["inst"] is not None
    assert seen["inst"].model_path == "D:/m/demo.gguf"
    payload = response.json()
    assert payload["input_tokens"] == payload["tokens"] == 7


def test_a_token_count_with_no_text_is_a_400(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance()])

    response = _client().post(
        "/v1/chat/completions/input_tokens",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"messages": []},
    )

    assert response.status_code == 400
    assert "no text" in response.json()["detail"]


# ---------------------------------------------------------------------------
# 2026-12-29 audit: tool chains on the extra protocols, fit rejection and
# residency-lease release on every exit path.
# ---------------------------------------------------------------------------


def _track_residency(monkeypatch):
    from core import model_residency

    calls = {"begin": 0, "end": 0}
    monkeypatch.setattr(
        model_residency,
        "begin_use",
        lambda instance_id: calls.__setitem__("begin", calls["begin"] + 1),
    )
    monkeypatch.setattr(
        model_residency,
        "end_use",
        lambda instance_id: calls.__setitem__("end", calls["end"] + 1),
    )
    return calls


def _parse_frames(text: str) -> list[dict]:
    frames = []
    for block in text.split("\n\n"):
        event_name = None
        payload = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                payload += line[5:].strip()
        if payload:
            frames.append({"event": event_name, "data": json.loads(payload)})
    return frames


def test_responses_route_accepts_flat_tools_and_forwards_function_history(monkeypatch, tmp_path):
    """The real `_normalize_chat_payload` must accept what Responses clients send."""
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    seen: dict = {}

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        seen["payload"] = payload
        return _FakeClient(), _aggregate_upstream(content="done")

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    tools = [
        {
            "type": "function",
            "name": "get_weather",
            "description": "weather",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        }
    ]
    response = _client().post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={
            "model": "demo.gguf",
            "input": [
                {"type": "message", "role": "user", "content": "weather?"},
                {
                    "type": "function_call",
                    "call_id": "call_1",
                    "name": "get_weather",
                    "arguments": '{"city":"Beijing"}',
                },
                {"type": "function_call_output", "call_id": "call_1", "output": "sunny"},
            ],
            "tools": tools,
            "tool_choice": {"type": "function", "name": "get_weather"},
        },
    )

    assert response.status_code == 200, response.text
    payload = seen["payload"]
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "weather",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
            },
        }
    ]
    assert payload["tool_choice"] == {
        "type": "function",
        "function": {"name": "get_weather"},
    }
    messages = payload["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "tool"]
    assistant = messages[1]
    assert assistant["tool_calls"][0]["id"] == "call_1"
    assert assistant["tool_calls"][0]["function"]["name"] == "get_weather"
    assert json.loads(assistant["tool_calls"][0]["function"]["arguments"]) == {"city": "Beijing"}
    assert messages[2] == {"role": "tool", "tool_call_id": "call_1", "content": "sunny"}
    assert response.json()["output_text"] == "done"


def test_responses_route_shapes_non_streaming_tool_calls_as_function_call_items(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_chat_pipeline(
        monkeypatch,
        _aggregate_upstream(
            content="",
            finish="tool_calls",
            tool_calls=[
                {
                    "index": 0,
                    "id": "call_abc123",
                    "type": "function",
                    "function": {
                        "name": "get_weather",
                        "arguments": '{"city":"Paris"}',
                    },
                }
            ],
        ),
    )

    response = _client().post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={
            "model": "demo.gguf",
            "input": "weather in Paris?",
            "tools": [{"type": "function", "name": "get_weather", "parameters": {}}],
        },
    )

    assert response.status_code == 200, response.text
    shaped = response.json()
    assert [item["type"] for item in shaped["output"]] == ["function_call"]
    item = shaped["output"][0]
    assert item["call_id"] == "call_abc123"
    assert item["name"] == "get_weather"
    assert item["arguments"] == '{"city":"Paris"}'
    assert shaped["output_text"] == ""


def test_anthropic_route_forwards_tool_history_and_tool_use_reply(monkeypatch, tmp_path):
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    seen: dict = {}

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        seen["payload"] = payload
        return _FakeClient(), _aggregate_upstream(content="done")

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)
    response = _client().post(
        "/v1/messages",
        headers={"x-api-key": TEST_KEY},
        json={
            "model": "demo.gguf",
            "max_tokens": 64,
            "messages": [
                {"role": "user", "content": "weather?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "checking"},
                        {
                            "type": "tool_use",
                            "id": "toolu_1",
                            "name": "get_weather",
                            "input": {"city": "Beijing"},
                        },
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                            "content": "sunny",
                        }
                    ],
                },
            ],
            "tools": [
                {
                    "name": "get_weather",
                    "description": "weather",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
            "tool_choice": {"type": "tool", "name": "get_weather"},
        },
    )

    assert response.status_code == 200, response.text
    payload = seen["payload"]
    messages = payload["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "tool"]
    assistant = messages[1]
    assert assistant["content"] == "checking"
    call = assistant["tool_calls"][0]
    assert call["id"] == "toolu_1"
    assert call["function"]["name"] == "get_weather"
    assert json.loads(call["function"]["arguments"]) == {"city": "Beijing"}
    assert messages[2] == {
        "role": "tool",
        "tool_call_id": "toolu_1",
        "content": "sunny",
    }
    assert payload["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "weather",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    assert payload["tool_choice"] == {
        "type": "function",
        "function": {"name": "get_weather"},
    }


def test_anthropic_route_shapes_non_streaming_tool_calls_as_tool_use_blocks(monkeypatch, tmp_path):
    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_chat_pipeline(
        monkeypatch,
        _aggregate_upstream(
            content="",
            finish="tool_calls",
            tool_calls=[
                {
                    "index": 0,
                    "id": "call_abc123",
                    "type": "function",
                    "function": {"name": "get_weather", "arguments": '{"city":"Paris"}'},
                }
            ],
        ),
    )

    response = _client().post(
        "/v1/messages",
        headers={"x-api-key": TEST_KEY},
        json={
            "model": "demo.gguf",
            "max_tokens": 64,
            "messages": [{"role": "user", "content": "weather in Paris?"}],
            "tools": [{"name": "get_weather", "input_schema": {"type": "object"}}],
        },
    )

    assert response.status_code == 200, response.text
    shaped = response.json()
    assert shaped["stop_reason"] == "tool_use"
    assert shaped["content"][0]["type"] == "tool_use"
    assert shaped["content"][0]["name"] == "get_weather"
    assert shaped["content"][0]["input"] == {"city": "Paris"}


class _TrackingClient:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


class _TrackingUpstream:
    def __init__(self, lines=None, error=None):
        self.status_code = 200
        self.lines = lines or []
        self.error = error
        self.closed = False

    async def aiter_lines(self):
        for line in self.lines:
            yield line
        if self.error is not None:
            raise self.error

    async def aiter_bytes(self):
        for line in self.lines:
            yield (line + "\n").encode("utf-8")
        if self.error is not None:
            raise self.error

    async def aclose(self):
        self.closed = True


def test_responses_stream_emits_tool_events_and_releases_the_lease(monkeypatch, tmp_path):
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    calls = _track_residency(monkeypatch)
    upstream = _TrackingUpstream(lines=_sse_lines(_TOOL_CALL_EVENTS))
    client_obj = _TrackingClient()

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        return client_obj, upstream

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/responses",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"model": "demo.gguf", "input": "weather in Paris?", "stream": True},
    )

    assert response.status_code == 200, response.text
    frames = _parse_frames(response.text)
    names = [frame["event"] for frame in frames]
    assert "response.function_call_arguments.delta" in names
    assert "response.function_call_arguments.done" in names
    assert names[-1] == "response.completed"
    final = frames[-1]["data"]["response"]
    assert [item["type"] for item in final["output"]] == ["function_call"]
    assert final["output"][0]["call_id"] == "call_abc123"
    assert calls == {"begin": 1, "end": 1}
    assert upstream.closed is True
    assert client_obj.closed is True


def test_anthropic_stream_emits_tool_use_events_and_releases_the_lease(monkeypatch, tmp_path):
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    calls = _track_residency(monkeypatch)
    upstream = _TrackingUpstream(lines=_sse_lines(_TOOL_CALL_EVENTS))
    client_obj = _TrackingClient()

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        return client_obj, upstream

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/messages",
        headers={"x-api-key": TEST_KEY},
        json={
            "model": "demo.gguf",
            "max_tokens": 64,
            "stream": True,
            "messages": [{"role": "user", "content": "weather in Paris?"}],
        },
    )

    assert response.status_code == 200, response.text
    frames = _parse_frames(response.text)
    starts = [frame for frame in frames if frame["event"] == "content_block_start"]
    assert len(starts) == 1
    block = starts[0]["data"]["content_block"]
    assert block == {
        "type": "tool_use",
        "id": "call_abc123",
        "name": "get_weather",
        "input": {},
    }
    deltas = [frame for frame in frames if frame["event"] == "content_block_delta"]
    assert [delta["data"]["delta"] for delta in deltas] == [
        {"type": "input_json_delta", "partial_json": '{"city":"Paris"}'}
    ]
    delta_msg = [frame for frame in frames if frame["event"] == "message_delta"]
    assert delta_msg[-1]["data"]["delta"]["stop_reason"] == "tool_use"
    assert calls == {"begin": 1, "end": 1}
    assert upstream.closed is True
    assert client_obj.closed is True


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/v1/chat/completions",
            {"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
        ),
        ("/v1/responses", {"model": "demo.gguf", "input": "hello"}),
        (
            "/v1/messages",
            {
                "model": "demo.gguf",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hello"}],
            },
        ),
    ],
)
def test_unfittable_prompt_is_rejected_before_upstream_on_every_generation_route(
    monkeypatch, tmp_path, path, body
):
    import main
    from fastapi import HTTPException

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    called = {"open": 0}

    async def fake_fit(inst, payload):  # noqa: ARG001
        raise HTTPException(
            400,
            "this prompt alone needs about 5000 tokens but the context window is 2048",
        )

    async def fake_open(inst, payload):  # noqa: ARG001
        called["open"] += 1
        raise AssertionError("the upstream must not receive an over-window payload")

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        path,
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json=body,
    )

    assert response.status_code == 400, response.text
    assert "context window" in response.json()["detail"]
    assert called["open"] == 0


def test_gateway_ignores_only_an_expected_precheck_transport_error(monkeypatch, tmp_path):
    """Real fit wraps a tokenizer ConnectError as 502; best-effort must continue.

    `chat_proxy.fit_payload_to_context.count_text` translates the /tokenize
    transport failure into `HTTPException(502, "could not measure…")`. The gateway
    must recognize that pre-check failure (not just a raw `httpx` error) and still
    forward the request, while leaving deterministic 400s rejected.
    """
    import httpx
    import main
    from core import chat_proxy

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    instance = FakeInstance(model="D:/m/demo.gguf")
    instance.params["ctx_size"] = 4096
    _patch_pm(monkeypatch, [instance])
    seen = {"open": 0}

    async def tokenizer_unreachable(client, base, inst, text):  # noqa: ARG001
        raise httpx.ConnectError("tokenizer endpoint is unreachable")

    async def context_from_params(client, base, inst, *, fallback=0):  # noqa: ARG001
        return fallback

    async def fake_open(inst, payload):  # noqa: ARG001
        seen["open"] += 1
        return _FakeClient(), _aggregate_upstream(content="ok")

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", tokenizer_unreachable)
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", context_from_params)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "ok"
    assert seen["open"] == 1


def test_gateway_still_rejects_a_real_fit_400_after_token_measurement(monkeypatch, tmp_path):
    """A deterministic over-window 400 from the real fit path must still be returned."""
    import main
    from core import chat_proxy

    _use_config(
        monkeypatch,
        tmp_path,
        api_server_enabled=True,
        api_server_key=TEST_KEY,
        context_compress_model="",
    )
    instance = FakeInstance(model="D:/m/demo.gguf")
    instance.params["ctx_size"] = 4096
    _patch_pm(monkeypatch, [instance])
    called = {"open": 0}

    async def huge_token_count(client, base, inst, text):  # noqa: ARG001
        return 1_000_000

    async def context_from_params(client, base, inst, *, fallback=0):  # noqa: ARG001
        return fallback

    async def fake_open(inst, payload):  # noqa: ARG001
        called["open"] += 1
        raise AssertionError("the upstream must not receive an over-window payload")

    monkeypatch.setattr(chat_proxy, "count_chat_tokens", huge_token_count)
    monkeypatch.setattr(chat_proxy, "read_instance_context_size", context_from_params)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={
            "model": "demo.gguf",
            "max_tokens": 16,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )

    assert response.status_code == 400, response.text
    assert "context window" in response.json()["detail"]
    assert called["open"] == 0


def test_gateway_does_not_swallow_an_unrelated_fit_502(monkeypatch, tmp_path):
    """Only named pre-check measurement failures are best-effort, not every 502."""
    import main
    from fastapi import HTTPException

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    called = {"open": 0}

    async def unrelated_fit(inst, payload):  # noqa: ARG001
        raise HTTPException(502, "llama-server unreachable: connection refused")

    async def fake_open(inst, payload):  # noqa: ARG001
        called["open"] += 1
        raise AssertionError("an unrelated 502 must propagate before the upstream call")

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", unrelated_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json={"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
    )

    assert response.status_code == 502, response.text
    assert "unreachable" in response.json()["detail"]
    assert called["open"] == 0


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/v1/chat/completions",
            {"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
        ),
        ("/v1/responses", {"model": "demo.gguf", "input": "hello"}),
        (
            "/v1/messages",
            {
                "model": "demo.gguf",
                "max_tokens": 16,
                "messages": [{"role": "user", "content": "hello"}],
            },
        ),
    ],
)
def test_upstream_connect_failure_releases_the_residency_lease(monkeypatch, tmp_path, path, body):
    import main
    from fastapi import HTTPException

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    calls = _track_residency(monkeypatch)

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        raise HTTPException(502, "llama-server unreachable")

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    response = _client().post(
        path,
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json=body,
    )

    assert response.status_code == 502, response.text
    assert calls == {"begin": 1, "end": 1}


@pytest.mark.parametrize(
    ("path", "body"),
    [
        (
            "/v1/chat/completions",
            {
                "model": "demo.gguf",
                "stream": True,
                "messages": [{"role": "user", "content": "hello"}],
            },
        ),
        ("/v1/responses", {"model": "demo.gguf", "input": "hello", "stream": True}),
        (
            "/v1/messages",
            {
                "model": "demo.gguf",
                "max_tokens": 16,
                "stream": True,
                "messages": [{"role": "user", "content": "hello"}],
            },
        ),
    ],
)
def test_streaming_upstream_failure_still_releases_the_lease(monkeypatch, tmp_path, path, body):
    import main

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    _patch_pm(monkeypatch, [FakeInstance(model="D:/m/demo.gguf")])
    calls = _track_residency(monkeypatch)
    upstream = _TrackingUpstream(
        lines=['data: {"choices":[{"delta":{"content":"hi"}}]}'],
        error=RuntimeError("upstream dropped the connection"),
    )
    client_obj = _TrackingClient()

    async def fake_fit(inst, payload):  # noqa: ARG001
        return 0

    async def fake_open(inst, payload):  # noqa: ARG001
        return client_obj, upstream

    monkeypatch.setattr(main, "_fit_chat_payload_to_context", fake_fit)
    monkeypatch.setattr(main, "_open_chat_upstream", fake_open)

    client = TestClient(gateway.create_gateway_app(), raise_server_exceptions=False)
    client.post(
        path,
        headers={"Authorization": f"Bearer {TEST_KEY}"},
        json=body,
    )

    assert calls == {"begin": 1, "end": 1}
    assert upstream.closed is True
    assert client_obj.closed is True


def test_pick_instance_matches_running_model_across_case_and_slash_style(monkeypatch):
    """Windows paths are case- and slash-insensitive; residency must not be consulted."""
    import config
    from core import model_residency

    instance = FakeInstance(
        inst_id="real",
        model="D:/Models/Qwen3.5-4B-Q4_K_M.gguf",
        port=8081,
    )
    _patch_pm(monkeypatch, [instance])
    merged = {**config.DEFAULT_CONFIG, "resident_max": 0}
    monkeypatch.setattr(config, "_config", dict(merged), raising=False)
    monkeypatch.setattr(config, "get_config", lambda *a, **k: dict(merged), raising=False)

    def _unexpected_acquire(hint):
        raise AssertionError(f"running model should be reused; acquire({hint!r}) was called")

    monkeypatch.setattr(model_residency, "acquire", _unexpected_acquire)

    assert gateway.pick_instance(r"d:\models\qwen3.5-4b-q4_k_m.gguf").id == "real"
    assert gateway.pick_instance("qwen3.5-4B-q4_k_m.GGUF").id == "real"


def test_token_count_and_embeddings_forward_the_instance_api_key(monkeypatch, tmp_path):
    """Both loopback calls must carry the instance's Bearer key, like chat does."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    _use_config(monkeypatch, tmp_path, api_server_enabled=True, api_server_key=TEST_KEY)
    instance_key = "i-" + secrets.token_hex(12)
    seen: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib handler naming
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8") or "{}")
            except ValueError:
                parsed = {}
            seen.append(
                {
                    "path": self.path,
                    "authorization": self.headers.get("authorization"),
                    "body": parsed,
                }
            )
            if self.path == "/tokenize":
                payload = {"tokens": [1, 2, 3]}
            elif self.path == "/v1/embeddings":
                payload = {"data": [{"index": 0, "embedding": [0.25]}], "model": "emb"}
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A002 - stdlib override
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        chat = FakeInstance(inst_id="chat", model="D:/m/demo.gguf", port=port)
        chat.params["api_key"] = instance_key
        embedding = FakeInstance(inst_id="emb", model="D:/m/emb.gguf", port=port)
        embedding.params["embeddings"] = True
        embedding.params["api_key"] = instance_key
        _patch_pm(monkeypatch, [chat, embedding])

        client = _client()
        tokens_response = client.post(
            "/v1/chat/completions/input_tokens",
            headers={"Authorization": f"Bearer {TEST_KEY}"},
            json={"model": "demo.gguf", "messages": [{"role": "user", "content": "hello"}]},
        )
        assert tokens_response.status_code == 200, tokens_response.text
        assert tokens_response.json()["tokens"] == 3

        embeddings_response = client.post(
            "/v1/embeddings",
            headers={"Authorization": f"Bearer {TEST_KEY}"},
            json={"model": "emb", "input": "hello"},
        )
        assert embeddings_response.status_code == 200, embeddings_response.text
        assert embeddings_response.json()["data"][0]["embedding"] == [0.25]

        assert [entry["path"] for entry in seen] == ["/tokenize", "/v1/embeddings"]
        assert all(entry["authorization"] == f"Bearer {instance_key}" for entry in seen)
        assert seen[1]["body"]["input"] == "hello"
    finally:
        server.shutdown()
        server.server_close()
