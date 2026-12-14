"""Behavior personas: stable per-profile motor characteristics."""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from typing import Literal


@dataclass(frozen=True)
class Persona:
    speed: float = 1.0           # movement speed multiplier (>1 = faster)
    precision: float = 1.0       # landing precision (>1 = tighter around target centre)
    undershoot_rate: float = 0.65  # chance a long move ends with a corrective sub-movement
    tremor_px: float = 0.45      # physiological tremor amplitude (CSS px)
    hz: int = 125                # mouse report (polling) rate: pages see every report via getCoalescedEvents()
    wpm: float = 55.0            # typing speed
    typo_rate: float = 0.0       # probability per char of a corrected typo (off by default)
    scroll_device: Literal["wheel", "trackpad"] = "wheel"

    @classmethod
    def random(cls, rng: random.Random | None = None) -> Persona:
        r = rng or random.Random()
        return cls(
            speed=round(r.uniform(0.8, 1.25), 3),
            precision=round(r.uniform(0.8, 1.3), 3),
            undershoot_rate=round(r.uniform(0.5, 0.8), 3),
            tremor_px=round(r.uniform(0.25, 0.7), 3),
            # office mice report at 125 Hz; gaming mice 500–1000 Hz, some 2–8 kHz
            hz=r.choices([125, 250, 500, 1000, 2000, 4000, 8000], weights=[45, 8, 15, 25, 3, 2, 2])[0],
            # people who live in browsers type quickly; median ~72 wpm, 50-100 (set Persona(wpm=...) to pin it)
            wpm=round(r.triangular(50, 100, 72), 1),
            typo_rate=0.0,
            scroll_device=r.choice(["wheel", "wheel", "trackpad"]),
        )

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> Persona:
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
