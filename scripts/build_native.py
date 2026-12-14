"""Build the native input module with the zig C compiler (pip install ziglang).

    python scripts/build_native.py
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    if sys.platform != "win32":
        print("Only the Windows module exists so far (Linux XTest backend is Phase 3).")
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
