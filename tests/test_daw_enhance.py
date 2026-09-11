"""DAW Mode 'Enhance' pass: re-processes current stems via a pluggable engine."""

import json
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

pytest.importorskip("PySide6")
pytest.importorskip("pydub")

from PySide6.QtCore import QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.db import Database  # noqa: E402
from app.ui.daw_window import DawModeWindow  # noqa: E402


def _app():
    return QApplication.instance() or QApplication([])


def _stem(path, freq=220):
    from pydub.generators import Sine
    Sine(freq).to_audio_segment(duration=500).export(str(path), format="wav")
    return str(path)


def _beat_with_stems(tmp_path):
    beat = tmp_path / "Night.mp3"
    beat.write_bytes(b"\x00")
    stems = {
        "drums": _stem(tmp_path / "drums.wav", 110),
        "bass": _stem(tmp_path / "bass.wav", 80),
    }
    db = Database(str(tmp_path / "lib.db"))
    bid = db.add_beat(str(beat), "Night.mp3")
    db.update_beat(bid, analysis_status="done", duration_sec=20.0,
                    stems=json.dumps(stems))
    db.close()
    return bid


class _FakeEnhanceEngine:
    name = "Fake"

    def available(self):
        return True

    def enhance(self, input_path, output_path):
        with open(output_path, "wb") as fh:
            fh.write(b"ENHANCED")
        return output_path


class _BrokenEnhanceEngine:
    name = "Broken"

    def available(self):
        return True

    def enhance(self, input_path, output_path):
        raise RuntimeError("enhance boom")


def _wait(app):
    QThreadPool.globalInstance().waitForDone(10_000)
    for _ in range(40):
        app.processEvents()


def test_enhance_menu_lists_engines(tmp_path):
    bid = _beat_with_stems(tmp_path)
    _app()
    db = Database(str(tmp_path / "lib.db"))
    win = DawModeWindow(db, bid)
    labels = [a.text() for a in win.btn_enhance.menu().actions()]
    assert any("NoiseReduce" in label for label in labels)
    win.close()
    db.close()


def test_enhance_stems_updates_tracks_and_db(tmp_path, monkeypatch):
    bid = _beat_with_stems(tmp_path)
    app = _app()
    db = Database(str(tmp_path / "lib.db"))
    win = DawModeWindow(db, bid)
    old_paths = {r.track["name"]: r.track["path"] for r in win._rows}

    import app.ui.daw_window as daw_mod
    monkeypatch.setattr(daw_mod.core_enhance, "get_engine",
                         lambda name=None: _FakeEnhanceEngine())

    win._enhance_stems("NoiseReduce")
    assert win._enhancing is True
    assert win.btn_enhance.isEnabled() is False

    _wait(app)

    assert win._enhancing is False
    assert win.btn_enhance.isEnabled() is True

    new_paths = {r.track["name"]: r.track["path"] for r in win._rows}
    assert new_paths != old_paths
    for name, path in new_paths.items():
        assert Path(path).read_bytes() == b"ENHANCED"
        assert "enhanced_NoiseReduce" in path.replace("\\", "/")

    saved = json.loads(db.get_beat(bid)["stems"])
    assert saved["drums"] == new_paths["drums"]

    win.close()
    db.close()


def test_enhance_stems_error_reenables_button(tmp_path, monkeypatch):
    bid = _beat_with_stems(tmp_path)
    app = _app()
    db = Database(str(tmp_path / "lib.db"))
    win = DawModeWindow(db, bid)
    old_paths = {r.track["name"]: r.track["path"] for r in win._rows}

    import app.ui.daw_window as daw_mod
    monkeypatch.setattr(daw_mod.core_enhance, "get_engine",
                         lambda name=None: _BrokenEnhanceEngine())
    monkeypatch.setattr(daw_mod.QMessageBox, "warning", lambda *a, **k: None)

    win._enhance_stems("NoiseReduce")
    _wait(app)

    assert win._enhancing is False
    assert win.btn_enhance.isEnabled() is True
    new_paths = {r.track["name"]: r.track["path"] for r in win._rows}
    assert new_paths == old_paths  # stems unchanged on failure

    win.close()
    db.close()


def test_enhance_ignored_while_already_running(tmp_path, monkeypatch):
    bid = _beat_with_stems(tmp_path)
    _app()
    db = Database(str(tmp_path / "lib.db"))
    win = DawModeWindow(db, bid)

    import app.ui.daw_window as daw_mod
    calls = []
    monkeypatch.setattr(daw_mod.core_enhance, "get_engine",
                         lambda name=None: calls.append(1) or _FakeEnhanceEngine())

    win._enhancing = True
    win._enhance_stems("NoiseReduce")
    assert calls == []  # never even constructed an engine — bailed out first

    win.close()
    db.close()
