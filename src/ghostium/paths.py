"""Where Ghostium keeps its files: ~/.ghostium, or $GHOSTIUM_HOME (e.g. on a data volume)."""
import os
from pathlib import Path

HOME = Path(os.environ.get("GHOSTIUM_HOME") or Path.home() / ".ghostium")
