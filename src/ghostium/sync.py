"""Blocking API for scripts that are not async.

::

    from ghostium.sync import Ghostium

    with Ghostium(proxy="http://user:pass@host:8000", profile="shop") as ghost:
        page = ghost.new_page()
        page.goto("https://example.com")
        page.human.click("text=More information")
        print(page.title())

Every Ghostium, page, locator and ``page.human`` method is available without ``await``.
The async objects run on one background event loop; this module forwards calls to it and
waits for the result, so the API and arguments are exactly those of the async version.

Event handlers (``page.on("response", fn)``) are called on a worker thread with
blocking objects, so they can call methods (``response.json()``) directly. Context
managers such as ``page.expect_response(...)`` work with a plain ``with``.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import threading
from typing import Any

from . import browser as _browser
from . import pool as _pool

__all__ = ["Ghostium", "GhostiumPool", "run"]

_PLAIN = (str, bytes, int, float, bool, type(None), complex)


class _Loop:
    """One event loop on a daemon thread, shared by every blocking object."""

    _lock = threading.Lock()
    _loop: asyncio.AbstractEventLoop | None = None
    _thread: threading.Thread | None = None
    _handlers = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="ghostium-handler")

    @classmethod
    def get(cls) -> asyncio.AbstractEventLoop:
        with cls._lock:
            if cls._loop is None or cls._loop.is_closed():
                loop = asyncio.new_event_loop()
                ready = threading.Event()

                def runner() -> None:
                    asyncio.set_event_loop(loop)
                    loop.call_soon(ready.set)
                    loop.run_forever()

                cls._thread = threading.Thread(target=runner, name="ghostium-loop", daemon=True)
                cls._thread.start()
                ready.wait()
                cls._loop = loop
            return cls._loop

    @classmethod
    def in_loop_thread(cls) -> bool:
        return cls._thread is not None and threading.current_thread() is cls._thread


def run(coro_or_fn, *args, timeout: float | None = None, _handlers: bool = False, **kw) -> Any:
    """Run a coroutine (or an async function with arguments) on Ghostium's loop and return
    its result, blocking objects wrapped. Useful for async helpers not covered here."""
    if _Loop.in_loop_thread():
        raise RuntimeError("this call needs the browser, which a predicate cannot wait for; do it in an "
                           "event handler (page.on(...)) or after the expect_* block. In async code use "
                           "the async API (import ghostium)")
    loop = _Loop.get()

    async def call():
        r = coro_or_fn(*_unwrap(args, _handlers), **_unwrap(kw, _handlers)) if callable(coro_or_fn) else coro_or_fn
        while inspect.isawaitable(r):
            r = await r
        return r

    return _wrap(asyncio.run_coroutine_threadsafe(call(), loop).result(timeout))


# methods whose callbacks are event handlers: run on a worker thread, may make blocking calls
_HANDLER_METHODS = {"on", "once", "add_listener", "route", "context_route", "expose_function", "expose_binding",
                    "route_from_har", "route_web_socket", "add_locator_handler"}


def _unwrap(v: Any, handlers: bool = False) -> Any:
    if isinstance(v, _Sync):
        return object.__getattribute__(v, "_obj")
    if isinstance(v, (list, tuple)):
        return type(v)(_unwrap(x, handlers) for x in v)
    if isinstance(v, dict):
        return {k: _unwrap(x, handlers) for k, x in v.items()}
    if callable(v) and not isinstance(v, type) and not inspect.iscoroutinefunction(v):
        return _handler(v) if handlers else _direct(v)
    return v


def _direct(fn):
    """Predicates (``expect_response(lambda r: ...)``) must answer synchronously: they run on
    the loop with blocking views of their arguments; reading attributes works, calling
    methods that need the browser does not (use an event handler for that)."""
    if getattr(fn, "_ghostium_bridged", False):
        return fn

    def direct(*args, **kw):
        return fn(*(_wrap(a) for a in args), **{k: _wrap(x) for k, x in kw.items()})

    direct._ghostium_bridged = True  # type: ignore[attr-defined]
    return direct


def _wrap(v: Any) -> Any:
    if isinstance(v, _PLAIN) or isinstance(v, _Sync):
        return v
    if isinstance(v, list):
        return [_wrap(x) for x in v]
    if isinstance(v, tuple) and not hasattr(v, "_fields"):
        return tuple(_wrap(x) for x in v)
    if isinstance(v, dict):
        return {k: _wrap(x) for k, x in v.items()}
    if type(v).__module__.split(".")[0] in ("builtins", "pathlib", "datetime", "enum", "decimal"):
        return v
    import enum

    if isinstance(v, enum.Enum):
        return v
    return _Sync(v)


def _handler(fn):
    """Callbacks passed to async code (event handlers, predicates) run on a worker thread
    with blocking objects, so they can make blocking calls without deadlocking the loop."""
    if getattr(fn, "_ghostium_bridged", False):
        return fn

    def bridged(*args, **kw):
        fut = _Loop._handlers.submit(fn, *(_wrap(a) for a in args), **{k: _wrap(x) for k, x in kw.items()})
        return asyncio.wrap_future(fut)

    bridged._ghostium_bridged = True  # type: ignore[attr-defined]
    return bridged


class _Sync:
    """Blocking view of an async object: attribute access passes through, coroutines are
    awaited on the shared loop, returned objects are wrapped the same way."""

    __slots__ = ("_obj",)

    def __init__(self, obj: Any) -> None:
        object.__setattr__(self, "_obj", obj)

    def __getattr__(self, name: str) -> Any:
        obj = object.__getattribute__(self, "_obj")
        attr = getattr(obj, name)
        if inspect.isawaitable(attr):  # awaitable properties, e.g. expect_response(...).value
            return run(attr)
        if callable(attr) and not isinstance(attr, type):
            handlers = name in _HANDLER_METHODS

            def method(*args, **kw):
                return run(attr, *args, _handlers=handlers, **kw)

            method.__name__ = name
            method.__doc__ = getattr(attr, "__doc__", None)
            return method
        return _wrap(attr)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(object.__getattribute__(self, "_obj"), name, _unwrap(value) if isinstance(value, _Sync) else value)

    def __repr__(self) -> str:
        return f"<sync {object.__getattribute__(self, '_obj')!r}>"

    def __eq__(self, other: Any) -> bool:
        return object.__getattribute__(self, "_obj") == _unwrap(other)

    def __hash__(self) -> int:
        return hash(object.__getattribute__(self, "_obj"))

    def __bool__(self) -> bool:
        return bool(object.__getattribute__(self, "_obj"))

    def __len__(self) -> int:
        return len(object.__getattribute__(self, "_obj"))

    def __iter__(self):
        return iter(_wrap(list(object.__getattribute__(self, "_obj"))))

    # `with page.expect_response(...) as info:` / `with Ghostium(...) as ghost:`
    def __enter__(self) -> Any:
        obj = object.__getattribute__(self, "_obj")
        if hasattr(obj, "__aenter__"):
            return run(obj.__aenter__)
        return _wrap(obj.__enter__())

    def __exit__(self, *exc) -> Any:
        obj = object.__getattribute__(self, "_obj")
        if hasattr(obj, "__aexit__"):
            return run(obj.__aexit__, *exc)
        return obj.__exit__(*exc)


def _construct(cls, args, kw):
    # the async constructors may touch the running loop (asyncio objects), so build them there
    async def make():
        return cls(*args, **kw)

    return run(make)


def Ghostium(*args, **kw) -> Any:  # noqa: N802 - mirrors the class name on purpose
    """Blocking ``ghostium.Ghostium``: same arguments, same methods, no ``await``."""
    return _construct(_browser.Ghostium, args, kw)


def GhostiumPool(*args, **kw) -> Any:  # noqa: N802
    """Blocking ``ghostium.GhostiumPool``. Tasks passed to ``map``/``run`` must still be
    ``async def`` functions (they run concurrently on the loop)."""
    return _construct(_pool.GhostiumPool, args, kw)


def from_config(path, **overrides) -> Any:
    """Blocking ``Ghostium.from_config``."""
    return run(lambda: _browser.Ghostium.from_config(path, **overrides))
