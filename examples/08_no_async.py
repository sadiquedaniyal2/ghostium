"""The whole API without async/await, for plain scripts (and Selenium-style code)."""
from ghostium.sync import Ghostium

with Ghostium(profile="demo") as ghost:
    page = ghost.new_page()
    page.on("response", lambda r: print(r.status, r.url) if "json" in (r.headers.get("content-type") or "") else None)
    page.goto("https://example.com")
    page.human.click("text=Learn more")
    print(page.title())
