"""Computer use: screen capture and input injection, behind an approval gate.

**This is the most dangerous capability in the product, and the module is written
so that the dangerous parts are the hardest to reach.** Four boundaries, each a
separate mechanism rather than a flag:

1. **Off unless enabled, and never automatic.** `computer_use_enabled` must be true
   and the app the user is looking at must be on the allow-list (or approved for
   this session). There is no "trust everything" mode — that is the same reason the
   agent tools have no bypass (AGENTS §2.37).

2. **A blocked list wins over the allow-list.** Terminal, password managers and the
   system shell are refused even when approved: a click into a password field is a
   credential disclosure no approval dialog can make safe, because the user cannot
   see what the model will do next.

3. **Coordinates are validated against the capture they claim to come from.** A
   click outside the screen, or with a negative coordinate, is rejected rather than
   clamped: clamping turns a model's arithmetic error into a click somewhere else.

4. **The escape hatch is checked before every injection.** Moving the pointer to a
   screen corner revokes control for the rest of the turn. This has to be a real
   check at execution time, not a UI hint — a model that has gone wrong will not
   read the hint.

Everything here is pure logic over injected adapters (`capture`, `inject`) so the
policy can be tested without a display. The Win32 calls live in
`core/computer_use_win32.py` (ctypes, GDI + `SendInput`) — deliberately in the
backend process, not the Rust shell: a shell-side implementation would need a new
authenticated IPC channel, and ctypes already covers the need with tests that run
without a display. (This paragraph said "the Rust shell" until 2026-12-08; the
third-party audit flagged the contradiction with `api/computer_use.py`.)
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

LOGGER = logging.getLogger("lunarshroud.backend.computer_use")

# Applications that are never clickable, whatever the allow-list says. Matched
# case-insensitively as a substring of the process name, so `chrome_password` is
# caught by `password`.
BLOCKED_PROCESS_PATTERNS: tuple[str, ...] = (
    # Shells and terminal hosts. Clicking into one is running anything — the whole
    # reason the blocked list outranks the allow-list.
    "cmd.exe",
    "powershell.exe",
    "powershell_ise.exe",
    "pwsh.exe",
    "pwsh-preview.exe",
    "windowsterminal.exe",
    "wt.exe",
    "openconsole.exe",
    "conhost.exe",
    # WSL and third-party shells are the same escape by another name. Measured
    # 2026-12-08 (security audit): every one of these returned `blocked=False`
    # against the shipped list, so a permissive allow-list (the settings textarea
    # accepts `*`) left them clickable.
    "wsl.exe",
    "wslhost.exe",
    "bash.exe",
    "ubuntu.exe",
    "debian.exe",
    "kali.exe",
    "git-bash.exe",
    "mintty.exe",
    "cygwin",
    # System administration surfaces.
    "regedit.exe",
    "mmc.exe",
    "diskpart.exe",
    "services.msc",
    "gpedit.msc",
    # Password managers and credential prompts. "Approve Notepad, then drive the
    # password manager" is exactly what this list prevents; `password` also covers
    # the `chrome_password` case the comment above promises, which the shipped list
    # did not actually contain.
    "password",
    "1password",
    "bitwarden",
    "keepass",
    "lastpass",
    "dashlane",
    "keeper",
    "nordpass",
    "roboform",
    "enpass",
    "proton pass",
    "protonpass",
    "credentialui",
    "logonui",
    "winlogon.exe",
    "lsass.exe",
    "consent.exe",
)

# The corner radius, in pixels, that revokes control. 8 px is small enough that it
# does not interfere with normal use of a 1920-wide screen and large enough to hit
# without precision.
ESCAPE_CORNER_PX = 8

MAX_CAPTURE_EDGE = 4096
MAX_ALLOWED_APPS = 64
MAX_APP_NAME = 120


class ComputerUseError(RuntimeError):
    """A readable reason an action was refused."""


class ScreenDriver(Protocol):
    """What the Rust shell provides. Kept narrow so policy stays testable."""

    def capture(self, monitor: int) -> dict[str, Any]:
        """Return `{width, height, png_base64, process}` for one monitor."""

    def pointer(self) -> tuple[int, int]:
        """Current pointer position in screen coordinates."""

    def inject(self, action: dict[str, Any]) -> dict[str, Any]:
        """Perform one validated input action."""


@dataclass
class AllowList:
    """Apps the model may drive, and apps it may never touch.

    Both lists are stored in the config so a restart keeps the decision. `blocked`
    is not merely a "deny" list: it is evaluated first and cannot be overridden by
    `allowed`, which is what makes "approve Notepad" not accidentally approve
    "approve Notepad then open the password manager from it".
    """

    allowed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)

    def is_blocked(self, process: str) -> bool:
        name = (process or "").lower()
        if not name:
            return True  # unknown process: refuse rather than guess
        for pattern in (*BLOCKED_PROCESS_PATTERNS, *(item.lower() for item in self.blocked)):
            if pattern and pattern in name:
                return True
        return False

    def is_allowed(self, process: str) -> bool:
        if self.is_blocked(process):
            return False
        name = (process or "").lower()
        return any(item.lower() in name for item in self.allowed if item)


def normalize_app_name(value: Any) -> str:
    """Validate one allow/block entry.

    The name is matched as a substring against the process name, so it must be a
    plain fragment: control characters would make it match nothing while looking
    like it does, and a path separator means the user pasted a path where a name is
    expected.
    """
    if not isinstance(value, str):
        raise ComputerUseError("an application name must be a string")
    name = value.strip()
    if not name:
        raise ComputerUseError("an application name must not be empty")
    if len(name) > MAX_APP_NAME:
        raise ComputerUseError(f"an application name is at most {MAX_APP_NAME} characters")
    if any(ch in name for ch in ("\x00", "\r", "\n")):
        raise ComputerUseError("an application name must not contain control characters")
    if "/" in name or "\\" in name:
        raise ComputerUseError(
            "give the process name (for example notepad.exe), not a path"
        )
    return name


def normalize_allow_list(items: Any) -> list[str]:
    if not isinstance(items, list):
        raise ComputerUseError("the application list must be an array")
    if len(items) > MAX_ALLOWED_APPS:
        raise ComputerUseError(f"at most {MAX_ALLOWED_APPS} applications may be listed")
    seen: list[str] = []
    for item in items:
        name = normalize_app_name(item)
        if name not in seen:
            seen.append(name)
    return seen


def escape_hatch_armed(
    driver: ScreenDriver,
    *,
    screen: dict[str, Any] | None = None,
    samples: int = 3,
    delay: float = 0.05,
) -> bool:
    """True when the pointer is being held in a screen corner: control is revoked.

    **One sample is not enough, and this was measured on a real desktop.** A
    foreground application can move the pointer on its own — a game with mouse
    capture, a remote-desktop client, some overlay tools. Measured 2026-11-26: after
    an injected move to `(0, 0)` the pointer read `(1, 1)`, then `(0, 46)`, then
    `(0, 7)` within a few hundred milliseconds. A single-sample check therefore
    either misses a genuine "user parked the pointer in the corner" gesture or fires
    on a transient the application created.

    So the check takes `samples` readings and requires **every** one to be inside the
    corner region. A user holding the pointer there satisfies it; an application
    nudging the pointer around does not. A single unreadable sample still counts as
    revoked (fail closed).

    The tolerance is a fixed pixel radius, not a percentage: a corner is a corner at
    any resolution, and a percentage would make the bottom-right corner of a 4K
    display a half-metre target.

    ``screen`` is the capture the caller already took from the **configured**
    monitor. Passing it keeps this check on the same monitor and avoids a second,
    hardcoded ``capture(0)`` — the corner of a secondary screen was otherwise
    measured against the primary screen's size. Callers without a capture (the
    direct tests) may omit it and the driver is asked for one.
    """
    import time as _time

    readings: list[tuple[int, int]] = []
    for index in range(max(1, samples)):
        try:
            readings.append(driver.pointer())
        except Exception:  # noqa: BLE001 - an unreadable pointer means "assume revoked"
            LOGGER.warning("could not read the pointer; treating control as revoked")
            return True
        if index + 1 < samples:
            _time.sleep(delay)

    try:
        if screen is None:
            screen = driver.capture(0)
        width = int(screen.get("width") or 0)
        height = int(screen.get("height") or 0)
    except Exception:  # noqa: BLE001
        return True
    if width <= 0 or height <= 0:
        return True

    def in_a_corner(x: int, y: int) -> bool:
        near_x = x <= ESCAPE_CORNER_PX or x >= width - ESCAPE_CORNER_PX
        near_y = y <= ESCAPE_CORNER_PX or y >= height - ESCAPE_CORNER_PX
        # Any corner, not just top-left: users reach for the nearest one.
        return near_x and near_y

    return all(in_a_corner(x, y) for x, y in readings)


def capture(driver: ScreenDriver, monitor: int = 0) -> dict[str, Any]:
    """One screenshot, bounded, with the foreground process attached.

    The process name travels with the image because the **allow-list decision has to
    be made against what is actually in front of the user**, not against what the
    model claims it is looking at.
    """
    if not isinstance(monitor, int) or monitor < 0 or monitor > 15:
        raise ComputerUseError("monitor index must be 0..15")
    try:
        screen = driver.capture(monitor)
    except ComputerUseError:
        raise
    except Exception as error:
        # The driver talks to GDI on the caller's behalf; a failure there
        # (BitBlt on a session without desktop access, a driver bug) is a
        # *capability* failure, and AGENTS §2.39 requires it to surface as a
        # readable error rather than a 500. Every route translates
        # ComputerUseError, so the wrap happens here — once — not per route.
        raise ComputerUseError(f"screen capture failed: {error}") from error
    width = int(screen.get("width") or 0)
    height = int(screen.get("height") or 0)
    if width <= 0 or height <= 0:
        raise ComputerUseError("the screen capture was empty")
    if width > MAX_CAPTURE_EDGE or height > MAX_CAPTURE_EDGE:
        raise ComputerUseError(
            f"the capture is larger than {MAX_CAPTURE_EDGE}px on an edge; refusing"
        )
    png = screen.get("png_base64")
    if not isinstance(png, str) or not png:
        raise ComputerUseError("the screen capture produced no image")
    return {
        "width": width,
        "height": height,
        "png_base64": png,
        "process": str(screen.get("process") or ""),
    }


@dataclass
class ActionDecision:
    """The outcome of validating one action, before anything is injected."""

    allowed: bool
    reason: str = ""
    requires_approval: bool = True


def validate_action(
    allow_list: AllowList,
    driver: ScreenDriver,
    action: dict[str, Any],
    *,
    screen: dict[str, Any],
    approved: bool,
) -> ActionDecision:
    """Decide whether one input action may run.

    Order matters and is the security property:

    1. the escape hatch (the user may already have taken control back);
    2. the foreground process against the blocked list, then the allow-list;
    3. the action's own shape (unknown kinds are refused, not ignored);
    4. approval.

    A check that runs after injection is decoration, so every refusal here happens
    before `driver.inject` is called.
    """
    if not approved:
        return ActionDecision(False, "this action has not been approved", False)
    if escape_hatch_armed(driver, screen=screen):
        return ActionDecision(
            False,
            "control was taken back: the pointer is in a screen corner",
            False,
        )

    process = str(screen.get("process") or "")
    if allow_list.is_blocked(process):
        return ActionDecision(
            False,
            f"{process or 'the foreground application'} is on the never-touch list",
            False,
        )
    if not allow_list.is_allowed(process):
        return ActionDecision(
            False,
            f"{process or 'the foreground application'} is not on the allow-list",
            False,
        )

    kind = str(action.get("kind") or "")
    width = int(screen.get("width") or 0)
    height = int(screen.get("height") or 0)
    if kind in {"click", "move", "scroll"}:
        for key in ("x", "y"):
            value = action.get(key)
            if not isinstance(value, int) or isinstance(value, bool):
                return ActionDecision(False, f"{key} must be an integer", False)
        x, y = int(action["x"]), int(action["y"])
        # Refused, not clamped: clamping turns an arithmetic error into a click
        # somewhere the model did not intend, which is worse than failing.
        if not (0 <= x < width and 0 <= y < height):
            return ActionDecision(
                False, f"({x}, {y}) is outside the {width}x{height} capture", False
            )
    elif kind == "type":
        text = action.get("text")
        if not isinstance(text, str) or not text:
            return ActionDecision(False, "type requires non-empty text", False)
        if len(text) > 2000:
            return ActionDecision(False, "type is limited to 2000 characters", False)
    elif kind == "key":
        keys = action.get("keys")
        if not isinstance(keys, list) or not keys or len(keys) > 4:
            return ActionDecision(False, "key requires 1-4 key names", False)
        if not all(isinstance(item, str) and item for item in keys):
            return ActionDecision(False, "key names must be non-empty strings", False)
    else:
        # An unknown kind is refused rather than skipped: silently doing nothing
        # teaches the model that its call succeeded.
        return ActionDecision(False, f"unknown action kind: {kind or '(missing)'}", False)

    return ActionDecision(True)


def perform(
    allow_list: AllowList,
    driver: ScreenDriver,
    action: dict[str, Any],
    *,
    screen: dict[str, Any],
    approved: bool,
) -> dict[str, Any]:
    """Validate, then inject. The only place `driver.inject` is called."""
    decision = validate_action(
        allow_list, driver, action, screen=screen, approved=approved
    )
    if not decision.allowed:
        raise ComputerUseError(decision.reason)
    result = driver.inject(action)
    LOGGER.info(
        "computer_use action=%s at=%s", action.get("kind"), time.time()
    )
    return {"ok": True, "result": result}
