"""Keystroke dynamics and the US-QWERTY layout map."""

from __future__ import annotations

import random
from dataclasses import dataclass

from .persona import Persona

# char -> (DOM code, needs shift)
US_LAYOUT: dict[str, tuple[str, bool]] = {}
for _c in "abcdefghijklmnopqrstuvwxyz":
    US_LAYOUT[_c] = (f"Key{_c.upper()}", False)
    US_LAYOUT[_c.upper()] = (f"Key{_c.upper()}", True)
for _i, (_plain, _shifted) in enumerate(zip("1234567890", "!@#$%^&*()")):
    US_LAYOUT[_plain] = (f"Digit{_plain}", False)
    US_LAYOUT[_shifted] = (f"Digit{_plain}", True)
for _plain, _shifted, _code in [
    ("-", "_", "Minus"), ("=", "+", "Equal"), ("[", "{", "BracketLeft"), ("]", "}", "BracketRight"),
    ("\\", "|", "Backslash"), (";", ":", "Semicolon"), ("'", '"', "Quote"), (",", "<", "Comma"),
    (".", ">", "Period"), ("/", "?", "Slash"), ("`", "~", "Backquote"),
]:
    US_LAYOUT[_plain] = (_code, False)
    US_LAYOUT[_shifted] = (_code, True)
US_LAYOUT[" "] = ("Space", False)

NAMED_KEYS = {
    "Enter", "Backspace", "Tab", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
    "Home", "End", "PageUp", "PageDown", "Delete", "Shift", "Control", "Alt", "Meta",
}

_QWERTY_ROWS = ["qwertyuiop", "asdfghjkl", "zxcvbnm"]
_NEIGHBORS: dict[str, str] = {}
for _r, _row in enumerate(_QWERTY_ROWS):
    for _j, _ch in enumerate(_row):
        near = []
        for _rr in (_r - 1, _r, _r + 1):
            if 0 <= _rr < len(_QWERTY_ROWS):
                for _jj in (_j - 1, _j, _j + 1):
                    row2 = _QWERTY_ROWS[_rr]
                    if 0 <= _jj < len(row2) and row2[_jj] != _ch:
                        near.append(row2[_jj])
        _NEIGHBORS[_ch] = "".join(near)

_FAST_BIGRAMS = {"th", "he", "in", "er", "an", "re", "on", "at", "en", "nd", "ti", "es", "or", "te", "of", "ed", "is", "it", "al", "ar", "st", "to", "nt", "ng"}


@dataclass(frozen=True)
class KeyAction:
    key: str            # a character, or a named key such as "Backspace"
    delay: float        # seconds from the previous key's press to this press (keys may overlap)
    dwell: float        # seconds the key is held
    shift_lead: float = 0.06   # Shift goes down this long before a shifted key
    shift_lag: float = 0.0     # ...and comes up this long after its release (may be negative)


def needs_shift(key: str) -> bool:
    return key in US_LAYOUT and US_LAYOUT[key][1]


def plan_typing(text: str, persona: Persona | None = None, rng: random.Random | None = None,
                model=None, style: tuple[float, float] | None = None) -> list[KeyAction]:
    """Keystroke plan. With a learned ``model`` (LearnedKeys), timings come from real typists."""
    persona = persona or Persona()
    rng = rng or random.Random()
    learned = None
    if model is not None and text:
        keys = [US_LAYOUT.get(c, ("<s>", False)) for c in text]
        learned = model.timings(keys, style or model.style_for(persona.wpm))
    per_char = 60.0 / (persona.wpm * 5.0)
    actions: list[KeyAction] = []
    prev = ""
    for i, ch in enumerate(text):
        if learned is not None and ch in US_LAYOUT and i > 0:
            flight, dwell = learned[i]
            lead, lag = model.shift_timing() if needs_shift(ch) else (0.06, 0.0)
            actions.extend(_with_typo(ch, flight, dwell, persona, rng, lead, lag))
            prev = ch
            continue
        flight = per_char * rng.lognormvariate(-0.05, 0.35)
        if prev and (prev + ch).lower() in _FAST_BIGRAMS:
            flight *= 0.75
        if prev == " ":
            flight *= 1.15
            if rng.random() < 0.04:  # occasional pause between words
                flight += rng.uniform(0.25, 0.8)
        if ch.isupper() or (ch in US_LAYOUT and US_LAYOUT[ch][1] and not ch.isalpha()):
            flight += rng.uniform(0.04, 0.12)  # reaching for shift
        if i == 0:
            flight = rng.uniform(0.08, 0.25)
        if learned is not None and i == 0:
            dwell = learned[0][1]
        else:
            dwell = rng.lognormvariate(-2.45, 0.25)  # ~85 ms median
        actions.extend(_with_typo(ch, flight, dwell, persona, rng, 0.06 + rng.uniform(0, 0.05), rng.uniform(-0.04, 0.03)))
        prev = ch
    return actions


def _with_typo(ch: str, flight: float, dwell: float, persona: Persona, rng: random.Random,
               lead: float, lag: float) -> list[KeyAction]:
    """The key, occasionally preceded by a neighbouring-key slip that is noticed and erased."""
    out = []
    low = ch.lower()
    if persona.typo_rate and low in _NEIGHBORS and rng.random() < persona.typo_rate:
        wrong = rng.choice(_NEIGHBORS[low])
        wrong = wrong.upper() if ch.isupper() else wrong
        out.append(KeyAction(wrong, flight, dwell, lead, lag))
        out.append(KeyAction("Backspace", rng.uniform(0.25, 0.55), rng.lognormvariate(-2.6, 0.2)))
        flight = rng.uniform(0.12, 0.28)
    out.append(KeyAction(ch, flight, dwell, lead, lag))
    return out


def plan_scroll(delta_y: float, persona: Persona | None = None, rng: random.Random | None = None) -> list[tuple[float, float]]:
    """Return (deltaY, delay_before) wheel events that scroll roughly ``delta_y`` px."""
    persona = persona or Persona()
    rng = rng or random.Random()
    sign = 1 if delta_y >= 0 else -1
    remaining = abs(delta_y)
    events: list[tuple[float, float]] = []
    if persona.scroll_device == "wheel":
        notch = 100.0
        first = True
        while remaining > notch * 0.5:
            far = remaining > 800  # a long way to go: people spin the wheel in longer, quicker bursts
            burst = min(rng.randint(4, 10) if far else rng.randint(1, 5), max(1, round(remaining / notch)))
            for j in range(burst):
                gap = rng.uniform(0.08, 0.22) if far else rng.uniform(0.12, 0.45)
                delay = gap if (j == 0 and not first) else rng.uniform(0.018 if far else 0.025, 0.05 if far else 0.07)
                if first:
                    delay = rng.uniform(0.05, 0.15)
                    first = False
                events.append((sign * notch, delay))
                remaining -= notch
    else:  # trackpad: many small deltas with momentum decay
        while remaining > 1:
            flick = min(remaining, rng.uniform(900, 2200) if remaining > 1500 else rng.uniform(150, 600))
            v = flick * rng.uniform(0.18, 0.28)
            done = 0.0
            first_in_flick = True
            while done < flick and v > 0.8:
                d = min(v, flick - done)
                events.append((sign * round(d, 1), rng.uniform(0.15, 0.35) if first_in_flick and events else 1 / 60))
                first_in_flick = False
                done += d
                v *= rng.uniform(0.86, 0.93)
            remaining -= max(done, 1)
    return events
