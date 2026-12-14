"""Local proxies that misbehave in known ways (dead, hanging, wrong auth, header-leaking, SOCKS), for checker tests."""
import asyncio, base64, socket, struct

async def pipe(r, w):
    try:
        while d := await r.read(65536):
            w.write(d); await w.drain()
    except Exception:
        pass
    finally:
        w.close()

def http_proxy(add_headers=b"", auth=None, refuse_connect=False):
    async def handle(r, w):
        try:
            head = await r.readuntil(b"\r\n\r\n")
        except Exception:
            w.close(); return
        lines = head.split(b"\r\n")
        method, target, _ = lines[0].split(b" ", 2)
        if auth:
            want = b"Proxy-Authorization: Basic " + base64.b64encode(auth.encode())
            if want.lower() not in head.lower():
                w.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic\r\nContent-Length: 0\r\n\r\n"); await w.drain(); w.close(); return
        if method == b"CONNECT":
            if refuse_connect:
                w.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"); await w.drain(); w.close(); return
            host, port = target.decode().rsplit(":", 1)
            ur, uw = await asyncio.open_connection(host, int(port))
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n"); await w.drain()
            await asyncio.gather(pipe(r, uw), pipe(ur, w)); return
        # plain HTTP proxying: absolute URI -> origin form, optional extra headers
        url = target.decode(); rest = url.split("://", 1)[1]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        ur, uw = await asyncio.open_connection(host, int(port or 80))
        keep = [l for l in lines[1:] if l and not l.lower().startswith((b"proxy-", b"connection"))]
        req = b" ".join([method, ("/" + path).encode(), b"HTTP/1.1"]) + b"\r\n" + b"\r\n".join(keep) + b"\r\nConnection: close\r\n" + add_headers + b"\r\n"
        uw.write(req); await uw.drain()
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    return handle

async def hang(r, w):
    await asyncio.sleep(3600)

async def socks5(r, w):
    try:
        ver, n = await r.readexactly(2)
        if ver != 5:  # like real SOCKS servers: drop non-SOCKS clients at once
            w.close(); return
        await r.readexactly(n)
        w.write(b"\x05\x00"); await w.drain()
        ver, cmd, _, atyp = await r.readexactly(4)
        if atyp == 3:
            host = (await r.readexactly((await r.readexactly(1))[0])).decode()
        elif atyp == 1:
            host = socket.inet_ntoa(await r.readexactly(4))
        else:
            host = socket.inet_ntop(socket.AF_INET6, await r.readexactly(16))
        port = struct.unpack(">H", await r.readexactly(2))[0]
        ur, uw = await asyncio.open_connection(host, port)
        w.write(b"\x05\x00\x00\x01" + b"\x00" * 6); await w.drain()
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    except Exception:
        w.close()

async def socks4(r, w):
    try:
        head = await r.readexactly(8)
        if head[0] != 4:
            w.close(); return
        port = struct.unpack(">H", head[2:4])[0]
        await r.readuntil(b"\x00")  # user id
        if head[4:7] == b"\x00\x00\x00" and head[7] != 0:  # 4a: hostname follows
            host = (await r.readuntil(b"\x00"))[:-1].decode()
        else:
            host = socket.inet_ntoa(head[4:8])
        ur, uw = await asyncio.open_connection(host, port)
        w.write(b"\x00\x5a" + b"\x00" * 6); await w.drain()
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    except Exception:
        w.close()


async def start(real_ip: str):
    specs = {
        "good": http_proxy(),
        "transparent": http_proxy(add_headers=f"X-Forwarded-For: {real_ip}\r\n".encode()),
        "anonymous": http_proxy(add_headers=b"Via: 1.1 squid\r\n"),
        "auth": http_proxy(auth="alice:right"),
        "refuses": http_proxy(refuse_connect=True),
        "hang": hang,
        "socks": socks5,
        "socks4": socks4,
    }
    ports = {}
    for name, h in specs.items():
        srv = await asyncio.start_server(h, "127.0.0.1", 0)
        ports[name] = srv.sockets[0].getsockname()[1]
    s = socket.socket(); s.bind(("127.0.0.1", 0)); ports["closed"] = s.getsockname()[1]; s.close()
    return ports
