"""Coherence engine: derive timezone/locale/geolocation from the real exit IP.

The lookup is made *through the proxy* so we learn what websites will see.
"""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass

# Primary browser locale per country (what a typical desktop Chrome user there runs).
COUNTRY_LOCALE: dict[str, str] = {
    "US": "en-US", "GB": "en-GB", "CA": "en-CA", "AU": "en-AU", "NZ": "en-NZ", "IE": "en-IE",
    "IN": "en-IN", "PK": "en-US", "BD": "en-US", "NG": "en-US", "ZA": "en-ZA", "PH": "en-US",
    "SG": "en-SG", "MY": "en-US", "DE": "de-DE", "AT": "de-AT", "CH": "de-CH", "FR": "fr-FR",
    "BE": "fr-BE", "NL": "nl-NL", "ES": "es-ES", "MX": "es-MX", "AR": "es-AR", "CO": "es-CO",
    "CL": "es-CL", "PE": "es-PE", "IT": "it-IT", "PT": "pt-PT", "BR": "pt-BR", "PL": "pl-PL",
    "CZ": "cs-CZ", "SK": "sk-SK", "HU": "hu-HU", "RO": "ro-RO", "BG": "bg-BG", "GR": "el-GR",
    "SE": "sv-SE", "NO": "nb-NO", "DK": "da-DK", "FI": "fi-FI", "RU": "ru-RU", "UA": "uk-UA",
    "TR": "tr-TR", "IL": "he-IL", "SA": "ar-SA", "AE": "en-US", "EG": "ar-EG", "JP": "ja-JP",
    "KR": "ko-KR", "CN": "zh-CN", "TW": "zh-TW", "HK": "zh-HK", "TH": "th-TH", "VN": "vi-VN",
    "ID": "id-ID",
}


@dataclass(frozen=True)
class GeoInfo:
    ip: str
    country: str
    timezone: str
    latitude: float | None = None
    longitude: float | None = None
    city: str | None = None
    org: str | None = None

    @property
    def locale(self) -> str:
        return COUNTRY_LOCALE.get(self.country.upper(), "en-US")

    def geolocation(self, jitter_km: float = 2.0) -> dict | None:
        """IP geolocation is city-level; add small jitter so profiles differ."""
        if self.latitude is None or self.longitude is None:
            return None
        d = jitter_km / 111.0
        return {
            "latitude": round(self.latitude + random.uniform(-d, d), 5),
            "longitude": round(self.longitude + random.uniform(-d, d), 5),
            "accuracy": round(random.uniform(20, 100)),
        }

    def to_dict(self) -> dict:
        return asdict(self) | {"locale": self.locale}


def _parse_ipinfo(d: dict) -> GeoInfo:
    lat = lon = None
    if d.get("loc"):
        lat_s, lon_s = d["loc"].split(",")
        lat, lon = float(lat_s), float(lon_s)
    return GeoInfo(d["ip"], d["country"], d["timezone"], lat, lon, d.get("city"), d.get("org"))


def _parse_ipapi_co(d: dict) -> GeoInfo:
    return GeoInfo(d["ip"], d["country_code"], d["timezone"], d.get("latitude"), d.get("longitude"), d.get("city"), d.get("org"))


def _parse_ipwho(d: dict) -> GeoInfo:
    if d.get("success") is False:
        raise ValueError(d.get("message", "ipwho.is error"))
    tz = d.get("timezone") or {}
    return GeoInfo(
        d["ip"], d["country_code"], tz.get("id") if isinstance(tz, dict) else tz,
        d.get("latitude"), d.get("longitude"), d.get("city"), (d.get("connection") or {}).get("org"),
    )


PROVIDERS = [
    ("https://ipinfo.io/json", _parse_ipinfo),
    ("https://ipwho.is/", _parse_ipwho),
    ("https://ipapi.co/json/", _parse_ipapi_co),
]


async def lookup_exit(proxy_url: str | None = None, *, timeout: float = 15.0) -> GeoInfo:
    """Return geo info for the exit IP of ``proxy_url`` (or the direct connection)."""
    from curl_cffi.requests import AsyncSession

    errors: list[str] = []
    async with AsyncSession(impersonate="chrome", timeout=timeout) as s:
        for url, parse in PROVIDERS:
            try:
                r = await s.get(url, proxy=proxy_url) if proxy_url else await s.get(url)
                r.raise_for_status()
                return parse(r.json())
            except Exception as e:  # noqa: BLE001 - try the next provider
                errors.append(f"{url}: {e}")
    raise RuntimeError("exit-IP lookup failed: " + "; ".join(errors))
