"""Private virtual displays (Linux): headful Chrome without a visible window.

Headful on a virtual display avoids every headless tell, and each session gets
its own X server, so OS-level input (XTest) never touches the user's desktop
and many sessions run in parallel.
"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys

# common real desktop resolutions (weights roughly follow desktop market share)
RESOLUTIONS = [((1920, 1080), 50), ((1366, 768), 12), ((1536, 864), 10), ((2560, 1440), 10), ((1440, 900), 6), ((1600, 900), 6), ((1280, 720), 3), ((3840, 2160), 3)]


class VirtualDisplay:
    def __init__(self, size: tuple[int, int] | None = None, depth: int = 24) -> None:
        if not sys.platform.startswith("linux"):
            raise OSError("virtual displays need Linux (on Windows use WSL2 or a VM)")
        if not shutil.which("Xvfb"):
            raise OSError("Xvfb not found: sudo apt install xvfb")
        self.size = size or random.choices([r for r, _ in RESOLUTIONS], weights=[w for _, w in RESOLUTIONS])[0]
        self.depth = depth
        self.proc: subprocess.Popen | None = None
        self.name: str | None = None

    def start(self) -> VirtualDisplay:
        r, w = os.pipe()
        w_, h_ = self.size
        listen = ["-nolisten", "tcp"]
        sock_dir = "/tmp/.X11-unix"
        if os.path.isdir(sock_dir) and not os.access(sock_dir, os.W_OK):
            # WSL2 (WSLg) and some containers mount this read-only. Linux abstract sockets
            # need no directory, and Xlib clients (Chrome) find them first anyway.
            listen += ["-nolisten", "unix"]
        self.proc = subprocess.Popen(
            ["Xvfb", "-displayfd", str(w), "-screen", "0", f"{w_}x{h_}x{self.depth}", *listen, "+extension", "XTEST"],
            pass_fds=(w,), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.close(w)
        with os.fdopen(r) as f:
            num = f.readline().strip()  # Xvfb writes the display number once ready
        if not num:
            self.stop()
            raise OSError("Xvfb failed to start")
        self.name = f":{num}"
        return self

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
