"""Build the native input module with the zig C compiler (pip install ziglang).

    python scripts/build_native.py
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if sys.platform.startswith("linux"):
        out = ROOT / "src" / "ghostium" / "native" / "libghostinput_x11.so"
        cmd = ["gcc", "-O2", "-shared", "-fPIC", "-o", str(out), str(ROOT / "native" / "linux" / "ghostinput_x11.c"), "-lX11", "-lXtst"]
        print(" ".join(cmd), "\n(needs: sudo apt install gcc libx11-dev libxtst-dev)")
        return subprocess.call(cmd)
    if sys.platform != "win32":
        print("no native module for this platform yet; the ctypes fallback is used")
        return 0
    out = ROOT / "src" / "ghostium" / "native" / "ghostinput.dll"
    cmd = [
        sys.executable, "-m", "ziglang", "cc", "-shared", "-O2", "-target", "x86_64-windows-gnu",
        "-o", str(out), str(ROOT / "native" / "win" / "ghostinput.c"), "-luser32", "-lwinmm",
    ]
    print(" ".join(cmd))
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
