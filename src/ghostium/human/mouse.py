"""Human-like pointer trajectories (rule-based v1).

Model:
- Duration from Fitts's law, with log-normal per-movement variability.
- Path: cubic Bezier with a perpendicular bow (humans rarely move straight).
- Velocity: minimum-jerk profile, slightly front-loaded (peak before midpoint).
- Long moves usually end in a primary sub-movement that under/overshoots,
  followed by a short pause and a corrective sub-movement.
- Physiological tremor: smoothed AR(1) noise that fades out on landing.
- Samples emitted at the persona's display rate with small timing jitter.

v2 replaces this with a learned generator (see docs/DESIGN.md §3.3).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .persona import Persona


@dataclass(frozen=True)
class Point:
    x: float
    y: float
    t: float  # seconds since the start of the gesture


def fitts_duration(distance: float, width: float, persona: Persona, rng: random.Random) -> float:
    width = max(width, 4.0)
    a, b = 0.07, 0.115
    mt = (a + b * math.log2(distance / width + 1.0)) / persona.speed
    mt *= rng.lognormvariate(0.0, 0.14)
    return max(0.06, mt)


def _min_jerk(tau: float) -> float:
    return tau**3 * (10 - 15 * tau + 6 * tau * tau)


def _bezier(p0, c1, c2, p1, s):
    u = 1 - s
    return (
        u**3 * p0[0] + 3 * u * u * s * c1[0] + 3 * u * s * s * c2[0] + s**3 * p1[0],
        u**3 * p0[1] + 3 * u * u * s * c1[1] + 3 * u * s * s * c2[1] + s**3 * p1[1],
    )


def _submovement(p0, p1, duration, t0, persona: Persona, rng: random.Random) -> list[Point]:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 0.5:
        return [Point(p1[0], p1[1], t0 + duration)]
    nx, ny = -dy / dist, dx / dist  # unit normal
    bow = rng.gauss(0, 0.09) * dist
    c1 = (p0[0] + dx * 0.3 + nx * bow * rng.uniform(0.6, 1.2), p0[1] + dy * 0.3 + ny * bow * rng.uniform(0.6, 1.2))
    c2 = (p0[0] + dx * 0.75 + nx * bow * rng.uniform(0.3, 0.8), p0[1] + dy * 0.75 + ny * bow * rng.uniform(0.3, 0.8))
    skew = rng.uniform(0.82, 0.95)  # <1 front-loads the velocity peak

    pts: list[Point] = []
    period = 1.0 / persona.hz
    t = period * rng.uniform(0.3, 1.0)
    ex = ey = 0.0
    while t < duration:
        tau = (t / duration) ** skew
        s = _min_jerk(tau)
        x, y = _bezier(p0, c1, c2, p1, s)
        ex = 0.7 * ex + rng.gauss(0, persona.tremor_px)
        ey = 0.7 * ey + rng.gauss(0, persona.tremor_px)
        fade = min(1.0, 4 * s * (1 - s) + 0.05) * (1 - s)
        pts.append(Point(x + ex * fade, y + ey * fade, t0 + t))
        t += period * rng.uniform(0.93, 1.07)
    pts.append(Point(p1[0], p1[1], t0 + duration))
    return pts


def trajectory(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    target_width: float = 24.0,
    persona: Persona | None = None,
    rng: random.Random | None = None,
) -> list[Point]:
    """Points from ``start`` (excluded) to exactly ``end``, with timestamps."""
    persona = persona or Persona()
    rng = rng or random.Random()
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    if dist < 1.0:
        return [Point(end[0], end[1], 0.0)]

    total = fitts_duration(dist, target_width, persona, rng)
    if dist > 80 and rng.random() < persona.undershoot_rate:
        # primary sub-movement lands short (mostly) or long, then a correction
        ux, uy = (end[0] - start[0]) / dist, (end[1] - start[1]) / dist
        along = dist * rng.uniform(-0.09, 0.05)
        across = rng.gauss(0, 0.02 * dist)
        mid = (end[0] + ux * along - uy * across, end[1] + uy * along + ux * across)
        primary = _submovement(start, mid, total * 0.82, 0.0, persona, rng)
        pause = rng.uniform(0.03, 0.11)
        corr_dist = math.hypot(end[0] - mid[0], end[1] - mid[1])
        corr_dur = max(0.05, fitts_duration(corr_dist, target_width, persona, rng) * 0.8)
        correction = _submovement(mid, end, corr_dur, primary[-1].t + pause, persona, rng)
        return primary + correction
    return _submovement(start, end, total, 0.0, persona, rng)


# log-normal (mu, sigma) in seconds; replaced by values fitted from recordings at train time
DEFAULT_TIMING = {"dwell": [math.log(0.035), 0.9], "hold": [math.log(0.14), 0.17], "pos_jitter": 0.3}


def sensor_model(points: list[Point], hz: int, dpr: float = 1.0, rng: random.Random | None = None,
                 pos_jitter: float = 0.3) -> list[Point]:
    """What a real mouse + OS would actually report for a continuous hand path.

    - the mouse is polled at ``hz`` with small USB timing jitter;
    - the sensor sample moment and the event timestamp don't line up exactly
      (``pos_jitter`` × poll period): this gives real reports their bursty,
      negatively autocorrelated per-report speed;
    - the cursor lives on the device pixel grid (CSS px = device px / dpr);
    - a report is only produced when the cursor actually moves to another
      pixel, so slow phases yield fewer, irregularly spaced events.
    """
    rng = rng or random.Random()
    if len(points) < 2:
        return points
    period = 1.0 / hz
    ts = [p.t for p in points]
    out: list[Point] = []
    last_px: tuple[int, int] | None = None
    k = 1
    j = 0
    end_t = ts[-1]
    while True:
        t = k * period + rng.gauss(0, 0.12 * period)
        if t >= end_t:
            break
        ts_sample = min(max(t + rng.gauss(0, pos_jitter * period), 0.0), end_t)  # when the sensor actually sampled
        j = 0 if ts_sample < ts[j] else j
        while j + 1 < len(ts) and ts[j + 1] < ts_sample:
            j += 1
        a, b = points[j], points[min(j + 1, len(points) - 1)]
        f = 0.0 if b.t == a.t else min(max((ts_sample - a.t) / (b.t - a.t), 0.0), 1.0)
        x, y = a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f
        px = (round(x * dpr), round(y * dpr))
        if px != last_px:
            out.append(Point(px[0] / dpr, px[1] / dpr, max(t, out[-1].t + 1e-4 if out else t)))
            last_px = px
        k += 1
    last = points[-1]
    final = (round(last.x * dpr), round(last.y * dpr))
    if final != last_px:
        out.append(Point(final[0] / dpr, final[1] / dpr, end_t))
    return out


def landing_point(box: dict, persona: Persona | None = None, rng: random.Random | None = None) -> tuple[float, float]:
    """A natural click point inside a bounding box (biased to centre, never on the edge)."""
    persona = persona or Persona()
    rng = rng or random.Random()
    sd = 0.16 / persona.precision

    def axis(lo: float, size: float) -> float:
        f = min(0.8, max(0.2, rng.gauss(0.5, sd)))
        return lo + size * f

    return axis(box["x"], box["width"]), axis(box["y"], box["height"])
