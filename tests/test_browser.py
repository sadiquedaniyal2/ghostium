"""Integration tests in a real Chrome (headless, CDP input). Run: pytest -m browser"""

import asyncio
import contextlib
import os
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ghostium import Ghostium

pytestmark = pytest.mark.browser
PAGES = Path(__file__).parent / "pages"


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(PAGES)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@contextlib.asynccontextmanager
async def session(server):
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False) as gb:
        page = await gb.new_page()
        await page.goto(server + "/widgets.html")
        yield page


async def test_headless_looks_headed(server):
    """F-005: no HeadlessChrome UA anywhere, and a real-looking screen instead of 800x600."""
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False, profile=None) as gb:
        page = await gb.new_page()
        await page.goto(server + "/widgets.html")
        v = await page.evaluate("""async () => {
          const w = new Worker(URL.createObjectURL(new Blob(['postMessage(navigator.userAgent)'])));
          const wua = await new Promise(r => w.onmessage = e => r(e.data));
          return {ua: navigator.userAgent, app: navigator.appVersion, wua, sw: screen.width, sh: screen.height,
                  ah: screen.availHeight, oh: outerHeight, ow: outerWidth, aw: screen.availWidth};
        }""", isolated_context=False)
    assert "Headless" not in v["ua"] + v["app"] + v["wua"]
    assert (v["sw"], v["sh"]) != (800, 600)
    assert v["ah"] < v["sh"] and v["oh"] <= v["ah"] and v["ow"] <= v["aw"]


async def test_native_select_short_and_long_jumps(server):
    async with session(server) as page:
        assert await page.human.select("#country", "Albania") == "Albania"
        assert await page.eval_on_selector("#country", "e => e.value") == "albania"
        assert await page.human.select("#country", "Pakistan") == "Pakistan"
        assert await page.eval_on_selector("#country", "e => e.value") == "pakistan"


async def test_portal_listbox(server):
    async with session(server) as page:
        assert await page.human.select("#fruit", "Dragon fruit") == "Dragon fruit"
        assert await page.text_content("#fruit") == "Dragon fruit"


async def test_virtualized_list(server):
    async with session(server) as page:
        assert await page.human.select("#virt", "Item 120", exact=True) == "Item 120"
        assert await page.text_content("#virt") == "Item 120"


async def test_async_search_combobox(server):
    async with session(server) as page:
        assert await page.human.select("#city", "Lahore") == "Lahore"
        assert await page.input_value("#city") == "Lahore"


async def test_shadow_dom_dropdown(server):
    async with session(server) as page:
        assert await page.human.select("#shadow button", "Medium") == "Medium"
        assert await page.locator("#shadow button").text_content() == "Medium"


async def test_real_react_select_date_picker(server):
    """Real react-select (needs internet): menu rendered inside the trigger, typing disabled on month/year."""
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False) as gb:
        page = await gb.new_page()
        await page.goto(server + "/react-select.html")
        await page.wait_for_function("() => document.querySelector('.rs__control')", timeout=30000)
        assert await page.human.select("#month", "March", exact=True) == "March"
        assert await page.human.select("#day", "17", exact=True) == "17"
        assert await page.human.select("#year", "1994", exact=True) == "1994"  # 127 options: scrolls the menu
        assert await page.text_content("#out") == '{"month":"March","day":"17","year":"1994"}'
        # keyboard strategy: arrows + the widget's own highlight, Enter only on the exact option
        assert await page.human.select("#month", "November", exact=True, strategy="keyboard") == "November"
        assert await page.human.select("#year", "1990", exact=True, strategy="keyboard") == "1990"
        assert await page.text_content("#out") == '{"month":"November","day":"17","year":"1990"}'


@pytest.mark.parametrize("strategy", ["auto", "keyboard"])
async def test_react_select_by_its_input(server, strategy):
    """The usual selector is the tiny <input aria-label=Month>, which never shows the value:
    react-select 5 and 3 (no ARIA roles on options, no aria-activedescendant)."""
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False) as gb:
        page = await gb.new_page()
        await page.goto(server + "/react-select.html")
        await page.wait_for_function("() => document.querySelector('.rs__control')", timeout=30000)
        assert await page.human.select("#month-input", "April", exact=True, strategy=strategy) == "April"
        assert await page.human.select("#day-input", "9", exact=True, strategy=strategy) == "9"
        assert await page.text_content("#out") == '{"month":"April","day":"9"}'
        await page.goto(server + "/react-select-v3.html")
        await page.wait_for_function("() => window.__ready && document.querySelector('input')", timeout=30000)
        assert await page.human.select("input[aria-label=Month]", "May", exact=True, strategy=strategy) == "May"
        assert await page.human.select("input[aria-label=Day]", "1", exact=True, strategy=strategy) == "1"
        assert await page.human.select("input[aria-label=Year]", "1990", exact=True, strategy=strategy) == "1990"
        assert await page.text_content("#out") == '{"month":"May","day":"1","year":"1990"}'


async def test_select_by_zero_size_focus_target(server):
    """Discord-style select: [aria-label=Month] is a hidden 0x0 combobox inside the visible field."""
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False) as gb:
        page = await gb.new_page()
        await page.goto(server + "/focus-target.html")
        assert await page.human.select("[aria-label=Month]", "May", exact=True) == "May"
        assert await page.human.select("[aria-label=Day]", "17", exact=True) == "17"
        assert await page.human.select("[aria-label=Year]", "1994", exact=True) == "1994"
        assert await page.text_content("#out") == '{"month":"May","day":"17","year":"1994"}'


@pytest.mark.parametrize("widget", ["recaptcha", "hcaptcha"])
async def test_real_captcha_checkbox_detected_and_clicked(server, widget):
    """Real widgets (official test keys, needs internet): must-do checkbox is detected and ticked."""
    from ghostium import Challenge

    url = server.replace("127.0.0.1", "localhost") + f"/captcha.html?w={widget}"
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=True) as gb:
        page = await gb.new_page()
        await page.goto(url, handle_challenges=False)
        await page.wait_for_timeout(4000)  # let the widget load
        from ghostium.challenges import blocking

        kind = await blocking(page.raw)
        assert kind == (Challenge.RECAPTCHA if widget == "recaptcha" else Challenge.HCAPTCHA)
        hit = await page.wait_for_clear(auto_wait=20, human_timeout=1)
        assert hit == kind
        assert await blocking(page.raw) is None  # ticked: token present
        token_field = "g-recaptcha-response" if widget == "recaptcha" else "h-captcha-response"
        assert len(await page.eval_on_selector(f"[name={token_field}]", "e => e.value")) > 20


async def test_captcha_that_loads_in_a_modal_after_submit(server):
    """Click -> modal spins ~3 s -> real hCaptcha (test key) loads: wait_for_clear must wait for it."""
    from ghostium import Challenge
    from ghostium.challenges import blocking

    url = server.replace("127.0.0.1", "localhost") + "/captcha-modal.html"
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=True) as gb:
        page = await gb.new_page()
        await page.goto(url)
        await page.human.click("#go")
        assert await blocking(page.raw) is None  # nothing yet: the modal is still loading
        assert await page.wait_for_clear(appear=15, auto_wait=20, human_timeout=1) == Challenge.HCAPTCHA
        assert await blocking(page.raw) is None  # checkbox ticked: token present
        assert len(await page.eval_on_selector("[name=h-captcha-response]", "e => e.value")) > 20


async def test_unknown_vendor_checkbox_found_and_clicked(server):
    """No vendor markers: falls back to page text + a generic robot-checkbox search (shadow DOM in an iframe)."""
    from ghostium import Challenge
    from ghostium.challenges import blocking, checkbox_box

    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=True) as gb:
        page = await gb.new_page()
        await page.goto(server + "/unknown-captcha.html", handle_challenges=False)
        assert await blocking(page.raw) == Challenge.GENERIC_BLOCK
        assert await checkbox_box(page.raw) is not None
        assert await page.wait_for_clear(auto_wait=10, human_timeout=1) == Challenge.GENERIC_BLOCK
        assert await page.text_content("#msg") == "Welcome"


async def test_type_click_scroll_are_trusted(server):
    async with session(server) as page:
        await page.human.type("#text", "Hello, World!")
        assert await page.input_value("#text") == "Hello, World!"
        await page.human.click("#far")  # below the fold: must wheel-scroll to it
        assert await page.text_content("#far-out") == "clicked"
        # our scripts run in an isolated world; read the page's own global explicitly
        events = await page.evaluate("() => window.__events", isolated_context=False)
        assert events and all(e["trusted"] for e in events)
        assert any(e["type"] == "wheel" for e in events)
        assert any(e["code"] == "KeyH" for e in events if e["type"] == "keydown")


def test_chrome_prefs_merge_keeps_existing(tmp_path):
    import json

    from ghostium.browser import set_chrome_prefs

    prefs = tmp_path / "Default" / "Preferences"
    prefs.parent.mkdir()
    prefs.write_text(json.dumps({"webrtc": {"other": 1}, "profile": {"name": "x"}}))
    set_chrome_prefs(tmp_path, {"webrtc": {"ip_handling_policy": "disable_non_proxied_udp"}})
    got = json.loads(prefs.read_text())
    assert got["webrtc"] == {"other": 1, "ip_handling_policy": "disable_non_proxied_udp"}
    assert got["profile"] == {"name": "x"}


async def test_locale_reaches_workers_and_geolocation_not_pregranted(server):
    """F-007: page, worker and permission state all agree, like a real browser."""
    async with Ghostium(headless=True, input="cdp", coherence=False, handle_challenges=False,
                        locale="de-DE", timezone="America/New_York") as gb:
        page = await gb.new_page()
        await page.goto(server + "/widgets.html")
        v = await page.evaluate("""async () => {
          const src = 'postMessage([navigator.languages, Intl.DateTimeFormat().resolvedOptions().timeZone])';
          const w = new Worker(URL.createObjectURL(new Blob([src])));
          const [wl, wtz] = await new Promise(r => w.onmessage = e => r(e.data));
          const geo = (await navigator.permissions.query({name: 'geolocation'})).state;
          return {pl: navigator.languages, wl, tz: Intl.DateTimeFormat().resolvedOptions().timeZone, wtz, geo};
        }""", isolated_context=False)
    assert v["pl"] == v["wl"] == ["de-DE", "de", "en-US", "en"]
    assert v["tz"] == v["wtz"] == "America/New_York"
    assert v["geo"] == "prompt"


def test_accept_languages_lists():
    from ghostium.browser import accept_languages

    assert accept_languages("en-US") == "en-US,en"
    assert accept_languages("fr-FR") == "fr-FR,fr,en-US,en"


async def test_pool_runs_items_across_separate_sessions(server):
    from ghostium import GhostiumPool

    async def task(page, n):
        await page.goto(server + "/widgets.html")
        if n == 3:
            raise ValueError("boom")
        return n * 2, await page.evaluate("() => (localStorage.x = localStorage.x || Math.random())", isolated_context=False)

    async with GhostiumPool(size=2, headless=True, coherence=False, handle_challenges=False) as pool:
        res = await pool.run(task, range(6))
    assert [r.value[0] for r in res if r.ok] == [0, 2, 4, 8, 10]
    assert isinstance(res[3].error, ValueError)
    assert {r.worker for r in res} == {0, 1}
    # separate profiles: each worker has its own storage
    by_worker = {r.worker: r.value[1] for r in res if r.ok}
    assert by_worker[0] != by_worker[1]


async def test_network_capture_leaves_no_cdp_marks(server):
    """Listening to responses and reading bodies must not trip the Runtime-domain console check."""
    bodies = []

    async def on_response(resp):
        if resp.url.endswith(".json") or ".json?" in resp.url:
            bodies.append(await resp.json())

    async with Ghostium(headless=True, coherence=False, handle_challenges=False) as gb:
        page = await gb.new_page()
        page.raw.on("response", on_response)
        await page.goto(server + "/cdp-detect.html")
        await asyncio.sleep(2)
        hits = await page.evaluate("() => window.__hits", isolated_context=False)
    # F-008: Error.message/name, RegExp, Date, Function and toStringTag getters also fire in plain
    # Chrome with no debugger (Chrome formats console messages itself), so they are no signal.
    # The CDP-only ones (Error.stack serialization, Proxy previews) must stay silent.
    assert not any(k.startswith(("error.stack", "proxy")) for k in hits), hits
    assert len(bodies) == 2 and bodies[0]["source"] == "api"


async def test_debugger_extension_works_alongside_and_stays_hidden(server):
    """chrome.debugger attaches next to Ghostium: both can click, the page keeps its size
    (no debugging bar) and cannot tell that a debugger is attached."""
    no_display = sys.platform.startswith("linux") and not os.environ.get("DISPLAY")
    async with Ghostium(headless=no_display, input="cdp", coherence=False, handle_challenges=False,
                        extensions=[PAGES / "debugger-extension"]) as gb:
        page = await gb.new_page()
        await page.goto(server + "/cdp-detect.html")
        await page.evaluate("""() => { const b = document.createElement('button'); b.id = 'b'; b.textContent = 'go';
            b.style.cssText = 'position:fixed;left:200px;top:200px;width:80px;height:40px';
            b.onclick = e => { b.dataset.n = +(b.dataset.n || 0) + 1; b.dataset.trusted = e.isTrusted; };
            document.body.append(b); }""")
        before = await page.evaluate("() => [innerWidth, innerHeight]")
        sw = None
        for _ in range(50):
            for w in gb.context.service_workers:
                if w.url.endswith("/sw.js") and await w.evaluate("() => typeof self.attachAndClick === 'function'"):
                    sw = w
            if sw:
                break
            await asyncio.sleep(0.1)
        assert sw is not None, "extension did not load"
        assert await sw.evaluate("() => attachAndClick('cdp-detect', 240, 220, ['Network', 'Page'])") == "ok"
        await page.human.click("#b")
        await asyncio.sleep(1.5)
        assert await page.evaluate("() => ({...document.querySelector('#b').dataset})") == {"n": "2", "trusted": "true"}
        assert await page.evaluate("() => [innerWidth, innerHeight]") == before
        hits = await page.evaluate("() => window.__hits", isolated_context=False)
        assert not any(k.startswith(("error.stack", "proxy")) for k in hits), hits


async def test_extension_folder_is_checked(tmp_path):
    with pytest.raises(ValueError, match="manifest.json"):
        await Ghostium(headless=True, coherence=False, extensions=[tmp_path]).start()
