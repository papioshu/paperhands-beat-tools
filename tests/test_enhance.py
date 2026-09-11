"""Tests for core.enhance pure parts (engine registry)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import enhance  # noqa: E402


def test_get_engine_default_is_noisereduce():
    eng = enhance.get_engine()
    assert eng.name == "NoiseReduce"
    assert eng.install_command()[-1] == "noisereduce"


def test_unknown_engine_falls_back_to_noisereduce():
    assert enhance.get_engine("Nope").name == "NoiseReduce"


def test_deepfilternet_still_available_as_named_engine():
    # Kept in the registry for anyone who has Rust + MSVC build tools installed.
    eng = enhance.get_engine("DeepFilterNet")
    assert eng.name == "DeepFilterNet"
    assert eng.install_command()[-1] == "deepfilternet"


def test_available_is_boolean():
    # DeepFilterNet likely not installed in the test env -> False, but must not raise.
    assert isinstance(enhance.get_engine().available(), bool)


def test_noisereduce_enhance_writes_processed_audio(tmp_path):
    pytest = __import__("pytest")
    pytest.importorskip("noisereduce")
    pytest.importorskip("soundfile")
    import numpy as np
    import soundfile as sf

    sr = 22050
    t = np.linspace(0, 1.0, sr, endpoint=False)
    noisy = (0.5 * np.sin(2 * np.pi * 220 * t)
             + 0.05 * np.random.default_rng(0).standard_normal(sr)).astype(np.float32)
    src = tmp_path / "in.wav"
    out = tmp_path / "out.wav"
    sf.write(src, noisy, sr)

    eng = enhance.get_engine("NoiseReduce")
    assert eng.available()
    result_path = eng.enhance(str(src), str(out))

    assert result_path == str(out)
    assert out.exists()
    processed, out_sr = sf.read(str(out))
    assert out_sr == sr
    assert len(processed) == len(noisy)
