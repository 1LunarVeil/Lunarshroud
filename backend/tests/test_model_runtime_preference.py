"""Per-model runtime preference: remember the build a model actually loads under.

A ternary-quantised GGUF loads under the prism fork and fails instantly under the
main build (`invalid ggml type`). Per-model defaults used to remember only
parameters, so the parameter editor forgot the fork choice, the model library's
"launch now" sent no runtime id and on-demand loading always used the global
default. These tests pin the saved profile, its validation and its use by
residency.
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

AUTH_TOKEN = f"it-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    import config
    import main
    from core import history_store, process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "integration-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client


def test_saved_runtime_id_round_trips_and_is_returned(tmp_path, monkeypatch):
    import config
    from core import config_resolver

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf"

    config_resolver.save_user_defaults(
        model, {"ctx_size": 32768}, runtime_id="rt_fork_12232"
    )

    assert config_resolver.load_user_runtime_id(model) == "rt_fork_12232"
    resolved = config_resolver.resolve_model_defaults(model)
    assert resolved["runtime_id"] == "rt_fork_12232"
    assert resolved["params"]["ctx_size"] == 32768


def test_saving_params_only_keeps_the_remembered_runtime(tmp_path, monkeypatch):
    import config
    from core import config_resolver

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "MiMo.gguf"
    config_resolver.save_user_defaults(model, {"ctx_size": 8192}, runtime_id="rt_main")

    # An older caller / an update that only knows parameters must not wipe it.
    config_resolver.save_user_defaults(model, {"ctx_size": 16384})

    assert config_resolver.load_user_runtime_id(model) == "rt_main"
    resolved = config_resolver.resolve_model_defaults(model)
    assert resolved["runtime_id"] == "rt_main"
    assert resolved["params"]["ctx_size"] == 16384


def test_empty_runtime_id_clears_the_preference(tmp_path, monkeypatch):
    import config
    from core import config_resolver

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "model.gguf"
    config_resolver.save_user_defaults(model, {"ctx_size": 4096}, runtime_id="rt_fork")

    config_resolver.save_user_defaults(model, {"ctx_size": 4096}, runtime_id="")

    assert config_resolver.load_user_runtime_id(model) == ""
    assert config_resolver.resolve_model_defaults(model)["runtime_id"] is None


def test_runtime_id_rejects_non_strings_and_overlong_values(tmp_path, monkeypatch):
    import config
    from core import config_resolver

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "model.gguf"
    with pytest.raises(ValueError):
        config_resolver.save_user_defaults(model, {}, runtime_id=123)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        config_resolver.save_user_defaults(model, {}, runtime_id="r" * 500)


def test_clearing_defaults_drops_the_runtime_preference(tmp_path, monkeypatch):
    import config
    from core import config_resolver

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "model.gguf"
    config_resolver.save_user_defaults(model, {"ctx_size": 4096}, runtime_id="rt_fork")

    config_resolver.clear_user_defaults(model)

    assert config_resolver.load_user_runtime_id(model) == ""
    assert config_resolver.resolve_model_defaults(model)["runtime_id"] is None


def test_put_route_persists_runtime_id_and_preserves_it_when_omitted(api_client):
    model = "C:/models/example.gguf"

    response = api_client.put(
        "/api/models/defaults",
        json={
            "model": model,
            "params": {"ctx_size": 32768},
            "runtime_id": "rt_fork_12232",
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["runtime_id"] == "rt_fork_12232"

    # A PUT that predates the field (no runtime_id key) keeps what was saved.
    response = api_client.put(
        "/api/models/defaults",
        json={"model": model, "params": {"ctx_size": 16384}},
    )
    assert response.status_code == 200, response.text
    assert response.json()["runtime_id"] == "rt_fork_12232"

    bad = api_client.put(
        "/api/models/defaults",
        json={"model": model, "params": {}, "runtime_id": 5},
    )
    assert bad.status_code == 400

    cleared = api_client.put(
        "/api/models/defaults",
        json={"model": model, "params": {}, "runtime_id": ""},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["runtime_id"] is None


def test_residency_resolves_the_runtime_remembered_for_the_model(monkeypatch, tmp_path):
    import config
    import main
    from core import config_resolver, model_residency

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "Ternary-Bonsai-2.5-27B-PTQ1_0.gguf"
    config_resolver.save_user_defaults(model, {"ctx_size": 32768}, runtime_id="rt_fork")

    seen = {}

    def fake_runtime_for_launch(runtime_id=None, *, fallback=False):
        seen["runtime_id"] = runtime_id
        seen["fallback"] = fallback
        return "rt_fork", "CUDA · fork", r"D:\tools\fork\llama-server.exe"

    monkeypatch.setattr(main, "_runtime_for_launch", fake_runtime_for_launch)

    runtime_id, _label, server_path = model_residency._runtime_for_model(model)

    assert seen == {"runtime_id": "rt_fork", "fallback": True}
    assert runtime_id == "rt_fork"
    assert server_path.endswith("llama-server.exe")


def test_residency_uses_the_default_runtime_when_the_model_remembers_none(
    monkeypatch, tmp_path
):
    import config
    import main
    from core import model_residency

    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    model = tmp_path / "plain.gguf"
    seen = {}

    def fake_runtime_for_launch(runtime_id=None, *, fallback=False):
        seen["runtime_id"] = runtime_id
        return "rt_default", "CUDA · main", r"D:\tools\main\llama-server.exe"

    monkeypatch.setattr(main, "_runtime_for_launch", fake_runtime_for_launch)

    model_residency._runtime_for_model(model)

    assert seen["runtime_id"] is None
