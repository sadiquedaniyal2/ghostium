"""Watch Ghostium fill in a form like a person, with a live view of what the page measures.

    python examples/05_watch_it_work.py          # CDP input: your own mouse stays free
    python examples/05_watch_it_work.py --os     # real OS input: watch the actual cursor (hands off!)

The demo page draws the mouse trail and click ripples from the events it receives,
and shows typing speed, keystroke timing and whether every event is trusted.
"""

import argparse
import asyncio
import functools
import threading
from dataclasses import replace
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ghostium import Ghostium, Persona


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def serve(directory: Path) -> str:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(directory)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}/demo.html"


def say(text: str) -> None:
    print(f"  -> {text}", flush=True)


async def main(use_os: bool, linger: float) -> None:
    url = serve(Path(__file__).with_name("demo"))
    persona = replace(Persona.random(), typo_rate=0.015)  # a few corrected typos, for the show
    async with Ghostium(input="os" if use_os else "cdp", coherence=False, handle_challenges=False,
                        persona=persona, extra_args=["--window-size=1280,900"]) as gb:
        page = await gb.new_page()
        h = page.human
        await page.goto(url)
        await h.pause(0.8, 1.2)

        say("typing a name and an email")
        await h.type("#name", "Alex Morgan")
        await h.type("#email", "alex.morgan@example.com")

        say("typing a message: Shift, punctuation, natural rhythm")
        await h.type("#msg", "Hello! This text is typed by Ghostium with human timing. "
                             "Watch the keystroke chart on the right: no two gaps are the same.")

        say("picking from a native dropdown")
        await h.select("#country", "Germany")

        say("picking 'Seat 137' from a virtualized list (scrolls with the wheel until it appears)")
        await h.select("#seat", "Seat 137", exact=True)

        say("date of birth in real React dropdowns (react-select, typing disabled): click + scroll")
        await page.wait_for_selector("#year .rs__control", timeout=20000)
        await h.select("#month", "November")
        await h.select("#day", "17", exact=True)
        await h.select("#year", "1990", exact=True)

        say("ticking the checkbox")
        await h.click("#agree")

        say("scrolling down to the submit button and clicking it")
        await h.click("#submit")

        trusted, total = await page.evaluate("() => [total.trusted, total.n]", isolated_context=False)
        print(f"\n  done: {trusted} of {total} events were trusted browser events")
        print(f"  the window stays open for {linger:.0f} s (close it to quit sooner)")
        closed = asyncio.Event()
        page.raw.on("close", lambda *_: closed.set())
        try:
            await asyncio.wait_for(closed.wait(), linger)
        except asyncio.TimeoutError:
            pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--os", action="store_true", help="real OS input (moves your actual cursor)")
    ap.add_argument("--linger", type=float, default=60, help="seconds to keep the window open at the end")
    a = ap.parse_args()
    asyncio.run(main(a.os, a.linger))
