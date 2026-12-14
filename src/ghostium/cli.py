"""Command line: ``ghostium launch | bench | proxy check | geo``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path


async def _launch(a: argparse.Namespace) -> None:
    from .browser import Ghostium

    async with Ghostium(proxy=a.proxy, profile=a.profile, engine=a.engine, headless=False, coherence=not a.no_coherence) as gb:
        if gb.geo:
            print(f"exit IP {gb.geo.ip} ({gb.geo.country}, {gb.geo.timezone}) locale {gb.geo.locale}")
        page = await gb.new_page()
        if a.url:
            await page.goto(a.url)
        print("browser open: close the window or press Ctrl+C to quit")
        closed = asyncio.Event()
        gb.context.on("close", lambda *_: closed.set())
        page.raw.on("close", lambda *_: closed.set() if not gb.context.pages else None)
        await closed.wait()


async def _bench(a: argparse.Namespace) -> None:
    from .bench import run_bench

    out = Path(a.out)
    targets = None
    if a.targets:
        lines = Path(a.targets).read_text(encoding="utf-8").splitlines()
        targets = [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]
    results = await run_bench(a.contenders.split(","), headless=a.headless, public=a.public, proxy=a.proxy, targets=targets, outdir=out)
    print((out / "results.md").read_text(encoding="utf-8"))
    for r in results:
        if r.error:
            print(f"[{r.name}] error: {r.error}", file=sys.stderr)
    print(f"results written to {out.resolve()}")


async def _sample_gateway(proxy, n: int, country: str | None) -> None:
    """Open ``n`` sessions on a residential gateway: how many distinct IPs, where, what kind."""
    from collections import Counter

    from .geo import lookup_exit
    from .proxy import ProxyForwarder
    from .proxy.quality import assess

    async def one(i: int) -> dict:
        try:
            async with ProxyForwarder(proxy.with_session(country=country)) as fwd:
                g = await lookup_exit(fwd.url)
                q = await assess(g.ip, fwd.url) if i < 3 else None  # the classifiers are rate limited
            return {"ip": g.ip, "country": g.country, "isp": (q and q.isp) or g.org, "warnings": q.warnings if q else []}
        except Exception as e:  # noqa: BLE001
            return {"error": str(e)[:120]}

    rows = await asyncio.gather(*(one(i) for i in range(n)))
    ok = [r for r in rows if "ip" in r]
    print(json.dumps({
        "gateway": str(proxy), "provider": proxy.provider.name if proxy.provider else "template",
        "sessions": n, "working": len(ok), "unique_ips": len({r["ip"] for r in ok}),
        "countries": dict(Counter(r["country"] for r in ok)),
        "wrong_country": sum(1 for r in ok if country and r["country"].upper() != country.upper()),
        "warnings": sorted({w for r in ok for w in r["warnings"]}),
        "errors": [r["error"] for r in rows if "error" in r][:3],
    }))


async def _proxy_check(a: argparse.Namespace) -> None:
    from .geo import lookup_exit
    from .proxy import ProxyForwarder, ProxyPool
    from .proxy.quality import assess

    pool = ProxyPool.from_file(a.target, country=a.country) if Path(a.target).is_file() else ProxyPool.from_list([a.target], country=a.country)
    await pool.health_check()
    for st in pool.proxies:
        if st.healthy and st.proxy.rotatable and a.sessions > 1:
            await _sample_gateway(st.proxy, a.sessions, a.country)
            continue
        line = {"proxy": str(st.proxy), "healthy": st.healthy, "latency_s": round(st.last_latency, 2) if st.last_latency else None}
        if st.healthy:
            try:
                async with ProxyForwarder(st.proxy.with_session(country=a.country)) as fwd:
                    g = await lookup_exit(fwd.url)
                    q = await assess(g.ip, fwd.url)
                line |= {"exit_ip": g.ip, "country": g.country, "timezone": g.timezone, "org": g.org}
                line |= {k: v for k, v in q.to_dict().items() if k != "ip"}
                line["verdict"] = "ok" if not q.warnings else "warn"
            except Exception as e:  # noqa: BLE001
                line["geo_error"] = str(e)[:200]
        print(json.dumps(line))


async def _geo(a: argparse.Namespace) -> None:
    from .geo import lookup_exit
    from .proxy import Proxy, ProxyForwarder

    if a.proxy:
        async with ProxyForwarder(Proxy.parse(a.proxy).with_session()) as fwd:
            g = await lookup_exit(fwd.url)
    else:
        g = await lookup_exit(None)
    print(json.dumps(g.to_dict(), indent=2))


async def _record(a: argparse.Namespace) -> None:
    from .behavior.recorder import run_recorder

    await asyncio.to_thread(run_recorder, open_browser=not a.no_browser)


async def _train(a: argparse.Namespace) -> None:
    from .behavior.train import train

    res = await asyncio.to_thread(train, epochs=a.epochs, pretrain_root=Path(a.pretrain) if a.pretrain else None)
    print(json.dumps(res, indent=2))


async def _eval_behavior(a: argparse.Namespace) -> None:
    from .behavior.train import evaluate

    print(json.dumps(await asyncio.to_thread(evaluate), indent=2))


async def _train_keys(a: argparse.Namespace) -> None:
    from pathlib import Path

    from .behavior.keys import AALTO_ZIP, train_and_eval

    path = Path(a.data) if a.data else AALTO_ZIP
    if not path.exists():
        print(f"Aalto keystroke data not found at {path}.\n"
              "Download Keystrokes.zip from https://userinterfaces.aalto.fi/136Mkeystrokes/ "
              "(non-commercial use, cite Dhakal et al. CHI 2018) and pass --data PATH.")
        return
    res = await asyncio.to_thread(train_and_eval, path, a.typists, a.epochs)
    print(json.dumps(res, indent=2))


async def _doctor(a: argparse.Namespace) -> None:
    from . import doctor

    checks = await doctor.run(launch=not a.quick, network=not a.quick)
    print(doctor.report(checks))
    if any(c.status == doctor.FAIL for c in checks):
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ghostium", description="Stealth browser automation")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("launch", help="open a stealth browser window")
    s.add_argument("url", nargs="?")
    s.add_argument("--proxy", help="proxy URL or path to a proxies file")
    s.add_argument("--profile", help="persistent profile name")
    s.add_argument("--engine", default="chrome", help="chrome | chromium | path to a Chromium-based build")
    s.add_argument("--no-coherence", action="store_true", help="don't align timezone/locale to the exit IP")
    s.set_defaults(fn=_launch)

    s = sub.add_parser("bench", help="run StealthBench")
    s.add_argument("--contenders", default="baseline,ghostium,patchright", help="comma list: baseline (real un-automated Chrome),ghostium,patchright,playwright")
    s.add_argument("--public", action="store_true", help="also visit public detector sites (incl. TLS/H2 fingerprint, reCAPTCHA v3 score)")
    s.add_argument("--targets", help="file with protected URLs you are allowed to test; reports challenge rate")
    s.add_argument("--headless", action="store_true")
    s.add_argument("--proxy")
    s.add_argument("--out", default="bench-results")
    s.set_defaults(fn=_bench)

    s = sub.add_parser("proxy", help="proxy tools")
    psub = s.add_subparsers(dest="pcmd", required=True)
    c = psub.add_parser("check", help="health + exit geo for a proxy URL or a proxies file")
    c.add_argument("target")
    c.add_argument("--sessions", type=int, default=1, help="for residential gateways: open N sessions, report unique IPs")
    c.add_argument("--country", help="two-letter country to target on residential gateways")
    c.set_defaults(fn=_proxy_check)

    s = sub.add_parser("record", help="record your own mouse/typing behavior (training data)")
    s.add_argument("--no-browser", action="store_true", help="print the URL instead of opening it")
    s.set_defaults(fn=_record)

    s = sub.add_parser("train", help="train the learned mouse model on recorded data (GPU if available)")
    s.add_argument("--epochs", type=int, default=400)
    s.add_argument("--pretrain", help="folder of the Boğaziçi mouse dynamics dataset: learn from 19 people first")
    s.set_defaults(fn=_train)

    s = sub.add_parser("train-keys", help="train the learned typing model on the Aalto 136M keystrokes data")
    s.add_argument("--data", help="path to Keystrokes.zip (default ~/.ghostium/datasets/aalto-keystrokes.zip)")
    s.add_argument("--typists", type=int, default=20000, help="how many typists to sample")
    s.add_argument("--epochs", type=int, default=6)
    s.set_defaults(fn=_train_keys)

    s = sub.add_parser("doctor", help="check this machine's setup and how to fix what is missing")
    s.add_argument("--quick", action="store_true", help="skip the browser launch and network checks")
    s.set_defaults(fn=_doctor)

    s = sub.add_parser("eval-behavior", help="detector AUC: human vs rule-based vs learned movement")
    s.set_defaults(fn=_eval_behavior)

    s = sub.add_parser("geo", help="show the exit IP geo (optionally through a proxy)")
    s.add_argument("--proxy")
    s.set_defaults(fn=_geo)

    a = p.parse_args(argv)
    try:
        asyncio.run(a.fn(a))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
