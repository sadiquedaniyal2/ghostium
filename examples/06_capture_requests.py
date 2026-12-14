"""Capture a site's network traffic (e.g. the JSON its own API returns) while browsing.

Reading traffic uses CDP's Network domain, which the driver already has on, so
listening adds nothing a page can notice. Read responses, don't rewrite them:
``page.route`` (interception) changes caching and service-worker behaviour.
"""
import asyncio
import json

from ghostium import Ghostium


async def main():
    captured = []

    async def on_response(resp):
        if "json" in (resp.headers.get("content-type") or ""):
            try:
                captured.append({"url": resp.url, "status": resp.status, "body": await resp.json()})
            except Exception:  # bodies of redirects / aborted requests are not available
                pass

    async with Ghostium() as gb:
        page = await gb.new_page()
        page.raw.on("response", on_response)  # every request of this tab, including fetch/XHR
        await page.goto("https://httpbin.org/anything")
        await page.raw.evaluate("() => fetch('/json').then(r => r.json())")
        await asyncio.sleep(1)

    for c in captured:
        print(c["status"], c["url"], json.dumps(c["body"])[:100])


asyncio.run(main())
