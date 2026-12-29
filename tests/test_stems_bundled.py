"""The packaged app splits with its bundled htdemucs and never offers a pip install."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import enhance, stems  # noqa: E402


def _frozen(monkeypatch, exe_dir):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "PaperhandsBeatTools.exe"))


def _fake_get_model(monkeypatch):
    calls = []

    class _M:
        def eval(self):
            return self

    def get_model(name, repo=None):
        calls.append((name, repo))
        return _M()

    import demucs.pretrained
    monkeypatch.setattr(demucs.pretrained, "get_model", get_model)
    return calls


def test_bundled_htdemucs_uses_local_repo(monkeypatch, tmp_path):
    models = tmp_path / "models" / "demucs"
    models.mkdir(parents=True)
    (models / "htdemucs.yaml").write_text("models: ['955717e8']\n")
    _frozen(monkeypatch, tmp_path)
    calls = _fake_get_model(monkeypatch)
    assert stems.bundled_model_dir() == models
    stems.DemucsEngine("htdemucs")._load_model()
    assert calls == [("htdemucs", models)]


def test_other_model_downloads(monkeypatch, tmp_path):
    (tmp_path / "models" / "demucs").mkdir(parents=True)
    (tmp_path / "models" / "demucs" / "htdemucs.yaml").write_text("x")
    _frozen(monkeypatch, tmp_path)
    calls = _fake_get_model(monkeypatch)
    stems.DemucsEngine("htdemucs_ft")._load_model()
    assert calls == [("htdemucs_ft", None)]


def test_no_bundle_when_running_from_source(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert stems.bundled_model_dir() is None


def test_frozen_build_offers_no_pip_install(monkeypatch, tmp_path):
    _frozen(monkeypatch, tmp_path)
    assert stems.DemucsEngine().install_command() is None
    for name in enhance.ENGINES:
        assert enhance.get_engine(name).install_command() is None


def test_bundled_model_found_in_pyinstaller_internal_dir(monkeypatch, tmp_path):
    internal = tmp_path / "_internal"
    models = internal / "models" / "demucs"
    models.mkdir(parents=True)
    (models / "htdemucs.yaml").write_text("x")
    _frozen(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    assert stems.bundled_model_dir() == models
