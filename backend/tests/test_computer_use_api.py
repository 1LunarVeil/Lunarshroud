"""Computer-use routes: the three gates, and the honest 503 when there is no driver.

The policy is covered by `test_computer_use.py`; these tests cover the HTTP edge,
which is where a missing gate becomes a security hole rather than a failed
assertion. Each case names the gate it is exercising.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import config  # noqa: E402
from api import computer_use as api  # noqa: E402


class FakeDriver:
    def __init__(self, process: str = "notepad.exe"):
        self.process = process
        self.pointer_pos = (500, 500)
        self.injected: list[dict] = []
        # Every monitor index the route asked the driver to capture. The route has
        # exactly one source for it (config), and these tests assert that.
        self.captured_monitors: list[int] = []

    def capture(self, monitor: int):
        self.captured_monitors.append(monitor)
        return {
            "width": 1920,
            "height": 1080,
            "png_base64": "iVBORw0KGgo=",
            "process": self.process,
        }

    def pointer(self):
        return self.pointer_pos

    def inject(self, action):
        self.injected.append(action)
        return {"ok": True}


@pytest.fixture(autouse=True)
def clean_driver():
    """Every test starts with no driver and restores the global afterwards."""
    api.configure_driver(None)
    yield
    api.configure_driver(None)


def _set_config(**overrides):
    cfg = config.get_config()
    for key, value in overrides.items():
        cfg[key] = value
    return cfg


def test_status_reports_the_driver_and_the_lists():
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=["steam.exe"],
        computer_use_monitor=1,
    )
    api.configure_driver(FakeDriver())
    import asyncio

    status = asyncio.run(api.api_computer_status())
    assert status["enabled"] is True
    assert status["driver"] is True
    assert status["allowed_apps"] == ["notepad.exe"]
    assert status["blocked_apps"] == ["steam.exe"]
    assert status["monitor"] == 1


def test_capture_is_a_403_when_the_feature_is_off():
    _set_config(computer_use_enabled=False)
    api.configure_driver(FakeDriver())
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(api.api_computer_capture({}))
    detail = str(getattr(caught.value, "detail", caught.value))
    assert "disabled" in detail
    assert getattr(caught.value, "status_code", None) == 403


def test_capture_is_a_503_without_a_driver():
    """The source-run channel has no screen driver; that is a 503 naming the reason.

    A 500 would read as a launcher defect, and a silent empty image would let the
    model believe it saw the screen.
    """
    _set_config(computer_use_enabled=True, computer_use_allowed_apps=["notepad.exe"])
    api.configure_driver(None)
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(api.api_computer_capture({}))
    assert getattr(caught.value, "status_code", None) == 503
    assert "no screen driver" in str(getattr(caught.value, "detail", ""))


def test_capture_refuses_a_blocked_process_even_when_allow_listed():
    """The screenshot itself is the leak: it must not be produced for a blocked app."""
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["1Password.exe"],
        computer_use_blocked_apps=[],
    )
    api.configure_driver(FakeDriver(process="1Password.exe"))
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(api.api_computer_capture({}))
    assert getattr(caught.value, "status_code", None) == 403
    assert "never-touch" in str(getattr(caught.value, "detail", ""))


def test_capture_refuses_a_process_off_the_allow_list():
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
    )
    api.configure_driver(FakeDriver(process="excel.exe"))
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(api.api_computer_capture({}))
    assert getattr(caught.value, "status_code", None) == 403
    assert "allow-list" in str(getattr(caught.value, "detail", ""))


def test_capture_uses_the_configured_monitor_and_ignores_a_request_override():
    """One setting, one read: the settings value decides which screen is captured.

    The route used to let a request body override `computer_use_monitor`, so the
    Settings page could show screen 1 while a caller captured screen 0. The
    request's `monitor` is now ignored; the config key is authoritative.
    """
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
        computer_use_monitor=2,
    )
    driver = FakeDriver()
    api.configure_driver(driver)
    import asyncio

    asyncio.run(api.api_computer_capture({"monitor": 7}))
    assert driver.captured_monitors == [2]


def test_an_action_captures_the_configured_monitor():
    """Input injection reads the same monitor as the screenshot it is based on."""
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
        computer_use_monitor=3,
    )
    driver = FakeDriver()
    api.configure_driver(driver)
    import asyncio

    asyncio.run(
        api.api_computer_act(
            {"action": {"kind": "click", "x": 10, "y": 10}, "approved": True}
        )
    )
    assert driver.captured_monitors == [3]
    assert driver.injected == [{"kind": "click", "x": 10, "y": 10}]


def test_an_action_without_approved_is_refused():
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
        computer_use_monitor=0,
    )
    driver = FakeDriver()
    api.configure_driver(driver)
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(
            api.api_computer_act(
                {"action": {"kind": "click", "x": 10, "y": 10}, "approved": False}
            )
        )
    assert getattr(caught.value, "status_code", None) == 403
    assert driver.injected == []


def test_an_approved_action_on_an_allowed_app_runs():
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
        computer_use_monitor=0,
    )
    driver = FakeDriver()
    api.configure_driver(driver)
    import asyncio

    result = asyncio.run(
        api.api_computer_act(
            {"action": {"kind": "click", "x": 10, "y": 10}, "approved": True}
        )
    )
    assert result["ok"] is True
    assert driver.injected == [{"kind": "click", "x": 10, "y": 10}]


def test_the_escape_hatch_blocks_an_approved_action():
    """A pointer in the corner revokes control even with approval on the request."""
    _set_config(
        computer_use_enabled=True,
        computer_use_allowed_apps=["notepad.exe"],
        computer_use_blocked_apps=[],
        computer_use_monitor=0,
    )
    driver = FakeDriver()
    driver.pointer_pos = (0, 0)
    api.configure_driver(driver)
    import asyncio

    with pytest.raises(Exception) as caught:
        asyncio.run(
            api.api_computer_act(
                {"action": {"kind": "click", "x": 10, "y": 10}, "approved": True}
            )
        )
    assert getattr(caught.value, "status_code", None) == 403
    assert "taken back" in str(getattr(caught.value, "detail", ""))
    assert driver.injected == []
