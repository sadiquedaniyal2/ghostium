"""Runtime for the learned keystroke model (onnxruntime on CPU, ~40k params).

Train it with ``ghostium train-keys`` (uses the Aalto 136M Keystrokes data,
which is licensed for non-commercial use: the weights stay on your machine).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np

DEFAULT_PATH = Path.home() / ".ghostium" / "models" / "keys.onnx"


class LearnedKeys:
    def __init__(self, model_path: Path | str = DEFAULT_PATH, seed: int | None = None) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self.sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        meta = json.loads(Path(model_path).with_suffix(".json").read_text(encoding="utf-8"))
        self.code_id = {c: i for i, c in enumerate(meta["codes"])}
        self.rho = meta["rho"]
        self.styles = np.array(meta["styles"], np.float32)
        self.shift_lead = np.array(meta["shift_lead_ms"]) / 1000
        self.shift_lag = np.array(meta["shift_lag_ms"]) / 1000
        self.rng = np.random.default_rng(seed)

    def style_for(self, wpm: float) -> tuple[float, ...]:
        """A real typist's style (speed, hold length, consistency) near the requested speed."""
        want = math.log(60.0 / (wpm * 5.0))
        near = np.argsort(np.abs(self.styles[:, 0] - want))[:40]
        s = self.styles[self.rng.choice(near)]
        return (want, *map(float, s[1:]))

    def _ar(self, r: float, n: int) -> np.ndarray:
        e = self.rng.standard_normal(n)
        z = np.empty(n)
        z[0] = e[0]
        for i in range(1, n):
            z[i] = r * z[i - 1] + math.sqrt(max(1 - r * r, 0.0)) * e[i]
        return z

    def sample(self, ids: np.ndarray, flags: np.ndarray, cond: tuple[float, ...]) -> tuple[np.ndarray, np.ndarray]:
        """log IKI and log hold (seconds) per (prev, cur) key pair: correlated, with AR(1) rhythm."""
        feats = np.concatenate([flags.astype(np.float32), np.tile(np.array(cond, np.float32), (len(ids), 1))], 1)
        y = self.sess.run(None, {"ids": ids.astype(np.int64), "feats": feats})[0]
        zi = self._ar(self.rho[0], len(ids))
        r = np.tanh(y[:, 4]) * 0.95
        zh = r * zi + np.sqrt(1 - r * r) * self._ar(self.rho[1], len(ids))
        return (y[:, 0] + np.exp(np.clip(y[:, 1], -4, 1)) * zi, y[:, 2] + np.exp(np.clip(y[:, 3], -4, 1)) * zh)

    def timings(self, keys: list[tuple[str, bool]], style: tuple[float, ...]) -> list[tuple[float, float]]:
        """(delay before press, hold) seconds for a sequence of (DOM code, needs shift)."""
        ids = np.array([[self.code_id.get(p[0], 0) if i else 0, self.code_id.get(c, 0)]
                        for i, (p, (c, _)) in enumerate(zip([("<s>", False)] + keys[:-1], keys))], np.int64)
        flags = np.array([[float(p[1]), float(s), float(p[0] == "Space")]
                          for p, (_, s) in zip([("<s>", False)] + keys[:-1], keys)], np.float32)
        iki, hold = self.sample(ids, flags, style)
        return [(float(np.exp(a)), float(np.exp(b))) for a, b in zip(iki, hold)]

    def shift_timing(self) -> tuple[float, float]:
        """(Shift pressed this long before the key, released this long after the key's release)."""
        return float(self.rng.choice(self.shift_lead)), float(self.rng.choice(self.shift_lag))


def load_default(seed: int | None = None) -> LearnedKeys | None:
    path = Path(os.environ.get("GHOSTIUM_KEYS_MODEL", DEFAULT_PATH))
    if not path.exists() or not path.with_suffix(".json").exists():
        return None
    try:
        return LearnedKeys(path, seed)
    except ImportError:
        return None
