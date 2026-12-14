import asyncio
import base64
import time

import pytest

from ghostium.proxy import Proxy, ProxyForwarder, ProxyPool


# ---------------------------------------------------------------------- models
def test_parse_url_and_provider_formats():
    p = Proxy.parse("socks5h://us%40er:p%3Ass@1.2.3.4:1080")
    assert (p.scheme, p.host, p.port, p.username, p.password) == ("socks5h", "1.2.3.4", 1080, "us@er", "p:ss")
    q = Proxy.parse("gate.example.com:7777:user:pw")
    assert (q.scheme, q.host, q.port, q.username, q.password) == ("http", "gate.example.com", 7777, "user", "pw")
    assert Proxy.parse("10.0.0.1:3128").username is None


def test_bad_proxies_rejected():
    for bad in ["ftp://h:1", "nohostport", "http://h"]:
        with pytest.raises(ValueError):
            Proxy.parse(bad)


def test_session_templating_and_redaction():
    p = Proxy.parse("http://user-session-{session}:secret@h:1")
    a, b = p.with_session(), p.with_session()
    assert a.username != b.username and "{session}" not in a.username
    assert p.with_session("abc").username == "user-session-abc"
    assert "secret" not in str(p) and "***" in str(p)


# ------------------------------------------------------------------------ pool
def test_pool_sticky_and_rotation():
    pool = ProxyPool.from_list(["http://a:1", "http://b:1", "http://c:1"])
    first = pool.acquire("acct")
    assert all(pool.acquire("acct") == first for _ in range(5))
    hosts = {pool.acquire().host for _ in range(3)}
    assert len(hosts) == 3


def test_pool_ban_cooldown_rerolls_sticky():
    pool = ProxyPool.from_list(["http://a:1", "http://b:1"], ban_cooldown=60)
    p = pool.acquire("k")
    pool.report_ban(p)
    q = pool.acquire("k")
    assert q.host != p.host
    pool.report_ban(q)
    with pytest.raises(RuntimeError):
        pool.acquire()


def test_pool_failures_mark_unhealthy():
    pool = ProxyPool.from_list(["http://a:1", "http://b:1"], max_failures=2)
    a = Proxy.parse("http://a:1")
    pool.report_failure(a)
    pool.report_failure(a)
    assert all(pool.acquire().host == "b" for _ in range(4))
    pool.report_success(a)
    assert {pool.acquire().host for _ in range(4)} == {"a", "b"}


# ------------------------------------------------------------------- forwarder
async def _target_server():
    async def handle(r, w):
        await r.readuntil(b"\r\n\r\n")
        body = b"hello-from-target"
        w.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s" % (len(body), body))
        await w.drain()
        w.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _pipe(r, w):
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    except ConnectionError:
        pass
    finally:
        w.close()


async def _socks5_server(user: str, pw: str, seen: list):
    async def handle(r, w):
        ver, n = await r.readexactly(2)
        methods = await r.readexactly(n)
        assert 2 in methods
        w.write(b"\x05\x02")
        await r.readexactly(1)
        u = await r.readexactly((await r.readexactly(1))[0])
        p = await r.readexactly((await r.readexactly(1))[0])
        ok = (u.decode(), p.decode()) == (user, pw)
        w.write(b"\x01" + (b"\x00" if ok else b"\x01"))
        if not ok:
            w.close()
            return
        _, cmd, _, atyp = await r.readexactly(4)
        if atyp == 3:
            host = (await r.readexactly((await r.readexactly(1))[0])).decode()
        else:
            host = ".".join(str(b) for b in await r.readexactly(4))
        port = int.from_bytes(await r.readexactly(2), "big")
        seen.append((atyp, host, port))
        ur, uw = await asyncio.open_connection("127.0.0.1", port)
        w.write(b"\x05\x00\x00\x01" + bytes(4) + b"\x00\x00")
        await w.drain()
        await asyncio.gather(_pipe(r, uw), _pipe(ur, w))

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _http_connect_server(user: str, pw: str, seen: list):
    want = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()

    async def handle(r, w):
        head = (await r.readuntil(b"\r\n\r\n")).decode()
        line, *hdrs = head.split("\r\n")
        auth = next((h.split(":", 1)[1].strip() for h in hdrs if h.lower().startswith("proxy-authorization:")), None)
        if auth != want:
            w.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
            w.close()
            return
        target = line.split()[1]
        seen.append(target)
        ur, uw = await asyncio.open_connection("127.0.0.1", int(target.rsplit(":", 1)[1]))
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
        await asyncio.gather(_pipe(r, uw), _pipe(ur, w))

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _fetch_via(fwd_port: int, target_host: str, target_port: int) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", fwd_port)
    w.write(f"CONNECT {target_host}:{target_port} HTTP/1.1\r\nHost: {target_host}:{target_port}\r\n\r\n".encode())
    await w.drain()
    status = await r.readuntil(b"\r\n\r\n")
    if b" 200 " not in status.split(b"\r\n")[0] + b" ":
        w.close()
        return status
    w.write(f"GET / HTTP/1.1\r\nHost: {target_host}\r\n\r\n".encode())
    await w.drain()
    data = await asyncio.wait_for(r.read(), 5)
    w.close()
    return data


async def test_forwarder_socks5_auth_remote_dns():
    tsrv, tport = await _target_server()
    seen: list = []
    ssrv, sport = await _socks5_server("u", "p", seen)
    async with tsrv, ssrv:
        async with ProxyForwarder(f"socks5://u:p@127.0.0.1:{sport}") as fwd:
            data = await _fetch_via(fwd.port, "localhost", tport)
    assert b"hello-from-target" in data
    assert seen == [(3, "localhost", tport)]  # domain sent to the proxy: no local DNS


async def test_forwarder_http_upstream_auth_and_rotation():
    tsrv, tport = await _target_server()
    seen1: list = []
    seen2: list = []
    h1, p1 = await _http_connect_server("a", "1", seen1)
    h2, p2 = await _http_connect_server("b", "2", seen2)
    async with tsrv, h1, h2:
        async with ProxyForwarder(f"http://a:1@127.0.0.1:{p1}") as fwd:
            assert b"hello-from-target" in await _fetch_via(fwd.port, "127.0.0.1", tport)
            fwd.set_upstream(f"http://b:2@127.0.0.1:{p2}")
            assert b"hello-from-target" in await _fetch_via(fwd.port, "127.0.0.1", tport)
            assert fwd.stats.bytes_down > 0
    assert len(seen1) == 1 and len(seen2) == 1


async def test_forwarder_reports_upstream_errors():
    errors: list = []
    async with ProxyForwarder("http://bad:creds@127.0.0.1:1", on_upstream_error=lambda p, e: errors.append(p)) as fwd:
        resp = await _fetch_via(fwd.port, "example.com", 443)
    assert b"502" in resp and len(errors) == 1


async def test_forwarder_wrong_auth_is_502():
    seen: list = []
    h, port = await _http_connect_server("a", "1", seen)
    async with h:
        async with ProxyForwarder(f"http://a:WRONG@127.0.0.1:{port}") as fwd:
            assert b"502" in await _fetch_via(fwd.port, "127.0.0.1", 9)
