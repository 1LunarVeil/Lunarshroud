"""Computer-use policy: the four boundaries, tested without a display.

The dangerous parts of this feature are not the Win32 calls, they are the decisions
about *when* to call them. Every test here drives the policy with a fake driver, so
a change that removes a check fails immediately instead of shipping a capability
that clicks wherever it likes.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import computer_use as cu  # noqa: E402


class FakeDriver:
    """A screen driver whose pointer and foreground process the test controls."""

    def __init__(self, *, width=1920, height=1080, pointer=(500, 500), process="notepad.exe"):
        self.width = width
        self.height = height
        self.pointer_pos = pointer
        self.process = process
        self.injected: list[dict] = []
        self.capture_calls = 0
        self.pointer_error: Exception | None = None

    def capture(self, monitor: int):
        self.capture_calls += 1
        return {
            "width": self.width,
            "height": self.height,
            "png_base64": "iVBORw0KGgo=",
            "process": self.process,
        }

    def pointer(self):
        if self.pointer_error is not None:
            raise self.pointer_error
        return self.pointer_pos

    def inject(self, action):
        self.injected.append(action)
        return {"injected": action.get("kind")}


@pytest.fixture()
def allowed() -> cu.AllowList:
    return cu.AllowList(allowed=["notepad.exe"], blocked=[])


# ---------------------------------------------------------------------------
# 1. Nothing is injected without approval.
# ---------------------------------------------------------------------------


def test_an_unapproved_action_is_refused_before_injection(allowed, monkeypatch):
    driver = FakeDriver()
    screen = {"width": 1920, "height": 1080, "process": "notepad.exe"}
    with pytest.raises(cu.ComputerUseError) as caught:
        cu.perform(
            allowed,
            driver,
            {"kind": "click", "x": 10, "y": 10},
            screen=screen,
            approved=False,
        )
    assert "not been approved" in str(caught.value)
    assert driver.injected == [], "an unapproved action must never reach the driver"


def test_the_escape_hatch_is_checked_before_every_injection(allowed):
    """Pointer in a corner means the user took control back, for this action."""
    for corner in [(0, 0), (1919, 0), (0, 1079), (1919, 1079)]:
        driver = FakeDriver(pointer=corner)
        screen = {"width": 1920, "height": 1080, "process": "notepad.exe"}
        with pytest.raises(cu.ComputerUseError) as caught:
            cu.perform(
                allowed,
                driver,
                {"kind": "click", "x": 100, "y": 100},
                screen=screen,
                approved=True,
            )
        assert "taken back" in str(caught.value)
        assert driver.injected == []


def test_the_escape_hatch_does_not_fire_in_the_middle_of_the_screen(allowed):
    driver = FakeDriver(pointer=(600, 400))
    screen = {"width": 1920, "height": 1080, "process": "notepad.exe"}
    result = cu.perform(
        allowed, driver, {"kind": "click", "x": 100, "y": 100}, screen=screen, approved=True
    )
    assert result["ok"] is True
    assert len(driver.injected) == 1


def test_an_unreadable_pointer_counts_as_revoked():
    driver = FakeDriver()
    driver.pointer_error = OSError("no pointer")
    assert cu.escape_hatch_armed(driver) is True, (
        "an unreadable pointer must fail closed: assuming control is still ours is "
        "the dangerous default"
    )


def test_a_jittering_pointer_does_not_count_as_the_escape_gesture():
    """A foreground application moving the pointer must not look like a user gesture.

    Measured on a real desktop (2026-11-26): after an injected move to (0, 0) the
    pointer read (1, 1), then (0, 46), then (0, 7). One sample said "in the corner",
    the next said "not in the corner". Treating a single sample as the signal makes
    the check fire or miss depending on which read wins the race.
    """
    driver = FakeDriver()
    readings = iter([(1, 1), (0, 46), (0, 7)])
    driver.pointer = lambda: next(readings)  # type: ignore[method-assign]
    assert cu.escape_hatch_armed(driver) is False, (
        "a pointer the application keeps moving is not a deliberate corner hold"
    )


def test_one_sample_in_the_corner_does_not_revoke_by_itself():
    """The regression the real desktop produced: a transient at (0, 0) plus a
    following reading elsewhere must not read as "the user took control back"."""
    driver = FakeDriver()
    readings = iter([(0, 0), (400, 400), (500, 500)])
    driver.pointer = lambda: next(readings)  # type: ignore[method-assign]
    assert cu.escape_hatch_armed(driver) is False


def test_a_held_corner_pointer_does_count():
    driver = FakeDriver(pointer=(0, 0))
    assert cu.escape_hatch_armed(driver) is True


# ---------------------------------------------------------------------------
# 2. The blocked list wins over the allow-list.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "process",
    ["cmd.exe", "powershell.exe", "WindowsTerminal.exe", "1Password.exe", "regedit.exe"],
)
def test_a_blocked_application_is_refused_even_when_allow_listed(process, allowed):
    """Approving a password manager or a shell is never a safe approval."""
    allowed.allowed = [process]  # the user put it on the allow-list
    driver = FakeDriver(process=process)
    screen = {"width": 1920, "height": 1080, "process": process}
    with pytest.raises(cu.ComputerUseError) as caught:
        cu.perform(
            allowed, driver, {"kind": "click", "x": 10, "y": 10}, screen=screen, approved=True
        )
    assert "never-touch" in str(caught.value)
    assert driver.injected == []


def test_an_application_off_the_allow_list_is_refused(allowed):
    driver = FakeDriver(process="excel.exe")
    screen = {"width": 1920, "height": 1080, "process": "excel.exe"}
    with pytest.raises(cu.ComputerUseError) as caught:
        cu.perform(
            allowed, driver, {"kind": "click", "x": 10, "y": 10}, screen=screen, approved=True
        )
    assert "not on the allow-list" in str(caught.value)


def test_an_unknown_foreground_process_is_refused(allowed):
    """An empty process name means we could not tell; refuse rather than guess."""
    driver = FakeDriver(process="")
    screen = {"width": 1920, "height": 1080, "process": ""}
    with pytest.raises(cu.ComputerUseError):
        cu.perform(
            allowed, driver, {"kind": "click", "x": 10, "y": 10}, screen=screen, approved=True
        )


def test_a_user_blocked_entry_is_case_insensitive(allowed):
    allowed.blocked = ["steam.exe"]
    assert allowed.is_blocked("Steam.EXE") is True


# ---------------------------------------------------------------------------
# 3. Coordinates come from the capture and are refused, not clamped.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "action",
    [
        {"kind": "click", "x": -1, "y": 10},
        {"kind": "click", "x": 1920, "y": 10},  # one past the last pixel
        {"kind": "click", "x": 10, "y": 1080},
        {"kind": "click", "x": 10.5, "y": 10},
        {"kind": "click", "x": "10", "y": 10},
        {"kind": "click", "x": True, "y": 10},
        {"kind": "type", "text": ""},
        {"kind": "type", "text": "x" * 2001},
        {"kind": "key", "keys": []},
        {"kind": "key", "keys": ["a", "b", "c", "d", "e"]},
        {"kind": "teleport", "x": 1, "y": 1},
    ],
)
def test_malformed_actions_are_refused(allowed, action):
    driver = FakeDriver()
    screen = {"width": 1920, "height": 1080, "process": "notepad.exe"}
    with pytest.raises(cu.ComputerUseError):
        cu.perform(allowed, driver, action, screen=screen, approved=True)
    assert driver.injected == []


def test_an_unknown_action_kind_is_refused_not_ignored(allowed):
    """Silently doing nothing would teach the model that its call succeeded."""
    decision = cu.validate_action(
        allowed,
        FakeDriver(),
        {"kind": "drag"},
        screen={"width": 1920, "height": 1080, "process": "notepad.exe"},
        approved=True,
    )
    assert decision.allowed is False
    assert "unknown action kind" in decision.reason


# ---------------------------------------------------------------------------
# 4. Captures are bounded and carry the process that produced them.
# ---------------------------------------------------------------------------


def test_a_capture_reports_the_foreground_process(allowed):
    driver = FakeDriver(process="notepad.exe")
    shot = cu.capture(driver)
    assert shot["process"] == "notepad.exe", (
        "the allow-list decision has to be made against what is actually in front of "
        "the user, so the process travels with the image"
    )
    assert shot["width"] == 1920 and shot["height"] == 1080


@pytest.mark.parametrize("monitor", [-1, 16, 99])
def test_an_out_of_range_monitor_is_refused(monitor):
    with pytest.raises(cu.ComputerUseError):
        cu.capture(FakeDriver(), monitor)


def test_an_oversized_capture_is_refused():
    with pytest.raises(cu.ComputerUseError) as caught:
        cu.capture(FakeDriver(width=8192, height=4320))
    assert "larger than" in str(caught.value)


def test_an_empty_capture_is_refused():
    driver = FakeDriver(width=0, height=0)
    with pytest.raises(cu.ComputerUseError):
        cu.capture(driver)


class ExplodingDriver:
    """A driver whose GDI call fails the way a real one can.

    Measured on a session without desktop access: ``BitBlt`` raises a bare
    ``RuntimeError``. A route only translates ``ComputerUseError``, so a driver
    exception escaping the policy layer became a 500 (AGENTS §2.39).
    """

    def capture(self, monitor: int):
        raise RuntimeError("BitBlt failed while capturing the screen")


def test_a_driver_failure_is_a_readable_error_never_a_raw_exception():
    with pytest.raises(cu.ComputerUseError) as caught:
        cu.capture(ExplodingDriver())
    # The reason travels: the reader of the 4xx can act on it.
    assert "BitBlt" in str(caught.value)
    # And it chains, so diagnostics keep the original stack.
    assert isinstance(caught.value.__cause__, RuntimeError)


# ---------------------------------------------------------------------------
# Application-name validation.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["", "   ", "C:\\Windows\\notepad.exe", "/usr/bin/x", "a\nb", "x" * 200],
)
def test_invalid_application_names_are_refused(value):
    with pytest.raises(cu.ComputerUseError):
        cu.normalize_app_name(value)


def test_application_names_are_deduplicated():
    assert cu.normalize_allow_list(["notepad.exe", "notepad.exe", "excel.exe"]) == [
        "notepad.exe",
        "excel.exe",
    ]


def test_the_allow_list_is_capped():
    with pytest.raises(cu.ComputerUseError):
        cu.normalize_allow_list([f"app{index}.exe" for index in range(65)])


def test_the_blocked_list_covers_every_shell_and_credential_store():
    """The blocked list is the only line of defence once an app is allow-listed.

    Measured 2026-12-08 (security audit): with the shipped table,
    `powershell_ise.exe`, `pwsh-preview.exe`, `wt.exe`, `bash.exe`, `wsl.exe`,
    `Keeper.exe`, `NordPass.exe`, `RoboForm.exe`, `Enpass.exe` and
    `Proton Pass.exe` all returned `blocked=False`. Combined with an allow-list
    entry that happens to match (`chrome` matches `chrome_password`), "approve
    Notepad" became "drive the password manager".

    Both directions: a list that blocked everything would also pass a one-sided
    test, and it would make the feature useless.
    """
    blocked_even_if_allow_listed = [
        "cmd.exe",
        "powershell.exe",
        "powershell_ise.exe",
        "pwsh.exe",
        "pwsh-preview.exe",
        "wt.exe",
        "WindowsTerminal.exe",
        "bash.exe",
        "wsl.exe",
        "git-bash.exe",
        "Keeper.exe",
        "NordPass.exe",
        "RoboForm.exe",
        "Enpass.exe",
        "Proton Pass.exe",
        "1Password.exe",
        "KeePassXC.exe",
        # The comment above the table promises `chrome_password` is caught by
        # `password`; the shipped table never contained that entry.
        "chrome_password",
    ]
    allow = cu.AllowList(["cmd", "powershell", "wt", "bash", "wsl", "keeper",
                          "nordpass", "roboform", "enpass", "proton", "password", "keepass"], [])
    for name in blocked_even_if_allow_listed:
        assert not allow.is_allowed(name), (
            f"{name} is clickable even though it is on the allow-list; the blocked "
            "list must win"
        )

    ordinary = cu.AllowList(["notepad", "chrome", "code", "explorer"], [])
    for name in ("notepad.exe", "chrome.exe", "Code.exe", "explorer.exe"):
        assert ordinary.is_allowed(name), (
            f"{name} must stay clickable, or the guard has become 'refuse everything'"
        )

