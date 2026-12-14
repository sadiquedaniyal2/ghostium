"""How a website's anti-bot vendor is likely to see a proxy's exit IP.

Two things no browser setting can fix, so they are checked before use:

* IP type: datacenter/hosting ranges are flagged by every vendor. Residential and
  mobile exits are what real visitors use.
* TCP/IP OS: the SYN packet a site receives is built by the exit machine's OS, not
  the browser's. A Linux exit behind a Windows Chrome is a known proxy tell (p0f-style
  checks). The passive fingerprint comes from a public classifier.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

HOST_OS = {"win32": "Windows", "darwin": "Mac OS"}.get(sys.platform, "Linux")


@dataclass
class Quality:
    ip: str
    hosting: bool | None = None
    flagged_proxy: bool | None = None
    mobile: bool | None = None
    isp: str | None = None
    tcp_os: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


async def ip_reputation(ip: str, *, timeout: float = 15.0) -> dict:
    """Hosting/proxy/mobile flags for ``ip`` (ip-api.com, free, no key)."""
    from curl_cffi.requests import AsyncSession

    async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
        r = await s.get(f"http://ip-api.com/json/{ip}?fields=status,message,hosting,proxy,mobile,isp")
        d = r.json()
    if d.get("status") != "success":
        raise RuntimeError(d.get("message", "ip-api lookup failed"))
    return d


async def tcp_os(proxy_url: str | None, *, timeout: float = 20.0) -> str | None:
    """Most likely OS of the exit's TCP/IP stack, as a website would see it."""
    from curl_cffi.requests import AsyncSession

    async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
        r = await s.get("https://tcpip.incolumitas.com/classify", proxy=proxy_url)
        scores = r.json().get("avg_score_os_class") or {}
    return max(scores, key=scores.get) if scores else None


async def assess(ip: str, proxy_url: str | None, *, browser_os: str = HOST_OS) -> Quality:
    q = Quality(ip)
    try:
        rep = await ip_reputation(ip)
        q.hosting, q.flagged_proxy, q.mobile, q.isp = rep.get("hosting"), rep.get("proxy"), rep.get("mobile"), rep.get("isp")
    except Exception as e:  # noqa: BLE001 - a missing check is reported, not fatal
        q.warnings.append(f"reputation lookup failed: {str(e)[:120]}")
    try:
        q.tcp_os = await tcp_os(proxy_url)
    except Exception as e:  # noqa: BLE001
        q.warnings.append(f"TCP/IP fingerprint lookup failed: {str(e)[:120]}")
    q.warnings += verdict(q, browser_os)
    return q


def verdict(q: Quality, browser_os: str = HOST_OS) -> list[str]:
    out = []
    if q.hosting:
        out.append("datacenter/hosting IP: flagged by most anti-bot vendors, use a residential or mobile proxy")
    elif q.flagged_proxy and not q.mobile:
        out.append("IP is on public proxy/VPN lists")
    if q.tcp_os and q.tcp_os != browser_os and not (browser_os == "Mac OS" and q.tcp_os == "iOS"):
        out.append(f"exit TCP/IP stack looks like {q.tcp_os} but the browser says {browser_os}: "
                   "sites that fingerprint packets can tell a proxy is in the path")
    return out
