"""Local proxy forwarder.

Chrome talks to an unauthenticated HTTP proxy on 127.0.0.1; the forwarder
tunnels each connection to the current upstream (HTTP, HTTPS or SOCKS5, with
auth). This avoids Chrome's proxy-auth dialogs and lets us swap the upstream
at runtime without restarting the browser.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import socket
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .models import Proxy

_HEADER_LIMIT = 64 * 1024
_CHUNK = 64 * 1024


class UpstreamError(ConnectionError):
    pass


@dataclass
class ForwarderStats:
    connections: int = 0
    active: int = 0
    bytes_up: int = 0
    bytes_down: int = 0
    upstream_errors: int = 0


# --------------------------------------------------------------------- upstream
async def _read_http_head(reader: asyncio.StreamReader) -> bytes:
    try:
        return await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as e:
        raise UpstreamError("HTTP header too large") from e
    except asyncio.IncompleteReadError as e:
        raise UpstreamError("connection closed during HTTP header") from e


async def _open_http_upstream(proxy: Proxy, host: str, port: int, timeout: float):
    ctx = ssl.create_default_context() if proxy.scheme == "https" else None
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy.host, proxy.port, ssl=ctx, server_hostname=proxy.host if ctx else None, limit=_HEADER_LIMIT),
        timeout,
    )
    target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    lines = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
    if proxy.username:
        token = base64.b64encode(f"{proxy.username}:{proxy.password or ''}".encode()).decode()
        lines.append(f"Proxy-Authorization: Basic {token}")
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()
    head = await asyncio.wait_for(_read_http_head(reader), timeout)
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = status_line.split(" ", 2)
    if len(parts) < 2 or parts[1] != "200":
        writer.close()
        raise UpstreamError(f"upstream CONNECT refused: {status_line}")
    return reader, writer


async def _open_socks5_upstream(proxy: Proxy, host: str, port: int, timeout: float, remote_dns: bool):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy.host, proxy.port, limit=_HEADER_LIMIT), timeout)

    async def read(n: int) -> bytes:
        return await asyncio.wait_for(reader.readexactly(n), timeout)

    try:
        methods = b"\x00\x02" if proxy.username else b"\x00"
        writer.write(b"\x05" + bytes([len(methods)]) + methods)
        await writer.drain()
        ver, method = await read(2)
        if ver != 5 or method == 0xFF:
            raise UpstreamError("SOCKS5: no acceptable auth method")
        if method == 0x02:
            u = (proxy.username or "").encode()
            p = (proxy.password or "").encode()
            if len(u) > 255 or len(p) > 255:
                raise UpstreamError("SOCKS5: credentials too long")
            writer.write(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
            await writer.drain()
            _, status = await read(2)
            if status != 0:
                raise UpstreamError("SOCKS5: authentication failed")

        # address: keep DNS on the proxy side unless explicitly told otherwise
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is None and not (remote_dns or proxy.scheme == "socks5h"):
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            ip = ipaddress.ip_address(infos[0][4][0])
        if ip is None:
            h = host.encode("idna")
            addr = b"\x03" + bytes([len(h)]) + h
        elif ip.version == 4:
            addr = b"\x01" + ip.packed
        else:
            addr = b"\x04" + ip.packed
        writer.write(b"\x05\x01\x00" + addr + port.to_bytes(2, "big"))
        await writer.drain()
        ver, rep, _, atyp = await read(4)
        if ver != 5 or rep != 0:
            raise UpstreamError(f"SOCKS5: connect failed (reply {rep})")
        if atyp == 1:
            await read(4 + 2)
        elif atyp == 4:
            await read(16 + 2)
        elif atyp == 3:
            (ln,) = await read(1)
            await read(ln + 2)
        else:
            raise UpstreamError("SOCKS5: bad address type in reply")
    except BaseException:
        writer.close()
        raise
    return reader, writer


async def _open_socks4_upstream(proxy: Proxy, host: str, port: int, timeout: float, remote_dns: bool):
    """SOCKS4/4a. Hostnames go to the proxy (4a) unless local DNS is explicitly allowed."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy.host, proxy.port, limit=_HEADER_LIMIT), timeout)
    try:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and ip.version != 4:
            raise UpstreamError("SOCKS4 cannot reach IPv6 addresses")
        user = (proxy.username or "").encode() + b"\x00"
        if ip is None and not remote_dns and proxy.scheme == "socks4":
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_STREAM)
            ip = ipaddress.ip_address(infos[0][4][0])
        if ip is None:  # 4a: 0.0.0.1 + hostname
            req = b"\x04\x01" + port.to_bytes(2, "big") + b"\x00\x00\x00\x01" + user + host.encode("idna") + b"\x00"
        else:
            req = b"\x04\x01" + port.to_bytes(2, "big") + ip.packed + user
        writer.write(req)
        await writer.drain()
        reply = await asyncio.wait_for(reader.readexactly(8), timeout)
        if reply[1] != 0x5A:
            raise UpstreamError(f"SOCKS4: connect refused (code {reply[1]:#x})")
    except BaseException:
        writer.close()
        raise
    return reader, writer


async def open_tunnel(proxy: Proxy | None, host: str, port: int, *, timeout: float = 20.0, remote_dns: bool = True):
    """Open a TCP stream to ``host:port`` through ``proxy`` (or directly if None)."""
    if proxy is None:
        return await asyncio.wait_for(asyncio.open_connection(host, port, limit=_HEADER_LIMIT), timeout)
    if proxy.scheme in ("socks4", "socks4a"):
        return await _open_socks4_upstream(proxy, host, port, timeout, remote_dns)
    if proxy.is_socks:
        return await _open_socks5_upstream(proxy, host, port, timeout, remote_dns)
    return await _open_http_upstream(proxy, host, port, timeout)


# -------------------------------------------------------------------- forwarder
class ProxyForwarder:
    """A local HTTP proxy that forwards to a swappable upstream.

    ``async with ProxyForwarder(upstream) as fwd:`` then point the browser at
    ``fwd.url``. ``set_upstream()`` rotates; by default it also closes open
    tunnels so the browser cannot keep reusing connections on the old exit IP.
    """

    def __init__(
        self,
        upstream: Proxy | str | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        remote_dns: bool = True,
        on_upstream_error: Callable[[Proxy, Exception], None] | None = None,
        per_connection: Callable[[], Proxy | None] | None = None,
    ) -> None:
        """``per_connection``: called for every new client connection to choose its
        upstream (e.g. a fresh gateway session each time); overrides ``upstream``."""
        self.upstream = Proxy.parse(upstream) if upstream is not None else None
        self.per_connection = per_connection
        self.host = host
        self.port = port
        self.remote_dns = remote_dns
        self.on_upstream_error = on_upstream_error
        self.stats = ForwarderStats()
        self._server: asyncio.AbstractServer | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    async def start(self) -> ProxyForwarder:
        self._server = await asyncio.start_server(self._handle, self.host, self.port, limit=_HEADER_LIMIT)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self.close_connections()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> ProxyForwarder:
        return await self.start()

    async def __aexit__(self, *exc) -> None:
        await self.stop()

    def set_upstream(self, proxy: Proxy | str | None, *, close_existing: bool = True) -> None:
        self.upstream = Proxy.parse(proxy) if proxy is not None else None
        if close_existing:
            self.close_connections()

    def close_connections(self) -> None:
        for w in list(self._writers):
            w.close()
        self._writers.clear()

    # ----------------------------------------------------------------- handler
    async def _handle(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        self.stats.connections += 1
        self.stats.active += 1
        self._writers.add(c_writer)
        u_writer: asyncio.StreamWriter | None = None
        upstream = self.per_connection() if self.per_connection else self.upstream
        try:
            try:
                head = await c_reader.readuntil(b"\r\n\r\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                return
            request_line, _, rest = head.partition(b"\r\n")
            try:
                method, target, version = request_line.decode("latin-1").split(" ", 2)
            except ValueError:
                c_writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                return

            if method.upper() == "CONNECT":
                host, port = _split_host_port(target, 443)
                initial = b""
            else:
                u = urlsplit(target)
                if u.scheme != "http" or not u.hostname:
                    c_writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n")
                    return
                host, port = u.hostname, u.port or 80
                path = (u.path or "/") + (f"?{u.query}" if u.query else "")
                headers = [
                    ln for ln in rest.split(b"\r\n")
                    if ln and not ln.lower().startswith((b"proxy-connection:", b"proxy-authorization:", b"connection:"))
                ]
                # one request per connection: the client may reuse it for another host
                headers.append(b"Connection: close")
                initial = f"{method} {path} {version}\r\n".encode("latin-1") + b"\r\n".join(headers) + b"\r\n\r\n"

            try:
                u_reader, u_writer = await open_tunnel(upstream, host, port, remote_dns=self.remote_dns)
            except Exception as e:  # noqa: BLE001 - report every upstream failure
                self.stats.upstream_errors += 1
                if upstream is not None and self.on_upstream_error:
                    self.on_upstream_error(upstream, e)
                c_writer.write(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
                return

            self._writers.add(u_writer)
            if method.upper() == "CONNECT":
                c_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await c_writer.drain()
            else:
                u_writer.write(initial)
                await u_writer.drain()

            await asyncio.gather(
                self._pipe(c_reader, u_writer, up=True),
                self._pipe(u_reader, c_writer, up=False),
            )
        except (ConnectionError, asyncio.CancelledError, OSError):
            pass
        finally:
            self.stats.active -= 1
            for w in (c_writer, u_writer):
                if w is not None:
                    self._writers.discard(w)
                    w.close()

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, up: bool) -> None:
        try:
            while True:
                data = await reader.read(_CHUNK)
                if not data:
                    break
                if up:
                    self.stats.bytes_up += len(data)
                else:
                    self.stats.bytes_down += len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            try:
                if writer.can_write_eof():
                    writer.write_eof()
            except (OSError, RuntimeError):
                pass


def _split_host_port(target: str, default_port: int) -> tuple[str, int]:
    if target.startswith("["):
        host, _, rest = target[1:].partition("]")
        return host, int(rest[1:]) if rest.startswith(":") else default_port
    host, sep, port = target.rpartition(":")
    if not sep:
        return target, default_port
    return host, int(port)
