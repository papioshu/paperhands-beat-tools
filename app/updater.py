"""Check the shared SOUNDANCE update manifest for a newer version (pure stdlib; no Qt).

Compares the running ``app.version.__version__`` against the ``beat-manager``
entry of ``updates.json``. This module only *detects* an update and points at the release;
actually installing it is the installer's job (the packaged app downloads and
runs the new installer). Network failures degrade quietly.
"""

from __future__ import annotations

import json
import os
import shutil
import urllib.request
from typing import Tuple


def parse_version(s: str) -> tuple:
    """'v1.2.3' / '1.2.3' -> (1, 2, 3); missing/garbage parts become 0."""
    s = (s or "").strip().lstrip("vV")
    parts = []
    for chunk in s.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer(latest: str, current: str) -> bool:
    return parse_version(latest) > parse_version(current)


def fetch_manifest_entry(manifest_url: str, part: str = "beat-manager", timeout: float = 5.0) -> dict:
    """This app's entry in the shared SOUNDANCE ``updates.json`` (schema 1).
    Raises on network errors or a manifest without a usable entry."""
    req = urllib.request.Request(manifest_url, headers={"User-Agent": "SOUNDANCE-BeatManager"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("schema") != 1:
        raise ValueError("Unknown update manifest format.")
    entry = (data.get("parts") or {}).get(part)
    if not entry or not entry.get("version") or not entry.get("url"):
        raise ValueError("The update manifest has no Beat Manager entry.")
    return entry


def download(url: str, dest: str, expected_sha256: str, timeout: float = 60.0) -> str:
    """Download ``url`` to ``dest`` and verify it against ``expected_sha256``
    (from the manifest). A mismatch or a missing hash deletes the file and raises."""
    req = urllib.request.Request(url, headers={"User-Agent": "SOUNDANCE-BeatManager"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        shutil.copyfileobj(resp, fh)
    if not verify_sha256(dest, expected_sha256):
        os.remove(dest)
        raise ValueError("Update failed verification (SHA256 missing or mismatched).")
    return dest


def sha256_file(path: str, _bufsize: int = 1 << 20) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_bufsize), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_sha256(path: str, expected: str) -> bool:
    """True if ``path``'s digest matches ``expected`` (a hex digest, optionally
    followed by a filename as in ``sha256sum`` output)."""
    if not expected:
        return False
    return sha256_file(path).lower() == expected.split()[0].lower()


def check_manifest(current: str, manifest_url: str, timeout: float = 5.0) -> Tuple[bool, str, str, str]:
    """Return ``(update_available, latest_version, installer_url, error)``.
    Network or manifest problems give a non-empty error and no update."""
    try:
        entry = fetch_manifest_entry(manifest_url, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - offline / not published yet / bad manifest
        return (False, "", "", str(exc))
    return (is_newer(entry["version"], current), entry["version"], entry["url"], "")
