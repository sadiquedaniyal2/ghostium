"""Detect anti-bot challenges and hand them to a human.

Ghostium does not solve CAPTCHAs. It (1) avoids triggering them, (2) waits out
automatic interstitials, and (3) pauses for a person when a real puzzle shows.
"""

from __future__ import annotations

import asyncio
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
    'image-captcha': 'img[src*=captcha i], img[alt*=captcha i], input[name*=captcha i]',
  };
  for (const [k, s] of Object.entries(checks)) if (q(s)) markers.push(k);
  if (window.KPSDK) markers.push('kasada');
  const shown = f => { const r = f.getBoundingClientRect(); const s = getComputedStyle(f);
    return r.width > 30 && r.height > 30 && s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity || '1') > 0.1; };
  const iframes = [...document.querySelectorAll('iframe')];
  return {
    url: location.href,
    title: document.title || '',
    visible_frames: iframes.filter(shown).map(f => f.src || '').filter(Boolean),
    frames: iframes.map(f => f.src || '').filter(Boolean),
    markers,
    text: (document.body ? document.body.innerText : '').slice(0, 3000).toLowerCase(),
  };
}"""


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
    if any(p in s.text for p in ("verify you are human", "are you a robot", "unusual traffic", "press & hold", "press and hold")):
        return Challenge.GENERIC_BLOCK
    return None


def puzzle_visible(s: Snapshot) -> bool:
    """True when an interactive puzzle is on screen (a person must act)."""
    vis = " ".join(s.visible_frames).lower()
    return any(p in vis for p in _PUZZLE_FRAMES) or bool({"geetest", "aws-waf", "image-captcha"} & set(s.markers))


async def snapshot(page) -> Snapshot:
    d = await page.evaluate(_SNAPSHOT_JS)
    return Snapshot(d["url"], d["title"], tuple(d["frames"]), tuple(d["markers"]), d["text"], tuple(d["visible_frames"]))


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
        s = await snapshot(page)
    except Exception:  # noqa: BLE001
        return None
    kind = classify(s)
    if kind in _ALWAYS_BLOCKING:
        return kind
    if kind is not None and puzzle_visible(s):
        return kind
    return None


_ALWAYS_BLOCKING = {
    Challenge.CLOUDFLARE_INTERSTITIAL, Challenge.DATADOME, Challenge.PERIMETERX,
    Challenge.AKAMAI, Challenge.GENERIC_BLOCK, Challenge.TURNSTILE, Challenge.KASADA,
}


async def wait_for_clear(
    page,
    *,
    auto_wait: float = 15.0,
    human_timeout: float = 300.0,
    on_handoff: Callable[[Challenge, str], Awaitable[None] | None] | None = None,
    poll: float = 1.0,
) -> Challenge | None:
    """Wait until no blocking challenge remains.

    1. Give automatic checks (Cloudflare interstitial, Turnstile managed mode)
       ``auto_wait`` seconds to pass on their own.
    2. If still blocked, call ``on_handoff(kind, url)`` so a person can solve it
       in the visible window / live view, and wait up to ``human_timeout``.

    Returns the challenge that was encountered (None if the page was clean).
    Raises TimeoutError if it never clears.
    """
    loop = asyncio.get_running_loop()
    first = await blocking(page)
    if first is None:
        return await detect(page)  # report non-blocking widgets (e.g. reCAPTCHA v3) too
    end = loop.time() + auto_wait
    while loop.time() < end:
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
