"""Win32 screen driver: capture the desktop, read the pointer, inject input.

This is the half `core/computer_use.py` was written against. The policy decides
*whether* an action may run; this module only knows *how*. Keeping them apart is
what lets the policy be tested without a display (46 tests) while this file is
verified by hand on a real machine.

**Every call here is behind the policy.** There is no "just click" entry point: the
only caller is `computer_use.perform`, after the escape hatch, the blocked list, the
allow-list and the approval check have all passed. A function added here that
bypasses that ordering re-opens the whole capability.

Why `ctypes` and not the Rust shell: the backend is a **separate process** from the
launcher, so a Rust command is not reachable from Python without inventing an IPC
channel that would itself need authentication. `ctypes` reaches the same Win32 APIs
directly and keeps the driver inside the process that already holds the policy.

Platform: Windows only. On any other platform `build_driver()` returns `None`, and
the API answers 503 — the same shape as a build with no driver at all.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import logging
import sys
from typing import Any

LOGGER = logging.getLogger("lunarshroud.backend.computer_use.win32")

IS_WINDOWS = sys.platform == "win32"

# --- Win32 constants -------------------------------------------------------

SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
CAPTUREBLT = 0x40000000

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# Virtual-key codes for the key names a model actually uses. A full table would be
# 200 entries of trivia; these cover the documented action vocabulary, and an
# unknown name is refused by the policy layer before it reaches here.
VK_BY_NAME: dict[str, int] = {
    "ctrl": 0x11,
    "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B,
    "meta": 0x5B,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}
# `a`-`z` and `0`-`9` map onto their ASCII upper-case codes.
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_BY_NAME[_ch] = ord(_ch.upper())
for _digit in "0123456789":
    VK_BY_NAME[_digit] = ord(_digit)
for _index in range(1, 13):
    VK_BY_NAME[f"f{_index}"] = 0x6F + _index


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG)),
    ]


class INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", INPUT_UNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class Win32Driver:
    """The concrete `ScreenDriver`. Constructing it binds the DLLs once."""

    def __init__(self) -> None:
        if not IS_WINDOWS:
            raise RuntimeError("the Win32 screen driver is Windows only")
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self._bind()

    def _bind(self) -> None:
        u, g = self.user32, self.gdi32
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        # `GetDC` / `ReleaseDC` live in **user32**, not gdi32 — they hand out a
        # device context for a window (or the whole screen when passed 0). Binding
        # them on gdi32 raises `function 'GetDC' not found` at construction time,
        # which is exactly how this was caught.
        u.GetDC.argtypes = [wintypes.HWND]
        u.GetDC.restype = wintypes.HDC
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.ReleaseDC.restype = ctypes.c_int

        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        g.BitBlt.restype = wintypes.BOOL
        g.GetDIBits.argtypes = [
            wintypes.HDC,
            wintypes.HBITMAP,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.POINTER(BITMAPINFO),
            wintypes.UINT,
        ]
        g.GetDIBits.restype = ctypes.c_int
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteDC.argtypes = [wintypes.HDC]

    # -- Screen ------------------------------------------------------------

    def _screen_size(self) -> tuple[int, int]:
        return (
            self.user32.GetSystemMetrics(0),
            self.user32.GetSystemMetrics(1),
        )

    def _foreground_process(self) -> str:
        """Process name of the foreground window's owner.

        Travels with every capture because the allow-list decision has to be made
        against what is actually in front of the user. Returns "" when the owner
        cannot be determined — the policy treats that as "not allowed".
        """
        hwnd = self.user32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        try:
            import psutil

            return psutil.Process(pid.value).name()
        except Exception:  # noqa: BLE001 - an unreadable owner is "unknown"
            return ""

    def capture(self, monitor: int = 0) -> dict[str, Any]:
        """Capture the primary screen as a top-down 32-bit DIB, then PNG.

        `monitor` is accepted for the multi-display case; this implementation always
        captures the primary display, which is why the config defaults to 0. A
        non-zero index is refused by the policy layer's own bound check rather than
        silently treated as 0, so a user asking for monitor 2 is not shown monitor 1
        and told it worked.
        """
        if monitor != 0:
            raise RuntimeError(
                "this build captures the primary display only; monitor "
                f"{monitor} is not supported"
            )
        width, height = self._screen_size()
        if width <= 0 or height <= 0:
            raise RuntimeError("the primary display reported no size")

        screen_dc = self.user32.GetDC(0)
        if not screen_dc:
            raise RuntimeError("could not get the screen device context")
        mem_dc = 0
        bitmap = 0
        try:
            mem_dc = self.gdi32.CreateCompatibleDC(screen_dc)
            bitmap = self.gdi32.CreateCompatibleBitmap(screen_dc, width, height)
            self.gdi32.SelectObject(mem_dc, bitmap)
            if not self.gdi32.BitBlt(
                mem_dc, 0, 0, width, height, screen_dc, 0, 0, SRCCOPY | CAPTUREBLT
            ):
                raise RuntimeError("BitBlt failed while capturing the screen")

            stride = width * 4
            buffer = ctypes.create_string_buffer(stride * height)
            info = BITMAPINFO()
            info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            info.bmiHeader.biWidth = width
            # Negative height requests a top-down DIB; without it every capture is
            # vertically mirrored and every click lands at the mirrored y.
            info.bmiHeader.biHeight = -height
            info.bmiHeader.biPlanes = 1
            info.bmiHeader.biBitCount = 32
            info.bmiHeader.biCompression = BI_RGB
            if not self.gdi32.GetDIBits(
                mem_dc, bitmap, 0, height, buffer, ctypes.byref(info), DIB_RGB_COLORS
            ):
                raise RuntimeError("GetDIBits failed while capturing the screen")
        finally:
            if bitmap:
                self.gdi32.DeleteObject(bitmap)
            if mem_dc:
                self.gdi32.DeleteDC(mem_dc)
            if screen_dc:
                self.user32.ReleaseDC(0, screen_dc)

        return {
            "width": width,
            "height": height,
            "png_base64": _bgra_to_png_base64(buffer.raw, width, height),
            "process": self._foreground_process(),
        }

    def pointer(self) -> tuple[int, int]:
        point = wintypes.POINT()
        if not self.user32.GetCursorPos(ctypes.byref(point)):
            raise RuntimeError("GetCursorPos failed")
        return point.x, point.y

    # -- Input -------------------------------------------------------------

    def _send(self, entries: list[INPUT]) -> None:
        if not entries:
            return
        array = (INPUT * len(entries))(*entries)
        sent = self.user32.SendInput(len(entries), array, ctypes.sizeof(INPUT))
        if sent != len(entries):
            # Not a warning: a partial injection leaves the desktop in a state the
            # next action does not expect (a held modifier, a button still down).
            raise RuntimeError(
                f"SendInput injected {sent} of {len(entries)} events"
            )

    @staticmethod
    def _mouse(flags: int, x: int = 0, y: int = 0, data: int = 0) -> INPUT:
        entry = INPUT(type=INPUT_MOUSE)
        entry.union.mi = MOUSEINPUT(x, y, data, flags, 0, None)
        return entry

    @staticmethod
    def _key(vk: int, up: bool = False) -> INPUT:
        entry = INPUT(type=INPUT_KEYBOARD)
        flags = KEYEVENTF_KEYUP if up else 0
        entry.union.ki = KEYBDINPUT(vk, 0, flags, 0, None)
        return entry

    def _move_to(self, x: int, y: int) -> None:
        """Absolute move in the 0..65535 normalised space SendInput expects."""
        width, height = self._screen_size()
        if width <= 0 or height <= 0:
            raise RuntimeError("the primary display reported no size")
        nx = int(x * 65535 / max(1, width - 1))
        ny = int(y * 65535 / max(1, height - 1))
        self._send(
            [self._mouse(MOUSEEVENTF_MOVE | 0x8000 | 0x4000, nx, ny)]
        )

    def inject(self, action: dict[str, Any]) -> dict[str, Any]:
        """Perform one already-validated action.

        The policy layer has checked the kind, the coordinate bounds and the
        approval; this function does not re-decide anything. It **does** refuse an
        unknown key name, because that is a fact about this machine's key table
        rather than about the request.
        """
        kind = str(action.get("kind") or "")
        if kind == "move":
            self._move_to(int(action["x"]), int(action["y"]))
            return {"moved": [int(action["x"]), int(action["y"])]}
        if kind == "click":
            self._move_to(int(action["x"]), int(action["y"]))
            button = str(action.get("button") or "left").lower()
            down, up = (
                (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP)
                if button == "right"
                else (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP)
            )
            self._send([self._mouse(down), self._mouse(up)])
            return {"clicked": [int(action["x"]), int(action["y"])], "button": button}
        if kind == "scroll":
            amount = int(action.get("amount") or 0)
            self._send([self._mouse(MOUSEEVENTF_WHEEL, data=amount)])
            return {"scrolled": amount}
        if kind == "type":
            text = str(action.get("text") or "")
            # Unicode injection: layout-independent, so a Chinese or Cyrillic string
            # is typed as itself rather than as whatever the current layout maps.
            entries: list[INPUT] = []
            for char in text:
                code = ord(char)
                entry = INPUT(type=INPUT_KEYBOARD)
                entry.union.ki = KEYBDINPUT(0, code, KEYEVENTF_UNICODE, 0, None)
                entries.append(entry)
                release = INPUT(type=INPUT_KEYBOARD)
                release.union.ki = KEYBDINPUT(
                    0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, 0, None
                )
                entries.append(release)
            self._send(entries)
            return {"typed": len(text)}
        if kind == "key":
            names = [str(item).lower() for item in action.get("keys") or []]
            codes: list[int] = []
            for name in names:
                code = VK_BY_NAME.get(name)
                if code is None:
                    raise RuntimeError(f"unknown key name: {name}")
                codes.append(code)
            # Press in order, release in reverse: Ctrl+Shift+S must not release Ctrl
            # before S, or the application sees a different shortcut.
            self._send([self._key(code) for code in codes])
            self._send([self._key(code, up=True) for code in reversed(codes)])
            return {"keys": names}
        raise RuntimeError(f"the driver does not implement action kind: {kind}")


def _bgra_to_png_base64(raw: bytes, width: int, height: int) -> str:
    """Convert a 32-bit BGRA DIB to a base64 PNG.

    Pillow is not a dependency (it is not in `requirements.txt`, and adding it for
    one call would grow the package). PNG encoding here is deliberately minimal:
    one filter byte per row, zlib-compressed, which is what every PNG decoder
    expects. Bigger than Pillow's output, correct all the same.
    """
    import base64
    import struct
    import zlib

    expected = width * height * 4
    if len(raw) < expected:
        raise RuntimeError("the capture buffer was shorter than the reported size")

    # BGRA → RGBA, dropping the alpha channel's placeholder byte (GetDIBits leaves
    # it 0, which would render a fully transparent image).
    rows = bytearray()
    for y in range(height):
        start = y * width * 4
        rows.append(0)  # filter type 0 (None)
        line = bytearray(width * 3)
        source = raw[start : start + width * 4]
        for index in range(width):
            blue = source[index * 4]
            green = source[index * 4 + 1]
            red = source[index * 4 + 2]
            line[index * 3] = red
            line[index * 3 + 1] = green
            line[index * 3 + 2] = blue
        rows.extend(line)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )
    return base64.b64encode(png).decode("ascii")


def build_driver() -> Win32Driver | None:
    """Construct the driver, or return None when this platform cannot provide one.

    A `None` return is an expected state, not an error: the source-run channel on a
    non-Windows machine and any build without the capability land here, and the API
    turns it into a 503 that names the reason.
    """
    if not IS_WINDOWS:
        return None
    try:
        return Win32Driver()
    except Exception:  # noqa: BLE001 - a missing DLL is "no driver", not a crash
        LOGGER.exception("the Win32 screen driver could not be initialised")
        return None
