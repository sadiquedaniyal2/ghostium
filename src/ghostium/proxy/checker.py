"""Proxy checker: alive or dead (and why), speed, anonymity, exit IP, IP type, site reach.

Every proxy is checked concurrently:

1. HTTPS probe through the proxy (CONNECT, like a browser): alive, latency (median of
   ``tries``) and the exit IP. Failures are classified: dead, timeout, auth_failed,
   blocked (the proxy refused the target), protocol_error, tls_error.
2. Anonymity, from a proxy judge fetched over plain HTTP (the only way a proxy can
   add headers): ``elite`` (adds nothing), ``anonymous`` (says it is a proxy: Via,
   X-Forwarded-For, ...), ``transparent`` (passes your real IP on). Over HTTPS a proxy
   cannot add headers, so for browsing HTTPS sites this matters less.
3. Exit IP details for all proxies in one batch: country, city, timezone, ISP, and
   whether the IP is datacenter/hosting, mobile, or on proxy lists.
4. Optional: HTTP status of your own sites through each proxy (403/429 = blocked),
   and (``deep``) the TCP/IP OS a site would see.
"""

from __future__ import annotations

import asyncio
import re
import statistics
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field

from .models import Proxy

IP_URL = "https://api.ipify.org?format=json"
JUDGES = ("http://azenv.net/", "http://httpbin.io/get")
PROXY_HEADERS = ("via", "x-forwarded-for", "forwarded", "x-real-ip", "client-ip", "x-proxy-id", "proxy-connection",
                 "x-forwarded-host", "x-client-ip", "true-client-ip")


@dataclass
class CheckResult:
    proxy: str  # credentials redacted
    status: str = "unchecked"  # alive | dead | timeout | auth_failed | blocked | protocol_error | tls_error | error
    error: str | None = None
    latency_ms: int | None = None
    exit_ip: str | None = None
    anonymity: str | None = None  # elite | anonymous | transparent | unknown
    leaked_headers: list[str] = field(default_factory=list)
    country: str | None = None
    city: str | None = None
    timezone: str | None = None
    isp: str | None = None
    ip_type: str | None = None  # residential | datacenter | mobile
    listed_proxy: bool | None = None
    tcp_os: str | None = None
    sites: dict[str, int | str] = field(default_factory=dict)
    detected: str | None = None  # the working URL when the scheme had to be guessed (e.g. socks5h://)
    _proxy: Proxy | None = field(default=None, repr=False)

    @property
    def alive(self) -> bool:
        return self.status == "alive"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("_proxy", None)
        return {k: v for k, v in d.items() if v not in (None, [], {})}


_CURL_CODE = re.compile(r"curl: \((\d+)\)")


def classify(exc: BaseException) -> tuple[str, str]:
    """Map a request error to (status, short reason)."""
    msg = str(exc)
    code = int(m.group(1)) if (m := _CURL_CODE.search(msg)) else None
    low = msg.lower()
    if "407" in msg or "proxy authentication" in low or "authentication failed" in low:
        return "auth_failed", "wrong username/password (407)"
    if code == 28 or "timed out" in low or isinstance(exc, asyncio.TimeoutError):
        return "timeout", "no answer in time"
    if m2 := re.search(r"response (\d{3})", msg):
        return "blocked", f"proxy answered {m2.group(1)} to CONNECT"
    if code in (5, 6):
        return "dead", "proxy host does not resolve"
    if code == 7 or "refused" in low or "couldn't connect" in low:
        return "dead", "connection refused / unreachable"
    if code in (35, 60) or "ssl" in low or "tls" in low:
        return "tls_error", "TLS failed through the proxy"
    if code in (52, 56, 97) or "socks" in low or "handshake" in low or "empty reply" in low:
        return "protocol_error", "not speaking this protocol (http vs socks?)"
    return "error", msg[:120]


def _judge_headers(text: str) -> tuple[dict[str, str], str | None]:
    """Headers the judge received, and the address it saw the request come from."""
    if text.lstrip().startswith("{"):
        import json

        d = json.loads(text)
        hdrs = {k.lower(): (v[0] if isinstance(v, list) else v) for k, v in (d.get("headers") or {}).items()}
        return hdrs, None
    env = dict(re.findall(r"([A-Z_]+) = ([^\n<]*)", text))
    hdrs = {k[5:].lower().replace("_", "-"): v.strip() for k, v in env.items() if k.startswith("HTTP_")}
    return hdrs, env.get("REMOTE_ADDR", "").strip() or None


def anonymity(headers: dict[str, str], real_ips: set[str]) -> tuple[str, list[str]]:
    leaked = sorted(h for h in headers if h in PROXY_HEADERS)
    if any(ip and ip in v for v in headers.values() for ip in real_ips):
        return "transparent", leaked
    return ("anonymous" if leaked else "elite"), leaked


async def _get(session, url: str, proxy: Proxy, timeout: float):
    return await session.get(url, proxy=proxy.url(), timeout=timeout, allow_redirects=False)


async def check_proxy(proxy: Proxy | str, *, real_ips: set[str] = frozenset(), timeout: float = 10.0, tries: int = 2,
                      sites: Iterable[str] = (), judge: bool = True, ip_url: str = IP_URL,
                      judges: tuple[str, ...] = JUDGES) -> CheckResult:
    from curl_cffi.requests import AsyncSession

    p = Proxy.parse(proxy).with_session()
    res = CheckResult(str(p), _proxy=p)
    async with AsyncSession(impersonate="chrome") as s:
        times = []
        for _ in range(max(1, tries)):
            t0 = time.perf_counter()
            try:
                r = await _get(s, ip_url, p, timeout)
            except Exception as e:  # noqa: BLE001
                if not times:
                    res.status, res.error = classify(e)
                    return res
                break
            times.append((time.perf_counter() - t0) * 1000)
            if r.status_code == 407:
                res.status, res.error = "auth_failed", "wrong username/password (407)"
                return res
            try:
                res.exit_ip = r.json().get("ip") or res.exit_ip
            except ValueError:
                res.exit_ip = res.exit_ip or r.text.strip()[:45] or None
        res.status, res.latency_ms = "alive", round(statistics.median(times))

        if judge:
            res.anonymity = "unknown"
            for url in judges:
                try:
                    r = await _get(s, url, p, timeout)
                    if r.status_code != 200:
                        continue
                    hdrs, remote = _judge_headers(r.text)
                    res.anonymity, res.leaked_headers = anonymity(hdrs, set(real_ips))
                    if remote and remote in real_ips:
                        res.anonymity = "transparent"
                    break
                except Exception:  # noqa: BLE001 - some proxies only allow CONNECT
                    continue

        for site in sites:
            try:
                r = await _get(s, site, p, timeout)
                res.sites[site] = r.status_code
            except Exception as e:  # noqa: BLE001
                res.sites[site] = classify(e)[0]
    return res


async def enrich(results: list[CheckResult], *, timeout: float = 20.0) -> None:
    """Fill country/ISP/IP type for all exit IPs with batched lookups (ip-api.com, 100 per call)."""
    from curl_cffi.requests import AsyncSession

    ips = sorted({r.exit_ip for r in results if r.exit_ip})
    info: dict[str, dict] = {}
    fields = "status,query,countryCode,city,timezone,isp,hosting,proxy,mobile"
    async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
        for i in range(0, len(ips), 100):
            try:
                r = await s.post(f"http://ip-api.com/batch?fields={fields}", json=ips[i:i + 100])
                for d in r.json():
                    if d.get("status") == "success":
                        info[d["query"]] = d
            except Exception:  # noqa: BLE001 - details are best effort
                pass
            if i + 100 < len(ips):
                await asyncio.sleep(4.5)  # free tier: 15 batch calls per minute
    for r in results:
        d = info.get(r.exit_ip or "")
        if not d:
            continue
        r.country, r.city, r.timezone, r.isp = d.get("countryCode"), d.get("city"), d.get("timezone"), d.get("isp")
        r.ip_type = "mobile" if d.get("mobile") else "datacenter" if d.get("hosting") else "residential"
        r.listed_proxy = bool(d.get("proxy"))


async def my_ips(timeout: float = 10.0) -> set[str]:
    """This machine's public IPv4/IPv6 (to spot transparent proxies)."""
    from curl_cffi.requests import AsyncSession

    out = set()
    async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
        for url in ("https://api.ipify.org", "https://api64.ipify.org"):
            try:
                out.add((await s.get(url)).text.strip())
            except Exception:  # noqa: BLE001
                pass
    return out


async def check_many(proxies: Iterable[Proxy | str], *, concurrency: int = 50, timeout: float = 10.0, tries: int = 2,
                     sites: Iterable[str] = (), judge: bool = True, details: bool = True, deep: bool = False,
                     on_result: Callable[[CheckResult], None] | None = None) -> list[CheckResult]:
    """Check every proxy (``concurrency`` at a time); results keep the input order."""
    proxies = list(proxies)
    sites = list(sites)
    real = await my_ips() if judge else set()
    sem = asyncio.Semaphore(concurrency)

    async def one(p) -> CheckResult:
        async with sem:
            kw = dict(real_ips=real, timeout=timeout, tries=tries, sites=sites, judge=judge)
            try:
                r = await check_proxy(p, **kw)
                if r.status in ("protocol_error", "tls_error", "error") and isinstance(p, str) and "://" not in p:
                    # no scheme given and HTTP did not work: maybe it is SOCKS
                    from dataclasses import replace

                    parsed = Proxy.parse(p)
                    for scheme in ("socks5h", "socks4a"):
                        url = replace(parsed, scheme=scheme).url()
                        r2 = await check_proxy(url, **kw)
                        if r2.alive:
                            r, r.detected = r2, url
                            break
            except Exception as e:  # noqa: BLE001 - a malformed line is a result, not a crash
                r = CheckResult(str(p), status="error", error=str(e)[:120])
            if on_result:
                on_result(r)
            return r

    results = list(await asyncio.gather(*(one(p) for p in proxies)))
    alive = [r for r in results if r.alive]
    if details and alive:
        await enrich(alive)
    if deep:
        from .quality import tcp_os

        for r in alive[:20]:  # public classifier: keep it polite
            try:
                r.tcp_os = await tcp_os(r._proxy.url())
            except Exception:  # noqa: BLE001
                pass
    return results
