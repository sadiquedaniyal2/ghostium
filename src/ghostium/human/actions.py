"""High-level human actions: move, click, type, scroll, select."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from .backends import InputBackend, make_backend
from .keyboard import plan_scroll, plan_typing
from .mouse import Point, landing_point, trajectory
from .persona import Persona


class Human:
    """Drive a page like a person.

    ``page.human.click("#buy")``, ``.type("#q", "hello")``, ``.scroll_by(800)``,
    ``.select("#country", "Pakistan")``.
    """

    def __init__(self, page, *, input: str = "cdp", persona: Persona | None = None, seed: int | None = None,
                 mouse_model: str = "auto", display: str | None = None) -> None:
        """``mouse_model``: "auto" (learned if trained, else rules), "learned", or "rules"."""
        self.page = page
        self.backend: InputBackend = make_backend(page, input, display)
        self.persona = persona or Persona()
        self.rng = random.Random(seed)
        self.pos: tuple[float, float] | None = None
        self._lock = asyncio.Lock()
        self.learned = None
        if mouse_model in ("auto", "learned"):
            from .learned import load_default

            self.learned = load_default()
            if self.learned is None and mouse_model == "learned":
                raise RuntimeError("no trained mouse model found (run: ghostium record, then ghostium train)")

    # -------------------------------------------------------------- helpers
    def _locator(self, target: Any):
        return self.page.locator(target).first if isinstance(target, str) else target

    async def _viewport(self) -> tuple[float, float]:
        size = self.page.viewport_size
        if size:
            return size["width"], size["height"]
        v = await self.page.evaluate("() => [innerWidth, innerHeight]")
        return v[0], v[1]

    async def pause(self, lo: float = 0.15, hi: float = 0.6) -> None:
        await asyncio.sleep(self.rng.uniform(lo, hi))

    # ----------------------------------------------------------------- mouse
    async def move_to(self, x: float, y: float, *, target_width: float = 24.0) -> None:
        if self.pos is None:
            w, h = await self._viewport()
            self.pos = (self.rng.uniform(0.3, 0.7) * w, self.rng.uniform(0.3, 0.7) * h)
        if self.learned is not None:
            raw = self.learned.trajectory(self.pos, (x, y), target_width=target_width, hz=self.persona.hz, speed=self.persona.speed)
            pts = [Point(px, py, pt) for px, py, pt in raw]
        else:
            pts = trajectory(self.pos, (x, y), target_width=target_width, persona=self.persona, rng=self.rng)
        await self.backend.play_path(pts)
        self.pos = (x, y)

    async def _box(self, locator) -> dict:
        await locator.wait_for(state="visible")
        await self.scroll_into_view(locator)
        box = await locator.bounding_box()
        if box is None:
            raise RuntimeError("element has no bounding box (hidden or detached)")
        return box

    async def hover(self, target: Any) -> None:
        async with self._lock:
            await self.backend.prepare()
            loc = self._locator(target)
            box = await self._box(loc)
            x, y = landing_point(box, self.persona, self.rng)
            await self.move_to(x, y, target_width=min(box["width"], box["height"]))

    async def click(self, target: Any = None, *, button: str = "left", count: int = 1) -> None:
        """Move to the element (or click in place if ``target`` is None) and click."""
        async with self._lock:
            await self.backend.prepare()
            if target is not None:
                loc = self._locator(target)
                box = await self._box(loc)
                x, y = landing_point(box, self.persona, self.rng)
                await self.move_to(x, y, target_width=min(box["width"], box["height"]))
                await asyncio.sleep(self.rng.uniform(0.04, 0.16))  # settle before pressing
            for i in range(count):
                await self.backend.button(button, True)
                await asyncio.sleep(self.rng.lognormvariate(-2.55, 0.25))  # ~80 ms hold
                await self.backend.button(button, False)
                if i + 1 < count:
                    await asyncio.sleep(self.rng.uniform(0.07, 0.14))

    async def click_box(self, box: dict) -> None:
        """Click inside a viewport rect (used when the target was found by geometry)."""
        async with self._lock:
            await self.backend.prepare()
            x, y = landing_point(box, self.persona, self.rng)
            await self.move_to(x, y, target_width=min(box["width"], box["height"]))
            await asyncio.sleep(self.rng.uniform(0.04, 0.16))
            await self.backend.button("left", True)
            await asyncio.sleep(self.rng.lognormvariate(-2.55, 0.25))
            await self.backend.button("left", False)

    async def scroll_at(self, box: dict, delta_y: float) -> None:
        """Wheel-scroll with the pointer over ``box`` (scrolls that container, e.g. a dropdown list)."""
        async with self._lock:
            await self.backend.prepare()
            if self.pos is None or not (box["x"] <= self.pos[0] <= box["x"] + box["width"] and box["y"] <= self.pos[1] <= box["y"] + box["height"]):
                x, y = landing_point(box, self.persona, self.rng)
                await self.move_to(x, y, target_width=min(box["width"], box["height"]))
            await self._scroll(delta_y)

    # -------------------------------------------------------------- keyboard
    async def press(self, key: str) -> None:
        async with self._lock:
            await self.backend.prepare()
            await self._press(key)

    async def _press(self, key: str, dwell: float | None = None) -> None:
        await self.backend.key(key, True)
        await asyncio.sleep(dwell if dwell is not None else self.rng.lognormvariate(-2.45, 0.25))
        await self.backend.key(key, False)

    async def type(self, target: Any, text: str, *, clear: bool = False) -> None:
        """Click into ``target`` (if given) and type ``text`` with human keystroke dynamics."""
        if target is not None:
            await self.click(target)
        async with self._lock:
            await self.backend.prepare()
            if clear:
                await self.backend.key("Control", True)
                await self._press("a")
                await self.backend.key("Control", False)
                await asyncio.sleep(self.rng.uniform(0.08, 0.2))
                await self._press("Backspace")
            for act in plan_typing(text, self.persona, self.rng):
                await asyncio.sleep(act.delay)
                await self._press(act.key, act.dwell)

    # ---------------------------------------------------------------- scroll
    async def scroll_by(self, delta_y: float) -> None:
        async with self._lock:
            await self.backend.prepare()
            await self._scroll(delta_y)

    async def _scroll(self, delta_y: float) -> None:
        for dy, delay in plan_scroll(delta_y, self.persona, self.rng):
            await asyncio.sleep(delay)
            await self.backend.wheel(dy)

    async def scroll_into_view(self, locator, *, max_steps: int = 40) -> None:
        """Wheel-scroll (not scrollIntoView) until the element is comfortably on screen."""
        _, vh = await self._viewport()
        for _ in range(max_steps):
            box = await locator.bounding_box()
            if box is None:
                return
            top, bottom = box["y"], box["y"] + box["height"]
            if top >= 40 and bottom <= vh - 40:
                return
            # aim to put the element 30–55% down the viewport
            want = vh * self.rng.uniform(0.3, 0.55)
            delta = top - want
            if abs(delta) < 50:
                return
            if self.pos is None:
                w, _ = await self._viewport()
                await self.move_to(w * self.rng.uniform(0.35, 0.65), vh * self.rng.uniform(0.35, 0.65))
            step = max(-1200.0, min(1200.0, delta))
            await self._scroll(step)
            await asyncio.sleep(self.rng.uniform(0.15, 0.35))  # let smooth scrolling settle

    # ---------------------------------------------------------------- select
    async def select(self, target: Any, option: str, **kw) -> str:
        """Choose ``option`` from any dropdown widget. See ``ghostium.interact.select``."""
        from ..interact.select import smart_select

        return await smart_select(self, self._locator(target), option, **kw)
