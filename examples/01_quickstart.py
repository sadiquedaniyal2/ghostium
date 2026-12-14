"""Open a page through a proxy and act like a person: click, type, pick from a dropdown."""
import asyncio

from ghostium import Ghostium


async def main():
    # proxy is optional; any of http://, https://, socks5:// with user:pass works
    async with Ghostium(proxy=None, profile="demo") as gb:
        page = await gb.new_page()
        await page.goto("https://example.com")       # also waits out "checking your browser" pages
        await page.human.click("text=Learn more")
        print(await page.title())


asyncio.run(main())
