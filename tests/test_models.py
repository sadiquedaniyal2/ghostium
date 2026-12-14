import hashlib
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ghostium import models


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def release(tmp_path, monkeypatch):
    src = tmp_path / "release"
    src.mkdir()
    files = []
    for name, body in [("m.onnx", b"onnx-bytes"), ("m.json", b"{}")]:
        (src / name).write_bytes(body)
        files.append(models.ModelFile(name, hashlib.sha256(body).hexdigest()))
    monkeypatch.setitem(models.MODELS, "m", models.Model("m", "test", tuple(files), "TERMS"))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(src)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", src
    srv.shutdown()


def test_download_needs_license_acceptance(tmp_path, release):
    with pytest.raises(PermissionError, match="TERMS"):
        models.download("m", accept_license=False, home=tmp_path, base_url=release[0])
    assert not models.installed("m", tmp_path)


def test_download_verifies_and_installs(tmp_path, release):
    dest = models.download("m", accept_license=True, home=tmp_path, base_url=release[0])
    assert models.installed("m", tmp_path)
    assert (dest / "m.LICENSE.txt").read_text(encoding="utf-8").startswith("TERMS")


def test_checksum_mismatch_installs_nothing(tmp_path, release):
    url, src = release
    (src / "m.json").write_bytes(b"tampered")
    with pytest.raises(OSError, match="checksum"):
        models.download("m", accept_license=True, home=tmp_path, base_url=url)
    assert not (tmp_path / "models" / "m.onnx").exists()  # nothing half-installed


def test_unknown_model():
    with pytest.raises(KeyError):
        models.download("nope", accept_license=True)


def test_ensure_auto_downloads_once_and_respects_opt_out(tmp_path, release, monkeypatch):
    url, _ = release
    monkeypatch.setattr(models, "RELEASE", url)
    monkeypatch.setattr(models, "GHOSTIUM_HOME", tmp_path)
    monkeypatch.setattr(models, "_tried", set())
    monkeypatch.setenv("GHOSTIUM_MODELS", "off")
    assert models.ensure("m") is False and not models.installed("m", tmp_path)
    monkeypatch.setenv("GHOSTIUM_MODELS", "auto")
    assert models.ensure("m") is True and models.installed("m", tmp_path)


def test_ensure_never_raises_offline(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "GHOSTIUM_HOME", tmp_path)
    monkeypatch.setattr(models, "_tried", set())
    monkeypatch.setattr(models, "RELEASE", "http://127.0.0.1:9")
    monkeypatch.setenv("GHOSTIUM_MODELS", "auto")
    assert models.ensure("keys") is False
    assert models.ensure("keys") is False  # tried once per process, no retry storm
