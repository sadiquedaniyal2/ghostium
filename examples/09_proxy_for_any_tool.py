"""Use Ghostium's proxy handling from any tool: requests, Selenium, curl, another language.

Start a local proxy in front of your provider (auth, SOCKS, rotation and country handled
by Ghostium; the local side needs no credentials, which Chrome flags and Selenium can't send):

    ghostium proxy serve "gw.provider.com:7000:user:pass" --country us --port 8899
    ghostium proxy serve proxies.txt --rotate connection     # new upstream per connection
    ghostium proxy serve proxies.txt --rotate interval --every 300

Then point anything at http://127.0.0.1:8899. Or run the same thing in-process, below.
"""
import asyncio

from ghostium import ProxyForwarder, ProxyPool


async def main():
    pool = ProxyPool.from_list(["socks5://user:pass@host:1080"])     # your proxies / gateway
    async with ProxyForwarder(per_connection=pool.acquire, port=8899) as fwd:
        print("local proxy:", fwd.url)
        # requests:  requests.get(url, proxies={"http": fwd.url, "https": fwd.url})
        # Selenium:  options.add_argument(f"--proxy-server={fwd.url}")
        # curl:      curl -x http://127.0.0.1:8899 https://api.ipify.org
        await asyncio.sleep(3600)


asyncio.run(main())
