# Ghostium

**Stealth browser automation that behaves like a person, at the OS level.**

Ghostium is an engine-agnostic stealth layer for Chromium-based browsers. Other tools
patch a fingerprint and stop there. Ghostium also covers the layers that get
automation caught:

- **Two input paths.** By default, trusted CDP events go straight into the tab, so your own
  mouse and keyboard stay free. Opt in to real operating-system input (Windows
  `SendInput` via a small C module with microsecond timing, or XTest on Linux).
- **Human behavior models.** Fitts's-law timing, minimum-jerk velocity, corrective
  sub-movements, tremor, keystroke dynamics and wheel or trackpad scrolling. Each
  profile keeps a stable persona.
- **Proxy integration.** HTTP, HTTPS and SOCKS5 with auth go through a local forwarder:
  no auth popups, rotation without restarting the browser, sticky sessions, ban
  cooldowns, health checks, and remote DNS by default.
- **Coherence engine.** Timezone and geolocation are set from the proxy's real exit IP
  before the first page loads (content language too, if you ask for it).
- **Hard widgets that just work.** `page.human.select()` handles native selects, ARIA
  comboboxes, portal-rendered menus, virtualized lists, async search boxes and Shadow
  DOM, using real input, and verifies the result.
- **Challenge handling.** It detects Cloudflare, Turnstile, reCAPTCHA, hCaptcha,
  Arkose, GeeTest, AWS WAF, DataDome, PerimeterX, Akamai, Kasada and more. It waits
  out automatic checks and hands visible puzzles to a person. Ghostium does not
  solve CAPTCHAs.
- **StealthBench.** A reproducible benchmark that compares every stack against
  **real un-automated Chrome**, across fingerprint, network (JA4/HTTP2) and trust-score
  tiers.

Built on [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright) (leak-free
Playwright) and works with stock Chrome or any Chromium stealth build
(e.g. [Clearcote](https://github.com/clearcotelabs/clearcote-browser)). The full
Playwright API stays available.

> **Platforms:** Windows is the supported platform (real OS input, all features tested).
> Linux works with CDP input and has a tested X11/Xvfb input path, but is still in
> progress (no WebGL on virtual displays yet). macOS: CDP input only.
>
> Status: pre-alpha (Phase 1). See [docs/DESIGN.md](docs/DESIGN.md) for the roadmap and
> [docs/FINDINGS.md](docs/FINDINGS.md) for leaks we found in other stacks.

## Install

```bash
pip install -e .            # from a clone
python scripts/build_native.py   # optional: native C input module (needs `pip install ziglang`)
```

Requires Google Chrome installed (or pass `engine="path/to/chromium"`).

## Quick start

```python
import asyncio
from ghostium import Ghostium

async def main():
    async with Ghostium(proxy="socks5://user:pass@host:1080", profile="shop-1") as gb:
        page = await gb.new_page()
        await page.goto("https://example.com")           # waits out interstitials
        await page.human.click("text=Sign in")
        await page.human.type("#email", "me@example.com")
        await page.human.select("#country", "Pakistan")   # any dropdown widget
        await page.human.scroll_by(1200)
        print(await page.title())                         # full Playwright API

asyncio.run(main())
```

## Options (all optional)

| Option | Default | Notes |
|---|---|---|
| `proxy` | None | URL, `"host:port:user:pass"`, a list, a proxies file, or a `ProxyPool`. `{session}` in the username gets a sticky session id |
| `profile` | throwaway | Persistent identity: cookies, storage, persona, bound proxy, geo |
| `engine` | `"chrome"` | `"chrome"`, `"chromium"`, `"msedge"`, `"brave"`, or a path to any Chromium build |
| `input` | `"auto"` | Auto = `"cdp"`: trusted events straight into the tab, your mouse and keyboard stay free. `"os"`: real OS input (moves your actual cursor). Auto picks OS only on a private Linux virtual display |
| `navigate` | `"auto"` | `"address_bar"` (types the URL like a person, OS mode) or `"cdp"` |
| `headless` | False | Headful is far less detectable |
| `coherence` | True | Align timezone and geolocation with the exit IP |
| `match_language` | False | Also use the exit country's content language (pages, workers and headers alike; menus keep yours). Off: the browser keeps its own language, so sites stay in English and text-based steps don't break. Or set `locale="de-DE"` |
| `grant_geolocation` | False | Pre-allow location access. Off, the permission reads "prompt" as on a real fresh browser |
| `handle_challenges` | True | After `goto()`, wait out checks and hand off visible puzzles |
| `on_challenge` | log | `callback(kind, url)` when a person is needed (notify yourself) |
| `persona` | random | `Persona(speed=…, wpm=…, hz=…, scroll_device=…)` |

You can load everything from JSON with `Ghostium.from_config("config.json")`.

> With `input="os"` the real cursor moves. Don't use the mouse or keyboard while a
> session runs. The default `cdp` mode never touches them.

## Learned behavior (train on your own movement)

```bash
pip install -e ".[train]"
ghostium record          # a 10-minute click-and-type game in your normal browser
ghostium train           # trains a ~0.3M-param generator (GPU if available), exports ONNX
ghostium eval-behavior   # detector AUC: you vs rule-based vs learned (0.5 = indistinguishable)
```

To learn from many people before learning from you, pretrain on the
[Boğaziçi Mouse Dynamics dataset](https://data.mendeley.com/datasets/w6cxr8yc7p/1)
(Kılıç, Bilge, Bayram, Yüksel, *Data in Brief* 2021, CC BY 4.0). It has 19 people
and about 200k point-and-click movements. Run:

```bash
ghostium train --pretrain path/to/boun-mouse-dynamics-dataset
```

With `--pretrain`, Ghostium trains a **step-by-step model** instead of the whole-path
one. Every 10 ms a small GRU looks at the last step, the distance left to the target
and the time elapsed. It then samples the next pixel step from a 12-way mixture, so
micro-pauses, corrections and overshoots stay in the motion instead of being averaged
away. The approach follows Graves' handwriting generator. Your recordings still set
the click timing and the mouse sensor's behavior.

Two people are held out of training, and the model is tested against them, to check
that it moves like *a* human and not only like you. A detector cross-validated on 22
motion features gives these AUCs (0.5 = indistinguishable):

| Mouse model | vs unseen people | vs you |
|---|---|---|
| Rule-based | 0.997 | 0.992 |
| Whole-path model, your data only | 1.000 | 0.933 |
| **Step-by-step model, 19 people** | **0.751** | **0.860** |

Once `~/.ghostium/models/mouse.onnx` exists, every session uses it automatically. It runs
on the CPU in under a millisecond per movement. Pointer events are emitted at the
persona's mouse report rate (125 Hz to 8 kHz), because pages can see every report
through `getCoalescedEvents()`. Click hold time, the pause before a click and sensor
timing are fitted from your recordings too.

### Typing model

```bash
ghostium train-keys --data path/to/Keystrokes.zip
```

This trains on the [Aalto 136M Keystrokes](https://userinterfaces.aalto.fi/136Mkeystrokes/)
dataset (168,000 typists). For every key it learns how long the key is held and the gap to
the next press. Both depend on the key pair, on Shift, and on the typist's speed and
consistency, and hold time and gap are correlated with each other. Each session then types
like one real typist at the persona's WPM, with these behaviors:

- Plain keys overlap, so the next key often goes down before the last one comes up.
- Shift is pressed and released as its own key, with real lead and lag times.
- No key is ever left stuck down.

The Aalto data is licensed for non-commercial use with attribution (Dhakal, Feit,
Kristensson, Oulasvirta, CHI 2018). Because of that the weights are trained on your
machine and never shipped. Without a trained model, Ghostium falls back to rule-based
timing.

## Linux: invisible headful sessions

```python
Ghostium(display="virtual")   # private Xvfb per session + real X11 input (XTest)
```

Each session gets its own X server, so headless tells are gone, OS-level input never
touches your desktop, and sessions run in parallel. Works on servers and in WSL2.

## Proxy pools

```python
from ghostium import Ghostium, ProxyPool

pool = ProxyPool.from_file("proxies.txt", strategy="round_robin", sticky_ttl=1800)
async with Ghostium(proxy=pool, profile="acct-7") as gb:   # sticky per profile
    ...
    await gb.rotate_proxy()   # new exit without restarting the browser
```

### Residential gateways: one line, a new IP per session

Paste the gateway your provider gives you. Ghostium recognises Bright Data, Oxylabs,
Decodo (Smartproxy), IPRoyal, SOAX and NetNut by host, and writes the session id,
country and session length into the username in that provider's format:

```python
Ghostium(
    proxy="brd.superproxy.io:33335:brd-customer-c_123-zone-res:PASS",
    profile="shop-1",
    proxy_country="de",          # exit is checked; a session that lands elsewhere is re-rolled
    proxy_rotation="sticky",     # "sticky": this profile keeps its IP across runs; "per_run": new IP each start
    proxy_session_minutes=30,    # ask the provider to hold the IP (where supported)
    ip_cooldown_minutes=0,       # >0: don't reuse an exit IP another session used this recently
)
await gb.rotate_proxy()          # new session, new IP, same browser
```

For any other provider, put `{session}` (and `{country}`) where they go:
`http://user-{session}-cc-{country}:pass@gw.example.com:7000`. A ban only drops that
session, never the gateway. To see what a gateway gives you:

```bash
ghostium proxy check "gw-host:port:user:pass" --sessions 10 --country de
# {"provider": "brightdata", "sessions": 10, "unique_ips": 10, "countries": {"DE": 10}, "wrong_country": 0, ...}
```

### Proxy checker

`ghostium proxy check` takes URLs, `host:port[:user:pass]` lines or files, 50 at a time:

```
     proxy                       ms anonymity   type        cc  exit ip          note
OK   http://u:***@1.2.3.4:8000  412 elite       residential DE  1.2.3.4
AUTH http://u:***@5.6.7.8:8000                                                   wrong username/password (407)
DEAD http://9.9.9.9:3128                                                         connection refused / unreachable
OK   http://10.0.0.1:8080       233 anonymous   datacenter  US  10.0.0.1         adds via; IP on proxy lists
OK   socks5h://11.0.0.1:1080    301 elite       mobile      GB  11.0.0.1

5 checked: 3 alive, 1 auth_failed, 1 dead
```

Status says why a proxy fails (dead, timeout, auth_failed, blocked, protocol_error).
Bare `host:port` lines that turn out to be SOCKS5 are detected and saved as `socks5h://`.
Anonymity is `elite` (adds nothing), `anonymous` (adds Via/X-Forwarded-For) or
`transparent` (passes your real IP on). `--site` fetches your own URLs through each
proxy (403/429 means that site blocks it), `--save-alive` writes the working ones with
filters, and `--out` saves .json or .csv.

Use residential or mobile proxies. What no browser setting can hide is the exit
itself, so `ghostium proxy check` looks at it the way anti-bot vendors do:

```json
{"exit_ip": "…", "country": "IN", "isp": "Bharti Airtel", "hosting": false, "mobile": false,
 "tcp_os": "Windows", "warnings": [], "verdict": "ok"}
```

It warns about datacenter/hosting IPs, IPs on proxy lists, and exits whose TCP/IP
stack looks like a different OS than the browser's (a Linux exit behind Windows
Chrome). Inside the browser, WebRTC can't reach around the proxy (F-006), and DNS
resolves at the proxy.

## Parallel sessions

```python
from ghostium import GhostiumPool, ProxyPool

async def task(page, url):
    await page.goto(url)
    return await page.title()

async with GhostiumPool(size=3, proxy=ProxyPool.from_file("proxies.txt"), profile_prefix="w") as pool:
    titles = await pool.map(task, urls)              # or pool.run(...) for per-item errors
```

Each worker is a separate browser with its own profile, persona and sticky proxy.
Parallel sessions use CDP input, since there is only one real cursor.

## CLI

```bash
ghostium launch https://example.com --proxy socks5://u:p@h:1080 --profile demo
ghostium proxy check proxies.txt        # dead/alive (and why), ms, anonymity, residential/datacenter, country
ghostium proxy check proxies.txt --site https://target.example --save-alive good.txt --only-type residential --max-ms 1500
ghostium proxy check proxies.txt --out results.csv --deep   # + TCP/IP OS a site would see
ghostium geo --proxy http://u:p@h:8080
ghostium bench --contenders baseline,ghostium,patchright,playwright --public
ghostium bench --targets my-sites.txt   # challenge rate on sites you are allowed to test
```

## StealthBench

`baseline` is real Chrome launched with no automation. Every other stack is judged
against it.

```
| Probe             | baseline | ghostium | patchright | playwright |
| webdriver         | ✅       | ✅       | ✅         | ❌         |
| window_geometry   | ✅       | ✅       | ✅         | ✅         |
| viewport (F-001)  | 917px    | 917px    | 861px      | n/a        |
```

The local probes are the floor. The tiers that matter are network, trust score,
challenge rate on real targets, and behavior. See [docs/DESIGN.md §4](docs/DESIGN.md).

## Examples

See [examples/](examples/): quick start, proxy pools, dropdowns, challenge handoff, and
`examples/06_capture_requests.py` reads a site's own API responses (no page-visible trace, F-008), and
`python examples/05_watch_it_work.py`: a live demo page that draws the mouse path and shows
typing rhythm and trusted-event counts while Ghostium fills in a form (React dropdowns included).

## Responsible use

Ghostium is for automation you are allowed to do: testing, research, accessibility,
and data collection that respects site terms and the law. It deliberately does not
include CAPTCHA solving, bulk account creation or credential tooling.

## License

Apache-2.0
