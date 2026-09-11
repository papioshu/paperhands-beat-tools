"""Background stem enhancement (denoise/cleanup or bandwidth extension)."""

from __future__ import annotations

import os

from PySide6.QtCore import QObject, QRunnable, Signal, Slot


class EnhanceSignals(QObject):
    started = Signal(int)            # beat_id
    done = Signal(int, dict)         # beat_id, {stem: new_path}
    error = Signal(int, str)         # beat_id, message


class EnhanceRunnable(QRunnable):
    def __init__(self, beat_id: int, stems: dict, out_dir: str, engine,
                 signals: EnhanceSignals):
        super().__init__()
        self.beat_id = beat_id
        self.stems = stems
        self.out_dir = out_dir
        self.engine = engine
        self.signals = signals

    @Slot()
    def run(self) -> None:
        self.signals.started.emit(self.beat_id)
        try:
            os.makedirs(self.out_dir, exist_ok=True)
            result = {}
            for name, path in self.stems.items():
                out_path = os.path.join(self.out_dir, f"{name}.wav")
                result[name] = self.engine.enhance(path, out_path)
            self.signals.done.emit(self.beat_id, result)
        except Exception as exc:  # noqa: BLE001
            self.signals.error.emit(self.beat_id, str(exc))
