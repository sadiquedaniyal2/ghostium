"""A pool of residential proxies: sticky per profile, rotated when a site blocks.

Check proxies first:  ghostium proxy check proxies.txt
Datacenter IPs and Linux exits behind Windows Chrome are flagged there.
"""
import asyncio

from ghostium import Ghostium, ProxyPool

pool = ProxyPool.from_file("proxies.txt")  # one URL per line


async def main():
    async with Ghostium(proxy=pool, profile="research-1") as gb:
        print("exit:", gb.geo.ip, gb.geo.country, gb.geo.timezone)  # timezone/language already match it
        page = await gb.new_page()
        await page.goto("https://example.com")
        await gb.rotate_proxy()  # new exit without restarting the browser


asyncio.run(main())
