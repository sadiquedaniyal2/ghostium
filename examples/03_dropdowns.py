"""Any dropdown: native <select>, ARIA combobox, react-select, virtualized lists, Shadow DOM.

Ghostium opens it, scrolls like a person until the option is visible, clicks it and
checks that the value took. strategy="keyboard" uses arrow keys instead.
"""
import asyncio

from ghostium import Ghostium


async def main():
    async with Ghostium() as gb:
        page = await gb.new_page()
        await page.goto("https://react-select.com/home")
        picked = await page.human.select(".basic-single", "Purple")  # the first react-select on the page
        print("picked", picked)


asyncio.run(main())
