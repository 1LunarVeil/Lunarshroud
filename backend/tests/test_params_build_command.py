"""`POST /api/params/build-command` must enforce the same extra_args rules as start.

The preview used to accept `--host` / `--port` in `extra_args` with HTTP 200 while
`POST /api/instances` rejected the same params with 400. The shown command must be
the one that can actually be launched (AGENTS §2.3 / §2.59).
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from gguf_fixtures import kv_str, kv_u32, tensor, write_gguf

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

AUTH_TOKEN = f"build-{secrets.token_hex(16)}"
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
    monkeypatch.setattr(main, "SESSION_ID", "build-command-preview")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)

    with TestClient(main.app, headers=AUTH_HEADERS) as client:
        yield client


@pytest.mark.parametrize(
    "snippet",
    [
        "--host 0.0.0.0",
        "--host=0.0.0.0",
        "--port 19999",
        "--api-key leaked",
        "--path C:/Windows",
        "--cors-origins *",
        "--cache-prompt --port 19999",
    ],
)
def test_build_command_rejects_launcher_managed_flags_in_extra_args(api_client, snippet):
    response = api_client.post(
        "/api/params/build-command",
        json={"params": {"model": "D:/preview-model.gguf", "extra_args": snippet}},
    )

    assert response.status_code == 400
    assert "launcher-managed flags" in response.json()["error"]


def test_build_command_rejects_too_many_extra_args(api_client):
    from core.process_manager import MAX_EXTRA_ARG_TOKENS

    too_many = " ".join(f"--opt{i}" for i in range(MAX_EXTRA_ARG_TOKENS + 1))
    response = api_client.post(
        "/api/params/build-command",
        json={"params": {"model": "D:/preview-model.gguf", "extra_args": too_many}},
    )

    assert response.status_code == 400
    assert "too many extra arguments" in response.json()["error"]


@pytest.mark.parametrize("snippet", ["-c -5", "-ngl banana", "--fit maybe"])
def test_build_command_rejects_invalid_managed_override_values(api_client, snippet):
    """Allowed last-wins overrides still need valid values in the preview."""
    response = api_client.post(
        "/api/params/build-command",
        json={"params": {"model": "D:/preview-model.gguf", "extra_args": snippet}},
    )

    assert response.status_code == 400


def test_build_command_rejects_an_unreadable_api_key_file(api_client, tmp_path):
    missing = tmp_path / "missing.key"
    response = api_client.post(
        "/api/params/build-command",
        json={
            "params": {
                "model": "D:/preview-model.gguf",
                "extra_args": f'--api-key-file "{missing}"',
            }
        },
    )

    assert response.status_code == 400
    assert "--api-key-file" in response.json()["error"]


def test_build_command_still_accepts_a_normal_snippet(api_client):
    response = api_client.post(
        "/api/params/build-command",
        json={
            "params": {
                "model": "D:/preview-model.gguf",
                "extra_args": "--cache-prompt --mmproj D:/models/mmproj.gguf",
            }
        },
    )

    assert response.status_code == 200
    assert "--cache-prompt" in response.json()["argv"]


def _preview_model(tmp_path):
    """Tiny GGUF whose metadata produces a ~4 GiB KV term at ctx=32768."""
    return write_gguf(
        tmp_path / "preview.gguf",
        kvs=[
            kv_str("general.architecture", "qwen35"),
            kv_u32("qwen35.context_length", 262144),
            kv_u32("qwen35.block_count", 32),
            kv_u32("qwen35.embedding_length", 2048),
            kv_u32("qwen35.attention.head_count", 32),
            kv_u32("qwen35.attention.head_count_kv", 4),
            kv_u32("qwen35.attention.key_length", 256),
            kv_u32("qwen35.attention.value_length", 256),
        ],
        tensors=[tensor("blk.0.attn_q.weight")],
    )


def _fit_preview_params(model):
    return {
        "model": str(model),
        "n_gpu_layers": "99",
        "fit": "on",
        "fit_target": "1024",
        "fit_ctx": "4096",
        "ctx_size": 32768,
        "cache_type_k": "f16",
        "cache_type_v": "f16",
        "parallel": 1,
        "mmproj_offload": True,
    }


def test_build_command_warnings_and_ctx_fit_follow_trailing_extra_args(
    api_client, monkeypatch, tmp_path
):
    from api import params as params_api

    model = _preview_model(tmp_path)
    monkeypatch.setattr(
        params_api, "_gpu_devices_for_preview", lambda: [{"memory_free_mb": 3888}]
    )
    params = _fit_preview_params(model)

    fitted_response = api_client.post("/api/params/build-command", json={"params": params})
    assert fitted_response.status_code == 200
    fitted = fitted_response.json()
    assert fitted["ctx_fit"] is not None
    fitted_ctx = fitted["ctx_fit"]["effective_ctx"]
    assert 4096 <= fitted_ctx < 32768
    assert fitted["warnings"] and fitted["warnings"][0].startswith("GPU fit:")
    assert f"-> {fitted_ctx}" in fitted["warnings"][0]

    overridden_response = api_client.post(
        "/api/params/build-command",
        json={"params": {**params, "extra_args": "-c 8192"}},
    )
    assert overridden_response.status_code == 200
    overridden = overridden_response.json()
    # The trailing -c is what llama.cpp actually uses: neither the warnings nor
    # ctx_fit may keep claiming the fitted value.
    assert overridden["argv"][-2:] == ["-c", "8192"]
    assert overridden["ctx_fit"] is not None
    assert overridden["ctx_fit"]["effective_ctx"] == 8192
    assert all("GPU fit:" not in warning for warning in overridden["warnings"])
    assert any("effective -c is 8192" in warning for warning in overridden["warnings"])


def test_build_command_warns_when_trailing_ngl_disables_fit(api_client, monkeypatch, tmp_path):
    from api import params as params_api

    model = _preview_model(tmp_path)
    monkeypatch.setattr(
        params_api, "_gpu_devices_for_preview", lambda: [{"memory_free_mb": 3888}]
    )
    params = {
        **_fit_preview_params(model),
        "n_gpu_layers": "-1",
        "ctx_size": 8192,
        "extra_args": "-ngl 99",
    }

    response = api_client.post("/api/params/build-command", json={"params": params})

    assert response.status_code == 200
    warnings = response.json()["warnings"]
    assert any(
        "-ngl 99" in warning and "will not adjust GPU layers automatically" in warning
        for warning in warnings
    ), warnings
