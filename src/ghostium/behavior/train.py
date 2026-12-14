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
from ..paths import HOME as GHOSTIUM_HOME

MODEL_DIR = GHOSTIUM_HOME / "models"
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


def _vae_step(model, opt, x, c, beta) -> float:
    rec, mu, logvar = model(x, c)
    rl = ((rec - x) ** 2).mean()
    kl = (-0.5 * (1 + logvar - mu.pow(2) - logvar.exp())).mean()
    loss = rl + beta * kl
    opt.zero_grad()
    loss.backward()
    opt.step()
    return loss.item()


def train_generator(movements: list[Movement], *, epochs: int = 400, out: Path = MODEL_DIR, seed: int = 0, log=print,
                    pretrain: list[Movement] | None = None, pre_epochs: int = 30) -> Path:
    """Train the movement generator on ``movements``.

    With ``pretrain`` (many people, e.g. the Boğaziçi dataset) it first learns how
    humans move in general, then fine-tunes on ``movements`` (you) while replaying
    pretraining samples so 150 recordings are not simply memorized.
    """
    torch = _torch()
    torch.manual_seed(seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    X, C, Y = to_arrays(movements)
    XY = np.concatenate([X, Y[:, None]], 1)
    if pretrain:
        Xp, Cp, Yp = to_arrays(pretrain)
        XYp = np.concatenate([Xp, Yp[:, None]], 1)
        nx, nc = _Norm(np.concatenate([XYp, XY])), _Norm(np.concatenate([Cp, C]))
    else:
        nx, nc = _Norm(XY), _Norm(C)
    xt = torch.tensor(nx.fwd(XY), dtype=torch.float32, device=dev)
    ct = torch.tensor(nc.fwd(C), dtype=torch.float32, device=dev)

    model = build_cvae(hidden=384 if pretrain else 256).to(dev)
    n = len(xt)
    log(f"generator: {sum(p.numel() for p in model.parameters())/1e6:.2f}M params ({dev})")
    if pretrain:
        xp = torch.tensor(nx.fwd(XYp), dtype=torch.float32, device=dev)
        cp = torch.tensor(nc.fwd(Cp), dtype=torch.float32, device=dev)
        opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
        npre, bs = len(xp), 512
        log(f"pretraining on {npre} movements from other people")
        for ep in range(pre_epochs):
            perm = torch.randperm(npre, device=dev)
            beta = min(1.0, ep / (pre_epochs * 0.3)) * 0.5
            tot = sum(_vae_step(model, opt, xp[perm[i:i + bs]], cp[perm[i:i + bs]], beta) * len(perm[i:i + bs])
                      for i in range(0, npre, bs))
            if ep % 5 == 0 or ep == pre_epochs - 1:
                log(f"  pre-epoch {ep:3d}  loss {tot / npre:.4f}")
        # fine-tune on you, half of every batch replayed from everyone else
        opt = torch.optim.AdamW(model.parameters(), lr=3e-4, weight_decay=1e-4)
        bs = min(128, n)
        log(f"fine-tuning on your {n} movements")
        for ep in range(epochs):
            perm = torch.randperm(n, device=dev)
            tot = 0.0
            for i in range(0, n, bs):
                idx = perm[i:i + bs]
                rep = torch.randint(0, npre, (len(idx),), device=dev)
                tot += _vae_step(model, opt, torch.cat([xt[idx], xp[rep]]), torch.cat([ct[idx], cp[rep]]), 0.5) * len(idx)
            if ep % 50 == 0 or ep == epochs - 1:
                log(f"  epoch {ep:4d}  loss {tot / n:.4f}")
    else:
        opt = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)
        bs = min(256, n)
        log(f"training generator on {n} movements")
        for ep in range(epochs):
            perm = torch.randperm(n, device=dev)
            beta = min(1.0, ep / (epochs * 0.3)) * 0.5  # KL warm-up
            tot = sum(_vae_step(model, opt, xt[perm[i:i + bs]], ct[perm[i:i + bs]], beta) * len(perm[i:i + bs])
                      for i in range(0, n, bs))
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
    (out / "mouse.json").write_text(json.dumps({"T": T, "Z": Z, "movements": n, "epochs": epochs,
                                                "pretrain_movements": len(pretrain or [])}), encoding="utf-8")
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


# ------------------------------------------------------------- timing profile
from ..human.mouse import DEFAULT_TIMING as DEFAULT_PROFILE


def _lognorm_fit(xs_ms: list[float], floor_ms: float = 1.0) -> list[float]:
    x = np.log(np.maximum(np.asarray(xs_ms, dtype=np.float64), floor_ms) / 1000.0)
    return [float(x.mean()), float(max(x.std(), 0.05))]


def fit_timing(sessions: list[list[dict]]) -> dict:
    """Pre-click dwell and click-hold distributions (log-normal, seconds) from recordings."""
    dwell, hold = [], []
    for ev in sessions:
        last_m = down = None
        for e in ev:
            if e["k"] == "m":
                last_m = e["t"]
            elif e["k"] == "d":
                if last_m is not None:
                    dwell.append(e["t"] - last_m)
                down = e["t"]
            elif e["k"] == "u" and down is not None:
                hold.append(e["t"] - down)
                down = None
    prof = dict(DEFAULT_PROFILE)
    if len(dwell) >= 20:
        prof["dwell"] = _lognorm_fit(dwell)
    if len(hold) >= 20:
        prof["hold"] = _lognorm_fit(hold, 20.0)
    return prof


def speed_texture(paths: list[np.ndarray]) -> tuple[float, float]:
    """(std, lag-1 autocorrelation) of log(instant speed / 15-report smoothed speed)."""
    xs, acs = [], []
    for p in paths:
        d = np.hypot(*np.diff(p[:, :2], axis=0).T)
        dt = np.diff(p[:, 2])
        dt[dt <= 0] = 0.05
        v = d / dt
        if len(v) < 20:
            continue
        vs = np.convolve(v, np.ones(15) / 15, mode="same")
        ok = (vs > 0.3) & (v > 0)
        x = np.log(v[ok] / vs[ok])
        xs.append(x)
        if len(x) > 3:
            acs.append(np.corrcoef(x[:-1], x[1:])[0, 1])
    allx = np.concatenate(xs) if xs else np.zeros(1)
    return float(allx.std()), float(np.nanmedian(acs)) if acs else 0.0


def calibrate_jitter(movements: list[Movement], hz: int, model: Path, profile: dict) -> float:
    """Pick the sensor timing jitter whose speed texture best matches the recordings."""
    target = speed_texture([m.points for m in movements])
    sample = movements[: min(80, len(movements))]
    best, best_err = profile["pos_jitter"], float("inf")
    for pj in (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.8):
        got = speed_texture(_learned_paths(sample, hz, 7, model, pos_jitter=pj))
        err = abs(got[0] - target[0]) + 0.5 * abs(got[1] - target[1])
        if err < best_err:
            best, best_err = pj, err
    return best


def _with_dwell(path: np.ndarray, profile: dict, rng: np.random.Generator) -> np.ndarray:
    """Append the still moment before the button goes down (as the recordings contain)."""
    mu, sd = profile["dwell"]
    dwell_ms = float(np.clip(np.exp(rng.normal(mu, sd)), 0.001, 0.4)) * 1000
    return np.vstack([path, [path[-1, 0], path[-1, 1], path[-1, 2] + dwell_ms]])


# ------------------------------------------------------------------ evaluation
def _rule_paths(movements: list[Movement], hz: int, seed: int, dpr: float = 1.0) -> list[np.ndarray]:
    import random

    from ..human.mouse import sensor_model, trajectory
    from ..human.persona import Persona

    rng = random.Random(seed)
    out = []
    for m in movements:
        pts = trajectory(tuple(m.start), tuple(m.end), target_width=m.target_w, persona=Persona(hz=hz), rng=rng)
        pts = sensor_model(pts, hz, dpr, rng)
        out.append(np.array([[m.start[0], m.start[1], 0.0]] + [[p.x, p.y, p.t * 1000] for p in pts]))
    return out


def _learned_paths(movements: list[Movement], hz: int, seed: int, model: Path, dpr: float = 1.0,
                   pos_jitter: float | None = None) -> list[np.ndarray]:
    import random

    from ..human.learned import LearnedMouse
    from ..human.mouse import Point, sensor_model

    lm = LearnedMouse(model, seed=seed)
    pj = lm.profile["pos_jitter"] if pos_jitter is None else pos_jitter
    rng = random.Random(seed)
    out = []
    for m in movements:
        raw = lm.trajectory(tuple(m.start), tuple(m.end), target_width=m.target_w, hz=hz)
        pts = sensor_model([Point(x, y, t) for x, y, t in raw], hz, dpr, rng, pos_jitter=pj)
        out.append(np.array([[m.start[0], m.start[1], 0.0]] + [[p.x, p.y, p.t * 1000] for p in pts]))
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
    rng = np.random.default_rng(3)
    if model is None:
        ar = MODEL_DIR / "mouse_ar.onnx"
        model = ar if ar.exists() else MODEL_DIR / "mouse.onnx"
    meta = model.with_suffix(".json")
    profile = json.loads(meta.read_text()).get("profile", DEFAULT_PROFILE) if meta.exists() else DEFAULT_PROFILE
    rule = [_with_dwell(p, DEFAULT_PROFILE, rng) for p in _rule_paths(movements, hz, 1)]
    res = {"movements": len(movements), "human_report_hz": hz, "rule_based": discriminate(human, rule)}
    if model.exists():
        learned = [_with_dwell(p, profile, rng) for p in _learned_paths(movements, hz, 2, model)]
        res["learned"] = discriminate(human, learned)
    return res


def _resample(p: np.ndarray, hz: float = 100.0) -> np.ndarray:
    """Same clock for everyone: even samples, whole pixels. Removes logger artifacts."""
    t = np.arange(0.0, p[-1, 2] + 1e-9, 1000.0 / hz)
    if len(t) < 3:
        t = np.linspace(0.0, p[-1, 2], 3)
    x = np.round(np.interp(t, p[:, 2], p[:, 0]))
    y = np.round(np.interp(t, p[:, 2], p[:, 1]))
    return np.stack([x, y, t], 1)


def evaluate_against(human_moves: list[Movement], model: Path, seed: int = 5, dwell_ms: np.ndarray | None = None) -> dict:
    """Detector AUC of the *motion* vs any set of real movements (e.g. people the model
    never saw). Human and generated paths are resampled identically first, so the
    recording tool's timing quirks cannot give either side away.

    Human movements end at the button press, so they contain the still moment before
    the click; ``dwell_ms`` (samples from *other* people) adds the same to generated
    paths, as Ghostium does at runtime.
    """
    rng = np.random.default_rng(seed)

    def dwell(p: np.ndarray) -> np.ndarray:
        if dwell_ms is None or not len(dwell_ms):
            return p
        return np.vstack([p, [p[-1, 0], p[-1, 1], p[-1, 2] + float(rng.choice(dwell_ms))]])

    human = [_resample(m.points) for m in human_moves]
    rule = [_resample(dwell(p)) for p in _rule_paths(human_moves, 1000, seed)]
    learned = [_resample(dwell(p)) for p in _learned_paths(human_moves, 1000, seed + 1, model, pos_jitter=0.0)]
    return {"movements": len(human), "clock_hz": 100,
            "rule_based": discriminate(human, rule), "learned": discriminate(human, learned)}


def train(data_dir: Path = DATA_DIR, epochs: int = 400, log=print, pretrain_root: Path | None = None,
          per_user_mb: float = 120.0, holdout_users: tuple[str, ...] = ("user18", "user19")) -> dict:
    sessions = load_events(data_dir)
    movements = [m for ev in sessions for m in extract_movements(ev)]
    if len(movements) < 50:
        raise RuntimeError(f"need at least 50 recorded movements, found {len(movements)} (run: ghostium record)")
    held, dwell = [], None
    if pretrain_root is not None:
        # step-by-step model learned from many people (your recordings set timing/sensor)
        from .ar import train_ar
        from .boun import load_boun

        by_user = load_boun(pretrain_root, per_user_mb=per_user_mb, log=log)
        pre = [m for u, mv in by_user.items() if u not in holdout_users for m in mv]
        held = [m for u in holdout_users for m in by_user.get(u, [])]
        dwell = np.array([m.points[-1, 2] - m.points[-2, 2] for m in pre])
        path = train_ar(pre, epochs=12, log=log)
    else:
        path = train_generator(movements, epochs=epochs, log=log)
    meta = path.with_suffix(".json")
    info = json.loads(meta.read_text())
    info["profile"] = fit_timing(sessions)
    meta.write_text(json.dumps(info, indent=2), encoding="utf-8")
    info["profile"]["pos_jitter"] = calibrate_jitter(movements, estimate_hz(movements), path, info["profile"])
    meta.write_text(json.dumps(info, indent=2), encoding="utf-8")
    log(f"learned timing profile: {info['profile']}")
    log("evaluating with a held-out detector (AUC 0.5 = indistinguishable from you)...")
    res = evaluate(data_dir, path, log=log)
    if held:
        rng = np.random.default_rng(0)
        sample = [held[i] for i in rng.permutation(len(held))[:600]]
        log(f"evaluating against {len(sample)} movements from people never seen in training...")
        res["unseen_people"] = evaluate_against(sample, path, dwell_ms=dwell)
    (MODEL_DIR / "eval.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res
