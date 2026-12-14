"""Pretrained behaviour models.

The typing model downloads itself the first time a session needs it (once, ~0.5 MB,
checksummed). ``GHOSTIUM_MODELS=off`` turns that off (e.g. for commercial use, offline
machines or CI); ``ghostium models download keys`` installs it explicitly.

Models live outside the package because their training data has its own license:
the keystroke model is trained on the Aalto 136M Keystrokes dataset, which allows
non-commercial use with attribution only. Ghostium's code stays Apache-2.0; the
model is a separate download you accept those terms for.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .paths import HOME as GHOSTIUM_HOME

RELEASE = "https://github.com/sadiquedaniyal2/ghostium/releases/download/models-v1"


@dataclass(frozen=True)
class ModelFile:
    name: str
    sha256: str


@dataclass(frozen=True)
class Model:
    name: str
    summary: str
    files: tuple[ModelFile, ...]
    license: str


AALTO_TERMS = """\
Ghostium keystroke model: trained on the 136M Keystrokes dataset.

  Dhakal, Feit, Kristensson, Oulasvirta. Observations on Typing from 136 Million
  Keystrokes. CHI 2018. https://doi.org/10.1145/3173574.3174220
  https://userinterfaces.aalto.fi/136Mkeystrokes/

The dataset's terms: "free to use this data for non-commercial use in your own
research or projects with attribution to the authors." This model is derived from
it and comes under the same terms: NON-COMMERCIAL USE ONLY, with attribution.
For commercial use, set GHOSTIUM_MODELS=off (and delete the model if it was
downloaded): Ghostium's built-in typing needs no model, or train one on data you
are licensed to use."""

MODELS: dict[str, Model] = {
    "keys": Model(
        name="keys",
        summary="typing rhythm of real typists (hold times, key overlap, Shift timing); detector AUC 0.96 -> 0.65",
        files=(
            ModelFile("keys.onnx", "8a1e75269894e508a7964cdd474f80d0ecc5820bf017873e0b81c20c9c9e66c5"),
            ModelFile("keys.json", "d1f8a712636ddd01652098718fcc9f810f6f387781826684e1f7e12f8393e23a"),
        ),
        license=AALTO_TERMS,
    ),
}


def model_dir(home: Path | None = None) -> Path:
    return (home or GHOSTIUM_HOME) / "models"


def installed(name: str, home: Path | None = None) -> bool:
    return all((model_dir(home) / f.name).is_file() for f in MODELS[name].files)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(name: str, *, accept_license: bool, home: Path | None = None, base_url: str = RELEASE,
             force: bool = False, timeout: float = 60.0) -> Path:
    """Download a model into ``~/.ghostium/models`` (checksummed). ``accept_license`` must be
    True: it records that you accept the model's terms (see ``MODELS[name].license``)."""
    if name not in MODELS:
        raise KeyError(f"unknown model {name!r}; available: {', '.join(MODELS)}")
    if not accept_license:
        raise PermissionError(f"the {name!r} model has its own license; read it and pass accept_license=True:\n\n"
                              + MODELS[name].license)
    model = MODELS[name]
    dest = model_dir(home)
    dest.mkdir(parents=True, exist_ok=True)
    if installed(name, home) and not force:
        return dest
    with tempfile.TemporaryDirectory() as tmp:
        for f in model.files:
            part = Path(tmp) / f.name
            req = urllib.request.Request(f"{base_url}/{f.name}", headers={"User-Agent": "ghostium"})
            with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as out:
                shutil.copyfileobj(r, out)
            got = _sha256(part)
            if got != f.sha256:
                raise OSError(f"{f.name}: checksum mismatch (got {got[:12]}…, want {f.sha256[:12]}…); not installed")
        for f in model.files:  # all verified: move into place together
            shutil.move(str(Path(tmp) / f.name), dest / f.name)
    (dest / f"{name}.LICENSE.txt").write_text(model.license + "\n", encoding="utf-8")
    return dest


_tried: set[str] = set()
log = logging.getLogger("ghostium.models")


def auto_enabled() -> bool:
    return os.environ.get("GHOSTIUM_MODELS", "auto").strip().lower() not in ("off", "0", "no", "false", "none")


def ensure(name: str, *, timeout: float = 10.0) -> bool:
    """Install ``name`` if it's missing and automatic downloads are on. Never raises: on
    failure (offline, blocked) Ghostium falls back to its built-in behaviour. Tried once
    per process."""
    if installed(name):
        return True
    if not auto_enabled() or name in _tried:
        return False
    _tried.add(name)
    model = MODELS[name]
    log.warning("first run: downloading the pretrained %r model into %s (once). It is trained on the "
                "Aalto 136M Keystrokes data: non-commercial use with attribution only (details in %s.LICENSE.txt). "
                "Commercial use: set GHOSTIUM_MODELS=off.", name, model_dir(), name)
    try:
        download(name, accept_license=True, timeout=timeout, base_url=RELEASE)
        return True
    except Exception as e:  # noqa: BLE001 - optional: never break a session over it
        log.info("model %r not downloaded (%s); using built-in behaviour", name, e)
        return False
