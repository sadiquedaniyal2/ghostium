"""Run several browser sessions in parallel, each with its own profile and proxy.

    async def task(page, url):
        await page.goto(url)
        return await page.title()

    async with GhostiumPool(size=3, proxy=ProxyPool.from_file("proxies.txt")) as pool:
        titles = await pool.map(task, urls)

Each worker keeps one browser open and takes items from a shared queue. Sessions are
fully separate: own profile directory, cookies, persona and (with a ProxyPool) its own
sticky proxy, with timezone and language matched to that proxy.

Real OS input drives the one real cursor, so it cannot serve two windows at once:
with size > 1 the sessions use CDP input (the same trusted events, see F-004)
unless ``input="os"`` is passed explicitly, in which case OS actions are serialized.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .browser import Ghostium, GhostPage


@dataclass
class TaskResult:
    item: Any
    value: Any = None
    error: BaseException | None = None
    worker: int = -1

    @property
    def ok(self) -> bool:
        return self.error is None


class GhostiumPool:
    def __init__(self, size: int = 2, *, profiles: list[str] | None = None, profile_prefix: str | None = None,
                 **options: Any) -> None:
        """
        Args:
            size: number of parallel browsers.
            profiles: persistent profile names, one per worker (else throwaway profiles,
                or ``f"{profile_prefix}-{i}"`` when a prefix is given).
            **options: any ``Ghostium`` argument (proxy, engine, headless, ...). A
                ``ProxyPool`` hands each worker its own sticky proxy.
        """
        if profiles is not None and len(profiles) < size:
            raise ValueError("need one profile name per worker")
        self.size = size
        self.profiles = profiles or ([f"{profile_prefix}-{i}" for i in range(size)] if profile_prefix else [None] * size)
        if size > 1:
            options.setdefault("input", "cdp")
        self.options = options
        self.sessions: list[Ghostium] = []
        self._os_lock = asyncio.Lock()

    async def __aenter__(self) -> GhostiumPool:
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def start(self) -> GhostiumPool:
        made = await asyncio.gather(*(Ghostium(profile=p, **self.options).start() for p in self.profiles[: self.size]),
                                    return_exceptions=True)
        self.sessions = [s for s in made if isinstance(s, Ghostium)]
        errors = [e for e in made if isinstance(e, BaseException)]
        if errors:
            await self.close()
            raise errors[0]
        return self

    async def close(self) -> None:
        await asyncio.gather(*(s.close() for s in self.sessions), return_exceptions=True)
        self.sessions = []

    async def map(self, fn: Callable[..., Awaitable[Any]], items: Iterable[Any], *,
                  return_exceptions: bool = False) -> list[Any]:
        """``await fn(page, item)`` for every item; results in input order.

        With ``return_exceptions=True`` a failed item gives its exception instead of
        stopping the run (see ``run`` for per-item details).
        """
        results = await self.run(fn, items)
        if not return_exceptions:
            for r in results:
                if r.error is not None:
                    raise r.error
        return [r.value if r.ok else r.error for r in results]

    async def run(self, fn: Callable[..., Awaitable[Any]], items: Iterable[Any]) -> list[TaskResult]:
        if not self.sessions:
            raise RuntimeError("pool not started")
        items = list(items)
        results = [TaskResult(item) for item in items]
        queue: asyncio.Queue[int] = asyncio.Queue()
        for i in range(len(items)):
            queue.put_nowait(i)

        async def worker(w: int, gb: Ghostium) -> None:
            page: GhostPage = await gb.new_page()
            while True:
                try:
                    i = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                results[i].worker = w
                try:
                    if self.options.get("input") == "os":
                        async with self._os_lock:  # one real cursor
                            results[i].value = await fn(page, items[i])
                    else:
                        results[i].value = await fn(page, items[i])
                except Exception as e:  # noqa: BLE001 - recorded per item
                    results[i].error = e
                    if page.raw.is_closed():
                        page = await gb.new_page()

        await asyncio.gather(*(worker(w, gb) for w, gb in enumerate(self.sessions)))
        return results
