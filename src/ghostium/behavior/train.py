"""Train the movement generator (conditional VAE) and the bot/human discriminator.

    ghostium train            # uses ~/.ghostium/data, exports ~/.ghostium/models/mouse.onnx
    ghostium eval-behavior    # how well a detector separates human vs generated movement

The generator is tiny (~0.3M parameters): trains in minutes on a GPU (or CPU)
and runs in well under a millisecond per movement on CPU via ONNX Runtime.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

from .dataset import DATA_DIR, T, Movement, condition, decanonicalize, extract_movements, load_events, to_arrays
from .features import FEATURE_NAMES, feature_matrix

MODEL_DIR = Path.home() / ".ghostium" / "models"
Z = 16


def _torch():
    try:
        import torch
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("training needs PyTorch: pip install torch") from e
    return torch


# ------------------------------------------------------------------- generator
def build_cvae(cdim: int = 2, hidden: int = 256):
    torch = _torch()
    nn = torch.nn
    xdim = T * 2 + 1

    class CVAE(nn.Module):
        def __init__(self):
            super().__init__()
            self.enc = nn.Sequential(nn.Linear(xdim + cdim, hidden), nn.SiLU(), nn.Linear(hidden, hidden), nn.SiLU())
            self.mu = nn.Linear(hidden, Z)
            self.logvar = nn.Linear(hidden, Z)
            self.dec = nn.Sequential(
                nn.Linear(Z + cdim, hidden), nn.SiLU(), nn.Linear(hidden, hidden), nn.SiLU(), nn.Linear(hidden, xdim)
            )

        def forward(self, x, c):
            h = self.enc(torch.cat([x, c], 1))
            mu, logvar = self.mu(h), self.logvar(h).clamp(-8, 8)
            z = mu + torch.randn_like(mu) * torch.exp(0.5 * logvar)
            return self.dec(torch.cat([z, c], 1)), mu, logvar

    return CVAE()


class _Norm:
    def __init__(self, a: np.ndarray):
        self.mean = a.mean(0)
        self.std = a.std(0) + 1e-6

    def fwd(self, a):
        return (a - self.mean) / self.std


def train_generator(movements: list[Movement], *, epochs: int = 400, out: Path = MODEL_DIR, seed: int = 0, log=print) -> Path:
    torch = _torch()
    torch.manual_seed(seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    X, C, Y = to_arrays(movements)
    XY = np.concatenate([X, Y[:, None]], 1)
    nx, nc = _Norm(XY), _Norm(C)
    xt = torch.tensor(nx.fwd(XY), dtype=torch.float32, device=dev)
    ct = torch.tensor(nc.fwd(C), dtype=torch.float32, device=dev)

    model = build_cvae().to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
    n = len(xt)
    bs = min(256, n)
    log(f"training generator on {n} movements ({dev}), {sum(p.numel() for p in model.parameters())/1e6:.2f}M params")
    for ep in range(epochs):
        perm = torch.randperm(n, device=dev)
        beta = min(1.0, ep / (epochs * 0.3)) * 0.5  # KL warm-up
        tot = 0.0
        for i in range(0, n, bs):
            idx = perm[i:i + bs]
            rec, mu, logvar = model(xt[idx], ct[idx])
            rl = ((rec - xt[idx]) ** 2).mean()
            kl = (-0.5 * (1 + logvar - mu.pow(2) - logvar.exp())).mean()
            loss = rl + beta * kl
            opt.zero_grad()
            loss.backward()
            opt.step()
            tot += loss.item() * len(idx)
        if ep % 50 == 0 or ep == epochs - 1:
            log(f"  epoch {ep:4d}  loss {tot / n:.4f}")

    # export only the decoder, with normalization baked in: (z, c_raw) -> (path, log_duration)
    nn = torch.nn
    xm, xs = (torch.tensor(a, dtype=torch.float32) for a in (nx.mean, nx.std))
    cm, cs = (torch.tensor(a, dtype=torch.float32) for a in (nc.mean, nc.std))

    class Decoder(nn.Module):
        def __init__(self, dec):
            super().__init__()
            self.dec = dec
            self.register_buffer("xm", xm)
            self.register_buffer("xs", xs)
            self.register_buffer("cm", cm)
            self.register_buffer("cs", cs)

        def forward(self, z, c):
            y = self.dec(torch.cat([z, (c - self.cm) / self.cs], 1)) * self.xs + self.xm
            return y

    dec = Decoder(model.dec.cpu()).eval()
    out.mkdir(parents=True, exist_ok=True)
    path = out / "mouse.onnx"
    torch.onnx.export(dec, (torch.zeros(1, Z), torch.zeros(1, 2)), str(path), input_names=["z", "c"], output_names=["y"],
                      dynamic_axes={"z": {0: "n"}, "c": {0: "n"}, "y": {0: "n"}}, opset_version=17, dynamo=False)
    (out / "mouse.json").write_text(json.dumps({"T": T, "Z": Z, "movements": n, "epochs": epochs}), encoding="utf-8")
    log(f"exported {path}")
    return path


# --------------------------------------------------------------- discriminator
def auc(scores: np.ndarray, labels: np.ndarray) -> float:
    order = np.argsort(scores)
    ranks = np.empty(len(scores))
    ranks[order] = np.arange(1, len(scores) + 1)
    pos = labels == 1
    n1, n0 = pos.sum(), (~pos).sum()
    return float((ranks[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))


def discriminate(human: list[np.ndarray], bot: list[np.ndarray], *, folds: int = 5, seed: int = 0) -> dict:
    """Cross-validated AUC of an MLP detector separating bot (1) from human (0).

    0.5 = indistinguishable (perfect), 1.0 = trivially detected.
    """
    torch = _torch()
    rng = np.random.default_rng(seed)
    F = np.concatenate([feature_matrix(human), feature_matrix(bot)])
    L = np.concatenate([np.zeros(len(human)), np.ones(len(bot))])
    F = np.nan_to_num(F, nan=0.0, posinf=1e6, neginf=-1e6)
    idx = rng.permutation(len(F))
    F, L = F[idx], L[idx]
    scores = np.zeros(len(F))
    for k in range(folds):
        test = np.arange(len(F)) % folds == k
        norm = _Norm(F[~test])
        xtr = torch.tensor(norm.fwd(F[~test]), dtype=torch.float32)
        ytr = torch.tensor(L[~test], dtype=torch.float32)
        torch.manual_seed(seed + k)
        net = torch.nn.Sequential(torch.nn.Linear(F.shape[1], 64), torch.nn.ReLU(), torch.nn.Linear(64, 64), torch.nn.ReLU(), torch.nn.Linear(64, 1))
        opt = torch.optim.Adam(net.parameters(), lr=3e-3, weight_decay=1e-4)
        for _ in range(300):
            loss = torch.nn.functional.binary_cross_entropy_with_logits(net(xtr).squeeze(1), ytr)
            opt.zero_grad()
            loss.backward()
            opt.step()
        with torch.no_grad():
            scores[test] = net(torch.tensor(norm.fwd(F[test]), dtype=torch.float32)).squeeze(1).numpy()
    # which single features give it away most (univariate AUC distance from 0.5)
    tells = sorted(((abs(auc(F[:, i], L) - 0.5), FEATURE_NAMES[i]) for i in range(F.shape[1])), reverse=True)[:5]
    return {"auc": auc(scores, L), "n_human": len(human), "n_bot": len(bot), "top_tells": [(n, round(0.5 + d, 3)) for d, n in tells]}


# ------------------------------------------------------------------ evaluation
def _rule_paths(movements: list[Movement], hz: int, seed: int) -> list[np.ndarray]:
    import random

    from ..human.mouse import trajectory
    from ..human.persona import Persona

    rng = random.Random(seed)
    out = []
    for m in movements:
        pts = trajectory(tuple(m.start), tuple(m.end), target_width=m.target_w, persona=Persona(hz=hz), rng=rng)
        arr = np.array([[m.start[0], m.start[1], 0.0]] + [[p.x, p.y, p.t * 1000] for p in pts])
        out.append(arr)
    return out


def _learned_paths(movements: list[Movement], hz: int, seed: int, model: Path) -> list[np.ndarray]:
    from ..human.learned import LearnedMouse

    lm = LearnedMouse(model, seed=seed)
    out = []
    for m in movements:
        pts = lm.trajectory(tuple(m.start), tuple(m.end), target_width=m.target_w, hz=hz)
        out.append(np.array([[m.start[0], m.start[1], 0.0]] + [[x, y, t * 1000] for x, y, t in pts]))
    return out


def estimate_hz(movements: list[Movement]) -> int:
    dts = np.concatenate([np.diff(m.points[:, 2]) for m in movements])
    dts = dts[dts > 0.2]
    return int(round(1000.0 / float(np.median(dts)))) if len(dts) else 125


def evaluate(data_dir: Path = DATA_DIR, model: Path | None = None, log=print) -> dict:
    movements = [m for ev in load_events(data_dir) for m in extract_movements(ev)]
    if len(movements) < 50:
        raise RuntimeError(f"need at least 50 recorded movements, found {len(movements)} (run: ghostium record)")
    hz = estimate_hz(movements)
    human = [m.points for m in movements]
    res = {"movements": len(movements), "human_report_hz": hz,
           "rule_based": discriminate(human, _rule_paths(movements, hz, 1))}
    model = model or (MODEL_DIR / "mouse.onnx")
    if model.exists():
        res["learned"] = discriminate(human, _learned_paths(movements, hz, 2, model))
    return res


def train(data_dir: Path = DATA_DIR, epochs: int = 400, log=print) -> dict:
    movements = [m for ev in load_events(data_dir) for m in extract_movements(ev)]
    if len(movements) < 50:
        raise RuntimeError(f"need at least 50 recorded movements, found {len(movements)} (run: ghostium record)")
    path = train_generator(movements, epochs=epochs, log=log)
    log("evaluating with a held-out detector (AUC 0.5 = indistinguishable from you)...")
    res = evaluate(data_dir, path, log=log)
    (MODEL_DIR / "eval.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res
