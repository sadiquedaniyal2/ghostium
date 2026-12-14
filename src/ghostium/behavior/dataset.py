"""Turn recorder sessions into training samples.

A *movement* is the pointer path from where the hand rests when a target
appears to the click on it. Each is stored as raw ``(x, y, t)`` points plus a
canonical form used by the model: rotated/scaled so the path goes from (0,0)
to (1,0), resampled at ``T`` evenly spaced moments of the movement's duration.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from ..paths import HOME as GHOSTIUM_HOME

T = 48  # canonical resolution (samples per movement)
DATA_DIR = GHOSTIUM_HOME / "data"


@dataclass
class Movement:
    points: np.ndarray        # (n, 3): x, y, t (ms), t starts at 0 = movement onset
    target_w: float           # min(target width, height) in CSS px
    reaction_ms: float        # target shown -> movement onset

    @property
    def start(self) -> np.ndarray:
        return self.points[0, :2]

    @property
    def end(self) -> np.ndarray:
        return self.points[-1, :2]

    @property
    def distance(self) -> float:
        return float(np.linalg.norm(self.end - self.start))

    @property
    def duration_ms(self) -> float:
        return float(self.points[-1, 2] - self.points[0, 2])


@dataclass
class Keystroke:
    code: str
    down: float
    up: float | None


def load_events(data_dir: Path = DATA_DIR) -> list[list[dict]]:
    """Return one sorted event list per recorded session."""
    sessions: dict[str, list[dict]] = {}
    for f in sorted(Path(data_dir).glob("*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            batch = json.loads(line)
            sessions.setdefault(batch["session"], []).extend(batch["events"])
    return [sorted(ev, key=lambda e: e["t"]) for ev in sessions.values()]


def extract_movements(events: list[dict], *, min_distance: float = 30.0) -> list[Movement]:
    out: list[Movement] = []
    last_pos: tuple[float, float] | None = None
    target: dict | None = None
    seg: list[tuple[float, float, float]] = []
    for e in events:
        k = e["k"]
        if k == "m":
            if e.get("p", "mouse") != "mouse":
                continue
            last_pos = (e["x"], e["y"])
            if target is not None:
                seg.append((e["x"], e["y"], e["t"]))
        elif k == "target":
            target = e
            seg = [(last_pos[0], last_pos[1], e["t"])] if last_pos else []
        elif k == "d" and target is not None:
            seg.append((e["x"], e["y"], e["t"]))
            mv = _make_movement(seg, target, min_distance)
            if mv is not None:
                out.append(mv)
            target, seg = None, []
            last_pos = (e["x"], e["y"])
    return out


def _make_movement(seg, target, min_distance) -> Movement | None:
    if len(seg) < 4:
        return None
    pts = np.asarray(seg, dtype=np.float64)
    start = pts[0, :2]
    moved = np.linalg.norm(pts[:, :2] - start, axis=1) > 2.0
    if not moved.any():
        return None
    onset = max(int(np.argmax(moved)) - 1, 0)
    reaction = float(pts[onset, 2] - target["t"])
    pts = pts[onset:].copy()
    pts[:, 2] -= pts[0, 2]
    dist = float(np.linalg.norm(pts[-1, :2] - pts[0, :2]))
    dur = pts[-1, 2]
    if dist < min_distance or not (60 <= dur <= 4000) or not (0 <= reaction <= 3000):
        return None  # distracted / not a reaching movement
    return Movement(pts, float(min(target["w"], target["h"])), reaction)


def extract_keystrokes(events: list[dict]) -> list[Keystroke]:
    down: dict[str, Keystroke] = {}
    out: list[Keystroke] = []
    for e in events:
        if e["k"] == "kd" and not e.get("r"):
            ks = Keystroke(e["code"], e["t"], None)
            down[e["code"]] = ks
            out.append(ks)
        elif e["k"] == "ku" and e["code"] in down:
            down.pop(e["code"]).up = e["t"]
    return out


# ------------------------------------------------------------------ canonical
def canonicalize(mv: Movement, steps: int = T) -> np.ndarray:
    """(steps, 2) path in the movement frame: start (0,0) → end (1,0), even time steps."""
    p = mv.points
    d = p[-1, :2] - p[0, :2]
    dist = float(np.linalg.norm(d))
    e1 = d / dist
    e2 = np.array([-e1[1], e1[0]])
    rel = p[:, :2] - p[0, :2]
    u = rel @ e1 / dist
    v = rel @ e2 / dist
    tau = p[:, 2] / p[-1, 2]
    grid = np.linspace(0.0, 1.0, steps)
    return np.stack([np.interp(grid, tau, u), np.interp(grid, tau, v)], axis=1)


def condition(distance: float, target_w: float) -> np.ndarray:
    return np.array([math.log(max(distance, 1.0)), math.log(max(target_w, 2.0))], dtype=np.float32)


def to_arrays(movements: list[Movement]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """X: (n, T*2) canonical paths; C: (n, 2) conditions; Y: (n,) log duration (s)."""
    X = np.stack([canonicalize(m).reshape(-1) for m in movements]).astype(np.float32)
    C = np.stack([condition(m.distance, m.target_w) for m in movements]).astype(np.float32)
    Y = np.array([math.log(m.duration_ms / 1000.0) for m in movements], dtype=np.float32)
    return X, C, Y


def decanonicalize(path: np.ndarray, start, end, duration_s: float, hz: int, rng: np.random.Generator) -> list[tuple[float, float, float]]:
    """Map a canonical path back to screen space and sample it at the display rate."""
    start = np.asarray(start, dtype=np.float64)
    end = np.asarray(end, dtype=np.float64)
    d = end - start
    dist = float(np.linalg.norm(d))
    if dist < 1e-6:
        return [(float(end[0]), float(end[1]), 0.0)]
    e1 = d / dist
    e2 = np.array([-e1[1], e1[0]])
    grid = np.linspace(0.0, 1.0, len(path))
    out: list[tuple[float, float, float]] = []
    period = 1.0 / hz
    t = period * rng.uniform(0.3, 1.0)
    while t < duration_s:
        tau = t / duration_s
        u = np.interp(tau, grid, path[:, 0])
        v = np.interp(tau, grid, path[:, 1])
        pt = start + (u * e1 + v * e2) * dist
        out.append((float(pt[0]), float(pt[1]), t))
        t += period * rng.uniform(0.93, 1.07)
    out.append((float(end[0]), float(end[1]), duration_s))
    return out
