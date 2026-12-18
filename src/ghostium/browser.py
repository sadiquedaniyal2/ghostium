"""The main entry point: ``Ghostium``.

    async with Ghostium(proxy="socks5://user:pass@host:1080", profile="acct1") as gb:
        page = await gb.new_page()
        await page.goto("https://example.com")
        await page.human.click("text=More information")
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import challenges
from .geo import GeoInfo, lookup_exit
from .human import Human, Persona
from .proxy import Proxy, ProxyForwarder, ProxyPool
from .paths import HOME as GHOSTIUM_HOME

log = logging.getLogger("ghostium")

# profiles, models, IP history; GHOSTIUM_HOME moves it (e.g. onto a data volume)
DEFAULT_HOME = GHOSTIUM_HOME
# (channel, executable) -> the UA string that browser reports when headed
_UA_CACHE: dict[tuple, str | None] = {}

# Headless Chrome pretends to be an 800x600 monitor. Real desktop screens in CSS pixels,
# with the scaling Windows/macOS apply (a 1920x1080 laptop at 125% is 1536x864 @1.25).
HEADLESS_SCREENS = [
    ((1920, 1080, 1.0), 40), ((1536, 864, 1.25), 14), ((1366, 768, 1.0), 10), ((2560, 1440, 1.0), 9),
    ((1280, 720, 1.5), 7), ((1440, 900, 1.0), 6), ((1600, 900, 1.0), 6), ((1920, 1080, 2.0), 4), ((1280, 800, 1.0), 4),
]


def set_chrome_prefs(user_data_dir: str | Path, prefs: dict) -> None:
    """Merge ``prefs`` into the profile's Preferences file before Chrome starts."""
    import json

    path = Path(user_data_dir) / "Default" / "Preferences"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cur = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        cur = {}

    def merge(a: dict, b: dict) -> dict:
        for k, v in b.items():
            a[k] = merge(a.get(k, {}) if isinstance(a.get(k), dict) else {}, v) if isinstance(v, dict) else v
        return a

    path.write_text(json.dumps(merge(cur, prefs)), encoding="utf-8")


def accept_languages(locale: str) -> str:
    """The language list Chrome ships for ``locale`` (e.g. de-DE -> "de-DE,de,en-US,en")."""
    base = locale.split("-")[0]
    langs = [locale, base] + (["en-US", "en"] if base != "en" else [])
    return ",".join(dict.fromkeys(langs))


def find_brave() -> str:
    import os
    import shutil

    candidates = [
        os.path.expandvars(r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        shutil.which("brave-browser") or "", shutil.which("brave") or "",
    ]
    for c in candidates:
        if c and Path(c).exists():
            return c
    raise FileNotFoundError("Brave not found: install it or pass engine='<path to brave executable>'")


def headless_screen_args(seed: str | None) -> list[str]:
    """A believable monitor + window for headless mode (stable per profile)."""
    rng = random.Random(seed)
    (w, h, dpr), = rng.choices([s for s, _ in HEADLESS_SCREENS], weights=[n for _, n in HEADLESS_SCREENS])
    if sys.platform == "darwin":
        top, bottom = 25, 0          # menu bar
    elif sys.platform == "win32":
        top, bottom = 0, 48          # taskbar
    else:
        top, bottom = 32, 0          # GNOME top bar
    aw, ah = w, h - top - bottom
    if rng.random() < 0.45:          # window filling the work area
        ww, wh, x, y = aw, ah, 0, top
    else:                            # a normal floating window
        ww, wh = int(aw * rng.uniform(0.7, 0.95)), int(ah * rng.uniform(0.75, 0.97))
        x, y = rng.randint(0, aw - ww), top + rng.randint(0, ah - wh)
    # --screen-info takes physical pixels; window size/position are CSS pixels
    px = lambda v: round(v * dpr)  # noqa: E731
    info = f"{{0,0 {px(w)}x{px(h)} devicePixelRatio={dpr} workAreaTop={px(top)} workAreaBottom={px(bottom)}}}"
    return [f"--screen-info={info}", f"--window-size={ww},{wh}", f"--window-position={x},{y}"]


@dataclass
class Profile:
    """Persistent identity: browser storage + bound proxy session + persona + geo."""

    name: str
    dir: Path
    persona: Persona
    proxy: str | None = None
    geo: dict | None = None
    proxy_session: str | None = None

    @classmethod
    def load_or_create(cls, name: str, home: Path = DEFAULT_HOME) -> Profile:
        d = home / "profiles" / name
        meta = d / "ghostium.json"
        if meta.exists():
            data = json.loads(meta.read_text(encoding="utf-8"))
            return cls(name, d, Persona.from_dict(data.get("persona", {})), data.get("proxy"), data.get("geo"),
                       data.get("proxy_session"))
        d.mkdir(parents=True, exist_ok=True)
        p = cls(name, d, Persona.random(random.Random()))
        p.save()
        return p

    def save(self) -> None:
        data = {"persona": self.persona.to_dict(), "proxy": self.proxy, "geo": self.geo, "proxy_session": self.proxy_session}
        (self.dir / "ghostium.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    @property
    def user_data_dir(self) -> Path:
        return self.dir / "chrome"


class GhostPage:
    """A Playwright ``Page`` plus ``.human`` and ``.challenge`` helpers.

    Every Playwright attribute is delegated, so existing code keeps working.
    """

    WATCH_INTERVAL = 1.5

    def __init__(self, page, human: Human, owner: Ghostium) -> None:
        self._page = page
        self.human = human
        self._owner = owner
        self._blocked = False
        self._handling = False
        self._watcher: asyncio.Task | None = None
        if owner.handle_challenges:
            human.before_action = self._ensure_clear
            self._watcher = asyncio.get_running_loop().create_task(self._watch())
            page.on("close", lambda *_: self._watcher and self._watcher.cancel())

    async def _watch(self) -> None:
        """Background check for challenges that appear later (e.g. after a submit)."""
        while not self._page.is_closed():
            await asyncio.sleep(self.WATCH_INTERVAL)
            if not self._handling:
                self._blocked = await challenges.blocking(self._page) is not None

    async def _ensure_clear(self) -> None:
        if self._blocked and not self._handling:
            hit = await self.wait_for_clear(appear=0)
            if hit is not None:
                self._owner._report_challenge(hit)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._page, name)

    @property
    def raw(self):
        return self._page

    async def challenge(self) -> challenges.Challenge | None:
        return await challenges.detect(self._page)

    async def wait_for_clear(self, *, appear: float = 8.0, **kw) -> challenges.Challenge | None:
        """Wait out / click through / hand off any blocking challenge. Call after a submit
        if your next step doesn't use ``page.human`` (human actions do this automatically).

        ``appear``: seconds to keep watching for a challenge that is still loading (a modal
        that opens, spins, then shows a captcha). Returns as soon as one shows; 0 checks once."""
        kw["appear"] = appear
        kw.setdefault("on_handoff", self._owner.on_challenge)
        if self._owner.click_checkboxes:
            kw.setdefault("click_checkbox", self.human.click_box)
        self._handling = True
        try:
            return await challenges.wait_for_clear(self._page, **kw)
        finally:
            self._handling = False
            self._blocked = False

    async def goto(self, url: str, *, via: str | None = None, **kw):
        """Navigate, then (by default) wait out interstitials / hand off real challenges.

        ``via``: "address_bar" types the URL into the omnibox with OS-level input
        (browser-initiated, no CDP navigation; default in OS input mode), or "cdp"
        (Page.navigate, like Playwright). CDP navigation intermittently exposes
        zeroed window geometry to early page scripts; see docs/FINDINGS.md.
        """
        handle = kw.pop("handle_challenges", self._owner.handle_challenges)
        via = via or self._owner.navigate
        if via == "auto":
            # X11 without a window manager: the omnibox popup window steals keyboard focus
            # (focus follows the pointer), so typed URLs can get lost. Windows only for now.
            via = "address_bar" if self.human.backend.name == "os" and sys.platform == "win32" else "cdp"
        if via == "address_bar":
            resp = await self._address_bar(url, kw.get("timeout"))
        else:
            resp = await self._page.goto(url, **kw)
        if handle:
            hit = await self.wait_for_clear(appear=0)
            if hit is not None:
                self._owner._report_challenge(hit)
        return resp

    async def _address_bar(self, url: str, timeout: float | None):
        if self.human.backend.name != "os":
            raise RuntimeError("address-bar navigation needs OS-level input (input='os')")
        h = self.human

        async def focus_omnibox():
            await h.backend.key("Control", True)
            try:
                await h._press("l")
            finally:
                await h.backend.key("Control", False)

        async with self._page.expect_navigation(timeout=timeout or 60000, wait_until="load") as nav:
            await h._guarded(focus_omnibox)
            await h.pause(0.2, 0.5)
            await h.type(None, url)
            await h.pause(0.15, 0.4)
            await h.press("Enter")
        return await nav.value


@dataclass
class Ghostium:
    """Launch a stealth browser session.

    Args:
        proxy: proxy URL, ``Proxy``, or ``ProxyPool`` (a sticky session per profile is used).
        profile: profile name for a persistent identity (None = throwaway profile).
        engine: "chrome" (installed Google Chrome, default), "msedge", "brave",
            "chromium" (bundled), or a path to any Chromium-based build (e.g. Clearcote).
            Firefox-based browsers (Camoufox) are not supported yet.
        headless: headful is strongly preferred; headless is more detectable.
        input: "cdp" (default via "auto": your mouse and keyboard stay free), or "os" (real OS
            input: moves the actual cursor; used automatically only on a private virtual display).
        coherence: align timezone and geolocation with the proxy's exit IP.
        match_language: also switch the content language to the exit country's (e.g. de-DE
            for a German IP). Off by default: English browsers are common everywhere, and
            sites then serve their English pages, so text-based steps keep working.
            ``locale="de-DE"`` sets a language explicitly.
        persona: override the behavior persona (default: random, stable per profile).
        navigate: "auto" (address bar in OS input mode, else CDP), "address_bar", or "cdp".
        handle_challenges: after goto() and before every human action, wait out
            interstitials and hand off visible puzzles to a person.
        click_checkboxes: click "I'm not a robot" checkboxes like a person (no puzzle solving).
        on_challenge: callback(kind, url) when a human is needed.
        rotate_on_block: report the proxy as banned and rotate when a block is detected.
        grant_geolocation: pre-allow location access (off: the permission stays "prompt",
            as on a real fresh browser; the spoofed position is used once allowed).
        proxy_country: two-letter country for residential gateways (written into the
            session username; the exit is checked and re-rolled if it lands elsewhere).
        proxy_rotation: "sticky" (a profile keeps its proxy session, so the same IP, across
            runs) or "per_run" (a new session and IP at every start).
        proxy_session_minutes: ask the provider to hold each IP this long (where supported).
        ip_cooldown_minutes: 0 = exit IPs may be reused. Otherwise a gateway session whose
            exit IP was used by another session within this many minutes is re-rolled.
        cdp_url: attach to a browser that is already running (``http://127.0.0.1:9222`` from
            ``chrome --remote-debugging-port=9222``, an antidetect browser's debug port, or a
            ``ws://`` endpoint) instead of launching one. Its own profile, proxy and fingerprint
            are kept; launch options (proxy, profile, engine, timezone ...) are ignored.
            ``close()`` disconnects and leaves that browser running.
    """

    proxy: str | Proxy | ProxyPool | list | None = None
    profile: str | None = None
    persona: Persona | None = None
    engine: str = "chrome"
    headless: bool = False
    display: str | None = None
    input: str = "auto"
    coherence: bool = True
    navigate: str = "auto"
    handle_challenges: bool = True
    click_checkboxes: bool = True
    on_challenge: Callable[[challenges.Challenge, str], Awaitable[None] | None] | None = None
    rotate_on_block: bool = True
    timezone: str | None = None
    locale: str | None = None
    match_language: bool = False
    grant_geolocation: bool = False
    proxy_country: str | None = None
    proxy_rotation: str = "sticky"
    proxy_session_minutes: int | None = None
    ip_cooldown_minutes: float = 0.0
    extra_args: list[str] = field(default_factory=list)
    extensions: list[str | Path] = field(default_factory=list)
    home: Path = DEFAULT_HOME
    cdp_url: str | None = None

    # runtime state
    context: Any = field(default=None, init=False, repr=False)
    geo: GeoInfo | None = field(default=None, init=False)
    _pw: Any = field(default=None, init=False, repr=False)
    _forwarder: ProxyForwarder | None = field(default=None, init=False, repr=False)
    _upstream: Proxy | None = field(default=None, init=False, repr=False)
    _profile: Profile | None = field(default=None, init=False, repr=False)
    _tmpdir: str | None = field(default=None, init=False, repr=False)
    _vdisplay: Any = field(default=None, init=False, repr=False)
    _browser: Any = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        # ergonomic proxy inputs: a list of URLs, or a path to a proxies file
        if isinstance(self.proxy, (list, tuple)):
            self.proxy = ProxyPool.from_list(self.proxy)
        elif isinstance(self.proxy, str) and "://" not in self.proxy and Path(self.proxy).is_file():
            self.proxy = ProxyPool.from_file(self.proxy)
        self.home = Path(self.home)

    @classmethod
    def from_config(cls, path: str | Path, **overrides) -> Ghostium:
        """Load options from a JSON file (keys = constructor arguments)."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data.get("persona"), dict):
            data["persona"] = Persona.from_dict(data["persona"])
        return cls(**(data | overrides))

    # ------------------------------------------------------------- lifecycle
    async def __aenter__(self) -> Ghostium:
        await self.start()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    def _resolve_input(self) -> str:
        if self.input != "auto":
            return self.input
        # Your own mouse and keyboard are never taken over by default: CDP input reaches the
        # page as trusted events with the same fields as hardware input (F-004). OS input is
        # used automatically only on a private virtual display, whose cursor is nobody's.
        if self._vdisplay is not None and not self.headless:
            return "os"
        return "cdp"

    @property
    def _display_name(self) -> str | None:
        if self._vdisplay is not None:
            return self._vdisplay.name
        if self.display and self.display != "virtual":
            return self.display
        return None

    def _pick_upstream(self, *, fresh: bool = False) -> Proxy | None:
        """The upstream for this session. ``fresh``: a new session (new IP) even if sticky."""
        if self.proxy is None:
            return None
        sticky = self.proxy_rotation == "sticky" and not fresh
        if self.proxy_rotation not in ("sticky", "per_run"):
            raise ValueError("proxy_rotation must be 'sticky' or 'per_run'")
        if isinstance(self.proxy, ProxyPool):
            if sticky and self._profile and self._profile.proxy:
                return Proxy.parse(self._profile.proxy)
            up = self.proxy.acquire((self.profile or "default") if sticky else None, country=self.proxy_country)
            if self._profile and self.proxy_rotation == "sticky":
                self._profile.proxy = up.url()  # sticky binding survives restarts
                self._profile.save()
            return up
        base = Proxy.parse(self.proxy)
        sid = None
        if self._profile and self.proxy_rotation == "sticky" and base.rotatable:
            if fresh or not self._profile.proxy_session:
                from .proxy.providers import new_session_id

                prov = base.provider
                self._profile.proxy_session = new_session_id(digits_only=bool(prov and prov.digits_only))
                self._profile.save()
            sid = self._profile.proxy_session
        return base.with_session(sid, country=self.proxy_country, minutes=self.proxy_session_minutes)

    def _exit_problem(self, geo: GeoInfo) -> str | None:
        if self.proxy_country and geo.country.upper() != self.proxy_country.upper():
            return f"exit is in {geo.country}, wanted {self.proxy_country.upper()}"
        if self.ip_cooldown_minutes > 0:
            from .proxy.history import IPHistory

            mins = IPHistory(self.home / "ip_history.json").recently_used(
                geo.ip, self.ip_cooldown_minutes, by_other_than=self.profile)
            if mins is not None:
                return f"exit IP was used {mins:.0f} min ago (cooldown {self.ip_cooldown_minutes:g} min)"
        return None

    async def _check_exit(self, *, attempts: int = 6) -> GeoInfo:
        """Look up the exit IP; re-roll gateway sessions that miss the country or the cooldown."""
        import logging

        log = logging.getLogger("ghostium.proxy")
        for i in range(attempts):
            geo = await lookup_exit(self._forwarder.url)
            why = self._exit_problem(geo)
            if why is None:
                break
            if not self._upstream.rotatable or i == attempts - 1:
                log.warning("proxy exit kept despite: %s", why)
                break
            log.info("new proxy session: %s", why)
            self._upstream = self._pick_upstream(fresh=True)
            self._forwarder.set_upstream(self._upstream)
        if self.ip_cooldown_minutes > 0:
            from .proxy.history import IPHistory

            IPHistory(self.home / "ip_history.json").record(geo.ip, self.profile)
        return geo

    async def start(self) -> Ghostium:
        from patchright.async_api import async_playwright

        if self.context is not None:
            return self
        if self.cdp_url:
            return await self._attach(async_playwright)
        ext_dirs = self._extension_dirs()  # a bad path fails before anything is started
        if self.profile:
            self._profile = Profile.load_or_create(self.profile, self.home)
            user_data_dir = str(self._profile.user_data_dir)
            if self.persona is not None:
                self._profile.persona = self.persona
                self._profile.save()
            self.persona = self._profile.persona
        else:
            self._tmpdir = tempfile.mkdtemp(prefix="ghostium-")
            user_data_dir = self._tmpdir
            self.persona = self.persona or Persona.random()

        self._upstream = self._pick_upstream()

        if self._upstream is not None:
            on_err = self.proxy.report_failure if isinstance(self.proxy, ProxyPool) else None
            self._forwarder = await ProxyForwarder(self._upstream, on_upstream_error=on_err).start()

        exit_geo = None
        if self._forwarder is not None and (self.coherence or self.proxy_country or self.ip_cooldown_minutes > 0):
            exit_geo = await self._check_exit()
        if self.coherence:
            self.geo = exit_geo or await lookup_exit(None)
            if self._profile:
                self._profile.geo = self.geo.to_dict()
                self._profile.save()

        if self._forwarder is not None:
            # WebRTC must not send UDP around the proxy: STUN would reveal the real IPv4/IPv6.
            # (The --force-webrtc-ip-handling-policy switch is ignored by current Chrome; the
            # profile preference is what the browser itself honours.)
            set_chrome_prefs(user_data_dir, {"webrtc": {"ip_handling_policy": "disable_non_proxied_udp",
                                                        "multiple_routes_enabled": False,
                                                        "nonproxied_udp_enabled": False}})
        args = [*self.extra_args]
        if ext_dirs:
            # Branded Chrome ignores --load-extension since 137; loading over DevTools needs the
            # first flag. The second hides the "started debugging this browser" bar that
            # chrome.debugger shows: it shrinks the page by 56px, which sites can measure.
            args += [f for f in ("--enable-unsafe-extension-debugging", "--silent-debugger-extension-api")
                     if f not in args]
        launch: dict[str, Any] = {
            "user_data_dir": user_data_dir,
            "headless": self.headless,
            "no_viewport": True,
            # Playwright defaults to --no-sandbox, which shows a warning infobar that
            # shrinks the viewport by ~56px (measurable from JS) and weakens security.
            "chromium_sandbox": True,
            "args": args,
        }
        if self.engine in ("chrome", "msedge"):
            launch["channel"] = self.engine
        elif self.engine == "brave":
            launch["executable_path"] = find_brave()
        elif self.engine != "chromium":
            launch["executable_path"] = self.engine  # any Chromium-based stealth build
        if self._forwarder:
            launch["proxy"] = {"server": self._forwarder.url}

        tz = self.timezone or (self.geo.timezone if self.geo else None)
        loc = self.locale or (self.geo.locale if self.geo and self.match_language else None)
        if tz:
            launch["timezone_id"] = tz
        if loc:
            # Chrome's own content-language setting (Settings > Languages), not the CDP locale
            # override: that one only reaches pages, so workers kept reporting the machine's
            # language (F-007). The browser's menus keep the user's language.
            set_chrome_prefs(user_data_dir, {"intl": {"accept_languages": accept_languages(loc),
                                                      "selected_languages": accept_languages(loc)}})
        if self.geo and (g := self.geo.geolocation()):
            launch["geolocation"] = g  # position used only if the site asks and is allowed
            if self.grant_geolocation:
                # pre-granted reads as "granted" on a fresh profile, which real visitors rarely have
                launch["permissions"] = ["geolocation"]

        if self.display == "virtual":
            from .display import VirtualDisplay

            self._vdisplay = VirtualDisplay().start()
            w, h = self._vdisplay.size
            launch["args"] += ["--start-maximized", f"--window-size={w},{h}", "--window-position=0,0"]
        if self._display_name:
            import os

            launch["env"] = {**os.environ, "DISPLAY": self._display_name}

        self._pw = await async_playwright().start()
        if self.headless and not any(a.startswith("--user-agent=") for a in launch["args"]):
            # headless Chrome says "HeadlessChrome/<v>" in navigator.userAgent, workers and the
            # User-Agent header (client-hint brands are already identical to headed Chrome).
            # A launch flag fixes every place at once without touching the brands.
            ua = await self._headed_ua(launch)
            if ua:
                launch["args"] = [*launch["args"], f"--user-agent={ua}"]
        if self.headless and not any(a.startswith(("--screen-info", "--window-size")) for a in launch["args"]):
            launch["args"] = [*launch["args"], *headless_screen_args(self.profile)]
        self.context = await self._pw.chromium.launch_persistent_context(**launch)
        if ext_dirs:
            try:
                await self._load_extensions(ext_dirs)
            except BaseException:
                await self.close()
                raise
        return self

    def _extension_dirs(self) -> list[Path]:
        if isinstance(self.extensions, (str, Path)):
            self.extensions = [self.extensions]
        dirs = [Path(e).expanduser().resolve() for e in self.extensions]
        for d in dirs:
            if not (d / "manifest.json").is_file():
                raise ValueError(f"not an unpacked extension folder (no manifest.json): {d}")
        return dirs

    async def _load_extensions(self, dirs: list[Path]) -> None:
        cdp = await self.context.browser.new_browser_cdp_session()
        try:
            for d in dirs:
                ext = await cdp.send("Extensions.loadUnpacked", {"path": str(d)})
                log.info("loaded extension %s from %s", ext["id"], d)
        finally:
            await cdp.detach()

    async def _attach(self, async_playwright) -> Ghostium:
        ignored = [n for n in ("proxy", "profile", "timezone", "locale", "proxy_country", "display", "extensions")
                   if getattr(self, n)]
        if ignored:
            log.warning("cdp_url: the running browser keeps its own settings; ignoring %s", ", ".join(ignored))
        self.persona = self.persona or Persona.random()
        self._pw = await async_playwright().start()
        try:
            self._browser = await self._pw.chromium.connect_over_cdp(self.cdp_url)
        except Exception:
            await self._pw.stop()
            self._pw = None
            raise
        contexts = self._browser.contexts
        self.context = contexts[0] if contexts else await self._browser.new_context(no_viewport=True)
        return self

    @property
    def attached(self) -> bool:
        """True when driving a browser Ghostium did not launch (``cdp_url``)."""
        return self._browser is not None

    async def _headed_ua(self, launch: dict) -> str | None:
        key = (launch.get("channel"), launch.get("executable_path"))
        if key not in _UA_CACHE:
            opts = {k: launch[k] for k in ("channel", "executable_path") if k in launch}
            browser = await self._pw.chromium.launch(headless=True, **opts)
            try:
                page = await browser.new_page()
                ua, brave = await page.evaluate("() => [navigator.userAgent, !!navigator.brave]")
                if brave:
                    # Brave drops its client-hint brands whenever a custom UA is set (an empty
                    # brand list is a worse tell), so headless Brave cannot be fully cleaned.
                    import logging

                    logging.getLogger("ghostium").warning(
                        "headless Brave reports 'HeadlessChrome' in its UA; use headless=False "
                        "(or display='virtual' on Linux) for a clean Brave session")
                    _UA_CACHE[key] = None
                else:
                    _UA_CACHE[key] = ua.replace("HeadlessChrome/", "Chrome/") if "HeadlessChrome/" in ua else None
            finally:
                await browser.close()
        return _UA_CACHE[key]

    async def close(self) -> None:
        if self._browser is not None:
            # attached: leave the user's browser and tabs alone, only drop the connection
            self.context = None
            self._browser = None
        if self.context is not None:
            await self.context.close()
            self.context = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
        if self._forwarder is not None:
            await self._forwarder.stop()
            self._forwarder = None
        if self._vdisplay is not None:
            self._vdisplay.stop()
            self._vdisplay = None
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None

    # ---------------------------------------------------------------- pages
    def wrap(self, page) -> GhostPage:
        human = Human(page, input=self._resolve_input(), persona=self.persona, display=self._display_name)
        return GhostPage(page, human, self)

    async def page_for(self, target_id: str) -> GhostPage:
        """The tab with this CDP target id, ready for ``.human``. For tools that drive the same
        browser over CDP (nodriver, truedriver, Puppeteer, ...)::

            ghost = await Ghostium(cdp_url=f"http://{driver.config.host}:{driver.config.port}").start()
            page = await ghost.page_for(tab.target.target_id)    # nodriver / truedriver tab
        """
        if self.context is None:
            raise RuntimeError("call `await ghost.start()` first")
        contexts = self._browser.contexts if self._browser is not None else [self.context]
        for ctx in contexts:
            for page in ctx.pages:
                cdp = await ctx.new_cdp_session(page)
                try:
                    info = (await cdp.send("Target.getTargetInfo"))["targetInfo"]
                finally:
                    await cdp.detach()
                if info["targetId"] == target_id:
                    return self.wrap(page)
        raise LookupError(f"no tab with target id {target_id!r} in this browser")

    async def new_page(self) -> GhostPage:
        # Always use a fresh tab: on the launch tab's first navigation Chrome reports
        # outerWidth/outerHeight/screenX/screenY as 0 to early scripts (real user
        # launches don't), so we retire the initial tab instead of reusing it.
        if self.context is None:
            raise RuntimeError("call `await ghost.start()` (or use `async with Ghostium(...)`) first")
        initial = [] if self.attached else [
            p for p in self.context.pages if p.url in ("about:blank", "chrome://newtab/", "chrome://new-tab-page/")]
        page = await self.context.new_page()
        for p in initial:
            await p.close()
        return self.wrap(page)

    # ---------------------------------------------------------------- proxy
    @property
    def upstream(self) -> Proxy | None:
        return self._upstream

    async def rotate_proxy(self, *, recheck_geo: bool = True) -> Proxy | None:
        """Switch to a fresh exit without restarting the browser.

        Works with a ``ProxyPool`` or a single rotating gateway (a new session id).
        """
        if self._forwarder is None or self._upstream is None:
            raise RuntimeError("rotate_proxy needs a proxy")
        if isinstance(self.proxy, ProxyPool):
            self.proxy.report_ban(self._upstream)
        elif not self._upstream.rotatable:
            raise RuntimeError("rotate_proxy needs a ProxyPool or a rotating residential gateway")
        self._upstream = self._pick_upstream(fresh=True)
        self._forwarder.set_upstream(self._upstream)
        if recheck_geo and (self.coherence or self.proxy_country or self.ip_cooldown_minutes > 0):
            new_geo = await self._check_exit()
            if self.geo and new_geo.timezone != self.geo.timezone:
                # timezone is fixed at launch; a mismatched exit is a coherence leak
                import warnings

                warnings.warn(
                    f"rotated exit is in {new_geo.timezone}, browser runs {self.geo.timezone}; "
                    "restart the session or use a geo-targeted pool",
                    stacklevel=2,
                )
        return self._upstream

    def _report_challenge(self, kind: challenges.Challenge) -> None:
        if self.rotate_on_block and isinstance(self.proxy, ProxyPool) and self._upstream and kind in {
            challenges.Challenge.DATADOME, challenges.Challenge.PERIMETERX, challenges.Challenge.AKAMAI,
            challenges.Challenge.GENERIC_BLOCK, challenges.Challenge.KASADA,
        }:
            self.proxy.report_ban(self._upstream)


def humanize(page, **options) -> GhostPage:
    """Add Ghostium to a page your own code already opened.

    Works with any Playwright or Patchright Chromium page (async API)::

        page = await my_context.new_page()           # your existing setup
        page = ghostium.humanize(page)                 # same page, plus .human / .challenge
        await page.goto("https://example.com")         # every Playwright method still works
        await page.human.click("text=Sign in")

    ``options`` are ``Ghostium`` options that apply to an existing page: ``input``,
    ``persona``, ``handle_challenges``, ``click_checkboxes``, ``on_challenge``, ``navigate``.
    Launch options (proxy, profile, ...) have no effect here: the browser already exists.
    Must be called inside a running event loop.
    """
    if isinstance(page, GhostPage):
        return page
    allowed = {"input", "persona", "handle_challenges", "click_checkboxes", "on_challenge", "navigate",
               "display"}
    unknown = set(options) - allowed
    if unknown:
        raise TypeError(f"humanize() does not take {sorted(unknown)}; allowed: {sorted(allowed)}")
    owner = Ghostium(rotate_on_block=False, **options)
    owner.persona = owner.persona or Persona.random()
    return owner.wrap(page)
