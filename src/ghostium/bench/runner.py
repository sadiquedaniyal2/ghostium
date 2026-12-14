"""StealthBench runner: score automation stacks against the same probes.

    ghostium bench --contenders ghostium,patchright,playwright [--public]
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import AsyncIterator, Callable

from ..envvars import getenv

HERE = Path(__file__).parent

# Public detector pages. Verdicts are best-effort text checks; screenshots are
# always saved so results can be reviewed by eye.
PUBLIC_DETECTORS: list[dict] = [
    {"name": "sannysoft", "url": "https://bot.sannysoft.com/", "fail_js": "() => document.querySelectorAll('td.failed, .failed').length"},
    {"name": "rebrowser", "url": "https://bot-detector.rebrowser.net/"},
    {"name": "deviceandbrowserinfo", "url": "https://deviceandbrowserinfo.com/are_you_a_bot",
     "text_fail": ["you are a bot"], "text_pass": ["you are human"]},
    {"name": "creepjs", "url": "https://abrahamjuliot.github.io/creepjs/", "wait": 8},
    {"name": "browserscan", "url": "https://www.browserscan.net/bot-detection", "wait": 6},
    # network layer: TLS (JA4) and HTTP/2 fingerprints as the server sees them
    {"name": "tls_h2", "url": "https://tls.peet.ws/api/all", "wait": 1,
     "json_fields": {"ja4": ("tls", "ja4"), "h2": ("http2", "akamai_fingerprint_hash"), "ip": ("ip",)}},
    # TODO: reCAPTCHA v3 trust score via a self-hosted page with our own site key
    # (third-party score pages are unreliable). The runner already parses
    # {"score_regex": ...} entries.
]


# Which anti-bot vendor protects a site, from the cookies it sets.
VENDOR_COOKIES: dict[str, set[str]] = {
    "datadome": {"datadome"},
    "akamai": {"_abck", "bm_sz", "ak_bmsc", "bm_sv"},
    "perimeterx": {"_px3", "_pxvid", "_pxhd", "_px2"},
    "kasada": {"KP_UIDz", "KP_UIDz-ssn"},
    "imperva": {"reese84", "incap_ses", "visid_incap"},
    "cloudflare": {"__cf_bm", "cf_clearance"},
    "aws_waf": {"aws-waf-token"},
}


async def _run_target(page, url: str) -> dict:
    """A real protected site: did we get content or a challenge?"""
    from ..challenges import detect

    res: dict = {"url": url}
    try:
        resp = await page.goto(url, wait_until="load", timeout=45000)
        await asyncio.sleep(6)  # let JS challenges run and auto-resolve
        kind = await detect(page)
        res["status"] = resp.status if resp else None
        names = {c["name"] for c in await page.context.cookies(page.url)}
        res["vendor"] = next((v for v, marks in VENDOR_COOKIES.items() if names & marks), None)
        res["verdict"] = kind.value if kind else ("blocked" if res["status"] in (403, 429) else "pass")
    except Exception as e:  # noqa: BLE001
        res["verdict"] = "error"
        res["error"] = str(e)[:300]
    return res


REPORTS: dict[str, dict] = {}

# Self-hosted reCAPTCHA v3 scoring: create a v3 key at google.com/recaptcha/admin
# with domains "localhost" and "127.0.0.1", then set these env vars.
RECAPTCHA_SITE_KEY = getenv("GHOSTIUM_RECAPTCHA_SITE_KEY")
RECAPTCHA_SECRET = getenv("GHOSTIUM_RECAPTCHA_SECRET")

_RECAPTCHA_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>score</title>
<script src="https://www.google.com/recaptcha/api.js?render=%(key)s"></script></head>
<body><h1>reCAPTCHA v3 score</h1><pre id="out">waiting</pre><script>
grecaptcha.ready(() => setTimeout(async () => {
  const token = await grecaptcha.execute('%(key)s', {action: 'bench'});
  const r = await fetch('/recaptcha-verify', {method: 'POST', body: token});
  const text = await r.text();
  document.getElementById('out').textContent = text;
  const run = new URLSearchParams(location.search).get('report');
  if (run) await fetch('/report/' + encodeURIComponent(run), {method: 'POST', body: text}).catch(() => {});
  document.title = 'done';
}, %(delay)d));
</script></body></html>"""


def _siteverify(token: str) -> dict:
    import urllib.parse
    import urllib.request

    body = urllib.parse.urlencode({"secret": RECAPTCHA_SECRET, "response": token}).encode()
    with urllib.request.urlopen("https://www.google.com/recaptcha/api/siteverify", body, timeout=15) as r:
        return json.loads(r.read())


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *a) -> None:
        pass

    def do_GET(self) -> None:
        if self.path.startswith("/recaptcha.html") and RECAPTCHA_SITE_KEY:
            page = (_RECAPTCHA_PAGE % {"key": RECAPTCHA_SITE_KEY, "delay": 4000}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)
            return
        super().do_GET()

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)
        if self.path.startswith("/report/"):  # probe results from the un-automated baseline browser
            REPORTS[self.path[len("/report/"):]] = json.loads(body)
            self.send_response(204)
            self.end_headers()
        elif self.path == "/recaptcha-verify" and RECAPTCHA_SECRET:
            try:
                out = json.dumps(_siteverify(body.decode())).encode()
            except Exception as e:  # noqa: BLE001
                out = json.dumps({"success": False, "error": str(e)}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)
        else:
            self.send_response(404)
            self.end_headers()


@contextlib.contextmanager
def serve_probes():
    """Serve probe.html over http://127.0.0.1 (pages from file:// behave differently)."""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_QuietHandler, directory=str(HERE)))
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/probe.html"
    finally:
        srv.shutdown()


def find_chrome() -> str | None:
    import os
    import shutil

    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return shutil.which("google-chrome") or shutil.which("google-chrome-stable")


async def _baseline(probe_url: str, timeout: float = 40.0) -> dict:
    """Real Chrome launched like a user would: no CDP, no automation flags."""
    import subprocess
    import uuid

    chrome = find_chrome()
    if not chrome:
        raise RuntimeError("Google Chrome not found for the baseline run")
    run = uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="bench-base-") as d:
        proc = subprocess.Popen([chrome, f"--user-data-dir={d}", "--no-first-run", "--no-default-browser-check", f"{probe_url}?report={run}"])
        try:
            end = time.monotonic() + timeout
            while run not in REPORTS and time.monotonic() < end:
                await asyncio.sleep(0.25)
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
            await asyncio.sleep(1)  # let Chrome release the profile dir
    if run not in REPORTS:
        raise TimeoutError("baseline browser did not report")
    return REPORTS.pop(run)


# ----------------------------------------------------------------- contenders
@contextlib.asynccontextmanager
async def _ghostium(headless: bool, proxy: str | None) -> AsyncIterator:
    from ..browser import Ghostium

    async with Ghostium(headless=headless, proxy=proxy, coherence=proxy is not None, handle_challenges=False) as gb:
        page = await gb.new_page()
        yield page.raw, (gb.geo.timezone if gb.geo else None)


@contextlib.asynccontextmanager
async def _patchright(headless: bool, proxy: str | None) -> AsyncIterator:
    from patchright.async_api import async_playwright

    with tempfile.TemporaryDirectory(prefix="bench-") as d:
        async with async_playwright() as pw:
            kw = {"user_data_dir": d, "channel": "chrome", "headless": headless, "no_viewport": True}
            if proxy:
                kw["proxy"] = {"server": proxy}
            ctx = await pw.chromium.launch_persistent_context(**kw)
            try:
                yield (ctx.pages[0] if ctx.pages else await ctx.new_page()), None
            finally:
                await ctx.close()


@contextlib.asynccontextmanager
async def _playwright(headless: bool, proxy: str | None) -> AsyncIterator:
    try:
        from playwright.async_api import async_playwright
    except ImportError as e:
        raise RuntimeError("vanilla playwright not installed (pip install playwright)") from e
    async with async_playwright() as pw:
        kw = {"channel": "chrome", "headless": headless}
        if proxy:
            kw["proxy"] = {"server": proxy}
        browser = await pw.chromium.launch(**kw)
        try:
            yield await browser.new_page(), None
        finally:
            await browser.close()


CONTENDERS: dict[str, Callable] = {"ghostium": _ghostium, "patchright": _patchright, "playwright": _playwright}


# --------------------------------------------------------------------- runner
@dataclass
class ContenderResult:
    name: str
    score: float = 0.0
    graded: int = 0
    probes: list[dict] = field(default_factory=list)
    public: dict[str, dict] = field(default_factory=dict)
    error: str | None = None
    seconds: float = 0.0


def _score_verdict(v: dict) -> dict:
    if not v.get("success"):
        return {"verdict": "error", "error": str(v.get("error-codes") or v.get("error"))}
    s = float(v.get("score", 0))
    return {"score": s, "verdict": "pass" if s >= 0.7 else ("warn" if s >= 0.3 else "fail")}


async def _run_probes(page, url: str, tz: str | None) -> dict:
    await page.goto(url + (f"?tz={tz}" if tz else ""))
    await page.wait_for_function("() => document.title === 'done'", timeout=20000)
    return json.loads(await page.locator("#out").text_content())


async def _run_public(page, det: dict, outdir: Path, name: str) -> dict:
    res: dict = {"url": det["url"]}
    try:
        await page.goto(det["url"], wait_until="load", timeout=45000)
        await asyncio.sleep(det.get("wait", 4))
        shot = outdir / f"{name}-{det['name']}.png"
        await page.screenshot(path=str(shot), full_page=True)
        res["screenshot"] = shot.name
        if "fail_js" in det:
            res["failed_checks"] = await page.evaluate(det["fail_js"])
            res["verdict"] = "pass" if res["failed_checks"] == 0 else "fail"
        if "json_fields" in det:
            data = json.loads(await page.locator("body").inner_text())
            for key, path in det["json_fields"].items():
                v = data
                for part in path:
                    v = v.get(part) if isinstance(v, dict) else None
                res[key] = v
            res["verdict"] = "info"
        if "score_regex" in det:
            import re

            m = re.search(det["score_regex"], (await page.locator("body").inner_text()).lower())
            if m:
                res["score"] = float(m.group(1))
                res["verdict"] = "pass" if res["score"] >= 0.7 else ("warn" if res["score"] >= 0.3 else "fail")
        if "text_fail" in det:
            text = (await page.locator("body").inner_text()).lower()
            if any(t in text for t in det["text_fail"]):
                res["verdict"] = "fail"
            elif any(t in text for t in det.get("text_pass", [])):
                res["verdict"] = "pass"
        res.setdefault("verdict", "review")
    except Exception as e:  # noqa: BLE001
        res["verdict"] = "error"
        res["error"] = str(e)[:300]
    return res


async def run_bench(
    contenders: list[str],
    *,
    headless: bool = False,
    public: bool = False,
    proxy: str | None = None,
    targets: list[str] | None = None,
    outdir: Path = Path("bench-results"),
) -> list[ContenderResult]:
    outdir.mkdir(parents=True, exist_ok=True)
    results: list[ContenderResult] = []
    with serve_probes() as probe_url:
        for name in contenders:
            r = ContenderResult(name)
            t0 = time.monotonic()
            try:
                score_url = probe_url.replace("probe.html", "recaptcha.html")
                if name == "baseline":
                    data = await _baseline(probe_url)
                    r.score, r.graded, r.probes = data["score"], data["graded"], data["results"]
                    if RECAPTCHA_SITE_KEY and RECAPTCHA_SECRET:
                        r.public["recaptcha_v3"] = _score_verdict(await _baseline(score_url))
                    r.seconds = round(time.monotonic() - t0, 1)
                    results.append(r)
                    continue
                async with CONTENDERS[name](headless, proxy) as (page, tz):
                    data = await _run_probes(page, probe_url, tz)
                    r.score, r.graded, r.probes = data["score"], data["graded"], data["results"]
                    if RECAPTCHA_SITE_KEY and RECAPTCHA_SECRET:
                        await page.goto(score_url)
                        await page.wait_for_function("() => document.title === 'done'", timeout=30000)
                        r.public["recaptcha_v3"] = _score_verdict(json.loads(await page.locator("#out").text_content()))
                    if public:
                        for det in PUBLIC_DETECTORS:
                            r.public[det["name"]] = await _run_public(page, det, outdir, name)
                    for url in targets or []:
                        r.public[f"target:{url}"] = await _run_target(page, url)
            except Exception as e:  # noqa: BLE001
                r.error = f"{type(e).__name__}: {e}"[:500]
            r.seconds = round(time.monotonic() - t0, 1)
            results.append(r)

    (outdir / "results.json").write_text(json.dumps([r.__dict__ for r in results], indent=2, default=str), encoding="utf-8")
    (outdir / "results.md").write_text(to_markdown(results), encoding="utf-8")
    return results


def to_markdown(results: list[ContenderResult]) -> str:
    probe_ids: list[str] = []
    for r in results:
        for p in r.probes:
            if p["id"] not in probe_ids:
                probe_ids.append(p["id"])
    icon = {"pass": "✅", "warn": "⚠️", "fail": "❌", "info": "·"}
    lines = ["| Probe | " + " | ".join(r.name for r in results) + " |", "|---|" + "---|" * len(results)]
    for pid in probe_ids:
        row = [pid]
        for r in results:
            v = next((p["verdict"] for p in r.probes if p["id"] == pid), None)
            row.append(icon.get(v, "—"))
        lines.append("| " + " | ".join(row) + " |")
    lines.append("| **Score** | " + " | ".join(
        (f"**{r.score:g}/{r.graded}**" if not r.error else f"error: {r.error[:60]}") for r in results) + " |")
    public_names = sorted({k for r in results for k in r.public})
    if public_names:
        lines += ["", "| Public detector | " + " | ".join(r.name for r in results) + " |", "|---|" + "---|" * len(results)]
        def cell(d: dict) -> str:
            if not d:
                return "—"
            if "score" in d:
                return f"{d['verdict']} ({d['score']})"
            if "ja4" in d:
                return f"`{d.get('ja4')}`"
            if d.get("vendor"):
                return f"{d.get('verdict', '—')} [{d['vendor']}]"
            return d.get("verdict", "—")

        for n in public_names:
            lines.append("| " + n + " | " + " | ".join(cell(r.public.get(n, {})) for r in results) + " |")
    return "\n".join(lines) + "\n"
