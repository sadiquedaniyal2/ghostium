"""``ghostium doctor``: check this machine's setup and say how to fix what is missing."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from .paths import HOME as GHOSTIUM_HOME

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"
HOME = GHOSTIUM_HOME


@dataclass
class Check:
    status: str
    name: str
    detail: str
    fix: str = ""


def _has(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


def check_python() -> Check:
    v = sys.version_info
    if v < (3, 10):
        return Check(FAIL, "python", platform.python_version(), "Python 3.10+ is required")
    return Check(OK, "python", platform.python_version())


def check_browser() -> Check:
    from .bench.runner import find_chrome

    chrome = find_chrome()
    if chrome:
        return Check(OK, "chrome", chrome)
    return Check(WARN, "chrome", "Google Chrome not found (engine='chrome' is the stealthiest choice)",
                 "install Google Chrome, or use engine='chromium' after: patchright install chromium")


def check_native_input() -> Check:
    if sys.platform == "win32":
        from .native import NativeWinInput, win_input

        w = win_input()
        if isinstance(w, NativeWinInput):
            return Check(OK, "os input", "native C driver (ghostinput.dll): QPC-timed SendInput")
        return Check(WARN, "os input", "using the ctypes fallback (coarser timing)",
                     "pip install ziglang && python scripts/build_native.py")
    if sys.platform.startswith("linux"):
        so = Path(__file__).parent / "native" / "libghostinput_x11.so"
        missing = [b for b in ("Xvfb",) if not shutil.which(b)]
        if missing:
            return Check(WARN, "os input", "Xvfb missing: no private virtual display for OS-level input",
                         "sudo apt install xvfb libxtst-dev")
        return Check(OK, "os input", f"XTest into a private Xvfb ({'native .so' if so.exists() else 'ctypes libXtst'})")
    return Check(INFO, "os input", f"no OS-level backend for {sys.platform}: CDP input is used")


def check_wsl() -> Check | None:
    if sys.platform != "win32":
        return None
    exe = shutil.which("wsl")
    if not exe:
        return Check(INFO, "wsl", "not installed (optional: invisible Linux sessions that never touch your cursor)",
                     "wsl --install -d Ubuntu  (admin, then reboot)")
    try:
        out = subprocess.run([exe, "-l", "-q"], capture_output=True, timeout=15)
        distros = [d for d in out.stdout.decode("utf-16-le", errors="ignore").split() if d.strip("\x00")]
    except (OSError, subprocess.TimeoutExpired):
        distros = []
    if not distros:
        return Check(INFO, "wsl", "installed but no Linux distribution yet",
                     "wsl --install -d Ubuntu  (finish after the reboot)")
    return Check(OK, "wsl", "distributions: " + ", ".join(distros))


def check_models() -> list[Check]:
    out = []
    learned = _has("onnxruntime") and _has("numpy")
    if not learned:
        out.append(Check(WARN, "learned behavior", "onnxruntime/numpy not installed: rule-based mouse and typing",
                         'pip install -e ".[learned]"'))
        return out
    from .human.learned import load_default as load_mouse

    mouse = load_mouse()
    if mouse is None:
        out.append(Check(WARN, "mouse model", "not trained: rule-based mouse movement",
                         "ghostium record, then ghostium train"))
    else:
        if mouse.ar is not None:
            out.append(Check(OK, "mouse model", f"step-by-step model ({mouse.ar.meta.get('pretrain', 0):,} movements from other people)"))
        else:
            out.append(Check(INFO, "mouse model", "whole-path model trained on your recordings only",
                             "ghostium train --pretrain <Boğaziçi dataset folder>  (much more human)"))
    try:
        from .human.learned_keys import load_default as load_keys

        keys = load_keys()
        if keys is None:
            out.append(Check(WARN, "typing model", "not installed: rule-based typing",
                             "ghostium models download keys  (pretrained, non-commercial use; or train-keys)"))
        else:
            from .behavior.keys import NFEAT, NIDS

            ins = {i.name: i.shape[1] for i in keys.sess.get_inputs()}
            if ins.get("ids") != NIDS or ins.get("feats") != NFEAT:
                out.append(Check(FAIL, "typing model", f"trained by an older version (inputs {ins})", "ghostium models download keys --force"))
            else:
                out.append(Check(OK, "typing model", f"trained; {len(keys.styles)} typist styles"))
    except Exception as e:  # noqa: BLE001
        out.append(Check(FAIL, "typing model", f"failed to load: {e}", "ghostium models download keys --force"))
    data = HOME / "data"
    n = len(list(data.glob("*.jsonl"))) if data.exists() else 0
    out.append(Check(OK if n >= 3 else INFO, "recordings", f"{n} session(s) in {data}",
                     "" if n >= 3 else "more rounds of `ghostium record` improve your personal model"))
    if _has("torch"):
        import torch

        gpu = torch.cuda.get_device_name(0) if torch.cuda.is_available() else None
        out.append(Check(OK if gpu else INFO, "training", f"torch {torch.__version__}, " + (f"GPU: {gpu}" if gpu else "CPU only")))
    return out


def check_bench_keys() -> Check:
    from .envvars import getenv

    have = bool(getenv("GHOSTIUM_RECAPTCHA_SITE_KEY")) and bool(getenv("GHOSTIUM_RECAPTCHA_SECRET"))
    if have:
        return Check(OK, "recaptcha score", "v3 keys set: StealthBench reports a real score")
    return Check(INFO, "recaptcha score", "no v3 keys: StealthBench skips the score test",
                 "create a v3 key (domains: localhost, 127.0.0.1); set GHOSTIUM_RECAPTCHA_SITE_KEY / _SECRET")


async def check_launch() -> Check:
    """Start a real session and look at the most basic leaks."""
    from .browser import Ghostium

    try:
        async with Ghostium(headless=True, coherence=False, handle_challenges=False, input="cdp") as gb:
            page = await gb.new_page()
            v = await page.evaluate("() => [navigator.webdriver, navigator.userAgent.includes('Headless'), screen.width,"
                                    " screen.height, outerHeight <= screen.availHeight]", isolated_context=False)
    except Exception as e:  # noqa: BLE001
        return Check(FAIL, "launch", f"could not start a session: {str(e)[:200]}", "see the error above")
    bad = [n for n, b in (("navigator.webdriver", v[0]), ("Headless in UA", v[1]),
                          ("800x600 headless screen", (v[2], v[3]) == (800, 600)), ("window larger than screen", not v[4])) if b]
    if bad:
        return Check(FAIL, "launch", "leaks: " + ", ".join(bad))
    return Check(OK, "launch", f"headless session: webdriver hidden, UA clean, screen {v[2]}x{v[3]}")


async def check_network() -> Check:
    from .geo import lookup_exit

    try:
        g = await lookup_exit(None)
        return Check(OK, "network", f"exit {g.country} / {g.timezone} ({g.org or 'unknown ISP'})")
    except Exception as e:  # noqa: BLE001
        return Check(WARN, "network", f"exit IP lookup failed: {str(e)[:120]}", "check the connection / proxy")


async def run(launch: bool = True, network: bool = True) -> list[Check]:
    checks = [check_python(), check_browser(), check_native_input()]
    if (w := check_wsl()) is not None:
        checks.append(w)
    checks += check_models()
    checks.append(check_bench_keys())
    if network:
        checks.append(await check_network())
    if launch:
        checks.append(await check_launch())
    return checks


def report(checks: list[Check]) -> str:
    icon = {OK: "[ ok ]", WARN: "[warn]", FAIL: "[FAIL]", INFO: "[info]"}
    lines = []
    for c in checks:
        lines.append(f"{icon[c.status]} {c.name:16s} {c.detail}")
        if c.fix and c.status != OK:
            lines.append(f"{'':7s}{'':16s} -> {c.fix}")
    fails = sum(c.status == FAIL for c in checks)
    warns = sum(c.status == WARN for c in checks)
    lines.append("")
    lines.append("all good" if not fails and not warns else f"{fails} problem(s), {warns} warning(s)")
    return "\n".join(lines)


def main(launch: bool = True, network: bool = True) -> int:
    checks = asyncio.run(run(launch, network))
    print(report(checks))
    return 1 if any(c.status == FAIL for c in checks) else 0
