# Changelog

## Unreleased
- `Ghostium(extensions=[folder])` loads unpacked extensions in branded Chrome (which ignores `--load-extension`). Extensions using `chrome.debugger` work alongside Ghostium, without the debugging bar that shrinks the page.
- Fast typing reaches the requested speed: a repeated or Shift-changing key is lifted in time for the next press instead of the next press waiting out the whole hold (at 200 wpm that lost up to 250 ms per double letter). `Persona(wpm=250, speed=2.5)` now types ~230 wpm.
- `persona.speed` also shortens reading/deciding pauses (dropdowns ~1.5 s instead of ~2.4 s at speed 2).
- `page.wait_for_clear()` keeps watching for up to `appear=8` s for a captcha that is still loading (a modal that opens, spins, then shows hCaptcha), instead of returning at once.
- `human.select` works when given a hidden zero-size focus target (Discord's own select: `[aria-label=Month]` is a 0x0 `role=combobox`): it uses the visible field around it instead of waiting for it to become visible.
- `human.select` works when given the inner `<input>` of a combobox (react-select, e.g. `input[aria-label=Month]` on sign-up date pickers): it finds and verifies the whole widget instead of the empty input. react-select 3/4 (options without ARIA roles) also works with `strategy="keyboard"`.

## 0.1.0 (first public release)

**Use it anywhere**
- `ghostium.humanize(page)` adds human input and challenge handling to a Playwright/Patchright page you already have.
- `Ghostium(cdp_url=...)` drives a browser that is already running (your Chrome, an antidetect or cloud browser) and leaves it running on close.
- `ghostium.sync` is the whole API without async/await. Event handlers and `expect_*` work.
- `ghostium proxy serve` is a local no-auth proxy in front of your proxies, with rotation per connection or by interval, for Selenium, requests, curl or any language. `ProxyForwarder(per_connection=...)` does the same in-process.
- `GHOSTIUM_HOME` moves the data folder.
- The pretrained typing model downloads itself on first use (`GHOSTIUM_MODELS=off` opts out; `ghostium models download keys` pre-installs). It is the typing model (168k real typists; detector AUC 0.96 -> 0.65), checksummed. It is used automatically by every entry point. Non-commercial terms, from its training data.

**Input and behaviour**
- CDP input is the default: your mouse and keyboard stay free, and the events match hardware input field for field (F-004). Real OS input (Windows `SendInput` via a C module, Linux XTest) is opt-in.
- Human mouse paths, typing at a persona WPM (50-100), and wheel or trackpad scrolling. Optional models trained on your own movement and typing.
- `page.human.select()`: native selects, React Select / MUI / ARIA comboboxes, portals, virtualized lists (sorted-list jumps, scrollbar drag on any scrollbar style), async search, Shadow DOM.

**Network and identity**
- Proxies in every common list format (HTTP/HTTPS/SOCKS4/4a/5/5h, IPv6), through a local forwarder: no auth popups, remote DNS, live rotation.
- Residential gateways (Bright Data, Oxylabs, Decodo, IPRoyal, SOAX, NetNut, or a `{session}` template): sessions, country targeting with exit check, sticky or per-run rotation, optional IP cooldown in minutes.
- `ghostium proxy check`: dead/alive and why, latency, anonymity, residential vs datacenter, country, TCP/IP OS, per-site blocks.
- Timezone and geolocation follow the exit IP. The language stays the browser's own unless you ask. WebRTC can't leak around the proxy (F-006). Headless tells removed (F-005).
- Request and response capture that leaves no page-visible trace (F-008).

**Challenges**
- Detects 16 challenge and CAPTCHA types, waits out automatic checks, clicks checkboxes like a person, and hands real puzzles to a human. No solving.

**Ops**
- `GhostiumPool` for parallel sessions. `ghostium doctor` checks your setup. StealthBench compares stacks with real Chrome.
