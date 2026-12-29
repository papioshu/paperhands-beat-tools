"""DAW Mode — a lightweight multitrack stem workspace.

Preview, organize, tag, and export stems without a full DAW. Per-stem tracks
(mute/solo/volume/pan/color/waveform), a transport that plays the live *mixed*
render of the stems, a non-destructive tag timeline, and the five exports.

NOT a DAW: no MIDI/recording/VST/piano-roll/automation. Just beat prep + tagging
+ stem management + export.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.ui.player import AudioPlayer
from app.ui.widgets import WaveformWidget
from app.workers import (
    EnhanceRunnable,
    EnhanceSignals,
    ExportSignals,
    FunctionExportRunnable,
    StemRunnable,
    StemSignals,
)
from core import enhance as core_enhance
from core import exports as core_exports
from core import mixer, pipeline, session
from core import stems as core_stems
from core import waveform as wf
from core.models import Placement, TaggingConfig

# Stable display order + colors for the standard stems.
STEM_ORDER = ["drums", "bass", "vocals", "other", "instrumental", "tag_only"]
STEM_COLORS = {
    "drums": "#FF6B6B", "bass": "#5C9BFF", "vocals": "#6CE5A1",
    "other": "#8B5CF6", "instrumental": "#FFB454", "tag_only": "#B6F500",
}


class TrackRow(QFrame):
    """One stem track: color + name + preview + M/S + volume + pan + waveform."""

    def __init__(self, track: dict, on_change=None, on_seek=None, on_preview_start=None):
        super().__init__()
        self.track = track
        self._on_change = on_change
        self._on_seek = on_seek
        self._on_preview_start = on_preview_start
        self._preview_playing = False
        self._preview_loaded = False
        self.setObjectName("Panel")
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 2, 6, 2)

        swatch = QFrame()
        swatch.setFixedSize(10, 36)
        swatch.setStyleSheet(f"background:{track['color']}; border-radius:3px;")
        h.addWidget(swatch)

        name = QLabel(track["name"])
        name.setFixedWidth(90)
        name.setToolTip(f"{track['name']} stem")
        h.addWidget(name)

        self.preview = QPushButton("▶")
        self.preview.setFixedWidth(26)
        self.preview.setToolTip("Preview this stem alone")
        self.preview.clicked.connect(self._toggle_preview)
        h.addWidget(self.preview)

        self._preview_player = AudioPlayer()
        self._preview_player.playing_changed.connect(self._on_preview_state)
        if not self._preview_player.available:
            self.preview.setEnabled(False)
            self.preview.setToolTip("Preview unavailable — no audio output")

        self.mute = QPushButton("M")
        self.mute.setCheckable(True)
        self.mute.setFixedWidth(26)
        self.mute.setToolTip("Mute — silence this stem in the mix and exports")
        self.solo = QPushButton("S")
        self.solo.setCheckable(True)
        self.solo.setFixedWidth(26)
        self.solo.setToolTip("Solo — play only the soloed stems")
        h.addWidget(self.mute)
        h.addWidget(self.solo)

        self.vol = QSlider(Qt.Horizontal)
        self.vol.setRange(-24, 6)
        self.vol.setValue(0)
        self.vol.setFixedWidth(80)
        self.vol.setToolTip("Volume (dB)")
        h.addWidget(self.vol)
        self.pan = QSlider(Qt.Horizontal)
        self.pan.setRange(-100, 100)
        self.pan.setValue(0)
        self.pan.setFixedWidth(60)
        self.pan.setToolTip("Pan (left ◄ ► right)")
        h.addWidget(self.pan)

        self.wave = WaveformWidget()
        self.wave.setMinimumHeight(36)
        self.wave.set_mode("seek")
        self.wave.setToolTip("Click to scrub the transport to that position")
        if on_seek:
            self.wave.seek_requested.connect(on_seek)
        h.addWidget(self.wave, 1)

        self.mute.toggled.connect(self._sync)
        self.solo.toggled.connect(self._sync)
        self.vol.valueChanged.connect(self._sync)
        self.pan.valueChanged.connect(self._sync)
        self._load_wave()

    def _load_wave(self) -> None:
        try:
            from core import audio
            seg = audio.load_audio(self.track["path"])
            samples, _ = audio.to_mono_float(seg)
            self.wave.set_peaks(wf.compute_peaks(samples, 600))
        except Exception:  # noqa: BLE001 - undecodable / missing stem -> flat
            pass

    def _sync(self) -> None:
        self.track.update({
            "mute": self.mute.isChecked(), "solo": self.solo.isChecked(),
            "volume_db": float(self.vol.value()), "pan": self.pan.value() / 100.0,
        })
        if self._on_change:
            self._on_change()

    def apply_state(self, state: dict) -> None:
        """Restore mute/solo/volume/pan from a session (no change callback)."""
        for w in (self.mute, self.solo, self.vol, self.pan):
            w.blockSignals(True)
        self.mute.setChecked(bool(state.get("mute")))
        self.solo.setChecked(bool(state.get("solo")))
        self.vol.setValue(int(state.get("volume_db", 0)))
        self.pan.setValue(int(state.get("pan", 0.0) * 100))
        for w in (self.mute, self.solo, self.vol, self.pan):
            w.blockSignals(False)
        self._sync_silent()

    def _sync_silent(self) -> None:
        self.track.update({
            "mute": self.mute.isChecked(), "solo": self.solo.isChecked(),
            "volume_db": float(self.vol.value()), "pan": self.pan.value() / 100.0,
        })

    # -- solo preview (this stem alone, not the mix) ------------------------

    def _toggle_preview(self) -> None:
        if not self._preview_player.available:
            return
        if self._preview_playing:
            self._preview_player.pause()
            return
        if self._on_preview_start:
            self._on_preview_start(self)
        if not self._preview_loaded:
            self._preview_player.load(self.track["path"])
            self._preview_loaded = True
        self._preview_player.play()

    def _on_preview_state(self, playing: bool) -> None:
        self._preview_playing = playing
        self.preview.setText("⏸" if playing else "▶")

    def stop_preview(self) -> None:
        self._preview_player.stop()


class DawModeWindow(QMainWindow):
    def __init__(self, db, beat_id: int, parent=None):
        super().__init__(parent)
        self.db = db
        self.beat_id = beat_id
        self.row = db.get_beat(beat_id)
        self.stems = json.loads(self.row["stems"] or "{}")
        self._duration_ms = 0
        self._pending_seek = None
        self._placements = self._load_placements()
        self._layers = json.loads(self.row["layers"] or "{}")

        name = Path(self.row["filename"]).stem
        self.setWindowTitle(f"DAW Mode — {name}")
        self.resize(960, 640)

        self.player = AudioPlayer()
        self.player.playing_changed.connect(self._on_mix_playing_changed)
        self._active_player = None
        self._active_label = "—"
        self.render_signals = ExportSignals()
        self.render_signals.done.connect(self._on_mix_ready)
        self.render_signals.error.connect(
            lambda m: self.status.setText(f"Mix render failed: {m}"))
        self.export_signals = ExportSignals()
        self.export_signals.done.connect(self._on_export_done)
        self.export_signals.error.connect(
            lambda m: QMessageBox.warning(self, "Export failed", m))
        self._export_kind = ""

        self.stem_signals = StemSignals()
        self.stem_signals.done.connect(self._on_resplit_done)
        self.stem_signals.error.connect(self._on_resplit_error)
        self._splitting = False
        self._split_model = ""

        self.enhance_signals = EnhanceSignals()
        self.enhance_signals.done.connect(self._on_enhance_done)
        self.enhance_signals.error.connect(self._on_enhance_error)
        self._enhancing = False
        self._enhance_engine_name = ""

        self._build_ui()
        self._set_active_player(self.player, "Mix")
        self._tracks = [r.track for r in self._rows]
        self._session_path = session.session_path(str(self._out_base()), self._beat_name())
        self._session = session.load_session(self._session_path)
        self._restore_tracks()
        self._load_tag_timeline()
        self._save_session()

    def _restore_tracks(self) -> None:
        saved = (self._session or {}).get("tracks", {})
        for row in self._rows:
            if row.track["name"] in saved:
                row.apply_state(saved[row.track["name"]])

    # Fallback palette for stems a model produces that STEM_COLORS doesn't
    # name yet (e.g. "guitar"/"piano" from htdemucs_6s, or a future engine).
    _EXTRA_COLORS = ["#F97316", "#22D3EE", "#EAB308", "#F472B6", "#4ADE80"]

    def _populate_tracks(self) -> None:
        # Known stems first (stable order/colors), then any this model added
        # that STEM_ORDER doesn't know about yet — every stem must be
        # previewable, not just the ones on the hardcoded list.
        extras = sorted(k for k in self.stems if k not in STEM_ORDER)
        for i, stem in enumerate(STEM_ORDER + extras):
            if stem not in self.stems:
                continue
            color = STEM_COLORS.get(stem) or self._EXTRA_COLORS[i % len(self._EXTRA_COLORS)]
            tr = TrackRow({"name": stem, "path": self.stems[stem],
                           "color": color,
                           "mute": False, "solo": False,
                           "volume_db": 0.0, "pan": 0.0, "enabled": True},
                          on_change=self._save_session,
                          on_seek=self._seek_fraction,
                          on_preview_start=self._on_stem_preview_start)
            self._rows.append(tr)
            self._tracks_box.addWidget(tr)

    def _rebuild_tracks(self) -> None:
        """Tear down and recreate all track rows after a re-split — the stem
        set/paths may have changed (different model, different stem names)."""
        self.player.stop()
        for r in self._rows:
            r.stop_preview()
            self._tracks_box.removeWidget(r)
            r.setParent(None)
            r.deleteLater()
        self._rows = []
        self._populate_tracks()
        self._tracks = [r.track for r in self._rows]
        self._restore_tracks()
        self._set_active_player(self.player, "Mix")

    def _save_session(self) -> None:
        history = (self._session or {}).get("export_history", [])
        self._session = session.build_session(
            self._beat_name(), bpm=self.row["bpm"], key=self.row["key"],
            duration=self.row["duration_sec"], source_master=self.row["file_path"],
            stems=self.stems,
            tag_placements=[{"pos": p.position_sec, "tag": p.tag_path}
                            for p in self._placements],
            tracks={t["name"]: {"mute": t["mute"], "solo": t["solo"],
                                "volume_db": t["volume_db"], "pan": t["pan"]}
                    for t in self._tracks},
            export_history=history)
        session.save_session(self._session_path, self._session)

    # -- build -------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        root = QVBoxLayout(central)

        # Transport
        bar = QHBoxLayout()
        self.btn_play = QPushButton("▶ Play Mix")
        self.btn_play.setObjectName("Accent")
        self.btn_play.setToolTip("Render the current stem mix and play it")
        self.btn_stop = QPushButton("⏹ Stop")
        self.btn_stop.setToolTip("Stop playback")
        self.btn_loop = QPushButton("🔁 Loop")
        self.btn_loop.setCheckable(True)
        self.btn_loop.setToolTip("Loop playback")
        self.now_playing = QLabel("—")
        self.now_playing.setObjectName("AccentLime")
        self.now_playing.setToolTip("What the transport below is currently following")
        self.seek = QSlider(Qt.Horizontal)
        self.seek.setToolTip("Playback position — drag to seek")
        self.time = QLabel("0:00 / 0:00")
        bar.addWidget(self.btn_play)
        bar.addWidget(self.btn_stop)
        bar.addWidget(self.btn_loop)
        bar.addWidget(self.now_playing)
        bar.addWidget(self.seek, 1)
        bar.addWidget(self.time)
        root.addLayout(bar)

        # Tracks
        self._tracks_box = QVBoxLayout()
        self._rows = []
        self._populate_tracks()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        holder = QWidget()
        holder.setLayout(self._tracks_box)
        scroll.setWidget(holder)
        root.addWidget(scroll, 1)

        # Tag timeline
        tag_label = QLabel("Tag timeline (click to place · drag to move)")
        tag_label.setObjectName("SubHeading")
        root.addWidget(tag_label)
        self.tag_wave = WaveformWidget()
        self.tag_wave.setMinimumHeight(70)
        self.tag_wave.set_mode("place")
        self.tag_wave.tag_placed.connect(self._place_tag)
        self.tag_wave.marker_removed.connect(self._remove_marker)
        self.tag_wave.marker_moved.connect(self._move_marker)
        self.tag_wave.clear_requested.connect(self._clear_tags)
        root.addWidget(self.tag_wave)

        controls = QHBoxLayout()
        self.btn_clear = QPushButton("Clear tags")
        self.btn_clear.setToolTip("Remove all tag markers from the timeline")
        self.btn_resplit = QPushButton("Re-split ▾")
        self.btn_resplit.setToolTip(
            "Re-run stem separation on the clean master with a different model — "
            "each model's output is kept in its own folder")
        resplit_menu = QMenu(self.btn_resplit)
        for model_name, desc in config.DEMUCS_MODELS.items():
            resplit_menu.addAction(
                f"{model_name} — {desc}",
                lambda checked=False, m=model_name: self._resplit_stems(m))
        self.btn_resplit.setMenu(resplit_menu)
        self.btn_enhance = QPushButton("Enhance ▾")
        self.btn_enhance.setToolTip(
            "Post-process the current stems (denoise/cleanup) — output is kept "
            "in its own folder, the raw stems are untouched")
        enhance_menu = QMenu(self.btn_enhance)
        for engine_name, desc in core_enhance.DESCRIPTIONS.items():
            enhance_menu.addAction(
                f"{engine_name} — {desc}",
                lambda checked=False, e=engine_name: self._enhance_stems(e))
        self.btn_enhance.setMenu(enhance_menu)
        self.btn_export = QPushButton("Export ▾")
        self.btn_export.setToolTip("Export — you choose what and where; nothing exports on its own")
        export_menu = QMenu(self.btn_export)
        export_menu.addAction("Tagged Preview MP3", self._export_tagged_preview)
        export_menu.addAction("Current Mix WAV", self._export_current_mix)
        export_menu.addAction("Clean Master WAV", self._export_clean_master)
        export_menu.addAction("Individual Stems", self._export_stems)
        export_menu.addAction("Buyer Package ZIP", self._export_buyer_package)
        self.btn_export.setMenu(export_menu)
        self.status = QLabel("")
        self.status.setObjectName("AccentLime")
        controls.addWidget(self.btn_clear)
        controls.addWidget(self.btn_resplit)
        controls.addWidget(self.btn_enhance)
        controls.addStretch(1)
        controls.addWidget(self.status)
        controls.addWidget(self.btn_export)
        root.addLayout(controls)

        self.setCentralWidget(central)

        self.btn_play.clicked.connect(self._play_mix)
        self.btn_stop.clicked.connect(self._stop_all)
        self.btn_loop.toggled.connect(self.player.set_loop)
        self.seek.sliderMoved.connect(self._on_seek_drag)
        self.btn_clear.clicked.connect(self._clear_tags)

    # -- tags --------------------------------------------------------------

    def _load_placements(self) -> list:
        raw = self.row["placements"]
        if not raw:
            return []
        try:
            return [Placement(float(d["pos"]), d["tag"]) for d in json.loads(raw)]
        except (ValueError, TypeError, KeyError):
            return []

    def _load_tag_timeline(self) -> None:
        path = self.row["waveform_path"]
        if path and Path(path).exists():
            try:
                self.tag_wave.set_peaks(wf.load_peaks(path))
            except Exception:  # noqa: BLE001
                pass
        self._refresh_markers()

    def _duration_sec(self) -> float:
        return self.row["duration_sec"] or 0.0

    def _refresh_markers(self) -> None:
        dur = self._duration_sec()
        self.tag_wave.set_markers(
            [p.position_sec / dur for p in self._placements] if dur else [])

    def _save_placements(self) -> None:
        self.db.update_beat(self.beat_id, placements=json.dumps(
            [{"pos": p.position_sec, "tag": p.tag_path} for p in self._placements]))

    def _place_tag(self, fraction: float) -> None:
        # Use the first available tag stem as the tag source, else skip.
        tag = self.stems.get("tag_only")
        if not tag or self._duration_sec() <= 0:
            self.status.setText("No tag stem available to place.")
            return
        self._placements.append(Placement(round(fraction * self._duration_sec(), 3), tag))
        self._placements.sort(key=lambda p: p.position_sec)
        self._refresh_markers()
        self._save_placements()
        self._save_session()

    def _remove_marker(self, index: int) -> None:
        if 0 <= index < len(self._placements):
            del self._placements[index]
            self._refresh_markers()
            self._save_placements()

    def _move_marker(self, index: int, fraction: float) -> None:
        if 0 <= index < len(self._placements) and self._duration_sec() > 0:
            pos = round(fraction * self._duration_sec(), 3)
            self._placements[index] = Placement(pos, self._placements[index].tag_path)
            self._placements.sort(key=lambda p: p.position_sec)
            self._refresh_markers()
            self._save_placements()

    def _clear_tags(self) -> None:
        self._placements = []
        self._refresh_markers()
        self._save_placements()
        self._save_session()

    # -- transport ---------------------------------------------------------

    def _set_active_player(self, player, label: str) -> None:
        """Route the top transport bar (seek/time/now-playing) to `player`."""
        if self._active_player is player:
            self._active_label = label
            self.now_playing.setText(label)
            return
        if self._active_player is not None:
            for signal, slot in (
                (self._active_player.position_changed, self._on_position),
                (self._active_player.duration_changed, self._on_duration),
            ):
                try:
                    signal.disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self._active_player = player
        self._active_label = label
        self.now_playing.setText(label)
        player.position_changed.connect(self._on_position)
        player.duration_changed.connect(self._on_duration)
        self._on_duration(player.duration())
        self._on_position(0)

    def _on_mix_playing_changed(self, playing: bool) -> None:
        self.btn_play.setText("⏸ Playing Mix…" if playing else "▶ Play Mix")

    def _on_stem_preview_start(self, row: "TrackRow") -> None:
        """Only one thing plays at a time: stop the mix and any other preview."""
        self.player.stop()
        for r in self._rows:
            if r is not row:
                r.stop_preview()
        self._set_active_player(row._preview_player, row.track["name"])

    def _stop_all(self) -> None:
        self.player.stop()
        for r in self._rows:
            r.stop_preview()
        self.now_playing.setText("—")

    def _play_mix(self) -> None:
        for r in self._rows:
            r.stop_preview()
        self._set_active_player(self.player, "Mix")
        self.status.setText("Rendering mix…")
        tracks = [dict(t) for t in self._tracks]
        out = os.path.join(tempfile.gettempdir(),
                           f"daw_mix_{self.beat_id}.wav")

        def work():
            return mixer.mix_stem_tracks(tracks, out)

        self.pool_start(FunctionExportRunnable(work, self.render_signals))

    def pool_start(self, runnable):
        from PySide6.QtCore import QThreadPool
        QThreadPool.globalInstance().start(runnable)

    def _on_seek_drag(self, ms: int) -> None:
        if self._active_player is not None:
            self._active_player.set_position(ms)

    def _seek_fraction(self, fraction: float) -> None:
        """Click on a stem waveform -> scrub the mix transport to that position.

        If no mix is rendered yet, render it and seek there once it loads.
        """
        self._set_active_player(self.player, "Mix")
        dur = self.player.duration()
        if dur > 0:
            ms = int(fraction * dur)
            self.player.set_position(ms)
            self.seek.setValue(ms)
        else:
            self._pending_seek = fraction
            self._play_mix()

    def _on_mix_ready(self, path: str) -> None:
        self.status.setText("Playing mix")
        self.player.load(path)
        self.player.play()
        if self._pending_seek is not None and self._duration_ms > 0:
            self.player.set_position(int(self._pending_seek * self._duration_ms))
            self._pending_seek = None

    def _on_duration(self, ms: int) -> None:
        self._duration_ms = ms
        self.seek.setRange(0, ms)

    def _on_position(self, ms: int) -> None:
        if not self.seek.isSliderDown():
            self.seek.blockSignals(True)
            self.seek.setValue(ms)
            self.seek.blockSignals(False)
        self.time.setText(f"{self._fmt(ms)} / {self._fmt(self._duration_ms)}")

    @staticmethod
    def _fmt(ms: int) -> str:
        s = int(ms // 1000)
        return f"{s // 60}:{s % 60:02d}"

    # -- re-split (compare models) ------------------------------------------

    def _resplit_stems(self, model_name: str) -> None:
        if self._splitting:
            self.status.setText("A split is already running…")
            return
        engine = core_stems.get_engine("Demucs", model_name)
        if not engine.available():
            QMessageBox.warning(
                self, "Demucs not installed",
                "Install Demucs from Settings first, then try again.")
            return
        self._stop_all()
        out_dir = self._out_base() / "stems" / self._beat_name() / model_name
        self._splitting = True
        self._split_model = model_name
        self.btn_resplit.setEnabled(False)
        self.status.setText(f"Splitting with {model_name}…")
        self.pool_start(StemRunnable(
            self.beat_id, self.row["file_path"], str(out_dir), engine, self.stem_signals))

    def _on_resplit_done(self, beat_id: int, stems: dict) -> None:
        if beat_id != self.beat_id:
            return
        self.stems.update(stems)
        self.db.update_beat(self.beat_id, stems=json.dumps(self.stems))
        self._rebuild_tracks()
        self._save_session()
        self._splitting = False
        self.btn_resplit.setEnabled(True)
        self.status.setText(f"Split complete — {self._split_model} ({len(stems)} stems)")

    def _on_resplit_error(self, beat_id: int, message: str) -> None:
        if beat_id != self.beat_id:
            return
        self._splitting = False
        self.btn_resplit.setEnabled(True)
        QMessageBox.warning(self, "Split failed", message)
        self.status.setText("Split failed")

    # -- enhance (post-split cleanup) ----------------------------------------

    def _current_stems_dir(self) -> Path:
        """Folder the currently loaded stems live in (whichever split pass)."""
        first = sorted(self.stems.items())[0][1]
        return Path(first).parent

    def _enhance_stems(self, engine_name: str) -> None:
        if self._enhancing:
            self.status.setText("An enhance pass is already running…")
            return
        engine = core_enhance.get_engine(engine_name)
        if not engine.available():
            cmd = engine.install_command()
            QMessageBox.warning(
                self, f"{engine_name} not installed",
                f"Install {engine_name} first (pip install {cmd[-1]}), then try again." if cmd
                else f"{engine_name} is not included in this build.")
            return
        self._stop_all()
        out_dir = self._current_stems_dir() / f"enhanced_{engine_name}"
        self._enhancing = True
        self._enhance_engine_name = engine_name
        self.btn_enhance.setEnabled(False)
        self.status.setText(f"Enhancing with {engine_name}…")
        self.pool_start(EnhanceRunnable(
            self.beat_id, dict(self.stems), str(out_dir), engine, self.enhance_signals))

    def _on_enhance_done(self, beat_id: int, stems: dict) -> None:
        if beat_id != self.beat_id:
            return
        self.stems.update(stems)
        self.db.update_beat(self.beat_id, stems=json.dumps(self.stems))
        self._rebuild_tracks()
        self._save_session()
        self._enhancing = False
        self.btn_enhance.setEnabled(True)
        self.status.setText(
            f"Enhance complete — {self._enhance_engine_name} ({len(stems)} stems)")

    def _on_enhance_error(self, beat_id: int, message: str) -> None:
        if beat_id != self.beat_id:
            return
        self._enhancing = False
        self.btn_enhance.setEnabled(True)
        QMessageBox.warning(self, "Enhance failed", message)
        self.status.setText("Enhance failed")

    # -- exports -----------------------------------------------------------

    def _out_base(self) -> Path:
        base = (Path(self.db.path).resolve().parent
                if self.db.path != ":memory:" else Path.cwd())
        return base

    def _beat_name(self) -> str:
        from core.naming import build_output_stem
        return build_output_stem(Path(self.row["filename"]).stem,
                                 self.row["bpm"], self.row["key"], suffix="")

    def _run(self, fn, label: str, kind: str) -> None:
        self._export_kind = kind
        self.status.setText(f"{label}…")
        self.pool_start(FunctionExportRunnable(fn, self.export_signals))

    def _on_export_done(self, out_path: str) -> None:
        self.status.setText(f"Exported → {Path(out_path).name}")
        session.record_export(self._session, self._export_kind, out_path)
        session.save_session(self._session_path, self._session)

    def _export_tagged_preview(self) -> None:
        out = self._out_base() / "previews" / f"{self._beat_name()}_tagged.mp3"
        out.parent.mkdir(parents=True, exist_ok=True)
        placements, layers = list(self._placements), dict(self._layers)
        src = self.row["file_path"]
        cfg = TaggingConfig()
        self._run(lambda: pipeline.export_with_placements(
            src, placements, str(out), cfg, layers=layers), "Exporting tagged preview", "Tagged Preview")

    def _export_current_mix(self) -> None:
        out = self._out_base() / "mixes" / f"{self._beat_name()}_MIX.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        tracks = [dict(t) for t in self._tracks]
        self._run(lambda: mixer.mix_stem_tracks(tracks, str(out)), "Exporting mix", "Current Mix WAV")

    def _export_clean_master(self) -> None:
        out = self._out_base() / "masters" / f"{self._beat_name()}_clean.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        src = self.row["file_path"]
        self._run(lambda: core_exports.export_clean_master(src, str(out), to_wav=True),
                  "Exporting clean master", "Clean Master WAV")

    def _export_stems(self) -> None:
        # Explicit: ask where to put the stems — never export on its own.
        chosen = QFileDialog.getExistingDirectory(
            self, "Export individual stems to folder…", str(self._out_base()))
        if not chosen:
            return
        out_dir = Path(chosen) / self._beat_name()
        stems = dict(self.stems)

        def work():
            import shutil
            out_dir.mkdir(parents=True, exist_ok=True)
            for name, path in stems.items():
                if Path(path).exists():
                    shutil.copy2(path, out_dir / f"{name}.wav")
            return str(out_dir)

        self._run(work, "Exporting stems", "Individual Stems")

    def _export_buyer_package(self) -> None:
        beat_name = self._beat_name()
        master = self._out_base() / "masters" / f"{beat_name}_clean.wav"
        manifest = self._out_base() / "metadata" / f"{beat_name}.json"
        zip_path = self._out_base() / "buyer_packages" / f"{beat_name}.zip"
        src = self.row["file_path"]
        stems = dict(self.stems)
        bpm, key = self.row["bpm"], self.row["key"]
        tag_times = sorted(round(p.position_sec, 3) for p in self._placements)

        def work():
            core_exports.export_clean_master(src, str(master), to_wav=True)
            core_exports.update_manifest(str(manifest), {
                "beat_name": beat_name, "bpm": bpm, "key": key,
                "tag_times": tag_times, "license": "All rights reserved (placeholder)",
                "stems": {k: Path(v).name for k, v in stems.items()},
            })
            import zipfile
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED) as zf:
                if master.exists():
                    zf.write(str(master), master.name)
                if manifest.exists():
                    zf.write(str(manifest), manifest.name)
                for name, path in stems.items():          # optional stems
                    if Path(path).exists():
                        zf.write(path, f"stems/{name}.wav")
            return str(zip_path)

        self._run(work, "Building buyer package", "Buyer Package")

    def closeEvent(self, event):  # noqa: N802
        self.player.stop()
        for r in self._rows:
            r.stop_preview()
        super().closeEvent(event)
