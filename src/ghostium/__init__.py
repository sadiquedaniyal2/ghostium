"""Ghostium: engine-agnostic stealth browser automation."""

from .browser import Ghostium, GhostPage, Profile
from .challenges import Challenge
from .human import Human, Persona
from .interact import SelectError
from .pool import GhostiumPool, TaskResult
from .proxy import Proxy, ProxyForwarder, ProxyPool

__version__ = "0.1.0.dev0"
__all__ = [
    "Ghostium", "GhostiumPool", "TaskResult", "GhostPage", "Profile", "Human", "Persona", "Challenge", "SelectError",
    "Proxy", "ProxyPool", "ProxyForwarder", "__version__",
]
