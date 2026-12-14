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


class InputBackend(Protocol):
    name: str

    async def prepare(self) -> None: ...
    async def play_path(self, points: list[Point]) -> None: ...
    async def button(self, button: str, down: bool) -> None: ...
    async def wheel(self, delta_y: float, delta_x: float = 0.0) -> None: ...
    async def key(self, key: str, down: bool) -> None: ...


class CDPBackend:
    name = "cdp"

    def __init__(self, page) -> None:
        self.page = page
        self._shift_for: dict[str, bool] = {}

    async def prepare(self) -> None:
        return None

    async def play_path(self, points: list[Point]) -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        for p in points:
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

    async def key(self, key: str, down: bool) -> None:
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
            await asyncio.to_thread(self.win.path, phys)

    async def button(self, button: str, down: bool) -> None:
        from .winwindow import OSInputError, hit_test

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

    async def key(self, key: str, down: bool) -> None:
        if key in _VK_NAMED:
            vk, ext = _VK_NAMED[key]
            self.win.key(vk, ext, down)
            return
        res = self.win.vk_for_char(key)
        if res == -1 or len(key) != 1:
            self.win.unicode(key, down)
            return
        vk, mods = res & 0xFF, (res >> 8) & 0xFF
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


def make_backend(page, mode: str) -> InputBackend:
    if mode == "cdp":
        return CDPBackend(page)
    if mode == "os":
        return OSBackend(page)
    raise ValueError(f"unknown input mode {mode!r} (use 'os' or 'cdp')")
