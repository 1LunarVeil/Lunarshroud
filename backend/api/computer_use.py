"""Computer-use routes: capture the screen, inject one approved action.

**Every route here is a 403 unless the feature is enabled**, and the action route
additionally requires the foreground process to be on the allow-list and the action
to have been approved in this request. The policy itself lives in
`core.computer_use` so it can be tested without a display; this module only adapts
HTTP to it.

The driver is injected through `_driver()` — **by `api/lifecycle.py`, not by the
Rust shell**. Lifecycle wires the Python `ctypes` driver from
`core/computer_use_win32.py` at startup; this module is only the HTTP adapter in
front of it. (An earlier version of this docstring said the shell registered it,
which sent readers looking in `src-tauri/` for code that was never there.) In a
build with no driver, every route answers 503 with a message naming the reason —
not a 500 and not a silent no-op.
"""
from __future__ import annotations

import asyncio
import logging

from config import get_config
from fastapi import APIRouter, HTTPException

LOGGER = logging.getLogger("lunarshroud.backend.api.computer_use")

router = APIRouter()

# Set by the shell (or by a test) once. Kept module-level rather than a parameter so
# the routes stay thin; `configure_driver` is the only writer.
_DRIVER = None


def configure_driver(driver) -> None:
    """Register the platform driver. Called once at startup, or by a test."""
    global _DRIVER
    _DRIVER = driver


def _driver():
    if _DRIVER is None:
        raise HTTPException(
            503,
            "computer use is not available in this build: no screen driver is "
            "registered (the desktop shell provides it)",
        )
    return _DRIVER


def _allow_list(cfg: dict):
    from core import computer_use as policy

    return policy.AllowList(
        allowed=list(cfg.get("computer_use_allowed_apps") or []),
        blocked=list(cfg.get("computer_use_blocked_apps") or []),
    )


def _require_enabled() -> dict:
    cfg = get_config()
    if not cfg.get("computer_use_enabled"):
        raise HTTPException(
            403,
            "computer use is disabled; enable it in Settings -> Security first "
            "(computer_use_enabled)",
        )
    return cfg


@router.get("/api/computer/status")
async def api_computer_status():
    """Whether the feature can run at all, and what it is allowed to touch.

    Read-only and safe to poll: it names the driver's presence and the lists, but
    captures nothing. The UI uses it to decide whether to render the panel at all.
    """
    cfg = get_config()
    return {
        "enabled": bool(cfg.get("computer_use_enabled")),
        "driver": _DRIVER is not None,
        "allowed_apps": list(cfg.get("computer_use_allowed_apps") or []),
        "blocked_apps": list(cfg.get("computer_use_blocked_apps") or []),
        "monitor": int(cfg.get("computer_use_monitor") or 0),
    }


@router.post("/api/computer/capture")
async def api_computer_capture(body: dict):
    """Take one screenshot. Requires the feature on **and** an allow-listed process.

    Capturing first and checking the list afterwards would already have put a
    password manager's window into a base64 string that the model can read, so the
    allow-list decision is made on the process the driver reports with the frame.

    **The configured monitor is the only source.** A request body used to be able
    to override it, which meant two truths for one setting: Settings picked screen
    1 while a caller silently captured screen 0. The settings field now decides
    for both capture and input injection (see `api_computer_act`), and a request
    that carries `monitor` is ignored rather than trusted.
    """
    from core import computer_use as policy

    cfg = _require_enabled()
    driver = _driver()
    try:
        monitor = int(cfg.get("computer_use_monitor") or 0)
    except (TypeError, ValueError) as error:
        raise HTTPException(400, "computer_use_monitor must be an integer") from error

    try:
        shot = await asyncio.to_thread(policy.capture, driver, monitor)
    except policy.ComputerUseError as error:
        raise HTTPException(400, str(error)) from error

    allow_list = _allow_list(cfg)
    process = shot.get("process") or ""
    if allow_list.is_blocked(process):
        raise HTTPException(
            403,
            f"{process or 'the foreground application'} is on the never-touch list",
        )
    if not allow_list.is_allowed(process):
        raise HTTPException(
            403,
            f"{process or 'the foreground application'} is not on the allow-list",
        )
    return shot


@router.post("/api/computer/act")
async def api_computer_act(body: dict):
    """Inject one action. Three gates: enabled, approved, allow-listed.

    `approved` is a field of the request rather than a server-side latch because the
    approval belongs to *this* action: a model that keeps acting after being
    approved once would make the dialog decorative (AGENTS §2.37, the same reason
    the agent tools park each call).
    """
    from core import computer_use as policy

    cfg = _require_enabled()
    driver = _driver()
    if not isinstance(body, dict):
        raise HTTPException(400, "body must be an object")
    action = body.get("action")
    if not isinstance(action, dict):
        raise HTTPException(400, "action must be an object")
    approved = body.get("approved") is True

    # The screen is read fresh: the allow-list decision must be about what is in
    # front of the user *now*, not about the frame the model was looking at.
    try:
        screen = await asyncio.to_thread(policy.capture, driver, int(cfg.get("computer_use_monitor") or 0))
    except policy.ComputerUseError as error:
        raise HTTPException(400, str(error)) from error

    try:
        result = await asyncio.to_thread(
            policy.perform,
            _allow_list(cfg),
            driver,
            action,
            screen=screen,
            approved=approved,
        )
    except policy.ComputerUseError as error:
        raise HTTPException(403, str(error)) from error
    return result
