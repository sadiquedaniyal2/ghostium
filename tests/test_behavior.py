"""Phase 2 pipeline: recorder format -> dataset -> train -> ONNX -> runtime -> detector."""

import json
import random

import numpy as np
import pytest

from ghostium.behavior.dataset import canonicalize, extract_keystrokes, extract_movements, load_events
from ghostium.human.mouse import trajectory
from ghostium.human.persona import Persona


def _fake_session(n: int = 120, seed: int = 0) -> dict:
    """Recorder-format events, with the rule model at 1000 Hz standing in for a person."""
    rng = random.Random(seed)
    ev, t, pos = [], 0.0, (500.0, 400.0)
    for _ in range(n):
        w = rng.choice([14, 28, 60, 140])
        x, y = rng.uniform(20, 1500), rng.uniform(20, 800)
        ev.append({"k": "target", "x": x, "y": y, "w": w, "h": w, "t": t})
        t += rng.uniform(180, 350)  # reaction time
        end = (x + w * rng.uniform(0.3, 0.7), y + w * rng.uniform(0.3, 0.7))
        for p in trajectory(pos, end, target_width=w, persona=Persona(hz=1000), rng=rng):
            ev.append({"k": "m", "x": round(p.x, 2), "y": round(p.y, 2), "t": t + p.t * 1000, "p": "mouse"})
        t += 1000 * trajectory(pos, end, persona=Persona(hz=1000), rng=random.Random(1))[-1].t
        ev.append({"k": "d", "x": end[0], "y": end[1], "t": t, "b": 0})
        ev.append({"k": "hit", "t": t})
        pos = end
        t += rng.uniform(150, 500)
    for i, ch in enumerate("hello"):
        ev.append({"k": "kd", "code": f"Key{ch.upper()}", "key": ch, "t": t + i * 150, "r": False})
        ev.append({"k": "ku", "code": f"Key{ch.upper()}", "t": t + i * 150 + 80})
    return {"session": f"s{seed}", "events": ev}


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    with (d / "s.jsonl").open("w") as f:
        for s in range(2):
            f.write(json.dumps(_fake_session(seed=s)) + "\n")
    return d


def test_dataset_extraction(data_dir):
    sessions = load_events(data_dir)
    assert len(sessions) == 2
    mv = [m for ev in sessions for m in extract_movements(ev)]
    assert len(mv) > 150
    c = canonicalize(mv[0])
    assert c.shape == (48, 2)
    assert np.allclose(c[0], 0, atol=1e-6) and np.allclose(c[-1], [1, 0], atol=1e-6)
    ks = extract_keystrokes(sessions[0])
    assert [k.code for k in ks] == ["KeyH", "KeyE", "KeyL", "KeyL", "KeyO"] and all(k.up for k in ks)


def test_train_export_and_generate(data_dir, tmp_path):
    pytest.importorskip("torch")
    pytest.importorskip("onnxruntime")
    from ghostium.behavior.train import discriminate, evaluate, train_generator
    from ghostium.human.learned import LearnedMouse

    mv = [m for ev in load_events(data_dir) for m in extract_movements(ev)]
    model = train_generator(mv, epochs=60, out=tmp_path / "models", log=lambda *a: None)
    lm = LearnedMouse(model, seed=0)
    pts = lm.trajectory((100, 100), (900, 500), target_width=30, hz=1000)
    assert pts[-1][:2] == (900.0, 500.0)
    assert all(b[2] >= a[2] for a, b in zip(pts, pts[1:]))
    assert 0.05 < pts[-1][2] < 4.0

    res = evaluate(data_dir, model)
    assert res["movements"] > 150 and 0.0 <= res["rule_based"]["auc"] <= 1.0
    assert "learned" in res

    # sanity: the detector must catch a trivially robotic straight-line, constant-speed bot
    human = [m.points for m in mv]
    robot = [np.array([[m.start[0] + (m.end[0] - m.start[0]) * f, m.start[1] + (m.end[1] - m.start[1]) * f, f * 300]
                       for f in np.linspace(0, 1, 30)]) for m in mv]
    assert discriminate(human, robot)["auc"] > 0.95


def test_step_model_train_export_generate(data_dir, tmp_path):
    """The step-by-step model: trains, exports to ONNX, and always lands on the target."""
    pytest.importorskip("torch")
    pytest.importorskip("onnxruntime")
    from ghostium.behavior.ar import build_sequences, train_ar
    from ghostium.human.learned import LearnedMouse

    mv = [m for ev in load_events(data_dir) for m in extract_movements(ev)]
    seqs = build_sequences(mv)
    assert seqs and all(len(f) == len(s) for f, s in seqs)
    model = train_ar(mv, epochs=2, out=tmp_path / "models", log=lambda *a: None)
    lm = LearnedMouse(model, seed=0)
    assert lm.ar is not None
    for start, end in [((100, 100), (900, 500)), ((600, 400), (590, 380))]:
        pts = lm.trajectory(start, end, target_width=30, hz=1000)
        assert pts[-1][:2] == (float(end[0]), float(end[1]))
        assert all(b[2] >= a[2] for a, b in zip(pts, pts[1:]))
        assert pts[-1][2] <= 4.6
