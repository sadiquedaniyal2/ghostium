<p align="center">
  <img src="docs/assets/banner.svg" alt="Ghostium" width="100%">
</p>

<p align="center">
  <a href="https://github.com/sadiquedaniyal2/ghostium/actions/workflows/ci.yml"><img src="https://github.com/sadiquedaniyal2/ghostium/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-0b0f17" alt="Windows | Linux">
  <img src="https://img.shields.io/badge/browser-Chrome%20%2F%20Chromium-4285F4?logo=googlechrome&logoColor=white" alt="Chrome">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-5b8cff" alt="Apache-2.0"></a>
</p>

<p align="center">
  <b>Stealth browser automation that behaves like a person.</b><br>
  Human mouse, typing and scrolling · residential proxies done right · any dropdown, React included ·<br>
  CAPTCHA hand-off to a human · drops into the Playwright code you already have.
</p>

<p align="center">
  <a href="#-quick-start">Quick start</a> ·
  <a href="#-already-have-automation-add-one-line">Integrate</a> ·
  <a href="docs/GUIDE.md">Guide</a> ·
  <a href="examples/">Examples</a> ·
  <a href="docs/FINDINGS.md">Findings</a>
</p>

<p align="center">
  <img src="docs/assets/demo.png" alt="Ghostium filling a form: the blue line is its mouse path; the panel shows what the page measured" width="92%"><br>
  <sub>Ghostium filling in a form, React dropdowns included. The blue line is its mouse path as the page saw it.
  <b>1123 of 1123 events trusted</b>, typing at 72 wpm with a real rhythm. Run it yourself: <code>python examples/05_watch_it_work.py</code></sub>
</p>

---

## Why Ghostium

Most "undetectable" tools patch the fingerprint and stop there. Sites then catch them
anyway: by **how they move**, by **the proxy** they come from, or by a timezone that doesn't
match the IP. Ghostium covers all of those layers on top of real Chrome.

| | **Ghostium** | Camoufox / Camoucat | SeleniumBase UC | nodriver | undetected-chromedriver | puppeteer-extra-stealth | Patchright | Playwright |
|---|:---:|:---:|:---:|:---:|:---:|:---:|:---:|:---:|
| Human mouse paths, on by default | ✅ | ⚠️ opt-in | — | — | — | — | ❌ | ❌ |
| Typing rhythm learned from real typists | ✅ | ⚠️ opt-in | — | — | — | — | ❌ | ❌ |
| Any dropdown: React, MUI, virtualized lists, Shadow DOM | ✅ | — | — | — | — | — | ❌ | ❌ |
| Proxy auth, including SOCKS5 with a password | ✅ | ✅ | — | — | ❌ | — | ⚠️ HTTP only | ⚠️ HTTP only |
| Residential gateways: sessions, country, exit check, IP cooldown | ✅ | — | — | — | — | — | ❌ | ❌ |
| Proxy checker: dead/alive, anonymity, residential vs datacenter | ✅ | — | — | — | — | — | ❌ | ❌ |
| Timezone and geolocation match the proxy's exit IP | ✅ | ✅ | — | ❌ | — | ❌ | ❌ | ❌ |
| WebRTC can't leak your real IP | ✅ | ✅ | — | — | — | — | ❌ | ❌ |
| Recognises CAPTCHAs and block pages, hands puzzles to a person | ✅ 16 kinds | ❌ | ⚠️ clicks CF / reCAPTCHA | ⚠️ CF checkbox | — | — | ❌ | ❌ |
| Request/response capture with no page-visible trace (measured) | ✅ | — | — | — | — | — | — | — |
| Add to existing code in one line | ✅ `humanize(page)` | — | — | — | — | ✅ plugin | ✅ drop-in | — |
| Engine and API | Real Chrome · Playwright API | Firefox · Playwright API | Chrome · Selenium | Chrome · own CDP API | Chrome · Selenium | Chrome · Puppeteer | Chrome · Playwright API | Chromium · Playwright API |

<sub>✅ built in · ⚠️ partly or opt-in · ❌ no · — not in that project's docs. Checked against each project's own documentation in December 2026. Corrections welcome: open an issue.</sub>

Every claim is measured. [FINDINGS](docs/FINDINGS.md) lists each leak we found in real
Chrome, with how to reproduce it.

## 🚀 Quick start

```bash
pip install git+https://github.com/sadiquedaniyal2/ghostium
ghostium doctor                    # optional: checks your setup and says how to fix anything missing
```

```python
import asyncio
from ghostium import Ghostium

async def main():
    async with Ghostium(proxy="host:port:user:pass", profile="shop-1") as ghost:
        page = await ghost.new_page()
        await page.goto("https://example.com")             # waits out "checking your browser"
        await page.human.click("text=Sign in")
        await page.human.type("#email", "me@example.com")
        await page.human.select("#country", "Pakistan")     # any dropdown widget
        print(await page.title())                           # the whole Playwright API is still here

asyncio.run(main())
```

Needs Python 3.10+ and Google Chrome. That's all: the typing model learned from 168k real
typists downloads itself on first use. **Not async?** Use `from ghostium.sync import Ghostium`:
same API, no `await`.

## 🔌 Already have automation? Add one line

| You have | Add |
|---|---|
| Playwright / Patchright code | `page = ghostium.humanize(page)` |
| A browser that's already running (your Chrome, an antidetect or cloud browser) | `Ghostium(cdp_url="http://127.0.0.1:9222")` |
| nodriver / truedriver / Puppeteer (raw CDP) | `page = await ghost.page_for(tab.target.target_id)` after `cdp_url` attach |
| A plain, non-async script | `from ghostium.sync import Ghostium` |
| Selenium, `requests`, curl, any language | `ghostium proxy serve proxies.txt` → use `http://127.0.0.1:8899` |

```python
page = ghostium.humanize(await browser.new_page())   # your page, now with .human
await page.human.type("#search", "hello")            # everything else stays the same
```

Whichever way you come in, you get the same human input, dropdown handling, challenge
hand-off and learned models. See [guide §3](docs/GUIDE.md#3-add-ghostium-to-existing-automation).

## ✨ What's inside

<details open>
<summary><b>🖱️ Moves like a person, and your mouse stays yours</b></summary>

- **Mouse:**
  - Paths follow Fitts's law with minimum-jerk speed, overshoot and correction, and tremor.
  - Pointer reports come at the persona's mouse rate, 125 Hz to 8 kHz.
  - The mouse model trained on 19 people cuts a detector's AUC from **0.997 to 0.751**
    (0.5 means indistinguishable).
- **Typing:**
  - Hold times, overlapping keys and Shift timing follow real typists, at 50-100 wpm.
  - The learned model cuts detector AUC from **0.96 to 0.65**.
- **Scrolling:** notched wheel or smooth trackpad with momentum.
- **Input:**
  - Default is CDP: trusted events go into the tab, so you keep using your computer.
    They match real hardware input field for field ([F-004](docs/FINDINGS.md)).
  - `input="os"` drives the real cursor through Windows `SendInput` (a C module) or Linux XTest.
</details>

<details>
<summary><b>🔽 Any dropdown, any scrollbar</b></summary>

`page.human.select(target, "Option")` handles:
- native selects and ARIA comboboxes (React Select, MUI, Ant, Radix, Headless UI);
- menus rendered in a portal;
- async search boxes and Shadow DOM;
- virtualized lists where only a few rows exist at a time.

It reads the list's geometry, not its looks, so classic, thin, coloured, overlay and hidden
scrollbars all work. Sorted lists are jumped through and the scrollbar thumb is dragged, so
row 912 of 1,000 takes about 5 seconds. It never ends on the wrong value: if it can't find
the option, it raises `SelectError`.
</details>

<details>
<summary><b>🌐 Proxies, done properly</b></summary>

- **Any format:**
  - `host:port:user:pass`, URLs, `user:pass@host:port`, `host:port@user:pass`, spaces/commas/tabs, IPv6.
  - HTTP, HTTPS, SOCKS4/4a and SOCKS5/5h with auth.
- **Local forwarder:** no auth popups, DNS at the proxy, and `rotate_proxy()` without
  restarting the browser.
- **Residential gateways:**
  - Bright Data, Oxylabs, Decodo, IPRoyal, SOAX and NetNut, or any provider via a `{session}` template.
  - A new IP per session, country targeting with an exit check, and sticky or per-run rotation.
  - Optional IP cooldown in minutes.
- **Checker:**
  ```
  ghostium proxy check proxies.txt --save-alive good.txt --only-type residential
  ```
  It reports dead or alive (and why), latency, anonymity, residential vs datacenter, country,
  the TCP/IP OS a site would see, and whether your target blocks the proxy.
- **Coherence:**
  - Timezone and geolocation follow the exit IP. The language stays your browser's own unless you ask.
  - WebRTC can't leak your real IP ([F-006](docs/FINDINGS.md)).
</details>

<details>
<summary><b>🧩 CAPTCHAs: recognised, not solved</b></summary>

Recognised: Cloudflare, Turnstile, reCAPTCHA, hCaptcha, Arkose, GeeTest, AWS WAF, DataDome,
PerimeterX, Akamai, Kasada, and more.

- Ghostium waits out automatic checks.
- It clicks "I'm not a robot" boxes like a person.
- When a real puzzle appears, it calls `on_challenge(kind, url)` so you can solve it, then carries on.

There's no solver, on purpose.
</details>

<details>
<summary><b>📡 Network capture, invisibly</b></summary>

`page.on("response", handler)` sees every request and response of the tab, fetch/XHR
included. It uses the Network domain the driver already has on, so pages can't tell
([F-008](docs/FINDINGS.md)). See [examples/06](examples/06_capture_requests.py).
</details>

<details>
<summary><b>⚡ Scale and operations</b></summary>

- `GhostiumPool(size=8)` runs parallel browsers, each with its own profile, persona and proxy session.
- `profile="name"` keeps a persistent identity: cookies, logins, persona and proxy session.
- `ghostium doctor` checks your setup. `Ghostium.from_config("ghostium.json")` loads options
  from a file, and `GHOSTIUM_HOME` moves the data folder.
- StealthBench compares stacks against **real, un-automated Chrome**.
</details>

## 📚 Docs and examples

**[The guide](docs/GUIDE.md)** covers every option, proxies, detection, dropdowns, capture,
identity, troubleshooting and limits.

| Example | |
|---|---|
| [01 quickstart](examples/01_quickstart.py) | Open, click, read |
| [02 proxy pool](examples/02_proxy_pool.py) | Pools, sticky sessions, rotation |
| [03 dropdowns](examples/03_dropdowns.py) | A real React Select |
| [04 challenge hand-off](examples/04_challenge_handoff.py) | A person solves the CAPTCHA, the script carries on |
| [05 watch it work](examples/05_watch_it_work.py) | The live demo above |
| [06 capture requests](examples/06_capture_requests.py) | Read a site's own API responses |
| [07 add to existing code](examples/07_add_to_existing_code.py) | `humanize()` and `cdp_url` |
| [08 no async](examples/08_no_async.py) | The blocking API |
| [09 proxy for any tool](examples/09_proxy_for_any_tool.py) | Selenium, requests, curl |

## 🧠 Learned behaviour

```bash
ghostium record                 # 10-minute click-and-type game: your own movement
ghostium train --pretrain path/to/boun-mouse-dynamics-dataset   # mouse model: 19 people + you
```

The pretrained typing model downloads itself the first time a session types (once, about
0.5 MB, checksummed). Every entry point uses it: `Ghostium`, `humanize()`, `cdp_url`, sync
and pools. Offline or blocked? Ghostium falls back to its built-in typing.

**Typing model:**
- Trained on the [Aalto 136M Keystrokes](https://userinterfaces.aalto.fi/136Mkeystrokes/)
  dataset (Dhakal et al., CHI 2018).
- Free for non-commercial use with attribution, like the dataset.
- For commercial use, set `GHOSTIUM_MODELS=off`. The built-in typing needs no model, or you
  can train on data you're licensed to use.

**Mouse model:** pretrained on the
[Boğaziçi Mouse Dynamics](https://data.mendeley.com/datasets/w6cxr8yc7p/1) dataset (CC BY 4.0).

## 💻 Platforms

| | Status |
|---|---|
| **Windows 10/11** | Fully supported. Every feature is tested, OS-level input included |
| **Linux** | CDP input, proxies, dropdowns and challenges work. `display="virtual"` gives each session a private Xvfb display. In progress: WebGL on virtual displays |
| **macOS** | CDP input only, not tested regularly |

## Responsible use

Ghostium is for automation you're allowed to do: testing, research, accessibility, and data
collection that respects a site's terms and the law. It deliberately includes no CAPTCHA
solving, bulk account creation or credential tools.

## License

Apache-2.0 for the code. The pretrained typing model has its own non-commercial terms
(see above).
