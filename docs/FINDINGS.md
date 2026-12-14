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
