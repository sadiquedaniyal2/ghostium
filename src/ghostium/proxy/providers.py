"""Residential gateway formats: one ``host:port:user:pass``, a new IP per session id.

Residential providers sell a single gateway. Which exit IP you get, and for how long,
is set by parameters written into the username (or the password, for IPRoyal):
a session id keeps the same IP, a new id gets a new IP, plus country and session
lifetime. Ghostium writes these for you, so a plain gateway is enough:

    Ghostium(proxy="brd.superproxy.io:33335:brd-customer-c_123-zone-res:PASS", proxy_country="de")

Providers are recognised by gateway host. For any other provider, put ``{session}``
(and optionally ``{country}``) where the values go, e.g.
``http://user-{session}-cc-{country}:pass@gw.example.com:7000``.

Parameters already in the username are replaced, not duplicated, so a session can
be re-rolled any number of times.
"""

from __future__ import annotations

import re
import secrets
import string
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .models import Proxy

_ALNUM = string.ascii_lowercase + string.digits


def new_session_id(length: int = 8, digits_only: bool = False) -> str:
    alphabet = string.digits if digits_only else _ALNUM
    return "".join(secrets.choice(alphabet) for _ in range(length))


@dataclass(frozen=True)
class Provider:
    name: str
    hosts: tuple[str, ...]  # gateway host suffixes
    apply: Callable[[Proxy, str, str | None, int | None], Proxy]
    digits_only: bool = False

    def matches(self, host: str) -> bool:
        host = host.lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def session(self, proxy: Proxy, session_id: str | None = None, country: str | None = None,
                minutes: int | None = None) -> Proxy:
        return self.apply(proxy, session_id or new_session_id(digits_only=self.digits_only), country, minutes)


def _strip(s: str, keys: tuple[str, ...], sep: str = "-") -> str:
    """Remove ``<sep><key>-<value>`` parameters (values run to the next ``sep``)."""
    e = re.escape(sep)
    return re.sub(rf"{e}(?:{'|'.join(keys)})-[^{e}]+", "", s)


def _brightdata(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:
    u = _strip(p.username or "", ("session", "country"))
    if cc:
        u += f"-country-{cc.lower()}"
    return replace(p, username=f"{u}-session-{sid}")


def _oxylabs(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:
    u = _strip(p.username or "", ("cc", "sessid", "sesstime"))
    if not u.startswith("customer-"):
        u = f"customer-{u}"
    if cc:
        u += f"-cc-{cc.upper()}"
    u += f"-sessid-{sid}"
    if minutes:
        u += f"-sesstime-{min(minutes, 30)}"
    return replace(p, username=u)


def _decodo(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:  # formerly Smartproxy
    u = _strip(p.username or "", ("country", "session", "sessionduration"))
    if not u.startswith("user-"):
        u = f"user-{u}"
    if cc:
        u += f"-country-{cc.lower()}"
    u += f"-session-{sid}"
    if minutes:
        u += f"-sessionduration-{min(minutes, 1440)}"
    return replace(p, username=u)


def _iproyal(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:  # parameters go in the password
    pw = _strip(p.password or "", ("country", "session", "lifetime"), sep="_")
    if cc:
        pw += f"_country-{cc.lower()}"
    pw += f"_session-{sid}_lifetime-{minutes or 30}m"
    return replace(p, password=pw)


def _soax(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:
    u = _strip(p.username or "", ("country", "sessionid", "sessionlength"))
    if cc:
        u += f"-country-{cc.lower()}"
    u += f"-sessionid-{sid}-sessionlength-{(minutes or 30) * 60}"
    return replace(p, username=u)


def _netnut(p: Proxy, sid: str, cc: str | None, minutes: int | None) -> Proxy:
    u = _strip(p.username or "", ("res", "sid"))
    return replace(p, username=f"{u}-res-{(cc or 'any').lower()}-sid-{sid}")


PROVIDERS: tuple[Provider, ...] = (
    Provider("brightdata", ("brd.superproxy.io", "lum-superproxy.io"), _brightdata),
    Provider("oxylabs", ("oxylabs.io",), _oxylabs),
    Provider("decodo", ("decodo.com", "smartproxy.com"), _decodo),
    Provider("iproyal", ("iproyal.com",), _iproyal),
    Provider("soax", ("soax.com",), _soax),
    Provider("netnut", ("netnut.io",), _netnut, digits_only=True),
)


def detect(host: str) -> Provider | None:
    return next((p for p in PROVIDERS if p.matches(host)), None)
