"""HTTP surface for agent cache artifacts on the management app.

The routes rely on the global session-token middleware; these tests prove both
sides of the boundary (401 without a token, real handler with one) and that the
artifact body is returned as plain text with integrity headers.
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

from core import agent_artifacts, chat_store  # noqa: E402

AUTH_TOKEN = f"p4-artifacts-{secrets.token_hex(16)}"
AUTH_HEADERS = {"X-LunarShroud-Token": AUTH_TOKEN}


@pytest.fixture
def patched_app(monkeypatch, tmp_path):
    import config
    import main
    from core import history_store, knowledge_store, process_manager

    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "CONFIG_FILE", data_dir / "config.json")
    monkeypatch.setattr(config, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(config, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(config, "_config", config.DEFAULT_CONFIG.copy())
    monkeypatch.setattr(history_store, "HISTORY_DB", data_dir / "history.db")
    monkeypatch.setattr(chat_store, "CHATS_DB", data_dir / "chats.db")
    monkeypatch.setattr(chat_store, "_initialized_paths", set())
    monkeypatch.setattr(knowledge_store, "KNOWLEDGE_DB", data_dir / "knowledge.db")
    monkeypatch.setattr(knowledge_store, "_initialized_paths", set())
    monkeypatch.setattr(main, "DATA_DIR", data_dir)
    monkeypatch.setattr(main, "SESSION_TOKEN", AUTH_TOKEN)
    monkeypatch.setattr(main, "SESSION_ID", "p4-cache-session")
    monkeypatch.setattr(main, "INSECURE_DEV_MODE", False)
    monkeypatch.setattr(process_manager, "_process_manager", None)
    return main.app, data_dir


@pytest.fixture
def authed_client(patched_app):
    app, _data_dir = patched_app
    with TestClient(app, headers=AUTH_HEADERS) as client:
        yield client


def _write(**overrides):
    options = {
        "run_id": "run_route",
        "conversation_id": "conv-route",
        "call_id": "call_route",
        "tool": "run_command",
        "text": "hello\n",
    }
    options.update(overrides)
    return agent_artifacts.write_text_artifact(**options)


def test_cache_routes_require_the_session_token(patched_app):
    app, _data_dir = patched_app
    meta = _write(text="top secret payload\n")
    assert meta is not None
    urls = [
        ("GET", "/api/agent/cache/status"),
        ("GET", f"/api/agent/artifacts/{meta['id']}"),
        ("DELETE", f"/api/agent/artifacts/{meta['id']}"),
        ("DELETE", "/api/agent/cache"),
    ]
    with TestClient(app) as anonymous:
        for method, url in urls:
            response = anonymous.request(method, url)
            assert response.status_code == 401, (method, url, response.status_code)
            assert "top secret payload" not in response.text
            assert AUTH_TOKEN not in response.text
        assert "top secret payload" not in anonymous.get(
            f"/api/agent/artifacts/{meta['id']}"
        ).text
    # The rejected requests did not delete anything.
    assert agent_artifacts.read_artifact(meta["id"]) is not None


def test_status_and_read_route_return_full_text_with_headers(patched_app):
    app, _data_dir = patched_app
    text = "第一行\nsecond line\n"
    meta = _write(text=text)
    assert meta is not None
    with TestClient(app, headers=AUTH_HEADERS) as client:
        status = client.get("/api/agent/cache/status")
        assert status.status_code == 200
        body = status.json()
        assert body["root"] == str(agent_artifacts.cache_root())
        assert body["artifact_count"] == 1
        assert body["used_bytes"] >= len(text.encode("utf-8"))
        assert body["quota_bytes"] == 3 * 1024 ** 3
        assert body["warn_bytes"] == 2684354560
        assert body["warning"] is False
        assert body["remaining_bytes"] == body["quota_bytes"] - body["used_bytes"]
        assert AUTH_TOKEN not in status.text

        response = client.get(f"/api/agent/artifacts/{meta['id']}")
        assert response.status_code == 200
        assert response.content == text.encode("utf-8")
        assert response.headers["content-type"].startswith("text/plain")
        assert "charset=utf-8" in response.headers["content-type"].lower()
        assert "no-store" in response.headers["cache-control"]
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-artifact-sha256"] == meta["sha256"]
        assert response.headers["x-artifact-bytes"] == str(meta["bytes"])
        assert response.headers["x-artifact-lines"] == str(meta["lines"])
        assert response.headers["x-artifact-truncated"] == "false"
        assert AUTH_TOKEN not in response.text
        assert AUTH_TOKEN not in str(response.headers)


def test_truncated_artifact_route_reports_truncated_header(patched_app, monkeypatch):
    app, _data_dir = patched_app
    monkeypatch.setattr(agent_artifacts, "MAX_ARTIFACT_BYTES", 100)
    meta = _write(text="y" * 500)
    assert meta is not None
    with TestClient(app, headers=AUTH_HEADERS) as client:
        response = client.get(f"/api/agent/artifacts/{meta['id']}")
        assert response.status_code == 200
        assert response.headers["x-artifact-truncated"] == "true"
        assert len(response.content) == 100
        assert response.headers["x-artifact-bytes"] == "100"
        assert response.headers["x-artifact-sha256"] == meta["sha256"]


@pytest.mark.parametrize(
    "artifact_id",
    [
        "art_" + "0" * 32,
        "art_" + "f" * 32,
        "art_short",
        "art_" + "Z" * 32,
        "not-an-artifact",
    ],
)
def test_unknown_and_invalid_ids_return_404(authed_client, artifact_id):
    assert authed_client.get(f"/api/agent/artifacts/{artifact_id}").status_code == 404
    assert authed_client.delete(f"/api/agent/artifacts/{artifact_id}").status_code == 404


def test_path_traversal_attempts_return_404(authed_client):
    for url in (
        "/api/agent/artifacts/..%2F..%2Fconfig.json",
        "/api/agent/artifacts/%2e%2e%2fsecret",
        "/api/agent/artifacts/art_../../etc/passwd",
        "/api/agent/artifacts/..%5C..%5Csecret",
        "/api/agent/artifacts/..%2Fart_" + "0" * 32 + ".bin",
    ):
        response = authed_client.get(url)
        assert response.status_code == 404, (url, response.status_code)


def test_delete_single_artifact_and_clear_cache_through_http(patched_app):
    app, _data_dir = patched_app
    first = _write(conversation_id="conv-a", text="a1\n")
    second = _write(conversation_id="conv-a", text="a2\n")
    other = _write(conversation_id="conv-b", text="b1\n")
    assert first and second and other
    with TestClient(app, headers=AUTH_HEADERS) as client:
        assert client.delete(f"/api/agent/artifacts/{first['id']}").status_code == 204
        assert client.get(f"/api/agent/artifacts/{first['id']}").status_code == 404
        assert client.delete(f"/api/agent/artifacts/{first['id']}").status_code == 404

        scoped = client.delete("/api/agent/cache", params={"conversation_id": "conv-a"})
        assert scoped.status_code == 200
        scoped_body = scoped.json()
        assert scoped_body["deleted"] == 1
        assert scoped_body["freed_bytes"] > 0
        assert client.get(f"/api/agent/artifacts/{second['id']}").status_code == 404
        assert client.get(f"/api/agent/artifacts/{other['id']}").status_code == 200

        empty_scope = client.delete("/api/agent/cache", params={"conversation_id": "conv-a"})
        assert empty_scope.status_code == 200
        assert empty_scope.json() == {"deleted": 0, "freed_bytes": 0}

        cleared = client.delete("/api/agent/cache")
        assert cleared.status_code == 200
        payload = cleared.json()
        assert payload["deleted"] == 1
        assert payload["freed_bytes"] > 0
        status = client.get("/api/agent/cache/status").json()
        assert status["artifact_count"] == 0
        assert status["used_bytes"] == 0
        assert status["warning"] is False
