"""Step-by-step (autoregressive) mouse movement model.

Every 10 ms a GRU looks at the last step, the vector still to go, the elapsed
time, the total distance and the target size, and outputs a *mixture* of
2-D Gaussians for the next pixel step plus the chance that the hand is now on
the target. Sampling from a mixture (instead of regressing the average path)
keeps what averaging destroys: micro-pauses, corrections, overshoots, jerk.
This is the approach of Graves' handwriting generator, applied to pointing.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .dataset import Movement
from ..paths import HOME as GHOSTIUM_HOME

DT_MS = 10.0     # model step: 100 Hz (the pretraining data's native rate)
STEP_SCALE = 10.0  # px per unit for steps
REM_SCALE = 200.0  # px per unit for the remaining vector
K = 12           # mixture components
NIN = 9
MAX_STEPS = 450
MODEL_DIR = GHOSTIUM_HOME / "models"


def _torch():
    import torch

    return torch


# --------------------------------------------------------------------- data
def to_steps(m: Movement) -> np.ndarray | None:
    """(n, 2) pixel steps on a 10 ms clock (screen frame), ending on the click point."""
    p = m.points
    dur = p[-1, 2]
    t = np.arange(0.0, dur, DT_MS)
    if len(t) < 3:
        return None
    t = np.append(t, dur)  # last step lands exactly on the click
    xy = np.stack([np.interp(t, p[:, 2], p[:, 0]), np.interp(t, p[:, 2], p[:, 1])], 1)
    xy = np.round(xy)  # devices report whole pixels
    xy[-1] = p[-1, :2]
    if len(xy) - 1 > MAX_STEPS:
        return None
    return np.diff(xy, axis=0)


def features(steps: np.ndarray, start_rem: np.ndarray, target_w: float) -> np.ndarray:
    """Model inputs for every step given the previous steps (teacher forcing)."""
    n = len(steps)
    prev = np.vstack([[0.0, 0.0], steps[:-1]])
    pos = np.vstack([[0.0, 0.0], np.cumsum(steps, 0)[:-1]])
    rem = start_rem[None, :] - pos
    dist0 = float(np.hypot(*start_rem))
    return _feat(prev, rem, np.arange(n) * DT_MS / 1000.0, dist0, target_w)


def _feat(prev, rem, elapsed, dist0, w) -> np.ndarray:
    n = len(prev)
    r = np.hypot(rem[:, 0], rem[:, 1])
    return np.column_stack([
        prev / STEP_SCALE, rem / REM_SCALE, np.log1p(r) / 5.0, elapsed,
        np.full(n, math.log(max(dist0, 1.0)) / 5.0), np.full(n, math.log(max(w, 2.0)) / 3.0),
        (np.arange(n) == 0).astype(np.float64) if n > 1 else np.ones(n),
    ]).astype(np.float32)


def frame(rem0: np.ndarray) -> np.ndarray:
    """Rotation into the movement frame: the target is always straight ahead (+x)."""
    d = float(np.hypot(*rem0))
    e1 = rem0 / d
    return np.array([e1, [-e1[1], e1[0]]])


def build_sequences(movements: list[Movement]) -> list[tuple[np.ndarray, np.ndarray]]:
    out = []
    for m in movements:
        s = to_steps(m)
        if s is None:
            continue
        rem0 = m.points[-1, :2] - m.points[0, :2]
        R = frame(rem0)
        s = s @ R.T  # steps in the movement frame (still pixels)
        out.append((features(s, np.array([np.hypot(*rem0), 0.0]), m.target_w), s.astype(np.float32)))
    return out


# -------------------------------------------------------------------- model
def build_model(hidden: int = 384):
    torch = _torch()
    nn = torch.nn

    class StepNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.inp = nn.Sequential(nn.Linear(NIN, hidden), nn.SiLU())
            self.gru = nn.GRU(hidden, hidden, num_layers=2, batch_first=True)
            self.out = nn.Linear(hidden, K * 6 + 1)  # pi, mu(2), log sigma(2), rho per component; end logit

        def forward(self, x, h=None):
            y, h = self.gru(self.inp(x), h)
            return self.out(y), h

    return StepNet()


def _split(o):
    torch = _torch()
    logit_pi = o[..., :K]
    mu = o[..., K:3 * K].unflatten(-1, (K, 2))
    ls = o[..., 3 * K:5 * K].unflatten(-1, (K, 2)).clamp(-5, 3)
    rho = torch.tanh(o[..., 5 * K:6 * K]) * 0.98
    end = o[..., 6 * K]
    return logit_pi, mu, ls, rho, end


def _nll(o, y, end_t, mask):
    torch = _torch()
    logit_pi, mu, ls, rho, end = _split(o)
    z = (y.unsqueeze(-2) - mu) / ls.exp()
    q = 1 - rho * rho
    logn = -(z[..., 0] ** 2 - 2 * rho * z[..., 0] * z[..., 1] + z[..., 1] ** 2) / (2 * q) \
        - ls.sum(-1) - 0.5 * torch.log(q) - math.log(2 * math.pi)
    lp = torch.logsumexp(torch.log_softmax(logit_pi, -1) + logn, -1)
    le = torch.nn.functional.binary_cross_entropy_with_logits(end, end_t, reduction="none")
    return ((-lp + le) * mask).sum() / mask.sum()


def _batches(seqs, bs, rng, dev):
    torch = _torch()
    order = np.argsort([len(s[1]) for s in seqs])
    chunks = [order[i:i + bs] for i in range(0, len(order), bs)]
    rng.shuffle(chunks)
    for idx in chunks:
        L = max(len(seqs[i][1]) for i in idx)
        X = np.zeros((len(idx), L, NIN), np.float32)
        Y = np.zeros((len(idx), L, 2), np.float32)
        E = np.zeros((len(idx), L), np.float32)
        M = np.zeros((len(idx), L), np.float32)
        for j, i in enumerate(idx):
            f, s = seqs[i]
            n = len(s)
            X[j, :n], Y[j, :n], M[j, :n] = f, s, 1.0
            E[j, n - 1] = 1.0
        # dequantize integer pixel steps so the density cannot collapse onto them
        Y = (Y + rng.uniform(-0.5, 0.5, Y.shape).astype(np.float32)) / STEP_SCALE
        yield (torch.tensor(a, device=dev) for a in (X, Y, E, M))


def train_ar(pretrain: list[Movement], finetune: list[Movement] | None = None, *, epochs: int = 12,
             ft_epochs: int = 60, out: Path = MODEL_DIR, seed: int = 0, log=print) -> Path:
    torch = _torch()
    torch.manual_seed(seed)
    rng = np.random.default_rng(seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    pre = build_sequences(pretrain)
    val = [pre[i] for i in rng.permutation(len(pre))[:2000]]
    model = build_model().to(dev)
    log(f"step model: {sum(p.numel() for p in model.parameters())/1e6:.2f}M params, {len(pre)} sequences, {sum(len(s[1]) for s in pre):,} steps ({dev})")

    def run(seqs, n_ep, lr, replay=None, tag="epoch"):
        opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-5)
        steps = n_ep * math.ceil(len(seqs) / 256)
        sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=max(steps, 1))
        for ep in range(n_ep):
            model.train()
            tot = cnt = 0.0
            data = seqs if replay is None else seqs + [replay[i] for i in rng.integers(0, len(replay), len(seqs))]
            for X, Y, E, M in _batches(data, 256, rng, dev):
                o, _ = model(X)
                loss = _nll(o, Y, E, M)
                opt.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                opt.step()
                if sched.last_epoch < steps - 1:
                    sched.step()
                tot += loss.item()
                cnt += 1
            model.eval()
            with torch.no_grad():
                vl = np.mean([_nll(model(X)[0], Y, E, M).item() for X, Y, E, M in _batches(val, 256, rng, dev)])
            if ep % max(1, n_ep // 6) == 0 or ep == n_ep - 1:
                log(f"  {tag} {ep:3d}  train {tot / cnt:.4f}  held-out {vl:.4f}")

    run(pre, epochs, 2e-3)
    if finetune:
        ft = build_sequences(finetune)
        log(f"fine-tuning on {len(ft)} of your movements (with replay)")
        run(ft, ft_epochs, 2e-4, replay=pre, tag="ft-epoch")
    return export(model.cpu().eval(), out, {"pretrain": len(pre), "finetune": len(finetune or [])})


def export(model, out: Path, info: dict) -> Path:
    torch = _torch()

    class Step(torch.nn.Module):
        def __init__(self, m):
            super().__init__()
            self.m = m

        def forward(self, x, h):
            o, h2 = self.m(x, h)
            return o, h2

    out.mkdir(parents=True, exist_ok=True)
    path = out / "mouse_ar.onnx"
    H = model.gru.hidden_size
    torch.onnx.export(Step(model), (torch.zeros(1, 1, NIN), torch.zeros(2, 1, H)), str(path),
                      input_names=["x", "h"], output_names=["o", "h_out"], opset_version=17, dynamo=False)
    meta = {"kind": "ar", "dt_ms": DT_MS, "K": K, "hidden": H, "layers": 2, "step_scale": STEP_SCALE,
            "rem_scale": REM_SCALE, **info}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return path


# ------------------------------------------------------------------ runtime
class ARMouse:
    """Generates a movement step by step with the exported ONNX step model."""

    def __init__(self, path: Path | str, seed: int | None = None) -> None:
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        self.sess = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.meta = json.loads(Path(path).with_suffix(".json").read_text(encoding="utf-8"))
        self.rng = np.random.default_rng(seed)
        self.quantize = bool(self.meta.get("quantize", True))
        # sampling temperature that best matched held-out people (1.0 = raw model)
        self.base_temperature = float(self.meta.get("temperature", 0.85))

    def steps(self, start, end, target_w: float, temperature: float = 1.0) -> np.ndarray:
        """(n+1, 2) positions on the 10 ms clock, from ``start`` to exactly ``end``."""
        temperature *= self.base_temperature
        start, end = np.asarray(start, float), np.asarray(end, float)
        rem0 = end - start
        dist0 = float(np.hypot(*rem0))
        R = frame(rem0)
        h = np.zeros((self.meta["layers"], 1, self.meta["hidden"]), np.float32)
        pos = np.round(start) if self.quantize else start.copy()
        prev = np.zeros(2)  # previous step, movement frame
        out = [pos.copy()]
        tol = max(2.0, target_w / 2.0)
        peak = 0.0
        for k in range(MAX_STEPS):
            rem = R @ (end - pos)
            r = float(np.hypot(*rem))
            speed = float(np.hypot(*prev))
            # people click once they are on the target and have slowed down
            if r <= 1.5 or (r <= tol and k > 2 and speed <= 0.3 * peak):
                out.append(end.copy())
                break
            x = _feat(prev[None], rem[None], np.array([k * DT_MS / 1000.0]), dist0, target_w)
            x[0, -1] = 1.0 if k == 0 else 0.0
            o, h = self.sess.run(None, {"x": x[None], "h": h})
            o = o[0, 0].astype(np.float64)
            logit_pi, mu = o[:K], o[K:3 * K].reshape(K, 2)
            ls, rho = np.clip(o[3 * K:5 * K].reshape(K, 2), -5, 3), np.tanh(o[5 * K:6 * K]) * 0.98
            p_end = 1.0 / (1.0 + math.exp(-o[6 * K]))
            if self.rng.random() < p_end and np.hypot(*rem) <= tol:
                out.append(end.copy())  # the hand is on the target: click lands here
                break
            pi = np.exp(logit_pi / temperature - np.max(logit_pi / temperature))
            c = self.rng.choice(K, p=pi / pi.sum())
            s = np.exp(ls[c]) * temperature
            e1, e2 = self.rng.standard_normal(2)
            step = mu[c] + s * np.array([e1, rho[c] * e1 + math.sqrt(1 - rho[c] ** 2) * e2])
            step = step * STEP_SCALE
            if self.quantize:
                # the model was trained on whole-pixel steps plus +-0.5 px noise; rounding
                # undoes that noise, so a resting hand gives exactly zero like a real mouse
                step = R @ np.round(R.T @ step)
            prev = step
            peak = max(peak, float(np.hypot(*step)))
            pos = pos + R.T @ step
            out.append(pos.copy())
        else:
            out.append(end.copy())
        path = np.array(out)
        # distribute any final mismatch over the last few steps (no teleport at the end)
        miss = end - path[-2] if len(path) > 2 else np.zeros(2)
        if np.hypot(*miss) > tol and len(path) > 4:
            w = np.linspace(0, 1, 4)[:, None]
            path[-5:-1] += w * miss
        path[-1] = end
        return path


def densify(path: np.ndarray, dt_s: float, step_s: float = 0.001) -> list[tuple[float, float, float]]:
    """Catmull-Rom through the 10 ms points so high-rate sampling sees smooth motion."""
    n = len(path)
    if n < 3:
        return [(float(x), float(y), i * dt_s) for i, (x, y) in enumerate(path)]
    P = np.vstack([path[0], path, path[-1]])
    out = []
    per = max(1, int(round(dt_s / step_s)))
    for i in range(n - 1):
        p0, p1, p2, p3 = P[i], P[i + 1], P[i + 2], P[i + 3]
        for j in range(per):
            u = j / per
            u2, u3 = u * u, u * u * u
            q = 0.5 * ((2 * p1) + (-p0 + p2) * u + (2 * p0 - 5 * p1 + 4 * p2 - p3) * u2 + (-p0 + 3 * p1 - 3 * p2 + p3) * u3)
            out.append((float(q[0]), float(q[1]), (i + u) * dt_s))
    out.append((float(path[-1, 0]), float(path[-1, 1]), (n - 1) * dt_s))
    return out
