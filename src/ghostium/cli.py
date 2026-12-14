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


def _read_targets(targets: list[str]) -> list[str]:
    lines: list[str] = []
    for t in targets:
        if Path(t).is_file():
            lines += [ln.strip() for ln in Path(t).read_text(encoding="utf-8-sig").splitlines()
                      if ln.strip() and not ln.lstrip().startswith("#")]
        else:
            lines.append(t)
    return lines


async def _proxy_serve(a: argparse.Namespace) -> None:
    """A plain local HTTP proxy in front of authenticated / SOCKS / rotating upstreams, for
    tools that can't do proxy auth (Selenium, Chrome flags) or any language's HTTP client."""
    import time

    from .proxy import ProxyForwarder, ProxyPool

    lines = _read_targets(a.target)
    try:
        pool = ProxyPool.from_list(lines, country=a.country, session_minutes=a.session_minutes,
                                   strategy="random" if a.random else "round_robin")
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(2) from None
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print(f"warning: listening on {a.host}: anyone who can reach this port can use your proxy",
              file=sys.stderr)

    per_conn = None
    if a.rotate == "connection":
        def per_conn():
            return pool.acquire()

    fwd = ProxyForwarder(None if per_conn else pool.acquire(), host=a.host, port=a.port,
                         on_upstream_error=lambda p, e: pool.report_failure(p), per_connection=per_conn)
    await fwd.start()
    print(f"ghostium proxy: {fwd.url}  ({len(pool.proxies)} upstream{'s' if len(pool.proxies) != 1 else ''}, "
          f"rotate: {a.rotate}{f' every {a.every:g} s' if a.rotate == 'interval' else ''})")
    if fwd.upstream is not None:
        print(f"  upstream: {fwd.upstream.url(redact=True)}")
    print("  use it as an http proxy without credentials; Ctrl+C stops", flush=True)
    try:
        last = time.monotonic()
        while True:
            await asyncio.sleep(1)
            if a.rotate == "interval" and time.monotonic() - last >= a.every:
                fwd.set_upstream(pool.acquire())
                last = time.monotonic()
                print(f"  rotated -> {fwd.upstream.url(redact=True)}", flush=True)
    finally:
        await fwd.stop()


async def _models(a: argparse.Namespace) -> None:
    from . import models

    if a.mcmd == "list":
        for m in models.MODELS.values():
            state = "installed" if models.installed(m.name) else "not installed"
            print(f"{m.name:6} {state:14} {m.summary}")
        print(f"\nfolder: {models.model_dir()}")
        return
    m = models.MODELS.get(a.name)
    if m is None:
        print(f"error: unknown model {a.name!r}; available: {', '.join(models.MODELS)}", file=sys.stderr)
        raise SystemExit(2)
    accept = a.accept_license
    if not accept:
        print(m.license, "\n")
        if not sys.stdin.isatty():
            print("re-run with --accept-license to accept these terms", file=sys.stderr)
            raise SystemExit(2)
        accept = input("Accept these terms and download? [y/N] ").strip().lower() in ("y", "yes")
        if not accept:
            raise SystemExit(1)
    dest = await asyncio.to_thread(models.download, a.name, accept_license=True, force=a.force)
    print(f"installed {a.name} -> {dest} (used automatically from now on)")


async def _proxy_check(a: argparse.Namespace) -> None:
    from .proxy import Proxy
    from .proxy.checker import check_many

    lines = _read_targets(a.target)

    # residential gateways: sample N sessions instead of one check
    if a.sessions > 1:
        rest = []
        for ln in lines:
            try:
                p = Proxy.parse(ln)
            except ValueError:
                rest.append(ln)
                continue
            if p.rotatable:
                await _sample_gateway(p, a.sessions, a.country)
            else:
                rest.append(ln)
        lines = rest
        if not lines:
            return
    if a.country:
        def targeted(ln: str) -> str:
            try:
                p = Proxy.parse(ln)
            except ValueError:
                return ln  # reported as an unparseable line by the checker
            return p.with_session(country=a.country).url() if p.rotatable else ln

        lines = [targeted(ln) for ln in lines]

    done = 0

    def progress(r):
        nonlocal done
        done += 1
        if not a.json and sys.stderr.isatty():
            print(f"\r  checked {done}/{len(lines)}", end="", file=sys.stderr, flush=True)

    results = await check_many(lines, concurrency=a.concurrency, timeout=a.timeout, tries=a.tries, sites=a.site or (),
                               judge=not a.no_judge, details=not a.no_details, deep=a.deep, on_result=progress)
    if not a.json and sys.stderr.isatty():
        print("\r" + " " * 40 + "\r", end="", file=sys.stderr)

    if a.json:
        for r in results:
            print(json.dumps(r.to_dict()))
    else:
        _print_table(results, a.site or ())

    if a.out:
        out = Path(a.out)
        if out.suffix.lower() == ".csv":
            import csv

            cols = ["proxy", "status", "error", "latency_ms", "exit_ip", "anonymity", "ip_type", "country", "city",
                    "timezone", "isp", "listed_proxy", "tcp_os"]
            with out.open("w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=cols + [f"site:{s}" for s in a.site or ()], extrasaction="ignore")
                w.writeheader()
                for r in results:
                    w.writerow(r.to_dict() | {f"site:{k}": v for k, v in r.sites.items()})
        else:
            out.write_text(json.dumps([r.to_dict() for r in results], indent=1), encoding="utf-8")
        print(f"results written to {out}")
    if a.save_alive:
        keep = [r.detected or ln for ln, r in zip(lines, results) if r.alive and _passes(r, a)]
        Path(a.save_alive).write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
        print(f"{len(keep)} working proxies saved to {a.save_alive}")


def _passes(r, a) -> bool:
    """Filters for --save-alive."""
    if a.max_ms and (r.latency_ms or 0) > a.max_ms:
        return False
    if a.only_type and r.ip_type and r.ip_type not in a.only_type.split(","):
        return False
    if a.elite and r.anonymity not in ("elite", "unknown"):
        return False
    return not (a.site and any(not isinstance(v, int) or v >= 400 for v in r.sites.values()))


def _print_table(results, sites) -> None:
    from collections import Counter

    mark = {"alive": "OK  ", "dead": "DEAD", "timeout": "SLOW", "auth_failed": "AUTH", "blocked": "BLCK"}
    print(f"{'':4} {'proxy':42} {'ms':>6} {'anonymity':11} {'type':11} {'cc':3} {'exit ip':16} note")
    for r in results:
        note = r.error or ""
        if r.leaked_headers:
            note = "adds " + ",".join(r.leaked_headers)
        if r.listed_proxy and r.ip_type != "mobile":
            note = (note + "; " if note else "") + "IP on proxy lists"
        for site, st in r.sites.items():
            if st != 200:
                note = (note + "; " if note else "") + f"{site.split('/')[2] if '//' in site else site}={st}"
        print(f"{mark.get(r.status, 'ERR '):4} {r.proxy[:42]:42} {r.latency_ms or '':>6} {r.anonymity or '':11} "
              f"{r.ip_type or '':11} {r.country or '':3} {r.exit_ip or '':16} {note}")
    c = Counter(r.status for r in results)
    alive = [r for r in results if r.alive]
    print(f"\n{len(results)} checked: " + ", ".join(f"{v} {k}" for k, v in c.most_common()))
    if alive:
        ms = sorted(r.latency_ms for r in alive if r.latency_ms)
        types = Counter(r.ip_type for r in alive if r.ip_type)
        print(f"alive: median {ms[len(ms) // 2] if ms else '?'} ms, " + ", ".join(f"{v} {k}" for k, v in types.items())
              + f", {len({r.exit_ip for r in alive})} unique exit IPs")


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
    c = psub.add_parser("check", help="check proxies: dead/alive, speed, anonymity, IP type, country")
    c.add_argument("target", nargs="+", help="proxy URLs, host:port[:user:pass] lines, or files of them")
    c.add_argument("--concurrency", type=int, default=50)
    c.add_argument("--timeout", type=float, default=10.0, help="seconds per request")
    c.add_argument("--tries", type=int, default=2, help="requests per proxy for the latency median")
    c.add_argument("--site", action="append", help="also fetch this URL through each proxy (repeatable)")
    c.add_argument("--no-judge", action="store_true", help="skip the anonymity check")
    c.add_argument("--no-details", action="store_true", help="skip country / ISP / IP type lookup")
    c.add_argument("--deep", action="store_true", help="also the TCP/IP OS a site would see (first 20 alive)")
    c.add_argument("--json", action="store_true", help="one JSON object per proxy instead of a table")
    c.add_argument("--out", help="write all results to .json or .csv")
    c.add_argument("--save-alive", help="write working proxies (original lines) to this file")
    c.add_argument("--max-ms", type=int, help="with --save-alive: drop slower proxies")
    c.add_argument("--only-type", help="with --save-alive: e.g. residential,mobile")
    c.add_argument("--elite", action="store_true", help="with --save-alive: drop proxies that add proxy headers")
    c.add_argument("--sessions", type=int, default=1, help="for residential gateways: open N sessions, report unique IPs")
    c.add_argument("--country", help="two-letter country to target on residential gateways")
    c.set_defaults(fn=_proxy_check)
    v = psub.add_parser("serve", help="local no-auth proxy in front of your proxies (for Selenium, requests, any tool)")
    v.add_argument("target", nargs="+", help="proxy URLs / lines, or files of them")
    v.add_argument("--port", type=int, default=8899)
    v.add_argument("--host", default="127.0.0.1", help="listen address (keep 127.0.0.1 unless you mean to share it)")
    v.add_argument("--rotate", choices=["never", "interval", "connection"], default="never",
                   help="never: one upstream/session; interval: new one every --every seconds; "
                        "connection: new one per client connection")
    v.add_argument("--every", type=float, default=600.0, help="seconds between rotations with --rotate interval")
    v.add_argument("--random", action="store_true", help="pick upstreams at random instead of in order")
    v.add_argument("--country", help="two-letter country for residential gateways")
    v.add_argument("--session-minutes", type=int, help="ask gateways to hold each IP this long")
    v.set_defaults(fn=_proxy_serve)

    s = sub.add_parser("models", help="pretrained behaviour models (download / list)")
    msub = s.add_subparsers(dest="mcmd", required=True)
    m = msub.add_parser("download", help="download a pretrained model (checksummed)")
    m.add_argument("name", help="model name, e.g. keys")
    m.add_argument("--accept-license", action="store_true", help="accept the model's license terms without asking")
    m.add_argument("--force", action="store_true", help="download again even if installed")
    m.set_defaults(fn=_models)
    m = msub.add_parser("list", help="available models and whether they are installed")
    m.set_defaults(fn=_models)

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
