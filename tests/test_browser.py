"""Integration tests in a real Chrome (headless, CDP input). Run: pytest -m browser"""

import contextlib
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
