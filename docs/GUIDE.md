# Ghostium guide

Everything you need to use Ghostium well: how to add it to code you already have, what
each option does, how proxies work, what websites can and cannot see, and what is not
done yet. The [README](../README.md) is the short version.

- [1. Install](#1-install)
- [2. First script](#2-first-script)
- [3. Add Ghostium to existing automation](#3-add-ghostium-to-existing-automation)
- [4. Human actions](#4-human-actions)
- [5. Input: CDP or OS, and what sites can detect](#5-input-cdp-or-os-and-what-sites-can-detect)
- [6. Dropdowns](#6-dropdowns)
- [7. Capturing network requests and responses](#7-capturing-network-requests-and-responses)
- [8. Proxies](#8-proxies)
- [9. Identity: profiles, fingerprint, language, timezone](#9-identity-profiles-fingerprint-language-timezone)
- [10. CAPTCHAs and bot challenges](#10-captchas-and-bot-challenges)
- [11. Parallel sessions](#11-parallel-sessions)
- [12. Headless, servers and Linux](#12-headless-servers-and-linux)
- [13. Configuration, logging, files on disk](#13-configuration-logging-files-on-disk)
- [14. Troubleshooting](#14-troubleshooting)
- [15. Limits and what is not done yet](#15-limits-and-what-is-not-done-yet)

---

## 1. Install

Requirements: Python 3.10+, Google Chrome installed, Windows 10/11 (fully supported) or
Linux (CDP input works; see [§12](#12-headless-servers-and-linux)).

```bash
pip install git+https://github.com/sadiquedaniyal2/ghostium
ghostium doctor                     # checks Chrome, input, network; says how to fix what's missing
```

**The typing model** comes automatically. The first time a session types, Ghostium downloads
a model learned from 168,000 real typists (Aalto 136M Keystrokes; once, about 0.5 MB,
checksummed into `~/.ghostium/models`) and logs a one-line notice. It brings a detector's AUC
against Ghostium's typing from 0.96 down to 0.65. Every entry point uses it: `Ghostium`,
`humanize`, `cdp_url`, `ghostium.sync`, pools.

- Offline or blocked: typing quietly uses the built-in rule-based timing.
- Its training data allows **non-commercial use with attribution only**, so the model has
  those terms too. For commercial use, or to keep machines offline, set `GHOSTIUM_MODELS=off`.
- To pre-install it (Docker images, air-gapped machines), run
  `ghostium models download keys --accept-license`.
- `GHOSTIUM_KEYS_MODEL=path/to/keys.onnx` uses your own model.

From a clone, for development:

```bash
git clone https://github.com/sadiquedaniyal2/ghostium && cd ghostium
pip install -e ".[dev]"
python scripts/build_native.py      # optional: the C input module for OS-level input (pip install ziglang)
pytest -m "not browser"             # fast unit tests;  pytest  runs the real-browser tests too
```

Optional extra: `.[train]` records and trains your own models ([README: learned behavior](../README.md#-learned-behaviour)).

## 2. First script

```python
import asyncio
from ghostium import Ghostium

async def main():
    async with Ghostium(proxy="http://user:pass@host:8000", profile="shop-1") as ghost:
        page = await ghost.new_page()
        await page.goto("https://example.com")
        await page.human.click("text=Sign in")
        await page.human.type("#email", "me@example.com")
        await page.human.select("#country", "Pakistan")
        print(await page.title())

asyncio.run(main())
```

The same script without async:

```python
from ghostium.sync import Ghostium

with Ghostium(proxy="http://user:pass@host:8000", profile="shop-1") as ghost:
    page = ghost.new_page()
    page.goto("https://example.com")
    page.human.click("text=Sign in")
```

`page` is a normal Playwright page plus two things: `page.human` (person-like input) and
`page.challenge()` / `page.wait_for_clear()` (bot-challenge handling). Everything
Playwright can do still works: `page.locator`, `page.evaluate`, `page.wait_for_selector`,
`page.on(...)`, `page.context`, screenshots, downloads. `page.raw` is the plain
Playwright page if a library insists on one.

**Playwright clicks vs human clicks.** `page.click()` / `page.fill()` still work, but they
act instantly and `fill()` sets the value without key events. Use `page.human.*` for anything
a site might watch: logins, forms, search boxes, checkouts.

## 3. Add Ghostium to existing automation

You don't have to rewrite anything. Pick the row that matches your setup:

| You have | Do this | You keep |
|---|---|---|
| Playwright / Patchright code (async) | `page = ghostium.humanize(page)` | your launch, browser, contexts |
| A browser that is already running (your Chrome, an antidetect browser, a cloud browser) | `Ghostium(cdp_url="http://127.0.0.1:9222")` | that browser's profile, proxy and fingerprint |
| A plain (non-async) script | `from ghostium.sync import Ghostium` | blocking calls, no `await` |
| Selenium, `requests`, curl, another language | `ghostium proxy serve ...` | your tool; Ghostium only handles the proxy |
| Your own proxy code | `ProxyForwarder`, `ProxyPool`, `Proxy.parse` | everything else |

### 3.1 `humanize()`: an existing Playwright page

```python
import ghostium
from patchright.async_api import async_playwright    # playwright.async_api works too

async with async_playwright() as pw:
    browser = await pw.chromium.launch(channel="chrome", headless=False)
    page = ghostium.humanize(await browser.new_page())
    await page.goto("https://example.com")
    await page.human.click("text=Learn more")
```

`humanize(page, input=..., persona=..., handle_challenges=..., click_checkboxes=...,
on_challenge=..., navigate=...)` takes the options that apply to an existing page. It
returns the same kind of page `new_page()` does. Calling it twice is harmless.

The browser is yours, so its stealth is too. Ghostium's launch fixes (no `--no-sandbox`
infobar, headless UA cleanup, WebRTC policy, timezone from the proxy) only apply when Ghostium
launches the browser. Use **Patchright** rather than stock Playwright if you can: stock
Playwright sets `navigator.webdriver` and runs its scripts in the page's own world.

### 3.2 `cdp_url`: attach to a running browser

```bash
chrome --remote-debugging-port=9222 --user-data-dir=C:\chrome-debug
```

```python
async with Ghostium(cdp_url="http://127.0.0.1:9222") as ghost:
    page = await ghost.new_page()                       # a new tab
    tab = ghost.wrap(ghost.context.pages[0])            # or a tab that is already open
    await tab.human.click("#login")
```

- Launch options (`proxy`, `profile`, `engine`, `timezone`, ...) are ignored with a warning:
  the browser already has its own.
- Leaving the block (or `await ghost.close()`) only disconnects. Your browser and all of its
  tabs keep running, and Ghostium never closes tabs it didn't open.
- `ws://...` endpoints work too (what antidetect and cloud browsers usually hand out).
- Chrome only allows a debug port on a non-default `--user-data-dir`.

**nodriver, truedriver, Puppeteer or any CDP tool.** Keep your driver and attach Ghostium to
the same browser. Then use `.human` on your own tab:

```python
ghost = await Ghostium(cdp_url=f"http://{driver.config.host}:{driver.config.port}").start()
page = await ghost.page_for(tab.target.target_id)   # your nodriver/truedriver tab
await page.human.click("#login")                    # your driver keeps working on the same tab
```

### 3.3 `ghostium.sync`: no async

Every method of `Ghostium`, `GhostiumPool`, pages, locators, `page.human` and responses
works without `await`. The arguments are the same as in the async API.

```python
from ghostium.sync import Ghostium

with Ghostium(headless=True) as ghost:
    page = ghost.new_page()
    page.on("response", lambda r: print(r.status, r.url))         # handlers may call r.json() etc.
    with page.expect_response(lambda r: "/api/" in r.url) as info:
        page.human.click("#load")
    print(info.value.json())
```

How it works: the async objects live on one background event loop, and each call waits for
its result.
- **Event handlers** (`page.on`, `route`, `expose_function`) run on a worker thread, so they
  can make blocking calls.
- **Predicates** (`expect_response(lambda r: ...)`) must answer straight away. They can read
  attributes (`r.url`, `r.status`) but not call the browser.

`ghostium.sync.run(coro)` runs any extra async helper. Don't mix the sync API into async
code: use `import ghostium` there.

### 3.4 Proxies for any tool

Chrome's `--proxy-server` flag and Selenium can't send a proxy username and password, and
most HTTP clients don't speak SOCKS with auth or rotate residential sessions. Put
Ghostium's forwarder in front:

```bash
ghostium proxy serve "gw.provider.com:7000:user:pass" --country us           # one session
ghostium proxy serve proxies.txt --rotate connection                          # new upstream per connection
ghostium proxy serve proxies.txt --rotate interval --every 300                # rotate every 5 min
```

Then point anything at `http://127.0.0.1:8899`, with no credentials:

```python
requests.get(url, proxies={"http": "http://127.0.0.1:8899", "https": "http://127.0.0.1:8899"})
options.add_argument("--proxy-server=http://127.0.0.1:8899")                  # Selenium / Chrome
```

It listens on 127.0.0.1 only unless you pass `--host`. Anyone who can reach the port can use
your proxy.

In Python you can embed it instead:

```python
from ghostium import ProxyForwarder, ProxyPool

pool = ProxyPool.from_file("proxies.txt")
async with ProxyForwarder(per_connection=pool.acquire) as fwd:     # or ProxyForwarder("socks5://u:p@h:1080")
    print(fwd.url)                                                 # http://127.0.0.1:<port>
    fwd.set_upstream("http://u:p@other:8000")                      # switch exit; open tunnels are closed
```

DNS resolves at the proxy (`socks5h` behaviour) so lookups don't leak.

## 4. Human actions

`target` is a CSS/Playwright selector string or a `Locator`. Every action scrolls the element
into view with the wheel first if needed, like a person would.

| Call | What it does |
|---|---|
| `await page.human.click(target, button="left", count=1)` | Moves along a human path, settles, presses and releases with real hold times. `count=2` double-clicks |
| `await page.human.type(target, text, clear=False)` | Clicks the field, then types key by key: overlapping keys, Shift as its own key, persona WPM. `target=None` types into whatever has focus. `clear=True` selects all and deletes first |
| `await page.human.select(target, option, exact=False, timeout=10)` | Picks from any dropdown ([§6](#6-dropdowns)). Returns the chosen label |
| `await page.human.press("Enter")` | One key (`"Tab"`, `"Escape"`, `"ArrowDown"`, `"a"`, ...) |
| `await page.human.hover(target)` | Moves onto the element and stays |
| `await page.human.scroll_by(800)` | Wheel or trackpad scrolling (per persona), positive = down |
| `await page.human.scroll_into_view(locator)` | Scrolls until the element is visible |
| `await page.human.drag((x1, y1), (x2, y2))` | Press, move, release (sliders, drag and drop) |
| `await page.human.move_to(x, y)` | Moves the pointer to viewport coordinates |
| `await page.human.pause(0.2, 0.6)` | A random think-time between the two bounds (seconds) |

Actions on one page are serialized, so two `asyncio` tasks can't interleave mouse moves.

**Personas.** Each session (or profile, permanently) gets a random but realistic persona:

```python
from ghostium import Persona
Ghostium(persona=Persona(speed=1.2, wpm=85, hz=1000, scroll_device="trackpad"))
```

| Field | Default | Meaning |
|---|---|---|
| `speed` | 1.0 | Mouse movement speed multiplier |
| `precision` | 1.0 | How tightly clicks land around the target centre |
| `undershoot_rate` | 0.65 | Chance a long move ends with a small correction |
| `tremor_px` | 0.45 | Hand tremor amplitude |
| `hz` | 125 | Mouse report rate, 125 to 8000 (pages can see every report via `getCoalescedEvents()`) |
| `wpm` | 55 | Typing speed. Random personas are 50-100 wpm, mostly around 72 |
| `typo_rate` | 0.0 | Chance per character of a typo that gets corrected |
| `scroll_device` | random | `"wheel"` (notched) or `"trackpad"` (smooth, with momentum) |

A model trained on your own movement and typing replaces the rule-based motion
automatically once it exists ([README](../README.md#-learned-behaviour)).

## 5. Input: CDP or OS, and what sites can detect

`input="auto"` (the default) means **CDP input**. Events go straight into the tab, so your own
mouse and keyboard stay free and you can keep working while sessions run, any number in
parallel.

`input="os"` moves the real cursor and presses real keys (Windows `SendInput` through a C
module with microsecond timing; XTest on Linux). Use it only on a machine or virtual display
nobody is using. Ghostium picks it automatically only on a private Linux virtual display.

**Is CDP input detectable?** Not from the events. We compared CDP input with real hardware
input field by field: `isTrusted`, `screenX/Y`, `movementX/Y`, pointer ids, pressure,
coalesced events, timing. They are identical ([F-004](FINDINGS.md)). What gets automation
caught is how input *moves* (straight lines, instant clicks, zero-gap typing), and that is
what the behavior models fix.

**Is "CDP is attached" detectable?** The old trick was a `console.log` of an object with an
`Error.stack` getter, which fired when the Runtime domain was on. Patchright never enables that
domain. We also measured every variant of the console-serialization check in current Chrome,
and real Chrome with no debugger fires them identically ([F-008](FINDINGS.md)), so they are
no signal. Tools that *do* get caught usually leak elsewhere: `navigator.webdriver`, scripts
injected into the page's own world, `--enable-automation`, a headless UA, a missing WebRTC
policy. Ghostium closes those.

**Navigation.** `navigate="auto"` uses normal CDP navigation with CDP input. With OS input on
Windows it types the URL into the address bar instead, so the navigation is browser-initiated
like a person's.

## 6. Dropdowns

`page.human.select(target, "Option text")` handles:

- **Native `<select>`**: opens it and picks with real keys and clicks.
- **ARIA comboboxes and listboxes**: React Select, MUI, Ant Design, Headless UI, Radix,
  Chakra and similar, including menus rendered in a portal elsewhere in the DOM.
- **Virtualized lists** (only visible rows exist in the DOM): scrolls and jumps through
  sorted lists. Numbers and dates are interpolated, text is bisected, and long jumps drag the
  scrollbar thumb.
- **Async search boxes**: types to filter, waits for results, then picks.
- **Shadow DOM**: menus inside web components.
- **Any scrollbar**: classic, thin, custom-coloured, overlay or hidden. It reads the container's
  geometry, not its looks, and falls back to the wheel when there is no thumb to drag.

```python
await page.human.select("#year .rs__control", "1931")                 # React Select
await page.human.select("#seat", "Seat 912", exact=True, timeout=20)   # long virtualized list
await page.human.select("#country", "pak")                            # partial match by default
```

Options: `exact=True` (match the whole label), `timeout` (seconds; it keeps going while the
list is still moving, up to 6×), `strategy="click"|"keyboard"|"auto"`. A miss raises
`ghostium.SelectError` with what it saw, and it never ends on the wrong value. Typical times
with headed Chrome: 3-7 s, even for item 900 of a 1000-row virtualized list.

## 7. Capturing network requests and responses

```python
async def on_response(resp):
    if "/api/" in resp.url:
        print(resp.status, await resp.json())

page.on("response", on_response)          # also "request", "requestfinished", "requestfailed"
```

This reads every request of the tab, including `fetch`/XHR, through CDP's Network domain, which
the driver has on anyway. It adds nothing a page can observe. We checked from inside the page
with and without capture and saw identical results ([F-008](FINDINGS.md)).

- **Read, don't rewrite.** `page.route(...)` interception works but changes caching and
  service-worker behaviour, which is observable. Use it for testing, not for stealth.
- Bodies of redirects and aborted requests aren't available. Wrap `resp.json()` / `resp.body()`
  in `try`.
- `page.expect_response(predicate)` waits for one response, e.g. after a click.

See [examples/06_capture_requests.py](../examples/06_capture_requests.py).

## 8. Proxies

### 8.1 Formats

Anything you paste works. One proxy per line, `#` comments allowed:

```
http://user:pass@1.2.3.4:8000          socks5://user:pass@host:1080       socks4://host:1080
user:pass@host:port                    host:port@user:pass                host:port:user:pass
user:pass:host:port                    host:port                          [2001:db8::1]:8080:user:pass
host port user pass                    "host:port:user:pass"              host,port,user,pass
```

Schemes: `http`, `https`, `socks5`, `socks5h`, `socks4`, `socks4a` (`socks` = `socks5h`). A bare
`host:port` is treated as HTTP. `ghostium proxy check` detects lines that are really SOCKS. Bad
lines raise a `ValueError` that says why. Credentials never appear in logs or `str(proxy)`.

```python
Ghostium(proxy="host:port:user:pass")        # one proxy
Ghostium(proxy=["...", "..."])               # a list becomes a ProxyPool
Ghostium(proxy="proxies.txt")                # a file becomes a ProxyPool
Ghostium(proxy=ProxyPool.from_file("proxies.txt", strategy="random"))
```

### 8.2 How it works

The browser talks to a local forwarder on 127.0.0.1, and the forwarder talks to your proxy.
So:
- There are no auth popups.
- SOCKS with a password works (Chrome alone can't).
- DNS resolves at the proxy.
- `await ghost.rotate_proxy()` switches the exit without restarting the browser. Open
  connections are closed, so nothing keeps using the old IP.

### 8.3 Pools

`ProxyPool(strategy="round_robin"|"random"|"least_used", sticky_ttl=1800, ban_cooldown=900,
max_failures=3)`. With a `profile`, a session keeps the same proxy (sticky), so an account keeps
its IP. When a session hits a hard block (DataDome, PerimeterX, Akamai, Kasada, a block page),
that proxy is benched for `ban_cooldown` seconds and the session rotates
(`rotate_on_block=True`).

### 8.4 Residential gateways

Bright Data, Oxylabs, Decodo (Smartproxy), IPRoyal, SOAX and NetNut are recognised by host.
Ghostium writes a random session id, the country and the session length into the
username (IPRoyal: the password) in that provider's format. So one gateway line is a pool of IPs:

```python
Ghostium(
    proxy="brd.superproxy.io:33335:brd-customer-c_123-zone-res:PASS",
    profile="shop-1",
    proxy_country="de",           # every session targets DE; the exit is checked and re-rolled if wrong
    proxy_rotation="sticky",      # "sticky": same IP for this profile across runs; "per_run": new IP each start
    proxy_session_minutes=30,     # ask the provider to hold the IP that long (where supported)
    ip_cooldown_minutes=0,        # >0: never reuse an exit IP another session used this recently
)
```

For other providers put `{session}` (and `{country}`) where they go:
`http://user-{session}-country-{country}:pass@gw.example.com:7000`. Banning a gateway
session drops that session only, never the gateway.

IP cooldown is off by default (reuse is fine for most work). When on, exits are remembered in
`~/.ghostium/ip_history.json`, and a session that lands on a recently used IP is re-rolled (up to 6
tries).

### 8.5 Checking proxies

```bash
ghostium proxy check proxies.txt                                   # alive/dead and why, ms, anonymity, type, country
ghostium proxy check proxies.txt --save-alive good.txt --only-type residential --max-ms 1500 --elite
ghostium proxy check proxies.txt --site https://target.example     # also: does this site block it? (403/429)
ghostium proxy check proxies.txt --deep --out results.csv          # + the TCP/IP OS a site would see
ghostium proxy check "gw:port:user:pass" --sessions 10 --country de   # gateway: unique IPs, right country?
```

Statuses: `alive`, `dead`, `timeout`, `auth_failed`, `blocked`, `protocol_error`, `tls_error`.
Anonymity: `elite` (adds nothing), `anonymous` (adds `Via` / `X-Forwarded-For`), `transparent`
(passes your real IP on). Type: residential, mobile, datacenter. In Python:
`from ghostium.proxy.checker import check_many`.

**Use residential or mobile IPs.** The exit IP is the one thing no browser setting can hide.
Datacenter ranges, IPs on public proxy lists, and an exit whose TCP/IP stack says "Linux"
behind a "Windows" browser are what anti-bot vendors score first. `proxy check` flags all three.

## 9. Identity: profiles, fingerprint, language, timezone

### 9.1 Profiles

`profile="name"` keeps a persistent identity in `~/.ghostium/profiles/name/`: cookies,
local storage, logins, history, the persona, the bound proxy session and its geo. The next run
with the same name is the same "person". `profile=None` (the default) is a throwaway profile,
deleted on close. Sites can't read your profile name or path. They see what any site sees:
cookies they set and storage they wrote.

### 9.2 Fingerprint

Ghostium runs **real Chrome on your real machine** and doesn't fake hardware. Canvas, WebGL,
audio, fonts, GPU and screen are your machine's real values, which is why they are
consistent everywhere: the page, iframes, workers and service workers, the HTTP headers and
the TLS fingerprint.

The same hardware for every profile is normal. Millions of people share a laptop model, GPU and
screen, so hardware is a weak identifier on its own. What links sessions together is cookies and
storage (separated per profile), the IP (separated per proxy session), and behaviour.

Spoofed fingerprints are what gets caught. A faked value disagrees with something else: the
WebGL renderer vs the real GPU's canvas output, the worker's values vs the page's, the TLS stack
vs the claimed browser. Per-profile hardware spoofing is deliberately not part of Ghostium.

### 9.3 Timezone, geolocation, language

With a proxy and `coherence=True` (the default), the exit IP is looked up before the first page
loads, and the browser's timezone and geolocation are set to match it. A US IP with an Indian
timezone is a classic tell.

- **Geolocation** stays at permission "prompt", like a fresh browser. The spoofed position is
  only given if a site asks and is allowed. `grant_geolocation=True` pre-allows it.
- **Language**: the browser keeps its own language by default. English is the most common
  browser language everywhere, and it keeps sites in English, so text-based steps
  (`text=Sign in`) don't break. `match_language=True` switches the content language to the exit
  country's (de-DE for a German IP) in pages, workers and the `Accept-Language` header alike.
  `locale="fr-FR"` sets one explicitly. Chrome's own menus never change.
- `timezone="Europe/Berlin"` sets the timezone explicitly.

### 9.4 Leaks that are closed

- **WebRTC** can't send UDP around the proxy, so your real IPv4/IPv6 can't leak through STUN
  ([F-006](FINDINGS.md)). Checked: no host or srflx candidates with a proxy.
- **Headless**: no "HeadlessChrome" in the UA (page, workers, headers), and a real screen size
  instead of 800x600 ([F-005](FINDINGS.md)).
- **No `--no-sandbox` infobar** shrinking the viewport ([F-001](FINDINGS.md)).
- **`navigator.webdriver`** is false; Ghostium's own scripts run in an isolated world the page
  can't see (from Patchright).

## 10. CAPTCHAs and bot challenges

Ghostium **recognises** challenges and **does not solve** them. Recognised: Cloudflare
interstitial, Turnstile, reCAPTCHA, hCaptcha, Arkose (FunCaptcha), GeeTest, AWS WAF, DataDome,
PerimeterX, Akamai, Kasada, Friendly Captcha, MTCaptcha, Yandex SmartCaptcha, image captchas
and generic block pages.

With `handle_challenges=True` (the default), after every `goto()` and before every human action:

1. Automatic checks ("Just a moment...", managed Turnstile) get up to 15 s to pass on their own.
2. An "I'm not a robot" checkbox is clicked like a person (`click_checkboxes=True`). With good
   trust that passes with no puzzle.
3. If a real puzzle appears, `on_challenge(kind, url)` is called so a person can solve it in the
   window, and Ghostium waits up to 5 minutes, then carries on.

```python
async def notify(kind, url):
    print(f"Need a human: {kind.value} at {url}")      # or send yourself a message

Ghostium(on_challenge=notify)
hit = await page.challenge()                         # what's on the page now (or None)
await page.wait_for_clear(human_timeout=600)         # after a submit, if your next step isn't page.human
```

After a submit, a captcha often shows only once a modal has opened and loaded.
`page.wait_for_clear()` keeps watching for one for `appear=8` seconds (returning as soon as it
shows); raise it for slow sites, or pass `appear=0` to check once.

The best defence is not being challenged: a residential IP, a persistent profile that
builds history, headed Chrome, and human pacing.

## 11. Parallel sessions

```python
from ghostium import GhostiumPool, ProxyPool

async def task(page, url):
    await page.goto(url)
    return await page.title()

async with GhostiumPool(size=4, proxy=ProxyPool.from_file("proxies.txt"), profile_prefix="worker") as pool:
    titles = await pool.map(task, urls)                # results in input order; first error raises
    results = await pool.run(task, urls)               # TaskResult(item, value, error, worker) per item
```

Each worker is its own browser with its own profile, persona and proxy session. Any `Ghostium`
option can be passed. Pools always use CDP input, since there is only one real cursor.
For many browsers at once, also consider `headless=True` (Linux: `display="virtual"`).

## 12. Headless, servers and Linux

- **Windows** is the supported platform: every feature is tested there, OS input included.
- **Headless** works and hides the usual headless tells ([§9.4](#94-leaks-that-are-closed)),
  but headed is still less detectable. Run headed when you can.
- **Linux**: CDP input, proxies, dropdowns and challenge handling work, and the test suite
  passes in WSL2. `display="virtual"` gives each session a private Xvfb display with real X11
  input (no headless tells, nothing on your desktop). Not done yet: WebGL is unavailable on
  Xvfb (a tell on sites that check it), and address-bar navigation needs a window manager.
- **macOS**: CDP input only, not tested regularly.

## 13. Configuration, logging, files on disk

**From a file.** Every constructor argument can live in JSON:

```json
{"proxy": "proxies.txt", "profile": "shop-1", "proxy_country": "us", "headless": false,
 "persona": {"wpm": 80, "hz": 1000}}
```

```python
ghost = Ghostium.from_config("ghostium.json", headless=True)     # keyword overrides win
```

**All options**

| Option | Default | |
|---|---|---|
| `proxy` | None | [§8](#8-proxies) |
| `profile` | None | Persistent identity name; None = throwaway |
| `engine` | `"chrome"` | `"chrome"`, `"msedge"`, `"brave"`, `"chromium"`, or a path to any Chromium-based build |
| `headless` | False | |
| `display` | None | Linux: `"virtual"` (private Xvfb) or an X display like `":1"` |
| `input` | `"auto"` | `"cdp"` or `"os"` ([§5](#5-input-cdp-or-os-and-what-sites-can-detect)) |
| `navigate` | `"auto"` | `"cdp"` or `"address_bar"` (OS input only) |
| `persona` | random | [§4](#4-human-actions) |
| `coherence` | True | Timezone and geolocation from the exit IP |
| `timezone`, `locale` | None | Set explicitly |
| `match_language` | False | Content language from the exit country |
| `grant_geolocation` | False | Pre-allow location access |
| `handle_challenges` | True | [§10](#10-captchas-and-bot-challenges) |
| `click_checkboxes` | True | Click "I'm not a robot" boxes |
| `on_challenge` | log | `callback(kind, url)`, sync or async |
| `rotate_on_block` | True | Bench the proxy and rotate on hard blocks (pools) |
| `proxy_country` | None | Two-letter country for gateways |
| `proxy_rotation` | `"sticky"` | or `"per_run"` |
| `proxy_session_minutes` | None | Provider-side session length |
| `ip_cooldown_minutes` | 0 | Don't reuse recent exit IPs |
| `cdp_url` | None | Attach to a running browser ([§3.2](#32-cdp_url-attach-to-a-running-browser)) |
| `extra_args` | [] | Extra Chrome flags |
| `extensions` | [] | Unpacked extension folders to load ([below](#chrome-extensions)) |
| `home` | `~/.ghostium` | Where profiles and models live |

### Chrome extensions

```python
Ghostium(extensions=["path/to/unpacked-extension"])    # the folder with manifest.json
```

Use this rather than `--load-extension`, which branded Chrome has ignored since version 137.
Extensions that use `chrome.debugger` work next to Ghostium: Chrome allows several DevTools
clients per tab. The "started debugging this browser" bar, which shrinks the page by a
measurable 56px, is hidden.

- "Another debugger is already attached" means the *same extension* attached twice. Track
  attached tabs, or call `chrome.debugger.detach` first.
- Attaching itself stayed invisible to our detection page. What the extension does can still be
  seen: scripts or elements it adds to the page, files it lists in `web_accessible_resources`,
  and robotic clicks it sends itself (use `page.human` for those).
- With `cdp_url` the browser is already running, so install the extension there yourself and
  start it with `--silent-debugger-extension-api`.

**Files.** Everything stays on your machine, under `~/.ghostium` (or `$GHOSTIUM_HOME`):
`profiles/`, `models/` (your trained behaviour models), `recordings/`, `ip_history.json`.
Nothing is sent anywhere except the exit-IP lookups Ghostium needs for coherence and proxy
checks (ipify, ip-api; the proxy checker's judge is azenv.net / httpbin.io).

**Logging.** Ghostium uses the standard `logging` module under the `ghostium` logger
(`ghostium.proxy`, `ghostium.select`, ...):

```python
import logging
logging.basicConfig(level=logging.INFO)                      # rotations, challenges, exit checks
logging.getLogger("ghostium.select").setLevel(logging.DEBUG)  # every dropdown step
```

## 14. Troubleshooting

| Problem | Fix |
|---|---|
| Something doesn't work at all | `ghostium doctor` checks Chrome, input, display and network, and says how to fix each |
| `Executable doesn't exist` / Chrome not found | Install Google Chrome, or `engine="chromium"` after `patchright install chromium` |
| Pages fail with `ERR_TUNNEL_CONNECTION_FAILED` / proxy errors | `ghostium proxy check <proxy>` says dead / auth_failed / blocked / timeout |
| Wrong country on a gateway | Set `proxy_country`; check `ghostium proxy check "gw" --sessions 5 --country xx` |
| `SelectError` | The message shows what was visible; try `exact=True`, a larger `timeout`, or target the clickable control (`.rs__control` for React Select) |
| Typing goes to the wrong place with `input="os"` | You touched the mouse or keyboard, or another window took focus. Use the default CDP input |
| "this call needs the browser, which a predicate cannot wait for" | A sync-API predicate (`expect_response(lambda r: ...)`) called a method. Read attributes only there; do the rest in `page.on(...)` or after the block |
| A site keeps challenging | Check the exit (`proxy check --deep`): datacenter IPs, proxy lists and OS mismatch are scored first. Use a persistent profile, headed mode |

## 15. Limits and what is not done yet

- **Chromium only.** Firefox-based engines (Camoufox) aren't supported.
- **Linux**: no WebGL on virtual displays; address-bar navigation needs a window manager.
- **Gateway formats** follow the providers' docs and are unit-tested, but haven't all been run
  against live accounts. Check yours with `ghostium proxy check "gw" --sessions 5`.
- **Trust scores** (reCAPTCHA v3 and commercial vendors) depend most on the IP and the
  profile's history. Ghostium removes browser and behaviour tells but can't make a bad IP good.
- **No CAPTCHA solving, account creation or credential tools**, by design.

Use it for automation you're allowed to do: testing, research, accessibility, and data
collection that respects the site's terms and the law.
