"""Kinematic features of a pointer movement (what behavioral detectors measure).

Inspired by BeCAPTCHA-Mouse style feature sets: velocity/acceleration/jerk
profiles, curvature, sub-movements, pauses, timing regularity.
"""

from __future__ import annotations

import numpy as np

FEATURE_NAMES = [
    "log_duration", "log_distance", "efficiency", "max_dev", "mean_v", "max_v", "std_v",
    "t_peak_v", "mean_a", "max_a", "mean_jerk", "n_submoves", "pause_frac", "final_frac",
    "dt_mean", "dt_std", "dt_cv", "dir_changes", "curv_mean", "curv_std", "overshoot", "n_points",
]


def features(points: np.ndarray) -> np.ndarray:
    """``points``: (n, 3) array of x, y, t (ms)."""
    p = np.asarray(points, dtype=np.float64)
    xy, t = p[:, :2], p[:, 2]
    dt = np.diff(t)
    dt[dt <= 0] = 1e-3
    seg = np.diff(xy, axis=0)
    seglen = np.linalg.norm(seg, axis=1)
    path = seglen.sum() + 1e-9
    d = xy[-1] - xy[0]
    dist = float(np.linalg.norm(d)) + 1e-9
    dur = t[-1] - t[0] + 1e-9

    e1 = d / dist
    e2 = np.array([-e1[1], e1[0]])
    rel = xy - xy[0]
    along = rel @ e1
    perp = rel @ e2

    v = seglen / dt
    tv = t[1:] - t[0]
    a = np.diff(v) / dt[1:] if len(v) > 1 else np.zeros(1)
    j = np.diff(a) / dt[2:] if len(a) > 1 else np.zeros(1)

    # sub-movements: local minima of (smoothed) speed below 40% of peak
    vs = np.convolve(v, np.ones(3) / 3, mode="same") if len(v) >= 3 else v
    vmax = vs.max() if len(vs) else 0.0
    minima = 0
    for i in range(1, len(vs) - 1):
        if vs[i] < vs[i - 1] and vs[i] <= vs[i + 1] and vs[i] < 0.4 * vmax:
            minima += 1

    pause_frac = float(dt[seglen < 0.5].sum() / dur)
    final_frac = float(((t > t[0] + 0.0) & (along >= 0.9 * dist)).sum() / max(len(t), 1))

    ang = np.arctan2(seg[:, 1], seg[:, 0])
    dang = np.abs(np.angle(np.exp(1j * np.diff(ang)))) if len(ang) > 1 else np.zeros(1)
    curv = dang / (seglen[1:] + 1e-6) if len(seglen) > 1 else np.zeros(1)

    return np.array([
        np.log(dur / 1000.0), np.log(dist), dist / path, np.abs(perp).max() / dist,
        v.mean(), v.max(), v.std(), tv[int(np.argmax(v))] / dur if len(v) else 0.0,
        np.abs(a).mean(), np.abs(a).max(), np.abs(j).mean(), float(minima), pause_frac, final_frac,
        dt.mean(), dt.std(), dt.std() / (dt.mean() + 1e-9), float((dang > 0.5).sum()),
        np.clip(curv, 0, 10).mean(), np.clip(curv, 0, 10).std(), max(along.max() - dist, 0.0) / dist, float(len(t)),
    ])


def feature_matrix(paths: list[np.ndarray]) -> np.ndarray:
    return np.stack([features(p) for p in paths])
