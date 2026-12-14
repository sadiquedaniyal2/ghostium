"""Which exit IPs were used recently, for the optional per-IP cooldown."""

from __future__ import annotations

import json
import time
from pathlib import Path

KEEP_S = 30 * 86400  # forget entries after 30 days


class IPHistory:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        try:
            self.data: dict[str, dict] = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def recently_used(self, ip: str, minutes: float, *, by_other_than: str | None = None) -> float | None:
        """Minutes since ``ip`` was last used (within ``minutes``), else None.

        Use by the same profile doesn't count: a sticky profile is meant to keep its IP.
        """
        e = self.data.get(ip)
        if not e or (by_other_than is not None and e.get("profile") == by_other_than):
            return None
        age = time.time() - e["t"]
        return age / 60 if age < minutes * 60 else None

    def record(self, ip: str, profile: str | None) -> None:
        now = time.time()
        self.data = {k: v for k, v in self.data.items() if now - v["t"] < KEEP_S}
        self.data[ip] = {"t": now, "profile": profile}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data), encoding="utf-8")
