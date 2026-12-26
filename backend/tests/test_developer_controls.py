"""P1 developer mode: raw request capture, LoRA launch args, safe overrides."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from api import developer  # noqa: E402
from core import developer_log, param_builder, param_schema  # noqa: E402
from core.process_manager import Instance, InstanceStatus, ProcessManager  # noqa: E402


def _config(monkeypatch, **overrides) -> None:
    cfg = {**config.DEFAULT_CONFIG, **overrides}
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setattr(config, "load_config", lambda *a, **k: dict(cfg))
    monkeypatch.setattr(config, "_config", None)


@pytest.fixture(autouse=True)
def _clean_debug_log():
    developer_log.DEBUG_REQUEST_LOG.clear()
    yield
    developer_log.DEBUG_REQUEST_LOG.clear()


class _DummyInstance:
    def __init__(self, instance_id="old", **kwargs):
        self.id = instance_id
        self.name = kwargs.get("name", "demo")
        self.params = kwargs.get("params", {"model": "m.gguf", "port": 0})
        self.argv = kwargs.get("argv", ["llama-server", "m.gguf"])
        self.port = kwargs.get("port", 9999)
        self.status = kwargs.get("status", "running")
        self.is_serving_model = kwargs.get("is_serving_model", True)
        self.model_path = self.params.get("model", "")

    def to_dict(self):
        return {"id": self.id, "params": self.params}


class _DummyNew:
    def to_dict(self):
        return {"id": "new", "status": "running"}


# ========== full request capture ==========


def test_capture_request_redacts_secrets_and_respects_developer_gate(monkeypatch):
    payload = {
        "model": "m",
        "max_tokens": 64,
        "api_key": "top-secret",
        "nested": {"Authorization": "Bearer abc.def.ghi", "client_secret": "s3cr3t"},
        "messages": [{"role": "user", "content": "use sk-1234567890abcdef please"}],
        "url": "https://example.test/hook?token=shh&x=1",
        "prompt_tokens": 12,
    }
    _config(monkeypatch, developer_mode=False)
    assert developer_log.capture_request(
        source="gateway", method="POST", path="/v1/chat/completions", body=payload
    ) is None
    assert developer_log.DEBUG_REQUEST_LOG.snapshot() == []

    _config(monkeypatch, developer_mode=True)
    entry = developer_log.capture_request(
        source="gateway", method="POST", path="/v1/chat/completions", body=payload, status=200, duration_ms=7
    )
    assert entry is not None
    body = entry["body"]
    assert body["max_tokens"] == 64
    assert body["prompt_tokens"] == 12
    assert body["api_key"] == "[REDACTED]"
    assert body["nested"]["Authorization"] == "[REDACTED]"
    assert body["nested"]["client_secret"] == "[REDACTED]"
    rendered = json.dumps(body)
    assert "top-secret" not in rendered
    assert "abc.def.ghi" not in rendered
    assert "sk-1234567890abcdef" not in rendered
    assert "token=shh" not in rendered
    assert entry["source"] == "gateway" and entry["status"] == 200 and entry["ms"] == 7


def test_capture_ring_is_bounded_and_large_bodies_become_previews(monkeypatch):
    _config(monkeypatch, developer_mode=True)
    ring = developer_log.DebugRequestLog(capacity=2)
    for index in range(3):
        ring.append({"source": "chat", "body": {"n": index}})
    rows = ring.snapshot()
    assert [row["body"]["n"] for row in rows] == [2, 1]  # newest first, only last two
    assert rows[0]["seq"] > rows[1]["seq"]
    assert ring.snapshot(source="gateway") == []

    entry = developer_log.capture_request(
        source="chat", method="POST", path="/api/instances/x/chat/completions",
        body={"messages": [{"role": "user", "content": "x" * 50_000}]},
    )
    assert entry["truncated"] is True
    assert entry["body"]["_truncated"] is True
    assert len(entry["body"]["preview"]) == developer_log.DEBUG_BODY_CHARS
    assert entry["body_chars"] > developer_log.DEBUG_BODY_CHARS


def test_gateway_middleware_records_redacted_bodies_with_status(monkeypatch):
    _config(monkeypatch, developer_mode=True)
    from api import gateway

    app = gateway.create_gateway_app()
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            json={"model": "m", "api_key": "secret-value", "messages": [{"role": "user", "content": "hi"}]},
        )
    rows = developer_log.DEBUG_REQUEST_LOG.snapshot(source="gateway")
    assert rows, "gateway middleware did not capture the request"
    assert rows[0]["path"] == "/v1/chat/completions"
    assert rows[0]["status"] == response.status_code
    assert rows[0]["body"]["api_key"] == "[REDACTED]"
    assert rows[0]["body"]["messages"][0]["content"] == "hi"

    _config(monkeypatch, developer_mode=False)
    with TestClient(app) as client:
        client.post("/v1/chat/completions", json={"model": "m"})
    assert len(developer_log.DEBUG_REQUEST_LOG.snapshot(source="gateway")) == 1


def test_developer_request_routes_are_gated_and_clearable(monkeypatch):
    app = FastAPI()
    app.include_router(developer.router)
    _config(monkeypatch, developer_mode=False)
    with TestClient(app) as client:
        assert client.get("/api/developer/requests").status_code == 403
        assert client.delete("/api/developer/requests").status_code == 403

    _config(monkeypatch, developer_mode=True)
    developer_log.capture_request(source="chat", method="POST", path="/api/chat", body={"q": "hi"})
    with TestClient(app) as client:
        listed = client.get("/api/developer/requests?limit=10")
        assert listed.status_code == 200
        data = listed.json()
        assert data["capacity"] == developer_log.DEBUG_REQUEST_CAPACITY
        assert data["entries"][0]["source"] == "chat"
        assert data["entries"][0]["body"] == {"q": "hi"}
        cleared = client.delete("/api/developer/requests")
        assert cleared.status_code == 200 and cleared.json() == {"cleared": True}
        assert client.get("/api/developer/requests").json()["entries"] == []


def test_chat_proxy_captures_the_incoming_body_before_it_is_mutated(monkeypatch):
    _config(monkeypatch, developer_mode=True)
    import main
    from api import chat as chat_api

    running = _DummyInstance(instance_id="chat-1", name="chat", status=InstanceStatus.RUNNING)

    class Manager:
        def get_instance(self, instance_id):
            return running if instance_id == running.id else None

    monkeypatch.setattr(main, "get_process_manager", lambda: Manager())

    def stop_after_capture(_body):
        raise RuntimeError("stop after capture")

    monkeypatch.setattr(main, "_normalize_chat_payload", stop_after_capture)
    body = {"model": "m", "api_key": "secret-chat", "messages": [{"role": "user", "content": "hello"}]}
    with pytest.raises(RuntimeError, match="stop after capture"):
        asyncio.run(chat_api.api_instance_chat_completions(running.id, body))
    rows = developer_log.DEBUG_REQUEST_LOG.snapshot(source="chat")
    assert len(rows) == 1
    assert rows[0]["path"] == "/api/instances/chat-1/chat/completions"
    assert rows[0]["instance_id"] == "chat-1"
    assert rows[0]["body"]["api_key"] == "[REDACTED]"
    assert rows[0]["body"]["messages"][0]["content"] == "hello"


# ========== safe launch overrides / metrics / LoRA ==========


def test_clean_overrides_accepts_only_schema_keys_and_normalises_lora():
    cleaned = developer._clean_overrides({"lora": "a.gguf, b.gguf", "metrics": True, "extra_args": "--x"})
    assert cleaned["lora"] == ["a.gguf", "b.gguf"]
    assert cleaned["metrics"] is True
    with pytest.raises(HTTPException) as error:
        developer._clean_overrides({"not_a_parameter": 1})
    assert error.value.status_code == 400 and "unknown launch parameter" in error.value.detail
    with pytest.raises(HTTPException):
        developer._clean_overrides({})
    with pytest.raises(HTTPException):
        developer._clean_overrides({"lora_scaled": ["a"]})


def test_metrics_url_uses_the_running_argv_not_just_the_requested_flag():
    enabled = _DummyInstance(argv=["llama-server", "--metrics"], port=8123, params={"metrics": True})
    assert developer._metrics_url(enabled) == "http://127.0.0.1:8123/metrics"
    requested_but_not_emitted = _DummyInstance(argv=["llama-server"], port=8123, params={"metrics": True})
    assert developer._metrics_url(requested_but_not_emitted) is None
    off = _DummyInstance(argv=["llama-server"], port=8123, params={"metrics": False})
    assert developer._metrics_url(off) is None


def test_developer_launch_route_passes_overrides_and_records_history(monkeypatch):
    _config(monkeypatch, developer_mode=True)
    _config(monkeypatch, developer_mode=True)
    old = _DummyInstance()
    calls = []

    class Manager:
        def get_instance(self, instance_id):
            return old if instance_id == old.id else None

        def restart_instance(self, instance_id, *, on_launched=None, params_overrides=None):
            calls.append((instance_id, on_launched, params_overrides))
            return _DummyNew()

    import main

    marker = object()
    monkeypatch.setattr(main, "get_process_manager", lambda: Manager())
    monkeypatch.setattr(main, "_record_launch_history", marker)
    result = asyncio.run(
        developer.api_developer_launch(old.id, {"overrides": {"metrics": True, "extra_args": "--verbose"}})
    )
    assert result == {"id": "new", "status": "running"}
    assert calls == [(old.id, marker, {"metrics": True, "extra_args": "--verbose"})]


def test_lora_adapter_add_and_remove_edit_launch_params(monkeypatch, tmp_path):
    _config(monkeypatch, developer_mode=True)
    adapter = tmp_path / "new.gguf"
    adapter.write_bytes(b"GGUF")
    old = tmp_path / "old.gguf"
    scaled = tmp_path / "scaled.gguf"
    inst = _DummyInstance(params={"lora": [str(old)], "lora_scaled": f"{scaled}:0.4"})
    captured = []

    async def fake_relaunch(instance_id, overrides):
        captured.append((instance_id, overrides))
        return _DummyNew()

    monkeypatch.setattr(developer, "_instance_or_404", lambda instance_id: inst)
    monkeypatch.setattr(developer, "_relaunch_instance", fake_relaunch)

    added = asyncio.run(
        developer.api_developer_lora_adapter(inst.id, {"action": "add", "path": str(adapter)})
    )
    assert added == {"id": "new", "status": "running"}
    assert captured[-1][1]["lora"] == [str(old), str(adapter)]

    asyncio.run(developer.api_developer_lora_adapter(inst.id, {"action": "remove", "path": str(old)}))
    assert captured[-1][1] == {"lora": []}
    asyncio.run(developer.api_developer_lora_adapter(inst.id, {"action": "remove", "path": str(scaled)}))
    assert captured[-1][1] == {"lora_scaled": ""}
    with pytest.raises(HTTPException) as error:
        asyncio.run(developer.api_developer_lora_adapter(inst.id, {"action": "remove", "path": str(tmp_path / "never.gguf")}))
    assert error.value.status_code == 400


def test_lora_schema_params_emit_the_upstream_flags_in_order():
    params = {
        **param_schema.get_default_params(),
        "model": "D:/m.gguf",
        "lora": ["D:/l/a.gguf", "D:/l/b.gguf"],
        "lora_scaled": "D:/l/c.gguf:0.4",
        "metrics": True,
        "extra_args": "--verbose",
    }
    argv = param_builder.build_argv(params, "llama-server.exe")
    assert argv[argv.index("--lora") + 1] == "D:/l/a.gguf,D:/l/b.gguf"
    assert argv[argv.index("--lora-scaled") + 1] == "D:/l/c.gguf:0.4"
    assert "--metrics" in argv
    assert argv[-1] == "--verbose"
    assert param_schema.PARAM_DEFINITIONS[-1].key == "extra_args"


# ========== ProcessManager: validate overrides before stopping ==========


def _pm_with_running_instance(monkeypatch):
    pm = ProcessManager()
    old = Instance(
        id="old", name="demo", preset_id=None, preset_name=None,
        params={"model": "m.gguf", "metrics": False, "port": 9000},
        argv=["llama-server", "-m", "m.gguf", "--port", "9000"],
        command_string="llama-server -m m.gguf --port 9000",
        status=InstanceStatus.RUNNING, port=9000, chain_root="old",
    )
    pm._instances[old.id] = old
    events = []
    def fake_validate(params, path):
        events.append(("validate", dict(params)))
        if params.get("lora") == ["missing.gguf"]:
            raise FileNotFoundError("adapter not found: missing.gguf")
        return path
    def fake_stop(target, force=False):
        events.append(("stop", target.id))
        target.status = InstanceStatus.STOPPED
        return target
    def fake_start(**kwargs):
        events.append(("start", dict(kwargs["params"]), kwargs.get("restarted_from")))
        new = Instance(
            id="new", name=kwargs["name"], preset_id=kwargs.get("preset_id"), preset_name=kwargs.get("preset_name"),
            params=dict(kwargs["params"]), argv=["llama-server"], command_string="llama-server",
            status=InstanceStatus.RUNNING, restarted_from=kwargs.get("restarted_from"),
            chain_root=kwargs.get("chain_root"),
        )
        pm._instances[new.id] = new
        if kwargs.get("on_launched"):
            kwargs["on_launched"](new)
        return new
    monkeypatch.setattr(pm, "_validate_start", fake_validate)
    monkeypatch.setattr(pm, "_stop_instance_locked", fake_stop)
    monkeypatch.setattr(pm, "start_instance", fake_start)
    return pm, old, events


def test_restart_with_params_overrides_validates_then_replaces_generation(monkeypatch):
    pm, old, events = _pm_with_running_instance(monkeypatch)
    recorded = []
    new = pm.restart_instance(old.id, on_launched=recorded.append, params_overrides={"metrics": True})
    assert new.id == "new" and new.restarted_from == "old" and new.chain_root == "old"
    assert new.params["metrics"] is True
    assert [event[0] for event in events] == ["validate", "stop", "start"]
    assert events[2][1]["metrics"] is True
    assert old.params["metrics"] is False  # the old snapshot is not mutated
    assert len(recorded) == 1 and recorded[0].id == "new"


def test_restart_with_invalid_override_keeps_the_running_instance(monkeypatch):
    pm, old, events = _pm_with_running_instance(monkeypatch)
    with pytest.raises(FileNotFoundError):
        pm.restart_instance(old.id, params_overrides={"lora": ["missing.gguf"]})
    assert [event[0] for event in events] == ["validate"]
    assert old.status == InstanceStatus.RUNNING
    assert old.id in pm._instances
