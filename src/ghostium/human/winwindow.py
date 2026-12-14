"""Locate a page's viewport on the physical screen (Windows).

Uses the browser-side CDP call ``Browser.getWindowForTarget`` (invisible to the
page) to get window bounds, matches them against top-level Chrome windows,
then reads the exact viewport rect from the render-widget child window.
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass


class OSInputError(RuntimeError):
    pass


@dataclass
class ViewportGeometry:
    hwnd: int
    origin_x: int   # physical px of viewport top-left
    origin_y: int
    scale: float    # physical px per CSS px

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        return round(self.origin_x + x * self.scale), round(self.origin_y + y * self.scale)


if sys.platform == "win32":
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.GetAncestor.restype = wintypes.HWND
    _u32.GetForegroundWindow.restype = wintypes.HWND
    _u32.WindowFromPoint.restype = wintypes.HWND
    _u32.WindowFromPoint.argtypes = [wintypes.POINT]


def _class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    _u32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _u32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _top_level_chrome_windows() -> list[int]:
    found: list[int] = []

    def cb(hwnd, _):
        if _u32.IsWindowVisible(hwnd) and _class_name(hwnd) == "Chrome_WidgetWin_1":
            found.append(hwnd)
        return True

    _u32.EnumWindows(_WNDENUMPROC(cb), 0)
    return found


def _render_widget(parent) -> int | None:
    best: tuple[int, int] | None = None

    def cb(hwnd, _):
        nonlocal best
        if _u32.IsWindowVisible(hwnd) and _class_name(hwnd) == "Chrome_RenderWidgetHostHWND":
            l, t, r, b = _rect(hwnd)
            area = (r - l) * (b - t)
            if best is None or area > best[1]:
                best = (hwnd, area)
        return True

    _u32.EnumChildWindows(parent, _WNDENUMPROC(cb), 0)
    return best[0] if best else None


async def locate_viewport(page) -> ViewportGeometry:
    if sys.platform != "win32":
        raise OSInputError("OS-level input on this platform is not implemented yet (Linux XTest is Phase 3)")
    session = await page.context.new_cdp_session(page)
    try:
        win = await session.send("Browser.getWindowForTarget")
    finally:
        await session.detach()
    b = win["bounds"]
    if b.get("windowState") == "minimized":
        raise OSInputError("browser window is minimized")
    metrics = await page.evaluate(
        "() => ({dpr: devicePixelRatio, ow: outerWidth, oh: outerHeight, iw: innerWidth, ih: innerHeight})"
    )
    scale = float(metrics["dpr"])
    exp = (b["left"] * scale, b["top"] * scale, b["width"] * scale, b["height"] * scale)

    best_hwnd, best_score = None, float("inf")
    for hwnd in _top_level_chrome_windows():
        l, t, r, btm = _rect(hwnd)
        score = abs(l - exp[0]) + abs(t - exp[1]) + abs((r - l) - exp[2]) + abs((btm - t) - exp[3])
        if score < best_score:
            best_hwnd, best_score = hwnd, score
    if best_hwnd is None or best_score > 64:
        raise OSInputError("could not match the browser window on screen (is it on a visible desktop?)")

    widget = _render_widget(best_hwnd)
    if widget:
        ox, oy, _, _ = _rect(widget)
    else:  # fall back to window rect + browser-chrome insets
        l, t, _, _ = _rect(best_hwnd)
        ox = round(l + (metrics["ow"] - metrics["iw"]) / 2 * scale)
        oy = round(t + (metrics["oh"] - metrics["ih"]) * scale)
    return ViewportGeometry(best_hwnd, ox, oy, scale)


def ensure_foreground(hwnd: int) -> None:
    if _u32.GetAncestor(_u32.GetForegroundWindow(), 2) == hwnd:
        return
    _u32.SetForegroundWindow(hwnd)
    if _u32.GetAncestor(_u32.GetForegroundWindow(), 2) != hwnd:
        raise OSInputError(
            "browser window is not in the foreground; OS-level input needs focus "
            "(don't use the mouse/keyboard while a session runs, or use input='cdp')"
        )


def is_foreground(hwnd: int) -> bool:
    return _u32.GetAncestor(_u32.GetForegroundWindow(), 2) == hwnd


def hit_test(hwnd: int, sx: int, sy: int) -> bool:
    """True if the physical screen point belongs to the browser window (not covered)."""
    under = _u32.WindowFromPoint(wintypes.POINT(sx, sy))
    return bool(under) and _u32.GetAncestor(under, 2) == hwnd
