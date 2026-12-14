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


# --------------------------------------------------------- residential gateways
import pytest as _pytest

from ghostium.proxy.providers import detect


@_pytest.mark.parametrize("gateway,field,expected", [
    ("brd.superproxy.io:33335:brd-customer-c1-zone-res:pw", "username", "brd-customer-c1-zone-res-country-de-session-s1"),
    ("pr.oxylabs.io:7777:bob:pw", "username", "customer-bob-cc-DE-sessid-s1-sesstime-20"),
    ("gate.decodo.com:7000:sp:pw", "username", "user-sp-country-de-session-s1-sessionduration-20"),
    ("geo.iproyal.com:12321:u:pw", "password", "pw_country-de_session-s1_lifetime-20m"),
    ("proxy.soax.com:5000:package-9:pw", "username", "package-9-country-de-sessionid-s1-sessionlength-1200"),
    ("gw.netnut.io:5959:nn:pw", "username", "nn-res-de-sid-s1"),
    ("http://u-{session}-c-{country}:pw@gw.example.com:1", "username", "u-s1-c-de"),
])
def test_gateway_session_formats(gateway, field, expected):
    p = Proxy.parse(gateway)
    assert p.rotatable
    s = p.with_session("s1", country="DE", minutes=20)
    assert getattr(s, field) == expected
    # re-rolling replaces the parameters instead of appending a second set
    again = s.with_session("s2", country="US") if not p.needs_session else s
    assert getattr(again, field).count("s1") == (0 if not p.needs_session else 1)


def test_static_proxy_untouched_and_random_sessions_differ():
    static = Proxy.parse("1.2.3.4:8080:u:p")
    assert not static.rotatable and static.with_session() == static
    gw = Proxy.parse("brd.superproxy.io:33335:brd-customer-c1-zone-res:pw")
    assert detect(gw.host).name == "brightdata"
    assert len({gw.with_session().username for _ in range(20)}) == 20


def test_gateway_ban_drops_session_not_gateway():
    pool = ProxyPool.from_list(["brd.superproxy.io:33335:brd-customer-c1-zone-res:pw"], country="us")
    a = pool.acquire("k")
    assert "-country-us-session-" in a.username
    pool.report_ban(a)
    b = pool.acquire("k")  # still available, new session
    assert b != a and pool.proxies[0].available(0) is not False


# ------------------------------------------------- rotation policy and exit checks
async def _fake_session(tmp_path, monkeypatch, geos, **kw):
    import ghostium.browser as B
    from ghostium import Ghostium
    from ghostium.geo import GeoInfo

    seq = iter(geos)
    async def fake_lookup(url=None, **_):
        ip, cc = next(seq)
        return GeoInfo(ip, cc, "UTC")
    monkeypatch.setattr(B, "lookup_exit", fake_lookup)

    gb = Ghostium(proxy="brd.superproxy.io:33335:brd-customer-c1-zone-res:pw", home=tmp_path, **kw)
    if gb.profile:
        gb._profile = B.Profile.load_or_create(gb.profile, tmp_path)
    gb._upstream = gb._pick_upstream()
    sessions = [gb._upstream.username]

    class Fwd:
        url = "http://127.0.0.1:1"
        def set_upstream(self, p):
            sessions.append(p.username)
    gb._forwarder = Fwd()
    return gb, sessions


async def test_country_mismatch_rerolls_session(tmp_path, monkeypatch):
    gb, sessions = await _fake_session(tmp_path, monkeypatch, [("1.1.1.1", "FR"), ("2.2.2.2", "DE")], proxy_country="de")
    geo = await gb._check_exit()
    assert geo.country == "DE" and len(sessions) == 2 and sessions[0] != sessions[1]


async def test_ip_cooldown_minutes(tmp_path, monkeypatch):
    # off by default: the same IP is fine
    gb, sessions = await _fake_session(tmp_path, monkeypatch, [("5.5.5.5", "US")] * 2)
    await gb._check_exit(); await gb._check_exit()
    assert len(sessions) == 1
    # with a cooldown, an IP used by another session is re-rolled
    gb, sessions = await _fake_session(tmp_path, monkeypatch, [("5.5.5.5", "US"), ("5.5.5.5", "US"), ("6.6.6.6", "US")],
                                       ip_cooldown_minutes=30)
    await gb._check_exit()
    gb.profile = "other"
    assert (await gb._check_exit()).ip == "6.6.6.6" and len(sessions) == 2


async def test_sticky_profile_keeps_session_per_run_does_not(tmp_path, monkeypatch):
    gb1, s1 = await _fake_session(tmp_path, monkeypatch, [], profile="p1")
    gb2, s2 = await _fake_session(tmp_path, monkeypatch, [], profile="p1")
    assert s1 == s2  # same profile, same session, same IP across runs
    gb3, s3 = await _fake_session(tmp_path, monkeypatch, [], profile="p1", proxy_rotation="per_run")
    gb4, s4 = await _fake_session(tmp_path, monkeypatch, [], profile="p1", proxy_rotation="per_run")
    assert s3 != s4 != s1


@pytest.mark.parametrize("line,expected", [
    ("http://user:pass@1.2.3.4:8080", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("user:pass@1.2.3.4:8080", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("1.2.3.4:8080@user:pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("1.2.3.4:8080:user:pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("user:pass:1.2.3.4:8080", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("gw.example.com:7000:user-zone-x:p:a:ss", ("http", "gw.example.com", 7000, "user-zone-x", "p:a:ss")),
    ("user:p@ss@1.2.3.4:8080", ("http", "1.2.3.4", 8080, "user", "p@ss")),
    ("socks5://1.2.3.4:1080:u:p", ("socks5", "1.2.3.4", 1080, "u", "p")),
    ("socks://h.example.com:1080", ("socks5h", "h.example.com", 1080, None, None)),
    ("socks4a://u@1.2.3.4:1080", ("socks4a", "1.2.3.4", 1080, "u", None)),
    ("[2001:db8::1]:8080:u:p", ("http", "2001:db8::1", 8080, "u", "p")),
    ("http://u:p@[2001:db8::1]:8080", ("http", "2001:db8::1", 8080, "u", "p")),
    ("1.2.3.4 8080 user pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("1.2.3.4:8080 user:pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("1.2.3.4,8080,user,pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ("1.2.3.4:8080|user|pass", ("http", "1.2.3.4", 8080, "user", "pass")),
    ('  "1.2.3.4:8080:user:pass"  # home', ("http", "1.2.3.4", 8080, "user", "pass")),
    ("\ufeff1.2.3.4:3128", ("http", "1.2.3.4", 3128, None, None)),
    ("myproxy:8080:u:p", ("http", "myproxy", 8080, "u", "p")),
    ("HTTP://H.EXAMPLE.COM:80/", ("http", "h.example.com", 80, None, None)),
])
def test_every_common_proxy_layout(line, expected):
    p = Proxy.parse(line)
    assert (p.scheme, p.host, p.port, p.username, p.password) == expected
    assert Proxy.parse(p.url()) == p  # url() round-trips


@pytest.mark.parametrize("bad", ["1.2.3.4:99999", "a:b:c:d", "", "   # just a comment"])
def test_unparseable_lines_say_why(bad):
    with pytest.raises(ValueError):
        Proxy.parse(bad)


async def test_socks4a_tunnel():
    import fakeproxies
    from ghostium.proxy.forwarder import open_tunnel

    echo = await asyncio.start_server(lambda r, w: (w.write(b"hi"), w.close()), "127.0.0.1", 0)
    eport = echo.sockets[0].getsockname()[1]
    ports = await fakeproxies.start("198.51.100.1")
    for scheme in ("socks4a", "socks4"):
        r, w = await open_tunnel(Proxy.parse(f"{scheme}://u@127.0.0.1:{ports['socks4']}"), "localhost", eport)
        assert await r.read(2) == b"hi"
        w.close()


async def test_forwarder_per_connection_upstream_round_robins():
    tsrv, tport = await _target_server()
    seen1: list = []
    seen2: list = []
    h1, p1 = await _http_connect_server("a", "1", seen1)
    h2, p2 = await _http_connect_server("b", "2", seen2)
    pool = ProxyPool.from_list([f"http://a:1@127.0.0.1:{p1}", f"http://b:2@127.0.0.1:{p2}"])
    async with tsrv, h1, h2:
        async with ProxyForwarder(per_connection=pool.acquire) as fwd:
            for _ in range(4):
                assert b"hello-from-target" in await _fetch_via(fwd.port, "127.0.0.1", tport)
    assert len(seen1) == 2 and len(seen2) == 2

