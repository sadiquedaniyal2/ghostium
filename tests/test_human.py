import math
import random
import statistics

from ghostium.human import Persona, landing_point, plan_scroll, plan_typing, trajectory
from ghostium.human.mouse import fitts_duration
from ghostium.interact.select import match_index, typeahead_prefix


def test_trajectory_ends_exactly_and_time_increases():
    rng = random.Random(1)
    for _ in range(200):
        a = (rng.uniform(0, 1500), rng.uniform(0, 900))
        b = (rng.uniform(0, 1500), rng.uniform(0, 900))
        pts = trajectory(a, b, persona=Persona(), rng=rng)
        assert (pts[-1].x, pts[-1].y) == b
        assert all(p2.t >= p1.t for p1, p2 in zip(pts, pts[1:]))


def test_trajectory_is_not_a_straight_line():
    rng = random.Random(2)
    deviations = []
    for _ in range(100):
        pts = trajectory((100, 100), (900, 500), persona=Persona(undershoot_rate=0), rng=rng)
        # max perpendicular distance from the straight segment
        dx, dy = 800, 400
        L = math.hypot(dx, dy)
        deviations.append(max(abs((p.x - 100) * dy - (p.y - 100) * dx) / L for p in pts))
    assert statistics.median(deviations) > 5


def test_fitts_law_longer_and_smaller_is_slower():
    rng = random.Random(3)
    p = Persona()
    near = statistics.mean(fitts_duration(100, 50, p, rng) for _ in range(300))
    far_small = statistics.mean(fitts_duration(1200, 10, p, rng) for _ in range(300))
    assert 0.1 < near < far_small < 1.5


def test_velocity_peaks_mid_movement():
    rng = random.Random(4)
    pts = trajectory((0, 0), (1000, 0), persona=Persona(undershoot_rate=0, tremor_px=0, hz=240), rng=rng)
    speeds = [math.hypot(b.x - a.x, b.y - a.y) / max(b.t - a.t, 1e-6) for a, b in zip(pts, pts[1:])]
    peak = speeds.index(max(speeds)) / len(speeds)
    assert 0.2 < peak < 0.7
    assert speeds[0] < max(speeds) * 0.5 and speeds[-2] < max(speeds) * 0.5


def test_event_rate_matches_persona_hz():
    rng = random.Random(5)
    pts = trajectory((0, 0), (800, 300), persona=Persona(undershoot_rate=0, hz=60), rng=rng)
    gaps = [b.t - a.t for a, b in zip(pts[:-2], pts[1:-1])]
    assert abs(statistics.mean(gaps) - 1 / 60) < 0.002


def test_landing_point_inside_box():
    rng = random.Random(6)
    box = {"x": 10, "y": 20, "width": 100, "height": 30}
    for _ in range(500):
        x, y = landing_point(box, rng=rng)
        assert 10 + 20 <= x <= 10 + 80 and 20 + 6 <= y <= 20 + 24


def test_typing_plan_reproduces_text_and_wpm():
    rng = random.Random(7)
    text = "The quick brown fox jumps over the lazy dog"
    plan = plan_typing(text, Persona(wpm=60), rng)
    assert "".join(a.key for a in plan) == text
    total = sum(a.delay for a in plan)
    wpm = len(text) / 5 / (total / 60)
    assert 35 < wpm < 95


def test_typos_are_corrected():
    rng = random.Random(8)
    plan = plan_typing("hello world", Persona(typo_rate=0.5), rng)
    out: list[str] = []
    for a in plan:
        if a.key == "Backspace":
            out.pop()
        else:
            out.append(a.key)
    assert "".join(out) == "hello world"
    assert any(a.key == "Backspace" for a in plan)


def test_scroll_plan_covers_distance():
    rng = random.Random(9)
    for device in ("wheel", "trackpad"):
        ev = plan_scroll(1500, Persona(scroll_device=device), rng)
        assert 1300 <= sum(d for d, _ in ev) <= 1700
        assert all(d > 0 for d, _ in ev)
    assert sum(d for d, _ in plan_scroll(-800, Persona(), rng)) < 0


def test_select_matching_helpers():
    labels = ["Pakistan", "Palau", "Panama", "Papua New Guinea", "United States", "United Kingdom"]
    assert match_index(labels, "pakistan") == 0
    assert match_index(labels, "United") == 4
    assert match_index(labels, "kingdom") == 5
    assert match_index(labels, "Pak", exact=True) == -1
    assert typeahead_prefix(labels, 0) == "Pak"
    assert typeahead_prefix(labels, 5) == "United K"


# --------------------------------------------------------------- key timeline
class _FakeKeyboard:
    """Types what a real keyboard would: the character depends on whether Shift is held."""

    def __init__(self):
        from ghostium.human.keyboard import US_LAYOUT

        self.by_code = {}
        for ch, (code, shift) in US_LAYOUT.items():
            self.by_code[(code, shift)] = ch
        self.layout = US_LAYOUT
        self.down: set[str] = set()
        self.shift = False
        self.text = ""
        self.max_held = 0

    async def key(self, key, down, auto_shift=True):
        if key == "Shift":
            self.shift = down
            return
        if key == "Backspace":
            if down:
                self.text = self.text[:-1]
            return
        code, needs = self.layout[key]
        if down:
            if needs and auto_shift:
                self.shift = True
            assert key not in self.down, f"{key!r} pressed twice without release"
            self.down.add(key)
            self.max_held = max(self.max_held, len(self.down))
            self.text += self.by_code[(code, self.shift or (needs and auto_shift))]
        else:
            self.down.discard(key)
            if needs and auto_shift:  # what the real backends do: Shift travels with the key
                self.shift = False


def test_key_timeline_types_exactly_with_rollover():
    import asyncio

    from ghostium.human.actions import Human
    from ghostium.human.keyboard import KeyAction

    text = "Hello, World! NASA said: rollover is fine. A_b-C"
    rng = random.Random(3)
    plan = []
    for ch in text:  # very fast, long holds: forces lots of overlap
        if rng.random() < 0.1 and ch.isalpha():
            plan.append(KeyAction("q", 0.004, 0.02))
            plan.append(KeyAction("Backspace", 0.004, 0.01))
        plan.append(KeyAction(ch, rng.uniform(0.001, 0.006), rng.uniform(0.005, 0.02), 0.003, rng.uniform(-0.01, 0.01)))

    h = Human.__new__(Human)
    h.backend = _FakeKeyboard()
    h.rng = random.Random(0)
    asyncio.run(h._play_keys(plan, {"i": 0}))
    kb = h.backend
    assert kb.text == text
    assert not kb.down and not kb.shift, "keys left pressed"
    assert kb.max_held >= 2, "expected real rollover between plain keys"


async def test_x11_wheel_accumulates_small_deltas():
    """Trackpad-style scrolls (many tiny deltas) must not become one full notch each."""
    from ghostium.human.backends import X11Backend

    clicks = []
    b = X11Backend.__new__(X11Backend)
    b._acc = [0.0, 0.0]
    b.x = type("X", (), {"button": lambda self, btn, down: clicks.append(btn) if down else None})()
    for _ in range(30):
        await b.wheel(8.0)  # 240 px in total
    assert clicks == [5, 5]  # two 120 px notches down, not thirty
    clicks.clear()
    await b.wheel(-250.0)
    assert clicks == [4, 4]
