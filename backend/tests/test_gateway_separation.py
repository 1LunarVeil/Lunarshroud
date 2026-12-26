"""The gateway is a **separate** app, and these tests are the proof.

The design (see `api/gateway.py`'s module docstring) is that external clients cannot
hold the launcher's session token, so the OpenAI-compatible surface must live in a
second FastAPI application on its own port with its own Bearer key. Until now that
separation was only a convention held by module structure and prose: nothing failed if
a future change mounted a `/v1/*` route on the main app, or read `SESSION_TOKEN` from
the gateway.

Those are the two ways the separation can silently break, so both are pinned here:

* the main app must expose no `/v1` route at all;
* the gateway app must not read the management session token.

A third assertion covers a defect found by measurement: auth failures on the gateway
answered without CORS headers (the main app has a test for exactly this), so a browser
client could not even read the 401 it received.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from api import gateway  # noqa: E402


@pytest.fixture
def main_app():
    import main

    return main.app


def test_the_management_app_exposes_no_openai_route(main_app):
    """`/v1/*` on the management app would be a second, token-less data plane.

    `/api/*` is behind the session token; `/v1/*` on the same app would be reachable
    by anything that can talk to the launcher port, which is what the separate gateway
    exists to avoid.
    """
    offenders = sorted(
        getattr(route, "path", "")
        for route in main_app.routes
        if str(getattr(route, "path", "")).startswith("/v1")
    )
    assert not offenders, (
        "the management app must not expose OpenAI-compatible routes; they belong to "
        f"the gateway app on its own port. Found: {offenders}"
    )


def test_the_gateway_never_reads_the_management_session_token():
    """The gateway's auth is a Bearer key; reading `SESSION_TOKEN` would be a second one.

    `create_gateway_app()` is called on every gateway start, so a module-level read is
    enough to fail this. The check is on the **code**, not on behaviour, because a
    dormant read is exactly what would later be used to "just let the page in".
    """
    source = Path(gateway.__file__).read_text(encoding="utf-8")
    # `import main` is legitimate (config, instance list); `main.SESSION_TOKEN` is not.
    assert "SESSION_TOKEN" not in source, (
        "the gateway must not read the launcher's session token: its clients "
        "authenticate with the Bearer key, and the page never talks to it"
    )


def test_gateway_auth_failures_carry_cors_headers(monkeypatch, tmp_path):
    """A browser client must be able to *read* its 401.

    The main app has `test_error_responses_carry_cors_headers` for the same reason: a
    cross-origin response without `Access-Control-Allow-Origin` surfaces as
    `TypeError: Failed to fetch`, so the user is told "the server is unreachable" when
    the real answer was "wrong key".
    """
    cfg = dict(config.DEFAULT_CONFIG)
    cfg["api_server_enabled"] = True
    cfg["api_server_key"] = "k" * 32
    cfg["api_server_cors_origins"] = "http://app.local"
    # `_guard` imports `get_config` inside the function, so the patch has to land on
    # the module-level singleton the same way `test_api_server_gateway._use_config`
    # does it: replace DEFAULT_CONFIG and the loader, then reset the cached dict.
    monkeypatch.setattr(config, "DEFAULT_CONFIG", cfg)
    monkeypatch.setattr(config, "load_config", lambda *a, **k: dict(cfg))
    monkeypatch.setattr(config, "_config", None)

    client = TestClient(gateway.create_gateway_app())
    response = client.get(
        "/v1/models",
        headers={"Origin": "http://app.local", "Authorization": "Bearer wrong"},
    )

    assert response.status_code == 401
    assert response.headers.get("access-control-allow-origin") == "http://app.local", (
        "a cross-origin auth failure without ACAO is unreadable to the client; it "
        "reaches the page as 'Failed to fetch' and hides the real cause"
    )
