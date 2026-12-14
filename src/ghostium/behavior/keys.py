"""Learned keystroke dynamics.

Trains a small network that predicts, for every key, the press-to-press
interval (IKI) and the hold time as log-normal distributions conditioned on
the previous key, the current key, shift use, word starts and the typist's
overall speed / hold style. Residuals are AR(1)-correlated so rhythm drifts
like a real typist's instead of being independent noise.

Data: the Aalto "136M Keystrokes" dataset (Dhakal, Feit, Kristensson,
Oulasvirta, CHI 2018), licensed for non-commercial research/projects with
attribution. Weights trained on it are created locally and never shipped.
"""

from __future__ import annotations

import io
import json
import math
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np

from ..human.keyboard import US_LAYOUT
from ..paths import HOME as GHOSTIUM_HOME

MODEL_DIR = GHOSTIUM_HOME / "models"
AALTO_ZIP = GHOSTIUM_HOME / "datasets" / "aalto-keystrokes.zip"
CODES = ["<s>"] + sorted({code for code, _ in US_LAYOUT.values()})
CODE_ID = {c: i for i, c in enumerate(CODES)}
# prev_shift, cur_shift, word_start, position in word + typist style:
# log mean IKI (s), log median hold (s), std log IKI, std log hold
NFEAT = 8
NIDS = 3  # previous, current and next key (people slow down *before* awkward keys)


def _torch():
    import torch

    return torch


# ------------------------------------------------------------------ dataset
def _participants(z: zipfile.ZipFile) -> set[str]:
    f = io.TextIOWrapper(z.open("Keystrokes/files/metadata_participants.txt"), encoding="utf-8", errors="replace")
    hdr = f.readline().rstrip("\n").split("\t")
    keep = set()
    for line in f:
        r = line.rstrip("\n").split("\t")
        if len(r) == len(hdr):
            d = dict(zip(hdr, r))
            if d["LAYOUT"] == "qwerty" and d["KEYBOARD_TYPE"] in ("full", "laptop"):
                keep.add(d["PARTICIPANT_ID"])
    return keep


def parse_participant(text: str) -> dict | None:
    """Rows for one typist: ids (n,2), flags (n,3), log iki, log hold, section id; shift lead/lag samples."""
    sections: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for line in text.splitlines()[1:]:
        r = line.split("\t")
        if len(r) < 9:
            continue
        try:
            sections[r[1]].append((int(r[5]), int(r[6]), r[7]))
        except ValueError:
            continue
    ids, flags, iki, hold, sec, leads, lags = [], [], [], [], [], [], []
    for s_i, rows in enumerate(sections.values()):
        rows.sort()
        prev = None          # (code, shift, press)
        broken = True        # just after a correction / unknown key: skip the next pair
        shift = None         # (press, release) of the latest Shift
        word_pos = 0         # characters since the last space
        waiting_next = None  # index of the last recorded pair, whose "next key" is not known yet
        for press, release, letter in rows:
            if letter == "SHIFT":
                shift = (press, release)
                continue
            if len(letter) != 1 or letter not in US_LAYOUT:
                prev, broken, waiting_next = None, True, None
                continue
            code, need = US_LAYOUT[letter]
            if waiting_next is not None:
                ids[waiting_next][2] = CODE_ID[code]
                waiting_next = None
            if need and shift and 0 < press - shift[0] < 1000:
                leads.append(press - shift[0])
                lags.append(shift[1] - release)
            if prev is not None and not broken:
                d, h = press - prev[2], release - press
                if 15 <= d <= 2500 and 15 <= h <= 800:
                    ids.append([CODE_ID[prev[0]], CODE_ID[code], 0])
                    flags.append((float(prev[1]), float(need), float(prev[0] == "Space"), min(word_pos, 8) / 8))
                    iki.append(math.log(d / 1000))
                    hold.append(math.log(h / 1000))
                    sec.append(s_i)
                    waiting_next = len(ids) - 1
            word_pos = 0 if code == "Space" else word_pos + 1
            prev, broken = (code, need, press), False
    if len(iki) < 100:
        return None
    iki_a, hold_a = np.array(iki, np.float32), np.array(hold, np.float32)
    return {
        "ids": np.array(ids, np.int64), "flags": np.array(flags, np.float32), "iki": iki_a, "hold": hold_a,
        "sec": np.array(sec, np.int32),
        "cond": (float(np.log(np.exp(iki_a).mean())), float(np.median(hold_a)), float(iki_a.std()), float(hold_a.std())),
        "leads": leads, "lags": lags,
    }


def load_aalto(path: Path = AALTO_ZIP, max_people: int = 20000, seed: int = 0, log=print) -> list[dict]:
    z = zipfile.ZipFile(path)
    keep = _participants(z)
    names = sorted(n for n in z.namelist() if n.endswith("_keystrokes.txt") and Path(n).name.split("_")[0] in keep)
    rng = np.random.default_rng(seed)
    names = [names[i] for i in rng.permutation(len(names))[:max_people]]
    people = []
    for k, n in enumerate(names):
        p = parse_participant(z.read(n).decode("utf-8", errors="replace"))
        if p is not None:
            people.append(p)
        if k % 2000 == 0:
            log(f"  read {k}/{len(names)} typists")
    log(f"loaded {len(people)} typists, {sum(len(p['iki']) for p in people):,} keystrokes")
    return people


def _features(p: dict) -> np.ndarray:
    c = np.tile(np.array(p["cond"], np.float32), (len(p["iki"]), 1))
    return np.concatenate([p["flags"], c], 1)


# -------------------------------------------------------------------- model
def build_keynet(hidden: int = 160, emb: int = 16):
    torch = _torch()
    nn = torch.nn

    class KeyNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.emb = nn.Embedding(len(CODES), emb)
            self.mlp = nn.Sequential(nn.Linear(NIDS * emb + NFEAT, hidden), nn.SiLU(), nn.Linear(hidden, hidden), nn.SiLU(),
                                     nn.Linear(hidden, 5))

        def forward(self, ids, feats):  # -> mu_iki, log_sigma_iki, mu_hold, log_sigma_hold, atanh(corr)
            e = self.emb(ids).flatten(1)
            return self.mlp(torch.cat([e, feats], 1))

    return KeyNet()


def _nll(out, iki, hold):
    """Bivariate normal NLL: IKI and hold of the same key are correlated, not independent."""
    torch = _torch()
    li, lh = out[:, 1].clamp(-4, 1), out[:, 3].clamp(-4, 1)
    r = torch.tanh(out[:, 4]) * 0.95
    z1, z2 = (iki - out[:, 0]) / li.exp(), (hold - out[:, 2]) / lh.exp()
    q = 1 - r * r
    return (li + lh + 0.5 * torch.log(q) + (z1 * z1 - 2 * r * z1 * z2 + z2 * z2) / (2 * q)).mean()


def _sentence_effects(z: np.ndarray, sec: np.ndarray) -> dict:
    """How much a whole sentence shifts (mu) and spreads (scale) beyond per-key noise.

    Residuals z = shift_g + k * scale_g * e within sentence g; returns sd of the shift,
    k (within-sentence spread) and sd of log scale, each corrected for sampling noise.
    """
    order = np.argsort(sec, kind="stable")
    z, sec = z[order], sec[order]
    cuts = np.nonzero(np.diff(sec))[0] + 1
    means, sds, ns = [], [], []
    for g in np.split(z, cuts):
        if len(g) >= 15:
            means.append(g.mean())
            sds.append(g.std(ddof=1))
            ns.append(len(g))
    means, sds, ns = np.array(means), np.array(sds), np.array(ns)
    sd_mu = math.sqrt(max(means.var() - np.mean(sds ** 2 / ns), 0.0))
    k = float(np.sqrt(np.mean(sds ** 2)))
    sd_ls = math.sqrt(max(np.log(sds).var() - np.mean(1 / (2 * (ns - 1))), 0.0))
    return {"sd_mu": round(sd_mu, 4), "k": round(k, 4), "sd_logscale": round(sd_ls, 4)}


def train_keys(people: list[dict], *, epochs: int = 4, out: Path = MODEL_DIR, seed: int = 0, log=print) -> Path:
    torch = _torch()
    torch.manual_seed(seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    ids = torch.tensor(np.concatenate([p["ids"] for p in people]), device=dev)
    feats = torch.tensor(np.concatenate([_features(p) for p in people]), device=dev)
    iki = torch.tensor(np.concatenate([p["iki"] for p in people]), device=dev)
    hold = torch.tensor(np.concatenate([p["hold"] for p in people]), device=dev)
    model = build_keynet().to(dev)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-5)
    n, bs = len(iki), 8192
    steps = epochs * math.ceil(n / bs)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=3e-3, total_steps=steps)
    log(f"training key model on {n:,} keystrokes ({dev}), {sum(p.numel() for p in model.parameters())/1e3:.0f}k params")
    for ep in range(epochs):
        perm = torch.randperm(n, device=dev)
        tot = 0.0
        for i in range(0, n, bs):
            b = perm[i:i + bs]
            loss = _nll(model(ids[b], feats[b]), iki[b], hold[b])
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
            tot += loss.item() * len(b)
        log(f"  epoch {ep}  nll {tot / n:.4f}")

    model.eval().cpu()
    # rhythm: lag-1 correlation of standardized residuals within a sentence
    with torch.no_grad():
        o = torch.cat([model(ids[i:i + 200000].cpu(), feats[i:i + 200000].cpu()) for i in range(0, min(n, 2_000_000), 200000)]).numpy()
    m = len(o)
    zi = (iki[:m].cpu().numpy() - o[:, 0]) / np.exp(np.clip(o[:, 1], -4, 1))
    zh = (hold[:m].cpu().numpy() - o[:, 2]) / np.exp(np.clip(o[:, 3], -4, 1))
    sec_all = np.concatenate([p["sec"] + 1000 * k for k, p in enumerate(people)])[:m]
    sentence = {"iki": _sentence_effects(zi, sec_all), "hold": _sentence_effects(zh, sec_all)}
    r = np.tanh(o[:, 4]) * 0.95
    zh = (zh - r * zi) / np.sqrt(1 - r * r)  # the part of hold not explained by this key's IKI
    sec = np.concatenate([p["sec"] + 1000 * k for k, p in enumerate(people)])[:m]
    same = sec[1:] == sec[:-1]
    rho = [float(np.corrcoef(z[:-1][same], z[1:][same])[0, 1]) for z in (zi, zh)]

    out.mkdir(parents=True, exist_ok=True)
    path = out / "keys.onnx"
    torch.onnx.export(model, (torch.zeros(1, NIDS, dtype=torch.long), torch.zeros(1, NFEAT)), str(path),
                      input_names=["ids", "feats"], output_names=["y"],
                      dynamic_axes={"ids": {0: "n"}, "feats": {0: "n"}, "y": {0: "n"}}, opset_version=17, dynamo=False)
    rng = np.random.default_rng(seed)
    styles = np.array([p["cond"] for p in people], np.float32)
    leads = np.concatenate([np.array(p["leads"], np.float32) for p in people if p["leads"]])
    lags = np.concatenate([np.array(p["lags"], np.float32) for p in people if p["lags"]])
    meta = {
        "codes": CODES, "rho": rho, "sentence": sentence,
        "styles": styles[rng.permutation(len(styles))[:4000]].round(4).tolist(),  # (log mean IKI, log median hold)
        "shift_lead_ms": np.quantile(leads, np.linspace(0.01, 0.99, 99)).round(1).tolist(),
        "shift_lag_ms": np.quantile(lags, np.linspace(0.01, 0.99, 99)).round(1).tolist(),
        "source": "Aalto 136M Keystrokes (Dhakal et al., CHI 2018), non-commercial use with attribution",
    }
    path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")
    log(f"saved {path} (rho iki {rho[0]:.3f}, hold {rho[1]:.3f})")
    return path


# --------------------------------------------------------------- evaluation
KEY_FEATURES = ["mean_log_iki", "std_log_iki", "mean_log_hold", "std_log_hold", "rollover", "iki_ac1",
                "hold_ac1", "slow_frac", "space_ratio", "iki_hold_corr", "iki_p10", "iki_p90"]


def window_features(ids: np.ndarray, iki: np.ndarray, hold: np.ndarray) -> np.ndarray:
    """Statistics of one window of consecutive keystrokes (log seconds)."""
    e_i, e_h = np.exp(iki), np.exp(hold)
    roll = float(np.mean(e_h[:-1] > e_i[1:])) if len(iki) > 1 else 0.0
    sp = ids[:, 0] == CODE_ID["Space"]
    ratio = float(iki[sp].mean() - iki[~sp].mean()) if sp.any() and (~sp).any() else 0.0

    def ac(x):
        return float(np.corrcoef(x[:-1], x[1:])[0, 1]) if len(x) > 3 and x.std() > 0 else 0.0

    return np.array([iki.mean(), iki.std(), hold.mean(), hold.std(), roll, ac(iki), ac(hold),
                     float(np.mean(e_i > 0.5)), ratio,
                     float(np.corrcoef(iki, hold)[0, 1]) if iki.std() > 0 and hold.std() > 0 else 0.0,
                     np.quantile(iki, 0.1), np.quantile(iki, 0.9)], np.float32)


def human_windows(people: list[dict], w: int = 20, per_person: int = 3) -> list[tuple]:
    """(ids, flags, cond, iki, hold) windows of consecutive keystrokes within one sentence."""
    out = []
    for p in people:
        got = 0
        for s in np.unique(p["sec"]):
            idx = np.nonzero(p["sec"] == s)[0]
            if len(idx) >= w and got < per_person:
                j = idx[:w]
                out.append((p["ids"][j], p["flags"][j], p["cond"], p["iki"][j], p["hold"][j]))
                got += 1
    return out


def _discriminate_matrix(Fh: np.ndarray, Fb: np.ndarray, names: list[str]) -> dict:
    from .train import _Norm, auc

    torch = _torch()
    rng = np.random.default_rng(0)
    F = np.nan_to_num(np.concatenate([Fh, Fb]))
    L = np.concatenate([np.zeros(len(Fh)), np.ones(len(Fb))])
    idx = rng.permutation(len(F))
    F, L = F[idx], L[idx]
    scores = np.zeros(len(F))
    for k in range(5):
        test = np.arange(len(F)) % 5 == k
        norm = _Norm(F[~test])
        torch.manual_seed(k)
        net = torch.nn.Sequential(torch.nn.Linear(F.shape[1], 64), torch.nn.ReLU(), torch.nn.Linear(64, 64), torch.nn.ReLU(), torch.nn.Linear(64, 1))
        opt = torch.optim.Adam(net.parameters(), lr=3e-3, weight_decay=1e-4)
        xtr, ytr = torch.tensor(norm.fwd(F[~test]), dtype=torch.float32), torch.tensor(L[~test], dtype=torch.float32)
        for _ in range(300):
            loss = torch.nn.functional.binary_cross_entropy_with_logits(net(xtr).squeeze(1), ytr)
            opt.zero_grad()
            loss.backward()
            opt.step()
        with torch.no_grad():
            scores[test] = net(torch.tensor(norm.fwd(F[test]), dtype=torch.float32)).squeeze(1).numpy()
    tells = sorted(((abs(auc(F[:, i], L) - 0.5), names[i]) for i in range(F.shape[1])), reverse=True)[:5]
    return {"auc": auc(scores, L), "n_human": len(Fh), "n_bot": len(Fb), "top_tells": [(n, round(0.5 + d, 3)) for d, n in tells]}


def _rule_window(ids: np.ndarray, flags: np.ndarray, cond: tuple, rng) -> tuple[np.ndarray, np.ndarray]:
    """The pre-learning rule-based timings for the same keys and speed."""
    import random

    from ..human.keyboard import plan_typing
    from ..human.persona import Persona

    inv = {}
    for ch, (code, shift) in US_LAYOUT.items():
        inv.setdefault((code, shift), ch)
    text = "".join(inv.get((CODES[c], bool(s)), "a") for c, s in zip(ids[:, 1], flags[:, 1]))
    wpm = 60.0 / (math.exp(cond[0]) * 5.0)
    plan = plan_typing("x" + text, Persona(wpm=wpm, typo_rate=0.0), random.Random(int(rng.integers(1 << 30))))[1:]
    return np.log([max(a.delay, 1e-3) for a in plan]), np.log([a.dwell for a in plan])


def evaluate_keys(people: list[dict], model: Path = MODEL_DIR / "keys.onnx") -> dict:
    from ..human.learned_keys import LearnedKeys

    wins = human_windows(people)
    rng = np.random.default_rng(1)
    Fh = np.stack([window_features(i, a, b) for i, _, _, a, b in wins])
    lk = LearnedKeys(model, seed=2)
    Fl = np.stack([window_features(i, *lk.sample(i, f, c)) for i, f, c, _, _ in wins])
    Fr = np.stack([window_features(i, *_rule_window(i, f, c, rng)) for i, f, c, _, _ in wins])
    return {"windows": len(wins), "rule_based": _discriminate_matrix(Fh, Fr, KEY_FEATURES),
            "learned": _discriminate_matrix(Fh, Fl, KEY_FEATURES)}


def train_and_eval(path: Path = AALTO_ZIP, max_people: int = 20000, epochs: int = 4, log=print) -> dict:
    people = load_aalto(path, max_people=max_people, log=log)
    held = max(200, len(people) // 20)
    train_set, test_set = people[held:], people[:held]  # evaluation typists never seen in training
    model = train_keys(train_set, epochs=epochs, log=log)
    res = evaluate_keys(test_set, model)
    (model.parent / "keys-eval.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return res
