"""Proxy checker against local proxies that misbehave in known ways (no internet needed)."""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fakeproxies import start
from ghostium.proxy.checker import anonymity, check_many, check_proxy, classify


class _Judge(BaseHTTPRequestHandler):
    """azenv-style judge + IP echo: prints what it received, as REMOTE_ADDR / HTTP_* lines."""

    def do_GET(self):
        if self.path.startswith("/ip"):
            body = b'{"ip": "203.0.113.7"}'
        else:
            env = [f"REMOTE_ADDR = {self.client_address[0]}"]
            env += [f"HTTP_{k.upper().replace('-', '_')} = {v}" for k, v in self.headers.items()]
            body = "\n".join(env).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def judge():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Judge)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


async def _check(line, judge, **kw):
    return await check_proxy(line, real_ips={"198.51.100.1"}, timeout=2, tries=1, ip_url=judge + "/ip",
                             judges=(judge + "/",), **kw)


async def test_statuses_and_anonymity(judge):
    p = await start("198.51.100.1")
    good = await _check(f"127.0.0.1:{p['good']}", judge)
    assert good.alive and good.exit_ip == "203.0.113.7" and good.anonymity == "elite"
    assert (await _check(f"127.0.0.1:{p['transparent']}", judge)).anonymity == "transparent"
    anon = await _check(f"127.0.0.1:{p['anonymous']}", judge)
    assert anon.anonymity == "anonymous" and anon.leaked_headers == ["via"]
    assert (await _check(f"127.0.0.1:{p['auth']}:alice:wrong", judge)).status == "auth_failed"
    assert (await _check(f"127.0.0.1:{p['auth']}:alice:right", judge)).alive
    assert (await _check(f"127.0.0.1:{p['closed']}", judge)).status == "dead"
    assert (await _check(f"127.0.0.1:{p['hang']}", judge)).status == "timeout"


async def test_bare_socks_line_is_detected(judge, monkeypatch):
    import ghostium.proxy.checker as C

    p = await start("198.51.100.1")

    async def no_ips():
        return {"198.51.100.1"}

    orig = C.check_proxy

    async def local(proxy, **kw):
        return await orig(proxy, **(kw | {"ip_url": judge + "/ip", "judges": (judge + "/",)}))

    monkeypatch.setattr(C, "my_ips", no_ips)
    monkeypatch.setattr(C, "check_proxy", local)
    res = await check_many([f"127.0.0.1:{p['socks']}", "garbage"], timeout=2, tries=1, details=False)
    assert res[0].alive and res[0].detected.startswith("socks5h://")
    assert res[1].status == "error"


def test_classify_messages():
    assert classify(Exception("curl: (56) CONNECT tunnel failed, response 407"))[0] == "auth_failed"
    assert classify(Exception("curl: (56) CONNECT tunnel failed, response 403"))[0] == "blocked"
    assert classify(Exception("curl: (7) Failed to connect"))[0] == "dead"
    assert classify(Exception("curl: (28) Operation timed out"))[0] == "timeout"
    assert anonymity({"x-forwarded-for": "1.2.3.4"}, {"1.2.3.4"})[0] == "transparent"
