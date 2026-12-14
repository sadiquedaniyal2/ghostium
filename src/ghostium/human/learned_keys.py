"""Runtime for the learned keystroke model (onnxruntime on CPU, ~40k params).

Get it with ``ghostium models download keys`` (pretrained), or train your own with
``ghostium train-keys``. Trained on the Aalto 136M Keystrokes data: non-commercial use
with attribution only (see ``ghostium.models``).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import numpy as np
from ..paths import HOME as GHOSTIUM_HOME

DEFAULT_PATH = GHOSTIUM_HOME / "models" / "keys.onnx"


class LearnedKeys:
    def __init__(self, model_path: Path | str = DEFAULT_PATH, seed: int | None = None) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self.sess = ort.InferenceSession(str(model_path), opts, providers=["CPUExecutionProvider"])
        meta = json.loads(Path(model_path).with_suffix(".json").read_text(encoding="utf-8"))
        self.code_id = {c: i for i, c in enumerate(meta["codes"])}
        self.rho = meta["rho"]
        self.sentence = meta.get("sentence", {})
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
        # this text's own "state": typed a bit faster/slower and steadier/shakier than average
        zi, zh = self._sentence(zi, "iki"), self._sentence(zh, "hold")
        return (y[:, 0] + np.exp(np.clip(y[:, 1], -4, 1)) * zi, y[:, 2] + np.exp(np.clip(y[:, 3], -4, 1)) * zh)

    def _sentence(self, z: np.ndarray, which: str) -> np.ndarray:
        s = self.sentence.get(which)
        if not s:
            return z
        ls = self.rng.normal(0, s["sd_logscale"]) - s["sd_logscale"] ** 2  # mean-preserving variance
        return self.rng.normal(0, s["sd_mu"]) + s["k"] * math.exp(ls) * z

    def timings(self, keys: list[tuple[str, bool]], style: tuple[float, ...]) -> list[tuple[float, float]]:
        """(delay before press, hold) seconds for a sequence of (DOM code, needs shift)."""
        cid = [self.code_id.get(c, 0) for c, _ in keys]
        ids = np.array([[cid[i - 1] if i else 0, cid[i], cid[i + 1] if i + 1 < len(cid) else 0]
                        for i in range(len(keys))], np.int64)
        flags, pos = [], 0
        for i, (c, s) in enumerate(keys):
            p = keys[i - 1] if i else ("<s>", False)
            flags.append([float(p[1]), float(s), float(p[0] == "Space"), min(pos, 8) / 8])
            pos = 0 if c == "Space" else pos + 1
        flags = np.array(flags, np.float32)
        iki, hold = self.sample(ids, flags, style)
        return [(float(np.exp(a)), float(np.exp(b))) for a, b in zip(iki, hold)]

    def shift_timing(self) -> tuple[float, float]:
        """(Shift pressed this long before the key, released this long after the key's release)."""
        return float(self.rng.choice(self.shift_lead)), float(self.rng.choice(self.shift_lag))


def load_default(seed: int | None = None) -> LearnedKeys | None:
    custom = os.environ.get("GHOSTIUM_KEYS_MODEL")
    path = Path(custom or DEFAULT_PATH)
    if not custom and not (path.exists() and path.with_suffix(".json").exists()):
        from ..models import ensure

        ensure("keys")  # first use: fetch the pretrained model once (GHOSTIUM_MODELS=off disables)
    if not path.exists() or not path.with_suffix(".json").exists():
        return None
    try:
        return LearnedKeys(path, seed)
    except ImportError:
        return None
