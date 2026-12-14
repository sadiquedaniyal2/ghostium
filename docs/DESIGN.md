# Ghostium — Design (working name)

A fully open-source stealth browser automation stack. It combines the best
existing tools and fixes what each one leaves open, at every layer:
engine, driver, input, network, identity, and measurement.

**Positioning (revised after the Dec 2026 landscape check):** open stealth
Chromium engines already exist (Clearcote, Fortress, CloakBrowser). We do
**not** compete on the engine. Ghostium is the **engine-agnostic stealth layer
around any engine.** It covers OS-level input with learned behavior,
network/TCP/proxy coherence, server-environment realism, interactions on hard
widgets, and an independent cross-tool benchmark. That's where every existing
project stops.

License target: **Apache-2.0**. No AGPL dependencies (nodriver and Zendriver
are excluded) so companies can adopt it.

---

## 1. Principles

1. **Coherence over randomness.** Modern detectors cross-check layers (IP ↔ TLS ↔
   HTTP/2 ↔ UA ↔ Client Hints ↔ GPU ↔ fonts ↔ timezone ↔ TCP stack ↔ behavior).
   A boring, consistent identity beats a random, exotic one.
2. **No JavaScript injection for fingerprints.** JS overrides are detectable
   (`Function.toString`, prototype checks, timing). Spoof natively (C++/CDP
   Emulation) or not at all.
3. **Don't lie when you don't have to.** On stock Chrome, the real machine *is*
   the fingerprint. Only spoof on the engine built for it.
4. **Measure everything.** Every claim is backed by StealthBench, which is reproducible and public.

---

## 2. Landscape: what we take and what we fix

| Tool | We take | Gap we fix |
|---|---|---|
| Patchright (Apache-2.0) | Leak-free Playwright driver (no `Runtime.enable`, no automation flags) | Headless UA/Client-Hints leaks, window geometry, no fingerprint, behavior, or proxy layer |
| Camoufox (MPL-2.0) | Firefox engine with C++ spoofing | Offered as a second engine; Firefox's small market share makes it stand out, so Chromium is the default |
| CloakBrowser | Optional engine (source-patched Chromium; now also has a `humanize` flag, proxies, and geoip) | Binary needs a license key (1 free session). Humanization is rule-based and CDP-only |
| Clearcote (BSD-3) | **Default spoofing engine (Tier C)**: open, reproducible stealth Chromium, Playwright drop-in, personas and TLS profiles | Its licensed build keeps private stealth work. No OS-level input, TCP alignment, or proxy orchestration |
| Fortress | Optional engine (Chromium C++ fingerprint fixes) | Its README says it's behind on IP egress and on behavior beyond mouse movement |
| Ulixee Hero + DoubleAgent | Prior art: TCP/TLS emulation and a detection test suite | Node-only, still alpha (v2.0.0-alpha), slow releases. DoubleAgent tests one stack, not many tools side by side |
| Stealth MCP servers (vibheksoni, Obscura, invisible-playwright-mcp…) | Show the demand for agent-facing stealth | Wrap a single engine and add none of the network, TCP, or behavior layers |
| browserforge (Apache-2.0) | Real-world fingerprint distributions | Used only for the spoofing engine, and tied to the proxy's location |
| curl_cffi (MIT) | Chrome TLS/H2 impersonation for HTTP calls | Shares a cookie jar with the browser session |
| Botasaurus | Mouse movement as the standard to beat | Replaced with a learned model trained on real human data |
| nodriver / Zendriver / Pydoll / DrissionPage | Lessons on raw-CDP control | Non-standard APIs, AGPL or headless leaks. We stay Playwright-compatible |

### What already exists vs. what's new

| Capability | Exists today? | Ghostium |
|---|---|---|
| Source-level Chromium fingerprint patches | Yes (Clearcote, CloakBrowser, Fortress) | Integrate, don't rebuild |
| CDP leak removal | Yes (Patchright) | Build on it |
| Rule-based humanized mouse | Yes (Botasaurus, CloakBrowser) | Baseline only |
| Proxy rotation + geoip | Partial (CloakBrowser, Agentic Stealth Browser) | Full manager, forwarder, ban detection, coherence verification |
| **OS-level input (SendInput / XTest per display)** | Not found | **New** |
| **Learned behavior model + adversarial gate** | Research papers only | **New** |
| **TCP/IP OS alignment (measure, tunnel, SYN rewrite)** | Hero (alpha, Node) | **New in Python, maintained** |
| **Server environment realism (GPU, audio, fonts, VM tells)** | Not found as a package | **New** |
| **Reliable hard-widget interaction (custom dropdowns etc.)** | Not found | **New** |
| **Independent multi-tool scorecard incl. network + behavior + challenge rate** | Partial, one-off blogs | **New, continuous** |

---

## 3. Architecture (layers)

```
┌──────────────────────────────────────────────────────────────┐
│ Interfaces: Python API (Playwright-compatible) · CLI · MCP · Docker │
├──────────────────────────────────────────────────────────────┤
│ Identity: Profile = fingerprint + proxy binding + storage +  │
│           behavior persona  (persistent, encrypted at rest)  │
├───────────────┬───────────────┬──────────────┬───────────────┤
│ Engine        │ Driver        │ Input        │ Network       │
│ A stock Chrome│ Patchright++  │ Behavior     │ Proxy manager │
│ B Camoufox    │ virtual       │ model + CDP/ │ GeoIP coherence│
│ C Clearcote/… │ display       │ OS injection │ TCP/TLS align │
├───────────────┴───────────────┴──────────────┴───────────────┤
│ StealthBench: probes · public detectors · network · behavior │
└──────────────────────────────────────────────────────────────┘
```

### 3.1 Engine layer

- **Tier A: stock Google Chrome** (`channel="chrome"`). Its fingerprint is real and
  coherent by definition. This is the default and it ships first.
- **Tier B: Camoufox**, for targets that tolerate Firefox.
- **Tier C: a source-patched stealth Chromium**, used through a pluggable
  engine adapter. The default is the Clearcote open build (BSD-3), with
  CloakBrowser and Fortress as options. We **don't maintain our own fork** unless
  StealthBench shows gaps that upstream won't fix. In that case we carry a small
  patch set and send fixes upstream. Checklist used to audit any Tier C engine:
  - Per-profile seeded canvas, WebGL readPixels, and AudioContext output
  - WebGL vendor and renderer, WebGPU `GPUAdapterInfo`, plus a matching parameter set
  - A per-OS font allowlist, so font enumeration matches the claimed OS
  - Screen, `devicePixelRatio`, `hardwareConcurrency`, `deviceMemory`
  - A UA that matches the full Client Hints set (`fullVersionList`, `platformVersion`, arch, bitness)
  - Native timezone and locale (no JS)
  - `navigator.webdriver` and the headless markers removed at the source
  - CDP input fidelity, and suppressed CDP side effects in the Runtime and Console domains
  - Proprietary codecs (H.264/AAC) and Widevine present, as in real Chrome.
    Plain Chromium builds lack them, which is a tell.
  - Spoofed values identical in workers, service workers, and iframes
  - Stable per-profile noise: re-sampling canvas, audio, or WebGL must return
    the same value, because detectors re-sample to catch randomizers

### 3.2 Driver layer (Patchright++)

- Never call `Runtime.enable`. Use isolated worlds for our own evaluation.
- Override the headless UA **and** `userAgentMetadata` through
  `Emulation.setUserAgentOverride`, which closes the `HeadlessChrome` and Client Hints leaks.
- Realistic window geometry: a nonzero screen position, and outer/inner size
  differences that match the claimed OS's browser chrome. This closes the
  "window at origin with no toolbars" tell.
- **Headful but invisible** (preferred over headless):
  - Linux: Xvfb or Xorg-dummy at realistic resolutions and color depth.
  - Windows: a virtual monitor through an IddCx indirect display driver, with Chrome placed on it.
- Persistent profiles (`launch_persistent_context`), so no fresh-profile
  signals appear.

### 3.3 Input layer (behavior)

Detectors now score physics, not just `isTrusted`. CDP input is already
trusted, so the remaining problem is behavior.

- **v1, rule-based:** minimum-jerk velocity profile, Fitts's-law durations,
  overshoot plus correction, physiological tremor, and event rate matched to the
  display refresh rate (60/144/240 Hz). Keystroke dynamics use bigram latencies,
  dwell time, and occasional corrected typos. Scrolling switches between
  mouse-wheel notches and trackpad momentum, depending on the persona.
- **v2, learned:** a diffusion or GAN trajectory generator trained on public
  human mouse datasets (SapiMouse, Bogazici; check licenses first), trained on
  the local RTX GPU and exported to ONNX for CPU inference at runtime.
- **Adversarial CI gate:** train a BeCAPTCHA-style discriminator (human vs.
  ours). Every release must not lower its error rate on our output.
- **Delivery backends** (OS-level is the default whenever a display exists):
  - `os` (default with a display): the real OS input path, with genuine event
    timing and coalescing. Written in C.
    - Linux: **XTest per Xvfb display**. Each session gets its own display, so
      this scales to many parallel sessions. Preferred over `uinput`, which is
      global to the machine.
    - Windows: `SendInput`. It targets only the focused window on the active
      desktop, so one session per machine or VM.
  - `cdp` (fallback): for pure headless runs. Trusted, but it skips the OS path.

### 3.4 Network layer and proxy integration

**Proxy manager (built in):**
- Schemes: `http`, `https`, `socks5`, `socks5h`, with auth.
- A **local forwarder** on 127.0.0.1 handles upstream auth. This avoids
  Chrome's auth popups and URL-credential limits, and lets us swap the upstream
  per context without restarting the browser. It is Python asyncio first and
  moves to Rust if throughput needs it.
- Pools: sticky sessions (with a TTL, and provider session-ID templating in usernames),
  rotation policies (per request, per context, or on ban), health checks,
  failover, per-domain rules, and pool sizing ≥ 2× concurrency.
- **Ban detection:** status codes 403/429, challenge-page signatures, or
  sudden redirects mark the exit as burned, rotate it, and optionally retry.

**Coherence engine.** On every proxy acquire, look up the exit IP *through
the proxy* to get country, timezone, coordinates, and ASN. Set the timezone,
locale, `Accept-Language`, and geolocation to match, then verify before the
first real navigation.

**Leak control:**
- DNS: always resolve remotely (`socks5h` or the forwarder resolves upstream),
  and disable Chrome's DoH so it can't bypass the proxy.
- WebRTC: `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`.

**TCP/IP OS fingerprint alignment (OS level).** Through SOCKS/HTTP proxies,
the target sees the *proxy's* TCP stack. That is usually Linux (TTL 64), which
contradicts a Windows UA (TTL 128). Detectors such as p0f and Zardaxt check this.
- Measure each exit's TCP signature with a self-hosted echo endpoint in StealthBench.
- Choose a profile OS consistent with the exit, or warn.
- **Tunnel mode** (WireGuard/TUN): packets are NATed rather than re-originated,
  so the host OS's TCP signature survives end to end. This is the best option
  for a Windows profile on a Windows host.
- **Linux server mode:** an optional TCP SYN rewriter (NFQUEUE or eBPF, in C)
  sets TTL, window size, and option order to match the claimed OS.

**TLS / HTTP2.** Real Chrome produces a real JA4 and H2 fingerprint. The HTTP
fast lane (`curl_cffi`) impersonates the *same* Chrome major version and
shares the browser's cookies, so API calls skip page loads without changing identity.

### 3.5 Identity layer

A profile is a fingerprint (Tier C only), a proxy binding (sticky), cookies
and storage, optional history warm-up, and a behavior persona (speed,
precision, handedness, device type). Each profile is stored as a directory,
with optional encryption at rest.

- **Aging and warm-up:** a fresh profile with no cookies, `history.length`
  of 1, and direct deep-link navigation looks new. Warm-up visits ordinary
  sites and builds realistic storage and cookie history over days.
- **Activity realism:** session pacing, dwell time, and time-of-day activity
  matched to the profile's timezone. Navigation goes through referrer chains
  (search → site → page) instead of always deep-linking.
- **Import:** bring cookies and storage from a real browser profile.

### 3.6 Environment realism (servers and VMs)

Running on a cloud box or VM leaks through the environment, even with a
perfect engine. A `ghostium doctor` command checks each item and either fixes
it or explains the fix:

- **GPU:** SwiftShader or llvmpipe WebGL renderers expose a VM. Use GPU
  passthrough, a Tier C engine that spoofs WebGL coherently, or stay on real hardware.
- **Audio:** no sound device changes AudioContext `sampleRate` and
  `baseLatency`, and empties `enumerateDevices`. Fix with a virtual sink
  (PulseAudio/PipeWire null sink).
- **Fonts:** a Linux host claiming Windows needs the claimed OS's font set,
  plus emoji rendering that matches it.
- **Hardware shape:** 2 cores, 1 GB `deviceMemory`, and 800×600 or 1024×768
  screens are VM tells. Set realistic values, including `availHeight` minus the taskbar.
- **Media devices and speech:** realistic camera and mic counts, and
  `speechSynthesis` voices that match the OS (Windows and macOS voice lists
  are distinct).
- **Input-device coherence:** `maxTouchPoints`, and `pointer`/`hover` media
  queries, consistent with a desktop persona.
- **CSS and display:** `prefers-color-scheme`, `color-gamut`, dynamic range,
  `forced-colors`, and refresh rate (it must match the input event rate).
- **Locale depth:** `navigator.keyboard.getLayoutMap()`, `Intl`
  number/date formats, and `Accept-Language` q-values, all matching the locale.
- **Clock:** host clock synced (NTP), and DST rules correct for the timezone.
- **Network extras:** IPv6 leaks blocked or proxied. Without UDP through the
  proxy, HTTP/3 (QUIC) is missing, and real Chrome uses QUIC. Use SOCKS5 UDP
  ASSOCIATE where the provider supports it.
- **Storage:** `navigator.storage.estimate()` quota should look like a normal
  disk, not an incognito or tmpfs session.

### 3.7 Smart interactions (hard widgets)

Many sites use widgets that break normal automation. Playwright's
`select_option` only works on native `<select>`, and it sets the value
through JS, which skips the mouse/focus/keyboard sequence a human produces.

`page.human.select(target, "Option")` detects the widget type and operates it
the way a person would, then **verifies** the result:

| Widget | Strategy |
|---|---|
| Native `<select>` | OS-level click opens the real popup, then click or arrow keys to the option. No JS value setting |
| ARIA combobox / listbox (MUI, Ant Design, Headless UI, Radix, react-select…) | Find the popup through `aria-controls`/`aria-owns`/`role=option`, including **portals** rendered at `<body>` level |
| Searchable / autocomplete | Type with human cadence, wait for async results (network-idle on the results request), pick the match |
| Virtualized lists (only visible rows exist in the DOM) | Scroll the list with human wheel input until the option renders, using type-ahead if available |
| Multi-select / tag inputs | Repeat the selection with verification, and handle chip removal |
| Shadow DOM / iframes | Pierce open shadow roots, and switch frames transparently |
| Hover menus / cascaders | Path-aware mouse movement that stays inside the menu's hover corridor |

Each step retries with a different strategy (mouse → keyboard → type-ahead)
before failing. It ends with a check that the widget's displayed value or the
hidden input matches the target. The same engine covers date pickers, sliders,
file uploads (including OS file dialogs when using OS-level input), and
drag-and-drop.

### 3.8 Orchestration and operations

- **Browser pool:** concurrency limits, per-session CPU/RAM caps, crash
  recovery, and a session queue with retries.
- **Remote mode:** a WebSocket endpoint, so any Playwright client can connect.
- **Live view:** stream the session's virtual display (WebRTC or noVNC). This
  also powers the human-in-the-loop handoff.
- **Recording:** traces, screenshots, and video, plus a replay viewer that
  shows where a run got flagged.
- **Bandwidth control:** opt-in blocking of heavy resources to save proxy
  traffic, with a warning, since blocking images and CSS is itself a signal.
- **Extensions:** load real extensions, because real users have them.
- **Plugin system**, so the community can add engines, proxy providers, and widget strategies.
- **Sync and async Python APIs.** A Node SDK can come later.

---

## 4. StealthBench

The open, reproducible benchmark that proves our claims. Every result is
compared with a **baseline: real Chrome launched with no automation**. Being
identical to the baseline is the goal; a "pass" means nothing on its own.

Tiers, in order of how much they matter:
1. **Real protected targets** (`--targets`): pass, challenge, or block per
   contender, with the protecting vendor detected from cookies (DataDome, Akamai,
   PerimeterX, Kasada, Imperva, Cloudflare, AWS WAF). Low volume, permitted sites only.
2. **Trust scores**: reCAPTCHA v3 score, and must-do CAPTCHA appearance and difficulty.
3. **Network**: JA4 and HTTP/2 fingerprints as the server sees them, plus the TCP/IP signature.
4. **Behavior**: discriminator score on recorded input (Phase 2).
5. **Timing races**: leaks that appear only intermittently (see docs/FINDINGS.md F-002).
6. **Local probes**: the floor. Every serious driver passes most of them.

- **Local probes** (offline): webdriver/CDP artifacts, UA ↔ Client Hints ↔
  platform, `Intl` timezone ↔ IP, WebGL/WebGPU coherence, window geometry,
  font/OS coherence, permissions quirks.
- **Public detector pages:** bot.sannysoft, CreepJS, BrowserScan, Pixelscan,
  rebrowser bot-detector, deviceandbrowserinfo, fingerprint.com demo.
- **Network:** a self-hosted echo server reporting JA4, HTTP/2 SETTINGS/priority,
  and the p0f TCP signature.
- **Behavior:** the discriminator score from §3.3.
- **Contenders:** vanilla Playwright, Patchright, Camoufox, CloakBrowser,
  Pydoll, Zendriver, DrissionPage, SeleniumBase, and Ghostium.
- Runs weekly in CI and publishes a table and its raw JSON.

---

## 5. Interfaces

- Python: `async with Ghostium(profile="acct1", proxy=pool) as browser:` →
  a Playwright-compatible `page`, plus `page.human.click()`, `.type()`, `.scroll()`.
- CLI: `ghostium launch`, `ghostium bench`, `ghostium proxy test`.
- MCP server, so AI agents can drive it.
- Docker image: Xvfb, Chrome, and the forwarder, preconfigured.

## 6. Challenges and CAPTCHAs

The real fix is **not being challenged.** Modern CAPTCHAs (reCAPTCHA v3,
Turnstile, hCaptcha passive) are invisible trust scores, and they only show a
puzzle when the score is low. The whole stack exists to keep that score high.

- **Challenge detection:** recognize Turnstile, Cloudflare interstitials,
  reCAPTCHA, hCaptcha, and DataDome or PerimeterX blocks, and report them as typed events.
- **Interstitials and checkboxes:** wait out automatic checks, and click
  checkbox widgets with OS-level human-like input.
- **Human-in-the-loop handoff:** when a real puzzle appears, pause the session,
  notify the user with a live view, and resume once it's solved. Cookies are
  saved to the profile so the challenge rarely repeats.
- **Testing your own site:** support the official reCAPTCHA and Turnstile test keys.
- **Feedback loop:** challenge rate per profile, proxy, and engine is a
  StealthBench metric.

## 7. Out of scope (deliberately)

Automatic solving of image and audio puzzles (AI models or solver farms),
bulk account creation, and credential stuffing. These defeat controls whose
only purpose is to require a human, and they risk a takedown.

---

## 8. Roadmap

| Phase | Deliverable | Hardware |
|---|---|---|
| 1 | Driver (Tier A) + Clearcote adapter (Tier C), proxy manager + forwarder, coherence engine, rule-based input with OS-level (Windows `SendInput`) and CDP backends, smart `select` for dropdowns, challenge detection + handoff, StealthBench v1 | Current PC |
| 2 | Learned behavior model + discriminator CI gate, full smart-interaction set (date pickers, sliders, uploads, drag) | RTX 5070 |
| 3 | Linux XTest/Xvfb scaling, Windows virtual display, Linux TCP rewriter, `ghostium doctor` environment checks, pool, live view | Current PC + Linux VM |
| 4 | Engine audit against the Tier C checklist; carry or upstream patches only where gaps remain | Cloud build only if needed |
| 5 | Public launch: scorecard, docs, demo, Show HN | n/a |
