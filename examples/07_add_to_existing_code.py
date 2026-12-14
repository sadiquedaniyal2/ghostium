"""Add Ghostium to automation you already have, without rewriting it.

Three ways in, pick the one that matches your setup:

  A. You launch Playwright/Patchright yourself  -> ghostium.humanize(page)
  B. A browser is already running (your Chrome, an antidetect browser, a cloud browser)
                                                -> Ghostium(cdp_url=...)
  C. You only want Ghostium's proxy handling for another tool -> see 09_proxy_for_any_tool.py
"""
import asyncio
import sys

import ghostium


async def a_existing_playwright():
    from patchright.async_api import async_playwright   # `playwright.async_api` works the same

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="chrome", headless=False)
        page = await browser.new_page()                  # ... your existing setup, untouched
        page = ghostium.humanize(page)                   # same page, plus .human and .challenge
        await page.goto("https://example.com")           # every Playwright call still works
        await page.human.click("text=Learn more")        # human mouse, CDP input: your cursor stays free
        print("A:", await page.title())
        await browser.close()


async def b_running_browser(cdp_url: str):
    # Start Chrome yourself with:  chrome --remote-debugging-port=9222 --user-data-dir=C:\chrome-debug
    # (or use the debug port your antidetect / cloud browser gives you)
    async with ghostium.Ghostium(cdp_url=cdp_url) as ghost:
        page = await ghost.new_page()                    # a new tab in that browser
        # or drive a tab that is already open:  page = ghost.wrap(ghost.context.pages[0])
        await page.goto("https://example.com")
        await page.human.click("text=Learn more")
        print("B:", await page.title())
    # leaving the block disconnects; the browser and its other tabs keep running


if __name__ == "__main__":
    asyncio.run(a_existing_playwright())
    if len(sys.argv) > 1:                                # python 07_add_to_existing_code.py http://127.0.0.1:9222
        asyncio.run(b_running_browser(sys.argv[1]))
