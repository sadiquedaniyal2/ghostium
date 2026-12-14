"""Point-and-click movements from the Boğaziçi University Mouse Dynamics dataset.

Kılıç, Bilge, Bayram, Yüksel. "Bogazici mouse dynamics dataset", Data in Brief
(2021), CC BY 4.0: https://data.mendeley.com/datasets/w6cxr8yc7p/1

Free-living desktop use logged by an OS hook (~100 Hz) as
``client_timestamp,x,y,button,state,window``. A movement here is the classic
*point-and-click* action: the hand rests (no events for a while), moves, and
ends in a left click. Target sizes are not recorded, so movements get a
nominal width; fine-tuning on ``ghostium record`` data teaches the size effect.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from .dataset import Movement

NOMINAL_W = 24.0
REST_MS = 150.0  # this long with no movement = the hand was at rest


def parse_session(path: Path | str, *, min_distance: float = 30.0) -> list[Movement]:
    out: list[Movement] = []
    seg: list[tuple[float, float, float]] = []
    last: tuple[float, float, float] | None = None
    with open(path, encoding="utf-8", errors="replace") as f:
        next(f, None)
        for line in f:
            r = line.rstrip("\n").split(",")
            if len(r) < 5:
                continue
            try:
                t, x, y = float(r[0]) * 1000.0, float(r[1]), float(r[2])
            except ValueError:
                continue
            state, button = r[4], r[3]
            if state == "Move":
                if last is not None and t - last[2] > REST_MS:
                    # new reach starts from where the hand rested, just before it moved
                    seg = [(last[0], last[1], t - 10.0)]
                elif not seg and last is not None:
                    seg = [last]
                seg.append((x, y, t))
                last = (x, y, t)
            elif state == "Pressed" and button == "Left":
                if seg and seg[0][2] < t:
                    seg.append((x, y, t))
                    mv = _movement(seg, min_distance)
                    if mv is not None:
                        out.append(mv)
                seg, last = [], (x, y, t)
            else:  # drag, release, right/middle button: not a reach-to-click
                seg, last = [], (x, y, t)
    return out


def _movement(seg, min_distance) -> Movement | None:
    if len(seg) < 6:
        return None
    pts = np.asarray(seg, dtype=np.float64)
    keep = np.concatenate([[True], np.diff(pts[:, 2]) > 0])  # drop duplicate timestamps
    pts = pts[keep]
    moved = np.linalg.norm(pts[:, :2] - pts[0, :2], axis=1) > 2.0
    if not moved.any() or len(pts) < 6:
        return None
    onset = max(int(np.argmax(moved)) - 1, 0)
    pts = pts[onset:].copy()
    pts[:, 2] -= pts[0, 2]
    dist = float(np.linalg.norm(pts[-1, :2] - pts[0, :2]))
    dur = pts[-1, 2]
    if dist < min_distance or not (80 <= dur <= 4000):
        return None
    if np.max(np.diff(pts[:, 2])) > REST_MS:  # paused mid-way: not one reach
        return None
    path_len = float(np.sum(np.linalg.norm(np.diff(pts[:, :2], axis=0), axis=1)))
    if path_len > 4 * dist:  # wandering / reading, not aiming
        return None
    return Movement(pts, NOMINAL_W, 0.0)


def load_boun(root: Path | str, *, per_user_mb: float = 120.0, log=print) -> dict[str, list[Movement]]:
    """{user: movements}, reading up to ``per_user_mb`` of each user's sessions."""
    root = Path(root)
    users = root / "users" if (root / "users").exists() else root
    result: dict[str, list[Movement]] = {}
    for u in sorted(os.listdir(users), key=lambda s: int("".join(c for c in s if c.isdigit()) or 0)):
        files = []
        for sub in ("training", "internal_tests"):
            d = users / u / sub
            if d.exists():
                files += sorted(d.iterdir(), key=lambda p: -p.stat().st_size if sub == "training" else p.name)
        budget, mv = per_user_mb * 1e6, []
        for f in files:
            if budget <= 0:
                break
            budget -= f.stat().st_size
            mv += parse_session(f)
        result[u] = mv
        log(f"  {u}: {len(mv)} movements")
    log(f"loaded {sum(map(len, result.values()))} movements from {len(result)} users")
    return result
