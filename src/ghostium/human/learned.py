"""Learned mouse trajectories (ONNX decoder of the conditional VAE).

Loaded automatically when ``~/.ghostium/models/mouse.onnx`` (or
``GHOSTIUM_MOUSE_MODEL``) exists and ``onnxruntime`` is installed; otherwise
the rule-based model in ``mouse.py`` is used.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
from ..paths import HOME as GHOSTIUM_HOME

DEFAULT_MODEL = GHOSTIUM_HOME / "models" / "mouse.onnx"


class LearnedMouse:
    def __init__(self, model_path: Path | str = DEFAULT_MODEL, *, seed: int | None = None) -> None:
        import onnxruntime as ort

        from .mouse import DEFAULT_TIMING as DEFAULT_PROFILE

        meta = Path(model_path).with_suffix(".json")
        info = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        self.rng = np.random.default_rng(seed)
        self.ar = None
        if info.get("kind") == "ar":  # step-by-step model
            from ..behavior.ar import ARMouse

            self.ar = ARMouse(model_path, seed=seed)
            self.ar.rng = self.rng
        else:
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            self.sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
            self.z_dim = self.sess.get_inputs()[0].shape[1]
        # timing learned from the recordings: pre-click dwell, click hold, sensor jitter
        self.profile = {**DEFAULT_PROFILE, **info.get("profile", {})}

    def trajectory(self, start, end, *, target_width: float = 24.0, hz: int = 125, speed: float = 1.0, temperature: float = 1.0):
        from ..behavior.dataset import condition, decanonicalize

        dist = math.hypot(end[0] - start[0], end[1] - start[1])
        if dist < 1.0:
            return [(float(end[0]), float(end[1]), 0.0)]
        if self.ar is not None:
            from ..behavior.ar import densify

            path = self.ar.steps(start, end, target_width, temperature)
            return densify(path, self.ar.meta["dt_ms"] / 1000.0 / speed)
        z = (self.rng.standard_normal((1, self.z_dim)) * temperature).astype(np.float32)
        c = condition(dist, target_width)[None, :]
        y = self.sess.run(None, {"z": z, "c": c})[0][0]
        path = y[:-1].reshape(-1, 2).copy()
        path[0] = (0.0, 0.0)
        path[-1] = (1.0, 0.0)
        duration = float(np.clip(math.exp(float(y[-1])), 0.06, 4.0)) / speed
        return decanonicalize(path, start, end, duration, hz, self.rng)


_cached: LearnedMouse | None | bool = False


def load_default(seed: int | None = None) -> LearnedMouse | None:
    """The learned model if available, else None (cached per process)."""
    global _cached
    if _cached is False:
        path = Path(os.environ.get("GHOSTIUM_MOUSE_MODEL", DEFAULT_MODEL))
        ar = path.with_name("mouse_ar.onnx")
        if "GHOSTIUM_MOUSE_MODEL" not in os.environ and ar.exists():
            path = ar  # the step-by-step model supersedes the VAE
        try:
            _cached = LearnedMouse(path, seed=seed) if path.exists() else None
        except Exception:  # noqa: BLE001 - onnxruntime missing or bad model: fall back
            _cached = None
    return _cached  # type: ignore[return-value]
