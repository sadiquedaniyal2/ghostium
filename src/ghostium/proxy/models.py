"""Proxy definitions and parsing."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, replace
from urllib.parse import quote, unquote, urlsplit

SUPPORTED_SCHEMES = ("http", "https", "socks5", "socks5h")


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
        """Parse ``scheme://user:pass@host:port`` or the provider format ``host:port:user:pass``."""
        if isinstance(value, Proxy):
            return value
        value = value.strip()
        if "://" not in value:
            parts = value.split(":")
            if len(parts) == 2:
                return cls("http", parts[0], int(parts[1]))
            if len(parts) == 4:
                return cls("http", parts[0], int(parts[1]), parts[2], parts[3])
            raise ValueError(f"cannot parse proxy {value!r}")
        u = urlsplit(value)
        if not u.hostname or not u.port:
            raise ValueError(f"proxy URL needs host and port: {value!r}")
        return cls(
            scheme=u.scheme.lower(),
            host=u.hostname,
            port=u.port,
            username=unquote(u.username) if u.username else None,
            password=unquote(u.password) if u.password else None,
        )

    @property
    def needs_session(self) -> bool:
        return bool(self.username and "{session}" in self.username)

    def with_session(self, session_id: str | None = None) -> Proxy:
        """Fill the ``{session}`` placeholder (random id if none given)."""
        if not self.needs_session:
            return self
        sid = session_id or secrets.token_hex(6)
        return replace(self, username=self.username.replace("{session}", sid))  # type: ignore[union-attr]

    @property
    def is_socks(self) -> bool:
        return self.scheme.startswith("socks")

    def url(self, *, redact: bool = False) -> str:
        auth = ""
        if self.username:
            pw = "***" if redact else quote(self.password or "", safe="")
            auth = f"{quote(self.username, safe='')}:{pw}@"
        return f"{self.scheme}://{auth}{self.host}:{self.port}"

    def __str__(self) -> str:  # never leak credentials into logs
        return self.url(redact=True)
