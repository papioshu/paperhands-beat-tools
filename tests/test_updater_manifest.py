"""Beat Manager reads the shared SOUNDANCE updates.json (no network: urlopen is faked)."""

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import updater  # noqa: E402

URL = "https://example.test/updates.json"


def _manifest(version="1.4.0", url="https://example.test/SOUNDANCE-BeatManager-Setup-1.4.0.exe", sha="a" * 64):
    return {"schema": 1, "parts": {"beat-manager": {"version": version, "url": url, "sha256": sha, "notes": "n"}}}


def _serve(monkeypatch, payloads):
    """payloads: url -> bytes, or an Exception to raise."""
    def fake_urlopen(req, timeout=None):
        target = req.full_url if hasattr(req, "full_url") else req
        item = payloads[target]
        if isinstance(item, Exception):
            raise item
        return io.BytesIO(item)
    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)


def test_manifest_newer(monkeypatch):
    _serve(monkeypatch, {URL: json.dumps(_manifest("1.4.0")).encode()})
    avail, latest, url, err = updater.check_manifest("1.3.0", URL)
    assert (avail, latest, err) == (True, "1.4.0", "")
    assert url.endswith("SOUNDANCE-BeatManager-Setup-1.4.0.exe")


@pytest.mark.parametrize("latest", ["1.3.0", "1.2.0"])
def test_manifest_same_or_older(monkeypatch, latest):
    _serve(monkeypatch, {URL: json.dumps(_manifest(latest)).encode()})
    avail, _latest, _url, err = updater.check_manifest("1.3.0", URL)
    assert avail is False and err == ""


def test_manifest_unreachable(monkeypatch):
    _serve(monkeypatch, {URL: OSError("offline")})
    avail, latest, url, err = updater.check_manifest("1.3.0", URL)
    assert (avail, latest, url) == (False, "", "")
    assert err


def test_manifest_without_beat_manager_is_an_error(monkeypatch):
    _serve(monkeypatch, {URL: json.dumps({"schema": 1, "parts": {}}).encode()})
    avail, *_x, err = updater.check_manifest("1.3.0", URL)
    assert avail is False and err


def test_download_accepts_matching_hash(monkeypatch, tmp_path):
    body = b"installer bytes"
    _serve(monkeypatch, {"https://example.test/s.exe": body})
    dest = tmp_path / "s.exe"
    assert updater.download("https://example.test/s.exe", str(dest), hashlib.sha256(body).hexdigest().upper()) == str(dest)
    assert dest.read_bytes() == body


def test_download_refuses_bad_hash(monkeypatch, tmp_path):
    _serve(monkeypatch, {"https://example.test/s.exe": b"tampered"})
    dest = tmp_path / "s.exe"
    with pytest.raises(ValueError):
        updater.download("https://example.test/s.exe", str(dest), "b" * 64)
    assert not dest.exists()


def test_download_refuses_missing_hash(monkeypatch, tmp_path):
    _serve(monkeypatch, {"https://example.test/s.exe": b"x"})
    dest = tmp_path / "s.exe"
    with pytest.raises(ValueError):
        updater.download("https://example.test/s.exe", str(dest), "")
    assert not dest.exists()
