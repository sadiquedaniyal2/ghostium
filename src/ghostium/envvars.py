"""Environment settings that also work in terminals opened before they were set.

On Windows, ``setx`` / "Edit environment variables" only reach programs started
afterwards; an already-open editor or terminal keeps the old environment. We
fall back to the user's saved environment in the registry.
"""

from __future__ import annotations

import os
import sys


def getenv(name: str) -> str | None:
    value = os.environ.get(name)
    if value or sys.platform != "win32":
        return value
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, name)[0]) or None
    except OSError:
        return None
