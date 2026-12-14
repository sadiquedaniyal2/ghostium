"""Ghostium never solves CAPTCHAs. When a site shows a puzzle, it pauses and tells you."""
import asyncio

from ghostium import Ghostium


async def notify(kind, url):
    print(f"[needs a human] {kind} on {url}: solve it in the browser window, the script will continue")


async def main():
    async with Ghostium(on_challenge=notify) as gb:
        page = await gb.new_page()
        await page.goto("https://www.google.com/recaptcha/api2/demo")
        await page.wait_for_clear(human_timeout=300)  # returns once the challenge is gone
        print("clear, continuing")


asyncio.run(main())
