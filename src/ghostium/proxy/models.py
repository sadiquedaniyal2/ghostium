"""Proxy definitions and parsing."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from urllib.parse import quote, unquote

SUPPORTED_SCHEMES = ("http", "https", "socks5", "socks5h", "socks4", "socks4a")
_SCHEME_ALIASES = {s: s for s in SUPPORTED_SCHEMES} | {"socks": "socks5h"}


def _port(v: str) -> int | None:
    return int(v) if v.isdigit() and 0 < int(v) < 65536 else None


def _hostlike(v: str, loose: bool = False) -> bool:
    if v.startswith("[") and v.endswith("]"):
        return True
    if loose and re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", v):  # single-label LAN name, e.g. myproxy
        return True
    if v == "localhost" or re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", v):
        return True
    return "." in v and bool(re.fullmatch(r"[A-Za-z0-9.-]+", v)) and not v.replace(".", "").isdigit()


def _hostport(v: str) -> tuple[str, int] | None:
    """``host:port`` or ``[v6]:port`` -> (host, port), else None."""
    if m := re.fullmatch(r"\[([0-9A-Fa-f:.]+)\]:(\d+)", v):
        return (m.group(1), p) if (p := _port(m.group(2))) else None
    host, sep, port = v.rpartition(":")
    if sep and ":" not in host and _hostlike(host, loose=True) and (p := _port(port)):
        return host, p
    return None


def _split_address(s: str, raw: str) -> tuple[str, int, str | None, str | None]:
    bad = ValueError(f"cannot parse proxy {raw.strip()!r} (expected e.g. host:port, host:port:user:pass, user:pass@host:port)")
    if "@" in s:
        left, _, right = s.rpartition("@")  # user:pass@host:port (password may contain @)
        if hp := _hostport(right):
            user, _, pw = left.partition(":")
            return hp[0], hp[1], user, pw if _ else None
        left, _, right = s.partition("@")  # host:port@user:pass
        if hp := _hostport(left):
            user, _, pw = right.partition(":")
            return hp[0], hp[1], user, pw if _ else None
        raise bad
    if s.startswith("["):  # [v6]:port[:user:pass]
        if m := re.fullmatch(r"(\[[0-9A-Fa-f:.]+\]:\d+)(?::([^:]*)(?::(.*))?)?", s):
            hp = _hostport(m.group(1))
            if hp:
                return hp[0], hp[1], m.group(2), m.group(3)
        raise bad
    parts = s.split(":")
    if len(parts) == 2 and (hp := _hostport(s)):
        return hp[0], hp[1], None, None
    if len(parts) >= 4:
        if _hostlike(parts[0]) and (p := _port(parts[1])):  # host:port:user:pass (pass may contain :)
            return parts[0], p, parts[2], ":".join(parts[3:])
        if len(parts) == 4 and _hostlike(parts[2]) and (p := _port(parts[3])):  # user:pass:host:port
            return parts[2], p, parts[0], parts[1]
        if _hostlike(parts[0], loose=True) and (p := _port(parts[1])) and not _port(parts[-1]):
            return parts[0], p, parts[2], ":".join(parts[3:])
    if len(parts) == 3 and _hostlike(parts[0], loose=True) and (p := _port(parts[1])):  # host:port:user
        return parts[0], p, parts[2], None
    raise bad


@dataclass(frozen=True)
class Proxy:
    """An upstream proxy.

    ``username`` may contain ``{session}``: many residential providers encode a
    sticky-session id in the username (e.g. ``user-session-{session}``). Call
    :meth:`with_session` to fill it.
    """

    scheme: str
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    def __post_init__(self) -> None:
        if self.scheme not in SUPPORTED_SCHEMES:
            raise ValueError(f"unsupported proxy scheme {self.scheme!r}; use one of {SUPPORTED_SCHEMES}")
        if not (0 < self.port < 65536):
            raise ValueError(f"invalid proxy port {self.port}")

    @classmethod
    def parse(cls, value: str | Proxy) -> Proxy:
        """Parse a proxy in any common layout.

        Accepted (scheme optional everywhere, default http)::

            http://user:pass@host:port      user:pass@host:port      host:port@user:pass
            host:port                       host:port:user:pass      user:pass:host:port
            socks5://host:port:user:pass    [2001:db8::1]:8080:user:pass
            "host port user pass"   "host:port user:pass"   "host,port,user,pass"   "host:port|user|pass"

        Schemes: http, https, socks5 (local DNS allowed), socks5h / socks (DNS at the
        proxy), socks4, socks4a. URL-encoded credentials are decoded; ``:`` and ``@`` in
        passwords are kept. Quotes, a BOM and a trailing ``# comment`` are ignored.
        """
        if isinstance(value, Proxy):
            return value
        raw = value
        s = value.strip().lstrip("\ufeff").strip()
        s = re.split(r"\s+#", s, maxsplit=1)[0].strip().strip("'\"").strip()
        if not s:
            raise ValueError("empty proxy line")
        scheme = "http"
        if m := re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(.*)$", s):
            scheme = _SCHEME_ALIASES.get(m.group(1).lower())
            if scheme is None:
                raise ValueError(f"unsupported proxy scheme {m.group(1)!r}; use one of {SUPPORTED_SCHEMES}")
            s = m.group(2)
        s = s.rstrip("/")
        if re.search(r"[\s,;|]", s) and "@" not in s:
            s = ":".join(f for f in re.split(r"[\s,;|]+", s) if f)  # "host port user pass" and friends
        host, port, user, pw = _split_address(s, raw)
        return cls(scheme, host.lower(), port, unquote(user) if user is not None else None, unquote(pw) if pw is not None else None)

    @property
    def needs_session(self) -> bool:
        return bool(self.username and "{session}" in self.username) or bool(self.password and "{session}" in self.password)

    @property
    def provider(self):
        """The residential provider this gateway belongs to (None for static proxies)."""
        from .providers import detect

        return detect(self.host)

    @property
    def rotatable(self) -> bool:
        """A gateway that hands out a new exit IP per session id."""
        return self.needs_session or self.provider is not None

    def with_session(self, session_id: str | None = None, *, country: str | None = None,
                     minutes: int | None = None) -> Proxy:
        """This gateway with a session id (random if none given): same id, same exit IP.

        Fills ``{session}``/``{country}`` placeholders, or writes the parameters in the
        format of a known provider. Static proxies are returned unchanged.
        """
        from .providers import new_session_id

        if self.needs_session:
            sid = session_id or new_session_id()
            fill = lambda v: v.replace("{session}", sid).replace("{country}", (country or "").lower()) if v else v  # noqa: E731
            return replace(self, username=fill(self.username), password=fill(self.password))
        if (prov := self.provider) is not None:
            return prov.session(self, session_id, country, minutes)
        return self

    @property
    def is_socks(self) -> bool:
        return self.scheme.startswith("socks")

    def url(self, *, redact: bool = False) -> str:
        auth = ""
        if self.username:
            pw = "" if self.password is None else ":" + ("***" if redact else quote(self.password, safe=""))
            auth = f"{quote(self.username, safe='')}{pw}@"
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{auth}{host}:{self.port}"

    def __str__(self) -> str:  # never leak credentials into logs
        return self.url(redact=True)
