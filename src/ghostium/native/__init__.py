"""Loader for the native OS-input module.

Prefers the compiled C library (``ghostinput.dll``) for microsecond-accurate
playback. If it is missing, falls back to an equivalent ctypes implementation
(same OS calls, coarser timing).
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

IS_WINDOWS = sys.platform == "win32"


class _GiPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int), ("t", ctypes.c_double)]


class WinInput:
    """OS-level input on Windows (SendInput)."""

    native: bool = False

    def path(self, points: list[tuple[int, int, float]]) -> int: ...
    def button(self, button: int, down: bool) -> None: ...
    def wheel(self, delta: int, horizontal: bool = False) -> None: ...
    def key(self, vk: int, extended: bool, down: bool) -> None: ...
    def unicode(self, ch: str, down: bool) -> None: ...
    def vk_for_char(self, ch: str) -> int: ...
    def cursor_pos(self) -> tuple[int, int]: ...


class NativeWinInput(WinInput):
    native = True

    def __init__(self, dll_path: Path) -> None:
        lib = ctypes.CDLL(str(dll_path))
        lib.gi_init.restype = ctypes.c_int
        lib.gi_mouse_path.argtypes = [ctypes.POINTER(_GiPoint), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.gi_mouse_path.restype = ctypes.c_int
        lib.gi_mouse_button.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.gi_wheel.argtypes = [ctypes.c_int, ctypes.c_int]
        lib.gi_key.argtypes = [ctypes.c_ushort, ctypes.c_int, ctypes.c_int]
        lib.gi_unicode.argtypes = [ctypes.c_ushort, ctypes.c_int]
        lib.gi_vk_for_char.argtypes = [ctypes.c_ushort]
        lib.gi_vk_for_char.restype = ctypes.c_short
        lib.gi_cursor_pos.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        lib.gi_idle_ms.restype = ctypes.c_uint
        lib.gi_init()
        self._lib = lib
        self.abort = ctypes.c_int(0)

    def path(self, points):
        arr = (_GiPoint * len(points))(*[_GiPoint(int(x), int(y), float(t)) for x, y, t in points])
        self.abort.value = 0
        return self._lib.gi_mouse_path(arr, len(points), ctypes.byref(self.abort))

    def button(self, button, down):
        self._lib.gi_mouse_button(button, int(down))

    def wheel(self, delta, horizontal=False):
        self._lib.gi_wheel(int(delta), int(horizontal))

    def key(self, vk, extended, down):
        self._lib.gi_key(vk, int(extended), int(down))

    def unicode(self, ch, down):
        self._lib.gi_unicode(ord(ch), int(down))

    def vk_for_char(self, ch):
        return self._lib.gi_vk_for_char(ord(ch))

    def cursor_pos(self):
        x, y = ctypes.c_int(), ctypes.c_int()
        self._lib.gi_cursor_pos(ctypes.byref(x), ctypes.byref(y))
        return x.value, y.value

    def idle_ms(self) -> int:
        return self._lib.gi_idle_ms()


# ---------------------------------------------------------------- ctypes fallback
if IS_WINDOWS:
    ULONG_PTR = ctypes.c_size_t

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class CtypesWinInput(WinInput):
    native = False

    def __init__(self) -> None:
        self.u32 = ctypes.WinDLL("user32", use_last_error=True)
        try:
            self.u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            pass
        try:
            ctypes.WinDLL("winmm").timeBeginPeriod(1)
        except OSError:
            pass

    def _send(self, inp: _INPUT) -> None:
        self.u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    def _move(self, x: int, y: int) -> None:
        gm = self.u32.GetSystemMetrics
        vx, vy, vw, vh = gm(76), gm(77), max(gm(78), 2), max(gm(79), 2)
        inp = _INPUT(type=0)
        inp.u.mi = _MOUSEINPUT(int((x - vx) * 65535 / (vw - 1) + 0.5), int((y - vy) * 65535 / (vh - 1) + 0.5), 0, 0x0001 | 0x8000 | 0x4000, 0, 0)
        self._send(inp)

    def path(self, points):
        start = time.perf_counter()
        expect = None
        for x, y, t in points:
            target = start + t
            while (rem := target - time.perf_counter()) > 0:
                time.sleep(rem - 0.0015) if rem > 0.002 else None
            if expect is not None:
                cx, cy = self.cursor_pos()
                if abs(cx - expect[0]) > 3 or abs(cy - expect[1]) > 3:
                    return -1  # the user moved the mouse: yield
            self._move(int(x), int(y))
            expect = (int(x), int(y))
        return len(points)

    def idle_ms(self) -> int:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        li = LASTINPUTINFO(ctypes.sizeof(LASTINPUTINFO), 0)
        self.u32.GetLastInputInfo(ctypes.byref(li))
        return (ctypes.windll.kernel32.GetTickCount() - li.dwTime) & 0xFFFFFFFF

    def button(self, button, down):
        flags = [(0x0004, 0x0002), (0x0010, 0x0008), (0x0040, 0x0020)][button][1 if down else 0]
        inp = _INPUT(type=0)
        inp.u.mi = _MOUSEINPUT(0, 0, 0, flags, 0, 0)
        self._send(inp)

    def wheel(self, delta, horizontal=False):
        inp = _INPUT(type=0)
        inp.u.mi = _MOUSEINPUT(0, 0, ctypes.c_ulong(int(delta) & 0xFFFFFFFF).value, 0x01000 if horizontal else 0x0800, 0, 0)
        self._send(inp)

    def key(self, vk, extended, down):
        scan = self.u32.MapVirtualKeyW(vk, 0)
        inp = _INPUT(type=1)
        inp.u.ki = _KEYBDINPUT(vk, scan, (0x0001 if extended else 0) | (0 if down else 0x0002), 0, 0)
        self._send(inp)

    def unicode(self, ch, down):
        inp = _INPUT(type=1)
        inp.u.ki = _KEYBDINPUT(0, ord(ch), 0x0004 | (0 if down else 0x0002), 0, 0)
        self._send(inp)

    def vk_for_char(self, ch):
        return ctypes.c_short(self.u32.VkKeyScanW(ord(ch))).value

    def cursor_pos(self):
        p = wintypes.POINT()
        self.u32.GetCursorPos(ctypes.byref(p))
        return p.x, p.y


# ------------------------------------------------------------------- Linux X11
class X11Input:
    """OS-level input into one X display via XTest (native C lib, ctypes fallback)."""

    def __init__(self, display: str) -> None:
        self.display = display
        so = Path(os.environ.get("GHOSTIUM_NATIVE_X11", Path(__file__).with_name("libghostinput_x11.so")))
        self.native = so.exists()
        self.abort = ctypes.c_int(0)
        if self.native:
            lib = ctypes.CDLL(str(so))
            lib.gi_open.restype = ctypes.c_void_p
            lib.gi_open.argtypes = [ctypes.c_char_p]
            lib.gi_mouse_path.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GiPoint), ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
            lib.gi_button.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int]
            lib.gi_keysym.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int]
            lib.gi_cursor_pos.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
            self._lib = lib
            self._h = lib.gi_open(display.encode())
        else:
            import ctypes.util

            self._x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
            self._xt = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
            self._x.XOpenDisplay.restype = ctypes.c_void_p
            self._x.XOpenDisplay.argtypes = [ctypes.c_char_p]
            self._x.XFlush.argtypes = [ctypes.c_void_p]
            self._x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            self._x.XKeysymToKeycode.restype = ctypes.c_ubyte
            self._xt.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
            self._xt.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
            self._xt.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
            self._h = self._x.XOpenDisplay(display.encode())
        if not self._h:
            raise OSError(f"cannot open X display {display} (is Xvfb running and XTest available?)")

    def path(self, points):
        if self.native:
            arr = (_GiPoint * len(points))(*[_GiPoint(int(x), int(y), float(t)) for x, y, t in points])
            self.abort.value = 0
            return self._lib.gi_mouse_path(self._h, arr, len(points), ctypes.byref(self.abort))
        start = time.perf_counter()
        for x, y, t in points:
            while (rem := start + t - time.perf_counter()) > 0:
                time.sleep(rem - 0.0005) if rem > 0.001 else None
            self._xt.XTestFakeMotionEvent(self._h, -1, int(x), int(y), 0)
            self._x.XFlush(self._h)
        return len(points)

    def button(self, button: int, down: bool) -> None:
        if self.native:
            self._lib.gi_button(self._h, button, int(down))
        else:
            self._xt.XTestFakeButtonEvent(self._h, button, int(down), 0)
            self._x.XFlush(self._h)

    def keysym(self, keysym: int, down: bool) -> None:
        if self.native:
            self._lib.gi_keysym(self._h, keysym, int(down))
        else:
            kc = self._x.XKeysymToKeycode(self._h, keysym)
            if kc:
                self._xt.XTestFakeKeyEvent(self._h, kc, int(down), 0)
                self._x.XFlush(self._h)

    def cursor_pos(self) -> tuple[int, int]:
        if self.native:
            x, y = ctypes.c_int(), ctypes.c_int()
            self._lib.gi_cursor_pos(self._h, ctypes.byref(x), ctypes.byref(y))
            return x.value, y.value
        return (0, 0)


_instance: WinInput | None = None


def win_input() -> WinInput:
    """Return the process-wide Windows input driver (native if available)."""
    global _instance
    if not IS_WINDOWS:
        raise OSError("Windows OS-level input is only available on Windows")
    if _instance is None:
        dll = Path(os.environ.get("GHOSTIUM_NATIVE_DLL", Path(__file__).with_name("ghostinput.dll")))
        try:
            _instance = NativeWinInput(dll) if dll.exists() else CtypesWinInput()
        except OSError:
            _instance = CtypesWinInput()
    return _instance
