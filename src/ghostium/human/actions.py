"""High-level human actions: move, click, type, scroll, select.

In OS input mode the real cursor/keyboard are shared with the person at the
computer. If they touch the mouse or switch windows mid-action, the backend
raises ``UserActive``; we stop, wait until they've been idle for a few
seconds, re-sync with the real cursor position, and resume where we left off
(typing never repeats characters).
"""

from __future__ import annotations

import asyncio
import random
from typing import Any, Awaitable, Callable

from .backends import InputBackend, UserActive, make_backend
from .keyboard import NAMED_KEYS, needs_shift, plan_scroll, plan_typing
from .mouse import Point, landing_point, sensor_model, trajectory
from .persona import Persona

MAX_YIELDS = 50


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
        self._dpr: float | None = None
        self._lock = asyncio.Lock()
        # set by GhostPage: runs before every action (e.g. clears a captcha that popped up after a submit)
        self.before_action: Callable[[], Awaitable[None]] | None = None
        self.learned = None
        if mouse_model in ("auto", "learned"):
            try:  # needs the optional `learned` extra (numpy, onnxruntime)
                from .learned import load_default

                self.learned = load_default()
            except ImportError:
                if mouse_model == "learned":
                    raise
            if self.learned is None and mouse_model == "learned":
                raise RuntimeError("no trained mouse model found (run: ghostium record, then ghostium train)")
        # click timing: measured from recordings when a model exists, else typical human values
        self.keys_model = None
        if mouse_model != "rules":
            try:  # needs the optional numpy/onnxruntime extra and a trained model
                from .learned_keys import load_default as load_keys

                self.keys_model = load_keys()
            except ImportError:
                pass
        self._key_style = None
        from .mouse import DEFAULT_TIMING

        self.timing = dict(self.learned.profile if self.learned is not None else DEFAULT_TIMING)

    def _dwell(self) -> float:
        """Still moment between arriving on a target and pressing (faster personas wait less)."""
        mu, sd = self.timing["dwell"]
        return min(max(self.rng.lognormvariate(mu, sd) / self.persona.speed, 0.002), 0.4)

    def _hold(self) -> float:
        mu, sd = self.timing["hold"]
        return min(max(self.rng.lognormvariate(mu, sd) / self.persona.speed ** 0.5, 0.03), 0.4)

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
        """Reading / deciding time; a faster persona (``speed`` > 1) also decides faster."""
        await asyncio.sleep(self.rng.uniform(lo, hi) / max(self.persona.speed, 0.5) ** 0.5)

    async def _guarded(self, op: Callable[[], Awaitable[Any]]) -> Any:
        """Run ``op`` with the input lock; on user interference, yield and retry."""
        for _ in range(MAX_YIELDS):
            if self.before_action is not None:
                await self.before_action()
            try:
                async with self._lock:
                    await self.backend.prepare()
                    result = await op()
                break
            except UserActive:
                wait = getattr(self.backend, "wait_user_idle", None)
                if wait is not None:
                    await wait()
        else:
            raise RuntimeError("gave up: the computer was in use for too long")
        return result

    # ----------------------------------------------------------------- mouse
    async def move_to(self, x: float, y: float, *, target_width: float = 24.0) -> None:
        real = getattr(self.backend, "current_pos", None)
        if real is not None and (cur := real()) is not None:
            self.pos = cur  # OS mode: always start from the real cursor
        if self.pos is None:
            w, h = await self._viewport()
            self.pos = (self.rng.uniform(0.3, 0.7) * w, self.rng.uniform(0.3, 0.7) * h)
        if self.learned is not None:
            raw = self.learned.trajectory(self.pos, (x, y), target_width=target_width, hz=self.persona.hz, speed=self.persona.speed)
            pts = [Point(px, py, pt) for px, py, pt in raw]
        else:
            pts = trajectory(self.pos, (x, y), target_width=target_width, persona=self.persona, rng=self.rng)
        if self._dpr is None:
            self._dpr = float(await self.page.evaluate("() => devicePixelRatio"))
        # what a real mouse would report: polled, pixel-snapped, only on actual movement
        pts = sensor_model(pts, self.persona.hz, self._dpr, self.rng, pos_jitter=self.timing["pos_jitter"])
        await self.backend.play_path(pts)
        self.pos = (x, y)

    async def _box(self, locator) -> dict:
        await locator.wait_for(state="visible")
        await self.scroll_into_view(locator)
        box = await locator.bounding_box()
        if box is None:
            raise RuntimeError("element has no bounding box (hidden or detached)")
        return box

    async def _press_button(self, button: str, count: int) -> None:
        for i in range(count):
            await self.backend.button(button, True)
            try:
                await asyncio.sleep(self._hold())
            finally:
                await self.backend.button(button, False)
            if i + 1 < count:
                await asyncio.sleep(self.rng.uniform(0.07, 0.14))

    async def hover(self, target: Any) -> None:
        async def op():
            box = await self._box(self._locator(target))
            x, y = landing_point(box, self.persona, self.rng)
            await self.move_to(x, y, target_width=min(box["width"], box["height"]))

        await self._guarded(op)

    async def click(self, target: Any = None, *, button: str = "left", count: int = 1) -> None:
        """Move to the element (or click in place if ``target`` is None) and click."""

        async def op():
            if target is not None:
                box = await self._box(self._locator(target))
                x, y = landing_point(box, self.persona, self.rng)
                await self.move_to(x, y, target_width=min(box["width"], box["height"]))
                await asyncio.sleep(self._dwell())  # settle before pressing
            await self._press_button(button, count)

        await self._guarded(op)

    async def click_box(self, box: dict) -> None:
        """Click inside a viewport rect (used when the target was found by geometry)."""

        async def op():
            x, y = landing_point(box, self.persona, self.rng)
            await self.move_to(x, y, target_width=min(box["width"], box["height"]))
            await asyncio.sleep(self._dwell())
            await self._press_button("left", 1)

        await self._guarded(op)

    async def drag(self, start: tuple[float, float], end: tuple[float, float]) -> None:
        """Press at ``start``, move to ``end`` with a human path, release (sliders, scrollbars, drag and drop)."""

        async def op():
            await self.move_to(*start, target_width=12)
            await asyncio.sleep(self._dwell())
            await self.backend.button("left", True)
            try:
                await asyncio.sleep(self.rng.uniform(0.06, 0.15))  # grip before moving
                await self.move_to(*end, target_width=40)
                await asyncio.sleep(self.rng.uniform(0.04, 0.12))
            finally:
                await self.backend.button("left", False)

        await self._guarded(op)

    async def scroll_at(self, box: dict, delta_y: float) -> None:
        """Wheel-scroll with the pointer over ``box`` (scrolls that container, e.g. a dropdown list)."""

        async def op():
            inside = self.pos is not None and box["x"] <= self.pos[0] <= box["x"] + box["width"] and box["y"] <= self.pos[1] <= box["y"] + box["height"]
            if not inside:
                x, y = landing_point(box, self.persona, self.rng)
                await self.move_to(x, y, target_width=min(box["width"], box["height"]))
            await self._scroll(delta_y)

        await self._guarded(op)

    # -------------------------------------------------------------- keyboard
    async def press(self, key: str) -> None:
        await self._guarded(lambda: self._press(key))

    async def _press(self, key: str, dwell: float | None = None) -> None:
        await self.backend.key(key, True)
        try:
            await asyncio.sleep(dwell if dwell is not None else self.rng.lognormvariate(-2.45, 0.25))
        finally:
            await self.backend.key(key, False)

    async def type(self, target: Any, text: str, *, clear: bool = False) -> None:
        """Click into ``target`` (if given) and type ``text`` with human keystroke dynamics."""
        if target is not None:
            await self.click(target)
        if self.keys_model is not None and self._key_style is None:
            self._key_style = self.keys_model.style_for(self.persona.wpm)  # one typist per session
        plan = plan_typing(text, self.persona, self.rng, model=self.keys_model, style=self._key_style)
        state = {"i": 0, "cleared": not clear}

        async def op():
            if not state["cleared"]:
                await self.backend.key("Control", True)
                try:
                    await self._press("a")
                finally:
                    await self.backend.key("Control", False)
                await asyncio.sleep(self.rng.uniform(0.08, 0.2))
                await self._press("Backspace")
                state["cleared"] = True
            await self._play_keys(plan, state)

        await self._guarded(op)

    async def _play_keys(self, plan: list, state: dict) -> None:
        """Play a key plan on a timeline: keys may overlap (rollover) like real typing,
        Shift is its own key with human lead/lag, and every key is released on exit."""
        loop = asyncio.get_running_loop()
        releases: list[tuple[float, str]] = []   # (time, key) pending key-ups, "Shift" included
        shift_down = False
        t_last = loop.time()

        async def until(t: float) -> None:
            if (d := t - loop.time()) > 0:
                await asyncio.sleep(d)

        async def release(pred) -> None:
            nonlocal shift_down
            for t, k in sorted(r for r in releases if pred(r)):
                await until(t)
                await self.backend.key(k, False, auto_shift=False)  # Shift is released on its own schedule
                releases.remove((t, k))
                if k == "Shift":
                    shift_down = False

        try:
            while state["i"] < len(plan):  # resumable: never retypes after a yield
                act = plan[state["i"]]
                need = needs_shift(act.key)
                t_press = t_last + act.delay
                held = [k for _, k in releases if k != "Shift"]
                # overlap only between plain characters, never across Shift changes or the same key
                if held and (need or shift_down or act.key in NAMED_KEYS or act.key in held
                             or any(k in NAMED_KEYS or needs_shift(k) for k in held)):
                    # a typist lifts the key in time for the next press, rather than the next
                    # press waiting out the whole hold ("nn" in "running" at 200 wpm)
                    gap = self.rng.uniform(0.008, 0.025)
                    releases[:] = [(min(t, max(t_press - gap, t_last + 0.02)), k) if k != "Shift" else (t, k)
                                   for t, k in releases]
                    await release(lambda r: r[1] != "Shift")
                    t_press = max(t_press, loop.time() + 0.004)
                if need:
                    releases[:] = [r for r in releases if r[1] != "Shift"]  # keep Shift down through "NASA"
                    if not shift_down:
                        await until(t_press - act.shift_lead)
                        await self.backend.key("Shift", True)
                        shift_down = True
                elif shift_down:
                    await release(lambda r: r[1] == "Shift" or r[0] <= t_press)
                    if shift_down:  # Shift was held with no pending release: let go now
                        await self.backend.key("Shift", False)
                        shift_down = False
                    t_press = max(t_press, loop.time() + 0.005)
                await release(lambda r: r[0] <= t_press)
                await until(t_press)
                await self.backend.key(act.key, True, auto_shift=not need)
                state["i"] += 1
                t_last = t_press
                releases.append((t_press + act.dwell, act.key))
                if need:  # Shift comes up around the key's release (never before it went down)
                    releases.append((max(t_press + act.dwell + act.shift_lag, t_press + 0.015), "Shift"))
            await release(lambda r: True)
        finally:
            for _, k in sorted(releases):  # interrupted (user took over): leave no key stuck
                await self.backend.key(k, False, auto_shift=False)
            if shift_down and not any(k == "Shift" for _, k in releases):
                await self.backend.key("Shift", False)
            releases.clear()

    # ---------------------------------------------------------------- scroll
    async def scroll_by(self, delta_y: float) -> None:
        await self._guarded(lambda: self._scroll(delta_y))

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
