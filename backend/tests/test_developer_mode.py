"""Developer mode: the gate, the admin client, and the reasoning-effort override.

Three things are pinned here, each because it can fail **silently**:

* the routes must refuse while `developer_mode` is off (a page left open would keep
  working otherwise, and the mode would be a UI convention rather than a gate);
* `/props`-derived values must degrade to "unknown" — never to "none" — when the build
  does not answer, because an empty option list would look like "this model has no
  valid values";
* a running instance's template is what decides which `reasoning_effort` values are
  offered; the static list is a superset and offering a rejected value earns a 400.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from core import llama_admin, param_schema  # noqa: E402


def _config(monkeypatch, **overrides) -> None:
    cfg = {**config.DEFAULT_CONFIG, **overrides}
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setattr(config, "load_config", lambda *a, **k: dict(cfg))
    monkeypatch.setattr(config, "_config", None)


class _Response:
    def __init__(self, payload, status: int = 200):
        self.status_code = status
        self._payload = payload

    @property
    def text(self):
        return "" if self._payload is None else str(self._payload)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class _Client:
    def __init__(self, response):
        self._response = response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, **kwargs):  # noqa: ARG002
        return self._response

    def post(self, url, json=None, **kwargs):  # noqa: ARG002
        return self._response


# ========== 网关之外的第二道门：developer_mode ==========


def test_developer_routes_refuse_while_the_mode_is_off(monkeypatch):
    """关着时必须 403，且文案说得清"去设置里打开"。"""
    from fastapi import HTTPException

    _config(monkeypatch, developer_mode=False)
    from api import developer

    with pytest.raises(HTTPException) as error:
        developer._require_developer()
    assert error.value.status_code == 403
    assert "developer mode is off" in str(error.value.detail)


def test_developer_routes_open_when_the_mode_is_on(monkeypatch):
    _config(monkeypatch, developer_mode=True)
    from api import developer

    developer._require_developer()  # must not raise


# ========== /props 派生的值：读不到就是 None，不是空 ==========


def test_reasoning_efforts_returns_none_when_the_build_does_not_answer(monkeypatch):
    monkeypatch.setattr(llama_admin, "_get_json", lambda *a, **k: {})
    assert llama_admin.reasoning_efforts("http://127.0.0.1:9") is None

    monkeypatch.setattr(llama_admin, "_get_json", lambda *a, **k: {"chat_template_caps": {}})
    assert llama_admin.reasoning_efforts("http://127.0.0.1:9") is None


def test_reasoning_efforts_reads_the_template_capability(monkeypatch):
    caps = {"reasoning_effort_levels": ["low", "medium", "high"], "reasoning_effort_rejected": []}
    monkeypatch.setattr(
        llama_admin, "_get_json", lambda *a, **k: {"chat_template_caps": caps}
    )
    base = "http://127.0.0.1:9"

    assert llama_admin.reasoning_efforts(base) == ["low", "medium", "high"]
    assert llama_admin.rejected_efforts(base) == set()


def test_rejected_values_are_reported_separately(monkeypatch):
    caps = {"reasoning_effort_levels": ["low", "high"], "reasoning_effort_rejected": ["xhigh"]}
    monkeypatch.setattr(
        llama_admin, "_get_json", lambda *a, **k: {"chat_template_caps": caps}
    )

    assert llama_admin.rejected_efforts("http://127.0.0.1:9") == {"xhigh"}


def test_a_build_without_slots_reports_none_not_an_error(monkeypatch):
    monkeypatch.setattr(
        llama_admin, "_get_json", lambda *a, **k: _Response(None, 501)
    )
    assert llama_admin.slots("http://127.0.0.1:9") is None


def test_slots_keeps_only_the_fields_the_page_renders(monkeypatch):
    monkeypatch.setattr(
        llama_admin,
        "_get_json",
        lambda *a, **k: [
            {"id": 0, "is_processing": True, "n_ctx": 4096, "n_past": 12, "params": {"huge": "x"}},
        ],
    )
    rows = llama_admin.slots("http://127.0.0.1:9")

    assert rows == [
        {"id": 0, "is_processing": True, "n_ctx": 4096, "n_past": 12, "id_task": None, "timings": None}
    ]
    assert "params" not in rows[0], "the page does not render sampling params; do not ship them"


# ========== reasoning_effort 的选项由运行中的模板决定 ==========


def test_the_static_list_is_used_when_nothing_is_running():
    assert param_schema.runtime_option_override(None) == {}


def test_a_running_template_narrows_the_effort_options(monkeypatch):
    """模板只认 low/high 时，编辑器不该继续提供 minimal/medium/xhigh/max。

    上游对不支持的值回 400，所以多给一个选项就是让用户手动制造一次失败。
    """
    caps = {"reasoning_effort_levels": ["low", "high"], "reasoning_effort_rejected": ["xhigh"]}
    monkeypatch.setattr(
        llama_admin, "_get_json", lambda *a, **k: {"chat_template_caps": caps}
    )

    overrides = param_schema.runtime_option_override("http://127.0.0.1:9")

    assert overrides == {"reasoning_effort": ["default", "low", "high"]}


def test_an_unreadable_probe_leaves_the_static_list_alone(monkeypatch):
    """探测失败（连不上/没这个构建）时不能把选项清空。"""
    def explode(*args, **kwargs):
        raise llama_admin.LlamaServiceError("unreachable")

    monkeypatch.setattr(llama_admin, "_get_json", explode)

    assert param_schema.runtime_option_override("http://127.0.0.1:9") == {}


def test_the_schema_payload_actually_uses_the_override(monkeypatch):
    """**调用点**门禁：纯函数写对但没接进 schema 时，界面什么都不会变。

    这条是本仓库明确踩过的坑（纯函数全绿、退回调用点也全绿）。所以断言的是
    `get_schema_for_frontend` 输出的 `options`，不是那个 helper 的返回值。
    """
    caps = {"reasoning_effort_levels": ["low", "high"], "reasoning_effort_rejected": []}
    monkeypatch.setattr(
        llama_admin, "_get_json", lambda *a, **k: {"chat_template_caps": caps}
    )

    payload = param_schema.get_schema_for_frontend(None, "http://127.0.0.1:9")
    effort = next(p for p in payload["params"] if p["key"] == "reasoning_effort")

    assert effort["options"] == ["default", "low", "high"], (
        "the schema must narrow reasoning_effort to what the running template accepts"
    )


def test_the_schema_keeps_the_static_list_without_a_running_instance():
    payload = param_schema.get_schema_for_frontend(None, None)
    effort = next(p for p in payload["params"] if p["key"] == "reasoning_effort")

    assert effort["options"] == ["default", "minimal", "low", "medium", "high", "xhigh", "max"]
