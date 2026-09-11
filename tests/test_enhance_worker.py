"""EnhanceRunnable: processes every stem in a dict via a pluggable engine."""

import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

pytest.importorskip("PySide6")

from PySide6.QtCore import QThreadPool  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.workers import EnhanceRunnable, EnhanceSignals  # noqa: E402


def _app():
    return QApplication.instance() or QApplication([])


class _FakeEngine:
    name = "Fake"

    def available(self):
        return True

    def enhance(self, input_path, output_path):
        with open(output_path, "wb") as fh:
            fh.write(b"ENHANCED")
        return output_path


class _BrokenEngine:
    def enhance(self, input_path, output_path):
        raise RuntimeError("boom")


def _run(runnable):
    QThreadPool.globalInstance().start(runnable)
    QThreadPool.globalInstance().waitForDone(5000)
    app = _app()
    for _ in range(20):
        app.processEvents()


def test_enhance_runnable_processes_all_stems(tmp_path):
    _app()
    drums = tmp_path / "drums.wav"
    drums.write_bytes(b"RAW")
    bass = tmp_path / "bass.wav"
    bass.write_bytes(b"RAW")
    out_dir = tmp_path / "enhanced"

    signals = EnhanceSignals()
    results = {}
    errors = []
    signals.done.connect(lambda bid, stems: results.update(bid=bid, stems=stems))
    signals.error.connect(lambda bid, msg: errors.append(msg))

    _run(EnhanceRunnable(1, {"drums": str(drums), "bass": str(bass)},
                          str(out_dir), _FakeEngine(), signals))

    assert not errors
    assert results["bid"] == 1
    assert set(results["stems"]) == {"drums", "bass"}
    out_path = Path(results["stems"]["drums"])
    assert out_path.exists()
    assert out_path.read_bytes() == b"ENHANCED"


def test_enhance_runnable_emits_error_on_failure(tmp_path):
    _app()
    signals = EnhanceSignals()
    errors = []
    done = []
    signals.error.connect(lambda bid, msg: errors.append(msg))
    signals.done.connect(lambda bid, stems: done.append(stems))

    _run(EnhanceRunnable(1, {"drums": str(tmp_path / "drums.wav")},
                          str(tmp_path / "out"), _BrokenEngine(), signals))

    assert not done
    assert errors and "boom" in errors[0]
