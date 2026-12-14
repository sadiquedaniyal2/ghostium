"""Proxy pool: sticky sessions, rotation, burn/cooldown, health checks."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from typing import Iterable, Literal

from .models import Proxy

Strategy = Literal["round_robin", "random", "least_used"]


@dataclass
class ProxyState:
    proxy: Proxy
    uses: int = 0
    failures: int = 0
    bans: int = 0
    burned_until: float = 0.0
    last_latency: float | None = None
    healthy: bool = True

    def available(self, now: float) -> bool:
        return self.healthy and now >= self.burned_until


@dataclass
class _Sticky:
    proxy: Proxy  # with session filled
    state: ProxyState
    expires: float


@dataclass
class ProxyPool:
    """A pool of upstream proxies.

    - ``acquire(key)`` returns the same proxy for the same key until its sticky
      TTL expires or it gets burned (account work needs a stable IP).
    - ``acquire()`` without a key rotates according to ``strategy``.
    - ``report_ban`` puts a proxy on cooldown; ``report_failure`` counts errors and
      marks a proxy unhealthy after ``max_failures`` consecutive failures.

    Residential gateways (a known provider, or ``{session}`` in the username) give a
    new exit IP per session id, so one gateway line is a whole pool: each acquire gets
    a fresh session, and a ban only drops that session, never the gateway.
    ``country`` targets every session at one country; ``session_minutes`` asks the
    provider to keep each IP that long where it supports it.
    """

    proxies: list[ProxyState] = field(default_factory=list)
    strategy: Strategy = "round_robin"
    sticky_ttl: float = 30 * 60
    ban_cooldown: float = 15 * 60
    max_failures: int = 3
    country: str | None = None
    session_minutes: int | None = None
    _rr: int = 0
    _sticky: dict[str, _Sticky] = field(default_factory=dict)

    @classmethod
    def from_list(cls, items: Iterable[str | Proxy], **kw) -> ProxyPool:
        states = [ProxyState(Proxy.parse(p)) for p in items]
        if not states:
            raise ValueError("ProxyPool needs at least one proxy")
        return cls(proxies=states, **kw)

    @classmethod
    def from_file(cls, path: str, **kw) -> ProxyPool:
        with open(path, encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
        return cls.from_list(lines, **kw)

    # ------------------------------------------------------------------ select
    def _candidates(self, now: float) -> list[ProxyState]:
        avail = [s for s in self.proxies if s.available(now)]
        if not avail:
            raise RuntimeError("no proxy available: all are burned or unhealthy")
        return avail

    def _pick(self, now: float) -> ProxyState:
        avail = self._candidates(now)
        if self.strategy == "random":
            return random.choice(avail)
        if self.strategy == "least_used":
            return min(avail, key=lambda s: s.uses)
        # round robin over the full list, skipping unavailable entries
        for _ in range(len(self.proxies)):
            st = self.proxies[self._rr % len(self.proxies)]
            self._rr += 1
            if st.available(now):
                return st
        return avail[0]

    def acquire(self, key: str | None = None, *, country: str | None = None) -> Proxy:
        now = time.monotonic()
        if key is not None:
            sticky = self._sticky.get(key)
            if sticky and sticky.expires > now and sticky.state.available(now):
                return sticky.proxy
        st = self._pick(now)
        st.uses += 1
        proxy = st.proxy.with_session(country=country or self.country, minutes=self.session_minutes)
        if key is not None:
            self._sticky[key] = _Sticky(proxy, st, now + self.sticky_ttl)
        return proxy

    def _state_for(self, proxy: Proxy) -> ProxyState | None:
        for st in self.proxies:
            if (st.proxy.host, st.proxy.port) == (proxy.host, proxy.port):
                return st
        return None

    # ---------------------------------------------------------------- feedback
    def report_ban(self, proxy: Proxy) -> None:
        st = self._state_for(proxy)
        if st:
            st.bans += 1
            if not st.proxy.rotatable:  # a gateway just hands out another IP next time
                st.burned_until = time.monotonic() + self.ban_cooldown
        # drop sticky bindings using this exact session so the key re-rolls
        for k in [k for k, s in self._sticky.items() if s.proxy == proxy]:
            del self._sticky[k]

    def report_failure(self, proxy: Proxy) -> None:
        st = self._state_for(proxy)
        if st:
            st.failures += 1
            if st.failures >= self.max_failures:
                st.healthy = False

    def report_success(self, proxy: Proxy, latency: float | None = None) -> None:
        st = self._state_for(proxy)
        if st:
            st.failures = 0
            st.healthy = True
            if latency is not None:
                st.last_latency = latency

    # ------------------------------------------------------------------ health
    async def health_check(self, url: str = "https://www.google.com/generate_204", timeout: float = 10.0) -> None:
        """Probe every proxy concurrently and update health/latency."""
        from curl_cffi.requests import AsyncSession

        async def probe(st: ProxyState) -> None:
            proxy = st.proxy.with_session(country=self.country)
            t0 = time.monotonic()
            try:
                async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
                    r = await s.get(url, proxy=proxy.url())
                ok = r.status_code < 500
            except Exception:
                ok = False
            if ok:
                self.report_success(st.proxy, time.monotonic() - t0)
            else:
                st.healthy = False

        await asyncio.gather(*(probe(st) for st in self.proxies))

    def stats(self) -> list[dict]:
        now = time.monotonic()
        return [
            {
                "proxy": str(s.proxy),
                "uses": s.uses,
                "failures": s.failures,
                "bans": s.bans,
                "healthy": s.healthy,
                "burned": now < s.burned_until,
                "latency": s.last_latency,
            }
            for s in self.proxies
        ]
