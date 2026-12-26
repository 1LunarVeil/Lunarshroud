"""Gateway ↔ residency wiring.

`core/model_residency` has its own decision tests; these pin the *call sites* — the
part that stayed green in earlier rounds while the behaviour was missing, because a
pure-function test cannot see whether anyone calls it.

Two things are checked here and nowhere else:

* every protocol route goes through `pick_instance_async` (not the blocking
  `pick_instance`) — a residency load can take minutes, and blocking the event loop
  freezes the management API the UI is polling;
* an on-demand load's failure reaches the client as a readable 503, not a bare 500.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from api import gateway
from fastapi import HTTPException

GATEWAY_SOURCE = Path(gateway.__file__).read_text(encoding="utf-8")


def test_no_route_calls_the_blocking_picker():
    """A route calling `pick_instance` directly would freeze the loop during a load.

    Parsed rather than grepped so the definition and comments do not count.
    """
    tree = ast.parse(GATEWAY_SOURCE)
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not isinstance(node.func, ast.Name) or node.func.id != "pick_instance":
            continue
        offenders.append(node.lineno)
    assert not offenders, (
        "routes must call pick_instance_async; a residency load can block for minutes "
        f"and this call is synchronous (lines: {offenders})"
    )


def test_every_generation_route_awaits_the_async_picker():
    """Four routes serve models: chat, responses, messages, token counts."""
    count = GATEWAY_SOURCE.count("await pick_instance_async(")
    assert count == 4, f"expected 4 awaited pickers (one per protocol route), found {count}"


def test_an_on_demand_load_failure_is_a_readable_503(monkeypatch, tmp_path):
    """The message must tell the user *what* failed, not just "502".

    A bare exception inside `pick_instance` would become a 500 whose body says
    "Internal Server Error"; the user has no way to know a model was even attempted.
    """
    import config
    from main import InstanceStatus  # noqa: F401  - ensures `main` imports cleanly

    class _EmptyPM:
        def list_instances(self):
            return []

    import main

    monkeypatch.setattr(main, "get_process_manager", lambda: _EmptyPM())
    merged = {**config.DEFAULT_CONFIG, "resident_max": 2}
    monkeypatch.setattr(config, "_config", merged, raising=False)
    monkeypatch.setattr(config, "get_config", lambda *a, **k: dict(merged), raising=False)

    from core import model_residency

    def _boom(hint):
        raise model_residency.ResidencyError("not enough GPU memory to load this model")

    monkeypatch.setattr(model_residency, "acquire", _boom)

    with pytest.raises(HTTPException) as error:
        gateway.pick_instance("D:/models/big.gguf")

    assert error.value.status_code == 503
    detail = str(error.value.detail)
    assert "big.gguf" in detail
    assert "not enough GPU memory" in detail


def test_without_a_hint_and_without_instances_the_old_message_still_applies(monkeypatch):
    """No model named and nothing running is a client error, not a load request."""
    class _EmptyPM:
        def list_instances(self):
            return []

    import main

    monkeypatch.setattr(main, "get_process_manager", lambda: _EmptyPM())

    with pytest.raises(HTTPException) as error:
        gateway.pick_instance(None)

    assert error.value.status_code == 503
    assert "start a model first" in str(error.value.detail)
