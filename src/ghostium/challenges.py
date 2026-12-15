"""Detect anti-bot challenges and hand them to a human.

Ghostium does not solve CAPTCHAs. It (1) avoids triggering them, (2) waits out
automatic interstitials, and (3) pauses for a person when a real puzzle shows.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from enum import Enum
from typing import Awaitable, Callable


class Challenge(str, Enum):
    CLOUDFLARE_INTERSTITIAL = "cloudflare_interstitial"   # "Just a moment..." auto check
    TURNSTILE = "turnstile"
    RECAPTCHA = "recaptcha"
    HCAPTCHA = "hcaptcha"
    DATADOME = "datadome"
    PERIMETERX = "perimeterx"
    AKAMAI = "akamai"
    ARKOSE = "arkose"                 # FunCaptcha
    GEETEST = "geetest"
    AWS_WAF = "aws_waf"
    FRIENDLY_CAPTCHA = "friendly_captcha"
    MTCAPTCHA = "mtcaptcha"
    YANDEX = "yandex_smartcaptcha"
    KASADA = "kasada"
    IMAGE_CAPTCHA = "image_captcha"   # classic "type the characters" captcha
    GENERIC_BLOCK = "generic_block"


@dataclass(frozen=True)
class Snapshot:
    url: str
    title: str
    frames: tuple[str, ...]       # iframe src URLs
    markers: tuple[str, ...]      # ids/classes/attrs of interest that exist
    text: str                     # first part of body text, lowercased
    visible_frames: tuple[str, ...] = ()  # iframe srcs that are actually on screen


# Interactive puzzle frames: when one of these is visible, a person must act.
_PUZZLE_FRAMES = (
    "google.com/recaptcha/api2/bframe", "google.com/recaptcha/enterprise/bframe", "recaptcha.net/recaptcha/api2/bframe",
    "frame=challenge",          # hCaptcha challenge frame
    "arkoselabs.com", "funcaptcha.com",
    "geo.captcha-delivery.com",
)


_SNAPSHOT_JS = r"""() => {
  const q = s => !!document.querySelector(s);
  const markers = [];
  const checks = {
    'cf-chl': '#challenge-form, #challenge-running, #cf-challenge-running, .cf-browser-verification, #cf-chl-widget, [id^=cf-chl]',
    'cf-turnstile': '.cf-turnstile, [data-sitekey][class*=turnstile], input[name=cf-turnstile-response]',
    'g-recaptcha': '.g-recaptcha, #g-recaptcha-response, [data-sitekey][class*=recaptcha]',
    'h-captcha': '.h-captcha, [data-hcaptcha-widget-id], textarea[name=h-captcha-response]',
    'px-captcha': '#px-captcha, [id^=px-captcha]',
    'geetest': '.geetest_holder, .geetest_panel, [class^=geetest_]',
    'aws-waf': '#captcha-container awswaf-captcha, awswaf-captcha, #aws-waf-token',
    'friendly': '.frc-captcha',
    'mtcaptcha': '.mtcaptcha, #mtcaptcha-iframe-1',
    'yandex': '.smart-captcha, [data-testid=checkbox-captcha]',
    // Kasada's SDK script (we run in an isolated world, so page globals like KPSDK are invisible)
    'kasada': 'script[src*="ips.js"], script[src*="/149e9513-"]',
  };
  for (const [k, s] of Object.entries(checks)) if (q(s)) markers.push(k);
  const shown = f => { const r = f.getBoundingClientRect(); const s = getComputedStyle(f);
    return r.width > 30 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1; };
  // classic image captcha: only when actually on screen
  if ([...document.querySelectorAll('img[src*=captcha i], img[alt*=captcha i], input[name*=captcha i]')].some(e => {
        const r = e.getBoundingClientRect(); return r.width > 10 && r.height > 10; })) markers.push('image-captcha');
  const iframes = [...document.querySelectorAll('iframe')];
  const vis = iframes.filter(shown).map(f => f.src || '');
  // must-do checkbox widgets that are on screen
  if (vis.some(s => /recaptcha\/(api2|enterprise)\/anchor/.test(s) && !/size=invisible/.test(s))) markers.push('rc-checkbox');
  if (vis.some(s => /hcaptcha/.test(s) && /frame=checkbox/.test(s) && !/size=invisible/.test(s))) markers.push('hc-checkbox');
  if (vis.some(s => /challenges\.cloudflare\.com/.test(s))) markers.push('ts-widget');
  // a widget already produced its token
  if ([...document.querySelectorAll('[name=g-recaptcha-response], [name=h-captcha-response], [name=cf-turnstile-response]')]
        .some(e => (e.value || '').length > 20)) markers.push('solved');
  return {
    url: location.href,
    title: document.title || '',
    visible_frames: iframes.filter(shown).map(f => f.src || '').filter(Boolean),
    frames: iframes.map(f => f.src || '').filter(Boolean),
    markers,
    text: (document.body ? document.body.innerText : '').slice(0, 3000).toLowerCase(),
  };
}"""


_BLOCK_PHRASES = (
    "verify you are human", "verify you're human", "verify that you are human", "confirm you are human",
    "are you a robot", "i'm not a robot", "i am not a robot", "not a bot", "unusual traffic",
    "press & hold", "press and hold", "complete the security check", "checking your browser",
    "prove you are human", "human verification",
)


def classify(s: Snapshot) -> Challenge | None:
    """Pure classification so it can be unit-tested on recorded snapshots."""
    title = s.title.lower()
    frames = " ".join(s.frames).lower()
    m = set(s.markers)

    if "geo.captcha-delivery.com" in frames or "captcha-delivery.com" in s.url:
        return Challenge.DATADOME
    if "px-captcha" in m or "px-cloud.net" in frames or "perimeterx" in s.text:
        return Challenge.PERIMETERX
    if "cf-chl" in m or title in {"just a moment...", "attention required! | cloudflare"} or "/cdn-cgi/challenge-platform/" in s.url:
        if "challenges.cloudflare.com" in frames or "cf-turnstile" in m:
            return Challenge.TURNSTILE
        return Challenge.CLOUDFLARE_INTERSTITIAL
    if "challenges.cloudflare.com" in frames or "cf-turnstile" in m:
        return Challenge.TURNSTILE
    if "arkoselabs.com" in frames or "funcaptcha.com" in frames:
        return Challenge.ARKOSE
    if "geetest" in m or "geetest.com" in frames:
        return Challenge.GEETEST
    if "aws-waf" in m or "awswaf.com" in frames:
        return Challenge.AWS_WAF
    if "hcaptcha.com" in frames or "h-captcha" in m:
        return Challenge.HCAPTCHA
    if "google.com/recaptcha" in frames or "recaptcha.net" in frames or "g-recaptcha" in m:
        return Challenge.RECAPTCHA
    if "friendly" in m:
        return Challenge.FRIENDLY_CAPTCHA
    if "mtcaptcha" in m:
        return Challenge.MTCAPTCHA
    if "yandex" in m or "smartcaptcha" in frames:
        return Challenge.YANDEX
    if "kasada" in m and s.text.strip() == "":
        return Challenge.KASADA  # Kasada blocks render an empty page while its SDK runs
    if title == "access denied" and "reference #" in s.text:
        return Challenge.AKAMAI
    if "image-captcha" in m:
        return Challenge.IMAGE_CAPTCHA
    if any(p in s.text for p in _BLOCK_PHRASES):
        return Challenge.GENERIC_BLOCK
    return None


def puzzle_visible(s: Snapshot) -> bool:
    """True when an interactive puzzle is on screen (a person must act)."""
    vis = " ".join(s.visible_frames).lower()
    return any(p in vis for p in _PUZZLE_FRAMES) or bool({"geetest", "aws-waf", "image-captcha"} & set(s.markers))


_VENDOR_FRAME_HOSTS = ("google.com/recaptcha", "recaptcha.net", "hcaptcha.com", "challenges.cloudflare.com",
                       "arkoselabs.com", "funcaptcha.com", "captcha-delivery.com", "geetest.com")


async def snapshot(page) -> Snapshot:
    """Snapshot the page *and* its nested site frames (captchas often live in embedded login frames)."""
    d = await page.evaluate(_SNAPSHOT_JS)
    frames, markers, visible = list(d["frames"]), list(d["markers"]), list(d["visible_frames"])
    for fr in page.frames:
        if fr == page.main_frame or any(h in (fr.url or "") for h in _VENDOR_FRAME_HOSTS):
            continue  # vendor frames are the widgets themselves; inspect only the site's own frames
        try:
            sub = await fr.evaluate(_SNAPSHOT_JS)
        except Exception:  # noqa: BLE001 - detached / navigating frame
            continue
        frames += sub["frames"]
        visible += sub["visible_frames"]
        markers += [m for m in sub["markers"] if m not in markers]
    return Snapshot(d["url"], d["title"], tuple(frames), tuple(markers), d["text"], tuple(visible))


def must_act(s: Snapshot) -> Challenge | None:
    """Pure blocking decision (unit-testable): the challenge a person/click must handle now."""
    kind = classify(s)
    m = set(s.markers)
    solved = "solved" in m
    if kind in _ALWAYS_BLOCKING:
        return kind
    if kind is not None and puzzle_visible(s):
        return kind
    if not solved and ({"rc-checkbox", "hc-checkbox"} & m or (kind == Challenge.TURNSTILE and "ts-widget" in m)):
        return kind or Challenge.RECAPTCHA
    return None


async def detect(page) -> Challenge | None:
    try:
        return classify(await snapshot(page))
    except Exception:  # noqa: BLE001 - navigation in progress etc.
        return None


async def blocking(page) -> Challenge | None:
    """The challenge if it currently blocks progress, else None.

    Full-page blocks and interstitials always block. Widget captchas (reCAPTCHA,
    hCaptcha, Arkose, ...) block when their puzzle is visible; an invisible
    reCAPTCHA v3 badge or an unsolved-but-idle widget on a form does not.
    """
    try:
        return must_act(await snapshot(page))
    except Exception:  # noqa: BLE001
        return None


# Turnstile is not here: a solved Turnstile widget on a form must not block.
_ALWAYS_BLOCKING = {
    Challenge.CLOUDFLARE_INTERSTITIAL, Challenge.DATADOME, Challenge.PERIMETERX,
    Challenge.AKAMAI, Challenge.GENERIC_BLOCK, Challenge.KASADA,
}


async def checkbox_box(page) -> dict | None:
    """Viewport rect of an unchecked "I'm not a robot" style checkbox, if one is on screen."""
    candidates = [
        ('iframe[src*="recaptcha/api2/anchor"]:not([src*="size=invisible"]), '
         'iframe[src*="recaptcha/enterprise/anchor"]:not([src*="size=invisible"])', "#recaptcha-anchor"),
        ('iframe[src*="hcaptcha"][src*="frame=checkbox"]', "#checkbox"),
    ]
    for frame_sel, inner in candidates:
        try:
            if await page.locator(frame_sel).count():
                box = await page.frame_locator(frame_sel).first.locator(inner).bounding_box(timeout=3000)
                if box:
                    return box
        except Exception:  # noqa: BLE001
            continue
    try:  # Turnstile renders inside a closed shadow root: target the checkbox area of its iframe
        loc = page.locator('iframe[src*="challenges.cloudflare.com"]').first
        if await loc.count():
            b = await loc.bounding_box()
            if b and b["width"] > 100:
                return {"x": b["x"] + 16, "y": b["y"] + b["height"] / 2 - 12, "width": 24, "height": 24}
    except Exception:  # noqa: BLE001
        pass
    return await _generic_checkbox(page)


# Unknown vendor: a visible, unchecked checkbox whose nearby text talks about robots/humans.
_GENERIC_CHECKBOX_JS = r"""() => {
  const re = /robot|human|verif|captcha|security check|not a bot/i;
  const seen = [];
  const walk = (root) => {
    for (const el of root.querySelectorAll('input[type=checkbox], [role=checkbox], *')) {
      if (el.shadowRoot) walk(el.shadowRoot);
      if (!el.matches('input[type=checkbox], [role=checkbox]')) continue;
      if (el.checked || el.getAttribute('aria-checked') === 'true') continue;
      const r = el.getBoundingClientRect();
      const cs = getComputedStyle(el);
      if (r.width < 8 || r.height < 8 || cs.visibility === 'hidden' || +cs.opacity === 0) continue;
      let n = el, txt = (el.getAttribute('aria-label') || '');
      for (let i = 0; i < 4 && n && !re.test(txt); i++) { n = n.parentElement; txt = n ? n.innerText || '' : ''; }
      if (re.test(txt) && txt.length < 400) seen.push(el);
    }
  };
  walk(document);
  return seen[0] || null;
}"""


async def _generic_checkbox(page) -> dict | None:
    for frame in page.frames:
        try:
            handle = await frame.evaluate_handle(_GENERIC_CHECKBOX_JS)
            el = handle.as_element()
            if el is not None:
                box = await el.bounding_box()  # main-viewport coordinates, even inside iframes
                if box and box["width"] > 0:
                    return box
        except Exception:  # noqa: BLE001  (detached / cross-process frame mid-navigation)
            continue
    return None


async def wait_for_clear(
    page,
    *,
    auto_wait: float = 15.0,
    human_timeout: float = 300.0,
    on_handoff: Callable[[Challenge, str], Awaitable[None] | None] | None = None,
    click_checkbox: Callable[[dict], Awaitable[None]] | None = None,
    poll: float = 1.0,
    appear: float = 0.0,
) -> Challenge | None:
    """Wait until no blocking challenge remains.

    0. If none is on the page yet, keep looking for up to ``appear`` seconds: after a
       submit, a captcha often shows only once a modal has opened and loaded.

    1. Give automatic checks (Cloudflare interstitial, Turnstile managed mode)
       ``auto_wait`` seconds to pass on their own. If a checkbox widget is on
       screen ("I'm not a robot"), click it like a person via ``click_checkbox``.
       With good trust it passes without a puzzle.
    2. If still blocked (a puzzle appeared), call ``on_handoff(kind, url)`` so a
       person can solve it, and wait up to ``human_timeout``.

    Returns the challenge that was encountered (None if the page was clean).
    Raises TimeoutError if it never clears.
    """
    loop = asyncio.get_running_loop()
    first = await blocking(page)
    appear_end = loop.time() + appear
    while first is None and loop.time() < appear_end:
        await asyncio.sleep(min(0.5, poll))
        first = await blocking(page)
    if first is None:
        return await detect(page)  # report non-blocking widgets (e.g. reCAPTCHA v3) too
    clicked = 0
    end = loop.time() + auto_wait
    while loop.time() < end:
        if click_checkbox is not None and clicked < 2:
            s = await snapshot(page)
            if not puzzle_visible(s) and "solved" not in s.markers and (box := await checkbox_box(page)):
                await asyncio.sleep(random.uniform(0.6, 1.6))  # a person reads the widget first
                await click_checkbox(box)
                clicked += 1
        await asyncio.sleep(poll)
        if await blocking(page) is None:
            return first

    current = await blocking(page)
    if current is None:
        return first
    if on_handoff is not None:
        res = on_handoff(current, page.url)
        if asyncio.iscoroutine(res):
            await res
    else:
        import logging

        logging.getLogger("ghostium").warning(
            "%s needs a human at %s: solve it in the browser window (waiting %.0fs)", current.value, page.url, human_timeout)
    end = loop.time() + human_timeout
    while loop.time() < end:
        await asyncio.sleep(poll)
        if await blocking(page) is None:
            return first
    raise TimeoutError(f"challenge {current.value} not cleared within {human_timeout:.0f}s")
