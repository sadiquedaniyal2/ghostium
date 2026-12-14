# Findings

Detection leaks found while building Ghostium, with evidence and fixes.
Every finding is reproducible with StealthBench (`ghostium bench`).

## F-001: Playwright-family launches show a `--no-sandbox` infobar that shrinks the viewport

**Affects:** Playwright, Patchright, and any wrapper that keeps Playwright's
default `chromiumSandbox: false` on headful Chrome.

Chrome displays *"You are using an unsupported command-line flag: --no-sandbox"*
above the page. The bar takes ~56 CSS px, so `innerHeight` is smaller than a
normal window of the same size (e.g. 861 vs 917 with identical `outerHeight`).
A page can measure this from `outerHeight - innerHeight`.

**Evidence:** StealthBench baseline (an un-automated Chrome launch) reports
inner height 917; Patchright reports 861 in the same window size.

**Fix:** launch with `chromium_sandbox=True` (Ghostium default). This also restores
Chrome's process sandbox.

## F-002: CDP-initiated navigation intermittently exposes zeroed window geometry to early scripts

**Affects:** Every CDP-driven stack tested (Playwright, Patchright, Ghostium in CDP mode).

When a page is loaded via `Page.navigate` (what `page.goto()` uses), scripts that
run at parse time can see `outerWidth == outerHeight == screenX == screenY == 0`.
After load the values are correct. Real user navigation never showed this.

**Evidence (Chrome 158, Windows 11):**

| Navigation | Early zeroed geometry |
|---|---|
| Un-automated Chrome launch (baseline) | 0 / every run |
| First navigation of the launch tab via CDP | every run |
| Subsequent `page.goto()` | 1 / 8 |
| In-page navigation (`location.href = ...`) | 0 / 8 |

**Fix:** in OS input mode Ghostium navigates through the omnibox (Ctrl+L, type,
Enter): browser-initiated, with no CDP navigation and the same
`Sec-Fetch-Site: none` semantics as a person typing a URL. This is
`navigate="auto"`/`"address_bar"`.

## F-003: Vanilla Playwright's default viewport emulation reports a fake 1280x720 screen

`screen.width/height` equal the emulated viewport (1280x720) and `availHeight == height`
(no taskbar), which contradicts the real display. Ghostium uses `no_viewport=True`, so
the real screen and window are reported.

## Note: the classic `Runtime.enable` Error-stack probe no longer fires in current Chrome

The well-known console/`Error.stack` getter check reported clean even for vanilla
Playwright on Chrome 158. StealthBench keeps it as an informational probe only.
Passing it proves nothing.

## F-004: CDP mouse events match real OS input field-for-field (Chrome 158, Patchright)

Same page, same click, once with `Input.dispatchMouseEvent` (CDP) and once with
Windows `SendInput`: `isTrusted`, `screenX - clientX` / `screenY - clientY`
(equal to the real window frame, so the old `screenX == clientX` tell is gone),
`movementX/Y`, `pointerType`, `pressure` (0.5 while pressed), `width/height`,
`sourceCapabilities`, `which`, `buttons` and `detail` were identical, headed and
headless. What CDP input can still give away is the *pattern* (teleporting
cursor, perfect timing, no pre-click pause), which the behavior model handles;
OS input stays the default on headed Windows as defence in depth.

## F-005: headless Chrome announces itself twice (UA string, 800x600 screen)

New headless mode on Chrome 158 reports `HeadlessChrome/158.0.0.0` in
`navigator.userAgent`, `navigator.appVersion`, worker UAs and the `User-Agent`
header, while the client-hint brands (`sec-ch-ua`, `userAgentData`) are the same
as headed Chrome, so the two disagree. It also reports an 800x600 screen with no
taskbar, a size no current desktop has.

Fix: in headless mode Ghostium reads the browser's real UA once, then relaunches
with `--user-agent=` set to the headed form. A launch flag covers pages, workers
and headers, and leaves the brands untouched. It also passes `--screen-info` with
a common real resolution and the matching scaling (e.g. 1536x864 at 1.25), a
taskbar or menu-bar work area, and a window that fits inside it. The flag takes
physical pixels; window size and position are in CSS pixels. The screen is
stable per profile. Headed mode is still preferred.

## F-006: the WebRTC launch flag is ignored, so WebRTC leaks the real IP through a proxy

A local audit ran Chrome through two authenticated HTTP proxies. Everything
went through the proxy: page and background traffic, DNS (CONNECT by hostname),
and the rotation to a new proxy. WebRTC did not. STUN still returned
`srflx` candidates with the machine's real public IPv4 and IPv6, even though
Chrome was started with `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`.
Current Chrome ignores that switch.

Fix: before launch, when a proxy is set, Ghostium writes the policy into the
profile's `Default/Preferences`: `webrtc.ip_handling_policy =
disable_non_proxied_udp` and `multiple_routes_enabled = false`. This is the same
setting that Chrome's own settings and the WebRTC-control extensions write. In
the re-run audit WebRTC gave no candidates at all. A site sees this as WebRTC
offering no direct route, which is what any privacy-conscious or corporate
Chrome looks like. It does not reveal an address that differs from the proxy.

## F-007: the CDP locale override stops at the page; workers report the real language

With `locale="de-DE"` set through Playwright, which uses CDP
`Emulation.setLocaleOverride`, a page reported `navigator.languages =
["de-DE"]`. Dedicated and shared workers on the same page still reported the
machine's `["en-US","en"]`. Any script can start a worker and compare the two,
so the mismatch gives the override away. The one-item list and the bare
`Accept-Language: de-DE` header are also unlike any real Chrome.

Fix: Ghostium writes Chrome's own content-language setting
(`intl.accept_languages`, the setting under Settings > Languages) into the
profile instead. Pages, iframes, every kind of worker and the header now all
report `de-DE,de;q=0.9,en-US;q=0.8,en;q=0.7`, the same list a real German
Chrome sends. The browser menus keep the user's language. The timezone override
was already the same in workers, because it applies to the whole renderer.

A related change: the spoofed geolocation is no longer pre-granted. On a fresh
profile, `permissions.query({name:'geolocation'})` used to return `granted`;
it now returns `prompt`, as it does for real new visitors. Pass
`grant_geolocation=True` to restore the old behaviour.

## F-008: CDP "console serialization" checks give no signal in Chrome 158, and request capture is invisible

The best-known CDP check works like this. A page logs an object with a tripwire
getter (`Error.stack`, a Proxy, `toString`), on the idea that only a CDP client
with the `Runtime` domain enabled builds previews of console arguments and so
trips it. `tests/pages/cdp-detect.html` runs ten variants every 100 ms and
reports which ones fired. Results, headed:

| Run | Fired |
|---|---|
| Plain Chrome, no debugger attached | Error.message, Error.name, RegExp.source, Date.toString, Function.toString, toStringTag |
| Plain Playwright | the same six |
| Ghostium, while capturing every response and reading bodies | the same six |

Those six fire without any debugger, because Chrome formats console messages
itself, so a site using them would flag every real visitor. The CDP-only
variants (`Error.stack` serialization, Proxy previews) fired for none of the
three, including plain Playwright. On these checks Ghostium cannot be told
apart from plain Chrome.

Request and response capture (`page.raw.on("response")` plus `resp.json()`)
uses the Network domain, which the driver already keeps on, so listening adds no
page-visible signal. Rewriting traffic is different: `page.route` turns on
request interception, which changes caching and service-worker behaviour.
Ghostium's examples only read.

Given F-004 (CDP input events match hardware input field for field) and this
result, input now defaults to CDP. The user's own mouse and keyboard stay free,
and OS input is opt-in (`input="os"`).
