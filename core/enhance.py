"""Pluggable stem enhancement (post-split cleanup / bandwidth extension).

Same shape as core.stems: a StemEngine-style interface so multiple engines
(DeepFilterNet now, AudioSR or others later) can sit behind one UI action.
Each engine is intentionally NOT bundled (heavy, model weights); the GUI
offers a one-click install via ``install_command()`` when it's missing.
"""

from __future__ import annotations

import importlib.util
import sys
from typing import List, Optional


class EnhanceEngine:
    name = "base"

    def available(self) -> bool:
        raise NotImplementedError

    def enhance(self, input_path: str, output_path: str) -> str:
        """Write an enhanced copy of ``input_path`` to ``output_path``; return it."""
        raise NotImplementedError

    def install_command(self) -> Optional[List[str]]:
        """pip command to install this engine, or None if not installable."""
        return None


class DeepFilterNetEngine(EnhanceEngine):
    name = "DeepFilterNet"

    def __init__(self):
        self._model = None
        self._df_state = None

    def available(self) -> bool:
        return importlib.util.find_spec("df") is not None

    def install_command(self) -> Optional[List[str]]:
        if getattr(sys, "frozen", False):
            return None  # the packaged app has no pip
        return [sys.executable, "-m", "pip", "install", "deepfilternet"]

    def _load_model(self):
        if self._model is None:
            from df.enhance import init_df
            self._model, self._df_state, _ = init_df()
        return self._model, self._df_state

    def enhance(self, input_path: str, output_path: str) -> str:
        from df.enhance import enhance as df_enhance
        from df.enhance import load_audio, save_audio

        model, state = self._load_model()
        audio, _ = load_audio(input_path, sr=state.sr())
        enhanced = df_enhance(model, state, audio)
        save_audio(output_path, enhanced, state.sr())
        return output_path


class NoiseReduceEngine(EnhanceEngine):
    """Spectral-gating cleanup. Pure Python/NumPy — no compiler toolchain
    needed, so it's the default; DeepFilterNet is heavier but sharper if
    Rust + MSVC build tools are available to build it."""

    name = "NoiseReduce"

    def available(self) -> bool:
        return importlib.util.find_spec("noisereduce") is not None

    def install_command(self) -> Optional[List[str]]:
        if getattr(sys, "frozen", False):
            return None  # the packaged app has no pip
        return [sys.executable, "-m", "pip", "install", "noisereduce"]

    def enhance(self, input_path: str, output_path: str) -> str:
        import noisereduce as nr
        import soundfile as sf

        # soundfile gives multi-channel audio as (frames, channels);
        # noisereduce wants (channels, frames) — mismatched, it mistakes
        # each frame for a channel and blows up its internal STFT buffer.
        audio, sr = sf.read(input_path, always_2d=False)
        if audio.ndim == 2:
            reduced = nr.reduce_noise(y=audio.T, sr=sr).T
        else:
            reduced = nr.reduce_noise(y=audio, sr=sr)
        sf.write(output_path, reduced, sr)
        return output_path


ENGINES = {"NoiseReduce": NoiseReduceEngine, "DeepFilterNet": DeepFilterNetEngine}
# Future: "AudioSR" (diffusion-based bandwidth extension), others.

# Engines the user can pick from a menu (name -> short description).
DESCRIPTIONS = {
    "NoiseReduce": "Default — spectral-gating cleanup, no extra install",
    "DeepFilterNet": "Neural denoiser — sharper, needs Rust + MSVC build tools",
}


def get_engine(name: str = "NoiseReduce") -> EnhanceEngine:
    cls = ENGINES.get(name, NoiseReduceEngine)
    return cls()
