"""Input delivery backends.

All coordinates handed to a backend are CSS pixels relative to the main-frame
viewport (what ``locator.bounding_box()`` returns).

- ``OSBackend``: real OS input path (Windows SendInput via the native C module).
- ``CDPBackend``: Chrome DevTools Input domain. Trusted events, works headless,
  but skips the OS input pipeline.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Protocol

from .keyboard import NAMED_KEYS, US_LAYOUT
from .mouse import Point

BUTTONS = {"left": 0, "right": 1, "middle": 2}


class UserActive(Exception):
    """The person at the computer took the mouse/keyboard: stop and yield."""


class InputBackend(Protocol):
    name: str

    async def prepare(self) -> None: ...
    async def play_path(self, points: list[Point]) -> None: ...
    async def button(self, button: str, down: bool) -> None: ...
    async def wheel(self, delta_y: float, delta_x: float = 0.0) -> None: ...
    async def key(self, key: str, down: bool, auto_shift: bool = True) -> None: ...


class CDPBackend:
    name = "cdp"

    def __init__(self, page) -> None:
        self.page = page
        self._shift_for: dict[str, bool] = {}

    async def prepare(self) -> None:
        return None

    MAX_HZ = 500  # one CDP round-trip per event: higher rates aren't reliable

    async def play_path(self, points: list[Point]) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        last_t = -1.0
        for i, p in enumerate(points):
            if i + 1 < len(points) and p.t - last_t < 1.0 / self.MAX_HZ:
                continue  # thin high-rate paths; always keep the final point
            last_t = p.t
            delay = start + p.t - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            await self.page.mouse.move(p.x, p.y)

    async def button(self, button: str, down: bool) -> None:
        if down:
            await self.page.mouse.down(button=button)
        else:
            await self.page.mouse.up(button=button)

    async def wheel(self, delta_y: float, delta_x: float = 0.0) -> None:
        await self.page.mouse.wheel(delta_x, delta_y)

    async def key(self, key: str, down: bool, auto_shift: bool = True) -> None:
        kb = self.page.keyboard
        if key in NAMED_KEYS:
            await (kb.down(key) if down else kb.up(key))
            return
        mapped = US_LAYOUT.get(key)
        if mapped is None:  # not on a US keyboard: behave like an IME commit
            if down:
                await kb.insert_text(key)
            return
        code, shift = mapped
        shift = shift and auto_shift  # caller holds Shift itself (with human lead/lag timing)
        if down:
            if shift:
                await kb.down("Shift")
            await kb.down(code)
        else:
            await kb.up(code)
            if shift:
                await kb.up("Shift")


_VK_NAMED = {
    "Enter": (0x0D, False), "Backspace": (0x08, False), "Tab": (0x09, False), "Escape": (0x1B, False),
    "ArrowUp": (0x26, True), "ArrowDown": (0x28, True), "ArrowLeft": (0x25, True), "ArrowRight": (0x27, True),
    "Home": (0x24, True), "End": (0x23, True), "PageUp": (0x21, True), "PageDown": (0x22, True),
    "Delete": (0x2E, True), "Shift": (0x10, False), "Control": (0x11, False), "Alt": (0x12, False),
    "Meta": (0x5B, True),
}
_MODIFIER_VKS = [(1, 0x10), (2, 0x11), (4, 0x12)]  # VkKeyScan shift-state bits


class OSBackend:
    """Windows SendInput backend. Moves the real cursor: don't touch the mouse while it runs."""

    name = "os"

    def __init__(self, page) -> None:
        if sys.platform != "win32":
            raise OSError("OS backend currently supports Windows only (Linux XTest is Phase 3); use input='cdp'")
        from ..native import win_input

        self.page = page
        self.win = win_input()
        self.geo = None

    async def prepare(self) -> None:
        from .winwindow import ensure_foreground, locate_viewport

        await self.page.bring_to_front()
        self.geo = await locate_viewport(self.page)
        ensure_foreground(self.geo.hwnd)

    def _screen(self, x: float, y: float) -> tuple[int, int]:
        if self.geo is None:
            raise RuntimeError("prepare() must be called first")
        return self.geo.to_screen(x, y)

    async def play_path(self, points: list[Point]) -> None:
        phys: list[tuple[int, int, float]] = []
        for p in points:
            sx, sy = self._screen(p.x, p.y)
            if phys and phys[-1][0] == sx and phys[-1][1] == sy:
                continue  # hardware only reports actual movement
            phys.append((sx, sy, p.t))
        if phys:
            # native playback runs off the event loop with a high-resolution clock
            if await asyncio.to_thread(self.win.path, phys) == -1:
                raise UserActive("mouse moved by the user")

    # --------------------------------------------------- yielding to the user
    IDLE_BEFORE_RESUME = 3.0  # seconds without user input before we continue

    def _check_focus(self) -> None:
        from .winwindow import is_foreground

        if self.geo is not None and not is_foreground(self.geo.hwnd):
            raise UserActive("user switched to another window")

    async def wait_user_idle(self) -> None:
        import logging

        if self.win.idle_ms() >= self.IDLE_BEFORE_RESUME * 1000:
            return
        logging.getLogger("ghostium").info("you're using the computer: paused, resuming %.0fs after you stop", self.IDLE_BEFORE_RESUME)
        while self.win.idle_ms() < self.IDLE_BEFORE_RESUME * 1000:
            await asyncio.sleep(0.25)

    def current_pos(self) -> tuple[float, float] | None:
        """Real cursor position in viewport CSS px (to re-plan after the user moved it)."""
        if self.geo is None:
            return None
        sx, sy = self.win.cursor_pos()
        return (sx - self.geo.origin_x) / self.geo.scale, (sy - self.geo.origin_y) / self.geo.scale

    async def button(self, button: str, down: bool) -> None:
        from .winwindow import OSInputError, hit_test

        if down:
            self._check_focus()
        if down and self.geo is not None:
            cx, cy = self.win.cursor_pos()
            if not hit_test(self.geo.hwnd, cx, cy):
                raise OSInputError("another window covers the click point; refusing to click outside the browser")
        self.win.button(BUTTONS[button], down)

    async def wheel(self, delta_y: float, delta_x: float = 0.0) -> None:
        # Chrome on Windows scrolls ~100 CSS px per 120-unit notch (3 lines)
        if delta_y:
            self.win.wheel(-round(delta_y / 100 * 120))
        if delta_x:
            self.win.wheel(round(delta_x / 100 * 120), horizontal=True)

    async def key(self, key: str, down: bool, auto_shift: bool = True) -> None:
        if down:
            self._check_focus()  # never type into a window the user switched to
        if key in _VK_NAMED:
            vk, ext = _VK_NAMED[key]
            self.win.key(vk, ext, down)
            return
        res = self.win.vk_for_char(key)
        if res == -1 or len(key) != 1:
            self.win.unicode(key, down)
            return
        vk, mods = res & 0xFF, (res >> 8) & 0xFF
        if not auto_shift:
            mods &= ~1  # Shift is held by the caller
        if down:
            for bit, mvk in _MODIFIER_VKS:
                if mods & bit:
                    self.win.key(mvk, False, True)
            self.win.key(vk, False, True)
        else:
            self.win.key(vk, False, False)
            for bit, mvk in reversed(_MODIFIER_VKS):
                if mods & bit:
                    self.win.key(mvk, False, False)


_X11_NAMED = {
    "Enter": 0xFF0D, "Backspace": 0xFF08, "Tab": 0xFF09, "Escape": 0xFF1B, "ArrowLeft": 0xFF51, "ArrowUp": 0xFF52,
    "ArrowRight": 0xFF53, "ArrowDown": 0xFF54, "Home": 0xFF50, "End": 0xFF57, "PageUp": 0xFF55, "PageDown": 0xFF56,
    "Delete": 0xFFFF, "Shift": 0xFFE1, "Control": 0xFFE3, "Alt": 0xFFE9, "Meta": 0xFFEB,
}


class X11Backend:
    """Linux: real X server input (XTest) into the session's own display (e.g. a private Xvfb)."""

    name = "os"
    WHEEL_PX = 120.0  # measured: Chrome 159 on X11 scrolls 120 px per wheel notch (animated, ~150 ms)

    def __init__(self, page, display: str) -> None:
        from ..native import X11Input

        self.page = page
        self.x = X11Input(display)
        self._acc = [0.0, 0.0]  # sub-notch wheel remainder (y, x)
        self.origin = (0.0, 0.0)
        self.scale = 1.0

    async def prepare(self) -> None:
        session = await self.page.context.new_cdp_session(self.page)
        try:
            b = (await session.send("Browser.getWindowForTarget"))["bounds"]
        finally:
            await session.detach()
        m = await self.page.evaluate("() => [outerWidth, outerHeight, innerWidth, innerHeight, devicePixelRatio]")
        ow, oh, iw, ih, dpr = m
        self.scale = float(dpr)
        self.origin = ((b["left"] + (ow - iw) / 2) * self.scale, (b["top"] + (oh - ih)) * self.scale)
        await self.page.bring_to_front()

    async def play_path(self, points: list[Point]) -> None:
        phys: list[tuple[int, int, float]] = []
        for p in points:
            sx, sy = round(self.origin[0] + p.x * self.scale), round(self.origin[1] + p.y * self.scale)
            if phys and phys[-1][:2] == (sx, sy):
                continue
            phys.append((sx, sy, p.t))
        if phys:
            await asyncio.to_thread(self.x.path, phys)

    async def button(self, button: str, down: bool) -> None:
        self.x.button({"left": 1, "middle": 2, "right": 3}[button], down)

    async def wheel(self, delta_y: float, delta_x: float = 0.0) -> None:
        # Core X11 wheels only click in whole notches. A trackpad-style scroll arrives as
        # many small deltas: add them up and click once half a notch has built up, so
        # the total distance matches what was asked (not one full notch per tiny delta).
        for i, (delta, neg, pos) in enumerate(((delta_y, 4, 5), (delta_x, 6, 7))):
            self._acc[i] += delta
            n = round(self._acc[i] / self.WHEEL_PX)
            self._acc[i] -= n * self.WHEEL_PX
            for _ in range(abs(n)):
                b = pos if n > 0 else neg
                self.x.button(b, True)
                self.x.button(b, False)

    async def key(self, key: str, down: bool, auto_shift: bool = True) -> None:
        if key in _X11_NAMED:
            self.x.keysym(_X11_NAMED[key], down)
            return
        if key in US_LAYOUT:
            code, shift = US_LAYOUT[key]
            shift = shift and auto_shift
            # press the unshifted key of the same physical key, plus Shift if needed
            base = next(c for c, (cd, s) in US_LAYOUT.items() if cd == code and not s)
            sym = ord(base)
        else:  # outside the US layout: X11 Unicode keysym
            shift, sym = False, 0x01000000 + ord(key)
        if down:
            if shift:
                self.x.keysym(0xFFE1, True)
            self.x.keysym(sym, True)
        else:
            self.x.keysym(sym, False)
            if shift:
                self.x.keysym(0xFFE1, False)


def make_backend(page, mode: str, display: str | None = None) -> InputBackend:
    if mode == "cdp":
        return CDPBackend(page)
    if mode == "os":
        if sys.platform.startswith("linux"):
            import os

            disp = display or os.environ.get("DISPLAY")
            if not disp:
                raise OSError("OS input on Linux needs an X display (use display='virtual')")
            return X11Backend(page, disp)
        return OSBackend(page)
    raise ValueError(f"unknown input mode {mode!r} (use 'os' or 'cdp')")
