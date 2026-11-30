"""The Win32 driver: structure, key table, and the states that must not crash.

The driver touches a real desktop, so the tests here deliberately avoid clicking or
typing into whatever window happens to be focused. What is verified:
 * the key table covers the documented vocabulary and nothing ambiguous;
 * an unknown key is refused rather than skipped;
 * a monitor index this build does not support is refused, not silently treated as 0;
 * the BGRA→PNG encoder produces a structurally valid PNG (chunk CRCs verified);
 * `build_driver()` returns `None` instead of raising when the platform cannot.

The real capture and injection were verified by hand on Windows: pointer read,
1707×1067 capture, foreground process name, `move` to a point and back.
"""
from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core import computer_use_win32 as driver  # noqa: E402


def test_the_key_table_covers_the_documented_vocabulary():
    # Modifiers, navigation, function keys, letters and digits: the names a model
    # actually emits. A missing entry surfaces as a runtime refusal, which is the
    # right failure, but the common ones must not be missing.
    for name in (
        "ctrl",
        "shift",
        "alt",
        "win",
        "enter",
        "esc",
        "tab",
        "space",
        "backspace",
        "delete",
        "home",
        "end",
        "pageup",
        "pagedown",
        "up",
        "down",
        "left",
        "right",
    ):
        assert name in driver.VK_BY_NAME, f"{name} is missing from the key table"
    for letter in "abcdefghijklmnopqrstuvwxyz":
        assert driver.VK_BY_NAME[letter] == ord(letter.upper())
    for digit in "0123456789":
        assert driver.VK_BY_NAME[digit] == ord(digit)
    for index in range(1, 13):
        assert f"f{index}" in driver.VK_BY_NAME


def test_an_unknown_key_is_refused_rather_than_skipped():
    """A skipped key produces a different shortcut, which is worse than failing."""
    if not driver.IS_WINDOWS:
        pytest.skip("the Win32 driver is Windows only")
    instance = driver.build_driver()
    if instance is None:
        pytest.skip("no screen driver on this machine")
    with pytest.raises(RuntimeError) as caught:
        instance.inject({"kind": "key", "keys": ["ctrl", "not-a-key"]})
    assert "unknown key" in str(caught.value)


def test_a_monitor_this_build_cannot_capture_is_refused():
    """Silently capturing the primary display would tell the user monitor 2 worked."""
    if not driver.IS_WINDOWS:
        pytest.skip("the Win32 driver is Windows only")
    instance = driver.build_driver()
    if instance is None:
        pytest.skip("no screen driver on this machine")
    with pytest.raises(RuntimeError) as caught:
        instance.capture(2)
    assert "primary display only" in str(caught.value)


def test_build_driver_returns_none_instead_of_raising(monkeypatch):
    """A missing capability is a state, not an exception.

    `lifespan` calls this at startup; raising there would take the whole backend
    down for an optional feature.
    """
    monkeypatch.setattr(driver, "IS_WINDOWS", False)
    assert driver.build_driver() is None


def test_an_unknown_action_kind_is_refused():
    if not driver.IS_WINDOWS:
        pytest.skip("the Win32 driver is Windows only")
    instance = driver.build_driver()
    if instance is None:
        pytest.skip("no screen driver on this machine")
    with pytest.raises(RuntimeError) as caught:
        instance.inject({"kind": "teleport"})
    assert "does not implement" in str(caught.value)


# ---------------------------------------------------------------------------
# The PNG encoder is pure and must produce a decodable file.
# ---------------------------------------------------------------------------


def _parse_png(raw: bytes) -> list[tuple[str, int, bool]]:
    assert raw[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    chunks: list[tuple[str, int, bool]] = []
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos : pos + 4])[0]
        tag = raw[pos + 4 : pos + 8]
        payload = raw[pos + 8 : pos + 8 + length]
        crc = struct.unpack(">I", raw[pos + 8 + length : pos + 12 + length])[0]
        chunks.append(
            (tag.decode("ascii"), length, (zlib.crc32(tag + payload) & 0xFFFFFFFF) == crc)
        )
        pos += 12 + length
    return chunks


def test_the_encoder_produces_a_structural_png():
    """Every chunk's CRC must check out — a bad CRC means no decoder will open it."""
    import base64

    width, height = 4, 3
    # Solid red in BGRA: the encoder's job is to reorder to RGBA.
    raw = bytes([0, 0, 255, 0]) * (width * height)
    encoded = driver._bgra_to_png_base64(raw, width, height)
    png = base64.b64decode(encoded)

    chunks = _parse_png(png)
    tags = [tag for tag, _length, _ok in chunks]
    assert tags == ["IHDR", "IDAT", "IEND"]
    assert all(ok for _tag, _length, ok in chunks), f"a chunk CRC is wrong: {chunks}"

    # IHDR: width, height, bit depth 8, colour type 2 (truecolour RGB).
    ihdr = png[16:29]
    w, h = struct.unpack(">II", ihdr[:8])
    assert (w, h) == (width, height)
    assert ihdr[8] == 8, "bit depth must be 8"
    assert ihdr[9] == 2, "colour type must be 2 (RGB), not 6 (RGBA with a zero alpha)"


def test_the_encoder_drops_the_placeholder_alpha():
    """GetDIBits leaves alpha at 0; keeping it would render a transparent image."""
    import base64

    raw = bytes([0, 0, 255, 0])
    png = base64.b64decode(driver._bgra_to_png_base64(raw, 1, 1))
    # Colour type 2 has no alpha channel at all, which is the point.
    assert png[16 + 9] == 2


def test_a_short_buffer_is_refused():
    with pytest.raises(RuntimeError) as caught:
        driver._bgra_to_png_base64(b"\x00\x00", 10, 10)
    assert "shorter than the reported size" in str(caught.value)
