"""Dropping Ghostium into existing automation: humanize(), cdp_url attach, blocking API."""

import socket
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import ghostium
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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_humanize_an_existing_page(server):
    """A page opened by the user's own Patchright code gains .human, keeps every Playwright method."""
    from patchright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=True)
        try:
            page = ghostium.humanize(await browser.new_page(), handle_challenges=False)
            assert ghostium.humanize(page) is page  # idempotent
            await page.goto(server + "/widgets.html")
            await page.human.type("#text", "hi there")
            assert await page.input_value("#text") == "hi there"
            assert await page.human.select("#country", "Pakistan") == "Pakistan"
            events = await page.evaluate("() => window.__events", isolated_context=False)
            assert events and all(e["trusted"] for e in events)
        finally:
            await browser.close()


def test_humanize_rejects_launch_options():
    with pytest.raises(TypeError, match="proxy"):
        ghostium.humanize(object(), proxy="http://x:1")


async def test_attach_to_running_browser_leaves_it_running(server):
    """cdp_url: drive a browser someone else launched; close() only disconnects."""
    from patchright.async_api import async_playwright

    port = _free_port()
    async with async_playwright() as pw:
        owner = await pw.chromium.launch(channel="chrome", headless=True, args=[f"--remote-debugging-port={port}"])
        try:
            async with Ghostium(cdp_url=f"http://127.0.0.1:{port}", handle_challenges=False) as ghost:
                assert ghost.attached
                page = await ghost.new_page()
                await page.goto(server + "/widgets.html")
                await page.human.type("#text", "attached")
                assert await page.input_value("#text") == "attached"
            # a tab opened by another CDP tool (nodriver, truedriver, Puppeteer), found by its target id
            other = await owner.new_page()
            cdp = await other.context.new_cdp_session(other)
            target_id = (await cdp.send("Target.getTargetInfo"))["targetInfo"]["targetId"]
            async with Ghostium(cdp_url=f"http://127.0.0.1:{port}", handle_challenges=False) as ghost:
                page = await ghost.page_for(target_id)
                await page.goto(server + "/widgets.html")
                await page.human.type("#text", "same tab")
                assert await other.input_value("#text") == "same tab"
            assert owner.is_connected()  # still running after ghost.close()
            assert (await owner.new_page()) is not None
        finally:
            await owner.close()


def test_blocking_api(server):
    """ghostium.sync: no async/await anywhere, events and expect_* included."""
    from ghostium.sync import Ghostium as SyncGhostium

    seen = []
    with SyncGhostium(headless=True, coherence=False, handle_challenges=False) as ghost:
        page = ghost.new_page()
        page.on("response", lambda r: seen.append((r.url, r.status)))
        with page.expect_response(lambda r: r.url.endswith("/data.json")) as info:
            page.goto(server + "/widgets.html")
            page.evaluate("() => fetch('/data.json')", isolated_context=False)
        assert info.value.json()["source"] == "api"
        page.human.type("#text", "sync works")
        assert page.input_value("#text") == "sync works"
        assert page.locator("#text").input_value() == "sync works"
        assert page.human.persona.wpm > 0
        assert len(ghost.context.pages) >= 1
    assert any(u.endswith("/widgets.html") and s == 200 for u, s in seen)
